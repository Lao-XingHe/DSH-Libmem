# -*- coding: utf-8 -*-
"""B2 · 工作段切分（**派生层**）—— 2026-11-06

用户原话（整理）：
    「连接词（继续/可以/好了吗）不该被当成一条记忆，也不该被丢掉——
      它属于"上一段工作"，应该被拼进那段里。」

## 它是什么

冷库按"轮"存，温层按"轮"提炼。但**工作是有段的**：一段工作由 4~10 轮组成，
其中若干轮是"继续 / 好了吗"这类**连接词**（噪音），真正的成果散在各轮里。

本模块把**同一天的连续轮次**切成「工作段」：

    段 = 相邻两轮同时满足：
        ① 时间间隔 ≤ 15 分钟（83% 的连接词轮落在 10 分钟内，留余量）
        ② 话题连续：core_entities 有交集 **或** topics 有交集（mode=entities_or_topics）
                    / 只看 core_entities 交集（mode=entities_only）
                    **或** 本轮用户消息是连接词（两种 mode 都算）
        ③ 一轮只能属于一个段

    护栏（Lead 2026-11-06 裁决 1）：
        · task_type 不同 **不许并** —— 防"话题太粗把不相干的事并一起"（决策/闲聊/验证不混段）
        · 空 task_type 视为"未知"：不参与拦截（否则 646 条里缺类型的会被切碎）

    断裂（任一即开新段）：
        · gap > 15 分钟          → break_reason="gap>15min"
        · 跨天                   → break_reason="day"（每天单独切，天然成立）
        · 显式新任务且无交集     → break_reason="new_task"
        · task_type 不同         → break_reason="task_type_diff"（护栏）
        · 无交集且本轮不是连接词 → break_reason="no_overlap"
          ⚠️ 契约 §2.1 的 break_reason 只列了三种，但规则②是"必须满足"，
             不满足就得断 —— 所以多出 no_overlap / task_type_diff 两个值，如实报出来。

## 两种 mode（Lead 裁决 1：两组都落盘，下游可对比、可一键退回）

    mode="entities_only"       话题连续 = core_entities 交集（原契约口径，对照组）
    mode="entities_or_topics"  话题连续 = core_entities 交集 ∪ topics 交集（推荐）
    两种 mode 都同样承认「连接词轮」和同样的 task_type 护栏，差别只在"话题连续"怎么判。

## 三条纪律

1. **派生层**：不删数据、不改冷库、不改 warm 现有行；只写 `segments.db`。
2. **可整体推倒**：`drop_segments()` 一条命令删干净；`recompute_segments()` 可反复跑。
3. **段 id 内容锚定**（Lead 裁决 2）：`segment_id = f"{date}#{首轮 memory_id}"`。
   **不用位置序号** —— 某天补进新轮次时，`date#s3` 会顺移，而"首轮 memory_id"锚在内容上，
   该段只要成员没变，id 就不变。`members_hash` 继续存，做内容级校验。

## 存储

`<index_dir>/segments.db`（与 header.db 同目录，**独立文件**：不碰 header.db）

    segments(mode, segment_id, date, start_time, end_time, n_turns, n_connector,
             break_reason, members_hash, built_at, PK(mode, segment_id))
    segment_members(mode, segment_id, memory_id, ord, is_connector, time, PK(mode,segment_id,memory_id))
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import sqlite3
from typing import Optional

__all__ = [
    "MODES", "CONNECTORS", "NEW_TASK_MARKERS",
    "is_connector_turn", "is_new_task", "load_day_turns", "segment_day",
    "recompute_segments", "drop_segments", "load_segments", "segment_stats",
    "verify_stable",
]

MAX_GAP_MIN = 15.0

#: 三种 mode：前两个是**已落盘的旧口径**（保持不动，供下游对照）；semantic_v3 = 裁决 A 的新口径
MODES = ("entities_only", "entities_or_semantic", "semantic_v3", "semantic_v4")
DEFAULT_MODE = "semantic_v4"

#: 每个 mode 用哪种 task_type 护栏（关键：旧 mode 必须保持它落盘时的口径，否则会覆盖历史结果）
MODE_SPECS = {
    "entities_only": {"semantic": False, "guard": "prev", "noise": "v2"},        # 原契约口径
    "entities_or_semantic": {"semantic": True, "guard": "prev", "noise": "v2"},  # 语义 + 旧噪音规则（供对照）
    "semantic_v3": {"semantic": True, "guard": "prev", "noise": "v2"},           # 同上，保留作对照
    "semantic_v4": {"semantic": True, "guard": "prev", "noise": "v4"},           # ★ 新噪音规则（六类）
}

#: 语义连续性阈值（Lead 裁决：扫 0.45~0.70 校准；这两个是**待校准的初值**）
#:   base   = 无实体交集的相邻轮对，摘要余弦 ≥ base 才算同一段
#:   boost  = 有实体交集时放宽到 boost（entities 当加分项，不当主判据）
THRESHOLD_BASE = 0.55
THRESHOLD_ENTITY_BOOST = 0.45

#: 嵌入服务（bge-m3，1024 维）。不可达时**降级**：语义判据视为不成立，段落更细，绝不抛错。
EMBED_URL = os.environ.get("LIBMEM_EMBED_URL", "http://127.0.0.1:18099/v1/embeddings")
EMBED_MODEL = "bge-m3"
EMBED_TIMEOUT = 8.0

#: 闲聊类（裁决 A 的护栏）：不许并进工作段
CHITCHAT_TYPE = "闲聊"

#: §2.2（2026-11-06 修订版，B 组实测旧规则误伤 35%）——**顺序判定，命中即停**
#:   1 新任务 → 非噪音（且开新段）    2 反馈/纠错 → 非噪音
#:   3 决策/指示 → 非噪音             4 其他实义内容 → 非噪音
#:   5 进度询问 → **噪音**（并入当前段） 6 纯确认 → **噪音**（并入当前段）
#: ★ 长度**不再参与判定**：「还是浮层」「做B吧」「没有啊」都只有 4~5 个字，
#:   旧规则把它们当噪音吃掉，而那正是"部分/失败""任务名""否定纠正"的唯一来源。
_PROGRESS_PAT = (
    "好了吗", "好没好", "到哪了", "到哪一步", "还有多久", "还要多久", "进度",
    "做完了吗", "做完没", "完了吗", "怎么样了", "怎么样", "还要几分钟", "跑完了吗",
)
_FEEDBACK_PAT = (
    "还是", "不对", "没有啊", "没生效", "没反应", "又坏了", "不行", "还是不行",
    "报错", "失败", "没通", "没出来", "没解决", "不管用", "不work", "又出现",
)
_DECISION_PAT = (
    "做a吧", "做b吧", "做c吧", "先做", "改成", "改为", "停", "回滚", "别动", "不要动",
    "就这样", "用这个", "选这个", "按这个", "开始吧", "继续做", "下一步做", "先不",
)

#: 纯确认（旧词表保留，但**只在没命中 1~4 时才用作噪音**）
CONNECTORS = (
    "继续", "继续吧", "接着", "下一步", "好", "好的", "好吧", "嗯", "行", "可以",
    "收到", "明白", "懂了", "搞定", "完成", "好了", "然后呢",
    "往下", "走起", "ok", "okay", "go on", "next",
)

#: §2.1 断裂条件三：显式新任务
NEW_TASK_MARKERS = (
    "新任务", "换一个", "换一个任务", "另一个", "另外一件", "重新", "重来",
    "下一个任务", "切到", "换个话题", "再来一个", "换个方向", "现在做",
)


# --------------------------------------------------------------------- 判定
def _norm_entity(x: str) -> str:
    """实体/主题归一：大小写、连字符、空格、点号都不该让同一个东西判成两个。"""
    return re.sub(r"[\s\-_·.。、]+", "", str(x or "").lower())


def _norm(text: str) -> str:
    return re.sub(r"[\s，。！!、,.~～…]+", "", (text or "").strip()).lower()


def classify_turn(user: str) -> dict:
    """§2.2（修订版）：按顺序判这一轮**是什么**，命中即停。

    Returns: {"kind": new_task|feedback|decision|substantive|progress|confirm,
              "is_noise": bool, "rule": 命中第几条}
    `is_noise=True` 只出现在第 5、6 条（进度询问 / 纯确认）——
    这时该轮并入当前段，且**它的助手回复计入段内容**（否则"继续"之后干的活会丢）。
    """
    raw = (user or "").strip()
    t = _norm(raw)
    if not t:
        return {"kind": "empty", "is_noise": False, "rule": 0}

    # 1 新任务（明确新目标 / 换一个）——不是噪音，且由 §2.1 开新段
    if any(_norm(m) in t for m in NEW_TASK_MARKERS):
        return {"kind": "new_task", "is_noise": False, "rule": 1}
    # 2 反馈 / 纠错 —— 段摘要里"部分/失败"的唯一依据，绝不能当噪音
    if any(_norm(p) in t for p in _FEEDBACK_PAT):
        return {"kind": "feedback", "is_noise": False, "rule": 2}
    # 3 决策 / 指示 —— 段摘要的"任务名"靠它
    if any(_norm(p) in t for p in _DECISION_PAT):
        return {"kind": "decision", "is_noise": False, "rule": 3}
    # 5 进度询问 —— 噪音（必须在 4 之前判：它本身是实义，但值不进段摘要）
    if any(_norm(p) in t for p in _PROGRESS_PAT):
        return {"kind": "progress", "is_noise": True, "rule": 5}
    # 6 纯确认 —— 噪音
    for w in CONNECTORS:
        wn = _norm(w)
        if t == wn or (t.startswith(wn) and len(t) - len(wn) <= 2):
            return {"kind": "confirm", "is_noise": True, "rule": 6}
    # 4 其他实义内容 —— 不是噪音
    return {"kind": "substantive", "is_noise": False, "rule": 4}


def is_connector_turn(user: str) -> bool:
    """兼容旧接口：按**新规则**这轮是不是噪音（第 5、6 类）。"""
    return classify_turn(user)["is_noise"]


def is_noise_v2(user: str) -> bool:
    """**旧规则**（2026-11-06 之前）：「<10 字且不含疑问词」即噪音。

    ⚠️ 只用于让 `entities_only` / `entities_or_semantic` / `semantic_v3` 三个旧 mode
    保持落盘时的口径（可复现、可对照）。新流程一律用 `classify_turn()`。
    B 组实测旧规则 20 条判错 7 条（35%），所以它**不该再用在新数据上**。
    """
    t = _norm(user)
    if not t:
        return False
    for w in CONNECTORS:
        wn = _norm(w)
        if t == wn or (t.startswith(wn) and len(t) - len(wn) <= 2):
            return True
    hint = ("为什么", "怎么", "如何", "什么", "哪个", "哪些", "哪里", "多少", "几",
            "是否", "能不能", "要不要", "有没有", "吗", "？", "?", "呢")
    return len(t) < 10 and not any(h in t for h in hint)


def is_new_task(user: str) -> bool:
    """§2.1 断裂条件三的前半：用户消息显式宣布"这是新任务"。"""
    t = _norm(user)
    return any(_norm(m) in t for m in NEW_TASK_MARKERS)


def _is_chitchat_segment(tts: list) -> bool:
    """段内多数轮是 `闲聊` → 闲聊段（段摘要**不强制写关键值**，否则会逼模型硬凑假值）。"""
    vals = [x for x in tts if x]
    if not vals:
        return False
    return sum(1 for x in vals if x == CHITCHAT_TYPE) > len(vals) / 2


def _mem_id(date_str: str, entry_id: str) -> str:
    return hashlib.md5(f"{date_str}#{entry_id}".encode()).hexdigest()[:12]
    s = (s or "").strip()
    if not s:
        return None
    try:
        return datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        pass
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.datetime.strptime(s[:26], fmt)
        except ValueError:
            continue
    return None


def _dt_key(dt: Optional[datetime.datetime]) -> datetime.datetime:
    """把时间统一成 aware-UTC，供排序与差值比较（冷库里有无时区的历史行）。"""
    if dt is None:
        return datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(datetime.timezone.utc)


# ============================================================ 分类器 v2（2026-11-06 C 组复核后）
# C 组查出三个 bug（针对旧版 / B 组实现）：
#   ① 误判 3/18：「开始吧」判成连接词（实际是决策，后面真把 contextWindow 204800→153600 改了）、
#      「我停了」判成连接词（实际是中止/反馈）、同类还有「重启了」「建好了」；
#   ② **规则顺序**：CONTENT（含问号）排在"进度询问"之前 → 所有"…吗"的进度询问都被当内容；
#   ③ 纯确认词表混进**动作词**（开始吧/开工吧是决策，不是确认）。
# v2 修法：
#   · 顺序固定 1新任务 → 2反馈/中止 → 3决策 → 4进度询问 → 5纯确认 → 6实义（进度**先于**实义，修 bug②）；
#   · 「开始吧/开工吧/开始做」进决策组，**不在**确认词表（修 bug③）；
#   · 「停/停了/中止/算了」单列为**中止（反馈类，非噪音）**（修 bug①）；
#   · 确认词表删掉动作词「下一步/走起」，补「你在干什么/进度怎么样」等进度问法。
CONNECTORS_V2 = tuple(w for w in CONNECTORS if w not in ("下一步", "走起"))

_DECISION_PAT_V2 = _DECISION_PAT + ("开始吧", "开工吧", "开始做", "就这个", "定了", "确认用")

_PROGRESS_PAT_V2 = _PROGRESS_PAT + (
    "你在干什么", "在干什么", "在干嘛", "干嘛呢", "进度怎么样", "进展怎么样",
    "弄到哪", "到哪一步了", "做多少了",
)

_ABORT_PAT_V2 = ("停了", "停止", "中止", "算了", "取消", "不做了", "先别", "别弄了")

#: 进度询问只认**短问句**：长消息里出现「怎么样」是措辞，不是问进度（v2 首跑抓到假阳性）
PROGRESS_MAX_CHARS = 25


def classify_turn_v2(user: str) -> dict:
    """**v2 分类器**（C 组复核后）。顺序判定、命中即停，返回判定依据。

    Returns: {"kind", "is_noise", "rule", "reason"}
      kind: new_task | feedback | abort | decision | progress | confirm | substantive | empty
      is_noise=True 只出现在 progress / confirm
    """
    raw = (user or "").strip()
    t = _norm(raw)
    if not t:
        return {"kind": "empty", "is_noise": False, "rule": 0, "reason": "空消息"}

    hit = next((m for m in NEW_TASK_MARKERS if _norm(m) in t), None)
    if hit:
        return {"kind": "new_task", "is_noise": False, "rule": 1, "reason": "新任务标记「%s」" % hit}
    hit = next((p for p in _FEEDBACK_PAT if _norm(p) in t), None)
    if hit:
        return {"kind": "feedback", "is_noise": False, "rule": 2, "reason": "反馈词「%s」" % hit}
    hit = next((p for p in _ABORT_PAT_V2 if _norm(p) in t), None)
    if hit:
        return {"kind": "abort", "is_noise": False, "rule": 2, "reason": "中止词「%s」" % hit}
    hit = next((p for p in _DECISION_PAT_V2 if _norm(p) in t), None)
    if hit:
        return {"kind": "decision", "is_noise": False, "rule": 3, "reason": "决策词「%s」" % hit}
    # 4 进度询问：**必须是短问句**（≤25 字）。长消息里出现「怎么样」只是措辞，不是进度询问。
    if len(t) <= PROGRESS_MAX_CHARS:
        hit = next((p for p in _PROGRESS_PAT_V2 if _norm(p) in t), None)
        if hit:
            return {"kind": "progress", "is_noise": True, "rule": 4,
                    "reason": "进度询问「%s」（%d 字短问句）" % (hit, len(t))}
    for w in CONNECTORS_V2:
        wn = _norm(w)
        if t == wn or (t.startswith(wn) and len(t) - len(wn) <= 2):
            return {"kind": "confirm", "is_noise": True, "rule": 5, "reason": "确认词「%s」" % w}
    return {"kind": "substantive", "is_noise": False, "rule": 6,
            "reason": "实义内容（%d 字，无确认/进度特征）" % len(raw)}


def flag_noise(mode: str = "classify_v2", date_str=None) -> dict:
    """把噪音标记落到 `segments.db.noise_flags`（**派生层**：可重算、可删；不切段、不写 warm）。

    表：noise_flags(memory_id PK, date, kind, rule, reason, user_text, assistant_len,
                    classifier, built_at)
    """
    con = _conn()
    con.execute("""CREATE TABLE IF NOT EXISTS noise_flags(
        memory_id TEXT PRIMARY KEY, date TEXT, kind TEXT, rule INTEGER, reason TEXT,
        user_text TEXT, assistant_len INTEGER, classifier TEXT, built_at TEXT)""")
    dates = [date_str] if date_str else _all_dates()
    con.execute("DELETE FROM noise_flags WHERE classifier=?", (mode,))
    n = 0
    dist = {}
    for d in dates:
        for t in load_day_turns(d):
            c = classify_turn_v2(t["user"])
            if not c["is_noise"]:
                continue
            con.execute("INSERT OR REPLACE INTO noise_flags(memory_id,date,kind,rule,reason,"
                        "user_text,assistant_len,classifier,built_at) "
                        "VALUES(?,?,?,?,?,?,?,?,datetime('now'))",
                        (t["memory_id"], d, c["kind"], c["rule"], c["reason"],
                         (t["user"] or "").strip()[:80], len(t["assistant"] or ""), mode))
            dist[c["kind"]] = dist.get(c["kind"], 0) + 1
            n += 1
    con.commit()
    con.close()
    return {"flagged": n, "by_kind": dist, "dates": len(dates), "classifier": mode}


# --------------------------------------------------------------------- 数据
def _v2_root() -> str:
    """`.../v2` 目录（本文件在 `v2/services/B2_warm_extract/` 下）。"""
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _data_dir(kind: str, default_rel: str) -> str:
    path = default_rel
    try:
        from services.shared.config.loader import get_data_path
        path = get_data_path(kind, default_rel) or default_rel
    except Exception:                       # noqa: BLE001
        pass
    if not os.path.isabs(path):
        path = os.path.join(_v2_root(), path)
    return path


def _cold_dir() -> str:
    """冷库目录。config 里既有 `cold_vault` 也有更老的 `cold_dir` 写法，两个都试。"""
    for key in ("cold_dir", "cold_vault"):
        try:
            from services.shared.config.loader import get_data_path
            p = get_data_path(key, "")
        except Exception:                   # noqa: BLE001
            p = ""
        if p:
            return os.path.normpath(p if os.path.isabs(p) else os.path.join(_v2_root(), p))
    return os.path.normpath(os.path.join(_v2_root(), "data", "cold_vault"))


def _warm_dir() -> str:
    return _data_dir("warm_dir", "./data/warm")


def _segments_db() -> str:
    idx = _data_dir("index_dir", "./data/index")
    os.makedirs(idx, exist_ok=True)
    return os.path.join(idx, "segments.db")


def _memory_id(date_str: str, entry_id: str) -> str:
    """与 `cold_locate.memory_id_for` 同一条规则（md5(date#entry_id)[:12]）。"""
    return hashlib.md5(f"{date_str}#{entry_id}".encode()).hexdigest()[:12]


def _parse_time(s: str) -> Optional[datetime.datetime]:
    """冷库 time 字段 → datetime。带 Z 的走 fromisoformat，历史无时区的走定长格式。"""
    s = (s or "").strip()
    if not s:
        return None
    try:
        return datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        pass
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.datetime.strptime(s[:26], fmt)
        except ValueError:
            continue
    return None


def load_day_turns(date_str: str) -> list:
    """读某一天冷库的全部轮次，并挂上温层的 core_entities / topics / task_type。

    Returns: [{memory_id, cold_id, time, dt, user, assistant,
               entities:set, topics:set, task_type:str}, ...]
             按 (time, cold_id) 升序 —— 排序必须先做，否则段边界不稳定。
    """
    cold = os.path.join(_cold_dir(), f"{date_str}.jsonl")
    if not os.path.exists(cold):
        return []

    meta = {}
    warm = os.path.join(_warm_dir(), f"{date_str}.jsonl")
    if os.path.exists(warm):
        with open(warm, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    e = json.loads(line)
                except Exception:           # noqa: BLE001
                    continue
                meta[e.get("id", "")] = {
                    "entities": {_norm_entity(x) for x in (e.get("entities") or []) if str(x).strip()},
                    "topics": {_norm_entity(x) for x in (e.get("topics") or []) if str(x).strip()},
                    "task_type": str(e.get("task_type") or "").strip(),
                    "summary": str(e.get("summary") or "").strip(),
                }

    turns = []
    with open(cold, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except Exception:               # noqa: BLE001
                continue
            cid = str(r.get("id", ""))
            mid = _memory_id(date_str, cid)
            m = meta.get(mid, {})
            turns.append({
                "memory_id": mid, "cold_id": cid,
                "time": r.get("time", ""), "dt": _parse_time(r.get("time", "")),
                "user": r.get("user", "") or "", "assistant": r.get("assistant", "") or "",
                "entities": m.get("entities", set()),
                "topics": m.get("topics", set()),
                "task_type": m.get("task_type", ""),
                "summary": m.get("summary", ""),
            })
    turns.sort(key=lambda x: (_dt_key(x["dt"]), x["cold_id"]))
    return turns


def _gap_minutes(a: dict, b: dict) -> Optional[float]:
    if not a.get("dt") or not b.get("dt"):
        return None
    return (_dt_key(b["dt"]) - _dt_key(a["dt"])).total_seconds() / 60.0


# --------------------------------------------------------------------- 语义向量
import urllib.request as _urlreq


def _cosine(a: list, b: list) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    s = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(y * y for y in b) ** 0.5
    if na <= 0 or nb <= 0:
        return 0.0
    return s / (na * nb)


def _embed_batch(texts: list) -> list:
    """调本机 bge-m3（127.0.0.1:18099/v1/embeddings）。失败返回 []（由调用方降级）。"""
    if not texts:
        return []
    body = json.dumps({"input": texts, "model": EMBED_MODEL}, ensure_ascii=False).encode("utf-8")
    req = _urlreq.Request(EMBED_URL, data=body, headers={"content-type": "application/json"})
    try:
        with _urlreq.urlopen(req, timeout=EMBED_TIMEOUT) as r:
            payload = json.loads(r.read().decode("utf-8"))
        data = payload.get("data") or []
        # 按 index 排序，防服务端乱序
        data.sort(key=lambda d: d.get("index", 0))
        return [d.get("embedding") or [] for d in data]
    except Exception:                       # noqa: BLE001
        return []


_VEC_MEM: dict = {}


def ensure_vectors(turns: list) -> dict:
    """给这批轮次拿到摘要向量（memory_id → vec）。缓存三层：进程内 → segments.db → 现编码。

    服务不可达时返回空 dict —— 调用方把"语义连续"判成 False（段更细），**绝不抛错**。
    """
    need = [t for t in turns if t.get("summary") and t["memory_id"] not in _VEC_MEM]
    if need:
        con = None
        try:
            con = _conn()
            rows = con.execute("SELECT memory_id, text_hash, vec FROM text_vectors").fetchall()
            cache = {r[0]: (r[1], json.loads(r[2])) for r in rows if r[2]}
        except Exception:                   # noqa: BLE001
            cache = {}
        finally:
            if con is not None:
                con.close()
        todo, todo_hash = [], []
        for t in need:
            th = hashlib.md5(t["summary"].encode("utf-8")).hexdigest()[:16]
            hit = cache.get(t["memory_id"])
            if hit and hit[0] == th:
                _VEC_MEM[t["memory_id"]] = hit[1]
            else:
                todo.append(t)
                todo_hash.append(th)
        if todo:
            vecs = _embed_batch([t["summary"] for t in todo])
            if len(vecs) == len(todo):
                try:
                    con = _conn()
                    con.executemany(
                        "INSERT OR REPLACE INTO text_vectors(memory_id,text_hash,model,dim,vec,built_at) "
                        "VALUES(?,?,?,?,?,?)",
                        [(t["memory_id"], h, EMBED_MODEL, len(v), json.dumps(v),
                          datetime.datetime.now().isoformat(timespec="seconds"))
                         for t, h, v in zip(todo, todo_hash, vecs) if v])
                    con.commit()
                except Exception:           # noqa: BLE001
                    pass
                finally:
                    if con is not None:
                        con.close()
                for t, v in zip(todo, vecs):
                    if v:
                        _VEC_MEM[t["memory_id"]] = v
    return {t["memory_id"]: _VEC_MEM[t["memory_id"]]
            for t in turns if t["memory_id"] in _VEC_MEM}


# --------------------------------------------------------------------- 切分
def segment_day(date_str: str, turns: Optional[list] = None,
                mode: str = DEFAULT_MODE, task_type_guard: Optional[str] = None) -> list:
    """把一天切成工作段。纯函数：给定 turns 就确定输出（无 IO、无全局态）。

    mode 决定"话题连续"怎么判 + 默认护栏口径（见 MODE_SPECS）：
        entities_only        core_entities 精确交集            + guard=prev（旧口径，保持）
        entities_or_semantic 摘要余弦 ≥ 阈值（实体命中放宽）    + guard=prev（旧 v2，供对照）
        semantic_v3          同 entities_or_semantic            + guard=first（裁决 A，推荐）

    task_type_guard 可以显式覆盖（"prev"/"first"/"off"），只作诊断用；落盘一律走 MODE_SPECS。

    闲聊护栏（裁决 A）：`闲聊` 类不许并进工作段 —— 段首轮或本轮任一是闲聊时，
    只允许与**同类**合并（闲聊↔闲聊 可并；闲聊↔工作 一律断，reason="chitchat_guard"）。
    """
    if mode not in MODES:
        raise ValueError(f"mode 必须是 {MODES}，收到 {mode!r}")
    spec = MODE_SPECS[mode]
    use_semantic = bool(spec["semantic"])
    noise_rule = spec.get("noise", "v4")
    _is_noise = (lambda u: is_noise_v2(u)) if noise_rule == "v2" else (lambda u: classify_turn(u)["is_noise"])
    if task_type_guard is None:
        task_type_guard = spec["guard"]
    turns = load_day_turns(date_str) if turns is None else turns
    if not turns:
        return []

    def open_seg(first, break_reason):
        return {
            "date": date_str,
            "member_ids": [first["memory_id"]],
            "start_time": first["time"],
            "end_time": first["time"],
            "is_connector_turn": [_is_noise(first["user"])],
            "_first_mid": first["memory_id"],
            "_entities": set(first["entities"]),
            "_topics": set(first["topics"]),
            "_tt": first.get("task_type", ""),   # 段首轮的 task_type（guard="first" 的参照）
            "_tts": [first.get("task_type", "")],  # 每一轮的 task_type（判"闲聊段"用）
            "break_reason": break_reason,
        }

    segs = []
    vecs = ensure_vectors(turns) if use_semantic else {}
    cur = open_seg(turns[0], "day")     # 当天第一段：断裂原因记为 day（跨天天然成立）
    for prev, t in zip(turns, turns[1:]):
        gap = _gap_minutes(prev, t)
        conn = _is_noise(t["user"])
        ent_hit = bool(cur["_entities"] & t["entities"])

        # 语义连续性（Lead 修正裁决）：摘要余弦 ≥ 阈值；有实体交集时阈值放宽（entities 是加分项）
        cosm = None
        sem_hit = False
        if use_semantic:
            va, vb = vecs.get(prev["memory_id"]), vecs.get(t["memory_id"])
            if va and vb:
                cosm = _cosine(va, vb)
                thr = THRESHOLD_ENTITY_BOOST if ent_hit else THRESHOLD_BASE
                sem_hit = cosm >= thr
            overlap = sem_hit
        else:
            # entities_only：原契约口径 —— 只看 core_entities 精确交集
            overlap = ent_hit

        # 护栏（裁决 A）：与**段首轮**比 task_type；闲聊类不许并进工作段
        tt_cur = t.get("task_type", "")
        if task_type_guard == "prev":
            tt_ref = prev.get("task_type", "")
        elif task_type_guard == "first":
            tt_ref = cur.get("_tt", "")
        else:
            tt_ref = ""
        chitchat = (tt_ref == CHITCHAT_TYPE or tt_cur == CHITCHAT_TYPE)
        if chitchat:
            # 只允许同类合并；空类型也算"非闲聊"，因此闲聊↔（空/工作）一律断
            tt_gap = not (tt_ref == tt_cur)
        else:
            tt_gap = bool(tt_ref and tt_cur and tt_ref != tt_cur)

        reason = None
        if gap is None or gap > MAX_GAP_MIN:
            reason = "gap>15min"
        elif tt_gap:
            reason = "chitchat_guard" if chitchat else "task_type_diff"
        elif conn:
            reason = None                # 连接词 → 一定归并
        elif overlap:
            reason = None                # 话题连续 → 归并
        elif is_new_task(t["user"]):
            reason = "new_task"
        else:
            reason = "no_overlap"

        if reason:
            segs.append(cur)
            cur = open_seg(t, reason)
        else:
            cur["member_ids"].append(t["memory_id"])
            cur["is_connector_turn"].append(conn)
            cur["end_time"] = t["time"]
            cur["_entities"] |= t["entities"]
            cur["_topics"] |= t["topics"]
            cur["_tts"].append(t.get("task_type", ""))

    segs.append(cur)

    # 段 id：**内容锚定** = date#首轮 memory_id（裁决 2）。不再用位置序号。
    # 同一天里首轮 memory_id 天然唯一（一轮只能属于一个段），所以 id 唯一。
    segs.sort(key=lambda s: (_dt_key(_parse_time(s["start_time"])), s["_first_mid"]))
    out, seen = [], set()
    for s in segs:
        sid = f"{date_str}#{s['_first_mid']}"
        if sid in seen:                 # 理论上不会发生；真撞了才退化成加后缀，并留痕
            sid = f"{sid}-dup{len(seen)}"
        seen.add(sid)
        out.append({
            "segment_id": sid,
            "date": date_str,
            "mode": mode,
            "member_ids": s["member_ids"],
            "start_time": s["start_time"],
            "end_time": s["end_time"],
            "n_turns": len(s["member_ids"]),
            "is_connector_turn": s["is_connector_turn"],
            "break_reason": s["break_reason"],
            # 闲聊段例外（§2.2 修订）：段内多为闲聊时，段摘要**不强制写关键值**
            "chitchat_segment": _is_chitchat_segment(s["_tts"]),
        })
    return out


# --------------------------------------------------------------------- 存储
_SCHEMA = """
CREATE TABLE IF NOT EXISTS segments(
  mode TEXT NOT NULL,
  segment_id TEXT NOT NULL,
  date TEXT NOT NULL,
  start_time TEXT,
  end_time TEXT,
  n_turns INTEGER,
  n_connector INTEGER,
  break_reason TEXT,
  members_hash TEXT,
  needs_summary INTEGER DEFAULT 0,
  built_at TEXT,
  PRIMARY KEY(mode, segment_id)
);
CREATE TABLE IF NOT EXISTS segment_members(
  mode TEXT NOT NULL,
  segment_id TEXT NOT NULL,
  memory_id TEXT NOT NULL,
  ord INTEGER,
  is_connector INTEGER,
  time TEXT,
  PRIMARY KEY(mode, segment_id, memory_id)
);
CREATE INDEX IF NOT EXISTS idx_seg_date ON segments(date);
CREATE INDEX IF NOT EXISTS idx_segm_mid ON segment_members(memory_id);
CREATE TABLE IF NOT EXISTS text_vectors(
  memory_id TEXT PRIMARY KEY,
  text_hash TEXT,
  model TEXT,
  dim INTEGER,
  vec TEXT,
  built_at TEXT
);
"""


def _conn():
    """打开 segments.db。老 schema（无 mode 列 / PK 是 segment_id）会被整体重建 ——
    段是派生层，推倒重来是设计里允许的（不改任何原始数据）。"""
    path = _segments_db()
    con = sqlite3.connect(path)
    cols = [r[1] for r in con.execute("PRAGMA table_info(segments)")] if \
        con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='segments'").fetchone() else []
    if cols and "mode" not in cols:        # 老库：整体推倒（派生层，允许）
        con.executescript("DROP TABLE IF EXISTS segments; DROP TABLE IF EXISTS segment_members;")
        con.commit()
    con.executescript(_SCHEMA)
    # 老库补列（不加就 INSERT 报错；派生层允许原地加列，不删数据）
    cols = [r[1] for r in con.execute("PRAGMA table_info(segments)")]
    if "needs_summary" not in cols:
        con.execute("ALTER TABLE segments ADD COLUMN needs_summary INTEGER DEFAULT 0")
        con.commit()
    return con


def recompute_segments(date_str: Optional[str] = None,
                       mode: Optional[str] = None) -> dict:
    """重算某天（或全部已有冷库的天）× 某 mode（None = 两种 mode 都算）并落盘。

    幂等：先删该 (天, mode) 旧段再整体写入 —— "重算两次得到同样的 id"可验证。
    """
    dates = [date_str] if date_str else _all_dates()
    modes = [mode] if mode else list(MODES)
    con = _conn()
    wrote = 0
    try:
        for m in modes:
            for d in dates:
                segs = segment_day(d, mode=m)
                con.execute("DELETE FROM segment_members WHERE mode=? AND segment_id IN "
                            "(SELECT segment_id FROM segments WHERE date=? AND mode=?)", (m, d, m))
                con.execute("DELETE FROM segments WHERE date=? AND mode=?", (d, m))
                for s in segs:
                    mhash = hashlib.md5(",".join(s["member_ids"]).encode()).hexdigest()[:12]
                    con.execute(
                        "INSERT OR REPLACE INTO segments(mode,segment_id,date,start_time,end_time,"
                        "n_turns,n_connector,break_reason,members_hash,needs_summary,built_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (m, s["segment_id"], d, s["start_time"], s["end_time"], s["n_turns"],
                         sum(1 for x in s["is_connector_turn"] if x), s["break_reason"], mhash,
                         # 成本约束（裁决）：**只给多轮段生成段摘要**。
                         # 单轮段本来就只有一轮，现有摘要就是段摘要，不需要再花一次生成。
                         1 if s["n_turns"] >= 2 else 0,
                         datetime.datetime.now().isoformat(timespec="seconds")))
                    con.executemany(
                        "INSERT OR REPLACE INTO segment_members(mode,segment_id,memory_id,ord,"
                        "is_connector,time) VALUES(?,?,?,?,?,?)",
                        [(m, s["segment_id"], mid, i, int(s["is_connector_turn"][i]),
                          s["start_time"] if i == 0 else None)
                         for i, mid in enumerate(s["member_ids"])])
                    wrote += 1
        con.commit()
    finally:
        con.close()
    return {"dates": len(dates), "modes": modes, "segments": wrote}


def drop_segments(date_str: Optional[str] = None,
                  mode: Optional[str] = None) -> dict:
    """整体推倒派生层。date/mode=None 表示不限；两个都 None = 全删。"""
    con = _conn()
    try:
        conds, args = [], []
        if date_str:
            conds.append("date=?")
            args.append(date_str)
        if mode:
            conds.append("mode=?")
            args.append(mode)
        where = (" WHERE " + " AND ".join(conds)) if conds else ""
        n = con.execute("SELECT COUNT(*) FROM segments" + where, tuple(args)).fetchone()[0]
        if conds:
            con.execute("DELETE FROM segment_members WHERE mode||'|'||segment_id IN "
                        "(SELECT mode||'|'||segment_id FROM segments" + where + ")", tuple(args))
            con.execute("DELETE FROM segments" + where, tuple(args))
        else:
            con.execute("DELETE FROM segment_members")
            con.execute("DELETE FROM segments")
        con.commit()
        return {"dropped": n, "date": date_str or "*", "mode": mode or "*"}
    finally:
        con.close()


def load_segments(date_str: Optional[str] = None,
                  mode: Optional[str] = None) -> list:
    con = _conn()
    try:
        q = ("SELECT mode,segment_id,date,start_time,end_time,n_turns,n_connector,break_reason "
             "FROM segments")
        conds, args = [], []
        if date_str:
            conds.append("date=?")
            args.append(date_str)
        if mode:
            conds.append("mode=?")
            args.append(mode)
        if conds:
            q += " WHERE " + " AND ".join(conds)
        q += " ORDER BY mode, date, start_time"
        rows = con.execute(q, tuple(args)).fetchall()
        members = {}
        for m, sid, mid, ord_, conn in con.execute(
                "SELECT mode,segment_id,memory_id,ord,is_connector FROM segment_members "
                "ORDER BY mode, segment_id, ord"):
            members.setdefault((m, sid), []).append(
                {"memory_id": mid, "ord": ord_, "is_connector": conn})
        return [{"mode": r[0], "segment_id": r[1], "date": r[2], "start_time": r[3],
                 "end_time": r[4], "n_turns": r[5], "n_connector": r[6],
                 "break_reason": r[7], "members": members.get((r[0], r[1]), [])}
                for r in rows]
    finally:
        con.close()


# --------------------------------------------------------------------- 度量
def _all_dates() -> list:
    d = _cold_dir()
    if not os.path.isdir(d):
        return []
    return sorted(f[:-6] for f in os.listdir(d)
                  if f.endswith(".jsonl") and re.match(r"\d{4}-\d{2}-\d{2}", f))


def _break_hist(segs) -> dict:
    h = {}
    for s in segs:
        h[s["break_reason"]] = h.get(s["break_reason"], 0) + 1
    return dict(sorted(h.items(), key=lambda x: -x[1]))


def segment_stats(mode: Optional[str] = None) -> dict:
    """契约 §三 要的四个数 + 单轮段占比 + 断裂原因。mode=None 时两种 mode 各算一份。"""
    if mode:
        return _stats_one(mode)
    return {m: _stats_one(m) for m in MODES}


def _stats_one(mode: str) -> dict:
    segs = load_segments(mode=mode)
    n_turns_hist, connector_turns, total_turns = {}, 0, 0
    for s in segs:
        n_turns_hist[s["n_turns"]] = n_turns_hist.get(s["n_turns"], 0) + 1
        connector_turns += s["n_connector"]
        total_turns += s["n_turns"]
    seg_of = {}
    for s in segs:
        for m in s["members"]:
            seg_of[m["memory_id"]] = s
    short_total = short_orphan = con_total = con_orphan = 0
    orphan_examples = []
    for d in _all_dates():
        for t in load_day_turns(d):
            mid = t["memory_id"]
            u = t["user"] or ""
            s = seg_of.get(mid)
            is_con = is_connector_turn(u)
            if is_con:
                con_total += 1
                if s and s["n_turns"] == 1:
                    con_orphan += 1
            if len(_norm(u)) < 10:
                short_total += 1
                if s and s["n_turns"] == 1:
                    short_orphan += 1
                    if len(orphan_examples) < 8:
                        orphan_examples.append({"date": d, "segment_id": s["segment_id"],
                                                "user": u[:30], "time": t["time"]})
    buckets = {"1": 0, "2": 0, "3": 0, "4-5": 0, "6-10": 0, ">10": 0}
    for n, c in n_turns_hist.items():
        k = ("1" if n == 1 else "2" if n == 2 else "3" if n == 3 else
             "4-5" if n <= 5 else "6-10" if n <= 10 else ">10")
        buckets[k] += c
    return {
        "mode": mode,
        "segments": len(segs),
        "turns_covered": total_turns,
        "turns_hist": dict(sorted(n_turns_hist.items())),
        "turns_buckets": buckets,
        "single_turn_segments": n_turns_hist.get(1, 0),
        "single_turn_ratio": round(n_turns_hist.get(1, 0) / len(segs), 4) if segs else None,
        "connector_turns": con_total,
        "connector_merged": con_total - con_orphan,
        "connector_orphans": con_orphan,
        "short_user_turns": short_total,
        "orphan_short_turns": short_orphan,
        "orphan_examples": orphan_examples,
        "break_reasons": _break_hist(segs),
        "no_overlap_breaks": sum(1 for s in segs if s["break_reason"] == "no_overlap"),
        "task_type_diff_breaks": sum(1 for s in segs if s["break_reason"] == "task_type_diff"),
    }


def verify_stable(dates: Optional[list] = None) -> dict:
    """稳定性自检（两种 mode 各跑）：① 同输入切两遍是否全同；② 落盘重算两遍 id 是否全同。"""
    dates = dates or _all_dates()
    out = {}
    for m in MODES:
        a, b = [], []
        for d in dates:
            a.append([(s["segment_id"], ",".join(s["member_ids"])) for s in segment_day(d, mode=m)])
            b.append([(s["segment_id"], ",".join(s["member_ids"])) for s in segment_day(d, mode=m)])
        recompute_segments(mode=m)
        ids1 = [s["segment_id"] for s in load_segments(mode=m)]
        recompute_segments(mode=m)
        ids2 = [s["segment_id"] for s in load_segments(mode=m)]
        out[m] = {"same_day_compute_twice": a == b,
                  "same_after_recompute_twice": ids1 == ids2,
                  "n_segments": len(ids1),
                  "ids_unique": len(set(ids1)) == len(ids1)}
    return out


if __name__ == "__main__":
    import sys
    cmd = sys.argv[1] if len(sys.argv) > 1 else "stats"
    if cmd == "recompute":
        print(json.dumps(recompute_segments(sys.argv[2] if len(sys.argv) > 2 else None),
                         ensure_ascii=False))
    elif cmd == "drop":
        print(json.dumps(drop_segments(sys.argv[2] if len(sys.argv) > 2 else None,
                                       sys.argv[3] if len(sys.argv) > 3 else None),
                         ensure_ascii=False))
    elif cmd == "stable":
        print(json.dumps(verify_stable(), ensure_ascii=False, indent=1))
    else:
        print(json.dumps(segment_stats(), ensure_ascii=False, indent=1))
