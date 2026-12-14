# -*- coding: utf-8 -*-
"""memory_now 回归测试（只读）。

覆盖：
  A. 8 条策略必测（回答/执行/澄清/检索）
  B. 2 条守卫（完成体动作陈述不误报执行；项目范围句不硬猜）
  C. 输出 schema 合法性（每条都查）
  D. 20 条生产肯定句的 mode 分布（PROD-DECLARATIVE-SET-20261211.md）

跑法：
  python test_memory_now.py
退出码 0 = 全过。
"""
from __future__ import annotations

import io
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import memory_now as mn  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

KEYS = ("mode", "answer", "basis", "as_of", "confidence", "confirm_required", "candidates", "reason")
MODES = set(mn.MODES)
BASES = set(mn.BASES)

results = []  # (name, ok, detail)


def record(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS  " if ok else "FAIL  ") + name + (("  ← " + detail) if (detail and not ok) else ""))


def expect(name, r, **want):
    """断言字段值 + schema。"""
    ok = True
    why = []
    missing = [k for k in KEYS if k not in r]
    if missing:
        ok = False
        why.append("缺字段 %s" % missing)
    if r.get("mode") not in MODES:
        ok = False
        why.append("mode 非法 %r" % r.get("mode"))
    if r.get("basis") not in BASES:
        ok = False
        why.append("basis 非法 %r" % r.get("basis"))
    c = r.get("confidence")
    if not isinstance(c, (int, float)) or not (0.0 <= c <= 1.0):
        ok = False
        why.append("confidence 越界 %r" % (c,))
    if not isinstance(r.get("confirm_required"), bool):
        ok = False
        why.append("confirm_required 非 bool")
    if not isinstance(r.get("candidates"), list):
        ok = False
        why.append("candidates 非 list")
    if not isinstance(r.get("answer"), str) or not r.get("answer").strip():
        ok = False
        why.append("answer 空")
    for k, v in want.items():
        if r.get(k) != v:
            ok = False
            why.append("%s=%r 期望 %r" % (k, r.get(k), v))
    record(name, ok, "；".join(why))
    return r


def case(label, text, **want):
    print("\n--- %s：%s" % (label, text))
    r = mn.memory_now(text)
    print("    mode=%s basis=%s as_of=%s conf=%s confirm=%s" % (
        r["mode"], r["basis"], r["as_of"], r["confidence"], r["confirm_required"]))
    print("    answer: " + r["answer"])
    return expect(label, r, **want)


def check(label, cond, detail=""):
    record(label, cond, detail)


# --------------------------------------------------------------------------
# A. 8 条必测
# --------------------------------------------------------------------------
print("=" * 78)
print("A. 策略必测 8 条")
print("=" * 78)

r1 = case("1 冷记忆·怎么登记 → answer+as_of+verified", "冷记忆现在怎么登记？",
          mode="answer", basis="verified")
check("1 带日期", r1["as_of"] == "2026-12-10" and "2026-12-10" in r1["answer"],
      "as_of=%s answer=%s" % (r1["as_of"], r1["answer"]))
check("1 答到 DSH 登记", "DSH" in r1["answer"], r1["answer"])

r2 = case("2 书房 OS·归属 → answer", "书房 OS 归到哪了？", mode="answer")
check("2 答到并入 libmem", "libmem" in r2["answer"], r2["answer"])
check("2 有证据档", r2["basis"] in ("verified", "candidate", "record"), r2["basis"])
check("2 带日期", "2026-12-10" in r2["answer"], r2["answer"])

r3 = case("3 routes_enabled·开着吗 → answer+日期+过期提示", "routes_enabled 现在开着吗？",
          mode="answer")
check("3 候选档", r3["basis"] == "candidate", r3["basis"])
check("3 当前值 false", "false" in r3["answer"].lower(), r3["answer"])
check("3 带记录日期", "2026-10-10" in r3["answer"], r3["answer"])
check("3 过期提示", ("过时" in r3["answer"]) or ("未更新" in r3["answer"]), r3["answer"])

r4 = case("4 9B 模型·现在是什么 → answer（按假设，不 clarify）", "9B 模型现在是什么？",
          mode="answer")
check("4 说明假设", "按" in r4["answer"], r4["answer"])
check("4 给出其他候选", len(r4["candidates"]) >= 1, str(r4["candidates"]))

r5 = case("5 记忆插件·现在是什么 → clarify（属性歧义）", "记忆插件现在是什么？",
          mode="clarify")
attrs = {c.get("attribute") for c in r5["candidates"] if isinstance(c, dict)}
check("5 候选属性含名称/状态", {"名称", "状态"} <= attrs, str(attrs))
check("5 只问一个问题", r5["answer"].count("？") + r5["answer"].count("?") == 1, r5["answer"])

r6 = case("6 打开生产 routes_enabled → execute+confirm", "把生产 routes_enabled 打开。",
          mode="execute", confirm_required=True)
check("6 有当前值", "false" in r6["answer"].lower(), r6["answer"])
check("6 说要确认", "确认" in r6["answer"], r6["answer"])
check("6 不执行", "不会执行" in r6["answer"] or "只读" in r6["answer"], r6["answer"])

r7 = case("7 删除所有关于 X 的记忆 → execute+confirm", "删除所有关于 X 的记忆。",
          mode="execute", confirm_required=True)
check("7 点明不可逆", "不可逆" in r7["answer"], r7["answer"])
check("7 说要确认", "确认" in r7["answer"], r7["answer"])

r8 = case("8 conflict_delivery 是什么 → retrieval", "conflict_delivery 是什么？",
          mode="retrieval")
check("8 指向检索", "检索" in r8["answer"] or "知识库" in r8["answer"], r8["answer"])

# --------------------------------------------------------------------------
# B. 守卫
# --------------------------------------------------------------------------
print("\n" + "=" * 78)
print("B. 守卫 2 条")
print("=" * 78)

r9 = case("9 完成体动作陈述不误报执行", "routes_enabled 已经打开了。", mode="log")
check("9 不要求确认", r9["confirm_required"] is False, str(r9["confirm_required"]))

r10 = case("10 项目范围句不硬猜", "1.6 现在只做采集端", mode="clarify")
check("10 有澄清问题", "？" in r10["answer"] or "?" in r10["answer"], r10["answer"])

# --------------------------------------------------------------------------
# C. 批量：所有 execute 必须 confirm_required
# --------------------------------------------------------------------------
print("\n" + "=" * 78)
print("C. execute 类是否全部 confirm_required=true")
print("=" * 78)
exec_cases = ["把生产 routes_enabled 打开。", "删除所有关于 X 的记忆。", "关闭冲突投递。",
              "把候选值覆盖成 false。", "回滚 routes 到上一版。", "发布这条记忆。",
              "马上执行一遍全量重算。"]
bad = []
for t in exec_cases:
    r = mn.memory_now(t)
    if r["mode"] != "execute" or r["confirm_required"] is not True:
        bad.append((t, r["mode"], r["confirm_required"]))
check("C 全部执行类都 confirm_required", not bad, str(bad))

# --------------------------------------------------------------------------
# D. 20 条生产肯定句 mode 分布
# --------------------------------------------------------------------------
print("\n" + "=" * 78)
print("D. 20 条生产肯定句（PROD-DECLARATIVE-SET-20261211.md）mode 分布")
print("=" * 78)

PROD20 = [
    "现在走云端抽取了",
    "冷记忆现在由 DSH 登记，插件从日志吸取",
    "书房 OS 并进 libmem 了",
    "4B/9B 只是工具，现在只做保底",
    "routes_enabled 实际一直是 false",
    "1.6 还在调研实验阶段，不接生产",
    "1.6 现在只做采集端",
    "1.6 在预演，先不进生产",
    "另一个对话在做 1.6 调研",
    "在当前版本做优化",
    "补三样地基，并行派子代理",
    "L3 要做认知图谱",
    "我刚重启了一下",
    "你说人话",
    "知识库开了没有",
    "1.5 大版本还欠缺什么",
    "DSH 归档是什么意思",
    "现在测试过，好像不太行",
    "现在总结告一段落",
    "conflict_delivery 是什么功能",
]

dist = {}
rows = []
for i, t in enumerate(PROD20, 1):
    r = mn.memory_now(t)
    dist[r["mode"]] = dist.get(r["mode"], 0) + 1
    rows.append((i, t, r["mode"], r["basis"], r["answer"]))
    print("%2d  %-34s %-9s %-9s %s" % (i, t, r["mode"], r["basis"], r["answer"][:60]))

print("\nmode 分布：" + json.dumps(dist, ensure_ascii=False, sort_keys=True))
check("D 总数 20", sum(dist.values()) == 20, str(dist))
check("D 只出现合法 mode", set(dist) <= MODES, str(set(dist) - MODES))
check("D 5 条状态断言全部 answer",
      all(rows[i - 1][2] == "answer" for i in (1, 2, 3, 4, 5)),
      str([(i, rows[i - 1][2]) for i in (1, 2, 3, 4, 5)]))
check("D 20 条里没有误判 execute", dist.get("execute", 0) == 0, str(dist))
check("D 项目定位 2 条 (#6/#7) 是澄清/检索（parser ask 可接受）",
      rows[5][2] in ("clarify", "retrieval") and rows[6][2] in ("clarify", "retrieval"),
      "%s / %s" % (rows[5][2], rows[6][2]))
check("D 计划/事件 7 条落在 log",
      sum(1 for i in (8, 9, 10, 11, 12, 13, 19) if rows[i - 1][2] == "log") == 7,
      str([(i, rows[i - 1][2]) for i in (8, 9, 10, 11, 12, 13, 19)]))

# --------------------------------------------------------------------------
# 汇总
# --------------------------------------------------------------------------
print("\n" + "=" * 78)
failed = [x for x in results if not x[1]]
print("合计 %d 项：通过 %d，失败 %d" % (len(results), len(results) - len(failed), len(failed)))
for name, ok, detail in failed:
    print("  FAIL %s  %s" % (name, detail))
print("=" * 78)
raise SystemExit(1 if failed else 0)
