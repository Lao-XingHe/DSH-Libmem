# -*- coding: utf-8 -*-
"""生成「噪音记忆」清单（交付层排除用）。

判定规则（窄、可解释、只针对历史遗留垃圾）：
  summary 以 `[冷]` 开头 且 长度 ≤ 12 字
理由：这类是早期（2026-04~05）格式遗留的寒暄句（`[冷] 你好`、`[冷] 继续`），
实测 33 条里有 15 条真的被交付进上下文（占 150 题交付记忆的 5.8%，而其只占库的 3.0%）。

输出：`v2/data/index/noise_memories.json`（可重算、可删；不是库，是派生清单）
"""
import json
import os
import sqlite3
from datetime import datetime

BASE = r"D:\Deepseek Harness\dsh-libmem\v2\data"
DB = os.path.join(BASE, "index", "header.db")
OUT = os.path.join(BASE, "index", "noise_memories.json")

conn = sqlite3.connect(DB, timeout=20)
rows = conn.execute(
    "SELECT memory_id, summary, source_date FROM memories "
    "WHERE summary LIKE '[冷]%' AND length(summary) <= 12").fetchall()
conn.close()

ids = sorted(r[0] for r in rows)
payload = {
    "rule": "summary startswith '[冷]' and length(summary) <= 12",
    "built_at": datetime.now().isoformat(timespec="seconds"),
    "count": len(ids),
    "ids": ids,
    "samples": [{"memory_id": r[0], "summary": r[1], "date": r[2]} for r in rows[:10]],
}
with open(OUT, "w", encoding="utf-8") as f:
    json.dump(payload, f, ensure_ascii=False, indent=1)
print("已写 %s" % OUT)
print("噪音条数 = %d" % len(ids))
for r in rows[:12]:
    print("   [%s] %s" % (r[2], r[1]))
