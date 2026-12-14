# -*- coding: utf-8 -*-
"""audit_log → 采纳事件回填自检（全合成库，不碰生产/快照）。跑法：python test_audit.py"""
import json
import os
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import audit_backfill as ab  # noqa: E402
import store  # noqa: E402

PASS = 0
M1, M2, M3, M4 = "a" * 12, "b" * 12, "c" * 12, "d" * 12
GHOST, GHOST2 = "e" * 12, "f" * 12


def ok(name, cond, detail=""):
    global PASS
    if not cond:
        print(f"FAIL {name} {detail}")
        raise SystemExit(1)
    PASS += 1
    print(f"OK {name}" + (f"  [{detail}]" if detail else ""))


def add_audit(con, trace, ts, action, payload, header=None):
    con.execute(
        "INSERT INTO audit_log (trace_id, request_id, session_id, ts, actor, action,"
        " header_snapshot, payload_ref, decided_by, integrity_hash)"
        " VALUES (?,?,?,?,?,?,?,?,?,?)",
        (trace, "", "", ts, "agent", action, json.dumps(header or {}, ensure_ascii=False),
         json.dumps(payload, ensure_ascii=False) if isinstance(payload, list) else payload,
         "user", "h" * 64))


def fresh_db():
    """memory_id / count / last_hit_epoch / updated_at / source_date + 生产同构 audit_log。"""
    tmp = tempfile.mkdtemp(prefix="audit-backfill-test-")
    db = os.path.join(tmp, "header.db")
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE memories (memory_id TEXT PRIMARY KEY, count INTEGER DEFAULT 0,"
        " last_hit_epoch REAL DEFAULT 0, updated_at TEXT, source_date TEXT, summary TEXT)")
    now = datetime.now()
    con.executemany(
        "INSERT INTO memories VALUES (?,?,?,?,?,?)",
        [(M1, 0, 0, now.isoformat(timespec="seconds"), "2026-12-10", "记忆一：索引重建"),
         (M2, 3, (now - timedelta(days=2)).timestamp(), now.isoformat(timespec="seconds"),
          "2026-12-10", "记忆二：热层退化"),
         (M3, 0, 0, now.isoformat(timespec="seconds"), "2026-12-10", "记忆三：别名合并"),
         (M4, 1, (now - timedelta(days=1)).timestamp(), now.isoformat(timespec="seconds"),
          "2026-12-10", "记忆四：桥端口")])
    con.execute(
        'CREATE TABLE audit_log (trace_id TEXT NOT NULL, request_id TEXT, session_id TEXT,'
        ' ts TEXT NOT NULL, actor TEXT, action TEXT NOT NULL, header_snapshot TEXT,'
        ' payload_ref TEXT, decided_by TEXT NOT NULL DEFAULT "user",'
        ' integrity_hash TEXT NOT NULL, PRIMARY KEY (trace_id, action))')

    d1 = "2026-12-10T02:00:00.000000+00:00"
    day2 = "2026-12-11T02:00:00.000000+00:00"
    # L0：同一天 4 轮检索，m1 被带出 4 次（第 4 轮要被 cap 掉）
    add_audit(con, "t1", d1, "search", [M1, M2, GHOST],
              {"query": "索引 重建", "total_ranked": 20})
    add_audit(con, "t2", "2026-12-10T02:10:00.000000+00:00", "search", [M1, M3],
              {"query": "别名合并 怎么写"})
    add_audit(con, "t3", "2026-12-10T02:20:00.000000+00:00", "search", [M1, M2],
              {"query": "热层"})
    add_audit(con, "t4", "2026-12-10T02:30:00.000000+00:00", "search", [M1],
              {"query": "第四轮"})
    # 换一天，m1 可以再记
    add_audit(con, "t5", day2, "search", [M1], {"query": "第二天的同一轮"})
    # 空 payload 不报错
    add_audit(con, "t5b", day2, "write", [], {"kind": "retrieval_heat"})
    # L1 深挖：真点开原文；同一天同一条深挖两次都算
    add_audit(con, "t6", "2026-12-10T03:00:00.000000+00:00", "drilldown", M2,
              {"depth": "L2", "found": True, "layer": "hot"})
    add_audit(con, "t6b", "2026-12-10T03:05:00.000000+00:00", "drilldown", M2,
              {"depth": "L3", "found": True, "layer": "hot"})
    add_audit(con, "t7", "2026-12-10T03:10:00.000000+00:00", "drilldown", GHOST,
              {"depth": "L3", "found": True})
    add_audit(con, "t8", "2026-12-10T03:20:00.000000+00:00", "drilldown",
              "# 不是 id 的一段文本", {"depth": "L3", "found": False})
    # L1 自报采纳：adopted_heat 才认，retrieval_heat 不认
    add_audit(con, "t9", "2026-12-10T04:00:00.000000+00:00", "write", [M3, GHOST2],
              {"kind": "adopted_heat", "action": "adopted", "applied": 1,
               "missing": [GHOST2], "failed": 0})
    add_audit(con, "t10", "2026-12-10T04:10:00.000000+00:00", "write", [M1],
              {"kind": "retrieval_heat", "applied": 1})
    add_audit(con, "t11", "2026-12-10T04:20:00.000000+00:00", "write", [],
              {"kind": "adopted_heat", "applied": 0})
    add_audit(con, "t12", "2026-12-10T04:30:00.000000+00:00", "write", [M4],
              {"kind": "heat_decay", "applied": 1})
    con.commit()
    con.close()
    return db


