# -*- coding: utf-8 -*-
"""V1.5 索引层只读工具回归测试（2026-12-10，二级页面接线）。

覆盖七件事（每条都对应任务书/审计报告里的一条约束）：
1. **空表不崩**：fresh DB（没有 fact_status / FTS 表）时 `memory_index_status()` 返回
   字段齐全的结构，`table:false`，不回退去读 `succession_v2` 充数。
2. **facts 覆盖四种状态分开**：非空 / 空数组 / NULL / 坏 JSON。
3. **status 行与冲突**：current / superseded / 冲突组 / 沿革边都数得对。
4. **entry 三态显式**：current / superseded / unknown；`superseded_note` 与 G2 同款；
   `ref` 就是 `memories.content_path`；`char_start` 来自 `items` 表。
5. **坏 JSON 不让面板崩**：facts 解析失败回 `[]`。
6. **FTS 孤儿**：摘要索引与原文索引的孤儿分别数得对。
7. **dry-run 只报数、不写库**：预检后孤儿还在；真跑后清零，`orphans_removed` 对得上。

跑法：`python -X utf8 test/test-v15-index-tools.py`
"""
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
from services.C2_mcp_server import libmem_tools as T  # noqa: E402

PASS = 0


def ok(name, cond, detail=""):
    global PASS
    if not cond:
        print(f"FAIL {name} {detail}")
        raise SystemExit(1)
    PASS += 1
    print(f"OK {name}")


def _fresh_db():
    tmp = tempfile.mkdtemp(prefix="libmem-v15-index-")
    db = os.path.join(tmp, "header.db")
    S._get_db_path = lambda: db
    S.init_db(db)
    return tmp, db


def _fact(subject, attribute, value, date, quote="原文证据"):
    return {"subject": subject, "attribute": attribute, "value": value,
            "date": date, "source_quote": quote}


def _seed(db, tmp):
    # ★ 2026-12-10（P1-3）：scope 三态要有真实路径可验 —— m1 走旧工程目录（legacy）、
    #   m2 走当前插件目录（current）、m3/m4 走实验台式路径（unknown）。
    legacy_dir = os.path.join(tmp, "shufang-os", "backend", "data", "cold_vault")
    current_dir = os.path.join(tmp, "dsh-libmem", "v2", "data", "cold_vault")
    os.makedirs(legacy_dir)
    os.makedirs(current_dir)
    legacy_path = os.path.join(legacy_dir, "2025-08-14.jsonl")
    current_path = os.path.join(current_dir, "2026-01-02.jsonl")
    for path in (legacy_path, current_path):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write('{"x":1}\n')
    rows = [
        {"memory_id": "m1", "summary": "用户把存储方案定成群晖 NAS。",
         "task_type": "决策", "source_date": "2025-08-14", "content_path": legacy_path,
         "facts": [_fact("我", "存储方案", "群晖 NAS", "2025-08-14", "最后选了群晖 NAS。")],
         "raw_excerpt": "最后选了群晖 NAS。"},
        {"memory_id": "m2", "summary": "用户改用极空间 Z4。",
         "task_type": "决策", "source_date": "2026-01-02", "content_path": current_path,
         "facts": [_fact("我", "存储方案", "极空间 Z4", "2026-01-02", "换成了极空间 Z4。")]},
        {"memory_id": "m3", "summary": "抽了但没有留下三元组。",
         "task_type": "其他", "source_date": "2026-01-03", "facts": []},
        {"memory_id": "m4", "summary": "这条 facts 是坏 JSON。",
         "task_type": "其他", "source_date": "2026-01-04"},
    ]
    S.bulk_insert(rows)
    conn = S.get_conn()
    try:
        # m4：坏 JSON；同时造一条 NULL（覆盖空数组 / NULL 两种状态）
        conn.execute("UPDATE memories SET facts='not-json{' WHERE memory_id='m4'")
        conn.execute("INSERT INTO memories(memory_id, layer, summary, task_type, "
                     "time_bucket, core_entities, created_at, updated_at, facts) "
                     "VALUES ('m5','cold','这条 facts 是 NULL。','其他','2026-01',"
                     "'[]','2026-01-05T00:00:00Z','2026-01-05T00:00:00Z',NULL)")
        # items.char_start（真实库这张表由馆藏层建，init_db 已带 schema）
        conn.execute("INSERT INTO items(item_id, asset_id, seq, text, summary, "
                     "char_start, char_end, created_at) "
                     "VALUES ('m2','a1',0,'正文','摘要',4120,4310,'2026-01-02T00:00:00Z')")
        W.ensure_tables(conn)
        conn.execute(
            "INSERT INTO fact_status(memory_id, subject_key, subject, attribute, value, "
            "value_date, status, superseded_by, superseded_at, seq, source_quote, marked_at) "
            "VALUES ('m1','__self__','我','存储方案','群晖 NAS','2025-08-14','superseded',"
            "'m2','2026-01-02',1,'最后选了群晖 NAS。','2026-01-02T00:00:00Z')")
        conn.execute(
            "INSERT INTO fact_status(memory_id, subject_key, subject, attribute, value, "
            "value_date, status, superseded_by, superseded_at, seq, source_quote, marked_at) "
            "VALUES ('m2','__self__','我','存储方案','极空间 Z4','2026-01-02','current',"
            "NULL,NULL,2,'换成了极空间 Z4。','2026-01-02T00:00:00Z')")
        conn.execute(
            "INSERT INTO fact_succession_edges(id, old_memory_id, new_memory_id, subject_key, "
            "attribute, old_value, new_value, basis, created_at) VALUES "
            "('e1','m1','m2','__self__','存储方案','群晖 NAS','极空间 Z4','[]',"
            "'2026-01-02T00:00:00Z')")
    finally:
        conn.close()


