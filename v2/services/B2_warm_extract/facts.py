# -*- coding: utf-8 -*-
"""B2 · facts 事实层（2026-12-08，开关 `features.warm_facts`，**默认关**）

为什么有它
==========
温记忆现在只有"一段摘要"，摘要保留的是**事件骨架**（谁做了什么/结论），丢掉的是
**参数**（地点/数值/型号/方案）。冲突 bench 17 段里 4 段（23.5%）摘要把自己那条的
key 值压没了；只加 facts、摘要一字不改，@5 从 6/21 → 15/21（BM25）/ 9/21 → 19/21
（向量）。依据：`docs/reports/温记忆v2-审计与原型-20261208.md`。

本模块只做四件事（全部机械可复核，不调模型做判断）
================================================
1. **受控属性词表**：属性是闭集（少、稳定），值开放。没有词表，9B 会把
   「锻炼方式」写成「发电方式」，查询「我怎么锻炼」就永远命中不了。
2. **`source_quote` 逐字校验**：去空白后必须是原文子串；不过的 fact 直接丢，
   **不编造、不修补**（9B 实测 39/39 通过，说明这条路工程上成立）。
3. **`raw_excerpt`**：从原文里摘出承载 fact 的句子（≤300 字，逐字），只落库给
   重排读，**不进 FTS**（原文进词法索引在 44 题实验上是 −5）。
4. **索引文本渲染**：`summary + facts`（`subject attribute value`），不含原文。

词表的来源（不另造大表）
========================
* 10 个技术状态属性**照抄** `B8_catalog/state_declarations.py::ATTRS` 的闭集
  （版本/数量/路径/开关/选型/阈值/调度/名称/状态/许可）。这里保留一份字面量，
  由 `test/test-warm-facts.py` 断言与 `ATTRS` 完全一致，防止两边漂移。
* 12 个个人事实属性来自**馆藏里已有的主题**：冲突 bench 的 6 个槽位
  （住址/通勤/主食/锻炼/存储方案/咖啡，见 `scratch/warm-v2/v2_records.json`）
  + `B8_catalog/__init__.py::SUB_CLASS_RULES["生活与个人"]` 的 4 个二级类目
  （健康与运动/日程与安排/消费与记账/家庭与社交）+ 职业/健康状况。
  新增词条只改 `_PERSONAL_ATTRS` / `_ALIASES`，不动代码路径。

2026-12-10 补丁（G1 覆盖率复核，见 `docs/reports/G1-90验收-20261210.md`）
=====================================================================
9B 臂「该标的没标」的 4 条全在属性名漂移：`跑步频率` / `存储策略` / `饮品习惯` /
裸 `习惯`。前三个是**观察到的写法**，进 `_ALIASES`；`习惯` 没有槽位信息，
进 `_CONTEXT_ATTRS` 由 value/原句的上下文定（`resolve_by_context`），定不下来就丢。
这是**规则映射，不是语义判断**：词表外的写法照样丢，不按「最像的那个」猜。

开关语义（可回退）
==================
* 关：本模块**不被调用** —— prompt / payload / 索引文本与接入前逐字一致。
* 开：`facts` 1~5 条（可空）、`raw_excerpt` ≤300 字逐字、`status` 固定 `unknown`。
* 回退：`features.warm_facts=false`（或 `LIBMEM_DISABLE=warm_facts`）。已落库的
  facts 不删，只是不再进索引 —— 回滚的是行为，不是数据。
* 沙箱/单进程演练：`LIBMEM_WARM_FACTS=1` 可临时打开（不碰生产 config.yaml）。
"""
from __future__ import annotations

import os
import re
import unicodedata

__all__ = [
    "ATTRIBUTES", "PROMPT_VOCAB", "enabled", "attr_guard_enabled", "GUARD_FLAG",
    "NON_SUCCESSION_ATTRS", "SUCCESSION_ATTRS", "lineage_eligible",
    "normalize_quote", "canonical_attribute", "resolve_by_context", "validate_facts",
    "filter_stored_facts", "value_guard",
    "build_raw_excerpt", "render_index_text",
]

