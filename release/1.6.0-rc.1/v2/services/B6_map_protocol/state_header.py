# -*- coding: utf-8 -*-
"""B6 · 读路径「状态头」—— 现行/已作废 + 生效日期 + 依据指针（WP3.2，1.5.0）

**它解决什么**
=============
检索交付的是「最像的 N 条」；如果同一件事有新、旧两个值，N 条会**同时**把
旧结论和新结论交出去，主模型挑中哪条全看排序 —— 实测「误采旧值率 21~24%」。
本模块在交付结果上**只加一个 `state_header` 段**：对命中条目涉及的 work 键，
说清「现在有效的是哪条、哪些已被推翻、从哪天起生效」，并且**每条状态断言都带
可复核的依据指针**（memory_id + content_path + char_start/char_end + 原文片段）。

**三条硬边界（违反就是负收益，见 docs/LibMem-三项交付书-20261204.md §3.3）**
1. **只加段**：不动 `items`、不增删条数、不动排序 —— 锚点挤名额实测 −5.6pp；
2. **无指针 = 不给断言**：任何一条断言缺 memory_id/content_path/char_start/
   char_end/snippet 就整条丢掉（宁可少给，不许出现无法复核的断言）；
3. **默认关**：`features.enabled("state_header")` 为 False 时 `attach()` 原样返回，
   交付与 1.4.x **逐字一致**。开关在 `services/shared/features.py`，本模块只读。

**为什么必须先修 work 键（WP3.1）再打开**
=========================================
沿革表现在的 work 键是「terms[0]」（主主题词），不是「同一件可取值的实事
（对象+属性）」。实测存量 40 条边初判真换值 2 条，复核后保留 1 条（另一条 Electron 是假换值已撤回）；假链率 81~91%。
键是错的，状态头就会把**不相干的两条**说成「已作废 / 现行」—— 11-06 A/B 实测
「字段错时交付状态字段是负收益（18 题翻 1 题）」。所以本模块代码可以先上线，
但开关**保持默认关**，等 WP3.1 键修完、沙箱三臂 ≥3 轮同向后再灰度。

**实现取向**
===========
- **接已有出口，不新建层**：状态判定直接调 `B8_catalog.succession.state()`；
  指针的原文定位复用 `B3_header_engine.cold_locate` 的 id 算法与 `source_text()`。
- **只读**：本模块只有 SELECT + 读冷库文件；不写任何表（succession.state 里的
  `CREATE TABLE IF NOT EXISTS` 在生产库已有表时是 no-op）。
- **T ≤ +20%**：状态段的字符数按「原交付 JSON 字符数 × 20%」动态裁剪（先保现行
  断言，再按时间倒序补已作废），超预算的断言宁可不给。`tokens_used` 不改——
  状态段不算进正文预算（与 `snippet` 同样口径）。
- **压缩（默认关）**：设 `LIBMEM_STATE_HEADER_COMPACT=1` 时 snippet 降到 200 字、
  每个 work 最多 1 条作废、claim 与摘要缩短、指针去掉来源说明字段；单 work「现行」
  头约 765~782 字符，常规 10~15 条交付的 20% 预算可装下（旧口径单段约 2.6k，整段丢）。
- 成本：每次 attach 多约 2 次库连接 + 每个 work 1 次 `state()` + 1 次指针查询，
  冷库文件按路径缓存只读一遍。属旁路增强，任何异常都由调用方吞掉。

**不做的事**
===========
不做归纳、不用卡片作答、不扩 top-15、不碰 B4 排序/召回/阈值（冻结清单 #19）。
"""
from __future__ import annotations

import json
import os
import sys

__all__ = ["attach", "attach_state", "MAX_SNIPPET_CHARS"]

#: 证据指针的五个必备字段 —— 缺任何一个，这条断言就不许出现在交付里。
_POINTER_FIELDS = ("memory_id", "content_path", "char_start", "char_end", "snippet")

#: snippet 的硬上限（交付书 §3.2 第 3 条：600 字级）。默认 600，允许环境变量
#: 调小，但**不许**超过 700 —— 超了就不是「片段」而是又一份正文。
MAX_SNIPPET_CHARS = 700

_NOTE = ("状态头：命中条目涉及的 work 键，给出「现行/已作废 + 生效日期」；"
         "每条断言都带依据指针（content_path + 字符区间 + 原文片段），可直接回原文复核。"
         "本段只附信息，不占 top-15 正文名额。")

#: 压缩模式的说明（短版，只保留「是什么/怎么复核」；默认关）
_NOTE_COMPACT = "状态头（压缩）：现行/作废 + 日期 + 指针，可回原文复核。"


