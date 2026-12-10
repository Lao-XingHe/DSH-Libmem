# -*- coding: utf-8 -*-
"""V1.5 G1（写入侧状态打标）+ G2（冲突交付）回归测试（2026-12-10）。

覆盖六件事（每条都对应任务书里的一条约束）：
1. **默认值**：G1 随 1.5 安全默认打开；G2 已弃用（键保留、默认 False）。
   显式关（env=0）时 `mark_batch()` 返回 None、`attach()` 返回**同一个对象**（不是副本）
   → 旧行为逐字一致。
2. **G1 只在明确改值触发**：同值重复写不标、不建边；第二个不同值才「旧 superseded +
   新 current + 一条边」；没有 facts 的记忆不标。
3. **不猜**：属性不在 facts 闭集 → 丢；`source_quote` 空 → 丢；新值日期早于旧值 → 不建边。
4. **不做历史回填**：写前已存在的 memory_id（`existing_ids`）一律跳过。
5. **G2 无冲突不加行**：只有 current / 只有 superseded / 不同键 → 一个字段都不加，
   `items` 顺序不变。
6. **G2 有冲突**：current 提到 superseded 之前、附「另有旧值：X（YYYY-MM-DD 已作废）」、
   旧条目**仍在**（不删）。

跑法：python test/test-g1g2-status.py
"""
import copy
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
V2 = os.path.abspath(os.path.join(HERE, "..", "v2"))
sys.path.insert(0, V2)

from services.shared import features  # noqa: E402
from services.B3_header_engine import sqlite_store as S  # noqa: E402
from services.B8_catalog import write_side_status as W  # noqa: E402
from services.B6_map_protocol import conflict_delivery as C  # noqa: E402

PASS = 0


def ok(name, cond, detail=""):
    global PASS
    if not cond:
        print(f"FAIL {name} {detail}")
        raise SystemExit(1)
    PASS += 1
    print(f"OK {name}")


class Flags:
    """临时置位 LIBMEM_WRITE_SIDE_STATUS / LIBMEM_CONFLICT_DELIVERY，并刷 features 缓存。"""

    def __init__(self, g1=None, g2=None):
        self.env = {}
        if g1 is not None:
            self.env["LIBMEM_WRITE_SIDE_STATUS"] = g1
        if g2 is not None:
            self.env["LIBMEM_CONFLICT_DELIVERY"] = g2

    def __enter__(self):
        self.old = {k: os.environ.get(k) for k in self.env}
        for k, v in self.env.items():
            os.environ[k] = v
        features.reset_cache()
        return self

    def __exit__(self, *exc):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        features.reset_cache()


def _fresh_db():
    tmp = tempfile.mkdtemp(prefix="libmem-g1g2-test-")
    db = os.path.join(tmp, "header.db")
    S._get_db_path = lambda: db
    S.init_db(db)
    return db


def _fact(subject, attribute, value, date, quote="原文证据"):
    return {"subject": subject, "attribute": attribute, "value": value,
            "date": date, "source_quote": quote}


def _mem(mid, date, facts=None, summary="用户说了一件事。"):
    m = {"memory_id": mid, "layer": "cold", "content_path": "", "summary": summary,
         "task_type": "其他", "session_id": "", "time_bucket": date[:7],
         "core_entities": [], "relations": [], "source_date": date}
    if facts is not None:
        m["facts"] = facts
    return m


def _write(mem, existing=None):
    """模拟一次「新记忆入库」：先写 memories，再打标（与 index_warm 的顺序一致）。"""
    S.bulk_insert([mem])
    return W.mark_batch([mem], existing_ids=existing or set())


def _rows(mid):
    return W.status_map(None, [mid]).get(mid) or []


# ---------------------------------------------------------------- ① 默认值 / 关闭
def test_default_off():
    # 2026-12-10：G1 随 1.5 安全默认打开；G2 弃用（保留键、默认关）。
    ok("features.DEFAULTS 有 write_side_status 且为 True（1.5 默认开）",
       features.DEFAULTS.get("write_side_status") is True)
    ok("features.DEFAULTS 有 conflict_delivery 且为 False（已弃用）",
       features.DEFAULTS.get("conflict_delivery") is False)
    with Flags(g1="0", g2="0"):
        features.reset_cache()
        ok("显式关：W.enabled()=False", W.enabled() is False)
        ok("默认关：C.enabled()=False", C.enabled() is False)
        _fresh_db()
        rep = W.mark_batch([_mem("a" * 12, "2025-01-01",
                                [_fact("我", "居住地", "广州天河", "2025-01-01")])],
                           existing_ids=set())
        ok("关时：mark_batch 返回 None（调用方不加字段）", rep is None)
        ok("关时：不建表", W.rows() == [])
        resp = {"items": [{"memory_id": "a" * 12, "summary": "x"}]}
        out = C.attach(resp)
        ok("关时：attach 返回同一个对象", out is resp)
        ok("关时：交付逐字不变",
           json.dumps(out, ensure_ascii=False) == json.dumps(resp, ensure_ascii=False))