# ---------------------------------------------------------------- 开关
def enabled() -> bool:
    """当前是否启用 facts 层。

    正式开关是 `features.warm_facts`（默认 False，config **改完必须重启桥**）；
    `LIBMEM_WARM_FACTS=1` 只给沙箱/单测临时打开，**不写进生产 config**。
    """
    env = str(os.environ.get("LIBMEM_WARM_FACTS", "")).strip().lower()
    if env in ("1", "true", "on", "yes"):
        return True
    try:
        from services.shared import features
        return bool(features.enabled("warm_facts"))
    except Exception:  # noqa: BLE001 - 读不到开关按关闭处理（绝不误开）
        return False


# ---------------------------------------------------------------- 受控属性词表
# 技术状态属性：**逐字照抄** `state_declarations.ATTRS` 的 10 个键。
# 为什么不在运行时 import：B2 → B8 是反向依赖，会让提炼进程被编目层拖住；
# 用 `test/test-warm-facts.py` 的等值断言保证不漂移（改一边必须改另一边）。
_TECH_ATTRS = ("版本", "数量", "路径", "开关", "选型", "阈值", "调度", "名称",
               "状态", "许可")

# 个人事实属性：来源见模块头（bench 六槽 + 生活与个人二级类目）。
_PERSONAL_ATTRS = (
    "居住地", "通勤方式", "主食", "饮食习惯", "锻炼方式", "睡眠作息",
    "存储方案", "咖啡", "消费偏好", "家庭关系", "职业", "健康状况",
)

ATTRIBUTES: tuple[str, ...] = tuple(dict.fromkeys(_TECH_ATTRS + _PERSONAL_ATTRS))
PROMPT_VOCAB = "、".join(ATTRIBUTES)

# 别名 → 规范属性。只收**查询/原文里真实出现过**的写法；不做语义推断。
_ALIASES: dict[str, str] = {
    # 居住
    "住址": "居住地", "居住地点": "居住地", "最后居住地": "居住地",
    "常住地": "居住地", "住在哪": "居住地", "所在地": "居住地",
    # 通勤
    "上班通勤方式": "通勤方式", "通勤路线": "通勤方式", "交通方式": "通勤方式",
    "出行方式": "通勤方式", "怎么上班": "通勤方式",
    # 饮食
    "主食偏好": "主食", "饮食偏好": "饮食习惯", "饮食方式": "饮食习惯",
    "饮食": "饮食习惯", "口味": "饮食习惯",
    # 健身：**这条是 bench 实测病灶** —— 9B 把「锻炼方式」写成「发电方式」，
    # 查询「我怎么锻炼」因此丢了 2 题（审计报告 §4.4）。别名是规则映射，不做判断。
    "健身方式": "锻炼方式", "运动方式": "锻炼方式", "锻炼习惯": "锻炼方式",
    "健身习惯": "锻炼方式", "发电方式": "锻炼方式", "骑行时间": "锻炼方式",
    "骑行方式": "锻炼方式", "运动": "锻炼方式",
    # 2026-12-10 G1 复核（9B 臂 4 条该标没标，属性名全部写在词表外）：
    # 只收**这批抽取里真出现过**的写法，不外推。
    "跑步频率": "锻炼方式",
    # 作息
    "作息": "睡眠作息", "作息时间": "睡眠作息", "睡眠时间": "睡眠作息",
    "睡觉时间": "睡眠作息",
    # 存储
    "记忆存储": "存储方案", "记忆存储位置": "存储方案", "存储位置": "存储方案",
    "存储方式": "存储方案", "数据存储": "存储方案",
    "存储策略": "存储方案",          # 2026-12-10 实测病灶
    # 咖啡
    "咖啡偏好": "咖啡", "咖啡习惯": "咖啡", "喝咖啡": "咖啡",
    "饮品习惯": "咖啡",              # 2026-12-10 实测病灶（「戒了咖啡，改喝淡茶」）
    # 消费 / 家庭 / 职业 / 健康
    "消费习惯": "消费偏好", "购物偏好": "消费偏好", "预算": "消费偏好",
    "家庭": "家庭关系", "家人": "家庭关系", "亲属": "家庭关系",
    "职位": "职业", "岗位": "职业",
    "身体状况": "健康状况", "健康": "健康状况",
    # 技术状态别名的常见写法
    "版本号": "版本", "升级版本": "版本",
    "端口": "数量", "条数": "数量", "个数": "数量", "大小": "数量",
    "文件路径": "路径", "目录": "路径",
    "开关状态": "开关", "启用": "开关",
    "选择": "选型", "方案": "选型",
    "阈值设定": "阈值",
    "计划": "调度", "定时": "调度",
    "名字": "名称", "姓名": "名称",
    "license": "许可", "许可证": "许可",
}


