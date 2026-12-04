# -*- coding: utf-8 -*-
"""WP3.1 · workkey v2 写表的机制断言（2026-12-04）

测什么：`B8_catalog/workkey_v2.py` 的四条判据 + 幂等 + 「不碰旧表」。
怎么测：**临时 sqlite 连接**（不碰生产库），预置一张 `succession` 假表断言它一个字节没变。
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "v2"))
sys.stdout.reconfigure(encoding="utf-8")

from services.B8_catalog import workkey_v2 as W  # noqa: E402

EDGE = {
    "memory_id": "old000000001", "superseded_by": "new000000001",
    "old_object": "重排模型", "new_object": "重排模型",
    "old_property": "选型", "new_property": "选型",
    "object": "重排模型", "property": "选型",
    "old_value": "Qwen3-Reranker-0.6B", "new_value": "bge-reranker-v2-m3",
    "old_ts": "2026-11-06T08:45:48", "new_ts": "2026-11-06T12:32:54",
    "source": "test", "confirmed_at": "2026-12-04",
}


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.executescript("""
        CREATE TABLE succession (memory_id TEXT PRIMARY KEY, work TEXT,
                                 superseded_by TEXT, is_current INTEGER);
        INSERT INTO succession VALUES ('old000000001', '重排模型', 'old000000001', 0);
    """)
    return conn


def main() -> int:
    ok = 0
    total = 0

    def check(cond, name, detail=""):
        nonlocal ok, total
        total += 1
        if cond:
            ok += 1
            print(f"✅ {name}")
        else:
            print(f"❌ {name}  {detail}")

    # —— 四条判据 ——
    v, why = W.validate(EDGE)
    check(v, "同对象+同属性+值不同+时间先后 → 通过", why)

    bad = dict(EDGE, new_object="别的对象")
    v2, why2 = W.validate(bad)
    check(not v2 and "对象不同" in why2, "对象不同 → 拒绝", why2)

    bad = dict(EDGE, new_property="别的属性")
    v3, why3 = W.validate(bad)
    check(not v3 and "属性不同" in why3, "属性不同 → 拒绝", why3)

    bad = dict(EDGE, new_value=EDGE["old_value"])
    v4, why4 = W.validate(bad)
    check(not v4 and "复述" in why4, "值相同（复述）→ 拒绝", why4)

    bad = dict(EDGE, new_ts="2026-11-05T00:00:00")
    v5, why5 = W.validate(bad)
    check(not v5 and "时间" in why5, "新条目不晚于旧条目 → 拒绝", why5)

    bad = dict(EDGE, memory_id="")
    v6, why6 = W.validate(bad)
    check(not v6 and "缺字段" in why6, "缺字段 → 拒绝", why6)

    # —— 干跑不写；真写幂等；旧表不动 ——
    conn = _conn()
    before_succ = conn.execute("SELECT COUNT(*) FROM succession").fetchone()[0]
    dry = W.apply([EDGE], dry_run=True, conn=conn)
    check(dry["planned"] == 1 and dry["written"] == 0, "干跑：只计划不写", json.dumps(dry))
    check(W.stats(conn).get("rows", 0) == 0, "干跑后表里 0 行")
    # 复核 P2-5：干跑不许顺手建表
    fresh = sqlite3.connect(":memory:")
    fresh.executescript("CREATE TABLE memories (memory_id TEXT PRIMARY KEY, summary TEXT, "
                        "source_date TEXT, content_path TEXT);")
    W.apply([EDGE], dry_run=True, conn=fresh)
    created = fresh.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' "
                            "AND name='succession_v2'").fetchone()[0]
    check(created == 0, "干跑不建 succession_v2 表（无副作用）")
    fresh.close()

    real = W.apply([EDGE], dry_run=False, conn=conn)
    check(real["written"] == 1, "写入 1 条", json.dumps(real))
    again = W.apply([EDGE], dry_run=False, conn=conn)
    check(again["written"] == 0 and again["unchanged"] == 1, "重复 apply 幂等（不重写）", json.dumps(again))
    after_succ = conn.execute("SELECT COUNT(*) FROM succession").fetchone()[0]
    check(before_succ == after_succ == 1, "旧 succession 表一个字节没动")
    row = conn.execute("SELECT memory_id, superseded_by, object, property, old_value, new_value "
                       "FROM succession_v2").fetchone()
    check(row[:6] == (EDGE["memory_id"], EDGE["superseded_by"], EDGE["object"],
                      EDGE["property"], EDGE["old_value"], EDGE["new_value"]),
          "落库内容与输入一致")

    # —— refused 的边一条都不写 ——
    bad_edge = dict(EDGE, memory_id="old000000002", superseded_by="new000000002",
                    new_value=EDGE["old_value"])
    res = W.apply([bad_edge], dry_run=False, conn=conn)
    check(res["written"] == 0 and len(res["refused"]) == 1, "有边被拒时整批不写")
    conn.close()

    print(f"\nWP3.1 workkey v2：{ok}/{total} 条断言通过")
    return 0 if ok == total else 1


if __name__ == "__main__":
    sys.exit(main())
