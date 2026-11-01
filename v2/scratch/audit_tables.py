# -*- coding: utf-8 -*-
"""馆藏三表 + 标目表到底建了没有、有没有数据。只读。"""
import os
import sqlite3

V2 = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
c = sqlite3.connect(os.path.join(V2, "data", "index", "header.db"))
c.row_factory = sqlite3.Row

for t in ("assets", "items", "descriptions", "terms", "mem_terms", "frames"):
    try:
        n = c.execute("SELECT COUNT(*) FROM %s" % t).fetchone()[0]
        cols = [r[1] for r in c.execute("PRAGMA table_info(%s)" % t)]
        print("%-14s rows=%-6s cols=%s" % (t, n, ",".join(cols)))
    except Exception as exc:
        print("%-14s ERR %s" % (t, exc))
    print("-" * 60)