# ---------------------------------------------------------------- 值域护栏（2026-12-10）
# 为什么要有它
# ============
# 2026-12-10 图谱原型抽检 80 条沿革边，**14/30 是假链（46.7%）**；根因不是链路算法，
# 而是 facts 的**属性名与值不同构**：`选型` 槽里塞整句决策、`数量` 槽里塞「耗时/失败数/
# 百分比/进度」、`状态` 槽里塞「已完成/进行中/建议」。规则只做**形态判断**，不调模型：
# 同一句话，换个属性名/补一个单位就不该被当成事实，这是可机械复核的边界。
#
# 开关语义（可回退）
# ==================
# * 关（默认）：**完全不走这里** —— `validate_facts` 的入参/返回值与 2026-12-08 逐字一致。
# * 开：值形态不过的直接丢（`dropped_value`），不修补、不猜测。
# * 正式开关 `features.facts_attr_guard`（默认 False，改完必须重启桥）；
#   `LIBMEM_FACTS_ATTR_GUARD=1/0` 只给沙箱/单测临时用。
GUARD_FLAG = "facts_attr_guard"

#: 开放值属性：值域不封闭，说的多是「这一时点是什么样」，不是「同一件事换了个版本」。
#: 与 `B8_catalog.write_side_status.NON_SUCCESSION_ATTRS` 同一张表（有单测断言）。
NON_SUCCESSION_ATTRS = frozenset({"状态", "名称", "健康状况"})

#: 沿革只建**单值配置类**属性：同槽出现不同值，才可能是「型号/阈值/路径改了」。
#: `数量` 不在这里 —— 它是这次读数多少，不是「改成什么」；这是本轮相对 G1 的唯一收紧。
SUCCESSION_ATTRS = ("版本", "路径", "开关", "选型", "阈值", "调度", "许可", "存储方案")


def attr_guard_enabled() -> bool:
    """是否启用值域护栏（默认关；关 = 行为与加护栏之前逐字一致）。"""
    env = str(os.environ.get("LIBMEM_FACTS_ATTR_GUARD", "")).strip().lower()
    if env in ("1", "true", "on", "yes"):
        return True
    if env in ("0", "false", "off", "no"):
        return False
    try:
        from services.shared import features
        return bool(features.enabled(GUARD_FLAG))
    except Exception:            # noqa: BLE001 - 读不到开关按关闭处理（绝不误开）
        return False


def lineage_eligible(attribute: str) -> bool:
    """这个属性能不能建「有出处的沿革链」。

    白名单 = `SUCCESSION_ATTRS`（单值配置类）。`状态`/`名称`/`数量`/`健康状况` 等
    开放值/读数属性一律不建 —— 它们「换个说法」不等于「换了版本」，建了就是假链。
    """
    return str(attribute or "").strip() in SUCCESSION_ATTRS


def _norm(text: str) -> str:
    """归一：NFKC（全半角）→ 去所有空白 → 小写。用于 quote 子串检查与属性匹配。"""
    s = unicodedata.normalize("NFKC", str(text or ""))
    return re.sub(r"\s+", "", s).lower()


def normalize_quote(text: str) -> str:
    """`source_quote` 的比较口径：**只去空白**（允许换行/空格差异），不改字。"""
    return _norm(text)


#: 属性名**本身不含槽位信息**的写法：必须靠上下文（value / 原句）定属性，
#: 定不下来就丢 —— 宁可这条 fact 不进沿革，也不按「最常见的那个」猜一个。
#: bench 2026-12-10 实测：9B 把「我每天两杯美式」的属性写成裸的「习惯」。
_CONTEXT_ATTRS = ("习惯", "个人习惯", "日常习惯")

