# -*- coding: utf-8 -*-
"""采纳边模块自检（临时库，不碰生产）。跑法：python test_store.py"""
import os
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import store  # noqa: E402

PASS = 0


def ok(name, cond, detail=""):
    global PASS
    if not cond:
        print(f"FAIL {name} {detail}")
        raise SystemExit(1)
    PASS += 1
    print(f"OK {name}" + (f"  [{detail}]" if detail else ""))


def fresh_db(with_memories=False):
    tmp = tempfile.mkdtemp(prefix="adoption-test-")
    db = os.path.join(tmp, "header.db")
    store.ensure_schema(db)
    if with_memories:
        con = sqlite3.connect(db)
        con.execute(
            "CREATE TABLE memories (memory_id TEXT PRIMARY KEY, count INTEGER DEFAULT 0,"
            " last_hit_epoch REAL, updated_at TEXT, source_date TEXT)")
        now = datetime.now()
        con.executemany(
            "INSERT INTO memories VALUES (?,?,?,?,?)",
            [("m1", 2, (now - timedelta(days=1)).timestamp(), now.isoformat(timespec="seconds"), "2026-12-10"),
             ("m2", 0, (now - timedelta(days=40)).timestamp(), now.isoformat(timespec="seconds"), "2026-12-10"),
             ("m3", 0, None, None, "2026-12-01")])
        con.commit()
        con.close()
    return db


def main():
    db = fresh_db(with_memories=True)
    store.ensure_schema(db)
    ok("建表幂等：连跑两次不报错", True)

    n = store.record_exposure(db, ["m1", "m2", "m3"], session_id="s1")
    ok("L0 曝光：一批 3 条写入", n == 3, str(n))
    n2 = store.record_exposure(db, ["m1", "m2"], session_id="s1")
    ok("同日同会话重复曝光不重复记", n2 == 0, str(n2))
    n3 = store.record_exposure(db, ["m1"], session_id="s2")
    ok("换会话可再记一次", n3 == 1, str(n3))

    n = store.record_implicit(db, ["m1"], session_id="s1", source="feedback_tool")
    ok("L1 隐式采纳写入", n == 1)
    n = store.record_explicit(db, ["m1"], session_id="s1", evidence="对，就是这个")
    ok("L2 显式确认写入", n == 1)
    n = store.record_reject(db, ["m2"], session_id="s1", evidence="不对，记错了")
    ok("L3 否决写入", n == 1)

    ok("权重：曝光 0.1", store.WEIGHTS["exposure"] == 0.1)
    ok("权重：隐式 1.0 / 显式 3.0 / 否决 -3.0",
       (store.WEIGHTS["implicit"], store.WEIGHTS["explicit"], store.WEIGHTS["reject"]) == (1.0, 3.0, -3.0))
    ok("单条得分 = Σ 权重", store.score(db, "m1") == 4.2, str(store.score(db, "m1")))

    cases = [
        ("对，就是这个", "explicit"),
        ("没错，就是这个意思", "explicit"),
        ("对的", "explicit"),
        ("有用，谢谢", "explicit"),
        ("不对，你记错了", "reject"),
        ("不是这个", "reject"),
        ("对不起", None),
        ("可以", None),
        ("", None),
        ("继续", None),
    ]
    for text, want in cases:
        got = store.classify_user_text(text)
        ok(f"话术分类「{text}」→ {want}", got == want, f"got={got}")

    sig = store.record_from_user_text(db, "对，就是这个", ["m3"], session_id="s1")
    ok("原话+记忆 → 记到这批记忆上", sig == "explicit" and store.score(db, "m3") == 3.1,
       f"sig={sig} score={store.score(db, 'm3')}")

    out = store.backfill(db, days=30)
    ok("回填：count>0 的记忆变 L1", out["count_implicit"] == 1, str(out))
    ok("回填：30 天内命中变 L0（40 天前的不回填）", out["hit_exposure"] == 1, str(out))
    out2 = store.backfill(db, days=30)
    ok("回填幂等：再跑一次 0 条", out2 == {"count_implicit": 0, "hit_exposure": 0}, str(out2))

    st = store.stats(db)
    ok("统计：事件总数 >0", st["events"] > 0, str(st["events"]))
    ok("统计：曝光/采纳记忆数", st["exposure_memories"] >= 2 and st["adopted_memories"] >= 1,
       f"exp={st['exposure_memories']} adopted={st['adopted_memories']}")
    ok("统计：被否决 top 有 m2", any(x["memory_id"] == "m2" for x in st["top_rejected"]), str(st["top_rejected"]))
    ok("统计：采纳率 0~1", 0 <= st["adoption_rate"] <= 1, str(st["adoption_rate"]))

    con = sqlite3.connect(db)
    ok("只写了 adoption_events，没动 memories 的 count",
       con.execute("SELECT count FROM memories WHERE memory_id='m1'").fetchone()[0] == 2)
    con.close()

    print(f"\n采纳边自检：{PASS} 项全过（库：{db}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