# ---------------------------------------------------------------------------
# 参数（环境变量只为沙箱调参；生产走默认值）
# ---------------------------------------------------------------------------
def _int_env(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except Exception:                                        # noqa: BLE001
        return default


def _is_compact() -> bool:
    """`LIBMEM_STATE_HEADER_COMPACT=1` 时开压缩（默认关，逐字保持旧行为）。

    压缩的目标只有一个：让一个「现行」断言在默认 T=20% 的常规交付里装得下
    （旧口径单段 ≈2.6k 字符，10~15 条交付的 20% 预算只有 780~1200 字符，整段被丢）。
    """
    flag = (os.environ.get("LIBMEM_STATE_HEADER_COMPACT") or "").strip().lower()
    return flag in ("1", "true", "yes", "on")


def _is_chain_tail() -> bool:
    """`LIBMEM_STATE_HEADER_CHAIN_TAIL=1` 时「现行」沿边追到链尾（默认关）。

    为什么默认关：它会把现行从「命中的边的新端」改成「链尾」，属于值口径变化；
    沙箱（WP3.1 链尾 2026-12-06）先按参数打开验证，灰度时再谈默认值。
    """
    flag = (os.environ.get("LIBMEM_STATE_HEADER_CHAIN_TAIL") or "").strip().lower()
    return flag in ("1", "true", "yes", "on")


def _limits() -> dict:
    compact = _is_compact()
    snippet = _int_env("LIBMEM_STATE_HEADER_SNIPPET", 200 if compact else 600)
    try:
        budget = float(os.environ.get("LIBMEM_STATE_HEADER_BUDGET", "0.20"))
    except Exception:                                        # noqa: BLE001
        budget = 0.20
    return {
        "snippet": max(1, min(MAX_SNIPPET_CHARS, snippet)),
        "max_works": max(1, _int_env("LIBMEM_STATE_HEADER_MAX_WORKS", 3)),
        # 交付书点名「最多 3 条」：已作废条目再多也不给，避免状态段盖过正文。
        # 压缩模式每个 work 只给 1 条作废（单头字符 ≤800 的硬约束）。
        "max_expired": 1 if compact else 3,
        "max_evidence": max(1, _int_env("LIBMEM_STATE_HEADER_MAX_EVIDENCE", 9)),
        "budget": max(0.0, min(budget, 1.0)),
        "compact": compact,
        "chain_tail": _is_chain_tail(),
        "note": _NOTE_COMPACT if compact else _NOTE,
    }


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def _chunks(seq: list, size: int = 400):
    for i in range(0, len(seq), size):
        yield seq[i:i + size]


def _table_exists(conn, name: str) -> bool:
    try:
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1",
            (name,)).fetchone() is not None
    except Exception:                                        # noqa: BLE001
        return False


def _work_of_terms(terms_json) -> str:
    """与 `succession._work_of` 同口径：work 键 = terms[0]。"""
    try:
        terms = json.loads(terms_json or "[]")
    except Exception:                                        # noqa: BLE001
        return ""
    return (str(terms[0]).strip() if terms else "")


def _one_line(text, limit: int = 120) -> str:
    """摘要压成一行（状态段是提示，不是第二份正文）。"""
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[:limit] + "…"


def _conn():
    from services.B3_header_engine.sqlite_store import get_conn
    return get_conn()


# ---------------------------------------------------------------------------
# ① 命中条目 → 涉及的 work 键（只要「同一 work 出现第二个值」的，与写侧同口径）
# ---------------------------------------------------------------------------
def _hit_works(items: list, stats: dict) -> list:
    ids = [it.get("memory_id") for it in items
           if isinstance(it, dict) and it.get("memory_id")]
    ids = list(dict.fromkeys(i for i in ids if i))
    if not ids:
        return []
    stats["db_connects"] += 1
    conn = _conn()
    try:
        if not _table_exists(conn, "succession"):
            return []
        mid_work = {}
        for chunk in _chunks(ids):
            ph = ",".join("?" * len(chunk))
            for row in conn.execute(
                    f"SELECT memory_id, work FROM succession WHERE memory_id IN ({ph})",
                    chunk):
                w = str(row[1] or "").strip()
                if w:
                    mid_work[row[0]] = w
        # 兜底：没进沿革表的条目用 descriptions.terms[0]（与 succession.build 同源）
        missing = [i for i in ids if i not in mid_work]
        if missing and _table_exists(conn, "descriptions"):
            for chunk in _chunks(missing):
                ph = ",".join("?" * len(chunk))
                for row in conn.execute(
                        f"SELECT item_id, terms FROM descriptions WHERE item_id IN ({ph})",
                        chunk):
                    w = _work_of_terms(row[1])
                    if w:
                        mid_work[row[0]] = w
        ordered = []
        for mid in ids:                       # 按命中顺序，命中越靠前越优先
            w = mid_work.get(mid)
            if w and w not in ordered:
                ordered.append(w)
        if not ordered:
            return []
        # 触发口径：只对「同一 work 出现第二个值」的 work 打标（避坑指南 三#4）
        multi = set()
        for chunk in _chunks(ordered):
            ph = ",".join("?" * len(chunk))
            for row in conn.execute(
                    f"SELECT work, COUNT(*) FROM succession WHERE work IN ({ph}) "
                    f"GROUP BY work HAVING COUNT(*)>=2", chunk):
                multi.add(row[0])
        return [w for w in ordered if w in multi]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# ② 冷库原文定位：把 memory_id 映射成「文件里的字符区间 + 解析后的条目」
# ---------------------------------------------------------------------------
def _scan_file(path: str, stats: dict):
    """读一次冷库文件，建 `{memory_id: (start, end, entry)}`（attach 内按路径缓存）。

    偏移量是**解码后文本的字符下标**，`text[start:end]` 就是那一行原始 JSON。
    这样指针对「行内 JSON 转义」也成立：复核时切出来能 json.loads 回原条目。
    """
    cache = stats.setdefault("_files", {})
    if path in cache:
        return cache[path]
    stats["file_reads"] += 1
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except Exception:                                        # noqa: BLE001
        cache[path] = None
        return None
    from services.B3_header_engine.cold_locate import date_from_path, memory_id_for
    date_str = date_from_path(path)
    by_id = {}
    pos = 0
    if date_str:
        for line in text.splitlines(keepends=True):
            raw = line.strip()
            if raw:
                try:
                    obj = json.loads(raw)
                except Exception:                            # noqa: BLE001
                    obj = None
                if isinstance(obj, dict):
                    rid = str(obj.get("id") or obj.get("entry_id") or "")
                    if rid:
                        mid = memory_id_for(date_str, rid)
                        if mid not in by_id:
                            by_id[mid] = (pos, pos + len(line.rstrip("\r\n")), obj)
            pos += len(line)
    cache[path] = {"text": text, "by_id": by_id, "date": date_str}
    return cache[path]