#: 上下文关键词 → 规范属性。关键词只收这批语料/原文里**真出现过**的字样，
#: 不做语义推断；命中两个及以上不同属性时按「有歧义」处理（返回 ""）。
_CONTEXT_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("上班", "通勤", "地铁", "公交", "电瓶车", "开车"), "通勤方式"),
    (("咖啡", "美式", "拿铁", "摩卡", "手冲", "淡茶"), "咖啡"),
    (("米饭", "主食", "低碳水", "鸡胸", "蔬菜", "饮食"), "饮食习惯"),
    (("跑步", "健身", "锻炼", "单车", "游泳", "骑行"), "锻炼方式"),
    (("存储", "备份", "sqlite", "云端", "硬盘"), "存储方案"),
    (("作息", "睡眠", "睡觉"), "睡眠作息"),
)


def _context_text(context) -> str:
    """把 context 统一成一段可匹配的文本（dict 取 value/source_quote 等字段）。"""
    if context is None:
        return ""
    if isinstance(context, dict):
        return " ".join(str(context.get(k) or "") for k in
                        ("subject", "value", "source_quote", "quote", "text"))
    return str(context)


def resolve_by_context(raw: str, context=None) -> str:
    """属性名没有槽位信息时，用上下文把它收进闭集；上下文不足/有歧义 → ""（不猜）。"""
    key = _norm(raw)
    if not key or not any(_norm(a) in key for a in _CONTEXT_ATTRS):
        return ""
    text = _norm(_context_text(context))
    if not text:
        return ""
    hits = [canon for words, canon in _CONTEXT_RULES
            if any(_norm(w) in text for w in words)]
    hits = list(dict.fromkeys(hits))
    return hits[0] if len(hits) == 1 else ""


def canonical_attribute(raw: str, context=None) -> str:
    """把模型写的属性收进闭集；收不进来返回 ""（调用方丢弃该 fact）。

    匹配顺序：精确 → 别名精确 → 最长子串包含（"最后居住地"∋"居住地"）→
    **上下文兜底**（只对「习惯」这类无槽位信息的属性名，见 `_CONTEXT_ATTRS`）。
    子串匹配要求命中词 ≥2 字，避免单字误配。

    `context` 可由调用方给（fact 的 value / source_quote，或整条 fact 字典）；
    不给时上下文兜底一律返回 "" —— 行为与加这条兜底之前完全一致。
    """
    key = _norm(raw)
    if not key:
        return ""
    for canon in ATTRIBUTES:
        if key == _norm(canon):
            return canon
    alias_hit = _ALIASES.get(str(raw).strip())
    if alias_hit:
        return alias_hit
    best = ""
    for alias, canon in _ALIASES.items():
        a = _norm(alias)
        if len(a) >= 2 and a in key and len(a) > len(_norm(best)):
            best = canon
    for canon in ATTRIBUTES:
        c = _norm(canon)
        if len(c) >= 2 and c in key and len(c) > len(_norm(best)):
            best = canon
    if best:
        return best
    return resolve_by_context(raw, context)


# ---------------------------------------------------------------- 值形态护栏
# 只做**形态判断**（正则/字符类），不做语义推断；每条护栏都能用一句人话解释、
# 能被单测逐条钉住。reason 码进统计，报告里按码核对「为什么丢」。
_CN_NUM = "一二两三四五六七八九十百千几"
_CLAUSE_RE = re.compile(r"[，。；！？、]")

# 数量：只保留「对象有明确名词/单位」的数量；纯时长/次数/百分比/进度/变化/统计读数丢。
_Q_DELTA = re.compile(r"[→➜➔➝]|->|从.{0,16}(?:变成|变为|改成|涨到|降到|升到|掉到)|变成了|变为")
_Q_DURATION = re.compile(
    r"^(?:约|大约|近|共|累计)?\s*\d+(?:\.\d+)?\s*"
    r"(?:毫秒|ms|秒|s|分钟|min|小时|h|天|日|周|个月|月|年)"
    r"(?:\s*[/／]\s*(?:次|天|秒|个|人))?$", re.I)
_Q_CN_DURATION = re.compile(
    rf"^[{_CN_NUM}]+\s*(?:个)?\s*(?:月|年|天|日|周|小时|分钟|秒)(?:左右)?$")
