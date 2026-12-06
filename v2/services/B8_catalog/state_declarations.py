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

**存量隔离**：`succession` / `succession_v2` 的旧边（97 候选里那批）标 `unverified`，
不再作为状态头依据（只加不删，数据是资产）。

**开关**：`features.state_declarations`（默认 False）控制是否启用「写入时抽声明」；
本模块的插入/建边是显式命令，不受开关影响（数据资产），交付路径才受开关控制。
"""
from __future__ import annotations

import datetime
import hashlib
import json
import re
import unicodedata

__all__ = [
    "ATTRS", "SPEECH_OK", "GROUND_LEVELS", "GROUND_LEVELS_OPT_IN",
    "SCOPES", "infer_scope",
    "ensure_table", "validate", "grounded",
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


def infer_scope(*texts, value: str = "", default: str = SCOPE_DEFAULT) -> str:
    """规则推断声明范围（零模型，纯字符串）。

    `texts` 按优先级排列（通常是 evidence_quote → 值所在整轮原文 → 原句窗口）：
    第一个能判定范围的文本生效；文本内取**值的第一次出现**所在分句/句子里最近的标记。
    判不出来返回 `default`（默认 unknown）——unknown 不建边、不当生产现行。

    取值：prod（生产/线上/正式）| test（测试端/测试环境）| lab（实验台/lab）
          | history（那天/回顾/历史）| unknown。
    """
    val = _ground_value(value)
    for text in texts:
        got = _scope_from_text(str(text or ""), val)
        if got in SCOPES:
            return got
    return default if default in SCOPES else SCOPE_DEFAULT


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
            row = {
                "id": _decl_id(decl),
                "memory_id": decl["memory_id"],
                "object": canonical,
                "object_key": _key(canonical),
                "object_status": object_status,
                "subject": subject,
                "object_raw": str(decl.get("object_raw") or "").strip(),
                "owner_raw": str(decl.get("owner_raw") or "").strip(),
                "kind": str(decl.get("kind") or "").strip(),
                "scope": scope,
                "attribute": normalize_attr(decl["object"], decl["attribute"]),
                "value": decl["value"].strip(),
                "value_type": ATTRS[normalize_attr(decl["object"], decl["attribute"])],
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


def build_edges(dry_run: bool = True, conn=None, scope_gate: bool = False) -> dict:
    """只从声明建边：同 object+attribute、类型化值不同、时间先后、后条 mutate。

    `scope_gate=True`（A 范围闸门，默认关）：
      · 只在 **同 scope** 的声明之间建边（跨范围永不连边）；
      · 且只给 **scope=prod** 建边——test/lab/history/unknown 一律不建（宁漏勿假）。
    默认 `scope_gate=False` 保持旧行为（不看 scope），供未接开关的旧调用方使用。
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
        scope_sel = "COALESCE(scope,'unknown')" if has_scope else "'unknown'"
        rows = [{"id": r[0], "object_key": r[1], "attribute": r[2], "value": r[3],
                 "speech_act": r[4], "effective_time": r[5], "scope": str(r[6] or "unknown")}
                for r in conn.execute(
                    "SELECT id, object_key, attribute, value, speech_act, effective_time, "
                    + scope_sel + " FROM state_declarations "
                    "WHERE COALESCE(object_status,'canonical')='canonical' "
                    "ORDER BY object_key, attribute, effective_time")]
        groups = {}
        for r in rows:
            key = (r["object_key"], r["attribute"])
            if scope_gate:
                key = (r["object_key"], r["attribute"], r["scope"])   # 跨 scope 分组隔离
            groups.setdefault(key, []).append(r)
        edges, skipped = [], 0
        for key, items in groups.items():
            if scope_gate and key[2] != "prod":
                skipped += len(items)
                continue
            for i in range(len(items) - 1):
                a, b = items[i], items[i + 1]
                if a["id"] == b["id"]:
                    continue
                if str(a["value"]).strip().lower() == str(b["value"]).strip().lower():
                    skipped += 1
                    continue
                if b["effective_time"] <= a["effective_time"]:
                    skipped += 1
                    continue
                if b["speech_act"] != "mutate":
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
               "scope_gate": bool(scope_gate),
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
