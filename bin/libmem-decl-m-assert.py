# -*- coding: utf-8 -*-
"""WP3.1 · M 层机械断言 M1–M6（只读、零模型，2026-12-06）

对象：`bin/libmem-decl-cloud-merge.py` 产出的**沙箱库**（不是生产 header.db）：
  · `--sandbox-db`  → `cloud_declarations`（云端原始声明，M6 用）
  · `--header-db`   → `state_declarations` / `declaration_edges`（M1–M5 用）

本脚本对 M1–M6 逐项打印 PASS / FAIL / SKIP，**只读**，不改任何表。
退出码：`0` = 没有 FAIL（SKIP 不算失败，例如沙箱没有 merge_log 时的 M1 重建、
字段缺失时的 M6）；`1` = 至少一项 FAIL；`2` = 库不存在/参数错误。
加 `--strict` 时 SKIP 也算未通过（退出码 1），用于 CI 的「全绿才放行」。

M1 映射留证：每条 object_raw→canonical 的映射要有 merge_log 行；没有 merge_log 表时，
   用声明表自身的 object / object_key / object_status 三方一致做等价重建（标 SKIP）。
M2 函数性+无环：一个 object_key 只解析到一个 active canonical；反向一个 object 不裂成两个 key；
   merge_log 存在时另查「一个 from 多个 to」与环。
M3 簇同质：同一 object_key 簇内 kind / subject(owner) 唯一；列不存在的那一项 SKIP。
M4 边身份：declaration_edges 每条边的两端声明的 object_key + attribute 与边记录全等。
M5 头必有据：按 `bin/libmem-decl-headers-audit.py` 口径——跑一次 state_header.attach，
   产出的每个状态头证据必须能解析到声明 id，且证据指针五字段齐全；另查边的引用完整性与
   每条声明的 memory_id/证据指针可回原文。
M6 抽取式接地：object_raw / owner_raw（若落库）必须是 evidence_quote（quote 级）与冷库
   整轮原文（turn 级）的连续子串；cloud_declarations 没有这两个字段时 SKIP，并用
   `--decl-dir` 的源 jsonl 做旁证（INFO，不计入结论）。

用法：
    python bin/libmem-decl-m-assert.py --db scratch/libmem-wp/m-assert/v6-g1g3-header.db
    python bin/libmem-decl-m-assert.py --db <header.db> --cloud-db <cloud.db> --json out.json
    python bin/libmem-decl-m-assert.py --strict ...      # CI：SKIP 也算失败
    python bin/libmem-decl-m-assert.py --db <p3 原型库>  # 兼容 p3_declarations 旧库
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sqlite3
import sys
import unicodedata

sys.stdout.reconfigure(encoding="utf-8")

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(PLUGIN_ROOT, "v2"))

COLD_VAULT = os.path.join(PLUGIN_ROOT, "v2", "data", "cold_vault")
DEFAULT_DECL_DIR = os.path.abspath(
    os.path.join(PLUGIN_ROOT, "..", "scratch", "libmem-wp", "decl-cloud"))

#: state_header 证据指针五字段（与 bin/libmem-decl-headers-audit.py / state_header 同口径）
POINTER_FIELDS = ("memory_id", "content_path", "char_start", "char_end", "snippet")

#: 非 active 的声明状态（不参与建边；state_declarations 与 p3_declarations 两套写法）
INACTIVE_STATUS = {"provisional", "reject", "rejected", "retired", "obsolete"}

VERDICT_PASS, VERDICT_FAIL, VERDICT_SKIP, VERDICT_INFO = "PASS", "FAIL", "SKIP", "INFO"


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def truthy_key_fn():
    """与 v2 落库同口径的 object key 归一（优先复用 authority._key，失败才本地实现）。"""
    try:
        from services.B8_catalog.authority import _key as auth_key

        return auth_key
    except Exception:                                        # noqa: BLE001
        def _local(text: str) -> str:
            t = unicodedata.normalize("NFKC", str(text or "")).strip().lower()
            return re.sub(r"[\s\-_·、/]+", "", t)

        return _local


def tables_of(conn) -> set[str]:
    return {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}


def columns_of(conn, table: str) -> list[str]:
    return [r[1] for r in conn.execute('PRAGMA table_info("%s")' % table)]


def row_count(conn, table: str) -> int:
    try:
        return conn.execute('SELECT COUNT(*) FROM "%s"' % table).fetchone()[0]
    except sqlite3.Error:
        return 0


def cold_body(date: str, record_id: str) -> str:
    """冷库某条记录的 user+assistant 整轮原文（与 merge 的 _cold_texts 同口径）。"""
    path = os.path.join(COLD_VAULT, "%s.jsonl" % date)
    if not os.path.isfile(path):
        return ""
    try:
        for line in open(path, encoding="utf-8", errors="replace"):
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:                                # noqa: BLE001
                continue
            if str(rec.get("id") or "") == str(record_id):
                return (rec.get("user") or "") + "\n" + (rec.get("assistant") or "")
    except OSError:
        return ""
    return ""


class Checker:
    """收集 PASS/FAIL/SKIP 并打印；exit code 只由 FAIL（--strict 时加 SKIP）决定。"""

    def __init__(self, strict: bool = False):
        self.items: list[dict] = []
        self.strict = strict

    def add(self, no: str, name: str, verdict: str, detail: str) -> None:
        self.items.append({"no": no, "name": name, "verdict": verdict, "detail": detail})
        print("[%s] %s %s: %s" % (verdict, no, name, detail))

    @property
    def fails(self) -> int:
        return sum(1 for i in self.items if i["verdict"] == VERDICT_FAIL)

    @property
    def skips(self) -> int:
        return sum(1 for i in self.items if i["verdict"] == VERDICT_SKIP)

    @property
    def passes(self) -> int:
        return sum(1 for i in self.items if i["verdict"] == VERDICT_PASS)

    def exit_code(self) -> int:
        if self.fails:
            return 1
        if self.strict and self.skips:
            return 1
        return 0


# ---------------------------------------------------------------------------
# 声明表适配（state_declarations 正式路径 / p3_declarations 原型旧库）
# ---------------------------------------------------------------------------
def decl_adapter(conn, tables: set[str]) -> dict | None:
    """把两种声明表抹平成统一字段；返回 None = 本库没有可断言的声明表。"""
    if "state_declarations" in tables:
        cols = set(columns_of(conn, "state_declarations"))
        return {
            "table": "state_declarations",
            "from": "state_declarations d",
            "id": "d.id",
            "object": "d.object",                      # 已归一后的规范名
            "object_raw": None,                        # 该表不存原始 span
            "object_key": "d.object_key",
            "attribute": "d.attribute",
            "value": "d.value",
            "speech_act": "d.speech_act",
            "status": "COALESCE(d.object_status,'canonical')",
            "subject": "d.subject" if "subject" in cols else "''",
            "kind": "d.kind" if "kind" in cols else None,
            "owner_raw": None,
            "evidence_quote": "d.evidence_quote" if "evidence_quote" in cols else None,
            "evidence_start": "d.char_start" if "char_start" in cols else None,
            "evidence_end": "d.char_end" if "char_end" in cols else None,
            "memory_id": "d.memory_id",
            "content_path": "COALESCE(d.content_path,'')",
            "date": None,
            "record_id": None,
            "active_values": ("canonical",),
        }
    if "p3_declarations" in tables:
        cols = set(columns_of(conn, "p3_declarations"))
        join = "p3_declarations d"
        if "entities" in tables:
            join += " LEFT JOIN entities e ON e.entity_id = d.subject_id"
            obj = "COALESCE(e.canonical_name, d.object_raw)"
        else:
            obj = "d.object_raw"
        return {
            "table": "p3_declarations",
            "from": join,
            "id": "d.decl_id",
            "object": obj,
            "object_raw": "d.object_raw",
            "object_key": "d.object_key",
            "attribute": "d.attribute",
            "value": "d.value",
            "speech_act": "d.speech_act",
            "status": "d.status",
            "subject": "d.owner_id" if "owner_id" in cols else "''",
            "kind": "d.kind" if "kind" in cols else None,
            "owner_raw": "d.owner_raw" if "owner_raw" in cols else None,
            "evidence_quote": "d.evidence_quote" if "evidence_quote" in cols else None,
            "evidence_start": "d.evidence_start" if "evidence_start" in cols else None,
            "evidence_end": "d.evidence_end" if "evidence_end" in cols else None,
            "memory_id": "d.memory_id",
            "content_path": "''",
            "date": "d.date" if "date" in cols else None,
            "record_id": "d.record_id" if "record_id" in cols else None,
            "active_values": ("strict", "canonical"),
        }
    return None


def fetch_decls(conn, ad: dict) -> list[dict]:
    cols = ["%s AS id" % ad["id"], "%s AS object" % ad["object"],
            "%s AS object_key" % (ad["object_key"] or "''"),
            "%s AS status" % ad["status"], "%s AS subject" % ad["subject"],
            "%s AS memory_id" % ad["memory_id"],
            "%s AS attribute" % ad["attribute"],
            "%s AS value" % ad["value"],
            "%s AS speech_act" % ad["speech_act"]]
    if ad["kind"]:
        cols.append("%s AS kind" % ad["kind"])
    if ad["object_raw"]:
        cols.append("%s AS object_raw" % ad["object_raw"])
    if ad["owner_raw"]:
        cols.append("%s AS owner_raw" % ad["owner_raw"])
    if ad["evidence_quote"]:
        cols.append("%s AS evidence_quote" % ad["evidence_quote"])
    if ad["evidence_start"]:
        cols.append("%s AS evidence_start" % ad["evidence_start"])
    if ad["evidence_end"]:
        cols.append("%s AS evidence_end" % ad["evidence_end"])
    if ad["date"]:
        cols.append("%s AS date" % ad["date"])
    if ad["record_id"]:
        cols.append("%s AS record_id" % ad["record_id"])
    if ad["content_path"]:
        cols.append("%s AS content_path" % ad["content_path"])
    sql = "SELECT %s FROM %s" % (", ".join(cols), ad["from"])
    cur = conn.execute(sql)
    names = [d[0] for d in cur.description]
    return [dict(zip(names, row)) for row in cur.fetchall()]


def edges_table(conn, tables: set[str]) -> str | None:
    for name in ("declaration_edges", "p3_edges"):
        if name in tables:
            return name
    return None


# ---------------------------------------------------------------------------
# M1 映射留证
# ---------------------------------------------------------------------------
def check_m1(conn, ck: Checker, tables: set[str], ad: dict, decls: list[dict], key_fn) -> None:
    has_merge_log = "merge_log" in tables
    logs = []
    if has_merge_log:
        logs = list(conn.execute("SELECT from_key, to_key, decl_id FROM merge_log"))

    if ad["object_raw"]:
        # 完整口径：object_raw → canonical 有变化才需要映射留证
        need, mapped, bad_key, no_status = 0, 0, 0, 0
        log_ids = {r[2] for r in logs if r[2]}
        for d in decls:
            raw, obj = d.get("object_raw") or "", d.get("object") or ""
            if not raw:
                continue
            if key_fn(raw) != key_fn(obj):
                need += 1
                if d["id"] in log_ids:
                    mapped += 1
            if not d.get("object_key") or d.get("object_key") != key_fn(obj):
                bad_key += 1
            if not str(d.get("status") or "").strip():
                no_status += 1
        if has_merge_log:
            existing = {d["id"] for d in decls}
            bad_ref = sum(1 for _f, _t, did in logs if did and did not in existing)
            orphan = need - mapped
            ck.add("M1", "映射留证", VERDICT_PASS if (orphan == 0 and bad_ref == 0) else VERDICT_FAIL,
                   "需要映射的声明 %d 条中已留证 %d，孤儿 %d；merge_log 行 %d，引用不存在声明 %d"
                   % (need, mapped, orphan, len(logs), bad_ref))
        else:
            ok = bad_key == 0 and no_status == 0
            ck.add("M1", "映射留证（重建）", VERDICT_PASS if ok else VERDICT_FAIL,
                   "SKIP merge_log（沙箱无该表）：改查声明表自身 object→object_key/object_status，"
                   "声明 %d 条中 key 不自洽 %d、status 缺失 %d（需要映射 %d）"
                   % (len(decls), bad_key, no_status, need))
        return

    # 无 object_raw 的库（cloud-merge 产出的 state_declarations）：只能做等价重建
    bad_key = sum(1 for d in decls
                  if (d.get("object_key") or "") != key_fn(d.get("object") or ""))
    no_status = sum(1 for d in decls if not str(d.get("status") or "").strip())
    empty_obj = sum(1 for d in decls if not str(d.get("object") or "").strip())
    if has_merge_log:
        existing = {d["id"] for d in decls}
        bad_ref = sum(1 for _f, _t, did in logs if did and did not in existing)
        bad = bad_key + no_status + empty_obj + bad_ref
        ck.add("M1", "映射留证（重建）", VERDICT_PASS if bad == 0 else VERDICT_FAIL,
               "声明表无 object_raw（merge 未落原始 span），改查 object↔object_key↔status 自洽："
               "声明 %d 条中 key 不自洽 %d、status 缺失 %d、object 空 %d；"
               "merge_log 行 %d，坏引用 %d" % (len(decls), bad_key, no_status, empty_obj,
                                               len(logs), bad_ref))
        return
    bad = bad_key + no_status + empty_obj
    ck.add("M1", "映射留证（重建）", VERDICT_PASS if bad == 0 else VERDICT_FAIL,
           "SKIP merge_log（沙箱无该表）+ 无 object_raw：重建等价检查 object↔object_key↔object_status——"
           "声明 %d 条中 key 不自洽 %d、status 缺失 %d、object 空 %d"
           % (len(decls), bad_key, no_status, empty_obj))


def diagnose_m1_renames(ck: Checker, ad: dict, decls: list[dict], cloud: dict | None) -> None:
    """M1 旁证（INFO，不计入结论）：声明表无 object_raw 时，用 cloud 库反查 object 被改写的行。

    重建口径只能证明 object↔object_key 自洽，看不出「记忆库→记忆」这类规范化改写；
    这类改写若要「留证」，必须 merge_log 或声明行上的 object_raw。
    """
    cconn = cloud.get("conn") if cloud else None
    cols = cloud.get("cols") if cloud else set()
    if cconn is None or ad.get("object_raw"):
        return
    need_cols = {"memory_id", "object", "value", "attribute"}
    if not need_cols <= set(cols or ()):
        return
    cloud_by = {}
    for row in cconn.execute(
            "SELECT memory_id, object, attribute, value, speech_act, accepted FROM cloud_declarations"):
        if "accepted" in cols and not row[5]:
            continue
        cloud_by.setdefault((row[0], row[3], row[4]), (row[1], row[2]))
    renamed = []
    for d in decls:
        hit = cloud_by.get((d.get("memory_id"), d.get("value"), d.get("speech_act")))
        if not hit:
            continue
        raw_obj, raw_attr = hit
        if raw_obj and raw_obj != d.get("object"):
            renamed.append((raw_obj, d.get("object"), raw_attr, d.get("attribute")))
    if renamed:
        ck.add("M1-诊断", "object 改写未留映射（不计入结论）", VERDICT_INFO,
               "声明表无 object_raw / merge_log：%d 条 object 被规范化改写但无映射记录；例 %s"
               "；要 M1 完整留证需 merge_log 或声明行存 object_raw"
               % (len(renamed), renamed[:4]))


# ---------------------------------------------------------------------------
# M2 函数性 + 无环
# ---------------------------------------------------------------------------
def check_m2(conn, ck: Checker, tables: set[str], ad: dict, decls: list[dict], key_fn) -> None:
    active = [d for d in decls if str(d.get("status") or "") in ad["active_values"]]
    conflict = 0
    by_key: dict[str, set] = {}
    for d in active:
        canon = str(d.get("object") or "")
        if not canon:
            continue
        by_key.setdefault(str(d.get("object_key") or ""), set()).add(canon)
    conflict = sum(1 for _k, objs in by_key.items() if len(objs) > 1)
    # 反向函数性：一个对象不能裂成两个 key
    by_obj: dict[str, set] = {}
    for d in active:
        canon = str(d.get("object") or "")
        if canon:
            by_obj.setdefault(canon, set()).add(str(d.get("object_key") or ""))
    split = sum(1 for _o, keys in by_obj.items() if len(keys) > 1)

    multi_to = cycle = bad_canon = 0
    merge_note = "SKIP merge_log"
    if "merge_log" in tables:
        fwd: dict[str, str] = {}
        for fk, tk in conn.execute("SELECT from_key, to_key FROM merge_log"):
            if fk in fwd and fwd[fk] != tk:
                multi_to += 1
            fwd[fk] = tk
        parent: dict[str, str] = {}

        def find(x: str) -> str:
            parent.setdefault(x, x)
            root = x
            while parent[root] != root:
                root = parent[root]
            while parent[x] != root:
                parent[x], x = root, parent[x]
            return root

        for fk, tk in fwd.items():
            a, b = find(fk), find(tk)
            if a == b:
                cycle += 1
            else:
                parent[a] = b
        bad_canon = sum(1 for k in fwd if find(k) == k)
        merge_note = "merge_log 映射 %d 条" % len(fwd)
    ok = conflict == 0 and split == 0 and multi_to == 0 and cycle == 0 and bad_canon == 0
    ck.add("M2", "函数性+无环", VERDICT_PASS if ok else VERDICT_FAIL,
           "active 声明 %d 条：object_key→多 canonical %d，object→多 key %d；%s："
           "多目标冲突 %d，环 %d，from 兼最终 canonical %d"
           % (len(active), conflict, split, merge_note, multi_to, cycle, bad_canon))


# ---------------------------------------------------------------------------
# M3 簇同质
# ---------------------------------------------------------------------------
def check_m3(conn, ck: Checker, tables: set[str], ad: dict, decls: list[dict]) -> None:
    has_kind = bool(ad["kind"])
    has_owner = True
    kind_bad: list[tuple] = []
    owner_bad: list[tuple] = []
    clusters: dict[str, set] = {}
    for d in decls:
        clusters.setdefault(str(d.get("object_key") or ""), set()).add(d["id"])
    for okey in clusters:
        if has_kind:
            kinds = {str(d.get("kind") or "") for d in decls
                     if str(d.get("object_key") or "") == okey and str(d.get("kind") or "")}
            if len(kinds) > 1:
                kind_bad.append((okey, sorted(kinds)))
        owners = {str(d.get("subject") or "") for d in decls
                  if str(d.get("object_key") or "") == okey and str(d.get("subject") or "")}
        if len(owners) > 1:
            owner_bad.append((okey, sorted(owners)))
    if not has_kind and not decls:
        ck.add("M3", "簇同质", VERDICT_SKIP, "无声明（空表）")
        return
    if not has_kind:
        ok = not owner_bad
        ck.add("M3", "簇同质", VERDICT_PASS if ok else VERDICT_FAIL,
               "SKIP kind（声明表无 kind 列）：簇 %d 个，subject/owner 不唯一 %d"
               % (len(clusters), len(owner_bad))
               + ("；例 %s" % (owner_bad[:3],) if owner_bad else ""))
        return
    if not has_owner:
        ck.add("M3", "簇同质", VERDICT_SKIP, "无 kind/subject 列，无法检查")
        return
    ok = not kind_bad and not owner_bad
    ck.add("M3", "簇同质", VERDICT_PASS if ok else VERDICT_FAIL,
           "簇 %d 个：kind 不唯一 %d，subject/owner 不唯一 %d"
           % (len(clusters), len(kind_bad), len(owner_bad))
           + ("；例 %s" % ((kind_bad or owner_bad)[:3],) if (kind_bad or owner_bad) else ""))


# ---------------------------------------------------------------------------
# M4 边身份
# ---------------------------------------------------------------------------
def check_m4(conn, ck: Checker, tables: set[str], ad: dict, decls: list[dict]) -> dict:
    et = edges_table(conn, tables)
    if not et:
        ck.add("M4", "边身份", VERDICT_SKIP, "沙箱无 declaration_edges/p3_edges 表")
        return {"edges": 0, "bad": 0, "orphan": 0}
    rows = list(conn.execute('SELECT * FROM "%s"' % et))
    cols = columns_of(conn, et)
    by_id = {d["id"]: d for d in decls}
    bad, orphan = 0, 0
    examples = []
    for row in rows:
        rec = dict(zip(cols, row))
        old_id, new_id = rec.get("old_decl_id"), rec.get("new_decl_id")
        e_key, e_attr = str(rec.get("object_key") or ""), str(rec.get("attribute") or "")
        a, b = by_id.get(old_id), by_id.get(new_id)
        if a is None or b is None:
            orphan += 1
            continue
        a_key, b_key = str(a.get("object_key") or ""), str(b.get("object_key") or "")
        a_attr, b_attr = str(a.get("attribute") or ""), str(b.get("attribute") or "")
        if not (a_key == b_key == e_key and a_attr == b_attr == e_attr):
            bad += 1
            if len(examples) < 3:
                examples.append((old_id, new_id, (a_key, e_key, b_key),
                                 (a_attr, e_attr, b_attr)))
    ok = bad == 0 and orphan == 0
    ck.add("M4", "边身份", VERDICT_PASS if ok else VERDICT_FAIL,
           "边 %d 条：两端 object_key+attribute 与边记录不全等 %d，引用不存在声明 %d"
           % (len(rows), bad, orphan) + ("；例 %s" % (examples,) if examples else ""))
    return {"edges": len(rows), "bad": bad, "orphan": orphan, "table": et}


# ---------------------------------------------------------------------------
# M5 头必有据
# ---------------------------------------------------------------------------
def file_memory_ids(path: str, cache: dict) -> set[str]:
    """冷库文件 → 该文件里全部 memory_id（与 cold_locate.memory_id_for 同口径；带缓存）。"""
    key = ("file", path)
    if key in cache:
        return cache[key]
    ids: set[str] = set()
    if os.path.isfile(path):
        try:
            from services.B3_header_engine.cold_locate import date_from_path, memory_id_for
            date_str = date_from_path(path)
            text = open(path, encoding="utf-8", errors="replace").read()
            cache[("text", path)] = text
            for line in text.splitlines():
                raw = line.strip()
                if not raw:
                    continue
                try:
                    rec = json.loads(raw)
                except Exception:                        # noqa: BLE001
                    continue
                if isinstance(rec, dict) and rec.get("id") and date_str:
                    ids.add(memory_id_for(date_str, str(rec.get("id"))))
        except Exception:                                # noqa: BLE001
            ids = set()
    cache[key] = ids
    return ids


def _pointer_resolvable(conn, tables: set[str], d: dict, ad: dict, mem_cache: dict) -> bool:
    """一条声明的证据指针能否回原文：① 自身 content_path+span ② memories 表 ③ date+record_id→冷库。"""
    mid = str(d.get("memory_id") or "")
    if not mid:
        return False
    # ① 声明行自带文件级指针：文件里的 memory_id 集合要包含本条
    path = str(d.get("content_path") or "")
    if path and os.path.isfile(path):
        if mid in file_memory_ids(path, mem_cache):
            return True
    # ② memories 表：content_path 反解 memory_id
    if "memories" in tables:
        key = ("mem", mid)
        if key not in mem_cache:
            resolved = False
            row = conn.execute(
                "SELECT content_path FROM memories WHERE memory_id=?", (mid,)).fetchone()
            if row and row[0] and os.path.isfile(str(row[0])):
                resolved = mid in file_memory_ids(str(row[0]), mem_cache)
            mem_cache[key] = resolved
        if mem_cache[key]:
            return True
    # ③ p3 旧库：date+record_id → 冷库整轮，evidence_quote / span 成立即可
    date, rid = str(d.get("date") or ""), str(d.get("record_id") or "")
    if date and rid:
        body = cold_body(date, rid)
        if body:
            quote = str(d.get("evidence_quote") or "")
            if quote and quote in body:
                return True
            start, end = d.get("evidence_start"), d.get("evidence_end")
            if start is not None and end is not None:
                try:
                    if 0 <= int(start) < int(end) <= len(body) and body[int(start):int(end)].strip():
                        return True
                except (TypeError, ValueError):
                    pass
    return False


def probe_state_headers(db_path: str, decl_mids: set[str]) -> tuple[dict | None, str]:
    """按 headers-audit 口径跑一次 state_header.attach（只读 + 强制开开关）。"""
    try:
        import services.B3_header_engine.sqlite_store as ss
        from services.shared import features
        from services.B6_map_protocol import state_header
    except Exception as exc:                                 # noqa: BLE001
        return None, "import 失败：%s: %s" % (type(exc).__name__, exc)
    orig_get_conn, orig_enabled = ss.get_conn, features.enabled
    old_env = os.environ.get("LIBMEM_STATE_HEADER_BUDGET")

    def ro_conn(*_a, **_k):
        uri = "file:%s?mode=ro" % db_path.replace("\\", "/")
        return sqlite3.connect(uri, uri=True)

    def forced(name, *a, **k):
        if name in ("state_header", "state_declarations"):
            return True
        return orig_enabled(name, *a, **k)

    ss.get_conn = ro_conn
    features.enabled = forced
    os.environ["LIBMEM_STATE_HEADER_BUDGET"] = "1.0"        # items 只有 memory_id，预算要放宽
    try:
        items = [{"memory_id": m, "summary": "x" * 120} for m in sorted(decl_mids)]
        resp = state_header.attach({"items": items})
        sh = resp.get("state_header") or {}
        works = sh.get("works") or []
        evidence, violations = 0, []
        for w in works:
            cur = (w.get("current") or {}).get("memory_id")
            if cur and cur not in decl_mids and len(violations) < 20:
                violations.append(("current", w.get("work"), cur))
            for ev in w.get("evidence") or []:
                evidence += 1
                mid = ev.get("memory_id")
                if mid not in decl_mids and len(violations) < 20:
                    violations.append(("evidence", w.get("work"), mid))
                for field in POINTER_FIELDS:
                    if not ev.get(field) and len(violations) < 20:
                        violations.append(("pointer", w.get("work"), field))
        return {"works": len(works), "evidence": evidence, "violations": violations}, ""
    except Exception as exc:                                 # noqa: BLE001
        return None, "%s: %s" % (type(exc).__name__, exc)
    finally:
        ss.get_conn = orig_get_conn
        features.enabled = orig_enabled
        if old_env is None:
            os.environ.pop("LIBMEM_STATE_HEADER_BUDGET", None)
        else:
            os.environ["LIBMEM_STATE_HEADER_BUDGET"] = old_env


def check_m5(conn, ck: Checker, db_path: str, tables: set[str], ad: dict,
             decls: list[dict], edge_stat: dict) -> None:
    # (a) 边引用完整性
    orphan = edge_stat.get("orphan", 0)
    # (b) 每条声明有 memory_id + 证据指针可回原文
    mem_cache: dict = {}
    missing_mid, unresolved = 0, []
    for d in decls:
        if not str(d.get("memory_id") or ""):
            missing_mid += 1
        elif not _pointer_resolvable(conn, tables, d, ad, mem_cache):
            unresolved.append(str(d["id"])[:12])
    own_ptr_missing = sum(
        1 for d in decls
        if not str(d.get("content_path") or "")
        or d.get("evidence_start") is None or d.get("evidence_end") is None)
    # (c) headers-audit 口径：state_header 产出的头必须条条有声明依据 + 五字段指针
    decl_mids = {str(d.get("memory_id")) for d in decls if d.get("memory_id")}
    probe, probe_err = probe_state_headers(db_path, decl_mids) if decl_mids else (None, "无声明")
    probe_bad = len(probe["violations"]) if probe else 0
    detail_bits = []
    if probe is None:
        detail_bits.append("头口径 SKIP（%s）" % probe_err)
    else:
        detail_bits.append("头 %d 个/证据 %d 条，无据 %d"
                           % (probe["works"], probe["evidence"], probe_bad))
    detail_bits.append("边孤儿 %d" % orphan)
    detail_bits.append("声明 %d 条：缺 memory_id %d，指针不可回原文 %d"
                       % (len(decls), missing_mid, len(unresolved)))
    if own_ptr_missing:
        detail_bits.append("声明自身 content_path/char 区间为空 %d（靠 memories 反查）"
                           % own_ptr_missing)
    if unresolved:
        detail_bits.append("例 %s" % unresolved[:5])
    ok = orphan == 0 and missing_mid == 0 and not unresolved and probe_bad == 0
    ck.add("M5", "头必有据", VERDICT_PASS if ok else VERDICT_FAIL, "；".join(detail_bits))


# ---------------------------------------------------------------------------
# M6 抽取式接地
# ---------------------------------------------------------------------------
def _ground_rows(rows: list[dict], claim: str) -> tuple[int, int, int, list]:
    """对每条声明查 object_raw/owner_raw 是否在 quote / 整轮原文里。返回 (条数, quote失败, turn失败, 例)。"""
    q_fail = t_fail = 0
    examples = []
    for d in rows:
        body = ""
        if d.get("date") and d.get("record_id"):
            body = cold_body(str(d["date"]), str(d["record_id"]))
        quote = str(d.get("evidence_quote") or "")
        # p3 库给的是 evidence_quote + span；没 quote 才用 span 切
        if not quote and body and d.get("evidence_start") is not None:
            try:
                quote = body[int(d["evidence_start"]):int(d["evidence_end"])]
            except (TypeError, ValueError):
                quote = ""
        for field in ("object_raw", "owner_raw"):
            val = str(d.get(field) or "")
            if not val:
                continue
            if quote and val not in quote:
                q_fail += 1
                if len(examples) < 5:
                    examples.append(("%s/%s" % (claim, field), val, "quote", quote[:60]))
            if body and val not in body:
                t_fail += 1
                if len(examples) < 5:
                    examples.append(("%s/%s" % (claim, field), val, "turn", body[:60]))
    return len(rows), q_fail, t_fail, examples


def load_source_jsonl(decl_dir: str, pattern: str) -> dict:
    """源 jsonl → {(date, record_id, object, attribute, value): 原始声明}，供 M6 旁证。"""
    out = {}
    files = sorted(glob.glob(os.path.join(decl_dir, pattern)))
    for path in files:
        try:
            fh = open(path, encoding="utf-8-sig")
        except OSError:
            continue
        with fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except Exception:                        # noqa: BLE001
                    continue
                if not isinstance(d, dict):
                    continue
                k = (str(d.get("date") or ""), str(d.get("record_id") or ""),
                     str(d.get("object") or ""), str(d.get("attribute") or ""),
                     str(d.get("value") or ""))
                out.setdefault(k, d)
    return out


def check_m6(conn, ck: Checker, db_path: str, tables: set[str], ad: dict,
             cloud: dict | None, decl_dir: str, pattern: str) -> None:
    # ① 官方口径：声明源本身落了 object_raw/owner_raw 才能断言
    source_rows, source_name = [], None
    cconn = cloud.get("conn") if cloud else None
    if cloud and cconn is not None and "object_raw" in cloud.get("cols", set()):
        cols = columns_of(cconn, "cloud_declarations")
        rows = [dict(zip(cols, r)) for r in cconn.execute('SELECT * FROM cloud_declarations')]
        if "accepted" in cols:
            rows = [r for r in rows if r.get("accepted")]
        source_rows, source_name = rows, "cloud_declarations"
    elif ad.get("object_raw"):
        rows = fetch_decls(conn, ad)
        source_rows, source_name = rows, ad["table"]

    if not source_rows:
        missing = []
        if cloud:
            missing = [c for c in ("object_raw", "owner_raw", "kind")
                       if c not in cloud.get("cols", set())]
        ck.add("M6", "抽取式接地", VERDICT_SKIP,
               "声明表无 object_raw/owner_raw 字段 → 无法机械断言（需要 merge 落这两列；"
               "cloud_declarations 现有列：%s）"
               % (", ".join(sorted(cloud.get("cols", set()))) if cloud else "无 cloud_declarations"))
        # ② 旁证：源 jsonl 里对得上的行，用源 object_raw 与云证据/冷库原文比对（不计入结论）
        if cloud and decl_dir and os.path.isdir(decl_dir):
            src = load_source_jsonl(decl_dir, pattern)
            matched, miss, q_fail, t_fail = 0, 0, 0, 0
            owner_n = 0
            examples = []
            cols = columns_of(cconn, "cloud_declarations")
            rows = [dict(zip(cols, r)) for r in cconn.execute('SELECT * FROM cloud_declarations')]
            for rec in rows:
                if "accepted" in cols and not rec.get("accepted"):
                    continue
                k = (str(rec.get("date") or ""), str(rec.get("record_id") or ""),
                     str(rec.get("object") or ""), str(rec.get("attribute") or ""),
                     str(rec.get("value") or ""))
                s = src.get(k)
                if not s:
                    miss += 1
                    continue
                matched += 1
                body = cold_body(k[0], k[1])
                quote = str(rec.get("evidence_quote") or "")
                for field in ("object_raw", "owner_raw"):
                    val = str(s.get(field) or "")
                    if not val:
                        continue
                    if field == "owner_raw":
                        owner_n += 1
                    if val not in quote:
                        q_fail += 1
                        if len(examples) < 5:
                            examples.append(("%s" % field, val, "quote", quote[:50]))
                    if body and val not in body:
                        t_fail += 1
                        if len(examples) < 5:
                            examples.append(("%s" % field, val, "turn", body[:50]))
            ck.add("M6-诊断", "源 jsonl 旁证（不计入结论）", VERDICT_INFO,
                   "核对 accepted %d 条：源行命中 %d / 缺 %d；object_raw+owner_raw 不在 quote %d、"
                   "不在整轮原文 %d；owner_raw 非空 %d"
                   % (matched + miss, matched, miss, q_fail, t_fail, owner_n)
                   + ("；例 %s" % (examples,) if examples else ""))
        return

    n, q_fail, t_fail, examples = _ground_rows(source_rows, source_name or "")
    ok = q_fail == 0 and t_fail == 0
    ck.add("M6", "抽取式接地(quote级)", VERDICT_PASS if q_fail == 0 else VERDICT_FAIL,
           "%s %d 条：object_raw/owner_raw 不在 evidence_quote %d"
           % (source_name, n, q_fail) + ("；例 %s" % (examples[:3],) if examples else ""))
    ck.add("M6", "抽取式接地(turn级)", VERDICT_PASS if t_fail == 0 else VERDICT_FAIL,
           "%s %d 条：object_raw/owner_raw 不在整轮原文 %d"
           % (source_name, n, t_fail))


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------
def find_cloud_db(db_path: str, explicit: str | None) -> str | None:
    if explicit:
        return explicit if os.path.isfile(explicit) else None
    if db_path.endswith("-header.db"):
        cand = db_path[: -len("-header.db")] + ".db"
        if os.path.isfile(cand):
            return cand
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description="WP3.1 M1–M6 机械断言（只读沙箱库）")
    ap.add_argument("--db", required=True, help="沙箱 header 库（state_declarations/declaration_edges）")
    ap.add_argument("--cloud-db", default=None,
                    help="沙箱声明库（cloud_declarations，M6 用）；默认按 <name>-header.db→<name>.db 找")
    ap.add_argument("--decl-dir", default=DEFAULT_DECL_DIR,
                    help="源 jsonl 目录（M6 旁证用，默认 scratch/libmem-wp/decl-cloud）")
    ap.add_argument("--decl-pattern", default="dyn3-*.jsonl",
                    help="源 jsonl 通配（默认 dyn3-*.jsonl，即 v6 试点）")
    ap.add_argument("--json", default=None, help="把逐项结果另存为 JSON（写给报告/CI）")
    ap.add_argument("--strict", action="store_true", help="CI：SKIP 也算未通过（退出码 1）")
    args = ap.parse_args()

    db_path = os.path.abspath(args.db)
    if not os.path.isfile(db_path):
        print("沙箱库不存在：%s" % db_path)
        return 2
    cloud_path = find_cloud_db(db_path, os.path.abspath(args.cloud_db) if args.cloud_db else None)
    key_fn = truthy_key_fn()

    print("== M 层断言 · %s ==" % db_path)
    conn = sqlite3.connect(db_path)
    cconn = None
    try:
        tables = tables_of(conn)
        ad = decl_adapter(conn, tables)
        decls = fetch_decls(conn, ad) if ad else []
        status_dist: dict[str, int] = {}
        for d in decls:
            status_dist[str(d.get("status") or "").strip() or "(空)"] = \
                status_dist.get(str(d.get("status") or "").strip() or "(空)", 0) + 1
        cloud = None
        if cloud_path and os.path.isfile(cloud_path):
            cconn = sqlite3.connect(cloud_path)
            ctables = tables_of(cconn)
            if "cloud_declarations" in ctables:
                cloud = {"path": cloud_path,
                         "cols": set(columns_of(cconn, "cloud_declarations")),
                         "rows": row_count(cconn, "cloud_declarations"),
                         "conn": cconn}
        print("表规模: 声明表=%s(%d) 边=%s(%d) cloud=%s(%d) 状态分布=%s"
              % (ad["table"] if ad else "无", len(decls),
                 edges_table(conn, tables) or "无",
                 row_count(conn, edges_table(conn, tables)) if edges_table(conn, tables) else 0,
                 os.path.basename(cloud["path"]) if cloud else "无",
                 cloud["rows"] if cloud else 0, status_dist))

        ck = Checker(strict=args.strict)
        if not ad:
            for no, name in (("M1", "映射留证"), ("M2", "函数性+无环"), ("M3", "簇同质"),
                             ("M4", "边身份"), ("M5", "头必有据")):
                ck.add(no, name, VERDICT_SKIP, "本库无 state_declarations/p3_declarations")
        else:
            check_m1(conn, ck, tables, ad, decls, key_fn)
            diagnose_m1_renames(ck, ad, decls, cloud)
            check_m2(conn, ck, tables, ad, decls, key_fn)
            check_m3(conn, ck, tables, ad, decls)
            edge_stat = check_m4(conn, ck, tables, ad, decls)
            check_m5(conn, ck, db_path, tables, ad, decls, edge_stat)
        check_m6(conn, ck, db_path, tables, ad, cloud, args.decl_dir, args.decl_pattern)

        code = ck.exit_code()
        print("\n结果：PASS %d / SKIP %d / FAIL %d；exit code = %d%s"
              % (ck.passes, ck.skips, ck.fails, code,
                 "（--strict：SKIP 也算未通过）" if args.strict and ck.skips else ""))
        if args.json:
            payload = {"db": db_path, "cloud_db": cloud_path,
                       "strict": args.strict, "exit_code": code,
                       "pass": ck.passes, "skip": ck.skips, "fail": ck.fails,
                       "checks": ck.items}
            out_path = os.path.abspath(args.json)
            os.makedirs(os.path.dirname(out_path), exist_ok=True)
            with open(out_path, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=1)
            print("JSON:", out_path)
        return code
    finally:
        conn.close()
        if cconn is not None:
            cconn.close()


if __name__ == "__main__":
    sys.exit(main())
