# -*- coding: utf-8 -*-
"""决定"能不能优化"的两组实验。

A. 重排服务并发扫描：拆多路并发请求，看 llama.cpp 到底有没有并行吃 batch。
B. 池子扫描：rerank_pool ∈ {10,15,20,30,50}，比较 top-8 交付是否变化 + 耗时。
   目的：判断"把池子从 30 降到 15"是省时间还是改结果。
"""
import json
import os
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
V2 = os.path.dirname(HERE)
sys.path.insert(0, V2)
os.chdir(V2)

import requests  # noqa: E402

from services.B4_dual_gate_retrieval import retrieval as R  # noqa: E402
from services.shared.config import loader  # noqa: E402

CFG = (loader.get_config() or {}).get("retrieval", {}) or {}
BASE = str(CFG.get("rerank_base") or "http://127.0.0.1:18098").rstrip("/")
MODEL = str(CFG.get("rerank_model") or "bge-reranker-v2-m3")
Q0 = "如果我想优化的话，就是优化第二次、第三次的那个检索，这个检索能不能优化？"

QUERIES = [
    Q0,
    "最深刻的记忆 最难忘 印象最深",
    "为什么开始做这个项目 初衷",
    "记忆插件的架构是怎么设计的",
    "LoCoMo 的分数是多少",
    "书房OS 的代码丢了怎么恢复",
    "上次改 README 改了什么",
    "重排和融合哪个更重要",
]


def post(docs):
    t0 = time.perf_counter()
    r = requests.post(f"{BASE}/v1/rerank",
                      json={"model": MODEL, "query": Q0, "documents": docs}, timeout=30)
    r.raise_for_status()
    return (time.perf_counter() - t0) * 1000


def part_a(docs):
    print("=== A. 重排服务并发（30 条，总工作量不变）===")
    for k in (1, 2, 3, 5, 10):
        chunks = [docs[i::k] for i in range(k)]
        chunks = [c for c in chunks if c]

        def run():
            t0 = time.perf_counter()
            with ThreadPoolExecutor(max_workers=k) as ex:
                list(ex.map(post, chunks))
            return (time.perf_counter() - t0) * 1000
        run()
        xs = [run() for _ in range(4)]
        print(f"拆 {k:2d} 路并发  中位 {statistics.median(xs):7.1f} ms   "
              f"(每路约 {len(chunks[0])} 篇)")


def part_b():
    print("\n=== B. 池子扫描：top-8 会不会变 ===")
    base = None
    for pool in (50, 30, 20, 15, 10):
        xs, sets = [], []
        for q in QUERIES:
            ts = []
            for _ in range(3):
                t0 = time.perf_counter()
                res = R.retrieve(q, max_items=8, apply_heat=False, rerank_pool=pool,
                                 route_fuse=True)
                ts.append((time.perf_counter() - t0) * 1000)
            xs.append(statistics.median(ts))
            sets.append([it.get("memory_id") for it in res["items"]])
        if pool == 50:
            base = sets
        same = sum(1 for a, b in zip(base, sets) if a == b)
        overlap = statistics.mean(
            len(set(a) & set(b)) / max(1, len(set(b))) for a, b in zip(base, sets))
        print(f"pool={pool:2d}  中位耗时 {statistics.median(xs):6.1f} ms   "
              f"与 pool=50 完全同序 {same}/{len(QUERIES)} 题   "
              f"top-8 重合 {overlap * 100:5.1f}%")
    return base


def main():
    R.retrieve("预热", max_items=5, apply_heat=False)
    res = R.retrieve(Q0, max_items=30, apply_heat=False, rerank_enabled=False,
                     route_fuse=False)
    docs = R._rerank_docs(res["items"], "auto")
    part_a(docs)
    part_b()


if __name__ == "__main__":
    main()
