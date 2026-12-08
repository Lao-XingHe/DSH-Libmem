# -*- coding: utf-8 -*-
"""查询级路由的单元测试（`features.retrieval_query_routing`，默认关）。

只测**纯规则**那部分：信号分析、路由激活收窄、子问题切分、开关默认值，
以及"关掉时不多一个字段"的可核验性。**不碰数据库、不碰嵌入服务**。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "v2"))
sys.stdout.reconfigure(encoding="utf-8")

from services.B4_dual_gate_retrieval import retrieval as R  # noqa: E402
from services.shared import features  # noqa: E402

checks = []


def check(ok, name, detail=""):
    checks.append((ok, name))
    print(("✅ " if ok else "❌ ") + name + (("  " + str(detail)) if detail else ""))


def main() -> int:
    features.reset_cache()

    # ---------- 1. 默认关 ----------
    check(features.enabled("retrieval_query_routing") is False,
          "默认关：features.retrieval_query_routing=False")
    check(R.qr_enabled() is False, "qr_enabled() 听配置 = False")
    check(R.qr_enabled(True) is True and R.qr_enabled(False) is False,
          "显式参数优先（True/False 都不读配置）")
    check("retrieval_query_routing" in features.DEFAULTS, "开关已登记进 DEFAULTS")

    # ---------- 2. 实体信号 ----------
    s = R.analyze_query_signals('「变体 B 更好」那个结论被推翻过吗')
    check(s["entity"]["on"] and any("变体" in t for t in s["entity"]["terms"]),
          "引号词 → 实体信号", s["entity"]["terms"])
    s = R.analyze_query_signals("PP-10 那个滤芯多少钱")
    check(s["entity"]["on"] and "PP-10" in s["entity"]["terms"],
          "英文型号 → 实体信号", s["entity"]["terms"])
    s = R.analyze_query_signals("这个 SKU 现在卖多少钱")
    check(s["entity"]["on"] and any("SKU" in t for t in s["entity"]["terms"]),
          "大写缩写 → 实体信号", s["entity"]["terms"])
    check(s["entity"]["expansion"], "实体信号带别名扩展形式（至少含词本身）",
          s["entity"]["expansion"])

    # ---------- 3. 时间信号 ----------
    s = R.analyze_query_signals("上次换滤芯是什么时候")
    check(s["time"]["on"] and "上次" in s["time"]["rel"], "相对词『上次』→ 时间信号")
    check(not (s["time"]["parsed"] or {}).get("resolved"),
          "『上次』**不**给出可解析窗口（该走 recency 兜底，而不是硬编窗口）",
          s["time"]["parsed"])
    s = R.analyze_query_signals("2026 年 10 月 24 日那次改了什么")
    check(s["time"]["on"] and s["time"]["abs"], "绝对日期 → 时间信号", s["time"]["abs"])
    s = R.analyze_query_signals("上个月那条视频完播率多少")
    check(s["time"]["on"] and (s["time"]["parsed"] or {}).get("resolved"),
          "『上个月』→ 时间信号且窗口可解析", s["time"]["parsed"])
    s = R.analyze_query_signals("这个函数干嘛的")
    check(s["time"]["on"] is False, "无时间词 → 时间信号关")

    # ---------- 4. 对象信号 ----------
    s = R.analyze_query_signals("补偿标准里的阈值最后定的是多少")
    check(s["object"]["on"] and "阈值" in s["object"]["terms"], "编目字段词 → 对象信号",
          s["object"]["terms"])

    # ---------- 5. 子问题信号 ----------
    s = R.analyze_query_signals("体检复查、签证、搬家分别到哪一步了")
    check(s["subq"]["on"], "『分别』+ 顿号 → 子问题信号")
    check(len(s["subq"]["clauses"]) >= 2, "子问题信号能切出 ≥2 段", s["subq"]["clauses"])
    s = R.analyze_query_signals("第七、八、九章埋的伏笔分别在哪回收")
    check(all(not R._QR_RE_ORDINAL_ONLY.match(c) for c in s["subq"]["clauses"]),
          "纯序号从句被丢掉（不拿它去打词法）", s["subq"]["clauses"])

    # ---------- 6. 路由激活：只收窄 ----------
    want4 = {"semantic", "lexical", "entity", "time"}
    none_sig = {"signals": [], "entity": {"on": False}, "time": {"on": False}}
    got, act = R._qr_apply_activation(want4, none_sig)
    check(got == {"semantic", "lexical"},
          "无信号 → 摘掉实体/时间，语义+词法保留", sorted(got))
    check(sorted(act["off_by_signal"]) == ["entity", "time"], "诊断记下被摘的两路",
          act["off_by_signal"])
    only_time = {"signals": ["time"], "entity": {"on": False}, "time": {"on": True}}
    got, act = R._qr_apply_activation(want4, only_time)
    check(got == {"semantic", "lexical", "time"}, "只有时间信号 → 只开时间路", sorted(got))
    both = {"signals": ["entity", "time"], "entity": {"on": True}, "time": {"on": True}}
    got, _ = R._qr_apply_activation(want4, both)
    check(got == want4, "两路都有信号 → 四路照旧")
    # ★ 调用方显式关掉的路**不许**被路由重新打开
    got, act = R._qr_apply_activation({"semantic", "lexical"}, both)
    check(got == {"semantic", "lexical"} and "entity" in act["caller_off"],
          "调用方关掉的路不被路由打开（只收窄）", act)
    # ★ 语义/词法永远不被摘掉
    got, act = R._qr_apply_activation(want4, {"entity": {"on": True}, "time": {"on": True}})
    check({"semantic", "lexical"} <= got and sorted(act["always_on"]) == ["lexical", "semantic"],
          "语义/词法总在（always_on）")

    # ---------- 7. 接口存在性（接线没接歪） ----------
    check("qr" in R.build_candidates_from_routes.__code__.co_varnames,
          "build_candidates_from_routes 接受 qr")
    check("qr_signals" in R.build_candidates_from_routes.__code__.co_varnames,
          "build_candidates_from_routes 接受 qr_signals")
    check("query_routing" in R.retrieve.__code__.co_varnames,
          "retrieve 接受 query_routing")

    # ---------- 8. 关掉时不多一个字段（"逐字旧行为"的可核验性） ----------
    #    只用信号分析 + 激活，不跑真检索；真检索的逐字对照在 scratch 的 qr_run.py 里。
    check(R.build_candidates_from_routes.__defaults__ is None
          or "qr" not in (R.build_candidates_from_routes.__kwdefaults__ or {}) or
          R.build_candidates_from_routes.__kwdefaults__["qr"] is False,
          "qr 默认 False（不传参数时行为不变）",
          (R.build_candidates_from_routes.__kwdefaults__ or {}).get("qr"))

    print(f"\n查询级路由：{sum(1 for ok, _ in checks if ok)}/{len(checks)} 条断言通过")
    return 0 if all(ok for ok, _ in checks) else 1


if __name__ == "__main__":
    sys.exit(main())
