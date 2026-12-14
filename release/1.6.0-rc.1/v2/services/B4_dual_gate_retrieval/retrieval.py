"""B4 双阶段门控检索管道

规格：《书房 OS 迁入 dsh · 执行任务清单 P1-2》

Phase1 表头过滤：WHERE 条件（task_type, time_bucket, layer, core_entities）把候选从全库压到百级
Phase2 向量精排：候选集内取 Top-K=20 → score = sim + α·heat + β·count → Top-5
预算裁剪：max_tokens / max_items 硬上限，超限 truncated=true

嵌入模型：优先 Ollama bge-m3（1024 维，中文友好），fallback 到 hash embedding

性能（2026-09-21 修复）
----------------------
原实现每次检索都对 Phase1 全量候选逐条调 Ollama（单条实测 2.17s，771 条 ≈ 28 分钟）。
现在改为：
  1. 候选向量落盘缓存（embed_cache.py，键 = sha256(模型+文本)），命中即零成本
  2. 未命中的走 Ollama 原生批量接口 /api/embed，多批次并行
  3. 缓存全空时的冷启动约 30s 建库；建好之后单次检索约 3s（只剩 query 向量）
  4. 维度不一致时用同一套 fallback 重编码 query，不再静默判 0 分

验收：端到端 300ms 内返回（桥模型耗时除外）；召回较纯向量提升 ≥30%
"""
import time, hashlib, math, json, uuid, requests, threading, sys, re, os
import unicodedata
import concurrent.futures as _futures
from collections import OrderedDict as _OrderedDict
from operator import mul as _mul
from typing import Optional

from . import embed_cache


# ---------- 向量化后端（numpy，可选加速器）----------
# ★ 2026-11-05：Phase2 语义打分从「纯 Python 逐条点积」改成「numpy 矩阵化」。
# 代价前提：numpy 是**可选加速器，不是依赖**。这个插件是常驻服务，缺 numpy /
# 维度不一致 / 计算抛异常时必须自动退回纯 Python 旧逻辑 ——
# 「检索慢一点」可以接受，「崩掉或返回空」不行（详见 `_phase2_batch_cosine`）。
# 回滚 / A/B 对照：环境变量 `LIBMEM_PHASE2_NUMPY=0` 强制走旧路径（重启后生效）。
try:                                            # noqa: SIM105
    import numpy as _np                         # type: ignore
except Exception:                               # noqa: BLE001 - 缺 numpy 是允许的部署形态
    _np = None

_PHASE2_NUMPY_ENABLED = (_np is not None
                         and os.environ.get("LIBMEM_PHASE2_NUMPY", "1") != "0")


# ---------- 权重参数（可配置） ----------
# 2026-09-23 从 0.3/0.2 压到 0.1/0.1；2026-09-24 复核注释与参数不一致：
# 0.1+0.1=0.2，注释原写「≤0.1」不对。0.2 上限是合理的 —— boost 吃掉 0.2 后
# 最多能盖过 0.19 的相似度差，但 sim≥0.2 的真正相关条目不会被热度反超。
# （实测 0.3/0.2 时 boost=0.5 能吃掉 0.4 的相似度差，才是真问题）
_ALPHA = 0.0    # heat 权重 —— ★ 2026-11-05 从 0.1 降为 0（**热度降格**）
# 为什么归零：heat 打满只贡献 0.1，而 `_RECENCY_WINDOW_BASE=0.35`、重排分才是主项；
# 实测 heat=9 的加成只有 0.1×(9/50)=0.018，**跨不过一格**（`verify-heat-ranking` 早就在报失败）。
# 它挂在那里的实际效果只有一个：老条目 heat 45~70、新条目 1~6，同分时**老的必胜**，
# 于是「[冷] 记一下吧」这类泛条目反复挤进结果。
# 现在 heat 只承担三件事：① 破平；② 冷热分层（B5）；③ 审计记录。
# 回滚：把 0.0 改回 0.1 即可。
_BETA = 0.1     # count 权重

# ---------- ★ V1.1：近期加成（图书馆的「在架活跃度 / 滞架时间」）----------
#
# 为什么加：heat/count 都是**累计量**，而且 heat 在 50 就归一化封顶 —— 一条三个月前
# 火到 119 的条目和一条昨天刚用过的条目，在这一项上**都是满分**，分不出"最近还在用"。
# 图书馆不用累计借阅量决定"先给谁看"，用的是滞架时间（多久没被动过）。
#
# 实测（本机真实库 842 条、36 条带行为证据的真实查询，2026-10-24）：
#   现状 heat 项          hit@5 0.778 / MRR 0.372
#   加近期 +0.05          hit@5 0.806 / MRR 0.453（逐条 17 好 / 6 坏，p = 0.027）
#   安慰剂（随机 +0.05）  hit@5 0.694 / MRR 0.350 —— 排除"随便扰动也涨分"
#   加近期 +0.10          hit@5 0.750 —— 太大，会挤掉"近 30 天没动过"的正样本
# 所以默认 0.05 / 30 天；`retrieval.recent_bonus: 0` 可一键关回原行为。
_RECENT_BONUS = 0.05
_RECENT_WINDOW_DAYS = 30.0

# 归一化常数：heat/count 各自先归一到 [0,1] 再乘权重。
# heat 的 50 = 「被翻出来 50 次即打满热度项」（检索每次 +1.0）。
# count 的 10 = 「被采用 10 次即打满次数项」。
# ⚠️ 2026-09-25：count 的常数从 100 改成 10。原因是 count 的语义变了 ——
# 它不再由检索交付产生（那是每次搜索都涨），改由 `adopted` 显式上报产生，
# 量级下降约两个数量级。常数若还是 100，`count=5` 只贡献 0.005，
# `_BETA` 这一项会实际永久失效（等于把「count 保底」这条设计悄悄废掉）。
_HEAT_NORM = 50.0
_COUNT_NORM = 10.0

_TOPK_PHASE2 = 20
# ---------- ★ 2026-10-12：时间窗口优先（recency bias）----------
#
# ## 为什么必须加这一块（用户原话）
#   「我是问最近或者这几天的工作做了什么，而你排上来是几个月前的工作，那就有问题啊」
#   「问最近的时间或最近一周的时间，却用一个几个月前的东西，这就很打脸，完全不能用」
#
# ## 到底坏在哪（读代码 + 实测确认，不是猜）
#   `最近` **本来就被解析了**：`routes.parse_time('最近这几天做了什么')` →
#   `TimeTarget(2026-10-05..2026-10-11, week)`，也就是说路3 时间路**有候选**、
#   而且 `TimeRoute.rank()` 按"到窗口的天数"排得完全正确。坏在它之后每一步：
#     ① `TimeRoute.rank()` 只出 `TIME_N=20` 条，交给 RRF **等权**融合；
#     ② RRF 之后是 cross-encoder 重排 —— 它按"**这条和问题像不像**"打分，
#        "最近这几天做了什么"与几个月前那些"做了什么"的记录**照样很像**，
#        于是重排把窗口内的条目又挤下去；
#     ③ `rerank_top()` 里还叠加 `α·heat + β·count`，而几个月前的老条目
#        被反复采纳过，heat 高达 45~70，最近几天的只有 1~6 —— **同分时老的必胜**。
#   ⇒ 结论：时间路是"划范围"的，但**没有一个环节把"范围"当回事**。
#
# ## 做法：把时间窗口做成**两个入口**
#   ① 打分入口（这里）：命中的查询 → `phase2_rank` 给窗口内的条目加 `_recency`，
#      并**在窗口内**按新近度分档（最新那天整体抬一档，保证"这几天"是簇而不是散点）；
#   ② 专用入口：`recent_retrieve()` / `memory_recent` 工具 —— 完全不看相关性，
#      纯按时间倒序交付，专治"这几天我干了什么"这种**枚举**型问题。
#
# ⚠️ 为什么不做成"时间路加权"（`rrf_fuse` 的 `weights`）：本仓实测**任何一路
#    降权/加权都是负的**（语义降权0.5 −2.5、词法加权2.0 −2.4，见 config.yaml
#    里 `routes_enabled` 那段）。所以不动 RRF 权重，改在**打分**与**排序**上做。
# ⚠️ 默认 `enabled: true`：只在"查询里真有最近时间词"时生效，别的查询逐字不变。
_RECENCY_ENABLED = True
_RECENCY_DEFAULT_DAYS = 7          # "最近"/"这几天"落到多少天（没有更具体时）
_RECENCY_ANCHOR = True             # 把"最近/这几天"本身也当成时间窗口锚
_RECENCY_WINDOW_BASE = 0.35        # 窗口内基础加权（远大于 heat 打满的 0.1）
_RECENCY_TODAY_BONUS = 0.20        # 窗口内"最新那一天"再抬一档 → 同天成簇
_RECENCY_DECAY = 0.01              # 窗口外按天衰减
_RECENCY_DECAY_FLOOR = -0.30       # 衰减下限（不许把窗口外条目打到没法看）
_RECENCY_WINDOW_CAP = 120          # `window_only` 时窗口内最多保留多少条候选
_RECENCY_WINDOW_ONLY = False       # True = 窗口外条目直接移出候选池（更狠、更可解释）
_RECENCY_CLUSTER = True            # 窗口内按"最新一天"成簇（清单题要的正是这个）

# 时间窗口锚点：**只认指向"最近"的表达**。
# ⚠️ 这里**故意不重复** `routes.parse_time` 的活 —— 它负责把表达式解析成区间，
#    本块只负责判断"这是不是一个时间范围查询 + 窗口几天"。两处职责不同：
#    parse_time 是"架位"（导航），本块是"检索意图"（清单）。
_RE_CN_RECENT = re.compile(
    r'(最近|近日|这几天|这几日|这两天|这些天|这段时间|近期|近来|最新|刚刚|刚才)')
_RE_CN_UNIT = re.compile(
    r'(?:最近|近|前|这)\s*(\d+|[一二三四五六七八九十两])\s*(天|日|周|星期|个?月|年)')
_RE_BARE_WINDOW = re.compile(r'(?:最近|近|这)\s*(一|半|两|几)?\s*(天|日|周|星期|个?月|年)')
_RE_EN_RECENT = re.compile(
    r'\b(recent(?:ly)?|these\s+days|last\s+few\s+days|latest)\b', re.I)
_RE_EN_WINDOW = re.compile(
    r'\b(?:last|past|recent)\s+(\d+)\s+(day|week|month|year)s?\b', re.I)
# ★ 2026-11-06：**绝对日期**（"2026-10-24" / "10月24日" / "10-24"）。
#   病灶：T7 时间题进入率只有 .533 —— 问"10-24 那天做了什么"时，下面所有正则一条都不匹配，
#   于是被判成"非时间查询"、回落到纯相关性排序，返回 05 月的记录（实测差半年）。
#   实测证据：eval/20261106-lis-fix/eval-qbank/t7-routing-debug.md
_RE_ABS_YMD = re.compile(r'(20\d{2})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})\s*[日号]?')
_RE_ABS_MD = re.compile(r'(?<![\d.])(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]')
# 裸 "10-24"：只收"至少一侧是两位数"的写法，避开 "步骤1-2" / "1-2条" 这类区间
_RE_ABS_DASH = re.compile(r'(?<![\d./-])(\d{1,2})[-/](\d{1,2})(?![\d./-])')
# ★ 2026-10-12：**锚定式相对词 → 天数**。这一档是"检测 4 条用例里挂掉 3 条"补的：
#   `前天` / `上个月` / `昨天` 这些**语义上就是时间窗口**（"前天"= 最近 1 天），
#   但它们不含"最近/近/这"这三个字，早先的正则一条都匹配不到 ——
#   于是"我上个月说的那个方案"被判成**非时间查询**，又回到按相关性排（打脸现场之一）。
# ⚠️ 但**不能**把 `上次` 收进来：`上次那个插件方案` 是"回溯指代"，不是时间窗口 ——
#   把它当窗口会让"上次"变成"只要新的"，那正是本块最怕的误判。
_REL_DAY_WORDS = (
    ('大前天', 3), ('前天', 2), ('昨天', 1), ('昨儿', 1), ('昨日', 1), ('昨晚', 1),
    ('今天', 1), ('今日', 1), ('今早', 1), ('今儿', 1), ('今晚', 1), ('当天', 1),
)
_REL_SPAN_WORDS = (
    ('上上个月', 60), ('上个月', 30), ('上月', 30), ('这个月', 30), ('本月', 30),
    ('上上周', 14), ('上周', 7), ('这周', 7), ('本周', 7), ('上个星期', 7),
    ('上星期', 7), ('这星期', 7), ('本星期', 7),
    ('去年', 365), ('今年', 365), ('上年', 365), ('本年', 365),
)
# ⚠️ 匹配顺序必须**长的在前**：`大前天` 里含 `前天`、`上上个月` 里含 `上个月`。
#    实测踩过：表按短的排，`前天生成的图片` 返回 days=2（对），但 `大前天` 也会
#    被 `前天` 先截胡 → days=2（错，应为 3）。所以下面排序而不是手写顺序。
_REL_DAY_WORDS = tuple(sorted(_REL_DAY_WORDS, key=lambda kv: -len(kv[0])))
_REL_SPAN_WORDS = tuple(sorted(_REL_SPAN_WORDS, key=lambda kv: -len(kv[0])))


# Phase2 池的**下限**（不是上限）。实际池 = max(它, final_topk, mmr_pool)：
# 20 这个数字当年是"只交付 20 条"的硬编码上限，2026-09-26 改成下限。
# 老语义的害处见 retrieve() 里 phase2_topk 的注释（静默截断让"池子多大才够"
# 这类测量得出假结论）。
# 为什么放大不花钱：phase2_rank 对**全部候选**都算了分，top_k 只决定返回多少。
# Phase2 池的绝对上限，防大库上无界放大内存。当前候选量（5,871 行库 ≈ 1.5k 候选）
# 远低于它，正常调用碰不到；碰到会在 rank_stats["pool_capped"] 里报出来。
_PHASE2_POOL_MAX = 2000

# ★ 2026-11-05：**小库不截断**的阈值。
#   Phase1 的 1000 上限是给「万条级库」准备的省时手段，不是给「千条级库」的。
#   实测（20 道真题、本库 998 条）：把上限压到 100，top-10 少掉 12%（有的题丢 3~4 条）。
#   本库 998 条时 cap_bound=false、全部进精排；一旦越过 1000，
#   低热度且措辞不重合的记忆就会开始被静默截掉（FTS 只补词面命中的，补不了纯改写）。
#   所以：库不超过这个值时，直接把上限放到全库条数 —— 少一次「库刚过千就开始丢记忆」的坑。
#   5000 以上仍然靠上限 + FTS，再往上该上 ANN（见 ROADMAP P1-5）。
_NO_TRUNC_MAX = 5000

# ---------- ★ 2026-11-05 阶段 2：四路候选生成的参数（路1 语义在本文件实现）----------
# 每路 top-k：四路并集约 400~800 条进融合池，**与库大小无关** —— 这才是阶段 2 的目的：
# 让「候选池 = 1000 上限」从检索路径里彻底消失（见 HANDOFF §1/§3）。
# config 键 `retrieval.cand_per_route`（读取入口：`cand_per_route()`）。
_CAND_N = 200
# 融合池安全阀（**不是**召回上限）：只防某一路异常返回全库（例如索引坏了返回全表）。
# config 键 `retrieval.cand_pool_max`（读取入口：`cand_pool_max()`）。
_CAND_POOL_MAX = 1000
# 语义路「全库向量矩阵」的规模上限：超过就**跳过这一路**（返回 None），留给阶段 3 的 ANN。
# 为什么是 5 万：5 万 × 1024 维 float64 ≈ 410MB，建矩阵/常驻内存都会开始线性咬人；
# 到那个规模该换 sqlite-vec / FAISS HNSW（HANDOFF §9），接口不变、调用方不返工。
_FULLVEC_MAX_ROWS = 50000

_TOPK_FINAL = 5
_MIN_SIM_THRESHOLD = 0.15   # 低于此值视为"无有效匹配"，不进入 Final Top-N

# ---------- ★ 2026-12-08：B2 融合修复（开关 `features.retrieval_b2`，**默认关**）----------
#
# 治的病（实测，见 `docs/reports/检索AB-四路对五路-20261207.md` 与
# `docs/reports/生产检索评估-20261207.md` 的弱点清单）：
#   ① RRF 号称「等权」，实际是**按条数加权**：语义路固定出 200 条、词法常常只有
#      7~129 条、时间路 0 条。A7-002 就是典型——词法第 6 名（唯一捞到金标的一路）
#      进 312 条融合池后被稀释到第 35 名。
#   ② Phase2 只按余弦 + heat/count 排，**进池后名次由余弦单独决定**：结构路
#      （词法/实体/时间）就算把条目送进池，也发不出第二声。于是"找到了但排不进前 10"。
#
# B2 的两处改动（**只在开关打开时生效**，关闭时连一次 list 拷贝/浮点加法都不发生）：
#   B2-1 每路配额 `_B2_ROUTE_QUOTA`：融合前把每路名次表截到 100 条再走 RRF。
#        → 四路在融合里的「票数」接近了，不再是"谁出得多谁说话"。
#        实测：只做配额（B1）召回 0 收益，但把候选池从 ~300 压到 ~180（顺带省延迟）；
#        与 B2-2 合用时 MRR 再 +0.012。所以它并进同一个开关，不单独上线。
#   B2-2 Phase2 融合名次加分 `_B2_FUSE_WEIGHT`：
#        score = sim + α·heat + β·count + recency + 近期 + 标目 + **w × 名次归一**
#        名次归一 = 1 − (融合名次 − 1)/(N − 1) ∈ [0,1]（N = 进 Phase2 的候选数，
#        融合名次 = 候选在 `build_candidates_from_routes` 输出里的下标）。
#        → 只**加**不减：融合第 1 名最多 +0.10、最后一名 +0。余弦仍是主项（同量纲），
#          融合名次只负责"余弦分接近时，把结构路挣来的名次还回去"。
#        为什么用**归一化名次**而不是 RRF 原始分：RRF 分 ≈ 1/(60+rank)，量级 0.01~0.08，
#        还随"参与融合的路数"漂移，和余弦（0~1）不同量纲，直接加权等于没加。
#        权重敏感性（留出 44 题、开重排）：0.05 / 0.10 / 0.15 三档 R@5 与 MRR
#        **完全一致**，所以 0.10 不是调出来的数，是实验 B 臂的原始取值。
#
# ⚠️ 明确**不动**：RRF 的 k=60、跨路权重、cross-encoder 重排、池 30、相似度阈值、
#    去重、MMR、预算裁剪。B2 只改「谁进池」和「Phase2 怎么给名次」这两处。
# ⚠️ 第二段融合（`fuse_routes`）每路只有 20 条（`routes.VEC_N/ENT_N/TIME_N/LEX_N`），
#    本身就远小于配额 100 —— 所以配额只在**第一段（候选层）**起作用，不是漏了。
_B2_ROUTE_QUOTA = 100
_B2_FUSE_WEIGHT = 0.10

# ---------- ★ 2026-12-08：词法并集候选池（开关 `features.lexical_union` / env `LIBMEM_LEX_UNION`，**默认关**）----------
#
# 依据 `docs/reports/原文索引全量实验-20261208.md`（44 题留出集 · 只读沙箱快照）：
#   · 词法单路口径下，摘要路 S 的 R@10 = 65.9%，原文路 R 单独只有 54.5%（现状索引）~61.4%（全量索引）；
#   · 但「S ∪ R 的**集合池**」覆盖 72.7%（现状索引）/75.0%（全量索引）；
#   · 把并集当**候选池**交给一次 cross-encoder 重排：S50 → 72.7%、U70 → 79.5%（现状索引）/
#     81.8%（全量索引）、U100 → 81.8%（现状索引）/84.1%（全量索引，+11.4 点，5 涨 0 跌）。
#   · 串接名次（S 在前、R 独有在后）**不重排**时与 S 逐位相同（"只加在表尾 = 没加"），
#     所以本开关的收益必须靠下游重排兑现，不能当成"名次表一变就涨"。
#
# 原文路单独当交付路不行（45.5/54.5，低于 S 的 61.4/65.9）—— 它的合理角色是**补候选**，
# 这就是本开关唯一做的事：词法路名次表从「一张表」变成「两张表的串接」
#     union = S（`fts_search`，摘要，原名次）++ R（`raw_search`，原文，**独有**的按原序）
# 去重后作为词法路名次表，原样进 RRF / Phase2 / 重排。**不做第五路投票**（第五路会稀释
# 四路，见查询级路由里 `catalog_search` 的注释），也不改任何融合公式。
#
# ⚠️ 默认关：关掉 = 逐字回到 2026-12-08 的行为（只按查询语言选一张表，见 `pick_lexical`）。
#   打开：config.yaml `features: lexical_union: true`（**改完必须重启桥**）；
#        或环境变量 `LIBMEM_LEX_UNION=1`（进程级，最高优先；`=0` 强制关）；
#        或单次调用 `retrieve(q, lexical_union=True)`（仅供 A/B 与测试）。
#   回退：改回 false / 删掉该键 / `LIBMEM_LEX_UNION=0` / `LIBMEM_DISABLE=lexical_union`。
#
# ⚠️ 与 B2 叠加（实测见报告）：B2-1 在融合前把**每路**名次表截到 `_B2_ROUTE_QUOTA`=100 条；
#   本并集是"S 全部命中在前、R 独有追加在后"，S 命中数 ≥100 时 R 独有段会被**整段截掉**，
#   并集退化成 S（收益归零）。两者要同时用，须先调大配额或改并集结构。
# ⚠️ 已知代价：并集最多 2k 条（每路 k=200）→ 词法路候选约 +99%，候选池/Phase2 成本随之上升；
#   另有一次额外的原文 FTS 查询（单查询 +1.6~4ms 量级）。下游 `cand_pool_max` 安全阀兜底。
_LEX_UNION_ENV = "LIBMEM_LEX_UNION"

# ---------- 进程内候选向量缓存 LRU 上限 ----------
# 2026-09-24 加：A4 修复时顺带加 LRU。10 万行常驻 1024 维向量 ≈ 400MB，
# 5000 是 5 倍于 Phase1 上限（1000）的余量，正常不会触发淘汰。
_CANDIDATE_VEC_LRU_MAX = 5000

# ---------- Embedding 后端配置 ----------
#
# 主后端：llama.cpp 的 bge-m3（OpenAI 兼容 /v1/embeddings）
# 嵌入后端：llama.cpp 的 bge-m3（唯一后端；Ollama 兜底已于 2026-09-22 移除）
#
# 为什么换成 llama.cpp（2026-09-21 实测，见 README「检索为什么是 2.1 秒」）：
#   Ollama      平均 3081ms / 热态 2163ms
#   llama.cpp   平均   96ms / 热态   18ms      —— 快约 30 倍
# 而且两个后端算出的向量**余弦相似度 0.999988 ≈ 1.0**，所以既有向量缓存不用重建。
#
# Ollama 那 2.1 秒与文本长度/条数几乎无关（1 个字符也要 2.1s），是它的请求开销，
# 不是模型计算 —— 所以只能在传输层解决，换个后端立刻好。
_LLAMA_EMBED_BASE = "http://127.0.0.1:18099"
_EMBED_MODEL = "bge-m3"
_EMBED_CACHE: dict[str, list[float]] = {}    # text → vec 缓存
_EMBED_LOCK = threading.Lock()

# 健康缓存：llama 后端挂掉后，短时间内不再每次重试（避免每次都白等一个超时）
_LLAMA_DOWN_UNTIL = 0.0
_LLAMA_RETRY_AFTER = 30.0

# 批量接口参数（可被 config.retrieval 覆盖）
_EMBED_BATCH = 64       # 单次请求送多少条文本
_EMBED_WORKERS = 4      # 并行批次上限

# ---- cross-encoder 重排序服务（第 4 项，2026-09-26 加）----
# 单独一个 llama-server 进程跑 bge-reranker-v2-m3，**不走 8089 的 router**：
# router 是 `--models-max 1`，走它每次重排都要卸载 LLM 再装载 reranker（每次几秒）。
# 启动：dsh-cold-memory-watcher\bin\start-bge-rerank.ps1
_LLAMA_RERANK_BASE = "http://127.0.0.1:18098"
_RERANK_MODEL = "bge-reranker-v2-m3"
# 文档侧截断长度：服务端 ctx-size=1024，中文最坏 1 字符≈1 token，留足余量。
_RERANK_DOC_CHARS = 512
# 健康缓存：重排服务挂掉后短时间内不再每次白等一个超时（同嵌入侧的 _LLAMA_DOWN_UNTIL）
_RERANK_DOWN_UNTIL = 0.0


def _cfg_int(key: str, default: int) -> int:
    try:
        from services.shared.config.loader import get_config
        v = ((get_config() or {}).get("retrieval", {}) or {}).get(key, default)
        return max(1, int(v))
    except Exception:
        return default


def _cfg_int0(key: str, default: int) -> int:
    """读一个**允许为 0** 的整数配置（0 通常表示"关闭"）。

    ⚠️ 为什么不能直接用 `_cfg_int`：它内部是 `max(1, int(v))` —— 它服务的键
    （池子大小、批量、条数）确实都"至少 1"。但拿它读 `0 = 关闭` 的开关，
    **默认值 0 会被静默改成 1**，于是"默认关闭"变成"默认打开"，
    而且**不报错**（2026-10-02 加 `expand_window` 时实测发现）。

    ⇒ 规则：**语义上可以取 0 的键，一律用这个读**；其余仍用 `_cfg_int`。
    """
    try:
        from services.shared.config.loader import get_config
        v = ((get_config() or {}).get("retrieval", {}) or {}).get(key, default)
        return max(0, int(v))
    except Exception:
        return default


def _cfg_str(key: str, default: str) -> str:
    try:
        from services.shared.config.loader import get_config
        v = ((get_config() or {}).get("retrieval", {}) or {}).get(key, default)
        return str(v) if v else default
    except Exception:
        return default


_FTS_READY_CACHE: Optional[bool] = None


def _fts_ready() -> bool:
    """FTS5 预筛表是否可用（进程内缓存一次）。

    缓存是必要的：`retrieve()` 每次调用都会问一次，而这是个 SQLite 查询。
    进程内缓存意味着"库在进程运行期间新建了 FTS 表"不会被察觉 —— 可以接受：
    MCP 每次启动都会走 `ensure_schema()` → `ensure_fts()`，所以正常路径下
    第一个 `retrieve()` 时表已经在了。
    """
    global _FTS_READY_CACHE
    if _FTS_READY_CACHE is None:
        try:
            from services.B3_header_engine import fts_available
            _FTS_READY_CACHE = bool(fts_available())
        except Exception:
            _FTS_READY_CACHE = False
    return _FTS_READY_CACHE


def _cfg_bool(key: str, default: bool) -> bool:
    """读 retrieval 段里的布尔开关。接受 true/false、1/0、yes/no 三种写法。"""
    try:
        from services.shared.config.loader import get_config
        v = ((get_config() or {}).get("retrieval", {}) or {}).get(key, default)
        if isinstance(v, bool):
            return v
        return str(v).strip().lower() in ("1", "true", "yes", "on")
    except Exception:
        return default


def _cfg_float(key: str, default: float) -> float:
    try:
        from services.shared.config.loader import get_config
        v = ((get_config() or {}).get("retrieval", {}) or {}).get(key, default)
        return float(v)
    except Exception:
        return default


def b2_enabled(explicit: Optional[bool] = None) -> bool:
    """B2 开关的最终状态：显式参数 > `features.retrieval_b2` > 默认关。

    优先级与项目里其他功能开关一致（`features.enabled()` 内部已经是
    「环境变量 LIBMEM_DISABLE 最高 > config.yaml > 代码 DEFAULTS」）。
    读不到 features 模块（或它自己抛错）时**按关处理** —— 宁可不生效，也别误开。

    Args:
        explicit: `None` = 听配置；`True/False` = 本次调用强制（A/B 与测试用）。
            这是「同一次运行内配对」的入口：不用改 config、不用重启，两组可以贴着跑。
    """
    if explicit is not None:
        return bool(explicit)
    try:
        from services.shared import features
        return bool(features.enabled("retrieval_b2"))
    except Exception:                          # noqa: BLE001 - 开关坏了不许拖垮检索
        return False


def lex_union_enabled(explicit: Optional[bool] = None) -> bool:
    """词法并集开关的最终状态：显式参数 > `LIBMEM_LEX_UNION` > `features.lexical_union` > 默认关。

    三层优先级，理由各不相同：
      1. `explicit`（True/False）—— **单次调用强制**，供同运行内 A/B 与测试；
         不读环境、不读配置，两组可以贴着跑，不受配置开关影响。
      2. 环境变量 `LIBMEM_LEX_UNION`（`1/true/yes/on` 开，`0/false/no/off` 关）——
         进程级"不碰配置试一下"，也方便沙箱/CI 起一个打开实例；
         除这两个集合外的值**不认**（静默落到下一层），免得一个笔误把开关打开。
      3. `features.lexical_union`（config.yaml，**改完必须重启桥**）—— 持久选择，默认 False。
         读不到 features 模块（或它自己抛错）时**按关处理** —— 宁可不生效，也别误开。

    Args:
        explicit: `None` = 听环境/配置；`True/False` = 本次调用强制。
    """
    if explicit is not None:
        return bool(explicit)
    raw = (os.environ.get(_LEX_UNION_ENV) or "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    try:
        from services.shared import features
        return bool(features.enabled("lexical_union"))
    except Exception:                          # noqa: BLE001 - 开关坏了不许拖垮检索
        return False


# ---------- ★ 2026-12-10：检索侧主体过滤（开关 `features.subject_gate`，**1.5 默认开**）----------
#
# ## 治的病（bench v2 实测，见 `docs/reports/bench-v2-云端facts-20261210.md` §七）
#   facts 把 `subject attribute value` 一起写进索引，等于把「同值不同主体」的两句在词法上
#   拧到一起：相似对象 12 对里，诱饵泄漏从 8/12 升到 **9/12**（P09「我弟也拖到凌晨一点才睡」
#   被 facts 顶进 top-5）。而 G1 只往 `fact_status` 写状态、**检索侧没有任何一处读 subject**
#   —— 主体拆得再细，检索也不认。
#
# ## 本块只做一件事
#   查询侧先认「这句话问的是谁」，候选层把**明确属于别的主体**的条目去掉。
#   关闭时 `retrieve()` 一次都不调用（连一次 `unicodedata.normalize` 都不发生）。
#
# ## 三条纪律（每条都对应一个失效形态）
#   ① **1.5 默认开**：关掉（显式 False / env=0）时行为与改动前逐字一致。
#   ② **无主体信号 → 不启用**（只加不减）：认不出问的是谁，就按原样检索，
#      绝不因为"没认出"而删候选。
#   ③ **无 facts 的条目不受影响**：facts 是这张网唯一的抓手；没有它的条目
#      （生产当前绝大多数）照常进候选、照常排序 —— 这一条保证新开关不会变成"全局改召回"。
#
# ## 主体怎么认（受控词表 + 确定性规则，不做语义猜测）
#   * `__self__`（我）：我/本人/自己/用户/我方/用户自己 —— 与 B8
#     `write_side_status._SELF_SUBJECTS` **同一张表**，改一边必须改另一边（有单测断言）。
#   * **自我所属对象**（`我的猫`/`我的用药`/`我的路由器`/`我的主力机`…）也归 `__self__`：
#     「我的」= 说话人自己的对象，不是"别人"。facts 里这类主体占大头（56 条里 33 条），
#     若按字面「只留 subject∈{我}」会把宠物/用药/路由器全部删掉 —— 那不是修误连，是砍召回。
#   * **他人主体**（`我弟`/`我妈`/`我老婆`/`同事`/`邻居`/`公司`…）是受控表里**真实出现过**
#     的写法，不做同义词外推（`妹妹` 不自动并到 `我妹`；宁可漏，不许猜）。
#   * **对象主体**（`小模型`/`路由器` 这类技术对象）**不算他人**：它是"东西"，不是"别人"。
#     第一人称查询不会因为它不是「我」就删它（G1 真实库断点里这一类主体最多）。
#
# ## 查询侧怎么认（保守优先，拿不准就关）
#   1. 找"他人"提及；**被否定的提及不算**：`我老婆那个别算进来`（col-14）、
#      `不是公司的`（col-15）—— 这两句的真实主体恰恰是「我」，把否定词当成主体
#      会当场把金标删掉。否定窗 = 提及前 6 字 / 后 8 字内出现 别算/不算/不是/除了…
#   2. 有且只有 1 个未被否定的他人 → 按该主体（`按该主体` 方向）。
#      多个不同他人 → **歧义，不启用**（宁可不过滤，也不替用户挑一个）。
#   3. 没有他人、但有第一人称信号（我/我的/我家/本人/自己）→ 按 `__self__`。
#   4. 都没有 → 不启用。
#
# ## 过滤口径（为什么不硬删所有非 self）
#   * 目标 `__self__`：只删「**所有** facts 都属于他人主体」的条目；混主体条目
#     （同段里既有我、也有我弟）保留 —— 删掉会连带删掉同一段里的自我事实。
#     对象主体条目（`小模型`）也保留。
#   * 目标 = 某他人：删掉「有 facts 但不含该主体」的条目（问的是弟弟，就不能交我的话）。
#   * **兜底（防误杀）**：候选池里一条属于目标主体的 facts 都没有时，本块自动失效
#     （`why=no_matching_facts`）。没有可保留的对象时硬过滤 = 清空候选，
#     与「优先保召回」相悖；这时退回不过滤，并在 `rank_stats` 里如实报出来。
#
# ## 开关与回退
#   * `config.yaml`：`features: subject_gate: true`（**改完必须重启桥**）；
#   * 环境变量 `LIBMEM_SUBJECT_GATE=1`（进程级最高优先；`=0` 强制关）；
#   * 单次调用 `retrieve(q, subject_gate=True)`（A/B 与测试，不碰配置）；
#   * 回退：改回 false / 删键 / `LIBMEM_SUBJECT_GATE=0` / `LIBMEM_DISABLE=subject_gate`。
_SUBJECT_GATE_ENV = "LIBMEM_SUBJECT_GATE"
_SUBJECT_GATE_KEY = "__self__"
#: 第一人称受控别名。与 `B8_catalog.write_side_status._SELF_SUBJECTS` 同表
#: （`test/test-subject-gate.py` 断言两边一致，防止漂移成"两套我"）。
_SELF_SUBJECTS = ("我", "本人", "自己", "用户", "我方", "用户自己")
#: 明确"他人/别的主体"的受控词表：只收这批语料与真实库里**真实出现过**的写法。
#: `我同事` 与 `同事` 都收：前者按「去我前缀」归到同一个键（见 `subject_owner`）。
_OTHER_SUBJECT_WORDS = (
    "我弟", "我哥", "我姐", "我妹", "我爸", "我妈", "我老婆", "我老公",
    "我儿子", "我女儿", "我朋友", "我同事",
    "同事", "邻居", "公司", "老板",
)
#: 否定/排除标记：出现在主体提及附近时，说明"不是问这个主体"。
#: 只收**复式词**（不收裸「别」），避免把「我弟别的方面」误判成否定。
#: ⚠️「不是」只放**前置**窗口：`不是公司的`（col-15）是排除；而 `我弟不是学生`
#:   是陈述弟弟，不是"排除弟弟"——后置「不是」若也算否定，就会把主体认错。
_SUBJECT_NEG_PRE = ("不是", "除了", "排除", "除外", "别把", "别带", "别拿",
                    "不带", "不算")
_SUBJECT_NEG_POST = ("别算", "不算", "不要", "除了", "排除", "除外", "不带")
#: 兼容旧名（报告/单测里引用过）：两侧合起来仍是一张"否定词"表。
_SUBJECT_NEGATIONS = tuple(dict.fromkeys(_SUBJECT_NEG_PRE + _SUBJECT_NEG_POST))
#: 查询里出现这些词 = 第一人称信号（"我们" 也按自我侧：记忆主体是说话人自己）。
_SELF_QUERY_MARKERS = ("我", "本人", "自己", "咱", "俺")
#: 第一人称领属前缀（`我的猫`/`我家路由器`）：归自我侧。
_SELF_POSSESSIVES = ("我的", "我家", "我们")

_SELF_NORMS = frozenset()
_OTHER_NORMS: tuple = ()
_OTHER_NORM_SET: frozenset = frozenset()


def _subject_norm(text) -> str:
    """主体归一：NFKC（全半角）→ 去所有空白 → 小写。只用于**比较**，不改原文。"""
    s = unicodedata.normalize("NFKC", str(text or ""))
    return re.sub(r"\s+", "", s).lower()


def _init_subject_tables() -> None:
    """常量表是 tuple，模块导入时就该定下来；单独函数只为让下面的定义读起来更清楚。"""
    global _SELF_NORMS, _OTHER_NORMS, _OTHER_NORM_SET
    _SELF_NORMS = frozenset(_subject_norm(x) for x in _SELF_SUBJECTS)
    _OTHER_NORMS = tuple(sorted((_subject_norm(x) for x in _OTHER_SUBJECT_WORDS),
                                key=len, reverse=True))
    _OTHER_NORM_SET = frozenset(_OTHER_NORMS)


_init_subject_tables()


def subject_owner(text) -> str:
    """把 facts.subject / 查询主体归成**主体键**（`__self__` / 他人键 / 对象名）。

    规则（确定性，无模型）：
      * 第一人称（我/本人/用户…）→ `__self__`；
      * 第一人称领属的对象（`我的猫`/`我的用药`/`我的路由器`/`我家路由器`）→ `__self__`
        —— 「我的」= 说话人自己的对象，与「我」同属自我侧；
      * 明确他人（`我弟`/`我妈`/`我老婆`/`同事`/`邻居`/`公司`…）→ 该他人的键。
        `我同事` 与 `同事` 归到同一个键（去「我」前缀，只对表里同时存在裸写法的词）；
      * 其余（`小模型` 这类对象）→ 原样归一后的串。
    """
    n = _subject_norm(text)
    if not n:
        return ""
    if n in _SELF_NORMS:
        return _SUBJECT_GATE_KEY
    for head in _OTHER_NORMS:
        if n.startswith(head):
            # 「我同事」与「同事」是同一主体：裸写法也在表里时去掉「我」前缀
            if head.startswith("我") and head[1:] in _OTHER_NORM_SET:
                return head[1:]
            return head
    if any(n.startswith(p) for p in _SELF_POSSESSIVES):
        return _SUBJECT_GATE_KEY
    return n


def _is_other_owner(owner: str) -> bool:
    """该主体键是否属于**他人**（人/别人的对象/公司），而不是"我"或技术对象。"""
    if not owner or owner == _SUBJECT_GATE_KEY:
        return False
    if owner in _OTHER_NORM_SET:
        return True
    return any(owner.startswith(h) for h in _OTHER_NORMS)


def detect_query_subject(query_text: str) -> dict:
    """认「这句话问的是谁」。返回一个可解释的判定字典（不调模型、<1ms）。

    返回键：
      * `enabled`：本块是否可用（False = 只加不减，按原样检索）；
      * `target`：目标主体键（`__self__` / `我弟` / `同事` …）；未启用时为空；
      * `why`：`first_person` / `other_subject` / `no_subject_signal` /
        `ambiguous_other_subjects`；
      * `mentions`：命中的他人提及（含位置，供报告逐条核对）；
      * `excluded`：被否定/排除掉的提及（col-14/col-15 的证据就记在这里）。
    """
    q = _subject_norm(query_text)
    mentions: list[dict] = []
    for head in _OTHER_NORMS:
        start = 0
        while True:
            i = q.find(head, start)
            if i < 0:
                break
            mentions.append({"word": head, "start": i, "end": i + len(head)})
            start = i + len(head)
    # 去掉被更长提及完整覆盖的短提及（`我同事` 命中后不再把里面的 `同事` 记一次）
    mentions = [m for m in mentions
                if not any(o is not m
                           and o["start"] <= m["start"] and o["end"] >= m["end"]
                           and (o["end"] - o["start"]) > (m["end"] - m["start"])
                           for o in mentions)]
    live: list[dict] = []
    excluded: list[dict] = []
    for m in mentions:
        pre = q[max(0, m["start"] - 6):m["start"]]
        post = q[m["end"]:m["end"] + 8]
        neg = next((x for x in _SUBJECT_NEG_PRE if x in pre), None)
        if neg is None:
            neg = next((x for x in _SUBJECT_NEG_POST if x in post), None)
        item = dict(m, negation=neg)
        (excluded if neg else live).append(item)
    base = {"mentions": mentions, "excluded": excluded}
    if live:
        owners = []
        for m in live:
            key = subject_owner(m["word"])
            if key and key not in owners:
                owners.append(key)
        if len(owners) == 1:
            return dict(base, enabled=True, target=owners[0], why="other_subject")
        return dict(base, enabled=False, target="", why="ambiguous_other_subjects")
    if any(w in q for w in _SELF_QUERY_MARKERS):
        return dict(base, enabled=True, target=_SUBJECT_GATE_KEY, why="first_person")
    return dict(base, enabled=False, target="", why="no_subject_signal")


def subject_gate_enabled(explicit: Optional[bool] = None) -> bool:
    """主体过滤开关的最终状态：显式参数 > `LIBMEM_SUBJECT_GATE` > `features.subject_gate`。

    优先级与 `lex_union_enabled` 一致：
      1. `explicit`（True/False）—— 单次调用强制，供同运行内 A/B（不读环境/配置）；
      2. 环境变量 `LIBMEM_SUBJECT_GATE`（1/true/yes/on 开，0/false/no/off 关；其它值不认）；
      3. `features.subject_gate`（config.yaml，**改完必须重启桥**）—— 持久选择，**1.5 默认 True**。

    读不到 features 模块（或它自己抛错）时**按关处理** —— 宁可不生效，也别误开。
    """
    if explicit is not None:
        return bool(explicit)
    raw = (os.environ.get(_SUBJECT_GATE_ENV) or "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    try:
        from services.shared import features
        return bool(features.enabled("subject_gate"))
    except Exception:                          # noqa: BLE001 - 开关坏了不许拖垮检索
        return False


# ---------- ★ 2026-12-10：facts 重排门控（开关 `features.rerank_facts_gate`，**1.5 默认开**）----------
#
# ## 治的病（沙箱实测，见 `docs/reports/方案C-facts重排门控-20261210.md`）
#   全量 facts（1211 条记忆 / 2483 条事实）有两个互相矛盾的读数，且**同源**：
#     * 44 题留出集：重排能看到 facts 时 **37/37**，看不到时 **39/40**（零回退）；
#     * 值探针 60 条（直接拿 facts 的 value 当查询）：重排能看到 facts 时 **41/56/56**，
#       看不到时 **19/34/39**（@1 差 22 条）。
#   机制是同一个：facts 拼进重排文本后，**值类查询**靠它对准了参数值，**语义类查询**被
#   "事实串"（subject attribute value date）带偏 —— 后者在 44 题上表现为 3 掉 2 涨。
#   方案 A（facts 一律不进重排）选了零回退那一侧，代价是把值探针的 +22 全丢了。
#
# ## 本块做什么（只改"重排这一环读到哪份文本"）
#   查询是**值类** → 重排文本 = `summary + facts + entities`（恢复方案 C 的收益面）；
#   其他查询     → 重排文本 = `summary + entities`（= 方案 A 的现状，facts 不进重排）。
#   facts **仍留在 FTS 索引里**（数据层，不归本开关管）→ 词法路照样能靠 facts 命中；
#   候选向量也仍按 `_candidate_text()`（摘要+实体）算 —— 本开关不碰向量、不碰候选池。
#
# ## 为什么只裁"重排文本"，不裁候选向量/全库矩阵
#   候选向量与 `_build_fullvec_matrix()` 是**进程级缓存**（按 `(行数, 写纪元)` 与文本
#   hash 缓存，缓存键里没有"口径"这一维）。按查询逐次切换文本会让全库矩阵在两种口径间
#   抖动、语义路结果不可复现。重排文本**每次调用现拼**、不缓存，是唯一能安全做
#   "按查询分流"的那一层。→ 本开关的语义是：值类查询把 facts 从"索引证据"升回
#   "重排证据"，不是让 facts 在库里消失。
#
# ## 值类判定（两条，任一命中即算；见 `value_query_hits()`）
#   ① **词面**：查询含 `_VALUE_QUERY_WORDS` 里的词（多少/是哪个/版本/阈值/路径/开关/许可/几…）。
#   ② **值形状**：查询**没有疑问标记**（？/吗/呢/怎么/为什么/哪些/什么/谁/是否/来着/哪/几/多少…）
#      且是**值片段**（长度 ≤ 14 字，或含数字/英文/路径符号/计量单位；总长 ≤ 40）——
#      典型是直接把一个值/短语当查询（`200行/25KB`、`data/cold_vault/`、`每轮对话结束自动追加`）。
#   ② 是必需的，不是锦上添花：60 条值探针里 **0 条**含 ① 的词，只按 ① 判会把全部探针判成
#   "非值类"，facts 一条都进不了重排，@1 就回落到 19/60（= 方案 A 口径）。
#
# ## 三条纪律
#   ① **1.5 默认开**：关掉（显式 False / env=0）时 `_rerank_docs()` 走原路径，
#      重排文本与方案 A **逐字相同**（facts 不进重排）。
#   ② **只减不猜**：不改候选、不改排序池、不改交付条数，只决定重排看哪份文本。
#   ③ **可观测**：开关打开时 `rank_stats["rerank_facts_gate"]` 记 `value_query/rule/words/
#      shape` —— 诊断时能直接看出"这条查询为什么读了 facts"。
#
# ## 回滚
#   `features.rerank_facts_gate=false` / 删键 / `LIBMEM_RERANK_FACTS_GATE=0` /
#   `LIBMEM_DISABLE=rerank_facts_gate` → 立刻回到方案 A（秒级，不用重建索引）。

_RERANK_FACTS_GATE_ENV = "LIBMEM_RERANK_FACTS_GATE"
_RERANK_FACTS_GATE_RULE_ENV = "LIBMEM_FACTS_GATE_RULE"

# ① 词面：问值/问版本/问阈值/问路径/问开关/问许可…（用户口径原话：多少/是什么/版本/阈值/
#    路径/开关/许可/哪个/几）。"几"单字足够：它只在数量/次数/时间间隔的语境里出现。
_VALUE_QUERY_WORDS = (
    "多少", "多大", "多久", "多远", "几", "哪个", "哪一", "哪几", "哪层",
    "是什么", "叫什么", "是啥", "啥", "版本", "阈值", "路径", "开关",
    "许可", "端口", "型号", "编号",
)
# ② 值形状：没有疑问标记 + 短片段（或含数字/英文/路径/单位这类"值标记"）。
#    为什么不是"只要无疑问标记"：那样任何陈述句查询（更别提一大段话）都会被判成值类。
_QUESTION_MARKS = (
    "？", "?", "吗", "呢", "怎么", "为什么", "如何", "哪些", "什么", "谁",
    "是否", "有没有", "来着", "哪", "几", "多少",
)
_VALUE_SHAPE_MAX_CHARS = 40      # 超过这个长度一律不算"值片段"
_VALUE_SHAPE_SHORT_CHARS = 14    # 片段长度（边界实测 12~16 都能覆盖 60/60 条值探针）
_VALUE_SHAPE_MARKER = re.compile(r"[0-9A-Za-z_/\\.~`'\"=<>≥≤+%:：，,、（）()\[\]{}#\-—]")
_VALUE_SHAPE_UNITS = ("KB", "MB", "GB", "TB", "%", "token", "Token", "行", "字", "次",
                      "天", "月", "年", "分钟", "秒", "小时", "篇", "条", "个", "级")
# 规则档位：word = 只按词面；shape = 只按值形状；word+shape = 默认（两条任一命中）。
_VALUE_QUERY_RULES = ("word", "word+shape", "shape")


def rerank_facts_gate_enabled(explicit: Optional[bool] = None) -> bool:
    """facts 重排门控的最终状态：显式参数 > `LIBMEM_RERANK_FACTS_GATE` > 配置。

    优先级与 `subject_gate_enabled` / `lex_union_enabled` 一致：
      1. `explicit`（True/False）—— 单次调用强制，供同运行内 A/B（不读环境/配置）；
      2. 环境变量 `LIBMEM_RERANK_FACTS_GATE`（1/true/yes/on 开，0/false/no/off 关；
         其它值不认，继续往下走）；
      3. `features.rerank_facts_gate`（config.yaml，**改完必须重启桥**）—— 持久选择，**1.5 默认 True**。

    读不到 features 模块（或它自己抛错）时**按关处理** —— 关着就是方案 A 的现状。
    """
    if explicit is not None:
        return bool(explicit)
    raw = (os.environ.get(_RERANK_FACTS_GATE_ENV) or "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    try:
        from services.shared import features
        return bool(features.enabled("rerank_facts_gate"))
    except Exception:                          # noqa: BLE001 - 开关坏了不许拖垮检索
        return False


def _value_query_rule() -> str:
    """判定档位（`LIBMEM_FACTS_GATE_RULE`，缺省 `word+shape`）。

    为什么留这个环境变量：沙箱要能量"只按词面/只按值形状"各值多少分，否则报告里
    "② 是必需的那条"就只是断言。生产只认缺省档，不暴露到 config。
    """
    raw = (os.environ.get(_RERANK_FACTS_GATE_RULE_ENV) or "").strip().lower()
    return raw if raw in _VALUE_QUERY_RULES else "word+shape"


def value_query_hits(query_text: str, rule: Optional[str] = None) -> dict:
    """值类判定（**只此一处**，闸门与诊断共用同一份结果）。

    返回 `{value_query, rule, words, question_marks, shape}`：
      * `words`：命中的词面词（按 `_VALUE_QUERY_WORDS` 顺序，去重后原样列出）；
      * `question_marks`：命中的疑问标记 —— 有它就说明"这是一句问句"，交给词面判；
      * `shape`：值形状是否成立（无疑问标记 + 长度 ≤ 40）。
    `rule` 不传时读 `LIBMEM_FACTS_GATE_RULE`（缺省 `word+shape`）。
    """
    q = (query_text or "").strip()
    rule = rule or _value_query_rule()
    words, seen = [], set()
    for w in _VALUE_QUERY_WORDS:
        if w in q and w not in seen:
            seen.add(w)
            words.append(w)
    marks = [m for m in _QUESTION_MARKS if m in q]
    # 值片段：短（≤14 字）或含值标记（数字/英文/路径符号/计量单位）—— 两者都要无疑问标记。
    short_fragment = 0 < len(q) <= _VALUE_SHAPE_SHORT_CHARS
    has_marker = bool(_VALUE_SHAPE_MARKER.search(q)) or any(u in q for u in _VALUE_SHAPE_UNITS)
    shape = ((not marks) and 0 < len(q) <= _VALUE_SHAPE_MAX_CHARS
             and (short_fragment or has_marker))
    if rule == "word":
        hit = bool(words)
    elif rule == "shape":
        hit = bool(shape)
    else:
        hit = bool(words) or bool(shape)
    return {"value_query": bool(hit), "rule": rule, "words": words,
            "question_marks": marks, "shape": bool(shape)}


def is_value_query(query_text: str, rule: Optional[str] = None) -> bool:
    """查询是不是"问值"（True = 重排该看 facts）。"""
    return value_query_hits(query_text, rule)["value_query"]


def _coerce_facts(raw) -> list:
    """把一行的 `facts` 收成 list[dict]；坏数据/空 → []（绝不因 facts 拖垮检索）。

    两种形态都接：DB 里的 JSON 字符串（`get_by_ids` 不解码 facts）与内存里的 list。
    """
    if not raw:
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:                      # noqa: BLE001
            return []
    if not isinstance(raw, (list, tuple)):
        return []
    return [f for f in raw if isinstance(f, dict)]


def subject_gate_plan(query_text: str) -> dict:
    """算一次判定，供**候选层**与**交付层**共用（同一份判定，不重复检测）。"""
    plan = detect_query_subject(query_text)
    plan["mode"] = "filter"
    return plan


def apply_subject_gate_plan(plan: dict, rows: list, *, stage: str = "") -> tuple:
    """按 `plan` 过滤一行批（候选层/交付层共用），返回 `(kept, stats)`。

    过滤口径见上方模块注释「过滤口径」一节：
      * 目标 `__self__`：删「有 facts 且**所有** facts 都属于他人」的条目；
      * 目标他人 T：删「有 facts 但不含 T」的条目；
      * 无 facts 的条目原样保留（这条是"不影响生产绝大多数条目"的保证）；
      * 目标主体在池里一条 facts 都没有 → 自动失效（`no_matching_facts`）。
    """
    stats = {
        "stage": stage, "enabled": bool(plan.get("enabled")),
        "target": plan.get("target") or "", "why": plan.get("why") or "",
        "before": len(rows), "after": len(rows),
        "with_facts": 0, "matched": 0, "dropped": 0,
        "dropped_ids": [], "dropped_subjects": [],
    }
    if not plan.get("enabled") or not rows:
        return rows, stats
    target = plan["target"]
    kept: list = []
    dropped: list = []
    with_facts = matched = 0
    for r in rows:
        facts = _coerce_facts(r.get("facts"))
        if not facts:
            kept.append(r)
            continue
        with_facts += 1
        owners = [subject_owner(f.get("subject")) for f in facts]
        if target in owners:
            matched += 1
            kept.append(r)
            continue
        if target == _SUBJECT_GATE_KEY:
            # 自我目标的保守口径：只删"整条都属于他人"的条目；技术对象主体保留
            if owners and all(_is_other_owner(o) for o in owners):
                dropped.append(r)
            else:
                kept.append(r)
        else:
            # 他人目标：问的是他，就不该交"我/别的对象"的事实
            dropped.append(r)
    stats.update(with_facts=with_facts, matched=matched, after=len(kept),
                 dropped=len(dropped))
    if with_facts and not matched:
        # 池里没有任何目标主体的 facts → 硬过滤等于清空候选，退回不过滤（优先保召回）
        stats.update(enabled=False, why="no_matching_facts",
                     after=len(rows), dropped=0)
        return rows, stats
    stats["dropped_ids"] = [str(r.get("memory_id") or "") for r in dropped[:20]]
    subs: list[str] = []
    for r in dropped:
        for f in _coerce_facts(r.get("facts")):
            s = str(f.get("subject") or "")
            if s and s not in subs:
                subs.append(s)
    stats["dropped_subjects"] = subs[:20]
    return kept, stats


def apply_subject_gate(query_text: str, rows: list, *, stage: str = "") -> tuple:
    """`subject_gate_plan()` + `apply_subject_gate_plan()` 的便捷入口（测试/单次调用用）。"""
    return apply_subject_gate_plan(subject_gate_plan(query_text), rows, stage=stage)


# ---------- ★ 2026-12-10：版本链相邻扩召回（开关 `features.version_chain`，**默认关**）----------
#
# ## 治的病（bench v2 实测，见 `docs/reports/核心检索洞修复-20261210.md`）
#   「**最新一版不再重复主题词**」造成的跨版本指代洞。金标
#   `再后来我全量加密后同步到云端。` 是「存储方案」这条槽的**第 3 版**：
#     · 第 1 版 `我记忆全部放本地 SQLite。`   ← 含查询词「记忆」，排第 **1**
#     · 第 3 版 `再后来我全量加密后同步到云端。` ← 没有「记忆/存储」，摘要只写「加密并同步到云端」
#   于是同一句金标卡住 3 道题（`s存储方案-cur`、`mh-健身-存储方案`、`mh-存储方案-咖啡`）：
#   它 Phase2 余弦排 **58/62**，摘要 FTS 与原文 FTS 两路都 **0 命中**（两路索引里都没有
#   「记忆/存在」这两个词），加宽交付箱子（k=12/50）也够不到。**答案其实就在
#   「同一条槽的下一版」**，而这条槽关系 G1 已经写在 `fact_status` 里了 ——
#   检索侧此前一次都没读过它。
#
# ## 本块只做一件事
#   交付顺序前 `_CHAIN_ANCHOR_SCAN` 条里，凡**查询词真的命中过**（词法路命中）的条目，
#   若它属于某条**版本链**（`fact_status` 里同一 `(subject_key, attribute)` 且 ≥2 版），
#   就把同链**池里还没有**的版本按**新→旧**补到它紧后面。
#   查询里有「回溯指代」（`之前/以前/原来…`）时，才额外把**深埋在窗口外**的同链版本挪上来。
#   关闭时一次都不读 `fact_status`，行为与改动前逐字一致。
#
# ## 三条纪律（每条都对应一个失效形态）
#   ① **默认关**：`features.version_chain=false`（缺省）时本块一行都不执行。
#   ② **只加不减、不猜，且必须有词法证据**：只用 `fact_status` 里**已存在**的链；
#      链外条目一条不删；**没有词法命中的链一律不扩** —— 这是实测出来的闸门：
#      不加它时，"旅行题里的居住地链""主食题里的用药链"会被顺带扩进来，
#      各插 2~5 条，把本来排第 9/10 的金标挤出去（4 道回归：`s主食-tl`、`s旅行-tl`、
#      `mh-住址-主食`、`mh-主食-通勤`）。加上词法闸门后这 4 道全部恢复。
#   ③ **有预算上限**：一次检索最多新增 `_CHAIN_MAX_INSERTS` 条、挪 `_CHAIN_MAX_MOVES` 条，
#      每条链最多看 `_CHAIN_MAX_MEMBERS` 个成员 —— 真实库里一条槽可能几十版，全搬回来会把
#      5 条箱子占满。这是"扩召回"不是"换交付"。
#
# ## 为什么是**新→旧**而不是旧→新
#   现状题（`我记忆存在哪？`）要的是最新状态；时间线题（`怎么变的？`）要的是全部版本，
#   两种题型都希望最新那条离问题最近。历史顺序由交付层的状态行（G2）交代。
#
# ## 开关与回退
#   * 环境变量 `LIBMEM_VERSION_CHAIN=1`（进程级，最高优先；=0 强制关）；
#   * 单次调用 `retrieve(q, version_chain=True)`（A/B 与测试，不碰配置）；
#   * `config.yaml`：`features: version_chain: true`（需同时在 `features.DEFAULTS`
#     里登记该键，否则 `features.enabled()` 按未知键=关处理 —— 这是故意的：
#     没登记就不许被配置误开）；
#   * 回退：改回 false / 删键 / `LIBMEM_VERSION_CHAIN=0` / `LIBMEM_DISABLE=version_chain`。
_CHAIN_ENV = "LIBMEM_VERSION_CHAIN"
#: 只看交付顺序前多少条当"锚点"。取 10：k10 的箱子是 10 条，锚点必须在箱子之内才有意义；
#: 而 5 条箱子（current/colloquial）的题只受 ≤5 名锚点影响，插入点在 6 名以后不改变交付。
_CHAIN_ANCHOR_SCAN = 10
#: 一条链最多看几个成员（取离锚点最近的这么多版）。
_CHAIN_MAX_MEMBERS = 6
#: 一次检索最多往池里**新增**几条（硬预算，防真实库长链把箱子占满）。
_CHAIN_MAX_INSERTS = 6
#: 一次检索最多把几条**深埋**的已有成员挪上来（挪动会推后面的人，预算比新增更紧）。
_CHAIN_MAX_MOVES = 2
#: 名次 < 这个值的成员**不重排**（5 条箱子的题只受前 5 名影响；10 条箱子受前 10 名影响）。
_CHAIN_KEEP_TOP = 10
#: 「回溯指代」词：出现时题目问的是**沿革/上一版**，这时才允许把深埋的同链版本挪上来。
#: 与 B 线 `subject_gate` 的受控词表同一纪律：只收真实问法里出现过的写法，不做同义外推。
_CHAIN_PREV_SIGNALS = ("之前", "以前", "原来", "上次", "先前", "此前",
                       "上一版", "前一次", "上一次", "过去")
_CHAIN_CACHE: dict = {'key': None, 'by_mid': {}, 'chains': {}}


def _chain_prev_signal(query_text: str) -> bool:
    """查询里是否出现「回溯指代」词（决定要不要把深埋的同链版本挪上来）。"""
    q = query_text or ""
    return any(w in q for w in _CHAIN_PREV_SIGNALS)


def version_chain_enabled(explicit: Optional[bool] = None) -> bool:
    """版本链开关的最终状态：显式参数 > `LIBMEM_VERSION_CHAIN` > `features.version_chain` > 关。

    优先级与 `lex_union_enabled` / `subject_gate_enabled` 一致（三层，理由同它们）。
    未在 `features.DEFAULTS` 登记的键由 `features.enabled()` 按关处理 —— 宁可不开。
    """
    if explicit is not None:
        return bool(explicit)
    raw = (os.environ.get(_CHAIN_ENV) or "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    try:
        from services.shared import features
        return bool(features.enabled("version_chain"))
    except Exception:                          # noqa: BLE001 - 开关坏了不许拖垮检索
        return False


def _version_chain_map() -> tuple:
    """读 `fact_status` → `(by_mid, chains)`；按 `(库行数, 写纪元)` 缓存。

    * `chains`: `{(subject_key, attribute): [memory_id, ...]}`（按 value_date/seq 升序，
      **只留 ≥2 个成员**的槽 —— 单版槽没有"相邻版本"可言）。
    * `by_mid`: `{memory_id: [(subject_key, attribute), ...]}`（只含上面留下的槽）。

    表不存在 / 读失败 → `({}, {})`：本块整体等同没开。**绝不抛**。
    缓存键与 `_route_objects()` 同口径（`count_total() + write_epoch()`）：G1 打标是
    在写入路径上用 `INSERT/UPDATE` 完成的，行数不一定变，所以必须带写纪元。
    """
    from services.B3_header_engine import count_total, write_epoch
    try:
        key = (count_total(), write_epoch())
    except Exception:                          # noqa: BLE001
        key = None
    if key is not None and _CHAIN_CACHE.get('key') == key:
        return _CHAIN_CACHE.get('by_mid') or {}, _CHAIN_CACHE.get('chains') or {}
    by_mid: dict = {}
    raw_chains: dict = {}
    try:
        from services.B3_header_engine import get_conn
        conn = get_conn()
        try:
            rows = conn.execute(
                "SELECT memory_id, subject_key, attribute FROM fact_status "
                "ORDER BY subject_key, attribute, value_date, seq").fetchall()
        finally:
            conn.close()
        for r in rows:
            mid = str(r['memory_id'] or '')
            attr = str(r['attribute'] or '')
            if not mid or not attr:
                continue
            ck = (str(r['subject_key'] or ''), attr)
            members = raw_chains.setdefault(ck, [])
            if mid not in members:
                members.append(mid)
            keys = by_mid.setdefault(mid, [])
            if ck not in keys:
                keys.append(ck)
    except Exception:                          # noqa: BLE001 - 没表=没有链关系
        raw_chains, by_mid = {}, {}
    chains = {k: v for k, v in raw_chains.items() if len(v) >= 2}
    by_mid = {m: [k for k in ks if k in chains] for m, ks in by_mid.items()}
    _CHAIN_CACHE.update({'key': key, 'by_mid': by_mid, 'chains': chains})
    return by_mid, chains


def apply_version_chain(ranked: list, *, filters: Optional[dict] = None,
                        allowed_ids: Optional[set] = None,
                        lex_hits: Optional[set] = None,
                        prev_signal: bool = False,
                        stats: Optional[dict] = None) -> list:
    """把「**查询词真的命中的那条版本**」所属链的其它版本，按**新→旧**补到它后面。

    Args:
        ranked: 交付顺序（`fuse_routes` 之后、去重/截断之前的整条列表）。
        filters: 调用方的显式过滤（新取回的成员必须过同一套过滤，防旁路）。
        allowed_ids: 显式过滤允许集（有的话，成员必须落在集合内）。
        lex_hits: **词法路**命中的 memory_id 集合（摘要 FTS ∪ 原文 FTS）。
            ★ 这是本块的**触发闸门**：只有"查询词真的出现在这条记忆的索引文本里"的锚点，
            才认为它是这条链的**话题入口**。理由是本块治的病本身：
            旧版含主题词（`记忆`）、新版不含 → 词法命中的一定是旧版，正好当入口。
            反过来，靠语义/热度偶然进前 10 的链（旅行题里的"居住地"、主食题里的"用药"）
            词法上根本没命中，扩它只会把别的题的金标挤出去（实测 4 道回归就是这么来的）。
            空集合 = 没有词法证据 = 本块不生效（只加不减）。
        prev_signal: 查询里是否有**回溯指代**（`之前/以前/原来/上次/先前…`）。
            只有这种题才允许把**深埋**的同链成员挪上来：题目问的就是"上一版/沿革"，
            挪动是把答案送到读者面前；不带动词的时间题/现状题一律只插不挪。
        stats: 诊断字典；非 None 时写 `stats['version_chain']`。

    Returns: 新的列表（同一个对象被就地修改后返回 —— 调用方拿到的就是它）。

    行为细节（都可从 `stats` 复核）：
      * 锚点集合 = 前 `_CHAIN_ANCHOR_SCAN` 条里**词法命中过**的条目所属的链，
        按最佳名次排序依次处理；
      * 每条链：池里没有的成员 → `get_by_ids()` 取回整行**插到锚点之后**
        （新→旧，过 `filters` / `allowed_ids`）；只有 `prev_signal` 时，才把
        名次 ≥ `_CHAIN_KEEP_TOP` 的**深埋**成员往前挪（窗口内的成员一律不重排）；
      * 总新增 ≤ `_CHAIN_MAX_INSERTS`，总挪动 ≤ `_CHAIN_MAX_MOVES`，
        每条链成员 ≤ `_CHAIN_MAX_MEMBERS`。
    """
    if not ranked:
        return ranked
    if not lex_hits:
        return ranked
    by_mid, chains = _version_chain_map()
    if not by_mid:
        return ranked

    def _mid(it) -> str:
        return str(it.get('memory_id') or '')

    # 1) 锚点：前 N 条里**词法命中过**的条目所属的链，按最佳名次排序（同一链只算一次）
    order: list = []
    for i, it in enumerate(ranked[:_CHAIN_ANCHOR_SCAN]):
        mid = _mid(it)
        if mid not in lex_hits:
            continue
        for ck in by_mid.get(mid) or []:
            if ck not in order:
                order.append(ck)
    if not order:
        return ranked

    cache = {_mid(it): it for it in ranked}
    inserted = moved = 0
    per_chain: list = []

    def _index_of(mid: str):
        """当前列表里 `mid` 的位置；没有返回 None（**每次重算**，不用过期下标）。"""
        for i, it in enumerate(ranked):
            if _mid(it) == mid:
                return i
        return None

    for ck in order:
        members = list(chains.get(ck) or [])
        if len(members) < 2:
            continue
        # 该链现有成员位置（**每轮重算**：前面链的插入会让名次漂移）
        pos = {}
        for i, it in enumerate(ranked):
            m = _mid(it)
            if m in members and m not in pos:
                pos[m] = i
        if not pos:
            continue
        # 长链截断：只保留**离锚点最近**的 `_CHAIN_MAX_MEMBERS` 个成员
        keep = members
        if len(members) > _CHAIN_MAX_MEMBERS:
            anchor_m = min(pos, key=lambda m: pos[m])
            a_i = members.index(anchor_m)
            lo = max(0, a_i - _CHAIN_MAX_MEMBERS // 2)
            keep = members[lo:lo + _CHAIN_MAX_MEMBERS]
        _che_at_start = (inserted, moved)

        # ---- A) 补**最新一版**（本块治的病就是"最新版不再重复主题词"）----
        newest = keep[-1]
        if newest not in pos and inserted < _CHAIN_MAX_INSERTS:
            anchor_pos = min(pos.values())          # 该链已出现的最好名次
            target = anchor_pos + 1                 # 紧跟在锚点后面
            row = None
            try:
                from services.B3_header_engine import get_by_ids
                got = get_by_ids([newest]) or []
                row = dict(got[0]) if got else None
            except Exception:                        # noqa: BLE001 - 取不到就不补
                row = None
            if (row is not None and _mid(row) == newest
                    and (allowed_ids is None or newest in allowed_ids)
                    and _row_passes_filters(row, filters)):
                row.setdefault('_score', 0.0)
                row['chain_expanded'] = True
                cache[newest] = row
                ranked.insert(target, row)
                inserted += 1

        # ---- B) 回溯题才把**历次版本**挪上来（题目问的就是"最近一次改变之前"）----
        #   两个条件缺一不可：
        #     ① `prev_signal`（查询里有回溯指代）—— 只有这种题才在问沿革；
        #     ② **最新一版已经在窗口里**（`< _CHAIN_KEEP_TOP`）—— 说明这条链确实是本题
        #        的主题，且读者已经拿到"现在是什么"，现在要补的是"之前是什么"。
        #   只挪深埋（≥ `_CHAIN_KEEP_TOP`）的成员，窗口内的顺序一律不动。
        if (prev_signal and moved < _CHAIN_MAX_MOVES
                and len(keep) >= 2 and keep[-1] in pos
                and pos[keep[-1]] < _CHAIN_KEEP_TOP):
            keep_set = set(keep)
            for m in list(reversed(keep))[1:]:       # 由新到旧，跳过最新那版
                if moved >= _CHAIN_MAX_MOVES:
                    break
                cur = _index_of(m)
                if cur is None or cur < _CHAIN_KEEP_TOP:
                    continue
                anch = min(i for i, it in enumerate(ranked) if _mid(it) in keep_set)
                target = anch + 1
                if cur <= target:
                    continue
                ranked.pop(cur)
                ranked.insert(target, cache[m])
                moved += 1

        # 诊断只记**真的动过**的链（"块"建了但没落位不算触发）
        if (inserted, moved) != _che_at_start:
            per_chain.append({'chain': list(ck), 'members': len(members),
                              'newest': newest,
                              'inserted': inserted - _che_at_start[0],
                              'moved': moved - _che_at_start[1]})
    if stats is not None and (inserted or moved):
        stats['version_chain'] = {
            'enabled': True, 'anchors': len(order), 'inserted': inserted,
            'moved': moved, 'chains': per_chain[:6],
            'max_inserts': _CHAIN_MAX_INSERTS, 'max_moves': _CHAIN_MAX_MOVES,
            'keep_top': _CHAIN_KEEP_TOP, 'max_members': _CHAIN_MAX_MEMBERS,
        }
    return ranked


def _b2_quota_lists(ranked_lists: list, quota: int = _B2_ROUTE_QUOTA) -> list:
    """B2-1：每路名次表截到 `quota` 条，空表丢弃（顺序不变）。

    与实验 `scratch/libmem-wp/retrieval-ab/ab_lib.py::rrf_fuse_ab` 的截断**逐字同一逻辑**：
    `cut = list(lst)[:quota]`，非空才保留。只在开关打开时被调用，
    所以关闭时**连一次 list 拷贝都不发生**（原列表直接进 `rrf_fuse`）。
    """
    out = []
    for lst in ranked_lists or []:
        cut = list(lst)[:max(1, int(quota))]
        if cut:
            out.append(cut)
    return out


def _recent_bonus(row: dict, now_ts: float) -> float:
    """★ V1.1 近期加成：近 `recent_window_days` 天内被检索/采用过 → +`recent_bonus`。

    数据源是 `last_hit_epoch`（B3 `update_heat_count` 在升温时写）。**不是** `updated_at` ——
    后者会被衰减任务刷成当下，代表"热度基准时刻"，语义不同。

    失败一律返回 0.0：这一项是旁路增强，坏掉不许影响检索（与 rerank 的 fail-open 同一条纪律）。
    """
    bonus = _cfg_float('recent_bonus', _RECENT_BONUS)
    if bonus <= 0:
        return 0.0
    try:
        ts = float(row.get('last_hit_epoch') or 0.0)
    except (TypeError, ValueError):
        return 0.0
    if ts <= 0:
        return 0.0
    window = _cfg_float('recent_window_days', _RECENT_WINDOW_DAYS) * 86400.0
    return bonus if (now_ts - ts) <= window else 0.0


def _min_sim_threshold() -> float:
    """Phase2 的最低相似度阈值（可配：`retrieval.min_sim_threshold`，缺省 0.15）。

    ★ 2026-10-10 移植自 `LibMem-AML`（参赛版 2026-10-03）：由常量改成可配。

    为什么值得配：这个阈值的合理取值**取决于嵌入服务是否健康** —— 嵌入服务
    挂掉落 hash 兜底时余弦全是噪声，0.15 会把每一条都判成"无有效匹配"。
    护栏（阈值只降噪、不清零）见 `phase2_rank`；这条配置项让不同库规模 /
    不同语言各自调阈值，而不必改代码。

    配置读不到（键写错、类型不对、config 没装）时退回常量 —— 阈值算不出来
    不该让检索失败。
    """
    try:
        return float(_cfg_float("min_sim_threshold", _MIN_SIM_THRESHOLD))
    except Exception:            # noqa: BLE001
        return _MIN_SIM_THRESHOLD


def _facts_text(r: dict) -> str:
    """把 facts[] 压成一段可检索文本；空/坏数据返回 ""（绝不因 facts 拖垮检索）。

    facts 可能是 DB 里的 JSON 字符串，也可能是内存里的 list；两种都接。
    只取 subject/attribute/value —— source_quote 是审计用，进索引会重复原文。
    """
    raw = r.get("facts")
    if not raw:
        return ""
    if isinstance(raw, str):
        try:
            import json as _json
            raw = _json.loads(raw)
        except Exception:                          # noqa: BLE001
            return raw[:300]
    if not isinstance(raw, (list, tuple)):
        return ""
    parts = []
    for f in raw:
        if isinstance(f, dict):
            seg = " ".join(str(f.get(k) or "").strip()
                           for k in ("subject", "attribute", "value", "date"))
        else:
            seg = str(f or "").strip()
        if seg:
            parts.append(seg)
    return " ".join(parts)


def _candidate_text(r: dict) -> str:
    """候选条目用于生成向量/重排的文本（摘要 + 核心实体），全流程唯一入口。

    ★ 2026-12-10（方案 A，用户拍板）：**facts 只进 FTS/索引文本，不进重排文本**。
      列入选理由：全量 facts 进重排后 44 题 @5 从 39 掉到 37（回退 2 题），
      而值探针 @1 从 20 涨到 41 —— 收益与回退同源（都是「重排看到 facts」）。
      改成 summary+entities 后 44 题回到 39/40；facts 仍由 B3 的 FTS 索引承载
      （`_facts_index_text`），词法路照样能命中参数值。
      回滚到「facts 进重排」只需把 `_facts_text(r)` 加回这一行。
    """
    return ((r.get("summary") or "") + " "
            + " ".join(r.get("core_entities") or [])).strip()


def _candidate_text_with_facts(r: dict) -> str:
    """`summary + facts + entities` —— 2026-12-08 口径的候选文本（方案 C 专用）。

    只在 `features.rerank_facts_gate` 打开**且查询是值类**时，由 `_rerank_docs()` 拿来
    当重排文本（= 值类查询恢复"重排能看到 facts"这一收益）。除此之外全流程仍走
    `_candidate_text()`（摘要+实体），所以本函数**不影响向量、不影响索引**。
    facts 为空时它与 `_candidate_text()` 只差一个空格。
    """
    return ((r.get("summary") or "") + " " + _facts_text(r) + " "
            + " ".join(r.get("core_entities") or [])).strip()


# ---------- 交付层近似去重（2026-10-24）----------
#
# 问题（实测）：同一段对话被提炼成两条摘要时，两条会**一起被召回** —— 记忆库的
# top-1 / top-2 就是两条几乎一样的"梳理记忆插件状态"，一次交付 5 个名额被吃掉 3 个。
# 状态机治不了这个（两条的 heat/count 本来就相近），必须在**交付层**只留一条。
#
# 判定用字符 bigram 的 Jaccard：不调模型、不依赖向量缓存，中文按字切足够用；
# 只对"已经排好序的最终列表"做，成本 = O(交付条数²)，可忽略。
def _bigrams(text: str) -> set:
    t = re.sub(r"\s+", "", (text or "").lower())
    if len(t) <= 1:
        return {t} if t else set()
    return {t[i:i + 2] for i in range(len(t) - 1)}


def _near_dup_text(a: str, b: str, threshold: float) -> bool:
    ga, gb = _bigrams(a), _bigrams(b)
    if not ga or not gb:
        return False
    return len(ga & gb) / len(ga | gb) >= threshold


def dedupe_near(items: list, threshold: float = 0.9,
                stats: Optional[dict] = None) -> list:
    """同一批交付里，近似重复**只保留排在前面的那条**（保序）。

    被丢掉的不删库、不降权，只是这次不再占名额；下次检索仍可能作为替补出现 ——
    避免"误判即丢数据"，也避免重复条目在库里被反复加热。

    2026-10-28 性能：原先每条与已保留的每一条两两比 Jaccard，而 `_bigrams()`
    **在每一对里都把两边重算一遍**（30 条 → 约 435 对 → 870 次 `re.sub` + 建 set，
    实测 13.5ms）。这里改成：

      * bigram 集合**每条只建一次**（O(n) 次正则，而不是 O(n²) 次）；
      * 先做长度比预筛 —— 集合 Jaccard 有硬上界 `J(A,B) ≤ min(|A|,|B|)/max(|A|,|B|)`，
        比值不超过阈值的一对**不可能达标**，一次除法就能跳过绝大多数 pair；
      * 用 `|A∩B| / (|A|+|B|−|A∩B|)` 算 Jaccard，不再构造并集。

    判定口径与旧实现对同一输入**逐条等价**（scratch/verify_dedupe_equiv.py 校验）。
    """
    kept, dropped = [], []
    # 与 kept 平行：(bigram 集合, 基数) —— 只算一次，供后续所有 pair 复用
    kept_bags: list[tuple[frozenset, int]] = []
    for it in items:
        bags = _bigrams(_candidate_text(it))
        size = len(bags)
        dup = False
        if size:
            for other, other_size in kept_bags:
                # 长度比预筛：J ≤ min/max，比值低于阈值时必然不达标
                if size < other_size:
                    if size / other_size < threshold:
                        continue
                elif other_size / size < threshold:
                    continue
                inter = len(bags & other)
                if inter and inter / (size + other_size - inter) >= threshold:
                    dup = True
                    break
        if dup:
            dropped.append(it.get("memory_id"))
            continue
        kept.append(it)
        kept_bags.append((bags, size))
    if stats is not None:
        stats["near_dedupe"] = {"enabled": True, "threshold": threshold,
                                "kept": len(kept), "dropped": len(dropped),
                                "dropped_ids": dropped[:10]}
    return kept


def _llama_embed_batch(texts: list, timeout: float = 60.0) -> list:
    """调 llama.cpp 的 OpenAI 兼容批量接口 /v1/embeddings。

    实测：8 条 2444ms 是 Ollama 的量级；llama.cpp 单条 18~96ms，
    且批量一次请求即可拿回全部向量。

    Returns: 与 texts 等长的列表，失败位置为 None；整体不可用返回全 None。
    """
    global _LLAMA_DOWN_UNTIL
    texts = list(texts)
    if not texts:
        return []
    if time.time() < _LLAMA_DOWN_UNTIL:
        return [None] * len(texts)
    try:
        r = requests.post(
            f"{_cfg_str('embed_llama_base', _LLAMA_EMBED_BASE)}/v1/embeddings",
            json={"model": _EMBED_MODEL, "input": texts},
            timeout=timeout,
        )
        if r.status_code == 200:
            data = r.json().get("data") or []
            # OpenAI 格式带 index，按 index 归位以免顺序错乱
            out: list = [None] * len(texts)
            for i, item in enumerate(data):
                idx = item.get("index", i)
                if isinstance(idx, int) and 0 <= idx < len(texts):
                    out[idx] = item.get("embedding")
            if any(v is not None for v in out):
                return out
    except Exception:
        pass
    # 标记一段时间内不再尝试，让调用方直接走 hash 兜底
    _LLAMA_DOWN_UNTIL = time.time() + _LLAMA_RETRY_AFTER
    return [None] * len(texts)


def _fallback_embed(text: str) -> list[float]:
    """hash embedding fallback（384 维，确定性）"""
    dim = 384
    h = hashlib.sha256(text.encode()).digest()
    return [(h[i % 32] - 128) / 128.0 for i in range(dim)]


def _embed_text(text: str, use_cache: bool = True) -> list[float]:
    """文本→向量。llama.cpp bge-m3 → Ollama → hash 兜底。

    带线程安全缓存：同一个文本的向量只请求一次后端。
    实测（2026-09-21）：llama.cpp 热态 18ms，Ollama 2163ms，两者向量余弦 0.999988。
    """
    # 先查缓存
    if use_cache:
        with _EMBED_LOCK:
            if text in _EMBED_CACHE:
                return _EMBED_CACHE[text]

    # 唯一后端：llama.cpp（bge-m3，127.0.0.1:18099）
    # 原 Ollama 兜底已移除：它固定 2.1s，且已不随开机启动，留着只会在 llama
    # 挂掉时白等一个超时，最后还是落到 hash 兜底。
    vec = None
    got = _llama_embed_batch([text])
    if got:
        vec = got[0]
        if vec is not None and len(vec) != 1024:
            vec = None      # 维度不符宁可走兜底，也不要污染缓存

    if vec is not None:
        if use_cache:
            with _EMBED_LOCK:
                _EMBED_CACHE[text] = vec
        return vec

    # 最后兜底：hash embedding
    fb = _fallback_embed(text)
    if use_cache:
        with _EMBED_LOCK:
            _EMBED_CACHE[text] = fb
    return fb


def _cosine_sim(a: list[float], b: list[float]) -> float:
    """余弦相似度"""
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def _vec_norm(v: list) -> float:
    return math.sqrt(sum(x * x for x in v))


def _dot(a: list, b: list) -> float:
    """点积：sum(map(mul)) 比生成器表达式快约 3 倍（无 numpy 环境下的主力）"""
    return sum(map(_mul, a, b))


def _phase2_batch_cosine(query_vec: list, query_norm: float,
                         vecs: list) -> Optional[list[float]]:
    """一次矩阵乘法算完 n 条候选的余弦，等价于逐条 `_dot / (na*nb)`。

    返回 `None` = **调用方必须回退纯 Python 旧逻辑**（不是"结果为空"，两者语义不同；
    调用方据此逐条走 `_dot` 老路，不抛错、不丢条目）。触发回退的情形：
      · numpy 未安装 / 被 `LIBMEM_PHASE2_NUMPY=0` 关掉；
      · 向量参差不齐或维度与 query 不符（`asarray` 会抛，或 shape 对不上）；
      · 点积/模长出现 NaN/Inf（宁可走能如实传播 NaN 的旧路径）；
      · 任何意料之外的异常 —— 加速器坏了绝不许把检索拖垮。

    数值等价性（为什么 top-k 不会抖）：
      候选向量来自 embed_cache，落盘格式是 float32（`array('f')`），float32 → float64
      **精确无损**；query 向量本来就是 float64。所以 float64 矩阵乘的点积与
      `sum(map(mul, ...))` 只差求和顺序（相对误差 ~1e-16 量级），而 `_sim` 会
      `round(sim, 4)`、排序键 `_score` 也 round 到 4 位 —— 两条路径逐条相同。

    为什么用 float64 而不是 float32：float32 尾数只有 24 位，点积在 1024 维上
    的累积误差可达 ~1e-6，靠近 top-k 边界时会真的改变排序；float64 的误差比
    round(4) 的量化台阶小 10 个数量级，等价性是可证的，不是"大概率"。
    """
    if not _PHASE2_NUMPY_ENABLED or _np is None or not vecs:
        return None
    try:
        q = _np.asarray(query_vec, dtype=_np.float64)
        if q.ndim != 1:
            return None
        mat = _np.asarray(vecs, dtype=_np.float64)
        if mat.ndim != 2 or mat.shape[0] != len(vecs) or mat.shape[1] != q.shape[0]:
            return None
        dots = mat @ q                                   # 全部候选的点积，一次 BLAS
        cnorms = _np.sqrt(_np.einsum('ij,ij->i', mat, mat))   # 对应旧 `_vec_norm(v)`
        denom = cnorms * float(query_norm)
        sims = _np.zeros_like(dots)                      # 旧语义：分母为 0 → sim=0.0
        with _np.errstate(divide='ignore', invalid='ignore'):
            _np.divide(dots, denom, out=sims, where=(denom != 0.0))
        if not bool(_np.all(_np.isfinite(sims))):
            return None
        return sims.tolist()
    except Exception:                                    # noqa: BLE001 - 回退，不外抛
        return None


# ---------- 进程内候选向量缓存（文本感知 + LRU） ----------
# A4 根因：原键只用 memory_id，重提炼后 summary/core_entities 变了但进程内还拿旧向量。
# 现在键是 (memory_id, text_hash)，命中时比对 hash，不一致自动重算。
# 同时加 LRU 上限：10 万行常驻 ≈ 400MB，5000 是 Phase1 上限的 5 倍余量。

class _CandidateVecCache:
    """进程内候选向量缓存，带文本感知和 LRU 上限。

    文本感知：memory_id 是 date#entry_id 的 md5，重提炼不会变，
    但 summary/core_entities 会变（UPSERT 覆盖内容字段、保留运行时状态）。
    所以只按 memory_id 查缓存会返回旧向量 —— 这是 A4 的根因。
    """
    def __init__(self, max_size: int = _CANDIDATE_VEC_LRU_MAX):
        self._store: _OrderedDict[str, tuple[str, list]] = _OrderedDict()
        self._max = max_size
        self._lock = threading.Lock()

    def get(self, mid: str, expected_hash: str) -> list | None:
        """返回向量；若 mid 存在但 hash 不匹配，返回 None（让调用方重算）。"""
        with self._lock:
            got = self._store.get(mid)
            if got is None:
                return None
            stored_hash, vec = got
            if stored_hash != expected_hash:
                del self._store[mid]
                return None
            self._store.move_to_end(mid)
            return vec

    def put(self, mid: str, text_hash: str, vec: list) -> None:
        with self._lock:
            self._store[mid] = (text_hash, vec)
            self._store.move_to_end(mid)
            while len(self._store) > self._max:
                self._store.popitem(last=False)

    def invalidate(self, mid: str) -> None:
        with self._lock:
            self._store.pop(mid, None)

    def clear(self) -> None:
        with self._lock:
            self._store.clear()

    def size(self) -> int:
        with self._lock:
            return len(self._store)

# 全局实例 + 模长缓存（模长也按 memory_id 存，向量换了就一起清）
_candidate_vecs = _CandidateVecCache()
_VEC_NORMS: dict[str, float] = {}
_norms_lock = threading.Lock()


def _candidate_norm(mid: str, vec: list) -> float:
    with _norms_lock:
        n = _VEC_NORMS.get(mid)
        if n is None:
            n = _vec_norm(vec)
            _VEC_NORMS[mid] = n
        return n


def invalidate_candidate_cache(mid: str | None = None) -> None:
    """重提炼/重索引后主动清缓存，避免用旧向量。

    mid=None → 清空全部（warm_indexer.index_warm() 重跑后用）；
    mid='xxx' → 只清指定条目（某一行内容变了用）。
    A4 根因就是进程内缓存不感知文本变化，重提炼后还拿旧向量。
    """
    if mid is None:
        _candidate_vecs.clear()
        with _norms_lock:
            _VEC_NORMS.clear()
        # ★ 阶段 2：语义路的全库向量矩阵同样含全库向量，一起丢
        #   （正常由 `(count_total(), write_epoch())` 自动失效；这里是重索引后的显式保险）
        try:
            invalidate_fullvec_cache()
        except Exception:                      # noqa: BLE001 - 定义在后面，极端导入顺序下不致命
            pass
    else:
        _candidate_vecs.invalidate(mid)
        with _norms_lock:
            _VEC_NORMS.pop(mid, None)


def _embed_batch_with_retry(texts: list, depth: int = 3) -> list:
    """批量嵌入 + 失败二分重试。

    唯一后端 llama.cpp；整批失败或部分失败都用二分重试隔离坏条目。
    二分重试的由来：批量接口偶发整批返回 null（历史实测 771 条中曾有
    1 批 64 条失败，起因是一条 NaN 脏文本毒掉整批），直接兜底成 hash 向量
    会让这批记忆永远匹配不上，所以这里二分重试把坏条目隔离出来。
    """
    vecs = _llama_embed_batch(texts)
    if not any(v is None for v in vecs):
        return vecs
    if len(texts) == 1 or depth <= 0:
        return vecs
    mid = len(texts) // 2
    return (_embed_batch_with_retry(texts[:mid], depth - 1)
            + _embed_batch_with_retry(texts[mid:], depth - 1))


def _embed_candidates(candidates: list[dict], workers: Optional[int] = None,
                      batch_size: Optional[int] = None) -> dict:
    """为候选集补齐向量：进程内缓存(文本感知+LRU) → 落盘缓存 → llama 批量接口 → hash fallback

    2026-09-24 改：进程内缓存键从 memory_id 改成 (memory_id, text_hash)，
    命中时比对 hash，重提炼后 summary 变了会自动丢弃旧向量重算 —— 修 A4。

    Returns: 统计字典 {total, from_memory, from_cache, embedded, fallback, elapsed_ms}
    """
    stats = {"total": len(candidates), "from_memory": 0, "from_cache": 0,
             "embedded": 0, "fallback": 0, "elapsed_ms": 0.0}
    if not candidates:
        return stats

    t0 = time.time()
    use_cache = embed_cache.enabled()

    # 1) 进程内已算过的直接跳过（文本感知：hash 不匹配等于没缓存）
    todo = []           # [(memory_id, text, text_hash)]
    for r in candidates:
        mid = r.get("memory_id")
        if not mid:
            continue
        text = _candidate_text(r)
        text_hash = embed_cache.make_key(text)
        cached_vec = _candidate_vecs.get(mid, text_hash)
        if cached_vec is not None:
            stats["from_memory"] += 1
            continue
        # hash 不匹配 → 旧条目已被 _CandidateVecCache 内部删掉，模长也得清
        _VEC_NORMS.pop(mid, None)
        todo.append((mid, text, text_hash))

    # 2) 落盘缓存命中
    misses = []
    if todo:
        cached = embed_cache.get_vectors([t[2] for t in todo]) if use_cache else {}
        for mid, text, text_hash in todo:
            v = cached.get(text_hash)
            if v:
                _candidate_vecs.put(mid, text_hash, v)
                stats["from_cache"] += 1
            else:
                misses.append((mid, text, text_hash))

    # 3) 未命中：llama.cpp 原生批量接口，多批次并行
    if misses:
        bs = batch_size or _cfg_int("embed_batch", _EMBED_BATCH)
        wk = workers or _cfg_int("embed_workers", _EMBED_WORKERS)
        batches = [misses[i:i + bs] for i in range(0, len(misses), bs)]

        def _run_batch(b):
            return b, _embed_batch_with_retry([x[1] for x in b])

        with _futures.ThreadPoolExecutor(max_workers=max(1, min(wk, len(batches)))) as ex:
            for b, vecs in ex.map(_run_batch, batches):
                to_store = []
                for (mid, text, text_hash), v in zip(b, vecs):
                    if v:
                        _candidate_vecs.put(mid, text_hash, v)
                        to_store.append((text_hash, v))
                        stats["embedded"] += 1
                    else:
                        # llama.cpp 不可用 → 384 维 hash 兜底（phase2 会做维度一致性处理）
                        _candidate_vecs.put(mid, text_hash, _fallback_embed(text))
                        stats["fallback"] += 1
                if to_store and use_cache:
                    try:
                        embed_cache.put_vectors(to_store)
                    except Exception:
                        pass  # 缓存写失败不影响检索

    stats["elapsed_ms"] = round((time.time() - t0) * 1000, 1)
    return stats


# ---------- Phase0: Query 预处理（实体 + task_type 提取） ----------
# 2026-09-24 加：Phase1 之前用 jieba + 规则从 query 里抽 core_entities 和 task_type。
# 原因：Phase1 没过滤时返回全库 433 条（10 万行时是 LIMIT 1000），Phase2 要精排太多。
# 这不是让小模型做语义筛选（A/B 实验否掉的路径 B），而是让 SQLite WHERE 先筛一层。
# 确定性规则 + jieba 分词，零 LLM 开销，延迟 <5ms。

_STOPWORDS = frozenset([
    "的", "了", "在", "是", "我", "有", "和", "就", "不", "人", "都", "一", "一个",
    "上", "也", "很", "到", "说", "要", "去", "你", "会", "着", "没有", "看", "好",
    "自己", "这", "他", "她", "它", "那", "这个", "那个", "这些", "那些", "什么",
    "怎么", "为什么", "哪里", "谁", "几", "多少", "可以", "能", "想", "知道", "觉得",
    "问题", "事情", "东西", "时候", "地方", "方法", "办法", "现在", "以后", "之前",
    "刚才", "刚刚", "已经", "还", "但", "而", "或", "与", "及", "并且", "如果", "因为",
    "所以", "但是", "然而", "虽然", "尽管", "不过", "只是", "而且", "或者", "还是",
    "呢", "吧", "吗", "啊", "哦", "呀", "啦", "哈", "嘛", "唉", "喂",
    "把", "让", "给", "用", "做", "写", "读", "看", "想", "问", "答",
    "我们", "你们", "他们", "咱们", "大家", "自己", "别人", "他人",
    "一下", "一点", "一些", "一样", "一起", "非常", "特别", "比较", "更", "最",
    "第一", "第二", "第三", "最后", "开始", "结束",
])

_PRONOUN_STARTS = ("你", "我", "他", "她", "它", "那么", "这个", "那个", "这些", "那些",
                   "我们", "你们", "他们", "咱们")
_VERB_WORDS = ("把", "让", "做", "写", "看", "想", "给", "用", "去", "来", "说", "读", "问", "答")
_QUESTION_ENDINGS = ("吗", "呢", "吧", "么", "了", "啊", "哦", "呀", "啦")

# task_type 关键词映射（确定性规则，不调 LLM）
_TASK_TYPE_KEYWORDS: dict[str, list[str]] = {
    "决策": ["决定", "选", "选择", "方案", "怎么办", "应该", "建议", "好还是", "权衡", "利弊", "决策", "怎么做"],
    "规划": ["计划", "打算", "准备", "要做", "设计", "架构", "蓝图", "路线", "规划", "方案", "先计划", "工作流"],
    "验证": ["测试", "验证", "证明", "确认", "对不对", "是不是", "检验", "核实", "verify", "test"],
    "研究": ["研究", "探索", "学习", "了解", "分析", "调查", "资料", "文献", "research", "原理"],
    "闲聊": ["聊", "说说", "谈谈", "好玩", "有趣", "哈哈", "有意思", "闲聊"],
    "求助": ["帮", "帮忙", "求助", "求救", "解决", "bug", "报错", "error", "失败", "出错"],
    "事实": ["是什么", "是啥", "什么是", "定义", "意思是", "简称", "全称"],
}

# jieba 用户词典：防止专有名词被拆
_JIEBA_USER_DICT = [
    "九出十二归",
    "星海旅人的独白",
    "书房OS",
    "书房 OS",
    "bge-m3",
    "heat count",
    "heat",
    "heat/50",
    "retrieval_hit",
    "core_entities",
    "task_type",
    "time_bucket",
    "phase1",
    "phase2",
    "Phase1",
    "Phase2",
    "B4",
    "B5",
    "B6",
    "B7",
    "MAP",
    "MAP 协议",
    "小模型",
    "agent",
    "Agent",
]


def extract_query_entities(query: str, max_ents: int = 8) -> list[str]:
    """从用户 query 里抽实体候选（jieba 分词 + 规则过滤）。

    为什么不用小模型：这是规则匹配，确定性、<5ms、零 token。
    小模型做同样的事（路径 B 第一步）要 30s+，而且效果更差（A/B benchmark 已验证）。

    Returns: 实体列表（可能为空；空 = Phase1 不做 entity 过滤）
    """
    if not query or len(query.strip()) < 2:
        return []

    try:
        import jieba
        # 用户词典：防止专有名词被拆（只 load 一次，jieba 内部有缓存）
        for word in _JIEBA_USER_DICT:
            jieba.add_word(word)
        tokens = list(jieba.cut(query))
    except Exception:
        # jieba 不可用时退化成按字符切（极罕见）
        tokens = [query[i:i+2] for i in range(max(0, len(query)-1))]

    ents: list[str] = []
    for tok in tokens:
        t = tok.strip()
        if not t or len(t) < 2:           # 单字/空
            continue
        if t in _STOPWORDS:                # 停用词
            continue
        if t.isdigit():                    # 纯数字
            continue
        if t in _VERB_WORDS:               # 动词
            continue
        if t.startswith(_PRONOUN_STARTS):  # 代词开头
            continue
        if t.endswith(_QUESTION_ENDINGS): # 问句结尾
            continue
        if t not in ents:                  # 去重
            ents.append(t)

        if len(ents) >= max_ents:
            break

    return ents


def extract_task_type(query: str) -> str | None:
    """从 query 里猜 task_type（关键词匹配）。

    7 种 task_type 有限，关键词覆盖够了。猜不出来返回 None（不覆盖显式传入的 filters）。
    """
    if not query or len(query.strip()) < 2:
        return None

    scores: dict[str, int] = {}
    for ttype, keywords in _TASK_TYPE_KEYWORDS.items():
        for kw in keywords:
            if kw in query:
                scores[ttype] = scores.get(ttype, 0) + 1

    if not scores:
        return None

    best = max(scores, key=scores.get)  # type: ignore[arg-type]
    return best


# ---------- Phase1 ----------

# ★★★★★ v1.4.2 改动 C2：编目软收窄（`retrieval.catalog_prefilter`，默认 false）★★★★★
#
# ## 与已否方案的区别（别再重走那条路）
#   历史结论：编目当**第五路 RRF 召回**实测 −2.6 点（稀释）—— `catalog_search()` 至今
#   标着「未接入检索」。本次**不是**第五路、不是加分、不进 RRF，而是**先收候选池**：
#     程序先收（编目收窄 Phase1 候选）→ 再走原有四路融合 + Phase2 + 重排。
#   即只改变"谁进 Phase2 打分池"，不改变任何一路的名次、不改变融合结构。
#
# ## 为什么可能有用
#   `descriptions`（1439 条）/`mem_terms`（3814 条倒排）一直是**死的**：0 处引用。
#   而 Phase1 现在动辄 200~400 条候选（四路 RRF 融合池），其中大量是无关类目；
#   先按编目收窄能让 Phase2 的余弦/重排池更聚焦，也少算一批嵌入。
#
# ## 硬约束（写死在代码里，不是口头约定）
#   ① **软收窄**：命中类 + 未细分/空子类 + **无编目**的条目一律保留，绝不硬排除；
#   ② **空池/过度收窄自动回退**：回退全池，绝不返回空（`fallback` 字段留痕）；
#   ③ 只影响 Phase2 打分池：交付层的四路融合（`fuse_routes`）照旧可以把池外条目带回来；
#   ④ 任何异常 fail-open：编目坏了 = 等同没开，不拖垮检索。
_CATALOG_PREFILTER = False
_CATALOG_PREFILTER_MAX_CLASSES = 2        # 最多认几个候选类（用户要求 1~2 个）
_CATALOG_PREFILTER_LOOKUP_K = 60          # 从编目命中里取前 N 条算"命中类"
_CATALOG_PREFILTER_MIN_KEEP_RATIO = 0.25  # 收窄后 < 原池 25% → 视为过度收窄，回退全池
_CATALOG_PREFILTER_UNSPEC = '未细分'      # 库里的"未细分"子类：视为全局保留


def _desc_classes(item_ids: list) -> dict:
    """`{item_id: (class, sub_class)}`（没编目的不出现）。失败返回 {}。"""
    out: dict = {}
    if not item_ids:
        return out
    try:
        from services.B3_header_engine.sqlite_store import get_conn
        conn = get_conn()
    except Exception:                              # noqa: BLE001
        return out
    try:
        for i in range(0, len(item_ids), 400):
            chunk = [x for x in item_ids[i:i + 400] if x]
            if not chunk:
                continue
            ph = ','.join('?' * len(chunk))
            rows = conn.execute(
                'SELECT item_id, class, sub_class FROM descriptions WHERE item_id IN (%s)' % ph,
                chunk).fetchall()
            for item_id, cls, sub in rows:
                out[item_id] = (cls or '', sub or '')
    except Exception:                              # noqa: BLE001
        return {}
    finally:
        try:
            conn.close()
        except Exception:                          # noqa: BLE001
            pass
    return out


def catalog_match_classes(query_text: str, k: int = _CATALOG_PREFILTER_LOOKUP_K) -> tuple:
    """query → 1~2 个候选类。**复用** `B8_catalog.query_bonus_map`（编目倒排），不新造匹配。

    Returns:
        `(classes, detail)`；`classes` 为空表示"没收窄"（调用方回退全池）。
    """
    detail: dict = {}
    try:
        from services.B8_catalog import query_bonus_map
        bmap = query_bonus_map(query_text, bonus=1.0)   # 只借它的 item→idf 排序，不用分
    except Exception as error:                          # noqa: BLE001
        detail['error'] = '%s: %s' % (type(error).__name__, error)
        return [], detail
    if not bmap:
        detail['reason'] = 'no-term-hit'
        return [], detail
    top_ids = [mid for mid, _ in sorted(bmap.items(), key=lambda kv: -kv[1])[:k]]
    desc = _desc_classes(top_ids)
    if not desc:
        detail['reason'] = 'no-description-for-hits'
        detail['term_hits'] = len(bmap)
        return [], detail
    counts: dict = {}
    for _mid, (cls, _sub) in desc.items():
        if cls:
            counts[cls] = counts.get(cls, 0) + 1
    classes = [c for c, _ in sorted(counts.items(), key=lambda kv: -kv[1])
               ][:_CATALOG_PREFILTER_MAX_CLASSES]
    detail.update({'term_hits': len(bmap), 'lookup_ids': len(top_ids),
                   'desc_rows': len(desc), 'class_counts': counts})
    return classes, detail


def apply_catalog_prefilter(query_text: str, candidates: list, stats: dict | None = None) -> list:
    """★ v1.4.2（改动 C2）：按编目**软收窄** Phase1 候选池。收窄失败/空池一律回退全池。

    保留规则（三选一即保留）：
        ① 条目类目 ∈ 命中候选类；
        ② 子类是「未细分」或空（细粒度信号弱，不能因此排掉）；
        ③ 该条目**没有编目**（`descriptions` 里没有它 —— 等价于"全局/未归类"）。
    """
    before = len(candidates)
    out = {'enabled': True, 'before': before, 'after': before,
           'classes': [], 'kept_by_class': 0, 'kept_unspecified': 0,
           'kept_unclassified': 0, 'dropped': 0, 'fallback': None}
    try:
        classes, detail = catalog_match_classes(query_text)
        out.update(detail)
        out['classes'] = classes
        if not classes:
            out['fallback'] = 'no-class-match'
            if stats is not None:
                stats['catalog_prefilter'] = out
            return candidates
        ids = [c.get('memory_id') for c in candidates if c.get('memory_id')]
        desc = _desc_classes(ids)
        keep_set = set(classes)
        kept = []
        by_class = unspecified = unclassified = 0
        for row in candidates:
            info = desc.get(row.get('memory_id'))
            if not info or not info[0]:
                unclassified += 1
                kept.append(row)                       # ③ 无编目 → 全局保留
                continue
            cls, sub = info
            if cls in keep_set:
                by_class += 1
                kept.append(row)                       # ① 命中类
                continue
            if not sub or sub == _CATALOG_PREFILTER_UNSPEC:
                unspecified += 1
                kept.append(row)                       # ② 未细分 → 保留
                continue
            # 其余：类目明确且不命中 → 从 Phase2 池里收走（**软**：结构路仍可带回）
        after = len(kept)
        out.update({'after': after, 'kept_by_class': by_class,
                    'kept_unspecified': unspecified, 'kept_unclassified': unclassified,
                    'dropped': before - after})
        if not kept:
            out['fallback'] = 'empty_pool'             # ② 硬约束：绝不返回空池
            if stats is not None:
                stats['catalog_prefilter'] = out
            return candidates
        if after < max(1, int(before * _CATALOG_PREFILTER_MIN_KEEP_RATIO)):
            out['fallback'] = 'over_narrowed'          # 收太狠 = 信号可疑，回退
            if stats is not None:
                stats['catalog_prefilter'] = out
            return candidates
        if stats is not None:
            stats['catalog_prefilter'] = out
        return kept
    except Exception as error:                         # noqa: BLE001 - fail-open
        out['fallback'] = 'error'
        out['error'] = '%s: %s' % (type(error).__name__, error)
        if stats is not None:
            stats['catalog_prefilter'] = out
        return candidates


def phase1_filter(
    task_types: Optional[list] = None,
    time_buckets: Optional[list] = None,
    layer: Optional[str] = None,
    core_entity_any: Optional[list] = None,
    limit: int = 1000,
    session_ids: Optional[list] = None,
) -> list[dict]:
    """Phase1：调用 B3 的 SQLite WHERE 过滤"""
    from services.B3_header_engine import phase1_filter as _b3_phase1
    return _b3_phase1(
        task_types=task_types,
        time_buckets=time_buckets,
        layer=layer,
        core_entity_any=core_entity_any,
        limit=limit,
        session_ids=session_ids,
    )


# ---------- Phase2 ----------

def _cfg_recency() -> dict:
    """读 `retrieval.recency.*`（缺键退回模块常量；**读配置失败绝不让检索挂**）。"""
    fallback = {
        'enabled': _RECENCY_ENABLED,
        'default_days': _RECENCY_DEFAULT_DAYS,
        'anchor': _RECENCY_ANCHOR,
        'window_base': _RECENCY_WINDOW_BASE,
        'today_bonus': _RECENCY_TODAY_BONUS,
        'decay': _RECENCY_DECAY,
        'decay_floor': _RECENCY_DECAY_FLOOR,
        'window_cap': _RECENCY_WINDOW_CAP,
        'window_only': _RECENCY_WINDOW_ONLY,
        'cluster': _RECENCY_CLUSTER,
        # ★ v1.4.2（改动 C1）：意图闸门。false = 逐字回到改动前（时间词命中就生效）。
        'intent_gate': _RECENCY_INTENT_GATE,
    }
    try:
        from services.shared.config.loader import get_config
        block = ((get_config() or {}).get('retrieval', {}) or {}).get('recency', {}) or {}
    except Exception:                          # noqa: BLE001
        return fallback
    out = dict(fallback)
    for key, default in fallback.items():
        if key in block:
            out[key] = block[key]
    return out


# 中文数字（"最近三天"）——只支持 1~99，够用且不引第三方库
_CN_DIGITS = {'零': 0, '一': 1, '二': 2, '两': 2, '三': 3, '四': 4, '五': 5,
              '六': 6, '七': 7, '八': 8, '九': 9, '十': 10}


def _cn_number(text: str) -> Optional[int]:
    """把 `3` / `三` / `十` / `十五` / `二十` 解析成整数；不认识的返回 None。"""
    if not text:
        return None
    if text.isdigit():
        return int(text)
    if text in _CN_DIGITS:
        return _CN_DIGITS[text]
    if '十' in text:
        head, _, tail = text.partition('十')
        tens = _CN_DIGITS.get(head, 1) if head else 1
        units = _CN_DIGITS.get(tail, 0) if tail else 0
        return tens * 10 + units
    return None


def _abs_date_from_query(text: str, anchor_iso: str):
    """从查询里抠**绝对日期** → `(date, raw)`；抠不到或非法返回 None。

    支持三种写法（按精确度优先）：`2026-10-24` / `10月24日` / `10-24`。
    最后一种要求**至少一侧是两位数**（"10-24" 收，"1-2" 不收），
    否则 `步骤1-2` / `1-2 条` 这类区间会被误当日期 —— 这是本函数唯一的误判面。
    """
    import datetime as _dt
    try:
        anchor = _dt.date.fromisoformat(str(anchor_iso)[:10])
    except (TypeError, ValueError):
        anchor = _dt.date.today()
    t = text or ''

    m = _RE_ABS_YMD.search(t)
    if m:
        try:
            return _dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))), m.group(0)
        except ValueError:
            return None
    m = _RE_ABS_MD.search(t)
    if m:
        mo, dy = int(m.group(1)), int(m.group(2))
        try:
            d = _dt.date(anchor.year, mo, dy)
        except ValueError:
            return None
        if d > anchor:                      # "12月30日" 在一月被问 → 指去年那一天
            try:
                d = _dt.date(anchor.year - 1, mo, dy)
            except ValueError:
                return None
        return d, m.group(0)
    m = _RE_ABS_DASH.search(t)
    if m:
        a, b = m.group(1), m.group(2)
        if not (len(a) == 2 or len(b) == 2):
            return None                     # 两侧都是个位数 → 更像区间，不当日期
        mo, dy = int(a), int(b)
        if not (1 <= mo <= 12 and 1 <= dy <= 31):
            return None
        try:
            d = _dt.date(anchor.year, mo, dy)
        except ValueError:
            return None
        if d > anchor:
            try:
                d = _dt.date(anchor.year - 1, mo, dy)
            except ValueError:
                return None
        return d, m.group(0)
    return None


def query_time_window(query_text: str, cfg: Optional[dict] = None,
                      today: Optional[str] = None) -> Optional[dict]:
    """识别查询里的**时间窗口**：这是不是"最近/这几天/N 天前"这类问法。

    ★ 与 `routes.parse_time` 的分工（别把两件事混了）：
        * `parse_time`  —— **架位**：把时间表达式解析成 `lo..hi` 区间（导航用）。
        * 本函数        —— **检索意图**：判断"该不该按新近度优先排"，以及窗口多大。
      所以 `最近` 两边都认，但用途不同：前者给路3 划范围，后者给 Phase2 加权重。

    为什么必须单独判一次：`parse_time('最近')` 现在也会给一个 **week** 区间
    （2026-10-12 实测 `最近这几天` → `2026-10-05..2026-10-11`），
    但那个区间的**语义**是"架位"，而不是"我要最近 7 天优先"。两者的窗口大小
    可以不同（例如 `最近` 可配成 7 天、`这几天` 可配成 3 天）。

    Args:
        query_text: 用户查询原文。
        cfg: `_cfg_recency()` 的结果；None = 自己读一次。
        today: 锚点日期（`YYYY-MM-DD`）。**测试必须传**，否则用例会随"今天"漂移。

    Returns:
        `{'days': int, 'anchor': str, 'reason': str}`；不是时间窗口查询时返回 `None`。
    """
    c = cfg or _cfg_recency()
    if not c.get('enabled', True):
        return None
    import datetime as _dt
    t = query_text or ''
    anchor = today or _dt.date.today().isoformat()
    default_days = int(c.get('default_days', _RECENCY_DEFAULT_DAYS) or 0)

    def hit(days: int, reason: str, raw: str) -> dict:
        return {'days': max(1, int(days)), 'anchor': anchor, 'reason': reason, 'raw': raw}

    # ⓿ 绝对日期（"2026-10-24"/"10月24日"/"10-24"）—— 优先级最高：用户说得越具体越该听他的。
    #   带 `lo`/`hi`：`recency_scores` 会**精确**只抬那一天（±1 天容忍跨零点落盘），
    #   而不是像 `days` 那样从那天一路抬到今天。`days` 仍然给，供诊断与旧调用方使用。
    _abs = _abs_date_from_query(t, anchor)
    if _abs:
        _d, _raw = _abs
        try:
            _span = max(1, (_dt.date.fromisoformat(anchor) - _d).days + 1)
        except ValueError:
            _span = 1
        return {'days': _span, 'anchor': anchor, 'reason': f'abs-date({_raw})', 'raw': _raw,
                'lo': _d.isoformat(), 'hi': (_d + _dt.timedelta(days=1)).isoformat()}

    # ① 精确的"N 天/周/月/年" —— 优先级最高（用户说得越具体，越该听他的）
    m = _RE_CN_UNIT.search(t)
    if m:
        n = _cn_number(m.group(1))
        if n:
            unit = m.group(2)
            mult = {'天': 1, '日': 1, '周': 7, '星期': 7, '月': 30, '个月': 30, '年': 365}.get(unit, 1)
            return hit(n * mult, f'cn-unit({m.group(0)})', m.group(0))
    m = _RE_EN_WINDOW.search(t)
    if m:
        n = int(m.group(1))
        mult = {'day': 1, 'week': 7, 'month': 30, 'year': 365}[m.group(2).lower()]
        return hit(n * mult, f'en-unit({m.group(0)})', m.group(0))

    # ② 笼统的"最近/这几天/这两天" —— 用 `default_days` 兜底；明确数字才收窄
    m = _RE_BARE_WINDOW.search(t)
    if m:
        quant = m.group(1) or ''
        unit = m.group(2)
        if unit in ('天', '日'):
            # ⚠️ 只有量词是**明确数字**时才收窄（"这两天"=2、"近三天"=3）。
            #    `几` 是**不定量**（"这几天"可能是三五天），收窄成 3 天属于替用户发明精度：
            #    实测这条会把"最近这几天做了什么"的窗口从 7 天砍到 3 天，
            #    恰好把 10-10（用户真正在问的"整合记忆插件"那天）切到窗口外。
            n = {'一': 1, '半': 1, '两': 2}.get(quant, default_days)
        elif unit in ('周', '星期'):
            n = 7 * ({'一': 1, '半': 1, '两': 2}.get(quant, 1) or 1)
        else:
            n = default_days
        return hit(n, f'cn-bare({m.group(0)})', m.group(0))

    # ③ 锚定式相对词（"前天"/"上个月"/"去年"）：语义上就是窗口，只是没有"最近"二字。
    #    这一档是补的 —— 早先它们**一条都不匹配**（正则只认"最近/近/这"），
    #    于是"我上个月说的那个方案"被判成非时间查询，回到按相关性排（打脸现场之一）。
    #    ⚠️ `上次` 故意**不在**表里：它是"回溯指代"而不是时间窗口。
    for word, days in _REL_DAY_WORDS:
        if word in t:
            return hit(days, f'rel-day({word})', word)
    for word, days in _REL_SPAN_WORDS:
        if word in t:
            return hit(days, f'rel-span({word})', word)

    # ④ 最宽的一档：只说了"最近/近日/最新"这类锚，没给范围
    m = _RE_CN_RECENT.search(t) or _RE_EN_RECENT.search(t)
    if m:
        return hit(default_days, 'recent-anchor', m.group(0))
    return None


# ★★★★★ v1.4.2 改动 C1：recency 意图闸门（`retrieval.recency.intent_gate`，默认 false）★★★★★
#
# ## 为什么要有这一层（lab 实测，不是猜）
#   现状：`query_time_window()` 只要碰到时间词就开 recency，**不管这句话到底是"问过去"
#   还是"顺口提了个日期"**。v1.4.1 的分数里 heat 权重已经是 0（`_ALPHA=0.0`）、
#   count 最多 0.1、catalog_bonus=0 ⇒ 真正能改变排序的只有 `sim`（通常 0.35~0.7）和
#   `rec`（窗口内 +0.35，最新一天再 +0.20 = 0.55）。于是 **+0.55 足以盖过任何 sim 差**。
#   实测（lab 副本、库 1440 条、2026-12-02）：
#       查询「今天天气」→ `_REL_DAY_WORDS` 命中『今天』→ 窗口 days=1 →
#       当日 8 条全部 rec=0.55 → top-5 **清一色是当天的**（sim 0.34~0.41 全被压过）。
#       而「上次说的那个阈值是多少」「libmem 的检索延迟」→ recency 不生效。
#   ⇒ 病灶不是"recency 无条件开启"，而是"**时间词的误触发**"：日期词 ≠ 回忆意图。
#
# ## 做法：只在"这句话在要回忆"时才给 rec 加成
#   复用已有的词表，**不新造一套时间/回溯判定**：
#     ① `lib/recall.js` 的 `RECALL_RE`（注入侧判断"这句话值得翻记忆"用的同一批回溯词）
#        —— 这里是 Python 侧的镜像；JS 是唯一真源，改 JS 时请同步本表（注释已标）。
#     ② `services/B8_catalog/citations.py` 的 `_REFER_WORDS`（指代词表），**运行时 import**。
#     ③ recall.js 的 `EXPLICIT_RE`（点名要记忆）镜像。
#   另外补一档「回忆动词」（做了什么/进展/回顾…）：这类问句没有指代词，
#   但确实是"问过去发生过什么"，正是 recency 该服务的正例。
#   `routes.parse_time` 不必再调：时间窗口本身已由 `query_time_window()` 判过
#   （两者共用同一批时间词），这里判的是**意图**，不是**窗口**。
#
# ⚠️ 默认 **false** = 逐字回到改动前（`query_time_window` 命中就生效）。
#    只有显式 `intent_gate: true` 才走闸门；`retrieve(recency=True)` 这种
#    调用方点名强制的路径**不过闸门**（调用方比配置更清楚这一次要什么）。
_RECENCY_INTENT_GATE = False

# recall.js `RECALL_RE` 的 Python 镜像（★ JS 是唯一真源，改那边记得同步这里）
_RECALL_BACKREF_WORDS = (
    '之前', '上次', '上回', '以前', '原来', '当初', '当时', '后来', '早先',
    '还记得', '记不记得', '我说过', '历史', '那件事', '接着上次',
)
# recall.js `EXPLICIT_RE` 的 Python 镜像（点名要记忆）
_RE_MEMORY_POINT = re.compile(
    r'(查|翻|搜|找|看|调|读)(一下|一查|一翻|一遍)?(我的|你(的|们)?)?(记忆|历史|记忆库)'
    r'|记忆(库|里)?(有|有没有|查|搜|翻)'
    r'|(还)?记(得|不记得)|想起来|提醒我')
# 「回忆动词 / 转述指代」：问过去发生了什么，或指着前面某条记忆说话
_RE_RECALL_VERB = re.compile(
    r'(做了|干了|聊了|说了|发生|经历|进展|回顾|总结|梳理|翻过)'
    r'|我们?(说|定|聊|讨论|决定)过'
    r'|那个(项目|文件|方案|插件|服务|问题|功能)'
    r'|上面(说|提)的|刚(才)?(说|提)的|那次|那个东西')


def query_recall_intent(query_text: str) -> tuple:
    """★ v1.4.2（改动 C1）：这句话是在**要回忆**，还是只是顺口提到一个日期？

    与 `query_time_window()` 的分工：
        * `query_time_window` —— 「有没有时间窗口」（"今天/最近/上周"都算）；
        * 本函数             —— 「是不是在**问过去**」。`今天天气` 有时间词但**没有**意图。

    判据全部来自已有词表（见上方注释），任一命中即算有意图。

    Returns:
        `(intent: bool, why: str)`；`why` 是第一个命中的信号（便于事后核对）。
    """
    t = query_text or ''
    m = _RE_MEMORY_POINT.search(t)
    if m:
        return True, 'explicit(%s)' % m.group(0)
    for w in _RECALL_BACKREF_WORDS:
        if w in t:
            return True, 'backref(%s)' % w
    # 复用 citations 的指代词表（运行时 import，拿不到就跳过 —— 旁路增强 fail-open）
    try:
        from services.B8_catalog.citations import _REFER_WORDS as _CIT_REFER
    except Exception:                       # noqa: BLE001
        _CIT_REFER = ()
    for w in _CIT_REFER:
        if w in t:
            return True, 'refer(%s)' % w
    m = _RE_RECALL_VERB.search(t)
    if m:
        return True, 'recall-verb(%s)' % m.group(0)
    return False, 'no-recall-intent'


# ★★★★★ 2026-12-08：查询级路由（`features.retrieval_query_routing`，默认关）★★★★★
#
# ## 它治的是什么（不是拍脑袋，是新场景基准的检索侧读数）
#   `docs/reports/新场景基准-20261208.md` §3.4：30 题上语义 30/30 出候选、词法 30/30，
#   而**实体 0/30、时间 2/30** —— 所谓"四路 RRF"实际是"两路 + 偶发时间路"。
#   病根不是哪一路写坏了，是**开关粒度错了**：实体路/时间路是否参与，由
#   `retrieval.routes` 这个**进程级配置**决定，与"这一句话里到底有没有实体/时间信号"
#   完全无关。于是要么全开（大部分题白跑，实体路还要扫全表建倒排，实测首题 406ms），
#   要么全关（真正该用的时候也用不上）。
#
# ## 做法：把"开不开某一路"从配置级下沉到**查询级**
#   查询理解（信号分析）→ 按信号激活 retriever → RRF 融合 → cross-encoder 重排。
#   这是主流做法（query understanding / routing），**不是按记忆选路**。
#   判据全部是**规则**：零新依赖、零模型调用、确定性、可复现。
#     · 实体信号：引号词 /「」『』“”""、英文型号与大写缩写（Q3、SKU、PP-10）、
#                 受控词表词（编目 `terms` 倒排，含别名）、jieba.posseg 的专名（nr/ns/nt/nz）
#     · 时间信号：绝对日期（2026-10-24 / 10月24日）+ 相对词（上次/最近/那回/之前/
#                 当初/去年/上个月/这几天…）
#     · 对象信号：编目字段词（许可证/版本/开关/路径/阈值/选型/调度/价格/剂量/学习率…）
#     · 子问题信号：和/以及/分别/还有/另外（另外把"两个以上顿号"也算：那是枚举）
#   激活规则：
#     · 语义、词法 **总是开**（它们是底座，也是"收窄"的下限）；
#     · 实体路：有实体信号才开；**开了但 0 命中** → 别名扩展词法兜底（只加不减）；
#     · 时间路：有时间信号才开；**解析不出窗口** → 改用 recency 加成（不硬编窗口）；
#     · 编目/对象词、子问题分句：**不单独投票**，只作为查询扩展并入词法（只加不减）。
#
# ## 三条硬规矩（写死在代码里，不是口头约定）
#   ① **默认关**：关掉时本块一行都不执行 —— `rank_stats` 与改动前**逐字相同**，
#      可直接 diff 旧结果验证（这是"回滚的是行为"的唯一可核验形态）。
#   ② **路由只能收窄，不能越权**：调用方显式关掉的路（`routes=[...]`）不会被本块
#      重新打开；语义/词法也不被强制塞回去。默认配置下"总是开"等价成立。
#   ③ **兜底只加不减**：兜底/扩展补进来的 id 只**追加**到词法表尾部，
#      不删除、不改任何一路原有名次；空/异常一律 fail-open（旁路增强不许拖垮检索）。
#
# ⚠️ 已知边界（写在这里，免得被当成 bug 查）：本块解决的是"什么时候开"，
#    **解决不了"索引是空的"**。沙箱库 28 条里 26 条 `core_entities` 为 `[]`
#    （全库倒排只剩 2 个实体），那种情况下实体路即使被正确激活也交不出候选 ——
#    这一半要靠写入侧（B2 提炼）补，不是检索侧能修的。

# 相对时间词：**这里是"路由信号"表，不是"窗口解析"表**。
# 与 `query_time_window` 的区别（别再混）：
#   `query_time_window` 判"有没有可解析的窗口"（`上次` 被**故意排除**，它是回溯指代）；
#   本表判"这句话在问过去吗"（`上次/那回/当初` 正是最典型的回溯语气）。
# ⇒ 所以本表**必须**包含 `上次/那回/之前/当初`：它们触发"时间路激活 + recency 兜底"，
#   而不会去硬造一个"最近 N 天"的日期窗口（那是替用户发明精度）。
_QR_REL_TIME_WORDS = (
    '上次', '上回', '上一次', '那回', '那次', '最近', '近期', '近来',
    '这几天', '这两天', '前几天', '前些天', '前阵子', '前段时间',
    '之前', '当初', '当时', '去年', '上个月', '上月', '上周', '这周', '本周',
    '今年', '年初', '年底', '刚才', '刚刚',
)

# 对象/编目字段词：出现即"这句话在问某个对象的某个字段"。
# 用途**仅限查询扩展**（把这些词单独再打一次词法，把同对象的历史条目并进来），
# **不单独投票** —— 单开第五路 RRF 实测稀释（`catalog_search` 的注释记着 −2.6 点）。
_QR_OBJECT_WORDS = (
    # 配置/工程类（任务书点名的那几个）
    '许可证', '授权', '版本', '开关', '路径', '阈值', '选型', '调度', '配置', '参数',
    '上限', '下限', '端口', '超时', '并发', '配额',
    # 钱/单据类
    '价格', '报价', '成本', '毛利', '折扣', '促销', '预算', '保额', '保费', '年费',
    '月费', '利率', '违约金', '条款', '合同', '期限', '到期', '续约', '单价', '库存',
    # 健康/用药类
    '剂量', '用量', '频次', '服法', '复查', '复诊', '指标', '化验', '过敏', '处方',
    # 实验/投放类
    '学习率', '批大小', '轮数', '准确率', '损失', '完播率', '转化率', '点击率',
    # 内容/交付类
    '频率', '时长', '规格', '型号', 'SKU',
)

# 子问题信号词：问句在"一次问好几件事"。
_QR_SUBQ_WORDS = ('以及', '分别', '还有', '另外', '和')

# ★ 是否把 `jieba.posseg` 的专名标签当作实体信号。**默认关 —— 有实测证据**。
#   30 题实测（`scratch/scenario-bench-new/probe/p11.txt`）：
#     `Q3`→eng（真型号，但 ascii 档已经抓到了）· `SKU`→eng（同上）
#     `滤芯`→nz（普通名词被标成"其他专名"）· `过敏`→nr（普通名词被标成**人名**）
#   ⇒ 这一档在自然口语查询上 **0 真阳性 / 2 假阳性**，还会让实体路白跑一次词法兜底。
#   所以默认不用它；真要开，必须换成"在有词表的前提下校验"的做法（不是直接信词性）。
#   保留函数与开关，是为了让"加不加这一档值多少"可以**同运行内**量，而不是靠读代码猜。
_QR_POS_ENABLED = False


_QR_RE_QUOTED = re.compile(
    r'「([^」]{1,24})」|『([^』]{1,24})』|“([^”]{1,24})”|"([^"]{1,24})"|《([^》]{1,24})》')

# 英文型号 / 大写缩写：`Q3`、`SKU`、`PP-10`、`v2`、`N95`。
# 为什么限定"字母开头 + 数字"或"全大写 ≥2"：纯数字（价格、日期）不是型号，
# 而小写英文单词在中文库里几乎都是虚词（`API` 这类全大写已经覆盖）。
_QR_RE_ASCII = re.compile(r'[A-Za-z]{1,8}[-_]?\d{1,5}|\b[A-Z]{2,}\b')

# 子问题分句的切分符（**含顿号**：`体检复查、签证、搬家` 就是"一次问三件事"）。
_QR_RE_SUBQ_SPLIT = re.compile(r'[、，,；;——]|—|以及|还有|另外')
# "纯序号"从句（`第七`、`八`）：留着只会把词法打成噪声，丢掉。
_QR_RE_ORDINAL_ONLY = re.compile(r'^第?[一二三四五六七八九十百零两\d]+[章节条项处步版回次个批组套]?$')

_QR_SUBQ_MAX_CLAUSES = 3        # 最多拆几段（再多就是拿检索预算去换噪声）
_QR_SUBQ_CLAUSE_K = 20          # 每段补齐多少条候选
_QR_OBJECT_EXPAND_K = 20        # 对象词扩展上限
_QR_ALIAS_LEX_K = 60            # 实体 0 命中时，别名扩展词法取多少条

# 查询级路由是否也门控**交付层**那次融合（`fuse_routes`）。**默认 False = 不门控**。
# 为什么默认不门控（三条，见 `retrieve` 里那段注释的展开）：
#   ① 交付层的实体路是 seed 型（种子 = 语义路 top-5 的 core_entities），**不看查询实体**，
#      拿"查询有没有实体信号"去关它属于把判据用错地方；
#   ② 纪律「只加不减」：门控它实测会摘掉一条本来在供货的通道（小库 30 题里 LA-01
#      的第 5 名因此换人；指标不变，但那是"减"），没有证据支持减；
#   ③ 开销不在那儿：真正贵的是候选层每路 k=200 的全表倒排/扫描。
# 留这个常量是为了让"两段都门控"可被**同运行内**量到，而不是靠读代码猜。
_QR_GATE_DELIVERY_FUSION = False


def qr_enabled(explicit: Optional[bool] = None) -> bool:
    """查询级路由开关的最终状态：显式参数 > `features.retrieval_query_routing` > 默认关。

    与 `b2_enabled()` 同一套优先级（环境变量 > config.yaml > 代码 DEFAULTS 由
    `features.enabled()` 内部处理）。读不到 features 模块就**按关处理** ——
    宁可不生效，也别误开一个会改排序的东西。
    """
    if explicit is not None:
        return bool(explicit)
    try:
        from services.shared import features
        return bool(features.enabled("retrieval_query_routing"))
    except Exception:                          # noqa: BLE001 - 开关坏了不许拖垮检索
        return False


def _qr_quote_terms(text: str) -> list:
    """引号/书名号里的词（用户明确括起来的 = 专名）。"""
    out: list = []
    for m in _QR_RE_QUOTED.finditer(text or ''):
        for g in m.groups():
            if g:
                g = g.strip()
                if g and g not in out:
                    out.append(g)
    return out


def _qr_ascii_terms(text: str) -> list:
    """英文型号 / 大写缩写（`Q3` / `SKU` / `PP-10` / `N95`）。"""
    out: list = []
    for m in _QR_RE_ASCII.finditer(text or ''):
        tok = m.group(0).strip()
        if len(tok) < 2:
            continue
        if tok not in out:
            out.append(tok)
    return out


def _qr_catalog_terms(text: str, max_terms: int = 8) -> list:
    """受控词表命中：编目 `terms` 表（规范词 + 别名）里出现在查询中的词。

    为什么复用 `B8_catalog._vocab_cached`（私有函数）而不是自己查一遍 `terms`：
    词表归一（全半角/大小写/空白）必须与编目侧**完全同一套**，否则"同一个词"
    两边认不出来，而且是静默的。那层缓存也一并复用（按写纪元失效）。
    取不到（没编目 / 表不存在 / 任何异常）→ 返回 `[]`，本档信号自然缺席。
    """
    try:
        from services.B3_header_engine.sqlite_store import _get_db_path  # noqa: PLC2701
        from services.B8_catalog import _vocab_cached, normalize_term
        path = _get_db_path()
        if not path or not os.path.exists(path):
            return []
        # ⚠️ **只读打开**：信号分析只是"看看词表里有没有这个词"，绝不该改库。
        #   共享的 `get_conn()` 会把连接设成 WAL/synchronous=NORMAL（那是写入侧要的），
        #   用在这里等于让一次纯判断去动生产库的文件状态 —— 用 URI 只读连接避开。
        import sqlite3
        try:
            conn = sqlite3.connect('file:%s?mode=ro' % str(path).replace('\\', '/'),
                                   uri=True, timeout=5.0)
        except Exception:                      # noqa: BLE001 - 只读打不开就退回共享连接
            from services.B3_header_engine.sqlite_store import get_conn
            conn = get_conn()
        try:
            entries = _vocab_cached(conn)
        finally:
            conn.close()
    except Exception:                          # noqa: BLE001 - 编目不可用 = 这一档没信号
        return []
    q = normalize_term(text)
    if not q:
        return []
    hits: list = []
    for _tid, canon, aliases, _df in entries:
        if canon and len(canon) >= 2 and canon in q:
            hits.append(canon)
        elif aliases and any(a and len(a) >= 2 and a in q for a in aliases):
            hits.append(canon)
        if len(hits) >= max_terms:
            break
    return hits


def _qr_pos_proper_nouns(text: str, max_terms: int = 6) -> list:
    """jieba 词性标注里的专名（nr 人名 / ns 地名 / nt 机构 / nz 其他专名 / eng 英文）。

    为什么用它而不是 NER 模型：jieba 已经是本模块的既有依赖（`extract_query_entities`
    就在用），posseg 是同一份词典的附带能力 —— 零新依赖、确定性、毫秒级。
    拿不到 jieba 或标注异常 → 返回 `[]`（这一档信号缺席，不影响其它档）。
    """
    try:
        import jieba.posseg as pseg
    except Exception:                          # noqa: BLE001
        return []
    out: list = []
    try:
        for word, flag in pseg.cut(text or ''):
            w = (word or '').strip()
            if not w or len(w) < 2:
                continue
            if flag not in ('nr', 'ns', 'nt', 'nz', 'eng'):
                continue
            if w in out:
                continue
            out.append(w)
            if len(out) >= max_terms:
                break
    except Exception:                          # noqa: BLE001
        return []
    return out


_QR_AUTH_CACHE: dict = {'key': None, 'index': None}


def _qr_authority_index():
    """款目表（公版 + 私版）→ `{归一键: [该款目的全部写法]}`，按**文件 mtime** 缓存。

    为什么必须自己缓存：`authority.records()` **每次调用都重新读两份 YAML**
    （grep 过：内部没有缓存），而 `resolve()` 一次只解一个词 —— 一句查询里有 3~8 个
    实体候选，就等于每次检索读 3~8 遍 YAML（实测 8.5ms/题，其中 8ms 全花在这儿）。
    归一化（全半角/大小写/连字符/空白）必须与款目表**同一套**，所以复用
    `authority._key()` 而不是自己另写一个 —— 两套归一化迟早会把同一个词认成两个。
    """
    try:
        from services.B8_catalog import authority
        paths = (authority.general_path(), authority.private_path())
        key = tuple((p, os.path.getmtime(p)) if os.path.exists(p) else (p, 0.0)
                    for p in paths)
        if _QR_AUTH_CACHE['key'] == key and _QR_AUTH_CACHE['index'] is not None:
            return _QR_AUTH_CACHE['index']
        idx: dict = {}
        for r in authority.records() or []:
            forms = [r.get('canonical')] + list(r.get('aliases') or [])
            forms = [x for x in forms if x]
            for x in forms:
                idx.setdefault(authority._key(x), forms)
        _QR_AUTH_CACHE.update({'key': key, 'index': idx})
        return idx
    except Exception:                          # noqa: BLE001 - 款目表坏了 = 不扩展
        return None


def _qr_alias_forms(term: str, max_forms: int = 6) -> list:
    """款目表（authority，公版 + 私版）别名扩展：一个写法 → 它的其它写法。

    为什么这层单独做（而不用编目词表的 aliases）：编目词表是**这个库**里出现过的词，
    款目表是**跨库**的写法差异（大小写/连字符/常见简称）。两者覆盖面不同，合并使用。
    款目表读不到 → 只回退到"词本身"（等价于不扩展），绝不抛。
    """
    out = [term] if term else []
    idx = _qr_authority_index()
    if not idx:
        return out
    try:
        from services.B8_catalog import authority
        forms = idx.get(authority._key(term)) or []
    except Exception:                          # noqa: BLE001
        return out
    for x in forms:
        x = (x or '').strip()
        if x and x not in out:
            out.append(x)
        if len(out) >= max_forms:
            break
    return out[:max_forms]


def _qr_split_clauses(text: str) -> list:
    """把"一次问好几件事"的问句切成几条子查询（只用于**补候选**，不用于改排序）。

    三条护栏（都是为了不把噪声当信号）：
      ① 丢掉纯序号从句（`第七`、`八`）—— 它自己不是查询；
      ② 长度 <2 丢掉，>24 的截断（长句多半是原句的一部分，等于重打一次词法）；
      ③ 最多 `_QR_SUBQ_MAX_CLAUSES` 段；切完只有 1 段 = 这不是多子问题，返回 []。
    """
    parts = []
    for raw in _QR_RE_SUBQ_SPLIT.split(text or ''):
        c = (raw or '').strip(' 　?？!！。.~～')
        if len(c) < 2:
            continue
        if _QR_RE_ORDINAL_ONLY.match(c):
            continue
        parts.append(c[:24])
        if len(parts) >= _QR_SUBQ_MAX_CLAUSES:
            break
    return parts if len(parts) > 1 else []


def analyze_query_signals(query_text: str, today: Optional[str] = None) -> dict:
    """★ 查询信号分析（纯规则、零模型、毫秒级）→ 四类信号 + 扩展词。

    这是"查询级路由"的**理解**那一半：它只说"这句话里有什么信号"，
    不决定开哪一路（那是 `_qr_apply_activation` 的事），也不碰任何索引。

    Returns:（**JSON 可序列化**，会原样进 `rank_stats`）
        {
          'signals': ['entity','time','object','subq'],
          'entity': {'on': bool, 'terms': [...], 'expansion': [...], 'why': [...]},
          'time':   {'on': bool, 'abs': str|None, 'rel': [...], 'parsed': {...}|None,
                     'why': [...]},
          'object': {'on': bool, 'terms': [...]},
          'subq':   {'on': bool, 'terms': [...], 'clauses': [...]},
        }

    ⚠️ `time.parsed` 是 `routes.parse_time` 的结果（架位用的窗口）；它**只用于诊断**，
    真正的"要不要按新近度优先"仍由 `query_time_window` 决定（两者判的不是一回事，
    见 `query_time_window` 的文档）。
    """
    import datetime as _dt
    t = (query_text or '').strip()
    empty = {
        'signals': [],
        'entity': {'on': False, 'terms': [], 'expansion': [], 'why': []},
        'time': {'on': False, 'abs': None, 'rel': [], 'parsed': None, 'why': []},
        'object': {'on': False, 'terms': []},
        'subq': {'on': False, 'terms': [], 'clauses': []},
    }
    if len(t) < 2:
        return empty

    # ---- 实体信号 ----
    quoted = _qr_quote_terms(t)
    ascii_terms = _qr_ascii_terms(t)
    vocab = _qr_catalog_terms(t)
    # 词性那一档默认关（实测 0 真阳性 / 2 假阳性，见 `_QR_POS_ENABLED` 的注释）
    proper = _qr_pos_proper_nouns(t) if _QR_POS_ENABLED else []
    ent_terms: list = []
    why: list = []
    for tag, group in (('quote', quoted), ('ascii', ascii_terms),
                       ('vocab', vocab), ('pos', proper)):
        if group:
            why.append('%s(%d)' % (tag, len(group)))
            for x in group:
                if x not in ent_terms:
                    ent_terms.append(x)
    ent_terms = ent_terms[:12]
    expansion: list = []
    for term in ent_terms:
        for form in _qr_alias_forms(term):
            if form not in expansion:
                expansion.append(form)
    empty['entity'] = {'on': bool(ent_terms), 'terms': ent_terms,
                       'expansion': expansion, 'why': why}

    # ---- 时间信号 ----
    abs_raw = None
    try:
        _abs = _abs_date_from_query(t, today or _dt.date.today().isoformat())
        abs_raw = _abs[1] if _abs else None
    except Exception:                          # noqa: BLE001 - 解析失败 = 没这一档
        abs_raw = None
    rel_hits = [w for w in _QR_REL_TIME_WORDS if w in t]
    parsed = None
    try:
        from services.B4_dual_gate_retrieval.routes import parse_time
        _tgt = parse_time(t, anchor=today)
        if _tgt is not None:
            parsed = {'kind': _tgt.kind, 'lo': _tgt.lo, 'hi': _tgt.hi,
                      'raw': _tgt.raw, 'resolved': bool(_tgt.lo)}
    except Exception:                          # noqa: BLE001
        parsed = None
    t_why = []
    if abs_raw:
        t_why.append('abs(%s)' % abs_raw)
    if rel_hits:
        t_why.append('rel(%s)' % '/'.join(rel_hits[:4]))
    if parsed:
        t_why.append('parse(%s)' % parsed.get('kind'))
    empty['time'] = {'on': bool(abs_raw or rel_hits or parsed),
                     'abs': abs_raw, 'rel': rel_hits, 'parsed': parsed, 'why': t_why}

    # ---- 对象信号（编目字段词）----
    obj = [w for w in _QR_OBJECT_WORDS if w in t]
    empty['object'] = {'on': bool(obj), 'terms': obj}

    # ---- 子问题信号 ----
    subq_words = [w for w in _QR_SUBQ_WORDS if w in t]
    clauses = _qr_split_clauses(t)
    # 两个以上顿号 = 枚举（"体检复查、签证、搬家"）也是多子问题。
    # 单独判它是因为这类问句往往**一个子问题连词都没有**。
    enum_like = t.count('、') >= 2
    on_subq = bool(subq_words or clauses or enum_like)
    empty['subq'] = {'on': on_subq, 'terms': subq_words,
                     'clauses': clauses if on_subq else []}

    empty['signals'] = [k for k in ('entity', 'time', 'object', 'subq')
                        if empty[k].get('on')]
    return empty


def _qr_apply_activation(want: set, signals: Optional[dict]) -> tuple:
    """按查询信号**收窄**参与融合的路集合。返回 `(want, activation)`。

    规则（与任务书逐条对应）：
      · `semantic` / `lexical`：**总是开** —— 只记进 `always_on`，从不因信号而摘掉；
      · `entity` / `time`：**有信号才开**，没信号就摘掉（`off_by_signal`）；
      · 调用方本来就没开的路（`routes=[...]`）**保持不开**（`caller_off`）——
        路由只能收窄、不能越权打开，否则 `routes=` 这个硬开关就被旁路了。

    `activation` 是**JSON 可序列化**的诊断块（进 `rank_stats['phase1_routes']`）。
    """
    want0 = set(want or ())
    sig = signals or {}
    act = {'enabled': True,
           'signals': list(sig.get('signals') or []),
           'want_before': sorted(want0),
           'always_on': [], 'activated': [], 'off_by_signal': [], 'caller_off': [],
           'signal_without_route': [], 'want_after': []}
    for name in ('semantic', 'lexical'):
        if name in want0:
            act['always_on'].append(name)
    out = set(want0)
    for name in ('entity', 'time'):
        on = bool((sig.get(name) or {}).get('on'))
        if name in want0:
            if on:
                act['activated'].append(name)
            else:
                out.discard(name)
                act['off_by_signal'].append(name)
        else:
            # 调用方本来就没开这一路：**保持不开**（路由只收窄、不越权）。
            # 但"有信号却没有这条路可开"必须留下痕迹 —— 否则事后看诊断
            # 会误以为"这条路对这句没信号"。
            act['caller_off'].append(name)
            if on:
                act['signal_without_route'].append(name)
    act['want_after'] = sorted(out)
    return out, act


def recency_scores(candidates: list, window: dict,
                   cfg: Optional[dict] = None) -> dict:
    """算 `{memory_id: _recency}` —— 窗口内为正、窗口外按天衰减。

    设计取舍（每一条都对应一个**会出错的具体场景**）：
      * **窗口内同一天必须同分**：若按"离今天越近越高"连续给分，同一天内部会被
        语义分拉开，"这几天"交付出来是**散点**而不是"一天一件事"的清单。
      * **最新那一天再抬一档**（`today_bonus`）：清单题的头几条应当是"我刚做的"，
        而不是窗口内随机的某一天。
      * **窗口外不许一棍子打死**（`decay_floor`）：用户问"最近几天"，但若库里
        最近几天几乎没有内容，硬排空结果比"给几条稍早的"更糟 —— 衰减而不是清零。
      * **`window_only` 默认关**：先上"加权"这种温和形态，量过再决定要不要硬裁剪。

    Returns: `{memory_id: float}`；没有日期的记忆**不参与**（拿不到日期不能冒充"最近"）。
    """
    c = cfg or _cfg_recency()
    if not candidates:
        return {}
    import datetime as _dt
    days = int(window.get('days') or 0)
    # ★ 2026-11-06：绝对日期窗口用 `lo`/`hi` 精确定位到"那一天"。
    #   没有 lo/hi 时行为与以前**逐字一致**（`0 <= (today-d).days < days`）。
    _lo_s, _hi_s = window.get('lo'), window.get('hi')
    if days <= 0 and not (_lo_s or _hi_s):
        return {}
    try:
        today = _dt.date.fromisoformat(window['anchor'])
    except (KeyError, TypeError, ValueError):
        today = _dt.date.today()

    def _parse_iso(s):
        if not s:
            return None
        try:
            return _dt.date.fromisoformat(str(s)[:10])
        except (TypeError, ValueError):
            return None

    lo_d, hi_d = _parse_iso(_lo_s), _parse_iso(_hi_s)
    # ★ 2026-11-06：`lo/hi` 模式下**不加"最新一天"成簇加成** ——
    #   绝对日期只问那一天，若还按"窗口内最新一天 +bonus"算，
    #   跨零点容忍带进来的次日（10-25）会反超目标日（10-24），实际表现就是"问 24 号给 25 号"。
    precise = lo_d is not None or hi_d is not None

    def in_window(d: '_dt.date') -> bool:
        if lo_d is not None or hi_d is not None:
            return ((lo_d is None or d >= lo_d) and (hi_d is None or d <= hi_d))
        return 0 <= (today - d).days < days

    def date_of(row: dict) -> Optional[_dt.date]:
        raw = str(row.get('source_date') or '')[:10]
        if not raw:
            return None
        try:
            return _dt.date.fromisoformat(raw)
        except ValueError:
            return None

    inside_base = float(c.get('window_base', _RECENCY_WINDOW_BASE) or 0.0)
    today_bonus = float(c.get('today_bonus', _RECENCY_TODAY_BONUS) or 0.0)
    decay = float(c.get('decay', _RECENCY_DECAY) or 0.0)
    floor = float(c.get('decay_floor', _RECENCY_DECAY_FLOOR) or 0.0)
    cluster = bool(c.get('cluster', _RECENCY_CLUSTER))

    dated = [(row.get('memory_id'), date_of(row)) for row in candidates]
    inside = [d for _, d in dated if d is not None and in_window(d)]
    newest = max(inside) if inside else None

    scores: dict = {}
    for mid, d in dated:
        if not mid or d is None:
            continue
        age = (today - d).days
        if age < 0:
            # 未来日期（库里有脏数据或时区差一天）：按"今天"对待，别让它负分掉队
            scores[mid] = inside_base + (today_bonus if cluster and newest and d >= newest else 0.0)
            continue
        if in_window(d):
            scores[mid] = inside_base
            if cluster and not precise and newest is not None and d >= newest:
                scores[mid] += today_bonus
        else:
            # 距窗口最近边界的天数：有 lo/hi 按边界算，否则按 `days` 算（旧行为）
            if lo_d is not None and d < lo_d:
                gap = (lo_d - d).days
            elif hi_d is not None and d > hi_d:
                gap = (d - hi_d).days
            else:
                gap = age - days + 1
            scores[mid] = max(floor, -gap * decay)
    return scores


def _describe_recency(window: Optional[dict], scores: dict, candidates: list) -> dict:
    """诊断块：让"这次到底有没有按时间优先"可核对（写进 `rank_stats['recency']`）。"""
    if not window:
        return {'active': False}
    inside = sum(1 for v in scores.values() if v > 0)
    return {
        'active': True,
        'days': window.get('days'),
        'anchor': window.get('anchor'),
        'reason': window.get('reason'),
        'raw': window.get('raw'),
        # ★ 2026-11-06：绝对日期窗口的诊断字段（精确到哪一天）
        'lo': window.get('lo'),
        'hi': window.get('hi'),
        'candidates': len(candidates),
        'dated': len(scores),
        'inside_window': inside,
    }


def phase2_rank(query_text: str, candidates: list[dict],
                top_k: int = _TOPK_PHASE2, stats: Optional[dict] = None,
                recency: Optional[dict] = None,
                bonus_map: Optional[dict] = None,
                fuse_weight: float = 0.0) -> list[dict]:
    """Phase2：候选集内精排（向量相似度 + heat/count 加权 + **时间窗口优先**）

    score = sim + α·heat + β·count + recency

    ★ 2026-10-12 加 `recency`：查询里出现"最近/这几天/N 天"时，
    `recency_scores()` 给窗口内的条目 +0.35（最新那天 +0.55），窗口外最多 −0.30。
    为什么这个量级够用：heat 打满也才 `α=0.1`，而几个月前的老条目 heat 45~70、
    最近几天的只有 1~6 —— 它们的**真实 sim 差**通常不到 0.2，所以 0.35 足以反超，
    同时又不至于把"完全不相关但很新"的内容顶到真正相关的内容前面
    （后者 sim 差一般 >0.4）。

    ★ 2026-12-08 加 `fuse_weight`（B2-2，默认 0 = 逐字旧行为）：
    候选**在入参列表里的下标**就是第一段 RRF 融合名次（`build_candidates_from_routes`
    的输出顺序），把它线性归一到 [0,1] 后乘 `fuse_weight` 加进 score：
        fuse = 1 − index/(N−1)，score += fuse_weight × fuse
    只加不减、量纲与余弦相同；`0.10` 是实验 B 臂的原始权重（0.05~0.15 不敏感）。
    为什么在**这里**加：本函数本来就是对全部候选算完分才截 top_k，所以融合名次
    在截断**之前**就已经进入排序 —— 否则融合名次再好也进不了重排池（池 30）。
    ⚠️ `fuse_weight <= 0`（默认）时：不多一个字段、不多一次浮点加法，与改动前逐字一致。

    Args:
        query_text: 用户原始 query（用于生成嵌入）
        candidates: Phase1 输出（最多百级）
        top_k: Phase2 取前 N，默认 20
        stats: 诊断字典；会被写入 `stats['recency']`
        recency: 已算好的 `{memory_id: 分数}`；None = 按 query 自己算一次。
            **显式传空 dict `{}` = 本次不启用**（供 A/B 对照，且不重复跑检测）。
        fuse_weight: B2-2 融合名次权重；`0.0`（默认）= 关闭 = 旧行为。

    Returns: 按最终 score 排序的 top_k 条目
    """
    if not candidates:
        return []

    # ★ B2-2：融合名次归一表。**必须在 `window_only` 裁剪之前**按原始 candidates 建，
    #   否则名次会被"裁剪后的相对位置"改写（裁剪默认关，但不能留这个坑）。
    #   `fuse_weight <= 0` 时不建表（连字典都不创建），保证关闭路径零开销。
    _fuse_n = len(candidates)
    _fuse_pos: dict = {}
    if fuse_weight > 0.0:
        _fuse_pos = {r.get('memory_id'): i for i, r in enumerate(candidates)
                     if r.get('memory_id')}

    # 时间窗口：`recency={}` 表示"调用方明确要求不启用"；`None` 才会自己检测。
    window = None
    r_scores: dict = {}
    if recency is None:
        window = query_time_window(query_text)
        if window:
            r_scores = recency_scores(candidates, window)
    else:
        r_scores = dict(recency or {})
        if r_scores:
            window = {'days': None, 'anchor': None, 'reason': 'caller-supplied'}
    if stats is not None:
        stats['recency'] = _describe_recency(window, r_scores, candidates)

    # 候选池裁剪：`window_only` 打开时把窗口外的条目移出去（默认关，见 recency_scores）
    c = _cfg_recency()
    if window and r_scores and c.get('window_only'):
        cap = int(c.get('window_cap', _RECENCY_WINDOW_CAP) or 0)
        keep = [row for row in candidates
                if r_scores.get(row.get('memory_id'), 0.0) > 0]
        if cap > 0 and len(keep) > cap:
            keep = sorted(keep, key=lambda row: r_scores.get(row.get('memory_id'), 0.0),
                          reverse=True)[:cap]
        if keep:
            candidates = keep

    # 生成 query 向量（bge-m3）
    query_vec = _embed_text(query_text)
    query_norm = _vec_norm(query_vec)
    query_fallback = None   # 懒算：只在遇到维度不一致时才用

    # 给每条候选打分
    #
    # ★ 2026-11-05 向量化（性能）：先把「维度一致」的候选向量收成一批，一次矩阵乘
    # 算出全部余弦 —— 999 条 1024 维从 ~440ms 降到 ~10ms。
    # 旧路径（逐条 `_dot`）**原样保留**为回退：`_phase2_batch_cosine` 返回 None 时
    # 逐条走下面 else 分支的老代码，两条路径的 sim 语义逐条相同（见该函数 docstring）。
    # 这次改动只换"怎么算"：候选顺序、缓存键、维度不一致的降级判定、heat/count/
    # recency 加权、阈值、排序、返回结构**全部没动**。
    prep: list = []          # 与 candidates 同序的候选向量
    batch_idx: list = []     # 维度一致、可以进矩阵的行下标
    for r in candidates:
        mid = r["memory_id"]
        cand_vec = _candidate_vecs.get(mid, embed_cache.make_key(_candidate_text(r)))
        prep.append(cand_vec)
        if cand_vec is not None and len(cand_vec) == len(query_vec):
            batch_idx.append(len(prep) - 1)

    _batch_sims = None
    if batch_idx:
        _batch_sims = _phase2_batch_cosine(
            query_vec, query_norm, [prep[i] for i in batch_idx])
    # None 就整批回退（不是空结果）—— 逐条分支里的 `_dot` 老代码照常可用
    _sim_by_idx = dict(zip(batch_idx, _batch_sims)) if _batch_sims is not None else {}

    scored = []
    degraded = 0
    for idx, r in enumerate(candidates):
        mid = r["memory_id"]
        cand_vec = prep[idx]

        degraded_row = False
        if cand_vec is not None and len(cand_vec) == len(query_vec):
            if _batch_sims is not None:
                sim = _sim_by_idx[idx]          # numpy 批量路径（与下面等价）
            else:
                nb = _candidate_norm(mid, cand_vec)
                sim = (_dot(query_vec, cand_vec) / (query_norm * nb)) if (query_norm and nb) else 0.0
        else:
            # 维度不一致（典型：query 走 bge-m3 1024 维，候选只有 384 维 hash 兜底）。
            # 旧实现直接判 0 分，会被 _MIN_SIM_THRESHOLD 全量过滤 → 表现为"检索无结果"。
            # 现在用同一套 hash 编码重算 query，保证可比，而不是静默丢弃。
            if query_fallback is None:
                query_fallback = _fallback_embed(query_text)
            fb = _fallback_embed(_candidate_text(r))
            na, nb = _vec_norm(query_fallback), _vec_norm(fb)
            sim = (_dot(query_fallback, fb) / (na * nb)) if (na and nb) else 0.0
            degraded_row = True
            degraded += 1

        heat = r.get("heat", 0.0)
        count = r.get("count", 0)
        rec = r_scores.get(mid, 0.0)
        recent = _recent_bonus(r, time.time())      # ★ V1.1

        # score = sim + α·heat + β·count + recency + ★近期（V1.1）+ ★标目加分（P0'）
        score = (sim + _ALPHA * min(1.0, heat / _HEAT_NORM)
                 + _BETA * min(1.0, count / _COUNT_NORM) + rec + recent
                 + (float((bonus_map or {}).get(mid, 0.0))))

        # ★ B2-2：融合名次加分（开关关闭时 `fuse_norm` 恒 0.0，下面两个 `if` 都不进，
        #   score 与 `_score` 与改动前**逐字相同**）。
        fuse_norm = 0.0
        if _fuse_pos:
            _p = _fuse_pos.get(mid)
            if _p is not None and _fuse_n > 1:
                fuse_norm = 1.0 - (_p / float(_fuse_n - 1))

        row = dict(r)
        row["_sim"] = round(sim, 4)
        if fuse_norm:
            score = score + fuse_weight * fuse_norm
            row["_fuse"] = round(fuse_norm, 4)
        row["_score"] = round(score, 4)
        if rec:
            row["_recency"] = round(rec, 4)
        if degraded_row:
            row["_degraded"] = True   # 该条走的是 hash 兜底比对
        scored.append(row)

    scored.sort(key=lambda x: x["_score"], reverse=True)
    # 最低相似度阈值：过滤掉"完全不相关"条目（硬规则 2 支撑）
    threshold = _min_sim_threshold()
    meaningful = [s for s in scored if s["_sim"] >= threshold]
    # ★★ 2026-10-10 移植自 `LibMem-AML`（参赛版 2026-10-03）：**阈值不许把候选清空**。
    #
    # 为什么必须有：嵌入服务（bge-m3 @18099）不可达时会落 **hash 兜底**，那时余弦
    # 全是噪声（≈0），`threshold=0.15` 把**每一条**都切掉 ⇒ 本函数返回空 ⇒
    # `fuse_routes`（`if not ranked: return ranked`）与 `retrieve`（`if route_fuse and ranked:`）
    # **整段跳过** ⇒ 连词法路 / 实体路 / 时间路已经捞到的结果也一起没了，
    # 表现为「每一个查询都返回空」—— 而服务照常 200，不报任何错。
    # 这正是本仓最怕的那类故障：「检索没找到」与「找到了但被阈值砍了」
    # 在日志和响应上长得一模一样。
    #
    # 语义：**阈值只用来降噪，不许用来清零**。真的全被切掉时退回未过滤的 top_k，
    # 并如实记 `threshold_fallback`（不静默）。
    threshold_fallback = False
    if not meaningful and scored:
        threshold_fallback = True
        meaningful = scored
    if stats is not None:
        stats["degraded"] = degraded
        # above_threshold 按**原始阈值判定**统计（不是 len(meaningful)）：
        # 否则护栏生效时这里会报非 0，把"其实一条都没过阈值"这件事盖住 ——
        # 护栏本身就不该静默。
        stats["above_threshold"] = sum(1 for s in scored if s["_sim"] >= threshold)
        stats["min_sim_threshold"] = threshold
        stats["threshold_fallback"] = threshold_fallback
    return meaningful[:top_k]


def mmr_select(items: list[dict], k: int, lam: float = 0.7,
               pool: int = 60, stats: Optional[dict] = None) -> list[dict]:
    """MMR（最大边际相关）多样性挑选 —— 第 3 项「cat3 开放域聚合」的第一把刀。

    为什么需要
    ----------
    开放域问题（"他们俩有什么共同爱好？"）的答案**散在多条记忆里**，
    而纯按 score 排序的 top-K 很容易被同一天/同一场会话的近似内容占满 ——
    交付的 15 条其实只覆盖了 2~3 件事，聚合就无从谈起。
    MMR 的判据是「相关性 − 与已选条目的最大相似度」：

        pick = argmax  λ·rel(x) − (1−λ)·max_{s∈selected} cos(x, s)

    λ=1 退化成纯按相关性排（=旧行为）；λ 越小越偏向多样。

    成本控制
    --------
    只在相关性前 `pool` 条里挑（默认 60）。MMR 是 O(k·pool) 次点积，
    k=15 / pool=60 / 1024 维实测约 20ms —— 不这么限，1,500 个候选就是秒级。
    **注意 `phase2_rank` 的排序本身已经算完**，所以把它的返回条数从 20 提到 60
    不额外花钱（只有截断变了），这也是 pool 能开到 60 的原因。

    ⚠️ **实测结论：在本项目的数据上 MMR 是负收益，默认关闭（λ=1.0）。**
    LoCoMo 阶段二（5,871 行 / 全量 1,986 题）实测：

        λ=1.0（关）  全量 52.3%   cat3 开放域 35.4%   cat4 单跳 53.2%  中位 112ms
        λ=0.6        全量 41.7%   cat3 29.2%（−6.2）  cat4 41.3%（−11.9）中位 213ms
        λ=0.3        全量 32.0%   cat3 28.1%（−7.3）  cat4 30.1%（−23.1）中位 211ms

    原因是**前提不成立**：诊断显示 cat3 交付的 top-15 已经跨 8.6 个不同会话（上限 15），
    冗余度本来就不高 —— 瓶颈是"压根没捞到"（召回），不是"捞到了但太重复"。
    于是多样化只是在拿相关性换一个不需要的东西。
    保留这段代码是因为它对"多样性敏感"的场景仍可能有用，但**别默认开**。

    向量拿不到时（缓存未命中且拿不到文本）该条按"不相似"处理（div=0），
    即退化成纯相关性 —— 宁可少多样，不可因此丢掉相关性最高的一条。
    """
    if lam >= 1.0 or len(items) <= 1:
        return items[:k]
    cand = items[:max(pool, k)]
    vecs: dict = {}
    for it in cand:
        mid = it.get("memory_id")
        if not mid:
            continue
        try:
            v = _candidate_vecs.get(mid, embed_cache.make_key(_candidate_text(it)))
        except Exception:
            v = None
        if v:
            vecs[mid] = v

    def _sim(a: str, b: str) -> float:
        va, vb = vecs.get(a), vecs.get(b)
        if not va or not vb:
            return 0.0
        na, nb = _candidate_norm(a, va), _candidate_norm(b, vb)
        if not na or not nb:
            return 0.0
        return _dot(va, vb) / (na * nb)

    selected: list[dict] = []
    remaining = list(cand)
    while remaining and len(selected) < k:
        best, best_val = None, None
        for it in remaining:
            mid = it.get("memory_id")
            rel = float(it.get("_score") or 0.0)
            div = max((_sim(mid, s.get("memory_id")) for s in selected), default=0.0)
            val = lam * rel - (1.0 - lam) * div
            if best_val is None or val > best_val:
                best, best_val = it, val
        selected.append(best)
        remaining.remove(best)
    if stats is not None:
        stats["mmr_lambda"] = lam
        stats["mmr_pool"] = len(cand)
        stats["mmr_selected"] = len(selected)
    return selected


# ---------- 预算裁剪 ----------

def budget_clip(items: list[dict],
                max_tokens: int = 5000,
                max_items: int = 10) -> dict:
    """P1-2 预算裁剪

    Args:
        items: Phase2 输出
        max_tokens: 总 token 硬上限（默认 5000，L1 摘要档）
        max_items: 条目数硬上限（默认 10）

    Returns: {
        "items": [...], "truncated": bool,
        "tokens_used": int, "items_kept": int
    }
    """
    # 粗估 token：字符数 / 2.5（中文大约）
    kept = []
    tokens_used = 0
    truncated = False

    for item in items:
        summary = item.get("summary", "") or ""
        est_tokens = len(summary) / 2.5
        if tokens_used + est_tokens > max_tokens or len(kept) >= max_items:
            truncated = True
            break
        kept.append(item)
        tokens_used += est_tokens

    return {
        "items": kept,
        "truncated": truncated,
        "tokens_used": round(tokens_used),
        "items_kept": len(kept),
    }


# ---------- Cross-encoder 重排序（第 4 项）----------
#
# 为什么必须是 cross-encoder，而不是"再算一遍向量"
# ------------------------------------------------
# 天花板曲线实测（locomo-test/stage2_oracle_curve.py，n=1,982，5,871 行库、只读）：
#   cat3 开放域   证据∈候选集 90.2%   @15 37.0%  @50 58.7%  @100 67.4%  @200 77.2%
# 即：**证据早就在候选集里，只是被排在第 15~50 名**。
# bi-encoder（bge-m3 各自独立编码再算余弦）结构上修不了这件事 —— 它拿不到
# "这两段东西在回答同一个问题"的信息；cross-encoder 把 query+doc 拼起来过一遍
# 模型，天生就是干这个的。
#
# 顺带解释两个已确认的负结果：MMR（多样性）与 PRF（实体扩候选）对 cat3 都无效
# （MMR 全量 −10.6 点、PRF cat3 +0.0 点），因为**它们动的是候选集构成，
# 而 cat3 缺的是排序深度**。补再多候选，排在第 20 名之后一样进不了 top-15。
#
# 本机实测的 logit 分离度（bge-reranker-v2-m3-Q8_0，GPU 全量）：
#   "Joanna said she loves hiking"        -> -3.76   相关
#   "Nate mentioned he enjoys hiking"     -> -4.52   相关
#   "The weather was rainy last Tuesday"  -> -11.04  无关
#   "software architecture for memory"    -> -11.04  无关
# 相关与无关相差约 7 个 logit。分数是**原始 logit，不是 0~1 概率**，只用于排序。
#
# 延迟（热态实测）：30 条 88ms / 50 条 137ms / 100 条 259ms（约 2.6ms/条）。
# 所以 `rerank_pool` 默认 **50**：能吃下 @50 那段最大的余量（cat3 @15→@50 有 +21.7 点），
# 总延迟 101+137 ≈ 238ms，仍在「<300ms」验收线内；调到 100 会到 ~360ms，超线。
#
# ⚠️ 三条硬要求（本模块老规矩：旁路增强永远不许拖垮检索）
#   1. **fail-open**：服务不可用/超时/返回残缺 → 保持原序返回，绝不抛异常；
#   2. **默认关**：`retrieval.rerank_enabled`，先测量再开；
#   3. **不覆盖 `_score`**：重排分数另存 `_rerank_score`。`_score` 是 heat/count
#      加权后的相关性语义，审计与对照实验都依赖它，不能被重排悄悄改掉。

def _rerank_scores(query_text: str, docs: list, timeout: float = 20.0):
    """调 llama.cpp 的 /v1/rerank，返回与 docs 等长的 score 列表。

    服务端响应形如::

        {"results": [{"index": 0, "relevance_score": -3.76}, ...]}

    失败（不可用/超时/条数对不上/字段缺失）一律返回 ``None``，
    由调用方决定退化行为 —— **本函数不抛异常**。

    ⚠️⚠️ 2026-10-01 **加围栏**（原实现是"静默失败 + 熔断级联"，最难排查的那一类）
    ----------------------------------------------------------------------
    实测这个重排器有**两层长度限制**，而原实现一处都不管：

      * **单篇**：1536 字符 OK · **2048 字符失败**  → 现按 `_RERANK_DOC_MAX` 截断；
      * **单批总长**：64 篇 × 1200 = 7.7 万字符**也失败**
        （只按"条数"分块不够）→ 现按 `_RERANK_BATCH_CHARS` **累计字符**分批。

    而失败一旦发生会**熔断** `_RERANK_DOWN_UNTIL`，后续调用**秒返 None** →
    **级联**，外部看起来像"重排完全不能用"。原实现只报一个笼统的
    `unavailable_or_incomplete`，于是：
      * 不知道是**没起服务**、**文档太长**、**批次太大**，还是**熔断中**；
      * 一条超长摘要（`rerank_doc='auto'` 用 `summary`，**没有长度上限**）
        就能把整个重排**静默停摆 30 秒**，而重排是第 5 步、fail-open 不报错。

    现在**每一种失败路径都留痕**（`_RERANK_LAST` + 限频 stderr 告警），
    并可通过 `_rerank_status()` 查。**"没有反馈"本身就是 bug** —— 这条是作者要求的。
    """
    global _RERANK_DOWN_UNTIL, _RERANK_LAST, _RERANK_WARNED_AT
    docs = list(docs)
    if not docs:
        return []
    # ① 兜底：单篇截断（并记账，让"截过"这件事可见）
    n_trunc = 0
    fixed = []
    for d in docs:
        t = '' if d is None else str(d)
        if len(t) > _RERANK_DOC_MAX:
            n_trunc += 1
            t = t[:_RERANK_DOC_MAX]
        fixed.append(t)
    # ② 兜底：按**累计字符**分批（不是按条数）
    batches, buf, blen = [], [], 0
    for t in fixed:
        if buf and blen + len(t) > _RERANK_BATCH_CHARS:
            batches.append(buf)
            buf, blen = [], 0
        buf.append(t)
        blen += len(t)
    if buf:
        batches.append(buf)
    if time.time() < _RERANK_DOWN_UNTIL:
        _rerank_note('breaker_active', f'熔断中，还剩 '
                     f'{_RERANK_DOWN_UNTIL - time.time():.0f}s')
        return None
    out: list = [None] * len(fixed)
    for bi, chunk in enumerate(batches):
        off = sum(len(b) for b in batches[:bi])
        try:
            r = requests.post(
                f"{_cfg_str('rerank_base', _LLAMA_RERANK_BASE)}/v1/rerank",
                json={"model": _cfg_str('rerank_model', _RERANK_MODEL),
                      "query": query_text, "documents": chunk},
                timeout=timeout,
            )
            if r.status_code != 200:
                _RERANK_DOWN_UNTIL = time.time() + _LLAMA_RETRY_AFTER
                _rerank_note('http_%d' % r.status_code,
                             f'第 {bi + 1}/{len(batches)} 批 · '
                             f'该批 {len(chunk)} 篇 {sum(len(x) for x in chunk)} 字符')
                return None
            got = 0
            for it in (r.json().get("results") or []):
                i = it.get("index")
                s = it.get("relevance_score", it.get("score"))
                if isinstance(i, int) and 0 <= i < len(chunk) and s is not None:
                    out[off + i] = float(s)
                    got += 1
            if got != len(chunk):
                # 只要有一条没拿到分就整体放弃：宁可保持原序，也不要"半重排"出
                # 一个分数缺失、顺序自相矛盾的结果（那比起不重排更难排查）。
                _rerank_note('missing_scores',
                             f'第 {bi + 1}/{len(batches)} 批 · 只拿到 '
                             f'{got}/{len(chunk)} 个分')
                return None
        except Exception as e:              # noqa: BLE001 - 旁路增强失败绝不影响检索
            _RERANK_DOWN_UNTIL = time.time() + _LLAMA_RETRY_AFTER
            _rerank_note(f'exception:{type(e).__name__}', str(e)[:120])
            return None
    _RERANK_LAST.update({'ok': True, 'reason': 'ok', 'detail': '', 'ts': time.time(),
                         'n': len(fixed), 'batches': len(batches),
                         'truncated': n_trunc})
    if n_trunc:
        # 截断过就要说 —— 它意味着"重排看到的内容比实际少"，属可预期但必须知情。
        # ⚠️ 这里必须**合并**而不是覆盖 `_RERANK_LAST`（第一版就是覆盖，
        #    于是 `truncated` 计数被冲掉，断言 ①b 抓到）。
        _rerank_note('truncated_docs', f'{n_trunc}/{len(fixed)} 篇超过 '
                     f'{_RERANK_DOC_MAX} 字符被截断', warn=False, ok=True)
    return out if all(v is not None for v in out) else None


_RERANK_DOC_MAX = 1024        # 单篇上限（实测 1536 OK / 2048 失败，留余量）
_RERANK_BATCH_CHARS = 8000    # 单次请求总字符上限（实测 7.7 万会失败）
_RERANK_WARNED_AT = 0.0
_RERANK_LAST: dict = {'ok': None, 'reason': 'never_called', 'ts': 0.0,
                      'fails': 0}


def _rerank_note(reason: str, detail: str = '', warn: bool = True,
                 ok: bool = False) -> None:
    """记一次重排异常/截断，并**限频**告警（默认 60s 最多一条）。

    为什么要限频：检索是每次提问都跑的，不限频会把日志淹掉 ——
    但**完全不报也不行**（这正是原来的毛病）。所以：**记账总是做，告警限频**。

    ⚠️ 必须 **`update` 合并**，不能整个替换 `_RERANK_LAST` ——
    否则会把成功路径刚写进去的 `truncated` / `batches` 冲掉（踩过）。
    """
    global _RERANK_WARNED_AT
    _RERANK_LAST.update({'ok': ok, 'reason': reason, 'detail': detail,
                         'ts': time.time(),
                         'fails': _RERANK_LAST.get('fails', 0) + (0 if ok else 1)})
    if warn and time.time() - _RERANK_WARNED_AT > 60:
        _RERANK_WARNED_AT = time.time()
        print(f'[B4] rerank failed ({reason}): {detail} -- '
              f'delivering in original order (fail-open), '
              f'total failures {_RERANK_LAST["fails"]}', file=sys.stderr)


def _rerank_status() -> dict:
    """重排的健康状态 —— 供诊断/健康检查查（**不许只靠日志**）。"""
    return {**_RERANK_LAST,
            'breaker_active': time.time() < _RERANK_DOWN_UNTIL,
            'breaker_until': _RERANK_DOWN_UNTIL,
            'doc_max': _RERANK_DOC_MAX,
            'batch_chars': _RERANK_BATCH_CHARS}


def _rerank_docs(head: list, doc_source: str = 'auto',
                 query_text: str = '', facts_gate: Optional[bool] = None) -> list:
    """重排这一环该拿**哪份文本**去评（V1.3 增量 1，2026-09-30）。

    * `auto`（**生产默认**）：`_candidate_text` = `summary + core_entities`。
      生产里**摘要跟随用户/源语言**，所以它天然与查询同语言 —— 不需要额外处理。
    * `raw`：**原文**（B3 `memories_fts_raw.head`，索引时存好的前 512 字符）。
      给"摘要语言与源语言不一致"的语料用 —— 本仓的 LoCoMo 评测库正是如此
      （摘要中文 / 原文英文 / 查询英文）。

    为什么必须留这个开关，而不是统一改成 `raw`：
    实测「融合 top30 → cross-encoder」这一环，**读摘要是 72.0%、读原文是 81.8%（+9.8）**，
    而**按现状读摘要时它比"不重排"（75.6%）还低 3.6** —— 即病根是
    "候选靠英文原文入选、CE 却只拿到中文摘要"，**重排与索引看的不是同一份文本**。
    生产上 `auto` 已经是对的（摘要同语言）；评测上不用 `raw` 会把成绩**量低 9.8 点**。
    **两种语料形态，各用各的正确口径。**

    ⚠️ `raw` 走的是索引时存好的 `head`，**不在热路径上现读冷库** ——
    重排池 30 条/查询，现读就是每查询 30 次扫盘。

    ★ 2026-12-10（方案 C，`features.rerank_facts_gate`，**1.5 默认开**）：
    开关打开且 `query_text` 是**值类查询**（`is_value_query()`）时，`auto` 改用
    `_candidate_text_with_facts()` —— 让重排重新看到 facts（值探针的收益面）；
    其他查询仍用 `_candidate_text()`（摘要+实体，= 方案 A 现状）。
    `facts_gate=None` 时按 `rerank_facts_gate_enabled()` 解析；显式 False 一律走现状。
    ⚠️ `raw` 分支不受本开关影响（原文本来就没有 facts 段）。
    """
    if doc_source == 'raw':
        try:
            from services.B3_header_engine import raw_heads
            heads = raw_heads([it.get('memory_id') for it in head])
        except Exception:                      # noqa: BLE001 - 取不到就整体回退
            heads = {}
    else:
        heads = {}
    gate_on = (rerank_facts_gate_enabled() if facts_gate is None
               else bool(facts_gate))
    use_facts = bool(gate_on) and is_value_query(query_text)
    text_fn = _candidate_text_with_facts if use_facts else _candidate_text
    return [((heads.get(it.get('memory_id')) or text_fn(it) or '')
             [:_RERANK_DOC_CHARS]) for it in head]


def rerank_top(query_text: str, ranked: list, pool: int,
               stats: Optional[dict] = None, doc_source: str = 'auto',
               recency_map: Optional[dict] = None,
               recency_pool_first: bool = True,
               bonus_map: Optional[dict] = None,
               facts_gate: Optional[bool] = None) -> list:
    """用 cross-encoder 重排 ``ranked[:pool]``，返回整体重排后的列表。

    尾部（``ranked[pool:]``）保持原序接在后面 —— 后续 `budget_clip` 是**保序截断**，
    所以交付顺序就等于这里的顺序。

    ★ 2026-10-12：多一个 `recency_map`（`{memory_id: _recency}`）。
    这是"问最近却给几个月前"的**最后一处作案现场** —— 重排按"这条和问题像不像"打分，
    而"最近做了什么"与几个月前那些"做了什么"照样很像；再叠加 `α·heat`（老条目 heat
    45~70、新条目 1~6），窗口内的条目必然掉队。两处修：
      ① `_final_score` 里**原样加上 recency 项** —— 与 Phase2 用同一份分数，
         于是"Phase2 按时间优先了、重排又排回去"这种半生效状态不会出现；
      ② `recency_pool_first=True` 时，**池子优先装满窗口内的候选** ——
         重排只能重排它看到的东西，窗口内条目如果压根不在 `ranked[:pool]` 里，
         加多少分都没用（这是"改了却没效果"的经典死法）。

    fail-open：拿不到分数就**原样返回**（顺序与长度都不变）。
    """
    if not ranked:
        return ranked
    pool = max(1, min(int(pool), len(ranked)))
    rmap = recency_map or {}

    # ① 入池保护：先把窗口内的条目填进池子，剩余名额再按原序补。
    reordered_for_pool = False
    if rmap and recency_pool_first:
        inside = [it for it in ranked if rmap.get(it.get('memory_id'), 0.0) > 0]
        if inside:
            keep = {id(it) for it in inside[:pool]}
            head_src = inside[:pool] + [it for it in ranked if id(it) not in keep]
            if len(head_src) >= pool:
                ranked = head_src
                reordered_for_pool = True

    head = ranked[:pool]
    # ★ 2026-12-10（方案 C）：门控只在重排文本这一环生效；关着时 `facts_gate=False`
    #   让 `_rerank_docs()` 走 `_candidate_text()`（与改动前逐字相同）。
    docs = _rerank_docs(head, doc_source, query_text=query_text,
                        facts_gate=facts_gate)
    if stats is not None and rerank_facts_gate_enabled(facts_gate):
        try:
            stats["rerank_facts_gate"] = value_query_hits(query_text)
        except Exception:                      # noqa: BLE001 - 诊断坏了不许拖垮检索
            pass
    _t0 = time.time()
    scores = _rerank_scores(query_text, docs)
    _ms = round((time.time() - _t0) * 1000, 1)
    if scores is None:
        if stats is not None:
            # ★ 不再只报笼统的 `unavailable_or_incomplete` —— 把**具体原因**带出去
            #   （`http_500` / `missing_scores` / `truncated` / `breaker_active` …），
            #   否则"重排没生效"这件事在诊断时无从下手（作者 2026-10-01 要求）。
            _st = _rerank_status()
            stats["rerank"] = {"applied": False, "pool": pool, "ms": _ms,
                               "reason": _st.get('reason', 'unavailable_or_incomplete'),
                               "detail": _st.get('detail', ''),
                               "breaker_active": _st.get('breaker_active'),
                               "n_fails": _st.get('fails')}
        return ranked
    # 先按重排分定名次，再把名次归一到 [0,1]，**作为原公式里 `sim` 项的替身**。
    #
    # ⚠️ 为什么不直接按重排分排序（2026-09-26 改）
    # ------------------------------------------------
    # 直接按重排分排序会让 `score = sim + α·heat + β·count` 里的 **α·heat / β·count
    # 两项彻底失效** —— 重排只看 (query, doc) 内容相关度，完全不看热度。
    # 这不是"精度微调"，而是**把 B5 热度闭环（"常用浮现"）静默删掉了**：
    # 一条被反复想起 20 次的记忆，不会因为"常用"而排上来。
    # 实测证据：`bin/verify-heat-ranking.py` 直接失败 ——
    #   「升温后排名上升 (8 -> 8)」（加热 8 次，名次一动不动）。
    # 那条断言存在的意义就是"热度必须能改变交付顺序"，所以这里不能靠改测试蒙过去。
    #
    # 改法：**让 cross-encoder 替换 `sim` 这一项，而不是替换整个 score**。
    #   * 旧: score = cosine(query, doc) + α·heat + β·count
    #   * 新: score = rank_norm(rerank_logit) + α·heat + β·count
    # α/β/_HEAT_NORM/_COUNT_NORM 全部沿用原值，所以热度语义没变，只是相关性那一项
    # 换成了更强的信号。
    #
    # 为什么用**名次**归一而不是 min-max 归一 logit：min-max 是池内相对量，
    # 当池子里所有条目都不相关（logit 全挤在一起）时，它会把噪声放大到整个 [0,1]，
    # 于是 α·heat 相对变得无足轻重。
    #
    # ⚠️ 而名次要摊到**多宽**，是这条路唯一需要定的参数，且定错过一次：
    # 第一版摊到 [0,1]，池 30 时每档步长 1/29≈0.0345，而 heat=9 的加成只有
    # `0.1×(9/50)=0.018` —— **跨不过一格**，于是 `verify-heat-ranking` 仍然报
    # 「升温后排名上升 (8 -> 8)」。
    # 正确做法是摊到**池内 `_sim` 的实际跨度**：重排决定顺序，但相关性那一项的
    # 量纲与它替换掉的 `sim` 保持一致，于是 α/β/_HEAT_NORM/_COUNT_NORM 的权重语义
    # **原样保留**（架构书那条「热度最多能反超 0.20 的相似度差」的不变式也才继续成立）。
    order = sorted(range(pool), key=lambda i: scores[i], reverse=True)
    rank_of = {idx: r for r, idx in enumerate(order)}
    denom = max(1, pool - 1)
    sims = [float(head[i].get("_sim") or 0.0) for i in range(pool)]
    span = max(sims) - min(sims)
    if span <= 0.01:
        # 池内相似度确实不分高下：此时相关性排序本就没什么信息量，让热度主导是合理的。
        # 给个下限只是防止 span=0 时步长退化成 0（全体同分）。
        span = 0.01
    out = []
    for i in range(pool):
        it = head[i]
        rel = span * (1.0 - rank_of[i] / denom)   # 名次 → 与 `sim` 同量纲，越大越好
        heat = float(it.get("heat") or 0.0)
        cnt = float(it.get("count") or 0.0)
        rec = float(rmap.get(it.get("memory_id"), 0.0) or 0.0)
        recent = _recent_bonus(it, time.time())      # ★ V1.1（重排是最后一处打分，必须同源）
        it["_rerank_score"] = round(scores[i], 4)
        it["_final_score"] = round(
            rel + _ALPHA * min(1.0, heat / _HEAT_NORM)
                + _BETA * min(1.0, cnt / _COUNT_NORM)
                + rec + recent + float((bonus_map or {}).get(it.get("memory_id"), 0.0)), 6)
        out.append(it)
    # `_score` 保持 Phase2 原值不动（审计/对照实验依赖它）；
    # 这里的稳定排序保证同分者维持 Phase2 原序。
    out.sort(key=lambda x: x["_final_score"], reverse=True)
    blend_moved = sum(1 for pos, it in enumerate(out)
                      if it is not head[order[pos]])
    out.extend(ranked[pool:])
    if stats is not None:
        stats["rerank"] = {"applied": True, "pool": pool, "ms": _ms,
                           "reason": "ok",
                           "truncated": _rerank_status().get('truncated', 0),
                           "batches": _rerank_status().get('batches'),
                           "best": round(scores[order[0]], 3),
                           "worst": round(scores[order[-1]], 3),
                           "top1_changed": order[0] != 0,
                           "blend_moved": blend_moved,
                           # 让"这次重排有没有为时间窗口让路"可核对
                           "recency_in_pool": sum(
                               1 for it in head if float(rmap.get(it.get("memory_id"), 0.0) or 0.0) > 0),
                           "recency_pool_first": bool(rmap and reordered_for_pool)}
    return out


# ---------- V1.3 增量 1：四路召回 + RRF 融合（2026-09-30）----------
#
# 架构图 §四 增量 1：
#     路1 语义（bge-m3，已有） ┐
#     路2 实体（core_entities） ├→ RRF k=60 等权 → top-30 → cross-encoder → top-15
#     路3 时间（source_date）   │
#     路4 词法（**原文** FTS5）  ┘
#
# 为什么路4 索引的是**原文**而不是现有 `memories_fts`（摘要）：
# 实测 `locomo-test/_route2_lexical_verify.txt`，1974 题 —— 索引摘要 11.9%、
# 索引原文 **63.9%**，差 5 倍。根因是**语言错配**（查英文 / 摘要中文），
# 不是分词器。所以规则是「**索引原文实际说的语言**」。
#
# 实测结论（`_route4_fusion_verify.txt` / `_route5b_rerank_doc_verify.txt`）：
#   * 四路等权融合 75.6% vs 最好单路 63.9%（+11.8，CI[+9.8,+13.7]，p=0.0000）
#   * **等权最优** —— 任何降权/加权都是负的（语义降权0.5 −2.5、词法加权2.0 −2.4）
#   * ★ **实体路的增益在词法路存在时被吸收**（留一法 −0.2，不显著）：
#     词法路用整篇原文、实体路只用 20 个实体名，前者是后者的超集。
#     保留它是因为它**不依赖原文**（原文取不到时的兜底）。
#   * 端到端 9B：F1 0.335 → 0.400（+0.065，p=0.0000，1986 题全量）
#
# ⚠️ 本块**默认关闭**（`retrieval.routes_enabled`），因为：
#   1. 它动的是主检索管道，必须先能一键对照回退；
#   2. 评测侧与生产侧要能各自选口径（见 `_rerank_docs` 的 `doc_source`）。

_ROUTE_CACHE: dict = {}
_LEGACY_WARNED = False           # `routes_legacy` 的告警只喊一次（见 retrieve）
_ROUTES_EMPTY_WARNED = False     # 「四路全空 → 退回旧 Phase1」的告警只喊一次

# ---------- ★ 语言：在边界判**一次**，所有路读同一张策略表（V1.3.4 步骤 1）----------
#
# 为什么要有这一块（2026-10-01）：V1.3.3 里语言判断是**碎在各路里**的 ——
# `pick_lexical` 自己算一次 CJK 比，再打算给路2/路3 各加一套。那是"同一件事判多次"，
# 迟早不一致。IR 的标准做法是：**语言是文本的属性**，
#   * **文档语言**在**建索引时**定死（原文表=英 / 摘要表=中，B3 已经如此）；
#   * **查询语言**在**入口判一次**，作为标签往下传。
# 所以这里只留一个判断点 + 一张表；**各路不得自己再判语言**。
LANG_CJK_MIN = 0.15               # 中文查询里常混英文专名（"卡罗琳的 LGBTQ 小组"），故不取 1.0

# 语言相关的**唯一**决策处。含义：
#   True/False  → 该路在该语言下是否参与融合
#   'raw'/'summary' → 词法路打哪张索引表
# ⚠️ 初始值全部来自 V1.3.4 文档 §1.1 的**实测**，不是拍的：
#   entity 英文 −0.0441（关掉更好）/ 中文 +0.0369~+0.0494
#   time   中文 +0.0611 / 英文 +0.0323（**两语言都为正 → 不门控**）
#   lexical 中文打摘要表（打原文表命中 0/50）、英文打原文表
ROUTE_LANG = {
    'semantic': {'zh': True,      'en': True},
    'entity':   {'zh': True,      'en': False},
    'time':     {'zh': True,      'en': True},
    'lexical':  {'zh': 'summary', 'en': 'raw'},
}


def query_lang(text: str) -> str:
    """查询语言 —— **整个检索链里只在这里判一次**。纯函数、可复现。"""
    return 'zh' if _cjk_ratio(text) >= LANG_CJK_MIN else 'en'
_ROUTE_NAMES = ('semantic', 'entity', 'time', 'lexical')


def invalidate_route_cache() -> None:
    """丢掉实体路/时间路的进程内索引缓存。

    写入之后由调用方（或本模块的 `retrieve` 检测到写纪元变化）自动失效；
    需要手工失效的场景：**别的进程**直接改了 header.db。
    """
    _ROUTE_CACHE.clear()


# ---------- ★ 2026-11-05 阶段 2：路1「语义」独立名次表（全库向量矩阵 → top-k） ----------
#
# 它与 `phase2_rank`（精排）**不是同一件事**，别混：
#   · `phase2_rank` 在**调用方给的候选子集**上算余弦，再叠 heat/count/recency、截 top_k
#     —— 它答"这批候选里谁该排前面"；
#   · 本路在**全库**上算余弦，只按余弦降序出 k 个 id —— 它答"全库里哪 k 条最像"。
#     不参与 heat / 阈值 / 过滤 / 排序（那些是精排与调用方的事，契约 §1.6）。
# 阶段 2 的候选生成 = 四路各出 top-k → RRF 融合；`semantic_rank_table()` 就是其中语义那一路。
#
# 为什么用全库矩阵：1003×1024 float64 的一次 matmul 实测 **0.2ms**（BLAS），
# 而同样规模逐条 Python 点积约 300ms（阶段 1 的老路）。矩阵按 `(行数, 写纪元)` 缓存，
# 稳态每次查询只剩 `count(*)`（~0.1ms）+ 一次 matmul。
#
# ⚠️ 缺 numpy 时**直接返回 None**（"这一路跳过"），绝不在这里写纯 Python 全库循环：
#    那是"静默变慢"（契约 §1.5），比少一路更糟。
# ⚠️ 库 > `_FULLVEC_MAX_ROWS` 时同样返回 None，ANN 是阶段 3 的事（TODO 见该常量）。
_FULLVEC_LOCK = threading.Lock()   # 建矩阵时串行（防并发查询把冷建重复做 N 遍）
_FULLVEC_CACHE: dict = {}          # {'snap': _build_fullvec_matrix() 的返回值}


def invalidate_fullvec_cache() -> None:
    """丢掉语义路的全库向量矩阵缓存（下一次调用会重新扫表建矩阵）。

    正常由缓存的键 `(count_total(), write_epoch())` 自动失效；需要手工清的场景与
    `invalidate_route_cache()` 相同：**别的进程**直接改了 header.db（本进程的写纪元看不到）。
    """
    with _FULLVEC_LOCK:
        _FULLVEC_CACHE.clear()


def cand_per_route() -> int:
    """每路 top-k（config: `retrieval.cand_per_route`，默认 `_CAND_N`=200）"""
    return _cfg_int('cand_per_route', _CAND_N)


def cand_pool_max() -> int:
    """融合池安全阀（config: `retrieval.cand_pool_max`，默认 `_CAND_POOL_MAX`=1000）"""
    return _cfg_int('cand_pool_max', _CAND_POOL_MAX)


def _fullvec_key() -> tuple:
    """矩阵缓存键 = `(库行数, 写纪元)` —— 与 `_route_objects()` 同口径。

    为什么两个都要：`count(*)` 只在增删时变，而**内容更新**（重新提炼导致
    summary/core_entities 变了）不改行数 —— 只看行数会让矩阵静默陈旧；
    只看写纪元则跨进程不可见（`write_epoch` 只计本进程经 B3 的写入）。
    """
    from services.B3_header_engine import count_total, write_epoch
    return (int(count_total()), int(write_epoch()))


def _vec_f64(v):
    """任意向量容器 → float64 ndarray（矩阵行）。

    `embed_cache.get_vectors()` 返回 `array('f')`（落盘原样 float32），
    HTTP 路径返回 `list[float]`。float32 → float64 是**精确无损**的，
    所以统一成 float64 —— 与 `_phase2_batch_cosine` 的精度口径一致（那里有完整论证）。
    """
    typecode = getattr(v, 'typecode', None)
    if typecode == 'f':
        return _np.frombuffer(v, dtype=_np.float32).astype(_np.float64)
    if typecode == 'd':
        return _np.frombuffer(v, dtype=_np.float64).astype(_np.float64, copy=True)
    return _np.asarray(v, dtype=_np.float64)


def _build_fullvec_matrix(key: tuple) -> Optional[dict]:
    """扫全表 → 取/补向量 → 归一化成 float64 单位矩阵。建不起来返回 None。

    返回快照 dict：`{key, ids, mat, n, dim, rows, excluded, build_ms}`
      · `ids` 与 `mat` 的**行一一对应**，行序 = `ORDER BY rowid`（固定行序是确定性的前提：
        同分条目按行序破平，否则每次扫描顺序不同会让名次抖动）；
      · `mat` 的每一行**已按模长归一**（"模长归一在矩阵列上做一次"，契约 §1.4）——
        查询时只剩一次 matmul + 一次除以 query 模长。
    """
    from services.B3_header_engine import get_conn
    t0 = time.time()

    # ① 全库取行：文本一律走 `_candidate_text()`（全流程唯一入口，别自己拼 summary+entities）
    rows: list[dict] = []
    conn = get_conn()
    try:
        for r in conn.execute(
                "SELECT memory_id, summary, core_entities FROM memories ORDER BY rowid"):
            d = dict(r)
            try:
                d["core_entities"] = json.loads(d.get("core_entities") or "[]")
            except Exception:                 # noqa: BLE001 - 脏 JSON 当空，不让一条坏行废掉矩阵
                d["core_entities"] = []
            if not isinstance(d["core_entities"], list):
                d["core_entities"] = []
            if d.get("memory_id"):
                rows.append(d)
    finally:
        conn.close()
    if not rows:
        return None

    keys = [embed_cache.make_key(_candidate_text(r)) for r in rows]

    # ② 向量来源：**只走已有的** `embed_cache.get_vectors()` 批量取（实测 1000 条 ~6ms）
    vecmap: dict = {}
    try:
        vecmap = embed_cache.get_vectors(keys) if embed_cache.enabled() else {}
    except Exception:                         # noqa: BLE001 - 落盘缓存坏了不该让整路失败
        vecmap = {}

    # ③ 缺向量的行交给现有 `_embed_candidates()` 补齐（进程缓存→落盘→批量 HTTP→hash 兜底，
    #    复用，**不在这里另写 HTTP 调用**），补完从进程内缓存读回。
    todo = [(r, k) for r, k in zip(rows, keys) if k not in vecmap]
    if todo:
        try:
            _embed_candidates([r for r, _ in todo])
        except Exception:                     # noqa: BLE001 - 补不齐就少几条，整路不废
            pass
        for r, k in todo:
            v = _candidate_vecs.get(r["memory_id"], k)
            if v is not None:
                vecmap[k] = v

    # ④ 维度对齐：以 **1024**（bge-m3 真模型维）为准；维度不一致会让 `matmul` 抛异常，
    #    所以 384 维 hash 兜底的行**排除出矩阵**并计入 stats['fullvec']['excluded']。
    #    例外：库里一条 1024 都没有（嵌入服务从未成功，全是兜底）→ 退用出现最多的维度，
    #    否则这一路在那种部署下会**永久**返回 None（比"少几维"更糟）。
    dim_counts: dict = {}
    for k in keys:
        v = vecmap.get(k)
        if v is not None and len(v):
            dim_counts[len(v)] = dim_counts.get(len(v), 0) + 1
    if not dim_counts:
        return None
    dim = 1024 if 1024 in dim_counts else max(dim_counts, key=dim_counts.get)

    ids: list[str] = []
    arrs: list = []
    excluded = 0
    for r, k in zip(rows, keys):
        v = vecmap.get(k)
        if v is None or len(v) != dim:
            excluded += 1
            continue
        ids.append(r["memory_id"])
        arrs.append(_vec_f64(v))
    if not arrs:
        return None

    mat = _np.vstack(arrs)                                        # (n, dim) float64
    norms = _np.sqrt(_np.einsum('ij,ij->i', mat, mat))            # 对应旧 `_vec_norm(row)`
    unit = _np.zeros_like(mat)
    with _np.errstate(divide='ignore', invalid='ignore'):
        # 零模长行（空文本）归一后整行为 0 → 与任何 query 的余弦都是 0，排最后，不抛错
        _np.divide(mat, norms[:, None], out=unit, where=(norms > 0)[:, None])
    del mat, arrs

    return {
        'key': key,
        'ids': ids,
        'mat': unit,
        'n': len(ids),
        'dim': int(dim),
        'rows': len(rows),
        'excluded': int(excluded),
        'build_ms': round((time.time() - t0) * 1000, 1),
    }


def semantic_rank_table(query_text: str, k: int = _CAND_N,
                        query_vec: Optional[list] = None,
                        stats: Optional[dict] = None) -> Optional[list[str]]:
    """全库向量矩阵 matmul → top-k memory_id 名次表（按余弦降序）。

    Args:
        query_text: 查询原文（`query_vec` 为 None 时用它算 query 向量）。
        k: 取多少条（默认 `_CAND_N`=200；config `retrieval.cand_per_route` 由调用方读）。
        query_vec: 调用方已经算好的 query 向量（省一次嵌入；维度必须与库内一致）。
        stats: 诊断字典（写 `stats['semantic']` 与 `stats['fullvec']`）。

    Returns:
        list[str] —— 长度 = min(k, 库内可用向量条数)，**不含重复 id**；
        None      —— 本路不可用（numpy 缺失 / 库超大 / 矩阵建不起来 / query 维度不符）。
                     ⚠️ None 的语义是「这一路跳过」，不是「没有候选」（空列表才是）。
    """
    t0 = time.time()
    try:
        k = int(k if k is not None else _CAND_N)
    except Exception:                          # noqa: BLE001
        k = _CAND_N
    row: dict = {'ok': False, 'k': k, 'n': 0, 'top_sim': None, 'min_sim': None, 'ms': 0.0}
    if stats is not None:
        stats['semantic'] = row

    if k <= 0:
        row.update(ok=True, ms=0.0)            # 长度 = min(k, n) = 0
        return []

    # ① 能力门：numpy 缺失 → 这一路跳过。**不写纯 Python 全库循环**（见文件头注释）。
    if not _PHASE2_NUMPY_ENABLED or _np is None:
        row['error'] = 'numpy_unavailable'
        row['ms'] = round((time.time() - t0) * 1000, 2)
        return None

    q_text = query_text or ''
    if not q_text.strip() and query_vec is None:
        row.update(ok=True, error='empty_query')   # 空查询：这一路**没有候选**（≠ 不可用）
        row['ms'] = round((time.time() - t0) * 1000, 2)
        return []

    try:
        key = _fullvec_key()
        # ② 库超大：跳过（ANN 是阶段 3 的事，这里不自己实现）
        if key[0] > _FULLVEC_MAX_ROWS:
            row['error'] = 'library_too_large'
            row['rows'] = key[0]
            row['ms'] = round((time.time() - t0) * 1000, 2)
            return None

        # ③ 缓存：键相同 → **不重扫全表**（契约 §1.3）；未命中才建，且建的时候串行
        snap = _FULLVEC_CACHE.get('snap')
        cache_hit = bool(snap) and snap.get('key') == key
        if not cache_hit:
            with _FULLVEC_LOCK:
                snap = _FULLVEC_CACHE.get('snap')      # 双检：等锁期间别的查询建好了
                cache_hit = bool(snap) and snap.get('key') == key
                if not cache_hit:
                    snap = _build_fullvec_matrix(key)
                    if snap is None:
                        row['error'] = 'matrix_unavailable'
                        row['ms'] = round((time.time() - t0) * 1000, 2)
                        return None
                    _FULLVEC_CACHE['snap'] = snap

        # ④ query 向量 + 一次 matmul
        qv = query_vec if query_vec is not None else _embed_text(q_text)
        q = _np.asarray(qv, dtype=_np.float64)
        if q.ndim != 1 or q.shape[0] != snap['dim']:
            row['error'] = 'query_dim_mismatch'
            row['dim'] = int(snap['dim'])
            row['query_dim'] = int(q.shape[0]) if q.ndim == 1 else -1
            row['ms'] = round((time.time() - t0) * 1000, 2)
            return None
        qnorm = float(_np.sqrt(_np.dot(q, q)))     # 等价于 `_vec_norm(query_vec)`
        if qnorm == 0.0:
            row.update(ok=True, error='zero_query_norm')
            row['ms'] = round((time.time() - t0) * 1000, 2)
            return []

        sims = snap['mat'] @ q                     # 行已归一 → 点积 / qnorm 即余弦
        if qnorm != 1.0:
            sims /= qnorm

        n = int(snap['n'])
        kk = min(k, n)
        if kk <= 0:
            row.update(ok=True, ms=round((time.time() - t0) * 1000, 2))
            return []
        # 稳定排序 + 固定行序 → 同 query 连跑两次**逐位相同**（确定性验收项）
        order = _np.argsort(-sims, kind='stable')[:kk]
        ids_snap = snap['ids']
        out: list[str] = []
        seen: set = set()
        for i in order.tolist():
            mid = ids_snap[int(i)]
            if mid in seen:                        # memory_id 是主键，理论不会重；这里兜底
                continue
            seen.add(mid)
            out.append(mid)

        row.update({
            'ok': True, 'k': k, 'n': len(out), 'available': n,
            'top_sim': round(float(sims[order[0]]), 4),
            'min_sim': round(float(sims[order[kk - 1]]), 4),
            'cache': 'hit' if cache_hit else 'miss',
            'dim': int(snap['dim']), 'total': int(snap['rows']),
            'excluded': int(snap['excluded']), 'build_ms': snap.get('build_ms'),
            'ms': round((time.time() - t0) * 1000, 2),
        })
        if stats is not None:
            stats['fullvec'] = {
                'rows': int(snap['rows']), 'excluded': int(snap['excluded']),
                'dim': int(snap['dim']), 'cache': 'hit' if cache_hit else 'miss',
                'build_ms': snap.get('build_ms'),
            }
        return out
    except Exception as error:                     # noqa: BLE001 - 加速路坏了绝不许拖垮检索
        row['error'] = f'{type(error).__name__}: {error}'
        row['ms'] = round((time.time() - t0) * 1000, 2)
        return None


def enabled_routes() -> set:
    """哪几路参与融合（`retrieval.routes`，逗号分隔）。

    ★ 为什么需要**按路开关**（2026-09-30）
    ------------------------------------
    实测四路里**只有两路在挣饭吃**（`_route4_fusion_verify.txt` 留一法）：

        去掉 词法   −12.6        去掉 语义  −4.9
        去掉 时间   −0.4（非显著） 去掉 实体  −0.2（非显著）

    原因是具体的、不是"玄学"：
    * **实体路的增益被词法路吸收** —— 词法路用**整篇原文**，实体路只用 20 个实体名，
      前者是后者的超集（LoCoMo 的实体表里也基本是人名）。
    * **时间路在这个语料上没有输入** —— 查询里抽得出可用时间窗口的只有 **12.9%**，
      其余 87% 交空表（英文问句里几乎没有绝对时间词；路线书写的 81.6% 复现不出来）。

    ⚠️ 但**生产与测试的结论可能不同**，所以这里做成**可配**而不是写死删掉：
    * **测试端**（LoCoMo）：原文 100% 可得 → 实体路纯冗余 → 只开 `semantic,lexical`。
    * **生产端**：`has_l3=0`（取不到原文）时**词法路整条没输入**，那时实体路是唯一
      的"结构化"信号；时间路对中文查询（"上个月做了什么"）也比英文语料有用得多。
      → 生产**先保留全部**，等真实中文流量量过再定。

    未知路名只告警、不报错（免得一个笔误让整条检索失效）。
    """
    raw = _cfg_str('routes', 'semantic,entity,time,lexical')
    want = {x.strip().lower() for x in (raw or '').split(',') if x.strip()}
    unknown = want - set(_ROUTE_NAMES)
    if unknown:
        print(f"[B4] ⚠️ retrieval.routes 里有未知路名 {sorted(unknown)}，已忽略"
              f"（可选 {list(_ROUTE_NAMES)}）", file=sys.stderr)
    got = want & set(_ROUTE_NAMES)
    return got or {'semantic'}          # 全写错时至少保住语义路，不能退化成"没有候选"


def _cjk_ratio(text: str) -> float:
    """文本里 CJK 字符占"非空白字符"的比例。判查询语言用。"""
    t = (text or '').strip()
    if not t:
        return 0.0
    nz = [c for c in t if not c.isspace()]
    if not nz:
        return 0.0
    return sum(1 for c in nz if '\u4e00' <= c <= '\u9fff') / len(nz)


def pick_lexical(query_text: str, legacy: bool = False,
                 table: Optional[str] = None):
    """选**一张**词法索引表，返回 `(搜索函数, 表名标签)`；不可用返回 `(None, 'none')`。

    `table`：显式指定 `'raw'`（原文表）/ `'summary'`（摘要+实体表）。
        V1.3.4 起**由 `ROUTE_LANG` 决定并传进来** —— 本函数不再自己判语言。
    `legacy=True`：还原 V1.3.3 修复前行为：一律打原文索引（中文查询于是命中 0）。
        与 `routes_legacy` 配套，供"修复前 vs 修复后"的同运行内配对使用。
    `table=None`：向后兼容 —— 按查询语言（= V1.3.3 修复后的行为）。

    ★ 2026-12-08：**词法并集开关打开时不走这里** —— 并集是"两张表都取"，
    返回单个函数无法表达，改由 `lexical_union_ids()` 提供整张并集名次表
    （见 `build_candidates_from_routes` 的 `lex_union` 分支）。本函数保持原语义，
    是为了"关掉 = 逐字旧行为"这条可回退性：关掉时连一次多余调用都没有。
    """
    from services.B3_header_engine import raw_available, raw_search
    want = 'raw' if legacy else (table or ('summary' if _cjk_ratio(query_text) >= LANG_CJK_MIN
                                           else 'raw'))
    if want == 'summary':
        try:
            from services.B3_header_engine import fts_search
            return (fts_search, 'summary')
        except Exception:                      # noqa: BLE001
            return (None, 'none')
    return (raw_search, 'raw') if raw_available() else (None, 'none')


def merge_lexical_union(summary_ids: Optional[list], raw_ids: Optional[list]) -> list:
    """把摘要名次表与原文名次表并成**一条**词法名次表：S 原名次在前，R 独有按原序追加。

    规则与 `docs/reports/原文索引全量实验-20261208.md` §3.4 的 `U_concat` **逐字同一**：
    只追加、不重排、不删减；重复 id 保留**先出现的位置**（S 名次优先），所以
    `merge(S, R)` 的第 i 条要么是 `S[i-1]`（S 够长时），要么是 R 里没被 S 覆盖过的下一条。
    `None`/空表按空处理；空 id 丢弃（防御：索引异常时可能混进 None）。

    ⚠️ 这条规则的一个直接后果（报告 §3.4）：**只用这名次表、不进重排**时，
    Recall@5/@10 与 S **逐位相同** —— "只加在表尾 = 没加"。收益必须由下游
    （候选池 + 重排，或融合公式）兑现；本函数只负责把候选**给出去**。
    """
    out: list = []
    seen: set = set()
    for ids in (summary_ids or [], raw_ids or []):
        for mid in ids:
            if mid and mid not in seen:
                seen.add(mid)
                out.append(mid)
    return out


def lexical_union_ids(query_text: str, *, k: int, filters: Optional[dict] = None,
                      info: Optional[dict] = None) -> list:
    """**词法并集名次表**：S（摘要 `fts_search`）全部命中在前，R（原文 `raw_search`）独有按原序追加。

    两路各自 fail-open（与原文路既有契约一致）：一路抛错/不可用，就只交另一路；
    两路都空 → 空表 → 调用方按"词法路跳过"处理（与 `pick_lexical` 返回 None 同义）。
    **不**在这里做过滤/阈值/重排 —— `filters` 原样传给两张表，过滤契约只有一处实现。

    Args:
        query_text: 查询原文。
        k: **每路**取多少条（生产 `retrieval.cand_per_route`，默认 200）→ 并集最多 2k 条。
        filters: 显式过滤条件（键与 `fts_search`/`raw_search` 同契约），原样传给两路。
        info: 诊断字典；非 None 时写入 `info['lex_union']`（n_s/n_r/n_merged/n_raw_only，
            以及出错时的 `errors`）—— 只在开关打开时才会有人传它。

    Returns: 去重保序的 memory_id 列表；空列表 = 两路都没命中。
    """
    from services.B3_header_engine import fts_search, raw_available, raw_search
    k = max(1, int(k))
    s_ids: list = []
    r_ids: list = []
    errors: dict = {}
    try:
        s_ids = list(fts_search(query_text, k=k, **(filters or {})) or [])
    except Exception as error:                 # noqa: BLE001 - 一路坏了不拖垮另一路
        errors['summary'] = f'{type(error).__name__}: {error}'
    try:
        if raw_available():
            r_ids = list(raw_search(query_text, k=k, **(filters or {})) or [])
        else:
            errors['raw'] = 'raw_unavailable'
    except Exception as error:                 # noqa: BLE001
        errors['raw'] = f'{type(error).__name__}: {error}'
    merged = merge_lexical_union(s_ids, r_ids)
    if info is not None:
        info['lex_union'] = {
            'n_s': len(s_ids), 'n_r': len(r_ids), 'n_merged': len(merged),
            # 「R 独有」= 并集比 S 多出来的部分，也是本开关真正改变候选池的那一块。
            'n_raw_only': len(merged) - len(s_ids),
            **({'errors': errors} if errors else {}),
        }
    return merged


def _route_objects():
    """按 `(库行数, 写纪元)` 缓存实体路/时间路的索引结构。

    为什么必须缓存：`EntityRoute.from_store()` 要扫全表 `core_entities`、
    `TimeRoute.from_store()` 要扫全表 `source_date` —— 每查询建一次就是
    **每查询一次全表扫描**（stage2 5,871 行还行，真实库 10 万行就完了）。

    为什么要 `write_epoch()` 而不只看行数：`count(*)` **只在增删时变**，
    而 `core_entities` / `source_date` 的**内容更新**不改行数 ——
    只看行数会让缓存在"重新提炼了实体"之后静默陈旧。
    """
    from services.B3_header_engine import count_total, write_epoch
    key = (count_total(), write_epoch())
    if _ROUTE_CACHE.get('key') == key:
        return _ROUTE_CACHE['ent'], _ROUTE_CACHE['time']
    from services.B4_dual_gate_retrieval.routes import EntityRoute, TimeRoute
    ent, tm = EntityRoute.from_store(), TimeRoute.from_store()
    _ROUTE_CACHE.update({'key': key, 'ent': ent, 'time': tm})
    return ent, tm


def _row_passes_filters(row: dict, filters: Optional[dict]) -> bool:
    """判断一条**融合带进来的行**是否满足调用方的显式过滤条件。

    ★ 为什么需要它（2026-11-06 修 bug，有实测复现）
    --------------------------------------------------
    `fuse_routes()` 的四路里，**只有词法路**接了 `filters`（它转发给 `fts_search` / `raw_search`）；
    **实体路与时间路根本不接受过滤条件**（`EntityRoute.rank()` 只吃 memory_id，`TimeRoute.rank()`
    只吃日期，见 `routes.py` 的签名）。于是它们经 RRF 带进 `fused` 的 id 可以落在过滤集之外，
    而 `get_by_ids()` 会把整行照样取回来 —— **一旦取回，下游就再也分不出它是不是集外的**。

    实测复现（真库 1006 条）：`task_types=['验证'] + layer='hot'`（允许集只有 12 条）时，
    旧路径交付里混进 **2 条集外条目**；沙箱环境下 `layer='cold'` 漏 2 条 warm、
    `session_ids` 组合用例漏 3 条（T3/T4 的两份独立记录）。

    修法为什么放在**物化时**而不是别处：
      · 不在各路内部加过滤 —— 那要在 `routes.py` 复制一遍过滤语义，与"过滤契约只有一处实现"
        （B3 `_filter_where` / `phase1_filter`）的原则冲突，迟早不一致；
      · 不预先算全量允许集（`phase1_filter(limit=count()+1)`）—— 那是一次额外全表扫描（~14ms），
        而**只有被带进来的那几十条**需要判断，成本低两个数量级；
      · `allowed_ids`（新路径专用）是"物化前裁名次"，这里管的是**没有 allowed_ids 的旧路径**
        以及"传入的 id 本身合法但行内容不符"的兜底。两者口径一致，互不冲突。

    口径与 `phase1_filter` 完全一致（这是唯一的过滤语义来源）：
      `task_types` → `task_type IN`；`time_buckets` → `time_bucket IN`；
      `layer` → `layer =`；`session_ids` → `session_id IN`；
      `core_entity_any` → `core_entities` 数组**任一命中**（与 B3 `_entity_ok` 同语义）。

    Args:
        row: `get_by_ids()` 返回的整行 dict（`core_entities` 已解析成 list）。
        filters: `retrieve()` 传下来的过滤字典；空/全 None 时**一律放行**（返回 True）。

    Returns: True = 这条可以进候选；False = 应被丢弃。
    """
    if not filters:
        return True
    task_types = filters.get('task_types')
    if task_types and row.get('task_type') not in task_types:
        return False
    time_buckets = filters.get('time_buckets')
    if time_buckets and row.get('time_bucket') not in time_buckets:
        return False
    layer = filters.get('layer')
    if layer and row.get('layer') != layer:
        return False
    session_ids = filters.get('session_ids')
    if session_ids and row.get('session_id') not in session_ids:
        return False
    entity_any = filters.get('core_entity_any')
    if entity_any:
        ents = row.get('core_entities')
        if isinstance(ents, str):                 # 防御：万一上游没解析成 list
            try:
                ents = json.loads(ents or '[]')
            except Exception:                     # noqa: BLE001
                ents = []
        if not (set(ents or []) & set(entity_any)):
            return False
    return True


def fuse_routes(query_text: str, ranked: list, filters: Optional[dict] = None,
                stats: Optional[dict] = None,
                routes: Optional[set] = None, legacy: bool = False,
                q_lang: Optional[str] = None,
                lang_gate: bool = True, time_order: bool = True,
                allowed_ids: Optional[set] = None) -> list:
    """四路名次表 → RRF 等权融合 → **物化成候选 dict 列表**（顺序 = 融合名次）。

    Args:
        query_text: 查询原文。
        ranked: 路1 语义的候选（`phase2_rank` 的输出，已按 `_score` 降序）。
        filters: **调用方的显式过滤条件**，原样转给路4（键与 `raw_search` 同名）。
            为什么是传参而不是在这里复制一份过滤语义：过滤契约只有一处实现
            （`phase1_filter` / `fts_search` 那一套），复制到别处迟早不一致。
        stats: 诊断字典（写进 `rank_stats["routes"]`）。
        routes: 参与融合的路名集合；`None` = 听 config（`enabled_routes()`）。
        q_lang: 查询语言（`'zh'`/`'en'`）。`None` = 自己判一次（**仅向后兼容**；
            V1.3.4 起正规路径由 `retrieve()` 判一次后传进来，见 `ROUTE_LANG`）。
        lang_gate: `True`（默认）= 按 `ROUTE_LANG[q_lang]` 决定每路是否参与。
            `False` = **绕过策略表**（各路按 `routes`/config 原样参与、词法一律打原文表），
            供"门控值多少分"的**同运行内配对**使用 —— 这种开关必须显式可配。
        allowed_ids: **显式过滤允许集**（`phase1_filter` 全量跑出来的 memory_id 集合）。
            ★ 2026-11-05 加，理由：`filters` 只传给了**词法路**（`fts_search(raw_search)`）——
            实体路（`rank()`）和时间路（`rank()`）根本不接 filters，于是它们经 RRF 带进
            `fused` 的 id 可以落在过滤集之外，物化时 `get_by_ids()` 照样把整行取回来。
            这就是旧路径实测到的「`layer='cold'` 漏 2 条 warm」的既有 bug。
            本参数在**物化之前**把 `fused` 裁到允许集内（保序），于是"过滤集外的 id"在这里
            就不可能被交付。`None`（默认）= **不裁剪**，旧行为逐字不变（回退路径必须一致）。
            ⚠️ 只在**两段融合**的第二段（`routes_only=True` 的 `retrieve`）会传它。

    Returns: 候选 dict 列表，顺序即融合名次。
    """
    from services.B3_header_engine import get_by_ids, raw_available, raw_search
    from services.B4_dual_gate_retrieval.routes import (
        rrf_fuse, VEC_N, ENT_N, TIME_N, LEX_N, SEED_FROM_VEC, RRF_K,
    )
    if not ranked:
        return ranked
    # ★ 语言：只用入口传来的那一个值；没传才自己判（向后兼容）。**不再二次判断**。
    if q_lang is None:
        q_lang = query_lang(query_text)
    # 语言门控与词法表选择**与 `build_candidates_from_routes` 共用同一份实现**
    # （`_split_routes`）：门控值写在两处迟早不一致（V1.3.4 当初就是这么修的）。
    want, dropped, lex_table = _split_routes(
        enabled_routes() if routes is None else routes, q_lang, lang_gate)

    vec_ids = [it.get('memory_id') for it in ranked[:VEC_N] if it.get('memory_id')]
    ent_ids: list = []
    time_ids: list = []
    lex_ids: list = []
    # 路2/路3：实测在测试端几乎不贡献（见 `enabled_routes` 的说明），
    # 所以**没开就一趟都不跑** —— 不是"跑了再扔掉"，那会白花全表扫描的时间。
    if want & {'entity', 'time'}:
        try:
            ent_route, time_route = _route_objects()
            if 'entity' in want:
                # ★ 必须把**查询原文**传进去：不传的话这一路只看种子记忆的实体，
                #   等于"从路1 邻域再走一跳"，不是独立维度（见 `entities_in_text`）。
                # ★ `min_hits=2`：共现约束。实测独占覆盖在**两个语料**上都以 2 最优
                #   （英文 2.2%→2.8%、中文 4.0%→6.0%；3 反而更差）。
                #   机制：这是 BM25 的词项求和**表达不出来的**结构信号。
                # `legacy=True`：不传查询、min_hits=1 = 修复前行为。
                ent_ids = ent_route.rank(
                    vec_ids[:SEED_FROM_VEC], top_n=ENT_N,
                    query_text=None if legacy else query_text,
                    min_hits=1 if legacy else _cfg_int('entity_min_hits', 2))
            if 'time' in want:
                # `legacy=True`：`anchor=''` = 明确弃权（修复前"没锚点就不解析"的行为）
                # ★ V1.3.4 步骤 2：`order_with` 把**窗口内的破平键**从 `memory_id`
                #   （代码自己都注明"没有信息量"）换成语义相关性 —— 时间路只**划范围**，
                #   范围内的顺序**继承**相关性。`time_order=False` 则退回旧行为（供 A/B）。
                _ord = None
                if time_order:
                    _ord = {it.get('memory_id'): i for i, it in enumerate(ranked)
                            if it.get('memory_id')}
                time_ids = time_route.rank(query_text, top_n=TIME_N,
                                           anchor='' if legacy else None,
                                           order_with=_ord)
        except Exception as error:             # noqa: BLE001 - 少一路不能拖垮检索
            if stats is not None:
                stats['routes_error'] = f'{type(error).__name__}: {error}'
    # 路4：词法。**按查询语言选表** —— 英文打原文索引、中文打摘要+实体索引
    # （见 `pick_lexical` 的说明：中文题上打原文索引实测命中 0/50）。
    # **不可用就整路跳过**（不报错）—— 老库没建表时行为与改动前一致。
    lex_tag = 'none'
    if 'lexical' in want:
        lex_fn, lex_tag = pick_lexical(query_text, legacy=legacy, table=lex_table)
        if lex_fn is not None:
            try:
                # ⚠️ 必须带上调用方的过滤条件（与 `phase1_filter` / `fts_search` 同契约），
                #    否则这一路会把调用方明确排除的记忆塞回候选里 —— 那是静默绕过过滤契约，
                #    还会让 `empty=True`（硬规则 2「筛完真没有就诚实说没有」）失效。
                lex_ids = lex_fn(query_text, k=LEX_N, **(filters or {}))
            except Exception as error:         # noqa: BLE001
                if stats is not None:
                    stats['routes_error'] = f'{type(error).__name__}: {error}'

    lists = [x for x in (vec_ids, ent_ids, time_ids, lex_ids) if x]
    if not lists:
        # 没有可融合的名次表 → 原样返回。但显式过滤仍是硬约束：`ranked` 必须落在允许集内
        # （正常情况它本来就来自已裁剪的候选池；这里只是不把"没名次表"当成放行理由）。
        if allowed_ids is not None:
            return [it for it in ranked if it.get('memory_id') in allowed_ids]
        return ranked
    fused = rrf_fuse(lists, k=RRF_K) if len(lists) > 1 else lists[0]

    # ★ 显式过滤硬约束（两段融合的第二段用）：**物化之前**把 RRF 名次裁到允许集内。
    #   为什么必须在物化之前：`get_by_ids()` 对集外 id 照样取回整行，一旦取回就再也
    #   区分不出"这条是过滤集外的"了（旧路径 `layer='cold'` 漏 2 条 warm 就是这么发生的）。
    dropped_by_allowed = 0
    if allowed_ids is not None:
        _before = len(fused)
        fused = [m for m in fused if m in allowed_ids]
        dropped_by_allowed = _before - len(fused)
        if not fused:
            # 允许集内一条都没有 → 不许退化成"不过滤"，原样把 ranked 裁一遍交出去
            if stats is not None:
                stats['routes'] = {'enabled': True, 'allowed': len(allowed_ids),
                                   'dropped_by_allowed': dropped_by_allowed,
                                   'fused': 0, 'brought_in': 0}
            return [it for it in ranked if it.get('memory_id') in allowed_ids]

    # ---- 物化：融合可能带进 Phase1 候选池**之外**的条目（路3/路4 尤其）
    by_id = {it.get('memory_id'): it for it in ranked}
    missing = [m for m in fused if m and m not in by_id]
    brought = 0
    dropped_by_filter = 0
    if missing:
        try:
            for row in (get_by_ids(missing) or []):
                d = dict(row)
                mid = d.get('memory_id')
                # ★ 2026-11-06 修 bug：融合带进来的条目**必须再过一遍显式过滤**。
                #   实体路/时间路不接 filters（见 `_row_passes_filters` 的说明），
                #   它们带进来的 id 可以落在过滤集之外；`get_by_ids` 不管这个，照样取回整行。
                #   实测：`task_types=['验证']+layer='hot'` 时旧路径混进 2 条集外条目。
                #   放在**加进 `by_id` 之前**裁：`out` 的列表推导只保留 `by_id` 里有的 key，
                #   所以这里 `continue` 掉的条目不会出现在交付里（顺序也不受影响）。
                if mid and not _row_passes_filters(d, filters):
                    dropped_by_filter += 1
                    continue
                if mid:
                    # 路2/3/4 独有的条目没有 Phase2 的语义分。给 `_score = 0`：
                    # 融合后**不按 `_score` 排序**（`top = ranked[:final_topk]` 是
                    # 保序截断），给 0 只是为了万一有人按它排也不会 KeyError。
                    d.setdefault('_score', 0.0)
                    by_id[mid] = d
                    brought += 1
        except Exception as error:             # noqa: BLE001
            if stats is not None:
                stats['routes_error'] = f'{type(error).__name__}: {error}'
            # 取不到就只保留已有的（宁可少给，也不要凭空造条目）
            fused = [m for m in fused if m in by_id]
    out = [by_id[m] for m in fused if m in by_id]
    if stats is not None:
        stats['routes'] = {
            'enabled': True, 'k': RRF_K, 'want': sorted(want),
            'q_lang': q_lang, 'lang_gate': bool(lang_gate),
            'dropped_by_lang': sorted(dropped),
            'time_order': bool(time_order),
            'lex_table': lex_tag,
            'n_vec': len(vec_ids), 'n_ent': len(ent_ids),
            'n_time': len(time_ids), 'n_lex': len(lex_ids),
            'fused': len(out), 'brought_in': brought,
            # ★ 2026-11-06：被显式过滤丢掉的"融合带进来的条目"条数。
            #   只在**真的丢了**时才加这个键：否则所有正常调用（无过滤）的
            #   `stats['routes']` 都会多出一个恒 0 的字段，破坏"旧路径 stats 逐字不变"
            #   的可核验性（T4 会逐题比 stats）。
            **({'dropped_by_filter': dropped_by_filter} if dropped_by_filter else {}),
        }
        # 只在调用方真的传了允许集时才加这两个键 —— 否则旧路径的 `stats['routes']`
        # 会多出字段，破坏"`routes_only=False` 逐字不变"（T4 会逐题比 stats）。
        if allowed_ids is not None:
            stats['routes']['allowed'] = len(allowed_ids)
            stats['routes']['dropped_by_allowed'] = dropped_by_allowed
    return out


# ---------- ★ 2026-11-05 阶段 2·T3：四路独立候选 → RRF 融合池 ----------
#
# 为什么要有这一块（一句话）：把「候选从哪来」从 `SELECT ... ORDER BY heat DESC LIMIT n`
# 换成「四个索引各出 top-k → RRF 融合」。这样候选量由**每路的 k** 决定，与库行数无关，
# 于是「1000 条上限」这个概念可以从检索路径里消失（设计文档 §二 三条铁律）。
#
# 位置在 Phase2 **之前**：旧架构里四路融合只发生在 Phase2 之后（`fuse_routes` 拿 Phase2
# 的 top5 当种子去"扩展"），它只能补救、不能决定候选 —— 本函数补的就是"决定候选"这一半。
#
# ★ 2026-11-05 改判：**两段融合**（各自职责不同，都要保留）
#   · 第一段（本函数）：决定「谁进候选池」—— 治"按热度截断 1000 条"那个病；
#   · 第二段（`retrieve` 里 phase2 之后那次 `fuse_routes`）：决定「交付顺序」——
#     让结构路（实体/时间/词法）真的发声，因为 RRF 只看名次、免疫分数尺度不同。
#   最初按契约 §3.2 只做第一段，同进程三臂实测 top-10 保留 76.7%；两段都做 93.3%
#   （"旧 vs 旧"噪声底 97.3%）。根因：只做第一段时，进池后的名次全由 Phase2 的余弦
#   决定、rerank 又只吃 Phase2 的 top-30，结构路带进来的条目永远排 30 名外（实测 0/30 题）。
#
# ⚠️ 这里只负责「产出一份候选池」，**不参与** heat / 阈值 / 排序 —— 那些仍是 Phase2 的事。
#    每路只查自己的索引，不读别的路的输出（铁律 1；唯一例外是时间路的**破平键**：
#    窗口内顺序继承语义相关性，那是"排序提示"而不是"候选来源"，见 `order_with`）。

# 显式过滤的五个维度（与 `B3.sqlite_store._filter_where` 同口径）。
# 只要任一非空，本函数就必须**先求出允许集再裁剪名次表** —— 否则四路会绕过
# `phase1_filter` 把调用方明确排除掉的记忆重新塞进候选池。这是本仓历史上
# 反复踩的「过滤被旁路」（契约 §3.5，T4 会专门打这个用例）。
_EXPLICIT_FILTER_KEYS = ('task_types', 'time_buckets', 'layer',
                         'core_entity_any', 'session_ids')


def _split_routes(want: set, q_lang: str, lang_gate: bool) -> tuple:
    """按 `ROUTE_LANG` 语言门控表摘掉该语言下不参与的路。返回 `(want, dropped, lex_table)`。

    抽出来是为了让 `fuse_routes`（旧路径）与 `build_candidates_from_routes`（新路径）
    **共用同一份门控语义** —— 门控值写在两处迟早不一致（V1.3.4 当初就是这么修的）。
    """
    want = set(want)
    dropped: list = []
    if lang_gate:
        for r in list(want):
            if r in ROUTE_LANG and ROUTE_LANG[r].get(q_lang) is False:
                want.discard(r)
                dropped.append(r)
    lex_table = None if lang_gate else 'raw'
    if lang_gate and 'lexical' in want:
        lex_table = ROUTE_LANG['lexical'][q_lang]
    return want, dropped, lex_table


def build_candidates_from_routes(
    query_text: str, *, filters: Optional[dict] = None,
    stats: Optional[dict] = None, q_lang: Optional[str] = None,
    routes: Optional[set] = None, legacy: bool = False,
    lang_gate: Optional[bool] = None, time_order: Optional[bool] = None,
    b2: bool = False, qr: bool = False,
    qr_signals: Optional[dict] = None,
    lex_union: bool = False,
    lex_info: bool = False,
) -> tuple[list[dict], dict]:
    """四路各出名次表 → 裁剪到显式过滤 → RRF 融合 → 物化成候选 dict 列表。

    契约 §3 的对外唯一入口。调用方（`retrieve`）拿到空列表时必须退回旧 Phase1。

    Args:
        query_text: 查询原文。
        filters: 调用方的显式过滤条件（键同 `phase1_filter`）。**只要任一非空**就
            先求允许集再按允许集保序裁剪四路名次表（硬约束）。
        stats: 诊断字典；非 None 时写入 `stats['phase1_routes']` 与
            `stats['semantic']` / `stats['fullvec']`（语义路的缓存/建矩阵读数）。
        q_lang: 查询语言；None = 自己判一次（**仅向后兼容**，正规路径由 `retrieve` 传入）。
        routes: 参与的路名集合；None = 听 config（`enabled_routes()`）。
        legacy: 还原 V1.3.4 修复前的各路行为（原文词法表 / 实体路不传查询 / 时间路锚点弃权），
            与 `fuse_routes` 的 `legacy` 同义，供同运行内配对。
        lang_gate: None = 听 config `retrieval.routes_lang_gate`。
        time_order: None = 听 config `retrieval.routes_time_order`。
        b2: **B2-1**（`features.retrieval_b2`，默认关）。True 时融合前把每路名次表
            截到 `_B2_ROUTE_QUOTA`=100 条 —— 治「语义路 200 条把词法/实体的名次稀释掉」。
            False（默认）= 原列表原样进 RRF，行为与改动前**逐字一致**。
        qr: **查询级路由**（`features.retrieval_query_routing`，默认关）。True 时按
            `analyze_query_signals()` 的结论**收窄**参与的路（见 `_qr_apply_activation`），
            并启用两处兜底（实体 0 命中 → 别名扩展词法；时间无窗口 → 交回 recency）
            与两处**只加不减**的查询扩展（对象字段词 / 子问题分句）。
            False（默认）= 本参数一行都不生效，行为与改动前**逐字一致**。
        qr_signals: 预先算好的信号（`analyze_query_signals()` 的结果）。`None` 且
            `qr=True` → 本函数自己算一次。由 `retrieve()` 传入的作用是：同一份信号
            在两段融合与 recency 兜底里**共用一份**，避免同一次检索判两次（判两次
            迟早不一致，这是本仓反复踩过的形态）。
        lex_union: **词法并集候选池**（`features.lexical_union` / `LIBMEM_LEX_UNION`，
            默认关）。True 时词法路不再走 `pick_lexical` 的单表选择，改由
            `lexical_union_ids()` 产出「S 摘要名次在前 ++ R 原文独有按原序追加」的
            **一条**名次表（去重保序）。False（默认）= 旧行为**逐字不变**，
            `info` 里也不会多 `lex_union` 字段。
        lex_info: 是否把**词法路命中 id 列表**写进 `info['_lex_ids']`（私有键）。
            默认 False = 不写（关掉版本链开关时 `phase1_routes` 逐字不变）；
            只有 `retrieve(version_chain=True)` 需要它当扩召回的触发闸门。

    Returns: `(candidates, info)`
        candidates: 与 `phase1_filter` 输出**同形**的行 dict（`core_entities` 已解析），
            顺序 = 融合名次（B2-2 的 `fuse_weight` 正是把这个顺序当"融合名次"用）。
            **空列表 = 四路全空**（或过滤裁剪后为空）→ 调用方退回旧路径。
        info: `sema/lex/ent/time`（各 n）、`fused`、`pool`、`allowed`、
            `route_skipped`、`fallback`、`ms`（另有 `k/pool_max/route_ms/only/...` 诊断；
            B2 打开时多一个 `b2_quota` 诊断块，关闭时**不增加任何字段**；
            查询级路由打开时多 `route_activation` / `route_unique` / `qr_fallback`
            三个块，关闭时**同样不增加任何字段**；
            词法并集打开时 `lex_table` 记为 `'summary+raw'` 并多一个 `lex_union`
            诊断块，关闭时**同样不增加任何字段**）。
    """
    t0 = time.time()
    k = cand_per_route()
    pool_max = cand_pool_max()
    filters = {key: (filters or {}).get(key) for key in _EXPLICIT_FILTER_KEYS
               if (filters or {}).get(key)}
    if q_lang is None:
        q_lang = query_lang(query_text)
    if lang_gate is None:
        lang_gate = _cfg_bool('routes_lang_gate', True)
    if time_order is None:
        time_order = _cfg_bool('routes_time_order', True)

    want, dropped, lex_table = _split_routes(
        enabled_routes() if routes is None else routes, q_lang, lang_gate)

    # ★★ 2026-12-08：查询级路由（默认关）—— 按信号**收窄**要跑的路。
    #   位置必须在 `_split_routes` **之后**：语言门控先摘掉该语言不参与的路，
    #   这里再按信号摘一次；两道都是"只收窄"，顺序不影响正确性，但门控在前更省。
    #   `qr=False` 时整段不执行，`want` 与旧行为逐字一致。
    _qr_signals = qr_signals
    if qr:
        if _qr_signals is None:
            _qr_signals = analyze_query_signals(query_text)
        want, _qr_act = _qr_apply_activation(want, _qr_signals)

    info: dict = {
        'k': int(k), 'pool_max': int(pool_max), 'q_lang': q_lang,
        'want': sorted(want), 'dropped_by_lang': sorted(dropped),
        'lang_gate': bool(lang_gate), 'time_order': bool(time_order),
        'legacy': bool(legacy), 'lex_table': None,
        'sema': 0, 'lex': 0, 'ent': 0, 'time': 0,
        'fused': 0, 'pool': 0, 'allowed': None, 'fallback': None,
        'route_skipped': [], 'route_ms': {}, 'only': {},
        'ms': 0.0,
    }
    if qr:
        info['route_activation'] = _qr_act

    def _note_error(name: str, error: Exception) -> None:
        info.setdefault('route_errors', {})[name] = f'{type(error).__name__}: {error}'

    sem_ids: list[str] = []
    lex_ids: list[str] = []
    ent_ids: list[str] = []
    time_ids: list[str] = []

    # ---- 路1 语义：全库矩阵 top-k ----
    # `None` 的语义是「这一路跳过」（numpy 缺失 / 库超大），**不是**「没有候选」——
    # 所以这里分开记 `route_skipped`，绝不当成空表去和别的路平均。
    if 'semantic' in want:
        t = time.time()
        try:
            got = semantic_rank_table(query_text, k=k, stats=stats)
        except Exception as error:                     # noqa: BLE001
            got = None
            _note_error('semantic', error)
        if got is None:
            info['route_skipped'].append('semantic')
        else:
            sem_ids = [m for m in got if m]
        info['route_ms']['sema'] = round((time.time() - t) * 1000, 1)

    # ---- 路2 实体 / 路4 时间：共用一个 `_route_objects()`（按 (行数,写纪元) 缓存）----
    if want & {'entity', 'time'}:
        ent_route = time_route = None
        try:
            ent_route, time_route = _route_objects()
        except Exception as error:                     # noqa: BLE001 - 少两路不能拖垮检索
            _note_error('route_objects', error)
        if 'entity' in want:
            t = time.time()
            if ent_route is None:
                info['route_skipped'].append('entity')
            else:
                try:
                    # 补充实体：由 retrieval 侧抽好传进去（T2 明确要求，避免 routes→retrieval
                    # 循环导入）。`min_hits=1`：查询侧实体通常只有 1~2 个，默认 2 会让
                    # 单实体查询**整路空**（T2 实测）。
                    extra = extract_query_entities(query_text) or None
                    ent_ids = ent_route.rank_query(query_text, top_n=k, min_hits=1,
                                                   extra_entities=extra)
                except Exception as error:             # noqa: BLE001
                    _note_error('entity', error)
            info['route_ms']['ent'] = round((time.time() - t) * 1000, 1)
        if 'time' in want:
            t = time.time()
            if time_route is None:
                info['route_skipped'].append('time')
            else:
                try:
                    # ★ 破平键：窗口内顺序**继承语义相关性**（契约 §3.6）。
                    #   时间路只负责"划定范围"，不自己发明顺序 —— 实测破平键
                    #   对召回 0 影响、F1 −0.030（V1.3.4 步骤 2 的结论）。
                    #   语义路被跳过时 `_ord` 为空 → 退回 memory_id 兜底（可复现）。
                    _ord = ({mid: i for i, mid in enumerate(sem_ids)}
                            if time_order else None)
                    # `legacy=True` → `anchor=''` = 明确弃权（修复前"没锚点就不解析"）
                    time_ids = time_route.rank(query_text, top_n=k,
                                               anchor='' if legacy else None,
                                               order_with=_ord)
                except Exception as error:             # noqa: BLE001
                    _note_error('time', error)
            info['route_ms']['time'] = round((time.time() - t) * 1000, 1)

    # ---- 路3 词法：FTS5 BM25 top-k（按查询语言选表，不可用就整路跳过）----
    if 'lexical' in want:
        t = time.time()
        if lex_union:
            # ★ 2026-12-08：词法并集（默认关）—— S 摘要名次在前、R 原文独有在后，
            #   合并成**一条**名次表。这里**不**调 `pick_lexical`：并集本身就是
            #   "两张表都取"，单函数接口表达不了；两路各自 fail-open（见该函数）。
            #   诊断：`lex_table` 标成 `summary+raw`，`lex_union` 记两路条数与 R 独有数
            #   （关闭时这两处都不出现，保证 `phase1_routes` 可逐字 diff）。
            lex_ids = lexical_union_ids(query_text, k=k, filters=filters, info=info)
            info['lex_table'] = 'summary+raw'
            if not lex_ids:
                info['route_skipped'].append('lexical')
        else:
            lex_fn, lex_tag = pick_lexical(query_text, legacy=legacy, table=lex_table)
            info['lex_table'] = lex_tag
            if lex_fn is None:
                info['route_skipped'].append('lexical')
            else:
                try:
                    # ⚠️ 过滤条件**原样传进去**：与 `phase1_filter`/`fts_search` 同一套契约。
                    #    下面还有一道"按允许集裁剪"，两道都留着 —— 第一道省查询，第二道
                    #    才是硬保证（过滤契约只有一处实现，不能指望每路都记得传）。
                    lex_ids = lex_fn(query_text, k=k, **filters)
                except Exception as error:             # noqa: BLE001
                    _note_error('lexical', error)
        info['route_ms']['lex'] = round((time.time() - t) * 1000, 1)

    # ★★ 2026-12-08：查询级路由的两处兜底 + 两处**只加不减**的查询扩展（默认关）★★
    #
    # 位置：**在显式过滤裁剪之前**。这样兜底/扩展补进来的 id 也会走同一道
    #       "按允许集保序裁剪"的硬约束 —— 兜底绝不能成为过滤被旁路的缺口
    #       （这正是 `fuse_routes` 那个 `allowed_ids` bug 的教训）。
    #
    # 四条纪律（每一条都对应一个具体的失效形态）：
    #   ① **只加不减**：一律 `lex_ids + 新增`，绝不删除/重排已有条目 ——
    #      兜底的价值是"多给"，一旦允许它"换掉"，就等于让一条弱信号去否决两路底座的结论。
    #   ② 只往**词法表尾部追加**：RRF 按名次投票，追加在尾部 = 投一票弱票，不会翻盘。
    #   ③ 条数**硬上限**（`_QR_*/K`）：扩展是拿检索预算买覆盖面，没有上限就是拿噪声换召回。
    #   ④ 任何异常 fail-open：兜底坏掉 = 等同没开，绝不拖垮检索。
    _qr_fb: dict = {}
    if qr:
        _qr_exp_added = 0
        _lex_have = set(lex_ids)

        def _qr_lex_extra(terms: list, cap_k: int, tag: str) -> int:
            """用一组词单独打一次词法，把**新**id 追加到 `lex_ids` 尾部。返回新增条数。"""
            nonlocal _qr_exp_added
            terms = [x for x in (terms or []) if isinstance(x, str) and x.strip()]
            if not terms or cap_k <= 0:
                return 0
            try:
                fn, _tag = pick_lexical(query_text, legacy=legacy, table=lex_table)
                if fn is None:
                    return 0
                got = fn(" ".join(terms[:12]), k=max(1, int(cap_k)), **filters) or []
            except Exception as error:                 # noqa: BLE001
                _note_error('qr_expand_%s' % tag, error)
                return 0
            added = 0
            for mid in got:
                if not mid or mid in _lex_have:
                    continue
                _lex_have.add(mid)
                lex_ids.append(mid)
                added += 1
            _qr_exp_added += added
            return added

        # ① 实体路：有信号且被激活，但**0 命中** → 别名扩展词法兜底。
        #    为什么需要它：实体路的种子来自库里的 `core_entities` 倒排；
        #    写入侧没抽出实体时（沙箱 28 条里 26 条为空）这一路**结构上**交不出候选。
        #    此时不该整路作废 —— 用"同一批实体词（含款目表别名）"打一次词法，
        #    等价于"按实体名的字面去找"，这是实体路在倒排残缺时的合理退化。
        if 'entity' in want and not ent_ids:
            ent_sig = (_qr_signals or {}).get('entity') or {}
            forms = list(ent_sig.get('expansion') or ent_sig.get('terms') or [])
            if not forms:
                _qr_fb['entity'] = {'reason': 'no_entity_form', 'added': 0}
            else:
                added = _qr_lex_extra(forms, _QR_ALIAS_LEX_K, 'entity_alias')
                _qr_fb['entity'] = {'reason': 'entity_route_zero_hit',
                                    'terms': forms[:8], 'added': added}

        # ② 时间路：有信号且被激活，但**没有窗口**（`上次/那回/当初/之前` 这类回溯语气）
        #    → 这里交空，由 `retrieve()` 改用 recency 加成（不硬编窗口：那是替用户发明精度）。
        #    这里只负责把"为什么空"写清楚，免得事后把"没候选"误读成"这一路坏了"。
        if 'time' in want and not time_ids:
            t_sig = (_qr_signals or {}).get('time') or {}
            _parsed = t_sig.get('parsed') or {}
            _qr_fb['time'] = {'reason': ('window_unresolved' if not _parsed.get('resolved')
                                         else 'window_no_candidate'),
                              'signal': list(t_sig.get('why') or [])[:4],
                              'use': 'recency_bonus'}

        # ③ 对象/编目字段词：**不单独投票**，只作为查询扩展并入词法（同对象历史候选）。
        #    为什么不进 RRF 当第五路：实测第五路会稀释四路（`catalog_search` 注释 −2.6 点）。
        obj_sig = (_qr_signals or {}).get('object') or {}
        if obj_sig.get('on'):
            added = _qr_lex_extra(obj_sig.get('terms') or [], _QR_OBJECT_EXPAND_K, 'object')
            _qr_fb['object'] = {'terms': (obj_sig.get('terms') or [])[:8], 'added': added}

        # ④ 子问题信号：问题一次问好几件事 → 拆成子查询各打一次词法再合并（只加不减）。
        #    ⚠️ 这不是"按子问题分配名额"（那是覆盖规则，未做）；只是让**每一件事**
        #    都单独获得一次词法机会，避免整句 BM25 被某一件事的词主导。
        subq_sig = (_qr_signals or {}).get('subq') or {}
        _clauses = list(subq_sig.get('clauses') or [])[:_QR_SUBQ_MAX_CLAUSES]
        if subq_sig.get('on') and _clauses:
            added = 0
            for clause in _clauses:
                added += _qr_lex_extra([clause], _QR_SUBQ_CLAUSE_K, 'subq')
            _qr_fb['subq'] = {'clauses': _clauses, 'added': added}

        info['qr_fallback'] = _qr_fb
        info['qr_expand_added'] = _qr_exp_added

    # ---- 显式过滤是**硬约束**：先求允许集，再把四路名次表按允许集保序裁剪 ----
    # 无显式过滤时**不做**这步（省一次全表查询，`count_total()+1` 只为不在上限处截断）。
    has_explicit = bool(filters)
    if has_explicit:
        try:
            from services.B3_header_engine import count_total
            allowed = {r.get('memory_id')
                       for r in phase1_filter(limit=int(count_total()) + 1, **filters)}
            allowed.discard(None)
            info['allowed'] = len(allowed)
            # ★ 私有键：供 `retrieve()` 在两段融合的**第二段**当硬约束传下去。
            #   用 list 不用 set：万一有人把 info 直接 json.dump（诊断/落盘），set 会炸；
            #   调用方读完就 pop 掉，所以它不会出现在 `rank_stats['phase1_routes']` 里。
            info['_allowed_ids'] = sorted(allowed)
            sem_ids = [m for m in sem_ids if m in allowed]
            lex_ids = [m for m in lex_ids if m in allowed]
            ent_ids = [m for m in ent_ids if m in allowed]
            time_ids = [m for m in time_ids if m in allowed]
        except Exception as error:                     # noqa: BLE001
            # 裁剪这一步失败 → **宁可整池作废**（返回空 → 调用方退回旧 Phase1，
            # 旧路径的过滤写在 SQL 里，一定生效）。绝不能"裁剪失败就放行"，
            # 那正是过滤被旁路的典型形态，而且不报错。
            _note_error('filter_clip', error)
            info['filter_clip_failed'] = True
            sem_ids, lex_ids, ent_ids, time_ids = [], [], [], []

    info.update(sema=len(sem_ids), lex=len(lex_ids),
                ent=len(ent_ids), time=len(time_ids))

    # 逐路的"独有贡献"：只被这一路带进来的 id 数（诊断用，阈值交互那件事要读它）
    sets = {'sema': set(sem_ids), 'lex': set(lex_ids),
            'ent': set(ent_ids), 'time': set(time_ids)}
    for name, ids in sets.items():
        others: set = set()
        for other, other_ids in sets.items():
            if other != name:
                others |= other_ids
        info['only'][name] = len(ids - others)
    info['unique_non_sema'] = len((sets['lex'] | sets['ent'] | sets['time'])
                                  - sets['sema'])
    # ★ 2026-12-08：查询级路由的「每路唯一贡献」（只在开关打开时出现）。
    #   与上面的 `only` 口径不同，别混：
    #     `only[x]`        = 只被 x 这一路带进来的（其它三路都没有）；
    #     `route_unique[x]` = x 带来的、**语义路没有**的 id 数（"新维度"的净贡献）。
    #   后者才是"这条路由有没有价值"该看的数：语义路是底座，被它覆盖住的不算新信息。
    if qr:
        info['route_unique'] = {
            'entity': len(sets['ent'] - sets['sema'] - sets['lex'] - sets['time']),
            'time': len(sets['time'] - sets['sema'] - sets['lex'] - sets['ent']),
            'entity_or_time': len((sets['ent'] | sets['time']) - sets['sema']),
            'expand_lex': len(sets['lex'] - sets['sema']),
            'expand_added': int(info.get('qr_expand_added') or 0),
        }

    lists = [x for x in (sem_ids, lex_ids, ent_ids, time_ids) if x]
    if not lists:
        # 四路全空（或全被显式过滤裁空）→ 调用方负责退回旧 Phase1 + 告警。
        # **不许**在这里返回全表兜底：那样过滤就可能被旁路。
        info['fallback'] = 'routes_empty'
        info['ms'] = round((time.time() - t0) * 1000, 1)
        if stats is not None:
            stats['phase1_routes'] = info
        return [], info

    # ★ B2-1（默认关）：融合前把每路名次表截到配额。
    #   位置在 `only` 诊断之后 —— 诊断仍报"各路真实产出多少条"，
    #   被截掉多少单独记在 `b2_quota` 里，两者不混。
    if b2:
        before_n = [len(x) for x in lists]
        lists = _b2_quota_lists(lists)
        if not lists:
            # 理论上不可能（配额 >= 1 且 lists 非空），但绝不返回空池。
            info['b2_quota'] = {'quota': _B2_ROUTE_QUOTA, 'before': before_n, 'after': []}
        else:
            info['b2_quota'] = {'quota': _B2_ROUTE_QUOTA, 'before': before_n,
                                'after': [len(x) for x in lists]}

    from services.B4_dual_gate_retrieval.routes import rrf_fuse, RRF_K
    # 只有一路有候选时不必过 RRF（单列表的 RRF 名次与输入逐位相同，见 `rrf_fuse`）
    fused = rrf_fuse(lists, k=RRF_K) if len(lists) > 1 else list(lists[0])
    info['fused'] = len(fused)
    pool = fused[:max(1, int(pool_max))]

    # ---- 物化：融合名次 → 整行 dict（顺序**必须**保持融合名次）----
    candidates: list[dict] = []
    try:
        from services.B3_header_engine import get_by_ids
        by_id = {}
        for row in (get_by_ids(pool) or []):
            d = dict(row)
            mid = d.get('memory_id')
            if mid:
                by_id[mid] = d
        candidates = [by_id[m] for m in pool if m in by_id]
        if len(candidates) != len(pool):
            info['materialize_missing'] = len(pool) - len(candidates)
    except Exception as error:                         # noqa: BLE001
        _note_error('materialize', error)

    info['pool'] = len(candidates)
    info['ms'] = round((time.time() - t0) * 1000, 1)
    # ★ 2026-12-10：把**词法路**命中的 id 交给下游（版本链扩召回的触发闸门）。
    #   私有键（下划线开头），`retrieve()` 读完就 pop —— 它不会出现在
    #   `rank_stats['phase1_routes']` 里。**只有调用方点名要（`lex_info=True`）才加**：
    #   否则关掉链开关时诊断会多出一个字段，"关=逐字旧行为"的可核验性就没了。
    if lex_info:
        info['_lex_ids'] = list(lex_ids)
    if stats is not None:
        stats['phase1_routes'] = info
    return candidates, info


def _phase1_legacy_candidates(
    query_text: str, *, filters: Optional[dict] = None,
    phase1_limit: int = 1000, fts_prefilter: bool = True, fts_k: int = 2000,
) -> tuple[list[dict], dict]:
    """**改动前**的 Phase1 候选生成：SQL 过滤 ∪ FTS5 相关性预筛。

    抽成函数是为了让 `routes_only=False`（一键回旧行为）和
    「四路全空 → 退回旧路径」**走同一段代码** —— 复制一份迟早两边行为分叉。
    代码体与原 `retrieve()` 里的 Phase1 逐行一致，只把 `t_p1/ms` 交给调用方计。
    """
    filters = filters or {}
    candidates = phase1_filter(
        task_types=filters.get('task_types'),
        time_buckets=filters.get('time_buckets'),
        layer=filters.get('layer'),
        core_entity_any=filters.get('core_entity_any'),
        limit=phase1_limit,
        session_ids=filters.get('session_ids'),
    )
    phase1_stats = {"sql": len(candidates),
                    "phase1_limit": phase1_limit,
                    # 护栏：SQL 候选**正好等于上限**说明截断发生了。
                    # 这不是错，但必须可见 —— 2026-09-26 的教训就是这个截断
                    # 一声不吭地把 83% 的记忆排除掉了（recall 55% → 9.2%）。
                    "cap_bound": len(candidates) >= phase1_limit,
                    "fts": 0, "fts_added": 0,
                    "merged": len(candidates), "fts_on": bool(fts_prefilter),
                    "fts_k": fts_k}
    # 最危险的组合：上限被顶满 **且** FTS 关着 → 候选完全由热度截断决定。
    if phase1_stats["cap_bound"] and not fts_prefilter:
        print(f"[B4] ⚠️ Phase1 候选被上限顶满（{phase1_limit}）且 FTS 预筛关闭 —— "
              f"召回正在被截断决定，建议开 `retrieval.fts_prefilter`",
              file=sys.stderr)
    if fts_prefilter:
        try:
            from services.B3_header_engine import fts_search, get_by_ids
            # ⚠️ 必须把**同一套过滤条件**传进去：否则 FTS 会把调用方明确排除掉的记忆
            # 塞回候选（2026-09-26 被 verify-b6 的「空结果」用例抓到）。
            fts_ids = fts_search(query_text, k=fts_k,
                                 task_types=filters.get('task_types'),
                                 time_buckets=filters.get('time_buckets'),
                                 layer=filters.get('layer'),
                                 core_entity_any=filters.get('core_entity_any'),
                                 # ★ 2026-10-01：`session_ids` **必须一起传** ——
                                 #   漏了它，FTS 就把**别题的会话**塞回候选。
                                 session_ids=filters.get('session_ids'))
            phase1_stats["fts"] = len(fts_ids)
            if fts_ids:
                have = {c.get("memory_id") for c in candidates}
                extra_ids = [i for i in fts_ids if i not in have]
                if extra_ids:
                    candidates = candidates + get_by_ids(extra_ids)
                    phase1_stats["fts_added"] = len(extra_ids)
            phase1_stats["merged"] = len(candidates)
        except Exception as error:  # noqa: BLE001 - 预筛坏掉绝不能拖垮检索
            phase1_stats["fts_error"] = f"{type(error).__name__}: {error}"
    return candidates, phase1_stats


# ---------- 端到端主流程 ----------

def expand_hits(items: list, window: int = 2, budget_chars: int = 24000) -> dict:
    r"""**命中即扩窗**：把每条命中换成"它 + 同一会话里前后各 window 条"。

    ## 这是什么（E 形态的插件实现）

    2026-10-02 LongMemEval 实测：**轮级排序比会话排序召回到 +8.2pp**
    （Recall@5 89.4% → 97.0%，`single-session-user` 65.7% → 100%），
    但**只交那一轮**会掉分（对照组 −4pp，机制：跨会话计数少算、时间线方向反）。
    两件事合起来的正解是：

        **按轮排序（精度）→ 按会话补全（完整度）→ 交付**

    这就本函数。它与 `routes`/`rerank` **无关**：那些决定"谁排前面"，
    本函数只决定"排前面的那条，交付时带多少邻居"。

    ## 三条不许违反的规矩

    1. **不参与排序**：只追加、不改顺序、不改 `_rerank_score`/`_final_score`。
       命中的第一条永远是第一条（调用方按顺序读上下文，顺序变了等于换了交付物）。
    2. **邻居不吃热度**：调用点必须在 `_apply_retrieval_heat()` **之前**扩窗、
       并把邻居标 `_expanded=True`，升温只对真命中做 —— 否则"挨着热门条目"
       就会自己变热，B5 的热度闭环被静默污染。
    3. **预算硬约束**：`budget_chars` 是**追加部分**的上限，超了就停止追加
       （宁可少给邻居，也不许把上下文撑爆；本仓在 64K 上下文上已经踩过超限）。

    Returns:
        `{"items": [...], "added": n, "chars": n, "skipped": 原因}` —— 
        `items` 是**新的列表**（不原地改 `items`），前 `len(items)` 条仍依次是原命中。
    """
    if not items or window <= 0:
        return {"items": list(items or []), "added": 0, "chars": 0,
                "skipped": "window<=0（关闭）"}
    try:
        from services.B3_header_engine import neighbours_of
    except Exception as error:                              # noqa: BLE001
        return {"items": list(items), "added": 0, "chars": 0,
                "skipped": f"neighbours_of 不可用：{type(error).__name__}"}
    hit_ids = [it.get("memory_id") for it in items if it.get("memory_id")]
    have = set(hit_ids)
    try:
        nb = neighbours_of(hit_ids, window=window)
    except Exception as error:                              # noqa: BLE001
        return {"items": list(items), "added": 0, "chars": 0,
                "skipped": f"扩窗失败（fail-open）：{type(error).__name__}"}

    added, chars = [], 0
    for row in nb:
        mid = row.get("memory_id")
        if not mid or mid in have:
            continue
        text = str(row.get("summary") or "")
        if budget_chars and chars + len(text) > budget_chars:
            break
        have.add(mid)
        chars += len(text)
        added.append({**row, "_expanded": True, "summary": text,
                      # 邻居**没有**参与排序，所以不许假装有精排分
                      "_rerank_score": None, "_final_score": None})
    return {"items": list(items) + added, "added": len(added), "chars": chars,
            "skipped": ""}


def recent_retrieve(days: int = 7, limit: int = 20, max_tokens: int = 5000,
                    max_items: Optional[int] = None,
                    layer: Optional[str] = None,
                    task_types: Optional[list] = None,
                    apply_heat: bool = False,
                    trace_id: Optional[str] = None,
                    today: Optional[str] = None) -> dict:
    """★ 2026-10-12：**按时间列清单**的专用入口（"这几天我干了什么"）。

    ## 为什么必须有它（而不是靠 `retrieve` 调权重）
    用户问的是"最近这几天的工作做了什么" —— 这是一个**枚举/清单**型问题：
    他要的是"这段时间里发生过的事"，而不是"最像这句话的那一条"。
    相关性排序对这类问题**结构上就是错的**：库里几个月前有大量"做了什么"的记录，
    它们和这句话的相似度不低，所以无论怎么加新近度权重，只要还在"按相似度排"，
    清单里就会混进老条目 —— 而清单只要混进几条老条目，用户就会觉得"完全不能用"。
    ⇒ 所以给一个**完全不看相关性**的入口：窗口内 + 按时间倒序 + 尽量列全。

    与 `retrieve()` 的关系：共用 Phase1（`phase1_filter`）与预算裁剪
    (`budget_clip`)，但**跳过** Phase2 语义打分 / 四路融合 / cross-encoder。
    代价是多一份"按日期取行"的小实现；收益是这条路的行为**可以用一句话解释**
    （"窗口内按时间倒序"），出问题时一眼能看出哪里不对。

    Args:
        days: 取最近多少天内（按 `source_date`，0/负数 = 不限）。
        limit: 候选条数上限（之后还要过 `max_tokens` 预算）。
        apply_heat: 默认 **False** —— 列清单不该改变热度（那不是"检索命中"）。
            默认 True 会让"每次问最近做了什么"都把那几天的记忆刷热，
            把 B5 热度闭环污染成"被问过的更热"，而不是"被用过的更热"。
        today: 锚点日期（测试用；None = 真今天）。

    Returns:
        `{items, total_filtered, total_ranked, truncated, tokens_used, elapsed_ms,
          window, pipeline}` —— 字段名与 `retrieve()` 对齐，B6 协议层可直接吃。
    """
    import datetime as _dt
    t0 = time.time()
    try:
        window_days = int(days)
    except (TypeError, ValueError):
        window_days = 7
    anchor = today or _dt.date.today().isoformat()
    try:
        cutoff = (_dt.date.fromisoformat(anchor) - _dt.timedelta(days=window_days)).isoformat()
    except ValueError:
        cutoff = ''

    rows = phase1_filter(layer=layer, task_types=task_types,
                         limit=max(1000, int(limit) * 20)) or []

    def date_of(r):
        return str(r.get('source_date') or '')[:10]

    # ① 窗口过滤：没有日期的**不许**进（拿不到日期不能冒充"最近"）
    kept = [r for r in rows if date_of(r) and (not cutoff or date_of(r) > cutoff)]
    # ② 纯时间倒序（同一天用 created_at 兜底，保证结果稳定可复现）
    kept.sort(key=lambda r: (date_of(r), str(r.get('created_at') or '')), reverse=True)
    picked = kept[:max(1, int(limit))]

    items = []
    for r in picked:
        row = dict(r)
        row.setdefault('_score', 0.0)
        row['_recency_mode'] = 'timeline'      # 交付方据此知道"这是按时间来的，不是相关性"
        row['_recency'] = 1.0
        items.append(row)

    budgeted = budget_clip(items, max_tokens=max_tokens,
                           max_items=max_items or max(1, int(limit)))
    heat_stats = _apply_retrieval_heat(budgeted['items']) if apply_heat else {'skipped': True,
                                                                             'reason': 'timeline（列清单不升温）'}
    result = {
        'items': budgeted['items'],
        'total_filtered': len(rows),
        'total_ranked': len(kept),
        'truncated': budgeted.get('truncated', False),
        'tokens_used': budgeted.get('tokens_used', 0),
        'elapsed_ms': round((time.time() - t0) * 1000, 1),
        'window': {'days': window_days, 'cutoff': cutoff, 'anchor': anchor,
                   'mode': 'timeline'},
        'heat_stats': heat_stats,
        'trace_id': trace_id or str(uuid.uuid4()),
        'pipeline': ['phase1', 'time_sort', 'budget'],
    }
    if apply_heat:
        _audit_heat(budgeted['items'], heat_stats, result['trace_id'])
    return result


def retrieve(
    query_text: str,
    task_types: Optional[list] = None,
    time_buckets: Optional[list] = None,
    layer: Optional[str] = None,
    core_entity_any: Optional[list] = None,
    core_entity_all: Optional[list] = None,
    # ★ 2026-10-01：按 `session_id` 限定候选。LongMemEval 每道题有**自己的** haystack，
    #   一个库里躺着 500 题共约 24,000 个会话，必须把候选限定在本题那 ~48 个会话内，
    #   否则召回口径与论文**完全不可比**（还白烧算力）。
    session_ids: Optional[list] = None,
    max_tokens: int = 5000,
    max_items: int = 10,
    phase1_limit: Optional[int] = None,
    fts_prefilter: Optional[bool] = None,
    fts_k: Optional[int] = None,
    mmr_lambda: Optional[float] = None,
    mmr_pool: Optional[int] = None,
    prf_enabled: Optional[bool] = None,
    prf_k: Optional[int] = None,
    prf_seed: Optional[int] = None,
    final_topk: Optional[int] = None,
    phase2_topk: Optional[int] = None,
    rerank_enabled: Optional[bool] = None,
    rerank_pool: Optional[int] = None,
    route_fuse: Optional[bool] = None,
    rerank_doc: Optional[str] = None,
    routes: Optional[list] = None,
    routes_legacy: Optional[bool] = None,
    routes_lang_gate: Optional[bool] = None,
    routes_time_order: Optional[bool] = None,
    # ★ 2026-10-02（E 形态）：**命中即扩窗** —— 按轮排序、按会话补全。
    #   实测依据见 `expand_hits()` 的文档（轮级排序 +8.2pp 召回，
    #   但只交轮会掉分；"轮级找 + 会话交"两臂都不掉）。
    #   `0` = 关闭（默认，行为与改动前**逐字一致**）。
    expand_window: Optional[int] = None,
    expand_budget_chars: Optional[int] = None,
    # ★ 2026-10-12：时间窗口优先。`None` = 自动（查询里有"最近/这几天/N天"就启用）；
    #   `False` = 本次**强制关闭**（A/B 对照与"只要相关性"的调用方用）；
    #   `True` = 强制按"最近 `recency_days` 天"启用（调用方自己知道该按时间优先）。
    recency: Optional[bool] = None,
    recency_days: Optional[int] = None,
    apply_heat: bool = True,
    trace_id: Optional[str] = None,
    phase0_auto_extract: bool = False,
    # ★ 2026-11-05 阶段 2：候选生成是否走「四路独立名次表 → RRF 融合池」。
    #   `None` = 听 config `retrieval.routes_only`（**默认 True**，阶段 2 目标架构）。
    #   `True`  = **两段融合**：① 候选由四路 RRF 融合池决定（`build_candidates_from_routes`）
    #             ② Phase2 之后**再跑一次** `fuse_routes` 决定交付顺序（让结构路发声，
    #                同进程三臂实测 top-10 保留 76.7% → 93.3%）。
    #   `False` = **逐字回到改动前行为**（`phase1_filter` 全表截断 ∪ FTS 预筛，
    #             四路融合只在 Phase2 之后由 `fuse_routes` 跑一次）。这是阶段 2 唯一的总回退开关。
    routes_only: Optional[bool] = None,
    # ★ 2026-12-08：B2 融合修复（每路配额 + Phase2 保留融合名次）。
    #   `None` = 听 `features.retrieval_b2`（**默认 False** = 逐字回到 2026-12-07 生产行为）。
    #   `True/False` = 本次调用强制，供**同运行内配对** A/B（不用改配置、不用重启）。
    #   详见模块常量 `_B2_ROUTE_QUOTA` / `_B2_FUSE_WEIGHT` 上方的说明。
    retrieval_b2: Optional[bool] = None,
    # ★ 2026-12-08：查询级路由（`features.retrieval_query_routing`，**默认 False**）。
    #   `None` = 听配置；`True/False` = 本次调用强制（A/B 与测试用，不用改配置、不用重启）。
    #   打开后：语义/词法总开；实体/时间路按**查询信号**决定是否参与；
    #   实体 0 命中 → 别名扩展词法兜底；时间无窗口 → recency 加成；
    #   编目字段词/子问题分句 → 只加不减的词法扩展。
    #   详见模块内「查询级路由」那一块与 `analyze_query_signals()`。
    query_routing: Optional[bool] = None,
    # ★ 2026-12-08：词法并集候选池（`features.lexical_union` / env `LIBMEM_LEX_UNION`，**默认 False**）。
    #   `None` = 听环境变量/配置；`True/False` = 本次调用强制（A/B 与测试用，不用改配置）。
    #   打开后：词法路 = S（摘要 `fts_search`）名次在前 ++ R（原文 `raw_search`）独有按原序，
    #   合并成一条名次表进 RRF / Phase2 / 重排；关闭 = 逐字旧行为（只按语言选一张表）。
    #   详见模块常量 `_LEX_UNION_ENV` 上方的说明（含与 B2 叠加的实测坑）。
    lexical_union: Optional[bool] = None,
    # ★ 2026-12-10：检索侧主体过滤（`features.subject_gate` / env `LIBMEM_SUBJECT_GATE`，
    #   **默认 False**）。`None` = 听环境/配置；`True/False` = 本次调用强制（A/B 与测试用）。
    #   打开后：查询侧认出「问的是谁」，候选层（+ 交付层兜底）把明确属于别的主体的
    #   facts 条目去掉；无 facts 的条目、无主体信号的查询**一律不动**。
    #   详见模块内「检索侧主体过滤」那一块（规则、否定窗、误杀兜底都在那里）。
    subject_gate: Optional[bool] = None,
    # ★ 2026-12-10（方案 C）：facts 重排门控（`features.rerank_facts_gate` / env
    #   `LIBMEM_RERANK_FACTS_GATE`，**1.5 默认 True**）。`None` = 听环境/配置；
    #   `True/False` = 本次调用强制（同运行内配对 A/B 用，不读环境/配置）。
    #   打开后：**值类查询**的重排文本恢复 `summary + facts + entities`，其他查询
    #   仍是 `summary + entities`（= 方案 A 现状）。facts 始终留在 FTS 索引里。
    #   详见模块内「facts 重排门控」那一块的规则、指标与回滚说明。
    rerank_facts_gate: Optional[bool] = None,
    # ★ 2026-12-10：版本链相邻扩召回（`features.version_chain` / env `LIBMEM_VERSION_CHAIN`，
    #   **默认 False**）。`None` = 听环境/配置；`True/False` = 本次调用强制（A/B 与测试用）。
    #   打开后：交付顺序前 10 条里，凡属于某条版本链（`fact_status` 同 `(subject_key,
    #   attribute)` 且 ≥2 版）的条目，把它同链的其它版本按「新→旧」补到该链最佳名次之后。
    #   治的是「最新一版不再重复主题词」的跨版本指代洞（详见模块内那一块）。
    version_chain: Optional[bool] = None,
) -> dict:
    """端到端检索管道。

    验收：端到端 300ms 内（桥模型除外）

    Args:
        max_items: **本次调用希望交付的条数**（也是预算裁剪的条数上限）。
        phase1_limit: Phase1 最多把多少行喂给 Phase2。
            ⚠️ 2026-09-26 从 1000 改成 10000。原值在**万条级库上会静默吃掉召回**：
            LoCoMo 阶段二实测（10 段对话合并、5,871 行、heat 全为 0），
            `LIMIT 1000` 只让 17% 的行进入 Phase2，被截掉的是**日期靠后的整段**
            （B3 的排序是 `heat DESC`，heat 全 0 时退化成插入顺序 = 日期顺序），
            于是 recall@15 从 ~55% 塌到 10.8%，而且**不报任何错**。
            代价是 Phase2（纯 Python 余弦）变慢：5,871 候选实测端到端中位 ~350ms，
            已超「<300ms」的验收线。所以这个默认值不是"越大越好"，
            再往上（>1 万行）应当先上 ANN / FTS5 做相关性预筛，而不是继续调大它。
        fts_prefilter: **默认开启**。开启后 Phase1 的候选是**两条来源的并集**：
            ① 原有的 SQL WHERE 过滤（按 heat 排序、截到 `phase1_limit`）
            ② FTS5 BM25 相关性预筛（取 `fts_k` 条）
            取并集而非交集：FTS 只可能"多给候选"，不可能把向量通道已找到的结果挤掉；
            FTS 不可用或没命中时自动退化为 ①，行为与改动前**完全一致**。
            这是"扩展性"的正解：候选选择从「按热度截断」换成「按相关性补足」，
            于是 `phase1_limit` 可以调回小值换速度，而召回不再被它决定。
        fts_k: FTS5 这一路取多少条（默认 200）。只影响候选量，最终排序仍由 Phase2 决定。
        mmr_lambda: **MMR 多样性的权重，默认 1.0 = 关闭**（= 纯按相关性，旧行为）。
            第 3 项「cat3 开放域聚合」用它：开放域问题的答案散在多条记忆里，
            而纯按相关性排的 top-K 常被同一天/同一场会话的近似内容占满 ——
            交付 15 条其实只覆盖 2~3 件事，聚合无从谈起。λ<1 时按
            `λ·相关性 − (1−λ)·与已选条目的最大相似度` 逐条挑，把 top-K 摊开。
            ⚠️ 它可能帮 cat3 但伤 cat4（单跳只需要一条精确的），**必须实测再定默认值**。
        mmr_pool: MMR 的候选池大小（默认 60）。Phase2 的排序本来就对全部候选算完了，
            多返回只是少截一次、**不额外花钱**；池子太小 MMR 没空间。
        prf_enabled: **伪相关反馈，默认关**（第 3 项 cat3 开放域聚合）。
            开启后：取第一轮 top-`prf_seed` 条的 `core_entities`，用它们再查一次 FTS5，
            把新命中的记忆补进候选池重排。针对的是"证据不长得像问题"的开放域题 ——
            实测 cat3 里证据 ≥3 条的 22 题命中率只有 31.8%。
            只对**新增**候选打分，不重算已有候选，所以不会让 Phase2 跑两遍。
        prf_k: PRF 这一轮 FTS 取多少条（默认 200）。
        prf_seed: 用第一轮前几条的实体做种子（默认 8）。
        final_topk: 再单独指定「最终交付条数」。
            ⚠️ 2026-09-26 修：此前它的默认值是常量 `_TOPK_FINAL = 5`，
            于是「传 `max_items=15` 却只拿回 5 条」——`max_items` 只喂 `budget_clip`
            （只能再减、不能增），真正管交付条数的是这个参数，而它**没写进文档**。
            实测代价很大：LoCoMo conv-42 上 recall@5 = 34.6%、recall@15 = 48.1%
            （623 条候选），也就是**默认值把召回砍掉了 13.5 个点**。
            现在默认 `None` = **跟随 `max_items`**，即 `max_items` 说了算，符合调用方直觉；
            需要「想要 15 条上限、但只要 5 条」这种组合时才显式传它。
        apply_heat: 是否对本次最终入选的记忆施加「检索命中」升温
            （`heat+=1.0`，见 B5 `ACTIONS["retrieval_hit"]`）。
            这是「流通」闭环的最后一环：命中 → 升温 → 下次排序更靠前。
            ⚠️ 2026-09-25 起**它不再动 count** —— count 已改由 `adopted`
            （调用方显式上报「这条我真的用了」）产生，见 B5 模块开头的分工说明。
            默认开启；只想读不想改库（例如做评测、跑对照）时传 False。
        trace_id: 调用方自带链路 id（B6 MAP 的 `request_id`/`trace_id`）。
            传了就与调用方的 id 对齐，于是「MCP 返回的响应」和
            「audit_log 里的证据」可以按同一个 id 串起来；不传则自己生成。
        phase0_auto_extract: **默认 False**。设为 True 时，若调用方没传任何
            显式 filters，会自动用 jieba + 规则从 query 里抽 core_entities
            传给 Phase1。⚠️ 默认关闭是故意的：entity 过滤太激进，433 行库上
            实测 6 条 query 有 3 条被误杀——SQL 里存的 core_entities 是 B2 提炼
            的名词，跟 query 词不完全对得上。这个开关留给：
            ① 10 万行以上 + 有 FTS5 索引时 ② 调用方确信 query 实体与库匹配时。

    Returns: {
        "items": [...],                    # Final Top-N 记忆条目
        "total_filtered": int,             # Phase1 过滤后数量
        "total_ranked": int,               # Phase2 精排后数量
        "truncated": bool,                 # 预算裁剪触发
        "tokens_used": int,
        "elapsed_ms": float,
        "embed_stats": dict,               # 向量来源统计（缓存/批量/兜底）
        "rank_stats": dict,                # 精排统计（含降级条数与阈值）
        "heat_stats": dict,                # 升温统计（命中数/失败数）
        "phase0": dict,                    # Phase0 状态（实体/task_type 提取结果）
        "trace_id": str,                   # B7 审计链路 id（检索与升温共用）
        "pipeline": ["phase0", "phase1", "phase2", "budget", "heat"],
    }
    """
    t0 = time.time()
    # `final_topk=None` = 跟随 max_items（见 docstring 里 2026-09-26 的说明）。
    # 这一行就是「传 max_items=15 却只拿回 5 条」那个坑的修复点：
    # 在此之前的默认值是常量 `_TOPK_FINAL = 5`，而 `max_items` 只喂 budget_clip。
    if final_topk is None:
        final_topk = max_items
    # Phase2 返回条数上限。`None` = 听 config.yaml（`retrieval.phase2_topk`），默认 20。
    #
    # ⚠️ 2026-09-26 加这个参数，是因为发现 **`final_topk` 被静默钳到 20**：
    # 老代码这一行是硬编码常量 `_TOPK_PHASE2 = 20`，于是
    # `retrieve(max_items=60, final_topk=60)` 只会拿回 20 条，**不报错、不告警**。
    # 实测（locomo-full/stage2 样本，5,871 行）：
    #   final_topk=15 → 15 条；final_topk=30/60/200 → 全都是 20 条。
    # 危害不止"少给几条"：所有**依赖大池子**的机制会静默失效 ——
    #   * MMR 的 `mmr_pool=60`、cross-encoder 重排序要的都是百级池子；
    #   * 我一度按 `max_items=60` 去量"池子多大才够"，量出来的 oracle@60 与
    #     oracle@20 **完全相等**，差点得出"第一阶段没有余量"的错误结论 ——
    #     真因是池子根本没超过 20，这个读数**不构成任何证据**。
    # 排序本身对全部候选都算了分（见 `phase2_rank`），放大这个上限**不额外花钱**，
    # 只是少截一次。默认保持 20 以不动线上行为；要重排序/聚合必须先把它调大。
    if phase2_topk is None:
        phase2_topk = _cfg_int("phase2_topk", _TOPK_PHASE2)
    # cross-encoder 重排序：None = 听 config.yaml（`retrieval.rerank_enabled`），默认关。
    if rerank_enabled is None:
        rerank_enabled = _cfg_bool("rerank_enabled", False)
    # V1.3 增量 1：四路融合 + 重排读哪份文本。**默认关**（见模块内那一块的说明）。
    if route_fuse is None:
        route_fuse = _cfg_bool("routes_enabled", False)
    # ★ 2026-11-05 阶段 2：候选生成走不走四路融合池（默认开）。
    #   ⚠️ 与上面的 `route_fuse` 是**两件事**：`route_fuse` 管的是"Phase2 之后要不要
    #   再融合一次"（旧架构），`routes_only` 管的是"候选池由谁决定"。
    #   `routes_only=True` 时融合已经发生在候选生成之前，那一次**必须跳过**
    #   （同一信号投两票），见后面 `legacy_fuse_skipped`。
    if routes_only is None:
        routes_only = _cfg_bool("routes_only", True)
    # ★ 2026-12-08：B2 融合修复（默认关）。只解析一次，往下的两处（配额 / Phase2 名次）
    #   都用这一个值 —— 不允许"配额开了、名次没开"这种半生效状态（实验证明那没有收益，
    #   B1 单独做召回 0 变化）。
    _b2_on = b2_enabled(retrieval_b2)
    # ★ 2026-12-08：词法并集候选池（默认关）。同样只解析一次；只在候选层生效
    #   （`build_candidates_from_routes` 的词法路）。`routes_only=False` 时没有"词法路名次表"
    #   这个概念，开关**自然不生效**（旧路径的 FTS 预筛只打摘要表）—— 这是总回退路径。
    _lex_union_on = lex_union_enabled(lexical_union)
    # ★ 2026-12-10：主体过滤（1.5 默认开）。只解析一次；判定（query 侧）也只算一次，
    #   候选层与交付层共用同一份 —— 两处各判一次迟早不一致（本仓反复踩的形态）。
    #   关闭时 `_sg_plan` 恒 None，下面两处 `if` 都不进，行为与改动前逐字一致。
    _subject_gate_on = subject_gate_enabled(subject_gate)
    _sg_plan: Optional[dict] = None
    # ★ 2026-12-10：版本链扩召回（默认关）。只解析一次；关闭时 `retrieve()` 连
    #   `fact_status` 那一趟读都不发生（`apply_version_chain` 一次都不被调用）。
    _chain_on = version_chain_enabled(version_chain)
    if rerank_doc is None:
        rerank_doc = _cfg_str("rerank_doc", "auto")
    # 哪几路参与融合：`None` = 听 config（`retrieval.routes`）。
    # 显式传列表可覆盖 —— 测试端与生产端的"该开哪几路"结论不同（见 `enabled_routes`）。
    _want_routes = set(routes) if routes else enabled_routes()
    # ★ 2026-12-08：查询级路由（默认关）。**只在这里解析一次**，信号也只算一次。
    #
    #   作用范围（这条决定很重要，别想当然）：**只作用于候选层**（第一段融合，
    #   `build_candidates_from_routes`）。交付层那次 `fuse_routes` 仍用**原来的**路由集合，
    #   理由三条：
    #     ① 交付层的实体路是 **seed 型**（种子来自语义路 top-5 的 core_entities，
    #        见 `EntityRoute.rank`），它**不看查询实体** —— "这句话没有实体信号"
    #        并不等于"这一路没话可说"，拿查询信号去关它是**把判断用错地方**；
    #     ② 纪律「只加不减」：门控交付层实测会摘掉一条本来在供货的通道
    #        （小库 30 题里 LA-01 因此换了第 5 名；指标不变、但是"减"），没有证据支持减；
    #     ③ 省的不是它 —— 真正的开销在候选层（每路 k=200 的全表倒排/扫描）。
    #   想量"两段都门控"的代价时把 `_QR_GATE_DELIVERY_FUSION` 改 True（常量，不进配置）。
    _qr_on = qr_enabled(query_routing)
    _qr_signals = None
    _qr_act = None
    _want_routes_p1 = _want_routes
    if _qr_on:
        try:
            _qr_signals = analyze_query_signals(query_text)
            _want_routes_p1, _qr_act = _qr_apply_activation(_want_routes, _qr_signals)
            if _QR_GATE_DELIVERY_FUSION:
                _want_routes = _want_routes_p1
        except Exception as error:                 # noqa: BLE001 - 信号分析坏了 = 等同没开
            _qr_on = False
            _want_routes_p1 = _want_routes
            _qr_act = {'enabled': False,
                       'error': '%s: %s' % (type(error).__name__, error)}
    # ★ `routes_legacy`：还原**2026-10-01 修复前**的路由行为（三处一起还原）——
    #   `pick_lexical` 一律打原文表 · 路2 不看查询且 `min_hits=1` · 时间路锚点弃权。
    #   存在的理由：要回答"这次修复值多少分"，唯一干净的做法是**同一次运行内**
    #   把修复前后的两档并排跑（跨运行的差会被 `temperature 0.1` 的噪声淹掉）。
    if routes_legacy is None:
        routes_legacy = _cfg_bool('routes_legacy', False)
    # ★ V1.3.4 步骤 1：**查询语言在入口判一次**，作为标签往下传（各路不得再判）。
    #   `routes_lang_gate=False` = 绕过 `ROUTE_LANG` 策略表（供 A/B，不藏在代码里）。
    _q_lang = query_lang(query_text)
    if routes_lang_gate is None:
        routes_lang_gate = _cfg_bool('routes_lang_gate', True)
    # ★ V1.3.4 步骤 2：时间路的破平键 = 语义相关性（默认开）。
    #   `False` = 退回 `memory_id`（旧行为），供同运行内配对量"这一处值多少分"。
    if routes_time_order is None:
        routes_time_order = _cfg_bool('routes_time_order', True)
    if routes_legacy and route_fuse:
        # 只喊一次：这是**每次检索**都会走的路径，逐次打印会把日志淹掉
        global _LEGACY_WARNED
        if not _LEGACY_WARNED:
            _LEGACY_WARNED = True
            print('[B4] ⚠️ routes_legacy=True：本次走**修复前**行为'
                  '（原文词法表 / 路2 不看查询且 min_hits=1 / 时间路锚点弃权）',
                  file=sys.stderr)
    if rerank_pool is None:
        rerank_pool = _cfg_int("rerank_pool", 50)
    # FTS5 预筛开关：None = 听 config.yaml（`retrieval.fts_prefilter` / `retrieval.fts_k`）
    if fts_prefilter is None:
        fts_prefilter = _cfg_bool("fts_prefilter", True)
    if fts_k is None:
        fts_k = _cfg_int("fts_k", 2000)
    # ⚠️ phase1_limit 的默认值与 FTS 是否可用**绑定**，这是安全设计：
    #   * FTS 可用 → 1000（快，召回由 FTS 的相关性候选补足；实测反而比全量候选更高）
    #   * FTS 不可用 → 10000（退回大上限，靠"全都喂给 Phase2"保住召回）
    # 若不管这一条，在不支持 FTS5 的环境上会静默掉到 8.3% 召回 —— 那正是本模块
    # 一路在防的"静默失效"。想强制某个值就在 config 里写 `retrieval.phase1_limit`。
    if phase1_limit is None:
        # 先看 config 里有没有**显式**写 phase1_limit：写了就尊重用户，不做自适应。
        _explicit = False
        try:
            from services.shared.config.loader import get_config
            _explicit = ((get_config() or {}).get("retrieval", {}) or {}).get("phase1_limit") is not None
        except Exception:
            _explicit = False
        phase1_limit = _cfg_int("phase1_limit", 1000 if _fts_ready() else 10000)
        # ★ 2026-11-05：小库不截断。库 ≤ _NO_TRUNC_MAX 时把上限抬到全库条数，
        #   让「1000 条」这条线不再变成「记忆会不会丢」的分水岭。
        #   +1 是给 cap_bound 判定留余量（len(candidates) >= limit 才算顶满）。
        #   ★ 阶段 2：这条补丁**只属于旧路径**（`routes_only=False` 或四路全空退回时）。
        #     新架构的候选池由每路 k 决定，`phase1_limit` 根本不参与 —— 还去算它
        #     就是白扫一次全表（契约 §3.4）。
        if not _explicit and not routes_only:
            try:
                from services.B3_header_engine import count_total as _count_total
                _n = _count_total()
                if 0 < _n <= _NO_TRUNC_MAX and phase1_limit < _n:
                    phase1_limit = _n + 1
            except Exception:
                pass
    # MMR 多样性开关：默认 1.0 = 关闭（纯按相关性），需要开放域聚合时调小
    if mmr_lambda is None:
        mmr_lambda = _cfg_float("mmr_lambda", 1.0)
    if mmr_pool is None:
        mmr_pool = _cfg_int("mmr_pool", 60)
    # 伪相关反馈（PRF）：默认关，第 3 项测量后再定
    if prf_enabled is None:
        prf_enabled = _cfg_bool("prf_enabled", False)
    if prf_k is None:
        prf_k = _cfg_int("prf_k", 200)
    if prf_seed is None:
        prf_seed = _cfg_int("prf_seed", 8)
    # B7 审计链路 id：本次检索与随之发生的升温共用，便于把「谁被想起、被加了热」串成因果链。
    # 调用方（B6 MAP）自带 id 时沿用它 —— 否则 MCP 返回的 trace_id 与审计里的对不上，
    # 手里拿着响应却查不到证据链。
    trace_id = trace_id or uuid.uuid4().hex[:16]

    # Phase0: 自动抽 query 里的 entities（只在调用方没传显式 filters 时用）。
    # 原因：filters=None 时 Phase1 返回全库，Phase2 精排成本随库大小线性增长。
    # 这不是路径 B 的「小模型语义筛选」（那个被 A/B benchmark 否了），
    # 而是让 Python 层 entity 过滤先筛一层。确定性规则 + jieba，<5ms。
    #
    # ⚠️ 只抽 entities，不自动猜 task_type。task_type 猜错会让 SQL WHERE 全 miss
    # （实测 "记忆插件怎么做" 被猜成决策 → SQL IN ('决策') 只返回 18 行 → 全 miss）。
    # entity 过滤是 Python 层 OR（任何实体匹配就行），安全多了。
    auto_task_types = task_types
    auto_entity_any = core_entity_any
    auto_layer = layer
    auto_time_buckets = time_buckets
    phase0_stats: dict = {}
    # 关键：用 `is not None` 而不是 truthy check。
    # 空列表 [] 是 falsy，但调用方传 core_entity_any=[] 表示「显式不给 entity 过滤」，
    # 不能让 auto-extract 覆盖它。只有 caller 真的没传（None）才自动抽。
    has_explicit = any([
        task_types is not None,
        time_buckets is not None,
        layer is not None,
        core_entity_any is not None,
    ])
    if phase0_auto_extract and not has_explicit:
        # 调用方显式开启 Phase0 且没传任何过滤条件 → 自动抽 entities
        guessed_ents = extract_query_entities(query_text)
        auto_entity_any = guessed_ents if guessed_ents else None
        phase0_stats = {
            "entities_found": guessed_ents,
            "task_type_guessed": None,  # 故意不猜：猜错代价太大
            "mode": "auto",
        }
    elif has_explicit:
        phase0_stats = {"mode": "explicit"}
    else:
        phase0_stats = {"mode": "off"}

    # Phase1：候选从哪来 —— 阶段 2 起有两条路（`retrieval.routes_only`，默认 True）：
    #
    #   ① `routes_only=True`（新）：四路各出 top-k 名次表 → 显式过滤裁剪 → RRF 融合 → 候选池。
    #      候选量由**每路的 k**（`retrieval.cand_per_route`，默认 200）决定，与库行数无关，
    #      于是「1000 条上限」不再参与召回决定（设计文档 §二 铁律 3）。
    #      ⚠️ 四路全空时**必须退回旧路径**（②）并告警：绝不返回空结果 ——
    #         "检索没找到"与"候选生成坏了"在日志上长得一模一样，是本章最怕的故障形态。
    #   ② `routes_only=False`（旧，逐字保留）：SQL 过滤 ∪ FTS5 预筛，上限 `phase1_limit`。
    _filters = {'task_types': auto_task_types,
                'time_buckets': auto_time_buckets,
                'layer': auto_layer,
                'core_entity_any': auto_entity_any,
                'session_ids': session_ids}
    t_p1 = time.time()
    rank_stats: dict = {}
    # ★ B2-2 的前提：**候选顺序必须是第一段 RRF 融合名次**。
    #   只有 `routes_only=True` 且四路真的产出了候选时才成立；旧路径（SQL/FTS）
    #   与「四路全空退回」都**不是**融合顺序 —— 那时绝不能给融合名次加权
    #   （否则等于把"插入顺序"当名次，是假信号）。B2 打开时把这个事实如实记进诊断。
    _cand_is_fusion = False
    if routes_only:
        candidates, _routes_info = build_candidates_from_routes(
            query_text, filters=_filters, stats=rank_stats, q_lang=_q_lang,
            routes=_want_routes_p1, legacy=routes_legacy,
            lang_gate=routes_lang_gate, time_order=routes_time_order,
            b2=_b2_on, qr=_qr_on, qr_signals=_qr_signals,
            lex_union=_lex_union_on, lex_info=_chain_on)
        if candidates:
            _cand_is_fusion = True
            phase1_stats = {"sql": len(candidates),
                            "phase1_limit": None,
                            # 新路径没有"截断"概念：池子由 k 决定，`cap_bound` 恒 False。
                            # 但 pool 顶到安全阀（`cand_pool_max`）说明某路异常给了太多，
                            # 那种情况要可见 —— 见下面的 `pool_capped`。
                            "cap_bound": False,
                            "fts": _routes_info.get('lex', 0), "fts_added": 0,
                            "merged": len(candidates), "fts_on": bool(fts_prefilter),
                            "fts_k": fts_k,
                            "routes_only": True}
            if len(candidates) >= int(_routes_info.get('pool_max') or 0) > 0:
                phase1_stats['pool_capped'] = _routes_info.get('pool_max')
                print(f"[B4] ⚠️ 融合池顶到安全阀（{_routes_info.get('pool_max')}）—— "
                      f"某一路可能异常返回了过多候选，检查 rank_stats['phase1_routes']",
                      file=sys.stderr)
        else:
            # ---- 四路全空 → 退回旧 Phase1（契约 §3.2 硬约束 1）----
            # 只喊一次：这是每次检索都会走的路径，逐次打印会把日志淹掉
            global _ROUTES_EMPTY_WARNED
            if not _ROUTES_EMPTY_WARNED:
                _ROUTES_EMPTY_WARNED = True
                print('[B4] ⚠️ 四路候选全空（%s），已退回旧 Phase1 全表路径；'
                      '若持续出现请检查各索引（FTS/倒排/向量矩阵）是否可用'
                      % (_routes_info.get('route_skipped') or '过滤裁剪后为空'),
                      file=sys.stderr)
            _routes_info['fallback'] = 'routes_empty'
            candidates, phase1_stats = _phase1_legacy_candidates(
                query_text, filters=_filters, phase1_limit=phase1_limit,
                fts_prefilter=fts_prefilter, fts_k=fts_k)
            phase1_stats['routes_only'] = True
            phase1_stats['routes_fallback'] = 'routes_empty'
    else:
        candidates, phase1_stats = _phase1_legacy_candidates(
            query_text, filters=_filters, phase1_limit=phase1_limit,
            fts_prefilter=fts_prefilter, fts_k=fts_k)
        phase1_stats['routes_only'] = False
    phase1_stats["ms"] = round((time.time() - t_p1) * 1000, 1)
    total_filtered = len(candidates)

    # ★ v1.4.2（改动 C2）：编目软收窄 Phase1 候选池（**默认关**）。
    #   位置：Phase1 之后、补向量之前 —— 收窄后只给留下的条目算嵌入（顺带省一批）。
    #   `total_filtered` 保持"Phase1 原始过滤数"语义（诊断里 before/after 分开记）。
    if _cfg_bool('catalog_prefilter', _CATALOG_PREFILTER):
        candidates = apply_catalog_prefilter(query_text, candidates, rank_stats)

    # ★ 2026-12-10：主体过滤（默认关）—— **候选层**先删"明确属于他人主体"的 facts 条目。
    #   位置：编目收窄之后、补向量之前 —— 被删的行不用再算一次嵌入（顺带省一批）。
    #   无 facts 的条目原样保留；查询认不出主体时本块自动不启用（见模块内那一块）。
    if _subject_gate_on:
        try:
            _sg_plan = subject_gate_plan(query_text)
            candidates, _sg_cand = apply_subject_gate_plan(_sg_plan, candidates,
                                                           stage="candidate")
        except Exception as error:              # noqa: BLE001 - 旁路增强坏掉不许拖垮检索
            _sg_plan = None
            rank_stats["subject_gate"] = {
                "enabled": True,
                "error": f"{type(error).__name__}: {error}",
            }
        else:
            rank_stats["subject_gate"] = {
                "enabled": True,
                "query": {k: _sg_plan.get(k) for k in
                          ("enabled", "target", "why", "mentions", "excluded")},
                "candidate": _sg_cand,
            }

    # Phase1→Phase2 交接：补齐候选向量（落盘缓存 → Ollama 批量接口 → hash 兜底）
    embed_stats = _embed_candidates(candidates)

    # Phase2
    # （`rank_stats` 在 Phase1 之前就建好了：新路径要把 `phase1_routes` 逐路贡献写进去）
    # Phase2 池大小 = max(配置的池下限, 调用方要的条数, MMR 需要的池)。
    # 排序本来就对全部候选算完了，多返回只是少截一次，**不额外花钱**
    # （实测 5,871 行库上 ranked 1166 条仍只要 55ms）。
    #
    # ⚠️ 这里**必须带上 `final_topk`**。老代码是硬编码 `_TOPK_PHASE2 = 20`，于是
    # `retrieve(max_items=60, final_topk=60)` 静默只给 20 条：调用方拿到被截断的结果，
    # 不报错不告警。这个坑的代价很实在 —— 我按 `max_items=60` 去量"池子多大才够"，
    # 量出 oracle@60 与 oracle@20 **完全相等**，差点写下"第一阶段没有余量、重排序无用"
    # 的结论；真因只是池子从没超过 20，那个读数不构成任何证据。
    # 取 max 让"少给"在结构上不可能发生，而不是靠一句告警去提醒。
    _phase2_base = max(phase2_topk, final_topk, rerank_pool if rerank_enabled else 0)
    _phase2_topk = max(_phase2_base, mmr_pool) if mmr_lambda < 1.0 else _phase2_base
    # 天花板仍然要有：池子随候选数无界增长会在大库上放大内存。这个值远高于
    # 当前候选量（5,871 行库 ≈ 1.5k 候选），正常调用碰不到；碰到就喊一声。
    if _phase2_topk > _PHASE2_POOL_MAX:
        rank_stats["pool_capped"] = {"asked": _phase2_topk, "pool": _PHASE2_POOL_MAX}
        print(f"[B4] ⚠️ Phase2 池被压到上限 {_PHASE2_POOL_MAX}（请求 {_phase2_topk}）—— "
              f"候选集可能大于排序池，重排序/大交付会少拿", file=sys.stderr)
        _phase2_topk = _PHASE2_POOL_MAX
    rank_stats["phase2_topk"] = _phase2_topk

    # ★ 2026-10-12：时间窗口优先 —— 在 Phase2 **之前**把 `recency` 分数算好并传进去。
    #
    # 为什么放在这里而不是 phase2_rank 内部自己判：`retrieve()` 还有 PRF、融合、
    # 重排三处都会重排候选，它们**需要同一份分数**（尤其重排那一环要用它抵消
    # `α·heat` 的"老条目优势"）。在一处算、多处用，才不会出现"Phase2 按时间优先了、
    # 重排又给排回去"这种半生效状态。
    #
    # `recency is False` = 调用方明确要求只要相关性（对照臂 / 特定工具）→ 传 `{}`，
    # 而 `{}` 在 `phase2_rank` 里的语义正是"不启用且不重复检测"。
    _recency_cfg = _cfg_recency()
    _recency_window = None
    _recency_map: dict = {}
    # ★ v1.4.2（改动 C1）：意图闸门的诊断（`rank_stats['recency_intent_gate']`）。
    #   目标：事后能一眼看出「本轮 rec 有没有生效 / 为什么没生效 / 关掉了多少条本该吃加分的」。
    _recency_gate = {
        'enabled': bool(_recency_cfg.get('intent_gate')),
        'intent': None, 'why': None,
        'window_before': None, 'window_after': None,
        'inside_window_before': None, 'gated_off': False,
    }

    def _today_iso() -> str:
        import datetime as _dt
        return _dt.date.today().isoformat()

    # ★ 2026-12-08：查询级路由是否**真的**用 recency 兜了时间信号（诊断用）。
    _qr_time_fb = False

    if recency is not False and _recency_cfg.get('enabled', True):
        _recency_window = query_time_window(query_text, cfg=_recency_cfg)
        if _recency_window and recency_days:
            _recency_window = dict(_recency_window, days=max(1, int(recency_days)),
                                   reason=str(_recency_window.get('reason')) + '+days-override')
        if not _recency_window and recency is True:
            # 配置开着、但查询里没有时间词，而调用方**点名**要按时间优先（如工具显式传参）
            _recency_window = {
                'days': int(recency_days or _recency_cfg.get('default_days') or _RECENCY_DEFAULT_DAYS),
                'anchor': _today_iso(), 'reason': 'caller-forced',
            }
        # ★★ v1.4.2（改动 C1）：recency 意图闸门。
        #   "有时间词" ≠ "在问过去"：lab 实测「今天天气」会命中 `今天` 拿到 days=1 窗口，
        #   于是当日 8 条白拿 +0.55、把 sim 0.34~0.41 的真结果全压下去。
        #   闸门只在**自动检测出的窗口**上生效；`recency=True` 是调用方点名强制，不闸。
        if _recency_window and _recency_gate['enabled'] and recency is not True:
            _recency_gate['window_before'] = _recency_window.get('reason')
            _intent, _intent_why = query_recall_intent(query_text)
            _recency_gate['intent'] = _intent
            _recency_gate['why'] = _intent_why
            if _intent:
                _recency_gate['window_after'] = _recency_window.get('reason')
            else:
                # 记下"本来会有多少条吃加分"（纯日期算术，不算向量，成本可忽略）——
                # 不然"闸掉了什么"在诊断里完全看不见。
                try:
                    _would = recency_scores(candidates, _recency_window, cfg=_recency_cfg)
                    _recency_gate['inside_window_before'] = sum(
                        1 for v in _would.values() if v > 0)
                except Exception:              # noqa: BLE001 - 诊断不许拖垮检索
                    _recency_gate['inside_window_before'] = None
                _recency_window = None
                _recency_gate['gated_off'] = True
        # ★★ 2026-12-08：查询级路由的时间兜底（默认关，只在 `query_routing=True` 时生效）。
        #   情形：查询里有**时间信号**（`上次/那回/当初/之前/这几天`），但
        #   `query_time_window` 解析不出窗口（`上次` 被它**故意排除**：那是回溯指代）。
        #   这一档以前的结果是"时间路交空表 + recency 也不加"，等于信号被整个丢掉。
        #   现在改成 **recency 加成**：不硬编一个"最近 N 天"的窗口（那是替用户发明精度），
        #   只把"新近的东西更可能是答案"这个弱先验轻量地加回去（权重见 `recency.*`）。
        #   ⚠️ 位置必须在这里（闸门之后、`recency_scores` 之前），并且**必须尊重闸门**：
        #   闸门已经明确判过"有时间词但不是在问过去 → 不加 recency"的题，本兜底不得
        #   把它翻回来（那正是这批代码反复踩的"上面闸了、下面又漏回去"）。
        #   所以条件是"窗口为空**且**闸门没有闸过东西"。
        if (_qr_on and not _recency_window and not _recency_gate['gated_off']
                and recency is not False
                and bool(((_qr_signals or {}).get('time') or {}).get('on'))):
            try:
                _days = int(_recency_cfg.get('default_days') or _RECENCY_DEFAULT_DAYS)
            except Exception:                  # noqa: BLE001
                _days = _RECENCY_DEFAULT_DAYS
            _recency_window = {'days': max(1, _days), 'anchor': _today_iso(),
                               'reason': 'qr-time-signal'}
            _qr_time_fb = True
        if _recency_window:
            _recency_map = recency_scores(candidates, _recency_window, cfg=_recency_cfg)
    elif recency is True:
        # 配置里关了 recency、但调用方点名要按时间优先：照办
        # （调用方比全局配置更清楚"这一次"要什么）
        _recency_window = {
            'days': int(recency_days or _recency_cfg.get('default_days') or _RECENCY_DEFAULT_DAYS),
            'anchor': _today_iso(), 'reason': 'caller-forced',
        }
        _recency_map = recency_scores(candidates, _recency_window, cfg=_recency_cfg)

    # 开关打开时才写这块诊断（关掉 = 不多一个字段，保持旧响应形状）。
    if _recency_gate['enabled']:
        rank_stats['recency_intent_gate'] = _recency_gate
    # ★ 2026-12-08：查询级路由的总诊断（只在开关打开时出现 —— 关掉时 rank_stats
    #   逐字不变，这样"关掉=旧行为"是可以逐字 diff 出来的，而不是靠信任）。
    if _qr_on:
        rank_stats['qr'] = {
            'enabled': True,
            'signals': list((_qr_signals or {}).get('signals') or []),
            'routes_phase1': list((_qr_act or {}).get('want_after') or []),
            'routes_delivery': sorted(_want_routes),
            'gate_delivery_fusion': bool(_QR_GATE_DELIVERY_FUSION),
            'routes_off_by_signal': list((_qr_act or {}).get('off_by_signal') or []),
            'time_signal_recency_fallback': bool(_qr_time_fb),
            'time_window_reason': (_recency_window or {}).get('reason'),
        }
    # ★ 2026-12-08：词法并集的总诊断（只在开关打开时出现 —— 关掉时 rank_stats
    #   逐字不变，可与旧结果直接 diff）。逐路条数在 `phase1_routes['lex_union']` 里。
    if _lex_union_on:
        rank_stats['lexical_union'] = {
            'enabled': True,
            'source': ('explicit' if lexical_union is not None else
                       ('env' if (os.environ.get(_LEX_UNION_ENV) or '').strip() else 'config')),
            'routes_only': bool(routes_only),
            'lex_table': 'summary+raw',
            # B2-1 的配额会在融合前截名次表；这里提前把"会不会截掉 R 独有段"这件事
            # 摆出来，免得事后把"并集没效果"误读成"并集没用"。
            'b2_quota': (int(_B2_ROUTE_QUOTA) if _b2_on else None),
        }

    # ★ P0'（2026-10-24）：标目加分表 —— 只抬命中「专指标目词」的条目，不改变融合结构。
    #   ⚠️ 默认关闭（`retrieval.catalog_bonus: 0`）：两套基准实测无收益（见 B8 注释）；
    #   这条通路保留待用，别以为它在生效。
    _catalog_bonus_map = {}
    _bonus_cfg = _cfg_float('catalog_bonus', 0.0)
    if _bonus_cfg > 0:
        try:
            from services.B8_catalog import query_bonus_map
            _catalog_bonus_map = query_bonus_map(query_text, bonus=_bonus_cfg)
        except Exception:  # noqa: BLE001 - 旁路增强，坏了不影响检索
            _catalog_bonus_map = {}
    rank_stats['catalog_bonus'] = {'enabled': _bonus_cfg > 0,
                                   'items': len(_catalog_bonus_map),
                                   'value': _bonus_cfg}

    # ★ v1.4.2（改动 C1）：闸掉时**必须显式传 `{}`**。
    #   传 `None` 会让 `phase2_rank` 自己再检测一次时间窗口 —— 闸门就白做了
    #   （这是这条改动最容易踩的坑：上面闸了、下面又漏回去）。
    if _recency_gate['gated_off']:
        _recency_arg = {}
    elif _recency_map:
        _recency_arg = _recency_map
    elif recency is False:
        _recency_arg = {}
    else:
        _recency_arg = None      # 旧行为：交给 phase2_rank 自己检测
    # ★ B2-2：融合名次加分只在「候选顺序真的是融合名次」时给 —— 见上面
    #   `_cand_is_fusion` 的说明。关闭时传 `0.0`，phase2_rank 里连名次表都不建。
    _b2_fuse_w = _B2_FUSE_WEIGHT if (_b2_on and _cand_is_fusion) else 0.0
    if _b2_on:
        # 只在打开时多这个诊断块（关闭时 rank_stats 逐字不变，便于 diff 旧结果）。
        rank_stats['b2'] = {
            'enabled': True,
            'quota': _B2_ROUTE_QUOTA,
            'fuse_weight': _B2_FUSE_WEIGHT,
            'fusion_rank_applied': bool(_b2_fuse_w > 0.0),
            'fusion_rank_why': (None if _b2_fuse_w > 0.0 else
                                ('routes_only_off' if not routes_only
                                 else 'candidates_not_from_fusion')),
        }
    ranked = phase2_rank(query_text, candidates, top_k=_phase2_topk, stats=rank_stats,
                         recency=_recency_arg,
                         bonus_map=_catalog_bonus_map,
                         fuse_weight=_b2_fuse_w)
    total_ranked = len(ranked)
    # 诊断：把本轮的 top-5 id 记进闸门块 —— 开/关对照时可直接 diff 这几列。
    if _recency_gate['enabled']:
        _recency_gate['top5_ids'] = [it.get('memory_id') for it in ranked[:5]]
        _recency_gate['rec_applied'] = bool(_recency_map) and not _recency_gate['gated_off']

    # ---- 伪相关反馈（PRF）：用第一轮 top-N 的实体再扩一轮候选（第 3 项 cat3 用）----
    #
    # 为什么要这一刀：开放域问题（"他们俩有什么共同爱好？"）的证据**不长得像问题**，
    # 第一轮的向量/词法都捞不到它 —— 实测 cat3 里证据 ≥3 条的 22 题命中率只有 31.8%。
    # 但同一场对话里**已经被捞到**的记忆，其 `core_entities` 与那些没捞到的证据
    # 高度重合（同一个人、同一件事、同一个地点）。所以拿 top-N 的实体再查一次 FTS，
    # 等于"顺着已找到的线索再摸一圈"。
    #
    # 成本控制：**只对新增候选打分**，不重算已有候选（否则 Phase2 要跑两遍，
    # 101ms 直接变 200ms）。新增候选通常几十条，实测 +40ms 量级。
    # ★ 2026-10-01：PRF 与路2 是**同一个想法的两份实现**，不能同时开。
    #
    # 两者的机制都是「拿已命中的 top-N 的 `core_entities` 再检索一轮」：
    #   * PRF（下面这段）：把扩出来的 id 并进**候选池**，再由 Phase2 重排；
    #   * 路2（`EntityRoute`）：把扩出来的 id 做成**一张名次表**交给 RRF 融合。
    # 同时开 = 同一批候选被扩张两次，既多花一次全库 FTS，又让融合里出现
    # 两条高度相关的名次表（RRF 会把"同一信号"投两票）。
    #
    # 为什么是"开融合时跳过 PRF"而不是反过来：路2 在**融合框架内**（有 RRF 席位、
    # 有留一法可量），PRF 是融合之外的一条旁路增强；而且 PRF 默认是关的
    # （`_cfg_bool("prf_enabled", False)`，两个 config 都没有这个键）。
    # → 需要在融合里做实体扩张时，**用路2**；只在单路语义下才用 PRF。
    if prf_enabled and route_fuse:
        rank_stats["prf_skipped"] = "route_fuse_on：路2 与 PRF 同源，避免重复扩张"
    elif prf_enabled and ranked:
        try:
            from services.B3_header_engine import fts_search, get_by_ids
            seed_ents: list[str] = []
            for it in ranked[:prf_seed]:
                for e in (it.get("core_entities") or []):
                    if isinstance(e, str) and len(e) >= 2 and e not in seed_ents:
                        seed_ents.append(e)
            if seed_ents:
                have = {c.get("memory_id") for c in candidates}
                extra_ids = [i for i in
                             fts_search(" ".join(seed_ents), k=prf_k,
                                        task_types=auto_task_types,
                                        time_buckets=auto_time_buckets,
                                        layer=auto_layer,
                                        core_entity_any=auto_entity_any)
                             if i and i not in have]
                if extra_ids:
                    extra_rows = get_by_ids(extra_ids)
                    scored_extra = phase2_rank(query_text, extra_rows,
                                               top_k=len(extra_rows),
                                               bonus_map=_catalog_bonus_map) if extra_rows else []
                    already = {it.get("memory_id") for it in ranked}
                    added = [it for it in scored_extra
                             if it.get("memory_id") not in already]
                    if added:
                        ranked = sorted(ranked + added,
                                        key=lambda x: x["_score"], reverse=True)
                        total_ranked = len(ranked)
                    rank_stats["prf"] = {"seed_entities": len(seed_ents),
                                         "extra_ids": len(extra_ids),
                                         "added": len(added)}
                else:
                    rank_stats["prf"] = {"seed_entities": len(seed_ents),
                                         "extra_ids": 0, "added": 0}
        except Exception as error:  # noqa: BLE001 - 扩展失败绝不能拖垮检索
            rank_stats["prf_error"] = f"{type(error).__name__}: {error}"

    # ---- 四路融合（V1.3 增量 1）----
    # 插在 Phase2 之后、cross-encoder 之前：这样最后那一环重排看到的是**融合后的池**
    # （架构图写的正是"四路 → RRF → top-30 → cross-encoder → top-15"）。
    # ⚠️ 融合会带进 Phase1 候选池之外的条目，所以这里**必须把过滤条件原样传给路4**。
    #
    # ★★ 2026-11-05 改判（Lead 同进程三臂实测）：`routes_only=True` 时**要跑第二段**，
    #    即"候选层融合（`build_candidates_from_routes`）+ 交付层融合（这里）"**两段都保留**。
    #
    #    我最初的实现按契约 §3.2 把这一段跳过了（理由：同一信号投两票）。实测证明那是错的：
    #      A 旧路径 top-10 保留 参照 / B 只做候选层融合 76.7% / **C 两段都做 93.3%**，
    #      而"旧 vs 旧"的同进程噪声底是 97.3% ⇒ C 基本贴住天花板。
    #    根因（也是我自己先量出来的）：候选层融合只决定"谁进池"，进池后名次由 Phase2 的
    #      余弦决定、rerank 只吃 Phase2 的 top-30 —— 于是**结构路（实体/时间/词法）对交付顺序
    #      彻底不发声**（实测：融合独有条目 0/30 题进入 Phase2 top-30）。
    #      而 `routes.py` 模块头写明的设计意图正是"RRF 只看名次、免疫分数尺度不同"——
    #      结构路命中的文档余弦天然偏低，只有名次融合才能把它们抬上来。
    #    ⇒ 两段各司其职：**第一段定候选（治"1000 条上限"），第二段定交付顺序（让结构路发声）**。
    #
    # ⚠️ 必须同时下传 `allowed_ids`：实体路/时间路不接 `filters`，第二段物化会把过滤集外的
    #    id 拉回来 —— 那就是旧路径 `layer='cold'` 漏 2 条 warm 的既有 bug（两段融合会把它带回来）。
    #    `allowed_ids` 在 `fused` 物化**之前**裁剪，`None` 时行为与改动前逐字相同。
    _allowed_ids = None
    # ★ 2026-12-10：词法路命中集合（版本链扩召回的触发闸门）。只在链开关打开时读；
    #   关闭时不 pop 也不使用 —— `phase1_routes` 的诊断输出逐字不变。
    _lex_hits: set = set()
    if routes_only and _routes_info is not None:
        _raw_allowed = _routes_info.pop('_allowed_ids', None)
        if _raw_allowed:
            _allowed_ids = set(_raw_allowed)
        if _chain_on:
            _lex_hits = set(_routes_info.pop('_lex_ids', None) or [])
    if routes_only:
        if route_fuse and ranked:
            try:
                ranked = fuse_routes(
                    query_text, ranked,
                    filters={'task_types': auto_task_types,
                             'time_buckets': auto_time_buckets,
                             'layer': auto_layer,
                             'core_entity_any': auto_entity_any,
                             # ★ 必须一起传：否则词法路（路4）会**绕过** session 限定，
                             #   在全库 24,000 条里按词法命中塞进别题的会话 ——
                             #   这正是 `_filter_where` 抽出来时防的那类"显式过滤被旁路"。
                             'session_ids': session_ids},
                    stats=rank_stats, routes=_want_routes, legacy=routes_legacy,
                    q_lang=_q_lang, lang_gate=routes_lang_gate,
                    time_order=routes_time_order,
                    allowed_ids=_allowed_ids)
                total_ranked = len(ranked)
                # 用能说清「两段融合」的字段，不留会误导人的旧标记
                # （原来这里写的是 `legacy_fuse_skipped=True`，现在语义已反了）
                rank_stats['fuse_stage'] = 'two_pass'
                rank_stats['fuse_after_phase2'] = True
            except Exception as error:             # noqa: BLE001 - 旁路增强绝不拖垮检索
                rank_stats['routes_error'] = f'{type(error).__name__}: {error}'
                rank_stats['fuse_stage'] = 'two_pass_failed'
                rank_stats['fuse_after_phase2'] = False
        else:
            # `routes_enabled=false`（或 phase2 交空）→ 只有候选层那一次融合。
            # 这不是"跳过"，是配置关掉了第二段；标记要说清楚，别让人误读成旧行为。
            rank_stats['fuse_stage'] = 'candidate_only'
            rank_stats['fuse_after_phase2'] = False
    elif route_fuse and ranked:
        # ★ 旧路径：**逐字保留**（`allowed_ids` 不传 = 不裁剪 = 与改动前完全一致）
        try:
            ranked = fuse_routes(
                query_text, ranked,
                filters={'task_types': auto_task_types,
                         'time_buckets': auto_time_buckets,
                         'layer': auto_layer,
                         'core_entity_any': auto_entity_any,
                         # ★ 必须一起传：否则词法路（路4）会**绕过** session 限定，
                         #   在全库 24,000 条里按词法命中塞进别题的会话 ——
                         #   这正是 `_filter_where` 抽出来时防的那类"显式过滤被旁路"。
                         'session_ids': session_ids},
                stats=rank_stats, routes=_want_routes, legacy=routes_legacy,
                q_lang=_q_lang, lang_gate=routes_lang_gate,
                time_order=routes_time_order)
            total_ranked = len(ranked)
        except Exception as error:             # noqa: BLE001 - 旁路增强绝不拖垮检索
            rank_stats['routes_error'] = f'{type(error).__name__}: {error}'

    # ---- cross-encoder 重排序（第 4 项）----
    # 放在 PRF 之后、取 Final Top-N 之前：这样重排看到的是"最终候选全貌"，
    # 包括 PRF 补进来的那些。池大小已由上面的 `_phase2_base` 保证 >= rerank_pool。
    if rerank_enabled and ranked:
        try:
            ranked = rerank_top(query_text, ranked, rerank_pool, stats=rank_stats,
                                doc_source=rerank_doc, recency_map=_recency_map,
                                bonus_map=_catalog_bonus_map,
                                facts_gate=rerank_facts_gate_enabled(rerank_facts_gate))
            total_ranked = len(ranked)
        except Exception as error:  # noqa: BLE001 - 旁路增强失败绝不能拖垮检索
            rank_stats["rerank_error"] = f"{type(error).__name__}: {error}"

    # ★ 2026-12-10：版本链相邻扩召回（默认关）—— 放在重排**之后**、主体过滤与去重**之前**。
    #   为什么在重排之后：重排只吃 `rerank_pool` 内的条目，链成员由这一步补进来可以
    #   **直接落位**（它的"该排第几"由链关系给出，不该再被余弦/重排按主题词缺失压回去）。
    #   为什么在主体过滤之前：补进来的成员也要过同一道交付层主体兜底（不能成为旁路）；
    #   为什么在去重之前：去重会把"同一段的两条摘要"合并，先补后去重才看得见冲突。
    if _chain_on and ranked:
        try:
            _pid = set(_allowed_ids) if _allowed_ids else None
            apply_version_chain(
                ranked,
                filters={'task_types': auto_task_types,
                         'time_buckets': auto_time_buckets,
                         'layer': auto_layer,
                         'core_entity_any': auto_entity_any,
                         'session_ids': session_ids},
                allowed_ids=_pid, lex_hits=_lex_hits,
                prev_signal=_chain_prev_signal(query_text),
                stats=rank_stats)
            total_ranked = len(ranked)
        except Exception as error:              # noqa: BLE001 - 旁路增强绝不拖垮检索
            rank_stats['version_chain_error'] = f'{type(error).__name__}: {error}'

    # ★ 2026-12-10：主体过滤·**交付层兜底**（默认关，只在开关打开时执行）。
    #   候选层过滤之后，PRF / 第二段 `fuse_routes` / 重排仍可能把候选池外的行带回来
    #   （`fuse_routes` 会对融合名次 `get_by_ids` 物化新行 —— 那是本仓"过滤被旁路"的老位置）。
    #   这里用**同一份** `_sg_plan` 对最终列表再过一遍：不是新规则，也不是第二套判定。
    #   放在近似去重之前：否则"去重先留下他人条目、主体过滤再删掉它"会让两条一起消失。
    if _sg_plan is not None and ranked:
        try:
            ranked, _sg_deliv = apply_subject_gate_plan(_sg_plan, ranked, stage="delivery")
            rank_stats["subject_gate"]["delivery"] = _sg_deliv
        except Exception as error:              # noqa: BLE001 - 同上，旁路增强不许拖垮检索
            rank_stats["subject_gate"]["delivery_error"] = (
                f"{type(error).__name__}: {error}")

    # 交付层近似去重（默认开）：同一段对话的两条摘要只留一条。
    # 放在 MMR 之前 —— 让"多样性挑选"看到的是已经去过重的列表，
    # 否则 MMR 会把名额花在两条几乎一样的条目上。
    if _cfg_bool("dedupe_near", True):
        ranked = dedupe_near(ranked, _cfg_float("dedupe_threshold", 0.9), rank_stats)

    # 取 Final Top-N：MMR 开启时按多样性挑，否则保持"纯按相关性"的旧行为
    if mmr_lambda < 1.0:
        top = mmr_select(ranked, final_topk, lam=mmr_lambda, pool=mmr_pool,
                         stats=rank_stats)
    else:
        top = ranked[:final_topk]

    # 预算裁剪
    budgeted = budget_clip(top, max_tokens=max_tokens, max_items=max_items)

    # 升温闭环：本次真正交付给调用方的记忆算「被翻出来过」（只加热度，不动 count）
    heat_stats = _apply_retrieval_heat(budgeted["items"]) if apply_heat else {"skipped": True}

    # ★ 命中即扩窗（E 形态）—— **必须在升温之后**：
    #   邻居是被"顺带带出来"的上下文，不是检索命中，给它升温会污染 B5 热度闭环
    #   （一条记忆只因为挨着热门条目就变热）。顺序反了不报错，只是数字悄悄变歪。
    _ew = expand_window
    if _ew is None:
        _ew = _cfg_int0("expand_window", 0)          # ⚠️ 必须用 _cfg_int0（0=关闭）
    _eb = expand_budget_chars
    if _eb is None:
        _eb = _cfg_int0("expand_budget_chars", 24000)
    exp = expand_hits(budgeted["items"], window=int(_ew or 0),
                      budget_chars=int(_eb or 0))
    deliv = exp["items"]
    rank_stats["expand"] = {"window": int(_ew or 0), "added": exp["added"],
                            "chars": exp["chars"], "skipped": exp["skipped"]}

    elapsed_ms = round((time.time() - t0) * 1000, 1)

    result = {
        "items": deliv,
        "total_filtered": total_filtered,
        "total_ranked": total_ranked,
        "truncated": budgeted["truncated"],
        # ⚠️ 预算是对**命中条目**算的；扩窗追加的字符**另计**并如实报出来，
        #    否则"tokens_used"会让人以为交付量没变（本仓反复踩的"读数与实物不符"）。
        "tokens_used": budgeted["tokens_used"],
        "expand_chars": exp["chars"],
        "elapsed_ms": elapsed_ms,
        "embed_stats": embed_stats,
        "rank_stats": rank_stats,
        "heat_stats": heat_stats,
        "phase0": phase0_stats,
        "phase1": phase1_stats,
        "trace_id": trace_id,
        "pipeline": ["phase0", "phase1", "phase1_fts", "phase2", "budget",
                     "heat", "expand"],
    }

    # B7 审计：检索 +（同一 trace_id 下的）升温改库。
    #
    # `apply_heat=False` 表示「只读探查」——常用于评测、对照实验、验证脚本。
    # 这类调用**不写审计**，否则自检会产生一堆 `query=自检…` 的假记录污染真实证据链。
    # 审计与升温要么一起开，要么一起关，语义才自洽。
    if apply_heat:
        _audit_search(query_text, result, trace_id, {
            "task_types": task_types,
            "time_buckets": time_buckets,
            "layer": layer,
            "core_entity_any": core_entity_any,
            "max_items": max_items,
            "final_topk": final_topk,
        })
        _audit_heat(budgeted["items"], heat_stats, trace_id)

    return result


def _audit_search(query_text: str, result: dict, trace_id: str, filters: dict,
                  conn=None) -> None:
    """B7 审计：记录一次检索。

    为什么接在 service 层而不是 MCP/FastAPI 层：
    原先唯一的审计调用在 `mcp_tools/memory.py` 的**旧 FastAPI 路由**里，而 DSH 实际
    走的是 MCP 工具（`memory_search` → B6 `request_handler` → `retrieve()`），
    整条 MCP 路径**完全不经过审计** —— 实测 audit_log 只有 2 条（v1 迁移时写的）。

    `retrieve()` 是所有调用者（MCP / MAP 协议 / FastAPI / CLI）的唯一汇合点，
    审计接在这里才不漏。审计失败绝不影响检索本身。
    """
    try:
        from services.B7_audit import AuditLogger
        items = result.get("items") or []
        AuditLogger().log_search(
            {
                "query": query_text,
                "filters": {k: v for k, v in (filters or {}).items() if v not in (None, [], "")},
                "total_filtered": result.get("total_filtered"),
                "total_ranked": result.get("total_ranked"),
                "truncated": result.get("truncated"),
                "elapsed_ms": result.get("elapsed_ms"),
                "embed_backend": _cfg_str("embed_backend", "llama"),
            },
            [it.get("memory_id") for it in items if it.get("memory_id")],
            trace_id=trace_id,
            conn=conn,
        )
    except Exception as error:  # noqa: BLE001 - 审计失败不影响检索
        print(f"[B7] 检索审计写入失败: {type(error).__name__}: {error}")


def _audit_heat(items: list[dict], heat_stats: dict, trace_id: str,
                conn=None) -> None:
    """B7 审计：记录一次升温改库（与同一次检索共用 trace_id）。"""
    try:
        from services.B7_audit import AuditLogger
        touched = [it.get("memory_id") for it in items if it.get("_heat_applied")]
        if not touched:
            return
        AuditLogger().log(
            "write",
            {
                "kind": "retrieval_heat",
                "applied": heat_stats.get("applied"),
                "failed": heat_stats.get("failed"),
                "rule": "ACTIONS['retrieval_hit'] = (heat+1.0, count+0)",
            },
            json.dumps(touched, ensure_ascii=False),
            trace_id=trace_id,
            conn=conn,
        )
    except Exception as error:  # noqa: BLE001
        print(f"[B7] 升温审计写入失败: {type(error).__name__}: {error}")


def _apply_retrieval_heat(items: list[dict], conn=None) -> dict:
    """对本次入选的记忆施加「检索命中」升温（B5 ACTIONS["retrieval_hit"]）。

    这是架构书 §5.7「检索升温」的落地点，也是整条链路唯一缺少的反馈回路：
    在此之前 `heat`/`count` 从建库起一直是 0，所以「常用自然浮现」永远不发生 ——
    实测 sum(heat)=0.0、max(count)=2（那 2 还是迁移时带进来的）。

    ⚠️ 2026-09-25 起这个动作**只加热度、不动 count**。`count` 的语义已改为
    「被采用次数」，只由 B5 `adopted` 动作产生（调用方显式上报）。
    原先这里是 `(1.0, 1)`，于是 count 实际等于「被检索交付的次数」——
    可检索之后还有相关性过滤 / 用户确认过滤 / preview 预览三道关卡，
    被拦下的记忆 count 也照样涨，语义对不上。

    只对 `budget_clip` **之后**仍然留下的条目升温，也就是真正交付出去的 Top-N：
    被 Phase2 排到后面、又被预算裁掉的条目，等于没被想起，不该升温。

    失败绝不抛出：升温属于反馈信号，坏掉不能让检索本身失败。

    ⚠️ 2026-10-28 性能：原先对每条 item 各调一次 `get_by_id` + 一次
    `update_heat_count`，而这两个函数**各自开一条新 SQLite 连接**
    （每次还要跑 3 条 PRAGMA）。交付 8 条 = 16 次 connect/close，实测 ~30ms，
    占桥内非检索开销的大头。现改为：一次 `get_by_ids` 取回全部行 + 一次事务批量写。
    语义不变（仍是逐条 `apply_action`、逐条回填、失败逐条计），只是不再重复建连接。
    """
    from services.B5_heat_state import HeatStateMachine
    from services.B3_header_engine import update_heat_count_many, get_by_ids

    stats = {"applied": 0, "failed": 0, "ids": []}
    if not items:
        return stats

    ids = [it.get("memory_id") for it in items if it.get("memory_id")]
    rows = {r.get("memory_id"): r for r in get_by_ids(ids)}
    machine = HeatStateMachine()
    pairs: list[tuple[str, float, int]] = []

    for item in items:
        memory_id = item.get("memory_id")
        if not memory_id:
            continue
        try:
            row = rows.get(memory_id) or {}
            current_heat = float(row.get("heat") or 0.0)
            current_count = int(row.get("count") or 0)
            new_heat, new_count, _ = machine.apply_action(
                current_heat, current_count, "retrieval_hit"
            )
            pairs.append((memory_id, new_heat - current_heat, new_count - current_count))
            # 回填到返回条目上，调用方/测试能直接看到升温结果
            item["heat"] = new_heat
            item["count"] = new_count
            item["_heat_applied"] = True
            stats["applied"] += 1
            stats["ids"].append(memory_id)
        except Exception as error:  # noqa: BLE001 - 反馈信号失败不影响检索
            stats["failed"] += 1
            print(f"[B4] 升温失败 {memory_id}: {type(error).__name__}: {error}")

    if pairs:
        try:
            update_heat_count_many(pairs, conn=conn)
        except Exception as error:  # noqa: BLE001 - 批量写失败要整体回退标记
            stats["failed"] += len(pairs)
            stats["applied"] = 0
            stats["ids"] = []
            for item in items:
                item.pop("_heat_applied", None)
            print(f"[B4] 批量升温失败: {type(error).__name__}: {error}")
    return stats


def commit_retrieval(result: dict, query_text: str = "",
                     filters: Optional[dict] = None) -> dict:
    """把一次 `apply_heat=False` 的检索结果「提交」为副作用：升温 + B7 审计。

    为什么需要单独一步（B6 validator 的「重试不重复升温」）
    --------------------------------------------------
    架构书 §5.8 要求 MAP validator「响应格式不合法时自动重试 1 次」。而 `retrieve()`
    的升温（`heat+1, count+1`）是**写库副作用**：若先升温再校验格式，重试就会把同一批
    记忆再加一次热；更糟的是 heat 一变，Phase2 排序 `sim + 0.3·heat + 0.2·count` 也跟着变，
    第二次响应与第一次不可比（重试不可复现）。

    所以正确顺序只能是：
        1) `retrieve(..., apply_heat=False)` 生成响应  —— 纯读，零副作用
        2) validator 校验响应格式；不合法就重试（仍然零副作用）
        3) 校验通过后调本函数**提交且只提交一次**副作用

    见 `services/B6_map_protocol/protocol.py: guarded_request_handler`。

    Returns: heat_stats（与 `retrieve()` 返回里的同名字段一致）
    """
    items = result.get("items") or []
    trace_id = result.get("trace_id", "")
    # 三笔副作用（升温、search 审计、write 审计）共用**一条**连接：
    # 它们本来就写同一个 header.db，各自开连接等于把同一份 PRAGMA 跑三遍。
    # 拿不到连接就退回原路径（每条各开各的），绝不因为优化把副作用弄丢。
    _conn = None
    try:
        from services.B3_header_engine import get_conn
        _conn = get_conn()
    except Exception:              # noqa: BLE001 - 连接失败就不共享，退化为旧行为
        _conn = None
    try:
        heat_stats = _apply_retrieval_heat(items, conn=_conn)
        result["heat_stats"] = heat_stats
        # 审计与升温共用 trace_id：一条 trace 两条动作（search + write），
        # audit_log 的主键是 (trace_id, action)，所以两者不会互相覆盖。
        _audit_search(query_text, result, trace_id, filters or {}, conn=_conn)
        _audit_heat(items, heat_stats, trace_id, conn=_conn)
    finally:
        if _conn is not None:
            _conn.close()
    return heat_stats


# ---------- 缓存维护 ----------

def warm_embed_cache(limit: int = 100000) -> dict:
    """把 Phase1 全量候选的向量预先算好并落盘（冷启动实测约 11s）。

    跑完之后所有检索都只剩 query 向量开销（约 2~3s）。
    CLI 入口见 services.B4_dual_gate_retrieval.build_cache
    """
    t0 = time.time()
    candidates = phase1_filter(limit=limit)
    stats = _embed_candidates(candidates)
    stats["candidates"] = len(candidates)
    stats["wall_ms"] = round((time.time() - t0) * 1000, 1)
    stats["cache"] = embed_cache.stats()
    return stats
