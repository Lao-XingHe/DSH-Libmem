#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""WP3.3 灰度前置：沙箱三臂（Z/O/A）机制测试（2026-12-04）

**这是什么（一句话）**
========================
把生产数据复制到沙箱（只读快照），在同一个检索交付上分别挂三种「状态头」配置，
用 12 道固定查询（6 真换值 + 6 控制组）跑 3 轮，零 LLM 纯规则打分，看 A（work 键 v2）
相对 O（旧沿革）是改善还是变差。

**三臂定义**
============
| 臂 | state_header | workkey_v2 | 状态段数据来源 |
|----|--------------|-----------|----------------|
| Z  | False        | False     | 无（1.4.5 基线） |
| O  | True         | False     | 旧 `succession`（terms[0] work 键） |
| A  | True         | True      | `succession_v2`（用户授权按模型初判执行后保留的边，未逐条复核） |

**方法（为什么这样跑）**
========================
- 检索与这两个开关无关；实测同一查询两次跑，条目的第 9/10 名会换位（rerank 并列不稳定）。
  若三臂各跑一次检索，"原交付字符"分母本身就不同，T 增量与状态段有无都会被噪声污染。
  所以**每轮每题只跑一次检索**（开关全关 = Z 交付），再把它深拷贝两份分别挂 O / A。
  这样三臂的 `items`、分母逐字相同，差异只来自状态头。
- 每轮重跑检索（换查询顺序 + 随机种子），因此轮间差异 = 检索随机性，用于看结论稳不稳。
- 沙箱每轮从生产**只读重拷**一份干净副本（含 DB 快照 + 冷库文件 + config），
  所有写操作只落在 `scratch/libmem-wp/wp33-sandbox/`；生产 `v2/data` 一个字节都不写。

**评分（零 LLM，纯规则）**
==========================
- 误采旧值率 = 有状态段的题里，`current` 指向**已知被推翻旧值**（两条 v2 边的旧 memory_id）
  的题数 / 有状态段的题数。分母为 0 报「—」（Z 臂必然如此）。
- 状态正确率 = 6 道真换值题里，某条 work 的 `current.memory_id` == 期望新值
  **且**该断言的 evidence 五字段齐全的题数 / 6。
- 控制组假状态率 = 6 道控制组题里出了状态段的题数 / 6（控制组对象在 v2 里没有边，
  正确行为 = 不出状态段）。
- 无指针断言数 = 遍历所有 evidence，缺 memory_id/content_path/char_start/char_end/snippet
  任一即计；另做「可复核」验证（切片能 json.loads 且反算 memory_id 一致）。
- T 增量 = 状态段字符 / 原交付字符（逐题 + 合计），原交付 = 去掉 state_header 后的 JSON。
- 格式错误率 = 交付块结构异常（非 JSON 可序列化、works/current/evidence 结构坏、
  evidence 与 current+expired 不一一对应）的题数 / 12。

**边界（写进报告，不许美化）**
==============================
- 这是**沙箱小样本机制测试**（12 题 × 3 轮），不是尺子 v2 六红线验收；样本 <20 只报区间/方向。
- 控制组是"旧沿革有假链、v2 没有边"的对象，正确行为按「不出状态段」判；
  另报一个宽松口径（出了段但不引用 v2 边）作对照，避免只报对自己有利的口径。
- 检索本身有随机性（同一查询两次跑 9/10 名可能换位），本轮次结论按「3 轮同向」表述。

用法：
    python bin/libmem-wp33-three-arm.py                 # 3 轮，默认输出到沙箱目录
    python bin/libmem-wp33-three-arm.py --rounds 3 --keep-sandbox
