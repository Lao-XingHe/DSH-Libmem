# -*- coding: utf-8 -*-
"""B8 · 沿革（succession）—— 2026-11-03，让"现在是多少"能答出来

**为什么必须做它**
================
库里最早的形态是"很多条各说各话"：问「记忆库现在有多少条」，会同时返回 267、902、
774 这些历史数字，**没有一条知道自己过期了**。那是 RAG 的行为，不是记忆的行为。

**沿革 = 给每条挂上「有效期」**
============================
::

    valid_from    从什么日期起这句话是对的
    valid_to      到哪天为止它还成立（被后一条推翻那天）
    superseded_by 被谁推翻
    is_current    现在是否仍有效（每个作品只该有一条为真）

**刻意的保守：只在"看得出被改写"时才连边**
======================================
链错比不连更糟 —— 连错一条，"现在的状态"就永远答错。所以只认两种明确信号：
  1. 摘要里出现**版本号**（`v1.2` / `V1.3.4` / `第 3 版`）；
  2. 摘要里出现**改写动词**（改成 / 改为 / 上调 / 下调 / 替换为 / 现在用）。
其余保持 `is_current=True`、`superseded_by=NULL` —— 宁可不连。
"""
from __future__ import annotations

import datetime
import json
import re

__all__ = ["build", "state", "stats", "ensure_table"]

_VERSION = re.compile(r"(?:^|[^a-z])(v|V)\d+(?:\.\d+){0,3}|第[一二三四五六七八九十\d]+版|版本号")
_REWRITE = ("改成", "改为", "上调", "下调", "替换为", "现在用", "已改为", "调整为", "更新为")


