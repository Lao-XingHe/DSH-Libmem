# -*- coding: utf-8 -*-
"""WP3.1 声明优先 · 交付侧断言（2026-12-05）

测什么（只读生产库，不写任何表）：
  1. 命中「旧声明证据」→ 状态头说得清现行值/作废旧值，且指针可复核；
  2. 命中「新声明证据」→ 状态头把该条标为现行；
  3. 没有声明依据的条目 → 不出状态头（无声明依据的状态头 = 0）；
  4. 开关关（state_declarations=False）→ 不出现声明路径的状态头。
"""
from __future__ import annotations

import os
import sys
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "v2"))
sys.stdout.reconfigure(encoding="utf-8")

from services.B6_map_protocol import state_header  # noqa: E402
from services.shared import features  # noqa: E402

OLD_MID = "195bedca6ede"   # 11-06 上午：重排模型 = Qwen3（旧声明）
NEW_MID = "587a7caeda33"   # 11-06 下午：重排模型 = bge（现行，种子证据）


def _enabled(flags: dict):
    def fake(name, *a, **k):
        return bool(flags.get(name, False))
    return mock.patch.object(features, "enabled", fake)


def main() -> int:
    ok = total = 0

    def check(cond, name, detail=""):
        nonlocal ok, total
        total += 1
        ok += bool(cond)
        print(("✅ " if cond else "❌ ") + name + (f"  {detail}" if detail else ""))

    # 直接测候选计算
    stats = state_header._new_stats()
    cands = state_header._declaration_candidates(
        [{"memory_id": OLD_MID}, {"memory_id": NEW_MID}], 600, 9, stats)
    check(len(cands) == 1, "同一对象的边只产生 1 个状态候选", str(len(cands)))
    if cands:
        c = cands[0]
        check(c["current"]["memory_id"] == NEW_MID, "现行 = 新声明的那条记忆", c["current"]["memory_id"])
        check(c["pairs"][0][0]["memory_id"] == OLD_MID, "作废 = 旧声明的那条记忆")
        check("bge-reranker-v2-m3" in c["current_evidence"]["claim"], "现行值写进了 claim",
              c["current_evidence"]["claim"][:60])
        check(bool(c["current_evidence"].get("snippet")), "现行指针带原文片段")
        check(bool(c["pairs"][0][1].get("snippet")), "作废指针带原文片段")

    # 无声明依据 → 无候选
    none_cands = state_header._declaration_candidates([{"memory_id": "000000000000"}], 600, 9,
                                                      state_header._new_stats())
    check(none_cands == [], "没有声明的条目 → 不产生状态头（机械零）")

    # attach 集成：真实体量 delivery（15 条 × 300 字摘要）+ 小 snippet 预算
    filler = "这是一条用于占位的记忆摘要，内容与状态无关，只用来把交付体量撑到真实水平。" * 3
    items = [{"memory_id": OLD_MID, "summary": filler}, {"memory_id": NEW_MID, "summary": filler}]
    items += [{"memory_id": f"zz{i:010d}", "summary": filler} for i in range(28)]
    import os
    with _enabled({"state_header": True, "state_declarations": True, "workkey_v2": False}):
        with mock.patch.dict(os.environ, {"LIBMEM_STATE_HEADER_SNIPPET": "80"}):
            resp = state_header.attach({"items": list(items)})
    check("state_header" in resp, "开关开：state_header 段出现")
    if "state_header" in resp:
        blob = str(resp["state_header"])
        check("重排模型" in blob, "状态头提到对象（重排模型）", blob[:80])
        check("bge-reranker-v2-m3" in blob, "状态头给出当前值 bge")
        check("已作废" in blob, "状态头标出已作废旧值")

    with _enabled({"state_header": True, "state_declarations": True, "workkey_v2": False}):
        resp2 = state_header.attach({"items": [{"memory_id": "000000000000"}]})
    check("state_header" not in resp2, "无声明依据的条目在开关开时也不出头")

    with _enabled({"state_header": True, "state_declarations": False, "workkey_v2": False}):
        resp3 = state_header.attach({"items": [{"memory_id": OLD_MID}]})
    check("state_header" not in resp3, "声明开关关 → 不走声明路径（旧路径无多值 work）")

    print(f"\nWP3.1 交付接声明：{ok}/{total} 条断言通过")
    return 0 if ok == total else 1


if __name__ == "__main__":
    sys.exit(main())
