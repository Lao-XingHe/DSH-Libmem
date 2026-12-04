r"""libmem 产品级度量（WP2 · 1.4.5 / 2026-12-04）

**这是什么**
============
把 CHARTER §三 的三个真指标变成可复跑的数（三项交付书 §二 WP2）：
    · 重复交代率（`repeat_tell_rate`）
    · 矛盾率 · 双口径（`contradiction_rate_raw` + `false_chain_rate`，WP3 完成前不报单一数）
    · 找回成本（`retrieval_cost`）

**只读，绝不写库**
==================
* 只发 `SELECT`；连接建立后立刻 `PRAGMA query_only = ON`（写操作会被 SQLite 直接拒绝）。
* 不 import 任何模型/HTTP 客户端 —— **零 LLM 调用**（规则优先，见 CHARTER 原则 1）。
* 对 `header.db` 的 A/B 判定全部按已有字段重放，**零新增采集**（找回成本）；
  重复检测是规则回算（`repeat_tell` 审计事件接线后自动改用审计口径）。

**数据来源**（口径出处：`docs/LibMem-产品度量-口径.md`）
====================================================
    memories    ：summary / core_entities / source_date / session_id（重复交代率）
    succession  ：work / memory_id / is_current / superseded_by（矛盾率双口径）
    audit_log   ：action / ts / trace_id / header_snapshot / payload_ref（矛盾率交付侧、找回成本）

**用法**
========
    python bin/libmem-metrics.py                  # 最近 30 天，人看的报告
    python bin/libmem-metrics.py --days 7         # 最近 7 天
    python bin/libmem-metrics.py --json           # 机器可读（周报脚本用）
    python bin/libmem-metrics.py --out path.json  # 同时落一份文件

    # 沙箱副本（绝不碰生产库）：
    set SHUFANG_DATA_DIR=D:\Deepseek Harness\scratch\libmem-wp\sandbox
    python bin/libmem-metrics.py --days 30

**样本量规则**
==============
* 分母 = 0 → 该项返回「未测」（`available=false`），**不是 0/0**。
* 分母 < 20 → 必须报 Wilson 95% 区间（避坑指南 五#6），并标 `small_sample=true`。
* 分母 ≥ 20 → 仍报区间（区间不是"小样本专用"，只是口径说明的一部分）。

**已知局限**（详见口径文档）
==========================
* `memories.summary` 是**派生层**（AI 提炼的一句话），不是用户原话；一条记忆当作
  一条"事实陈述"是可用代理，会低估/高估真实重复。
* `succession.is_current` 目前是"同 work 键下日期最新的一条"，**work 键还不是对象+属性**
  （WP3.1 才修）—— 所以矛盾率必须双口径并列，单看原始矛盾率会误判系统。
* `audit_log.session_id` 当前为空（39443/39443 行），无法区分真人使用与评测脚本流量；
  找回成本因此是"工具链成本"，不是"人的时间成本"。
* 找回成本按 `search → 后续 drilldown L3` 配对；`feedback(adopted)` 动作尚未接线。
"""
from __future__ import annotations

import argparse
import collections
import datetime
import json
import math
import os
import re
import sqlite3
import sys

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
V2 = os.path.join(PLUGIN_ROOT, "v2")
if V2 not in sys.path:
    sys.path.insert(0, V2)

# Windows 控制台默认 GBK，`✅`/`·` 会打崩（1.3.x 踩过）
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                       # noqa: BLE001
        pass


# ================================================================ 口径常量
DEFAULT_DAYS = 30
SMALL_SAMPLE_N = 20          # 分母 < 20 必须报区间（避坑指南 五#6）
WILSON_Z = 1.96

# 找回成本：一次 search 与它之后的 drilldown 视为同一次找回；超过这个间隔算新会话/新尝试。
RETRIEVAL_GAP_SECONDS = 300

# 报告/JSON 里四个输出键（与口径文档同名，一一对应；测试会断言）
METRIC_KEYS = ("repeat_tell_rate", "contradiction_rate_raw",
               "false_chain_rate", "retrieval_cost")

# 交付书 §2.2 的三个指标名（人话名 → 输出键）
METRIC_NAMES = {
    "repeat_tell_rate": "重复交代率",
    "contradiction_rate_raw": "矛盾率 · 原始矛盾率",
    "false_chain_rate": "矛盾率 · 假链率",
    "retrieval_cost": "找回成本",
}

