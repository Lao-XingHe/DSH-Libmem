# -*- coding: utf-8 -*-
"""C4_state —— 1.6 状态层的**只读**工具面（桥工具 `memory_now` 的实现所在）。

来源：`dsh-libmem/1.6/state/`（memory_now.py / parse_statement.py / query_state_v2.py
逐字搬入，只改了两处 import 与"库在哪"的推导，见 `LOCAL_PATCHES.json`）。

纪律（与原始实现一致，工具层再复述一遍）：
  * **只读**：不写库、不执行任何动作、不调 4B/9B、不联网；
  * `state2.db` 一律 `mode=ro` 打开；
  * 五路回答：answer / execute / clarify / retrieval / log —— 其中 `execute`
    只回执（"将要做 X + 当前值 + 影响 + 需要确认"），**绝不执行**。

开关在工具层：`LIBMEM_STATE_LAYER`（默认关）。关时工具直接返回
`{"mode": "disabled", "answer": "状态层未启用"}`，**不碰 state2.db**。
"""
from __future__ import annotations

from . import paths
from .memory_now import memory_now

__all__ = ["memory_now", "paths"]
