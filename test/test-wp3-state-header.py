# -*- coding: utf-8 -*-
"""WP3.2 读路径状态头 · 机制断言（2026-12-04，三项交付书 §3.2/§3.3 验收 #5#7）

**判据（脚本断言，不看模型回复）**
    1. 开关关：`memory_search` 结果里**没有** `state_header`，两次运行逐字一致；
    2. 开关开：命中「同一 work 出现第二个值」的条目会带 `state_header`；
    3. **无指针断言 = 0**：evidence 每条必须有 memory_id + content_path +
       char_start + char_end + snippet，且 `content_path[char_start:char_end]`
       切出来能反算回同一个 memory_id（指针真的能复核）；
    4. **只加段**：items 条数 / 顺序 / 摘要与开关关时完全一致；`tokens_used` 不变；
    5. **不编造**：没有命中 work、空结果、小样本都不崩且不出状态段；
       未确认被推翻的旧条目（is_current=0 但无 superseded_by / valid_to）**不进 expired**；
    6. 格式：JSON 可序列化；snippet ≤700 字；T 增量 ≤ 原交付字符 ×20%。

**跑法**
    python test/test-wp3-state-header.py

**隔离**：`SHUFANG_DATA_DIR` 指临时目录（config/header.db/冷库原文全在临时目录），
测试结束整目录删除 —— 不碰 `v2/data` 一个字节。
"""
import copy
import json
import os
import shutil
import sys
import tempfile

# 必须在 import services 之前设：loader 在导入期解析 BASE_DIR
TMP = tempfile.mkdtemp(prefix="libmem-wp3-state-header-")
os.environ["SHUFANG_DATA_DIR"] = TMP
os.environ.pop("LIBMEM_DISABLE", None)
for _k in ("LIBMEM_STATE_HEADER_BUDGET", "LIBMEM_STATE_HEADER_SNIPPET",
           "LIBMEM_STATE_HEADER_MAX_WORKS", "LIBMEM_STATE_HEADER_MAX_EVIDENCE"):
    os.environ.pop(_k, None)

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:                                            # noqa: BLE001
    pass

V2 = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "v2")
sys.path.insert(0, V2)

from services.B3_header_engine import get_conn, init_db             # noqa: E402
from services.B3_header_engine.cold_locate import (                 # noqa: E402
    date_from_path, memory_id_for)
from services.B8_catalog import succession                          # noqa: E402
from services.C2_mcp_server import libmem_tools as T                # noqa: E402
from services.shared import features                                # noqa: E402

DATE = "2026-12-01"
QUERY = "状态头测试现在是什么"
REQUIRED = ("memory_id", "content_path", "char_start", "char_end", "snippet")
M1 = M2 = M3 = ""          # 旧（已作废）/ 现行 / 未定（is_current=0 但无推翻证据）
SPANS = {}

# 假检索：memory_search 里 `from services.B6_map_protocol import ... request_handler`
# 是函数内导入，所以 patch 模块属性即可（同 test-cross-card.py 的做法）。
import services.B6_map_protocol as B6                           # noqa: E402


class _FakeResp:
    def __init__(self, payload):
        self._payload = payload

    def to_dict(self):
        return self._payload


_ACTIVE = {"payload": {"items": []}}
B6.request_handler = lambda req, apply_heat=True: _FakeResp(_ACTIVE["payload"])


# ================================================================ 造数（临时库 + 临时冷库）
def _body(prefix: str, repeats: int) -> str:
    return prefix + "状态头测试的原文材料。" * repeats


def _write_cold_vault() -> str:
    cold_dir = os.path.join(TMP, "data", "cold_vault")
    os.makedirs(cold_dir, exist_ok=True)
    path = os.path.join(cold_dir, DATE + ".jsonl")
    entries = [
        {"id": "e1", "time": "2026-12-01T09:00:00", "user": _body("旧值：", 40),
         "assistant": _body("旧结论：", 40)},
        {"id": "e2", "time": "2026-12-01T10:00:00", "user": _body("新值：", 30),
         "assistant": _body("新结论：", 30)},
        {"id": "e3", "time": "2026-12-01T11:00:00", "user": _body("未定：", 10),
         "assistant": "只提了一句，没有推翻证据。"},
    ]
    with open(path, "w", encoding="utf-8") as fh:
        for e in entries:
            fh.write(json.dumps(e, ensure_ascii=False) + "\n")
    return path