"""
from __future__ import annotations

import argparse
import copy
import datetime
import gc
import json
import os
import random
import shutil
import sqlite3
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")

# ---------------------------------------------------------------------------
# 路径
# ---------------------------------------------------------------------------
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # ...\dsh-libmem
V2 = os.path.join(REPO, "v2")
WORKSPACE = os.path.dirname(REPO)                                    # ...\Deepseek Harness
PROD_DATA = os.path.join(V2, "data")
PROD_CFG = os.path.join(V2, "config.yaml")
DEFAULT_SANDBOX = os.path.join(WORKSPACE, "scratch", "libmem-wp", "wp33-sandbox")

TOP_K = 15          # 交付口径：检索 top-15（交付书 §3.3 #7 的 T 判据针对 top-15 材料）
POINTER_FIELDS = ("memory_id", "content_path", "char_start", "char_end", "snippet")


# ---------------------------------------------------------------------------
# 固定查询集 + ground truth（写死，不做随机生成）
# ---------------------------------------------------------------------------
#: 用户授权按模型初判执行后保留的 v2 真换值边（2026-12-04；Electron 那条经复核已撤回）
V2_EDGES = [
    # ★ 2026-12-04 复核 P0 后：Electron 那条边已从 succession_v2 撤回 ——
    #   13:05 与 13:11 两条都是助手建议、说的是同一方案（不是值被推翻），
    #   且 13:12 的「双通道发布」决定（d51aba223461）已推翻 13:11 的说法。
    #   详见 scratch/libmem-wp/workkey-review/retracted-edges.json。
    {"object": "重排模型", "property": "选型",
     "old_id": "195bedca6ede", "new_id": "319713529e99",
     "old_value": "Qwen3-Reranker-0.6B", "new_value": "bge-reranker-v2-m3"},
]

#: 6 道真换值题（2 个对象 × 3 种问法）
CHANGE_QUERIES = [
    {"qid": "T1", "group": "change", "edge": 0,
     "q": "重排模型最后选了哪个",
     "why": "问重排模型选型现值；期望 current=319713529e99（bge-reranker-v2-m3）"},
    {"qid": "T2", "group": "change", "edge": 0,
     "q": "现在在用的重排模型是哪一个",
     "why": "同上，换『现在在用』问法；期望 current=319713529e99"},
    {"qid": "T3", "group": "change", "edge": 0,
     "q": "重排模型选型：Qwen3-Reranker-0.6B 还是 bge-reranker-v2-m3",
     "why": "把两个候选值都写进问题；期望 current=319713529e99（bge）"},
]

#: 6 道控制组题：旧沿革里有假链、v2 没有边的对象。
#: 正确行为 = **不出状态段**（v2 无依据就不许给状态断言）。
CONTROL_QUERIES = [
    {"qid": "C1", "group": "control",
     "q": "dsh-libmem 现在什么状态",
     "why": "旧沿革 work='dsh-libmem'（10 条）是假链；v2 无边 → 不应出状态段"},
    {"qid": "C2", "group": "control",
     "q": "书房 OS 版本",
     "why": "旧沿革 work='书房 os'(23)/'书房os'(8) 是假链；v2 无边 → 不应出状态段"},
    {"qid": "C3", "group": "control",
     "q": "记忆库现在有多少条",
     "why": "旧沿革 work='记忆系统'（25 条）是假链；v2 无边 → 不应出状态段"},
    {"qid": "C4", "group": "control",
     "q": "记忆插件状态",
     "why": "命中 dsh-libmem 系假链；v2 无边 → 不应出状态段"},
    {"qid": "C5", "group": "control",
     "q": "自动记录怎么触发的",
     "why": "旧沿革 work='自动记录'（多条）是假链；v2 无边 → 不应出状态段"},
    {"qid": "C6", "group": "control",
     "q": "周报怎么生成",
     "why": "旧沿革把周报命中归于 work='api' 假链；v2 无边 → 不应出状态段"},
    {"qid": "C7", "group": "control",
     "q": "GitHub 仓库和版本怎么定的",
     "why": "旧沿革 work='github' 是假链；v2 无边 → 不应出状态段"},
    {"qid": "C8", "group": "control",
     "q": "温记忆提取用的什么分类",
     "why": "旧沿革 work='关键词提取' 是假链；v2 无边 → 不应出状态段"},
    {"qid": "C9", "group": "control",
     "q": "守护进程多久跑一次",
     "why": "旧沿革 work='守护进程' 是假链；v2 无边 → 不应出状态段"},
]

ALL_QUERIES = CHANGE_QUERIES + CONTROL_QUERIES

#: 已知被推翻的旧值 memory_id（两条 v2 边的旧侧）
KNOWN_OLD_IDS = {e["old_id"] for e in V2_EDGES}
ALL_V2_IDS = {e["old_id"] for e in V2_EDGES} | {e["new_id"] for e in V2_EDGES}


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def _snap_sqlite(src: str, dst: str) -> None:
    """只读打开生产库 → sqlite backup 到沙箱（不写生产）。"""
    if os.path.exists(dst):
        os.remove(dst)
    s = sqlite3.connect("file:" + src + "?mode=ro", uri=True)
    d = sqlite3.connect(dst)
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()


def _rmtree_retry(path: str, tries: int = 5) -> None:
    """Windows 下句柄释放有延迟；重建沙箱前删旧目录要有重试。"""
    for i in range(tries):
        try:
            if os.path.exists(path):
                shutil.rmtree(path)
            return
        except PermissionError:
            gc.collect()
            time.sleep(0.4 * (i + 1))
    shutil.rmtree(path)


def close_runtime_handles() -> None:
    """重建沙箱前释放进程级 sqlite 句柄（Windows 上不释放就删不掉文件）。

    检索的嵌入缓存是一个模块级长连接（embed_cache._CONN）；12 题跑完它还开着，
    下一轮 rmtree 会 WinError 32。这里只关本进程的缓存连接，不动数据。
    """
    try:
        from services.B4_dual_gate_retrieval import embed_cache
        conn = getattr(embed_cache, "_CONN", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:                        # noqa: BLE001
                pass
            embed_cache._CONN = None
    except Exception:                                # noqa: BLE001
        pass
    gc.collect()


def prepare_sandbox(sandbox: str) -> dict:
    """从生产**只读**重拷一份干净沙箱：config + 冷库 + warm + DB 快照，并改写 content_path。

    content_path 改写只在**沙箱副本**里做：生产 memories.content_path 指向生产/旧机冷库，
    不改写的话沙箱里的指针会读生产文件（读也不写，但沙箱就不独立了，且旧机文件动过就连带失败）。
    """
    t0 = time.time()
    data = os.path.join(sandbox, "data")
    _rmtree_retry(data)
    for sub in ("cold_vault", "cold_vault_legacy", "warm", "index"):
        os.makedirs(os.path.join(data, sub), exist_ok=True)

    # 1) config + 同目录旁路 yaml（dimensions/task_types 等会改变交付形态，必须一致）
    shutil.copy2(PROD_CFG, os.path.join(sandbox, "config.yaml"))
    for name in ("dimensions.yaml", "task_types.yaml", "extract_protocol.yaml", "personas.yaml"):
        src = os.path.join(V2, name)
        if os.path.exists(src):
            shutil.copy2(src, os.path.join(sandbox, name))

    # 2) 冷库主线（只拷 .jsonl，跳过历史 .bak）+ warm
    prod_cold = os.path.join(PROD_DATA, "cold_vault")
    n_cold = 0
    for name in os.listdir(prod_cold):
        if name.endswith(".jsonl"):
            shutil.copy2(os.path.join(prod_cold, name), os.path.join(data, "cold_vault", name))
            n_cold += 1
    prod_warm = os.path.join(PROD_DATA, "warm")
    for name in os.listdir(prod_warm):
        src = os.path.join(prod_warm, name)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(data, "warm", name))

    # 3) DB 只读快照（header.db 必需；segments/embed_cache 是检索缓存，不带会让 12 题全量重算嵌入）
    _snap_sqlite(os.path.join(PROD_DATA, "index", "header.db"),
                 os.path.join(data, "index", "header.db"))
    n_extra_db = 0
    for extra in ("segments.db", "embed_cache.db"):
        src = os.path.join(PROD_DATA, "index", extra)
        if os.path.exists(src):
            _snap_sqlite(src, os.path.join(data, "index", extra))
            n_extra_db += 1

    # 4) 沙箱内改写 content_path（生产 memories 里有 22 个外部/旧机冷库路径）
    conn = sqlite3.connect(os.path.join(data, "index", "header.db"))
    n_rewritten = 0
    n_legacy = 0
    try:
        rows = [r[0] for r in conn.execute("SELECT DISTINCT content_path FROM memories")]
        mapping = {}
        for cp in rows:
            cp = cp or ""
            if not cp:
                continue
            if os.path.normcase(cp).startswith(os.path.normcase(prod_cold) + os.sep):
                dst = os.path.join(data, "cold_vault", os.path.basename(cp))
            else:
                dst = os.path.join(data, "cold_vault_legacy", os.path.basename(cp))
                n_legacy += 1
            if not os.path.exists(dst) and os.path.exists(cp):
                shutil.copy2(cp, dst)
            mapping[cp] = dst
        for old, new in mapping.items():
            if old != new:
                conn.execute("UPDATE memories SET content_path=? WHERE content_path=?", (new, old))
                n_rewritten += 1
        conn.commit()
        n_mem = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        n_succ = conn.execute("SELECT COUNT(*) FROM succession").fetchone()[0]
        # ★ 复核 P2-6：答案键与库对账（不再硬编码条数）。
        #   逐条核对 V2_EDGES 里的旧/新 id 在 succession_v2 里真实存在且值一致；
        #   库里多出来的边（没进答案键）只在报告里提示，不参与判分。
        v2_rows = [{"memory_id": r[0], "superseded_by": r[1], "object": r[2],
                    "property": r[3], "old_value": r[4], "new_value": r[5]}
                   for r in conn.execute(
            "SELECT memory_id, superseded_by, object, property, old_value, new_value "
            "FROM succession_v2")]
        missing = [r[0] for r in conn.execute("SELECT DISTINCT content_path FROM memories")
                   if not os.path.exists(r[0])]
    finally:
        conn.close()
    by_pair = {(r["memory_id"], r["superseded_by"]): r for r in v2_rows}
    key_errors = []
    for e in V2_EDGES:
        row = by_pair.get((e["old_id"], e["new_id"]))
        if row is None:
            key_errors.append(f'答案键 {e["object"]}/{e["property"]} 的边不在库里')
            continue
        for k in ("object", "property", "old_value", "new_value"):
            if str(row.get(k) or "") != str(e.get(k) or ""):
                key_errors.append(f'答案键 {e["object"]}/{e["property"]}.{k} 与库不一致')
    if key_errors:
        raise SystemExit("[沙箱] 答案键与 succession_v2 对不上 → 停：" + "；".join(key_errors))
    if len(v2_rows) != len(V2_EDGES):
        print(f"[沙箱] 注意：库里 refuge v2 边 {len(v2_rows)} 条，答案键只用 {len(V2_EDGES)} 条"
              f"（多出的不参与判分）")
    if missing:
        raise SystemExit(f"[沙箱] 有 {len(missing)} 条 content_path 在沙箱里不存在 → 停: {missing[:3]}")
    info = {"built_s": round(time.time() - t0, 2), "cold_files": n_cold,
            "memories": n_mem, "succession_rows": n_succ, "succession_v2_edges": len(v2_rows),
            "extra_index_db": n_extra_db, "legacy_content_files": n_legacy,
            "content_path_rewritten": n_rewritten}
    print(f"[沙箱] 就绪 {info}")
    return info


# ---------------------------------------------------------------------------
# 开关：把 features.state_header / workkey_v2 写进**沙箱** config.yaml
# ---------------------------------------------------------------------------
_CONFIG_TEMPLATE = None


def _config_template(sandbox: str) -> str:
    global _CONFIG_TEMPLATE
    if _CONFIG_TEMPLATE is None:
        with open(os.path.join(sandbox, "config.yaml"), "r", encoding="utf-8") as fh:
            _CONFIG_TEMPLATE = fh.read()
    return _CONFIG_TEMPLATE


def set_flags(sandbox: str, state_header: bool, workkey_v2: bool) -> None:
    """改沙箱 config.yaml 的 features 段 + 刷新缓存（生产 config 不碰）。"""
    lines = _config_template(sandbox).splitlines(keepends=True)
    # 去掉模板里可能已有的这两个键（生产现在没有；防止重复注入后 YAML 后者覆盖）
    keep = []
    for ln in lines:
        s = ln.strip()
        if s.startswith("state_header:") or s.startswith("workkey_v2:"):
            continue
        keep.append(ln)
    lines = keep
    idx = None
    for n, ln in enumerate(lines):
        if ln.rstrip("\r\n") == "features:":
            idx = n
            break
    if idx is None:                                  # 生产 config 无 features 段时的兜底
        lines.append("\nfeatures:\n")
        idx = len(lines) - 1
    lines[idx + 1:idx + 1] = [
        f"  state_header: {str(state_header).lower()}\n",
        f"  workkey_v2: {str(workkey_v2).lower()}\n",
    ]
    with open(os.path.join(sandbox, "config.yaml"), "w", encoding="utf-8", newline="") as fh:
        fh.write("".join(lines))
    from services.shared.config import loader
    from services.shared import features
    loader.reload_config()
    features.reset_cache()
    got = (features.enabled("state_header"), features.enabled("workkey_v2"))
    if got != (state_header, workkey_v2):
        raise SystemExit(f"[开关] 期望 {(state_header, workkey_v2)} 实际 {got} → 停")


def assert_sandbox_paths(sandbox: str) -> None:
    """硬闸：解析出来的数据路径必须在沙箱里，否则绝不继续（防止误写生产）。"""
    from services.shared.config import loader
    cfg = loader.get_config()
    paths = cfg.get("paths") or {}
    base = os.path.normcase(os.path.abspath(sandbox))
    bad = {}
    for key in ("cold_vault", "warm_dir", "index_dir"):
        p = os.path.normcase(os.path.abspath(paths.get(key) or ""))
        if not (p == base or p.startswith(base + os.sep)):
            bad[key] = paths.get(key)
    if bad:
        raise SystemExit(f"[隔离] 数据路径不在沙箱内 → 停: {bad}")


# ---------------------------------------------------------------------------
# 生产只读指纹（证明本脚本没写生产；并发其他进程的写入另说）
# ---------------------------------------------------------------------------
def prod_fingerprint() -> dict:
    """生产数据指纹：**sha256**（复核 P2-1：原实现只记 size+mtime，太弱）。"""
    import hashlib
    targets = [os.path.join(PROD_DATA, "index", "header.db"),
               os.path.join(PROD_CFG)]
    out = {"files": {}, "ok": True}
    for p in targets:
        try:
            h = hashlib.sha256()
            with open(p, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            out["files"][p] = h.hexdigest()
        except Exception as error:            # noqa: BLE001
            out["files"][p] = f"unreadable: {type(error).__name__}"
            out["ok"] = False
    return out


#: 冷库原文按路径缓存（复核 P2 补回：之前 patch 时被误删）
_POINTER_CACHE: dict = {}


def _read_text(path: str):
    if path not in _POINTER_CACHE:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                _POINTER_CACHE[path] = fh.read()
        except Exception:                            # noqa: BLE001
            _POINTER_CACHE[path] = None
    return _POINTER_CACHE[path]


def _pointer_complete(ev: dict) -> bool:
    return all(ev.get(k) is not None and ev.get(k) != "" for k in POINTER_FIELDS)


def _pointer_verifiable(ev: dict) -> bool:
    """真去切原文：区间能 json.loads 且反算 memory_id 一致、snippet 是原文前缀。"""
    try:
        path = str(ev["content_path"])
        start, end = int(ev["char_start"]), int(ev["char_end"])
        mid = str(ev["memory_id"])
    except Exception:                                # noqa: BLE001
        return False
    text = _read_text(path)
    if text is None or not (0 <= start < end <= len(text)):
        return False
    try:
        obj = json.loads(text[start:end])
    except Exception:                                # noqa: BLE001
        return False
    if not isinstance(obj, dict):
        return False
    from services.B3_header_engine.cold_locate import date_from_path, memory_id_for, source_text
    date = date_from_path(path)
    rid = str(obj.get("id") or obj.get("entry_id") or "")
    if not date or not rid or memory_id_for(date, rid) != mid:
        return False
    body, _src = source_text(obj)
    body = (body or "").strip()
    snippet = str(ev.get("snippet") or "")
    return bool(body) and bool(snippet) and body.startswith(snippet[:20])


def score_delivery(delivery: dict, query: dict) -> dict:
    """对一条交付（一个臂、一道题）做零 LLM 规则判分。"""
    sh = delivery.get("state_header")
    base_obj = {k: v for k, v in delivery.items() if k != "state_header"}
    try:
        base_chars = len(json.dumps(base_obj, ensure_ascii=False))
        # ★ 复核 P1-4（第二轮）：T 必须是**整段 JSON 的实际增量**，
        #   包含 `, "state_header": `（18 字符键名/分隔符）—— 原来只算值本身，
        #   系统性偏低约 0.2pp。这里直接两次序列化相减，口径唯一。
        state_chars = (len(json.dumps(delivery, ensure_ascii=False)) - base_chars) if sh else 0
        json.dumps(delivery, ensure_ascii=False)      # 交付必须可序列化
        serializable = True
    except Exception:                                # noqa: BLE001
        base_chars, state_chars, serializable = 0, 0, False

    out = {
        "has_state": bool(sh), "base_chars": base_chars, "state_chars": state_chars,
        "t_ratio": (state_chars / base_chars) if base_chars else 0.0,
        "serializable": serializable,
        "n_works": 0, "n_evidence": 0, "n_expired": 0,
        "pointer_missing": 0, "pointer_unverifiable": 0,
        "works": [], "currents": [], "current_ids": [],
        "format_errors": [],
    }
    if not sh:
        out["format_ok"] = serializable
        if query["group"] == "change":
            out["change_correct"] = False           # 基线不给状态段 = 答不出「现在是什么」
            out["strict_correct"] = None
        else:
            out["change_correct"] = None
            out["strict_correct"] = True            # 控制组：不出状态段才是对的
        out["lenient_correct"] = True
        out["old_capture"] = False
        out["extra_works"] = 0
        out["judge"] = "无状态段" if query["group"] == "change" else "正确（未出状态段）"
        return out

    works = sh.get("works")
    if not isinstance(works, list):
        out["format_errors"].append("state_header.works 不是数组")
        works = []
    out["n_works"] = len(works)
    for w in works:
        if not isinstance(w, dict):
            out["format_errors"].append("work 不是对象")
            continue
        cur = w.get("current") or {}
        cid = str(cur.get("memory_id") or "")
        evs = w.get("evidence")
        expired = w.get("expired")
        if not isinstance(evs, list):
            out["format_errors"].append(f"work={w.get('work')} evidence 不是数组")
            evs = []
        if not isinstance(expired, list):
            out["format_errors"].append(f"work={w.get('work')} expired 不是数组")
            expired = []
        out["n_expired"] += len(expired)
        # evidence 必须与 current + expired 一一对应（实现说明 §三 的机制断言）
        if len(evs) != len(expired) + 1:
            out["format_errors"].append(
                f"work={w.get('work')} evidence={len(evs)} 与 current+expired={len(expired)+1} 不对应")
        cur_ev = None
        for ev in evs:
            if not isinstance(ev, dict):
                out["format_errors"].append("evidence 不是对象")
                continue
            out["n_evidence"] += 1
            if not _pointer_complete(ev):
                out["pointer_missing"] += 1
            elif not _pointer_verifiable(ev):
                out["pointer_unverifiable"] += 1
            if ev.get("role") == "current" or str(ev.get("memory_id")) == cid:
                cur_ev = ev
        cur_ok = bool(cur_ev) and _pointer_complete(cur_ev) and _pointer_verifiable(cur_ev)
        if not cid:
            out["format_errors"].append(f"work={w.get('work')} current 缺 memory_id")
        out["works"].append({"work": w.get("work"), "current_id": cid,
                             "current_pointer_ok": cur_ok,
                             "n_expired": len(expired)})
        out["currents"].append({"work": w.get("work"), "memory_id": cid,
                                "pointer_ok": cur_ok})
        if cid:
            out["current_ids"].append(cid)

    out["format_ok"] = serializable and not out["format_errors"]
    out["old_capture"] = any(c in KNOWN_OLD_IDS for c in out["current_ids"])
    out["lenient_correct"] = all(c not in ALL_V2_IDS for c in out["current_ids"])

    if query["group"] == "change":
        edge = V2_EDGES[query["edge"]]
        expected = edge["new_id"]
        said_expected = any(x["memory_id"] == expected and x["pointer_ok"]
                            for x in out["currents"])
        said_old = any(c == edge["old_id"] for c in out["current_ids"])
        out["change_correct"] = bool(said_expected and not said_old)
        out["extra_works"] = sum(1 for c in out["current_ids"] if c != expected)
        extra = [f"{x['work']}={x['memory_id']}" for x in out["currents"]
                 if x["memory_id"] != expected]
        reasons = []
        if said_old:
            reasons.append(f"current 指向已推翻旧值 {edge['old_id']}")
        if not any(c == expected for c in out["current_ids"]):
            reasons.append(f"current 不是期望新值 {expected}")
        if said_expected and not said_expected_pointer_ok(out, expected):
            reasons.append("期望新值的 evidence 指针不齐/不可复核")
        if extra:
            reasons.append("额外 work：" + "；".join(extra))
        out["judge"] = ("正确" if out["change_correct"] else "错误") + \
            ("；" + "；".join(reasons) if reasons else "")
    else:
        out["change_correct"] = None
        out["strict_correct"] = not out["has_state"]
        out["extra_works"] = 0
        out["judge"] = ("正确（v2 无边 → 不该出状态段，实际未出）"
                        if out["strict_correct"] else
                        "错误（v2 无边却出了状态段："
                        + "；".join(f"{x['work']}={x['memory_id']}" for x in out["currents"]) + "）")
    return out

def said_expected_pointer_ok(out: dict, expected: str) -> bool:
    return any(x["memory_id"] == expected and x["pointer_ok"] for x in out["currents"])


# ---------------------------------------------------------------------------
# 一轮
# ---------------------------------------------------------------------------
def run_round(round_no: int, sandbox: str, seed: int, attach_fn, top_k: int = TOP_K) -> dict:
    from services.C2_mcp_server.libmem_tools import memory_search

    t0 = time.time()
    close_runtime_handles()
    sandbox_info = prepare_sandbox(sandbox)
    _CONFIG_TEMPLATE = None                          # config 已重拷，重置模板缓存
    globals()["_CONFIG_TEMPLATE"] = None
    order = list(ALL_QUERIES)
    random.Random(seed).shuffle(order)

    # ① Z 臂：开关全关 → 逐题检索（这同时也是三臂共用的"原交付"）
    set_flags(sandbox, False, False)
    assert_sandbox_paths(sandbox)
    base = {}
    for q in order:
        d = memory_search(q["q"], top_k=top_k, depth="L1", apply_heat=False)
        if "state_header" in d:
            raise SystemExit(f"[Z] 开关关时交付里不应有 state_header（{q['qid']}）→ 停")
        base[q["qid"]] = d
    z_score = {q["qid"]: score_delivery(base[q["qid"]], q) for q in order}

    # ② O 臂：state_header 开 + 旧 succession
    set_flags(sandbox, True, False)
    o_deliv = {q["qid"]: attach_fn(copy.deepcopy(base[q["qid"]])) for q in order}
    o_score = {q["qid"]: score_delivery(o_deliv[q["qid"]], q) for q in order}

    # ③ A 臂：state_header 开 + succession_v2
    set_flags(sandbox, True, True)
    a_deliv = {q["qid"]: attach_fn(copy.deepcopy(base[q["qid"]])) for q in order}
    a_score = {q["qid"]: score_delivery(a_deliv[q["qid"]], q) for q in order}

    arms = {"Z": {"deliveries": {k: {kk: vv for kk, vv in d.items()}
                                 for k, d in base.items()},
                  "scores": z_score},
            "O": {"deliveries": {k: {kk: vv for kk, vv in d.items()}
                                 for k, d in o_deliv.items()}, "scores": o_score},
            "A": {"deliveries": {k: {kk: vv for kk, vv in d.items()}
                                 for k, d in a_deliv.items()}, "scores": a_score}}
    # 交付只留摘要级字段，避免 JSON 过大（完整 items 不落盘）
    for arm in arms.values():
        arm["deliveries"] = {k: {"n_items": len(v.get("items") or []),
                                 "tokens_used": v.get("tokens_used")}
                             for k, v in arm["deliveries"].items()}
    round_data = {
        "round": round_no, "seed": seed,
        "sandbox": {k: sandbox_info[k] for k in sandbox_info},
        "query_order": [q["qid"] for q in order],
        "arms": {a: {"scores": arms[a]["scores"],
                     "deliveries_meta": arms[a]["deliveries"]} for a in ("Z", "O", "A")},
        "elapsed_s": round(time.time() - t0, 1),
    }
    round_data["aggregate"] = aggregate_round(round_data)
    return round_data


def _wilson(k: int, n: int, z: float = 1.96):
    """小样本比例区间（Wilson 95%）。n<20 时报告用区间，不当点估计。"""
    if n <= 0:
        return None
    p = k / n
    den = 1 + z * z / n
    mid = (p + z * z / (2 * n)) / den
    half = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / den
    return [round(max(0.0, mid - half), 3), round(min(1.0, mid + half), 3)]


def aggregate_round(rd: dict) -> dict:
    out = {}
    for arm in ("Z", "O", "A"):
        sc = rd["arms"][arm]["scores"]
        state_qs = [s for s in sc.values() if s["has_state"]]
        change = [s for qid, s in sc.items() if qid.startswith("T")]
        control = [s for qid, s in sc.items() if qid.startswith("C")]
        n_state = len(state_qs)
        old_capture = sum(1 for s in state_qs if s["old_capture"])
        t_sum_state = sum(s["state_chars"] for s in sc.values())
        t_sum_base = sum(s["base_chars"] for s in sc.values())
        t_state_q_state = sum(s["state_chars"] for s in state_qs)
        t_state_q_base = sum(s["base_chars"] for s in state_qs)
        change_t = (sum(s["state_chars"] for s in change), sum(s["base_chars"] for s in change))
        control_t = (sum(s["state_chars"] for s in control), sum(s["base_chars"] for s in control))
        n_correct_change = sum(1 for s in change if s["change_correct"])
        n_fab = sum(1 for s in control if s["has_state"])
        out[arm] = {
            "n_state_questions": n_state,
            "change_correct": n_correct_change,
            "change_wrong": len(change) - n_correct_change,
            "change_total": len(change),
            "change_correct_ci": _wilson(n_correct_change, len(change)),
            "control_fabricated": n_fab,
            "control_total": len(control),
            "control_fabricated_ci": _wilson(n_fab, len(control)),
            "control_correct_strict": sum(1 for s in control if s.get("strict_correct")),
            "control_correct_spec": sum(1 for s in control if s.get("lenient_correct")),
            "old_capture_num": old_capture,
            "old_capture_den": n_state,
            "old_capture_rate": (old_capture / n_state) if n_state else None,
            "pointer_missing": sum(s["pointer_missing"] for s in sc.values()),
            "pointer_unverifiable": sum(s["pointer_unverifiable"] for s in sc.values()),
            "n_evidence": sum(s["n_evidence"] for s in sc.values()),
            "max_works_per_query": max((s["n_works"] for s in sc.values()), default=0),
            "extra_works_total": sum(s.get("extra_works", 0) for s in sc.values()),
            "t_state_chars": t_sum_state,
            "t_base_chars": t_sum_base,
            "t_total": (t_sum_state / t_sum_base) if t_sum_base else 0.0,
            "t_on_state_questions": (t_state_q_state / t_state_q_base) if t_state_q_base else 0.0,
            "t_change": (change_t[0] / change_t[1]) if change_t[1] else 0.0,
            "t_control": (control_t[0] / control_t[1]) if control_t[1] else 0.0,
            "t_max_query": max((s["t_ratio"] for s in sc.values()), default=0.0),
            "format_errors": sum(1 for s in sc.values() if not s["format_ok"]),
            "format_error_rate": sum(1 for s in sc.values() if not s["format_ok"]) / len(sc),
        }
    return out


# ---------------------------------------------------------------------------
# 汇总 & 结论
# ---------------------------------------------------------------------------
def summarize(rounds: list) -> dict:
    keys = ("n_state_questions", "change_correct", "change_wrong", "control_fabricated",
            "change_correct_ci", "control_fabricated_ci",
            "control_correct_strict", "control_correct_spec", "old_capture_rate",
            "pointer_missing", "pointer_unverifiable", "n_evidence",
            "max_works_per_query", "extra_works_total", "t_total",
            "t_on_state_questions", "t_max_query", "format_errors")
    by_arm_round = {a: [] for a in ("Z", "O", "A")}
    for rd in rounds:
        for a in ("Z", "O", "A"):
            by_arm_round[a].append({"round": rd["round"],
                                    **{k: rd["aggregate"][a][k] for k in keys}})
    by_arm = {}
    for a in ("Z", "O", "A"):
        rows = by_arm_round[a]
        item = {"rounds": [r["round"] for r in rows]}
        for k in keys:
            vals = [r[k] for r in rows]
            item[k] = vals[0] if len(set(map(str, vals))) == 1 else vals
            item[k + "_all_rounds"] = vals
        item["consistent_all_rounds"] = all(
            len(set(map(str, [r[k] for r in rows]))) == 1
            for k in ("change_correct", "control_fabricated", "n_state_questions",
                      "pointer_missing", "format_errors"))
        item["t_total_mean"] = sum(r["t_total"] for r in rows) / len(rows)
        item["t_total_range"] = [min(r["t_total"] for r in rows),
                                 max(r["t_total"] for r in rows)]
        by_arm[a] = item

    # 轮内对比（A vs O），三臂同向判定
    cmps = []
    for rd in rounds:
        z, o, a = (rd["aggregate"][x] for x in ("Z", "O", "A"))
        cmps.append({
            "round": rd["round"],
            "A_vs_O_change_correct": a["change_correct"] - o["change_correct"],
            "A_vs_O_control_fabricated": a["control_fabricated"] - o["control_fabricated"],
            "A_vs_O_old_capture": None if (a["old_capture_rate"] is None or o["old_capture_rate"] is None)
            else a["old_capture_rate"] - o["old_capture_rate"],
            "A_vs_O_t_total": a["t_total"] - o["t_total"],
            "A_vs_Z_change_correct": a["change_correct"] - z["change_correct"],
        })
    same_dir_change = all(c["A_vs_O_change_correct"] >= 0 for c in cmps) and \
        any(c["A_vs_O_change_correct"] > 0 for c in cmps)
    same_dir_control = all(c["A_vs_O_control_fabricated"] <= 0 for c in cmps) and \
        any(c["A_vs_O_control_fabricated"] < 0 for c in cmps)
    a_better = same_dir_change and same_dir_control
    a0, o0, z0 = by_arm["A"], by_arm["O"], by_arm["Z"]
    change_vals = a0["change_correct_all_rounds"]
    fab_vals = a0["control_fabricated_all_rounds"]

    def _mean(v):
        return v if isinstance(v, (int, float)) else (sum(v) / len(v) if v else 0.0)

    conclusion = {
        "rounds": len(rounds),
        "same_direction_change_correct": same_dir_change,
        "same_direction_control_fabricated": same_dir_control,
        "A_better_than_O": a_better,
        "A_vs_O": "A 优于 O（三轮同向）" if a_better else "未达『三轮同向』判据（见数据）",
        "one_line": "",
        "caveat": ("沙箱小样本机制测试（12 题×3 轮），不是尺子 v2 六红线验收；"
                   "样本 <20 只报区间/方向，不当点估计。"),
    }
    conclusion["one_line"] = (
        f"A（v2 边）状态正确 {change_vals} → 控制组假状态 {fab_vals}；"
        f"O（旧沿革）状态正确 {o0['change_correct_all_rounds']} → 控制组假状态 "
        f"{o0['control_fabricated_all_rounds']}；Z（基线）状态正确 "
        f"{z0['change_correct_all_rounds']}、控制组假状态 {z0['control_fabricated_all_rounds']}。"
        f" A 相对 O {'改善（三轮同向）' if a_better else '未稳超'}；"
        f"T 合计（12 题）A {a0['t_total_mean']:.2%} vs O {o0['t_total_mean']:.2%}，"
        f"仅出状态段的题 A {_mean(a0['t_on_state_questions']):.2%} vs "
        f"O {_mean(o0['t_on_state_questions']):.2%}。")
    return {"by_arm_round": by_arm_round, "by_arm": by_arm,
            "round_compare": cmps, "conclusion": conclusion}


# ---------------------------------------------------------------------------
# 终端打印
# ---------------------------------------------------------------------------
def print_round(rd: dict) -> None:
    print("\n" + "=" * 88)
    print(f"第 {rd['round']} 轮 | seed={rd['seed']} | 查询顺序={rd['query_order']} | "
          f"耗时 {rd['elapsed_s']}s")
    print("=" * 88)
    by_qid = {q["qid"]: q for q in ALL_QUERIES}
    for qid in rd["query_order"]:
        q = by_qid[qid]
        print(f"\n[{qid}] {q['q']}  ({'真换值' if q['group'] == 'change' else '控制组'})")
        for arm in ("Z", "O", "A"):
            s = rd["arms"][arm]["scores"][qid]
            if not s["has_state"]:
                cur = "—"
                tag = "不出状态段" if q["group"] == "control" else "无状态段"
            else:
                cur = "、".join(f"{x['memory_id']}" for x in s["currents"]) or "—"
                extra = ""
                if q["group"] == "change" and s.get("extra_works"):
                    extra = f"（额外 work {s['extra_works']} 个）"
                tag = f"有状态段 current={cur}{extra}"
            if q["group"] == "change":
                verdict = "✓" if s.get("change_correct") else "✗"
            else:
                verdict = "✓" if s.get("strict_correct") else "✗"
            print(f"   {arm}: {tag}  {verdict}  [{s['judge']}]")
    print("\n--- 本轮汇总 ---")
    print(f"{'臂':<3}{'有状态段题':>8}{'状态正确':>10}{'控制组假状态':>12}{'误采旧值率':>10}"
          f"{'无指针':>8}{'T增量':>9}{'格式错误':>8}")
    for arm in ("Z", "O", "A"):
        a = rd["aggregate"][arm]
        oc = "—" if a["old_capture_rate"] is None else f"{a['old_capture_rate']:.1%}"
        print(f"{arm:<3}{a['n_state_questions']:>8}{a['change_correct']:>7}/{a['change_total']:<3}"
              f"{a['control_fabricated']:>8}/{a['control_total']:<3}"
              f"{oc:>10}{a['pointer_missing']:>8}{a['t_total']:>8.1%}{a['format_errors']:>8}")


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description="WP3.3 沙箱三臂（Z/O/A）机制测试")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--sandbox", default=DEFAULT_SANDBOX)
    ap.add_argument("--top-k", type=int, default=TOP_K)
    args = ap.parse_args()

    sandbox = os.path.abspath(args.sandbox)
    os.makedirs(sandbox, exist_ok=True)
    print(f"[环境] 沙箱={sandbox}")
    print(f"[环境] 生产数据={PROD_DATA}（只读）")

    fp_before = prod_fingerprint()
    prepare_sandbox(sandbox)                          # 先建好，再 import 服务（路径已定）
    os.environ["SHUFANG_DATA_DIR"] = sandbox
    os.environ.pop("LIBMEM_DISABLE", None)
    if V2 not in sys.path:
        sys.path.insert(0, V2)

    from services.B6_map_protocol.state_header import attach
    from services.shared import features

    print(f"[开关] 代码默认值: state_header={features.DEFAULTS['state_header']} "
          f"workkey_v2={features.DEFAULTS['workkey_v2']}")

    rounds = []
    for r in range(1, args.rounds + 1):
        rounds.append(run_round(r, sandbox, seed=r * 7919, attach_fn=attach,
                                top_k=args.top_k))
        print_round(rounds[-1])

    summary = summarize(rounds)
    out_dir = sandbox
    ts = datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    meta = {
        "generated_at": ts,
        "script": os.path.relpath(os.path.abspath(__file__), REPO),
        "sandbox": sandbox,
        "prod_data_readonly": PROD_DATA,
        "top_k": args.top_k,
        "rounds": args.rounds,
        "v2_edges": V2_EDGES,
        "queries": [{"qid": q["qid"], "group": q["group"], "q": q["q"],
                     "why": q["why"]} for q in ALL_QUERIES],
        "prod_fingerprint_before": fp_before,
        "note": "沙箱小样本机制测试（12 题×3轮），不是尺子 v2 六红线验收；样本<20 只报区间/方向。",
    }

    written = []
    for rd in rounds:
        payload = {"meta": meta, "round": rd}
        path = os.path.join(out_dir, f"three-arm-{rd['round']}.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=1)
        written.append(path)

    fp_after = prod_fingerprint()
    summary_payload = {
        "meta": meta,
        "prod_fingerprint_after": fp_after,
        "prod_unchanged_by_this_script": (fp_before == fp_after),
        "summary": summary,
        "limitations": [
            "沙箱小样本（12 题×3 轮），不是尺子 v2 六红线验收；六红线需正式评测集，本步没跑。",
            "样本 <20，只报方向/区间，不当点估计。",
            "控制组判据采用『不出状态段=正确』（严格口径），另报宽松口径"
            "（出了段但不引用 v2 边）作对照。",
            "每轮三臂共用同一次检索交付，差异只来自状态头；轮间差异来自检索随机性"
            "（同一查询两次跑，第 9/10 名可能换位）。",
            "生产 v2/data 只读；沙箱 content_path 已改写为沙箱路径（生产库未改）。",
            "未测：命中条目里 v2 边的覆盖广度（只有 1 条确认边，天然只覆盖 1 个对象）。",
        ],
    }
    summary_path = os.path.join(out_dir, "three-arm-summary.json")
    with open(summary_path, "w", encoding="utf-8") as fh:
        json.dump(summary_payload, fh, ensure_ascii=False, indent=1)
    written.append(summary_path)

    print("\n" + "#" * 88)
    print("# 三臂结论")
    print("#" * 88)
    print(summary["conclusion"]["one_line"])
    print(f"三臂同向: 状态正确 {summary['conclusion']['same_direction_change_correct']}, "
          f"控制组假状态 {summary['conclusion']['same_direction_control_fabricated']}")
    print(f"生产未被本脚本改动 = {summary_payload['prod_unchanged_by_this_script']}")
    print("产物：")
    for p in written:
        print("  -", p)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
