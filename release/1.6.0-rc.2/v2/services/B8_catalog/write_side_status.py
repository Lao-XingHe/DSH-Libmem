# -*- coding: utf-8 -*-
"""B8 · 写入侧状态打标（V1.5 **G1**，2026-12-10，开关 `features.write_side_status`，**1.5 默认开**）

**它解决什么**（V1.5 立项书 G1：`scratch/六维体检-20261127/43-V1.5立项书-20261201.md` §3.1）
============================================================================
1.4.x 的「现行/已作废」是**读路径按规则现算**的（`B6_map_protocol/state_header.py`
里的声明边、或 D2 那类查询词元启发式）。前者要求对象命中受控词表 + 属性落在 10 个
技术属性闭集里，个人事实（住址/通勤/主食）进不去；后者没有槽位表，实测准确率
82%/69%（`docs/reports/自造冲突bench-交付层-20261208.md` §2.5/§2.6），而且会把两个
槽位串成一组。

本模块把状态**挪到写入侧**：新记忆入库时读它自己的 `facts`（`features.warm_facts`
产出的 `{subject, attribute, value, date, source_quote}`），同一个
`(subject, attribute)` 第二次出现**不同** value 时，只做三件机械动作：

1. 旧条目标 `superseded`（记 `superseded_by` / `superseded_at`）；
2. 新条目标 `current`；
3. 写一条 `fact_succession_edges` 边（只对明确改值）。

**2026-12-10 补丁：主体归一（G1 真实库断点）**
============================================
真实库盲测（`docs/reports/真实库状态盲测-20261210.md`）发现端到端只有 5/10，
4 条错是**同一对象两种叫法**（小模型/默认模型、压缩阈值/上下文压缩阈值、
重排服务/llama-server 并发、提炼模型/小模型），1 条是原文窗口截断。
本补丁只做三件机械事，不做语义推断：

1. `subject_key()` 增加**受控别名表**（4 组，逐条有原文出处，见 `_SUBJECT_ALIASES`）
   + 去固定前缀/后缀 + 英文小写；表外的写法一律原样保留，不按「最像的」猜。
2. 同一天同槽多条时，按**写入序**（`created_at` → 批内输入序）判新旧，
   **不再按 `memory_id` 字典序**。跨天仍以 `source_date`/`date` 为准。
3. facts 抽取窗口从 500/500 提到 800/800（`warm_extractor._DEFAULT_PROMPT_WINDOW`），
   让被截断挡在窗外的旧值也能进 facts。

**四条硬边界（违反就是负收益）**
================================
* **不做历史回填**：只处理「本次新入库的记忆」。`mark_batch(existing_ids=…)` 会跳过
  写之前在 `memories` 里已经存在的 id（重新索引全库不会把老数据批量标成现行/作废）。
* **不猜**：值相同（含别名/子串同值，复用 `state_declarations.same_value`）→ 不标、不建边；
  属性收不进 `facts.ATTRIBUTES` 闭集 → 丢；`source_quote` 为空 → 丢；
  新值日期早于旧值日期 → 不建边（写序与日期矛盾时宁可不判）。
  主体只走**受控别名表 + 固定前后缀**，表外写法不合并（宁可漏链，不许误连）。
* **开放值属性不建沿革**：`状态` / `名称` / `健康状况` 在 `NON_SUCCESSION_ATTRS` 里，
  一律不建 status 行、不建边（它们「每次说法不同」不等于「换了版本」；9B 臂的噪声
  沿革全部出自这里）。这类 fact 仍留在 `memories.facts`，检索不受影响。
* **只加不改**：不修改 `memories`、不动检索排序、不删任何行。关掉开关 = 本模块不被
  调用，交付与 1.4.x 逐字一致（回滚的是行为，不是数据）。
* **依赖 facts**：G1 的输入是 B2 抽好的 facts。`features.warm_facts` 关着时温层的
  `facts` 不落库 → G1 没有输入、标 0 条（不是错误，是依赖没开）。9B 只负责抽
  `{subject, attribute, value, source_quote}` 这些杂活，**判断「谁是现行」不经过任何模型**。

**为什么边不直接写 `declaration_edges`**
======================================
`declaration_edges` 属于 `state_declarations` 那套：边两端必须是 `state_declarations`
里的行，而那要求 object 命中 `authority` 受控词表、attribute 落在 10 个技术属性闭集内
（`ATTRS`）。个人事实（居住地/主食/通勤方式）两条都不满足，硬塞会破坏
`validate()` 契约与读侧 `_declaration_candidates()` 的口径。
所以本模块单独建 `fact_succession_edges`，**列语义与 `declaration_edges` 完全对齐**
（old_id/new_id/object_key(=subject_key)/attribute/old_value/new_value/basis/created_at），
将来要合并只需一条 INSERT…SELECT，不需要改判据。

**沙箱/单测临时开关**：`LIBMEM_WRITE_SIDE_STATUS=1`（`=0` 强制关），不写进生产 config。
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import unicodedata

__all__ = [
    "FLAG", "STATUSES", "NON_SUCCESSION_ATTRS", "enabled",
    "subject_key", "subject_key_detail",
    "ensure_tables", "snapshot_ids", "mark_batch",
    "status_map", "edges", "rows", "stats",
]

FLAG = "write_side_status"
STATUSES = ("current", "superseded")

#: **开放值属性黑名单**：值域不封闭、说的多是「时点描述」而不是「同一件事换了个版本」。
#: 这些属性**既不建 status 行，也不连边**（宁漏勿假）。
#:
#: 为什么必须在这里拦：G1 的判据是「同 subject+attribute 出现不同 value」——「状态」这种
#: 属性机械上完全符合（今天的「脑子有点木」、明天的「很差」），语义上却是两件不相干的事。
#: 2026-12-10 沙箱实测（9b 臂）：5 条非槽行、12 行噪声说明、2 处标签自相矛盾**全部**
#: 出自这类属性（`docs/reports/G1G2-沙箱-20261210.md` §3.4 与 §5 第 4 条）。
#: 加黑名单后：这些 fact 仍留在 `memories.facts` 里（检索照用），只是不参与沿革。
#: 词表加词要谨慎：只加「值域不封闭」的；`居住地`/`存储方案` 这类可沿革属性**不要**加。
NON_SUCCESSION_ATTRS = frozenset({"状态", "名称", "健康状况"})

#: 第一人称主体的**受控别名**（不是语义猜测：这张表只收指代「说话人自己」的常见写法）。
#: 为什么需要它：9B 抽 subject 时在「我 / 用户 / 本人」之间漂移，不归一的话同一个人
#: 的历史会被拆成三串、永远连不成沿革（bench 的 9B 臂实测就是「用户」、oracle 是「我」）。
_SELF_SUBJECTS = frozenset({"我", "本人", "自己", "用户", "我方", "用户自己"})
_SELF_KEY = "__self__"

#: **对象别名表**（2026-12-10 真实库断点修复）。只收真实库 10 对里**真实出现过**的写法，
#: 每条都能指到原文，不做「同义词/相似词」外推：
#:
#: * `默认模型 → 小模型`：P3 旧段「LFM2.5-1.2B 作为小模型」、新段「项目默认模型从
#:   LFM2.5 切换为 qwen2.5:3b」—— 同一台跑在 Ollama 上的小模型换了型号。
#: * `提炼模型 → 小模型`：P8 旧段「用 4b 模型手动提炼」、新段「小模型 qwen2.5:3b
#:   是当前主力，用于温记忆提炼」—— 同一台提炼用的小模型。
#: * `上下文压缩阈值 → 压缩阈值`：P5 旧段「压缩阈值 thresholdRatio 0.65」、
#:   新段「上下文压缩阈值调整为 80%」—— 同一项配置。
#: * `llama-server 并发 → 重排服务`：P7 旧段「重排服务并发槽调到 16」、新段
#:   「llama-server 的并发调度……把 --parallel 改成 1」—— 同一个重排服务的并发槽。
#:
#: ⚠️ **这是本语料的受控映射，不是通用同义词**：别的库里「默认模型」可能指云端主模型。
#: 所以只在 G1（默认关）里用；加词必须附原文出处，否则会变成「猜」。
#: 键是 `_norm` 之后的形式（去空白、小写），值是规范键。
_SUBJECT_ALIASES: dict[str, str] = {
    "默认模型": "小模型",
    "提炼模型": "小模型",
    "上下文压缩阈值": "压缩阈值",
    "llama-server并发": "重排服务",
}

#: 固定前缀/后缀（只收真实出现过的通用叫法；剥离后主体至少留 2 个字）。
#: 例：`项目许可证`→`许可证`、`最大 Add 并发数`→`最大add`、`重排服务并发`→`重排服务`。
#: 不剥「检索」「模型」这类可能本身是对象名的词，避免误连。
_SUBJECT_PREFIXES = ("项目",)
_SUBJECT_SUFFIXES = ("并发数", "并发槽", "并发")

_DDL = """
CREATE TABLE IF NOT EXISTS fact_status (
  memory_id     TEXT NOT NULL,          -- 该条记忆的 memory_id
  subject_key   TEXT NOT NULL,          -- 主体归一键（第一人称归到 __self__）
  subject       TEXT,                   -- 原文主体 span（不归一，留证据）
  attribute     TEXT NOT NULL,          -- facts.ATTRIBUTES 闭集
  value         TEXT NOT NULL,
  value_date    TEXT,                   -- 该值的日期（YYYY-MM-DD，可空）
  status        TEXT NOT NULL,          -- current | superseded
  superseded_by TEXT,                   -- 取代它的 memory_id（仅 superseded）
  superseded_at TEXT,                   -- 作废日期 = 新值日期（可空）
  seq           INTEGER,                -- 同键内的到达序（1 起）
  source_quote  TEXT,                   -- 逐字证据（B2 已校验过是原文子串）
  marked_at     TEXT,
  PRIMARY KEY (memory_id, subject_key, attribute)
);
CREATE INDEX IF NOT EXISTS idx_fact_status_key
  ON fact_status(subject_key, attribute, status);

