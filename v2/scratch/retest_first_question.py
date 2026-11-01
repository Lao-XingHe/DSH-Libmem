# -*- coding: utf-8 -*-
"""复测：本轮对话第一句「最深刻的记忆是什么」现在要多久。

走真实链路（HTTP 桥 → call_tool → B6 MAP → B4 retrieve），
时间口径与第一次测的完全一致：RTT（我这边看到的总耗时）+ 桥内耗时。
"""
import json
import statistics
import sys
import time
import urllib.request

URL = "http://127.0.0.1:8768/tool"

QUERIES = {
    "原话（第一轮完整问句）":
        "我要测一下我的记忆系统的速度。你帮我回忆一下最深刻的记忆是什么，"
        "然后告诉我回想这个记忆花了多长时间，看一下检索和回答的速度怎么样。",
    "精简版": "最深刻的记忆是什么",
}


def call(query, rounds=5):
    body = json.dumps({"name": "memory_search",
                       "args": {"query": query, "top_k": 8}}).encode("utf-8")
    rows = []
    for _ in range(rounds):
        req = urllib.request.Request(URL, data=body,
                                     headers={"Content-Type": "application/json"})
        t0 = time.perf_counter()
        with urllib.request.urlopen(req, timeout=60) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        rows.append(((time.perf_counter() - t0) * 1000,
                     payload.get("elapsedMs"),
                     payload.get("result", {}).get("items")))
    return rows


def main():
    for label, q in QUERIES.items():
        call(q, 1)                      # 预热，丢弃
        rows = call(q, 5)
        rtt = [r[0] for r in rows]
        inner = [r[1] for r in rows]
        items = rows[-1][2] or []
        print("%s\n  RTT   中位 %6.1f ms  min %6.1f  max %6.1f   明细 %s"
              % (label, statistics.median(rtt), min(rtt), max(rtt),
                 [round(x, 1) for x in rtt]))
        print("  桥内  中位 %6.1f ms   返回 %d 条" % (statistics.median(inner), len(items)))
        for it in items[:3]:
            print("    - %s  %s" % (it.get("memory_id"),
                                    (it.get("summary") or "")[:46]))
        print()


if __name__ == "__main__":
    main()
