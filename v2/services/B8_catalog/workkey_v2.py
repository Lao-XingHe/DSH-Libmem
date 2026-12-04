# -*- coding: utf-8 -*-
"""B8 · work 键 v2（WP3.1，2026-12-04）—— 只收「用户授权按初判执行后保留的真换值边」

**为什么单独一张表、不碰 `succession`**
=====================================
交付书 §3.2.1 的纪律是「只加不删」：存量 40 条边里有 38 条假链，但**不删旧的**，
新边独立标记；等灰度验证通过再决定读路径用哪张表。所以本模块只写
`succession_v2`，`succession` 一个字节都不动（测试里断言）。

**四条判据（全满足才写）**
==========================
1. 同对象（归一后相等）
2. 同属性（归一后相等）
3. 值不同（归一后不等）
4. 时间先后（新条目晚于旧条目；同一天的用 `created_at` 秒级时间比）

归一化复用 `B8_catalog.authority._key`（与词表/度量同一份实现），不另写一套。

**输入是「用户授权确认」的边（不是逐条人工复核）**
====================================================
2026-12-04 用户授权「不用逐条看，按模型初判走」；随后独立复核发现 2 条里 1 条
（Electron）是假换值 → **已撤回**。所以措辞必须是「授权按初判执行、未逐条复核」，
灰度前仍需补 ≥30 条真人工抽检（交付书 §3.3 #1）。边由
`scratch/libmem-wp/workkey-review/confirmed-edges.json` 给出；提取/候选由
`bin/libmem-workkey-extract.py` + `bin/libmem-workkey-edges.py` 负责。

**开关**
========
`features.workkey_v2`（默认 False）只控制**读路径/交付**是否使用 v2 表；
`apply()` 写的是「用户授权确认」的数据，所以不受开关影响（开关关着读路径也不会看它）。
"""
from __future__ import annotations

import datetime
import json

__all__ = ["ensure_table", "validate", "apply", "stats"]

_DDL = """
CREATE TABLE IF NOT EXISTS succession_v2 (
  memory_id      TEXT PRIMARY KEY,   -- 旧条目（被取代那条）
  superseded_by  TEXT NOT NULL,      -- 新条目（现行）
  object         TEXT NOT NULL,      -- 对象
  property       TEXT NOT NULL,      -- 属性
  old_value      TEXT NOT NULL,
  new_value      TEXT NOT NULL,
  valid_from     TEXT,               -- 旧条目生效日
  superseded_at  TEXT,               -- 新条目生效日
  source         TEXT,               -- 依据（复核表路径/行号）
  confirmed_at   TEXT,               -- 用户授权确认时间（未逐条复核）
  applied_at     TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_succ2_pair ON succession_v2(memory_id, superseded_by);
CREATE INDEX IF NOT EXISTS idx_succ2_obj ON succession_v2(object, property);
"""


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _key(text: str) -> str:
    from services.B8_catalog.authority import _key as auth_key
    return auth_key(text or "")


def _ts(value: str) -> str:
    """时间戳归一成可比较字符串；取不到就空串（空串不能通过判据 4）。"""
    return (value or "").strip()


def ensure_table(conn) -> None:
    conn.executescript(_DDL)


def validate(edge: dict) -> tuple[bool, str]:
    """按四条判据校验一条边。返回 (是否通过, 理由)。

    边的字段（确认时两侧都要写，便于机器复核）：
        old_object / new_object / old_property / new_property / old_value / new_value
        memory_id / superseded_by / old_ts / new_ts
    """
    required = ("memory_id", "superseded_by", "old_object", "new_object",
                "old_property", "new_property", "old_value", "new_value",
                "old_ts", "new_ts")
    missing = [k for k in required if not _ts(edge.get(k))]
    if missing:
        return False, f"缺字段：{','.join(missing)}"
    if edge["memory_id"] == edge["superseded_by"]:
        return False, "新旧是同一条"
    if _key(edge["old_object"]) != _key(edge["new_object"]):
        return False, "对象不同（不是同一件实事）"
    if _key(edge["old_property"]) != _key(edge["new_property"]):
        return False, "属性不同（不是同一个可取值属性）"
    if _key(edge["old_value"]) == _key(edge["new_value"]):
        return False, "值相同（不是换值，是复述）"
    if _ts(edge["new_ts"]) <= _ts(edge["old_ts"]):
        return False, "时间顺序不成立（新条目不晚于旧条目）"
    return True, "ok"


def apply(edges: list[dict], dry_run: bool = True, conn=None) -> dict:
    """把用户授权确认过的边写进 `succession_v2`（幂等，不碰 `succession`）。

    Args:
        edges: [{memory_id, superseded_by, object, property, old_value,
                 new_value, old_ts, new_ts, source, confirmed_at}]
        dry_run: True 只校验不写。
        conn: 测试注入的 sqlite 连接；默认走 B3 的 get_conn()。
    """
    own = conn is None
    if own:
        from services.B3_header_engine.sqlite_store import get_conn
        conn = get_conn()
    try:
        # ★ 复核 P2-5：干跑不许有建表副作用（原来 dry_run 也先 ensure_table）。
        has_table = bool(conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='succession_v2'").fetchone())
        if not dry_run:
            ensure_table(conn)
        planned, refused, unchanged = [], [], 0
        for edge in edges:
            ok, why = validate(edge)
            if not ok:
                refused.append({"memory_id": edge.get("memory_id"), "reason": why})
                continue
            exists = 0
            if has_table:
                exists = conn.execute(
                    "SELECT COUNT(*) FROM succession_v2 WHERE memory_id=? AND superseded_by=?",
                    (edge["memory_id"], edge["superseded_by"])).fetchone()[0]
            if exists:
                unchanged += 1
                continue
            planned.append(edge)
        out = {"dry_run": dry_run, "planned": len(planned),
               "refused": refused, "unchanged": unchanged,
               "written": 0}
        if dry_run or not planned:
            return out
        now = _now()
        conn.executemany(
            "INSERT INTO succession_v2 (memory_id, superseded_by, object, property, "
            "old_value, new_value, valid_from, superseded_at, source, confirmed_at, applied_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            [(e["memory_id"], e["superseded_by"], e["object"], e["property"],
              e["old_value"], e["new_value"], e["old_ts"], e["new_ts"],
              e.get("source") or "", e.get("confirmed_at") or "", now) for e in planned])
        conn.commit()
        out["written"] = len(planned)
        return out
    finally:
        if own:
            conn.close()


def stats(conn=None) -> dict:
    own = conn is None
    if own:
        from services.B3_header_engine.sqlite_store import get_conn
        conn = get_conn()
    try:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='succession_v2'").fetchone():
            return {"rows": 0, "objects": 0, "note": "表还没建（没 apply 过）"}
        rows = conn.execute("SELECT COUNT(*) FROM succession_v2").fetchone()[0]
        objs = conn.execute(
            "SELECT COUNT(DISTINCT object || '#' || property) FROM succession_v2").fetchone()[0]
        return {"rows": rows, "objects": objs}
    finally:
        if own:
            conn.close()