CIRC_DOC = "docs/LibMem-产品度量-口径.md"

CALIBERS = {
    "repeat_tell_rate":
        "memories 规则回算口径：每条记忆＝一条事实陈述；同一 (归一实体, 归一值) 对在窗口内"
        "更早记忆里出现过即算 1 次重复（首次不计）。纯规则、零 LLM。"
        "`repeat_tell` 审计事件接线后改用审计口径（同一分母）。",
    "contradiction_rate_raw":
        "交付条件口径：窗口内每次检索交付（audit_log.action=search）里，凡返回条目命中"
        "「多值 work」（同一 work 键下 ≥2 条），且该 work 的返回条目里没有现行（is_current=1）"
        "一条即算 1 次「交付未标现行」。分母＝命中多值 work 的检索交付数。"
        "WP3 状态段上线后改用交付级「状态类回答总数」口径，两口径不混用。",
    "false_chain_rate":
        "库内快照口径：succession 全表 supersede 边（superseded_by 非空）中，"
        "规则判「并非真换值」的边占比（两侧不共享归一实体，或没有同值族但不同值）。"
        "真换值率 = 1 − 假链率，供与人工基线 13.8%（58 条，11-06）对照。"
        "快照不分窗口（succession 由重建刷新），n 为全表边数。",
    "retrieval_cost":
        "audit_log 口径：一次 search 交付 + 其后（下一次 search 之前、间隔 ≤300s）的全部"
        " drilldown L3 调用＝一次有终点的找回。成本＝该次找回的工具调用轮次（1+drilldown 数）"
        "与墙钟秒数（首个 search → 最后一个 drilldown）。分母＝有终点的找回次数。零新增采集。",
}

LIMITATIONS = [
    "重复交代率基于 `memories.summary`（AI 提炼的派生层），不是用户原话；"
    "一条记忆＝一条事实陈述是代理，且值 token 提取是规则近似，存在误报（先宽后严）。",
    "矛盾率依赖 `succession.work` 键，WP3.1 修键前该键≈主题词，"
    "「多值 work」代理偏宽；因此只报双口径，不报单一数（交付书 §2.2 / 避坑指南 三#4）。",
    "矛盾率交付侧分母是「命中多值 work 的检索交付数」，不是交付书原文的"
    "「状态类回答总数」—— 后者需要 WP3 的交付类型标记，当前 audit_log 没有该字段。",
    "audit_log.session_id 目前全空，无法区分真人流量与评测脚本；找回成本是工具链成本，"
    "不是人的时间成本。",
    "找回成本只认 `drilldown` + `header_snapshot.depth == 'L3'` 为终点；"
    "`feedback(adopted)` 动作尚未接线，接线后应按交付书改为 feedback 或 L3 双终点。",
]


# ================================================================ 归一化（复用 B8 authority）
def _norm(text: str) -> str:
    """复用 `B8_catalog.authority._norm`（→ B8 `normalize_term`：NFKC/空白/小写/去尾标点）。

    不重写：归一化只允许一份实现（避坑指南 五#5「一个数一个口径」的同一逻辑）。
    """
    from services.B8_catalog.authority import _norm as auth_norm
    return auth_norm(text)


def _key(text: str) -> str:
    """复用 `B8_catalog.authority._key`（归一化 + 去分隔符）——「书房 OS」/「书房OS」同键。"""
    from services.B8_catalog.authority import _key as auth_key
    return auth_key(text)


def _tok(text: str) -> str:
    """值 token 的归一键：与实体同源（`_norm` + 去空白/标点）。"""
    return _key(text)


# ================================================================ 值 token / 值族
# 值 token 的类型（**只抽可比的"值"**，不抽裸词）：
#   带单位数量 / 版本号 / 百分比 / 小数 / ≥3 位整数 / 日期 / 引号短语 / 文件路径
_UNITS = ("条|秒|次|个|天|字|GB|MB|KB|ms|token|tokens|倍|元|人|分|小时|周|月|年|"
          "题|道|卷|项|轮|位|名|版|篇|件|台|核|层|张|份|页|轮")
