# -*- coding: utf-8 -*-
"""重排这一环的耗时曲线：条数 / 单篇长度 / 分批数 / 并发。

只调 llama.cpp 的 /v1/rerank（18098），不碰库、不升温。
用法：cd v2 && python scratch/bench_rerank.py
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
QUERY = "如果我想优化的话，就是优化第二次、第三次的那个检索，这个检索能不能优化？"


def post(docs, timeout=20):
    t0 = time.perf_counter()
    r = requests.post(f"{BASE}/v1/rerank",
                      json={"model": MODEL, "query": QUERY, "documents": docs},
                      timeout=timeout)
    r.raise_for_status()
    return (time.perf_counter() - t0) * 1000, r.json()


def bench(label, fn, rounds=5):
    fn()  # 预热
    xs = [fn() for _ in range(rounds)]
    m = statistics.median(xs)
    print(f"{label:44s} 中位 {m:7.1f} ms   min {min(xs):7.1f}   max {max(xs):7.1f}")
    return m


def main():
    res = R.retrieve(QUERY, max_items=30, apply_heat=False, rerank_enabled=False,
                     route_fuse=False)
    head = res["items"]
    docs_full = R._rerank_docs(head, "auto")
    lens = [len(d) for d in docs_full]
    print(f"池 {len(docs_full)} 条；单篇长度 中位 {statistics.median(lens):.0f} "
          f"最长 {max(lens)} 最小 {min(lens)} 总计 {sum(lens)} 字符")
    print(f"当前分批上限 {R._RERANK_BATCH_CHARS} 字符 → "
          f"实际批数 {len(R._rerank_batches(docs_full)) if hasattr(R, '_rerank_batches') else '?'}\n")

    print("=== A. 条数（不截断，超 8000 字符就分多批，与线上同构）===")
    for n in (10, 20, 30):
        bench(f"pool={n}  {sum(lens[:n])} 字符", lambda n=n: _timed(R, QUERY, docs_full[:n]))

    print("\n=== B. 单篇截断（同 30 条）===")
    for cap in (1024, 512, 256, 128):
        cut = [d[:cap] for d in docs_full]
        bench(f"cap={cap}  {sum(len(d) for d in cut)} 字符",
              lambda cut=cut: _timed(R, QUERY, cut))

    print("\n=== C. 单请求 vs 拆两批串行 vs 拆两批并发（30 条）===")
    half = [docs_full[:15], docs_full[15:]]
    bench("一次发 30 条（无视 8000 上限）",
          lambda: post(docs_full)[0])

    def seq():
        t0 = time.perf_counter()
        post(half[0])
        post(half[1])
        return (time.perf_counter() - t0) * 1000
    bench("拆两批 · 串行", seq)

    def par():
        t0 = time.perf_counter()
        with ThreadPoolExecutor(max_workers=2) as ex:
            list(ex.map(lambda c: post(c)[0], half))
        return (time.perf_counter() - t0) * 1000
    bench("拆两批 · 并发2", par)

    print("\n=== D. 1 篇的固定开销（HTTP + tokenize 底座）===")
    bench("单篇 20 字符", lambda: post([docs_full[0][:20]])[0])


def _timed(mod, query, docs):
    t0 = time.perf_counter()
    mod._rerank_scores(query, docs)
    return (time.perf_counter() - t0) * 1000


if __name__ == "__main__":
    main()