def _span_is_usable(text: str, start, end, memory_id: str, date_str) -> bool:
    """items 表给的区间能不能当真？切出来必须能解析、且反算 id 正好是这一条。"""
    try:
        start, end = int(start), int(end)
    except Exception:                                        # noqa: BLE001
        return False
    if not (0 <= start < end <= len(text)):
        return False
    try:
        obj = json.loads(text[start:end])
    except Exception:                                        # noqa: BLE001
        return False
    if not isinstance(obj, dict) or not date_str:
        return False
    from services.B3_header_engine.cold_locate import memory_id_for
    rid = str(obj.get("id") or obj.get("entry_id") or "")
    return bool(rid) and memory_id_for(date_str, rid) == memory_id


def _pointer_of(row: dict, snippet_chars: int, stats: dict, compact: bool = False):
    """一条记忆 → 一条依据指针；任何一环凑不齐就返回 None（宁可不给断言）。

    `compact=True`：去掉 `snippet_src` / `snippet_truncated` / `source_date` 三个
    「来源说明」字段（都不是断言本身），只留五要素；声明路径的 as_of 来自边的生效时间。
    """
    memory_id = str(row.get("memory_id") or "").strip()
    path = str(row.get("content_path") or "").strip()
    if not memory_id or not path or not os.path.isfile(path):
        return None
    scan = _scan_file(path, stats)
    if not scan:
        return None
    text, by_id, date_str = scan["text"], scan["by_id"], scan["date"]
    span = by_id.get(memory_id)
    if span is None:
        return None                       # 定位不到这一行 → 指针不成立，不给
    line_start, line_end, entry = span
    from services.B3_header_engine.cold_locate import source_text
    body, body_src = source_text(entry)
    body = (body or "").strip()
    if not body:
        return None
    # 优先用 items 表的字符区间（若切出来能反算回同一条），否则用冷库行区间
    if _span_is_usable(text, row.get("char_start"), row.get("char_end"),
                       memory_id, date_str):
        start, end = int(row["char_start"]), int(row["char_end"])
    else:
        start, end = line_start, line_end
    snippet = body[:snippet_chars]
    out = {
        "memory_id": memory_id,
        "content_path": path,
        "char_start": start,
        "char_end": end,
        "snippet": snippet,
    }
    if not compact:
        # 下面几项只是让复核者知道「片段是怎么来的」，不是断言本身；
        # 压缩模式去掉它们（`source_date` 也去掉：声明路径的 as_of 来自边的生效时间）。
        out["snippet_src"] = body_src
        out["snippet_truncated"] = len(body) > len(snippet)
        out["source_date"] = row.get("source_date") or ""
    return out


def _pointers(ids: list, snippet_chars: int, stats: dict, compact: bool = False) -> dict:
    ids = [i for i in dict.fromkeys(ids) if i]
    if not ids:
        return {}
    stats["db_connects"] += 1
    conn = _conn()
    rows = {}
    try:
        for chunk in _chunks(ids):
            ph = ",".join("?" * len(chunk))
            try:
                rows_sql = (
                    "SELECT m.memory_id, m.content_path, m.summary, m.source_date, "
                    "i.char_start, i.char_end FROM memories m "
                    f"LEFT JOIN items i ON i.item_id = m.memory_id "
                    f"WHERE m.memory_id IN ({ph})")
                for r in conn.execute(rows_sql, chunk):
                    rows[r[0]] = dict(r)
            except Exception:                                # noqa: BLE001 - 老库没 items 表
                for r in conn.execute(
                        "SELECT memory_id, content_path, summary, source_date "
                        f"FROM memories WHERE memory_id IN ({ph})", chunk):
                    d = dict(r)
                    d.setdefault("char_start", None)
                    d.setdefault("char_end", None)
                    rows[r[0]] = d
    finally:
        conn.close()
    out = {}
    for mid in ids:
        row = rows.get(mid)
        if not row:
            continue
        ptr = _pointer_of(row, snippet_chars, stats, compact=compact)
        if ptr and all(ptr.get(k) not in (None, "") for k in _POINTER_FIELDS):
            out[mid] = ptr
    return out