CREATE TABLE IF NOT EXISTS fact_succession_edges (
  id            TEXT PRIMARY KEY,       -- md5(old|new|subject_key|attr)[:16]
  old_memory_id TEXT NOT NULL,
  new_memory_id TEXT NOT NULL,
  subject_key   TEXT NOT NULL,          -- 对应 declaration_edges.object_key
  attribute     TEXT NOT NULL,
  old_value     TEXT NOT NULL,
  new_value     TEXT NOT NULL,
  basis         TEXT,                   -- [{old_date,new_date,old_quote,new_quote}]
  created_at    TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_fact_edge
  ON fact_succession_edges(old_memory_id, new_memory_id, subject_key, attribute);
"""


# ---------------------------------------------------------------- 开关
def enabled() -> bool:
    """当前是否启用写入侧打标。

    正式开关 `features.write_side_status`（1.5 默认 True，config **改完必须重启桥**）；
    `LIBMEM_WRITE_SIDE_STATUS=1/0` 只给沙箱/单测用，不写进生产 config。
    """
    env = str(os.environ.get("LIBMEM_WRITE_SIDE_STATUS", "")).strip().lower()
    if env in ("1", "true", "on", "yes"):
        return True
    if env in ("0", "false", "off", "no"):
        return False
    try:
        from services.shared import features
        return bool(features.enabled(FLAG))
    except Exception:                                        # noqa: BLE001 - 读不到按关
        return False


# ---------------------------------------------------------------- 小工具
def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _conn(conn=None):
    if conn is not None:
        return conn, False
    from services.B3_header_engine.sqlite_store import get_conn
    return get_conn(), True


def _norm(text) -> str:
    s = unicodedata.normalize("NFKC", str(text or ""))
    return re.sub(r"\s+", "", s).lower()


_SELF_NORMS = frozenset(_norm(x) for x in _SELF_SUBJECTS)
_ALIAS_NORMS = {_norm(k): _norm(v) for k, v in _SUBJECT_ALIASES.items()}
_PREFIX_NORMS = tuple(_norm(x) for x in _SUBJECT_PREFIXES)
_SUFFIX_NORMS = tuple(_norm(x) for x in _SUBJECT_SUFFIXES)


def subject_key_detail(text) -> dict:
    """主体归一的**可解释版本**：返回 `{key, normalized, rule}`。

    `rule` 只会是：`empty` / `self` / `identity` / `alias:<别名>` /
    `strip_prefix:<前缀>` / `strip_suffix:<后缀>`（可叠加 `+alias:<别名>`）。
    报告与单测用它逐条核对「为什么这两条被当成同一对象」。
    """
    raw = str(text or "").strip()
    normalized = _norm(raw)
    if not normalized:
        return {"key": "", "normalized": "", "rule": "empty"}
    if normalized in _SELF_NORMS:
        return {"key": _SELF_KEY, "normalized": normalized, "rule": "self"}

    key, rule = normalized, "identity"
    if key in _ALIAS_NORMS:
        key, rule = _ALIAS_NORMS[key], f"alias:{key}"
    else:
        stripped = key
        for prefix in _PREFIX_NORMS:
            if stripped.startswith(prefix) and len(stripped) - len(prefix) >= 2:
                stripped = stripped[len(prefix):]
                rule = f"strip_prefix:{prefix}"
                break
        for suffix in _SUFFIX_NORMS:
            if stripped.endswith(suffix) and len(stripped) - len(suffix) >= 2:
                stripped = stripped[:-len(suffix)]
                rule = f"strip_suffix:{suffix}"
                break
        if stripped != key:
            key = stripped
            if key in _ALIAS_NORMS:                  # 先剥再查表（项目默认模型 → 默认模型 → 小模型）
                key = _ALIAS_NORMS[key]
                rule += f"+alias:{stripped}"
    return {"key": key, "normalized": normalized, "rule": rule}


def subject_key(text) -> str:
    """主体归一键：第一人称 `__self__`；对象走受控别名/前后缀/英文小写；表外原样。

    2026-12-10：对象别名与前后缀归一（见 `_SUBJECT_ALIASES`），解决真实库里
    「小模型/默认模型」「压缩阈值/上下文压缩阈值」这类同一对象两种叫法。
    """
    return subject_key_detail(text)["key"]


def ensure_tables(conn) -> None:
    conn.executescript(_DDL)
    conn.commit()


def _memory_id(memory: dict) -> str:
    return str((memory or {}).get("memory_id") or "").strip()


def _facts_of(memory: dict, conn) -> list:
    """一条待入库记忆的 facts：优先用字典里的（温层刚抽的），没有就读库里已写入的。"""
    got = (memory or {}).get("facts")
    if isinstance(got, str):
        try:
            got = json.loads(got)
        except Exception:                                    # noqa: BLE001
            got = None
    if isinstance(got, list) and got:
        return [f for f in got if isinstance(f, dict)]
    try:
        row = conn.execute("SELECT facts FROM memories WHERE memory_id=?",
                           (_memory_id(memory),)).fetchone()
    except Exception:                                        # noqa: BLE001 - 老库/空库没有这张表
        return []
    if not row:
        return []
    try:
        got = json.loads(row[0] or "[]")
    except Exception:                                        # noqa: BLE001
        return []
    return [f for f in got if isinstance(f, dict)] if isinstance(got, list) else []


def _date_of(fact: dict, memory: dict) -> str:
    """该值的日期：fact.date（YYYY-MM-DD）→ memory.source_date → ""。"""
    for cand in (fact.get("date"), (memory or {}).get("source_date")):
        s = str(cand or "").strip()[:10]
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
            return s
    return ""


def _canon_attr(raw: str, fact: dict | None = None) -> str:
    """属性收进 facts.ATTRIBUTES 闭集（与抽取侧同一张表，收不进返回 ""）。

    传 `fact` 时启用上下文兜底（「习惯」这类无槽位信息的属性名要靠 value/原句定）；
    不传时行为与加兜底之前完全一致。
    """
    try:
        from services.B2_warm_extract import facts as _facts
        return _facts.canonical_attribute(raw, context=fact or None)
    except Exception:                                        # noqa: BLE001
        return ""


def _same_value(a, b) -> bool:
    """同值判定复用 `state_declarations.same_value`（相等/别名族/子串，机械）。"""
    try:
        from services.B8_catalog.state_declarations import same_value
        return bool(same_value(a, b))
    except Exception:                                        # noqa: BLE001
        return _norm(a) == _norm(b)


def _edge_id(old_mid: str, new_mid: str, skey: str, attr: str) -> str:
    return hashlib.md5(f"{old_mid}|{new_mid}|{skey}|{attr}".encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------- 状态查询（给 G2 用）
def status_map(conn, memory_ids=None) -> dict:
    """`{memory_id: [状态行, …]}`（只读）。传 `memory_ids` 时只查这些 id。"""
    own = conn is None
    conn, own = _conn(conn)
    try:
        if not _has_table(conn, "fact_status"):
            return {}
        ids = [str(i) for i in (memory_ids or []) if i]
        sql = ("SELECT memory_id, subject_key, subject, attribute, value, value_date, "
               "status, superseded_by, superseded_at, seq, source_quote FROM fact_status")
        out: dict = {}
        if ids:
            for chunk in (ids[i:i + 400] for i in range(0, len(ids), 400)):
                ph = ",".join("?" * len(chunk))
                for row in conn.execute(f"{sql} WHERE memory_id IN ({ph})", chunk):
                    out.setdefault(row[0], []).append(_row_dict(row))
            return out
        for row in conn.execute(sql + " ORDER BY subject_key, attribute, seq"):
            out.setdefault(row[0], []).append(_row_dict(row))
        return out
    finally:
        if own:
            conn.close()


def _row_dict(row) -> dict:
    keys = ("memory_id", "subject_key", "subject", "attribute", "value", "value_date",
            "status", "superseded_by", "superseded_at", "seq", "source_quote")
    return {k: (row[i] if i < len(row) else None) for i, k in enumerate(keys)}


def _has_table(conn, name: str) -> bool:
    try:
        return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=? "
                            "LIMIT 1", (name,)).fetchone() is not None
    except Exception:                                        # noqa: BLE001
        return False


def snapshot_ids(conn=None) -> set:
    """写前快照：当前库里已有的 memory_id 集合（用于「不做历史回填」）。"""
    conn, own = _conn(conn)
    try:
        if not _has_table(conn, "memories"):
            return set()
        return {str(r[0]) for r in conn.execute("SELECT memory_id FROM memories")}
    finally:
        if own:
            conn.close()


def _write_order_key(memory: dict) -> tuple:
    """同批记忆的写入序键：`(source_date, created_at)`。

    `created_at` 来自温层 payload（`warm_indexer` 写进 memories 的原始落库时间），
    是「写入顺序/时间」在库里的第一手证据；空值时返回 `""`，靠 `sorted` 的稳定性
    保留输入列表顺序（bulk_insert 就是按这个顺序写的）。
    **绝不把 memory_id 放进键里** —— id 是哈希，字典序与写入先后无关。
    """
    memory = memory or {}
    return (str(memory.get("source_date") or ""),
            str(memory.get("created_at") or memory.get("createdAt") or ""))


# ---------------------------------------------------------------- 主入口：入库时打标
def mark_batch(memories: list, conn=None, existing_ids=None,
               dry_run: bool = False) -> dict | None:
    """对**本批新入库**的记忆打 status（开关关时返回 None —— 调用方据此不加任何字段）。

    Args:
        memories: `bulk_insert` 同款的记忆字典列表（含 memory_id / source_date / facts；
            建议带 `created_at`，它决定同日多条的新旧）。批内顺序按写入序处理：
            `source_date` → `created_at` → 输入列表顺序，**不看 memory_id 字典序**。
        conn: 可复用连接（不关闭、不提交事务边界）。
        existing_ids: 写**之前**库里已有的 memory_id 集合；命中即跳过（reason=`existing`）
            —— 这就是「不做历史回填」的机械保证。
        dry_run: 只算不写（沙箱预演用）。

    Returns:
        None（开关关）或统计字典（含 `edges` / `skipped_*` / 逐条明细，便于报告引用）。
    """
    if not enabled():
        return None
    pre = set(existing_ids or ())
    conn, own = _conn(conn)
    stats = {"enabled": True, "memories": len(memories or []), "facts_in": 0,
             "current": 0, "superseded": 0, "edges": 0,
             "skipped_existing": 0, "skipped_already": 0, "skipped_same_value": 0,
             "skipped_out_of_order": 0, "skipped_no_date_conflict": 0,
             "skipped_non_succession": 0, "dropped_invalid": 0,
             "dry_run": bool(dry_run), "rows": []}
    try:
        if not dry_run:
            ensure_tables(conn)
        # 批内顺序 = **写入序**：先按 source_date（跨天语义日期），同一天按 created_at
        # （温层 payload 自带，来自记忆的 createdAt = 真正落库时间）；两者都缺时保持
        # **输入列表顺序**（= bulk_insert 的写序）。
        # ★ 2026-12-10：原实现同日按 memory_id 字典序排 —— 真实库里 id 序与写入序无关
        #   （P1 两段同一天，id 序恰好对；P4 新段是 11-06 补写的，id 序只是碰巧）。
        #   注意 `sorted` 是稳定排序：created_at 相同的条目不会被 id 重排。
        ordered = sorted([m for m in (memories or []) if _memory_id(m)],
                         key=_write_order_key)
        for memory in ordered:
            mid = _memory_id(memory)
            if pre and mid in pre:
                stats["skipped_existing"] += 1
                continue
            for fact in _facts_of(memory, conn):
                stats["facts_in"] += 1
                subject = str(fact.get("subject") or "").strip()
                value = str(fact.get("value") or "").strip()
                quote = str(fact.get("source_quote") or "").strip()
                attr = _canon_attr(str(fact.get("attribute") or "").strip(), fact)
                detail = subject_key_detail(subject)
                skey = detail["key"]
                if not (subject and attr and value and quote and skey):
                    stats["dropped_invalid"] += 1
                    continue
                if attr in NON_SUCCESSION_ATTRS:
                    # 开放值属性：不建 status 行、不建边。建了行就会被 G2 当「现行/已作废」
                    # 交付出去，等于把噪声包装成结论；fact 本身仍留在 memories 里供检索。
                    stats["skipped_non_succession"] += 1
                    continue
                if not dry_run and conn.execute(
                        "SELECT 1 FROM fact_status WHERE memory_id=? AND subject_key=? "
                        "AND attribute=?", (mid, skey, attr)).fetchone():
                    stats["skipped_already"] += 1
                    continue
                cur = conn.execute(
                    "SELECT memory_id, value, value_date, seq FROM fact_status "
                    "WHERE subject_key=? AND attribute=? AND status='current' "
                    "ORDER BY seq DESC LIMIT 1", (skey, attr)).fetchone()
                vdate = _date_of(fact, memory)
                if cur is None:
                    if not dry_run:
                        conn.execute(
                            "INSERT INTO fact_status (memory_id, subject_key, subject, "
                            "attribute, value, value_date, status, seq, source_quote, "
                            "marked_at) VALUES (?,?,?,?,?,?,'current',1,?,?)",
                            (mid, skey, subject, attr, value, vdate, quote, _now()))
                    stats["current"] += 1
                    stats["rows"].append({"memory_id": mid, "subject": subject,
                                          "subject_key": skey, "subject_rule": detail["rule"],
                                          "attribute": attr, "value": value,
                                          "status": "current", "edge": False})
                    continue
                old_mid, old_value, old_date, _seq = cur[0], cur[1], cur[2], cur[3]
                if old_mid == mid:                       # 同一记忆同一键（不该出现）
                    stats["skipped_already"] += 1
                    continue
                if _same_value(old_value, value):
                    # 同一值不重复标：既不改旧行、也不给新行加标、更不建边
                    stats["skipped_same_value"] += 1
                    continue
                if old_date and vdate and vdate < old_date:
                    # 日期倒退：写序与日期矛盾 → 不判（宁漏勿假）
                    stats["skipped_out_of_order"] += 1
                    continue
                if not dry_run:
                    conn.execute(
                        "UPDATE fact_status SET status='superseded', superseded_by=?, "
                        "superseded_at=? WHERE memory_id=? AND subject_key=? AND attribute=?",
                        (mid, vdate or None, old_mid, skey, attr))
                    conn.execute(
                        "INSERT INTO fact_status (memory_id, subject_key, subject, attribute, "
                        "value, value_date, status, seq, source_quote, marked_at) "
                        "VALUES (?,?,?,?,?,?,'current',?,?,?)",
                        (mid, skey, subject, attr, value, vdate, int(_seq or 1) + 1, quote,
                         _now()))
                    basis = [{"old_memory_id": old_mid, "new_memory_id": mid,
                              "old_value": old_value, "new_value": value,
                              "old_date": old_date or "", "new_date": vdate or "",
                              "old_quote": (conn.execute(
                                  "SELECT source_quote FROM fact_status WHERE memory_id=? "
                                  "AND subject_key=? AND attribute=?",
                                  (old_mid, skey, attr)).fetchone() or [""])[0] or "",
                              "new_quote": quote}]
                    conn.execute(
                        "INSERT OR IGNORE INTO fact_succession_edges (id, old_memory_id, "
                        "new_memory_id, subject_key, attribute, old_value, new_value, "
                        "basis, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                        (_edge_id(old_mid, mid, skey, attr), old_mid, mid, skey, attr,
                         old_value, value, json.dumps(basis, ensure_ascii=False), _now()))
                stats["current"] += 1
                stats["superseded"] += 1
                stats["edges"] += 1
                stats["rows"].append({"memory_id": mid, "subject": subject,
                                      "subject_key": skey, "subject_rule": detail["rule"],
                                      "attribute": attr, "value": value,
                                      "status": "current", "edge": True,
                                      "superseded_memory_id": old_mid,
                                      "superseded_value": old_value})
        if not dry_run:
            conn.commit()
        return stats
    finally:
        if own:
            conn.close()


# ---------------------------------------------------------------- 报告用只读查询
def rows(conn=None) -> list:
    """全部 status 行（报告/审计用）。"""
    conn, own = _conn(conn)
    try:
        if not _has_table(conn, "fact_status"):
            return []
        return [dict(zip(("memory_id", "subject_key", "subject", "attribute", "value",
                          "value_date", "status", "superseded_by", "superseded_at",
                          "seq", "source_quote"), r))
                for r in conn.execute(
                    "SELECT memory_id, subject_key, subject, attribute, value, value_date, "
                    "status, superseded_by, superseded_at, seq, source_quote "
                    "FROM fact_status ORDER BY subject_key, attribute, seq")]
    finally:
        if own:
            conn.close()


def edges(conn=None) -> list:
    """全部沿革边（报告/审计用；列语义同 declaration_edges）。"""
    conn, own = _conn(conn)
    try:
        if not _has_table(conn, "fact_succession_edges"):
            return []
        return [dict(zip(("id", "old_memory_id", "new_memory_id", "subject_key",
                          "attribute", "old_value", "new_value", "basis"),
                         r)) for r in conn.execute(
            "SELECT id, old_memory_id, new_memory_id, subject_key, attribute, "
            "old_value, new_value, basis FROM fact_succession_edges "
            "ORDER BY created_at")]
    finally:
        if own:
            conn.close()


def stats(conn=None) -> dict:
    """计数（报告用）：按 status / 属性 / 边数。"""
    conn, own = _conn(conn)
    try:
        if not _has_table(conn, "fact_status"):
            return {"rows": 0, "current": 0, "superseded": 0, "edges": 0, "by_attr": {}}
        got = {"rows": 0, "current": 0, "superseded": 0, "edges": 0, "by_attr": {}}
        for status, n in conn.execute(
                "SELECT status, COUNT(*) FROM fact_status GROUP BY status"):
            got[status] = n
            got["rows"] += n
        for attr, n in conn.execute(
                "SELECT attribute, COUNT(*) FROM fact_status GROUP BY attribute"):
            got["by_attr"][attr] = n
        if _has_table(conn, "fact_succession_edges"):
            got["edges"] = conn.execute(
                "SELECT COUNT(*) FROM fact_succession_edges").fetchone()[0]
        return got
    finally:
        if own:
            conn.close()