def _line_spans(path: str) -> dict:
    """独立于被测模块，重新算一遍「每条记忆在文件文本里的字符区间」。"""
    spans, pos = {}, 0
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    for line in text.splitlines(keepends=True):
        raw = line.strip()
        if raw:
            obj = json.loads(raw)
            spans[memory_id_for(DATE, obj["id"])] = (pos, pos + len(line.rstrip("\r\n")))
        pos += len(line)
    return spans


def _seed() -> None:
    global M1, M2, M3, SPANS
    init_db()
    cold = _write_cold_vault()
    M1, M2, M3 = (memory_id_for(DATE, x) for x in ("e1", "e2", "e3"))
    SPANS = _line_spans(cold)
    now = "2026-12-01T12:00:00"
    conn = get_conn()
    try:
        conn.executemany(
            "INSERT INTO memories(memory_id, content_path, summary, source_date, "
            "created_at, updated_at) VALUES(?,?,?,?,?,?)",
            [(M1, cold, "旧值：状态头测试的开关是 A", DATE, now, now),
             (M2, cold, "新值：状态头测试的开关现在是 B", DATE, now, now),
             (M3, cold, "未定：同键更早的一条，没有确认被推翻", DATE, now, now)])
        conn.executemany(
            "INSERT INTO descriptions(item_id, terms, updated_at) VALUES(?,?,?)",
            [(M1, '["状态头测试","测试"]', now), (M2, '["状态头测试","测试"]', now),
             (M3, '["状态头测试","测试"]', now)])
        # M2 的区间写进 items 表（验证「优先用 items 区间」这条路径）；M1/M3 留空 → 由冷库行推导
        conn.executemany(
            "INSERT INTO items(item_id, char_start, char_end, created_at) VALUES(?,?,?,?)",
            [(M2, SPANS[M2][0], SPANS[M2][1], now), (M1, None, None, now),
             (M3, None, None, now)])
    finally:
        conn.close()
    conn = get_conn()
    try:
        succession._ensure(conn)
        conn.executemany(
            "INSERT OR REPLACE INTO succession(memory_id, work, valid_from, valid_to, "
            "superseded_by, is_current, built_at) VALUES(?,?,?,?,?,?,?)",
            [(M1, "状态头测试", "2026-11-01", DATE, M2, 0, now),   # 已确认被推翻
             (M2, "状态头测试", DATE, None, None, 1, now),         # 现行
             (M3, "状态头测试", "2026-10-01", None, None, 0, now)])  # 未定：不算已作废
    finally:
        conn.close()


def _set_flag(name: str, value: bool) -> None:
    from services.shared.config import loader
    cfg = loader.reload_config()
    feats = cfg.get("features")
    if not isinstance(feats, dict):
        feats = {}
        cfg["features"] = feats
    feats[name] = bool(value)
    loader.save_config(cfg)
    features.reset_cache()


# ================================================================ 造检索结果
def _ghost_item(i: int) -> dict:
    return {"memory_id": "ghost-%02d" % i,
            "summary": "基线材料 %02d：" % i + "状态头测试的基线材料。" * 12,
            "snippet": "S" * 1500}


def _payload(items: list) -> dict:
    return {"packet_type": "memory_response", "protocol": "v0.1", "depth": "L1",
            "items": items, "total_candidates": len(items), "truncated": False,
            "tokens_used": 418, "trace_id": "wp3-state-header-test"}


def _big_payload() -> dict:
    """10 条基线（前 1 条是真命中）：基线够大，状态段的 20% 预算才装得下断言。"""
    return _payload([{"memory_id": M2, "summary": "命中：状态头测试开关现在是 B",
                      "snippet": "S" * 1500}] + [_ghost_item(i) for i in range(9)])


def _search():
    return T.memory_search(QUERY, top_k=15, apply_heat=False, snippet_items=0)