# ---------------------------------------------------------------------------
# ③ 一个 work 的状态：现行 + 已作废（只给带指针的断言）
# ---------------------------------------------------------------------------
def _candidate_from_state(state: dict, snippet_chars: int, max_expired: int,
                          stats: dict, compact: bool = False):
    """把 `succession.state()` 的返回加工成「一条 work 状态 + 指针证据」。

    返回 None = 这个 work 不给（现行断言拿不到指针，或没有现行条目）。
    `compact=True`：摘要压到 50 字、claim 只留「现行/已作废」（默认口径逐字不变）。
    """
    cur = state.get("current") or {}
    cur_id = str(cur.get("memory_id") or "").strip()
    if not cur_id:
        return None
    summary_limit = 50 if compact else 120
    history = state.get("history") or []
    expired = []
    for x in history:
        mid = str(x.get("memory_id") or "").strip()
        if not mid or mid == cur_id or x.get("is_current"):
            continue
        # 「未定段不给」（决定表 #19）：没有明确 superseded_by / valid_to 的，
        # 只是同键更早，**没有确认被推翻**，不许说成「已作废」。
        if not (str(x.get("superseded_by") or "").strip()
                or str(x.get("valid_to") or "").strip()):
            continue
        expired.append(x)
        if len(expired) >= max_expired:
            break

    ids = [cur_id] + [x["memory_id"] for x in expired]
    ptrs = _pointers(ids, snippet_chars, stats, compact=compact)
    if cur_id not in ptrs:
        return None
    cur_ptr = ptrs[cur_id]
    as_of = (str(cur.get("valid_from") or "").strip()
             or str(cur_ptr.get("source_date") or "").strip())
    current = {
        "memory_id": cur_id,
        "summary": _one_line(cur.get("summary"), summary_limit),
        "valid_from": str(cur.get("valid_from") or ""),
    }
    cur_claim = "现行" if compact else "现行（is_current=1）"
    cur_ev = dict(cur_ptr, role="current", claim=cur_claim)
    pairs = []                                   # [(已作废摘要行, 指针)]
    for x in expired:
        ptr = ptrs.get(x["memory_id"])
        if not ptr:
            continue                             # 指针凑不齐 → 丢掉这条断言
        exp_claim = ("已作废（%s 起）" % str(x.get("valid_to") or "?")[:10]) if compact else (
            "已作废（valid_to=%s，被 %s 取代）"
            % (str(x.get("valid_to") or "?"),
               str(x.get("superseded_by") or "?")[:12]))
        pairs.append((
            {
                "memory_id": x["memory_id"],
                "summary": _one_line(x.get("summary"), summary_limit),
                "valid_from": str(x.get("valid_from") or ""),
                "valid_to": str(x.get("valid_to") or ""),
                "superseded_by": str(x.get("superseded_by") or ""),
            },
            dict(ptr, role="expired", claim=exp_claim),
        ))
    return {"work": state.get("work") or "", "current": current, "as_of": as_of,
            "pairs": pairs, "current_evidence": cur_ev}


def _candidate(work: str, snippet_chars: int, max_expired: int, stats: dict,
               compact: bool = False):
    """按 work 键算一条候选状态：**接已有 succession.state() 出口，不新建层**。"""
    from services.B8_catalog import succession
    stats["state_calls"] += 1
    state = succession.state(work, limit=20)
    if not isinstance(state, dict) or not state.get("found"):
        return None
    return _candidate_from_state(state, snippet_chars, max_expired, stats, compact=compact)


# ---------------------------------------------------------------------------
# ③b work 键 v2：直接从 `succession_v2` 出状态（只在 features.workkey_v2 开时走）
# ---------------------------------------------------------------------------
def _v2_candidates(items: list, snippet_chars: int, max_expired: int, stats: dict,
                   compact: bool = False) -> list:
    """按用户授权确认过的 v2 边出状态（未逐条复核）：命中任一侧就说得清「谁是现行、谁是作废」。

    与旧路径的区别：不经过 terms[0] / work 键聚合（那正是 81~91% 假沿革的来源），
    而是直接查 `succession_v2(memory_id, superseded_by, object, property, ...)`。
    没有 v2 边的命中条目不产生状态段（宁可不给，不编造）。
    """
    ids = [it.get("memory_id") for it in items
           if isinstance(it, dict) and it.get("memory_id")]
    ids = list(dict.fromkeys(i for i in ids if i))
    if not ids:
        return []
    stats["db_connects"] += 1
    conn = _conn()
    try:
        if not _table_exists(conn, "succession_v2"):
            return []
        edges = []
        seen = set()
        for chunk in _chunks(ids):
            ph = ",".join("?" * len(chunk))
            rows = conn.execute(
                "SELECT memory_id, superseded_by, object, property, old_value, new_value, "
                "valid_from, superseded_at FROM succession_v2 "
                f"WHERE memory_id IN ({ph}) OR superseded_by IN ({ph})", chunk + chunk)
            for row in rows:
                key = (row[0], row[1])
                if key in seen:
                    continue
                seen.add(key)
                edges.append(row)
        if not edges:
            return []
        # 摘要（current/expired 的 summary 行）与指针
        all_ids = list({r[0] for r in edges} | {r[1] for r in edges})
        summaries = {}
        for chunk in _chunks(all_ids):
            ph = ",".join("?" * len(chunk))
            for mid, summary in conn.execute(
                    f"SELECT memory_id, summary FROM memories WHERE memory_id IN ({ph})",
                    chunk):
                summaries[mid] = summary or ""
        ptrs = _pointers(all_ids, snippet_chars, stats, compact=compact)
        summary_limit = 50 if compact else 120
        cands = []
        for old_id, new_id, obj, prop, old_val, new_val, valid_from, superseded_at in edges:
            cur_ptr = ptrs.get(new_id)
            exp_ptr = ptrs.get(old_id)
            if not cur_ptr or not exp_ptr:
                continue                       # 指针凑不齐 → 整条断言不给
            work = f"{obj}·{prop}"
            cur_claim = (f"现行 · {new_val}") if compact else (
                f"现行（{obj}/{prop} = {new_val}，{str(superseded_at or '?')[:10]} 起）")
            exp_claim = (f"作废 · {old_val} → {new_val}") if compact else (
                f"已作废（{str(superseded_at or '?')[:10]} 起被 {new_id[:12]} 取代；"
                f"{obj}/{prop}：{old_val} → {new_val}）")
            cands.append({
                "work": work,
                "current": {"memory_id": new_id,
                            "summary": _one_line(summaries.get(new_id, ""), summary_limit),
                            "valid_from": str(superseded_at or "")},
                "as_of": str(superseded_at or valid_from or ""),
                "pairs": [(
                    {"memory_id": old_id,
                     "summary": _one_line(summaries.get(old_id, ""), summary_limit),
                     "valid_from": str(valid_from or ""),
                     "valid_to": str(superseded_at or ""),
                     "superseded_by": new_id},
                    dict(exp_ptr, role="expired", claim=exp_claim),
                )],
                "current_evidence": dict(cur_ptr, role="current", claim=cur_claim),
            })
        return cands
    finally:
        conn.close()



