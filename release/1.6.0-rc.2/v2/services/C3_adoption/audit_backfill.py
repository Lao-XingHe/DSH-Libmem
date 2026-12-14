# -*- coding: utf-8 -*-
"""把 audit_log 里的真实检索/深挖/自报采纳记录回填成**采纳事件**（比 count 自报硬）。

口径（与 design/采纳边.md 对齐，只落事件、不动 memories/heat/排序）：

| audit_log | 事件 | weight | source | event_key |
|---|---|---|---|---|
| `action=search` 的 payload_ref（本轮返回的 id 数组） | L0 **曝光** | 0.1 | `audit_search` | trace_id |
| `action=drilldown` 的 payload_ref（真的点开看原文的那一个 id） | L1 **隐式采纳** | 1.0 | `audit_drilldown` | trace_id |
| `action=write` 且 `kind=adopted_heat` 的 payload_ref（助手自报采纳并已生效的 id） | L1 **隐式采纳** | 1.0 | `audit_adopted` | trace_id |

三条硬规则：
1. **只算 memories 里还在的 id**——payload 里已被删掉的 id 直接丢，计入 missing（不猜、不回填）。
2. **曝光防极值**：同一条记忆同一天最多记 3 轮（轮 = 一次检索 = 一个 trace_id），超出的计入 dropped_cap。
   实测单条最多被带出 1006 次（占 9.4% 的检索），不设限会直接被极值主导。
3. **幂等**：事件 id = md5(memory|session|signal|日|trace_id)，同一份库重跑不会新增。

用法（W6：默认对 **1.6 运行时库** 跑；源 = 同一份 header.db 的 audit_log，写 = 同库新表）：

    python -m services.C3_adoption.audit_backfill             # 1.6/data/index/header.db
    python -m services.C3_adoption.audit_backfill --limit 500 # 冒烟
    python -m services.C3_adoption.audit_backfill --db <副本>  # 只允许 1.6 侧副本

重跑幂等：第二遍 `inserted.total == 0`。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from collections import Counter
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
try:                                      # 包内（python -m ...）
    from . import store  # noqa: E402
except ImportError:                       # 直接按文件跑（python audit_backfill.py / test_audit.py）
    sys.path.insert(0, HERE)
    import store  # noqa: E402

#: 1.6 侧路径：本文件 = <1.6>/code/v2/services/C3_adoption/audit_backfill.py
SERVICES = os.path.dirname(HERE)                 # <1.6>/code/v2/services
CODE_V2 = os.path.dirname(SERVICES)              # <1.6>/code/v2
CODE_ROOT = os.path.dirname(CODE_V2)             # <1.6>/code
BASE16 = os.path.dirname(CODE_ROOT)              # <1.6>
LIB_ROOT = os.path.dirname(BASE16)               # <dsh-libmem>
DEFAULT_DB = os.path.join(BASE16, "data", "index", "header.db")
SNAPSHOT = os.path.join(BASE16, "data", "snapshot-20261210", "data", "index", "header.db")
OUT = os.path.join(BASE16, "out", "audit-backfill-w6.json")
PROD_DB = os.path.join(LIB_ROOT, "v2", "data", "index", "header.db")

CAP_PER_DAY = 3          # 同一条记忆同一天最多记几轮曝光
_MEM_ID = re.compile(r"^[0-9a-f]{12}$")       # memories.memory_id 的形态（12 位 hex）


def _json(raw, default):
    try:
        v = json.loads(raw) if raw else default
    except (TypeError, ValueError):
        return default
    return v if isinstance(v, type(default)) else default


def _ids(raw) -> list[str]:
    """payload_ref → 去重保序的 id 列表。"""
    out = []
    for x in _json(raw, []):
        s = str(x).strip()
        if s and s not in out:
            out.append(s)
    return out


def _query(header_snapshot) -> str:
    return str(_json(header_snapshot, {}).get("query") or "")[:200]


def _evidence_drilldown(header_snapshot) -> str:
    h = _json(header_snapshot, {})
    return f"depth={h.get('depth')} found={h.get('found')} layer={h.get('layer')}"[:200]


def _evidence_adopted(header_snapshot) -> str:
    h = _json(header_snapshot, {})
    return f"自报采纳 applied={h.get('applied')}（heat+5.0, count+1）"[:200]


def local_day(ts: str) -> str:
    """把 audit_log 的 UTC 时间戳折算成**本机当地日**（日界用于「每天 3 轮」上限）。"""
    t = (ts or "").strip()
    if not t:
        return ""
    try:
        dt = datetime.fromisoformat(t.replace("Z", "+00:00"))
    except ValueError:
        return t[:10]
    if dt.tzinfo is not None:
        dt = dt.astimezone()          # 无参数 = 本机时区
    return dt.date().isoformat()


def _memory_ids(con) -> set[str]:
    try:
        return {r[0] for r in con.execute("SELECT memory_id FROM memories")}
    except sqlite3.Error:
        return set()


def _audit_rows(con, action: str, limit: int | None = None):
    sql = ("SELECT trace_id, ts, header_snapshot, payload_ref FROM audit_log"
           " WHERE action=? ORDER BY ts, trace_id")
    if limit:
        sql += f" LIMIT {int(limit)}"
    return con.execute(sql, (action,)).fetchall()


def backfill_audit(db_path: str, *, cap_per_day: int = CAP_PER_DAY,
                   limit: int | None = None) -> dict:
    """只读 audit_log / memories，只写 adoption_events。返回回填过程统计（不读回事件表）。"""
    store.ensure_schema(db_path)
    con = sqlite3.connect(db_path)
    con.execute("PRAGMA busy_timeout=5000")
    try:
        mem = _memory_ids(con)
        searches = _audit_rows(con, "search", limit)
        drills = _audit_rows(con, "drilldown", limit)
        writes = [r for r in _audit_rows(con, "write", limit)]
    finally:
        con.close()

    st = {
        "rows": {"search": len(searches), "drilldown": len(drills), "write": len(writes),
                 "adopted": 0},
        "candidates": {"exposure": 0, "implicit_drilldown": 0, "implicit_adopted": 0},
        "inserted": {"exposure": 0, "implicit_drilldown": 0, "implicit_adopted": 0},
        "dropped_cap": 0,
        "dropped_cap_memories": 0,
        "missing": {"search_hits": 0, "search_ids": 0, "drilldown": 0, "adopted": 0,
                    "invalid_payload": 0, "distinct_ids": 0, "sample": []},
        "memories": len(mem),
        "cap_per_day": cap_per_day,
    }
    missing_ids: set[str] = set()
    search_missing: set[str] = set()

    def _drop(mid: str, kind: str) -> bool:
        """payload 里这个值算不算「已不在 memories」；返回 True 表示已丢弃。"""
        if mid in mem:
            return False
        if not _MEM_ID.match(mid):
            st["missing"]["invalid_payload"] += 1   # 根本不是 id（审计里混进来的文本）
            return True
        st["missing"][kind] += 1
        missing_ids.add(mid)
        if kind == "search_hits":
            search_missing.add(mid)
        return True

    # ---- L0 曝光：search → 每记忆每天最多 cap_per_day 轮 ----
    per_day: Counter = Counter()          # (memory_id, day) → 已记轮数
    capped_mem: set[str] = set()
    for trace, ts, hs, payload in searches:
        day = local_day(ts)
        keep = []
        for mid in _ids(payload):
            if _drop(mid, "search_hits"):
                continue
            key = (mid, day)
            if per_day[key] >= cap_per_day:
                st["dropped_cap"] += 1
                capped_mem.add(mid)
                continue
            per_day[key] += 1
            keep.append(mid)
        if keep:
            st["candidates"]["exposure"] += len(keep)
            st["inserted"]["exposure"] += store.record(
                db_path, keep, "exposure", source="audit_search", event_key=trace,
                turn_id=trace, evidence=_query(hs), created_at=ts)

    # ---- L1 隐式采纳：drilldown（真点开看原文）----
    for trace, ts, hs, payload in drills:
        mid = str(payload or "").strip()
        if not mid or _drop(mid, "drilldown"):
            continue
        st["candidates"]["implicit_drilldown"] += 1
        st["inserted"]["implicit_drilldown"] += store.record(
            db_path, [mid], "implicit", source="audit_drilldown", event_key=trace,
            turn_id=trace, evidence=_evidence_drilldown(hs), created_at=ts)

    # ---- L1 隐式采纳：write/adopted_heat（助手自报并已生效）----
    for trace, ts, hs, payload in writes:
        head = _json(hs, {})
        if head.get("kind") != "adopted_heat":
            continue
        st["rows"]["adopted"] += 1
        keep = []
        for mid in _ids(payload):
            if _drop(mid, "adopted"):
                continue
            keep.append(mid)
        if keep:
            st["candidates"]["implicit_adopted"] += len(keep)
            st["inserted"]["implicit_adopted"] += store.record(
                db_path, keep, "implicit", source="audit_adopted", event_key=trace,
                turn_id=trace, evidence=_evidence_adopted(hs), created_at=ts)

    st["missing"]["search_ids"] = len(search_missing)
    st["missing"]["distinct_ids"] = len(missing_ids)
    st["missing"]["sample"] = sorted(missing_ids)[:10]
    st["dropped_cap_memories"] = len(capped_mem)
    st["candidates"]["total"] = sum(v for k, v in st["candidates"].items()
                                    if k != "total")
    st["inserted"]["total"] = sum(v for k, v in st["inserted"].items() if k != "total")
    return st


# ---------------------------------------------------------------- 汇总 / 对照

def _top(con, sql, n=10) -> list[dict]:
    rows = con.execute(sql).fetchall()
    out = []
    for mid, cnt in rows[:n]:
        try:
            summary = con.execute("SELECT summary FROM memories WHERE memory_id=?",
                                  (mid,)).fetchone()
        except sqlite3.Error:
            summary = None
        out.append({"memory_id": mid, "events": cnt,
                    "summary": (summary[0] or "")[:60] if summary else ""})
    return out


def _mem_set(con, where: str) -> set[str]:
    return {r[0] for r in con.execute(
        f"SELECT DISTINCT memory_id FROM adoption_events WHERE {where}")}


def summarize(db_path: str, run: dict, *, cap_per_day: int) -> dict:
    """读回事件表，出「审计回填 vs 旧回填」对照。"""
    con = sqlite3.connect(db_path)
    try:
        q = lambda sql: con.execute(sql).fetchall()  # noqa: E731
        audit_where = "source IN ('audit_search','audit_drilldown','audit_adopted')"
        legacy_where = "source IN ('legacy_count','legacy_hit')"
        by_signal = dict(q("SELECT signal, COUNT(*) FROM adoption_events GROUP BY signal"))
        by_source = dict(q("SELECT source, COUNT(*) FROM adoption_events GROUP BY source"))
        audit_events = q(f"SELECT COUNT(*) FROM adoption_events WHERE {audit_where}")[0][0]
        legacy_events = q(f"SELECT COUNT(*) FROM adoption_events WHERE {legacy_where}")[0][0]

        exp_mem = _mem_set(con, "source='audit_search'")
        drill_mem = _mem_set(con, "source='audit_drilldown'")
        adopt_mem = _mem_set(con, "source='audit_adopted'")
        adopted_mem = drill_mem | adopt_mem             # L1 = 深挖 或 自报
        legacy_l0 = _mem_set(con, "source='legacy_hit'")
        legacy_l1 = _mem_set(con, "source='legacy_count'")

        report = {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "db": db_path,
            "cap_per_day": cap_per_day,
            "run": run,
            "events": {
                "audit_total": audit_events,
                "legacy_total": legacy_events,
                "all_total": sum(by_signal.values()),
                "by_signal": by_signal,
                "by_source": by_source,
                "audit_by_signal": dict(q(
                    "SELECT signal, COUNT(*) FROM adoption_events"
                    f" WHERE {audit_where} GROUP BY signal")),
            },
            "unique": {
                "exposure": {"memories": len(exp_mem)},
                "drilldown": {"memories": len(drill_mem)},
                "adopted_selfreport": {"memories": len(adopt_mem)},
                "adopted": {"memories": len(adopted_mem)},
                "legacy_exposure": {"memories": len(legacy_l0)},
                "legacy_adopted": {"memories": len(legacy_l1)},
            },
            "adoption_rate": {
                # 有 L1 的记忆 / 有曝光记忆（只看审计口径）
                "audit": round(len(adopted_mem) / len(exp_mem), 4) if exp_mem else 0.0,
                "legacy": round(len(legacy_l1) / len(legacy_l0), 4) if legacy_l0 else 0.0,
                "denominator": len(exp_mem),
                "numerator": len(adopted_mem),
            },
            "compare_legacy": {
                "audit_adds_exposure_only": sorted(exp_mem - legacy_l0)[:20],
                "audit_adds_exposure_count": len(exp_mem - legacy_l0),
                "legacy_exposure_only_count": len(legacy_l0 - exp_mem),
                "audit_adds_adopted_count": len(adopted_mem - legacy_l1),
                "audit_adds_adopted": sorted(adopted_mem - legacy_l1)[:20],
                "legacy_adopted_only_count": len(legacy_l1 - adopted_mem),
                "drilldown_not_in_legacy_count": len(drill_mem - legacy_l1),
                "memories_with_count": q(
                    "SELECT COUNT(*) FROM memories WHERE count>0")[0][0],
                "sum_count": q("SELECT COALESCE(SUM(count),0) FROM memories")[0][0],
            },
            "top": {
                "exposure": _top(con, "SELECT memory_id, COUNT(*) c FROM adoption_events"
                                       " WHERE source='audit_search' GROUP BY memory_id"
                                       " ORDER BY c DESC, memory_id"),
                "drilldown": _top(con, "SELECT memory_id, COUNT(*) c FROM adoption_events"
                                        " WHERE source='audit_drilldown' GROUP BY memory_id"
                                        " ORDER BY c DESC, memory_id"),
                "adopted": _top(con, "SELECT memory_id, COUNT(*) c FROM adoption_events"
                                      " WHERE source='audit_adopted' GROUP BY memory_id"
                                      " ORDER BY c DESC, memory_id"),
            },
            "coverage": {
                "memories_total": q("SELECT COUNT(*) FROM memories")[0][0],
                "memories_touched_by_audit": q(
                    "SELECT COUNT(DISTINCT memory_id) FROM adoption_events"
                    f" WHERE {audit_where}")[0][0],
            },
        }
        return report
    finally:
        con.close()


def _copy_snapshot(src: str, dst: str) -> None:
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.exists(dst):
        os.remove(dst)
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    d = sqlite3.connect(dst)
    try:
        s.backup(d)             # 在线备份，不锁源库
    finally:
        s.close()
        d.close()


def _is_prod(path: str) -> bool:
    p = os.path.normcase(os.path.abspath(path))
    prod = os.path.normcase(os.path.abspath(PROD_DB))
    return p == prod or p.startswith(os.path.dirname(prod) + os.sep)


def main() -> int:
    ap = argparse.ArgumentParser(
        description="audit_log → 采纳事件回填（默认对 1.6 库；只写 adoption_events）")
    ap.add_argument("--db", default=DEFAULT_DB, help="目标库（默认 1.6 运行时 1.6/data/index/header.db）")
    ap.add_argument("--out", default=OUT, help="统计 JSON 输出路径")
    ap.add_argument("--cap", type=int, default=CAP_PER_DAY, help="每记忆每天曝光轮数上限")
    ap.add_argument("--limit", type=int, default=0, help="只读前 N 行 audit（冒烟用，0=全部）")
    ap.add_argument("--legacy", action="store_true", help="顺带跑旧回填（count/last_hit）做对照")
    ap.add_argument("--copy-from", default="", metavar="SRC",
                    help="先把 SRC 复制到 --db 再回填（源库只读；不传=直接对 --db 跑）")
    args = ap.parse_args()

    db = os.path.abspath(args.db)
    if _is_prod(db):
        print(f"拒绝：--db 指向生产库（{db}）。1.6 回填只写 1.6 侧副本。", file=sys.stderr)
        return 2
    if not db.lower().startswith(os.path.abspath(BASE16).lower() + os.sep):
        print(f"拒绝：--db 不在 1.6 目录下（{db}）", file=sys.stderr)
        return 2
    if args.copy_from:
        src = os.path.abspath(args.copy_from)
        if _is_prod(src):
            print(f"拒绝：--copy-from 是生产库（{src}）", file=sys.stderr)
            return 2
        _copy_snapshot(src, db)
        print(f"已复制 {src} → {db}")

    store.ensure_schema(db)
    if args.legacy:
        print("旧回填（count/last_hit）：", store.backfill(db, days=30))

    run = backfill_audit(db, cap_per_day=max(1, args.cap),
                         limit=args.limit or None)
    print("回填过程：", json.dumps(run, ensure_ascii=False))

    report = summarize(db, run, cap_per_day=max(1, args.cap))
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"统计已写 → {args.out}")

    e, u = report["events"], report["unique"]
    print(f"\n事件：审计 {e['audit_total']} / 旧回填 {e['legacy_total']}"
          f" | 信号 {e['by_signal']}")
    print(f"唯一记忆：曝光 {u['exposure']['memories']} / 深挖 {u['drilldown']['memories']}"
          f" / 自报 {u['adopted_selfreport']['memories']} / 采纳合计 {u['adopted']['memories']}")
    print(f"采纳率（审计口径）：{report['adoption_rate']['audit']:.1%}")
    print(f"cap 丢弃 {run['dropped_cap']} 条曝光（涉及 {run['dropped_cap_memories']} 条记忆）"
          f"；missing {run['missing']}")
    print("本轮插入：", run["inserted"])
    print("深挖 top3：", [(x['memory_id'], x['events']) for x in report['top']['drilldown'][:3]])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
