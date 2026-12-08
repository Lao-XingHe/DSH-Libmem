# -*- coding: utf-8 -*-
"""词法并集候选池的单元测试（`features.lexical_union` / `LIBMEM_LEX_UNION`，默认关）。

只测**不碰数据库**的部分：开关默认值/优先级、合并规则（去重保序）、
两路 fail-open、接线参数默认值。真检索的逐字对照与 44 题读数在
`test/eval-lexical-union.py`（要沙箱库 + 重排服务）。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "v2"))
sys.stdout.reconfigure(encoding="utf-8")

import services.B3_header_engine as b3  # noqa: E402
from services.B4_dual_gate_retrieval import retrieval as R  # noqa: E402
from services.shared import features  # noqa: E402

checks = []


def check(ok, name, detail=""):
    checks.append((ok, name))
    print(("✅ " if ok else "❌ ") + name + (("  " + str(detail)) if detail else ""))


def main() -> int:
    saved_env = os.environ.pop("LIBMEM_LEX_UNION", None)
    features.reset_cache()
    try:
        # ---------- 1. 默认关 + 登记 ----------
        check("lexical_union" in features.DEFAULTS, "开关已登记进 features.DEFAULTS")
        check(features.enabled("lexical_union") is False,
              "默认关：features.lexical_union=False")
        check(R.lex_union_enabled() is False, "lex_union_enabled() 听环境/配置 = False")
        check(R.lex_union_enabled(True) is True and R.lex_union_enabled(False) is False,
              "显式参数优先（True/False 都不读环境/配置）")

        # ---------- 2. 环境变量优先级 ----------
        os.environ["LIBMEM_LEX_UNION"] = "1"
        check(R.lex_union_enabled() is True, "LIBMEM_LEX_UNION=1 → 开")
        check(R.lex_union_enabled(False) is False, "显式 False 压过环境变量（A/B 用）")
        os.environ["LIBMEM_LEX_UNION"] = "false"
        check(R.lex_union_enabled() is False, "LIBMEM_LEX_UNION=false → 关（可立即回退）")
        os.environ["LIBMEM_LEX_UNION"] = "yes_please"
        check(R.lex_union_enabled() is False,
              "不认识的环境值不认（静默落到配置层，不因笔误误开）")
        os.environ.pop("LIBMEM_LEX_UNION", None)

        # ---------- 3. 合并规则：S 原名次在前、R 独有按原序、去重保序 ----------
        check(R.merge_lexical_union(["a", "b", "c"], ["c", "d", "a", "e"]) ==
              ["a", "b", "c", "d", "e"], "S 在前、R 独有追加、重复取先出现位置")
        check(R.merge_lexical_union(["a", "b"], ["a", "b"]) == ["a", "b"],
              "R 全被 S 覆盖 → 结果 = S（只加不减）")
        check(R.merge_lexical_union([], ["r1", "r2"]) == ["r1", "r2"],
              "S 空 → 结果 = R（原文路兜底）")
        check(R.merge_lexical_union(["s1"], []) == ["s1"], "R 空 → 结果 = S")
        check(R.merge_lexical_union(None, None) == [], "None/None → 空表（不抛错）")
        check(R.merge_lexical_union([None, "a", ""], ["b", None]) == ["a", "b"],
              "空 id 被丢弃（索引异常的防御）")

        # ---------- 4. 两路 fail-open ----------
        calls = {}

        def fake_fts(q, k=200, **kw):
            calls["fts"] = (q, k, kw)
            return ["s1", "s2", "s3"]

        def fake_raw(q, k=200, **kw):
            calls["raw"] = (q, k, kw)
            return ["s3", "r1", "r2"]

        orig = (b3.fts_search, b3.raw_search, b3.raw_available)
        b3.fts_search, b3.raw_search, b3.raw_available = fake_fts, fake_raw, (lambda: True)
        try:
            info = {}
            got = R.lexical_union_ids("查询", k=7, filters={"layer": "hot"}, info=info)
            check(got == ["s1", "s2", "s3", "r1", "r2"], "并集 = S 全部 + R 独有", got)
            check(calls["fts"][1] == 7 and calls["raw"][1] == 7,
                  "两路都按同一个 k 取（不是总共 k 条）", (calls["fts"][1], calls["raw"][1]))
            check(calls["fts"][2] == {"layer": "hot"} and calls["raw"][2] == {"layer": "hot"},
                  "显式过滤原样传给两路（过滤契约只有一处实现）", calls["fts"][2])
            check(info.get("lex_union") == {"n_s": 3, "n_r": 3, "n_merged": 5,
                                            "n_raw_only": 2},
                  "诊断块：n_s/n_r/n_merged/n_raw_only", info.get("lex_union"))

            # 摘要路抛错 → 只交原文路
            def boom(q, k=200, **kw):
                raise RuntimeError("fts 坏了")

            b3.fts_search = boom
            info = {}
            check(R.lexical_union_ids("q", k=5, info=info) == ["s3", "r1", "r2"],
                  "摘要路抛错 → fail-open 交原文路", info.get("lex_union"))
            check("summary" in (info.get("lex_union") or {}).get("errors", {}),
                  "错误被记进诊断（不是静默吞掉）", info.get("lex_union"))

            # 原文路抛错 → 只交摘要路
            b3.fts_search, b3.raw_search = fake_fts, boom
            info = {}
            check(R.lexical_union_ids("q", k=5, info=info) == ["s1", "s2", "s3"],
                  "原文路抛错 → fail-open 交摘要路", info.get("lex_union"))

            # 原文表不可用 → 只交摘要路，并写明原因
            b3.raw_search, b3.raw_available = fake_raw, (lambda: False)
            info = {}
            check(R.lexical_union_ids("q", k=5, info=info) == ["s1", "s2", "s3"],
                  "原文表不可用 → 只交摘要路（与旧路径一致）", info.get("lex_union"))
            check((info.get("lex_union") or {}).get("errors", {}).get("raw") ==
                  "raw_unavailable", "原因写进诊断", info.get("lex_union"))
        finally:
            b3.fts_search, b3.raw_search, b3.raw_available = orig

        # ---------- 5. 接线：默认参数必须是不生效 ----------
        check((R.build_candidates_from_routes.__kwdefaults__ or {}).get("lex_union") is False,
              "build_candidates_from_routes 的 lex_union 默认 False")
        check("lexical_union" in R.retrieve.__code__.co_varnames,
              "retrieve 接受 lexical_union 参数")
        check(R.pick_lexical.__doc__ and "lexical_union_ids" in R.pick_lexical.__doc__,
              "pick_lexical 文档写明并集不经过它（单一函数表达不了两张表）")
    finally:
        if saved_env is not None:
            os.environ["LIBMEM_LEX_UNION"] = saved_env
        else:
            os.environ.pop("LIBMEM_LEX_UNION", None)
        features.reset_cache()

    print(f"\n词法并集：{sum(1 for ok, _ in checks if ok)}/{len(checks)} 条断言通过")
    return 0 if all(ok for ok, _ in checks) else 1


if __name__ == "__main__":
    sys.exit(main())
