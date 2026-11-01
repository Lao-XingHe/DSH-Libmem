# -*- coding: utf-8 -*-
"""沿真实链路量：DSH → HTTP 桥 → call_tool → B6 MAP → B4 retrieve。

对比 in-process 的 retrieve() 耗时，差额就是「检索之外」的开销
（MAP 信封、热度升温写库、B7 审计落盘、JSON 序列化、HTTP 往返）。
"""
import json
import statistics
import sys
import time
import urllib.request

BASE = "http://127.0.0.1:8768/tool"
QUERY = "如果我想优化的话，就是优化第二次、第三次的那个检索，这个检索能不能优化？"


def call(args, timeout=30):
    body = json.dumps({"name": "memory_search", "args": args}).encode("utf-8")
    req = urllib.request.Request(BASE, data=body,
                                 headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    return (time.perf_counter() - t0) * 1000, payload


def main():
    rounds = int(sys.argv[1]) if len(sys.argv) > 1 else 5
    call({"query": "预热", "top_k": 3})          # 预热一次，丢掉
    rtts, tool_ms = [], []
    for i in range(rounds):
        rtt, payload = call({"query": QUERY, "top_k": 8})
        inner = payload.get("elapsedMs")
        rtts.append(rtt)
        tool_ms.append(inner)
        print(f"#{i + 1}  RTT {rtt:7.1f} ms   bridge内部 {inner} ms   "
              f"网络+序列化 {rtt - (inner or 0):6.1f} ms")
    print(f"\nRTT 中位 {statistics.median(rtts):.1f} ms"
          f"   最差 {max(rtts):.1f} ms   最好 {min(rtts):.1f} ms")


if __name__ == "__main__":
    main()
