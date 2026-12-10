# -*- coding: utf-8 -*-
"""温记忆 facts 接入回归测试（2026-12-08）。

覆盖五件事：
1. 开关**默认关**；关时 prompt 与接入前逐字一致（硬编码 sha256）。
2. 关时 payload / warm_to_memory 字典没有 facts/raw_excerpt/status 三个新键。
3. 开时 source_quote 逐字校验（允许去空白）、受控属性归一、越界丢弃、1~5 条、可空。
4. B3：facts/raw_excerpt 落库；FTS 索引文本 = summary+entities（关） / +facts（开）；
   raw_excerpt 永不进 FTS。
5. 回退：关掉后重索引，facts 数据还在库里，但索引文本逐字回到旧形态。

跑法：python test/test-warm-facts.py
"""
import hashlib
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
V2 = os.path.abspath(os.path.join(HERE, "..", "v2"))
sys.path.insert(0, V2)

from services.shared import features  # noqa: E402
from services.B2_warm_extract import facts as F  # noqa: E402
from services.B2_warm_extract import warm_extractor as W  # noqa: E402
from services.B2_warm_extract.protocol import build_prompt, validate  # noqa: E402
from services.B3_header_engine import sqlite_store as S  # noqa: E402
from services.B3_header_engine import warm_indexer as WI  # noqa: E402

PASS = 0


def ok(name, cond, detail=""):
    global PASS
    if not cond:
        print(f"FAIL {name} {detail}")
        raise SystemExit(1)
    PASS += 1
    print(f"OK {name}")


class Env:
    """临时设置/清空 LIBMEM_WARM_FACTS，并刷 features 缓存。

    2026-12-10 起 warm_facts 默认开：验「关」的行为要用 `disable=True`
    （LIBMEM_DISABLE=warm_facts），不能再靠「不设 env」。
    """

    def __init__(self, value=None, disable=False):
        self.value = value
        self.disable = disable
        self.old = os.environ.get("LIBMEM_WARM_FACTS")
        self.old_disable = os.environ.get("LIBMEM_DISABLE")

    def __enter__(self):
        if self.value is None:
            os.environ.pop("LIBMEM_WARM_FACTS", None)
        else:
            os.environ["LIBMEM_WARM_FACTS"] = self.value
        if self.disable:
            os.environ["LIBMEM_DISABLE"] = "warm_facts"
        features.reset_cache()
        F.enabled()
        return self

    def __exit__(self, *exc):
        if self.old is None:
            os.environ.pop("LIBMEM_WARM_FACTS", None)
        else:
            os.environ["LIBMEM_WARM_FACTS"] = self.old
        if self.old_disable is None:
            os.environ.pop("LIBMEM_DISABLE", None)
        else:
            os.environ["LIBMEM_DISABLE"] = self.old_disable
        features.reset_cache()


ENTRY = {
    "id": "cold-123",
    "user": "我每周跑步三次。后来我改成单车发电，每次四十分钟。",
    "assistant": "记下了。",
    "session_id": "sess-1",
}
ORIGINAL = ENTRY["user"] + "\n" + ENTRY["assistant"]


def test_default_on_and_off_prompt_identical():
    with Env(None):
        ok("默认开：features.warm_facts=true", features.enabled("warm_facts") is True)
        ok("默认开：facts.enabled()=true", F.enabled() is True)
    with Env(None, disable=True):
        ok("关（LIBMEM_DISABLE）：facts.enabled()=false", F.enabled() is False)
        p = W._protocol_prompt("用户测试原文", "助手测试回复")
        # 接入前（2026-12-08 18:38 快照）的 prompt 逐字哈希
        ok("关时 prompt 逐字一致",
           hashlib.sha256(p.encode("utf-8")).hexdigest()
           == "09aa031a53d55323be14cf2e65b3679bca8420eaa4c3a3ca74830d7ac98b8c8a",
           f"len={len(p)}")
        ok("关时 prompt 不含 facts 段", "facts" not in p)
        ok("关时 build_prompt 默认与旧调用逐字一致",
           build_prompt("u", "a", ["研究", "决策"], "判据") ==
           build_prompt("u", "a", ["研究", "决策"], "判据", facts_vocab=None))


def test_prompt_on_has_vocab():
    with Env("1"):
        p = W._protocol_prompt("u", "a")
        ok("开时 prompt 含 facts 段", "facts" in p and "source_quote" in p)
        ok("开时 prompt 含受控属性词表",
           all(x in p for x in ("居住地", "通勤方式", "主食", "锻炼方式", "存储方案")))
        ok("开时 prompt 明说越界丢弃", "会被丢弃" in p)


