"""B3 · 提炼批次 staging（1.4.4 / 2026-12-04，三项交付书 WP1.2.3）

**为什么要有它**
================
12-02 事故：回填 995 条，一次自动提炼冲掉 950 条（→45）。事故的直接原因是
「提炼批次边算边写」：`index_warm()` 把整批温层转成行之后**直接 executemany**，
中途任何一步失败（或进程被关），库里就留下**半批**新值和半批旧值，
而回填进去的数据能不能活下来，取决于"提炼时恰好带了什么值"。

本模块把「写」拆成三段，段与段之间可回滚：

    ① 落 staging 表（新表，不动 memories）→ ② 逐条按 extract_protocol.yaml 校验
    → ③ 一个事务整批 commit；失败整批 ROLLBACK

**三条纪律**
============
1. **不丢数据**：校验只拒「真的没法写」的行（缺 memory_id / summary 空 /
   载荷不能 JSON 序列化）；任务类型不认识、摘要超长只告警，**不整批否决**，
   否则一次任务类型改名就会把整条提炼链路冻住。
2. **不吃掉旁路失败**：FTS / 原文索引在 commit **之后**才更新，失败只记日志，
   绝不回滚已提交的记忆 —— 那两张表是可重建的派生索引。
3. **可回滚**：整张 staging 表是新增的，`DROP TABLE extract_staging` 即回到
   1.4.3 行为；`features.extract_staging=false` 则 `index_warm()` 完全不走本模块。

表结构见 `schema.sql`。
"""
from __future__ import annotations

import json
import sys
import uuid
from datetime import datetime, timedelta, timezone

from .sqlite_store import get_conn, rows_from_memories, upsert_rows

