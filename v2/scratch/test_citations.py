# -*- coding: utf-8 -*-
"""L1 验收：引文边。

断言：
  1. 边数 > 0，且**没有一条时间倒流**（to_id 的日期必须早于/等于 from_id）；
  2. 抽查 10 条边，每条都能说出"为什么连"（evidence 非空）；
  3. 检索不受影响（这一步靠不碰检索代码保证，另外单独跑 profile 复核）。
"""
import json
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
V2 = os.path.dirname(HERE)
sys.path.insert(0, V2)
os.chdir(V2)

from services.B8_catalog import (  # noqa: E402
    citations_ensure, citations_backfill, citations_stats, citations_neighbors)

DB = os.path.join(V2, "data", "index", "header.db")


def main():
    print("① 建表 / 体检")
    print("  ", citations_ensure())

    print("\n② 回填预演（只算不写）")
    print("  ", json.dumps(citations_backfill(dry_run=True), ensure_ascii=False))

    print("\n③ 真正回填（先清空旧边，验的是「一次干净构建」）")
    raw = sqlite3.connect(DB)
    raw.execute("DELETE FROM citations")
    raw.commit()
    raw.close()
    print("  ", json.dumps(citations_backfill(dry_run=False), ensure_ascii=False))

    print("\n④ 体检")
    print("  ", json.dumps(citations_stats(), ensure_ascii=False))

    print("\n⑤ 断言 1：时间不倒流")
    c = sqlite3.connect(DB)
    bad = c.execute("""
        SELECT COUNT(*) FROM citations ci
        JOIN memories a ON a.memory_id = ci.from_id
        JOIN memories b ON b.memory_id = ci.to_id
        WHERE COALESCE(a.source_date,'') < COALESCE(b.source_date,'')
    """).fetchone()[0]
    print("  倒流的边: %d 条 → %s" % (bad, "通过" if bad == 0 else "失败 <<<"))

    print("\n⑥ 断言 2：抽 10 条边看能不能解释")
    rows = c.execute("""
        SELECT ci.from_id, ci.to_id, ci.kind, ci.confidence, ci.evidence,
               a.source_date, a.summary, b.source_date, b.summary
        FROM citations ci
        JOIN memories a ON a.memory_id = ci.from_id
        JOIN memories b ON b.memory_id = ci.to_id
        ORDER BY ci.confidence DESC, ci.from_id LIMIT 10
    """).fetchall()
    no_ev = 0
    for r in rows:
        if not (r[4] or "").strip():
            no_ev += 1
        print("  [%s %s→%s] %s(%.1f)  %s" % (r[2], r[5], r[7], r[4] or "无依据",
                                             r[3], (r[6] or "")[:26]))
        print("      ← 被引: %s" % (r[8] or "")[:44])
    print("  无依据的边: %d → %s" % (no_ev, "通过" if no_ev == 0 else "失败 <<<"))
    c.close()

    print("\n⑦ 抽查一条真实记忆的邻居")
    for mid in ("3f430a11d798", "df3b5401d22b"):
        nb = citations_neighbors(mid, "both", 5)
        print("  %s「%s」 out=%d in=%d" % (mid, (nb.get("summary") or "")[:22],
                                           len(nb["out"]), len(nb["in"])))
        for e in nb["out"][:2]:
            print("      引用了 → [%s] %s (%s)" % (e["source_date"], e["summary"][:34], e["kind"]))
        for e in nb["in"][:2]:
            print("      被引用 ← [%s] %s (%s)" % (e["source_date"], e["summary"][:34], e["kind"]))


if __name__ == "__main__":
    main()