def test_payload_off_identical():
    result = {"task_type": "验证", "summary": "用户说了锻炼的事。",
              "topics": ["锻炼"], "entities": ["跑步"], "relations": [],
              "temporal": [], "drafted": False}
    with Env(None, disable=True):
        payload, stats = W._payload_from_result(dict(result), ENTRY, "2025-09-28", "uid-1")
    expected = set(result) | {"id", "ref", "callCount", "createdAt",
                              "source_date", "session_id"}
    ok("关时 payload 无新键", set(payload) == expected,
       f"extra={set(payload) - expected}")
    ok("关时 payload 无 facts/raw_excerpt/status",
       not ({"facts", "raw_excerpt", "status"} & set(payload)))
    ok("关时 source_quote 统计为空", stats is None)
    ok("关时 ref/id 等旧字段不变",
       payload["ref"] == "2025-09-28#cold-123" and payload["session_id"] == "sess-1")


def test_validate_facts_rules():
    raw = [
        # 1. 逐字（去空白后一致）→ 收；属性用别名「发电方式」归一为「锻炼方式」
        {"subject": "我", "attribute": "发电方式", "value": "单车发电，每次四十分钟",
         "date": "2025-09-28", "source_quote": "后来我改成 单车发电，\n每次四十分钟。"},
        # 2. 改写过的引文（原文是「每周跑步三次」）→ 丢
        {"subject": "我", "attribute": "锻炼方式", "value": "每周跑三次",
         "date": "2025-09-28", "source_quote": "我每周跑三次。"},
        # 3. 属性不在受控词表 → 丢
        {"subject": "楼下的肠粉店", "attribute": "味道评价", "value": "不如以前",
         "date": "2025-09-28", "source_quote": "记下了。"},
        # 4. 逐字但属性可归一（最后居住地 → 居住地）
        {"subject": "我", "attribute": "最后居住地", "value": "佛山禅城",
         "date": "2025-04-15", "source_quote": "我住在佛山禅城。"},
        # 5. 空 value → 丢
        {"subject": "我", "attribute": "主食", "value": "", "source_quote": "我每周跑步三次。"},
        # 6. 重复 1 → 去重
        {"subject": "我", "attribute": "锻炼方式", "value": "单车发电，每次四十分钟",
         "date": "2025-09-28", "source_quote": "后来我改成单车发电，每次四十分钟。"},
    ]
    original = ("我住在佛山禅城。我每周跑步三次。"
                "后来我改成单车发电，每次四十分钟。记下了。")
    got, st = F.validate_facts(raw, original, "2025-09-28")
    ok("facts 只留逐字且属性受控的条", len(got) == 2, f"got={got}")
    ok("别名发电方式→锻炼方式", got[0]["attribute"] == "锻炼方式")
    ok("别名最后居住地→居住地", got[1]["attribute"] == "居住地")
    ok("引文改写被丢弃", st["dropped_quote"] == 1)
    ok("属性越界被丢弃", st["dropped_attribute"] == 1)
    ok("空值被丢弃", st["dropped_missing"] == 1)
    ok("重复被去重", st["deduped"] == 1)
    ok("quote 通过率分子分母正确",
       st["quote_checked"] == 5 and st["quote_pass"] == 4, json.dumps(st, ensure_ascii=False))
    ok("越界属性留证据", "味道评价" in st["offvocab_attrs"])


def test_facts_cap_and_empty():
    orig = "。".join(f"值{i}" for i in range(8)) + "。"
    raw = [{"subject": "我", "attribute": "数量", "value": f"值{i}",
            "source_quote": f"值{i}。"} for i in range(8)]
    got, st = F.validate_facts(raw, orig, "2025-01-01")
    ok("facts 上限 5 条", len(got) == 5 and st["truncated"] == 3)
    got, st = F.validate_facts([], orig, "2025-01-01")
    ok("facts 可空", got == [] and st["input"] == 0)
    got, st = F.validate_facts(None, orig, "2025-01-01")
    ok("facts 非数组按空处理", got == [])


def test_raw_excerpt():
    with Env("1"):
        payload, _ = W._payload_from_result(
            {"summary": "锻炼方式变了。", "facts": [
                {"subject": "我", "attribute": "锻炼方式", "value": "单车发电，每次四十分钟",
                 "date": "2025-09-28", "source_quote": "后来我改成单车发电，每次四十分钟。"}]},
            ENTRY, "2025-09-28", "uid-2")
    ok("开时 facts 落 payload", len(payload["facts"]) == 1)
    ok("开时 status=unknown", payload["status"] == "unknown")
    ok("raw_excerpt 是原文逐字片段", payload["raw_excerpt"] in ORIGINAL,
       payload["raw_excerpt"])
    ok("raw_excerpt ≤300 字", len(payload["raw_excerpt"]) <= 300)
    ok("raw_excerpt 含承载 fact 的句子", "单车发电" in payload["raw_excerpt"])
    long_text = "甲" * 400
    ex = F.build_raw_excerpt(long_text, [])
    ok("raw_excerpt 兜底也 ≤300", len(ex) <= 300 and ex == "甲" * 300)


def test_vocab_parity():
    from services.B8_catalog.state_declarations import ATTRS
    ok("技术属性与 state_declarations.ATTRS 完全一致",
       tuple(F._TECH_ATTRS) == tuple(ATTRS.keys()),
       f"{F._TECH_ATTRS} vs {tuple(ATTRS)}")
    ok("受控词表无重复", len(F.ATTRIBUTES) == len(set(F.ATTRIBUTES)))