def events(db, where=""):
    con = sqlite3.connect(db)
    try:
        sql = "SELECT memory_id, signal, weight, source, evidence, turn_id, created_at" \
              " FROM adoption_events"
        if where:
            sql += f" WHERE {where}"
        return con.execute(sql).fetchall()
    finally:
        con.close()


def one(db, sql, *args):
    con = sqlite3.connect(db)
    try:
        return con.execute(sql, args).fetchone()[0]
    finally:
        con.close()


def main():
    # ---- 0. 纯函数 ----
    ok("日界按本机时区折算（UTC 23:30 → 次日）",
       ab.local_day("2026-12-10T23:30:00+00:00") != "2026-12-10",
       ab.local_day("2026-12-10T23:30:00+00:00"))
    ok("无时区后缀的时间戳按原日期", ab.local_day("2026-12-10T02:00:00") == "2026-12-10")
    ok("空时间戳不炸", ab.local_day("") == "")

    # ---- 1. 回填 ----
    db = fresh_db()
    store.ensure_schema(db)
    run = ab.backfill_audit(db, cap_per_day=3)

    ok("读到的行数：search=5 / drilldown=4 / write=5 / adopted=2",
       (run["rows"]["search"], run["rows"]["drilldown"], run["rows"]["write"],
        run["rows"]["adopted"]) == (5, 4, 5, 2), str(run["rows"]))
    ok("L0 曝光事件 = 7（m1 3 轮 + m2 2 轮 + m3 1 轮 + 次日 m1 1 轮）",
       run["inserted"]["exposure"] == 7, str(run["inserted"]))
    ok("L1 深挖事件 = 2（m2 两次点开；ghost 与非 id 的丢）",
       run["inserted"]["implicit_drilldown"] == 2, str(run["inserted"]))
    ok("L1 自报采纳事件 = 1（只认 adopted_heat）",
       run["inserted"]["implicit_adopted"] == 1, str(run["inserted"]))

    ex = events(db, "source='audit_search'")
    ok("曝光权重 0.1", all(abs(r[2] - 0.1) < 1e-9 for r in ex), str({r[2] for r in ex}))
    ok("曝光证据 = 检索原话", any("索引 重建" in (r[4] or "") for r in ex))
    ok("曝光证据 ≤200 字", all(len(r[4] or "") <= 200 for r in ex))
    ok("曝光 turn_id = trace_id（可回溯到具体那一轮）",
       {r[5] for r in ex} == {"t1", "t2", "t3", "t5"}, str({r[5] for r in ex}))
    ok("m1 同一天只留 3 轮、第二天的第 4 轮保留",
       one(db, "SELECT COUNT(*) FROM adoption_events WHERE memory_id=? AND signal='exposure'",
           M1) == 4)
    ok("cap 丢弃 1 轮，涉及 1 条记忆",
       (run["dropped_cap"], run["dropped_cap_memories"]) == (1, 1), str(run))
    ok("不同 trace 不被同天去重吃掉（event_key 生效）",
       one(db, "SELECT COUNT(DISTINCT event_id) FROM adoption_events"
               " WHERE memory_id=? AND signal='exposure'", M2) == 2)

    dd = events(db, "source='audit_drilldown'")
    ok("深挖 → L1 权重 1.0、来源 audit_drilldown",
       len(dd) == 2 and all(abs(r[2] - 1.0) < 1e-9 for r in dd), str(dd))
    ok("深挖不受「每天 3 轮」限制（同条同日两次都记）",
       one(db, "SELECT COUNT(*) FROM adoption_events WHERE memory_id=? AND source='audit_drilldown'",
           M2) == 2)
    ad = events(db, "source='audit_adopted'")
    ok("自报采纳 → L1 权重 1.0、来源 audit_adopted，且与深挖分来源",
       len(ad) == 1 and ad[0][0] == M3 and abs(ad[0][2] - 1.0) < 1e-9, str(ad))

    # missing / cap 计数
    mi = run["missing"]
    ok("missing：检索命中 1 次 / 1 个 id", (mi["search_hits"], mi["search_ids"]) == (1, 1), str(mi))
    ok("missing：深挖 1 行", mi["drilldown"] == 1, str(mi))
    ok("missing：自报采纳 1 次", mi["adopted"] == 1, str(mi))
    ok("非 id 的 payload 不计入 missing id（算 invalid_payload）",
       mi["invalid_payload"] == 1 and mi["distinct_ids"] == 2, str(mi))

    # ---- 2. 幂等 ----
    n0 = one(db, "SELECT COUNT(*) FROM adoption_events")
    run2 = ab.backfill_audit(db, cap_per_day=3)
    n1 = one(db, "SELECT COUNT(*) FROM adoption_events")
    ok("重跑：新增 0 条（事件 id 含 trace_id + INSERT OR IGNORE）",
       run2["inserted"]["total"] == 0 and n0 == n1, f"{run2['inserted']} {n0}->{n1}")
    ok("重跑：候选数不变（口径没漂）",
       run2["candidates"] == run["candidates"], f"{run2['candidates']} vs {run['candidates']}")
    run3 = ab.backfill_audit(db, cap_per_day=3, limit=3)
    ok("冒烟 --limit 不影响已有事件", one(db, "SELECT COUNT(*) FROM adoption_events") == n1)

    # ---- 3. 旧行为逐字不变 ----
    before = one(db, "SELECT COUNT(*) FROM adoption_events")
    ok("不传 event_key：同天同条同信号仍只记一次（旧行为不变）",
       store.record(db, [M4], "exposure") == 1
       and store.record(db, [M4], "exposure") == 0)
    ok("传 event_key：同天同条同信号可再记一条",
       store.record(db, [M4], "exposure", event_key="trace-x") == 1
       and store.record(db, [M4], "exposure", event_key="trace-x") == 0)
    ok("旧 event_id 公式不变（md5(memory|session|signal|day)）",
       store._event_id(M4, None, "exposure", "2026-12-10")
       == store._event_id(M4, None, "exposure", "2026-12-10", None)
       != store._event_id(M4, None, "exposure", "2026-12-10", "trace-x"))
    ok("新增 2 条后总数 = 之前 +2", one(db, "SELECT COUNT(*) FROM adoption_events") == before + 2)

    # ---- 4. 汇总 / 与旧对照 ----
    report = ab.summarize(db, run, cap_per_day=3)
    u, rate = report["unique"], report["adoption_rate"]
    ok("汇总：审计事件 10 条（7 曝光 + 2 深挖 + 1 自报；手工记的 manual 不算审计）",
       report["events"]["audit_total"] == 10, str(report["events"]))
    ok("汇总：曝光记忆 3 条 / 深挖记忆 1 条 / 自报记忆 1 条",
       (u["exposure"]["memories"], u["drilldown"]["memories"],
        u["adopted_selfreport"]["memories"]) == (3, 1, 1), str(u))
    ok("汇总：采纳记忆 = 深挖 ∪ 自报 = 2", u["adopted"]["memories"] == 2, str(u))
    ok("汇总：采纳率 = 2/3（旧回填没跑 → legacy 分母 0 不炸）",
       abs(rate["audit"] - 2 / 3) < 1e-4 and rate["legacy"] == 0.0, str(rate))
    ok("汇总：top 深挖 / 曝光 / 自报都有内容",
       report["top"]["drilldown"] and report["top"]["exposure"] and report["top"]["adopted"])
    ok("汇总：top 曝光第一是 m1（4 条 = 首日 3 轮 + 次日 1 轮）",
       report["top"]["exposure"][0]["memory_id"] == M1, str(report["top"]["exposure"][:2]))
    ok("汇总：summary 摘到 top 条目里",
       report["top"]["exposure"][0]["summary"].startswith("记忆一"), 
       report["top"]["exposure"][0]["summary"])

    # 旧回填跑上后再对照：不覆盖审计来源、只增 legacy_* 行
    leg = store.backfill(db, days=30)
    ok("旧回填只写 legacy_* 来源（count 2 条 + last_hit 2 条）",
       leg == {"count_implicit": 2, "hit_exposure": 2}, str(leg))
    report2 = ab.summarize(db, run2, cap_per_day=3)
    ok("对照：审计来源仍 10 条、legacy 来源 4 条",
       (report2["events"]["audit_total"], report2["events"]["legacy_total"]) == (10, 4),
       str(report2["events"]))
    ok("对照：审计新增 L1（legacy count 没覆盖到的）= 1 条",
       report2["compare_legacy"]["audit_adds_adopted_count"] == 1,
       str(report2["compare_legacy"]["audit_adds_adopted_count"]))
    ok("汇总只读：再算一次事件数不变",
       one(db, "SELECT COUNT(*) FROM adoption_events") == before + 2 + 4)

    # 顶点：count>0 的 m2/m4 与审计 L1 各自独立
    ok("memories.count 没被改（只写事件表）",
       one(db, "SELECT count FROM memories WHERE memory_id=?", M2) == 3)

    print(f"\naudit 回填自检：{PASS} 项全过（库：{db}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