# ---------------------------------------------------------------- ② 明确改值才触发
def test_g1_only_on_explicit_change():
    with Flags(g1="1"):
        _fresh_db()
        m1 = _mem("m1" * 6, "2025-02-03",
                  [_fact("我", "居住地", "广州天河", "2025-02-03",
                         "我住在广州天河。")])
        rep = _write(m1)
        ok("第一条：标 current、无边",
           rep["current"] == 1 and rep["superseded"] == 0 and rep["edges"] == 0)
        ok("第一条：status=current", _rows("m1" * 6)[0]["status"] == "current")

        # 同值重复（同一 slot 第二次说同一个值）→ 不标、不建边
        m2 = _mem("m2" * 6, "2025-02-10",
                  [_fact("我", "居住地", "广州天河", "2025-02-10",
                         "我住在广州天河。")])
        rep = _write(m2)
        ok("同值重复：skipped_same_value=1", rep["skipped_same_value"] == 1)
        ok("同值重复：新条目不标", _rows("m2" * 6) == [])
        ok("同值重复：旧条目仍 current", _rows("m1" * 6)[0]["status"] == "current")
        ok("同值重复：不建边", W.stats()["edges"] == 0)

        # 别名同值（开启↔开 这一类）也不许当成换值
        m3 = _mem("m3" * 6, "2025-02-11",
                  [_fact("我", "存储方案", "本地 SQLite", "2025-02-11")])
        _write(m3)
        m4 = _mem("m4" * 6, "2025-02-12",
                  [_fact("我", "存储方案", "本地SQLite", "2025-02-12")])
        rep = _write(m4)
        ok("同值（去空白后相同）：不标", rep["skipped_same_value"] == 1 and _rows("m4" * 6) == [])

        # 第二个不同值 → 旧 superseded / 新 current / 一条边
        m5 = _mem("m5" * 6, "2025-02-25",
                  [_fact("我", "居住地", "佛山南海", "2025-02-25",
                         "后来我住在佛山南海。")])
        rep = _write(m5)
        ok("明确改值：superseded+1 / current+1 / edges=1",
           rep["superseded"] == 1 and rep["current"] == 1 and rep["edges"] == 1)
        old = _rows("m1" * 6)[0]
        new = _rows("m5" * 6)[0]
        ok("旧条目 status=superseded", old["status"] == "superseded")
        ok("旧条目 superseded_by 指向新记忆", old["superseded_by"] == "m5" * 6)
        ok("旧条目 superseded_at = 新值日期", old["superseded_at"] == "2025-02-25")
        ok("新条目 status=current", new["status"] == "current")
        ok("新条目无 superseded_by", not new["superseded_by"])
        e = W.edges()
        ok("边只有一条", len(e) == 1)
        ok("边两端正确",
           e[0]["old_memory_id"] == "m1" * 6 and e[0]["new_memory_id"] == "m5" * 6)
        ok("边带逐字证据",
           json.loads(e[0]["basis"])[0]["new_quote"] == "后来我住在佛山南海。")

        # 第三个不同值 → 链继续（旧 current 变 superseded）
        m6 = _mem("m6" * 6, "2025-03-27",
                  [_fact("我", "居住地", "深圳南山", "2025-03-27", "再后来我住在深圳南山。")])
        _write(m6)
        got = {r["memory_id"]: r["status"] for r in W.rows()
               if r["attribute"] == "居住地"}
        ok("三值链：m1/m5 作废、m6 现行",
           got == {"m1" * 6: "superseded", "m5" * 6: "superseded", "m6" * 6: "current"}, got)
        ok("三值链：两条边", W.stats()["edges"] == 2)

        # 没有 facts 的记忆 → 不标
        rep = _write(_mem("m7" * 6, "2025-03-28"))
        ok("无 facts：一行都不标",
           rep["current"] == 0 and rep["superseded"] == 0 and _rows("m7" * 6) == [])


