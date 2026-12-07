# -*- coding: utf-8 -*-
"""零依赖检索实验 v2：索引 summary + 原文 body，区分「明确题」与「指代题」。"""
from __future__ import annotations

import json
import math
import os
import random
import re
import sqlite3
import sys
from collections import Counter

sys.stdout.reconfigure(encoding="utf-8")
DB = r"D:\Deepseek Harness\dsh-libmem\v2\data\index\header.db"
COLD = r"D:\Deepseek Harness\dsh-libmem\v2\data\cold_vault"
BASE = r"D:\Deepseek Harness\dsh-libmem-archive\v2-docs\评测卷-20261104"
JUDGE = BASE + r"\评审包\30-v3r2卷订正判分明细.jsonl"
QS = BASE + r"\做题包-v3r2\1-题目.jsonl"
OUT = r"D:\Deepseek Harness\scratch\libmem-wp\search-exp\result-v2.json"
STOP = set("的了是我你他她它们这那有在和与或就不都也很还个把被给让对从到于为以而及等吗呢吧啊呀什么怎么为什么多少哪些哪个如何")
VAGUE = ("那个", "上次", "上面", "那份", "那个", "它", "那回", "那次", "之前那个", "这版", "那版")


def tokens(text: str) -> list[str]:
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


def cold_map():
    out = {}
    for f in os.listdir(COLD):
        if not f.endswith(".jsonl"):
            continue
        for line in open(os.path.join(COLD, f), encoding="utf-8", errors="replace"):
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except Exception:                                # noqa: BLE001
                continue
            if r.get("id"):
                out[str(r["id"])] = (r.get("user") or "") + "\n" + (r.get("assistant") or "")
    return out


def load_docs(bodies):
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    rows = list(conn.execute(
        "SELECT memory_id, summary, COALESCE(core_entities,''), COALESCE(source_date,'') FROM memories"))
    conn.close()
    return [{"id": r[0], "text": (r[1] or "") + " " + (r[2] or "") + " " + bodies.get(r[0], "")[:1800],
             "date": r[3]} for r in rows]


def build_index(docs):
    df = Counter()
    tf = []
    lens = []
    for d in docs:
        c = Counter(tokens(d["text"]))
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
    bodies = cold_map()
    docs = load_docs(bodies)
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
    rows = []
    for g in picked:
        ids = search(g["question"], docs, tf, lens, avg, idf, k=10)
        r5 = g["gold"] in ids[:5]
        r10 = g["gold"] in ids
        rank = ids.index(g["gold"]) + 1 if r10 else 0
        vague = any(w in g["question"] for w in VAGUE)
        rows.append(dict(g, rank=rank, vague=vague, top10=ids))
    def rate(rs, k):
        return sum(1 for r in rs if 0 < r["rank"] <= k) / len(rs) if rs else 0
    explicit = [r for r in rows if not r["vague"]]
    vague = [r for r in rows if r["vague"]]
    print(f"全部 {len(rows)}：Recall@5 {rate(rows,5):.1%}，Recall@10 {rate(rows,10):.1%}")
    print(f"明确题 {len(explicit)}：Recall@5 {rate(explicit,5):.1%}，Recall@10 {rate(explicit,10):.1%}")
    print(f"指代题 {len(vague)}：Recall@5 {rate(vague,5):.1%}，Recall@10 {rate(vague,10):.1%}")
    for r in rows:
        print(f"  {'指代' if r['vague'] else '明确'} {r['qid']} rank={r['rank']} | {r['question'][:36]}")
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump({"n": len(rows), "recall5": rate(rows, 5), "recall10": rate(rows, 10),
               "explicit": {"n": len(explicit), "recall5": rate(explicit, 5), "recall10": rate(explicit, 10)},
               "vague": {"n": len(vague), "recall5": rate(vague, 5), "recall10": rate(vague, 10)},
               "rows": rows}, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("JSON:", OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
