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

# 默认值就是"发布时的安全值"：只读增强全开；1.5 的五项安全增强也默认开
# （显式灰度过的量级，回退只需一个键）；争议项/实验项仍默认关。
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
    #   打开：config.yaml `features: retrieval_b2: true`（**改完必须重启桥**：进程启动时读一次配置），
    #        或单次调用 `retrieve(q, retrieval_b2=True)`（仅供 A/B 与测试）。
    #   回退：改回 false / 从配置删掉该键，或用 `LIBMEM_DISABLE=retrieval_b2`。
    "retrieval_b2": False,
    # ★ 2026-12-08（词法并集候选池）：词法路的名次表从「一张表」变成「摘要 S ++ 原文 R 独有」。
    #   依据 `docs/reports/原文索引全量实验-20261208.md`：词法单路口径下，并集当候选池
    #   覆盖 72.7%（现状索引）/75.0%（全量），交给一次重排后 U100 = 84.1%（S50 72.7%，
    #   +11.4 点、5 涨 0 跌）；原文路单独当交付路只有 45.5/54.5，它的合理角色是**补候选**。
    #   只改词法路名次表，不做第五路投票、不改融合公式。
    #   **默认关**：关掉 = 逐字回到 2026-12-08 的行为（只按语言选一张表）。
    #   打开：config.yaml `features: lexical_union: true`（**改完必须重启桥**：进程启动时读一次配置），
    #        或环境变量 `LIBMEM_LEX_UNION=1`（进程级，最高优先；=0 强制关），
    #        或单次调用 `retrieve(q, lexical_union=True)`（仅供 A/B 与测试）。
    #   回退：改回 false / 删掉该键 / `LIBMEM_LEX_UNION=0` / `LIBMEM_DISABLE=lexical_union`。
    #   ⚠️ 与 B2 叠加：B2-1 会在融合前把每路名次表截到 100 条，S 命中 ≥100 时
    #   并集的 R 独有段会被整段截掉（退化成 S）；两者要同时用须先调大配额。
    "lexical_union": False,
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
    # ★ 2026-12-08（温记忆 facts 接入）：B2 提炼新增 `facts[]`（三元组 + 逐字
    #   `source_quote`），B3 落库并把 `summary + facts` 拼进 FTS 索引文本。
    #   依据 `docs/reports/温记忆v2-审计与原型-20261208.md`：只加 facts、摘要一字不改，
    #   冲突 bench @5 6/21→15/21（BM25）/9/21→19/21（向量），9B 真抽 17/21，
    #   source_quote 逐字 39/39（McNemar p<.005）。
    #   **1.5 默认开**（2026-12-10 用户拍板）：关掉 = 逐字回到 1.4 的旧 prompt /
    #   旧 payload / 旧索引文本（facts 不落库、raw_excerpt 不落库、FTS 只索引
    #   summary+entities）。
    #   关掉：config.yaml `features: warm_facts: false`（**改完必须重启桥**：进程启动时读一次配置），
    #        或 env `LIBMEM_WARM_FACTS=0`（单次进程，见 warm_extractor._facts_enabled）。
    #   回退：改回 false / 加键，或 `LIBMEM_DISABLE=warm_facts`；已落库的 facts 不会删，
    #        只是不再进索引（回滚的是行为，不是数据）。
    "warm_facts": True,
    # ★ 2026-12-10（V1.5 G1 写入侧状态打标）：新记忆入库时读它自己的 facts，
    #   同一 (subject, attribute) 第二次出现**不同** value → 旧条目标 superseded、
    #   新条目标 current、写一条 fact_succession_edges 边。
    #   依据 `scratch/六维体检-20261127/43-V1.5立项书-20261201.md` §3.1 与
    #   `docs/reports/检索失败归因-20261208.md`（读路径的状态头靠规则现算，described
    #   准确率 82%/69%）。**1.5 默认开**（2026-12-10 用户拍板）。
    #   依赖 `features.warm_facts`（没有 facts 就没有输入，标 0 条不是错误）。
    #   关掉：config.yaml `features: write_side_status: false`，或沙箱 env
    #        `LIBMEM_WRITE_SIDE_STATUS=0`；回退：改回 false / 加键 /
    #        `LIBMEM_DISABLE=write_side_status`（已打的标不删，只是不再更新与交付）。
    "write_side_status": True,
    # ★ 2026-12-10（V1.5 G2 冲突交付）：命中条目里同一 (subject, attribute) 同时有
    #   current 与 superseded 时，交付把现行提到前面并附一行「另有旧值：X（日期 已作废）」。
    #   **⚠️ 已弃用（2026-12-10 用户拍板，移出 1.5 功能面）**：强读者 20/21 对 20/21
    #   零增益、+24% 字符、status 只有 4 条边 —— 证据见
    #   `docs/LibMem-避坑指南-经验字典-20261202.md`（G2 条目）。
    #   键**保留不删**（测试/旧配置/回滚不因缺键断）；默认 False，且不出现在
    #   设置页「实验项」与 `set_feature` 白名单里，不要重新打开。
    "conflict_delivery": False,
    # ★ 2026-12-10（A 线交付层）：k10 + 「上一版」保底。
    #   依据 `docs/reports/bench-v2-云端facts-20261210.md` §十.5：timeline 73.3% 已贴着
    #   top-5 的箱子盖（一槽 4 个版本装不进 5 条），multi_hop 只有 30%，superseded 的漏题
    #   里 2 道是「上一版」被挤出前 5。打开后：timeline/multi_hop 交付 10 条；superseded
    #   交付 5 条 + 强制补一条「上一版」（先读 G1 status 链，没有 status 退 facts 口径）；
    #   其他题型保持 5 条。**1.5 默认开**（2026-12-10 用户拍板）：关掉 = 候选池/
    #   预算/交付条数一行都不动，与 1.4.x 逐字一致。
    #   关掉：config.yaml `features: delivery_k10: false`，或沙箱 env
    #        `LIBMEM_DELIVERY_K10=0`；回退：改回 false / 加键 / `LIBMEM_DISABLE=delivery_k10`。
    "delivery_k10": True,
    # ★ 2026-12-10（B 线：检索侧主体过滤）：查询侧认出「这句话问的是谁」，候选层把明确
    #   属于别的主体（我弟/我妈/同事/邻居/公司…）的 facts 条目去掉，治「同值不同主体」
    #   的张冠李戴（bench v2：相似对象诱饵泄漏 9/12）。
    #   **1.5 默认开**（2026-12-10 用户拍板）：关掉 = retrieve() 一次都不调用本块，
    #   行为与改动前逐字一致。无 facts 的条目、无主体信号的查询一律不动
    #   （只减他人主体，不砍召回）。
    #   关掉：config.yaml `features: subject_gate: false`（**改完必须重启桥**），
    #        或 env `LIBMEM_SUBJECT_GATE=0`（进程级最高优先；=1 强制开），
    #        或单次调用 `retrieve(q, subject_gate=False)`（仅 A/B 与测试）。
    #   回退：改回 false / 加键 / `LIBMEM_SUBJECT_GATE=0` / `LIBMEM_DISABLE=subject_gate`。
    "subject_gate": True,
    # ★ 2026-12-10（方案 C：facts 重排门控）：**只对值类查询**让重排读 facts，其余查询
    #   重排只读 `summary + core_entities`（= 方案 A 现状）。
    #   依据 `docs/reports/方案C-facts重排门控-20261210.md`：全量 facts 进重排时 44 题
    #   37/37、值探针 @1 41/60；facts 不进重排时 44 题 39/40、值探针 @1 19/60 ——
    #   收益与回退同源。门控想两边都要：值类查询（多少/是哪个/版本/阈值/路径/开关/
    #   许可/几…，或"直接把值当查询"短片段）恢复 facts，语义类查询保持方案 A。
    #   **1.5 默认开**（2026-12-10 用户拍板）：关掉 = 方案 A 的现状（facts 不进重排，
    #   只进 FTS），交付逐字不变。
    #   关掉：config.yaml `features: rerank_facts_gate: false`（**改完必须重启桥**），
    #        或 env `LIBMEM_RERANK_FACTS_GATE=0`（进程级最高优先；=1 强制开），
    #        或单次调用 `retrieve(q, rerank_facts_gate=False)`（仅 A/B 与测试）。
    #   回退：改回 false / 加键 / `LIBMEM_RERANK_FACTS_GATE=0` / `LIBMEM_DISABLE=rerank_facts_gate`。
    "rerank_facts_gate": True,
    # ★ 2026-12-10（facts 属性闭集修复，`docs/reports/facts属性闭集修复-20261210.md`）：
    #   B2 facts 的**值形态护栏**（数量/选型/状态/阈值/调度/开关/许可）。
    #   依据：快照 2483 条 facts 里开放值属性占 40.3%，80 条沿革边抽检假链 46.7%，
    #   根因是「选型」塞整句决策、「数量」塞耗时/失败数/百分比/进度。
    #   **默认关**（本轮只出证据，不改变生产行为）：关掉 = `validate_facts` 入参/返回值
    #   与 2026-12-08 逐字一致。打开：config.yaml `features: facts_attr_guard: true`
    #   （**改完必须重启桥**），或 env `LIBMEM_FACTS_ATTR_GUARD=1`（沙箱/单测）。
    #   回退：改回 false / 加键 / `LIBMEM_DISABLE=facts_attr_guard`；已落库 facts 不删。
    "facts_attr_guard": False,
    # ★ 2026-12-10（B2 云端提炼，用户拍板「索引层直接换云端」）：
    #   提炼（B2）从本机 9B 切到 `llm.large`（DeepSeek 等云端）。
    #   依据 10 条同 prompt 对照（`scratch/m4-report/ab10`）：云端 quote 逐字 48/48、
    #   闭集违规 0；9B 28/46（61%）、违规 11（自造属性）。
    #   **默认关**：关掉 = 逐字回到 9B 提炼。
    #   打开：config.yaml `features: cloud_extract: true`（**改完必须重启桥**），
    #        或 env `LIBMEM_CLOUD_EXTRACT=1`。
    #   云端 key：`llm.large.api_key`，或 env `LIBMEM_CLOUD_KEY`（不改 yaml 即可）。
    #   没配 key / 调用失败 / 返回空 → 自动回落 9B（fail-open，不丢提炼批次）。
    "cloud_extract": False,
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
    """读 config.yaml 的 `features:` 段。

⚠️ 这里每 5 秒会重读一次 `loader.get_config()`，但 loader 的 `_CONFIG` 是
**进程启动时读一次**的快照 —— 所以「改 yaml 不重启」**不成立**（2026-12-10
实验台实测：同一份配置，重启前新写入 0 条 facts，重启后 5 条）。
改开关的正确方式：改 `config.yaml` → **重启桥（3–5 s）**。
这个 TTL 只在「进程内改 env / 测试调 reset_cache()」时不读到过期副本，
不要把它当成热加载。
"""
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
