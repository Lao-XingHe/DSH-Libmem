# -*- coding: utf-8 -*-
"""G1 属性层补丁回归测试（2026-12-10，`docs/reports/G1-90验收-20261210.md`）。

覆盖三件事（对应验收任务的三条单测要求）：
1. **别名命中**：`跑步频率`/`存储策略`/`饮品习惯` 收进闭集；裸 `习惯` 按上下文定
   （上下文不足或有歧义 → 丢，不猜）；精确属性名（如 `饮食习惯`）不被上下文兜底改道。
2. **开放值属性不建边**：`状态`/`名称`/`健康状况` 一律 0 行 0 边，且**不影响**同一条
   记忆上的其他属性（可沿革属性照常打标）。
3. **关时逐字一致**：G1 关 → `mark_batch` 返回 None、库里不建表、0 行；G2 关 →
   `attach` 返回同一个对象、JSON 逐字相同（这一条对补丁前后都必须成立）。

跑法：python test/test-g1-attr-patch.py
"""
import json
import os
import sqlite3
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
V2 = os.path.abspath(os.path.join(HERE, "..", "v2"))
sys.path.insert(0, V2)

from services.shared import features  # noqa: E402
from services.B2_warm_extract import facts as F  # noqa: E402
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
    """临时置位沙箱开关（G1/G2），并刷 features 缓存。"""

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
    tmp = tempfile.mkdtemp(prefix="libmem-g1attr-test-")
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
    S.bulk_insert([mem])
    return W.mark_batch([mem], existing_ids=existing or set())


def _rows(mid=None):
    return (W.status_map(None, [mid]).get(mid) or []) if mid else W.rows()


# ---------------------------------------------------------------- ① 别名命中
def test_aliases():
    ok("跑步频率 → 锻炼方式", F.canonical_attribute("跑步频率") == "锻炼方式",
       F.canonical_attribute("跑步频率"))
    ok("存储策略 → 存储方案", F.canonical_attribute("存储策略") == "存储方案",
       F.canonical_attribute("存储策略"))
    ok("饮品习惯 → 咖啡", F.canonical_attribute("饮品习惯") == "咖啡",
       F.canonical_attribute("饮品习惯"))
    # 精确属性名不被「习惯」兜底改道
    ok("饮食习惯 仍是饮食习惯", F.canonical_attribute("饮食习惯") == "饮食习惯",
       F.canonical_attribute("饮食习惯"))
    ok("咖啡 仍是咖啡", F.canonical_attribute("咖啡") == "咖啡")
    # 词表外的写法照样丢（别名没有把闭集打开）
    ok("味道评价 → 仍丢弃", F.canonical_attribute("味道评价") == "")
    ok("整理对象 → 仍丢弃", F.canonical_attribute("整理对象") == "")


def test_bare_habit_by_context():
    ok("裸习惯 + 咖啡上下文 → 咖啡",
       F.canonical_attribute("习惯", context={"value": "每天两杯美式"}) == "咖啡",
       F.canonical_attribute("习惯", context={"value": "每天两杯美式"}))
    ok("裸习惯 + 原句上下文 → 咖啡",
       F.canonical_attribute("习惯", {"source_quote": "后来我戒了咖啡，改喝淡茶。"}) == "咖啡")
    ok("裸习惯 + 锻炼上下文 → 锻炼方式",
       F.canonical_attribute("习惯", {"value": "每周跑步三次"}) == "锻炼方式")
    ok("裸习惯 + 存储上下文 → 存储方案",
       F.canonical_attribute("习惯", {"value": "本地为主，云端只做备份"}) == "存储方案")
    ok("裸习惯 + 无上下文 → 丢弃（不猜）", F.canonical_attribute("习惯") == "")
    ok("裸习惯 + 空上下文 → 丢弃", F.canonical_attribute("习惯", {"value": ""}) == "")
    # 歧义（同时命中咖啡与锻炼）→ 丢，不按顺序挑一个
    ok("裸习惯 + 歧义上下文 → 丢弃",
       F.canonical_attribute("习惯", {"value": "跑步后喝美式"}) == "",
       F.canonical_attribute("习惯", {"value": "跑步后喝美式"}))
    ok("裸习惯 + 无关上下文 → 丢弃",
       F.canonical_attribute("习惯", {"value": "今天开会开了三个小时"}) == "")


def test_validate_facts_uses_context():
    original = "我每天两杯美式。"
    got, st = F.validate_facts(
        [_fact("用户", "习惯", "每天两杯美式", "2026-02-02", "我每天两杯美式。")], original)
    ok("validate_facts：裸习惯靠上下文收进 咖啡",
       len(got) == 1 and got[0]["attribute"] == "咖啡", got)
    ok("validate_facts：上下文兜底计数 =1", st["attr_via_context"] == 1, st)
    got2, st2 = F.validate_facts(
        [_fact("用户", "习惯", "开会三小时", "2026-02-02", "今天开会开了三个小时")],
        "今天开会开了三个小时，脑子有点木。")
    ok("validate_facts：上下文定不下来 → 丢", got2 == [] and st2["dropped_attribute"] == 1)
    ok("validate_facts：白名单写法 attr_via_context=0",
       F.validate_facts([_fact("我", "跑步频率", "每周三次", "2025-09-28",
                               "我每周跑步三次。")], "我每周跑步三次。")[1]["attr_via_context"] == 0)