def _declaration_candidates(items: list, snippet_chars: int, max_expired: int, stats: dict,
                            compact: bool = False, max_candidates: int | None = None,
                            chain_tail: bool = False) -> list:
    """从 `state_declarations` / `declaration_edges` 出状态头（WP3.1 声明优先，2026-12-05）。

    只认声明：命中条目是某条边的「旧声明证据」→ 说清现行值与作废旧值；
    没有声明依据 → 不产生状态段（机械保证「无声明依据的状态头 = 0」）。

    `chain_tail=True`（2026-12-06，默认关）：命中的边只是**入口**——从边的新端继续沿
    `declaration_edges` 走到**没有后继的链尾**（同 object_key+attribute+scope），
    链尾才当「现行」，中间节点全部作废（最多 `max_expired` 条）。
    为什么：一条交付可能只命中旧声明（如 1.4.5），不追尾就会把旧值当现行。

    `compact=True`：摘要 50 字、claim 只留值变化（默认口径逐字不变）。
    `max_candidates`：候选 work 截断数；None=沿用旧口径（`max_expired`），
    0=不截断（压缩模式必须不截断：同一 work 在多 scope 各有边时，
    截断会先把 as_of 最新的那条切掉，现行值就会退回旧值）。
    """
    ids = [it.get("memory_id") for it in items
           if isinstance(it, dict) and it.get("memory_id")]
    ids = list(dict.fromkeys(i for i in ids if i))
    if not ids:
        return []
    stats["db_connects"] += 1
    conn = _conn()
    try:
        if not _table_exists(conn, "declaration_edges"):
            return []
        rows = []
        for chunk in _chunks(ids):
            ph = ",".join("?" * len(chunk))
            rows.extend(conn.execute(
                "SELECT e.old_decl_id, e.new_decl_id, e.object_key, e.attribute, "
                "e.old_value, e.new_value, o.memory_id, n.memory_id, n.effective_time "
                "FROM declaration_edges e "
                "JOIN state_declarations o ON o.id = e.old_decl_id "
                "JOIN state_declarations n ON n.id = e.new_decl_id "
                f"WHERE o.memory_id IN ({ph}) OR n.memory_id IN ({ph})",
                chunk + chunk))
        if not rows:
            return []
        # ① 链尾解析（可选）：从每条边的新端沿 declaration_edges 走到没有后继的节点
        chains = {}
        if chain_tail:
            from services.B8_catalog import state_declarations as _decl
            for row in rows:
                new_decl = row[1]
                if new_decl not in chains:
                    chains[new_decl] = _decl.chain_tail(conn, new_decl)["path"]
        # ② 链上节点信息（memory_id / 生效时间 / 对象显示名 / 值）一次取齐
        node_ids = set()
        for row in rows:
            node_ids.add(row[0])
            node_ids.add(row[1])
            node_ids.update(chains.get(row[1]) or ())
        info = {}
        for chunk in _chunks(sorted(node_ids)):
            ph = ",".join("?" * len(chunk))
            for did, mid, et, obj, val in conn.execute(
                    "SELECT id, memory_id, effective_time, COALESCE(object,''), value "
                    f"FROM state_declarations WHERE id IN ({ph})", chunk):
                info[did] = {"memory_id": mid, "effective_time": str(et or ""),
                             "object": str(obj or ""), "value": str(val or "")}
        plans, all_ids = [], set()
        for (old_decl, new_decl, obj_key, attr, _old_val, _new_val,
             old_mid, new_mid, since) in rows:
            path = chains.get(new_decl) or [new_decl]
            seq, seen = [], set()
            for did in [old_decl] + list(path):
                node = info.get(did) or {}
                mid = node.get("memory_id")
                if not mid or mid in seen:
                    continue
                seen.add(mid)
                seq.append(did)
            if not seq:
                continue
            tail = seq[-1]
            node = info.get(tail) or {}
            cur_mid = node.get("memory_id") or new_mid
            expired = seq[:-1]
            if max_expired and len(expired) > max_expired:
                expired = expired[:max_expired]
            plans.append({"cur": cur_mid, "as_of": node.get("effective_time") or str(since or ""),
                          "obj": node.get("object") or str(obj_key or "").split("|")[-1],
                          "attr": attr, "expired": expired, "seq": seq})
            all_ids.add(cur_mid)
            for did in expired:
                m = (info.get(did) or {}).get("memory_id")
                if m:
                    all_ids.add(m)
        all_ids = [m for m in all_ids if m]
        summaries = {}
        for chunk in _chunks(all_ids):
            ph = ",".join("?" * len(chunk))
            for mid, summary in conn.execute(
                    f"SELECT memory_id, summary FROM memories WHERE memory_id IN ({ph})", chunk):
                summaries[mid] = summary or ""
        ptrs = _pointers(all_ids, snippet_chars, stats, compact=compact)
        summary_limit = 50 if compact else 120
        cands, seen = [], set()
        for plan in plans:
            key = (plan["cur"], tuple(plan["expired"]))
            if key in seen:
                continue
            seen.add(key)
            cur_ptr = ptrs.get(plan["cur"])
            if not cur_ptr:
                continue
            tail_val = (info.get(plan["seq"][-1]) or {}).get("value") or ""
            cur_claim = (f"现行 · {tail_val}") if compact else (
                f"现行（{plan['attr']} = {tail_val}，{str(plan['as_of'] or '?')[:10]} 起）")
            pairs = []
            for idx, did in enumerate(plan["expired"]):
                node = info.get(did) or {}
                mid = node.get("memory_id")
                ptr = ptrs.get(mid)
                if not mid or not ptr:
                    continue
                nxt = (info.get(plan["seq"][idx + 1])
                       if idx + 1 < len(plan["seq"]) else {})
                next_mid = nxt.get("memory_id") or plan["cur"]
                next_val = nxt.get("value") or tail_val
                exp_claim = (f"作废 · {node.get('value', '')} → {next_val}") if compact else (
                    f"已作废（{str(nxt.get('effective_time') or '?')[:10]} 起被 "
                    f"{next_mid[:12]} 取代；{plan['attr']}：{node.get('value', '')} → {next_val}）")
                pairs.append((
                    {"memory_id": mid,
                     "summary": _one_line(summaries.get(mid, ""), summary_limit),
                     "valid_from": str(node.get("effective_time") or ""),
                     "valid_to": str(nxt.get("effective_time") or ""),
                     "superseded_by": next_mid},
                    dict(ptr, role="expired", claim=exp_claim),
                ))
            cands.append({
                "work": f"{plan['obj']}·{plan['attr']}",
                "current": {"memory_id": plan["cur"],
                            "summary": _one_line(summaries.get(plan["cur"], ""), summary_limit),
                            "valid_from": str(plan["as_of"] or "")},
                "as_of": str(plan["as_of"] or ""),
                "pairs": pairs,
                "current_evidence": dict(cur_ptr, role="current", claim=cur_claim),
            })
        if max_candidates is None:
            return cands[:max_expired]        # 旧口径（默认行为不变）
        if max_candidates > 0:
            return cands[:max_candidates]
        return cands                          # 0 = 不截断
    finally:
        conn.close()


