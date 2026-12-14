# -*- coding: utf-8 -*-
"""W6 桥端到端自检：起 8791（开关开/关各一轮）→ 搜索/深挖/反馈 → 事件对账。

跑法（桥必须已经起来 —— 用 boot.ps1，开关由环境变量控制）：

    # 开关关（默认）：期望 adoption_events 0 行、工具照常
    powershell -ExecutionPolicy Bypass -File runtime\\boot.ps1 -Reseed
    python -X utf8 code\\v2\\services\\C3_adoption\\test_bridge_e2e.py --mode off

    # 开关开：停桥 → $env:LIBMEM_ADOPTION_CAPTURE=1 → boot.ps1 -Reseed → 再跑
    python -X utf8 code\\v2\\services\\C3_adoption\\test_bridge_e2e.py --mode on

纪律：只读/写 1.6 自己的 `1.6/data/index/header.db`；不碰生产、不碰 git。
`memory_adoption` 是**显式写**（不受开关限制），所以只在 --mode on 里调，
否则「开关关 → 0 行」会被自己的测试污染。
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import urllib.error
import urllib.request
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))          # <1.6>/code/v2/services/C3_adoption
CODE_V2 = os.path.dirname(os.path.dirname(HERE))            # <1.6>/code/v2
BASE16 = os.path.dirname(os.path.dirname(CODE_V2))          # <1.6>
OUT_DIR = os.path.join(BASE16, "out")

PASS = 0
FAILS: list[str] = []


def ok(name: str, cond: bool, detail: str = "") -> None:
    global PASS
    if cond:
        PASS += 1
        print(f"OK {name}" + (f"  [{detail}]" if detail else ""))
    else:
        FAILS.append(name)
        print(f"FAIL {name} {detail}")
        raise SystemExit(1)


def post(host: str, port: int, name: str, args: dict, timeout: int = 300):
    body = json.dumps({"name": name, "args": args}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"http://{host}:{port}/tool", data=body,
        headers={"Content-Type": "application/json; charset=utf-8"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:                   # 4xx/5xx 也要拿到 JSON
        return exc.code, json.loads(exc.read().decode("utf-8"))


def get_json(host: str, port: int, path: str):
    with urllib.request.urlopen(f"http://{host}:{port}{path}", timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def ro(db: str):
    con = sqlite3.connect("file:" + db.replace("\\", "/") + "?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def one(con, sql: str, args=()):
    row = con.execute(sql, args).fetchone()
    return row[0] if row else None


def rows(con, sql: str, args=()):
    return con.execute(sql, args).fetchall()


def today() -> str:
    return datetime.now().date().isoformat()


def exposure_state(con, session: str):
    """搜索前的曝光状态：`(当日每记忆已记条数, 当日本会话已记过的 id 集合)`。"""
    day = today()
    used = {r["memory_id"]: int(r["n"]) for r in rows(
        con, "SELECT memory_id, COUNT(*) n FROM adoption_events"
             " WHERE signal='exposure' AND substr(created_at,1,10)=? GROUP BY memory_id",
        (day,))}
    same = {r["memory_id"] for r in rows(
        con, "SELECT DISTINCT memory_id FROM adoption_events"
             " WHERE signal='exposure' AND substr(created_at,1,10)=?"
             "   AND COALESCE(session_id,'')=?",
        (day, session))}
    return used, same


def exposure_expected(state, ids: list) -> list:
    """按 store 的去重规则算：同一会话同一天不重复；每条每天最多 3 次。"""
    used, same = state
    return [m for m in dict.fromkeys(ids) if used.get(m, 0) < 3 and m not in same]


def drill_candidate(con, limit: int = 40) -> str:
    """挑一条 `content_path` 真实存在的记忆（深挖能 located=True 才有 0.3 事件）。"""
    for row in rows(con, "SELECT memory_id, content_path FROM memories"
                         " WHERE content_path IS NOT NULL AND content_path<>''"
                         " LIMIT ?", (limit,)):
        cp = str(row["content_path"] or "")
        if cp and os.path.exists(cp):
            return str(row["memory_id"])
    return ""


def main() -> int:
    ap = argparse.ArgumentParser(description="W6 桥端到端自检")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8791)
    ap.add_argument("--mode", choices=("on", "off"), default="off")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    health = get_json(args.host, args.port, "/health")
    ok("桥已就绪", health.get("status") == "ok", str(health.get("version")))
    ok("工具数 = 38", int(health.get("toolCount") or 0) == 38, str(health.get("toolCount")))
    tools = set(health.get("tools") or [])
    ok("工具名单含 memory_adoption / adoption_stats",
       {"memory_adoption", "adoption_stats"} <= tools)
    # 2026-12-11 知识库三合一：旧注册名必须消失，三个合并入口必须在列。
    old_kb = {"knowledge_stats", "knowledge_read", "knowledge_reindex"}
    ok("知识库旧注册名已撤（stats/read/reindex）", not (old_kb & tools),
       str(sorted(old_kb & tools)))
    ok("知识库三合一入口在列（docs/retrieve/rebuild）",
       {"knowledge_docs", "knowledge_retrieve", "knowledge_rebuild"} <= tools)
    want_capture = args.mode == "on"
    ok(f"开关状态与 --mode {args.mode} 一致",
       bool(health.get("adoptionCapture")) == want_capture,
       f"health={health.get('adoptionCapture')}")

    data_root = (health.get("paths") or {}).get("dataRoot") or ""
    db = os.path.join(data_root, "index", "header.db")
    ok("数据根是 1.6 副本（不是生产 v2）",
       os.path.abspath(data_root).lower().startswith(os.path.abspath(BASE16).lower()),
       data_root)
    ok("header.db 存在", os.path.exists(db), db)

    con = ro(db)
    try:
        has_table = one(con, "SELECT COUNT(*) FROM sqlite_master"
                            " WHERE type='table' AND name='adoption_events'") == 1
        ok("adoption_events 表已建（桥启动 ensure_schema）", has_table)
        before = int(one(con, "SELECT COUNT(*) FROM adoption_events") or 0)
        if args.mode == "off":
            ok("开关关：开跑前 adoption_events 0 行", before == 0, str(before))

        # ---- 1) memory_search → exposure ----
        # 先拍下搜索前的曝光状态（写后算「应新增」会把本轮自己算进去）
        exp_state = exposure_state(con, "w6-e2e-s1") if args.mode == "on" else ({}, set())
        st, resp = post(args.host, args.port, "memory_search", {
            "query": "书房", "top_k": 5, "snippet_items": 0, "apply_heat": False,
            "session_id": "w6-e2e-s1"})
        ok("memory_search 调用成功", st == 200 and resp.get("ok"), str(resp.get("error")))
        items = (resp.get("result") or {}).get("items") or []
        ok("memory_search 返回条目", len(items) > 0, f"{len(items)} 条")
        ids = [str(it.get("memory_id")) for it in items if it.get("memory_id")]
        exp1 = exposure_expected(exp_state, ids) if args.mode == "on" else []
        after1 = int(one(con, "SELECT COUNT(*) FROM adoption_events") or 0)
        if args.mode == "on":
            ok("搜索 → exposure 事件数对账", after1 - before == len(exp1),
               f"new={after1 - before} expected={len(exp1)} ids={len(ids)}")
        else:
            ok("开关关：搜索不写事件", after1 == before, f"{before}->{after1}")

        # ---- 2) 同会话再搜一次 → 不重复 ----
        st, resp2 = post(args.host, args.port, "memory_search", {
            "query": "书房", "top_k": 5, "snippet_items": 0, "apply_heat": False,
            "session_id": "w6-e2e-s1"})
        ok("重复搜索调用成功", st == 200 and resp2.get("ok"))
        after2 = int(one(con, "SELECT COUNT(*) FROM adoption_events") or 0)
        ok("同会话同日曝光去重（第二次新增 0）", after2 == after1, f"{after1}->{after2}")

        # ---- 3) memory_drilldown → implicit 0.3 ----
        mid = drill_candidate(con)
        ok("找到可深挖（content_path 存在）的记忆", bool(mid), mid)
        st, dresp = post(args.host, args.port, "memory_drilldown", {
            "memory_id": mid, "depth": "L3", "max_tokens": 800})
        dres = (dresp.get("result") or {}) if dresp.get("ok") else {}
        ok("memory_drilldown 定位到原文", st == 200 and bool(dres.get("located")),
           str(dres.get("error") or dres.get("note") or ""))
        if args.mode == "on":
            got = rows(con, "SELECT weight, source FROM adoption_events"
                            " WHERE memory_id=? AND signal='implicit'", (mid,))
            ok("深挖 → implicit 0.3（source=drilldown）",
               len(got) == 1 and abs(float(got[0]["weight"]) - 0.3) < 1e-9
               and got[0]["source"] == "drilldown", str([dict(r) for r in got]))
        else:
            after_d = int(one(con, "SELECT COUNT(*) FROM adoption_events") or 0)
            ok("开关关：深挖不写事件", after_d == after2, f"{after2}->{after_d}")

        # ---- 4) memory_feedback → implicit 1.0 ----
        fb_ids = [i for i in ids if i != mid][:2]
        ok("反馈样本 ≥1 条", bool(fb_ids), str(fb_ids))
        st, fresp = post(args.host, args.port, "memory_feedback", {"memory_ids": fb_ids})
        fresult = fresp.get("result") or {}
        applied = int(fresult.get("applied") or 0)
        ok("memory_feedback 应用成功", st == 200 and applied == len(fb_ids),
           f"applied={applied}")
        if args.mode == "on":
            got = rows(con, "SELECT weight, source FROM adoption_events"
                            " WHERE signal='implicit' AND source='feedback_tool'")
            ok("反馈 → implicit 1.0（source=feedback_tool，仅 applied 的 id）",
               len(got) == applied and all(abs(float(r["weight"]) - 1.0) < 1e-9 for r in got),
               str([dict(r) for r in got]))
        else:
            after_f = int(one(con, "SELECT COUNT(*) FROM adoption_events") or 0)
            ok("开关关：反馈不写事件", after_f == after2, f"{after2}->{after_f}")

        # ---- 5) 曝光每日上限：同一条每天最多 3 次（换 3 个会话再搜）----
        if args.mode == "on":
            for k in range(3):
                post(args.host, args.port, "memory_search", {
                    "query": "书房", "top_k": 5, "snippet_items": 0, "apply_heat": False,
                    "session_id": f"w6-e2e-cap{k}"})
            cap_rows = rows(con,
                "SELECT memory_id, COUNT(*) n FROM adoption_events"
                " WHERE signal='exposure' AND substr(created_at,1,10)=?"
                " GROUP BY memory_id ORDER BY n DESC", (today(),))
            mx = int(cap_rows[0]["n"]) if cap_rows else 0
            cap2 = int(one(con,
                "SELECT COUNT(*) FROM adoption_events"
                " WHERE signal='exposure' AND session_id='w6-e2e-cap2'") or 0)
            ok("曝光每日上限：单条最多 3 次", mx <= 3, f"max={mx}")
            ok("曝光上限生效：第 4 个会话不再新增（cap2 会话 0 条）",
               mx == 3 and cap2 == 0, f"max={mx} cap2_session={cap2}")

        # ---- 6) 工具显式写（只在开关开这轮测；关时调用会污染 0 行断言）----
        if args.mode == "on":
            st, eresp = post(args.host, args.port, "memory_adoption", {
                "memory_ids": [ids[0]], "signal": "explicit",
                "session_id": "w6-e2e-s1", "evidence": "E2E：对，就是这个",
                "source": "e2e"})
            eres = eresp.get("result") or {}
            ok("memory_adoption(explicit) 写入 1 条", st == 200 and eres.get("inserted") == 1,
               str(eres))
            ok("explicit 权重 3.0", abs(float(eres.get("weight") or 0) - 3.0) < 1e-9, str(eres))
            st, eresp2 = post(args.host, args.port, "memory_adoption", {
                "memory_ids": [ids[0]], "signal": "explicit",
                "session_id": "w6-e2e-s1", "evidence": "E2E 重复", "source": "e2e"})
            ok("同天同条同信号幂等（第二次 inserted=0）",
               ((eresp2.get("result") or {}).get("inserted") == 0), str(eresp2.get("result")))
            st, rresp = post(args.host, args.port, "memory_adoption", {
                "memory_ids": [ids[-1]], "signal": "reject", "session_id": "w6-e2e-s1",
                "evidence": "E2E：不对，记错了", "source": "e2e"})
            rres = rresp.get("result") or {}
            ok("memory_adoption(reject) 写入 1 条、权重 -3.0",
               st == 200 and rres.get("inserted") == 1
               and abs(float(rres.get("weight") or 0) + 3.0) < 1e-9, str(rres))
            st, bad = post(args.host, args.port, "memory_adoption", {
                "memory_ids": [ids[0]], "signal": "bogus"})
            ok("非法信号被拒（400，不写）",
               st == 400 and not bad.get("ok"), f"status={st} body={bad}")

        # ---- 7) adoption_stats 数字对账 ----
        st, sresp = post(args.host, args.port, "adoption_stats", {})
        stats = sresp.get("result") or {}
        ok("adoption_stats 调用成功", st == 200 and stats.get("ok") is not False, str(st))
        sig = {str(r["signal"]): int(r["n"]) for r in rows(
            con, "SELECT signal, COUNT(*) n FROM adoption_events GROUP BY signal")}
        src = {str(r["source"]): int(r["n"]) for r in rows(
            con, "SELECT source, COUNT(*) n FROM adoption_events GROUP BY source")}
        total = int(one(con, "SELECT COUNT(*) FROM adoption_events") or 0)
        exp_mem = int(one(con, "SELECT COUNT(DISTINCT memory_id) FROM adoption_events"
                               " WHERE signal='exposure'") or 0)
        adopted_mem = int(one(con, "SELECT COUNT(DISTINCT memory_id) FROM adoption_events"
                                   " WHERE signal IN ('implicit','explicit')") or 0)
        rejected_mem = int(one(con, "SELECT COUNT(DISTINCT memory_id) FROM adoption_events"
                                    " WHERE signal='reject'") or 0)
        want_rate = round(adopted_mem / exp_mem, 4) if exp_mem else 0.0
        ok("stats.events 与 SQL 对账", int(stats.get("events") or 0) == total,
           f"{stats.get('events')} vs {total}")
        ok("stats.by_signal 与 SQL 对账", (stats.get("by_signal") or {}) == sig,
           str(stats.get("by_signal")))
        ok("stats.by_source 与 SQL 对账", (stats.get("by_source") or {}) == src,
           str(stats.get("by_source")))
        ok("stats 曝光/采纳/否决记忆数与 SQL 对账",
           (int(stats.get("exposure_memories") or 0), int(stats.get("adopted_memories") or 0),
            int(stats.get("rejected_memories") or 0)) == (exp_mem, adopted_mem, rejected_mem),
           str((stats.get("exposure_memories"), stats.get("adopted_memories"),
                stats.get("rejected_memories"))))
        ok("stats.adoption_rate 与 SQL 对账",
           abs(float(stats.get("adoption_rate") or 0.0) - want_rate) < 1e-9,
           f"{stats.get('adoption_rate')} vs {want_rate}")
        ok("stats.top_adopted / top_rejected / daily 字段齐全",
           isinstance(stats.get("top_adopted"), list)
           and isinstance(stats.get("top_rejected"), list)
           and isinstance(stats.get("daily"), list))

        if args.mode == "off":
            ok("开关关：整轮结束 adoption_events 仍 0 行", total == 0, str(total))
            ok("开关关：by_signal 为空", (stats.get("by_signal") or {}) == {},
               str(stats.get("by_signal")))
        else:
            ok("四类信号齐全（exposure/implicit/explicit/reject）",
               {"exposure", "implicit", "explicit", "reject"} <= set(sig), str(sig))

        after = int(one(con, "SELECT COUNT(*) FROM adoption_events") or 0)
        report = {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "port": args.port, "mode": args.mode, "db": db,
            "events_before": before, "events_after": after,
            "by_signal": sig, "by_source": src,
            "search_ids": ids, "drilldown_id": mid, "feedback_ids": fb_ids,
            "checks": PASS,
        }
        out = args.out or os.path.join(OUT_DIR, f"w6-e2e-{args.mode}.json")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=1)
        print(f"\nW6 桥端到端（开关 {args.mode}）：{PASS} 项全过（事件 {before} → {after}）")
        print(f"报告：{out}")
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
