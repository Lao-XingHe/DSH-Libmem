# -*- coding: utf-8 -*-
"""采纳边（adoption edge）落库模块 —— 1.6 代码树版（W6）。

原则（见 1.6/design/采纳边.md）：
* 采纳 ≠ 检索命中 ≠ 工具调用成功；曝光只算 0.1，只有"被用/被确认"才算采纳。
* 不打断、不弹窗、不需要用户逐条点头；只有"晋升为知识"才要人确认（不在本模块）。
* 只写独立的 `adoption_events` 表，**不改 memories / heat / 排序**。

表结构见 schema.sql。事件按 (memory_id, session_id, signal, 本地日[, event_key]) 去重，
同一天同一条同一种信号只记一次，避免一次检索把 20 条都记成曝光、或同轮重复刷分。

`event_key`（可选）用来区分"同一天的多轮"：不传时事件 id 与旧版逐字相同（行为不变）；
传了（例如 audit_log 的 trace_id）则同一天的不同轮各记一条。

`record_exposure_capped()` 是 W6 自动采集用的曝光入口：在事件 id 去重之外，
再加一条「每条记忆每天最多 cap 次」（默认 3）。上限查询只读同一天的 exposure 行。

跑自检：python test_store.py（29 项）
"""
from __future__ import annotations

import hashlib
import os
import re
import sqlite3
from datetime import datetime, timedelta

SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schema.sql")

#: 四种信号与权重（只允许这四个；工具层不接受任意 weight）。
SIGNALS = ("exposure", "implicit", "explicit", "reject")
WEIGHTS = {"exposure": 0.1, "implicit": 1.0, "explicit": 3.0, "reject": -3.0}

#: 用户原话里的「确认」/「否决」信号（只认明确说法，不猜沉默）。
_REJECT = re.compile(
    r"(不对|不是这个|不是它|记错了?|错了|没用|不正确|不是这样|搞错了?)")
_CONFIRM = re.compile(
    r"(就是这个|就是这个意思|正是这个|没错|对的|对，|对!|有用|靠谱|记得没错|确实如此|正确)")


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _day(ts: str | None = None) -> str:
    return (ts or _now())[:10]


def _connect(db_path: str) -> sqlite3.Connection:
    con = sqlite3.connect(db_path)
    con.execute("PRAGMA busy_timeout=5000")
    return con


def ensure_schema(db_path: str) -> None:
    con = _connect(db_path)
    try:
        con.executescript(open(SCHEMA_PATH, encoding="utf-8").read())
        con.commit()
    finally:
        con.close()


