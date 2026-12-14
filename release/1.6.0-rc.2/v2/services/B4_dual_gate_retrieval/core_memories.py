# -*- coding: utf-8 -*-
"""核心记忆固定注入（任务 B / 交接文档 2026-12-11 第 3 节）。

**它是什么**
------------
`memory_search` 在返回结果里多一个**头部固定段** `core_memories`：
用户亲手确认过的核心规则/画像/偏好（`core_memories` 表，`pinned_by='user'`
且 `confirmed=1`），每次检索都原样带出，最多 10 条。

**它不是什么（硬边界，逐条对应验收）**
------------------------------------
* 不参与检索：本模块在 B4 排序/裁剪**之后**才被调用，只读 `core_memories`，
  一次 SELECT，不碰候选池、不改 `items` 的顺序与条数。
* 不占 heat：不加 `retrieval_hit`、不给 heat/count 任何写入；
  注入段里的 `heat` 只是原样展示（便于自检），不是打分输入。
* 不挤占普通结果条数：它是顶层独立字段 `core_memories`，普通结果仍在 `items`。
* 默认关：`LIBMEM_CORE_MEMORIES` 未设置/非真值时 `attach()` **原样返回同一个对象**，
  交付逐字不变（关 = 零变化）。

**开关**
--------
    LIBMEM_CORE_MEMORIES=1   # 1/true/on/yes 开；其它/未设置 = 关

**为什么用环境变量而不是 features.yaml**
----------------------------------------
这是用户可感知的交付形态变化，验收要求「关时零变化」必须能在**进程级**
立刻对照（同一个库、同一句查询跑两次），所以用 env 做单次 A/B；
与 `features.py` 的三层开关互不影响。

**上层接入**
------------
只接在 `libmem_tools.memory_search()` 返回前（`out = core_memories.attach(out)`）。
MCP / HTTP 桥 / library.search 都汇合到这一个实现，避免多一条路径就多一处漏接。
"""

from __future__ import annotations

import os
import sys

#: 开关名（默认关）。
CORE_ENV = "LIBMEM_CORE_MEMORIES"

#: 固定段最多几条（任务要求 ≤10）。
DEFAULT_LIMIT = 10

#: kind 的展示顺序：规则 → 画像 → 偏好。
KIND_ORDER = {"rule": 0, "profile": 1, "preference": 2}
KIND_CN = {"rule": "规则", "profile": "画像", "preference": "偏好"}

_TRUTHY = ("1", "true", "on", "yes")


def enabled() -> bool:
    """开关是否打开（默认关）。"""
    return str(os.environ.get(CORE_ENV, "")).strip().lower() in _TRUTHY


def _kind_rank(kind: str) -> int:
    return KIND_ORDER.get(str(kind or "").strip(), 99)


def load(limit: int = DEFAULT_LIMIT, db_path: str | None = None) -> list[dict]:
    """读已确认的核心记忆（只读）。

    只认 `confirmed=1 AND pinned_by='user'`（写入侧 `apply_core_memories.py`
    硬编码这两个值；这里再兜一道，防止外部误插 review/未确认行被注入）。

    排序：kind（rule→profile→preference）→ 同一 kind 内按 `pinned_at` 升序
    → `memory_id` 兜底（保证同一次查询结果稳定）。最多 `limit` 条。

    表不存在 / 读失败 → 返回 `[]`（注入是旁路增强，绝不能让检索失败）。
    """
    limit = max(0, int(limit))
    if limit == 0:
        return []
    own_conn = False
    if db_path:
        # 显式库路径：只读打开（测试/单独验收用，绝不写库）。
        import sqlite3
        conn = sqlite3.connect(
            "file:" + str(db_path).replace("\\", "/") + "?mode=ro",
            uri=True, timeout=10)
        conn.row_factory = sqlite3.Row
        own_conn = True
    else:
        from services.B3_header_engine import get_conn
        conn = get_conn()
        own_conn = True
    try:
        rows = conn.execute(
            "SELECT c.memory_id, c.kind, c.label, c.note, c.pinned_at, "
            "       m.summary, m.layer, m.heat, m.count, m.source_date "
            "FROM core_memories c "
            "LEFT JOIN memories m ON m.memory_id = c.memory_id "
            "WHERE c.confirmed = 1 AND c.pinned_by = 'user' "
            "ORDER BY CASE c.kind WHEN 'rule' THEN 0 "
            "                       WHEN 'profile' THEN 1 "
            "                       WHEN 'preference' THEN 2 ELSE 9 END, "
            "         c.pinned_at ASC, c.memory_id ASC "
            "LIMIT ?",
            (limit,),
        ).fetchall()
    finally:
        conn.close()

    out = []
    for r in rows:
        out.append({
            "memory_id": r["memory_id"],
            "kind": r["kind"],
            "kind_cn": KIND_CN.get(r["kind"], r["kind"]),
            "label": r["label"],
            "note": r["note"] or "",
            "summary": r["summary"] or "",
            "layer": r["layer"] or "",
            "heat": float(r["heat"]) if r["heat"] is not None else 0.0,
            "count": int(r["count"] or 0),
            "source_date": r["source_date"] or "",
            "pinned_at": r["pinned_at"] or "",
            "pinned_by": "user",
            "confirmed": 1,
        })
    return out


def render(rows: list[dict]) -> str:
    """把核心记忆渲染成一段可直接进提示词的头部文本。"""
    lines = ["【核心记忆】（固定段：不计热度、不参与打分、不占普通结果条数）"]
    for i, r in enumerate(rows, 1):
        lines.append("%d. [%s] %s" % (i, KIND_CN.get(r.get("kind"), r.get("kind") or ""),
                                      r.get("label") or ""))
    return "\n".join(lines)


def attach(out: dict, limit: int = DEFAULT_LIMIT, db_path: str | None = None) -> dict:
    """在 `memory_search` 结果上挂 `core_memories` 头部固定段。

    * 开关关 → 原样返回 `out`（同一个对象，不增键、不改值）。
    * 开关开但表空/读失败 → 也原样返回（不产生空段）。
    * 开关开且有行 → 浅拷贝顶层 dict 并新增 `core_memories`；
      `items` 列表本身与其中元素**一个都不动**（条数、顺序、字段不变）。
    """
    if not enabled():
        return out
    if not isinstance(out, dict):
        return out
    try:
        rows = load(limit=limit, db_path=db_path)
    except Exception as error:                       # noqa: BLE001 - 旁路增强
        print(f"[core] 核心记忆读取失败，跳过注入: {type(error).__name__}: {error}",
              file=sys.stderr)
        return out
    if not rows:
        return out

    new = dict(out)
    new["core_memories"] = {
        "label": "核心记忆",
        "count": len(rows),
        "limit": int(limit),
        "note": "固定注入段：不计 heat、不参与打分、不占普通结果条数；"
                "详情用 memory_drilldown(memory_id) 取原文",
        "kinds": {k: sum(1 for r in rows if r["kind"] == k) for k in KIND_ORDER},
        "items": rows,
        "text": render(rows),
    }
    return new
