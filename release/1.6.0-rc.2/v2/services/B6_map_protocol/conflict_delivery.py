# -*- coding: utf-8 -*-
"""B6 · 冲突交付（V1.5 **G2**，2026-12-10，开关 `features.conflict_delivery`，**默认关**）

**它解决什么**（V1.5 立项书 G2：`scratch/六维体检-20261127/43-V1.5立项书-20261201.md` §3.2）
============================================================================
1.4.x 遇到新旧两个值时，交付里两条**并排**给出，读者只能靠日期自己判先后；1.5 的
G2 要的是「默认答现行、注明旧值作废，而不是反问」。

本模块接写入侧已经打好的 status（`B8_catalog/write_side_status.py`，G1）：

* 一批命中条目里，**同一个 `(subject, attribute)` 同时出现 current 与 superseded** 时：
  1. 把 current 那条**提到**这些 superseded 之前（同组内排序，别的不动）；
  2. 在 current 那条上附一行 `superseded_note`：
     `另有旧值：<旧值>（<YYYY-MM-DD> 已作废）`（多条旧值用「；」连，只列**本次交付里
     真出现了的**旧值）；
  3. 给条目加 `status` 字段（current / superseded），只标有依据的那几条。
* **不删旧值**（superseded 条目原样留着，只换位置）、**不猜**（没有 G1 的 status 行就不标）、
  **无冲突不加行**（同一键只有 current 或只有 superseded，或两条属于不同键 → 一个字段都不加）。
* **一条记忆多个 fact 时按角色汇总**：G1 是逐 fact 打标的，同一条记忆可能对 A 属性是现行、
  对 B 属性是已作废。交付里 `status` 取「有现行就算现行」（它的 `superseded_note` 已经
  把被它取代的旧值说清了），避免后处理的组把前面的组覆盖成自相矛盾。
  代价：一条记忆「自己在别的属性上已被作废」这件事不在交付里显示（已知残留，见报告）。

**硬边界**
==========
* 默认关：`features.conflict_delivery` 为 False 时 `attach()` **原样返回同一个对象**
  （交付与 1.4.x 逐字一致，可回退）。
* 只动 `items` 的**顺序**与两条新增字段；不动条数、不动 `tokens_used`、不动摘要文本。
* 任何异常自己吞掉并原样返回（旁路增强，绝不让检索失败）。
* 日期取「新值那天的日期」（= 旧值作废日），来自 G1 的 `superseded_at`；
  没有日期就写 `日期不明`，**不编日期**。

沙箱/单测临时开关：`LIBMEM_CONFLICT_DELIVERY=1`（`=0` 强制关），不写进生产 config。
"""
from __future__ import annotations

import os

__all__ = ["FLAG", "enabled", "attach", "build_notes", "CONFLICT_NOTE_PREFIX"]

FLAG = "conflict_delivery"

#: 旧值说明行的固定前缀（测试/报告按它断言「有没有加行」）
CONFLICT_NOTE_PREFIX = "另有旧值："
NOTE_SEP = "；"
_NO_DATE = "日期不明"


def enabled() -> bool:
    """当前是否启用冲突交付。

    ⚠️ **已弃用（2026-12-10 用户拍板）**：强读者 20/21 对 20/21 零增益、+24% 字符、
    status 只有 4 条边，已移出 1.5 功能面。键保留、默认 False、不在设置页/白名单里。
    """
    env = str(os.environ.get("LIBMEM_CONFLICT_DELIVERY", "")).strip().lower()
    if env in ("1", "true", "on", "yes"):
        return True
    if env in ("0", "false", "off", "no"):
        return False
    try:
        from services.shared import features
        return bool(features.enabled(FLAG))
    except Exception:                                        # noqa: BLE001 - 读不到按关
        return False


def build_notes(superseded: list) -> str:
    """把一批「旧值」渲染成一行说明（逐条 `另有旧值：X（YYYY-MM-DD 已作废）`）。

    `superseded` 元素形状同 `write_side_status.status_map()` 的行。
    只写这个行里**已有**的值与日期；日期空着就写「日期不明」，不猜。
    """
    parts = []
    for row in superseded or []:
        val = str(row.get("value") or "").strip()
        if not val:
            continue
        day = str(row.get("superseded_at") or row.get("value_date") or "").strip()[:10]
        day = day if day else _NO_DATE
        parts.append(f"另有旧值：{val}（{day} 已作废）")
    return NOTE_SEP.join(dict.fromkeys(parts))


