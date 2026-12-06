# -*- coding: utf-8 -*-
"""WP3.1 §3.3 判据 #8「误采旧值率」与 #10「格式错误率」—— 只读、机械、可复现，零模型。

**这个脚本回答两个问题**
========================
#8 误采旧值率：系统把「已经作废/不在生产范围」的旧值当成现值交出去的次数，占「系统
   真的给出了现行值断言的题数」的比例。分母**不含**「无声明→不答」的题（那是覆盖缺口，
   不是误采），但必须同时报覆盖率，否则「靠不答刷分」看不出来。口径与候选口径见
   docs/reports/机械指标8-10-20261206.md。

#10 格式错误率：交付块（检索结果 dict + 可选的 state_header 段）里出现
   ①不可解析/异常 ②JSON 混入 ③字段缺失 ④长度越界 的次数，占交付块总数。

**数据从哪来（全只读）**
========================
- 沙箱声明集：scratch/libmem-wp/decl-cloud/batch-*.jsonl 经「当前规则」validate+grounded
  的通过集（2026-12-06 实测 88 条；与 bin/libmem-decl-probe.py 同一口径，直接复用它的
  加载器与探针集，避免两处漂移）。
- 沙箱交付块：scratch/libmem-wp/decl-cloud/v7-header.db（沙箱快照，不写）。
- 生产：dsh-libmem/v2/data/index/header.db，**只读**（sqlite ?mode=ro），只 SELECT。
- 检索：本机不跑 B4（要嵌入/重排模型），交付块用「声明对象 → 沙箱记忆摘要的字符二元组
  重叠」机械模拟 top-15。这只为造出接近真实的交付形态，**不要拿它当召回率证据**。

**怎么跑**
==========
    python bin/libmem-decl-metrics.py --metric 8
    python bin/libmem-decl-metrics.py --metric 10 --json-out scratch/.../m10.json
    python bin/libmem-decl-metrics.py --metric both
退出码：0 = 脚本跑完（不代表指标达标）；1 = 数据不可读。

**为什么要有这个脚本**
====================
交付书 #8/#10 之前一直写「未测」：不是没数据，而是没有一个把「借旧值」和「格式坏了」
拆成可机械复核的数的口径。这个脚本只做两件事：把口径写死在代码里、把分子分母连同
Wilson 区间一起打出来；它不做判断、不调模型、不改任何表。
"""
from __future__ import annotations

import argparse
import contextlib
import copy
import importlib.util
import io
import json
import math
import os
import re
import sqlite3
import sys

sys.stdout.reconfigure(encoding="utf-8")

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKSPACE = os.path.dirname(PLUGIN_ROOT)
V2 = os.path.join(PLUGIN_ROOT, "v2")
sys.path.insert(0, V2)

CLOUD = os.path.join(WORKSPACE, "scratch", "libmem-wp", "decl-cloud")
SANDBOX_DB = os.path.join(CLOUD, "v7-header.db")
PROD_DB = os.path.join(V2, "data", "index", "header.db")
PROBE_PY = os.path.join(PLUGIN_ROOT, "bin", "libmem-decl-probe.py")

#: 判据 #8 的通过线（交付书 §3.3 #8）
TARGET_8 = 0.05
#: 判据 #10 的通过线（交付书 §3.3 #10）
TARGET_10 = 0.01

Z95 = 1.959963984540054


# ---------------------------------------------------------------------------
# 统计小工具
# ---------------------------------------------------------------------------
def wilson(k: int, n: int, z: float = Z95) -> tuple[float, float]:
    """Wilson 95% 区间（小样本比正态近似可靠；报告一律给区间，不当点估计用）。"""
    if n <= 0:
        return (0.0, 1.0)
    p = k / n
    den = 1.0 + z * z / n
    center = (p + z * z / (2.0 * n)) / den
    half = z * math.sqrt(p * (1.0 - p) / n + z * z / (4.0 * n * n)) / den
    return (max(0.0, center - half), min(1.0, center + half))


def n_for_upper0(target: float, z: float = Z95) -> int:
    """零错误时，要让 Wilson 上界 ≤ target 所需的最小样本量（告诉用户还差多少条）。"""
    for n in range(1, 4001):
        if wilson(0, n, z)[1] <= target:
            return n
    return -1


