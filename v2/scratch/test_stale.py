# -*- coding: utf-8 -*-
"""诊断：这套系统分不分得清「现在是多少」和「曾经是多少」。

挑几个历史上变化过的量（库条数、重排池、版本号），
同一个问题搜一次，把返回条目按日期排开 —— 看新的和旧的会不会并列出现。
"""
import json
import urllib.request

URL = "http://127.0.0.1:8768/tool"

CASES = [
    "记忆库现在有多少条记忆",
    "重排池 rerank_pool 设成多少",
    "插件版本号是多少",
]


def search(q, k=8):
    body = json.dumps({"name": "memory_search",
                       "args": {"query": q, "top_k": k}}).encode("utf-8")
    req = urllib.request.Request(URL, data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))["result"]["items"]


for q in CASES:
    print("=" * 70)
    print("Q:", q)
    for i, it in enumerate(search(q), 1):
        d = (it.get("header") or {}).get("source_date", "?")
        print("  %d. [%s] %s" % (i, d, (it.get("summary") or "")[:56]))