def _fresh_db():
    tmp = tempfile.mkdtemp(prefix="libmem-facts-test-")
    db = os.path.join(tmp, "header.db")
    S._get_db_path = lambda: db
    S.init_db(db)
    return db


def _mem(mid, summary, entities, facts=None, raw_excerpt=""):
    m = {"memory_id": mid, "layer": "cold", "content_path": "",
         "summary": summary, "task_type": "其他", "session_id": "",
         "time_bucket": "2025-09", "core_entities": entities, "relations": [],
         "source_date": "2025-09-28"}
    if facts is not None:
        m["facts"] = facts
        m["raw_excerpt"] = raw_excerpt
    return m


def test_b3_columns_and_index():
    db = _fresh_db()
    facts = [{"subject": "我", "attribute": "锻炼方式", "value": "单车发电",
              "date": "2025-09-28", "source_quote": "后来我改成单车发电，每次四十分钟。"}]
    m_on = _mem("b" * 12, "用户说了锻炼的事。", [],
                facts=facts, raw_excerpt="后来我改成单车发电，每次四十分钟。")
    m_off = _mem("a" * 12, "用户住在广州天河。", [])

    with Env("1"):
        S.bulk_insert([m_on, m_off])
        ok("B3 落 facts/raw_excerpt",
           S.fts_rebuild() == 2)
        conn = S.get_conn(db)
        row = conn.execute("SELECT facts, raw_excerpt FROM memories WHERE memory_id=?",
                           ("b" * 12,)).fetchone()
        conn.close()
        ok("facts 以 JSON 落库", json.loads(row["facts"])[0]["value"] == "单车发电")
        ok("raw_excerpt 落库", row["raw_excerpt"].startswith("后来我改成单车发电"))

        # 开：fact 的词（单车发电）已在 FTS；摘要里没有这个词
        hits = S.fts_search("单车发电", k=5)
        ok("开时 facts 进 FTS", "b" * 12 in hits, hits)
        # raw_excerpt 里独有的词（四十分钟）不在 fact value 里，不应进 FTS
        hits_sel = S.fts_search("四十分钟", k=5)
        ok("raw_excerpt 不进 FTS", "b" * 12 not in hits_sel, hits_sel)

    with Env(None, disable=True):
        fts = S.fts_rebuild()
        ok("关时 FTS 重建成功", fts == 2)
        hits = S.fts_search("单车发电", k=5)
        ok("关时 facts 词退出 FTS", "b" * 12 not in hits, hits)
        # 数据还在（回滚的是行为，不是数据）
        conn = S.get_conn(db)
        row = conn.execute("SELECT facts FROM memories WHERE memory_id=?",
                           ("b" * 12,)).fetchone()
        conn.close()
        ok("关时 facts 数据仍在库里", json.loads(row["facts"])[0]["value"] == "单车发电")

        # 旧路径 upsert（温层没有 facts 字段）不得冲掉库里 facts
        S.bulk_insert([_mem("b" * 12, "用户说了锻炼的事。", [])])
        conn = S.get_conn(db)
        row = conn.execute("SELECT facts FROM memories WHERE memory_id=?",
                           ("b" * 12,)).fetchone()
        conn.close()
        ok("关时旧 upsert 不冲掉已有 facts", json.loads(row["facts"])[0]["value"] == "单车发电")


def test_warm_to_memory_switch():
    with Env(None, disable=True):
        m = WI.warm_to_memory({"source_date": "2025-09-28", "ref": "2025-09-28#cold-123",
                               "summary": "用户说了锻炼的事。", "entities": ["跑步"]})
        ok("关时 warm_to_memory 无 facts/raw_excerpt 键",
           "facts" not in m and "raw_excerpt" not in m)
    with Env("1"):
        m = WI.warm_to_memory({"source_date": "2025-09-28", "ref": "2025-09-28#cold-123",
                               "summary": "用户说了锻炼的事。", "entities": ["跑步"],
                               "facts": [{"subject": "我", "attribute": "锻炼方式",
                                          "value": "跑步", "source_quote": "我每周跑步三次。"}],
                               "raw_excerpt": "我每周跑步三次。"})
        ok("开时 warm_to_memory 映射 facts", m.get("facts") and
           m["facts"][0]["attribute"] == "锻炼方式")
        ok("开时 warm_to_memory 映射 raw_excerpt", m.get("raw_excerpt") == "我每周跑步三次。")


def main():
    test_default_on_and_off_prompt_identical()
    test_prompt_on_has_vocab()
    test_payload_off_identical()
    test_validate_facts_rules()
    test_facts_cap_and_empty()
    test_raw_excerpt()
    test_vocab_parity()
    test_b3_columns_and_index()
    test_warm_to_memory_switch()
    print(f"\n温记忆 facts 接入：{PASS} 项全过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
