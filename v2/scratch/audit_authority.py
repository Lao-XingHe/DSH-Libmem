# -*- coding: utf-8 -*-
"""权威控制体检：库里到底有多少"同一样东西的不同写法"。只读。

图书馆叫这个 authority control（规范控制）—— 把同一个实体在目录里收敛到
一条**规范款目**，其余写法挂成"见/参见"。RAG 里没有这个概念：
向量相似度会让两条写法不同的记录各自去匹配查询，谁也不认谁。
"""
import collections
import json
import os
import re
import sqlite3

V2 = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
c = sqlite3.connect(os.path.join(V2, "data", "index", "header.db"))

ents = collections.Counter()
raw_of = collections.defaultdict(collections.Counter)

for (raw,) in c.execute("SELECT core_entities FROM memories"):
    try:
        lst = json.loads(raw or "[]")
    except Exception:
        continue
    for e in lst:
        if not isinstance(e, str):
            continue
        e = e.strip()
        if len(e) < 2:
            continue
        ents[e] += 1
        # 规范键：去空白、去分隔符、统一大小写
        key = re.sub(r"[\s\-_·、/]+", "", e).lower()
        raw_of[key][e] += 1

print("不同实体写法总数      ", len(ents))
print("归一后规范实体数      ", len(raw_of))
collided = {k: v for k, v in raw_of.items() if len(v) > 1}
print("存在多种写法的规范实体 ", len(collided))
print("被这些多写法吃掉的行数 ", sum(sum(v.values()) for v in collided.values()))

print("\n--- 同一规范实体的不同写法（前 12 组）---")
for k, v in sorted(collided.items(), key=lambda x: -sum(x[1].values()))[:12]:
    print("  %-14s %s" % (k, dict(v)))

print("\n--- 高频实体（前 15）---")
for e, n in ents.most_common(15):
    print("  %-20s %d" % (e, n))