_Q_OCCURRENCE = re.compile(
    rf"^(?:约|大约|共)?\s*(?:\d+|[{_CN_NUM}]+)\s*(?:次|遍|轮|回|趟)$")
_Q_PERCENT = re.compile(
    r"^(?:约|大约)?\s*(?:\d+(?:\.\d+)?\s*[%％]|百分之[零一二三四五六七八九十百千几\d.]+)$")
_Q_RATIO = re.compile(r"^\d+\s*[/／]\s*\d+$")
_Q_AVG = re.compile(r"^(?:平均|均值|中位数|累计)")
_Q_OUTCOME = re.compile(
    rf"^[约]?\s*[\d{_CN_NUM}]+\s*(?:项|个|条|处|次|句)?\s*"
    r"(?:失败|通过|报错|错误|成功|告警|异常)$")
_Q_MODEL_LIST = re.compile(
    r"^[\dA-Za-z][\dA-Za-z.\-]*(?:[/／]\s*[\dA-Za-z][\dA-Za-z.\-]*){1,}$")
_Q_VAGUE = re.compile(r"^(?:几个|多个|若干|一些|很多|不少|很少)$")

# 选型：值必须是模型/库/组件名，不能是整句决策/方案名/习惯/实验变体。
_S_DECISION = re.compile(
    r"[，。；！？、]|方案|决定|不做|不要|不用|先|还是|改成|转向|玩法|策略|原则|取舍"
    r"|选项|设成|设为|写成|建议|应该|必须|算了|架构|^不|^写|^用|^#|吧$|了$|呢$|啊$")
_S_COMPONENT = re.compile(
    r"[A-Za-z]|模型|库|框架|组件|服务|脚本|插件|包|引擎|SDK|API|Server|MCP|网关"
    r"|工具|客户端|数据库|中间件")
#: 含中文时，值必须是「短名词短语」，不能带叙述/主张词（的/做/自成长/底座…）。
#: 例：「后台 Node.js 脚本」留；「自成长的简易 RAG」「MD 文件做进程间通信（IPC）」丢。
_S_NARRATIVE = re.compile(
    r"[的是做用把让给了吧]|自成长|简易|底座|形态|方向|玩法|能力|理念|哲学")

# 状态：只保留对象状态（短、无过程词、无决策词、无叙述判断），不保留「已完成/进行中」。
_ST_PROCESS = re.compile(
    r"已完成|完成|进行中|进行|正在|刚刚|刚才|目前|现在|开始|准备|待办|尚未|还没"
    r"|跑通|通了|通的|通过|失败|报错|丢[了失]|不可用|顶到|冲垮|变成|涨|降|掉线|中断|重启")
_ST_DECISION = re.compile(r"不要|别|一律|建议|应该|必须|需要|改成|转向|不能|只能靠|靠|加强|^不")
_ST_NARRATIVE = re.compile(r"只是|其实|代表|意味着|不算|并不是|不一致|不稳定|供应商|基线|过严|一致")
_ST_PAREN = re.compile(r"[（(][^）)]*[）)]")
_ST_KEEP = re.compile(r"^(?:已|未)?(?:启用|关闭|开启|禁用|打开|挂起)$|^恒为")

# 阈值：阈/上限/比例/硬编码；统计区间（置信区间、P50/P95、区间括号）不是阈值。
_TH_CI = re.compile(r"置信区间|区间|P50|P95|P99|p\s*[=<>]|[\[［][^\]］\n]*,[^\]］\n]*[\]］]")

# 调度：值必须带时间/周期线索；「什么时候触发」的叙述句不是调度。
_SCHED_CUE = re.compile(
    r"每天|每日|每小时|每分钟|每\s*\d|每周|每月|每轮|每次|每回|每场|个月|会话开始|会话结束"
    r"|回答前|回答后|结束后|开头|末尾|启动时|自动|定时|周期|轮询|interval|cron"
    r"|\d{1,2}:\d{2}|0:00|18:00", re.I)

