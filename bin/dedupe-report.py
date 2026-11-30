"""重复/近似重复体检报告（只读，不改库）。

为什么需要：交付层去重只能"这次不占名额"，**库里仍然是两条**。这个报告用来
决定"要不要真的合并"——先看清楚有多少组、每组差多少、哪条该当主条目。

用法：
    python bin/dedupe-report.py                  # 近似重复（阈值 0.9）
    python bin/dedupe-report.py --threshold 0.8  # 放宽
    python bin/dedupe-report.py --exact-only     # 只看摘要完全相同的
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(PLUGIN_ROOT, "v2", "data", "index", "header.db")


def bigrams(text: str) -> set:
    t = re.sub(r"\s+", "", (text or "").lower())
    if len(t) <= 1:
        return {t} if t else set()
    return {t[i:i + 2] for i in range(len(t) - 1)}


def jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def main() -> int:
    ap = argparse.ArgumentParser(description="重复/近似重复体检")
    ap.add_argument("--threshold", type=float, default=0.9)
    ap.add_argument("--exact-only", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    if not os.path.exists(DB):
        print(f"❌ 找不到索引库: {DB}")
        return 2

    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    rows = list(con.execute(
        "select memory_id, layer, heat, count, source_date, summary "
        "from memories where summary is not null and summary != ''"))
    con.close()
    print(f"库内 {len(rows)} 条记忆，按摘要 {'完全相同' if args.exact_only else f'bigram Jaccard ≥ {args.threshold}'} 分组")

    items = [{"id": r[0], "layer": r[1], "heat": r[2] or 0, "count": r[3] or 0,
              "date": r[4] or "", "summary": (r[5] or "").strip()} for r in rows]
    for it in items:
        it["bg"] = bigrams(it["summary"])

    groups, used = [], set()
    for i, a in enumerate(items):
        if a["id"] in used:
            continue
        group = [a]
        for b in items[i + 1:]:
            if b["id"] in used:
                continue
            same = a["summary"] == b["summary"] if args.exact_only else \
                jaccard(a["bg"], b["bg"]) >= args.threshold
            if same:
                group.append(b)
        if len(group) > 1:
            used.update(x["id"] for x in group)
            groups.append(group)

    dup_rows = sum(len(g) for g in groups)
    print(f"发现 {len(groups)} 组 / 涉及 {dup_rows} 条（可压缩掉 {dup_rows - len(groups)} 条）\n")
    if args.json:
        print(json.dumps([{"keeper": g[0]["id"],
                           "members": [{"id": x["id"], "heat": x["heat"],
                                        "count": x["count"], "date": x["date"]} for x in g]}
                          for g in groups], ensure_ascii=False, indent=1))
        return 0

    groups.sort(key=lambda g: (-len(g), -max(x["heat"] for x in g)))
    for gi, g in enumerate(groups[:15], 1):
        g = sorted(g, key=lambda x: (-x["count"], -x["heat"]))
        keeper = g[0]
        print(f"[{gi}] {len(g)} 条 · 主条目 {keeper['id']}（heat {keeper['heat']:.1f} / count {keeper['count']}）")
        print(f"     摘要: {keeper['summary'][:70]}")
        for x in g[1:]:
            print(f"       └ {x['id']}  heat {x['heat']:.1f} / count {x['count']} / {x['date']}")
        print()
    if len(groups) > 15:
        print(f"… 还有 {len(groups) - 15} 组未显示")
    return 0


if __name__ == "__main__":
    sys.exit(main())