_UNIT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(" + _UNITS + r")", re.IGNORECASE)
_VER_RE = re.compile(r"(?:^|[^a-z0-9])v?(\d+(?:\.\d+){1,3})", re.IGNORECASE)
_PCT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")
# 小数：排除版本号片段（「1.4.3」不许再抽出一个「1.4」/「4.3」——否则 1.4.3 和 1.4.4
# 会被判成"同一个值"，重复交代率凭空变高）
_DEC_RE = re.compile(r"(?<![\d.])\d+\.\d+(?!\.\d)")
_INT_RE = re.compile(r"\d{3,}")
_DATE_RE = re.compile(r"\d{4}[-/年]\d{1,2}(?:[-/月]\d{1,2})?")
_QUOTE_RE = re.compile(r"[\"“”「」']([^\"“”「」']{1,40})[\"“”「」']")
_FILE_RE = re.compile(r"[\w./\\-]+\.(?:py|mjs|js|md|json|db|yaml|yml|txt|docx|pdf)",
                      re.IGNORECASE)


def value_tokens(summary: str) -> set:
    """从一句话里抽"值" token（归一后的小写串）。"""
    s = summary or ""
    out: set = set()
    for m in _UNIT_RE.finditer(s):
        out.add(_tok(m.group(1)) + _norm(m.group(2)))
    for m in _VER_RE.finditer(s):
        out.add("v" + _tok(m.group(1)))
    for m in _PCT_RE.finditer(s):
        out.add(_tok(m.group(1)) + "%")
    for m in _DEC_RE.finditer(s):
        out.add(_tok(m.group(0)))
    for m in _INT_RE.finditer(s):
        out.add(_tok(m.group(0)))
    for m in _DATE_RE.finditer(s):
        out.add(_tok(m.group(0)))
    for m in _QUOTE_RE.finditer(s):
        out.add(_tok(m.group(1)))
    for m in _FILE_RE.finditer(s):
        out.add(_tok(m.group(0)))
    return {t for t in out if t}


def value_families(summary: str) -> set:
    """{(值族, 值)}：值族 = version / percent / unit:<单位> / file:<扩展名>。

    「同属性不同值」的判据落在这里：**同一个值族有两个不同值**才算换值；
    只是多提了一个细节（那边有、这边没有）不算换值。
    """
    s = summary or ""
    fam: set = set()
    for m in _VER_RE.finditer(s):
        fam.add(("version", "v" + _tok(m.group(1))))
    for m in _PCT_RE.finditer(s):
        fam.add(("percent", _tok(m.group(1))))
    for m in _UNIT_RE.finditer(s):
        fam.add(("unit:" + _norm(m.group(2)), _tok(m.group(1))))
    for m in _FILE_RE.finditer(s):
        ext = m.group(0).rsplit(".", 1)[-1].lower()
        fam.add(("file:" + ext, _tok(m.group(0))))
    return fam


def _entity_keys(raw_entities) -> set:
    """core_entities（JSON 字符串或 list）→ 归一键集合（<2 字的丢弃）。"""
    try:
        ents = json.loads(raw_entities) if isinstance(raw_entities, str) else (raw_entities or [])
    except Exception:                        # noqa: BLE001 - 脏 JSON 不能把度量打挂
        ents = []
    out = set()
    for e in ents:
        if not isinstance(e, str):
            continue
        k = _key(e)
        if len(k) >= 2:
            out.add(k)
    return out


def _true_change(a: dict, b: dict) -> bool:
    """两条记忆是否「同一对象、同一值族、不同值」（规则判真换值）。

    条件（全满足）：
      1. 两侧 core_entities 归一后**有交集**（同一对象）；
      2. 存在同一个值族，两侧取值集合不同（不同值）。
    只多提细节（一侧有该族、另一侧没有）**不算**换值。
    """
    if not (_entity_keys(a.get("core_entities")) & _entity_keys(b.get("core_entities"))):
        return False
    fa, fb = value_families(a.get("summary")), value_families(b.get("summary"))
    common = {f for f, _ in fa} & {f for f, _ in fb}
    for family in common:
        va = {v for f, v in fa if f == family}
        vb = {v for f, v in fb if f == family}
        if va != vb:
            return True
    return False


# ================================================================ 统计工具
def wilson_ci(k: int, n: int, z: float = WILSON_Z):
    """Wilson 95% 区间（小样本比例不失常）。n=0 → None。"""
    if n <= 0:
        return None
    p = k / n
    denom = 1.0 + z * z / n
    center = (p + z * z / (2.0 * n)) / denom
    half = z * math.sqrt(p * (1.0 - p) / n + z * z / (4.0 * n * n)) / denom
    return (max(0.0, center - half), min(1.0, center + half))