def ro_conn(db_path: str) -> sqlite3.Connection:
    """只读连接（mode=ro）；不存在就抛错，绝不创建/写入。"""
    if not os.path.isfile(db_path):
        raise FileNotFoundError(db_path)
    conn = sqlite3.connect("file:" + db_path.replace("\\", "/") + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


# ---------------------------------------------------------------------------
# #8 · 误采旧值率
# ---------------------------------------------------------------------------
def _load_probe_module():
    """复用 bin/libmem-decl-probe.py 的探针集与两种加载器（同一口径，不复制）。"""
    spec = importlib.util.spec_from_file_location("libmem_decl_probe", PROBE_PY)
    if spec is None or spec.loader is None:
        raise RuntimeError("无法加载 %s" % PROBE_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


#: scope 策略 → probe.run_mode 的 scope_allow 参数
SCOPE_POLICIES = {
    "none": None,                        # 不过滤：任何范围的最新声明都当「现行」
    "prod": ("prod",),                   # 严格：只认生产范围
    "prod+unknown": ("prod", "unknown"),  # 宽松：unknown 也参选
}


def classify_probe(result: dict) -> str:
    """一条探针的结果 → 四分类（机械、只看 checks/current_value）。

    no_answer   系统没给出任何现行值断言（无声明 / 无生产声明）
    hit         断言值 = 现行正确值
    stale       断言值 = 已作废 / 旧范围的值      ← #8 的分子
    other_wrong 断言值既不是正确值也不是已知旧值（例如同名不同物）
    """
    if result.get("current_value") is None:
        return "no_answer"
    checks = result.get("checks") or {}
    if not checks.get("must_not", True):
        return "stale"
    if checks.get("must_have"):
        return "hit"
    return "other_wrong"


def metrics8(mode: str, probe_mod) -> dict:
    """跑 #8：每种 scope 策略一份「分子/分母/率/Wilson」，外加覆盖率。"""
    out = {"metric": 8, "mode": mode, "policies": {}}
    for policy, scope_allow in SCOPE_POLICIES.items():
        report, _passed = probe_mod.run_mode(mode, scope_allow=scope_allow)
        rows = []
        for r in report["probes"]:
            rows.append({
                "id": r["id"], "question": r["question"],
                "verdict": classify_probe(r),
                "current_value": r.get("current_value"),
                "current_scope": r.get("current_scope") or "unknown",
                "pointer": (r.get("pointer") or "")[:160],
            })
        answered = [x for x in rows if x["verdict"] != "no_answer"]
        stale = [x for x in answered if x["verdict"] == "stale"]
        other = [x for x in answered if x["verdict"] == "other_wrong"]
        hit = [x for x in answered if x["verdict"] == "hit"]
        n, k = len(answered), len(stale)
        lo, hi = wilson(k, n)
        out["policies"][policy] = {
            "scope_allow": list(scope_allow) if scope_allow else [],
            "declarations": report["meta"]["declarations"],
            "by_scope": report["meta"].get("by_scope") or {},
            "total_questions": len(rows),
            "denominator_answered": n,
            "numerator_stale": k,
            "numerator_other_wrong": len(other),
            "hits": len(hit),
            "rate": (k / n) if n else None,
            "wilson": [lo, hi],
            "coverage": (n / len(rows)) if rows else 0.0,
            "probes": rows,
        }
        out["required_n_zero_error"] = n_for_upper0(TARGET_8)
    return out


def print_metrics8(res: dict) -> None:
    req = res["required_n_zero_error"]
    print("=" * 78)
    print("[#8 误采旧值率] 数据源：%s" % res["mode"])
    print("口径：分子=把已作废/非生产范围的值当现值交出的题数；"
          "分母=系统真的给出「现行值」断言的题数")
    print("      （无声明→不答 不计入分母，但覆盖率单列；跨范围「同名不同物」单列为 other_wrong）")
    print("      零错误时，要让 Wilson 上界 ≤5%% 需 n≥%d 条已答状态题。" % req)
    print("-" * 78)
    print("%-12s %6s %6s %6s %7s  %-18s %8s" % (
        "scope策略", "已答", "旧值", "他错", "误采率", "Wilson95%", "覆盖率"))
    for policy, p in res["policies"].items():
        rate = "(无样本)" if p["rate"] is None else "%.1f%%" % (100 * p["rate"])
        ci = "—" if p["denominator_answered"] == 0 else "[%.1f%%, %.1f%%]" % (
            100 * p["wilson"][0], 100 * p["wilson"][1])
        print("%-12s %6d %6d %6d %7s  %-18s %7.1f%%（%d/%d 题）" % (
            policy, p["denominator_answered"], p["numerator_stale"],
            p["numerator_other_wrong"], rate, ci,
            100 * p["coverage"], p["denominator_answered"], p["total_questions"]))
    print("-" * 78)
    strict = res["policies"]["none"]
    for policy, p in res["policies"].items():
        bad = [x for x in p["probes"] if x["verdict"] in ("stale", "other_wrong")]
        print("明细（scope 策略 = %s）：%s" % (
            policy, "无错值" if not bad else ""))
        for x in bad:
            print("  [%s] %s → 「%s」(scope=%s) %s" % (
                x["verdict"], x["id"], x["current_value"], x["current_scope"],
                x["question"]))
    print("声明范围分布（none）：%s" % json.dumps(strict["by_scope"], ensure_ascii=False))
    print()


# ---------------------------------------------------------------------------
# #10 · 格式错误率
# ---------------------------------------------------------------------------
#: 交付块结构（复刻 retrieval.py:3904-3922 的返回键；数值固定，保证逐字可复现）
def _delivery_skeleton(items: list, tokens_used: int) -> dict:
    return {
        "items": items,
        "total_filtered": max(40, len(items) * 3),
        "total_ranked": len(items),
        "truncated": False,
        "tokens_used": tokens_used,
        "expand_chars": 0,
        "elapsed_ms": 0.0,
        "embed_stats": {"model": "bge-m3", "chars": tokens_used * 2, "cached": True},
        "rank_stats": {"phase1": {"n": len(items)}, "rerank_model": "bge-reranker-v2-m3",
                       "rerank_pool": 30, "ms": 0.0},
        "heat_stats": {"applied": 0},
        "phase0": {"candidates": len(items)},
        "phase1": {"kept": len(items)},
        "trace_id": "metrics10-sandbox",
        "pipeline": ["phase0", "phase1", "phase1_fts", "phase2", "budget", "heat", "expand"],
    }


def _bigrams(s: str) -> set:
    s = re.sub(r"\s+", "", s or "")
    return {s[i:i + 2] for i in range(len(s) - 1)} or ({s} if s else set())


def _summary_rows(db_path: str) -> list[dict]:
    conn = ro_conn(db_path)
    try:
        return [dict(r) for r in conn.execute(
            "SELECT memory_id, summary, layer, source_date, core_entities, session_id, task_type "
            "FROM memories")]
    finally:
        conn.close()


def _rank_rows(rows: list[dict], query: str, top_k: int = 15) -> list[dict]:
    """机械替代 B4 检索：按摘要字符二元组重叠排序（完全确定，无模型）。"""
    q = _bigrams(query)
    scored = []
    for r in rows:
        s = _bigrams(str(r.get("summary") or ""))
        inter = len(q & s)
        scored.append((inter, str(r.get("source_date") or ""), str(r["memory_id"]), r))
    scored.sort(key=lambda t: (-t[0], t[1], t[2]))
    return [t[3] for t in scored[:top_k] if t[0] > 0] or [t[3] for t in scored[:top_k]]


def _delivery_item(row: dict, idx: int) -> dict:
    summary = str(row.get("summary") or "")
    return {
        "memory_id": row["memory_id"],
        "summary": summary,
        "score": round(1.0 - idx * 0.01, 4),
        "rerank_score": round(0.9 - idx * 0.01, 4),
        "layer": row.get("layer") or "cold",
        "source_date": row.get("source_date") or "",
        "core_entities": row.get("core_entities") or "",
        "session_id": row.get("session_id") or "",
        "task_type": row.get("task_type") or "",
    }


_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
#: 「交付块里混入 JSON 原文」：片段里出现键值结构或裸数组/对象开头
_JSON_BLEED_RE = re.compile(r'\{\s*"[\w\-一-鿿]+"\s*:')


def _walk_strings(obj, path="") -> list[tuple[str, str]]:
    out = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.extend(_walk_strings(v, path + "/" + str(k)))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            out.extend(_walk_strings(v, "%s[%d]" % (path, i)))
    elif isinstance(obj, str):
        out.append((path, obj))
    return out


def _machine_strings(obj, path="") -> list[tuple[str, str]]:
    """只取**机器生成**的字段（snippet 除外）——F5 的判定面。"""
    return [(p, s) for p, s in _walk_strings(obj, path) if not p.endswith("/snippet")]


def check_delivery(before: dict, after: dict, sh_mod, budget_ratio: float,
                   stderr_text: str) -> dict:
    """一个交付块的机械检查。返回 {fails:[(code, detail)], soft:[...]}。"""
    fails, soft = [], []
    base_chars = len(json.dumps(before, ensure_ascii=False))

    # F1 可解析 / 异常：能序列化（禁 NaN/Infinity）并能读回；attach 内部没吞异常
    try:
        text = json.dumps(after, ensure_ascii=False, allow_nan=False)
        if json.loads(text) != json.loads(json.dumps(after, ensure_ascii=False)):
            fails.append(("F1", "roundtrip-mismatch"))
    except (TypeError, ValueError) as exc:
        fails.append(("F1", "not-serializable:%s" % exc))
    if "[state_header] 跳过" in (stderr_text or ""):
        fails.append(("F1b", "attach-exception:" + stderr_text.strip().splitlines()[-1][:120]))
    for path, s in _walk_strings(after):
        if _CTRL_RE.search(s):
            fails.append(("F1c", "control-char@%s" % path))
            break

    # F6 只加不改
    if set(after) - set(before) - {"state_header"}:
        fails.append(("F6", "extra-keys:" + ",".join(sorted(set(after) - set(before) - {"state_header"}))))
    if len(after.get("items") or []) != len(before.get("items") or []):
        fails.append(("F6", "items-count-changed"))
    else:
        for a, b in zip(after.get("items") or [], before.get("items") or []):
            if a.get("memory_id") != b.get("memory_id") or a.get("summary") != b.get("summary"):
                fails.append(("F6", "items-content-changed"))
                break
    if after.get("tokens_used") != before.get("tokens_used"):
        fails.append(("F6", "tokens_used-changed"))

    sh = after.get("state_header")
    if sh is None:
        return {"fails": fails, "soft": soft, "has_header": False,
                "base_chars": base_chars, "delta_chars": 0,
                "n_evidence": 0, "n_expired": 0, "n_works": 0, "snippet_max": 0}

    # F2 结构 / 字段缺失
    if not isinstance(sh, dict):
        fails.append(("F2", "state_header-not-dict"))
        return {"fails": fails, "soft": soft, "has_header": True,
                "base_chars": base_chars, "delta_chars": 0,
                "n_evidence": 0, "n_expired": 0, "n_works": 0, "snippet_max": 0}
    for key, typ in (("works", list), ("n_works", int), ("n_evidence", int),
                     ("snippet_chars", int), ("note", str)):
        if key not in sh:
            fails.append(("F2", "missing:" + key))
        elif not isinstance(sh[key], typ):
            fails.append(("F2", "type:%s" % key))
    works = sh.get("works") or []
    if isinstance(works, list):
        if sh.get("n_works") != len(works):
            fails.append(("F2", "n_works-mismatch"))
        n_ev = sum(len(w.get("evidence") or []) for w in works if isinstance(w, dict))
        if sh.get("n_evidence") != n_ev:
            fails.append(("F2", "n_evidence-mismatch"))
        for wi, w in enumerate(works):
            if not isinstance(w, dict):
                fails.append(("F2", "work-not-dict"))
                continue
            if not str(w.get("work") or "").strip():
                fails.append(("F2", "work-empty"))
            for key, typ in (("current", dict), ("expired", list), ("as_of", str),
                             ("evidence", list)):
                if key not in w:
                    fails.append(("F2", "work-missing:%s" % key))
                elif not isinstance(w[key], typ):
                    fails.append(("F2", "work-type:%s" % key))
            cur = w.get("current") if isinstance(w.get("current"), dict) else {}
            for key in ("memory_id", "summary", "valid_from"):
                if key not in cur:
                    fails.append(("F2", "current-missing:%s" % key))
            if not str(w.get("as_of") or "").strip():
                soft.append(("S1", "as_of-empty@work%d" % wi))
            if not cur.get("memory_id"):
                fails.append(("F2", "current-memory_id-empty"))
            ev = w.get("evidence") or []
            if not ev:
                fails.append(("F2", "evidence-empty"))
            # 未定段不给：expired 必须带 superseded_by 或 valid_to
            for e in w.get("expired") or []:
                if not (str(e.get("superseded_by") or "").strip()
                        or str(e.get("valid_to") or "").strip()):
                    fails.append(("F2", "expired-without-supersede"))
                    break
            # F3 指针五字段 + 区间/文件/片段
            for e in ev:
                miss = [f for f in sh_mod._POINTER_FIELDS
                        if e.get(f) in (None, "")]
                if miss:
                    fails.append(("F3", "pointer-missing:" + ",".join(miss)))
                    continue
                try:
                    start, end = int(e["char_start"]), int(e["char_end"])
                except (TypeError, ValueError):
                    fails.append(("F3", "pointer-span-not-int"))
                    continue
                if not (0 <= start < end):
                    fails.append(("F3", "pointer-span-bad:%s..%s" % (start, end)))
                if not os.path.isfile(str(e["content_path"])):
                    fails.append(("F3", "pointer-path-missing"))
                if not str(e["memory_id"]).strip():
                    fails.append(("F3", "pointer-memory_id-empty"))
                if not str(e["snippet"]).strip():
                    fails.append(("F3", "pointer-snippet-empty"))
                # F4 长度越界（片段）
                if len(str(e["snippet"])) > sh_mod.MAX_SNIPPET_CHARS:
                    fails.append(("F4", "snippet>MAX(%d)" % sh_mod.MAX_SNIPPET_CHARS))
                if sh.get("snippet_chars") and len(str(e["snippet"])) > int(sh["snippet_chars"]):
                    fails.append(("F4", "snippet>declared"))
            # F4 摘要单行上限（_one_line limit=120 + 省略号）
            if len(str(cur.get("summary") or "")) > 121:
                fails.append(("F4", "summary>121"))
        if len(works) > sh_mod._limits()["max_works"]:
            fails.append(("F4", "works>max_works"))
        if n_ev > sh_mod._limits()["max_evidence"]:
            fails.append(("F4", "evidence>max_evidence"))
        for w in works:
            if isinstance(w, dict) and len(w.get("expired") or []) > sh_mod._limits()["max_expired"]:
                fails.append(("F4", "expired>max_expired"))
                break

    # F4 材料增量（T）—— 只在默认预算臂上卡
    delta = len(json.dumps(after, ensure_ascii=False)) - base_chars
    if budget_ratio > 0 and delta > budget_ratio * base_chars + 1:
        fails.append(("F4", "T-delta %.0f>%.0f%%" % (delta, 100 * budget_ratio)))

    # F5 JSON 混入：只看**机器生成的提示字段**（note/claim/role/summary/as_of/work）。
    #    为什么不看 snippet：snippet 是**逐字证据**，原文里本来就可能有 JSON 代码
    #    （2026-12-06 实测同一条原文含 {"kind":"aborted",...}），删改它等于毁掉指针。
    #    这一区别本身就是 #10 的一个口径分歧，报告里另列「过严口径」敏感性数。
    for path, s in _machine_strings(sh):
        if _JSON_BLEED_RE.search(s) or "state_header" in s:
            fails.append(("F5", "json-bleed@%s:%s" % (path, s[max(0, s.find('{')):
                                                            s.find('{') + 40].replace("\n", " "))))
            break
    # F5s（软/敏感性）：snippet 原文里自带 JSON 结构 —— 不算格式错，只报比例
    for path, s in _walk_strings(sh):
        if path.endswith("/snippet") and (_JSON_BLEED_RE.search(s) or "state_header" in s):
            soft.append(("S2", "snippet-has-json@%s" % path))
            break

    snippets = [len(str(e.get("snippet") or ""))
                for w in works if isinstance(w, dict) for e in (w.get("evidence") or [])]
    return {"fails": fails, "soft": soft, "has_header": True,
            "base_chars": base_chars, "delta_chars": delta,
            "n_evidence": sum(len(w.get("evidence") or []) for w in works if isinstance(w, dict)),
            "n_expired": sum(len(w.get("expired") or []) for w in works if isinstance(w, dict)),
            "n_works": len(works), "snippet_max": (max(snippets) if snippets else 0)}
    return {"fails": fails, "soft": soft, "has_header": True,
            "base_chars": base_chars, "delta_chars": delta}


def _install_patches(db_path: str, flags: dict) -> None:
    """把 attach() 的 DB 连接与开关替换成「指定只读库 + 指定开关组合」。

    只在本进程内生效，脚本结束即消失；不碰配置文件、不写任何库。
    """
    from services.B3_header_engine import sqlite_store
    db_path_fixed = db_path
    sqlite_store.get_conn = lambda db_path=None: ro_conn(db_path or db_path_fixed)
    from services.shared import features
    features.enabled = lambda name: bool(flags.get(name, False))
    features.all_flags = lambda: dict(flags)


def _build_deliveries(db_path: str, declarations: list[dict], top_k: int = 15) -> list[dict]:
    rows = _summary_rows(db_path)
    deliveries = []
    for i, d in enumerate(declarations):
        query = "%s %s" % (d.get("object") or "", d.get("attribute") or "")
        picked = _rank_rows(rows, query, top_k=top_k)
        items = [_delivery_item(r, j) for j, r in enumerate(picked)]
        tokens = int(sum(len(str(it.get("summary") or "")) for it in items) / 2.5)
        deliv = _delivery_skeleton(items, tokens)
        deliv["trace_id"] = "metrics10-%03d" % i
        deliveries.append({"query": query, "decl": d, "payload": deliv})
    return deliveries


def _run_arm(name: str, deliveries: list[dict], db_path: str, flags: dict,
             budget: str, sh_mod) -> dict:
    _install_patches(db_path, flags)
    os.environ["LIBMEM_STATE_HEADER_BUDGET"] = str(budget)
    results = []
    for d in deliveries:
        before = copy.deepcopy(d["payload"])
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            out = sh_mod.attach(copy.deepcopy(d["payload"]))
        chk = check_delivery(before, out if isinstance(out, dict) else {}, sh_mod,
                             budget_ratio=float(budget), stderr_text=buf.getvalue())
        if not isinstance(out, dict):
            chk["fails"].append(("F1", "attach-returned-%s" % type(out).__name__))
        results.append(dict(chk, query=d["query"], decl=d["decl"]))
    errors = [r for r in results if r["fails"]]
    soft_errors = [r for r in results if r["soft"]]
    code_counts: dict[str, int] = {}
    soft_counts: dict[str, int] = {}
    for r in results:
        for code, _ in r["fails"]:
            code_counts[code] = code_counts.get(code, 0) + 1
        for code, _ in r["soft"]:
            soft_counts[code] = soft_counts.get(code, 0) + 1
    n = len(results)
    k = len(errors)
    lo, hi = wilson(k, n)
    t_ratios = [r["delta_chars"] / r["base_chars"] for r in results if r.get("base_chars")]
    bases = sorted(r["base_chars"] for r in results if r.get("base_chars"))
    with_header = [r for r in results if r["has_header"]]

    def _median(xs):
        return xs[len(xs) // 2] if xs else 0
    return {
        "arm": name, "db": db_path, "flags": flags, "budget": budget,
        "deliveries": n, "with_header": len(with_header),
        "errors": k, "rate": (k / n) if n else None, "wilson": [lo, hi],
        "by_check": dict(sorted(code_counts.items())),
        "soft": len(soft_errors), "soft_by_check": dict(sorted(soft_counts.items())),
        "evidence_total": sum(r.get("n_evidence", 0) for r in with_header),
        "expired_total": sum(r.get("n_expired", 0) for r in with_header),
        "works_max": max([r.get("n_works", 0) for r in with_header] or [0]),
        "snippet_max": max([r.get("snippet_max", 0) for r in with_header] or [0]),
        "base_chars_median": _median(bases),
        "t_ratio_median": _median(sorted(t_ratios)),
        "t_ratio_max": (max(t_ratios) if t_ratios else 0.0),
        "details": [{"query": r["query"], "object": r["decl"].get("object"),
                     "fails": r["fails"], "soft": r["soft"]} for r in results if r["fails"] or r["soft"]],
    }


def metrics10(sandbox_db: str, prod_db: str, top_k: int = 15) -> dict:
    """#10：在 88 条声明 → 88 个交付块上跑 attach()，逐块机械检查。"""
    probe_mod = _load_probe_module()
    decls, meta = probe_mod.load_sandbox()          # 88 条（当前规则通过集）
    out = {"metric": 10, "declarations": len(decls), "declarations_meta": meta,
           "arms": {}, "checks": CHECK_DOC}

    # 开关关：逐字回退（回滚纪律）
    deliveries_sbx = _build_deliveries(sandbox_db, decls, top_k=top_k) if os.path.isfile(sandbox_db) else []
    if deliveries_sbx:
        _install_patches(sandbox_db, {})
        same = 0
        for d in deliveries_sbx:
            before = copy.deepcopy(d["payload"])
            with contextlib.redirect_stderr(io.StringIO()):
                out_p = __import__("services.B6_map_protocol.state_header",
                                   fromlist=["attach"]).attach(copy.deepcopy(before))
            same += int(json.dumps(out_p, ensure_ascii=False) == json.dumps(before, ensure_ascii=False))
        out["rollback_identical"] = {"n": len(deliveries_sbx), "identical": same}

        from services.B6_map_protocol import state_header as sh_mod
        # 旧路径（terms[0] work 键）：沙箱唯一能出状态头的路径
        out["arms"]["sandbox-legacy-default"] = _run_arm(
            "sandbox-legacy-default", deliveries_sbx, sandbox_db,
            {"state_header": True}, "0.20", sh_mod)
        out["arms"]["sandbox-legacy-budget1"] = _run_arm(
            "sandbox-legacy-budget1", deliveries_sbx, sandbox_db,
            {"state_header": True}, "1.0", sh_mod)

    # 声明路径（state_declarations on）：沙箱快照 0 条边 → 预期不出头；生产只读库有 2 条边
    if os.path.isfile(prod_db):
        decls_prod, meta_prod, edges = probe_mod.load_prod()
        deliveries_prod = _build_deliveries(prod_db, decls, top_k=top_k)
        from services.B6_map_protocol import state_header as sh_mod
        out["arms"]["prod-decl-default"] = _run_arm(
            "prod-decl-default", deliveries_prod, prod_db,
            {"state_header": True, "state_declarations": True}, "0.20", sh_mod)
        out["arms"]["prod-decl-budget1"] = _run_arm(
            "prod-decl-budget1", deliveries_prod, prod_db,
            {"state_header": True, "state_declarations": True}, "1.0", sh_mod)
        out["prod_meta"] = {"declarations": len(decls_prod), "edges": len(edges)}

    if deliveries_sbx and os.path.isfile(sandbox_db):
        from services.B6_map_protocol import state_header as sh_mod
        out["arms"]["sandbox-decl-default"] = _run_arm(
            "sandbox-decl-default", deliveries_sbx, sandbox_db,
            {"state_header": True, "state_declarations": True}, "0.20", sh_mod)
    return out


CHECK_DOC = {
    "F1": "可解析/无异常：JSON 可序列化（禁 NaN/Infinity）可读回；attach() 未吞异常；无控制字符",
    "F2": "结构/字段缺失：state_header 与每个 work 的必备键与类型；计数自洽；expired 必须有 superseded_by 或 valid_to",
    "F3": "指针：evidence 五字段齐（memory_id/content_path/char_start/char_end/snippet），区间合法，文件存在",
    "F4": "长度越界：snippet ≤ MAX_SNIPPET_CHARS 且 ≤ 声明值；summary ≤121 字符；works/expired/evidence 上限；T 增量 ≤ 预算",
    "F5": "JSON 混入：机器生成字段（note/claim/role/summary/as_of/work）里出现键值结构或交付键名字面；snippet 例外，只记软问题 S2",
    "F6": "只加不改：除 state_header 外无新增键；items 条数/顺序/内容与 tokens_used 不变",
}


def print_metrics10(res: dict) -> None:
    print("=" * 78)
    print("[#10 格式错误率] 交付块 = attach() 输出（检索 dict + 可选 state_header）")
    print("口径：错误块数 / 交付块总数；一块只要有一项硬检查不过就算错误。")
    print("检查项：" + "；".join("%s %s" % (k, v.split("：")[0]) for k, v in res["checks"].items()))
    print("声明集：%d 条（当前规则 validate+grounded）" % res["declarations"])
    rb = res.get("rollback_identical")
    if rb:
        print("开关关逐字回退：%d/%d 块与输入逐字相同" % (rb["identical"], rb["n"]))
    print("-" * 78)
    print("%-26s %5s %6s %6s %7s  %-18s %s" % (
        "臂", "交付", "含头", "错误", "错误率", "Wilson95%", "按检查项"))
    for name, a in res["arms"].items():
        rate = "(无样本)" if a["rate"] is None else "%.2f%%" % (100 * a["rate"])
        ci = "[%.2f%%, %.2f%%]" % (100 * a["wilson"][0], 100 * a["wilson"][1])
        print("%-26s %5d %6d %6d %7s  %-18s %s" % (
            name, a["deliveries"], a["with_header"], a["errors"], rate, ci,
            json.dumps(a["by_check"], ensure_ascii=False) or "—"))
    print("-" * 78)
    print("%-26s %-12s %-8s %-8s %-9s %-10s %s" % (
        "臂（受检面）", "证据条数", "已作废条", "最多work", "最长片段", "T增量max", "软问题"))
    for name, a in res["arms"].items():
        print("%-26s %-12d %-8d %-8d %-9d %-9.1f%% %s" % (
            name, a["evidence_total"], a["expired_total"], a["works_max"],
            a["snippet_max"], 100 * a["t_ratio_max"],
            json.dumps(a["soft_by_check"], ensure_ascii=False) or "—"))
    print("交付块基准字符数中位数：" + ", ".join(
        "%s=%d（T 中位 %.1f%%）" % (n, a["base_chars_median"], 100 * a["t_ratio_median"])
        for n, a in res["arms"].items()))
    print("-" * 78)
    print("口径提示：S2/snippet-has-json 是「原文片段里自带 JSON 代码」的敏感性计数，"
          "按推荐口径不算格式错（删它等于毁掉指针）。")
    for name, a in res["arms"].items():
        if a["details"]:
            print("臂 %s 明细（最多 5 条）：" % name)
            for d in a["details"][:5]:
                print("  q=%s obj=%s fails=%s soft=%s" % (
                    str(d["query"])[:24], d["object"], d["fails"], d["soft"]))
    print()


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description="#8 误采旧值率 / #10 格式错误率（只读机械指标）")
    ap.add_argument("--metric", choices=["8", "10", "both"], default="both")
    ap.add_argument("--sandbox-db", default=SANDBOX_DB, help="沙箱 header.db（只读）")
    ap.add_argument("--prod-db", default=PROD_DB, help="生产 header.db（只读）")
    ap.add_argument("--top-k", type=int, default=15, help="每个交付块的条目数（模拟 top-15）")
    ap.add_argument("--json-out", default="", help="另存 JSON 结果")
    args = ap.parse_args()

    if not os.path.isfile(PROBE_PY):
        print("找不到探针脚本：%s" % PROBE_PY, file=sys.stderr)
        return 1
    probe_mod = _load_probe_module()
    payload = {"generated_at": __import__("datetime").datetime.now().isoformat(timespec="seconds"),
               "plugin_root": PLUGIN_ROOT, "sandbox_db": args.sandbox_db,
               "prod_db": args.prod_db, "targets": {"8": TARGET_8, "10": TARGET_10}}

    if args.metric in ("8", "both"):
        for mode in ("sandbox", "prod"):
            res = metrics8(mode, probe_mod)
            print_metrics8(res)
            payload["metrics8_" + mode] = res
    if args.metric in ("10", "both"):
        res10 = metrics10(args.sandbox_db, args.prod_db, top_k=args.top_k)
        print_metrics10(res10)
        payload["metrics10"] = res10

    text = json.dumps(payload, ensure_ascii=False, indent=1)
    if args.json_out:
        os.makedirs(os.path.dirname(os.path.abspath(args.json_out)), exist_ok=True)
        open(args.json_out, "w", encoding="utf-8").write(text)
        print("JSON 已写入 %s" % os.path.abspath(args.json_out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
