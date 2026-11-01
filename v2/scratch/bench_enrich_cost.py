# -*- coding: utf-8 -*-
"""精确量 _enrich_search 自身的开销（不含检索）。"""
import os
import statistics
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
V2 = os.path.dirname(HERE)
sys.path.insert(0, V2)
os.chdir(V2)

from services.C2_mcp_server import libmem_tools as T  # noqa: E402

Q = "书房OS 现在是什么状态"


def main():
    base = T.memory_search(Q, top_k=8)          # 预热（含缓存构建）
    out0 = {k: v for k, v in base.items() if k != "enrichment"}

    def run_once():
        import copy
        out = copy.deepcopy(out0)
        t0 = time.perf_counter()
        T._enrich_search(out, 8)
        return (time.perf_counter() - t0) * 1000, bool(out.get("enrichment"))

    xs = [run_once() for _ in range(10)]
    print("冷（每次清缓存）：中位 %.1f ms" % statistics.median([x[0] for x in xs]))

    T._TOPIC_CACHE.clear()
    run_once()                                   # 让主题缓存建起来
    xs2 = [run_once() for _ in range(10)]
    print("热（主题缓存命中）：中位 %.1f ms" % statistics.median([x[0] for x in xs2]))
    print("是否稳定给出 enrichment:", all(x[1] for x in xs2))

    # 端到端对比：连打 10 次取中位
    def end_to_end(enrich):
        old = T._ENRICH_TOPIC_MAX
        T._ENRICH_TOPIC_MAX = old if enrich else 0
        try:
            xs = []
            for _ in range(10):
                t0 = time.perf_counter()
                T.memory_search(Q, top_k=8)
                xs.append((time.perf_counter() - t0) * 1000)
            return xs
        finally:
            T._ENRICH_TOPIC_MAX = old

    on = end_to_end(True)
    off = end_to_end(False)
    print("\n端到端 开：中位 %.1f ms" % statistics.median(on))
    print("端到端 关：中位 %.1f ms" % statistics.median(off))
    print("净增：%.1f ms（%.1f%%）"
          % (statistics.median(on) - statistics.median(off),
             (statistics.median(on) / statistics.median(off) - 1) * 100))


if __name__ == "__main__":
    main()
