# -*- coding: utf-8 -*-
import os
import sqlite3

V2 = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
c = sqlite3.connect(os.path.join(V2, "data", "index", "header.db"))
q = lambda s: c.execute(s).fetchone()[0]

print("session_id 非空   :", q("SELECT COUNT(*) FROM memories WHERE COALESCE(session_id,'')<>''"))
print("content_path 非空 :", q("SELECT COUNT(*) FROM memories WHERE COALESCE(content_path,'')<>''"))
print("distinct content_path:", q("SELECT COUNT(DISTINCT content_path) FROM memories WHERE COALESCE(content_path,'')<>''"))
print("created_at 空     :", q("SELECT COUNT(*) FROM memories WHERE COALESCE(created_at,'')=''"))
print("source_date 空    :", q("SELECT COUNT(*) FROM memories WHERE COALESCE(source_date,'')=''"))
print("\n样例:")
for r in c.execute("SELECT memory_id, session_id, content_path, source_date, created_at "
                   "FROM memories ORDER BY created_at LIMIT 3"):
    print("  ", r)
