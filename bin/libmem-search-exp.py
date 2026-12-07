# -*- coding: utf-8 -*-
"""零依赖检索实验：纯 Python 字符 bigram + BM25，在 1514 条真实记忆上量 Recall@5/10。

题目：评测卷 v3r2 的 30 道真实题（从 74 道有 anchor id 的题里固定种子抽 30）。
金标：判分明细里 answer_excerpt 的 id=xxxxxxxxxxxx。
索引：memories.summary + core_entities（不含原文，先看“摘要级”召回上限）。
"""
from __future__ import annotations

import json
import math
import random
import re
import sqlite3
import sys
from collections import Counter, defaultdict

sys.stdout.reconfigure(encoding="utf-8")
DB = r"D:\Deepseek Harness\dsh-libmem\v2\data\index\header.db"
BASE = r"D:\Deepseek Harness\dsh-libmem-archive\v2-docs\评测卷-20261104"
JUDGE = BASE + r"\评审包\30-v3r2卷订正判分明细.jsonl"
QS = BASE + r"\做题包-v3r2\1-题目.jsonl"
OUT = r"D:\Deepseek Harness\scratch\libmem-wp\search-exp\result.json"

STOP = set("的了是我你他她它们这那有在和与或就不都也很还个把被给让对从到于为以而及等吗呢吧啊呀什么怎么为什么多少哪些哪个如何")


def tokens(text: str) -> list[str]:
    """中文按字符 bigram，英文/数字按词；去停用字。"""
    text = (text or "").lower()
    out = []
    for run in re.findall(r"[\u4e00-\u9fff]+|[a-z0-9_./-]+", text):
        if run[0].isascii():
            if len(run) >= 2:
                out.append(run)
            continue
        chars = [c for c in run if c not in STOP]
        if len(chars) == 1:
            out.append(chars[0])
        else:
            out.extend(chars[i] + chars[i + 1] for i in range(len(chars) - 1))
    return out


def load_docs():
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    rows = list(conn.execute(
        "SELECT memory_id, summary, COALESCE(core_entities,''), COALESCE(source_date,'') FROM memories"))
    conn.close()
    return [{"id": r[0], "summary": r[1] or "", "entities": r[2], "date": r[3]} for r in rows]


def build_index(docs):
    df = Counter()
    tf = []
    lens = []
    for d in docs:
        toks = tokens(d["summary"] + " " + d["entities"])
        c = Counter(toks)
        tf.append(c)
        lens.append(sum(c.values()))
        df.update(c.keys())
    n = len(docs)
    avg = sum(lens) / n if n else 1
    idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
    return tf, lens, avg, idf


def search(query, docs, tf, lens, avg, idf, k=10):
    q = Counter(tokens(query))
    scored = []
    for i, d in enumerate(docs):
        s = 0.0
        for t, qn in q.items():
            f = tf[i].get(t)
            if not f:
                continue
            dl = lens[i] or 1
            s += idf.get(t, 0) * (f * 2.2 / (f + 1.2 * (0.25 + 0.75 * dl / avg))) * qn
        if s > 0:
            scored.append((s, i))
    scored.sort(reverse=True)
    return [docs[i]["id"] for _, i in scored[:k]]


def main() -> int:
    docs = load_docs()
    tf, lens, avg, idf = build_index(docs)
    qmap = {}
    for line in open(QS, encoding="utf-8-sig"):
        line = line.strip()
        if line:
            d = json.loads(line)
            qmap[d["qid"]] = d["question"]
    gold = []
    for line in open(JUDGE, encoding="utf-8-sig"):
        line = line.strip()
        if not line:
            continue
        d = json.loads(line)
        m = re.search(r"id=([0-9a-f]{12})", d.get("answer_excerpt") or "")
        if m and d["qid"] in qmap:
            gold.append({"qid": d["qid"], "gold": m.group(1), "question": qmap[d["qid"]]})
    random.Random(20261207).shuffle(gold)
    picked = gold[:30]
    hit5 = hit10 = 0
    rr = 0.0
    rows = []
    for g in picked:
        ids = search(g["question"], docs, tf, lens, avg, idf, k=10)
        r5 = g["gold"] in ids[:5]
        r10 = g["gold"] in ids
        hit5 += r5
        hit10 += r10
        rank = ids.index(g["gold"]) + 1 if r10 else 0
        rr += 1 / rank if rank else 0
        rows.append(dict(g, rank=rank, top10=ids))
    print(f"题目 {len(picked)}；Recall@5 {hit5}/{len(picked)} = {hit5/len(picked):.1%}；"
          f"Recall@10 {hit10}/{len(picked)} = {hit10/len(picked):.1%}；MRR {rr/len(picked):.3f}")
    for r in rows:
        print(f"  {r['qid']} rank={r['rank']} | {r['question'][:38]}")
    import os
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump({"n": len(picked), "recall5": hit5 / len(picked), "recall10": hit10 / len(picked),
               "mrr": rr / len(picked), "rows": rows}, open(OUT, "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print("JSON:", OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
