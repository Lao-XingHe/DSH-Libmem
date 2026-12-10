# -*- coding: utf-8 -*-
"""WP3.3 · 读路径 v2（`features.workkey_v2`）的机制断言（2026-12-04）

测什么：
  1. `state_header` 关 → 交付原样（无 `state_header` 键）；
  2. `state_header` 开、`workkey_v2` 关 → 仍走旧 `succession`（1.4.5 行为）；
  3. 两个都开 → 直接读 `succession_v2`：现行=新条目、已作废=旧条目、措辞带旧值→新值；
  4. 命中条目没有 v2 边 → 不出状态段（宁可没有，不许拿旧假沿革凑）；
  5. v2 表不存在 → 不崩、不出段；
  6. 只加段：items / tokens_used 不变；每条 evidence 指针 5 字段齐全；T ≤ +20%。
不碰生产库：`_conn` 和 `_pointers` 都换成测试替身（内存 sqlite + 假指针）。
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "v2"))
sys.stdout.reconfigure(encoding="utf-8")

from services.B6_map_protocol import state_header as SH  # noqa: E402
from services.shared import features as FEATURES  # noqa: E402

OLD_ID, NEW_ID = "old000000001", "new000000001"


def _conn(with_v2: bool = True) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE memories (memory_id TEXT PRIMARY KEY, summary TEXT,
                               source_date TEXT, content_path TEXT);
        CREATE TABLE succession (memory_id TEXT PRIMARY KEY, work TEXT, valid_from TEXT,
                                 valid_to TEXT, superseded_by TEXT, is_current INTEGER);
        CREATE TABLE descriptions (item_id TEXT PRIMARY KEY, terms TEXT);
        INSERT INTO memories VALUES ('old000000001', '旧值摘要', '2026-11-06', 'x.jsonl');
        INSERT INTO memories VALUES ('new000000001', '新值摘要', '2026-11-06', 'x.jsonl');
        INSERT INTO succession VALUES ('old000000001', '重排模型', '2026-11-06',
                                       '2026-11-06', 'new000000001', 0);
        INSERT INTO succession VALUES ('new000000001', '重排模型', '2026-11-06',
                                       '', NULL, 1);
    """)
    if with_v2:
        conn.executescript("""
            CREATE TABLE succession_v2 (memory_id TEXT, superseded_by TEXT, object TEXT,
                property TEXT, old_value TEXT, new_value TEXT, valid_from TEXT,
                superseded_at TEXT);
            INSERT INTO succession_v2 VALUES ('old000000001', 'new000000001', '重排模型',
                '选型', 'Qwen3-Reranker-0.6B', 'bge-reranker-v2-m3',
                '2026-11-06T08:45', '2026-11-06T12:32');
        """)
    return conn


def _fake_pointers(ids, snippet_chars, stats, **kwargs):
    out = {}
    for mid in ids:
        out[mid] = {"memory_id": mid, "content_path": "x.jsonl",
                    "char_start": 0, "char_end": 10,
                    "snippet": "片段" * 10, "snippet_src": "orig",
                    "snippet_truncated": False, "source_date": "2026-11-06"}
    return out


def _resp():
    # 正文要够长，否则 20% 预算装不下 600 字片段（真实检索交付是万字符级）
    return {"items": [{"memory_id": OLD_ID, "summary": "旧值摘要"},
                      {"memory_id": NEW_ID, "summary": "新值摘要"}],
            "tokens_used": 123, "groups": ["g1"],
            "excerpt": "正文占位" * 2500}


