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
2. **存表**：`state_declarations`（只加，不改 memories）。
3. **建边**：同 object + 同 attribute + 类型化值不同 + 时间先后 + 后条是 mutate 或显式
   supersedes 引用 → 写 `declaration_edges`。查表相等，不做语义判断。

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

__all__ = [
    "ATTRS", "SPEECH_OK", "ensure_table", "validate", "grounded",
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

_UNIT = r"(?:条|个|次|秒|分钟|小时|天|周|月|年|%|万|k|K|MB|GB|ms|毫秒|token|tokens|题|轮|版|份|页|人|核|层|倍|元|字|行|词|位|分|点)"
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
    if "object_status" not in cols:
        conn.execute("ALTER TABLE state_declarations ADD COLUMN object_status TEXT DEFAULT 'canonical'")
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


#: 状态断言标记（接地守卫用）：一句里同时出现「对象 + 值 + 这些词之一」才算声明
_MARKERS = ("现在", "当前", "目前", "已经", "已改为", "已设", "改为", "改成", "设为",
            "设置为", "换回", "换成", "推翻", "统一为", "定为", "变为", "更新为", "版本是",
            "用的是", "在用的是", "不再用", "停用", "启用", "选用", "决定用", "保留",
            "最终选", "改判", "调整为", "替换为", "上调为", "下调为", "回退到",
            "结论", "选定", "最终定", "生效", "调到", "调为", "留着", "不换",
            "变成", "增加", "减少", "降为", "升为", "上调", "下调")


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


def grounded(decl: dict, texts: list[str]) -> bool:
    """机械接地 v4（2026-12-05 标定后）：

    1) 值里出现箭头表达式（A → B）→ 拒绝（是引述对比，不是声明值）；
    2) 同句「值 + 状态标记」才算；
    3) 若该句带历史转述词（那天/回顾/汇总…），必须有强现在时标记，否则拒绝。
    """
    val = re.sub(r"^[约≈~～]|^大约", "", str(decl.get("value") or "").strip())
    val = val.strip("`'\"“”。，, ")
    if not val or any(x in val for x in ("→", "->", "=>")):
        return False
    cores = _value_cores(val)
    if not cores:
        return False
    for text in texts:
        for sent in re.split(r"[。；;\n！？!?]", text or ""):
            if not any(c in sent for c in cores):
                continue
            if not any(m in sent for m in _MARKERS):
                continue
            if any(h in sent for h in _HISTORY) and not any(s in sent for s in _STRONG):
                continue
            if "|" in sent and not any(s in sent for s in _STRONG):
                continue          # 表格行/汇总行（如「| 1 | 许可证从 PolyForm 改为 MIT |」）
            return True
    return False


def _decl_id(decl: dict) -> str:
    raw = "|".join([str(decl.get("memory_id")), _key(decl.get("object")), str(decl.get("attribute")),
                    str(decl.get("value")), str(decl.get("speech_act"))])
    return hashlib.md5(raw.encode("utf-8")).hexdigest()[:16]


def insert_declarations(decls: list[dict], dry_run: bool = True, conn=None,
                        allow_provisional: bool = False) -> dict:
    """校验并落表（只落 declare/mutate 且 schema 合格的）。"""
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
            if not canonical and allow_provisional:
                canonical = str(decl["object"]).strip()
                object_status = "provisional"
            row = {
                "id": _decl_id(decl),
                "memory_id": decl["memory_id"],
                "object": canonical,
                "object_key": _key(canonical),
                "object_status": object_status,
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
               "refused": refused, "written": 0}
        if dry_run or not accepted:
            return out
        before = conn.execute("SELECT COUNT(*) FROM state_declarations").fetchone()[0]
        conn.executemany(
            "INSERT OR IGNORE INTO state_declarations (id, memory_id, object, object_key, "
            "object_status, attribute, value, value_type, speech_act, effective_time, content_path, "
            "char_start, char_end, source_turn, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(r["id"], r["memory_id"], r["object"], r["object_key"], r["object_status"],
              r["attribute"], r["value"], r["value_type"], r["speech_act"], r["effective_time"],
              r["content_path"], r["char_start"], r["char_end"], r["source_turn"],
              r["created_at"]) for r in accepted])
        conn.commit()
        after = conn.execute("SELECT COUNT(*) FROM state_declarations").fetchone()[0]
        out["written"] = after - before
        return out
    finally:
        if own:
            conn.close()


def build_edges(dry_run: bool = True, conn=None) -> dict:
    """只从声明建边：同 object+attribute、类型化值不同、时间先后、后条 mutate。"""
    own = conn is None
    if own:
        from services.B3_header_engine.sqlite_store import get_conn
        conn = get_conn()
    try:
        if not dry_run:
            ensure_table(conn)
        rows = [{"id": r[0], "object_key": r[1], "attribute": r[2], "value": r[3],
                 "speech_act": r[4], "effective_time": r[5]}
                for r in conn.execute(
                    "SELECT id, object_key, attribute, value, speech_act, effective_time "
                    "FROM state_declarations WHERE COALESCE(object_status,'canonical')='canonical' "
                    "ORDER BY object_key, attribute, effective_time")]
        groups = {}
        for r in rows:
            groups.setdefault((r["object_key"], r["attribute"]), []).append(r)
        edges, skipped = [], 0
        for (obj_key, attr), items in groups.items():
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
                    "object_key": obj_key, "attribute": attr,
                    "old_value": a["value"], "new_value": b["value"],
                    "basis": json.dumps([{k: x[k] for k in ("id", "speech_act", "effective_time")}
                                         for x in (a, b)], ensure_ascii=False),
                })
        out = {"dry_run": dry_run, "edges": len(edges), "skipped": skipped, "written": 0}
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
               "by_attribute": {}, "by_speech_act": {}, "by_object_status": {}}
        if out["declarations"]:
            out["by_object_status"] = dict(conn.execute(
                "SELECT COALESCE(object_status,'canonical'), COUNT(*) FROM state_declarations "
                "GROUP BY COALESCE(object_status,'canonical')"))
        if out["declarations"]:
            out["by_attribute"] = dict(conn.execute(
                "SELECT attribute, COUNT(*) FROM state_declarations GROUP BY attribute"))
            out["by_speech_act"] = dict(conn.execute(
                "SELECT speech_act, COUNT(*) FROM state_declarations GROUP BY speech_act"))
        return out
    finally:
        if own:
            conn.close()
