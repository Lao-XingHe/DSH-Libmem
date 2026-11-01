# -*- coding: utf-8 -*-
"""「找最深刻那条」到底要搜几轮？

目标条目 3f430a11d798（2026-05-13 代码丢失 → 从冷记忆恢复书房OS）。
逐条问句各搜一次，看目标出现在第几名、耗时多少。
走真实链路（8768），口径与前面一致。
"""
import json
import time
import urllib.request

URL = "http://127.0.0.1:8768/tool"
TARGET = "3f430a11d798"

QUERIES = [
    "最深刻的记忆是什么",
    "最深刻的记忆 最难忘 印象最深 重要时刻",
    "代码丢了 忘记保存 全部重写 从冷记忆恢复",
    "书房OS 代码全丢了 是怎么重写起来的",
    "上次东西没保存 一切化为乌有",
]


def search(query, top_k=8):
    body = json.dumps({"name": "memory_search",
                       "args": {"query": query, "top_k": top_k}}).encode("utf-8")
    req = urllib.request.Request(URL, data=body,
                                 headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=60) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    ms = (time.perf_counter() - t0) * 1000
    items = payload.get("result", {}).get("items") or []
    return ms, [it.get("memory_id") for it in items], items


def main():
    search("预热")                       # 预热一次
    for q in QUERIES:
        ms, ids, items = search(q)
        rank = ids.index(TARGET) + 1 if TARGET in ids else None
        print("%-34s %6.1f ms  目标排名 %s  top3=%s"
              % (q, ms, ("第 %d 名" % rank) if rank else "未进前 8", ids[:3]))
        for it in items[:2]:
            print("      %s  %s" % (it.get("memory_id"), (it.get("summary") or "")[:40]))


if __name__ == "__main__":
    main()
