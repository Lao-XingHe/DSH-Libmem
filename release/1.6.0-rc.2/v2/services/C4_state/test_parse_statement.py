# -*- coding: utf-8 -*-
"""parse_statement.py 两处修复的最小回归（不依赖 pytest）。

用法：
  python test_parse_statement.py      # 退出码 0 = 全过

覆盖：
  A. 长值/否定语境不再误判 confirm（风险 1）
     - 「索引层现在走本地 4B 了」→ unknown/contradict（verified 里有「仅作保底/测试禁用」）
     - 「索引层现在走云端抽取了」→ confirm（头部一致仍要能确认）
     - 「routes_enabled 实际一直是 false」→ confirm（短值/精确匹配路径必须保留）
  B. 主体歧义不靠 verified 唯一化（风险 2）
     - 「9B 模型现在是什么？」→ ambiguous + route=state + candidates≥2（带 label/属性）
     - 「冷记忆现在由 DSH 登记」→ confirm（口语别名命中 冷记忆记录，不再靠 verified 反推）
  C. 公开 API：8 字段不变；candidates 只出现在主体歧义结果里。
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import parse_statement as P  # noqa: E402

API_FIELDS = ("kind", "subject", "attribute", "asserted_value", "route", "verdict", "confidence", "reason")
KINDS = {"state_assertion", "question", "plan", "event", "definition", "opinion", "unknown"}
ROUTES = {"state", "log", "retrieval", "ask"}
VERDICTS = {"confirm", "contradict", "unknown", "ambiguous", "n/a"}

CASES = [
    dict(
        text="索引层现在走本地 4B 了",
        want_verdict={"unknown", "contradict"},
        want_route={"ask", "state"},
        reason_any=("长值", "否定", "人工核"),
        note="verified 值是「云端（本地 4B/9B 仅作保底提炼；测试/正式评估禁用本地模型…）」，"
             "不能把括号里的否定语境当肯定证据",
    ),
    dict(
        text="索引层现在走云端抽取了",
        want_verdict={"confirm"},
        want_route={"state"},
        note="短值 + 头部一致（云端抽取 vs 云端（…））→ 仍是 confirm",
    ),
    dict(
        text="9B 模型现在是什么？",
        want_verdict={"ambiguous"},
        want_route={"state"},
        min_candidates=2,
        note="9B 命中 3 个主体，不硬选；route=state 交 memory_now 决定答+假设/反问",
    ),
    dict(
        text="冷记忆现在由 DSH 登记",
        want_verdict={"confirm"},
        want_route={"state"},
        note="口语别名「冷记忆」→ 冷记忆记录（人工 seed，不再用 verified 反推）",
    ),
    dict(
        text="routes_enabled 实际一直是 false",
        want_verdict={"confirm"},
        want_route={"state"},
        note="短值/精确匹配路径必须保留（value=false，candidate 档）",
    ),
]


def check_case(case):
    """→ (problems, result)。problems 为空即通过。"""
    text = case["text"]
    try:
        res = P.parse(text)
    except Exception as exc:  # noqa: BLE001
        return [f"异常: {type(exc).__name__}: {exc}"], {}

    problems = []
    for f in API_FIELDS:
        if f not in res:
            problems.append(f"缺字段 {f}")
    if res.get("kind") not in KINDS:
        problems.append(f"kind 非法: {res.get('kind')}")
    if res.get("route") not in ROUTES:
        problems.append(f"route 非法: {res.get('route')}")
    if res.get("verdict") not in VERDICTS:
        problems.append(f"verdict 非法: {res.get('verdict')}")
    if not isinstance(res.get("confidence"), (int, float)) or not (0 <= res["confidence"] <= 1):
        problems.append(f"confidence 非法: {res.get('confidence')}")
    if not res.get("reason"):
        problems.append("reason 为空")

    if res.get("verdict") not in case["want_verdict"]:
        problems.append(f"verdict={res.get('verdict')}，期望 {sorted(case['want_verdict'])}")
    if res.get("route") not in case["want_route"]:
        problems.append(f"route={res.get('route')}，期望 {sorted(case['want_route'])}")

    cands = res.get("candidates")
    if res.get("verdict") == "ambiguous":
        if not cands:
            problems.append("ambiguous 但没给 candidates")
        elif not isinstance(cands, list):
            problems.append("candidates 不是列表")
        else:
            if len(cands) > 5:
                problems.append(f"candidates 超过 5 个: {len(cands)}")
            want = case.get("min_candidates", 1)
            if len(cands) < want:
                problems.append(f"candidates={len(cands)}，期望 ≥{want}")
            for c in cands:
                if not c.get("label") or not c.get("attribute"):
                    problems.append(f"候选缺 label/属性: {c}")
                    break
            if res.get("route") != "state":
                problems.append("ambiguous 的 route 必须是 state（交 memory_now 决策）")
    elif cands:
        problems.append("非歧义结果不应带 candidates（8 字段契约）")

    reason_any = case.get("reason_any")
    if reason_any and not any(w in (res.get("reason") or "") for w in reason_any):
        problems.append("reason 里没写“长值/否定语境，需人工核”之类的话: %s" % res.get("reason"))

    return problems, res


def main():
    failures = 0
    print("parse_statement 修复回归：%d 条\n" % len(CASES))
    for i, case in enumerate(CASES, 1):
        problems, res = check_case(case)
        status = "PASS" if not problems else "FAIL"
        if problems:
            failures += 1
        print("[%s] %d. %s" % (status, i, case["text"]))
        print("       kind=%s route=%s verdict=%s conf=%s" % (
            res.get("kind"), res.get("route"), res.get("verdict"), res.get("confidence")))
        if case.get("min_candidates"):
            print("       candidates=%d：%s" % (
                len(res.get("candidates") or []),
                "、".join(c.get("label") or "?" for c in (res.get("candidates") or []))))
        print("       断言：%s" % case["note"])
        for p in problems:
            print("       ! " + p)
        print()
    total = len(CASES)
    print("%s：%d/%d 通过，%d 失败" % ("全部通过" if not failures else "有失败",
                                       total - failures, total, failures))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