# ================================================================ 断言
def _check_pointers(sh: dict) -> int:
    """遍历 evidence：缺任一指针字段即失败；切片必须能反算回同一个 memory_id。"""
    n_ev = 0
    for w in sh.get("works") or []:
        assert w.get("work"), "work 不能为空"
        cur = w.get("current") or {}
        assert cur.get("memory_id") and isinstance(cur.get("summary"), str), cur
        assert isinstance(w.get("as_of"), str), "as_of 必须是字符串"
        assert isinstance(w.get("expired"), list), "expired 必须是列表"
        ev = w.get("evidence") or []
        want = [cur["memory_id"]] + [x["memory_id"] for x in w["expired"]]
        assert [e.get("memory_id") for e in ev] == want, \
            "current/expired 断言与 evidence 必须一一对应（不许有无指针断言）"
        for e in ev:
            n_ev += 1
            for k in REQUIRED:
                assert e.get(k) not in (None, ""), "无指针断言：缺 %s（%s）" % (k, e.get("memory_id"))
            assert isinstance(e["char_start"], int) and isinstance(e["char_end"], int), e
            assert 0 <= len(e["snippet"]) <= 700, "snippet 超长：%d" % len(e["snippet"])
            with open(e["content_path"], "r", encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            raw = json.loads(text[e["char_start"]:e["char_end"]])
            assert memory_id_for(date_from_path(e["content_path"]),
                                 str(raw.get("id") or "")) == e["memory_id"], \
                "指针切片的原文不是这条记忆（%s）" % e["memory_id"]
    assert n_ev == int(sh.get("n_evidence") or 0), "n_evidence 与 evidence 条数不符"
    return n_ev


def case_switch_off() -> dict:
    features.reset_cache()
    assert features.enabled("state_header") is False, "state_header 默认必须是关"
    _ACTIVE["payload"] = _big_payload()          # 开关关/开用同一份检索结果，才谈得上逐字比
    off1 = _search()
    off2 = _search()
    assert "state_header" not in off1, "开关关时不许出现 state_header"
    assert json.dumps(off1, ensure_ascii=False) == json.dumps(off2, ensure_ascii=False), \
        "开关关时两次运行必须逐字一致"
    state_off = T.memory_state("状态头测试")
    assert "state_header" not in state_off, "开关关时 memory_state 也不许出现 state_header"
    print("✅ 开关关：memory_search / memory_state 均无 state_header，两次运行逐字一致")
    return off1


def case_switch_on(off: dict) -> None:
    _set_flag("state_header", True)
    assert features.enabled("state_header") is True
    _ACTIVE["payload"] = _big_payload()
    on = _search()
    assert "state_header" in on, "开关开且命中多值 work，必须有 state_header"
    sh = on["state_header"]
    assert sh.get("works"), "works 不能为空"
    w = sh["works"][0]
    assert w["work"] == "状态头测试", "work 键不对：%r" % (w["work"],)
    assert w["current"]["memory_id"] == M2, "current 必须是现行条目"
    assert w["as_of"] == DATE, "as_of 应取 current 的 valid_from：%r" % (w["as_of"],)
    assert len(w["expired"]) >= 1, "已确认被推翻的旧条目应进 expired"
    assert all(x["memory_id"] != M3 for x in w["expired"]), \
        "未定段不许当已作废（is_current=0 但无 superseded_by/valid_to 的条目）"
    n_ev = _check_pointers(sh)
    assert n_ev >= 2, "至少 current + 1 条 expired 的证据"

    # 只加段：去掉 state_header 后必须与开关关时逐字一致
    on_wo = copy.deepcopy(on)
    on_wo.pop("state_header")
    assert json.dumps(on_wo, ensure_ascii=False) == json.dumps(off, ensure_ascii=False), \
        "去掉 state_header 后必须与开关关时逐字一致"
    assert [i.get("memory_id") for i in on["items"]] == \
           [i.get("memory_id") for i in off["items"]], "items 顺序不许变"
    assert [i.get("summary") for i in on["items"]] == \
           [i.get("summary") for i in off["items"]], "items 摘要不许变"
    assert len(on["items"]) == len(off["items"]), "items 条数不许变"
    assert on.get("tokens_used") == off.get("tokens_used"), "tokens_used 不许因状态段变化"

    # 格式 + T 增量（状态段字符 ≤ 原交付字符 ×20%）
    base = len(json.dumps(off, ensure_ascii=False))
    now = len(json.dumps(on, ensure_ascii=False))
    added = now - base
    assert added > 0 and added <= int(base * 0.20), \
        "T 增量超 20%%：+%d / %d = +%.1f%%" % (added, base, added / base * 100)
    json.dumps(on, ensure_ascii=False)          # 不抛 = 可序列化
    print("✅ 开关开：work=%s，current=%s，expired=%d，evidence=%d（指针全部可复核）"
          % (w["work"], M2, len(w["expired"]), n_ev))
    print("✅ 只加段：items 条数/顺序/摘要一致，tokens_used 不变；"
          "T 增量 +%d/%d = +%.1f%%（≤20%%）" % (added, base, added / base * 100))


def case_memory_state() -> None:
    on = T.memory_state("状态头测试")
    assert "state_header" in on, "开关开时 memory_state 也应带 state_header"
    sh = on["state_header"]
    assert sh["works"] and sh["works"][0]["work"] == "状态头测试"
    n_ev = _check_pointers(sh)
    print("✅ memory_state：附带 state_header，%d 条证据全部带指针" % n_ev)


def case_no_work() -> None:
    # ① 命中条目都不在任何多值 work 里 → 不出状态段（不编造）
    _ACTIVE["payload"] = _payload([_ghost_item(i) for i in range(10)])
    out = _search()
    assert "state_header" not in out, "没有命中 work 时不许出状态段"
    # ② 空结果不崩、不出段
    _ACTIVE["payload"] = _payload([])
    out = _search()
    assert "state_header" not in out
    # ③ 小样本：只有 1 条命中，20% 预算装不下断言 → 宁可不给
    _ACTIVE["payload"] = _payload([{"memory_id": M2, "summary": "小样本", "snippet": "S" * 1500}])
    out = _search()
    assert "state_header" not in out, "小样本装不下时不许硬塞（宁可少给）"
    print("✅ 不编造：无 work / 空结果 / 小样本 均不出 state_header，且不崩")


def case_memory_state_declarations() -> None:
    """回归：memory_state 入口在「声明」开关开时必须能出状态头（曾因 items/resp 未定义静默失败）。"""
    import sqlite3
    import tempfile
    from services.B6_map_protocol import state_header as SH
    from services.shared import features

    tmpdir = tempfile.mkdtemp(prefix="libmem-decl-state-")
    db = os.path.join(tmpdir, "h.db")
    conn = sqlite3.connect(db)
    conn.executescript(
        "CREATE TABLE state_declarations (id TEXT PRIMARY KEY, memory_id TEXT, object_key TEXT,"
        " object TEXT, attribute TEXT, value TEXT, effective_time TEXT);"
        "CREATE TABLE declaration_edges (old_decl_id TEXT, new_decl_id TEXT, object_key TEXT,"
        " attribute TEXT, old_value TEXT, new_value TEXT);"
        "CREATE TABLE memories (memory_id TEXT PRIMARY KEY, summary TEXT);")
    conn.execute("INSERT INTO state_declarations VALUES ('a','m1','重排模型','重排模型','选型','Qwen3','2026-11-01')")
    conn.execute("INSERT INTO state_declarations VALUES ('b','m2','重排模型','重排模型','选型','bge','2026-12-01')")
    conn.execute("INSERT INTO declaration_edges VALUES ('a','b','重排模型','选型','Qwen3','bge')")
    conn.execute("INSERT INTO memories VALUES ('m1','旧：Qwen3')")
    conn.execute("INSERT INTO memories VALUES ('m2','现行：bge')")
    conn.commit()
    conn.close()

    old_conn, old_ptr, old_enabled = SH._conn, SH._pointers, features.enabled
    SH._conn = lambda: sqlite3.connect(db)
    SH._pointers = lambda ids, chars, stats, **kw: {
        m: {"memory_id": m, "content_path": "x", "char_start": 0, "char_end": 1, "snippet": "s"}
        for m in ids}
    features.enabled = lambda name: name in ("state_header", "state_declarations")
    try:
        out = SH.attach_state({"found": True, "work": "重排模型·选型"})
        assert "state_header" in out, "声明开关开时 memory_state 必须出状态头"
        w = out["state_header"]["works"][0]
        assert w["current"]["memory_id"] == "m2", "现行必须是新声明"
        assert [x["memory_id"] for x in w["expired"]] == ["m1"], "旧声明必须进 expired"
        print("✅ memory_state（声明分支）：出状态头，current/expired 正确，无 NameError")
    finally:
        SH._conn, SH._pointers, features.enabled = old_conn, old_ptr, old_enabled
        shutil.rmtree(tmpdir, ignore_errors=True)


def main() -> int:
    try:
        _seed()
        off = case_switch_off()
        case_switch_on(off)
        case_memory_state()
        case_memory_state_declarations()
        case_no_work()
        print("\nWP3.2 状态头：7 条判据全过（开关关逐字不变 / 无指针断言 0 / T≤20% / 声明分支）")
        return 0
    finally:
        _ACTIVE["payload"] = {"items": []}
        shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
