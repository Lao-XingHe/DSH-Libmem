# -*- coding: utf-8 -*-
"""功能开关（2026-11-01，随 L1~L6 一起加）

**为什么需要它**
==============
L1~L6 有六个新功能，其中 L5（查询改写）会改变排序、L6（排架）会改变浏览顺序。
一旦线上出问题，必须能**一句话关回去**，而不是去改代码。

三层优先级（高 → 低）
====================
1. **环境变量 `LIBMEM_DISABLE`** —— 最高优先，用于"立刻止血"。
   进程级、不碰配置、重启即生效：
   ```
   set LIBMEM_DISABLE=all                 # 全关（回到接线前的行为）
   set LIBMEM_DISABLE=citations,collocate # 只关这两个
   ```
2. **`config.yaml` 的 `features:` 段** —— 持久选择。
   ```yaml
   features:
     citations: true
     collocate: true
     catalog: true
     see_also: true
     authority_rewrite: false    # 有风险，默认关
     subject_shelf: false        # 有风险，默认关
     enrich: true                # memory_search 的覆盖面/引文增强
   ```
3. **代码里的 DEFAULTS** —— 兜底。

⚠️ 关掉一个功能时，**它的数据不会消失**（表还在、边还在），只是不再被使用/输出。
   重新打开就恢复。这是"可回滚"的关键：回滚的是**行为**，不是数据。
"""
from __future__ import annotations

import os

# 默认值就是"发布时的安全值"：只读增强全开，会改排序/输出的全关。
DEFAULTS = {
    "citations": True,           # L1：引文边（写入时建边、citations 工具）
    "collocate": True,           # L2：聚合清单
    "catalog": True,             # L3：著录导出
    "see_also": True,            # L4：参见（只影响输出，不改排序）
    "authority_rewrite": False,  # L5：查询改写（**会改排序**，默认关）
    "subject_shelf": False,      # L6：主题排架（默认关，browse 仍按时间倒序）
    "enrich": True,              # 接线：search 结果里的覆盖提示 + 引文 id
    "cross_card": True,          # 1.3.1-preview：跨卡题补检（只加不换，最多 +4 条）
    "triage": True,              # 1.3.1-preview：规则分诊（只作提示，不改变排序）
    "no_answer_hint": True,      # 1.3.1-preview 第二批：材料对不上时的「可能没有」提示
    # ★ 1.4.4（2026-12-04，三项交付书 WP1）：
    #   12-02 事故：回填 995 条，一次自动提炼用温层空值冲掉 950 条（→45）。
    #   `empty_guard` 改 UPSERT 语义为「非空不覆盖」，只保护派生层，不动冷库/抓取链路。
    "empty_guard": True,         # 写入：提炼批次的空值不得覆盖库内非空值
    "extract_staging": True,     # 写入：提炼批次先落 staging 表、整批校验后一次 commit
    # ★ 1.5.0（2026-12-04，三项交付书 WP3）：
    #   workkey_v2：沿革 work 键改「同对象 + 同属性 + 不同值 + 时间先后」才连边。
    #     默认关：规则/LLM 抽出的边要人工确认后才允许写入（ROADMAP 纪律 5）。
    #   state_header：检索交付时对命中 work 附「现行/已作废 + 生效日期 + 依据指针」。
    #     默认关 → 交付逐字回到 1.4.x，等沙箱三臂（Z/O/A）≥3 轮同向再灰度。
    "workkey_v2": False,
    "state_header": False,
    # ★ 2026-12-04（WP3.1 声明优先）：写入时抽状态声明（新表 state_declarations）。
    #   默认关；开之前先跑声明抽检（单轮可判，n>=30）。
    "state_declarations": False,
    # ★ 2026-12-08（B2 接入）：检索融合修复 —— 「每路配额 + Phase2 保留融合名次」。
    #   依据 `docs/reports/检索AB-四路对五路-20261207.md`：留出 44 题
    #   R@5 86.4%→88.6%、MRR 0.784→0.830、零回退（+2.2 点在 44 题上统计不成立，
    #   只能算方向证据）。它治的是「RRF 等权被条数稀释 + Phase2 余弦洗掉词法名次」。
    #   **默认关**：关掉 = 逐字回到 2026-12-07 的生产行为（连一个浮点加法都不多）。
    #   打开：config.yaml `features: retrieval_b2: true`（5 秒缓存，不用重启），
    #        或单次调用 `retrieve(q, retrieval_b2=True)`（仅供 A/B 与测试）。
    #   回退：改回 false / 从配置删掉该键，或用 `LIBMEM_DISABLE=retrieval_b2`。
    "retrieval_b2": False,
    # ★ 2026-12-08（查询级路由）：把「实体路/时间路开不开」从配置级下沉到**查询级**。
    #   依据 `docs/reports/新场景基准-20261208.md` 的检索侧读数：30 题上语义 30/30、
    #   词法 30/30，而**实体 0/30、时间 2/30** —— 四路实际只有两路在供货。
    #   打开后：语义/词法总开；实体路只在查询里出现实体信号（引号词/英文型号/
    #   受控词表词/款目表别名）时才开；时间路只在出现时间信号（绝对日期 + 相对词）时
    #   才开，解析不出窗口改用 recency 加成；编目/对象词与子问题**不独立投票**，
    #   只作为查询扩展并入词法（只加不减）。
    #   **默认关**：关掉 = 逐字回到 2026-12-07 的生产行为（本块一行都不执行）。
    #   打开：config.yaml `features: retrieval_query_routing: true`，
    #        或单次调用 `retrieve(q, query_routing=True)`（仅供 A/B 与测试）。
    #   回退：改回 false / 删掉该键，或 `LIBMEM_DISABLE=retrieval_query_routing`。
    "retrieval_query_routing": False,
}