def _status_rows(items: list) -> dict:
    """命中的 memory_id → G1 的 status 行（读一次库）。"""
    ids = [str(it.get("memory_id") or "") for it in items if isinstance(it, dict)]
    ids = [i for i in dict.fromkeys(ids) if i]
    if not ids:
        return {}
    from services.B8_catalog import write_side_status
    return write_side_status.status_map(None, ids)


def _groups(items: list, marks: dict) -> dict:
    """交付内按 `(subject_key, attribute)` 分组：只留**同时**有 current 与 superseded 的组。"""
    groups: dict = {}
    for idx, it in enumerate(items):
        if not isinstance(it, dict):
            continue
        mid = str(it.get("memory_id") or "")
        for row in marks.get(mid) or []:
            key = (str(row.get("subject_key") or ""), str(row.get("attribute") or ""))
            groups.setdefault(key, {"items": [], "current": [], "superseded": []})
            entry = {"idx": idx, "memory_id": mid, "row": row}
            groups[key]["items"].append(entry)
            status = str(row.get("status") or "")
            if status == "current":
                groups[key]["current"].append(entry)
            elif status == "superseded":
                groups[key]["superseded"].append(entry)
    return {k: v for k, v in groups.items() if v["current"] and v["superseded"]}


def attach(resp: dict) -> dict:
    """给检索结果加「现行在前 + 旧值一行」；开关关 / 无冲突 / 出错时**原样返回**。

    改动只有两处：`items` 的组内顺序、命中的条目上的 `status` 与 `superseded_note`。
    ``superseded`` 条目本身、其摘要与顺序中的相对位置（除被 current 提前之外）都不动。
    """
    if not isinstance(resp, dict) or not enabled():
        return resp
    items = resp.get("items") or []
    if not isinstance(items, list) or not items:
        return resp
    try:
        marks = _status_rows(items)
        if not marks:
            return resp
        groups = _groups(items, marks)
        if not groups:
            return resp
        order = list(items)
        # 一条记忆可能同时承载多个 fact（G1 按 fact 打标）：现行/作废要按**记忆的多个角色**
        # 汇总，不能后写的组把前面的组覆盖掉 —— 否则会出现「这条自己既有『另有旧值』
        # 说明、又被标成已作废」的自相矛盾（沙箱 9b 臂实测过）。
        roles: dict = {}
        notes: dict = {}
        for key in sorted(groups, key=lambda k: groups[k]["items"][0]["idx"]):
            group = groups[key]
            cur = group["current"][0]
            note = build_notes([entry["row"] for entry in group["superseded"]])
            # ① 现行提到本组最早的旧值之前（其余顺序不动）
            cur_pos = _find(order, cur["memory_id"])
            sup_pos = [p for p in (_find(order, e["memory_id"])
                                   for e in group["superseded"]) if p >= 0]
            if cur_pos >= 0 and sup_pos and cur_pos > min(sup_pos):
                order.insert(min(sup_pos), order.pop(cur_pos))
            roles.setdefault(cur["memory_id"], set()).add("current")
            if note:
                notes.setdefault(cur["memory_id"], []).append(note)
            for entry in group["superseded"]:
                roles.setdefault(entry["memory_id"], set()).add("superseded")
        # ② 标记 + 一行旧值说明（不删旧值）；多角色时「现行」优先（说明行解释了旧值）
        touched = 0
        for it in order:
            mid = str(it.get("memory_id") or "")
            got = roles.get(mid)
            if not got:
                continue
            it["status"] = "current" if "current" in got else "superseded"
            if notes.get(mid):
                it["superseded_note"] = NOTE_SEP.join(notes[mid])
            touched += 1
        if order != items:
            resp["items"] = order
        resp["conflict_delivery"] = {"n_slots": len(groups), "n_items": touched}
        return resp
    except Exception:                                        # noqa: BLE001 - 旁路增强
        return resp


def _find(order: list, memory_id: str) -> int:
    for i, it in enumerate(order):
        if isinstance(it, dict) and str(it.get("memory_id") or "") == memory_id:
            return i
    return -1