def _ensure(conn) -> None:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS succession (
          memory_id    TEXT PRIMARY KEY,
          work         TEXT NOT NULL,      -- 作品键（暂用该条的主主题词）
          valid_from   TEXT,
          valid_to     TEXT,
          superseded_by TEXT,
          is_current   INTEGER DEFAULT 1,
          built_at     TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_succ_work ON succession(work);
    """)


def _work_of(terms_json: str) -> str:
    try:
        ts = json.loads(terms_json or "[]")
        return (ts[0] if ts else "") or ""
    except Exception:
        return ""


def build(dry_run: bool = True) -> dict:
    """算沿革。`dry_run=True` 只统计不写。"""
    from services.B3_header_engine.sqlite_store import get_conn

    conn = get_conn()
    try:
        _ensure(conn)
        rows = list(conn.execute(
            "SELECT d.item_id, d.terms, m.summary, m.source_date "
            "FROM descriptions d JOIN memories m ON m.memory_id = d.item_id "
            "ORDER BY m.source_date, d.item_id"))
        by_work: dict[str, list] = {}
        for iid, terms, summary, sdate in rows:
            w = _work_of(terms)
            if not w:
                continue
            by_work.setdefault(w, []).append(
                {"id": iid, "summary": summary or "", "date": sdate or ""})

        chains, versions = 0, 0
        plan = []
        for work, items in by_work.items():
            if len(items) < 2:
                continue
            marked = [x for x in items
                      if _VERSION.search(x["summary"]) or any(v in x["summary"] for v in _REWRITE)]
            versions += len(marked)
            if len(marked) < 2:
                continue
            chains += 1
            marked.sort(key=lambda x: (x["date"], x["id"]))
            for i, cur in enumerate(marked):
                nxt = marked[i + 1] if i + 1 < len(marked) else None
                plan.append({
                    "id": cur["id"], "work": work,
                    "valid_from": cur["date"],
                    "valid_to": (nxt["date"] if nxt else None),
                    "superseded_by": (nxt["id"] if nxt else None),
                    "is_current": 0 if nxt else 1,
                })

        out = {"dry_run": dry_run, "works": len(by_work), "versioned": versions,
               "chains": chains, "rows": len(plan)}
        if dry_run:
            out["sample"] = [{"work": p["work"], "from": p["valid_from"],
                              "to": p["valid_to"]} for p in plan[:5]]
            return out

        now = datetime.datetime.now().isoformat(timespec="seconds")
        conn.execute("BEGIN")
        conn.execute("DELETE FROM succession")
        # 所有条目先落一行（默认 current、无前驱）—— 这样 state() 永远有东西可查
        conn.executemany(
            "INSERT OR REPLACE INTO succession(memory_id, work, valid_from, valid_to, "
            "superseded_by, is_current, built_at) VALUES(?,?,?,?,?,?,?)",
            [(iid, _work_of(terms), sdate, None, None, 1, now)
             for iid, terms, _s, sdate in rows if _work_of(terms)])
        for p in plan:
            conn.execute(
                "UPDATE succession SET valid_to=?, superseded_by=?, is_current=? "
                "WHERE memory_id=?",
                (p["valid_to"], p["superseded_by"], p["is_current"], p["id"]))

        # ★ 2026-11-03 修：**一个作品只能有一条 current**。
        #   第一版只把"带版本号/改写动词"的那些收进链，于是同一作品下
        #   没被收进链的条目仍然是 is_current=1 —— 实测「自动记录」出现两条"至今"。
        #   现在的规则：同一作品键下，只有**日期最新**的那条为 current；
        #   其余置 0，但 valid_to 留空（没有明确的推翻日期，不编造）。
        latest: dict[str, tuple] = {}
        for mid, w, vf in conn.execute(
                "SELECT memory_id, work, COALESCE(valid_from,'') FROM succession"):
            cur = latest.get(w)
            if cur is None or (vf, mid) > cur:
                latest[w] = (vf, mid)
        keep = {v[1] for v in latest.values()}
        all_ids = [r[0] for r in conn.execute("SELECT memory_id FROM succession")]
        stale = [(m,) for m in all_ids if m not in keep]
        if stale:
            conn.executemany(
                "UPDATE succession SET is_current=0 WHERE memory_id=?", stale)
        conn.execute("COMMIT")
        out["written"] = conn.execute("SELECT COUNT(*) FROM succession").fetchone()[0]
        return out
    finally:
        conn.close()


def _resolve_work(conn, q: str) -> tuple:
    """把**用户的一句话**解析成沿革表里的作品键。

    ★ 2026-11-04【A6 修复】这是沿革唯一真正的缺口：
      `memory_state` 只吃作品键，而评测题问的是自然语言
      （「重排池现在设成多少」），中间没人做转换 → A6 8 题只对 3 题。
      三级解析，逐级放宽，并把**怎么解析出来的**回报给调用方：
        1. 精确命中；
        2. 子串命中（用户给的是别名/简称）；
        3. **先检索**，从命中记忆的 `descriptions.terms` 与 `core_entities`
           里取候选词，再回头做 1/2 —— 这一步让自然语言能落地。
    """
    if not q:
        return "", ""
    hit = conn.execute("SELECT work FROM succession WHERE work=? LIMIT 1", (q,)).fetchone()
    if hit:
        return hit[0], "exact"
    hit = conn.execute(
        "SELECT work FROM succession WHERE work LIKE ? "
        "ORDER BY LENGTH(work) LIMIT 1", ("%" + q + "%",)).fetchone()
    if hit:
        return hit[0], "substring"

    # ★ 2.5 级：**反向包含** —— 用户的话里直接出现了某个作品键。
    #   这一条最关键：「自动记录现在是怎么触发的」里就写着 `自动记录`，
    #   比任何检索都准。上一版没这一步，于是被检索带偏到了「记忆」。
    hit = conn.execute(
        "SELECT work FROM succession WHERE ? LIKE '%' || work || '%' "
        "ORDER BY LENGTH(work) DESC LIMIT 1", (q,)).fetchone()
    if hit:
        return hit[0], "in_query"

    # 第三级：检索 → 候选词 → 再匹配
    try:
        from services.B4_dual_gate_retrieval import retrieve
        res = retrieve(q, max_items=5, apply_heat=False)
    except Exception:  # noqa: BLE001 - 检索不可用就到此为止
        return "", ""
    cands = []
    for it in res.get("items") or []:
        mid = it.get("memory_id")
        for e in (it.get("header") or {}).get("core_entities") or []:
            cands.append(e)
        if mid:
            try:
                r = conn.execute("SELECT terms FROM descriptions WHERE item_id=?",
                                 (mid,)).fetchone()
                if r and r[0]:
                    cands.extend(json.loads(r[0]))
            except Exception:  # noqa: BLE001
                pass
    seen = set()
    for cand in cands:
        cand = (cand or "").strip()
        if not cand or cand in seen or len(cand) > 30:
            continue
        seen.add(cand)
        hit = conn.execute(
            "SELECT work FROM succession WHERE work=? OR work LIKE ? "
            "ORDER BY LENGTH(work) LIMIT 1", (cand, "%" + cand + "%")).fetchone()
        if hit:
            return hit[0], "resolved_from_query:" + cand
    return "", ""


def state(work: str, limit: int = 20) -> dict:
    """**这个作品现在的状态**：当前有效的那条 + 沿革 + 证据。

    这是"信息管理中心"该出的东西 —— 不是一堆清单，是一句话的现状加它怎么来的。

    `work` 可以是**自然语言**（「重排池现在设成多少」），内部会解析成作品键，
    并在返回的 `resolved_by` 里说明是怎么解析出来的（exact / substring / 检索）。
    """
    from services.B3_header_engine.sqlite_store import get_conn
    work = (work or "").strip()
    if not work:
        return {"ok": False, "error": "work 不能为空"}
    conn = get_conn()
    try:
        _ensure(conn)
        key, how = _resolve_work(conn, work)
        if not key:
            return {"ok": True, "work": work, "found": False, "asked": work,
                    "hint": "沿革表里没有对得上的作品键。可以先用 collocate / library 确认真名。"}
        rows = list(conn.execute(
            "SELECT s.memory_id, s.work, s.valid_from, s.valid_to, s.superseded_by, "
            "s.is_current, m.summary, m.task_type, m.heat, m.has_l3 "
            "FROM succession s JOIN memories m ON m.memory_id = s.memory_id "
            "WHERE s.work = ? ORDER BY s.valid_from DESC LIMIT ?", (key, int(limit))))

        items = [{
            "memory_id": r[0], "valid_from": r[2] or "", "valid_to": r[3] or "",
            "superseded_by": r[4] or "", "is_current": bool(r[5]),
            "summary": r[6] or "", "task_type": r[7] or "",
            "heat": round(float(r[8] or 0), 2), "has_l3": int(r[9] or 0),
        } for r in rows]
        current = next((x for x in items if x["is_current"]), None)
        # 整个 work 都被取代了（没有 current）：从最新一条起跟随链，别直接返回 None
        if current is None and items:
            current = items[0]

        # ★ 2026-11-05：**跨作品跟随**。
        #   作品键取的是 terms[0]，同一件事会被拆到不同 work
        #   （开源协议 → 开源协议 / apache-2.0 / polyform 三个键）。
        #   于是「开源协议」这个键的 current 可能是一条已被别的键取代的旧记录，
        #   直接交出去就是答错「现在是什么」。
        #   这里沿 superseded_by 走到链尾，把**真正生效的那条**作为 current 返回，
        #   并附 `superseded_chain` 说明跳了几跳。最多 5 跳，防环。
        hop_chain = []
        seen_hops = {current["memory_id"]} if current else set()
        while current and (current.get("superseded_by") or "").strip():
            nxt_id = current["superseded_by"].strip()
            if nxt_id in seen_hops or len(hop_chain) >= 5:
                break
            row = conn.execute(
                "SELECT s.memory_id, s.work, s.valid_from, s.valid_to, s.superseded_by, "
                "s.is_current, m.summary, m.task_type, m.heat, m.has_l3 "
                "FROM succession s JOIN memories m ON m.memory_id = s.memory_id "
                "WHERE s.memory_id = ?", (nxt_id,)).fetchone()
            if not row:
                break
            hop_chain.append({"from": current["memory_id"], "to": nxt_id,
                              "to_work": row[1]})
            seen_hops.add(nxt_id)
            current = {
                "memory_id": row[0], "work": row[1], "valid_from": row[2] or "",
                "valid_to": row[3] or "", "superseded_by": row[4] or "",
                "is_current": bool(row[5]), "summary": row[6] or "",
                "task_type": row[7] or "", "heat": round(float(row[8] or 0), 2),
                "has_l3": int(row[9] or 0), "via_supersession": True,
            }

        # 诚实标注：被降级但**没有明确继承者**的条目（同一作品键下只是更早的，
        # 不代表它说的东西错了）。不标出来，"历史"会被误读成"已被推翻"。
        uncertain = [x["memory_id"] for x in items
                     if not x["is_current"] and not x["superseded_by"]]
        return {"ok": True, "work": rows[0][1], "asked": work, "resolved_by": how,
                "found": True, "current": current, "history": items,
                "count": len(items), "uncertain": uncertain,
                "superseded_chain": hop_chain,
                "note": "current 是现在仍有效的那条；history 按时间倒序；"
                        "`uncertain` 里的条目只是同键更早，**没有确认被取代**。"
                        "`superseded_chain` 非空表示 current 是跨作品跟随 superseded_by 得到的。"
                        "`resolved_by` 说明自然语言是怎么落到作品键上的。"}
    finally:
        conn.close()


def stats() -> dict:
    from services.B3_header_engine.sqlite_store import get_conn
    conn = get_conn()
    try:
        _ensure(conn)
        total = conn.execute("SELECT COUNT(*) FROM succession").fetchone()[0]
        superseded = conn.execute(
            "SELECT COUNT(*) FROM succession WHERE is_current=0").fetchone()[0]
        works = conn.execute(
            "SELECT COUNT(DISTINCT work) FROM succession").fetchone()[0]
        multi = conn.execute(
            "SELECT COUNT(*) FROM (SELECT work FROM succession WHERE is_current=0 "
            "GROUP BY work)").fetchone()[0]
        return {"rows": total, "works": works, "superseded": superseded,
                "works_with_history": multi}
    finally:
        conn.close()
