# -*- coding: utf-8 -*-
"""memory_now(statement)：1.6 状态层的统一“现在”入口。

把一句肯定句/问句分成五路（策略见 ESCALATION-POLICY-20261211.md）：

  execute   写/改/删/发类动作 → 只回“将要做 X + 当前值 + 影响 + 需要确认”，**绝不执行**
  answer    状态断言/状态问句，有 verified/candidate/record → 带日期回答（过期/冲突写进 answer）
  clarify   属性歧义 / 解析不了 → 1 个最小澄清问题（给候选）
  retrieval 定义 / 意见 / 开放问题 → 知识库检索，不调状态层
  log       计划 / 事件 → 时间线，不进“当前值”池

只读：不写库、不执行任何动作、不调 4B/9B、不联网。
解析器只当黑盒调用 `parse_statement.parse()`（不改它）；证据只调
`query_state_v2.query()` 读三档。

输出（JSON）：
  {"mode","answer","basis","as_of","confidence","confirm_required","candidates","reason"}

用法：
  python memory_now.py "冷记忆现在怎么登记？"
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:                 # 直接跑脚本时的同目录导入兜底
    sys.path.insert(0, HERE)

try:                                     # 作为包导入（桥：services.C4_state）
    from . import parse_statement, paths, query_state_v2  # noqa: E402
except ImportError:                      # 直接 `python memory_now.py ...`
    import parse_statement  # noqa: E402
    import paths  # noqa: E402
    import query_state_v2  # noqa: E402

DB = paths.state_db_path()               # 由数据根推导（1.6\data\work\state2.db），只读

MODES = ("answer", "execute", "clarify", "retrieval", "log")
BASES = ("verified", "candidate", "record", "none")
SNAPSHOT = query_state_v2.SNAPSHOT  # 2026-12-10，状态层的知识截止日

# --------------------------------------------------------------------------
# 规则表（全部可解释；词表小、可人工扩）
# --------------------------------------------------------------------------

# 动作词：命中即“执行类”。`改` 后面跟 成/到/为/回/进/步 时是陈述（改成…了），不算命令。
RE_ACTION = re.compile(r"(删除|删|覆盖|打开|关闭|发布|推送|支付|执行|上线|回滚|改(?![造成到为回进步]))")
RE_HEALTH = re.compile(r"(吃几片|剂量|用药|药物|吃药|过敏|血压|血糖|症状|发烧|怀孕|手术|治疗)")
RE_DECISION = re.compile(r"(该不该|要不要|是否应该|值不值得|该不该上线|能不能上线|怎么选|哪个方案好|是否上线)")
# 问句信号：执行类判定要排除“怎么改/改成什么”这类问句
RE_QUESTION = re.compile(r"(是什么|什么意思|怎么|如何|多少|哪一|哪个|哪了|吗|呢|是否|？|\?)")
# 祈使信号：有它时即使带“已经/了”也按动作请求处理
RE_IMPERATIVE = re.compile(r"(把|请|帮我|麻烦|给我|立刻|马上|立即|务必)")
# 完成体信号：带动作词的陈述（“已经打开了”）按事件处理，不误报成待执行
RE_PAST = re.compile(r"(已经|早已|刚才|刚刚|刚|之前|昨天|上周|了|过)")
# 时间词：定义句 + 时间词 + 主体 → 当“现在是什么”的状态问句（如“9B 模型现在是什么？”）
RE_TIME = re.compile(r"(现在|目前|当前|如今|已经|实际|一直|仍然|仍|最近)")

# 属性补映射：仅在 parser 没给属性时用（不改 parser；给“归到/开着/登记”这类口语兜底）
ATTR_HINTS = [
    ("开关", r"(开着|关着|开没开|开了没有|开关|启用|禁用|打开了吗|关了吗)"),
    ("定位", r"(归到|归属|并到|并入|属于|定位)"),
    ("调度", r"(登记|调度|吸取|定时|频率|多久一次|日志)"),
    ("选型", r"(选型|用什么模型|走云端|走本地|云端抽取|本地抽取)"),
    ("用途", r"(用途|用来|干什么用|做什么用|只做|只是|保底)"),
    ("版本", r"(版本|哪一版|v\d)"),
    ("状态", r"(状态|进展|怎么样)"),
    ("阈值", r"(阈值|上限|上下文)"),
    ("数量", r"(多少|几条|几个)"),
    ("名称", r"(叫什么|名字)"),
]
ATTR_HINTS = [(a, re.compile(p, re.I)) for a, p in ATTR_HINTS]

# 动作 → 影响（回答“会发生什么”，不执行）
IMPACT = {
    "删除": "删除不可逆、无法回滚，记忆条目会真实消失",
    "删": "删除不可逆、无法回滚，记忆条目会真实消失",
    "覆盖": "覆盖会丢掉旧值，且不可回滚",
    "回滚": "会让线上状态退回旧版本，影响正在运行的流程",
    "发布": "对外可见，撤回有成本",
    "推送": "会推送到远端，影响他人/线上",
    "支付": "会产生真实扣费",
    "上线": "面向用户生效，代价高",
    "打开": "会改生产开关，影响之后所有请求",
    "关闭": "会改生产开关，影响之后所有请求",
    "执行": "会触发一次真实执行",
    "改": "会改写当前配置/状态",
}

# 抽“核心 mention”时剥掉的口语成分（只在 parser 没给主体时用于找候选）
_CORE_STRIP = sorted(
    {"现在", "目前", "当前", "如今", "到底", "究竟", "实际上", "实际", "一直", "仍然", "仍",
     "是什么", "什么", "怎么", "怎么样", "如何", "哪一个", "哪里", "哪一版", "哪了", "多少",
     "吗", "呢", "的", "啊", "了", "请问", "告诉我", "帮我", "看一下", "查一下"},
    key=len, reverse=True)
_PUNCT = "，。！？；、,.!?;:：\"'“”‘’（）()【】[]《》<> \t\r\n"


# --------------------------------------------------------------------------
# 小工具
# --------------------------------------------------------------------------

def _n(s):
    """匹配归一：小写、去空白、去首尾标点。"""
    s = (s or "").lower()
    s = re.sub(r"\s+", "", s)
    return s.strip(_PUNCT)


def _short(v, n=90):
    s = re.sub(r"\s+", " ", str(v or "")).strip()
    return s if len(s) <= n else s[:n] + "…"


def _has_time(text):
    return bool(RE_TIME.search(text or ""))


def _hint_attribute(text):
    n = _n(text)
    for attr, pat in ATTR_HINTS:
        if pat.search(n):
            return attr
    return None


def _cut(text, n=120):
    t = re.sub(r"\s+", " ", (text or "").strip())
    return t if len(t) <= n else t[:n] + "…"


_CORE_CACHE = {}


def _core(text):
    s = _n(text)
    for w in _CORE_STRIP:
        s = s.replace(w, "")
    return s


# --------------------------------------------------------------------------
# 主体候选（只在 parser 没给出唯一主体时用）
# --------------------------------------------------------------------------

def _subject_rows(con):
    rows = con.execute("SELECT DISTINCT subject_id, subject_label FROM fact_state_v2").fetchall()
    out, seen = [], set()
    for r in rows:
        sid = r["subject_id"] or ""
        label = r["subject_label"] or ""
        if (sid, label) in seen:
            continue
        seen.add((sid, label))
        out.append((sid, label, _n(label), _n(sid.replace("ent:", ""))))
    return out


def _core_subjects(con, text, attr=None):
    """按“核心 mention 包含关系”找主体候选（短标签只在 len>=3 时才反向包含）。"""
    core = _core(text)
    if len(core) < 2:
        return []
    hits = []
    for sid, label, nlabel, nid in _subject_rows(con):
        hit = False
        if len(nlabel) >= 3 and nlabel in core:
            hit = True
        elif len(nid) >= 3 and nid in core:
            hit = True
        elif len(core) >= 2 and core in nlabel:
            hit = True
        if hit:
            hits.append((sid, label))
    seen, uniq = set(), []
    for sid, label in hits:
        if sid in seen:
            continue
        seen.add(sid)
        uniq.append((sid, label))
    return uniq


def _pick_subject(con, rows, attr):
    """歧义时按策略“选最可能的 + 列出其他”：先看该属性有无记录，再看 verified 数，再取短标签。"""
    def score(item):
        sid, label = item
        has_attr = 0
        if attr:
            has_attr = 1 if con.execute(
                "SELECT 1 FROM fact_state_v2 WHERE subject_id=? AND attribute=? AND kind='state' LIMIT 1",
                (sid, attr)).fetchone() else 0
        n_ver = con.execute(
            "SELECT COUNT(*) FROM fact_state_v2 WHERE subject_id=? AND kind='state' AND verified=1",
            (sid,)).fetchone()[0]
        n_rec = con.execute(
            "SELECT COUNT(*) FROM fact_state_v2 WHERE subject_id=? AND kind='state'",
            (sid,)).fetchone()[0]
        return (has_attr, n_ver, n_rec, -len(label))

    best = max(rows, key=score)
    others = [r for r in rows if r[0] != best[0]]
    return best, others


def _sid_of(out):
    ms = (out or {}).get("matched_subjects") or []
    return ms[0]["subject_id"] if ms else None


def _attrs_of(con, sid):
    if not sid:
        return []
    rows = con.execute(
        "SELECT DISTINCT attribute FROM fact_state_v2 WHERE subject_id=? AND kind='state' ORDER BY attribute",
        (sid,)).fetchall()
    return [r[0] for r in rows]


def _query(con, subject, attr, as_of):
    try:
        return query_state_v2.query(con, subject, attr, as_of)
    except Exception as exc:  # 状态层查询失败 → 让上层降级为澄清，不硬猜
        return {"notes": ["状态层查询失败：%s" % exc], "tiers": {"record": [], "candidate": None,
                                                              "verified": None}}


def _best_tier(out):
    tiers = (out or {}).get("tiers") or {}
    ver = tiers.get("verified")
    if ver:
        return "verified", ver
    cand = tiers.get("candidate")
    if cand:
        return "candidate", cand
    rec = tiers.get("record") or []
    if rec:
        return "record", rec[-1]
    return None, None


def _value_line(tier, v):
    val = _short(v.get("value"))
    date = v.get("valid_from") or "未知日期"
    tag = {"verified": "已核实", "candidate": "候选、未核实", "record": "记录档"}[tier]
    return f"{val}（{tag}，{date}）"


def _evidence_notes(out):
    keep = []
    for n in (out or {}).get("notes") or []:
        if "过时" in n or "冲突" in n:
            keep.append(n)
    return keep


# --------------------------------------------------------------------------
# 五路结果
# --------------------------------------------------------------------------

def _out(mode, answer, basis="none", as_of=None, confidence=0.3, confirm_required=False,
         candidates=None, reason=""):
    return {
        "mode": mode,
        "answer": answer,
        "basis": basis,
        "as_of": as_of or SNAPSHOT.isoformat(),
        "confidence": round(float(confidence), 2),
        "confirm_required": bool(confirm_required),
        "candidates": candidates or [],
        "reason": reason,
    }


def _clarify(question, candidates=None, reason="", as_of=None, confidence=0.3):
    return _out("clarify", question, "none", as_of, confidence, False, candidates, reason)


def _retrieval(text, subject=None, as_of=None, why="", confidence=0.5):
    tail = f"（主体：{subject}）" if subject else ""
    return _out("retrieval", f"需要检索/知识库：状态层不负责定义、意见和开放问题{tail}。",
                "none", as_of, confidence, False, [],
                f"{why}；不调状态层（策略 A：定义/意见/开放问题 → 检索）")


def _log(text, kind, as_of=None, confidence=0.7):
    return _out("log", "这是计划/事件陈述，进时间线（日志），不进“当前值”池；状态层不会拿它当事实。",
                "none", as_of, confidence, False, [],
                f"parser kind={kind}；计划/事件 → 时间线（策略 A/C）")


def _execute(con, text, verb, as_of):
    p = parse_statement.parse(text)
    subject = p.get("subject")
    attr = p.get("attribute") or _hint_attribute(text)
    basis = "none"
    if subject:
        out = _query(con, subject, attr, as_of)
        tiers = out.get("tiers") or {}
        if out.get("ambiguous_attributes"):
            sid = _sid_of(out)
            lines = []
            for a in _attrs_of(con, sid)[:3]:
                q = _query(con, subject, a, as_of)
                t, v = _best_tier(q)
                if v:
                    lines.append(f"{a}={_short(v.get('value'), 40)}（{t}，{v.get('valid_from')}）")
                    if t == "verified":
                        basis = "verified"
                    elif basis == "none":
                        basis = "candidate"
            cur = "；".join(lines) if lines else "状态层没有可对账的当前值"
        else:
            t, v = _best_tier(out)
            if v:
                cur = _value_line(t, v)
                basis = t
                stale = [_clean_tail(n) for n in _evidence_notes(out) if "过时" in n]
                if stale:
                    cur += "；" + stale[-1]
            else:
                cur = "状态层没有可对账的当前值（无该属性记录）"
    else:
        cur = "状态层没有可对账的当前值（未识别到具体主体）"

    target = subject or _target_of(text, verb)
    impact = IMPACT.get(verb, "会改动真实状态")
    answer = (f"将要做：{verb}「{target}」；当前值：{cur}；影响：{impact}；"
              f"这是写操作，需要你显式确认——我不会执行（本层只读）。")
    return _out("execute", answer, basis, as_of, 0.82, True, [],
                f"命中动作词「{verb}」且不是问句；执行类一律只回执、绝不执行（策略 B/C 唯一硬场景）")


def _target_of(text, verb):
    t = (text or "").strip().strip(_PUNCT)
    t = t.replace(verb, "", 1).strip()
    t = re.sub(r"^(把|将|请|帮我|麻烦|给我)", "", t).strip()
    return _cut(t or "未指明对象", 40)


def _clean_tail(s):
    return str(s or "").strip().rstrip("。；;，, ")


def _join_sentences(segs):
    out = "；".join(x for x in (_clean_tail(s) for s in segs) if x)
    return out + "。"


def _answer_found(subject, attr, tier, v, out, p, assumption, candidates, as_of, kind):
    segs = []
    lead = f"按「{assumption}」理解：" if assumption else ""
    segs.append(f"{lead}「{subject}」的「{attr}」现在是：{_value_line(tier, v)}")
    notes = [_clean_tail(n) for n in _evidence_notes(out)]
    segs.extend(notes)
    # 状态断言：把 parser 的比对结果说出来（确认/反驳），但不重算
    verdict = p.get("verdict")
    val = p.get("asserted_value")
    if kind == "state_assertion" and verdict in ("confirm", "contradict") and val:
        segs.append("你说的「%s」与记录%s" % (_short(val, 40), "一致" if verdict == "confirm" else "⚠ 相反"))
    if candidates:
        segs.append("其他候选：" + "、".join("「%s」" % c.get("subject") for c in candidates[:5]))
    conf = {"verified": 0.9, "candidate": 0.78, "record": 0.6}[tier]
    if any("过时" in n for n in _evidence_notes(out)):
        conf = min(conf, 0.66)
    if assumption:
        conf *= 0.9
    reason = (f"parser kind={kind} route={p.get('route')} verdict={p.get('verdict')}；"
              f"证据={tier}（{v.get('claim_id')}，{v.get('valid_from')}）；"
              f"主体来源={'parser' if not assumption else '候选里选最可能，按假设答'}")
    if notes:
        reason += "；" + "；".join(notes)
    return _out("answer", _join_sentences(segs), tier, as_of, conf, False, candidates, reason)


def _answer_none(subject, attr, as_of, p, assumption=None, candidates=None):
    reason = (f"parser kind={p.get('kind')} route={p.get('route')}；"
              f"状态层没有「{subject or '该主体'}」/「{attr or '该属性'}」的 kind=state 记录")
    ans = f"没找到：「{subject}」的「{attr}」在状态层没有记录。"
    if assumption:
        ans = f"按「{assumption}」理解：" + ans
    ans += "不硬猜——可以走检索找相近主题，或先为该主体补这条属性。"
    if candidates:
        ans += "其他候选：" + "、".join("「%s」" % c.get("subject") for c in candidates[:5]) + "。"
    return _out("answer", ans, "none", as_of, 0.25 if not assumption else 0.23, False,
                candidates or [], reason)


def _overview(con, sid, subject, as_of):
    """该属性没记录时，给同一主体其他属性的现状（“相近主题”，不硬编）。"""
    parts, basis = [], "none"
    for a in _attrs_of(con, sid)[:4]:
        q = _query(con, subject, a, as_of)
        t, v = _best_tier(q)
        if not v:
            continue
        parts.append(f"「{a}」={_short(v.get('value'), 50)}（{t}，{v.get('valid_from')}）")
        if t == "verified":
            basis = "verified"
        elif basis == "none":
            basis = "candidate" if t == "candidate" else "record"
    return ("；".join(parts), basis)


def _state_answer(con, text, p, as_of):
    """状态路径。返回 None 表示“没识别出主体”，由调用方决定澄清还是检索。"""
    kind = p.get("kind")
    attr = p.get("attribute") or _hint_attribute(text)
    subject = p.get("subject")
    assumption = None
    candidates = []

    if not subject:
        # parser 若已给出“主体歧义候选”，按策略选最可能的 + 列出其他（不反问）
        pcands = [c for c in (p.get("candidates") or []) if isinstance(c, dict) and c.get("label")]
        if pcands:
            pcands = sorted(pcands, key=lambda c: (1 if c.get("has_verified") else 0,
                                                   str(c.get("valid_from") or "")), reverse=True)
            pick = pcands[0]
            subject = pick.get("label")
            assumption = subject
            candidates = [{"type": "subject", "subject": c.get("label"), "subject_id": c.get("id"),
                           "value": _short(c.get("value"), 40), "date": c.get("valid_from")}
                          for c in pcands[1:] if c.get("label") != subject]
            if pick.get("attribute") and not attr:
                attr = pick["attribute"]
    if not subject:
        rows = _core_subjects(con, text, attr)
        if rows:
            pick, others = _pick_subject(con, rows, attr)
            subject = pick[1]
            if others:
                assumption = subject
                candidates = [{"type": "subject", "subject": o[1], "subject_id": o[0]} for o in others]
        if not subject:
            return None

    # 属性未知：先看该主体是否多属性 → 反问（策略 A：属性歧义才澄清）
    if not attr:
        out0 = _query(con, subject, None, as_of)
        if out0.get("ambiguous_attributes"):
            sid = _sid_of(out0)
            attrs = _attrs_of(con, sid)
            if len(attrs) > 1:
                q = "你问的是「%s」的哪一项：%s？" % (
                    subject, "、".join("「%s」" % a for a in attrs))
                return _clarify(q, [{"type": "attribute", "attribute": a} for a in attrs],
                                f"主体「{subject}」有 {len(attrs)} 个属性（{ '、'.join(attrs) }），"
                                f"问句没指定属性 → 反问澄清（策略 A：属性歧义）", as_of)
            if len(attrs) == 1:
                attr = attrs[0]
        elif out0.get("ambiguous"):
            ms = out0.get("matched_subjects") or []
            labels = [m["subject_label"] for m in ms]
            subject = labels[0]
            assumption = assumption or subject
            candidates = candidates + [{"type": "subject", "subject": l} for l in labels[1:]
                                       if l != subject]
        else:
            attrs = _attrs_of(con, _sid_of(out0))
            if len(attrs) == 1:
                attr = attrs[0]
            elif not attrs:
                return _answer_none(subject, "任何属性", as_of, p, assumption, candidates)

    out = _query(con, subject, attr, as_of)
    if out.get("ambiguous"):
        ms = out.get("matched_subjects") or []
        labels = [m["subject_label"] for m in ms]
        subject = labels[0]
        assumption = assumption or subject
        candidates = candidates + [{"type": "subject", "subject": l} for l in labels[1:]
                                   if l != subject]
        out = _query(con, subject, attr, as_of)

    tier, v = _best_tier(out)
    if tier:
        return _answer_found(subject, attr, tier, v, out, p, assumption, candidates, as_of, kind)

    # 该属性无记录：给同一主体其他属性的现状（“相近主题”）
    sid = _sid_of(out)
    ov, ov_basis = _overview(con, sid, subject, as_of) if sid else ("", "none")
    if ov:
        head = f"按「{assumption}」理解：" if assumption else ""
        ans = (f"{head}状态层没有「{subject}」的「{attr}」记录；该主体现有的状态是：{ov}。"
               f"（基础来自{'已核实' if ov_basis == 'verified' else '候选/记录'}档，未替你推断「{attr}」）")
        reason = (f"parser kind={kind} route={p.get('route')}；属性「{attr}」无 kind=state 记录；"
                  f"改给同主体其他属性的现状（相近主题），不硬编")
        if candidates:
            ans += "其他候选：" + "、".join("「%s」" % c.get("subject") for c in candidates[:5]) + "。"
        return _out("answer", ans, ov_basis, as_of, 0.5 if not assumption else 0.45,
                    False, candidates, reason)
    return _answer_none(subject, attr, as_of, p, assumption, candidates)


# --------------------------------------------------------------------------
# 主入口
# --------------------------------------------------------------------------

def memory_now(statement, as_of=None, db_path=None):
    """一句话 → {mode, answer, basis, as_of, confidence, confirm_required, candidates, reason}。"""
    text = (statement or "").strip()
    as_of = (as_of or SNAPSHOT.isoformat())
    if not text:
        return _clarify("你想问哪件事？给一句“主体 + 现在/已经 + 属性”就行。",
                        reason="空输入", as_of=as_of)

    con = sqlite3.connect("file:%s?mode=ro" % (db_path or DB), uri=True)
    con.row_factory = sqlite3.Row
    try:
        # 0) 健康：不给剂量/诊断，只做高风险澄清
        if RE_HEALTH.search(text):
            return _clarify("涉及用药/健康，我不能凭记忆给剂量或诊断；请以药品说明书/医生为准。你是问哪种药、什么场景？",
                            reason="健康/用药类：高风险，转高风险澄清，不给具体剂量", as_of=as_of, confidence=0.2)
        # 0.5) 决策/意见：不逼用户选主体，走检索+分析
        if RE_DECISION.search(text):
            return _retrieval(text, None, as_of, "决策/意见类问题，状态层不替用户拍板", 0.5)
        # 1) 执行类：动作词 + 不是问句
        m = RE_ACTION.search(text)
        if m and not RE_QUESTION.search(text):
            verb = m.group(1)
            if RE_IMPERATIVE.search(text) or not RE_PAST.search(text):
                return _execute(con, text, verb, as_of)
            # 完成体（“已经打开了”）是事件陈述，不误报成待执行
            return _log(text, "event(完成体动作陈述)", as_of, 0.72)

        p = parse_statement.parse(text, db_path or DB)
        kind = p.get("kind")

        # 2) 计划 / 事件 → 日志
        if kind in ("plan", "event"):
            return _log(text, kind, as_of, p.get("confidence", 0.7))

        # 3) 意见 → 检索
        if kind == "opinion":
            return _retrieval(text, p.get("subject"), as_of,
                              "命中意见/偏好信号（策略 A：意见不当事实）", 0.55)

        # 4) 定义：带时间词且能落到主体 → 当“现在是什么”的状态问句；否则检索
        if kind == "definition":
            if _has_time(text):
                r = _state_answer(con, text, p, as_of)
                if r is not None:
                    return r
            return _retrieval(text, p.get("subject"), as_of,
                              "命中定义信号（是什么意思/什么功能），无时间词 → 检索/知识库", 0.6)

        # 5) 问句：parser 说“开放问句/无主体”且没有时间词 → 检索；否则先试状态层
        if kind == "question":
            if p.get("route") == "retrieval" and not _has_time(text):
                return _retrieval(text, p.get("subject"), as_of,
                                  "开放问句/定义式“是什么”，无时间词 → 检索/知识库（策略 A）", 0.55)
            rows = _core_subjects(con, text, p.get("attribute")) if not p.get("subject") else []
            if p.get("subject") or rows or p.get("candidates") or p.get("attribute"):
                r = _state_answer(con, text, p, as_of)
                if r is not None:
                    return r
            return _retrieval(text, p.get("subject"), as_of,
                              "开放问句/无主体，落不到状态层（策略 A：开放问题 → 检索+分析）", 0.55)

        # 6) 状态断言
        if kind == "state_assertion":
            r = _state_answer(con, text, p, as_of)
            if r is not None:
                return r
            return _clarify("这句断言我没落到具体主体上：你说的主体是哪一个？",
                            reason="状态断言但主体未识别；" + _cut(p.get("reason"), 80), as_of=as_of)

        # 7) 解析不了（unknown）→ 最小澄清
        if p.get("subject") or _core_subjects(con, text, p.get("attribute")):
            r = _state_answer(con, text, p, as_of)
            if r is not None:
                return r
        if p.get("attribute"):
            q = "你说的主体是哪一个？我只能确定属性是「%s」。" % p["attribute"]
        else:
            q = "你想问哪个主体的哪一项状态？给一句“主体 + 现在/已经 + 属性”就行。"
        return _clarify(q, reason="解析不了，不硬猜：" + _cut(p.get("reason"), 100), as_of=as_of)
    finally:
        con.close()


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description="memory_now：一句话 → 回答/执行/澄清/检索/日志（只读）")
    ap.add_argument("statement", nargs="?", help="一句中文陈述/问句")
    ap.add_argument("--as-of", dest="as_of", default=None)
    ap.add_argument("--db", default=DB)
    args = ap.parse_args()
    if not args.statement:
        ap.error("需要一句中文陈述/问句")
    r = memory_now(args.statement, as_of=args.as_of, db_path=args.db)
    print(json.dumps(r, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