def _event_id(memory_id: str, session_id: str | None, signal: str, day: str,
              event_key: str | None = None) -> str:
    raw = f"{memory_id}|{session_id or ''}|{signal}|{day}"
    if event_key:
        # 只在新调用带 key 时追加，旧调用算出的 id 逐字不变
        raw = f"{raw}|{event_key}"
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def record(db_path: str, memory_ids, signal: str, *, session_id: str | None = None,
           turn_id: str | None = None, evidence: str = "",
           source: str = "manual", created_at: str | None = None,
           weight: float | None = None, event_key: str | None = None) -> int:
    """写一批事件；同天同条同信号（同 event_key）已存在则跳过。返回新写入条数。

    event_key：可选，用来区分同一天的多轮（如 audit_log.trace_id）；不传则与旧行为完全一致。
    """
    if signal not in WEIGHTS:
        raise ValueError(f"未知信号 {signal}；只允许 {sorted(WEIGHTS)}")
    if isinstance(memory_ids, str):                 # 单个 id 传成字符串时不要按字符拆
        memory_ids = [memory_ids]
    ids = [str(x).strip() for x in (memory_ids or []) if str(x).strip()]
    if not ids:
        return 0
    ts = created_at or _now()
    day = _day(ts)
    weight = WEIGHTS[signal] if weight is None else float(weight)
    con = _connect(db_path)
    inserted = 0
    try:
        ensure_schema_here = con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='adoption_events'").fetchone()
        if not ensure_schema_here:
            con.executescript(open(SCHEMA_PATH, encoding="utf-8").read())
        for mid in dict.fromkeys(ids):          # 批内去重、保持顺序
            eid = _event_id(mid, session_id, signal, day, event_key)
            cur = con.execute(
                "INSERT OR IGNORE INTO adoption_events"
                " (event_id, memory_id, session_id, turn_id, signal, weight, evidence, source, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (eid, mid, session_id, turn_id, signal, weight, (evidence or "")[:200], source, ts))
            inserted += cur.rowcount or 0
        con.commit()
    finally:
        con.close()
    return inserted


def record_exposure(db_path, memory_ids, *, session_id=None, turn_id=None,
                    source="memory_search") -> int:
    """L0：被检索/注入但没被用。权重 0.1，只用来算"曝光分母"。"""
    return record(db_path, memory_ids, "exposure", session_id=session_id,
                  turn_id=turn_id, source=source)


def record_exposure_capped(db_path, memory_ids, *, session_id=None, turn_id=None,
                           source="memory_search", cap=3, evidence="") -> int:
    """L0 曝光（W6 自动采集）：事件 id 去重之外，**每条记忆每天最多 cap 次**。

    为什么要封顶：同一条记忆在一天里会被几十轮检索带出来，不封顶会让极值主导
    采纳率（audit 回填实测单条单日最多被带出 1006 次）。这里只读当天已有的
    exposure 行来决定还能写几条，**不改任何已有行**。
    """
    if isinstance(memory_ids, str):
        memory_ids = [memory_ids]
    ids = [str(x).strip() for x in (memory_ids or []) if str(x).strip()]
    if not ids:
        return 0
    day = _day()
    con = _connect(db_path)
    try:
        # 表不存在时才建（幂等）—— 采集是旁路，不能因为没开机而静默丢一整轮信号。
        # 先查 sqlite_master 再建，避免每次检索都解析一遍 DDL。
        exists = con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='adoption_events'"
        ).fetchone()
        if not exists:
            con.executescript(open(SCHEMA_PATH, encoding="utf-8").read())
        placeholders = ",".join("?" * len(ids))
        rows = con.execute(
            "SELECT memory_id, COUNT(*) FROM adoption_events"
            " WHERE signal='exposure' AND substr(created_at,1,10)=?"
            f" AND memory_id IN ({placeholders}) GROUP BY memory_id",
            [day] + ids).fetchall()
        used = {str(m): int(n) for m, n in rows}
    finally:
        con.close()
    keep = [m for m in dict.fromkeys(ids) if used.get(m, 0) < int(cap)]
    if not keep:
        return 0
    return record(db_path, keep, "exposure", session_id=session_id,
                  turn_id=turn_id, source=source, evidence=evidence)


def record_implicit(db_path, memory_ids, *, session_id=None, turn_id=None,
                    source="feedback_tool", evidence="") -> int:
    """L1：被用进回答 / 深挖 / 打开原文。权重 1.0（主力信号）。"""
    return record(db_path, memory_ids, "implicit", session_id=session_id,
                  turn_id=turn_id, source=source, evidence=evidence)


def record_explicit(db_path, memory_ids, *, session_id=None, turn_id=None,
                    source="confirm_regex", evidence="") -> int:
    """L2：用户明确说「对/就是这个」。权重 3.0。"""
    return record(db_path, memory_ids, "explicit", session_id=session_id,
                  turn_id=turn_id, source=source, evidence=evidence)


def record_reject(db_path, memory_ids, *, session_id=None, turn_id=None,
                  source="reject_regex", evidence="") -> int:
    """L3：用户明确说「不对/记错了」。权重 -3.0。"""
    return record(db_path, memory_ids, "reject", session_id=session_id,
                  turn_id=turn_id, source=source, evidence=evidence)


def classify_user_text(text: str) -> str | None:
    """把用户原话分成 explicit / reject / None；只认明确说法，沉默返回 None。"""
    t = (text or "").strip()
    if not t:
        return None
    # 先判否决，再判确认（"不对，是这个" 这类以否认为准）
    if _REJECT.search(t):
        return "reject"
    if _CONFIRM.search(t):
        return "explicit"
    return None


def record_from_user_text(db_path, text: str, memory_ids, *, session_id=None,
                          turn_id=None) -> str | None:
    """若用户原话有确认/否决信号，就把它记到这批记忆上；返回信号或 None。"""
    signal = classify_user_text(text)
    if signal == "reject":
        record_reject(db_path, memory_ids, session_id=session_id, turn_id=turn_id,
                      evidence=text[:200])
    elif signal == "explicit":
        record_explicit(db_path, memory_ids, session_id=session_id, turn_id=turn_id,
                        evidence=text[:200])
    return signal