def _v2_candidate_for_work(work: str, snippet_chars: int, max_expired: int, stats: dict,
                           compact: bool = False):
    """`memory_state(work)` 的 v2 分支：work 名 → `succession_v2` 边（匹配 对象/属性）。

    复核 P1-3：不接这条会出现「search 不编、memory_state 照旧编」两种口径。
    匹配规则：work 归一后出现在 对象、属性 或「对象·属性」里就算命中；
    命中多条只取第一条（memory_state 是状态专用入口，一次问一个对象）。
    """
    from services.B8_catalog.authority import _key as auth_key
    from services.B3_header_engine.sqlite_store import get_conn
    want = auth_key(work or "")
    if not want:
        return None
    stats["db_connects"] += 1
    conn = get_conn()
    try:
        if not _table_exists(conn, "succession_v2"):
            return None
        rows = list(conn.execute(
            "SELECT memory_id, superseded_by, object, property, old_value, new_value, "
            "valid_from, superseded_at FROM succession_v2"))
    finally:
        conn.close()
    edge = None
    for r in rows:
        obj, prop = auth_key(r[2] or ""), auth_key(r[3] or "")
        if want and (want in obj or obj in want or want in prop or want == auth_key(f"{r[2]}·{r[3]}")):
            edge = r
            break
    if edge is None:
        return None
    old_id, new_id, obj, prop, old_val, new_val, valid_from, superseded_at = edge
    ptrs = _pointers([new_id, old_id], snippet_chars, stats, compact=compact)
    if new_id not in ptrs or old_id not in ptrs:
        return None
    conn2 = _conn()
    try:
        summaries = {}
        for mid, summary in conn2.execute(
                "SELECT memory_id, summary FROM memories WHERE memory_id IN (?, ?)",
                (old_id, new_id)):
            summaries[mid] = summary or ""
    finally:
        conn2.close()
    summary_limit = 50 if compact else 120
    cur_claim = (f"现行 · {new_val}") if compact else f"现行（{obj}/{prop} = {new_val}）"
    exp_claim = (f"作废 · {old_val} → {new_val}") if compact else (
        f"已作废（{obj}/{prop}：{old_val} → {new_val}）")
    return {
        "work": f"{obj}·{prop}",
        "current": {"memory_id": new_id,
                    "summary": _one_line(summaries.get(new_id, ""), summary_limit),
                    "valid_from": str(superseded_at or "")},
        "as_of": str(superseded_at or valid_from or ""),
        "pairs": [(
            {"memory_id": old_id,
             "summary": _one_line(summaries.get(old_id, ""), summary_limit),
             "valid_from": str(valid_from or ""), "valid_to": str(superseded_at or ""),
             "superseded_by": new_id},
            dict(ptrs[old_id], role="expired", claim=exp_claim),
        )],
        "current_evidence": dict(ptrs[new_id], role="current", claim=cur_claim),
    }


