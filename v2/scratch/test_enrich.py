# -*- coding: utf-8 -*-
"""接线验收：memory_search 会不会自己带上 L1/L2，以及贵不贵。"""
import os
import statistics
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
V2 = os.path.dirname(HERE)
sys.path.insert(0, V2)
os.chdir(V2)

from services.C2_mcp_server import libmem_tools as T  # noqa: E402
from services.B8_catalog import collocate  # noqa: E402


def med(xs):
    return statistics.median(xs)


def main():
    print("① collocate 索引缓存前后")
    for i in range(4):
        t0 = time.perf_counter()
        r = collocate("书房OS", limit=0)
        print("   第 %d 次 %6.1f ms  total=%s" % (i + 1, (time.perf_counter() - t0) * 1000, r["total"]))

    print("\n② memory_search 有没有自己接上")
    q = "书房OS 现在是什么状态"
    out = T.memory_search(q, top_k=8)
    enr = out.get("enrichment") or {}
    print("   items:", len(out.get("items") or []))
    print("   enrichment.topic:", json_dump(enr.get("topic")))
    cit = enr.get("citations") or {}
    print("   带引文的结果: %d/%d" % (len(cit), len(out.get("items") or [])))
    for mid, v in list(cit.items())[:3]:
        print("     %s  cites=%d cited_by=%d" % (mid, len(v["cites"]), len(v["cited_by"])))

    print("\n③ 贵不贵：开/关 enrichment 各打 5 次")
    def run(enable):
        from services.B8_catalog import collocate as _c
        old = T._ENRICH_TOPIC_MAX
        if not enable:
            T._ENRICH_TOPIC_MAX = 0          # 关掉主题提示
        xs = []
        try:
            for _ in range(5):
                t0 = time.perf_counter()
                T.memory_search(q, top_k=8)
                xs.append((time.perf_counter() - t0) * 1000)
        finally:
            T._ENRICH_TOPIC_MAX = old
        return xs

    run(True)
    on = run(True)
    off = run(False)
    print("   开：中位 %.1f ms  明细 %s" % (med(on), [round(x) for x in on]))
    print("   关：中位 %.1f ms  明细 %s" % (med(off), [round(x) for x in off]))
    print("   差价：%.1f ms" % (med(on) - med(off)))

    print("\n④ 窄主题（应该给提示） vs 泛词（不该给提示）")
    for qq in ("书房OS 设计", "记忆"):
        o = T.memory_search(qq, top_k=5)
        t = (o.get("enrichment") or {}).get("topic")
        print("   %-10s → %s" % (qq, json_dump(t)))


def json_dump(v):
    import json
    return json.dumps(v, ensure_ascii=False) if v else "无"


if __name__ == "__main__":
    main()
