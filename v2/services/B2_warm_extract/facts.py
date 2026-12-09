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
    "ATTRIBUTES", "PROMPT_VOCAB", "enabled",
    "normalize_quote", "canonical_attribute", "resolve_by_context", "validate_facts",
    "build_raw_excerpt", "render_index_text",
]

# ---------------------------------------------------------------- 开关
def enabled() -> bool:
    """当前是否启用 facts 层。

    正式开关是 `features.warm_facts`（默认 False，config 5 秒热加载）；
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


# ---------------------------------------------------------------- fact 校验
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def validate_facts(raw_facts, original_text: str, source_date: str = "",
                   max_facts: int = 5) -> tuple[list[dict], dict]:
    """校验/清洗模型输出的 facts。

    硬规则（与 prompt 同口径）：
      * `source_quote` 去空白后必须是 `original_text` 的子串 —— 不过就丢；
      * 属性必须收进受控词表 —— 收不进就丢（避免"发电方式"这类自由命名）；
      * subject / value / source_quote 任一为空 → 丢；
      * 去重后最多 `max_facts` 条（默认 5），**不够就是空数组，不补**。

    Returns: (facts, stats)；stats 的分母都是"模型给了几条"，报告里直接用。
    """
    stats = {
        "input": 0, "kept": 0,
        "quote_checked": 0, "quote_pass": 0,
        "attr_checked": 0, "attr_pass": 0, "attr_via_context": 0,
        "dropped_missing": 0, "dropped_quote": 0, "dropped_attribute": 0,
        "deduped": 0, "truncated": 0,
        "offvocab_attrs": [],
    }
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