def main() -> int:
    ok = total = 0

    def check(cond, name, detail=""):
        nonlocal ok, total
        total += 1
        if cond:
            ok += 1
            print(f"✅ {name}")
        else:
            print(f"❌ {name}  {detail}")

    state = {"state_header": False, "workkey_v2": False}
    FEATURES.enabled = lambda name: bool(state.get(name))
    SH._pointers = _fake_pointers

    # 1) 全关 → 原样
    SH._conn = lambda: _conn()
    resp = SH.attach(_resp())
    check("state_header" not in resp, "开关关：交付里没有 state_header")

    # 2) state_header 开、v2 关 → 旧路径（succession）
    #    succession.state() 内部自己连库，所以这里替身它（只测交付层分支）
    from services.B8_catalog import succession as SUCC
    SUCC.state = lambda work, limit=20: {
        "found": True, "work": work,
        "current": {"memory_id": NEW_ID, "summary": "新值摘要",
                    "valid_from": "2026-11-06"},
        "history": [{"memory_id": OLD_ID, "summary": "旧值摘要",
                     "valid_from": "2026-11-06", "valid_to": "2026-11-06",
                     "superseded_by": NEW_ID, "is_current": 0}],
    }
    state.update({"state_header": True, "workkey_v2": False})
    resp = SH.attach(_resp())
    works = (resp.get("state_header") or {}).get("works") or []
    check(len(works) == 1 and works[0]["work"] == "重排模型",
          "workkey_v2 关：仍走旧 succession（work=主题词）", json.dumps(resp.get("state_header"))[:200])
    check(works and works[0]["current"]["memory_id"] == NEW_ID, "旧路径 current 正确")

    # 3) 两个都开 → v2 路径
    state["workkey_v2"] = True
    resp = SH.attach(_resp())
    sh = resp.get("state_header") or {}
    works = sh.get("works") or []
    check(len(works) == 1, "v2 开：出一段状态", json.dumps(sh, ensure_ascii=False)[:200])
    w = works[0] if works else {}
    check(w.get("work") == "重排模型·选型", "v2：work 标签 = 对象·属性", str(w.get("work")))
    check(w.get("current", {}).get("memory_id") == NEW_ID, "v2：current = 新条目")
    exp = (w.get("expired") or [{}])[0]
    check(exp.get("memory_id") == OLD_ID, "v2：expired = 旧条目")
    claims = " ".join([ev.get("claim") or "" for ev in w.get("evidence") or []])
    check("Qwen3" in claims and "bge-reranker" in claims, "v2：措辞里带旧值→新值", claims[:120])
    ptr_ok = all(all(ev.get(k) not in (None, "") for k in
                     ("memory_id", "content_path", "char_start", "char_end", "snippet"))
                 for ev in w.get("evidence") or [])
    check(ptr_ok and len(w.get("evidence") or []) == 2, "v2：每条断言 5 个指针字段齐全")

    # 4) 只加段：items / tokens_used 不变；T ≤ 20%
    check([i["memory_id"] for i in resp["items"]] == [OLD_ID, NEW_ID], "只加段：items 顺序不变")
    check(resp.get("tokens_used") == 123, "只加段：tokens_used 不变")
    base = len(json.dumps({k: v for k, v in resp.items() if k != "state_header"}, ensure_ascii=False))
    # 复核 P1-4：真实增量 = 整段 JSON 减去基座（含 `, "state_header": ` 18 字符）
    add = len(json.dumps(resp, ensure_ascii=False)) - base
    check(add / base <= 0.20, f"T 增量 ≤20%（+{add}/{base}={add/base:.1%}）")

    # 5) 没有 v2 边（只有旧沿革）→ v2 开也不出段（不拿假沿革凑）
    #    复核 P2-3：原来的替身用的是被 attach 关过的连接（恒 False，空跑）。
    #    这里每次 _conn() 都新建一个「有旧沿革、无 v2 行」的库，才是真测。
    conn5 = _conn()
    conn5.execute("DELETE FROM succession_v2")
    SH._conn = lambda: conn5
    resp = SH.attach(_resp())
    check("state_header" not in resp, "v2 开、无 v2 边：不出状态段（不退回旧假沿革）")

    # 5b) memory_state 也走 v2（复核 P1-3：不能 search 不编、memory_state 照编）
    SH._conn = lambda: _conn()
    state_resp = {"found": True, "work": "重排模型",
                  "current": {"memory_id": NEW_ID, "summary": "新值摘要",
                              "valid_from": "2026-11-06"},
                  "history": [{"memory_id": OLD_ID, "summary": "旧值摘要",
                               "is_current": 0, "superseded_by": NEW_ID,
                               "valid_from": "2026-11-06", "valid_to": "2026-11-06"}]}
    st = SH.attach_state(state_resp)
    shs = st.get("state_header") or {}
    check(bool(shs) and (shs.get("works") or [{}])[0].get("work") == "重排模型·选型",
          "memory_state v2：附 v2 状态段（对象·属性）", json.dumps(shs, ensure_ascii=False)[:160])
    state["workkey_v2"] = False
    SH._conn = lambda: _conn()
    st2 = SH.attach_state({"found": True, "work": "重排模型",
                           "current": {"memory_id": NEW_ID, "summary": "新值摘要"},
                           "history": []})
    sh2 = st2.get("state_header") or {}
    check(bool(sh2) and "·" not in str((sh2.get("works") or [{}])[0].get("work")),
          "memory_state v2 关：仍走旧路径（无对象·属性标签）", json.dumps(sh2, ensure_ascii=False)[:160])
    state["workkey_v2"] = True

    # 6) v2 表不存在 → 不崩、不出段
    SH._conn = lambda: _conn(with_v2=False)
    resp = SH.attach(_resp())
    check("state_header" not in resp, "v2 表不存在：不崩、不出段")

    # 7) 记分
    SH._conn = lambda: _conn()
    print(f"\nWP3.3 读路径 v2：{ok}/{total} 条断言通过")
    return 0 if ok == total else 1


if __name__ == "__main__":
    sys.exit(main())
