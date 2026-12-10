# -*- coding: utf-8 -*-
import sqlite3
import sys

sys.stdout.reconfigure(encoding="utf-8")
c = sqlite3.connect("file:D:/Deepseek Harness/dsh-libmem/v2/data/index/header.db?mode=ro", uri=True)
q = lambda s: c.execute(s).fetchone()[0]
print("memories", q("select count(*) from memories"))
print("facts_nonempty", q("select count(*) from memories where facts is not null and facts != '[]'"))
print("facts_null", q("select count(*) from memories where facts is null"))
print("scope_current", q("select count(*) from memories where scope='current'"))
print("scope_legacy", q("select count(*) from memories where scope='legacy'"))
print("scope_null", q("select count(*) from memories where scope is null"))
print("fact_status", q("select count(*) from fact_status"))
print("edges", q("select count(*) from fact_succession_edges"))
print("fts_summary", q("select count(*) from memories_fts"))
print("fts_raw", q("select count(*) from memories_fts_raw"))
print("orphan_fts", q("select count(*) from memories_fts where rowid not in (select rowid from memories)"))
print("user_version", q("pragma user_version"))