# ---------------------------------------------------------------------------
# ④ 预算裁剪：状态段字符 ≤ 原交付字符 × 20%（T ≤ +20%）
# ---------------------------------------------------------------------------
def _delivery_cost(cost: dict) -> dict | None:
    """诊断成本只在调试开关下随交付返回。

    复核意见（P2-3）：`cost.elapsed_ms` 每次不同，会让同一查询的交付**不能逐字复现**，
    还白占 20% 预算。所以默认不进交付；排查时设 `LIBMEM_STATE_HEADER_DEBUG=1`。
    """
    flag = (os.environ.get("LIBMEM_STATE_HEADER_DEBUG") or "").strip().lower()
    return cost if flag in ("1", "true", "yes", "on") else None


def _header_size(works: list, lim: dict, cost: dict) -> int:
    """状态段的实测 JSON 增量：`out` 里多出的字符数（`', "state_header": '` + 值）。"""
    sh = {"works": works, "n_works": len(works),
          "n_evidence": sum(len(w.get("evidence") or []) for w in works),
          "snippet_chars": lim["snippet"], "note": lim.get("note") or _NOTE}
    c = _delivery_cost(cost)
    if c is not None:
        sh["cost"] = c
    # 实测增量 = `, "state_header": `（19 字符）+ 值；旧口径写 18 会低估 1 字符
    return 19 + len(json.dumps(sh, ensure_ascii=False))


def _fit(cands: list, base_chars: int, lim: dict, cost: dict):
    """按预算从候选里选断言：先保每个 work 的「现行」，再按时间倒序补「已作废」。"""
    budget = int(base_chars * lim["budget"])
    works_out, total_ev = [], 0
    for cand in cands:
        if len(works_out) >= lim["max_works"]:
            break
        if total_ev + 1 > lim["max_evidence"]:
            break
        entry = {
            "work": cand["work"],
            "current": cand["current"],
            "expired": [],
            "as_of": cand["as_of"],
            "evidence": [cand["current_evidence"]],
        }
        if _header_size(works_out + [entry], lim, cost) > budget:
            continue                          # 这条 work 连现行都装不下 → 跳过它
        total_ev += 1
        for exp_row, exp_ev in cand["pairs"]:
            if len(entry["expired"]) >= lim["max_expired"]:
                break
            if total_ev + 1 > lim["max_evidence"]:
                break
            trial = {
                "work": entry["work"],
                "current": entry["current"],
                "expired": entry["expired"] + [exp_row],
                "as_of": entry["as_of"],
                "evidence": entry["evidence"] + [exp_ev],
            }
            if _header_size(works_out + [trial], lim, cost) > budget:
                break                         # 预算不够 → 更早的已作废也不给了
            entry, total_ev = trial, total_ev + 1
        works_out.append(entry)
    if not works_out:
        return None
    out = {"works": works_out, "n_works": len(works_out),
           "n_evidence": total_ev, "snippet_chars": lim["snippet"],
           "note": lim.get("note") or _NOTE}
    c = _delivery_cost(cost)
    if c is not None:
        out["cost"] = c
    return out


def _new_stats() -> dict:
    import time
    return {"db_connects": 0, "file_reads": 0, "state_calls": 0,
            "t0": time.perf_counter(), "_files": {}}


def _finish_stats(stats: dict) -> dict:
    import time
    return {"db_connects": stats["db_connects"], "file_reads": stats["file_reads"],
            "state_calls": stats["state_calls"],
            "elapsed_ms": round((time.perf_counter() - stats["t0"]) * 1000, 1)}


# ---------------------------------------------------------------------------
# ⑤ 对外入口
# ---------------------------------------------------------------------------
def attach(resp: dict) -> dict:
    """给检索结果 dict **只加**一个 `state_header` 段；开关关时原样返回。

    - 不改 `items`（条数/顺序/摘要都不动）、不动 `tokens_used`；
    - 没有命中任何「多值 work」→ 不加这个键（不编造空状态段）；
    - 任何异常都自己吞掉并原样返回，**绝不让检索失败**（旁路增强）。
    """
    if not isinstance(resp, dict):
        return resp
    try:
        from services.shared import features
        if not features.enabled("state_header"):
            return resp
    except Exception:                                        # noqa: BLE001
        return resp
    items = resp.get("items") or []
    if not items:
        return resp
    try:
        base_chars = len(json.dumps(resp, ensure_ascii=False))
    except Exception:                                        # noqa: BLE001
        base_chars = 0
    stats = _new_stats()
    try:
        lim = _limits()
        # ★ WP3.3（2026-12-04）：work 键 v2 开关开着时，直接从用户授权确认过的
        #   `succession_v2` 出状态（避开 terms[0] 聚合造成的 81~91% 假沿革；边是用户授权按初判执行后保留的，未逐条复核）；
        #   关着（默认）时走旧路径，交付与 1.4.5 逐字一致。
        from services.shared import features as _features
        if _features.enabled("state_declarations"):
            cands = _declaration_candidates(
                items, lim["snippet"], lim["max_expired"], stats,
                compact=lim["compact"],
                max_candidates=(0 if lim["compact"] else None),
                chain_tail=lim["chain_tail"])
            if not cands:
                return resp
        elif _features.enabled("workkey_v2"):
            cands = _v2_candidates(items, lim["snippet"], lim["max_expired"], stats,
                                   compact=lim["compact"])
            if not cands:
                return resp
        else:
            works = _hit_works(items, stats)
            if not works:
                return resp
            # ★ 复核修复（reviewer P1-1）：候选计算要受 max_works 约束。
            #   原实现按命中顺序给**每个**多值 work 都跑一次 `succession.state()`；
            #   50 条各属不同 work 时实测 117ms / 101 条 DB 连接。这里先截到 max_works，
            #   再逐个算候选 —— 最坏 3 次 state()，与 `_fit` 的实际容量一致（多算也没用）。
            cands = []
            for work in works[: lim["max_works"]]:
                cand = _candidate(work, lim["snippet"], lim["max_expired"], stats,
                                  compact=lim["compact"])
                if cand:
                    cands.append(cand)
            if not cands:
                return resp
        cost = _finish_stats(stats)
        # 同一 work 多条边时只保留 as_of 最新的一条，避免一个头里出现两个“现行”。
        by_work = {}
        for cand in cands:
            w = cand.get("work") or ""
            old = by_work.get(w)
            if old is None or str(cand.get("as_of") or "") >= str(old.get("as_of") or ""):
                by_work[w] = cand
        cands = list(by_work.values())
        sh = _fit(cands, base_chars, lim, cost)
        if sh:
            resp["state_header"] = sh
    except Exception as error:                               # noqa: BLE001
        print(f"[state_header] 跳过: {type(error).__name__}: {error}", file=sys.stderr)
    return resp