# 开关：值必须是布/开关形态（true/false、开/关、key=value、CLI flag），不能是一句功能描述。
_SW_OK = re.compile(
    r"^(?:true|false|on|off|开|关|开启|关闭|启用|未启用|已启用|已关闭|禁用|打开|挂起)"
    r"|^[A-Za-z_.][\w.\-]*\s*[:=]\s*\S+$"
    r"|^--?[\w.\-]+$"
    r"|去重默认(?:开|关)|默认(?:开|关)", re.I)

# 许可：值必须是许可/授权/备案形态；一句「未经允许不做远端操作」不是许可。
_LICENSE = re.compile(
    r"MIT|Apache|BSD|GPL|AGPL|LGPL|MPL|CC[ -]?BY|CC0|Mulan|木兰|PolyForm|Noncommercial"
    r"|非商用|source-available|商业|免费|开源|许可|协议|备案|授权|license|版权", re.I)


def value_guard(attribute: str, value: str, subject: str = "") -> tuple[bool, str]:
    """值形态护栏：返回 `(是否保留, 丢弃原因码)`；原因码为空表示通过。

    这是**形态判断**，不是语义判断：
      * `数量`：纯时长/次数/百分比/进度/前后变化/平均值/失败数/样本量 → 丢；
      * `选型`：整句决策/方案名/习惯/实验变体（值里没有模型/库/组件名）→ 丢；
      * `状态`：过程词（已完成/进行中/正在/跑通）、决策词、叙述判断、长句 → 丢；
      * `阈值`：置信区间/统计量（P50/P95/区间括号）→ 丢；
      * `调度`：值里没有时间/周期线索（叙述句）→ 丢；
      * `开关`：值不是布/开关形态（功能描述）→ 丢；
      * `许可`：值不是许可/授权/备案形态 → 丢。
    其余属性不设值形态护栏（路径/版本/名称等值域本来就宽）。
    """
    attr = str(attribute or "").strip()
    v = str(value or "").strip()
    sub = str(subject or "").strip()
    if not v:
        return False, "empty"

    if attr == "数量":
        if _CLAUSE_RE.search(v):
            return False, "q_clause"
        if _Q_DELTA.search(v):
            return False, "q_delta"
        if _Q_DURATION.match(v) or _Q_CN_DURATION.match(v):
            return False, "q_duration"
        if _Q_OCCURRENCE.match(v):
            return False, "q_count"
        if _Q_PERCENT.match(v):
            return False, "q_percent"
        if _Q_RATIO.match(v):
            return False, "q_progress"
        if _Q_AVG.match(v):
            return False, "q_average"
        if _Q_OUTCOME.match(v):
            return False, "q_process_outcome"
        if _Q_MODEL_LIST.match(v) and not re.search(r"[\u4e00-\u9fff]", v):
            return False, "q_model_list"
        if _Q_VAGUE.match(v):
            return False, "q_vague"
        # 「样本量 = 413 题」是测试读数；但「n≥35」是要求（规则），带比较符的留下
        if "样本" in sub and not re.search(r"[≥≤]|>=|<=", v):
            return False, "q_sample_size"
        return True, ""

    if attr == "选型":
        if _S_DECISION.search(v):
            return False, "s_decision"
        if len(v) > 24:
            return False, "s_too_long"
        if re.search(r"[\u4e00-\u9fff]", v):
            if not _S_COMPONENT.search(v):
                return False, "s_not_component"
            if _S_NARRATIVE.search(v):
                return False, "s_narrative"
        elif not _S_COMPONENT.search(v):
            return False, "s_not_component"
        return True, ""

    if attr == "状态":
        if _ST_KEEP.match(v):
            return True, ""
        if len(v) > 12:
            return False, "st_too_long"
        if re.search(r"\d", v):
            # 「静默返回 0 条」「46/46 全等」「露娜 ×2」是一次读数，不是对象状态
            return False, "st_digit"
        if _CLAUSE_RE.search(v) or _ST_PAREN.search(v):
            return False, "st_clause"
        if _ST_PROCESS.search(v):
            return False, "st_process"
        if _ST_DECISION.search(v):
            return False, "st_decision"
        if _ST_NARRATIVE.search(v):
            return False, "st_narrative"
        return True, ""

    if attr == "阈值":
        if _TH_CI.search(v):
            return False, "th_stat_interval"
        return True, ""

    if attr == "调度":
        if not _SCHED_CUE.search(v):
            return False, "sch_no_cue"
        return True, ""

    if attr == "开关":
        if not _SW_OK.search(v):
            return False, "sw_not_boolean"
        return True, ""

    if attr == "许可":
        if not _LICENSE.search(v):
            return False, "lic_not_license"
        return True, ""

    return True, ""