def mean_ci(values: list, z: float = WILSON_Z):
    """均值的 95% 区间（正态近似，n<2 返回 (mean, mean)；口径里注明是近似）。"""
    n = len(values)
    if n == 0:
        return None
    mean = sum(values) / n
    if n < 2:
        return (mean, mean)
    var = sum((v - mean) ** 2 for v in values) / (n - 1)
    half = z * math.sqrt(var / n)
    return (max(0.0, mean - half), mean + half)


def _rate_metric(key: str, numerator: int, denominator: int,
                 unavailable_reason: str = "", extra: dict | None = None) -> dict:
    """比例型指标的统一壳：0 分母 → 未测；<20 → 小样本并报区间。"""
    metric = {
        "key": key,
        "name": METRIC_NAMES[key],
        "caliber": CALIBERS[key],
        "available": False,
        "unavailable_reason": "",
        "numerator": int(numerator),
        "denominator": int(denominator),
        "rate": None,
        "ci95": None,
        "small_sample": False,
        "unit": "比例",
    }
    if extra:
        metric.update(extra)
    if denominator <= 0:
        metric["unavailable_reason"] = unavailable_reason or "分母为 0，本窗口没有可测样本"
        metric["small_sample"] = True
        return metric
    metric["available"] = True
    metric["rate"] = numerator / denominator
    metric["ci95"] = list(wilson_ci(numerator, denominator))
    metric["small_sample"] = denominator < SMALL_SAMPLE_N
    return metric


