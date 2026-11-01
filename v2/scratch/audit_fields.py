# -*- coding: utf-8 -*-
"""库里哪些字段是"真的在用的"，哪些是摆设。只读。"""
import json
import os
import sqlite3

V2 = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(V2, "data", "index", "header.db")
c = sqlite3.connect(DB)
c.row_factory = sqlite3.Row


def cnt(sql):
    try:
        return c.execute(sql).fetchone()[0]
    except Exception as exc:
        return "ERR %s" % exc


n = cnt("SELECT COUNT(*) FROM memories")
print("总条数                ", n)
rows = [
    ("relations 非空", "SELECT COUNT(*) FROM memories WHERE relations NOT IN ('','[]')"),
    ("emotional_tone 非空", "SELECT COUNT(*) FROM memories WHERE emotional_tone NOT IN ('',NULL)"),
    ("source_weight <> 1", "SELECT COUNT(*) FROM memories WHERE source_weight<>1"),
    ("token_peaks > 0", "SELECT COUNT(*) FROM memories WHERE token_peaks>0"),
    ("confidence >= 0.9", "SELECT COUNT(*) FROM memories WHERE confidence>=0.9"),
    ("core_entities 非空", "SELECT COUNT(*) FROM memories WHERE core_entities NOT IN ('','[]')"),
    ("has_l3 = 1", "SELECT COUNT(*) FROM memories WHERE has_l3=1"),
    ("count > 0（真被采用过）", "SELECT COUNT(*) FROM memories WHERE count>0"),
    ("heat > 0", "SELECT COUNT(*) FROM memories WHERE heat>0"),
]
for label, sql in rows:
    v = cnt(sql)
    pct = ("%5.1f%%" % (v / n * 100)) if isinstance(v, int) and n else "-"
    print("%-24s %5s  %s" % (label, v, pct))

print("\nlayer 分布:", [dict(r) for r in c.execute(
    "SELECT layer, COUNT(*) n FROM memories GROUP BY layer")])
print("task_type 数:", cnt("SELECT COUNT(DISTINCT task_type) FROM memories"))

print("\nrelations 样例:")
for r in c.execute("SELECT relations FROM memories WHERE relations NOT IN ('','[]') LIMIT 5"):
    print("  ", r[0][:120])

print("\n摘要长度(字符)中位:", c.execute(
    "SELECT AVG(LENGTH(summary)) FROM memories").fetchone()[0])
