# -*- coding: utf-8 -*-
"""查清 collocate 的 41 与实体直扫的 37 差在哪 4 条。"""
import json
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
V2 = os.path.dirname(HERE)
sys.path.insert(0, V2)

from services.B8_catalog import collocate  # noqa: E402
from services.B8_catalog.collocate import _key  # noqa: E402

DB = os.path.join(V2, "data", "index", "header.db")
c = sqlite3.connect(DB)

res = collocate("书房OS")
got = {i["memory_id"]: i for i in res["items"]}

ents_by = {}
for mid, raw in c.execute("SELECT memory_id, core_entities FROM memories"):
    try:
        ents = json.loads(raw or "[]")
    except Exception:
        ents = []
    ents_by[mid] = [e for e in ents if isinstance(e, str)]

entity_ids = {m for m, es in ents_by.items() if any(_key(e) == _key("书房OS") for e in es)}
term_only = [m for m in got if m not in entity_ids]

print("collocate 命中 %d 条；实体直扫 %d 条；差 %d 条" % (len(got), len(entity_ids), len(term_only)))
for m in term_only:
    print("\n--- %s  [%s] matched_by=%s" % (m, got[m]["source_date"], got[m]["matched_by"]))
    print("   摘要: %s" % (got[m]["summary"] or "")[:60])
    print("   实体: %s" % ents_by.get(m))
    # 它为什么进了 mem_terms？
    for (canon, tid) in c.execute(
            "SELECT t.canonical, t.term_id FROM mem_terms mt JOIN terms t ON t.term_id=mt.term_id "
            "WHERE mt.item_id=? ", (m,)):
        if _key(canon) == _key("书房OS"):
            print("   词表命中: canonical=%r" % canon)
    d = c.execute("SELECT terms FROM descriptions WHERE item_id=?", (m,)).fetchone()
    print("   descriptions.terms: %s" % (d[0] if d else None))