# ---------------------------------------------------------------- ② 开放值属性不建边
def test_open_value_attrs_no_edges():
    with Flags(g1="1"):
        _fresh_db()
        rep = _write(_mem("s1" * 6, "2025-01-01",
                          [_fact("我", "状态", "脑子有点木", "2025-01-01")]))
        ok("状态：不建行", rep["skipped_non_succession"] == 1 and _rows() == [], rep)
        rep = _write(_mem("s2" * 6, "2025-02-01",
                          [_fact("我", "状态", "很差", "2025-02-01")]))
        ok("状态：第二个值也不建边（0 行 0 边）",
           W.stats()["edges"] == 0 and W.rows() == [] and rep["superseded"] == 0)
        # 名称 / 健康状况 同样拦
        _write(_mem("s3" * 6, "2025-03-01", [_fact("我", "名称", "小张", "2025-03-01")]))
        _write(_mem("s4" * 6, "2025-04-01", [_fact("我", "名称", "老张", "2025-04-01")]))
        _write(_mem("s5" * 6, "2025-05-01", [_fact("我", "健康状况", "感冒", "2025-05-01")]))
        _write(_mem("s6" * 6, "2025-06-01", [_fact("我", "健康状况", "好了", "2025-06-01")]))
        ok("名称/健康状况：也不建行不建边",
           W.rows() == [] and W.stats()["edges"] == 0, W.stats())
        ok("黑名单属性在常量里可见",
           {"状态", "名称", "健康状况"} <= set(W.NON_SUCCESSION_ATTRS))
        ok("可沿革属性不在黑名单里",
           not ({"居住地", "主食", "通勤方式", "锻炼方式", "存储方案", "咖啡"}
                & set(W.NON_SUCCESSION_ATTRS)))


def test_blacklist_does_not_block_other_facts():
    """一条记忆同时带「状态」噪声 + 真槽事实 → 真槽照常打标、状态不沾边。"""
    with Flags(g1="1"):
        _fresh_db()
        _write(_mem("t1" * 6, "2025-01-01",
                    [_fact("我", "主食", "米饭为主", "2025-01-01"),
                     _fact("我", "状态", "脑子有点木", "2025-01-01")]))
        _write(_mem("t2" * 6, "2025-02-01",
                    [_fact("我", "主食", "低碳水", "2025-02-01"),
                     _fact("我", "状态", "很差", "2025-02-01")]))
        rows = W.rows()
        ok("只建了主食两行（状态一行都没有）",
           len(rows) == 2 and {r["attribute"] for r in rows} == {"主食"}, rows)
        ok("主食建了一条边", W.stats()["edges"] == 1)
        ok("主食现行在新那条", _rows("t2" * 6)[0]["status"] == "current")
        # G2 看不到状态 → 不会把它当冲突交付出去
        with Flags(g2="1"):
            resp = {"items": [{"memory_id": "t1" * 6}, {"memory_id": "t2" * 6}]}
            out = C.attach(resp)
            notes = [i.get("superseded_note", "") for i in out["items"]]
            ok("G2 说明行里没有噪声值",
               all("脑子有点木" not in n and "很差" not in n for n in notes), notes)
            ok("G2 仍按主食给出现行说明",
               "另有旧值：米饭为主" in "".join(notes), notes)


# ---------------------------------------------------------------- ③ 关时逐字一致
def test_off_mode_identical():
    with Flags(g1="0"):
        db = _fresh_db()
        rep = W.mark_batch([_mem("o1" * 6, "2025-01-01",
                                 [_fact("我", "习惯", "每天两杯美式", "2025-01-01")])],
                           existing_ids=set())
        ok("G1 关：mark_batch 返回 None", rep is None)
        conn = sqlite3.connect(db)
        try:
            has = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                               "AND name='fact_status'").fetchone()
        finally:
            conn.close()
        ok("G1 关：不建 fact_status 表", has is None)
        ok("G1 关：0 行", W.rows() == [])
    with Flags(g2="0"):
        resp = {"items": [{"memory_id": "o1" * 6, "summary": "x"}], "tokens_used": 1}
        snap = json.dumps(resp, ensure_ascii=False, sort_keys=True)
        out = C.attach(resp)
        ok("G2 关：返回同一个对象", out is resp)
        ok("G2 关：JSON 逐字一致",
           json.dumps(out, ensure_ascii=False, sort_keys=True) == snap)
    # 不开开关时，canonical_attribute 的行为与补丁前一致（别名是唯一新增的「开」路径）
    features.reset_cache()
    ok("无开关时 exact 属性不变", F.canonical_attribute("居住地") == "居住地")
    ok("无开关时越界属性仍丢弃", F.canonical_attribute("会议时长") == "")


def main() -> int:
    test_aliases()
    test_bare_habit_by_context()
    test_validate_facts_uses_context()
    test_open_value_attrs_no_edges()
    test_blacklist_does_not_block_other_facts()
    test_off_mode_identical()
    print(f"\n全部通过：{PASS} 项")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
