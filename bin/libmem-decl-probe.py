# -*- coding: utf-8 -*-
"""WP3.1 §3.3 判据 #4 · 现值探针（只读，机械判分，零模型）。

对每个「已知答案」探针：
  must_have：当前值能在声明（或边）里找到，且带证据指针；
  must_not ：已作废/旧范围的值不被当成现行（命中 = 失败，转人工复核）。
判分全机械：按受控对象别名 + 属性 + 值归一，取该 (对象,属性) 最新有效声明为「现行值」；
有 declaration_edges 时把 old_value 标为已作废（不改变「最新=现行」的排序，只做旁证）。

数据来源（均为只读）：
  sandbox：scratch/libmem-wp/decl-cloud/batch-*.jsonl（178 条云端原始声明）
           → 用当前规则 validate(allow_provisional=True)+grounded 过滤后的通过集；
           指针 = 冷库文件 + record_id + 生效时间 + 证据句。
  prod   ：dsh-libmem/v2/data/index/header.db 的 state_declarations + declaration_edges；
           指针 = content_path + char_start/end + memory_id + source_turn。
不写任何 DB、不调 ensure_table、不建边。

用法：
    python bin/libmem-decl-probe.py                 # 沙箱 + 生产都跑
    python bin/libmem-decl-probe.py --mode sandbox
    python bin/libmem-decl-probe.py --mode prod --json
退出码：0 = 全部探针通过；1 = 有失败（或数据不可读）。
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import sqlite3
import sys
import unicodedata
from datetime import datetime

sys.stdout.reconfigure(encoding="utf-8")

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(PLUGIN_ROOT, "v2"))
CLOUD = os.path.abspath(os.path.join(PLUGIN_ROOT, "..", "scratch", "libmem-wp", "decl-cloud"))
PROD_DB = os.path.join(PLUGIN_ROOT, "v2", "data", "index", "header.db")
COLD_VAULT = os.path.join(PLUGIN_ROOT, "v2", "data", "cold_vault")

#: 探针集（ground truth 全部来自仓库可核实文件/决定，不来自声明或边）。
#:
#: objects       = 该对象的合法写法（归一后精确相等；不自由扩写）
#: attribute     = 闭集属性（与 state_declarations 的闭集一致）
#: must_have     = 现行值可接受的写法（value_type 归一后比较）
#: must_not      = 已作废 / 旧范围值；若被解析成现行 → 失败
#: value_type    = version / bool / text / path / number
#: ground_truth  = (文件:行 或 决定记录, 一句话依据)
PROBES = [
    {
        "id": "P01", "question": "重排模型现在用哪个？",
        "objects": ["重排模型", "重排模型选型", "rerank_model"],
        "attribute": "选型", "value_type": "text",
        "must_have": ["bge-reranker-v2-m3"],
        "must_not": ["Qwen3-Reranker-0.6B", "Qwen3"],
        "ground_truth": ("v2/services/B4_dual_gate_retrieval/retrieval.py:238 `_RERANK_MODEL = \"bge-reranker-v2-m3\"`；"
                         "11-06 盲评 bge 胜 23/Qwen3 胜 4 后决定不换（cold_vault/2026-11-06.jsonl）"),
    },
    {
        "id": "P02", "question": "插件许可证是什么？",
        "objects": ["许可证", "许可证声明", "license"],
        "attribute": "许可", "value_type": "text",
        "must_have": ["MIT"],
        "must_not": ["PolyForm"],
        "ground_truth": ("package.json:61 `\"license\": \"MIT\"`；仓库根 LICENSE 文件；"
                         "10-24 从 PolyForm 改为 MIT（cold_vault/2026-10-24.jsonl）"),
    },
    {
        "id": "P03", "question": "提示词策略现在是哪个版本？",
        "objects": ["提示词策略"],
        "attribute": "版本", "value_type": "version",
        "must_have": ["v6"],
        "must_not": ["v5"],
        "ground_truth": ("10-01 决定 v5→v6 并实测生效（cold_vault/2026-10-01.jsonl 轮次 143449167044："
                         "「v6 生效了（cat5 拒答 36/50）」）；仓库内无 v7 落地记录"),
    },
    {
        "id": "P04", "question": "向量索引用什么文本？（生产默认）",
        "objects": ["向量源", "向量来源"],
        "attribute": "选型", "value_type": "text",
        "must_have": ["summary", "摘要"],
        "must_not": ["原文", "raw"],
        "ground_truth": ("v2/services/B4_dual_gate_retrieval/retrieval.py:363 `_candidate_text()` = "
                         "`summary + core_entities`（默认索引摘要+实体）；docs/六维调整清单-20261125.md:12 "
                         "`index_source: summary` 是默认，raw 只是实验台开关"),
    },
    {
        "id": "P05", "question": "重排候选池（rerank_pool）现在多大？",
        "objects": ["检索池", "检索池大小", "重排池", "rerank_pool"],
        "attribute": "数量", "value_type": "number",
        "must_have": ["30"],
        "must_not": ["20", "50", "250", "约250条"],
        "ground_truth": "v2/config.yaml:157 `rerank_pool: 30`（11-30 定；pool20 对开放域负收益、pool50 超延迟线）",
    },
    {
        "id": "P06", "question": "注入去重开关现在开着吗？",
        "objects": ["去重开关", "去重默认开关", "去重默认值", "去重", "dedupe_injected"],
        "attribute": "开关", "value_type": "bool",
        "must_have": ["关闭"],
        "must_not": ["开启"],
        "ground_truth": "lib/recall.js:164 `dedupe_injected: false`（默认关）；README.md:158；12-04 决定去重默认关",
    },
    {
        "id": "P07", "question": "插件当前版本号是多少？",
        "objects": ["版本号", "插件版本", "记忆插件版本"],
        "attribute": "版本", "value_type": "version",
        "must_have": ["1.4.6"],
        "must_not": ["1.4.0", "1.4.1", "1.4.2", "1.4.4", "1.4.5", "1.3"],
        "ground_truth": "package.json:3 `\"version\": \"1.4.6\"`（当前工作区版本）",
    },
    {
        "id": "P08", "question": "提炼（温提取）模型现在用哪个？",
        "objects": ["提炼模型", "归纳用的模型"],
        "attribute": "选型", "value_type": "text",
        "must_have": ["9B", "Qwen3.5-9B-Q4_K_M"],
        "must_not": ["4B", "Qwen3.5-4B-Q4_K_M"],
        "ground_truth": "v2/config.yaml:43 `model: Qwen3.5-9B-Q4_K_M`（11-06 4B→9B）",
    },
    {
        "id": "P09", "question": "评测判分器现在用哪版？",
        "objects": ["判分器", "判分器版本", "grade_exam"],
        "attribute": "版本", "value_type": "version",
        "must_have": ["v2", "2"],
        "must_not": ["v1", "1"],
        "ground_truth": ("dsh-libmem-archive/v2-docs/评测卷-20261104/评审包/grade_exam_v2.py 存在；"
                         "docs/LibMem-评估标准-v1-20261122.md 以 grade_exam_v2.py 为判分口径（卷 A）"),
    },
    {
        "id": "P10", "question": "检索默认全查（always_query）开着吗？",
        "objects": ["全查开关", "always_query", "全查"],
        "attribute": "开关", "value_type": "bool",
        "must_have": ["开"],
        "must_not": ["关"],
        "ground_truth": "lib/config.js:149 `always_query: true`；CHANGELOG 1.4.0",
    },
    {
        "id": "P11", "question": "邻居扩窗（expand_window）现在开着吗？",
        "objects": ["扩窗开关", "扩窗", "邻居扩窗", "expand_window"],
        "attribute": "开关", "value_type": "bool",
        "must_have": ["关闭"],
        "must_not": ["开启"],
        "ground_truth": "v2/config.yaml:237 `expand_window: 0`（0=关闭，默认，行为与改动前逐字一致）",
    },
    {
        "id": "P12", "question": "会话日志根目录在哪？",
        "objects": ["会话日志", "会话日志路径", "会话日志根"],
        "attribute": "路径", "value_type": "path",
        "must_have": ["C:\\Users\\admin\\.dsh\\sessions"],
        "must_not": ["shufang-os"],
        "ground_truth": r"用户 12-02 决定 + 目录真实存在（Test-Path C:\Users\admin\.dsh\sessions = True）；docs 补漏记录 12-02",
    },
    {
        "id": "P13", "question": "生产桥跑的是哪份工作区代码？",
        "objects": ["生产桥"],
        "attribute": "路径", "value_type": "path",
        "must_have": ["dsh-libmem/v2"],
        "must_not": ["shufang-os/v2"],
        "ground_truth": (r"C:\Users\admin\.dsh\profiles\desktop\cordis.patch.yml 的 libmem.projectRoot = "
                         r"D:\Deepseek Harness\dsh-libmem\v2"),
    },
    {
        "id": "P14", "question": "自动提炼的调度间隔是多久？",
        "objects": ["调度", "提炼调度", "自动提炼", "抽取调度", "extract_schedule"],
        "attribute": "数量", "value_type": "text",
        "must_have": ["3小时", "每3小时"],
        "must_not": ["10分钟", "6小时", "1小时"],
        "ground_truth": "v2/config.yaml:9 `extract_schedule.interval.hours: 3`（另 cron 08:00/18:00/22:00）",
    },
]


def _nfkc(s: str) -> str:
    return unicodedata.normalize("NFKC", str(s or "")).strip()


def norm_obj(s: str) -> str:
    return _nfkc(s).replace(" ", "").lower()


def norm_value(v: str, vtype: str) -> str:
    t = _nfkc(v).strip().strip("`'\"“”。，, ")
    t = t.replace(" ", "")
    if vtype == "version":
        t = t.lower()
        if t.startswith("v") and len(t) > 1 and t[1].isdigit():
            t = t[1:]
        return t
    if vtype == "bool":
        low = t.lower()
        if low in ("关闭", "关", "关着", "false", "off", "0", "停用", "禁用", "否"):
            return "false"
        if low in ("开启", "开", "开着", "true", "on", "1", "启用", "是"):
            return "true"
        return low
    if vtype == "number":
        m = re.search(r"\d+(?:\.\d+)?", t)
        return m.group(0) if m else t
    if vtype == "path":
        return t.replace("/", "\\").rstrip("\\").lower()
    return t.lower()


def _scope_dist(decls: list[dict]) -> dict:
    out: dict[str, int] = {}
    for d in decls:
        s = str(d.get("scope") or "unknown")
        out[s] = out.get(s, 0) + 1
    return dict(sorted(out.items()))


#: 探针的「生产现行」判定：只有 prod 声明的值能当现行；test/lab/history/unknown 不算。
PROBE_SCOPES = ("prod",)
#: 宽松口径：unknown 参与排序（但绝不把 test/lab/history 当生产）。
PROBE_SCOPES_WITH_UNKNOWN = ("prod", "unknown")

#: scope 规则集（--scope-rules；默认 v1 = 旧行为）
SCOPE_RULES_USED = "v1"


def filter_by_scope(decls: list[dict], allow: tuple[str, ...] | None = None) -> list[dict]:
    """scope 过滤（纯函数，便于测试）：allow=None 原样返回（默认关，旧行为）。"""
    if allow is None:
        return list(decls)
    allowed = set(allow)
    return [d for d in decls if str(d.get("scope") or "unknown") in allowed]


def _scope_from_pointer(row: dict) -> str:
    """生产库无 scope 列时，从声明的证据指针（content_path + char 区间）回原文推断范围。"""
    path = str(row.get("content_path") or "")
    start, end = row.get("char_start"), row.get("char_end")
    if not (path and os.path.isfile(path) and start is not None and end is not None):
        return "unknown"
    try:
        raw = open(path, encoding="utf-8", errors="replace").read()[int(start):int(end)]
        rec = json.loads(raw)
        body = (rec.get("user") or "") + "\n" + (rec.get("assistant") or "")
    except (OSError, ValueError, TypeError):
        return "unknown"
    from services.B8_catalog import state_declarations as D
    return D.infer_scope(body, value=str(row.get("value") or ""), rules=SCOPE_RULES_USED,
                         effective_time=str(row.get("effective_time") or ""))


def _parse_time(s: str):
    if not s:
        return datetime.min
    s = str(s).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
        return dt.replace(tzinfo=None)
    except ValueError:
        try:
            return datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S")
        except ValueError:
            return datetime.min


# ---------------------------------------------------------------- sandbox mode

def cold_vault_index() -> dict:
    """(date, record_id) → 冷库记录。"""
    out = {}
    for path in sorted(glob.glob(os.path.join(COLD_VAULT, "*.jsonl"))):
        date = os.path.basename(path)[:-len(".jsonl")]
        try:
            for line in open(path, encoding="utf-8", errors="replace"):
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                rid = str(rec.get("id") or "")
                if rid:
                    out[(date, rid)] = rec
        except OSError:
            continue
    return out


def load_sandbox() -> tuple[list[dict], dict]:
    """当前规则通过集 → 统一声明结构。返回 (decls, meta)。"""
    sys.path.insert(0, os.path.join(PLUGIN_ROOT, "v2"))
    from services.B8_catalog import state_declarations as D

    idx = cold_vault_index()
    rows = []
    for f in sorted(glob.glob(os.path.join(CLOUD, "batch-*.jsonl"))):
        date = os.path.basename(f)[len("batch-"):-len(".jsonl")]
        for line in open(f, encoding="utf-8-sig"):
            line = line.strip()
            if not line:
                continue
            d = json.loads(line)
            rec = idx.get((date, str(d.get("record_id") or ""))) or {}
            body = ((rec.get("user") or "") + "\n" + (rec.get("assistant") or ""))
            decl = {"memory_id": "x", "object": d.get("object"), "attribute": d.get("attribute"),
                    "value": d.get("value"), "speech_act": d.get("speech_act")}
            ok, _why = D.validate(decl, allow_provisional=True)
            if not ok or not D.grounded(decl, [body]):
                continue
            rows.append({
                "object": str(d.get("object") or ""),
                "attribute": D.normalize_attr(str(d.get("object") or ""), str(d.get("attribute") or "")),
                "value": str(d.get("value") or ""),
                "speech_act": str(d.get("speech_act") or ""),
                "effective_time": rec.get("time") or date,
                "scope": D.infer_scope(str(d.get("evidence_quote") or ""), body,
                                       value=str(d.get("value") or ""),
                                       rules=SCOPE_RULES_USED,
                                       effective_time=str(rec.get("time") or date)),
                "id": "sbx-" + hashlib.md5(
                    (date + "|" + str(d.get("record_id")) + "|" + str(d.get("object")) + "|"
                     + str(d.get("attribute")) + "|" + str(d.get("value"))).encode("utf-8")).hexdigest()[:12],
                "pointer": "cold_vault/%s.jsonl#%s@%s quote=%s" % (
                    date, d.get("record_id"), rec.get("time") or date,
                    str(d.get("evidence_quote") or "")[:60]),
                "evidence_quote": d.get("evidence_quote"),
                "source": "sandbox",
            })
    meta = {"mode": "sandbox", "declarations": len(rows),
            "by_scope": _scope_dist(rows),
            "batch_rows": 178,
            "source": "batch-*.jsonl + current validate/grounded",
            "validator_sha256": hashlib.sha256(
                open(os.path.join(PLUGIN_ROOT, "v2", "services", "B8_catalog", "state_declarations.py"),
                     "rb").read()).hexdigest()}
    return rows, meta


# ---------------------------------------------------------------- prod mode

def load_prod() -> tuple[list[dict], dict, list[dict]]:
    uri = "file:" + PROD_DB.replace("\\", "/") + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    cols = {r[1] for r in conn.execute("PRAGMA table_info(state_declarations)")}
    rows = []
    for r in conn.execute("SELECT * FROM state_declarations"):
        d = dict(r)
        scope = ""
        if "scope" in cols:
            scope = str(d.get("scope") or "").strip()
        if scope not in ("prod", "test", "lab", "history", "unknown"):
            scope = _scope_from_pointer(d)
        rows.append({
            "object": str(d.get("object") or d.get("object_key") or ""),
            "attribute": str(d.get("attribute") or ""),
            "value": str(d.get("value") or ""),
            "speech_act": str(d.get("speech_act") or ""),
            "effective_time": d.get("effective_time") or "",
            "scope": scope,
            "id": str(d.get("id") or ""),
            "pointer": "%s:%s-%s memory=%s turn=%s" % (
                d.get("content_path") or "", d.get("char_start"), d.get("char_end"),
                d.get("memory_id") or "", d.get("source_turn") or ""),
            "evidence_quote": "",
            "source": "prod",
        })
    edges = []
    try:
        for r in conn.execute("SELECT * FROM declaration_edges"):
            edges.append(dict(r))
    except sqlite3.Error:
        pass
    conn.close()
    meta = {"mode": "prod", "declarations": len(rows), "edges": len(edges),
            "by_scope": _scope_dist(rows),
            "source": PROD_DB, "db_sha256": hashlib.sha256(open(PROD_DB, "rb").read()).hexdigest()}
    return rows, meta, edges


# ---------------------------------------------------------------- scoring

def match_decls(decls: list[dict], probe: dict) -> list[dict]:
    aliases = {norm_obj(x) for x in probe["objects"]}
    attr = probe["attribute"]
    out = []
    for d in decls:
        if norm_obj(d["object"]) not in aliases:
            continue
        if norm_value(d["attribute"], "text") != norm_value(attr, "text"):
            continue
        out.append(d)
    out.sort(key=lambda x: (_parse_time(x["effective_time"]), x["id"]))
    return out


def resolve(decls: list[dict], probe: dict, scope_allow: tuple[str, ...] | None = None) -> dict:
    """取「现行值」：默认按最新声明；给了 scope_allow 就只用这些范围的声明。

    P04（向量源=原文）就是被 09-30 的测试端声明当成现行的：过滤掉 test 之后它变
    「无生产声明」，错值不再冒充生产现行（是否 PASS 另算，见报告）。
    """
    matched = match_decls(filter_by_scope(decls, allow=scope_allow), probe)
    if not matched:
        return {"current": None, "matched": [],
                "reason": "无声明（该对象/属性从未被捕获）" if scope_allow is None
                          else "无生产声明（该对象/属性只有 %s 之外的记录）" % ("/".join(scope_allow),)}
    latest = matched[-1]
    return {"current": latest, "matched": matched, "reason": ""}


def score_one(decls: list[dict], probe: dict, edges: list[dict] | None = None,
              scope_allow: tuple[str, ...] | None = None) -> dict:
    res = resolve(decls, probe, scope_allow=scope_allow)
    out = {"id": probe["id"], "question": probe["question"], "pass": False, "checks": {},
           "pointer": "", "current_value": None, "detail": ""}
    cur = res["current"]
    if cur is None:
        out["checks"] = {"must_have": False, "must_not": True}
        out["detail"] = res["reason"]
        return out
    vtype = probe["value_type"]
    cur_norm = norm_value(cur["value"], vtype)
    have = [norm_value(v, vtype) for v in probe["must_have"]]
    must_have_ok = cur_norm in have
    # 同值但写法不同（如 摘要 vs summary）在 text 类型下额外做包含匹配
    if not must_have_ok and vtype == "text":
        must_have_ok = any(h and (h in cur_norm or cur_norm in h) for h in have)
    nots = [norm_value(v, vtype) for v in probe["must_not"]]
    must_not_ok = not any(cur_norm == n or (vtype == "path" and n and n in cur_norm) for n in nots)
    pointer_ok = bool(str(cur.get("pointer") or "").strip())
    out["checks"] = {"must_have": must_have_ok, "must_not": must_not_ok, "pointer": pointer_ok}
    out["pass"] = bool(must_have_ok and must_not_ok and pointer_ok)
    out["pointer"] = cur["pointer"]
    out["current_value"] = cur["value"]
    out["current_time"] = cur["effective_time"]
    out["current_scope"] = cur.get("scope") or "unknown"
    out["evidence_quote"] = cur.get("evidence_quote") or ""
    # 旁证：边上是否显式把 must_not 值标成 old → new
    if edges:
        hit = [e for e in edges
               if norm_obj(e.get("object_key") or "") in {norm_obj(x) for x in probe["objects"]}
               and any(norm_value(str(e.get("old_value") or ""), vtype) == n for n in nots)]
        if hit:
            out["superseded_by_edge"] = [
                {"old": e.get("old_value"), "new": e.get("new_value"),
                 "created_at": e.get("created_at")} for e in hit]
    if not out["pass"]:
        if not must_have_ok:
            out["detail"] = "现行为「%s」（%s），不等于 must_have %s" % (
                cur["value"], cur["effective_time"], probe["must_have"])
        elif not must_not_ok:
            out["detail"] = "现行仍是被否定的旧值「%s」（%s）" % (cur["value"], cur["effective_time"])
        else:
            out["detail"] = "指针为空"
    return out


def run_mode(mode: str, scope_allow: tuple[str, ...] | None = None) -> tuple[dict, int]:
    if mode == "sandbox":
        decls, meta = load_sandbox()
        edges = None
    else:
        decls, meta, edges = load_prod()
    kept = filter_by_scope(decls, allow=scope_allow)
    meta["scope_filter"] = list(scope_allow) if scope_allow else []
    meta["scoped_declarations"] = len(kept)
    results = [score_one(decls, p, edges, scope_allow=scope_allow) for p in PROBES]
    passed = sum(1 for r in results if r["pass"])
    report = {"meta": meta, "probes": results, "passed": passed, "total": len(results)}
    return report, passed


def print_report(report: dict) -> None:
    meta = report["meta"]
    print("=" * 78)
    print("[%s] 声明 %d 条%s" % (meta["mode"], meta["declarations"],
                                 ("，边 %d 条" % meta["edges"]) if "edges" in meta else ""))
    if meta.get("by_scope"):
        print("范围分布：%s" % json.dumps(meta["by_scope"], ensure_ascii=False))
    if meta.get("scope_filter"):
        print("范围过滤：开（只认 %s）；可参与判分的声明 %d/%d 条"
              % ("+".join(meta["scope_filter"]), meta.get("scoped_declarations", 0),
                 meta["declarations"]))
    print("数据：%s" % meta.get("source"))
    print("-" * 78)
    for r in report["probes"]:
        flag = "PASS" if r["pass"] else "FAIL"
        print("[%s] %s %s" % (flag, r["id"], r["question"]))
        print("       现行：%s（scope=%s）  | 指针：%s" % (
            r["current_value"], r.get("current_scope") or "unknown", (r["pointer"] or "（无）")[:150]))
        if not r["pass"]:
            print("       原因：%s" % r["detail"])
        if r.get("superseded_by_edge"):
            print("       边旁证：%s" % json.dumps(r["superseded_by_edge"], ensure_ascii=False))
    print("-" * 78)
    print("通过 %d/%d = %.1f%%" % (report["passed"], report["total"],
                                    100.0 * report["passed"] / report["total"]))
    if report["passed"] < report["total"]:
        print("未通过：" + ", ".join(r["id"] for r in report["probes"] if not r["pass"]))
    print()


def main() -> int:
    ap = argparse.ArgumentParser(description="WP3.1 现值探针（只读机械判分）")
    ap.add_argument("--mode", choices=["sandbox", "prod", "both"], default="both")
    ap.add_argument("--scope-filter", nargs="?", const="prod",
                    choices=["prod", "prod+unknown"], default=None,
                    help="只把 prod（或 prod+unknown）声明当现行；默认关。"
                         "prod=严格（修 P04）；prod+unknown=unknown 也参选（保覆盖）")
    ap.add_argument("--json", action="store_true", help="把完整结果以 JSON 打到 stdout 末尾")
    ap.add_argument("--json-out", default="", help="另存 JSON 文件路径")
    ap.add_argument("--scope-rules", choices=("v1", "v2"), default="v1",
                    help="scope 规则集（默认 v1；v2=2026-12-06 规则升级，需与合并脚本同口径）")
    args = ap.parse_args()
    global SCOPE_RULES_USED
    SCOPE_RULES_USED = args.scope_rules
    scope_allow = None
    if args.scope_filter == "prod":
        scope_allow = PROBE_SCOPES
    elif args.scope_filter == "prod+unknown":
        scope_allow = PROBE_SCOPES_WITH_UNKNOWN

    modes = ["sandbox", "prod"] if args.mode == "both" else [args.mode]
    reports, all_ok = [], True
    for m in modes:
        report, passed = run_mode(m, scope_allow=scope_allow)
        print_report(report)
        reports.append(report)
        all_ok = all_ok and passed == report["total"]
    if args.json or args.json_out:
        payload = {"reports": reports}
        text = json.dumps(payload, ensure_ascii=False, indent=1)
        if args.json_out:
            os.makedirs(os.path.dirname(os.path.abspath(args.json_out)), exist_ok=True)
            open(args.json_out, "w", encoding="utf-8").write(text)
        if args.json:
            print("JSON_BEGIN")
            print(text)
            print("JSON_END")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
