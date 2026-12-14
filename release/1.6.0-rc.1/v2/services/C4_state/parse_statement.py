# -*- coding: utf-8 -*-
"""陈述句 → claim 候选 + 分流（v1 最小实现：规则 / 字符串匹配）。

边界：
- 只做“这句话在断言什么”的粗分类，不做语义推理；
- 状态断言必须同时具备：断言句式 + 可解析主体 + 可映射属性，缺一 → ask，不硬猜；
- 判断状态是否成立时只调 query_state_v2.query() 读证据，不写库、不调 4B/9B、不联网。

输出（JSON，stdout）：
  {"kind","subject","attribute","asserted_value","route","verdict","confidence","reason"}
  主体歧义时额外带
  "candidates": [{"id","label","attribute","has_verified","value","valid_from"}]（最多 5 个）

v2（2026-12-11）修两个已知风险，公开契约不变：
  1. 长值/否定语境不再子串 confirm：证据值 > 30 字或含否定/限定词时，只认“头部一致”；
     否则 verdict=unknown（短值精确撞上否定对象才 contradict），reason 写“需人工核”。
  2. 主体歧义不再用 verified 唯一化：多主体且无精确/别名命中 → verdict=ambiguous、
     route=state、candidates=[...]，由 memory_now 决定“答+假设”还是“反问”。

用法：
  python parse_statement.py "现在走云端抽取了"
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
    from . import paths, query_state_v2  # noqa: E402
except ImportError:                      # 直接 `python parse_statement.py ...`
    import paths  # noqa: E402
    import query_state_v2  # noqa: E402
DB = paths.state_db_path()               # 由数据根推导（1.6\data\work\state2.db），只读

# --------------------------------------------------------------------------
# 词表 / 正则（全部可解释；后续应换成 mention 表 + 人工确认）
# --------------------------------------------------------------------------

# 额外 mention 种子（DB label 之外的口语写法；只是“找主体”的入口，不是全局词表）
HINT_MENTIONS = ("4b/9b", "4B/9B", "冷记忆", "云端抽取", "routes_enabled")

# 句式信号；顺序即优先级
# 注：光秃秃的「是什么」不算定义信号（它是问“当前值是什么”），归问句；
#     定义信号要求 意思/含义/功能/用途/定义/指什么 这类词。
RE_DEF = [r"什么意思", r"啥意思", r"什么功能", r"什么含义", r"是什么东西", r"什么用途",
          r"定义", r"含义", r"指的是", r"指什么", r"干嘛的", r"干什么用"]
RE_OPINION = [r"我觉得", r"我感觉", r"个人觉得", r"好像", r"感觉", r"不太行", r"说人话", r"人话", r"估计", r"不太", r"有点", r"还行", r"受不了", r"不喜欢"]
RE_QUESTION = [r"什么", r"啥", r"哪一版", r"哪个", r"多少", r"有没有", r"开没开", r"开了没有", r"是不是", r"是否", r"怎么", r"为什么", r"欠缺", r"缺什么", r"几[个条项]"]
RE_PLAN = [r"打算", r"准备", r"计划", r"拟", r"要做", r"要加", r"要上", r"要做成", r"接下来", r"下一步", r"先不", r"先", r"预演", r"并行", r"做优化", r"补", r"跟进", r"继续", r"将"]
RE_EVENT = [r"刚", r"刚才", r"重启", r"告一段落", r"完成", r"测试过", r"跑过", r"在做", r"在跑", r"开始了", r"结束了", r"试了", r"跑完", r"改完", r"上线了"]
RE_STATE = [r"现在", r"目前", r"当前", r"已经", r"实际", r"一直", r"并进", r"并入", r"改成", r"换成", r"改到", r"只做", r"只是", r"不再", r"仍然", r"仍是", r"由", r"走", r"确实是", r"真的是", r"始终", r"从来"]

# 属性关键词映射（顺序即优先级；先判确定性高的）
ATTR_RULES = [
    ("开关", [r"(?<![a-z0-9])(true|false)(?![a-z0-9])", r"enabled", r"开关", r"开了没有", r"开没开", r"有没有开", r"打开", r"关着", r"默认开", r"默认关", r"禁用", r"启用", r"关闭"]),
    ("用途", [r"用途", r"用来", r"只是", r"只做", r"工具", r"保底", r"做什么用", r"干什么"]),
    ("调度", [r"调度", r"登记", r"日志", r"吸取", r"定时", r"每次", r"频率", r"watcher", r"自动", r"多久"]),
    ("定位", [r"定位", r"归属", r"并进", r"并入", r"属于", r"性质", r"角色"]),
    ("版本", [r"版本", r"哪一版", r"v\d", r"迭代"]),
    ("选型", [r"选型", r"模型", r"云端", r"本地", r"引擎", r"提炼", r"抽取方式"]),
    ("状态", [r"状态", r"进展", r"情况", r"怎么样"]),
    ("数量", [r"多少", r"几条", r"几个", r"数量"]),
    ("阈值", [r"阈值", r"上限", r"上下文"]),
    ("实现", [r"实现", r"落地", r"怎么做到"]),
    ("名称", [r"叫什么", r"名字"]),
]

COMPILED = {
    "definition": [re.compile(p, re.I) for p in RE_DEF],
    "opinion": [re.compile(p, re.I) for p in RE_OPINION],
    "question": [re.compile(p, re.I) for p in RE_QUESTION],
    "plan": [re.compile(p, re.I) for p in RE_PLAN],
    "event": [re.compile(p, re.I) for p in RE_EVENT],
    "state": [re.compile(p, re.I) for p in RE_STATE],
}
ATTR_COMPILED = [(a, [re.compile(p, re.I) for p in ps]) for a, ps in ATTR_RULES]

TIME_RE = re.compile(r"(现在|目前|当前|如今|已经|已|实际|一直|仍然|仍|其实|确实|真的|始终|从来|最近)")
VERB_ORDER = ("并进", "并入", "改成", "换成", "改到", "变成", "只是", "走", "由", "用", "是")
PARTICLES = "了的呢啊吧呀哈嘛"
PUNCT = "，。！？；、,.!?;:：\"'“”‘’（）()【】[]《》<> \t\r\n"
STOP_CHARS = set("了的是在由只做都也就还又很我你他它这个那个一下和与及或而且但呢啊吧呀")

# --------------------------------------------------------------------------
# 长值 / 否定语境的保护（v2 修风险 1）
# 证据值长度 > LONG_VALUE_CHARS，或含 NEG_TOKENS 任一词 → 不再用子串/片段确认，
# 只承认“头部一致”（见 _head_match）；防止“仅作保底 / 测试禁用…”这类
# 否定或限定语境被当成肯定证据（实测反例：`索引层现在走本地 4B 了`）。
# --------------------------------------------------------------------------
LONG_VALUE_CHARS = 30
NEG_TOKENS = ("不", "禁用", "仅", "保底", "非", "禁止")
NEG_SCOPE_RE = re.compile(r"(?:禁用|禁止|不再|不出现|关掉|关闭|非|不)([^\s，。；、：:（）()\[\]]{1,12})")
VALUE_BREAKS = "（(：:，,；;、！!？?。 \t\r\n"
# 头部匹配时允许出现在断言值前面的“连接/语气字”（如「由 DSH 登记」）
LEAD_WORDS = ("由", "已", "是", "为", "走", "用", "了", "在", "就", "目前", "现在", "其实")
# 口语别名种子：某个说法明确指哪个主体（人工确认；取代原来“按 verified 反推”）
SUBJECT_ALIAS_SEED = {"冷记忆": "ent:冷记忆记录"}


# --------------------------------------------------------------------------
# 文本工具
# --------------------------------------------------------------------------

def nkey(s):
    """匹配用归一：小写、去空白、去标点。"""
    s = (s or "").lower()
    s = re.sub(r"\s+", "", s)
    return s.strip(PUNCT)


def ncomp(s):
    """值比较用归一：小写、去空白、去 markdown 记号，保留标点作分块。"""
    s = (s or "").lower()
    s = re.sub(r"[`*_~>#]", "", s)
    s = re.sub(r"\s+", "", s)
    return s


def _hits(patterns, text):
    return [p.pattern for p in patterns if p.search(text)]


def _lcs_len(a, b):
    if not a or not b:
        return 0
    best = 0
    prev = [0] * (len(b) + 1)
    for i in range(1, len(a) + 1):
        cur = [0] * (len(b) + 1)
        for j in range(1, len(b) + 1):
            if a[i - 1] == b[j - 1]:
                cur[j] = prev[j - 1] + 1
                if cur[j] > best:
                    best = cur[j]
        prev = cur
    return best


def _chunks(value):
    s = ncomp(value)
    s = "".join(ch for ch in s if ch not in STOP_CHARS)
    s = re.sub(r"[，,。；;、！!？?：:()\[\]【】\"/\\…—\-]+", "|", s)
    return [p for p in s.split("|") if len(p) >= 2]


TRUE_VALS = {"true", "开", "是", "有", "启用", "打开", "默认开"}
FALSE_VALS = {"false", "关", "否", "没有", "禁用", "关闭", "默认关"}


def _long_or_negated(actual):
    """证据值是否“长值 / 否定语境” → (bool, 命中的否定/限定词)。"""
    n = ncomp(actual)
    hits = [t for t in NEG_TOKENS if t in n]
    return (len(n) > LONG_VALUE_CHARS or bool(hits)), hits


def _head_token(s):
    """值的头部 token：按标点切第一段（≥2 字），并去掉开头的连接字。"""
    t = ncomp(s)
    for ch in VALUE_BREAKS:
        t = t.replace(ch, "|")
    for part in t.split("|"):
        if len(part) >= 2:
            return _strip_lead(part)
    return ""


def _strip_lead(s):
    """去掉值开头的连接/语气字（「由 DSH 登记」→「dsh登记」）。"""
    changed = True
    while changed:
        changed = False
        for w in LEAD_WORDS:
            if s.startswith(w) and len(s) > len(w):
                s = s[len(w):]
                changed = True
    return s


def _head_match(asserted, actual):
    """断言值与证据值是否“头部一致”（长值/否定语境下唯一允许的 confirm 路径）。

    两条路：① 去掉「由/已/是/为/走/用…」这类连接字后，证据值以断言值开头；
    ② 两边头部 token 相同、或一个是另一个的前缀（「云端抽取」vs「云端（…」）。
    只认值的最前段——值后半段的括号/分号里哪怕字面相同也不算数。
    """
    a, b = ncomp(asserted), ncomp(actual)
    if len(a) < 2 or len(b) < 2:
        return False
    if b.startswith(a) or _strip_lead(b).startswith(a):
        return True
    at, bt = _head_token(a), _head_token(b)
    if len(at) >= 2 and len(bt) >= 2 and (at == bt or at.startswith(bt) or bt.startswith(at)):
        return True
    return False


def _negated_terms(actual):
    """证据值里“否定词 + 对象”的片段（只在短值精确撞上对象时用于判 contradict）。"""
    return [m.group(1) for m in NEG_SCOPE_RE.finditer(ncomp(actual))]


def compare_value(asserted, actual):
    """断言值与证据值比较 → (verdict, confidence, detail)。保守：宁 unknown 不误 confirm。

    v2：证据值长（>30 字）或含否定/限定词时，子串与片段命中一律不作数，
    只认完全相等或头部一致；短值精确撞上“否定对象”才判 contradict。
    """
    a, b = ncomp(asserted), ncomp(actual)
    if not a:
        return "unknown", 0.2, "断言值为空"
    if a == b:
        return "confirm", 0.95, "值完全一致"
    if a in TRUE_VALS and b in FALSE_VALS:
        return "contradict", 0.8, "布尔值相反"
    if a in FALSE_VALS and b in TRUE_VALS:
        return "contradict", 0.8, "布尔值相反"
    guarded, neg_hits = _long_or_negated(actual)
    if guarded:
        if _head_match(asserted, actual):
            return "confirm", 0.8, "长值/否定语境，仅头部一致才确认"
        neg_terms = _negated_terms(actual)
        if len(a) <= 12 and any(a == t or (len(t) >= 3 and a in t) for t in neg_terms):
            return "contradict", 0.7, "短值与证据里的否定对象精确匹配"
        why = "长值" if len(b) > LONG_VALUE_CHARS else ""
        why = (why + "+否定/限定词" if why else "否定/限定语境") + "，子串不作数，需人工核"
        if neg_hits:
            why += "（命中：%s）" % "、".join(neg_hits[:3])
        return "unknown", 0.3, why
    if len(a) >= 2 and (a in b or b in a):
        return "confirm", 0.9, "值互为子串"
    chs = _chunks(asserted)
    if not chs:
        return "unknown", 0.2, "断言值无有效片段"
    matched = sum(1 for ch in chs if _lcs_len(ch, b) >= 2 and _lcs_len(ch, b) >= 0.5 * len(ch))
    ratio = matched / len(chs)
    if ratio >= 0.6:
        return "confirm", 0.85, f"{matched}/{len(chs)} 个值片段命中"
    if ratio > 0:
        return "unknown", 0.45, f"仅 {matched}/{len(chs)} 个值片段命中"
    return "unknown", 0.25, "值片段不在证据里"


def extract_value(text):
    """从断言句里抽 asserted_value：去时间词 → 去断言动词前缀 → 去句末语气词。"""
    s = text.strip().strip(PUNCT)
    s = TIME_RE.sub("", s)
    for v in VERB_ORDER:
        i = s.find(v)
        if i >= 0:
            s = s[i + len(v):]
            break
    s = s.strip().strip(PUNCT)
    while s and s[-1] in PARTICLES:
        s = s[:-1]
    return s.strip()


# --------------------------------------------------------------------------
# 主体 / 属性解析
# --------------------------------------------------------------------------

def _connect(db_path):
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


class SubjectResolver:
    """主体解析：DB label/id 最长匹配 + 少量口语 mention 种子 + 人工别名 seed。

    唯一化只用「该属性有 state 记录」和「精确 label/id」；不用 verified 反推
    （v2 修风险 2：verified 错会级联，多主体时宁可 ambiguous）。
    """

    def __init__(self, con):
        self.con = con
        self.subjects = []  # (sid, label, nkey_label, nkey_id)
        self.canon = {}     # sid -> 规范显示用 label
        for r in con.execute("SELECT DISTINCT subject_id, subject_label FROM fact_state_v2"):
            sid, label = r["subject_id"], r["subject_label"] or ""
            self.subjects.append((sid, label, nkey(label), nkey((sid or "").replace("ent:", ""))))
            plain = nkey((sid or "").replace("ent:", ""))
            cur = self.canon.get(sid)
            if cur is None or (nkey(label) == plain and nkey(cur) != plain):
                self.canon[sid] = label
        self.mentions = set(k for k in HINT_MENTIONS)
        for r in con.execute("SELECT DISTINCT subject_label FROM fact_state_v2"):
            k = nkey(r["subject_label"])
            if len(k) >= 2:
                self.mentions.add(k)
        self._attr_cache = {}

    def _has_state_attr(self, sid, attr):
        key = (sid, attr)
        if key not in self._attr_cache:
            row = self.con.execute(
                "SELECT 1 FROM fact_state_v2 WHERE subject_id=? AND attribute=? AND kind='state' LIMIT 1",
                (sid, attr)).fetchone()
            self._attr_cache[key] = bool(row)
        return self._attr_cache[key]

    def _candidates(self, mention, attr):
        rows = [s for s in self.subjects if mention in s[2] or mention in s[3]]
        # 同一 subject_id 可能有多条 label 行，按 sid 去重（优先 label 恰为 mention 的那行）
        rows.sort(key=lambda s: (s[2] != mention and s[3] != mention, len(s[1] or "")))
        seen, uniq = set(), []
        for s in rows:
            if s[0] in seen:
                continue
            seen.add(s[0])
            uniq.append(s)
        rows = uniq
        if attr:
            rows = [s for s in rows if self._has_state_attr(s[0], attr)]
        return rows

    def _alias_hit(self, mention, attr):
        """口语别名种子命中（人工确认的映射，不在运行时看 verified 猜）。"""
        sid = SUBJECT_ALIAS_SEED.get(mention)
        if not sid or not any(s[0] == sid for s in self.subjects):
            return None
        if attr and not self._has_state_attr(sid, attr):
            return None
        return {"id": sid, "label": self.canon.get(sid, sid.replace("ent:", "")),
                "mention": mention, "how": "口语别名（seed 表，人工确认）"}

    def _pick(self, rows, mention):
        """单候选或精确 label/id 命中才定主体；多候选不再用 verified 反推（v2 修风险 2）。"""
        if not rows:
            return None
        if len(rows) == 1:
            return rows[0]
        exact = [s for s in rows if s[2] == mention or s[3] == mention]
        if len({s[0] for s in exact}) == 1:
            return exact[0]
        return None

    def _candidates_out(self, rows, mention, attr, limit=5):
        """主体歧义的候选清单：label + 属性 + 该属性最好的一档证据（最多 5 个）。"""
        out = []
        for s in rows[:limit]:
            row = self.con.execute(
                "SELECT value, valid_from, verified FROM fact_state_v2 "
                "WHERE subject_id=? AND attribute=? AND kind='state' "
                "ORDER BY verified DESC, valid_from DESC LIMIT 1",
                (s[0], attr)).fetchone()
            out.append({
                "id": s[0],
                "label": self.canon.get(s[0], s[1]),
                "attribute": attr,
                "mention": mention,
                "has_verified": bool(row["verified"]) if row else False,
                "value": row["value"] if row else None,
                "valid_from": row["valid_from"] if row else None,
            })
        return out

    def resolve(self, text, attr):
        """→ (subject, problem, candidates)。多主体且无精确/别名命中时不硬选。

        candidates 非空即表示“主体歧义，交 memory_now 决定答+假设/反问”。
        """
        n = nkey(text)
        found = sorted({m for m in self.mentions if len(m) >= 2 and m in n}, key=len, reverse=True)
        kept = [m for m in found if not any(m != o and m in o for o in found)]  # 去掉被更长 mention 包含的
        # 主语优先：按 mention 在句中出现的先后，第一个能落到“主体+属性”的即为主体
        kept.sort(key=lambda m: (n.find(m), -len(m)))
        for m in kept[:8]:
            alias = self._alias_hit(m, attr)
            if alias:
                return alias, None, []
            rows = self._candidates(m, attr)
            pick = self._pick(rows, m)
            if pick:
                return ({"id": pick[0], "label": self.canon.get(pick[0], pick[1]), "mention": m,
                         "how": "mention + 属性过滤/精确 label"}, None, [])
            if len(rows) > 1:
                cands = self._candidates_out(rows, m, attr)
                return (None,
                        "主体不唯一（mention=%s，候选 %d 个，不硬选）" % (m, len(rows)),
                        cands)
        # 所有 mention 都落不到该属性：仅为“可解释的 ask”回退到精确 label
        for m in kept:
            exact = {s[0] for s in self.subjects if s[2] == m or s[3] == m}
            if len(exact) == 1:
                sid = exact.pop()
                return ({"id": sid, "label": self.canon.get(sid, sid), "mention": m,
                         "how": "精确 label（该属性无状态记录）"}, None, [])
        return None, "没有匹配到主体", []


def match_attribute(text):
    n = nkey(text)
    for attr, pats in ATTR_COMPILED:
        hits = _hits(pats, n)
        if hits:
            return attr, hits
    return None, []


# --------------------------------------------------------------------------
# 解析主流程
# --------------------------------------------------------------------------

KIND_CONF = {"definition": 0.9, "opinion": 0.8, "question": 0.85, "plan": 0.8,
             "event": 0.85, "state_assertion": 0.8, "unknown": 0.3}


def _classify_nonstate(text):
    for kind in ("definition", "opinion", "question", "plan", "event"):
        hits = _hits(COMPILED[kind], nkey(text))
        if hits:
            return kind, hits
    return None, []


def _result(kind, subject, attribute, value, route, verdict, confidence, reason, candidates=None):
    """8 字段契约；只有主体歧义的结果额外带 candidates（公开 API 其余不变）。"""
    out = {"kind": kind, "subject": subject, "attribute": attribute, "asserted_value": value,
           "route": route, "verdict": verdict, "confidence": round(confidence, 2), "reason": reason}
    if candidates:
        out["candidates"] = candidates
    return out


def parse(sentence, db_path=None):
    text = (sentence or "").strip()
    con = _connect(db_path or DB)
    try:
        resolver = SubjectResolver(con)
        attr, attr_hits = match_attribute(text)
        subj, subj_problem, subj_candidates = resolver.resolve(text, attr)
        kind, hits = _classify_nonstate(text)
        state_hits = _hits(COMPILED["state"], nkey(text))

        # ---- 主体歧义：不硬选（v2 修风险 2）----
        # 多主体且无精确/别名命中时，不再用 verified 唯一化；返回候选清单，
        # 路由固定在 state，由 memory_now 决定“答+假设”还是“反问”。
        if subj is None and subj_candidates and kind in (None, "question", "definition"):
            amb_kind = kind or ("state_assertion" if state_hits else "unknown")
            labels = "、".join(c["label"] for c in subj_candidates[:5])
            reason = (f"主体歧义：mention「{subj_candidates[0].get('mention') or ''}」命中 "
                      f"{len(subj_candidates)} 个主体（{labels}）；不用 verified 唯一化、不硬选；"
                      f"属性={attr}；route=state，由 memory_now 决定“答+假设”或“反问”")
            return _result(amb_kind, None, attr, None, "state", "ambiguous",
                           KIND_CONF.get(amb_kind, 0.3) * 0.6, reason,
                           candidates=subj_candidates)

        if kind is None:
            if subj and attr and state_hits:
                kind = "state_assertion"
                hits = state_hits
            else:
                kind = "unknown"
                why = []
                if not state_hits:
                    why.append("没有断言/计划/事件/问句信号")
                if not subj:
                    why.append("主体：" + (subj_problem or "未识别"))
                if not attr:
                    why.append("属性未映射")
                return _result("unknown", subj["label"] if subj else None, attr, None,
                               "ask", "n/a", KIND_CONF["unknown"],
                               "；".join(why) + "；不硬猜，转追问/检索")

        subject = subj["label"] if subj else None

        if kind != "state_assertion":
            if kind in ("plan", "event"):
                route, why = "log", "计划/事件 → 时间线-日志（不进当前值池）"
            elif kind == "question":
                if subj and attr:
                    out = query_state_v2.query(con, (subj["id"] or "").replace("ent:", ""), attr)
                    if out.get("ambiguous") or out.get("ambiguous_attributes"):
                        route, why = "ask", "问句命中状态层但主体/属性不唯一，需追问"
                    elif any(out["tiers"].get(k) for k in ("record", "candidate", "verified")):
                        route, why = "state", "问句可落到状态层（有证据）"
                    else:
                        route, why = "ask", "主体已识别但该属性无状态记录，需先建/追问"
                else:
                    route, why = "retrieval", "开放问句/无主体 → 检索-分析"
            elif kind == "opinion":
                route, why = "retrieval", "意见/偏好 → 检索-反馈，不当事实"
            else:
                route, why = "retrieval", "定义/解释 → 知识库-检索"
            reason = f"命中{kind}信号「{'、'.join(hits[:4])}」；{why}"
            if subj:
                reason += f"；主体={subj['label']}（{subj['mention']}）"
            if attr:
                reason += f"；属性候选={attr}"
            return _result(kind, subject, attr, None, route, "n/a", KIND_CONF[kind], reason)

        # ---- 状态断言：查证据后判定 ----
        value = extract_value(text)
        sid_plain = (subj["id"] or "").replace("ent:", "")
        out = query_state_v2.query(con, sid_plain, attr)
        base = (f"命中状态断言信号「{'、'.join(hits[:4])}」；主体={subj['label']}"
                f"（mention={subj['mention']}，{subj['how']}）；属性={attr}"
                f"（关键词「{'、'.join(attr_hits[:3])}」）；断言值「{value}」")
        if out.get("ambiguous") or out.get("ambiguous_attributes"):
            return _result("state_assertion", subject, attr, value, "ask", "ambiguous",
                           KIND_CONF["state_assertion"] * 0.5,
                           base + "；状态层返回 ambiguous，需追问")
        tiers = out["tiers"]
        ver, cand = tiers.get("verified"), tiers.get("candidate")
        if ver:
            verdict, conf, detail = compare_value(value, ver["value"])
            reason = base + f"；证据=verified（{ver['valid_from']}，{detail}）"
            conf *= KIND_CONF["state_assertion"]
        elif cand:
            verdict, conf, detail = compare_value(value, cand["value"])
            reason = base + f"；证据=candidate（{cand['valid_from']}，{detail}）"
            conf *= KIND_CONF["state_assertion"]
        else:
            return _result("state_assertion", subject, attr, value, "ask", "unknown",
                           KIND_CONF["state_assertion"] * 0.4,
                           base + "；状态层无该属性记录（不硬猜，转追问/建主体）")
        route = "state" if verdict in ("confirm", "contradict") else "ask"
        if verdict == "unknown":
            route = "ask"
        return _result("state_assertion", subject, attr, value, route, verdict, conf, reason)
    finally:
        con.close()


def main():
    ap = argparse.ArgumentParser(description="陈述句 → claim 候选 + 分流（只读，不调模型）")
    ap.add_argument("sentence", nargs="?", help="一句中文陈述/问句")
    ap.add_argument("--db", default=DB)
    ap.add_argument("--json", action="store_true", help="只输出 JSON（默认就是 JSON）")
    args = ap.parse_args()
    if not args.sentence:
        ap.error("需要一句中文陈述/问句")
    print(json.dumps(parse(args.sentence, args.db), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
