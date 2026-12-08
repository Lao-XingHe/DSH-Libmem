# -*- coding: utf-8 -*-
"""B2 融合修复的单元测试（默认关 + 开时名次加分 + 配额截断）。"""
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
    check(features.enabled("retrieval_b2") is False, "默认关：features.retrieval_b2=False")
    check(R.b2_enabled(False) is False and R.b2_enabled(True) is True, "显式参数优先")

    check(R._b2_quota_lists([[1, 2, 3], [4], []], quota=2) == [[1, 2], [4]],
          "配额截断：保留前 quota 条、空表丢弃")

    # phase2_rank：同分下 fuse_weight 决定顺序；0 = 旧行为
    R._embed_text = lambda text, use_cache=True: [1.0, 0.0]  # 所有候选同 sim
    cands = [{"memory_id": "a", "summary": "x", "heat": 0, "count": 0},
             {"memory_id": "b", "summary": "y", "heat": 0, "count": 0}]
    base = R.phase2_rank("q", [dict(c) for c in cands], top_k=2, recency={})
    boosted = R.phase2_rank("q", [dict(c) for c in cands], top_k=2, recency={}, fuse_weight=0.1)
    check([x["memory_id"] for x in base] == ["a", "b"], "fuse_weight=0：保持输入顺序（旧行为）")
    check([x["memory_id"] for x in boosted] == ["a", "b"] and boosted[0]["_score"] > base[0]["_score"],
          "fuse_weight>0：首名加分、名次不变", boosted[0].get("_score"))

    check("retrieval_b2" in R.retrieve.__code__.co_varnames, "retrieve 接受 retrieval_b2 参数")
    check("b2" in R.build_candidates_from_routes.__code__.co_varnames, "build_candidates_from_routes 接受 b2")

    print(f"\nB2 接入：{sum(1 for ok, _ in checks if ok)}/{len(checks)} 条断言通过")
    return 0 if all(ok for ok, _ in checks) else 1


if __name__ == "__main__":
    sys.exit(main())