def backfill(db_path: str, *, days: int = 30, now: datetime | None = None) -> dict:
    """从现有 signals 回填：

    * `memories.count > 0` → implicit（source=legacy_count，时间用 updated_at）
    * `memories.last_hit_epoch` 在最近 days 天内 → exposure（source=legacy_hit）

    只读 memories，只写 adoption_events；可重复跑（事件 id 去重）。
    """
    ensure_schema(db_path)
    now = now or datetime.now()
    cut = (now - timedelta(days=max(1, int(days)))).timestamp()
    con = _connect(db_path)
    out = {"count_implicit": 0, "hit_exposure": 0}
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(memories)")}
        rows = con.execute(
            "SELECT memory_id, count, last_hit_epoch, updated_at, source_date FROM memories").fetchall()
        con.close()
    except sqlite3.Error:
        return out
    for memory_id, count, hit_epoch, updated_at, source_date in rows:
        if (count or 0) > 0:
            ts = (updated_at or (str(source_date) + "T00:00:00") if source_date else None)
            out["count_implicit"] += record(
                db_path, [memory_id], "implicit",
                source="legacy_count", evidence=f"count={count}", created_at=ts,
                session_id=None, turn_id="backfill",
                # 历史 count 是累计采纳次数；单条最多按 10 次计，避免极值主导排序
                weight=min(float(count), 10.0))
        if hit_epoch:
            try:
                hit_ts = float(hit_epoch)
            except (TypeError, ValueError):
                hit_ts = 0.0
            if hit_ts >= cut:
                ts = datetime.fromtimestamp(hit_ts).isoformat(timespec="seconds")
                out["hit_exposure"] += record(
                    db_path, [memory_id], "exposure",
                    source="legacy_hit", created_at=ts, session_id=None, turn_id="backfill")
    return out


def score(db_path: str, memory_id: str) -> float:
    con = _connect(db_path)
    try:
        row = con.execute(
            "SELECT COALESCE(SUM(weight), 0) FROM adoption_events WHERE memory_id=?",
            (memory_id,)).fetchone()
    finally:
        con.close()
    return round(float(row[0] or 0.0), 3)


def stats(db_path: str) -> dict:
    """只读统计：信号分布、采纳率、被采纳/被否决 top、最近 14 天趋势。"""
    con = _connect(db_path)
    try:
        by_signal = dict(con.execute(
            "SELECT signal, COUNT(*) FROM adoption_events GROUP BY signal").fetchall())
        by_source = dict(con.execute(
            "SELECT source, COUNT(*) FROM adoption_events GROUP BY source ORDER BY 2 DESC").fetchall())
        exposure_mem = con.execute(
            "SELECT COUNT(DISTINCT memory_id) FROM adoption_events WHERE signal='exposure'").fetchone()[0]
        adopted_mem = con.execute(
            "SELECT COUNT(DISTINCT memory_id) FROM adoption_events"
            " WHERE signal IN ('implicit','explicit')").fetchone()[0]
        rejected_mem = con.execute(
            "SELECT COUNT(DISTINCT memory_id) FROM adoption_events WHERE signal='reject'").fetchone()[0]
        top = con.execute(
            "SELECT memory_id, ROUND(SUM(weight),2) s, COUNT(*) n FROM adoption_events"
            " WHERE signal IN ('implicit','explicit') GROUP BY memory_id"
            " ORDER BY s DESC, n DESC LIMIT 20").fetchall()
        rejected = con.execute(
            "SELECT memory_id, ROUND(SUM(weight),2) s, COUNT(*) n FROM adoption_events"
            " WHERE signal='reject' GROUP BY memory_id ORDER BY s ASC, n DESC LIMIT 10").fetchall()
        daily = con.execute(
            "SELECT substr(created_at,1,10) d,"
            " SUM(CASE WHEN signal IN ('implicit','explicit') THEN 1 ELSE 0 END) adopted,"
            " SUM(CASE WHEN signal='reject' THEN 1 ELSE 0 END) rejected"
            " FROM adoption_events GROUP BY d ORDER BY d DESC LIMIT 14").fetchall()
    finally:
        con.close()
    return {
        "events": sum(by_signal.values()),
        "by_signal": by_signal,
        "by_source": by_source,
        "exposure_memories": exposure_mem,
        "adopted_memories": adopted_mem,
        "rejected_memories": rejected_mem,
        "adoption_rate": round(adopted_mem / exposure_mem, 4) if exposure_mem else 0.0,
        "top_adopted": [{"memory_id": m, "score": s, "events": n} for m, s, n in top],
        "top_rejected": [{"memory_id": m, "score": s, "events": n} for m, s, n in rejected],
        "daily": [{"day": d, "adopted": a or 0, "rejected": r or 0} for d, a, r in daily],
    }
