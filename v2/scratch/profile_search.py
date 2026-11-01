# -*- coding: utf-8 -*-
"""B4 检索路径分段计时（只读，不写审计、不升温）。

用途：回答"第二次、第三次那种 350-600ms 的热检索，时间到底花在哪一环"。
用法：cd v2 && python scratch/profile_search.py [轮数]
"""
import os
import sys
import time
import json

HERE = os.path.dirname(os.path.abspath(__file__))
V2 = os.path.dirname(HERE)
sys.path.insert(0, V2)
os.chdir(V2)

from services.B4_dual_gate_retrieval import retrieval as R  # noqa: E402

TIMINGS: dict[str, list[float]] = {}
ORDER: list[str] = []

STAGES = [
    "phase1_filter", "_embed_candidates", "query_time_window", "recency_scores",
    "phase2_rank", "fuse_routes", "rerank_top", "dedupe_near", "budget_clip",
    "expand_hits", "_apply_retrieval_heat",
]


def _wrap(name, fn):
    def inner(*a, **k):
        t = time.perf_counter()
        try:
            return fn(*a, **k)
        finally:
            TIMINGS.setdefault(name, []).append((time.perf_counter() - t) * 1000)
    return inner


for _n in STAGES:
    if hasattr(R, _n):
        setattr(R, _n, _wrap(_n, getattr(R, _n)))
        ORDER.append(_n)


QUERIES = [
    "如果我想优化的话，就是优化第二次、第三次的那个检索，这个检索能不能优化？",
    "最深刻的记忆 最难忘 印象最深 重要时刻",
    "为什么开始做这个项目 初衷 起点",
    "记忆插件的架构是怎么设计的",
]


def med(xs):
    xs = sorted(xs)
    n = len(xs)
    return xs[n // 2] if n else 0.0


def run(query, rounds):
    rows = []
    for _ in range(rounds):
        TIMINGS.clear()
        t0 = time.perf_counter()
        res = R.retrieve(query, max_items=8, apply_heat=False)
        total = (time.perf_counter() - t0) * 1000
        row = {"total": total, "report": res.get("elapsed_ms")}
        for name in ORDER:
            row[name] = med(TIMINGS.get(name, [0.0]))
        rows.append(row)
    return rows


def main():
    rounds = int(sys.argv[1]) if len(sys.argv) > 1 else 4
    # 预热：让 jieba / sqlite pager / llama 侧连接都到稳态
    for _ in range(2):
        R.retrieve("预热 记忆检索", max_items=5, apply_heat=False)

    per_query = {}
    for q in QUERIES:
        rows = run(q, rounds)
        # 第一轮仍是冷缓存，统计用后 (rounds-1) 轮
        warm = rows[1:] or rows
        per_query[q] = {
            "total": med([r["total"] for r in warm]),
            "report": med([r["report"] for r in warm]),
            "stages": {n: med([r[n] for r in warm]) for n in ORDER},
            "raw_total": [round(r["total"], 1) for r in rows],
        }

    print(json.dumps(per_query, ensure_ascii=False, indent=2))

    # 汇总：各环占比（按所有题的中位数）
    print("\n=== 汇总（热态中位） ===")
    agg = {n: med([per_query[q]["stages"][n] for q in QUERIES]) for n in ORDER}
    tot = med([per_query[q]["total"] for q in QUERIES])
    covered = sum(agg.values())
    for n in ORDER:
        print(f"{n:24s} {agg[n]:8.1f} ms  {agg[n] / tot * 100:5.1f}%")
    print(f"{'（未被计入的开销）':20s} {tot - covered:8.1f} ms  {(tot - covered) / tot * 100:5.1f}%")
    print(f"{'端到端合计':20s} {tot:8.1f} ms")


if __name__ == "__main__":
    main()