# ---------------------------------------------------------------- fact 校验
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def validate_facts(raw_facts, original_text: str, source_date: str = "",
                   max_facts: int = 5, strict: bool | None = None) -> tuple[list[dict], dict]:
    """校验/清洗模型输出的 facts。

    硬规则（与 prompt 同口径）：
      * `source_quote` 去空白后必须是 `original_text` 的子串 —— 不过就丢；
      * 属性必须收进受控词表 —— 收不进就丢（避免"发电方式"这类自由命名）；
      * subject / value / source_quote 任一为空 → 丢；
      * 去重后最多 `max_facts` 条（默认 5），**不够就是空数组，不补**。

    `strict`（2026-12-10）：值形态护栏，见 `value_guard()`。
      * `None`（默认）：跟 `attr_guard_enabled()` 走 —— 默认关，行为与加护栏前逐字一致；
      * `True/False`：调用方显式指定（沙箱重跑/单测用）。

    Returns: (facts, stats)；stats 的分母都是"模型给了几条"，报告里直接用。
    """
    if strict is None:
        strict = attr_guard_enabled()
    stats = {
        "input": 0, "kept": 0,
        "quote_checked": 0, "quote_pass": 0,
        "attr_checked": 0, "attr_pass": 0, "attr_via_context": 0,
        "dropped_missing": 0, "dropped_quote": 0, "dropped_attribute": 0,
        "deduped": 0, "truncated": 0,
        "offvocab_attrs": [],
    }
    if strict:
        # 只在开护栏时加键：关护栏时 stats 与旧版逐字一致（回滚口径可比）
        stats.update({"value_checked": 0, "value_pass": 0, "dropped_value": 0,
                      "value_reasons": {}})
    if not isinstance(raw_facts, list):
        return [], stats

    orig = normalize_quote(original_text)
    out: list[dict] = []
    seen: set = set()
    for item in raw_facts:
        stats["input"] += 1
        if len(out) >= max_facts:
            stats["truncated"] += 1
            continue
        if not isinstance(item, dict):
            stats["dropped_missing"] += 1
            continue
        subject = str(item.get("subject") or "").strip()
        value = str(item.get("value") or "").strip()
        quote = str(item.get("source_quote") or "").strip()
        if not (subject and value and quote):
            stats["dropped_missing"] += 1
            continue

        stats["quote_checked"] += 1
        if normalize_quote(quote) not in orig:
            # 逐字校验不过：丢弃，绝不拿 value 反推原文（那等于编造）
            stats["dropped_quote"] += 1
            continue
        stats["quote_pass"] += 1

        attr_raw = str(item.get("attribute") or "").strip()
        stats["attr_checked"] += 1
        # 上下文兜底只对「习惯」这类无槽位信息的属性名生效：给 value/原句，它才判得了
        attr = canonical_attribute(attr_raw, context={"subject": subject, "value": value,
                                                     "source_quote": quote})
        if not attr:
            stats["dropped_attribute"] += 1
            if len(stats["offvocab_attrs"]) < 20:
                stats["offvocab_attrs"].append(attr_raw[:32])
            continue
        if not canonical_attribute(attr_raw):
            stats["attr_via_context"] += 1
        stats["attr_pass"] += 1

        if strict:
            stats["value_checked"] += 1
            ok, reason = value_guard(attr, value, subject)
            if not ok:
                stats["dropped_value"] += 1
                reasons = stats["value_reasons"]
                reasons[reason] = reasons.get(reason, 0) + 1
                continue
            stats["value_pass"] += 1

        date = str(item.get("date") or "").strip()
        if not _DATE_RE.match(date):
            date = source_date if _DATE_RE.match(source_date or "") else ""
        key = (subject, attr, normalize_quote(value), normalize_quote(quote))
        if key in seen:
            stats["deduped"] += 1
            continue
        seen.add(key)
        out.append({
            "subject": subject,
            "attribute": attr,
            "value": value,
            "date": date,
            "source_quote": quote,
        })
        stats["kept"] += 1
    return out, stats


