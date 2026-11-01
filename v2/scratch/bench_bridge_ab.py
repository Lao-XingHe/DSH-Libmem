# -*- coding: utf-8 -*-
"""A/B：新旧两份代码在同一条真实链路（HTTP 桥 → call_tool → MAP → B4）上的往返。

8768 = 插件正在跑的那份（旧代码，进程已加载）
8799 = 我刚起的副本（新代码）
交替打，避免机器状态漂移只影响一边。
"""
import json
import statistics
import sys
import time
import urllib.request

QUERY = "如果我想优化的话，就是优化第二次、第三次的那个检索，这个检索能不能优化？"


def call(port, rounds=8):
    body = json.dumps({"name": "memory_search",
                       "args": {"query": QUERY, "top_k": 8}}).encode("utf-8")
    url = "http://127.0.0.1:%d/tool" % port
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def timed(port):
    body = json.dumps({"name": "memory_search",
                       "args": {"query": QUERY, "top_k": 8}}).encode("utf-8")
    req = urllib.request.Request("http://127.0.0.1:%d/tool" % port, data=body,
                                 headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=30) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    return (time.perf_counter() - t0) * 1000, payload.get("elapsedMs")


def main():
    for port in (8768, 8799):          # 预热
        call(port, 1)

    old, new = [], []
    for _ in range(6):
        old.append(timed(8768))
        new.append(timed(8799))

    for label, rows in (("旧 (8768)", old), ("新 (8799)", new)):
        rtt = statistics.median([r[0] for r in rows])
        inner = statistics.median([r[1] for r in rows])
        print("%-10s  RTT 中位 %7.1f ms   桥内 %7.1f ms   RTT 明细 %s"
              % (label, rtt, inner, [round(r[0], 1) for r in rows]))

    d = statistics.median([r[0] for r in old]) - statistics.median([r[0] for r in new])
    print("\n净省 %.1f ms（%.0f%%）" % (d, d / statistics.median([r[0] for r in old]) * 100))


if __name__ == "__main__":
    main()