def _declaration_items_for_work(work: str, stats: dict) -> list:
    """`memory_state(work)` 的声明分支：work 名 → 该 work 的声明 memory_id 列表。

    只用来给 `_declaration_candidates` 提供“命中条目”；有没有边、出不出段仍由它判。
    """
    from services.B8_catalog.authority import _key as auth_key
    want = auth_key(work or "")
    if not want:
        return []
    stats["db_connects"] += 1
    conn = _conn()
    try:
        if not _table_exists(conn, "state_declarations"):
            return []
        rows = list(conn.execute(
            "SELECT memory_id, object_key, object, attribute FROM state_declarations"))
    finally:
        conn.close()
    mids = []
    for mid, obj_key, obj, attr in rows:
        names = (auth_key(obj_key or ""), auth_key(obj or ""),
                 auth_key(f"{obj_key or ''}·{attr or ''}"), auth_key(f"{obj or ''}·{attr or ''}"))
        if want and any(want in n or n in want for n in names if n):
            if mid and mid not in mids:
                mids.append(mid)
    return [{"memory_id": m} for m in mids]


def attach_state(state_resp: dict) -> dict:
    """给 `memory_state` 的结果追加同一个 `state_header` 段（开关关时原样返回）。

    与 `attach()` 共用状态判定和指针逻辑。区别：**状态专用入口默认不套检索正文的
    20% 预算**（T 判据针对检索交付的 top-15 材料），只受「最多 3 个 work / 9 条证据」
    上限约束；若要按同一口径卡，设 `LIBMEM_STATE_HEADER_STATE_BUDGET=0.20` 即可
    （卡的话，3k 字符的 state 结果基本装不下 1 条 600 字片段 → 宁可不给）。
    """
    if not isinstance(state_resp, dict):
        return state_resp
    try:
        from services.shared import features
        if not features.enabled("state_header"):
            return state_resp
    except Exception:                                        # noqa: BLE001
        return state_resp
    if not state_resp.get("found") or not state_resp.get("work"):
        return state_resp
    stats = _new_stats()
    try:
        lim = _limits()
        # ★ 复核 P1-3：workkey_v2 开时 memory_state 也走 v2（否则 search 不编、
        #   memory_state 照旧编假沿革，两种口径）。v2 没有对应边就**不出段**，
        #   不退回旧 `succession`（那正是假沿革来源）。
        from services.shared import features as _features
        if _features.enabled("state_declarations"):
            items = _declaration_items_for_work(state_resp.get("work") or "", stats)
            cands = _declaration_candidates(
                items, lim["snippet"], lim["max_expired"], stats,
                compact=lim["compact"],
                max_candidates=(0 if lim["compact"] else None),
                chain_tail=lim["chain_tail"])
            if not cands:
                return state_resp
        elif _features.enabled("workkey_v2"):
            cand = _v2_candidate_for_work(state_resp.get("work") or "",
                                          lim["snippet"], lim["max_expired"], stats,
                                          compact=lim["compact"])
            if not cand:
                return state_resp
            cands = [cand]
        else:
            cand = _candidate_from_state(state_resp, lim["snippet"],
                                         lim["max_expired"], stats,
                                         compact=lim["compact"])
            if not cand:
                return state_resp
            cands = [cand]
        cost = _finish_stats(stats)
        # 默认 0 = 不限额（只受条数上限）；>0 时按 T 同口径卡状态入口。
        try:
            ratio = float(os.environ.get("LIBMEM_STATE_HEADER_STATE_BUDGET", "0") or 0)
        except Exception:                                    # noqa: BLE001
            ratio = 0.0
        if ratio > 0:
            try:
                base_chars = len(json.dumps(state_resp, ensure_ascii=False))
            except Exception:                                # noqa: BLE001
                base_chars = 0
            lim = dict(lim, budget=max(0.0, min(ratio, 1.0)))
        else:
            base_chars = 10 ** 9
        # 同一个 work 可能有多条边（多段沿革），只保留 as_of 最新的一条，避免重复 work。
        by_work = {}
        for cand in cands:
            w = cand.get("work") or ""
            old = by_work.get(w)
            if old is None or str(cand.get("as_of") or "") >= str(old.get("as_of") or ""):
                by_work[w] = cand
        cands = list(by_work.values())
        sh = _fit(cands, base_chars, lim, cost)
        if sh:
            state_resp["state_header"] = sh
    except Exception as error:                               # noqa: BLE001
        print(f"[state_header] 跳过: {type(error).__name__}: {error}", file=sys.stderr)
    return state_resp