def main():
    # ---- 版本号与 package.json 同源（P2-3：页头/桥/包三处一个数）----
    with open(os.path.join(HERE, "..", "package.json"), encoding="utf-8") as fh:
        pkg = json.load(fh)
    ok("SERVICE_VERSION 与 package.json 同源",
       T.SERVICE_VERSION == f"LibMem/{pkg['version']}（书房 OS 内核）",
       f"{T.SERVICE_VERSION} vs {pkg['version']}")
    ok("_plugin_version() 与 package.json 一致",
       T._plugin_version() == pkg["version"], f"{T._plugin_version()} vs {pkg['version']}")

    # ---- 7 之前：开关名单必须与 DEFAULTS 同步（否则 /libmem/flags 会误报「进程旧」）----
    # ★ 2026-12-10 用户拍板：G2 冲突交付移出 1.5 功能面，白名单只剩 5 个安全开关。
    ok("V15_FLAGS 正好 5 个安全开关（不含 conflict_delivery）",
       T.V15_FLAGS == ("warm_facts", "write_side_status", "delivery_k10",
                       "subject_gate", "rerank_facts_gate"), T.V15_FLAGS)
    for key in T.V15_FLAGS:
        ok(f"1.5 开关 {key} 默认开", features.DEFAULTS.get(key) is True,
           features.DEFAULTS.get(key))
    ok("conflict_delivery 保留键但默认关（已弃用，不删避免回滚/测试断）",
       features.DEFAULTS.get("conflict_delivery") is False)
    for key in T.V15_FLAGS:
        ok(f"1.5 开关 {key} 在 features.DEFAULTS 里", key in features.DEFAULTS)
    fs = T.features_status()
    ok("features_status 报出 1.5 五开关的 expected/loaded/missing",
       fs.get("expected") == list(T.V15_FLAGS) and fs.get("loaded") is True
       and fs.get("missing") == [], fs)

    tmp, db = _fresh_db()

    # ---- 1. 空表不崩 ----
    st = T.memory_index_status()
    ok("空库：ok=true", st.get("ok") is True, st)
    ok("空库：facts 字段齐全",
       set(st["facts"]) == {"total", "withFacts", "emptyArray", "nullRows", "invalid"},
       st["facts"])
    ok("空库：scope 三态字段齐全且全 0（P1-1）",
       st.get("scope") == {"current": 0, "legacy": 0, "unknown": 0}, st.get("scope"))
    ok("空库：向量缓存字段齐全（运行页高级信息用）",
       set(st.get("cache") or {}) >= {"enabled", "entries", "size_mb"}, st.get("cache"))
    ok("空库：fact_status table=false（不回退旧沿革表）",
       st["status"]["table"] is False and st["status"]["rows"] == 0, st["status"])
    ok("空库：FTS 两张表 table=false",
       st["fts"]["summary"]["table"] is False and st["fts"]["raw"]["table"] is False,
       st["fts"])
    ok("空库：entry 返回空列表", T.memory_index_entry("nope") == {"ok": True, "items": []})

    dry = T.memory_fts_rebuild(dry_run=True)
    ok("空库：dry-run ok 且不建表",
       dry.get("ok") is True and dry.get("dryRun") is True
       and st["fts"]["summary"]["table"] is False, dry)
    ok("空库：dry-run 不写库（FTS 表仍不存在）",
       not S.fts_available(), "fts_available=True")

    # ---- 2~4. 造数据 ----
    _seed(db, tmp)
    st = T.memory_index_status()
    ok("facts.total=5", st["facts"]["total"] == 5, st["facts"])
    ok("facts.withFacts=2（坏 JSON 不算非空数组）", st["facts"]["withFacts"] == 2, st["facts"])
    ok("facts.emptyArray=1", st["facts"]["emptyArray"] == 1, st["facts"])
    ok("facts.nullRows=1", st["facts"]["nullRows"] == 1, st["facts"])
    ok("facts.invalid=1（坏 JSON 单列，不冒充覆盖率）", st["facts"]["invalid"] == 1, st["facts"])
    ok("scope 三态：legacy 1 / current 1 / unknown 3（和 = memories 5）",
       st.get("scope") == {"legacy": 1, "current": 1, "unknown": 3}, st.get("scope"))
    ok("status 行数=2", st["status"]["table"] and st["status"]["rows"] == 2, st["status"])
    ok("status current=1 / superseded=1",
       st["status"]["current"] == 1 and st["status"]["superseded"] == 1, st["status"])
    ok("status 冲突组=1", st["status"]["conflicts"] == 1, st["status"])
    ok("沿革边=1", st["status"]["edgesTable"] and st["status"]["edges"] == 1, st["status"])
    ok("1.4 旧声明层单列且 table=false",
       st["declarations"]["table"] is False and st["declarations"]["rows"] == 0,
       st["declarations"])

    e2 = T.memory_index_entry("m2")["items"][0]
    ok("entry m2：status=current", e2["status"] == "current", e2["status"])
    ok("entry m2：facts 一条且逐字引文在",
       len(e2["facts"]) == 1 and e2["facts"][0]["source_quote"] == "换成了极空间 Z4。",
       e2["facts"])
    ok("entry m2：ref 就是 content_path", e2["ref"].endswith("2026-01-02.jsonl"), e2["ref"])
    ok("entry m2：scope=current（写侧按 content_path 三态兜底）",
       e2["scope"] == "current", e2.get("scope"))
    ok("entry m2：char_start 来自 items 表", e2["char_start"] == 4120, e2["char_start"])
    ok("entry m2：has_raw=true", e2["has_raw"] is True, e2["has_raw"])
    ok("entry m2：superseded_note 与 G2 同款",
       e2["superseded_note"] == "另有旧值：群晖 NAS（2025-08-14 已作废）",
       e2["superseded_note"])

    e1 = T.memory_index_entry("m1")["items"][0]
    ok("entry m1：status=superseded", e1["status"] == "superseded", e1["status"])
    ok("entry m1：没有现行行时不乱加说明", e1["superseded_note"] == "", e1["superseded_note"])
    ok("entry m1：scope=legacy（旧工程目录）", e1["scope"] == "legacy", e1.get("scope"))

    e4 = T.memory_index_entry("m4")["items"][0]
    ok("坏 JSON：facts 回 []（不抛）", e4["facts"] == [], e4["facts"])
    ok("无 status 行：显式 unknown", e4["status"] == "unknown", e4["status"])
    ok("entry m4：scope=unknown（无 content_path）", e4["scope"] == "unknown", e4.get("scope"))

    # ---- P1-3：写侧落库形状 ----
    conn = S.get_conn()
    try:
        stored_m3 = conn.execute("SELECT scope FROM memories WHERE memory_id='m3'").fetchone()[0]
        stored_m5 = conn.execute("SELECT scope FROM memories WHERE memory_id='m5'").fetchone()[0]
    finally:
        conn.close()
    ok("新写入 scope 落 'unknown' 而不是 NULL/空串", stored_m3 == "unknown", repr(stored_m3))
    ok("历史 NULL scope 读侧兜底成 unknown",
       stored_m5 is None and T.memory_index_entry("m5")["items"][0]["scope"] == "unknown",
       repr(stored_m5))

    # UPSERT：unknown 是「不知道」，不许把已知的 legacy/current 降级
    S.bulk_insert([{
        "memory_id": "m1", "summary": "重写（路径换成实验台）", "task_type": "决策",
        "source_date": "2025-08-14", "content_path": os.path.join(tmp, "lab15", "x.jsonl"),
    }])
    ok("UPSERT：unknown 不覆盖已知 legacy",
       T.memory_index_entry("m1")["items"][0]["scope"] == "legacy")

    batch = T.memory_index_entry(ids=["m2", "m1", "gone"])
    ok("批量：按请求顺序、缺的跳过",
       [it["memory_id"] for it in batch["items"]] == ["m2", "m1"], batch["items"])

    # ---- 6. FTS 孤儿 ----
    ok("FTS 全量重建可用", S.fts_rebuild() == 5, S.fts_rebuild())
    raw = S.raw_rebuild()
    ok("原文索引重建可用", raw.get("rows") == 5, raw)
    conn = S.get_conn()
    try:
        conn.execute("INSERT INTO memories_fts(rowid, seg) VALUES (99999, '孤儿')")
        conn.execute("INSERT INTO memories_raw_meta(rowid, memory_id, lang, src, n_tok, "
                     "chars, head) VALUES (99999, 'gone', 'zh', 'orig', 1, 1, '')")
    finally:
        conn.close()
    st = T.memory_index_status()
    ok("摘要索引孤儿=1", st["fts"]["summary"]["orphans"] == 1, st["fts"]["summary"])
    ok("原文索引孤儿=1", st["fts"]["raw"]["orphans"] == 1, st["fts"]["raw"])

    # ---- 7. dry-run vs 真跑 ----
    dry = T.memory_fts_rebuild(dry_run=True)
    ok("dry-run：报出孤儿 2 条", dry.get("orphansRemoved") == 2, dry)
    st_after_dry = T.memory_index_status()
    ok("dry-run：库没被改（孤儿还在）",
       st_after_dry["fts"]["summary"]["orphans"] == 1, st_after_dry["fts"]["summary"])

    run = T.memory_fts_rebuild(dry_run=False)
    ok("真跑：ok 且摘要 5 行 / 原文 5 行",
       run.get("ok") is True and run.get("summary_rows") == 5 and run.get("raw_rows") == 5,
       run)
    ok("真跑：orphans_removed=2", run.get("orphans_removed") == 2, run)
    st = T.memory_index_status()
    ok("真跑后：两套索引孤儿都清零",
       st["fts"]["summary"]["orphans"] == 0 and st["fts"]["raw"]["orphans"] == 0,
       st["fts"])

    print(f"\n全部通过：{PASS} 项")


if __name__ == "__main__":
    main()
