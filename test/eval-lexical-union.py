# -*- coding: utf-8 -*-
"""词法并集候选池的 44 题评估（全部落在 `scratch/` 沙箱，不碰生产库/生产源码）。

三个模式：

  arms     —— **与报告同口径**（词法单路）：S / U 两臂，不重排 + 重排。
              用来验证「新代码的合并函数 + 生产重排」能复现报告里的
              S50 = 72.7%、U100 = 84.1%（全量索引）/ 81.8%（现状索引）。
  e2e      —— **接进生产管道后**的端到端读数：`retrieve()` 四路融合 + 重排，
              开关 off/on × B2 off/on 四格；看并集在真实管道里能兑现多少。
  dump     —— 为「关掉 = 0 差异」生成**规范化输出**（`retrieve` 关重排、关升温），
              由 `zero-diff` 用两个进程（基线代码 / 新代码）各跑一次再逐题比对。

  zero-diff —— 自动抽 HEAD 的基线代码 → 跑 dump（baseline / new-off）→ 比对。

依赖：沙箱库快照（默认取 `scratch/raw-full-20261208/sandbox/data/index/header.db`）、
44 题留出集（`scratch/libmem-wp/prod-eval/result-heldout.json`）、重排服务 18098、
嵌入服务 18099。**只读**：所有写入都落在 `scratch/lex-union-20261208/` 下。

用法：
  cd dsh-libmem
  python test/eval-lexical-union.py arms
  python test/eval-lexical-union.py e2e
  python test/eval-lexical-union.py zero-diff
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)                      # dsh-libmem
SCRATCH = r"D:\Deepseek Harness\scratch"
SNAP_DB = os.path.join(SCRATCH, "raw-full-20261208", "sandbox", "data", "index", "header.db")
GOLDS = os.path.join(SCRATCH, "libmem-wp", "prod-eval", "result-heldout.json")
BASE = os.path.join(SCRATCH, "lex-union-20261208")
SB = os.path.join(BASE, "sb")                     # SHUFANG_DATA_DIR：配置 + 库 + 向量缓存都在这里
OUT = os.path.join(BASE, "out")
BASE_IMPL = os.path.join(BASE, "baseline", "v2")  # git archive HEAD 出来的基线代码
POOL_S = 50          # 与报告 s5_rerank.py 的 POOL_S 一致
POOL_R = 50          # 与报告 s5_rerank.py 的 POOL_R 一致
DOC_CHARS = 512      # 与 retrieval._RERANK_DOC_CHARS 一致

sys.stdout.reconfigure(encoding="utf-8", errors="replace")


# ---------------------------------------------------------------- 环境准备

def _prepare_sandbox() -> None:
    """把 BASE_DIR 指向 sb/：config.yaml 照抄生产，header.db 用报告的快照副本。

    为什么要动 BASE_DIR 而不是只 patch 库路径：`retrieve()` 会写**向量缓存**
    （`data/index/embed_cache.db`）—— 只改库路径的话缓存仍落在生产 `v2/data` 里。
    这里把 BASE_DIR 整体搬到沙箱，生产目录一个字节都不写。
    """
    os.makedirs(os.path.join(SB, "data", "index"), exist_ok=True)
    for name in ("config.yaml", "personas.yaml", "dimensions.yaml",
                 "task_types.yaml", "extract_protocol.yaml"):
        src = os.path.join(REPO, "v2", name)
        dst = os.path.join(SB, name)
        if os.path.exists(src) and (not os.path.exists(dst) or
                                    os.path.getsize(src) != os.path.getsize(dst)):
            shutil.copy2(src, dst)
    dst = os.path.join(SB, "data", "index", "header.db")
    if not os.path.exists(dst) or os.path.getsize(dst) != os.path.getsize(SNAP_DB):
        shutil.copy2(SNAP_DB, dst)
    os.environ["SHUFANG_DATA_DIR"] = SB


def _impl_root(impl: str) -> str:
    return BASE_IMPL if impl == "baseline" else os.path.join(REPO, "v2")


def _bootstrap(impl: str = "new"):
    """把选定的实现放进 sys.path 并导入检索模块（只在进程启动时调用一次）。"""
    root = _impl_root(impl)
    if not os.path.isdir(root):
        raise SystemExit(f"找不到实现目录：{root}")
    sys.path.insert(0, root)
    from services.B4_dual_gate_retrieval import retrieval as R  # noqa: E402
    return R


def _load_rows() -> list:
    with open(GOLDS, encoding="utf-8") as f:
        return json.load(f)["rows"]


def _rank(ids: list, gold: str) -> int:
    try:
        return ids.index(gold) + 1
    except ValueError:
        return 0


def _metrics_ranks(rk: list, n: int) -> dict:
    """一串名次（0 = 未命中）→ R@5/@10/MRR。"""
    rk = [int(r or 0) for r in rk]
    hit5 = sum(1 for r in rk if 0 < r <= 5)
    hit10 = sum(1 for r in rk if 0 < r <= 10)
    mrr = sum(1.0 / r for r in rk if r > 0) / max(1, n)
    return {"r5": round(hit5 / max(1, n), 4), "r10": round(hit10 / max(1, n), 4),
            "hit5": hit5, "hit10": hit10, "mrr": round(mrr, 4), "n": n}


def _metrics(detail: list, key: str, n: int) -> dict:
    """detail 里每条的 `rank_<key>` → R@5/@10/MRR（miss 计 0）。"""
    return _metrics_ranks([x.get("rank_" + key) for x in detail], n)


def _lat(vals: list) -> dict:
    vals = sorted(float(v) for v in vals if v is not None)
    if not vals:
        return {"median": 0.0, "p95": 0.0}
    return {"median": round(statistics.median(vals), 1),
            "p95": round(vals[min(len(vals) - 1, int(len(vals) * 0.95))], 1)}


def _transitions(detail: list, a: str, b: str) -> dict:
    """逐题对比两臂的 @10 命中：谁涨了、谁跌了（报告里"5 涨 0 跌"的复核口径）。"""
    g, l = [], []
    for x in detail:
        ha = 0 < int(x.get("rank_" + a) or 0) <= 10
        hb = 0 < int(x.get("rank_" + b) or 0) <= 10
        if hb and not ha:
            g.append(x["qid"])
        elif ha and not hb:
            l.append(x["qid"])
    return {"gained": g, "lost": l,
            "gained_n": len(g), "lost_n": len(l)}


# ---------------------------------------------------------------- arms 模式

def _mem_texts(store, conn_cfg_rows) -> dict:
    """候选文本 = summary + core_entities（与 `retrieval._candidate_text` 逐字同构）。"""
    out = {}
    for mid, sm, ents in conn_cfg_rows:
        try:
            ent = json.loads(ents) if ents else []
        except Exception:                     # noqa: BLE001
            ent = []
        out[mid] = ((sm or "") + " " + " ".join(str(x) for x in ent)).strip()
    return out


def mode_arms(args) -> int:
    _prepare_sandbox()
    R = _bootstrap("new")
    from services.B3_header_engine import (fts_search, get_conn, get_by_ids,
                                           raw_search, sqlite_store as store)

    rows = _load_rows()
    if args.limit:
        rows = rows[:args.limit]
    conn = get_conn()
    texts = _mem_texts(store, conn.execute(
        "SELECT memory_id, summary, core_entities FROM memories"))
    conn.close()
    print(f"44 题 / 摘要文本 {len(texts)} 条；重排服务 18098")

    # 预热（重排服务冷启第一问会慢，且分数"冷"）
    _warm = R._rerank_scores("预热查询", ["预热文档一", "预热文档二"])
    print("重排预热:", "ok" if _warm is not None else "FAILED（重排不可用，只出词法读数）")

    def rerank_order(q: str, pool: list, reps: int, lat: list) -> list:
        """按 cross-encoder 分数纯排序（与报告 s5_rerank.py 同一协议，不走生产混合分）。"""
        docs = [texts.get(mid, "")[:DOC_CHARS] for mid in pool]
        best = None
        for _ in range(reps):
            t0 = time.perf_counter()
            scores = R._rerank_scores(q, docs)
            lat.append((time.perf_counter() - t0) * 1000)
            if scores is None:
                return []
            order = sorted(range(len(pool)), key=lambda i: -scores[i])
            best = [pool[i] for i in order]
        return best or []

    detail = []
    lat = {k: [] for k in ("S", "U", "S50", "S100", "U70", "U100",
                           "U70full", "U100full")}
    def _raw_with_table(table: str):
        """把 raw_search 指到沙箱里的另一张原文表（只换表名，SQL 与生产逐字一致）。"""
        store._RAW_FTS_TABLE = table
        store._RAW_META_TABLE = table + "_meta"
        return raw_search

    for i, r in enumerate(rows, 1):
        q, gold = r["question"], r["gold"]
        t0 = time.perf_counter()
        s = fts_search(q, k=args.k)        # 字数：与报告 s4 的 K=200 一致
        ms_s = (time.perf_counter() - t0) * 1000
        # 现状索引（生产 memories_fts_raw）与全量索引（沙箱 fts_rfull）各打一次
        store._RAW_FTS_TABLE = "memories_fts_raw"
        store._RAW_META_TABLE = "memories_raw_meta"
        t0 = time.perf_counter()
        r24 = raw_search(q, k=args.k)
        ms_r = (time.perf_counter() - t0) * 1000
        rfull = _raw_with_table("fts_rfull")(q, k=args.k)
        store._RAW_FTS_TABLE = "memories_fts_raw"
        store._RAW_META_TABLE = "memories_raw_meta"

        u24 = R.merge_lexical_union(s, r24)          # ← 新代码的合并函数
        ufull = R.merge_lexical_union(s, rfull)
        s_set = set(s)
        runiq24 = [m for m in r24 if m not in s_set]
        runiqfull = [m for m in rfull if m not in s_set]

        rec = dict(qid=r["qid"], gold=gold, n_s=len(s), n_r24=len(r24),
                   n_rfull=len(rfull), n_u24=len(u24),
                   n_raw_only24=len(runiq24), n_raw_onlyfull=len(runiqfull),
                   ms_s=round(ms_s, 2), ms_r=round(ms_r, 2),
                   ms_u=round(ms_s + ms_r, 2),
                   rank_S=_rank(s, gold), rank_U=_rank(u24, gold),
                   # 集合池覆盖：gold ∈ S[:k] ∪ R[:k]（报告 §3.4 的 U_pool 口径，
                   # 与"串接名次"不是一回事 —— 汇报时必须分开写）
                   pool5_hit24=int(gold in s[:5] or gold in r24[:5]),
                   pool10_hit24=int(gold in s[:10] or gold in r24[:10]),
                   pool5_hitfull=int(gold in s[:5] or gold in rfull[:5]),
                   pool10_hitfull=int(gold in s[:10] or gold in rfull[:10]),
                   poolany_hit24=int(gold in set(s) | set(r24)),
                   poolany_hitfull=int(gold in set(s) | set(rfull)))

        # ---- 重排：报告的四臂 + 全量索引版 ----
        rec["rank_S50"] = _rank(rerank_order(q, s[:POOL_S], args.reps, lat["S50"]), gold)
        rec["rank_S100"] = _rank(rerank_order(q, s[:100], args.reps, lat["S100"]), gold)
        rec["rank_U70"] = _rank(rerank_order(
            q, s[:POOL_S] + runiq24[:20], args.reps, lat["U70"]), gold)
        rec["rank_U100"] = _rank(rerank_order(
            q, s[:POOL_S] + runiq24[:POOL_R], args.reps, lat["U100"]), gold)
        rec["rank_U70full"] = _rank(rerank_order(
            q, s[:POOL_S] + runiqfull[:20], args.reps, lat["U70full"]), gold)
        rec["rank_U100full"] = _rank(rerank_order(
            q, s[:POOL_S] + runiqfull[:POOL_R], args.reps, lat["U100full"]), gold)
        # 不重排的两臂：直接看词法名次表（S 与 U）
        rec["rank_S_lex"] = rec["rank_S"]
        rec["rank_U_lex"] = rec["rank_U"]
        detail.append(rec)
        if i % 11 == 0:
            print(f"  {i}/44 ...")

    n = len(detail)
    summary = {
        "n": n, "k": args.k, "reps": args.reps,
        "protocol": {"pool_s": POOL_S, "pool_r": POOL_R, "doc_chars": DOC_CHARS,
                     "rerank": "pure_score_order（与报告 s5 同协议）"},
        "lexical_no_rerank": {
            "S": _metrics([{"rank_S": x["rank_S_lex"]} for x in detail], "S", n),
            "U": _metrics([{"rank_U": x["rank_U_lex"]} for x in detail], "U", n),
            # 集合池覆盖（不是交付）：报告 §3.4 的 U_pool 口径（k 只取前 5/10 名）
            "U_pool_R24": {"r5": round(sum(x["pool5_hit24"] for x in detail) / n, 4),
                           "r10": round(sum(x["pool10_hit24"] for x in detail) / n, 4),
                           "note": "覆盖口径：gold ∈ S[:k] ∪ R[:k]（k=5/10），与串接名次不是一回事"},
            "U_pool_Rfull": {"r5": round(sum(x["pool5_hitfull"] for x in detail) / n, 4),
                             "r10": round(sum(x["pool10_hitfull"] for x in detail) / n, 4)},
            # 任意位置（前 200）覆盖：供"候选池上限"参考，**不要**当召回汇报
            "U_cover200_R24": round(sum(x["poolany_hit24"] for x in detail) / n, 4),
            "U_cover200_Rfull": round(sum(x["poolany_hitfull"] for x in detail) / n, 4),
        },
        "rerank": {
            "S50": _metrics(detail, "S50", n),
            "S100": _metrics(detail, "S100", n),
            "U70_R24": _metrics(detail, "U70", n),
            "U100_R24": _metrics(detail, "U100", n),
            "U70_full": _metrics(detail, "U70full", n),
            "U100_full": _metrics(detail, "U100full", n),
        },
        "latency_ms": {k: _lat(v) for k, v in lat.items()},
        "lexical_latency_ms": {
            "S": _lat([x["ms_s"] for x in detail]),
            "R": _lat([x["ms_r"] for x in detail]),
            "U": _lat([x["ms_u"] for x in detail]),
        },
        "pool_median": {
            "S50": statistics.median([min(POOL_S, x["n_s"]) for x in detail]),
            "S100": statistics.median([min(100, x["n_s"]) for x in detail]),
            "U70_R24": statistics.median(
                [min(POOL_S, x["n_s"]) + min(20, x["n_raw_only24"]) for x in detail]),
            "U100_R24": statistics.median(
                [min(POOL_S, x["n_s"]) + min(POOL_R, x["n_raw_only24"]) for x in detail]),
            "U70_full": statistics.median(
                [min(POOL_S, x["n_s"]) + min(20, x["n_raw_onlyfull"]) for x in detail]),
            "U100_full": statistics.median(
                [min(POOL_S, x["n_s"]) + min(POOL_R, x["n_raw_onlyfull"]) for x in detail]),
        },
        "candidates": {
            "n_s_median": statistics.median([x["n_s"] for x in detail]),
            "n_r24_median": statistics.median([x["n_r24"] for x in detail]),
            "n_u24_median": statistics.median([x["n_u24"] for x in detail]),
            "n_raw_only24_median": statistics.median([x["n_raw_only24"] for x in detail]),
        },
        "transitions": {
            "S50_to_U100_R24": _transitions(detail, "S50", "U100"),
            "S50_to_U70_R24": _transitions(detail, "S50", "U70"),
            "S50_to_U100_full": _transitions(detail, "S50", "U100full"),
            "S50_to_S100": _transitions(detail, "S50", "S100"),
            "S100_to_U100_full": _transitions(detail, "S100", "U100full"),
        },
    }
    # U 不重排与 S 逐位相同（报告的「只加在表尾 = 没加」）：
    same5 = sum(1 for x in detail if (0 < x["rank_S_lex"] <= 5) == (0 < x["rank_U_lex"] <= 5))
    same10 = sum(1 for x in detail if (0 < x["rank_S_lex"] <= 10) == (0 < x["rank_U_lex"] <= 10))
    summary["lexical_no_rerank"]["U_vs_S_same_hit5"] = f"{same5}/{n}"
    summary["lexical_no_rerank"]["U_vs_S_same_hit10"] = f"{same10}/{n}"

    os.makedirs(OUT, exist_ok=True)
    path = os.path.join(OUT, "out-arms.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"summary": summary, "detail": detail}, f,
                  ensure_ascii=False, indent=1)
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    print("JSON:", path)
    return 0


# ---------------------------------------------------------------- e2e 模式

def _e2e_arm(R, rows, flag: bool, b2: bool, args, tag: str) -> dict:
    detail = []
    kw = dict(max_items=10, final_topk=10, apply_heat=False, recency=False,
              rerank_enabled=True, trace_id="eval-lex-union")
    if getattr(args, "rerank_pool", 0):
        kw["rerank_pool"] = int(args.rerank_pool)
    if "lexical_union" in R.retrieve.__code__.co_varnames:
        kw["lexical_union"] = bool(flag)
    if "retrieval_b2" in R.retrieve.__code__.co_varnames:
        kw["retrieval_b2"] = bool(b2)
    for q in rows:
        t0 = time.perf_counter()
        res = R.retrieve(q["question"], **kw)
        ms = (time.perf_counter() - t0) * 1000
        ids = [it.get("memory_id") for it in res["items"]]
        p1r = (res.get("rank_stats") or {}).get("phase1_routes") or {}
        rr = (res.get("rank_stats") or {}).get("rerank") or {}
        detail.append(dict(
            qid=q["qid"], gold=q["gold"], rank=_rank(ids, q["gold"]),
            top10=ids[:10], ms=round(ms, 1),
            n_items=len(ids),
            lex=p1r.get("lex"), sema=p1r.get("sema"),
            fused=p1r.get("fused"), pool=p1r.get("pool"),
            lex_table=p1r.get("lex_table"),
            lex_union=p1r.get("lex_union"),
            rerank_applied=rr.get("applied"), rerank_pool=rr.get("pool"),
            rerank_ms=rr.get("ms"),
        ))
    m = _metrics_ranks([x["rank"] for x in detail], len(rows))
    m.update({"tag": tag, "flag": bool(flag), "b2": bool(b2),
              "latency_ms": _lat([x["ms"] for x in detail]),
              "rerank_ms": _lat([x["rerank_ms"] for x in detail if x["rerank_ms"]])})
    return {"summary": m, "detail": detail}


def mode_e2e(args) -> int:
    _prepare_sandbox()
    R = _bootstrap("new")
    rows = _load_rows()
    if args.limit:
        rows = rows[:args.limit]
    print(f"端到端：{len(rows)} 题 × 4 格（开关 off/on × B2 off/on），重排池=配置值")
    out = {}
    for flag in (False, True):
        for b2 in (False, True):
            tag = f"{'U' if flag else 'S'}-{'b2' if b2 else 'nob2'}"
            print(f"  跑 {tag} ...")
            out[tag] = _e2e_arm(R, rows, flag, b2, args, tag)
    os.makedirs(OUT, exist_ok=True)
    suffix = f"-pool{args.rerank_pool}" if getattr(args, "rerank_pool", 0) else ""
    path = os.path.join(OUT, f"out-e2e{suffix}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    table = {tag: v["summary"] for tag, v in out.items()}
    print(json.dumps(table, ensure_ascii=False, indent=1))
    print("JSON:", path)
    return 0


# ---------------------------------------------------------------- dump / zero-diff

def mode_dump(args) -> int:
    _prepare_sandbox()
    R = _bootstrap(args.impl)
    rows = _load_rows()
    flag = (args.flag == "on")
    kw = dict(max_items=10, final_topk=10, apply_heat=False, recency=False,
              rerank_enabled=False, trace_id="eval-lex-union")   # 关重排：逐字可比
    if "lexical_union" in R.retrieve.__code__.co_varnames:
        kw["lexical_union"] = bool(flag)
    out = []
    for q in rows:
        res = R.retrieve(q["question"], **kw)
        p1r = dict((res.get("rank_stats") or {}).get("phase1_routes") or {})
        p1r.pop("ms", None)
        p1r.pop("route_ms", None)
        p1r.pop("lex_union", None)          # 开关关时本来就没有；显式去掉便于 on/off 比对
        out.append({
            "qid": q["qid"],
            "items": [[it.get("memory_id"), round(float(it.get("_score") or 0.0), 6)]
                      for it in res["items"]],
            "total_filtered": res.get("total_filtered"),
            "total_ranked": res.get("total_ranked"),
            "phase1": {k: res["phase1"].get(k) for k in
                       ("sql", "merged", "fts", "fts_added", "routes_only")},
            "phase1_routes": {k: p1r.get(k) for k in
                              ("want", "lex_table", "sema", "lex", "ent", "time",
                               "fused", "pool", "fallback")},
        })
    path = args.out or os.path.join(OUT, f"dump-{args.impl}-{args.flag}.json")
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    payload = {"impl": args.impl, "flag": args.flag, "root": _impl_root(args.impl),
               "rows": out}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    print(f"dump: impl={args.impl} flag={args.flag} → {path}")
    return 0


def _extract_baseline() -> None:
    if os.path.isdir(BASE_IMPL):
        return
    os.makedirs(os.path.dirname(BASE_IMPL), exist_ok=True)
    zpath = os.path.join(BASE, "baseline.zip")
    subprocess.run(["git", "-C", REPO, "archive", "--format=zip", "-o", zpath,
                    "HEAD", "v2"], check=True)
    with zipfile.ZipFile(zpath) as z:
        z.extractall(os.path.dirname(BASE_IMPL))
    print(f"基线代码（HEAD）→ {BASE_IMPL}")


def mode_zero_diff(args) -> int:
    _extract_baseline()
    os.makedirs(OUT, exist_ok=True)
    env = dict(os.environ, SHUFANG_DATA_DIR=SB, PYTHONIOENCODING="utf-8")

    def run(impl: str, flag: str, out: str):
        cmd = [sys.executable, os.path.abspath(__file__), "dump",
               "--impl", impl, "--flag", flag, "--out", out]
        print("+", " ".join(cmd))
        r = subprocess.run(cmd, env=env)
        if r.returncode != 0:
            raise SystemExit(f"dump 失败：impl={impl} flag={flag}")

    new_off = os.path.join(OUT, "dump-new-off.json")
    new_on = os.path.join(OUT, "dump-new-on.json")
    base_off = os.path.join(OUT, "dump-baseline-off.json")
    run("new", "off", new_off)
    run("new", "on", new_on)
    run("baseline", "off", base_off)

    def load(p):
        return json.load(open(p, encoding="utf-8"))

    a, b = load(base_off), load(new_off)
    diffs = []
    for x, y in zip(a["rows"], b["rows"]):
        if x != y:
            keys = [k for k in x if x.get(k) != y.get(k)]
            diffs.append({"qid": x["qid"], "fields": keys,
                          "baseline": {k: x.get(k) for k in keys},
                          "new": {k: y.get(k) for k in keys}})
    on = load(new_on)
    on_changed = sum(1 for x, y in zip(load(new_off)["rows"], on["rows"]) if x != y)
    report = {
        "n": len(a["rows"]),
        "zero_diff_off": len(diffs) == 0,
        "n_diff": len(diffs),
        "diff_detail": diffs[:5],
        "on_changes_at_least_one_field": on_changed,
        "note": "dump 关重排/关升温；items 比 memory_id + _score(6 位)，另比 Phase1 统计与词法表",
    }
    path = os.path.join(OUT, "out-zero-diff.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    print(json.dumps(report, ensure_ascii=False, indent=1))
    print("JSON:", path)
    return 0 if not diffs else 1


# ---------------------------------------------------------------- main

def main() -> int:
    ap = argparse.ArgumentParser(description="词法并集候选池评估")
    ap.add_argument("mode", choices=["arms", "e2e", "dump", "zero-diff"])
    ap.add_argument("--impl", choices=["new", "baseline"], default="new",
                    help="dump 用：基线代码从 git archive HEAD 抽到 baseline/")
    ap.add_argument("--flag", choices=["off", "on"], default="off", help="dump 用")
    ap.add_argument("--out", default="", help="dump 输出路径")
    ap.add_argument("--k", type=int, default=200, help="arms：每路取多少条（默认 200）")
    ap.add_argument("--reps", type=int, default=1,
                    help="arms：重排每臂跑几遍（默认 1；报告用 2，可复现性见报告）")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 题（冒烟用，0=全部）")
    ap.add_argument("--rerank-pool", type=int, default=0,
                    help="e2e：重排池（0=听配置；生产配置是 30，报告协议用 50）")
    args = ap.parse_args()
    return {"arms": mode_arms, "e2e": mode_e2e,
            "dump": mode_dump, "zero-diff": mode_zero_diff}[args.mode](args)


if __name__ == "__main__":
    sys.exit(main())