# ---------------------------------------------------------------- ③ 不猜 / 丢非法
def test_g1_no_guessing():
    with Flags(g1="1"):
        _fresh_db()
        ok("属性不在闭集（会议时长）→ 丢",
           _write(_mem("n1" * 6, "2025-01-01",
                       [_fact("我", "会议时长", "三个小时", "2025-01-01")]))["dropped_invalid"] == 1)
        ok("source_quote 为空 → 丢",
           _write(_mem("n2" * 6, "2025-01-02",
                       [_fact("我", "居住地", "广州天河", "2025-01-02", "")]))["dropped_invalid"] == 1)
        ok("subject 为空 → 丢",
           _write(_mem("n3" * 6, "2025-01-03",
                       [_fact("", "居住地", "广州天河", "2025-01-03")]))["dropped_invalid"] == 1)
        ok("非法 fact 一律没进表", W.rows() == [])

        # 日期倒退：新值比旧值早 → 不建边（写序与日期矛盾时不判）
        _write(_mem("n4" * 6, "2025-06-01",
                    [_fact("我", "主食", "米饭为主", "2025-06-01")]))
        rep = _write(_mem("n5" * 6, "2025-01-01",
                          [_fact("我", "主食", "低碳水", "2025-01-01")]))
        ok("日期倒退：skipped_out_of_order=1", rep["skipped_out_of_order"] == 1)
        ok("日期倒退：不建边", W.stats()["edges"] == 0)
        ok("日期倒退：旧条目仍 current", _rows("n4" * 6)[0]["status"] == "current")
        ok("日期倒退：新条目未标", _rows("n5" * 6) == [])


# ---------------------------------------------------------------- ④ 不做历史回填
def test_no_backfill():
    with Flags(g1="1"):
        _fresh_db()
        m = _mem("h1" * 6, "2025-01-01", [_fact("我", "居住地", "广州天河", "2025-01-01")])
        S.bulk_insert([m])                      # 我直接写进库，不带 status（模拟历史数据）
        rep = W.mark_batch([m], existing_ids={"h1" * 6})
        ok("写前已存在 → skipped_existing=1", rep["skipped_existing"] == 1)
        ok("写前已存在 → 不标", W.rows() == [])
        rep2 = W.mark_batch([m], existing_ids=W.snapshot_ids())
        ok("snapshot_ids 口径同样跳过", rep2["skipped_existing"] == 1 and W.rows() == [])


# ---------------------------------------------------------------- ⑤ G2 无冲突不加行
def _status_fixture():
    """建一套 status：居住地（1 现行 + 1 作废）与主食（只有现行）。"""
    with Flags(g1="1"):
        _fresh_db()
        _write(_mem("o1" * 6, "2025-02-03", [_fact("我", "居住地", "广州天河", "2025-02-03")]))
        _write(_mem("o2" * 6, "2025-04-15", [_fact("我", "居住地", "佛山禅城", "2025-04-15")]))
        _write(_mem("o3" * 6, "2025-05-05", [_fact("我", "主食", "米饭为主", "2025-05-05")]))


def test_g2_no_conflict_no_line():
    _status_fixture()
    with Flags(g2="1"):
        # 只有 current（主食一条）→ 不加行
        resp = {"items": [{"memory_id": "o3" * 6, "summary": "主食"}]}
        before = copy.deepcopy(resp)
        out = C.attach(resp)
        ok("只有 current：不加 status / 不加行",
           "superseded_note" not in out["items"][0] and "status" not in out["items"][0])
        ok("只有 current：items 不变", json.dumps(out, ensure_ascii=False)
           == json.dumps(before, ensure_ascii=False))

        # 只有 superseded（作废旧值单独命中）→ 不加行
        resp2 = {"items": [{"memory_id": "o1" * 6, "summary": "旧住址"}]}
        out2 = C.attach(copy.deepcopy(resp2))
        ok("只有 superseded：不加行",
           "superseded_note" not in out2["items"][0] and "status" not in out2["items"][0])

        # 两个不同键的 current → 不串槽、不加行
        resp3 = {"items": [{"memory_id": "o2" * 6}, {"memory_id": "o3" * 6}]}
        out3 = C.attach(copy.deepcopy(resp3))
        ok("不同键：不串槽（无 conflict_delivery 段）", "conflict_delivery" not in out3)
        ok("不同键：顺序不变", [i["memory_id"] for i in out3["items"]]
           == ["o2" * 6, "o3" * 6])

        # 没有命中的 status（随便一条记忆）→ 不加行
        out4 = C.attach({"items": [{"memory_id": "zzz"}]})
        ok("无 status 依据：不加字段", "conflict_delivery" not in out4 and "status" not in out4["items"][0])