_DDL = """CREATE TABLE IF NOT EXISTS extract_staging (
    batch_id     TEXT NOT NULL,
    memory_id    TEXT NOT NULL,
    payload      TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'staged',
    error        TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL,
    PRIMARY KEY (batch_id, memory_id)
);
CREATE INDEX IF NOT EXISTS idx_staging_status ON extract_staging(status, created_at);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def ensure_table(conn=None) -> None:
    own = conn is None
    conn = conn or get_conn()
    try:
        conn.executescript(_DDL)
    finally:
        if own:
            conn.close()


# ---------- ① 校验 ----------

def validate_batch(memories: list[dict]) -> dict:
    """按 extract_protocol.yaml + B3 写入底线校验一批待写行。

    Returns: {"ok": bool, "rows": int, "errors": [...], "warnings": [...]}
        errors   —— 整批否决（实体缺失/摘要空/无法序列化）
        warnings —— 逐条修正后照写（超长截断、未知任务类型、泛词实体）
    """
    try:
        from services.B2_warm_extract import protocol as _proto
        proto = _proto.load_protocol()
    except Exception as error:  # noqa: BLE001 - 协议读不到就只做底线校验
        proto = {}
        print(f"[staging] 协议不可用，跳过协议校验: {error}", file=sys.stderr)

    try:
        from services.shared import task_types as _tt
        allowed_types = set(_tt.values()) or set()
    except Exception:  # noqa: BLE001
        allowed_types = set()

    fields = (proto or {}).get("fields") or {}
    summary_spec = fields.get("summary") or {}
    summary_max = summary_spec.get("max_chars") or 120
    required = [name for name, spec in fields.items() if spec.get("required")]

    errors: list[str] = []
    warnings: list[str] = []
    seen_ids: dict[str, int] = {}

    for idx, mem in enumerate(memories):
        tag = f"#{idx}"
        mid = str(mem.get("memory_id") or "").strip()
        if not mid:
            errors.append(f"{tag} 缺 memory_id")
        else:
            tag = f"#{idx}({mid[:12]})"
            if mid in seen_ids:
                errors.append(f"{tag} 与第 {seen_ids[mid]} 条 memory_id 重复")
            seen_ids[mid] = idx

        summary = str(mem.get("summary") or "").strip()
        if not summary:
            errors.append(f"{tag} summary 为空（没摘要的笔记不能算抓到了）")
        elif len(summary) > summary_max:
            # 与 protocol.validate 同口径：截到标点处，不砍半个词
            cut = summary[:summary_max]
            for sep in ("。", "；", "，", "、", " "):
                pos = cut.rfind(sep)
                if pos >= summary_max * 0.6:
                    cut = cut[:pos]
                    break
            mem["summary"] = cut
            warnings.append(f"{tag} summary 超 {summary_max} 字，已截断到 {len(cut)} 字")

        if required:
            missing = [f for f in required if f not in ("task_type", "summary") and
                       mem.get(f) in (None, "", [])]
            if missing:
                warnings.append(f"{tag} 缺协议字段 {missing}")

        tt = str(mem.get("task_type") or "").strip()
        if allowed_types and tt not in allowed_types:
            warnings.append(f"{tag} 任务类型「{tt or '(空)'}」不在 task_types.yaml，原样保留")

        ents = mem.get("core_entities")
        if ents is None:
            mem["core_entities"] = []
        elif not isinstance(ents, list):
            errors.append(f"{tag} core_entities 不是数组：{type(ents).__name__}")

        rels = mem.get("relations")
        if rels is not None and not isinstance(rels, list):
            errors.append(f"{tag} relations 不是数组：{type(rels).__name__}")

        try:
            json.dumps(mem, ensure_ascii=False, default=str)
        except Exception as error:  # noqa: BLE001
            errors.append(f"{tag} 载荷不能序列化：{error}")

    return {"ok": not errors, "rows": len(memories),
            "errors": errors[:50], "warnings": warnings[:50]}


# ---------- ② 落 staging ----------

def stage_batch(memories: list[dict], batch_id: str | None = None) -> dict:
    """把待写行落到 staging 表（不碰 memories）。返回批次报告。"""
    ensure_table()
    batch_id = batch_id or uuid.uuid4().hex[:16]
    report = validate_batch(list(memories))
    report["batch_id"] = batch_id
    if not report["ok"]:
        # 校验失败：整批不落，直接报错（调用方据此决定是否继续/告警）
        report["staged"] = 0
        return report

    rows = rows_from_memories(memories)
    now = _now_iso()
    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.executemany(
            "INSERT OR REPLACE INTO extract_staging"
            "(batch_id, memory_id, payload, status, error, created_at) "
            "VALUES(?,?,?, 'staged', '', ?)",
            [(batch_id, r[0], json.dumps(list(r), ensure_ascii=False), now) for r in rows])
        conn.execute("COMMIT")
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:  # noqa: BLE001
            pass
        raise
    finally:
        conn.close()
    report["staged"] = len(rows)
    return report


# ---------- ③ 整批 commit / rollback ----------

def _post_commit_side_indexes(memory_ids: list[str]) -> dict:
    """FTS / 原文索引在 commit 之后补；失败只记账，不回滚已提交的记忆。"""
    out = {}
    try:
        from . import fts_upsert_ids
        fts_upsert_ids(memory_ids)
        out["fts"] = len(memory_ids)
    except Exception as error:  # noqa: BLE001
        out["fts"] = f"failed: {type(error).__name__}: {error}"
    try:
        from . import raw_upsert_ids
        raw_upsert_ids(memory_ids)
        out["raw"] = len(memory_ids)
    except Exception as error:  # noqa: BLE001
        out["raw"] = f"failed: {type(error).__name__}: {error}"
    return out


def commit_batch(batch_id: str) -> dict:
    """把一批 staging 行一次性写进 memories；中途失败整批回滚。

    Returns: {"batch_id","ok","written","error","side"}
    """
    ensure_table()
    conn = get_conn()
    try:
        staged = conn.execute(
            "SELECT memory_id, payload FROM extract_staging "
            "WHERE batch_id=? AND status='staged' ORDER BY memory_id",
            (batch_id,)).fetchall()
    finally:
        conn.close()
    if not staged:
        return {"batch_id": batch_id, "ok": False, "written": 0,
                "error": "没有待提交的 staging 行（批次不存在或已提交）"}

    rows = [json.loads(r["payload"]) for r in staged]
    ids = [r[0] for r in rows]
    side: dict = {}
    conn = get_conn()
    try:
        try:
            conn.execute("BEGIN IMMEDIATE")
            upsert_rows(rows, conn=conn)                 # 只写 memories，事务内
            conn.execute("UPDATE extract_staging SET status='committed' "
                         "WHERE batch_id=? AND status='staged'", (batch_id,))
            conn.execute("COMMIT")
        except Exception as error:                        # noqa: BLE001
            try:
                conn.execute("ROLLBACK")
            except Exception:                             # noqa: BLE001
                pass
            # 失败证据单独落：不覆盖原 staging 行，只把状态改成 failed
            conn.execute("UPDATE extract_staging SET status='failed', error=? "
                         "WHERE batch_id=?", (f"{type(error).__name__}: {error}"[:500], batch_id))
            return {"batch_id": batch_id, "ok": False, "written": 0,
                    "error": f"{type(error).__name__}: {error}", "side": side}
    finally:
        conn.close()

    side = _post_commit_side_indexes(ids)
    try:
        from services.B3_header_engine.sqlite_store import write_epoch
        del write_epoch  # 仅确认可导入；写入计数在 upsert_rows 路径外不重复加
    except Exception:  # noqa: BLE001
        pass
    return {"batch_id": batch_id, "ok": True, "written": len(rows),
            "error": "", "side": side}


def rollback_batch(batch_id: str) -> int:
    """清掉一个批次的 staging 行（数据未进 memories 时用）。返回删除行数。"""
    ensure_table()
    conn = get_conn()
    try:
        cur = conn.execute("DELETE FROM extract_staging WHERE batch_id=?", (batch_id,))
        return cur.rowcount or 0
    finally:
        conn.close()


def apply_batch(memories: list[dict], batch_id: str | None = None) -> dict:
    """stage → validate → commit 一条龙（`index_warm()` 的开关入口）。"""
    report = stage_batch(memories, batch_id=batch_id)
    if not report.get("ok"):
        return {"ok": False, "batch_id": report.get("batch_id"),
                "staged": 0, "written": 0,
                "error": "校验未过，整批未写入：" + "; ".join(report.get("errors") or [])[:400],
                "warnings": report.get("warnings") or []}
    commit = commit_batch(report["batch_id"])
    commit["warnings"] = report.get("warnings") or []
    commit["staged"] = report.get("staged", 0)
    return commit


# ---------- 运维 ----------

def cleanup(days: int = 7) -> int:
    """清掉 N 天前的 staging 行（committed/failed 都清；staged 不动）。"""
    ensure_table()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=max(0, days))).isoformat()
    conn = get_conn()
    try:
        cur = conn.execute(
            "DELETE FROM extract_staging WHERE status IN ('committed','failed') AND created_at < ?",
            (cutoff,))
        return cur.rowcount or 0
    finally:
        conn.close()


def batch_status(batch_id: str = "") -> dict:
    """批次统计（诊断/验收用）。batch_id 为空则按状态汇总全部。"""
    ensure_table()
    conn = get_conn()
    try:
        if batch_id:
            rows = conn.execute(
                "SELECT status, COUNT(*) FROM extract_staging WHERE batch_id=? GROUP BY status",
                (batch_id,)).fetchall()
            return {"batch_id": batch_id, "counts": {r[0]: r[1] for r in rows}}
        rows = conn.execute(
            "SELECT status, COUNT(*) FROM extract_staging GROUP BY status").fetchall()
        return {"counts": {r[0]: r[1] for r in rows}}
    finally:
        conn.close()