# ================================================================ 取数
def _table_exists(conn, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
    return bool(row)


def _open_readonly():
    """复用 B3 `get_conn`，随后把连接锁成只读（本脚本永不写库）。"""
    from services.B3_header_engine import get_conn
    conn = get_conn()
    conn.execute("PRAGMA query_only = ON")
    return conn


def _db_path(conn) -> str:
    try:
        for row in conn.execute("PRAGMA database_list"):
            return row[2] or "(memory)"
    except Exception:                        # noqa: BLE001
        return "?"
    return "?"


def _iso_utc(dt: datetime.datetime) -> str:
    return dt.astimezone(datetime.timezone.utc).isoformat()


def _parse_ts(text: str):
    """审计 ts → aware datetime；解析不了返回 None（脏行跳过，不崩）。"""
    try:
        dt = datetime.datetime.fromisoformat((text or "").strip().replace("Z", "+00:00"))
    except Exception:                        # noqa: BLE001
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt


def _parse_json(text, default):
    try:
        return json.loads(text) if text else default
    except Exception:                        # noqa: BLE001
        return default


# ================================================================ 指标 1：重复交代率
def _repeat_pairs(memory: dict) -> set:
    """一条记忆的 (归一实体, 归一值) 对；去掉与实体自身重复的 token（AGENTS.md 类写法）。"""
    pairs = set()
    tokens = value_tokens(memory.get("summary"))
    for entity in _entity_keys(memory.get("core_entities")):
        for token in tokens:
            if not token or token in entity:
                continue
            pairs.add((entity, token))
    return pairs


def metric_repeat_tell(conn, since_date: str, since_ts: str) -> dict:
    """重复交代率 = 窗口内重复陈述的条数 / 窗口内记忆条数（事实陈述总数代理）。"""
    # 审计口径优先：`repeat_tell` 事件一旦接线，就用事件数（同一分母）
    audit_events = 0
    audit_available = False
    if _table_exists(conn, "audit_log"):
        try:
            audit_events = conn.execute(
                "SELECT COUNT(*) FROM audit_log WHERE action='repeat_tell' AND ts >= ?",
                (since_ts,)).fetchone()[0]
            audit_available = audit_events > 0
        except sqlite3.Error:                # noqa: BLE001 - 老库没有该 action 也不该崩
            audit_available = False

    if not _table_exists(conn, "memories"):
        return _rate_metric("repeat_tell_rate", 0, 0, "库里没有 memories 表（未建库）")

    rows = [dict(r) for r in conn.execute(
        "SELECT memory_id, summary, core_entities, source_date, created_at "
        "FROM memories WHERE COALESCE(source_date,'') >= ? "
        "ORDER BY COALESCE(source_date,''), COALESCE(created_at,''), memory_id",
        (since_date,))]
    total = len(rows)

    seen: dict = {}
    replay_events = 0
    for row in rows:
        pairs = _repeat_pairs(row)
        if any(pair in seen for pair in pairs):
            replay_events += 1
        for pair in pairs:
            seen.setdefault(pair, row["memory_id"])

    # 一条记忆最多算 1 次重复（不按命中的 pair 数放大）
    numerator = audit_events if audit_available else replay_events
    metric = _rate_metric(
        "repeat_tell_rate", numerator, total,
        "窗口内没有 memories（分母为 0），无法测重复交代率",
        extra={
            "caliber": CALIBERS["repeat_tell_rate"] + (
                " 本次口径来源：audit_log.repeat_tell 事件计数。"
                if audit_available else
                " 本次口径来源：memories 规则回算（`repeat_tell` 审计事件尚未接线）。"),
            "caliber_source": "audit_log" if audit_available else "memories_replay",
            "replay_events": replay_events,
            "window_rows": total,
        })
    return metric


# ================================================================ 指标 2：矛盾率（双口径）
def _succession_groups(conn):
    """succession → (works: {归一键: [行]}, multi_ids: {memory_id: 归一键}, current_ids: set)。

    succession 表不存在（新库还没建沿革）→ 全空，由调用方给「未测」。
    """
    works: dict = collections.defaultdict(list)
    multi_ids: dict = {}
    current_ids: set = set()
    if not _table_exists(conn, "succession"):
        return works, multi_ids, current_ids
    for row in conn.execute(
            "SELECT memory_id, work, is_current, superseded_by FROM succession"):
        mid, work, is_current = row[0], (row[1] or ""), row[2]
        if not work.strip():
            continue
        key = _key(work) or work.strip().lower()
        works[key].append(dict(memory_id=mid, work=work,
                               is_current=int(is_current or 0),
                               superseded_by=row[3] or ""))
        multi_ids[mid] = key
        if int(is_current or 0) == 1:
            current_ids.add(mid)
    return works, multi_ids, current_ids


def metric_contradiction_delivery(conn, since_ts: str) -> dict:
    """原始矛盾率（交付条件口径）。

    分子 = 窗口内检索交付里，返回条目命中多值 work 且该 work 的返回条目没有现行的次数
    分母 = 窗口内检索交付里，返回条目命中多值 work 的次数
    """
    works, multi_ids, current_ids = _succession_groups(conn)
    multi_works = {k for k, rows in works.items() if len(rows) >= 2}
    if not multi_works:
        return _rate_metric("contradiction_rate_raw", 0, 0,
                            "succession 里没有多值 work（表不存在或未重建沿革），无法测")
    if not _table_exists(conn, "audit_log"):
        return _rate_metric("contradiction_rate_raw", 0, 0,
                            "库里没有 audit_log 表，无法测交付侧矛盾率")

    delivered_multi = 0
    unmarked = 0
    rows = conn.execute(
        "SELECT ts, payload_ref FROM audit_log WHERE action='search' AND ts >= ?",
        (since_ts,)).fetchall()
    for row in rows:
        ids = _parse_json(row[1], [])
        if not isinstance(ids, list):
            continue
        by_work: dict = collections.defaultdict(list)
        for mid in ids:
            if isinstance(mid, str) and mid in multi_ids:
                key = multi_ids[mid]
                if key in multi_works:
                    by_work[key].append(mid)
        if not by_work:
            continue
        delivered_multi += 1
        # 任一多值 work 的返回条目里没有现行条目 → 这次交付"未标现行"
        if any(not any(mid in current_ids for mid in mids) for mids in by_work.values()):
            unmarked += 1

    metric = _rate_metric(
        "contradiction_rate_raw", unmarked, delivered_multi,
        "窗口内没有命中多值 work 的检索交付（分母为 0），无法测",
        extra={
            "multi_works": len(multi_works),
            "window_searches": len(rows),
            "caliber_source": "audit_log.search ∩ succession",
        })
    return metric


def metric_false_chain(conn) -> dict:
    """假链率（库内快照口径）：supersede 边里「并非真换值」的占比。"""
    if not _table_exists(conn, "succession") or not _table_exists(conn, "memories"):
        return _rate_metric("false_chain_rate", 0, 0,
                            "succession 或 memories 表不存在，无法测假链率")
    mem = {}
    for row in conn.execute("SELECT memory_id, summary, core_entities FROM memories"):
        mem[row[0]] = dict(summary=row[1] or "", core_entities=row[2] or "[]")

    edges = 0
    false_edges = 0
    true_edges = 0
    for row in conn.execute(
            "SELECT memory_id, work, superseded_by FROM succession "
            "WHERE COALESCE(superseded_by,'') <> ''"):
        old_id, new_id = row[0], row[2]
        a, b = mem.get(old_id), mem.get(new_id)
        if not a or not b:
            continue
        edges += 1
        if _true_change(a, b):
            true_edges += 1
        else:
            false_edges += 1

    metric = _rate_metric(
        "false_chain_rate", false_edges, edges,
        "succession 里没有 supersede 边（没建沿革或全是单值 work），无法测假链率",
        extra={
            "snapshot": True,
            "true_edges": true_edges,
            "true_change_rate": (true_edges / edges) if edges else None,
            "known_human_baseline": "真换值率 13.8%（8/58，11-06 人工口径，仅对照）",
            "caliber_source": "succession × memories（规则判真换值）",
        })
    return metric


# ================================================================ 指标 3：找回成本
def _audit_rows(conn, since_ts: str) -> list:
    rows = []
    if not _table_exists(conn, "audit_log"):
        return rows
    for row in conn.execute(
            "SELECT trace_id, ts, action, header_snapshot FROM audit_log "
            "WHERE ts >= ? AND action IN ('search','drilldown') ORDER BY ts", (since_ts,)):
        dt = _parse_ts(row[1])
        if dt is None:
            continue
        rows.append({
            "trace_id": row[0] or "",
            "ts": dt,
            "action": row[2] or "",
            "header": _parse_json(row[3], {}),
        })
    return rows


def metric_retrieval_cost(conn, since_ts: str) -> dict:
    """找回成本：search → 后续 drilldown L3 的轮次与墙钟时间（组合口径）。

    输出两个同源数：`avg_rounds`（轮次/次）与 `avg_seconds`（秒/次），
    分母都是「有终点的找回次数」；不合成单一复合分（一个数一个口径）。
    """
    def _cost_unavailable(reason: str, searches: int = 0) -> dict:
        """成本型指标没有比例可算：链路未测时只给状态，不给 0/0。"""
        return {
            "key": "retrieval_cost",
            "name": METRIC_NAMES["retrieval_cost"],
            "caliber": CALIBERS["retrieval_cost"],
            "available": False,
            "unavailable_reason": reason,
            "numerator": 0,
            "denominator": 0,
            "rate": None,
            "ci95": None,
            "small_sample": True,
            "unit": "轮次/秒",
            "avg_rounds": None,
            "avg_seconds": None,
            "rounds_ci95": None,
            "seconds_ci95": None,
            "completed": 0,
            "searches": searches,
            "completion_rate": (0.0 if searches else None),
            "caliber_source": "audit_log",
        }

    rows = _audit_rows(conn, since_ts)
    if not rows:
        return _cost_unavailable(
            "窗口内 audit_log 没有记录，找回成本未测（零新增采集，也无旧数据）")

    total_searches = 0
    rounds: list = []
    seconds: list = []
    for index, row in enumerate(rows):
        if row["action"] != "search":
            continue
        total_searches += 1
        start = row["ts"]
        drilldowns = []
        # 向后扫到下一次 search 或超时；用下标而不是切片（大库上切片是 O(n²)）
        j = index + 1
        while j < len(rows):
            nxt = rows[j]
            if nxt["action"] == "search":
                break                       # 下一次找回开始
            if (nxt["ts"] - start).total_seconds() > RETRIEVAL_GAP_SECONDS:
                break                       # 隔太久，不算同一次找回
            if nxt["action"] == "drilldown" and (nxt["header"].get("depth") == "L3"):
                drilldowns.append(nxt["ts"])
            j += 1
        if drilldowns:
            rounds.append(1 + len(drilldowns))
            seconds.append((drilldowns[-1] - start).total_seconds())

    n = len(rounds)
    if n == 0:
        return _cost_unavailable(
            f"窗口内有 {total_searches} 次检索，但没有一次跟到 drilldown L3（无终点），找回成本未测",
            searches=total_searches)

    total_rounds = sum(rounds)
    total_seconds = sum(seconds)
    avg_rounds = total_rounds / n
    avg_seconds = total_seconds / n
    return {
        "key": "retrieval_cost",
        "name": METRIC_NAMES["retrieval_cost"],
        "caliber": CALIBERS["retrieval_cost"],
        "available": True,
        "unavailable_reason": "",
        "numerator": total_rounds,           # 分子 = 有终点找回里 search+drilldown 的总轮次
        "denominator": n,                    # 分母 = 有终点的找回次数
        "rate": avg_rounds,                  # 主数 = 平均轮次/次（成本越低越好）
        "ci95": list(mean_ci(rounds) or (avg_rounds, avg_rounds)),
        "small_sample": n < SMALL_SAMPLE_N,
        "unit": "轮次/秒",
        "avg_rounds": avg_rounds,
        "avg_seconds": avg_seconds,
        "rounds_ci95": list(mean_ci(rounds) or (avg_rounds, avg_rounds)),
        "seconds_ci95": list(mean_ci(seconds) or (avg_seconds, avg_seconds)),
        "completed": n,
        "searches": total_searches,
        "completion_rate": (n / total_searches) if total_searches else None,
        "caliber_source": "audit_log",
    }


# ================================================================ 汇总
def collect_metrics(days: int = DEFAULT_DAYS,
                    now: datetime.datetime | None = None) -> dict:
    """算出四个输出键（三指标，矛盾率双口径）。只读、可复跑。"""
    now = now or datetime.datetime.now().astimezone()
    days = int(days)
    since_local_date = (now.date() - datetime.timedelta(days=days)).isoformat()
    since_utc_iso = _iso_utc(now - datetime.timedelta(days=days))

    conn = _open_readonly()
    try:
        db_path = _db_path(conn)
        metrics = {
            "repeat_tell_rate": metric_repeat_tell(conn, since_local_date, since_utc_iso),
            "contradiction_rate_raw": metric_contradiction_delivery(conn, since_utc_iso),
            "false_chain_rate": metric_false_chain(conn),
            "retrieval_cost": metric_retrieval_cost(conn, since_utc_iso),
        }
    finally:
        conn.close()

    return {
        "generated_at": now.isoformat(timespec="seconds"),
        "days": days,
        "db": db_path,
        "window": {
            "memories_source_date_since": since_local_date,
            "audit_ts_since_utc": since_utc_iso,
            "note": "memories 按本地日期 source_date 过滤；audit_log 的 ts 是 UTC，按 UTC 时间戳过滤。",
        },
        "metric_keys": list(METRIC_KEYS),
        "caliber_doc": CIRC_DOC,
        "metrics": metrics,
        "limitations": LIMITATIONS,
        "readonly": True,
        "llm_calls": 0,
    }


# ================================================================ 输出
def _pct(rate) -> str:
    return "未测" if rate is None else f"{rate * 100:.1f}%"


def _ci(value) -> str:
    if not value:
        return "—"
    return f"[{value[0] * 100:.1f}%, {value[1] * 100:.1f}%]"


def _ci_num(value, unit="") -> str:
    """成本/均值的区间（不是比例，不能乘 100）。"""
    if not value:
        return "—"
    return f"[{value[0]:.2f}{unit}, {value[1]:.2f}{unit}]"


def _num(value, unit="") -> str:
    if value is None:
        return "未测"
    if isinstance(value, float):
        return f"{value:.2f}{unit}"
    return f"{value}{unit}"


def _n(metric: dict) -> str:
    """分子/分母；未测时不给 0/0（分母 0 不许写成 0/0）。"""
    if not metric.get("available"):
        return "n=未测"
    return f"n={metric.get('numerator')}/{metric.get('denominator')}"


def format_report(result: dict) -> str:
    """人看的报告（周报脚本复用同一份口径措辞）。"""
    m = result["metrics"]
    lines = []
    lines.append("LibMem 产品度量（WP2 · 产品健康层，与尺子 v2 成绩各报各的）")
    lines.append("=" * 74)
    lines.append(f"生成时间   {result['generated_at']}")
    lines.append(f"数据窗口   最近 {result['days']} 天"
                 f"（记忆 source_date ≥ {result['window']['memories_source_date_since']}；"
                 f"审计 ts ≥ {result['window']['audit_ts_since_utc']}）")
    lines.append(f"库文件     {result['db']}（只读：PRAGMA query_only=ON）")
    lines.append("")

    repeat = m["repeat_tell_rate"]
    lines.append(f"1) {METRIC_NAMES['repeat_tell_rate']:<12} {_pct(repeat['rate']):>7}  "
                 f"区间 {_ci(repeat['ci95'])}   {_n(repeat)}"
                 f"   口径={repeat.get('caliber_source')}"
                 + ("   ⚠️ 小样本" if repeat.get("small_sample") else ""))
    if not repeat["available"]:
        lines.append(f"   未测原因：{repeat['unavailable_reason']}")

    raw = m["contradiction_rate_raw"]
    fc = m["false_chain_rate"]
    lines.append(f"2) {METRIC_NAMES['contradiction_rate_raw']:<12} {_pct(raw['rate']):>7}  "
                 f"区间 {_ci(raw['ci95'])}   {_n(raw)}"
                 f"   口径={raw.get('caliber_source')}"
                 + ("   ⚠️ 小样本" if raw.get("small_sample") else ""))
    if not raw["available"]:
        lines.append(f"   未测原因：{raw['unavailable_reason']}")
    lines.append(f"   {METRIC_NAMES['false_chain_rate']:<14} {_pct(fc['rate']):>7}  "
                 f"区间 {_ci(fc['ci95'])}   {_n(fc)}"
                 f"   口径={fc.get('caliber_source')}"
                 + ("   ⚠️ 小样本" if fc.get("small_sample") else ""))
    if not fc["available"]:
        lines.append(f"   未测原因：{fc['unavailable_reason']}")
    lines.append("   （WP3 修 work 键前只报双口径，不报单一矛盾率 —— 交付书 §2.2/§2.3#5）")

    cost = m["retrieval_cost"]
    if cost["available"]:
        lines.append(f"3) {METRIC_NAMES['retrieval_cost']:<12} 平均轮次 "
                     f"{_num(cost.get('avg_rounds'),' 次')}  区间 "
                     f"{_ci_num(cost.get('rounds_ci95'),' 次')}   "
                     f"n={cost['numerator']}/{cost['denominator']} 次有终点找回")
        lines.append(f"   {'':<14} 平均墙钟 {_num(cost.get('avg_seconds'),' 秒')}  区间 "
                     f"{_ci_num(cost.get('seconds_ci95'),' 秒')}   找回完成率 "
                     f"{_pct(cost.get('completion_rate'))}（{cost['completed']}/{cost['searches']}，诊断用）"
                     + ("   ⚠️ 小样本" if cost.get("small_sample") else ""))
    else:
        lines.append(f"3) {METRIC_NAMES['retrieval_cost']:<12} 未测")
        lines.append(f"   未测原因：{cost['unavailable_reason']}")

    lines.append("")
    lines.append("口径（一个数只有一个口径；出处见 " + result["caliber_doc"] + "）")
    for key in METRIC_KEYS:
        lines.append(f"  · {key}：{CALIBERS[key]}")
    lines.append("")
    lines.append("已知局限")
    for item in result["limitations"]:
        lines.append(f"  - {item}")
    lines.append("")
    lines.append("说明：本报告只采集不干预；零 LLM 调用；只读库；与小样本一律报区间"
                 f"（分母 <{SMALL_SAMPLE_N}）。")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="libmem 产品级度量（WP2，只读、零 LLM）")
    parser.add_argument("--days", type=int, default=DEFAULT_DAYS,
                        help=f"数据窗口天数（默认 {DEFAULT_DAYS}）")
    parser.add_argument("--json", action="store_true", help="只输出 JSON（给周报脚本用）")
    parser.add_argument("--out", default="", help="把输出同时写到这个文件（UTF-8）")
    args = parser.parse_args(argv)

    try:
        result = collect_metrics(days=args.days)
    except sqlite3.Error as exc:
        print(f"❌ 读库失败（{exc}）—— 请确认 SHUFANG_DATA_DIR / header.db 存在且可读",
              file=sys.stderr)
        return 2

    text = json.dumps(result, ensure_ascii=False, indent=1) if args.json else format_report(result)
    print(text)

    if args.out:
        out_dir = os.path.dirname(os.path.abspath(args.out))
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
        if not args.json:
            print(f"\n已写入：{os.path.abspath(args.out)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