_CACHE: dict = {"cfg": None, "ts": 0.0}
_TTL = 5.0


def _all_off() -> set:
    raw = (os.environ.get("LIBMEM_DISABLE") or "").strip().lower()
    if not raw:
        return set()
    if raw in ("all", "*", "1", "true"):
        return set(DEFAULTS)
    return {x.strip() for x in raw.replace(";", ",").split(",") if x.strip()}


def _config_section() -> dict:
    """读 config.yaml 的 `features:` 段（5 秒缓存，改配置不用重启也能生效）。"""
    import time
    now = time.time()
    if _CACHE["cfg"] is not None and now - _CACHE["ts"] < _TTL:
        return _CACHE["cfg"]
    try:
        from services.shared.config import loader
        cfg = loader.get_config() or {}
        section = cfg.get("features") or {}
        if not isinstance(section, dict):
            section = {}
    except Exception:            # noqa: BLE001 - 读不到配置就只用默认值
        section = {}
    _CACHE.update({"cfg": section, "ts": now})
    return section


def enabled(name: str) -> bool:
    """某个功能现在开不开。未知名字按关闭处理（宁可不做，也别误开）。"""
    if name not in DEFAULTS:
        return False
    if name in _all_off():
        return False
    val = _config_section().get(name)
    if isinstance(val, bool):
        return val
    return bool(DEFAULTS[name])


def all_flags() -> dict:
    """给面板 / 诊断用：每个功能的最终状态 + 来源。"""
    off = _all_off()
    section = _config_section()
    out = {}
    for name, default in DEFAULTS.items():
        src = "default"
        if name in off:
            val, src = False, "env:LIBMEM_DISABLE"
        elif isinstance(section.get(name), bool):
            val, src = bool(section[name]), "config"
        else:
            val = bool(default)
        out[name] = {"enabled": val, "source": src}
    return out


def reset_cache() -> None:
    """改完配置或环境变量后手动刷新（测试用）。"""
    _CACHE.update({"cfg": None, "ts": 0.0})
