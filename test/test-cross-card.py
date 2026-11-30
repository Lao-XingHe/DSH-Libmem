# -*- coding: utf-8 -*-
"""1.3.1-preview：交付分诊 + 跨卡补检的单元测试（不碰数据库）。

用假的 request_handler 替换 B6，验证「只加不换 + 去重 + 上限」三条规则。
跑法：
    python test/test-cross-card.py
"""
import sys
import types

V2 = r"D:\Deepseek Harness\dsh-libmem\v2"
sys.path.insert(0, V2)

import services.B6_map_protocol as B6  # noqa: E402
from services.C2_mcp_server import libmem_tools as T  # noqa: E402


class _Resp:
    def __init__(self, items):
        self._items = items

    def to_dict(self):
        return {"items": self._items, "depth": "L1"}


def main():
    calls = []

    def fake_handler(req, apply_heat=True):
        calls.append({"query": req.query, "apply_heat": apply_heat})
        return _Resp([
            {"memory_id": "m2", "summary": "子问题命中旧条目"},
            {"memory_id": "m3", "summary": "新条目"},
            {"memory_id": "m4", "summary": "另一条"},
            {"memory_id": "m5", "summary": "第4条"},
            {"memory_id": "m6", "summary": "第5条"},
        ])

    B6.request_handler = fake_handler
    T.request_handler = fake_handler  # 防御：若曾直接 import 过

    out = {"items": [{"memory_id": "m1", "summary": "主结果"}, {"memory_id": "m2", "summary": "主结果2"}]}
    n = T._merge_cross_items(out, "两个弱项各多少分、合计占比多少", top_k=10, depth="L1",
                             apply_heat=True, max_extra=4)
    ids = [it["memory_id"] for it in out["items"]]
    assert ids[:2] == ["m1", "m2"], "主结果必须排在最前，一条不能丢"
    assert n == 4, f"应补 4 条，实际 {n}"
    assert ids == ["m1", "m2", "m3", "m4", "m5", "m6"], f"去重/顺序不对: {ids}"
    assert all(c["apply_heat"] is False for c in calls), "补检不应升温"

    # 上限：top_k 很小时也不超过 top_k（且主结果优先）
    out2 = {"items": [{"memory_id": "m1"}]}
    T._merge_cross_items(out2, "各是多少、区别在哪", top_k=3, depth="L1", apply_heat=True, max_extra=4)
    assert len(out2["items"]) <= 3, "不能超过 top_k"

    print("OK：只加不换 / 去重 / 上限 / 补检不升温，四条都过")


if __name__ == "__main__":
    main()