def filter_stored_facts(facts, strict: bool = True) -> tuple[list[dict], dict]:
    """对**已落库**的 facts 重跑值域护栏（不重抽、不校验引文）。

    用途：快照/存量库的「修复前后」对比。已落库的引文在写入时已逐字校验过，
    这里只做值形态判断，不碰原文、不改写任何字段。

    Returns: (kept, stats)；stats 含 input/kept/dropped/reasons/by_attr。
    """
    stats = {"input": 0, "kept": 0, "dropped": 0, "reasons": {}, "by_attr": {}}
    kept: list[dict] = []
    for f in facts or []:
        stats["input"] += 1
        if not isinstance(f, dict):
            stats["dropped"] += 1
            stats["reasons"]["not_dict"] = stats["reasons"].get("not_dict", 0) + 1
            continue
        attr = str(f.get("attribute") or "").strip()
        subject = str(f.get("subject") or "").strip()
        value = str(f.get("value") or "").strip()
        ok, reason = value_guard(attr, value, subject) if strict else (True, "")
        by = stats["by_attr"].setdefault(attr, {"input": 0, "kept": 0, "dropped": 0})
        by["input"] += 1
        if not ok:
            stats["dropped"] += 1
            stats["reasons"][reason] = stats["reasons"].get(reason, 0) + 1
            by["dropped"] += 1
            continue
        kept.append(f)
        stats["kept"] += 1
        by["kept"] += 1
    return kept, stats


# ---------------------------------------------------------------- raw_excerpt
_SEG_RE = re.compile(r"[^。！？!?；;\n]+[。！？!?；;\n]?")
_EXCERPT_MAX = 300


def build_raw_excerpt(original_text: str, facts: list[dict],
                      max_chars: int = _EXCERPT_MAX) -> str:
    """从原文里摘出承载 fact 的句子，拼成 ≤`max_chars` 的**逐字段落**。

    * 只收"含某条 source_quote"的句子，按原文顺序去重；
    * 超过预算按整句累加，最后一句放不下就停（不截半句）；
    * 一句都没命中（模型给了空 facts / 引文是跨句）→ 退回原文前 `max_chars` 字。
    返回值保证是原文的**逐字片段**（不是改写、不是总结）。
    """
    text = str(original_text or "")
    if not text:
        return ""
    picks: list[str] = []
    if facts:
        quote_norms = [normalize_quote(f.get("source_quote")) for f in facts]
        used_sentences: set = set()
        for seg in _SEG_RE.findall(text):
            seg_norm = normalize_quote(seg)
            if not seg_norm:
                continue
            if any(q and q in seg_norm for q in quote_norms):
                if seg in used_sentences:
                    continue
                used_sentences.add(seg)
                picks.append(seg)
    joined = "".join(picks).strip()
    if not joined:
        joined = text[:max_chars].strip()
    if len(joined) > max_chars:
        # 按整句累加，放不下的最后一句丢掉；一句都放不下就硬截到 max_chars
        acc = ""
        for seg in picks:
            if len(acc) + len(seg) <= max_chars:
                acc += seg
            else:
                break
        joined = (acc or joined[:max_chars]).strip()
    return joined


# ---------------------------------------------------------------- 索引文本
def render_index_text(facts: list[dict]) -> str:
    """facts 的索引渲染：`subject attribute value date`，空格连接。

    **不含 source_quote / raw_excerpt**：
      * 原文进词法索引在 44 题长对话上实测 −5（审计报告 §4.3）；
      * date 与审计报告原型 `facts_text()` 同口径（原型 B 臂就是这么索引的，
        @5 15/21），保持两边可比。
    """
    parts: list[str] = []
    seen: set = set()
    for f in facts or []:
        if not isinstance(f, dict):
            continue
        s = " ".join(str(f.get(k) or "").strip()
                     for k in ("subject", "attribute", "value", "date")).strip()
        if s and s not in seen:
            seen.add(s)
            parts.append(s)
    return " ".join(parts)
