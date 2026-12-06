# -*- coding: utf-8 -*-
"""机器判据 v6：在 v5 上落实四条硬规则（对象必须在引文、计划句拒、规则对象拒、开关近义）。

规则顺序：
  R3 规则/流程对象 → 不能支持
  R2 计划/指令句 → 不能支持（除非引文明确“已/现在/当前”）
  R1 对象（或核心词/别名）必须出现在引文 → 否则不能支持
  R4 开关近义映射；其余属性值逐字；版本需“版本”语境
"""
from __future__ import annotations

import re

EXACT_ATTRS = ("状态", "开关", "选型", "名称", "许可", "版本", "路径", "阈值", "调度", "数量")
RULE_OBJECTS = ("工作区规矩", "沿革边", "交付闸门", "验收指标", "评估红线",
                "引擎版本记录", "任务", "流程", "计划", "规则", "规矩", "验收标准", "写入方式")
PLAN_WORDS = ("改成", "要改", "准备", "以后", "OK 了", "OK了", "待定", "将会", "接下来",
              "计划", "建议", "下一步", "目标")
ALIASES = (
    ("摘要语言", ("summary_language",)),
    ("云端接口", ("opencode-go", "opencode")),
    ("检索池", ("rerank_pool", "候选池", "检索池")),
    ("卡片格式", ("narrative",)),
    ("热层", ("hot", "热层")),
    ("标目加分", ("catalog_bonus",)),
    ("重排", ("重排", "rerank", "reranker")),
    ("向量源", ("向量源", "索引源")),
    ("作答模型", ("作答模型", "作答", "云端子代理")),
    ("扩窗", ("扩窗",)),
    ("版本号", ("版本号", "版本", "version")),
    ("提示词", ("提示词",)),
    ("沿革", ("沿革",)),
)


def norm(s: str) -> str:
    return re.sub(r"[\s*`]", "", str(s or "")).lower()


def object_in_quote(obj: str, quote: str) -> bool:
    q, o = norm(quote), norm(obj)
    if not o:
        return False
    if o in q:
        return True
    for key, words in ALIASES:
        if key in obj and any(w.lower() in q for w in words):
            return True
    core = o
    for suffix in ("开关", "模型", "选型", "版本号", "数量", "状态", "路径", "阈值",
                   "策略", "边", "表", "记录", "条目", "插件", "服务", "档位"):
        if core.endswith(suffix) and len(core) > len(suffix):
            core = core[: -len(suffix)]
            break
    return bool(core) and core in q


def switch_ok(val: str, quote: str) -> bool:
    v = norm(val)
    if v in ("关", "关闭", "关着"):
        return any(x in quote for x in ("关着", "关闭", "默认关", "默认关闭"))
    if v in ("开", "开启", "开着"):
        return any(x in quote for x in ("开着", "开启", "默认开", "默认开启", "全查"))
    return v in norm(quote)


def plan_sentence(quote: str) -> bool:
    if any(w in quote for w in ("已", "现在", "当前", "已经", "默认")):
        return False
    return any(w in quote for w in PLAN_WORDS)


def judge(item: dict) -> tuple[str, str]:
    obj = str(item.get("object") or "")
    attr = str(item.get("attribute") or "")
    val = str(item.get("value") or "")
    quote = str(item.get("quote") or "")
    body = str(item.get("body") or "")
    if any(w in obj for w in RULE_OBJECTS):
        return "不能支持", "R3 规则/流程对象不是状态变量"
    if obj == "记忆插件" and attr == "数量" and "记忆插件" not in quote:
        return "不能支持", "R3 对象粒度错（数量属于记忆库，不是插件）"
    if plan_sentence(quote):
        return "不能支持", "R2 计划/指令句不是现行断言"
    if not object_in_quote(obj, quote) and not (body and object_in_quote(obj, body)):
        return "不能支持", "R1 对象（或核心词）不在引文/整轮原文"
    if attr == "开关":
        if not switch_ok(val, quote):
            return "不能支持", "R4 开关值没有逐字/近义出现在引文"
    elif attr in EXACT_ATTRS and norm(val) not in norm(quote):
        return "不能支持", "R1 值没有逐字出现在引文"
    if attr == "版本" and "版本" not in quote and "version" not in quote.lower() \
            and not (body and ("版本" in body or "version" in body.lower())):
        return "不能支持", "R1 版本值缺少“版本”语境"
    if attr not in ("阈值", "数量", "路径", "版本") and ("=" in quote or "+" in quote) and not any(
            w in quote for w in ("是", "为", "现在", "当前", "已经", "默认", "等于", "改", "关着", "开着",
                                 "结论", "保留", "不换", "最终")):
        return "不能支持", "R2 配置清单不是状态断言"
    return "能支持", "规则通过"
