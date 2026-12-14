# -*- coding: utf-8 -*-
"""C3_adoption —— 采纳边（adoption edge）模块（1.6 W6）。

定位
====
* 采纳 ≠ 检索命中 ≠ 工具调用成功；曝光只算 0.1，只有「被用/被确认」才算采纳。
* 只写独立的 `adoption_events` 表，**不改 memories / heat / 排序 / 交付文本**。
* 开关：`LIBMEM_ADOPTION_CAPTURE`（环境变量，默认关）。关时三处 hook 零 DB 访问；
  手动工具 `memory_adoption` / 只读工具 `adoption_stats` 不受开关限制（显式动作）。

模块落点（W6）
=============
    1.6/code/v2/services/C3_adoption/{__init__.py,store.py,schema.sql,audit_backfill.py}

自检
====
    python test_store.py     # 29 项（临时库）
    python test_audit.py     # 40 项（全合成 audit_log）
    python -m services.C3_adoption.audit_backfill    # 对 1.6 库回填（幂等）
"""
from __future__ import annotations

from .store import (  # noqa: F401
    SCHEMA_PATH,
    SIGNALS,
    WEIGHTS,
    backfill,
    classify_user_text,
    ensure_schema,
    record,
    record_explicit,
    record_exposure,
    record_exposure_capped,
    record_from_user_text,
    record_implicit,
    record_reject,
    score,
    stats,
)

__all__ = [
    "SCHEMA_PATH",
    "SIGNALS",
    "WEIGHTS",
    "backfill",
    "classify_user_text",
    "ensure_schema",
    "record",
    "record_explicit",
    "record_exposure",
    "record_exposure_capped",
    "record_from_user_text",
    "record_implicit",
    "record_reject",
    "score",
    "stats",
]