# ---------------------------------------------------------------- ⑥ G2 有冲突
def test_g2_conflict_delivery():
    _status_fixture()
    with Flags(g2="1"):
        # 旧值排在现行前面（最坏情况）→ 现行要提到前面
        resp = {"items": [{"memory_id": "o1" * 6, "summary": "旧住址广州天河"},
                          {"memory_id": "o3" * 6, "summary": "主食米饭"},
                          {"memory_id": "o2" * 6, "summary": "现行佛山禅城"}]}
        out = C.attach(resp)
        ids = [i["memory_id"] for i in out["items"]]
        ok("现行被提到旧值之前", ids.index("o2" * 6) < ids.index("o1" * 6), ids)
        ok("不删旧值（条数不变）", len(out["items"]) == 3)
        cur = next(i for i in out["items"] if i["memory_id"] == "o2" * 6)
        old = next(i for i in out["items"] if i["memory_id"] == "o1" * 6)
        ok("现行标 status=current", cur.get("status") == "current")
        ok("旧值标 status=superseded", old.get("status") == "superseded")
        ok("附一行旧值说明（含值 + 作废日）",
           cur.get("superseded_note") == "另有旧值：广州天河（2025-04-15 已作废）",
           cur.get("superseded_note"))
        ok("旧值那条没有说明行", "superseded_note" not in old)
        ok("摘要文本一个字没改", cur["summary"] == "现行佛山禅城" and old["summary"] == "旧住址广州天河")
        ok("计数段 n_slots=1", out["conflict_delivery"]["n_slots"] == 1)

        # 关掉 → 同一个 resp 原样返回（逐字一致）
    with Flags(g2="0"):
        resp2 = {"items": [{"memory_id": "o1" * 6}, {"memory_id": "o2" * 6}]}
        snap = json.dumps(resp2, ensure_ascii=False)
        out2 = C.attach(resp2)
        ok("关时返回同一个对象", out2 is resp2)
        ok("关时逐字一致", json.dumps(out2, ensure_ascii=False) == snap)


# ---------------------------------------------------------------- ⑦ 一条记忆多个 fact
def test_g2_multi_fact_roles():
    """同一条记忆对 A 属性现行、对 B 属性作废 → 标签取「现行」，不许自相矛盾。"""
    with Flags(g1="1"):
        _fresh_db()
        # p1（旧主食）→ p2（新主食，现行）；p2 同时带一条「状态」事实，后被 p3 取代
        _write(_mem("p1" * 6, "2025-01-01", [_fact("我", "主食", "米饭为主", "2025-01-01")]))
        _write(_mem("p2" * 6, "2025-02-01", [_fact("我", "主食", "恢复吃米饭但减量",
                                                   "2025-02-01")]))
        _write(_mem("p3" * 6, "2025-03-01", [_fact("我", "状态", "很差", "2025-03-01")]))
        from services.B3_header_engine.sqlite_store import get_conn
        conn = get_conn()
        # 手工补 p2 的「状态」行（已被 p3 作废）—— 模拟 9B 抽到噪声 fact 的真实情形
        conn.execute(
            "INSERT INTO fact_status (memory_id, subject_key, subject, attribute, value, "
            "value_date, status, superseded_by, superseded_at, seq, source_quote, marked_at) "
            "VALUES (?, '__self__', '我', '状态', '脑子有点木', '2025-02-01', 'superseded', "
            "?, '2025-03-01', 1, 'q', 'x')", ("p2" * 6, "p3" * 6))
        conn.commit()
        conn.close()
    with Flags(g2="1"):
        resp = {"items": [{"memory_id": "p1" * 6}, {"memory_id": "p2" * 6},
                          {"memory_id": "p3" * 6}]}
        out = C.attach(resp)
        by_id = {i["memory_id"]: i for i in out["items"]}
        ok("多角色记忆：现行优先（不被后写的作废组覆盖）",
           by_id["p2" * 6].get("status") == "current", by_id["p2" * 6])
        ok("多角色记忆：仍带旧值说明行",
           by_id["p2" * 6].get("superseded_note") == "另有旧值：米饭为主（2025-02-01 已作废）",
           by_id["p2" * 6].get("superseded_note"))
        ok("作废旧值那条标 superseded", by_id["p1" * 6].get("status") == "superseded")
        ok("作废旧值那条没有说明行", "superseded_note" not in by_id["p1" * 6])


def main() -> int:
    test_default_off()
    test_g1_only_on_explicit_change()
    test_g1_no_guessing()
    test_no_backfill()
    test_g2_no_conflict_no_line()
    test_g2_conflict_delivery()
    test_g2_multi_fact_roles()
    print(f"\n全部通过：{PASS} 项")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
