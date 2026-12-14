# -*- coding: utf-8 -*-
"""B8 · 状态声明（WP3.1 声明优先，2026-12-04）

**为什么有它**（外部问诊结论，见 `docs/reports/WP3.1-外部问诊回复-声明优先-20261204.md`）
============================================================================
事后从「事件日志摘要」反推「值被改过」是病态反问题：摘要已把言语行为压平成事件提及。
改为**写入时从原始轮次抽状态声明**，只从声明建边、无声明不出状态头。

本模块只做三件事（全部机械可复核）：
1. **声明 schema**：object 必须命中受控词表（`B8_catalog.authority.resolve`）；
   attribute 闭集（10 个）；value 按属性值域类型校验；speech_act 五选一，
   **只有 declare/mutate 落表**（narrate/hypothesize/procedure 一律不落，宁漏勿假）。
2. **存表**：`state_declarations`（只加，不改 memories）；声明同时存 **scope**
   （`prod|test|lab|history|unknown`，由证据句规则推断，见 `infer_scope`）。
3. **建边**：同 object + 同 attribute + 类型化值不同 + 时间先后 + 后条是 mutate 或显式
   supersedes 引用 → 写 `declaration_edges`。查表相等，不做语义判断。
   `build_edges(scope_gate=True)` 打开 A 的范围闸门：**只在同 scope 且 scope=prod 时建边**
   （unknown 不建边——宁漏勿假；默认关，保持旧行为）。
   2026-12-06 补：`build_edges(include_declare=True)` 允许同 scope 的后条 `declare` 也接链
   （默认关；1.4.6 就是 declare，不接会让状态头「现行」停在旧值）；建边前过
   `same_value()`，相等 / 别名族（bge↔bge-reranker-v2-m3）/ 一方是另一方子串（短者 ≥3 字）
   都算同值、不建边（避免把粗/细写法当换值，把仍在用的值标成「已作废」）。
   2026-12-06 再补（主体隔离）：泛称对象（`许可` 属性 / `_G3_NARROW` 里的对象，如「许可证」）
   一句「改了」只能证明**某个**许可证改了，不能证明是同一件事——这类边要求 old/new 的
   主体（owner_raw / subject）**非空且一致**，否则不建边（`build_edges(owner_gate=True)`，
   默认开）；其余对象的边也要求主体一致或都为空。另提供 `chain_tail()`：从一条声明沿
   `declaration_edges` 走到没有后继的链尾（同 object_key+attribute+scope），供状态头把
   「现行」定在链尾，而不是停在命中的旧声明。

**存量隔离**：`succession` / `succession_v2` 的旧边（97 候选里那批）标 `unverified`，
不再作为状态头依据（只加不删，数据是资产）。

**开关**：`features.state_declarations`（默认 False）控制是否启用「写入时抽声明」；
本模块的插入/建边是显式命令，不受开关影响（数据资产），交付路径才受开关控制。
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import unicodedata

__all__ = [
    "ATTRS", "SPEECH_OK", "GROUND_LEVELS", "GROUND_LEVELS_OPT_IN",
    "SCOPES", "SCOPE_RULES", "infer_scope", "demote_older_prod",
    "ensure_table", "validate", "grounded", "same_value",
    "owner_key", "chain_tail",
    "insert_declarations",
    "build_edges", "mark_legacy_unverified", "stats",
]

#: 闭集属性 → 值域类型（外部问诊 §三；不许自由命名）
ATTRS = {
    "版本": "version",
    "数量": "number_unit",
    "路径": "path",
    "开关": "bool",
    "选型": "selection",
    "阈值": "number_unit",
    "调度": "schedule",
    "名称": "name",
    "状态": "status_enum",
    "许可": "license",
}

#: 言语行为枚举（外部问诊 §三）；只有前两个入表
SPEECH_ACT = ("declare", "mutate", "narrate", "hypothesize", "procedure")
SPEECH_OK = ("declare", "mutate")

#: 声明范围（WP3.1 A，2026-12-06）：只用于「这条值属于哪个世界」的判定。
#: 别和 authority.scope（general/private）混用——那个是馆藏可见域，这个是运行环境。
SCOPES = ("prod", "test", "lab", "history", "unknown")
SCOPE_DEFAULT = "unknown"

#: 范围标记词（闭集，纯字符串匹配，不做语义推断）。
#: prod 是唯一可建边的范围；test/lab = 测试端/实验台；history = 回顾旧事。
_SCOPE_MARKERS = {
    "prod": ("生产环境", "生产端", "生产库", "生产服务", "生产", "线上环境", "线上",
             "正式环境", "正式版", "已上生产", "已上线"),
    "test": ("测试端", "测试环境", "测试库", "测试机", "测试服", "测试分支"),
    "lab": ("实验台", "实验环境", "实验室", "lab", "LAB"),
    "history": ("那天", "当天", "回顾", "复盘", "历史上", "历史"),
}

_UNIT = r"(?:条|个|次|秒|分钟|小时|天|周|月|年|%|万|k|K|MB|GB|ms|毫秒|token|tokens|题|轮|版|份|页|人|核|层|倍|元|字|行|词|位|分|点|字符|项|个月|个百分点|B)"
_PATTERNS = {
    "version": re.compile(r"^(?:[vV]?\d+(?:\.\d+){0,3}|build\s*\d+)$"),
    "number_unit": re.compile(
        r"^(?:[<>]=?)?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?\s*" + _UNIT + r"?$"
        r"|^\d+(?:\.\d+)?\s*[~\-]\s*\d+(?:\.\d+)?\s*" + _UNIT + r"?$"),
    "path": re.compile(r"^(?:[A-Za-z]:[\\/]|[\\/]|\.{1,2}[\\/])|[\w.\-]+[\\/][\w.\-]+"),
    "bool": re.compile(r"^(?:开启|关闭|启用|禁用|开|关|true|false|on|off|1|0|是|否)$", re.I),
    "selection": re.compile(r"^\S{1,40}$"),
    "schedule": re.compile(r"(?:每|每天|每周|每月|每轮|\d)"),
    "name": re.compile(r"^\S{1,40}$"),
    "status_enum": re.compile(r"^(?:开启|关闭|启用|禁用|进行中|已完成|待定|上线|下线|生效|已生效|失效|删除|已删除|保留|默认|是|否|ok|OK)$"),
    "license": re.compile(r"^\S{1,24}$"),
}

_DDL = """
CREATE TABLE IF NOT EXISTS state_declarations (
  id              TEXT PRIMARY KEY,   -- md5(memory_id|object_key|attr|value|speech_act)[:16]
  memory_id       TEXT NOT NULL,
  object          TEXT NOT NULL,      -- 规范名；provisional 时为原文归一写法
  object_status   TEXT DEFAULT 'canonical',  -- canonical（词表内）/ provisional（长尾）
  object_key      TEXT NOT NULL,      -- 归一键（查表相等用）
  attribute       TEXT NOT NULL,      -- 闭集
  value           TEXT NOT NULL,
  value_type      TEXT NOT NULL,
  speech_act      TEXT NOT NULL,      -- declare / mutate（其余不落表）
  effective_time  TEXT NOT NULL,      -- ISO
  content_path    TEXT,               -- 证据：原文文件
  char_start      INTEGER,
  char_end        INTEGER,
  source_turn     TEXT,               -- 冷库原始轮次 id（date#id）
  subject         TEXT,               -- 原文主体 span（G3：谁的版本/许可/条数）
  object_raw      TEXT,               -- 原文里的对象 span（G1 抽取式接地）
  owner_raw       TEXT,               -- 原文里的主体 span（同 subject，云端口径）
  kind            TEXT,               -- 实体类型（8 类，来自抽取）
  scope           TEXT DEFAULT 'unknown',  -- prod|test|lab|history|unknown（A 范围规则）
  created_at      TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_decl_uniq ON state_declarations(id);
CREATE INDEX IF NOT EXISTS idx_decl_var ON state_declarations(object_key, attribute, effective_time);

CREATE TABLE IF NOT EXISTS declaration_edges (
  id            TEXT PRIMARY KEY,     -- md5(old_id|new_id)[:16]
  old_decl_id   TEXT NOT NULL,
  new_decl_id   TEXT NOT NULL,
  object_key    TEXT NOT NULL,
  attribute     TEXT NOT NULL,
  old_value     TEXT NOT NULL,
  new_value     TEXT NOT NULL,
  basis         TEXT,                 -- [{id, speech_act, effective_time}]
  created_at    TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_decl_edge ON declaration_edges(old_decl_id, new_decl_id);
"""


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _key(text: str) -> str:
    from services.B8_catalog.authority import _key as auth_key
    return auth_key(text or "")


_ATTR_SUFFIXES = ("选型", "版本", "开关", "状态", "数量", "路径", "许可", "阈值", "调度", "名称")

#: 泛化词不作为对象（长尾也不能收）
_GENERIC_OBJECTS = {"记忆", "系统", "配置", "方案", "内容", "项目", "事情", "东西", "数据",
                    "信息", "功能", "问题", "状态", "结果", "过程", "内容", "文本"}


#: G3 窄口径：这些「属性名词化/泛称」必须带原文主体，否则降 provisional（不建边）。
#: 2026-12-06 A：按工程备忘扩到 7 个（补「提示词策略」「检索池」——两者都有同名不同物风险，
#: 如提示词策略 v6（产品）vs v1.1（评测）、检索池 30（重排池）vs 250（候选池））。
_G3_NARROW = {"许可证", "默认条数", "工具数量", "交付条数", "向量源",
              "提示词策略", "检索池"}


def plausible_object(name: str) -> bool:
    """长尾对象的最低门槛：2~6 个汉字/字母/数字，不含空白与标点，不是泛化词（更长的多半是句子）。"""
    import re as _re
    name = (name or "").strip()
    if not (2 <= len(name) <= 6):
        return False
    if name in _GENERIC_OBJECTS:
        return False
    return bool(_re.fullmatch(r"[\u4e00-\u9fa5A-Za-z0-9·\-]+", name))


def _object_canonical(name: str) -> str:
    """对象必须命中受控词表：返回规范名；不命中返回 ""（不落表）。

    v4（2026-12-05 标定）：模型常把属性拼进对象名（「重排模型选型」「去重默认开关」），
    这里机械剥掉尾部属性词再查一次词表；仍不命中才拒绝。
    """
    from services.B8_catalog.authority import resolve
    name = (name or "").strip()
    if not name:
        return ""
    hit = resolve(name)
    if isinstance(hit, dict) and hit.get("canonical"):
        return str(hit["canonical"])
    stripped = name
    for suffix in _ATTR_SUFFIXES:
        if stripped.endswith(suffix) and len(stripped) > len(suffix):
            stripped = stripped[: -len(suffix)].strip()
            break
    if stripped and stripped != name:
        hit = resolve(stripped)
        if isinstance(hit, dict) and hit.get("canonical"):
            return str(hit["canonical"])
    return ""


_OPEN_STATUS = re.compile(r"^[\u4e00-\u9fa5A-Za-z0-9]{2,8}$")


def _value_ok(attr: str, value: str) -> tuple[bool, str]:
    vtype = ATTRS.get(attr)
    if not vtype:
        return False, f"属性不在闭集：{attr}"
    value = (value or "").strip().strip("`'\"“”。，, ")
    for prefix in ("约", "大约", "≈", "~", "～"):
        if value.startswith(prefix):
            value = value[len(prefix):].strip()
    if not value:
        return False, "值为空"
    if vtype == "status_enum" and not _PATTERNS[vtype].search(value) and _OPEN_STATUS.search(value):
        return True, "status_open"      # 状态是开放集：2~8 字无标点即收，但标 status_open
    if not _PATTERNS[vtype].search(value):
        return False, f"值不符合 {attr} 的值域（{vtype}）：{value}"
    return True, vtype


def ensure_table(conn) -> None:
    conn.executescript(_DDL)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(state_declarations)")]
    if "subject" not in cols:
        conn.execute("ALTER TABLE state_declarations ADD COLUMN subject TEXT")
        conn.commit()
    for extra in ("object_raw", "owner_raw", "kind"):
        if extra not in cols:
            conn.execute(f"ALTER TABLE state_declarations ADD COLUMN {extra} TEXT")
            conn.commit()
    if "object_status" not in cols:
        conn.execute("ALTER TABLE state_declarations ADD COLUMN object_status TEXT DEFAULT 'canonical'")
        conn.commit()
    if "scope" not in cols:
        conn.execute("ALTER TABLE state_declarations ADD COLUMN scope TEXT DEFAULT 'unknown'")
        conn.commit()


def mark_legacy_unverified(conn) -> dict:
    """存量旧边隔离：给 succession_v2 加 status 列并全部标 unverified（只加不删）。"""
    out = {"succession_v2_marked": 0}
    has = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='succession_v2'").fetchone()
    if not has:
        return out
    cols = [r[1] for r in conn.execute("PRAGMA table_info(succession_v2)")]
    if "status" not in cols:
        conn.execute("ALTER TABLE succession_v2 ADD COLUMN status TEXT DEFAULT 'unverified'")
    total = conn.execute("SELECT COUNT(*) FROM succession_v2").fetchone()[0]
    conn.execute("UPDATE succession_v2 SET status='unverified'")
    out["succession_v2_marked"] = total   # 隔离覆盖的行数（不删行）
    conn.commit()
    return out


_ATTR_REMAP = {"许可证": {"选型": "许可", "名称": "许可"},
               "重排模型": {"名称": "选型"},
               "提炼模型": {"名称": "选型"},
               "向量源": {"名称": "选型"}}


def normalize_attr(object_name: str, attribute: str) -> str:
    """按对象做属性归一（受控小表，不是自由映射）。"""
    obj = str(object_name or "").strip()
    attr = str(attribute or "").strip()
    for key, mapping in _ATTR_REMAP.items():
        if key in obj and attr in mapping:
            return mapping[attr]
    return attr


def validate(decl: dict, allow_provisional: bool = False) -> tuple[bool, str]:
    """校验一条声明。返回 (是否可落表, 理由)。

    allow_provisional=True：对象未命中词表时，只要像具体名词（2~12 字、非泛化词）
    就允许落库（object_status=provisional），但**不参与建边**（建边只认 canonical）。
    """
    for key in ("memory_id", "object", "attribute", "value", "speech_act"):
        if not str(decl.get(key) or "").strip():
            return False, f"缺字段：{key}"
    speech = str(decl.get("speech_act") or "").strip()
    if speech not in SPEECH_ACT:
        return False, f"speech_act 不在枚举：{speech}"
    if speech not in SPEECH_OK:
        return False, f"非 declare/mutate（{speech}），不落表（宁漏勿假）"
    attr = normalize_attr(str(decl.get("object") or ""), str(decl.get("attribute") or ""))
    ok, why = _value_ok(attr, str(decl.get("value") or ""))
    if not ok:
        return False, why
    if not _object_canonical(str(decl.get("object") or "")):
        if not (allow_provisional and plausible_object(str(decl.get("object") or ""))):
            return False, f"对象不在受控词表：{decl.get('object')}"
    return True, "ok"


#: 接地证据级别（2026-12-05 P1 分级）
#:
#: - strong：同句「值 + 状态标记」= 强证据（v4 现状口径，标记词表按归因报告补全）；
#: - judgment：结构证据（判断句「是/=/为 + 值」、属性锚、计数句、对象+值相邻、配置赋值、
#:   单字布尔值的状态语境）——都是「现在是什么」的机械形态，不靠计划义动词；
#: - medium：同段「值 + 标记」相邻两句、字距 ≤60，且**没有未来时/计划义标记**（否则拒）。
#: - table：表格行证据（默认**不开**，保留 v4「表格行一票否决」现状；见报告 P1）。
GROUND_LEVELS = ("strong", "judgment", "medium")
GROUND_LEVELS_OPT_IN = ("table",)

#: 状态断言标记（强证据）：同句同时出现「值 + 这些词之一」才算声明。
#: 每个词都是「状态/变更已完成」义；「准备/计划/将要/下一步」这类计划义词**不**在此表。
_MARKERS = (
    "现在", "当前", "目前", "已经", "已改为", "已设", "改为", "改成", "设为",
    "设置为", "换回", "换成", "推翻", "统一为", "定为", "变为", "更新为", "版本是",
    "用的是", "在用的是", "不再用", "停用", "启用", "选用", "决定用", "保留",
    "最终选", "改判", "调整为", "替换为", "上调为", "下调为", "回退到",
    "选定", "最终定", "生效", "调到", "调为", "留着", "不换",
    "变成", "增加", "减少", "降为", "升为", "上调", "下调",
    # —— R1 补充（2026-12-05）：全部是「状态/变更已完成」义，不是「打算做」义 ——
    "升到", "升级到", "冻结", "已冻结", "已实现", "已提交", "已上生产", "已上线",
    "默认", "关着", "开着", "已开", "处于", "仍是", "仍然", "依旧", "一直",
    "来自", "跑的是", "标成", "统一走", "配置开", "不变", "没变", "行为不变",
    "保持", "叫做", "预定叫做",
)

#: 只算「中证据」的决策词：这些词本身不证明「现在是什么」，只能和值在同一段里做辅证。
_MARKERS_MEDIUM_ONLY = ("结论",)

#: 未来时/计划义标记：中证据与结构证据遇到它们一律不当「现在是什么」（R2 的否决条件）。
_PLAN_MARKERS = (
    "接下来", "接着", "准备", "计划", "将要", "待办", "下一步", "即将", "后续",
    "打算", "预计", "建议", "应该", "可以", "如果", "若", "假如", "要是",
    "目标", "暂时", "还没", "待定", "考虑", "讨论", "权衡",
)

#: 强证据句里只否「纯未来」词（「建议/可以」常和已完成陈述同句，如「按交付书建议升到了」，不在此列）
_STRONG_PLAN = (
    "接下来", "接着", "准备", "计划", "将要", "待办", "下一步", "即将", "后续",
    "打算", "预计", "如果", "若", "假如", "要是",
)


def _value_cores(value: str) -> list[str]:
    """取值的核心 token（模型名太长时原文常只写前半段：bge-reranker-v2-m3 → bge）。"""
    value = (value or "").strip()
    cores = [value]
    for sep in ("-", "_", "/", " "):
        if sep in value:
            head = value.split(sep)[0].strip()
            if len(head) >= 3:
                cores.append(head)
    # 短值（3 / 20 / 9B / MIT）本身就是可匹配的 token，不能按长度过滤掉
    return [c for c in dict.fromkeys(cores) if len(c) >= 1]


#: 历史转述/汇总上下文：出现这些词说明可能在「回顾旧事」，需要更强的现在时标记
_HISTORY = ("那天", "当天", "回顾", "汇总", "总结", "覆盖", "复盘", "之前", "此前", "历史上")
_STRONG = ("现在是", "当前是", "现在用", "当前用", "已生效", "已经生效", "现在已经", "目前是")

#: 值写法归一（R5）：同一语义的口语/开关/别名写法（长→短只做机械映射，不做语义猜测）
_VALUE_ALIASES = {
    "开启": ("开", "已开", "打开", "启用", "true", "on", "1"),
    "关闭": ("关", "关着", "关闭", "关掉", "停用", "禁用", "false", "off", "0", "砍掉"),
    "开": ("开启", "已开", "打开", "启用"),
    "关": ("关闭", "关着", "关掉", "停用", "禁用"),
    "已生效": ("已经生效",),
    "已修复": ("已修好", "修好了"),
    "未挂载": ("没挂载", "没有挂载", "未挂上"),
    "未启动": ("没启动", "没有启动", "没起"),
    "全空": ("全为空", "全是空"),
    "summary": ("摘要",),
    "raw": ("原文",),
}

#: 同值别名族（2026-12-06，建边前判「值没变」）：同一模型的粗/细写法不是换值。
#: 只收**可机械确认**的同物写法，不做语义猜测；命中这里或「一方是另一方子串」就不建边。
_VALUE_FAMILIES = (
    ("bge", "bge-reranker-v2-m3"),
)


def _edge_value_norm(value) -> str:
    """建边比较用的值写法归一：NFKC + 去空白 + 小写（不做语义猜测）。"""
    v = unicodedata.normalize("NFKC", str(value or "")).strip().lower()
    return re.sub(r"\s+", "", v)


def _value_synonyms(value: str) -> set[str]:
    """一个值的同值写法集合：自身 + 口语别名（`_VALUE_ALIASES`）+ 模型别名族。"""
    base = _edge_value_norm(value)
    out = {base}
    for canon, aliases in _VALUE_ALIASES.items():
        c = _edge_value_norm(canon)
        als = {_edge_value_norm(a) for a in aliases}
        if base == c:
            out |= als
        elif base in als:
            out.add(c)
            out |= als
    for a, b in _VALUE_FAMILIES:
        na, nb = _edge_value_norm(a), _edge_value_norm(b)
        if base == na:
            out.add(nb)
        elif base == nb:
            out.add(na)
    return out


def same_value(a, b) -> bool:
    """建边前的同值判定（机械，纯字符串）：相等 / 命中别名族 / 一方是另一方子串（短者 ≥3 字）。

    为什么要有它：`bge` 与 `bge-reranker-v2-m3` 是同一模型的粗/细写法，原文说的是
    「不换、保留 bge」；若当成换值建边，状态头会把仍在用的值标成「已作废」。
    子串规则取「短者 ≥3 字」，避免把 `3` 与 `34`、`0` 与 `0.9` 这类数字误判成同值。
    """
    na, nb = _edge_value_norm(a), _edge_value_norm(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    if nb in _value_synonyms(a) or na in _value_synonyms(b):
        return True
    if len(na) >= 3 and na in nb:
        return True
    if len(nb) >= 3 and nb in na:
        return True
    return False


# ---------------------------------------------------------------------------
# 主体隔离（2026-12-06）：同名不同物——「许可证」是泛称，Jina 的 CC 与项目的 MIT
# 不是同一个东西的两个版本，连成一条沿革就是假边。
# ---------------------------------------------------------------------------
#: 主体就是对象本身说不清的那些属性（许可最典型）：一句「许可证改成 MIT」只能证明
#: **某个**许可证改了；没有主体就不许和另一条许可声明连边（宁漏勿假）。
_OWNER_ISOLATED_ATTRS = ("许可",)


def owner_key(text) -> str:
    """主体键（查表相等用）：复用 authority 的归一键（NFKC / 去空白 / 小写）。

    「Jina Reranker v3.5」→ `jinarerankerv3.5`，「bge-m3」→ `bgem3`，不同主体不会撞键。
    """
    return _key(str(text or ""))


def _decl_owner(decl: dict) -> str:
    """一条声明的主体键：`owner_raw`（云端口径）优先，其次 `subject`；都没有 → ""。"""
    return owner_key(decl.get("owner_raw") or decl.get("subject") or "")


def _owner_isolated(object_name, attribute) -> bool:
    """这个「对象/属性」是不是泛称对象——主体不同/缺失就不许连成一条沿革。"""
    return (str(attribute or "").strip() in _OWNER_ISOLATED_ATTRS
            or str(object_name or "").strip() in _G3_NARROW)


def chain_tail(conn, decl_id: str, max_steps: int = 32) -> dict:
    """沿 `declaration_edges` 从 `decl_id` 走到**没有后继的链尾**（WP3.1，2026-12-06）。

    硬条件（三条，全部机械）：
      · 同 `object_key` + 同 `attribute`（同一件可取值的实事）；
      · 同一 `scope`（跨环境的值变化不算沿革，宁可停在中途）；
      · 防环：走过的声明不再走，步数上限 `max_steps`。

    为什么需要它：状态头命中一条**旧声明**时说「现行 = 旧声明的新端」，
    若新端自己还有后继（1.4.5 → 1.4.0 → 1.4.6），现行就停在中间——用户看到的是陈旧值。

    返回 `{"path": [入口, …, 链尾], "tail": 链尾 id, "steps": n, "cycle": bool,
    "stopped_by": "tail"|"cycle"|"limit"|"missing"}`。`path[0]` 一定是入口本身。
    """
    path = [decl_id]
    row = conn.execute(
        "SELECT object_key, attribute, COALESCE(scope,'unknown') FROM state_declarations "
        "WHERE id=?", (decl_id,)).fetchone()
    if row is None:
        return {"path": path, "tail": decl_id, "steps": 0, "cycle": False,
                "stopped_by": "missing"}
    obj_key, attr, scope = row
    seen = {decl_id}
    cycle, steps = False, 0
    while steps < max_steps:
        succ = conn.execute(
            "SELECT n.id FROM declaration_edges e "
            "JOIN state_declarations n ON n.id = e.new_decl_id "
            "WHERE e.old_decl_id=? AND e.object_key=? AND e.attribute=? "
            "AND COALESCE(n.scope,'unknown')=? "
            "ORDER BY n.effective_time DESC", (path[-1], obj_key, attr, scope)).fetchall()
        if not succ:
            break                       # 没有后继 = 链尾（跨 scope 的边在这里自然被挡住）
        nxt = next((r[0] for r in succ if r[0] not in seen), None)
        if nxt is None:
            cycle = True                # 所有后继都走过了 = 环
            break
        path.append(nxt)
        seen.add(nxt)
        steps += 1
    stopped = "cycle" if cycle else ("limit" if steps >= max_steps else "tail")
    return {"path": path, "tail": path[-1], "steps": steps, "cycle": cycle,
            "stopped_by": stopped}

#: 属性锚（R4）：属性本身在句中出现即可当结构证据（不做对象词表匹配）
_ATTR_ANCHORS = {
    "许可": ("许可", "协议", "授权", "license"),
    "版本": ("版本", "version", "版号"),
    "路径": ("路径", "目录", "位置", "根目录", "根：", "存放"),
    "名称": ("名称", "名字", "标签名", "题目", "标题", "叫做", "命名"),
}

#: 计数词（R6）：计数事实本身就是状态
_COUNT_WORDS = ("条", "个", "行", "段", "次", "份", "页", "题", "人", "项", "共", "合计",
                "有", "剩", "最多", "上限", "阈值", "数量", "总量")

#: 英文状态白名单（R3 判断句用）
_EN_STATUS = ("on", "off", "up", "down", "ok", "unloaded", "loaded", "running",
              "stopped", "true", "false", "enabled", "disabled")


def _norm_text(text) -> str:
    """接地比对文本归一：全角→半角（NFKC）+ 去 Markdown 强调/行内代码符号。

    为什么：原文里大量 `**已冻结**`、`` `v1.4` `` 会把「值/标记」切断，属于「值写法差异」，
    不是「没写」；归一后仍是逐字比对，不引入语义猜测。
    """
    t = unicodedata.normalize("NFKC", str(text or ""))
    for ch in ("**", "__", "~~", "`"):
        t = t.replace(ch, "")
    return t


def _ground_value(value) -> str:
    """接地比对用的值：全角→半角、去引号/价格前缀（约/≈/～）。"""
    v = unicodedata.normalize("NFKC", str(value or "")).strip().strip("`'\"“”。，, ")
    for prefix in ("大约", "约", "≈", "~", "～"):
        if v.startswith(prefix):
            v = v[len(prefix):].strip()
            break
    return v


def _scope_sents(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"[。；;！？!?\n]", _norm_text(text)) if s.strip()]


def _scope_hits(sent: str, token: str) -> list[int]:
    out, i = [], sent.find(token)
    while i >= 0:
        out.append(i)
        i = sent.find(token, i + 1)
    return out


def _scope_rank(scope: str) -> int:
    """同字距时非生产优先：宁可标 test/history，也不把测试端值误当生产（保守）。"""
    return 1 if scope == "prod" else 0


def _scope_from_text(text: str, value: str) -> str:
    """单段文本内推断范围：按值的出现顺序找「值 -> 分句 -> 整句」里最近的标记。

    为什么按出现顺序而不是全局最近：一段话里可能同时聊「测试端」和「生产」，
    声明的证据是**值的第一次出现**那一处；全局最近会被后文「生产」抢走（P04 的坑）。
    """
    if not text:
        return ""
    sents = _scope_sents(text)
    if value:
        def _nearest(segment: str, value_pos: list[int]):
            best = None
            for scope, markers in _SCOPE_MARKERS.items():
                for marker in markers:
                    for mpos in _scope_hits(segment, marker):
                        dist = min(abs(mpos - vpos) for vpos in value_pos)
                        cand = (dist, _scope_rank(scope), scope)
                        if best is None or cand < best:
                            best = cand
            return best

        for sent in sents:
            value_pos = _scope_hits(sent, value)
            if not value_pos:
                continue
            # ① 值所在分句（逗号/顿号切开）——「测试端已是原文，生产默认仍是摘要」靠它区分
            offset = 0
            for clause in re.split(r"[，,、]", sent):
                cpos = [p - offset for p in value_pos if offset <= p < offset + len(clause)]
                if cpos:
                    best = _nearest(clause, cpos)
                    if best:
                        return best[2]
                offset += len(clause) + 1      # +1 是被切掉的分隔符
            # ② 值所在整句（分句里没标记、同句别处有）
            best = _nearest(sent, value_pos)
            if best:
                return best[2]
        # ③ 值写法可能被拆行/加粗：退回全文「离值的第一次出现最近」的标记，限 240 字
        flat = _norm_text(text)
        value_pos = flat.find(value)
        if value_pos >= 0:
            best = None
            for scope, markers in _SCOPE_MARKERS.items():
                for marker in markers:
                    for mpos in _scope_hits(flat, marker):
                        dist = abs(mpos - value_pos)
                        if dist > 240:
                            continue
                        cand = (dist, _scope_rank(scope), scope)
                        if best is None or cand < best:
                            best = cand
            if best:
                return best[2]
        return ""
    # 没有值（只想看文本属于哪个范围）：按标记出现顺序取第一个
    for scope, markers in _SCOPE_MARKERS.items():
        for marker in markers:
            if marker in text:
                return scope
    return ""


# ---------------------------------------------------------------------------
# V2 规则集（2026-12-06 scope 规则升级；默认关，rules="v1" 时逐字沿用旧行为）
# ---------------------------------------------------------------------------
#: 规则集版本：v1=旧关键词最近邻（默认）；v2=锚点优先 + 负向守卫 + 引文单标记兜底 + 时间线索。
SCOPE_RULES = ("v1", "v2")
SCOPE_DEFAULT_RULES = "v1"

#: V2 词表：只新增「带环境名词」的写法；**不收裸「测试/实验/评测/本地」**——
#: 这批语料里「实测/测试题/本地机器」是常态，裸词会把开发决策误判成测试端。
_SCOPE_MARKERS_V2 = {
    "prod": _SCOPE_MARKERS["prod"] + ("已经上线", "已上生产", "现网", "线上库", "生产库"),
    "test": _SCOPE_MARKERS["test"] + ("测试版", "影子", "影子库", "影子索引", "沙箱库", "沙箱环境"),
    "lab": _SCOPE_MARKERS["lab"] + ("试验台", "实验机", "实验桥", "实验版", "开发环境"),
    "history": _SCOPE_MARKERS["history"] + ("当时", "上次", "上回", "上一次", "上一轮",
                                            "早先", "曾经", "此前", "旧版", "旧值"),
}

#: 弱回顾词：单独出现不算「旧事」（「原来 1207」说的是旧值本身，「上一轮」说的是过程），
#: 必须叠加「声明时间距今 > N 天」才判 history。强词（那天/当天/回顾/复盘/历史）照旧。
_HISTORY_WEAK = ("当时", "上次", "上回", "上一次", "上一轮", "早先", "曾经", "此前",
                 "旧版", "旧值")

#: 负向/假设语境（出现在范围词前 6 字内）→ 这个词不是在说「值属于该世界」。
#: 例：「不并入生产」「完全不碰线上的 18098」「如果路由要进生产」都是反例或计划。
_SCOPE_NEG = ("不碰", "不动", "不发", "不并入", "不进", "不接", "不用", "不再", "没接", "没进",
              "还没", "尚未", "并未", "别", "勿", "禁止", "避免", "如果", "若是", "假如",
              "要进", "再接", "照原样接", "进入", "推入")

#: 引文「单标记兜底」的最大长度：太长的引文可能横跨两个话题，不能整段取第一个词。
_QUOTE_SELF_CONTAINED_MAX = 160
#: V2 位置约束：标记必须离值 ≤120 字（同句/同引文内），不做 ±240 字全文漂移匹配。
_SCOPE_NEAR_MAX = 120

#: 「完成态」短语允许跟在值后面（「1.4.2 已上生产、已推仓库」是正常中文语序）；
#: 只收这几个谓词，且限 8 字内——裸「生产」跟在值后面多半在说别的事（「生产一行没动」）。
_SCOPE_POST_OK = ("已上生产", "已上线", "已经上线", "已推生产", "上了生产")
_SCOPE_POST_MAX = 8

_SCOPE_ASCII = ("lab", "LAB")


def _scope_rule(rules: str | None = None) -> str:
    """取规则集版本：显式参数 > 环境变量 LIBMEM_SCOPE_RULES > 默认 v1（默认关）。"""
    got = rules if rules is not None else os.environ.get("LIBMEM_SCOPE_RULES", "")
    got = str(got or "").strip().lower()
    return got if got in SCOPE_RULES else SCOPE_DEFAULT_RULES


def _scope_text_forms(text: str) -> list[str]:
    """V2 匹配用的两种归一文本：去空白 / 再去 + | 等拼接符（值常写「读原文 + 直接作答」）。"""
    base = _norm_text(text)
    flat = base.replace(" ", "").replace("\t", "").replace("\r", "").replace("\u3000", "")
    forms = [flat]
    degapped = flat.replace("+", "").replace("＋", "").replace("|", "").replace("｜", "")
    if degapped != flat:
        forms.append(degapped)
    return forms


def _scope_value_variants(value: str) -> list[str]:
    """值的可匹配写法：原值 → 口语别名（已生效/已经生效…）→ 去拼接符写法。

    只做别名表和去标点，不做核心词截断（避免「bge-reranker-v2-m3」锚到随便一个 bge）。
    """
    val = _ground_value(value)
    out = [val] if val else []
    for canon, aliases in _VALUE_ALIASES.items():
        if val == canon:
            out.extend(aliases)
        elif val in aliases:
            out.append(canon)
    degapped = re.sub(r"[\s+＋|｜]", "", val)
    if degapped:
        out.append(degapped)
    return [v for v in dict.fromkeys(out) if v]


def _scope_anchor(form: str, variants: list[str]) -> int:
    for v in variants:
        i = form.find(v)
        if i >= 0:
            return i
    return -1


def _scope_negated(form: str, pos: int, marker: str) -> bool:
    """范围词是否落在负向/假设短语里（只挡明确反例，不挡「生产 8768 没动」这种正向陈述）。"""
    if any(neg in form[max(0, pos - 6):pos] for neg in _SCOPE_NEG):
        return True
    if marker == "线上" and pos > 0 and form[pos - 1] in "支路导沿":
        return True                      # 「分支线上」= 支线+上，不是线上环境
    if marker.startswith("生产") and form[pos + len(marker):pos + len(marker) + 2] in ("是指", "指的"):
        return True                      # 「我的生产端是指…」是术语澄清，不是「值属于生产」
    if marker in _SCOPE_ASCII:
        prev = form[pos - 1] if pos > 0 else ""
        nxt = form[pos + len(marker)] if pos + len(marker) < len(form) else ""
        if prev.isalnum() or nxt.isalnum():
            return True                  # label / labs / lab2 不算
    return False


def _scope_nearest_v2(form: str, pos: int, allow_weak: bool, before_only: bool = False):
    """离值最近的合法范围词（V2：负向守卫 + 弱回顾词需时间条件）。

    `before_only=True`（正文用）：只认**值之前**的词——「生产端的版本是 1.4.1」里环境词在前；
    值之后的「生产一行没动 / 生产阈值 0.9」通常在说别的事，收了就会把开发决策误判成生产。
    """
    best = None
    for scope, markers in _SCOPE_MARKERS_V2.items():
        for marker in markers:
            if scope == "history" and marker in _HISTORY_WEAK and not allow_weak:
                continue
            i = form.find(marker)
            while i >= 0:
                after_ok = (marker in _SCOPE_POST_OK
                            and 0 <= i - pos <= _SCOPE_POST_MAX)
                if ((not before_only or i < pos or after_ok)
                        and not _scope_negated(form, i, marker)):
                    dist = abs(i - pos)
                    cand = (dist, _scope_rank(scope), scope, marker)
                    if best is None or cand < best:
                        best = cand
                i = form.find(marker, i + 1)
    return best


def _scope_quote_single(form: str, allow_weak: bool) -> str:
    """引文自足兜底：整条引文只出现**一个**范围词（且没被负向挡掉）→ 取它。

    只在值锚不到时用（引文按定义就是这条声明的证据句）；出现两个不同范围词就不猜。
    """
    if not form or len(form) > _QUOTE_SELF_CONTAINED_MAX:
        return ""
    hits = {}
    for scope, markers in _SCOPE_MARKERS_V2.items():
        for marker in markers:
            if scope == "history" and marker in _HISTORY_WEAK and not allow_weak:
                continue
            i = form.find(marker)
            while i >= 0:
                if not _scope_negated(form, i, marker):
                    hits.setdefault(scope, set()).add(marker)
                i = form.find(marker, i + 1)
    return next(iter(hits)) if len(hits) == 1 else ""


def _scope_older_than(effective_time: str, today: str, days: int) -> bool:
    if not effective_time or not days or int(days) <= 0:
        return False
    try:
        a = datetime.date.fromisoformat(str(effective_time)[:10])
    except ValueError:
        return False
    try:
        b = datetime.date.fromisoformat(str(today)[:10])
    except ValueError:
        b = datetime.datetime.now(datetime.timezone.utc).date()
    return (b - a).days > int(days)


def _scope_from_text_v2(text: str, variants: list[str], allow_weak: bool,
                        quote_mode: bool, position: str = "sentence") -> str:
    """V2 单段文本推断。

    - **引文**（quote_mode=True）：整条引文内找离值最近的合法词；值锚不到时用「单标记兜底」。
    - **正文**（quote_mode=False）：`position="sentence"` 只认**值所在那一句**且要求范围词在
      值之前——不再拿整轮里离值最近的词，因为长轮次里「生产一行没动」「要不要进入生产段」
      这类句子会把范围判反；`position="window"` 退回整轮 ±120 字最近邻（召回高、误判多）。
    """
    if quote_mode:
        for form in _scope_text_forms(text):
            pos = _scope_anchor(form, variants) if variants else -1
            if pos >= 0:
                best = _scope_nearest_v2(form, pos, allow_weak)
                if best and best[0] <= _SCOPE_NEAR_MAX:
                    return best[2]
                continue
            got = _scope_quote_single(form, allow_weak)
            if got in SCOPES:
                return got
        return ""
    if position == "window":
        for form in _scope_text_forms(text):
            pos = _scope_anchor(form, variants) if variants else -1
            if pos < 0:
                continue
            best = _scope_nearest_v2(form, pos, allow_weak)
            if best and best[0] <= _SCOPE_NEAR_MAX:
                return best[2]
        return ""
    for sent in _scope_sents(text):
        for form in _scope_text_forms(sent):
            pos = _scope_anchor(form, variants) if variants else -1
            if pos < 0:
                continue
            best = _scope_nearest_v2(form, pos, allow_weak, before_only=True)
            if best and best[0] <= _SCOPE_NEAR_MAX:
                return best[2]
            return ""            # 值句里没有合法范围词 → 不往别句找（宁漏勿假）
    return ""


def infer_scope(*texts, value: str = "", default: str = SCOPE_DEFAULT,
                rules: str | None = None, effective_time: str = "",
                today: str = "", history_days: int = 30,
                position: str = "sentence") -> str:
    """规则推断声明范围（零模型，纯字符串）。

    `rules="v1"`（默认，行为与旧版逐字一致）：`texts` 按优先级排列（evidence_quote →
    值所在整轮原文），取**值的第一次出现**所在分句/句子里最近的标记，判不出返回 unknown。

    `rules="v2"`（规则升级，用 `--scope-rules v2` / 环境变量打开）：
      1. **锚点优先**：值写法不同也能定位（已生效↔已经生效、开启↔开着、去 +/空格）；
      2. **位置约束**：标记必须离值 ≤120 字（不再做 ±240 字全文漂移匹配）；
      3. **负向/假设守卫**：「不并入生产」「不碰线上」「如果…进生产」不算 prod；
      4. **引文自足兜底**：值锚不到、但引文只出现一个范围词 → 用它（引文就是证据句）；
      5. **时间线索**：引文/值句出现「当时/上次/上一轮…」且声明距今 > history_days 天 → history；
         （弱回顾词必须叠加时间条件，避免「原来 1207」这种旧值描述被误判）
      6. 仍判不出 → unknown（不猜）。

    取值：prod（生产/线上/正式）| test（测试端/测试环境/测试版/影子）
          | lab（实验台/试验台/lab）| history（那天/回顾/历史）| unknown。
    """
    rule = _scope_rule(rules)
    val = _ground_value(value)
    if rule == "v1":
        for text in texts:
            got = _scope_from_text(str(text or ""), val)
            if got in SCOPES:
                return got
        return default if default in SCOPES else SCOPE_DEFAULT

    variants = _scope_value_variants(val)
    allow_weak = _scope_older_than(effective_time, today, history_days)
    for idx, text in enumerate(texts):
        got = _scope_from_text_v2(str(text or ""), variants, allow_weak,
                                  quote_mode=(idx == 0), position=position)
        if got in SCOPES:
            return got
    # 时间线索兜底（值锚不到时的退路）：引文/值句有弱回顾词 + 声明距今 > N 天
    if allow_weak:
        for idx, text in enumerate(texts):
            if idx > 0:
                continue                     # 只认引文，不拿整轮正文的「上一轮」当上下文
            for form in _scope_text_forms(str(text or "")):
                for marker in _HISTORY_WEAK:
                    i = form.find(marker)
                    while i >= 0:
                        if not _scope_negated(form, i, marker):
                            return "history"
                        i = form.find(marker, i + 1)
    return default if default in SCOPES else SCOPE_DEFAULT


def demote_older_prod(decls: list[dict], require_newer_value: bool = True) -> dict:
    """规则 4（可选，默认不调用）：同对象同属性已有更晚 prod 声明 → 更早的 prod 降 history。

    只在「值确实不同」时降（改写过才叫旧值）；返回审计（改了哪几条、为什么），
    供调用方落库前替换 decls。**默认关**——它会减少 prod 数量，属于精度工具不是覆盖工具。
    """
    def _t(d):
        return str(d.get("effective_time") or "")

    groups = {}
    for d in decls:
        if str(d.get("scope") or "") == "prod":
            obj = str(d.get("object_key") or d.get("object") or "")
            attr = normalize_attr(str(d.get("object") or ""), str(d.get("attribute") or ""))
            groups.setdefault((obj, attr), []).append(d)
    demoted = []
    for key, items in groups.items():
        if len(items) < 2:
            continue
        items = sorted(items, key=_t)
        newest = items[-1]
        for old in items[:-1]:
            if require_newer_value and str(old.get("value")) == str(newest.get("value")):
                continue
            old["scope"] = "history"
            old["scope_basis"] = ("同对象同属性存在更晚的 prod 声明（%s @ %s），旧值降 history"
                                  % (newest.get("value"), _t(newest)))
            demoted.append({"object": key[0], "attribute": key[1],
                            "value": old.get("value"), "effective_time": _t(old),
                            "newer_value": newest.get("value")})
    return {"demoted": len(demoted), "rows": demoted}


def _value_variants(val: str) -> list[tuple[str, bool]]:
    """值 → [(变体, 是否弱变体)]；弱变体（核心 token / 口语别名）额外要求对象同句。"""
    out = [(val, False)]
    for core in _value_cores(val):
        if core and core != val:
            out.append((core, True))
    for canon, aliases in _VALUE_ALIASES.items():
        if val == canon:
            out.extend((a, True) for a in aliases if a and a != val)
    seen, uniq = set(), []
    for v, alias in out:
        v = v.replace(" ", "").strip()
        if v and v not in seen:
            seen.add(v)
            uniq.append((v, alias))
    return uniq


def _find_hits(sent: str, variants: list[tuple[str, bool]]) -> list[tuple[int, int, str, bool]]:
    """在扁平句子里找值（及其变体）的所有出现位置。"""
    low = sent.lower()
    hits = []
    for v, alias in variants:
        vlow = v.lower()
        if not vlow:
            continue
        start = 0
        while True:
            i = low.find(vlow, start)
            if i < 0:
                break
            hits.append((i, i + len(vlow), v, alias))
            start = i + 1
    hits.sort(key=lambda h: (h[0], h[1]))
    return hits


def _has_marker(sent: str, start: int, end: int, markers, value: str = "") -> str:
    """同句里、且**不落在值内部**的状态标记（避免「值=暂停、标记=暂停」这种自证）。

    例外：标记落在**值的口语变体**里但本身不是值的一部分（如值「已生效」、原文「已经生效」里的
    「已经」），算合法状态标记——这是 R5 值写法归一的配套，不是自证。
    """
    for m in markers:
        i = sent.find(m)
        while i >= 0:
            if i + len(m) <= start or i >= end:
                return m
            if value and m not in value:
                return m
            i = sent.find(m, i + 1)
    return ""


def _bool_hit_ok(sent: str, start: int, end: int, val: str) -> bool:
    """R8 单字守卫：值只有「开/关/是/否」时，必须落在「默认/已/配置/状态/：true」语境里。

    反例：「开了新会话」「跟 DSH 无关」——单字在别的词里出现，不能当状态证据。
    """
    prev = sent[start - 1] if start > 0 else ""
    nxt = sent[end] if end < len(sent) else ""
    ctx = sent[max(0, start - 5): end + 6]
    if val == "开":
        if prev == "关" or nxt == "了":       # 「开关」「开了新会话」不是状态断言
            return False
        if re.search(r"(?:开启|开着|打开|已开)", ctx):
            return True
        return bool(re.search(r"(?:默认|已|配置|状态|是|为|[：:=（(|])\s*开", ctx))
    if val == "关":
        if prev == "开":                       # 「开关」
            return False
        if prev in "无相有关" or nxt in "注系于键怀联照":   # 无关/相关/有关/关注/关系/关于…
            return False
        if re.search(r"(?:关闭|关着|关掉|已关|默认关)", ctx):
            return True
        return bool(re.search(r"(?:默认|已|配置|状态|是|为|[：:=（(|])\s*关", ctx))
    if val in "是否10":
        return bool(re.search(r"(?:默认|状态|是|为|[：:=（(|])\s*" + re.escape(val), ctx))
    return False


def _token_boundary_ok(sent: str, start: int, end: int, variant: str) -> bool:
    """数字值必须独立成 token：值「3」不能匹配到「34 条」「3.5」里。"""
    if not variant.isdigit():
        return True
    prev = sent[start - 1] if start > 0 else ""
    nxt = sent[end] if end < len(sent) else ""
    if prev and (prev.isdigit() or prev in ".,"):
        return False
    if nxt and (nxt.isdigit() or nxt in ".,%"):
        return False
    return True


def _hit_guards(attr: str, sent: str, start: int, end: int, variant: str, alias: bool,
                obj_terms: list[str]) -> bool:
    """任何「值」命中都要过的基础守卫：数字 token 边界；开关单字的状态语境；短别名要有对象同句。"""
    if not _token_boundary_ok(sent, start, end, variant):
        return False
    if len(variant) == 1 and attr == "开关":
        if not _bool_hit_ok(sent, start, end, variant):
            return False
        if alias and not any(t and t in sent for t in obj_terms):
            return False
    return True


def _object_terms(decl: dict) -> list[str]:
    """声明的对象在原文里可能出现的写法（原文名 / 词表规范名）。"""
    raw = str(decl.get("object") or "").strip()
    terms = []
    if raw:
        terms.append(raw)
    canon = ""
    try:
        canon = _object_canonical(raw)
    except Exception:                                         # noqa: BLE001
        canon = ""
    if canon and canon not in terms:
        terms.append(canon)
    return terms


def _plan_blocked(window: str) -> bool:
    return any(p in window for p in _PLAN_MARKERS)


#: 「下一步/计划」类小标题：跨段继承的计划上下文（只认标题词，避免上一段无关的「如果/可以」误伤）
_HEADING_PLAN = ("下一步", "接下来", "计划", "待办", "即将", "后续")


def _heading_plan(tail: str) -> bool:
    return any(p in tail for p in _HEADING_PLAN)


def _history_blocked(window: str) -> bool:
    return any(h in window for h in _HISTORY) and not any(s in window for s in _STRONG)


def _object_adjacent(sent: str, start: int, end: int, obj_terms: list[str], gap_max: int = 10) -> bool:
    """R7 对象+值相邻：同一句里对象名与值字距 ≤10（「判分器 v2：」「会话日志根：<路径>」）。"""
    for t in obj_terms:
        i = sent.find(t)
        while i >= 0:
            j = i + len(t)
            gap = start - j if j <= start else i - end
            if 0 <= gap <= gap_max:
                return True
            i = sent.find(t, i + 1)
    return False


def _copula_evidence(attr: str, sent: str, start: int, val: str) -> bool:
    """R3 判断句/等号：值紧跟在「是 /= / 为 / 来自」之后 ≤12 字，且属性值形态对得上。"""
    low = val.lower()
    if attr == "版本":
        shape = bool(re.fullmatch(r"[vV]?\d+(?:\.\d+){0,3}", val)
                     or re.fullmatch(r"build\d+", low) or re.fullmatch(r"b\d{4,}", low))
    elif attr == "许可":
        shape = bool(re.search(r"MIT|Apache|BSD|GPL|CC-|PolyForm|MPL|AGPL|商业|非商用|License",
                               val, re.I))
    elif attr in ("数量", "阈值"):
        shape = any(c.isdigit() for c in val)
    elif attr == "状态":
        shape = low in _EN_STATUS or any(w in val for w in
                                         ("已", "未", "在", "开", "关", "停", "默认", "暂停",
                                          "封存", "跑", "模拟", "挂载", "启动"))
    elif attr == "开关":
        shape = low in ("true", "false", "on", "off", "1", "0", "开", "关")
    else:
        return False
    if not shape:
        return False
    for marker in ("是", "=", "为", "来自"):
        for m in re.finditer(re.escape(marker), sent):
            i = m.start()
            prev = sent[i - 1] if i else ""
            if marker == "是" and prev in "但只还于或就都总可因":
                continue
            if marker == "为" and prev in "因认作成行以较人":
                continue
            gap = start - (i + len(marker))
            if 0 <= gap <= 12:
                if marker != "=" and any(ch in sent[i:m.start() + gap + 1] for ch in "用拿做由从"):
                    continue       # 「页面是用 v1.4 做的」不是「版本是 v1.4」
                if attr in ("数量", "阈值") and marker != "=":
                    continue       # 数量/阈值只认等号，不认裸「是」
                return True
    return False


def _bool_phrase(sent: str, val: str) -> bool:
    """开关的口语状态短语（「默认关」「关着」「开启」）——只对 attr=开关 且对象同句时用。"""
    if val in ("开启", "开", "启用", "true", "on", "1"):
        return bool(re.search(r"已开|开启|开着|打开|启用|true|(?<![a-z])on(?![a-z])", sent, re.I))
    if val in ("关闭", "关", "停用", "禁用", "false", "off", "0"):
        return bool(re.search(r"关着|关闭|关掉|已关|默认关|停用|禁用|false|(?<![a-z])off(?![a-z])|砍掉",
                              sent, re.I))
    return False


def _judgment_ok(attr: str, sent: str, start: int, end: int, val: str,
                 alias: bool, obj_terms: list[str]) -> bool:
    """结构证据（judgment 级）：全是「现在是什么」的机械形态，不做语义推断。"""
    if not _hit_guards(attr, sent, start, end, val, alias, obj_terms):
        return False
    if _copula_evidence(attr, sent, start, val):                      # R3 判断句/等号
        return True
    anchors = _ATTR_ANCHORS.get(attr) or ()
    if anchors and any(a in sent for a in anchors):                   # R4 属性锚
        return True
    if (attr in ("数量", "阈值") and any(c.isdigit() for c in val)
            and any(w in sent for w in _COUNT_WORDS)):                # R6 计数句
        return True
    if _object_adjacent(sent, start, end, obj_terms):                 # R7 对象+值相邻
        return True
    if (re.fullmatch(r"[A-Za-z0-9._\-/]+", val)
            and re.search(r"[A-Za-z_][\w.\-]*\s*[:=]\s*$", sent[:start])):   # 配置赋值 key: value
        return True
    if attr == "开关" and any(t and t in sent for t in obj_terms) and _bool_phrase(sent, val):
        return True                                                   # R8 口语布尔短语
    if len(val) == 1 and val in "开关是否":                             # R8 单字布尔状态语境
        return True
    return False


#: 表格行里的确认符（opt-in table 级用）
_ROW_CONFIRM = ("✅", "✔", "✓", "❌")


def _table_row_ok(attr: str, line: str, start: int, end: int, val: str, alias: bool,
                  obj_terms: list[str], lead: str) -> bool:
    """opt-in：表格行证据（默认关，保留「表格行一票否决」的现状口径）。"""
    if not _hit_guards(attr, line, start, end, val, alias, obj_terms):
        return False
    if _has_marker(line, start, end, _MARKERS + _MARKERS_MEDIUM_ONLY, val):
        return True
    if any(c in line for c in _ROW_CONFIRM):
        return True
    if re.search(r"[A-Za-z_][\w.\-]*\s*[:=]\s*[^\s|]+", line):
        return True
    arrow = max(line.find("→"), line.find("->"))
    if arrow >= 0 and start > arrow:
        return True
    if _object_adjacent(line, start, end, obj_terms):
        return True
    if any(x in lead for x in ("改成", "改为", "设为", "换成", "统一为", "决定", "结论", "定为")):
        return True
    return False


def grounded(decl: dict, texts: list[str], levels=None) -> bool:
    """机械接地 v5（2026-12-05 P1 分级接地）：只救「规则误杀」，不放松到计划句/跨句臆测。

    证据分级（`levels` 默认 strong + judgment + medium；table 为 opt-in，默认关）：

    1) **strong**：同句「值 + 状态标记」；标记词表只收「状态/变更已完成」义；
       历史转述句（那天/回顾/汇总…）必须带强现在时；表格行含「|」一票否决
       （与 v4 一致，除非句内出现强现在时）。
    2) **judgment**：结构证据——判断句（是/=/为 + 值）、属性锚、计数句、对象+值相邻、
       配置赋值、单字布尔的状态语境；遇到「接下来/准备/计划/将要/待办/下一步」等
       未来时标记则不作数。
    3) **medium**：同段相邻两句（或同句）里「值 + 标记」字距 ≤60，且没有未来时标记、
       没有历史转述、对象名在同一窗口出现。
    4) **table**（默认关）：表格行内出现标记 / ✅ / `key: value` / 箭头 / 对象相邻。
    """
    levels = tuple(GROUND_LEVELS) if levels is None else tuple(levels)
    val = _ground_value(decl.get("value"))
    if not val or any(x in val for x in ("→", "->", "=>")):
        return False
    variants = _value_variants(val)
    if not variants:
        return False
    attr = str(decl.get("attribute") or "").strip()
    obj_terms = _object_terms(decl)
    for text in texts or []:
        for sents, prev_tail in _iter_blocks(text):
            para_flat = "".join(s for s, _, _ in sents)
            for idx, (sent, s_start, s_end) in enumerate(sents):
                hits = _find_hits(sent, variants)
                if not hits:
                    continue
                lead = prev_tail[-80:] + para_flat[max(0, s_start - 80):s_start]
                # 表格行：含「|」默认一票否决（强现在时例外，沿用 v4）
                if "|" in sent and not any(x in sent for x in _STRONG):
                    if "table" in levels and any(
                            _table_row_ok(attr, sent, h[0], h[1], h[2], h[3], obj_terms, lead)
                            for h in hits):
                        return True
                    continue
                sent_hist = _history_blocked(sent)
                sent_plan = any(p in sent for p in _STRONG_PLAN)
                if "strong" in levels and not sent_hist and not sent_plan:
                    for start, end, variant, alias in hits:
                        if not _hit_guards(attr, sent, start, end, variant, alias, obj_terms):
                            continue
                        if _has_marker(sent, start, end, _MARKERS, val):
                            return True
                if "judgment" in levels:
                    plan_window = sent + para_flat[max(0, s_start - 80):s_start]
                    if (not _plan_blocked(plan_window) and not _heading_plan(prev_tail[-40:])
                            and not sent_hist):
                        for h in hits:
                            if _judgment_ok(attr, sent, h[0], h[1], h[2], h[3], obj_terms):
                                return True
                if "medium" in levels and _medium_ok(
                        attr, sents, idx, hits, para_flat, prev_tail, obj_terms):
                    return True
    return False


def _iter_blocks(text):
    """把一段文本切成「段落 → 句子」：产出 (sents, prev_tail)。

    sents：[(扁平句子, 段内起点, 段内终点)]；扁平化 = 去空白，便于「值写法差异」比对；
    prev_tail：上一段末尾 120 字，用于识别「## 下一步」这类计划上下文（中证据/结构证据的否决）。
    """
    prev_tail = ""
    for para in re.split(r"\n\s*\n", _norm_text(text)):
        sents, pos = [], 0
        for line in para.split("\n"):
            for seg in re.split(r"[。；;！？!?]", line):
                seg = seg.replace(" ", "").replace("\t", "").strip()
                if not seg:
                    continue
                sents.append((seg, pos, pos + len(seg)))
                pos += len(seg)
        if sents:
            yield sents, prev_tail
        prev_tail = "".join(s for s, _, _ in sents)[-120:]


def _medium_ok(attr: str, sents, idx: int, hits, para_flat: str, prev_tail: str,
               obj_terms: list[str]) -> bool:
    """中证据（medium 级）：同段相邻两句内「值 + 标记」字距 ≤60，且无计划义/历史转述。

    「结论」只在中证据里算数；且要求窗口里有对象名，或窗口里出现决策词（选/定/决定/方案），
    这样「结论：v1.4 可能更好」这种纯讨论句过不去。
    """
    for start, end, variant, alias in hits:
        visit = sents[idx][0]
        astart, aend = sents[idx][1] + start, sents[idx][1] + end
        for j in (idx - 1, idx, idx + 1):
            if not (0 <= j < len(sents)):
                continue
            osent, ostart, _oend = sents[j]
            for m in _MARKERS + _MARKERS_MEDIUM_ONLY:
                k = osent.find(m)
                while k >= 0:
                    mstart, mend = ostart + k, ostart + k + len(m)
                    overlap = mstart < aend and mend > astart
                    gap = (astart - mend) if mend <= astart else (mstart - aend)
                    if not overlap and 0 <= gap <= 60:
                        lo = max(0, min(astart, mstart) - 60)
                        hi = max(aend, mend) + 60
                        window = prev_tail[-60:] + para_flat[lo:hi]
                        has_obj = any(t and t in window for t in obj_terms)
                        if (m in _MARKERS_MEDIUM_ONLY and not has_obj
                                and any(w in window for w in ("选", "定", "决定", "采用", "方案", "确认"))):
                            has_obj = True
                        if (has_obj and not _plan_blocked(window)
                                and not _heading_plan(prev_tail[-40:])
                                and not _history_blocked(window)
                                and _hit_guards(attr, visit, start, end, variant, alias, obj_terms)):
                            return True
                    k = osent.find(m, k + 1)
    return False


def _decl_id(decl: dict) -> str:
    raw = "|".join([str(decl.get("memory_id")), _key(decl.get("object")), str(decl.get("attribute")),
                    str(decl.get("value")), str(decl.get("speech_act"))])
    return hashlib.md5(raw.encode("utf-8")).hexdigest()[:16]


def insert_declarations(decls: list[dict], dry_run: bool = True, conn=None,
                        allow_provisional: bool = False,
                        require_subject: bool = False) -> dict:
    """校验并落表（只落 declare/mutate 且 schema 合格的）。

    scope：显式给 `decl["scope"]` 就用它（须在 SCOPES 内）；否则按
    `evidence_quote` → `scope_text`（整轮原文）规则推断。落库总是写 scope；
    只有 `build_edges(scope_gate=True)` 才把它当建边闸门（默认关）。
    `require_subject=True` 时，G3 窄口径对象无主体、或 scope 判不出来（unknown），
    都降 provisional（不参与建边）——A 的「主语 + 范围」双闸门。
    """
    own = conn is None
    if own:
        from services.B3_header_engine.sqlite_store import get_conn
        conn = get_conn()
    try:
        if not dry_run:
            ensure_table(conn)
        accepted, refused = [], []
        for decl in decls:
            ok, why = validate(decl, allow_provisional=allow_provisional)
            if not ok:
                refused.append({"object": decl.get("object"), "attribute": decl.get("attribute"),
                                "speech_act": decl.get("speech_act"), "reason": why})
                continue
            canonical = _object_canonical(decl["object"])
            object_status = "canonical"
            subject = str(decl.get("subject") or decl.get("owner_raw") or "").strip()
            scope = str(decl.get("scope") or "").strip()
            if scope not in SCOPES:
                scope = infer_scope(decl.get("evidence_quote") or "",
                                    decl.get("scope_text") or "",
                                    value=decl.get("value") or "")
            if require_subject and object_status == "canonical" and \
                    canonical in _G3_NARROW and not subject:
                object_status = "provisional"       # G3 窄口径：无主体 → 不建边
            if require_subject and object_status == "canonical" and scope == "unknown":
                object_status = "provisional"       # A 范围闸门：范围判不出来 → 不建边
            if not canonical and allow_provisional:
                canonical = str(decl["object"]).strip()
                object_status = "provisional"
            attr_norm = normalize_attr(decl["object"], decl["attribute"])
            okey = _decl_owner(decl)
            object_key = _key(canonical)
            if okey and _owner_isolated(canonical, attr_norm):
                # 泛称对象（许可证/许可…）：主体进对象键，不同主体永不连成一条沿革
                # （`build_edges(owner_gate=True)` 再兜一层：主体缺失直接不建边）。
                object_key = f"{okey}|{object_key}"
            row = {
                "id": _decl_id(decl),
                "memory_id": decl["memory_id"],
                "object": canonical,
                "object_key": object_key,
                "object_status": object_status,
                "subject": subject,
                "object_raw": str(decl.get("object_raw") or "").strip(),
                "owner_raw": str(decl.get("owner_raw") or "").strip(),
                "kind": str(decl.get("kind") or "").strip(),
                "scope": scope,
                "attribute": attr_norm,
                "value": decl["value"].strip(),
                "value_type": ATTRS[attr_norm],
                "speech_act": decl["speech_act"].strip(),
                "effective_time": (decl.get("effective_time") or _now()).strip(),
                "content_path": decl.get("content_path") or "",
                "char_start": decl.get("char_start"),
                "char_end": decl.get("char_end"),
                "source_turn": decl.get("source_turn") or "",
                "created_at": _now(),
            }
            accepted.append(row)
        out = {"dry_run": dry_run, "accepted": len(accepted),
               "provisional": sum(1 for r in accepted if r["object_status"] == "provisional"),
               "by_scope": {s: sum(1 for r in accepted if r["scope"] == s) for s in SCOPES},
               "refused": refused, "written": 0}
        if dry_run or not accepted:
            return out
        before = conn.execute("SELECT COUNT(*) FROM state_declarations").fetchone()[0]
        conn.executemany(
            "INSERT OR IGNORE INTO state_declarations (id, memory_id, object, object_key, "
            "object_status, subject, object_raw, owner_raw, kind, scope, attribute, value, value_type, "
            "speech_act, effective_time, content_path, char_start, char_end, source_turn, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(r["id"], r["memory_id"], r["object"], r["object_key"], r["object_status"],
              r["subject"], r["object_raw"], r["owner_raw"], r["kind"], r["scope"], r["attribute"],
              r["value"], r["value_type"], r["speech_act"], r["effective_time"],
              r["content_path"], r["char_start"], r["char_end"], r["source_turn"],
              r["created_at"]) for r in accepted])
        conn.commit()
        after = conn.execute("SELECT COUNT(*) FROM state_declarations").fetchone()[0]
        out["written"] = after - before
        return out
    finally:
        if own:
            conn.close()


def build_edges(dry_run: bool = True, conn=None, scope_gate: bool = False,
                include_declare: bool = False, owner_gate: bool = True) -> dict:
    """只从声明建边：同 object+attribute、类型化值不同、时间先后、后条 mutate。

    `scope_gate=True`（A 范围闸门，默认关）：
      · 只在 **同 scope** 的声明之间建边（跨范围永不连边）；
      · 且只给 **scope=prod** 建边——test/lab/history/unknown 一律不建（宁漏勿假）。
    默认 `scope_gate=False` 保持旧行为（不看 scope），供未接开关的旧调用方使用。

    `include_declare=True`（2026-12-06，默认关）：**同 object+attribute+同 scope** 上，
    后条时间更晚且值不同即可建边，不再要求后条是 `mutate`——`declare` 也接链。
    只放宽言语行为，不放宽范围：仍然同 scope 分组（跨环境不连边），也不限 prod。
    为什么：1.4.6 那条 `speech_act=declare`，旧规则下边链停在 1.4.0，状态头「现行」陈旧。

    `owner_gate=True`（主体隔离，2026-12-06，**默认开**）：
      · 泛称对象（属性 `许可` 或 `_G3_NARROW` 里的对象）：old/new 的主体
        （owner_raw / subject）必须**非空且一致**，否则不建边——Jina Reranker v3.5 的
        CC-BY-NC-4.0 与 bge-m3/项目的 MIT 是**同名不同物**，不是换值；
      · 其余对象：主体一致，或两边都为空（此时对象本身足够具体，同 object_key 已能说明）。
        一边有一边没有 → 不建边（宁漏勿假）。丢掉的边记在 `owner_skipped`。

    建边前先过 `same_value()`：值相同 / 命中别名族（bge↔bge-reranker-v2-m3）/
    一方是另一方子串（短者 ≥3 字）都算同值，不建边。
    """
    own = conn is None
    if own:
        from services.B3_header_engine.sqlite_store import get_conn
        conn = get_conn()
    try:
        if not dry_run:
            ensure_table(conn)
        cols = [r[1] for r in conn.execute("PRAGMA table_info(state_declarations)")]
        has_scope = "scope" in cols
        has_owner = "owner_raw" in cols and "subject" in cols
        scope_sel = "COALESCE(scope,'unknown')" if has_scope else "'unknown'"
        owner_sel = ("COALESCE(owner_raw,''), COALESCE(subject,'')"
                     if has_owner else "'', ''")
        rows = [{"id": r[0], "object_key": r[1], "attribute": r[2], "value": r[3],
                 "speech_act": r[4], "effective_time": r[5], "scope": str(r[6] or "unknown"),
                 "object": str(r[7] or ""), "owner": _decl_owner({"owner_raw": r[8],
                                                                  "subject": r[9]})}
                for r in conn.execute(
                    "SELECT id, object_key, attribute, value, speech_act, effective_time, "
                    + scope_sel + ", COALESCE(object,''), " + owner_sel + " "
                    "FROM state_declarations "
                    "WHERE COALESCE(object_status,'canonical')='canonical' "
                    "ORDER BY object_key, attribute, effective_time")]
        groups = {}
        for r in rows:
            key = (r["object_key"], r["attribute"])
            if scope_gate or include_declare:
                key = (r["object_key"], r["attribute"], r["scope"])   # 跨 scope 分组隔离
            groups.setdefault(key, []).append(r)
        edges, skipped, owner_skipped = [], 0, 0
        for key, items in groups.items():
            if scope_gate and key[2] != "prod":
                skipped += len(items)
                continue
            for i in range(len(items) - 1):
                a, b = items[i], items[i + 1]
                if a["id"] == b["id"]:
                    continue
                if owner_gate:
                    oa, ob = a["owner"], b["owner"]
                    if _owner_isolated(a["object"] or b["object"], key[1]):
                        # 泛称对象：主体必须两边都有且相同（没有主体宁可不连）
                        if not oa or not ob or oa != ob:
                            owner_skipped += 1
                            continue
                    elif oa != ob and (oa or ob):
                        # 一边有主体一边没有 / 两个不同主体：不连（宁漏勿假）
                        owner_skipped += 1
                        continue
                if same_value(a["value"], b["value"]):
                    skipped += 1
                    continue
                if b["effective_time"] <= a["effective_time"]:
                    skipped += 1
                    continue
                if b["speech_act"] != "mutate" and not (
                        include_declare and b["speech_act"] == "declare"):
                    skipped += 1
                    continue
                edges.append({
                    "id": hashlib.md5((a["id"] + "|" + b["id"]).encode()).hexdigest()[:16],
                    "old_decl_id": a["id"], "new_decl_id": b["id"],
                    "object_key": key[0], "attribute": key[1],
                    "old_value": a["value"], "new_value": b["value"],
                    "old_scope": a["scope"], "new_scope": b["scope"],
                    "basis": json.dumps([{k: x[k] for k in ("id", "speech_act", "effective_time")}
                                         for x in (a, b)], ensure_ascii=False),
                })
        out = {"dry_run": dry_run, "edges": len(edges), "skipped": skipped, "written": 0,
               "scope_gate": bool(scope_gate), "include_declare": bool(include_declare),
               "owner_gate": bool(owner_gate), "owner_skipped": owner_skipped,
               "edge_scopes": sorted({e["new_scope"] for e in edges})}
        if dry_run or not edges:
            out["sample"] = edges[:5]
            return out
        before = conn.execute("SELECT COUNT(*) FROM declaration_edges").fetchone()[0]
        conn.executemany(
            "INSERT OR IGNORE INTO declaration_edges (id, old_decl_id, new_decl_id, object_key, "
            "attribute, old_value, new_value, basis, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            [(e["id"], e["old_decl_id"], e["new_decl_id"], e["object_key"], e["attribute"],
              e["old_value"], e["new_value"], e["basis"], _now()) for e in edges])
        conn.commit()
        after = conn.execute("SELECT COUNT(*) FROM declaration_edges").fetchone()[0]
        out["written"] = after - before
        return out
    finally:
        if own:
            conn.close()


def stats(conn=None) -> dict:
    own = conn is None
    if own:
        from services.B3_header_engine.sqlite_store import get_conn
        conn = get_conn()
    try:
        def _count(table):
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                                (table,)).fetchone():
                return 0
            return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        out = {"declarations": _count("state_declarations"),
               "edges": _count("declaration_edges"),
               "by_attribute": {}, "by_speech_act": {}, "by_object_status": {}, "by_scope": {}}
        if out["declarations"]:
            out["with_subject"] = conn.execute(
                "SELECT COUNT(*) FROM state_declarations WHERE COALESCE(subject,'')<>''").fetchone()[0]
        if out["declarations"]:
            out["by_object_status"] = dict(conn.execute(
                "SELECT COALESCE(object_status,'canonical'), COUNT(*) FROM state_declarations "
                "GROUP BY COALESCE(object_status,'canonical')"))
            cols = [r[1] for r in conn.execute("PRAGMA table_info(state_declarations)")]
            if "scope" in cols:
                out["by_scope"] = dict(conn.execute(
                    "SELECT COALESCE(scope,'unknown'), COUNT(*) FROM state_declarations "
                    "GROUP BY COALESCE(scope,'unknown')"))
        if out["declarations"]:
            out["by_attribute"] = dict(conn.execute(
                "SELECT attribute, COUNT(*) FROM state_declarations GROUP BY attribute"))
            out["by_speech_act"] = dict(conn.execute(
                "SELECT speech_act, COUNT(*) FROM state_declarations GROUP BY speech_act"))
        return out
    finally:
        if own:
            conn.close()
