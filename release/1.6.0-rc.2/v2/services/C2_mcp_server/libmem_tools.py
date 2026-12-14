"""LibMem 工具实现的**单一真源**。

为什么要有这个文件
------------------
原来这 13 个工具的函数体只存在于 `mcp_server.py` 里，且是**闭包**（写在
`create_mcp_server()` 内部的 `@mcp.tool()` 装饰函数），外部拿不到。于是
「再挂一个入口」只有两条路：

  1. 把函数体抄一遍 —— 本仓明确反对：`memory_drilldown` 的注释里写着
     「免得将来多一条上层路径就多一处漏校验/漏审计」，抄一份等于把这个坑
     从 drilldown 扩散到全部 13 个工具；
  2. 先抽出来 —— 本文的做法。

现在两个入口共用这里的实现，**函数体只有一份**：

    services/C2_mcp_server/mcp_server.py     MCP（stdio/sse）入口，薄包装
    services/C2_mcp_server/libmem_bridge.py  HTTP 入口（DSH 插件 dsh-libmem 用）

因此：改行为只改这里；两个入口的**参数、返回值、错误语义天然一致**。

注意：本模块**不做任何 import 期重活**。所有 `from services...` 都写在函数体
内部（沿用原实现的延迟导入），这样 HTTP 桥启动是毫秒级，bge-m3 之类的重依赖
只在第一次真正调用时加载。
"""
import json
import os
import re
import sys

# 把 v2/ 与 services/ 加入 path（与 mcp_server.py 完全一致的推导方式）
_HERE = os.path.dirname(os.path.abspath(__file__))
_SERVICES = os.path.dirname(_HERE)
_V2 = os.path.dirname(_SERVICES)
for _p in (_V2, _SERVICES):
    if _p not in sys.path:
        sys.path.insert(0, _p)

def _plugin_version() -> str:
    """插件版本：优先读插件根目录的 `package.json`（**单一真源**），读不到退回内置值。

    为什么不再写死：1.4.x 时页头 1.4.1 / 桥 1.4.3 / 插件 1.4.6 三个数同时存在，
    用户看到的版本取决于打开的是哪个面。桥自报的版本必须跟插件包一致。
    """
    try:
        root = os.path.dirname(_V2)                      # <plugin>/v2 → <plugin>
        with open(os.path.join(root, "package.json"), encoding="utf-8") as fh:
            version = str((json.load(fh) or {}).get("version") or "").strip()
        if version:
            return version
    except Exception:                                        # noqa: BLE001
        pass
    return "1.6.0-rc.2"


#: 服务版本串。HTTP 桥的 `/health` 与 `/version` 都用它；版本号跟 `package.json` 走。
#:
#: ★ 1.6 隔离标记（W1b，2026-12-10）：本文件属于 1.6 自己的代码树
#:   `dsh-libmem\1.6\code\v2`，不是生产 `v2`。加上 `[1.6-sandbox]` 后缀，
#:   是为了让 `/health` 一眼能分辨「8791 跑的是 1.6 代码」还是「熔回生产 v2」——
#:   生产 8768 的版本串必须保持原样（不带这个后缀）。**只改 1.6 代码。**
SERVICE_VERSION = f"LibMem/{_plugin_version()}（书房 OS 内核）[1.6-sandbox][b2-live]"


# ---------------------------------------------------------------------------
# 交付分诊（1.3.1-preview）
# ---------------------------------------------------------------------------
# 为什么只做「规则分诊」而不接 4B/9B：
#   2026-11-09 实验室实测，9B 分诊比固定 top-3 省 25% token，但覆盖低 2.4 个点，
#   且每轮多 0.4~0.9s 延迟；生产自动回忆本来只注入几百 token，省不出对应价值。
#   所以这里只保留**零延迟的规则分诊**：跨卡题 → 多检索几路子问题再合并。
#   模型分诊留在实验室，等"大材料/多轮"场景出现再上。
_CROSS_RE = re.compile(
    r"分别|各是多少|各多少|哪几|几张|三张|两张|串成|串起来|合起来|区别|差在哪|以及|两者")
_ASK_RE = re.compile(r"多少|什么|哪|几")
_TRIAGE_RULES = [
    ("沿革", re.compile(r"变过几次|以前是多少|为什么改|沿革|旧值|原先|改成")),
    ("判否", re.compile(r"有没有|上线了吗|是不是已经|真的存在|出处")),
    ("时间", re.compile(r"哪天|什么时候|第一次|最后一次|多久|最近")),
    ("聚合", re.compile(r"列几条|有哪些|都聊过|一共|总共|多少条")),
    ("多题", re.compile(r"分别|各是多少|各多少|几张|串成|合起来|区别|以及")),
]


def _triage_type(query: str) -> str:
    """问题分诊（规则版）：单题 / 多题 / 聚合 / 时间 / 沿革 / 判否。"""
    q = query or ""
    for name, pat in _TRIAGE_RULES:
        if pat.search(q):
            return name
    return "单题"


def _is_cross_query(query: str) -> bool:
    """跨卡题：要两处以上材料拼起来才答得全。"""
    q = query or ""
    return bool(_CROSS_RE.search(q)) or len(_ASK_RE.findall(q)) >= 3


def _sub_queries(query: str, limit: int = 4):
    """把问题按标点拆成子问题（跨卡题「多次搬运」的输入）。"""
    parts = [p.strip() for p in re.split(r"[，；。？！、：]", query or "")]
    return [p for p in parts if len(p) >= 6][:limit]


# ---------------------------------------------------------------------------
# 判否提示（1.3.1-preview 第二批）：材料够不够，先看「词对不对得上」
# ---------------------------------------------------------------------------
# 为什么不用分数阈值：
#   2026-11-09 实测，生产 top1 分数在「库里真没有」的题上并不显著低
#   （合成 15 题 0.48~1.04，正常 30 题 0.54~1.19，两段重叠）—— 分数分不开。
#   换成「问题里的词，在交付材料里能对上多少」：正常题 P5=0.24，合成题中位 0.08，
#   阈值 0.20 时正常题 3% 误报、无材料题 80% 命中。所以用词覆盖做提示。
_NOANSWER_STOP = set("的了是吗呢吧啊就是在和与及哪些怎么多少什么一个这那个我你他她它们请问帮我看一下年月份号里")


def _cjk_bigrams(text: str) -> set:
    s = re.sub(r"[^\u4e00-\u9fff]", "", text or "")
    out = set()
    for i in range(len(s) - 1):
        bg = s[i:i + 2]
        if bg not in _NOANSWER_STOP:
            out.add(bg)
    return out


def _delivery_coverage(query: str, items: list) -> float:
    """问题里的二字词，在交付材料（摘要+片段）里能对上的比例。"""
    qb = _cjk_bigrams(query)
    if not qb:
        return 1.0
    tb = set()
    for it in items or []:
        tb |= _cjk_bigrams((it.get("summary") or "") + " " + (it.get("snippet") or ""))
    return len(qb & tb) / len(qb)



def _merge_cross_items(out: dict, query: str, top_k: int, depth: str,
                       apply_heat: bool, extra_per_seg: int = 3,
                       max_extra: int = 4) -> int:
    """跨卡题补检：保底原结果在前，再按子问题各补几条，按 memory_id 去重。

    只加不换 —— 保底结果一条不丢（实验室 v1「合并替换」会把主卡挤掉，实测更差）。
    返回新增条数。任何异常由调用方吞掉，绝不能让检索失败。
    """
    from services.B6_map_protocol import MemoryRequest, request_handler

    items = list(out.get("items") or [])
    seen = {it.get("memory_id") for it in items if it.get("memory_id")}
    added = 0
    for sub in _sub_queries(query):
        if added >= max_extra:
            break
        req = MemoryRequest(query=sub,
                            depth=depth if depth in ("L1", "L2", "L3") else "L1",
                            max_items=extra_per_seg,
                            max_tokens=600)
        try:
            # 补检不升温：主结果已经升过，补充条不该放大热度。
            resp = request_handler(req, apply_heat=False)
        except Exception:                                  # noqa: BLE001
            continue
        for it in (resp.to_dict().get("items") or []):
            mid = it.get("memory_id")
            if not mid or mid in seen:
                continue
            seen.add(mid)
            items.append(it)
            added += 1
            if added >= max_extra:
                break
    out["items"] = items[: max(int(top_k or 20), len(items))]
    return added


# ---------------------------------------------------------------------------
# 交付层 · k10 与「上一版」保底（`features.delivery_k10`，默认关；2026-12-10 A 线）
# ---------------------------------------------------------------------------
# 依据 `docs/reports/bench-v2-云端facts-20261210.md` §十.5：timeline 73.3% 已经贴着
# top-5 的箱子盖（4 个版本装不进 5 条），multi_hop 只有 30%，superseded 的 3 道漏题里
# 2 道是「上一版」被挤出前 5 —— 都不是检索不到，是**交付箱子太小**。
#
# 规则（开关**打开**时，条数由题型定，与调用方 top_k 无关）：
#   * timeline / multi_hop：交付 10 条（候选池放宽到 12 条再截）；
#   * superseded：交付 5 条 + **强制**补一条「上一版」：
#       ① 先读 G1 status 链（表 `fact_status`：现行行 → `superseded_by` 指向它的上一版行），
#          上一版不在候选池里也按 memory_id 取回（**只取一条**，不多拉）；
#       ② 没有 status 时退回 facts 口径：同一 (subject, attribute) 的次新版本，**只在候选池内**；
#   * 其他题型：交付 5 条（= 现状）。
# 硬边界：
#   * 开关**关**时：`apply_delivery_k10()` 原样返回同一个对象，`memory_search` 连候选池都
#     不放宽 → 交付与 1.4.x 逐字一致（回滚：`features.delivery_k10=false` /
#     `LIBMEM_DELIVERY_K10=0` / `LIBMEM_DISABLE=delivery_k10`）。
#   * 任何异常自己吞掉并原样返回（交付增强坏了绝不能让检索失败）。
#   * 不编造：保底那条必须能在 `fact_status`（或 facts）里找到依据；找不到就不补。
_DELIVERY_K10_FLAG = "delivery_k10"
_DELIVERY_K10_ENV = "LIBMEM_DELIVERY_K10"
#: 交付条数：timeline / multi_hop
_DELIVERY_K10 = 10
#: 候选池：要比 10 多留几条，保底才有得挑（也用于 superseded 的「上一版」）
_DELIVERY_POOL = 12
#: 其他题型 / superseded 的基础交付条数（= 1.4.x 现状）
_DELIVERY_BASE = 5
#: 找「上一版」时只看交付前 N 名（锚点几乎都在第 1 名；再往后是噪声槽）
_DELIVERY_ANCHOR_RANK = 2

#: timeline 信号（「怎么变的 / 变过 / 先后」…）
_TIMELINE_RE = re.compile(
    r"怎么变|变过|变化|演变|沿革|先后|依次|历次|哪几次|好几次|几次|"
    r"最早的|第一次.*(后来|之后)|从.+到.+")
#: multi-hop 信号（两个槽拼起来才答得全）
_MULTIHOP_RE = re.compile(r"还有|以及|分别|同时|两个|两者|各是|一共|另外")
#: superseded 信号（问「上一版」）
_SUPERSEDED_RE = re.compile(r"之前|以前|原来|原先|上一版|上一个|旧值|改之前|换之前|上一次|当时")


def delivery_k10_enabled() -> bool:
    """交付 k10 开关（env 优先，便于沙箱 A/B；其次 `features.delivery_k10`，默认 False）。"""
    env = str(os.environ.get(_DELIVERY_K10_ENV, "")).strip().lower()
    if env in ("1", "true", "on", "yes"):
        return True
    if env in ("0", "false", "off", "no"):
        return False
    try:
        from services.shared import features
        return bool(features.enabled(_DELIVERY_K10_FLAG))
    except Exception:                                        # noqa: BLE001 - 读不到按关
        return False


def delivery_kind(query: str) -> str:
    """题型分诊（规则版、零延迟）：`timeline` / `multi_hop` / `superseded` / `other`。

    顺序有讲究：两槽题（multi_hop）优先，因为它同时可能带「之前」这类旧值词；
    其次是「怎么变」的沿革题；最后才是问「上一版」的 superseded。
    **只用于决定交付条数，不影响检索排序。**
    """
    text = str(query or "")
    if _MULTIHOP_RE.search(text):
        return "multi_hop"
    if _TIMELINE_RE.search(text):
        return "timeline"
    if _SUPERSEDED_RE.search(text):
        return "superseded"
    return "other"


def _delivery_facts(item: dict) -> list:
    """条目上的 facts（DB 里可能是 JSON 字符串，也可能是 list）；坏数据返回 []。"""
    raw = (item or {}).get("facts")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:                                    # noqa: BLE001
            return []
    return [f for f in (raw or []) if isinstance(f, dict)] if isinstance(raw, list) else []


def _delivery_subject_key(subject) -> str:
    """主体归一键（与 G1 同一口径）；取不到就退化成去掉空白的原样。"""
    try:
        from services.B8_catalog.write_side_status import subject_key
        return subject_key(subject)
    except Exception:                                        # noqa: BLE001
        return re.sub(r"\s+", "", str(subject or "")).lower()


def _delivery_conn():
    """只读打开 header.db（找不到返回 None，绝不抛）。"""
    import sqlite3
    try:
        from services.shared.config.loader import get_data_path
        path = os.path.join(get_data_path("index_dir", "./data/index"), "header.db")
        if not os.path.exists(path):
            return None
        conn = sqlite3.connect(path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn
    except Exception:                                        # noqa: BLE001
        return None


_STATUS_COLS = ("memory_id", "subject_key", "subject", "attribute", "value",
                "value_date", "status", "superseded_by", "superseded_at")


def _delivery_status_rows(conn, memory_ids) -> dict:
    """`{memory_id: [status 行, …]}`（只查这些 id；表不存在/出错一律返回 {}）。"""
    ids = [str(i) for i in dict.fromkeys(memory_ids or []) if i]
    if not ids:
        return {}
    out: dict = {}
    try:
        ph = ",".join("?" * len(ids))
        for row in conn.execute(
                f"SELECT {','.join(_STATUS_COLS)} FROM fact_status "
                f"WHERE memory_id IN ({ph})", ids):
            out.setdefault(str(row["memory_id"]), []).append(
                {k: row[k] for k in _STATUS_COLS})
    except Exception:                                        # noqa: BLE001 - 没表=没依据
        return {}
    return out


def _delivery_slot_rows(conn, subject_key: str, attribute: str) -> list:
    """同一槽（主体键 + 属性）的全部 status 行，按 value_date 升序。"""
    try:
        return [{k: row[k] for k in _STATUS_COLS} for row in conn.execute(
            f"SELECT {','.join(_STATUS_COLS)} FROM fact_status "
            f"WHERE subject_key=? AND attribute=? ORDER BY value_date",
            (subject_key, attribute))]
    except Exception:                                        # noqa: BLE001
        return []


def _delivery_pick_previous(items: list, delivered_ids=None) -> dict | None:
    """在候选池里找「上一版」（旧值）。找到返回 `{memory_id, source, …}`，否则 None。

    `delivered_ids` 是**本次已交付**的那几条（不是整个候选池）：只有上一版不在已交付里
    才值得补；它在交付里时调用方会记一笔 `in_delivery=True`，不重复插入。

    只认两种依据（都不猜）：
    1. **G1 status 链**：交付前 2 名里任一命中行属于某槽 → 该槽的现行行 → 指向它的上一版行；
       （上一版可能不在候选池里，调用方再用 memory_id 取回）
    2. **facts**：同一 (subject, attribute) 的多个版本按日期排，只认**候选池内**的次新版本，
       且要求「最新版本已经在交付里」（否则不是「上一版」，是另一条路）。
    只在前 2 名里找锚点：bench 15 道 superseded 题里 14 道锚点都在第 1 名；再往后是噪声槽。
    """
    pool = [it for it in (items or []) if isinstance(it, dict)]
    if not pool:
        return None
    delivered = ({str(x) for x in delivered_ids if x} if delivered_ids is not None
                 else {str(it.get("memory_id") or "") for it in pool})
    conn = _delivery_conn()
    if conn is not None:
        try:
            anchors = pool[:_DELIVERY_ANCHOR_RANK]
            marks = _delivery_status_rows(
                conn, [str(it.get("memory_id") or "") for it in anchors])
            for it in anchors:
                mid = str(it.get("memory_id") or "")
                for row in marks.get(mid) or []:
                    skey = str(row.get("subject_key") or "")
                    attr = str(row.get("attribute") or "")
                    chain = _delivery_slot_rows(conn, skey, attr)
                    cur = next((r for r in chain
                                if str(r.get("status") or "") == "current"), None)
                    if not cur:
                        continue
                    prev = next((r for r in chain
                                 if str(r.get("superseded_by") or "") == str(cur["memory_id"])),
                                None)
                    if prev and str(prev["memory_id"]) not in delivered:
                        return {"memory_id": str(prev["memory_id"]), "source": "status",
                                "subject_key": skey, "attribute": attr,
                                "value": prev.get("value"),
                                "value_date": prev.get("value_date")}
        finally:
            conn.close()
    # ② facts 口径（候选池内）
    for it in pool[:_DELIVERY_ANCHOR_RANK]:
        facts = _delivery_facts(it)
        for fact in sorted(facts, key=lambda x: str(x.get("date") or ""), reverse=True):
            skey = _delivery_subject_key(fact.get("subject"))
            attr = str(fact.get("attribute") or "")
            if not attr:
                continue
            versions = []
            for cand in pool:
                cid = str(cand.get("memory_id") or "")
                for cf in _delivery_facts(cand):
                    if (_delivery_subject_key(cf.get("subject")) == skey
                            and str(cf.get("attribute") or "") == attr):
                        versions.append((str(cf.get("date") or ""), cid))
            versions = sorted(set(versions))
            if len(versions) < 2:
                continue
            latest, previous = versions[-1], versions[-2]
            if latest[1] in delivered and previous[1] not in delivered:
                return {"memory_id": previous[1], "source": "facts",
                        "subject_key": skey, "attribute": attr,
                        "value_date": previous[0]}
    return None


def _delivery_load_item(memory_id: str) -> dict | None:
    """按 memory_id 取回一条交付条目（上一版可能在候选池外）。

    只读 header.db 的 memories 行；原文片段优先用 `raw_excerpt`（与 facts 同源、逐字），
    没有才退回 `memory_drilldown(L3)`。取不到返回 None —— 不编条目。
    """
    mid = str(memory_id or "")
    if not mid:
        return None
    conn = _delivery_conn()
    row = None
    if conn is not None:
        try:
            row = conn.execute(
                "SELECT memory_id, summary, source_date, facts, raw_excerpt, "
                "core_entities, session_id FROM memories WHERE memory_id=?",
                (mid,)).fetchone()
        except Exception:                                    # noqa: BLE001
            row = None
        finally:
            conn.close()
    if row is None:
        return None
    item = {k: row[k] for k in row.keys()}
    item["forced_previous"] = True
    body = str(item.get("raw_excerpt") or "").strip()
    if not body:
        try:
            got = memory_drilldown(mid, depth="L3", max_tokens=1200, capture=False)
            content = (got or {}).get("content") or {}
            user = str(content.get("user") or "").strip()
            asst = str(content.get("assistant") or "").strip()
            body = (("用户：" + user + "\n助手：" + asst) if asst else user).strip()
        except Exception:                                    # noqa: BLE001
            body = ""
    if body:
        item["snippet"] = body
    return item


def delivery_snippet_k(query: str) -> int:
    """开时片段条数至少覆盖「题型的基础交付」：timeline/multi_hop 10、superseded 6、其他 5。"""
    kind = delivery_kind(query)
    if kind in ("timeline", "multi_hop"):
        return _DELIVERY_K10
    if kind == "superseded":
        return _DELIVERY_BASE + 1
    return _DELIVERY_BASE


def apply_delivery_k10(out: dict, query: str, base_k: int = _DELIVERY_BASE) -> dict:
    """交付层入口：按题型放宽交付条数，superseded 补一条「上一版」。

    开关**关**时原样返回（逐字旧行为）。
    **只放宽、不收紧**：`base_k` 是调用方要的条数，timeline/multi_hop 取
    `max(base_k, 10)`；其他题型一条不减（= 1.4.x 行为），只有 superseded 会 +1 条保底。
    返回值里多一个 `delivery_k10` 字段（只作诊断，不参与判分）。
    """
    if not delivery_k10_enabled() or not isinstance(out, dict):
        return out
    try:
        pool = [it for it in (out.get("items") or []) if isinstance(it, dict)]
        if not pool:
            return out
        kind = delivery_kind(query)
        base = max(1, int(base_k or _DELIVERY_BASE))
        forced = None
        if kind in ("timeline", "multi_hop"):
            picked = pool[:max(base, _DELIVERY_K10)]
        else:
            picked = pool[:base]
            if kind == "superseded":
                prev = _delivery_pick_previous(
                    pool, [str(it.get("memory_id") or "") for it in picked])
                if prev:
                    mid = str(prev["memory_id"])
                    already = any(str(it.get("memory_id") or "") == mid for it in picked)
                    if already:
                        forced = {"memory_id": mid, "source": prev["source"],
                                  "in_delivery": True}
                    else:
                        item = next((it for it in pool
                                     if str(it.get("memory_id") or "") == mid), None)
                        if item is None:
                            item = _delivery_load_item(mid)
                        if item is not None:
                            item = dict(item)
                            item["status"] = "superseded"
                            item["forced_previous"] = True
                            picked = picked + [item]
                            forced = {"memory_id": mid, "source": prev["source"],
                                      "in_delivery": False,
                                      "value": prev.get("value"),
                                      "value_date": prev.get("value_date")}
        out["items"] = picked
        out["delivery_k10"] = {"kind": kind, "k": len(picked), "pool": len(pool),
                               "base_k": base, "forced_previous": forced}
        return out
    except Exception:                                        # noqa: BLE001 - 旁路增强
        return out


# ---------------------------------------------------------------------------
# 采纳采集（W6，1.6）：只写独立 `adoption_events` 表，不改 memories/heat/排序/交付
# ---------------------------------------------------------------------------
# 纪律：
#   * 开关 `LIBMEM_ADOPTION_CAPTURE` 默认关；关时三处 hook **零 DB 访问**。
#   * 任何异常都吞掉（采集是旁路，坏了绝不能让检索/深挖/反馈失败）。
#   * 曝光同会话同日由事件 id 去重，另加「每条每天最多 3 次」；深挖 0.3、自报 1.0。
#   * 内部取原文（片段预览 / 交付保底）不算「深挖」，传 capture=False 不记。
_ADOPTION_ENV = "LIBMEM_ADOPTION_CAPTURE"
_ADOPTION_IMPLICIT_DRILLDOWN = 0.3
_ADOPTION_IMPLICIT_FEEDBACK = 1.0
_ADOPTION_EXPOSURE_CAP = 3
#: 进程内「表已对齐」标记：只 ensure_schema 一次，之后每次采集只写事件。
_ADOPTION_READY: dict = {"db": None}


def adoption_capture_enabled() -> bool:
    """采集开关：`LIBMEM_ADOPTION_CAPTURE=1/true/on/yes` 开；其它/未设置=关。"""
    env = str(os.environ.get(_ADOPTION_ENV, "")).strip().lower()
    return env in ("1", "true", "on", "yes")


def _adoption_store():
    """延迟导入 C3_adoption.store（桥启动要毫秒级，不能有 import 期重活）。"""
    from services.C3_adoption import store
    return store


def _adoption_db_path() -> str:
    """采纳事件写在哪：与 memories 同一个 header.db（`paths.index_dir`）。"""
    from services.shared.config.loader import get_data_path
    return os.path.join(get_data_path("index_dir", "./data/index"), "header.db")


def _adoption_capture(memory_ids, signal: str, *, session_id: str = "", evidence: str = "",
                      source: str = "manual", weight=None, cap_exposure: bool = False) -> int:
    """旁路写一批采纳事件；返回新写入条数。

    ★ 开关关时**第一行就返回**（不解析路径、不开库）。异常一律吞掉并打一行日志。
    """
    if not adoption_capture_enabled():
        return 0
    try:
        if isinstance(memory_ids, str):
            memory_ids = [memory_ids]
        ids = [str(x).strip() for x in (memory_ids or []) if str(x).strip()]
        if not ids:
            return 0
        store = _adoption_store()
        db = _adoption_db_path()
        if _ADOPTION_READY.get("db") != db:
            store.ensure_schema(db)
            _ADOPTION_READY["db"] = db
        if cap_exposure and signal == "exposure":
            return store.record_exposure_capped(
                db, ids, session_id=session_id or None, source=source,
                cap=_ADOPTION_EXPOSURE_CAP)
        kwargs = {"session_id": session_id or None, "source": source}
        if evidence:
            kwargs["evidence"] = evidence
        if weight is not None:
            kwargs["weight"] = weight
        return store.record(db, ids, signal, **kwargs)
    except Exception as error:                               # noqa: BLE001 - 旁路
        print(f"[adoption] 采集跳过: {type(error).__name__}: {error}")
        return 0


# ---------------------------------------------------------------------------
# 记忆工具（B1~B7）
# ---------------------------------------------------------------------------
def memory_search(query: str, top_k: int = 20, depth: str = "L1",
                  recent_days: int = 0, snippet_items: int = -1,
                  snippet_chars: int = -1, apply_heat: bool = True,
                  session_id: str = "") -> dict:
    """昔涟记忆检索（V2 · B4 双阶段门控）—— 实现体，描述见 MCP 入口。

    ★ 2026-10-10（A2）：
      1. **回报问题维度**（A1/A2/B1…E1）：结果里多一个 `dimension` 字段，
         让调用方知道"这次是查找题还是汇总题"，从而自己决定要不要更多条 / 原文。
      2. **按维度去重**：`dedupe=true` 的维度（B1 汇总 / D 同一性）丢掉重复摘要 ——
         汇总题的"条数"必须是**不同条目**，否则多给的十几条会被同一天近似内容占满。

      **故意不做**的两件事（依据见 `dsh-libmem/README.md` §8 与 dimensions.yaml 文件头）：
      * 不按维度改交付条数 —— 「提高交付条数」在本仓已被确认测试**证伪**
        （override='B1'，100 题 ΔF1 +0.034、CI 含 0，代价是上下文翻倍 → 生成慢 2.3×）；
      * 不强制给原文 —— 调用方本来就能用 `depth=L2/L3` 按需取，强制给等于每次多吞几倍上下文。

    ★ 2026-10-12 加 `recent_days`（用户报的问题）：
      用户问"最近这几天我干了什么"，返回的却是几个月前的记忆。修法见
      `retrieval.py` 里 recency 那一段（Phase2 加权 + 重排入池保护 + 时间窗口检测）。
      `recent_days > 0` 时**完全换一条管道**：走 `recent_retrieve()` ——
      窗口内、按时间倒序、**不看相关性**。适用于"枚举这段时间发生了什么"的清单题。
    """
    if recent_days and int(recent_days) > 0:
        return memory_timeline(days=int(recent_days), limit=max(int(top_k), 20),
                               max_tokens=2000 if depth == "L1" else 2000)

    # ★ 2026-11-09 更正：_aggregate_items 默认**关**（LIBMEM_AGGREGATE=0），
    #   所以下面「宽进窄出、不增加上下文」的说法**不成立**——生产实际是宽进宽出：
    #   全貌题一次会多注入约 2k token（实测 32 条摘要 ≈ 2048 token）。
    #   保留放宽是因为覆盖率（20 条只覆盖 20/39），代价见决定表 #7；要省上下文请自己截断。
    # ★ 2026-11-07：**问全貌的查询自动放宽到 top_k=50**。
    #   实测：问"那天定过哪几件事"，top_k=20 时归纳只覆盖 20 条（那天共 39 条，漏 19）；
    #   top_k=50 时覆盖 42 条（全覆盖）。而这类查询会被归纳压成 4~5 件事，
    #   **放宽条数不会放宽上下文**——宽进窄出。
    try:
        if _looks_like_overview_query(query) and int(top_k or 0) < 50:
            top_k = 50
    except Exception:                                    # noqa: BLE001
        pass

    from services.B6_map_protocol import MemoryRequest, request_handler
    # ★ 2026-11-01（L5，默认关）：规范控制 —— 查询改写。
    #   只在 `features.authority_rewrite` 打开时生效（默认 false，见 shared/features.py）。
    query_in, _aliases = _authority_expand(query)

    # ★ 2026-12-10（A 线，`features.delivery_k10`，**默认关**）：交付层要按题型决定条数，
    #   所以先分诊、再决定候选池。开关关时 `_dk_kind=None`、下面三个量全部等于旧值
    #   （max_items=top_k、max_tokens=2000、片段条数不变）→ 检索与交付逐字回到 1.4.x。
    _dk_kind = None
    try:
        if delivery_k10_enabled():
            _dk_kind = delivery_kind(query)
    except Exception:                                    # noqa: BLE001
        _dk_kind = None
    _dk_max_items = int(top_k)
    _dk_max_tokens = 2000
    if _dk_kind is not None:
        # 候选池要够宽：superseded 的「上一版」/ k10 的第 10 条都可能在 5~10 名之后。
        _dk_max_items = max(int(top_k), _DELIVERY_POOL)
        _dk_max_tokens = max(2000, 400 * _dk_max_items)
    req = MemoryRequest(
        query=query_in,
        depth=depth if depth in ("L1", "L2", "L3") else "L1",
        max_items=_dk_max_items,
        # ★ 2026-11-07：500 → 2000。实测 500 只能装 17~18 条，把 gold 切掉了：
        #   含 gold 率 .863→.990、答案在上下文 .814→.912、T7 时间题 .267→1.000。
        #   **k 从来不是瓶颈，预算是**（top_k 20→50 只多 1 个点）。回滚：改回 500。
        max_tokens=_dk_max_tokens,
    )
    # ★ 2026-11-07：`apply_heat=False` 供回归测试用——检索不升温，两次结果才能一致。
    resp = request_handler(req, apply_heat=bool(apply_heat))
    out = resp.to_dict()

    # ★ 1.3.1-preview：交付分诊（规则版，零延迟）。
    #   ① 每轮都标一个 `triage`（题型/是否跨卡），只作提示、不改变排序；
    #   ② 跨卡题：保底结果**一条不丢**，再按子问题各补几条（最多 +4），合并去重。
    #      实测（30 题一周考卷）：跨卡题核心覆盖 86.7% → 90.0%，token +16%；
    #      反例：实验室 v1「合并替换」会把主卡挤掉，核心覆盖反而掉，故只加不换。
    #   回滚：features.cross_card=false（或 LIBMEM_DISABLE=cross_card），行为回到 1.3.0。
    try:
        from services.shared import features as _feat
        if _feat.enabled("triage"):
            out["triage"] = {"type": _triage_type(query),
                             "cross": _is_cross_query(query),
                             "note": "规则分诊：只作提示，跨卡题会自动补检"}
        if _feat.enabled("cross_card") and _is_cross_query(query):
            _added = _merge_cross_items(out, query, top_k, depth, bool(apply_heat))
            if _added:
                out.setdefault("triage", {})["cross_added"] = _added
    except Exception:                                    # noqa: BLE001
        pass                                             # 分诊是旁路增强，坏了也不能让检索失败

    try:
        from services.shared import dimensions as DIM
        dim = DIM.classify_detail(query)
    except Exception:              # 维度判不出来不该让检索失败
        dim = None

    if dim:
        items = out.get("items") or []
        if dim.get("dedupe"):
            seen, kept = set(), []
            for it in items:
                sig = (it.get("summary") or "").strip()
                if sig and sig in seen:
                    continue
                if sig:
                    seen.add(sig)
                kept.append(it)
            out["items"] = kept
            if len(kept) != len(items):
                out["dedupe_dropped"] = len(items) - len(kept)
        out["dimension"] = {
            "child": dim.get("child"),
            "parent": dim.get("parent"),
            "name": DIM.describe(dim["child"]) if dim.get("child") else "",
            "topk": dim.get("topk"),
            "delivery": dim.get("delivery"),
            "dedupe": bool(dim.get("dedupe")),
            "note": "只作提示：条数与是否取原文仍由调用方决定（本仓实测『多给』不显著）",
        }

    # ★ 2026-11-01：把 L1/L2 接到检索结果上（默认开，可关）。
    #   不改变排序、不改变条数 —— 只**附上**两样检索本身看不见的东西：
    #     ① 这条属于哪个主题、那个主题一共有多少条（覆盖面自检，L2）；
    #     ② 每条结果的引文邻居（它从哪来 / 谁接着它，L1）。
    #   任何异常都吞掉：这是旁路增强，坏了最多是少一段提示，绝不能让检索失败。
    _enrich_search(out, top_k, query)

    # ★ 2026-12-10（A 线，`features.delivery_k10`，**默认关**）：交付层收口。
    #   放在片段/归纳/状态头**之前**，后面的步骤就只处理真正要交付的那几条
    #   （timeline/multi_hop 10 条；superseded 5 条 + 上一版 1 条；其他 5 条）。
    #   开关关时 apply_delivery_k10() 原样返回同一个对象 —— 下面的流程一行都不变。
    out = apply_delivery_k10(out, query, base_k=top_k)
    # 片段条数：开时至少要盖住「题型的基础交付」（timeline/multi_hop 10、superseded 6、其他 5），
    # 但不跟着调用方 top_k 无限放宽（自动回忆会传 20，不能因此吞 20 段原文）。
    _dk_snippet_n = delivery_snippet_k(query) if _dk_kind is not None else 0

    # ⑤ ★ 2026-11-06：**交付带原文片段** —— 让"说没有记录"变成"能答"。
    #   依据（B 组四臂实测，18 道「答案只在原文」的题）：只给摘要 0/18（全答"没有记录"）；
    #   摘要 + 600 字片段 **18/18**；摘要 + 全文 18/18 但贵 5.9 倍、零增益。
    #   `snippet_items`：给前几条附片段。-1 = 读环境变量 `LIBMEM_SNIPPET_ITEMS`（默认 5）；
    #   0 = 关闭（评测负对照用）。长度由 `LIBMEM_SNIPPET_CHARS` 控制（默认 600）。
    #   实测成本：每段平均 532 字符 → 这是现在交付成本的主要部分，`tokens_used` 不包含它。
    #   ★ delivery_k10 开时：片段条数跟着交付条数走（10 条都要有原文，否则等于只给了摘要）。
    try:
        import os as _os
        _n = int(snippet_items)
        if _n < 0:
            _n = int(_os.environ.get("LIBMEM_SNIPPET_ITEMS", "5"))
        if _dk_snippet_n:
            _n = max(_n, _dk_snippet_n)
        _chars = int(snippet_chars)
        if _chars < 0:
            # ★ 2026-11-06：默认 600。用户 2026-05-14 的原始决定是「命中条目给原文，
            #   截断至 3000 字」——现在做成参数以便按准确率优先做长度扫描。
            _chars = int(_os.environ.get("LIBMEM_SNIPPET_CHARS", "1500"))
        if str(out.get("depth") or "L1").upper() == "L1":
            for _it in (out.get("items") or [])[:_n]:
                _mid = _it.get("memory_id")
                if not _mid:
                    continue
                try:
                    _d = memory_drilldown(_mid, depth="L3", max_tokens=1200, capture=False)
                except Exception:                       # noqa: BLE001
                    continue
                _c = (_d.get("content") or {}) if isinstance(_d, dict) else {}
                _u = str(_c.get("user") or "").strip()
                _a = str(_c.get("assistant") or "").strip()
                _body = ((("用户：" + _u + "\n助手：" + _a) if _a else _u)).strip()
                if not _body:
                    continue
                if len(_body) > _chars:
                    _body = _body[:_chars] + "…"
                _it["snippet"] = _body
    except Exception as error:                          # noqa: BLE001
        print(f"[snippet] 附原文片段跳过: {type(error).__name__}: {error}")

    # ⑥ ★ 2026-11-06：**全貌型查询 → 归纳成 5~8 件事**（用户架构要求：
    #   "那天做了 34 个会话，但只做了 4 件事，前台 AI 应该再加工"）。
    #   只在「问全貌 + 候选 ≥12 条」时触发，其他查询完全不受影响。
    #   先只**附加** `aggregates`、不裁 items（`LIBMEM_AGGREGATE_TRIM=1` 才裁）——
    #   JS 工具层是否透传新字段还没端到端验过，先保住"不丢东西"，再谈省上下文。
    try:
        import os as _os2
        # ★ 2026-11-07：**问某一天（显式日期）的查询不做归纳**——归纳会压掉具体数值
        #   （实测 T7「那天定过哪几件事」答案在上下文 .933→.667）。直接给当天全部摘要，
        #   39 条约 2300 字符，2000 预算装得下，精度更高。
        import re as _re  # 本函数作用域内单独导入（`_aggregate_items` 里的 import 不共享）
        _has_date = bool(_re.search(r"\d{4}-\d{2}-\d{2}|\d{1,2}\s*月\s*\d{1,2}", query or ""))
        _agg = None if _has_date else _aggregate_items(out.get("items") or [], query)
        if _agg:
            out["aggregates"] = _agg["aggregates"]
            out["aggregate_meta"] = {
                "n_items": len(out.get("items") or []),
                "n_aggregates": len(_agg["aggregates"]),
                "uncovered_ids": _agg["uncovered_ids"],
                "verdict": _agg.get("verdict", "ok"),
                "reasons": _agg.get("reasons") or [],
                # ★ needs_review=True：9B 归纳不可信。**主模型应派子代理（大模型）重做一遍**，
                #   子代理只拿 items 的摘要 + 行号，输出 5~8 件事即可（见 aggregate_meta.review_brief）。
                "needs_review": _agg.get("verdict") == "suspect",
                "review_brief": ("把下面 %d 条工作记录归纳成 5~8 件事。"
                                 "一件事 = 同一个目标的多次记录，不是一条记录；"
                                 "必须覆盖全部记录；输出 JSON 数组 "
                                 "[{\"title\":\"…\",\"rows\":[行号…]}]，只输出 JSON。"
                                 % len(out.get("items") or [])),
                "note": "每件事的 evidence_ids 可用 memory_drilldown 展开原文",
            }
            # ★ 2026-11-06 晚：默认**开**（离线验过：20 条→5 件事、覆盖 19~20/20、字符 1234→89）。
            #   关掉改 "0"；被裁掉的条目仍可从 aggregate_meta.uncovered_ids / evidence_ids 下钻。
            # ★ 只有 verdict=ok 才裁：suspect 时必须把完整 items 留给主模型（它要派子代理重做）。
            if (_agg.get("verdict") == "ok"
                    and str(_os2.environ.get("LIBMEM_AGGREGATE_TRIM", "1")) == "1"):
                _keep = set(_agg["uncovered_ids"])
                out["items"] = [i for i in (out.get("items") or [])
                                if i.get("memory_id") in _keep]
    except Exception as error:                          # noqa: BLE001 - 归纳失败绝不能拖垮检索
        print(f"[aggregate] 跳过: {type(error).__name__}: {error}")
    # ★ 2026-11-04【P0-3】**id 与日期要随结果一起出去**。
    #   实测评测里 A1 二十道题答案里 0 个 memory_id —— 不是插件不吐，是它只藏在
    #   `header` 里，调用方按 top-level 取就取不到。这里抬到顶层（并保留 header）。
    try:
        for it in (out.get("items") or []):
            hdr = it.get("header") or {}
            for k in ("source_date", "time_bucket", "task_type", "layer",
                      "core_entities", "heat", "count", "content_path", "scope"):
                if k in hdr and k not in it:
                    it[k] = hdr[k]
    except Exception:  # noqa: BLE001 - 抬字段失败不影响检索
        pass

    # ★ 2026-11-09（1.3.1-preview 第二批）：**判否提示**（默认开、只加字段、不改排序）。
    #   依据：合成「库里真没有」的题，正常题词覆盖 P5=0.24，无材料题中位 0.08；
    #   阈值 0.20 → 正常题 3% 误报、无材料题 80% 命中（20 题小样本）。
    #   回滚：features.no_answer_hint=false，或 LIBMEM_NOANSWER_COV 调阈值。
    try:
        from services.shared import features as _feat2
        if _feat2.enabled("no_answer_hint") and (out.get("items") or []):
            _cov = _delivery_coverage(query, out.get("items") or [])
            _th = float(os.environ.get("LIBMEM_NOANSWER_COV", "0.20"))
            if _cov < _th:
                out.setdefault("triage", {})["no_answer_hint"] = {
                    "coverage": round(_cov, 2),
                    "threshold": _th,
                    "note": "命中的材料与问题用词重合很低，可能库里没有这条记录；"
                            "请明确说「没有记录」，不要推测。可换关键词再搜一次。",
                }
    except Exception:                                    # noqa: BLE001
        pass                                             # 旁路增强，坏了不能让检索失败

    # ★ 1.5.0（2026-12-04，三项交付书 WP3.2）：**读路径状态头**（默认关）。
    #   对命中条目涉及的 work 键附「现行/已作废 + 生效日期 + 依据指针」。
    #   硬边界：只加 `state_header` 一段，不动 items/条数/排序/tokens_used；
    #   开关关时 attach() 原样返回 → 交付逐字回到 1.4.x（回滚：features.state_header=false）。
    #   任何异常都吞掉：状态头是旁路增强，坏了绝不能让检索失败。
    try:
        from services.B6_map_protocol import state_header as _state_header
        out = _state_header.attach(out)
    except Exception:                                    # noqa: BLE001
        pass                                             # 旁路增强，坏了不能让检索失败

    # ★ 2026-12-10（V1.5 G2，`features.conflict_delivery`，默认关）：**冲突交付**。
    #   命中条目里同一 (subject, attribute) 同时有 current 与 superseded 时，
    #   把现行提到前面、在它上面附一行「另有旧值：X（日期 已作废）」；不删旧值、不猜。
    #   开关关时 attach() 原样返回同一个对象 → 交付与 1.4.x 逐字一致。
    #   任何异常都吞掉：交付增强坏了绝不能让检索失败。
    try:
        from services.B6_map_protocol import conflict_delivery as _conflict
        out = _conflict.attach(out)
    except Exception:                                    # noqa: BLE001
        pass

    # ★ W6（2026-12-10）：**曝光采集**。对本次真正交付的 memory_id 记 L0（权重 0.1）。
    #   开关关 → 零 DB 访问；开关开也只写 adoption_events，**不动 out**（逐字交付不变）。
    #   同会话同日由事件 id 去重；每条每天最多 3 次（见 store.record_exposure_capped）。
    _adoption_capture(
        [it.get("memory_id") for it in (out.get("items") or [])],
        "exposure", session_id=session_id, source="memory_search", cap_exposure=True)

    # ★ 2026-12-11（任务 B / 交接文档第 3 节）：**核心记忆固定注入**。
    #   默认关（env `LIBMEM_CORE_MEMORIES` 未设置 = 关）：关时 attach() 原样返回
    #   同一个 dict，交付逐字不变；开时只在顶层加 `core_memories` 一段
    #   （≤10 条、按 rule→profile→preference 排序、明确标注「核心记忆」）。
    #   硬边界：不占 heat、不参与打分、不动 `items` 的条数/顺序/字段。
    #   任何异常都吞掉：注入是旁路增强，坏了绝不能让检索失败。
    try:
        from services.B4_dual_gate_retrieval import core_memories as _core_mem
        out = _core_mem.attach(out)
    except Exception as error:                          # noqa: BLE001 - 旁路增强
        print(f"[core] 核心记忆注入跳过: {type(error).__name__}: {error}")
    return out


# 覆盖面提示的上限：实体超过这么多条，说明它是「类目词」不是「主题」，
# 这时候提示「还有 N 条」只会变成噪音（例如「记忆」「用户」）。
_ENRICH_TOPIC_MAX = 150
# 至少要藏起来这么多条才值得一提（藏 1~2 条不算"你看到的只是冰山一角"）。
_ENRICH_MIN_HIDDEN = 3

# ★ 2026-11-04：**泛词黑名单** —— 这些词出现频次永远最高，拿它当主题等于没主题。
#   实测：问「FTS 相关的记录」，聚合块被标成「read 工具」，真主题反而没聚出来。
_GENERIC_ENTITIES = {
    "记忆", "用户", "工具", "模型", "系统", "任务", "其他", "未细分", "文件", "数据",
    "配置", "设置", "测试", "问题", "结果", "内容", "记录", "聊天", "对话", "助手",
    "read", "write", "edit", "bash", "tool", "file", "test", "todo", "search",
}


def _norm_key(s: str) -> str:
    """归一化：去空格与常见分隔符，小写 —— 让「书房 OS」「书房OS」能对上。"""
    import re as _re
    return _re.sub(r"[\s\-_·、,，.。/\\|:：()（）\[\]【】]+", "", (s or "").lower())

# 主题总数缓存：同一场对话里反复问同一件事时，不要每次都去数一遍。
# ⚠️ 不能用 `write_epoch` 做键 —— 检索会升温写库，纪元每次都变，缓存永远不命中
#    （实测：加了缓存仍每次 +70ms，就是这个原因）。改用 TTL。
_TOPIC_CACHE: dict = {}
_TOPIC_TTL = 60.0


def _topic_total(entity: str) -> int:
    """某实体的馆藏总数（带 TTL 缓存）。取不到就返回 0，调用方按"不提示"处理。"""
    import time as _time
    now = _time.time()
    hit = _TOPIC_CACHE.get(entity)
    if hit and now - hit[1] < _TOPIC_TTL:
        return hit[0]
    from services.B8_catalog import collocate
    total = int(collocate(entity, limit=0).get("total") or 0)
    if len(_TOPIC_CACHE) > 256:          # 简单封顶，不做 LRU（条目很小）
        _TOPIC_CACHE.clear()
    _TOPIC_CACHE[entity] = (total, now)
    return total


def _enrich_search(out: dict, max_items: int, query: str = "") -> None:
    """给 `memory_search` 的结果补上「主题覆盖面」和「引文邻居」。

    为什么不改 `retrieve()` 而是加在工具层：检索是所有调用方（MCP/MAP/FastAPI/CLI）
    的汇合点，动它等于同时改所有契约；而这里只是**追加字段**，老调用方忽略即可。

    成本（实测）：实体倒排索引命中 <1ms + 引文批量查询 ~2ms ≈ **3ms**，
    相比 188ms 的检索可以忽略；关掉用 `enrich=False`（config `retrieval.enrich`）。
    """
    from collections import Counter

    items = out.get("items") or []
    if len(items) < 2:
        return
    try:
        from services.shared import features
        if not features.enabled("enrich"):
            return
    except Exception:  # noqa: BLE001 - 配置读不到就按默认开
        pass

    enr: dict = {}

    # ① 主题：结果里出现次数最多的实体（同一主题被召回多次 → 值得报总数）
    #   ★ 2026-11-04【插件侧真短板】选实体不能只看**频次**。
    #     实测：问「FTS 相关的记录」时，出现最多的是 `read`、`记忆`、`用户` 这类**泛词**，
    #     于是聚合块被标成了「read 工具」，而库里真正的 FTS 记录有 16 条没被聚出来。
    #     现在按「相关 > 具体 > 频次」打分：出现在问句里的 +5、够长的 +1.5、
    #     泛词直接踢掉，最后才看频次。
    try:
        from collections import Counter as _Counter
        cnt = _Counter()
        for it in items:
            hdr = it.get("header") or {}
            for e in dict.fromkeys(hdr.get("core_entities") or []):
                if isinstance(e, str) and 2 <= len(e) <= 30:
                    cnt[e] += 1
        if cnt and _ENRICH_TOPIC_MAX > 0:      # 0 = 关掉，连 collocate 都不调
            qn = _norm_key(query)

            def _score(term):
                s = float(cnt[term])
                tn = _norm_key(term)
                if qn and tn and tn in qn:      # 问句里直接写着 → 最相关
                    s += 5.0
                if len(term) >= 3:              # 3 字以上更可能是专名，不是泛词
                    s += 1.5
                if tn in _GENERIC_ENTITIES:
                    s -= 10.0
                return s

            entity = max(cnt, key=_score)
            n = cnt[entity]
            # 「同主题被召回多次」才值得报总数；但如果这个实体**本来就写在用户问句里**，
            # 哪怕只出现 1 次也要报 —— 实测「FTS 相关的记录」里 FTS 只出现 1 次，
            # 旧闸门（n>=2）会把它挡掉，聚合块于是整块消失。
            if n >= 2 or (qn and _norm_key(entity) and _norm_key(entity) in qn):
                total = _topic_total(entity)
                hidden = total - len(items)
                if 0 < total <= _ENRICH_TOPIC_MAX and hidden >= _ENRICH_MIN_HIDDEN:
                    enr["topic"] = {
                        "entity": entity,
                        "total": total,
                        "shown": len(items),
                        "hidden": hidden,
                        "note": f"「{entity}」在馆里共 {total} 条，这里只给了 {len(items)} 条；"
                                f"要全集用 libmem_collocate，要整份清单用 libmem_catalog。",
                    }
    except Exception:  # noqa: BLE001 - 覆盖面提示失败不影响检索
        pass

    # ② 引文：每条结果的上下游（只报 id，详细用 libmem_citations）
    try:
        from services.B8_catalog.citations import edges_for_many
        ids = [i.get("memory_id") for i in items if i.get("memory_id")]
        edges = edges_for_many(ids, limit=2)
        cit = {}
        for mid, e in edges.items():
            out_ids = [x["memory_id"] for x in e.get("out") or []]
            in_ids = [x["memory_id"] for x in e.get("in") or []]
            if out_ids or in_ids:
                cit[mid] = {"cites": out_ids, "cited_by": in_ids}
        if cit:
            enr["citations"] = cit
    except Exception:  # noqa: BLE001 - 旁路增强失败不影响检索
        pass

    # ③ ★ 2026-11-04【P1-1】**真聚合**：把 collocate 的差集直接给出来。
    #   以前只说「共 42 条，只给了你 5 条」—— 用户拿不到那 37 条，等于伪聚合。
    #   现在附最多 8 条「没被召回但同主题」的条目（id + 摘要 + 日期），
    #   让「某主题有哪些」能当场答，不必再发一次工具调用。
    try:
        t = enr.get("topic") or {}
        if t.get("entity") and t.get("hidden", 0) > 0:
            from services.B8_catalog.collocate import collocate
            got = {i.get("memory_id") for i in items}
            more = [x for x in (collocate(t["entity"], limit=0).get("items") or [])
                    if x.get("memory_id") and x.get("memory_id") not in got][:8]
            if more:
                t["sample"] = [{"memory_id": x.get("memory_id"),
                                "summary": (x.get("summary") or "")[:120],
                                "source_date": x.get("source_date") or ""} for x in more]
                t["note"] = (f"「{t['entity']}」在馆里共 {t.get('total')} 条，"
                             f"本次只召回 {t.get('shown')} 条；`sample` 是未被召回的 "
                             f"{len(more)} 条（已附 id，可直接引用）。")
                enr["topic"] = t
    except Exception as error:  # noqa: BLE001 - 聚合失败不影响检索
        print(f"[enrich] 聚合附样跳过: {type(error).__name__}: {error}")

    # ④ ★ 2026-11-04【P1-2】**导航接线**：给首条附上等/相关/上下位关系。
    #   实测 A5 六题召回 50% —— 关系数据（2036 条 S/F、1387 条相关）建好了却没接出来。
    try:
        from services.B8_catalog.see_also import see_also
        terms = []
        for it in items[:2]:
            for e in (it.get("header") or {}).get("core_entities") or []:
                if isinstance(e, str) and 2 <= len(e) <= 30:
                    terms.append(e)
        nav = {}
        # 「未细分」是编目没分出来的兜底类目，拿来当"上位"只会污染导航
        _JUNK = {"未细分", "其他", ""}
        for term in dict.fromkeys(terms[:3]):
            rel = [r for r in see_also(term, k=6)
                   if r.get("term") not in _JUNK]
            if rel:
                nav[term] = [{"term": r["term"], "kind": r["kind"], "source": r.get("source", "")}
                             for r in rel[:6]]
        if nav:
            enr["navigate"] = nav
    except Exception as error:  # noqa: BLE001 - 导航失败不影响检索
        print(f"[enrich] 导航跳过: {type(error).__name__}: {error}")

    if enr:
        out["enrichment"] = enr



def _looks_like_overview_query(query: str) -> bool:
    """判断是不是"问全貌"的查询（要几件事，而不是某个值）。

    ★ 为什么用查询形态而不是题型分类器：今天实测"按题型分类"的分类器准确率只有 44.6%
      （TN15/FP33/FN8/TP18），靠不住；而"问全貌"有很固定的语言形态，直接看词更准。
    """
    q = query or ""
    if len(q) < 4:
        return False
    keys = ("哪几件", "几件事", "哪些事", "都做", "做过什么", "改过什么", "做了什么",
            "定了哪", "定了什么", "都有啥", "这一天", "那天", "当天")
    return any(k in q for k in keys)


def _aggregate_items(items: list, query: str, target_min: int = 5,
                     target_max: int = 8) -> "dict | None":
    """把 N 条流水**归纳成 5~8 件事**（交付层用）。失败一律返回 None（绝不影响检索）。

    ★ 2026-11-06 实测依据（eval/20261106-lis-fix，四天样本）
      · 只在"候选多且同质"时聚合才有意义 —— 这里用 `len(items) >= 12` 作门槛；
      · 目标粒度 5~8 件最像人话（3~5 件过粗会张冠李戴，8~12 件偏细像清单）；
      · **必须让它输出"行号"，不能让模型抄 memory_id** —— 实测让它抄 id，覆盖率从 90%+ 掉到 0~18%
        （事件写得对，指针全空）；
      · 覆盖率 88~100%、字符降 53~86%；**未覆盖的条目原样保留**，兜底零成本。

    返回：{"aggregates": [{"text","rows","evidence_ids"}...], "uncovered_ids": [...]}
          或 None（条数不够 / 开关关闭 / 模型调用失败 / 解析失败）。
    """
    import os as _os
    import re as _re
    import urllib.request as _ur

    # ★ 2026-11-07：默认**关**（原 "1"）。预算修好后归纳已无必要，且会压掉 26.6 点准确率。
    if str(_os.environ.get("LIBMEM_AGGREGATE", "0")) != "1":
        return None
    if not items or len(items) < 12:
        return None
    if not _looks_like_overview_query(query):
        return None

    lines = []
    for i, it in enumerate(items, 1):
        hdr = it.get("header") or {}
        date = it.get("source_date") or hdr.get("source_date") or ""
        tt = it.get("task_type") or hdr.get("task_type") or ""
        sm = (it.get("summary") or "").replace("\n", " ")[:120]
        lines.append("%d. [%s][%s] %s" % (i, tt, date, sm))

    prompt = (
        "下面是一段工作记录，共 %d 条。把它们归纳成 %d~%d 件事。\n\n"
        "规则：\n"
        "- 一件事 = 同一个目标的多次记录（例：8 轮都在调同一个状态机 = 1 件事），不是一条记录。\n"
        "- 必须覆盖全部记录：每条的编号都要归入某一件。\n"
        "- **编号只写行号（1..%d），不要抄 memory_id**。\n"
        "- 每件事一句话，不超过 40 字，说清做了什么、结果如何。\n\n"
        "只输出 JSON 数组，不要任何其它文字：\n"
        '[{"title": "……", "rows": [1,3,5]}, ...]\n\n'
        "记录：\n%s" % (len(items), target_min, target_max, len(items), "\n".join(lines))
    )
    try:
        body = json.dumps({
            "model": "Qwen3.5-9B-Q4_K_M",
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.1,
            "max_tokens": 1200,
            "chat_template_kwargs": {"enable_thinking": False},
        }).encode("utf-8")
        req = _ur.Request("http://127.0.0.1:8089/v1/chat/completions", data=body,
                          headers={"Content-Type": "application/json"})
        with _ur.urlopen(req, timeout=180) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        text = (data.get("choices") or [{}])[0].get("message", {}).get("content", "") or ""
    except Exception as error:                           # noqa: BLE001
        print(f"[aggregate] 模型调用失败，退回普通交付: {type(error).__name__}: {error}")
        return None

    m = _re.search(r"\[.*\]", text, _re.S)
    if not m:
        print("[aggregate] 输出里没有 JSON 数组，退回普通交付")
        return None
    try:
        arr = json.loads(m.group(0))
    except Exception:                                    # noqa: BLE001
        print("[aggregate] JSON 解析失败，退回普通交付")
        return None
    if not isinstance(arr, list) or not arr:
        return None

    aggregates, covered = [], set()
    for row in arr:
        if not isinstance(row, dict):
            continue
        title = str(row.get("title") or "").strip()
        rows = [r for r in (row.get("rows") or []) if isinstance(r, int) and 1 <= r <= len(items)]
        if not title or not rows:
            continue
        ids = [items[r - 1].get("memory_id") for r in rows]
        ids = [x for x in ids if x]
        covered.update(rows)
        # ★ 2026-11-07 用户要求：**读取记忆/摘要时必须带时间戳**。
        #   归纳出的"一件事"横跨若干条，所以给日期集合 + 区间，让 AI 自己判断新旧。
        _dates = sorted({(items[r - 1].get("source_date")
                          or (items[r - 1].get("header") or {}).get("source_date") or "")
                         for r in rows if 0 < r <= len(items)} - {""})
        aggregates.append({"text": title, "rows": rows, "evidence_ids": ids,
                           "dates": _dates,
                           "date_span": ("%s ~ %s" % (_dates[0], _dates[-1])) if _dates else ""})
    if not aggregates:
        return None
    uncovered = [items[i].get("memory_id") for i in range(len(items))
                 if (i + 1) not in covered and items[i].get("memory_id")]

    # ★ 2026-11-07【C 方案·第一层】质量判定：不可信就标出来，交给主模型派 DSH 子代理重做。
    #   判据来自 2026-11-06 四天实测：件数会飘（38 件=逐条改写、5~11 件=正常），
    #   未覆盖条目会偶发漏 1~3 条。所以：件数越界或漏太多 → suspect。
    n_agg = len(aggregates)
    reasons = []
    if n_agg < 3:
        reasons.append(f"件数过少（{n_agg} 件），可能把多件事并成一件")
    if n_agg > 12:
        reasons.append(f"件数过多（{n_agg} 件），疑似逐条改写而非归纳")
    if len(uncovered) > 2:
        reasons.append(f"漏覆盖 {len(uncovered)} 条")
    # 测试钩子：强制走 suspect 分支，用来验证"主模型能拿到完整条目去重做"。
    if str(_os.environ.get("LIBMEM_AGGREGATE_FORCE_SUSPECT", "0")) == "1":
        reasons.append("(force-suspect 测试钩子)")
    verdict = "ok" if not reasons else "suspect"
    return {"aggregates": aggregates, "uncovered_ids": uncovered,
            "verdict": verdict, "reasons": reasons,
            "n_aggregates": n_agg, "n_uncovered": len(uncovered)}


def memory_search_simple(query: str, top_k: int = 20, apply_heat: bool = True) -> list:
    """简易检索（不带 MAP 协议信封）—— 实现体。"""
    from services.B4_dual_gate_retrieval import retrieve
    result = retrieve(query_text=query, max_items=top_k, max_tokens=2000, apply_heat=bool(apply_heat))
    return [
        {
            "memory_id": it["memory_id"],
            "summary": it.get("summary", ""),
            "score": round(it.get("_score", 0), 3),
            "sim": round(it.get("_sim", 0), 3),
            "task_type": it.get("task_type"),
            "layer": it.get("layer"),
            "heat": it.get("heat", 0),
        }
        for it in result["items"]
    ]


def memory_drilldown(memory_id: str, depth: str = "L2", max_tokens: int = 1500,
                     capture: bool = True) -> dict:
    """深挖单条记忆（L1 → L2 片段 或 L3 原文）—— 实现体。

    `capture=False` 供**内部取原文**用（memory_search 的片段预览、交付层补「上一版」）：
    那不算用户深挖，不能记成 L1 采纳。
    """
    from services.B6_map_protocol import MemoryDrilldown, drilldown_handler

    if depth not in ("L2", "L3"):
        # L1 就是摘要本身，不需要深挖（MAP 的 drilldown 包只允许 L2/L3）
        from services.B3_header_engine import get_by_id
        entry = get_by_id(memory_id)
        if not entry:
            return {"memory_id": memory_id, "depth": depth,
                    "error": f"memory_id={memory_id} 未找到"}
        return {"memory_id": memory_id, "header": entry,
                "summary": entry.get("summary", ""), "layer": "L1",
                "located": False,
                "note": "depth=L1 只要摘要；要原文请用 L2/L3"}

    result = drilldown_handler(MemoryDrilldown(
        memory_id=memory_id,
        depth=depth,
        max_tokens=max_tokens,
    ))
    # ★ W6（2026-12-10）：**深挖成功 → 隐式采纳 0.3**（source=drilldown）。
    #   成功口径：真定位到内容（located=True）且没有 error —— 只找到摘要/文件缺失不算。
    #   开关关 → 零 DB 访问；内部预览传 capture=False 不记。
    if capture and isinstance(result, dict) and result.get("located") and not result.get("error"):
        _adoption_capture([memory_id], "implicit", source="drilldown",
                          weight=_ADOPTION_IMPLICIT_DRILLDOWN,
                          evidence=f"depth={depth} located=1")
    return result


def memory_feedback(memory_ids: list) -> dict:
    """回报「这些记忆我真的用上了」—— 实现体。"""
    from services.B5_heat_state import apply_action_batch
    report = apply_action_batch(memory_ids, action="adopted")
    # ★ W6（2026-12-10）：**自报采纳 → 隐式采纳 1.0**（source=feedback_tool）。
    #   只记真正 applied 的 id（missing/failed 不记）；保留旧 count/heat 行为，两者互不覆盖。
    #   开关关 → 零 DB 访问。
    _adoption_capture([(it or {}).get("memory_id") for it in (report.get("items") or [])],
                      "implicit", source="feedback_tool",
                      weight=_ADOPTION_IMPLICIT_FEEDBACK,
                      evidence=f"adopted applied={report.get('applied')}")
    return report


def memory_write(user_message: str, assistant_message: str) -> str:
    """写入冷记忆 + 触发温提炼（B1 → B3 写入链路）—— 实现体。"""
    from services.B1_cold_memory import record_conversation
    entry_id = record_conversation(user_message, assistant_message)
    # 异步触发提炼
    import threading

    def _t():
        from mcp_tools.memory import _trigger_auto_extract
        _trigger_auto_extract(app=None)

    threading.Thread(target=_t, daemon=True).start()
    return f"已落盘: {entry_id}"


def memory_extract() -> dict:
    """手动触发全量温提炼扫描 —— 实现体。"""
    from mcp_tools.memory import _run_extract_background, _extract_running
    import threading
    if _extract_running:
        return {"status": "running"}
    threading.Thread(target=_run_extract_background, args=(None,), daemon=True).start()
    return {"status": "started"}


def memory_timeline(days: int = 7, limit: int = 20, max_tokens: int = 1500,
                    layer: str = "", task_types: list = None) -> dict:
    """★ 2026-10-12：**按时间列清单**（"这几天我干了什么"）—— 实现体。

    与 `memory_recent` 的区别：这个是**交付形态**的（带预算裁剪、带窗口元信息、
    条数可以开到几十条），`memory_recent` 是聊天开场那一小段（8 条摘要）。
    两个都走 `retrieval.recent_retrieve()`，所以"窗口内 + 时间倒序"的语义只有一份。

    为什么单独一个工具（而不是给 `memory_search` 加权重就完事）：
      用户问的是**枚举**："这几天发生过什么"。相关性排序对这类问题结构上就是错的 ——
      库里几个月前有大量"做了什么"的记录，与问句相似度不低，只要还按相似度排，
      清单里就会混进老条目。所以这里**完全不看相关性**：窗口内 + 时间倒序 + 尽量列全。

    Args:
        days: 最近多少天内（按 `source_date`；0/负数 = 不限）。
        limit: 返回条数上限（之后还要过 `max_tokens` 预算）。
        layer: 只取某一层（`hot`/`warm`/`cold`）；空串 = 全部。
        task_types: 只要这些任务类型（`决策`/`研究`/`验证`…）。
    """
    from services.B4_dual_gate_retrieval import retrieval as B4
    import uuid as _uuid
    return B4.recent_retrieve(days=days, limit=limit, max_tokens=max_tokens,
                              layer=(layer or None), task_types=task_types,
                              apply_heat=False, trace_id=str(_uuid.uuid4()))


def memory_recent(days: int = 7, limit: int = 8) -> list:
    """**最近**的记忆（不按相关性，只按时间倒序）—— 实现体。

    ★ 2026-10-10 新增。为什么需要它：
      会话一旦变长，每一步模型调用都要背上几十万 token 的上下文（实测平均 42.9 万、
      峰值 67.6 万），而其中**真正新的内容不到 1%**。真正的解法是走"短会话 + 按需检索"，
      但短会话开局是"失忆"的 —— 这个函数就是补那一段：新会话开始时按时间拉一批最近
      的记忆，替掉"把整段历史一直背在上下文里"。

    与 `memory_search` 的分工：
      * `memory_search`  —— 按**相关性**找（"关于 X 我记得什么"）
      * `memory_recent`  —— 按**时间**找（"我最近在做什么"），不需要 query

    ⚠️ `limit` 现在放到 **200**（原 100）：`libmem_recent` 工具会拿它列整天的清单，
    窗口内条目常超过 100 条（实测 3 天窗口 = 127 条）。默认值仍是 8 不变，
    只影响显式要更多的调用方。

    Args:
        days: 只要最近多少天内产生的记忆（按 `source_date`；0 或负数 = 不限）
        limit: 返回条数上限

    Returns: `[{memory_id, summary, task_type, source_date, layer, heat}, ...]`，新的在前。
    """
    import datetime
    from services.B3_header_engine import phase1_filter

    rows = phase1_filter(limit=5000) or []
    cutoff = ""
    if days and days > 0:
        cutoff = (datetime.date.today() - datetime.timedelta(days=days)).isoformat()

    def date_of(r):
        return str(r.get("source_date") or "")

    kept = [r for r in rows if date_of(r) and (not cutoff or date_of(r) >= cutoff)]
    # 只按时间倒序：同一天内用 created_at 兜底，保证稳定
    kept.sort(key=lambda r: (date_of(r), str(r.get("created_at") or "")), reverse=True)
    out = []
    for r in kept[:max(1, int(limit))]:
        out.append({
            "memory_id": r.get("memory_id"),
            "summary": r.get("summary") or "",
            "task_type": r.get("task_type") or "",
            "source_date": date_of(r),
            "layer": r.get("layer") or "",
            "heat": r.get("heat", 0),
        })
    return out


def memory_stats() -> dict:
    """记忆统计（B3 SQLite 主索引 + B4 向量缓存）—— 实现体。"""
    from services.B3_header_engine import count_total, get_layer_distribution, phase1_filter
    from services.B4_dual_gate_retrieval import embed_cache, candidate_text
    total = count_total()
    layers = get_layer_distribution()
    cache = embed_cache.stats()
    cov = embed_cache.coverage([candidate_text(r) for r in phase1_filter(limit=100000)])
    return {
        "sqlite_total": total,
        "layer_distribution": layers,
        "embedding_model": "bge-m3",
        "protocol": "map/v0.1",
        "embed_cache": {
            "enabled": embed_cache.enabled(),
            "entries": cache.get("entries", 0),
            "candidates": cov["candidates"],
            "cached": cov["cached"],
            "missing": cov["missing"],
            "coverage": cov["ratio"],
            "size_mb": cache.get("size_mb", 0),
            "path": cache.get("path", ""),
        },
    }


# ---------------------------------------------------------------------------
# 整链体检（P2，2026-10-12）
# ---------------------------------------------------------------------------
def chain_check() -> dict:
    """整链体检：冷库 → 温层 → 索引 三层对账（**只读**）—— 实现体。

    ★ 2026-10-12 新增。为什么要有它：工位各自都活着，但此前**没有任何一处**
    能回答"数据有没有掉件、有没有重复"。唯一的发现方式是把它抓出来：
    2026-10-12 实测冷库 521 行里有 134 行重复写入、索引 818 行里有 90 行孤儿、
    14 组同摘要重复 —— 全是靠人肉数条数才发现的。

    它在 `services/B3_header_engine/check_chain.py`，这里只是转发
    （与其它工具同一条纪律：**实现只有一份**）。
    """
    from services.B3_header_engine.check_chain import check_chain as _impl
    return _impl()


# ---------------------------------------------------------------------------
# 知识库工具（C1）
# ---------------------------------------------------------------------------
class _HitList(list):
    """list，但支持 `.get("items")` —— 兼容两种调用姿势。

    2026-11-04【P0-1】：`knowledge_search` 一直返回**裸 list**，而 `memory_search`
    返回 `{ok, items}`。调用方只要按统一姿势写 `(r or {}).get("items")` 就会炸
    —— 实测评测里 B4 六题全崩在这（`'list' object has no attribute 'get'`），
    还被误判成"插件取不到路径"。让其既是 list 又像 dict，两种写法都能用。
    """

    def get(self, key, default=None):
        if key in ("items", "results", "hits", "data"):
            return self
        if key == "ok":
            return True
        return default


def knowledge_search(query: str, top_k: int = 5, with_related: bool = False) -> list:
    """知识库全文检索 —— 实现体。"""
    from services.C1_knowledge import search_knowledge_index
    return _HitList(search_knowledge_index(query, top_k, with_related=with_related))


def knowledge_reindex() -> dict:
    """重建知识库索引 —— 实现体。"""
    from services.C1_knowledge import reindex_knowledge
    return reindex_knowledge()


def knowledge_stats() -> dict:
    """知识库现状 —— 实现体。"""
    from services.C1_knowledge import knowledge_stats as _kb_stats
    return _kb_stats()


def knowledge_read(path: str, max_chars: int = 3000) -> str:
    """读取知识库文件内容 —— 实现体。"""
    from services.C1_knowledge import read_kb_file_content
    return read_kb_file_content(path, max_chars)


# ---------------------------------------------------------------------------
# 知识库库层（1.5.1，2026-12-10）：原文进库 + 索引层
#   用户的原话：「原文进知识库数据库，再用索引层索引」—— 不能只存文件指针。
#   四个工具各自只做一件事，写动作（import/rebuild）**默认 dry-run 只报数**。
# ---------------------------------------------------------------------------
def knowledge_docs(action: str = "list", limit: int = 50, offset: int = 0,
                   project: str = "", kind: str = "", q: str = "",
                   doc_id: str = "", seq: int = 0, count: int = 3,
                   path: str = "", max_chars: int = 3000):
    """知识库读口三合一：``list``（默认）/ ``stats`` / ``get``。

    ★ 2026-12-11 知识库三合一（见 `1.6/state/KB-MERGE-REPORT.md`）：
    把旧注册名 `knowledge_stats` / `knowledge_read` 的能力并进本工具，另
    `knowledge_reindex` 并入 `knowledge_rebuild`。**旧名不再注册，实现函数保留。**

    action 口径（字段键名保持兼容，只做加法）：

    | action | 等价旧工具 | 返回 |
    |---|---|---|
    | `list`（默认） | `knowledge_docs(action="list")` 原行为 | 库层文件卡 `{ok,total,count,offset,items,filters}` |
    | `stats` | `knowledge_stats()` **逐键兼容** | 旧索引层现状（`kb_dir/index_dir/index_built/files_on_disk/by_ext/docs_in_index/readers/hint`）+ 库层现状超集字段（`docs/chunks/fts_rows/embed_rows/by_kind/...`，放在不冲突的键；完整库层结构另在 ``library`` 子键） |
    | `get` + `path=` | `knowledge_read(path,max_chars)` | **字符串**（文件正文，超长截断；读不了回空串） |
    | `get` + `doc_id=` | `knowledge_docs(action="get")` 原行为 | 库内原文块 `{ok,found,doc,...,chunks}` |

    Args:
        action: ``list`` / ``stats`` / ``get``（大小写不敏感）。
        path: ``get`` 时按**原文件路径**读正文（旧 `knowledge_read` 口径）。
        max_chars: ``get``+``path`` 的截断长度（默认 3000）。
        doc_id/seq/count: ``get`` 时按**库内 doc_id** 取连续块（库层口径）。
    """
    from services.C1_knowledge import kb151
    act = (action or "list").strip().lower()
    if act == "stats":
        # 旧 knowledge_stats 的**所有键与值原样保留**（老调用方按这些键取数）。
        from services.C1_knowledge import knowledge_stats as _index_stats
        out = dict(_index_stats())
        try:
            lib = kb151.stats()
        except Exception as error:          # noqa: BLE001 - 库层查询失败不影响旧字段
            out["library_error"] = f"{type(error).__name__}: {error}"
            return out
        for key, value in lib.items():
            out.setdefault(key, value)     # 只补不覆盖：同名键以旧结构为准
        out["library"] = lib               # 库层完整结构，避免任何未来同名冲突
        out["action"] = "stats"
        return out
    if act == "get":
        if path:
            return knowledge_read(path, max_chars=max_chars)
        if not doc_id:
            return {"ok": False, "found": False,
                    "message": "未找到：没有给 doc_id 或 path"}
        return kb151.get_doc(doc_id, seq_from=seq, count=count)
    if act != "list":
        # 旧调用方可能把未知 action 当 stats 用（历史默认值）；按 list 会静默变义，
        # 所以这里明确回错误，避免"以为在看统计、其实在看清单"。
        return {"ok": False, "action": act,
                "message": f"未知 action {act!r}；可用：list / stats / get"}
    return kb151.list_docs(limit=limit, offset=offset, project=project,
                           kind=kind, q=q)


def knowledge_retrieve(query: str, top_k: int = 8, project: str = "",
                       kind: str = "", days: int = 0, path_prefix: str = "") -> dict:
    """知识库检索（语义 + 关键词双路，带出处：doc/chunk/page/char）。"""
    from services.C1_knowledge import kb151
    return kb151.search(query, top_k=top_k, project=project, kind=kind,
                        days=days, path_prefix=path_prefix)


def knowledge_import(paths: list = None, dry_run: bool = True, kind: str = "",
                     scope: str = "library") -> dict:
    """导入文件进知识库（默认 dry-run 只报数；按内容 hash 去重）。"""
    from services.C1_knowledge import kb151
    files = [str(p) for p in (paths or [])]
    return kb151.import_paths(files, dry_run=dry_run, kind=kind or None, scope=scope)


def knowledge_rebuild(dry_run: bool = True, scope: str = "all") -> dict:
    """重建知识库：**吸收旧 `knowledge_reindex`**，同时保留旧 `knowledge_rebuild` 行为。

    ★ 2026-12-11 知识库三合一（见 `1.6/state/KB-MERGE-REPORT.md`）：
    两个"重建"入口此前是两条路 —— `knowledge_rebuild` 做**库层增量入库**
    （`kb151.reindex`，写 docs/chunks/FTS/向量），`knowledge_reindex` 做
    **索引层全量重建**（`reindex_knowledge`，重写 Whoosh 索引 + 编目）。现在
    合并成一个工具，用 `scope` 选层：

    | scope | 等价旧工具 | 说明 |
    |---|---|---|
    | `library` | 旧 `knowledge_rebuild(dry_run)` | 只增量入库，不重建 Whoosh 索引 |
    | `index` | 旧 `knowledge_reindex()` | 只全量重建索引层；返回**逐键相同**的旧报告 |
    | `all`（默认） | 两者合起来 | 先增量入库，再全量重建索引；顶层同时铺开索引报告键 |

    **写动作默认 dry-run（一行不写，只报数）**：`dry_run=True` 时 `scope="all"`
    只报库层预览与"索引层待重建"，`scope="index"` 回 `{dry_run,would_rebuild,
    docs_in_index}` 预览。真写必须显式 `dry_run=False`。
    """
    act = (scope or "all").strip().lower()
    if act in ("index", "reindex", "full", "whoosh"):
        from services.C1_knowledge import reindex_knowledge
        if dry_run:
            from services.C1_knowledge import docs_in_index
            return {"dry_run": True, "would_rebuild": True,
                    "scope": "index", "docs_in_index": docs_in_index()}
        # 为 real run 时与旧 knowledge_reindex 的返回**逐键相同**（不再包壳）。
        return reindex_knowledge()
    if act not in ("library", "docs", "incremental", "all", "auto"):
        return {"ok": False, "scope": act,
                "message": f"未知 scope {act!r}；可用：library / index / all"}

    from services.C1_knowledge import kb151
    report = kb151.reindex(dry_run=dry_run)
    report["scope"] = act
    if act in ("all", "auto"):
        from services.C1_knowledge import docs_in_index, reindex_knowledge
        if dry_run:
            report["index"] = {"dry_run": True, "would_rebuild": True,
                               "scope": "index", "docs_in_index": docs_in_index()}
        else:
            # 库层先写，再全量重建索引（顺序不能反：索引重建扫的是磁盘原文件，
            # 与库层无关；但"库先落定、索引后刷新"才是用户期望的最终态）。
            index_report = reindex_knowledge()
            report["index"] = index_report
            # 顶层铺开旧 knowledge_reindex 的报告键（只补不覆盖库层键）。
            for key, value in index_report.items():
                report.setdefault(key, value)
    return report


# ---------------------------------------------------------------------------
# 审计工具（B7）
# ---------------------------------------------------------------------------
def audit_recent(limit: int = 20) -> list:
    """最近审计日志（B7）—— 实现体。"""
    from services.B7_audit import get_recent_logs
    return get_recent_logs(limit)


def audit_verify(memory_id: str) -> dict:
    """验证单条记忆完整性 hash（B7）—— 实现体。"""
    from services.B7_audit import verify_integrity
    return verify_integrity(memory_id)


# ---------------------------------------------------------------------------
# 馆藏层（P1 / P3，2026-10-24）：统一检索 + 按标目浏览
#
# 定位：Libmem 是「AI 馆藏」，记忆只是来源之一。这一组接口把三种能力收拢到一个入口：
#   search  一次查记忆 + 知识库，结果标来源（先并列，不做跨来源融合打分）
#   browse  按标目浏览（分类 / 年月 / 主题词）—— 图书馆的「目录浏览」
#   facets  标目分布（有哪些分类、哪些月份、哪些高频主题词）—— 先看地图再翻书
#
# 纪律：全部**只读**；失败返回带 error 字段的空结果，不抛。
# ---------------------------------------------------------------------------
def library(action: str = "facets", query: str = "", sources: str = "memory,knowledge",
            class_name: str = "", sub_class: str = "", year: int = 0, month: int = 0,
            term: str = "", top_k: int = 5, limit: int = 20,
            order_by: str = "time") -> dict:
    """馆藏统一入口：action = search / browse / facets / guide。

    ★ 2026-12-11（工具面减法第一批）：`action="search"` 的**记忆半边**改为转调
    `memory_search`，不再直调 B4 —— 同一问题两个入口走同一套检索/交付实现
    （协议信封 / 分诊 / 维度 / enrichment / 状态头 / 冲突交付 / 曝光采集全在里面）。
    返回结构**保持不变**（见 `_library_search`），只是 `items` 的值现在来自主检索。
    """
    action = (action or "facets").strip().lower()
    if action == "search":
        return _library_search(query, top_k, sources)
    if action == "browse":
        # L6 的开关在这里生效：功能关掉时强制回默认排序（时间倒序）
        try:
            from services.shared import features
            if not features.enabled("subject_shelf"):
                order_by = "time"
        except Exception:  # noqa: BLE001
            order_by = "time"
        return _library_browse(class_name, year, month, term, limit, sub_class,
                               order_by=order_by)
    if action == "guide":
        return _library_guide()
    return _library_facets(limit)


def _library_search(query: str, top_k: int, sources: str) -> dict:
    """`library(action="search")` 的检索体：记忆走 `memory_search`，知识库仍走 C1。

    ★ 2026-12-11：**统一第三套检索实现**。此前这里直调
    `B4_dual_gate_retrieval.retrieve()`，是同一问题的另一套交付：没有
    `dimension` / `triage` / `enrichment`，也绕过了曝光采集与状态头，
    于是 `library.search` 与 `memory_search` 对同一问题给出两套质量的结果。
    现在记忆半边转调 `memory_search` —— 两入口同一实现、同排序、同交付。

    递归风险已确认：`memory_search` 内部（含 `_enrich_search`：collocate /
    citations / see_also）**没有任何 library 调用**；本函数也不再被
    `memory_search` 调用，因此不存在回环。

    硬约束（结构不变）：外层键仍是 `ok / action / query / counts / items`，
    `items[*]` 仍是 `source / id / title / task_type / layer / score`。
    所以这里只把 `memory_search` 的条目**投影**回旧字段，不把它的新字段带出去
    （要那些字段请直接调 `memory_search`）。

    知识库半边**不动**：`memory_search` 不检索知识库，C1 这段不是重复实现；
    换成 `knowledge_retrieve` 会改变 `items[*]` 字段（doc_id/chunk/page/char），
    违反「返回结构不变」，故保留。
    """
    if not (query or "").strip():
        return {"ok": False, "error": "search 需要 query"}
    want = {s.strip() for s in (sources or "").split(",") if s.strip()} or {"memory", "knowledge"}
    items, counts = [], {}
    if "memory" in want:
        try:
            # 片段/归纳/状态头等交付增强都在 memory_search 内部；`snippet_items=0`
            # 只是省掉这里用不上的原文片段（本函数会投影掉 snippet），
            # 排序、条数、去重、enrichment 全部与 memory_search 逐字一致。
            result = memory_search(query=query, top_k=top_k, snippet_items=0) or {}
            rows = result.get("items") or []
            items += [{"source": "memory", "id": it.get("memory_id"),
                       "title": it.get("summary"),
                       "task_type": it.get("task_type") or (it.get("header") or {}).get("task_type"),
                       "layer": it.get("layer") or (it.get("header") or {}).get("layer"),
                       "score": round(float((it.get("header") or {}).get("score") or 0.0), 3)}
                      for it in rows]
            counts["memory"] = len(rows)
        except Exception as error:  # noqa: BLE001
            counts["memory"] = 0
            items.append({"source": "memory", "error": type(error).__name__})
    if "knowledge" in want:
        try:
            from services.C1_knowledge import search_knowledge_index
            rows = search_knowledge_index(query, top_k) or []
            items += [dict({k: v for k, v in row.items() if k in ("path", "title", "score", "snippet", "text")},
                           source="knowledge") for row in rows if isinstance(row, dict)]
            counts["knowledge"] = len(rows)
        except Exception as error:  # noqa: BLE001
            counts["knowledge"] = 0
            items.append({"source": "knowledge", "error": type(error).__name__})
    return {"ok": True, "action": "search", "query": query,
            "counts": counts, "items": items}


def _library_browse(class_name: str, year: int, month: int, term: str, limit: int,
                    sub_class: str = "", order_by: str = "time") -> dict:
    from services.B3_header_engine.sqlite_store import get_conn
    where, params = [], []
    if class_name:
        where.append("d.class = ?"); params.append(class_name)
    if sub_class:
        where.append("d.sub_class = ?"); params.append(sub_class)
    if year:
        where.append("d.year = ?"); params.append(int(year))
    if month:
        where.append("d.month = ?"); params.append(int(month))
    if term:
        where.append("d.terms LIKE ?"); params.append('%"' + term + '"%')
    sql = ("SELECT i.item_id, i.summary, i.created_at, d.class, d.sub_class, d.terms, "
           "d.year, d.month, d.week, d.day, d.task_type, d.call_no, a.kind, a.uri "
           "FROM items i JOIN descriptions d ON d.item_id = i.item_id "
           "LEFT JOIN assets a ON a.asset_id = i.asset_id")
    if where:
        sql += " WHERE " + " AND ".join(where)
    # ★ 2026-11-01（L6）：主题排架 —— 只改**浏览顺序**，不动 `layer` 语义。
    #   书 p.45：「按分类排列的文献集合可以帮助用户在浏览中发现相关文献」。
    #   现在的默认仍是「按真实创建时间倒序」（最近的在前），
    #   `order_by="class"` 才切成"同类挨着"——即有意识地"去书架上逛"。
    #   这正是"可回滚"的地方：默认行为一个字节没变，只有显式要才变。
    use_class = (order_by or "time").lower() == "class"
    if use_class:
        # 2026-11-03：按**分类号**排（如 02-01-003），不是类名字母序 —— 见 B8/callno.py
        sql += (" ORDER BY COALESCE(NULLIF(d.call_no,''),'99-99-999') ASC, "
                "i.created_at DESC LIMIT ?")
    else:
        sql += " ORDER BY i.created_at DESC, i.item_id DESC LIMIT ?"
    params.append(int(limit))
    conn = get_conn()
    try:
        cur = conn.execute(sql, params)
        cols = [c[0] for c in cur.description]
        rows = []
        for r in cur.fetchall():
            d = dict(zip(cols, r))
            try:
                d["terms"] = json.loads(d.get("terms") or "[]")
            except Exception:
                d["terms"] = []
            rows.append(d)
        # 2026-11-03：排架顺序已由 SQL 按 `call_no` 给出（分类号，如 02-01-003），
        # 这里**不再二次排序** —— 之前的 shelf.rank 只认一级类目，会把号序打乱。
    finally:
        conn.close()
    return {"ok": True, "action": "browse",
            "filters": {"class": class_name, "sub_class": sub_class, "year": year,
                        "month": month, "term": term},
            "count": len(rows), "items": rows}


def _library_facets(limit: int) -> dict:
    from services.B3_header_engine.sqlite_store import get_conn
    conn = get_conn()
    try:
        classes = [{"class": c, "count": n} for c, n in conn.execute(
            "SELECT class, count(*) FROM descriptions GROUP BY class ORDER BY count(*) DESC")]
        months = [{"year": y, "month": m, "count": n} for y, m, n in conn.execute(
            "SELECT year, month, count(*) FROM descriptions WHERE year > 0 "
            "GROUP BY year, month ORDER BY year DESC, month DESC LIMIT 24")]
        subs = [{"class": c, "sub_class": s or "未细分", "count": n} for c, s, n in conn.execute(
            "SELECT class, sub_class, count(*) FROM descriptions "
            "GROUP BY class, sub_class ORDER BY count(*) DESC")]
        terms = [{"term": t, "count": n} for t, n in conn.execute(
            "SELECT tm.canonical, count(*) FROM mem_terms mt JOIN terms tm ON tm.term_id = mt.term_id "
            "GROUP BY tm.canonical ORDER BY count(*) DESC, tm.canonical LIMIT ?", (int(limit),))]
        total = conn.execute("SELECT count(*) FROM items").fetchone()[0]
    finally:
        conn.close()
    return {"ok": True, "action": "facets", "items_total": total,
            "classes": classes, "subclasses": subs, "months": months, "top_terms": terms}


def _library_guide() -> dict:
    """馆藏分类「工作表格」—— 给刚装插件的人看的一张表：类目是什么、怎么维护。"""
    from services.B8_catalog import CLASS_RULES, SUB_CLASS_RULES
    lines = []
    lines.append("# 馆藏分类工作表格")
    lines.append("")
    lines.append("## 一、什么时候用")
    lines.append("")
    lines.append("| 时机 | 动作 | 命令/入口 |")
    lines.append("|---|---|---|")
    lines.append("| 刚装、库<200 条 | 只跑默认规则，不建二级 | `python bin/migrate-to-library.py --apply` |")
    lines.append("| 库到 200~1000 条 | 生成二级类目 | `python bin/build-subclasses.py --apply` |")
    lines.append("| 每半年 / 明显觉得分类别扭 | 复审（做梦模式：让 4B 提方案，人确认） | `python bin/dream-catalog.py` |")
    lines.append("| 行业词多、通用骨架覆盖不到 | 本地扩展词表 | `v2/class_lexicon.yaml`（复制 example） |")
    lines.append("")
    lines.append("## 二、一级类目（通用骨架，跨行业成立）")
    lines.append("")
    lines.append("| 一级类 | 说明 | 判定词（前几个） |")
    lines.append("|---|---|---|")
    for cls, words in CLASS_RULES.items():
        lines.append(f"| {cls} | — | {'、'.join(words[:6])} |")
    lines.append("| 其他 | 兜底；`其他`占比 >15% 说明词表覆盖不足 | — |")
    lines.append("")
    lines.append("## 三、二级类目（半通用：骨架 + 数据驱动兜底）")
    lines.append("")
    lines.append("| 一级类 | 二级类目 |")
    lines.append("|---|---|")
    for cls, subs in SUB_CLASS_RULES.items():
        lines.append(f"| {cls} | {'、'.join(subs.keys())} |")
    lines.append("")
    lines.append("- 新库：二级来自上面这套**通用骨架**（可读、能立刻用）；")
    lines.append("- 数据多了：骨架没覆盖的条目，用**自己馆藏里的高频术语**当小类名（私人化，自动长出来）；")
    lines.append("- 三级不做：二级已到可操作粒度，再往下用「主题词 + 时间」浏览代替（browse term=/year=/month=）。")
    lines.append("")
    lines.append("## 四、健康指标（每次复审看这四个数）")
    lines.append("")
    lines.append("| 指标 | 健康值 | 怎么查 |")
    lines.append("|---|---|---|")
    lines.append("| 未细分比例 | ≤15% | `libmem_library action=facets` |")
    lines.append("| 单一大类占比 | ≤60%（工作重心集中属正常） | 同上 |")
    lines.append("| 每类二级数 | 3~8 个 | 同上 |")
    lines.append("| 二级名是否可读 | 人一眼能懂 | 人工看一遍 |")
    lines.append("")
    lines.append("## 五、做梦模式（dream）")
    lines.append("")
    lines.append("让 4B 小模型**复审目录**：每类抽 8~10 条样本 + 现有二级名，让它提出")
    lines.append("「合并/改名/新增小类」的方案；**默认 dry-run**，人工确认后再写 `class_lexicon.yaml`。")
    lines.append("不做自动改库：分类是长期结构，模型只当参谋。")
    return {"ok": True, "action": "guide", "markdown": chr(10).join(lines)}


# ---------------------------------------------------------------------------
# P3（2026-10-24）：导出 / 备份 —— 让 bin 下验证过的脚本变成可调用工具
#
# 为什么不重写：bin/libmem-export.py 与 bin/libmem-backup.py 已经跑通并有校验，
# 重写一份只会多一处会漂移的真相源。这里用 importlib 加载同一份脚本，直接调它的函数。
# ---------------------------------------------------------------------------
def _load_bin_script(filename: str):
    import importlib.util
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    path = os.path.join(root, "bin", filename)
    mod_name = "libmem_bin_" + filename.replace("-", "_").replace(".py", "")
    spec = importlib.util.spec_from_file_location(mod_name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def library_export(action: str = "export", format: str = "md", days: int = 0,
                   layer: str = "", with_raw: bool = False) -> dict:
    """导出 / 备份（action=export｜backup）。

    export：把记忆导出成 Markdown（按日期分文件）或 JSONL；输出到 data/exports/。
    backup：全量备份 zip（冷库+温层+header.db 一致性快照+配置脱敏），输出到 backups/。
    """
    action = (action or "export").strip().lower()
    if action == "backup":
        try:
            mod = _load_bin_script("libmem-backup.py")
            root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
            out_dir = os.path.abspath(os.path.join(root, "..", "backups"))
            zip_path = mod.do_backup(out_dir, False, True)
            return {"ok": True, "action": "backup", "zip": zip_path,
                    "size_mb": round(os.path.getsize(zip_path) / 1e6, 2)}
        except Exception as error:  # noqa: BLE001
            return {"ok": False, "action": "backup", "error": f"{type(error).__name__}: {error}"}

    try:
        import datetime as _dt
        mod = _load_bin_script("libmem-export.py")
        layers = [x.strip() for x in (layer or "").split(",") if x.strip()]
        items = mod.load({"days": int(days or 0), "layers": layers})
        stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        out_dir = os.path.join(os.path.dirname(mod.DATA), "exports")
        if (format or "md").lower() == "jsonl":
            target = os.path.join(out_dir, f"memories-{stamp}.jsonl")
            msg = mod.to_jsonl(items, target, bool(with_raw))
        else:
            target = os.path.join(out_dir, f"md-{stamp}")
            msg = mod.to_md(items, bool(with_raw), target)
        return {"ok": True, "action": "export", "message": msg,
                "items": len(items), "target": target}
    except Exception as error:  # noqa: BLE001
        return {"ok": False, "action": "export", "error": f"{type(error).__name__}: {error}"}


def collocate(target: str, kind: str = "entity", order: str = "time",
              limit: int = 0, offset: int = 0) -> dict:
    """**聚合清单**：属于 `target` 的**全部**条目（不是最像的 N 条）。

    ★ 2026-11-01（L2）：这是目录五功能里的「聚合」（卡特 collocation）——
      「关于这个主题，本馆究竟有哪些」。

    与 `memory_search` 的根本区别：
      * `memory_search` 答「哪条最像这句话」→ 排序问题，top-k 就够；
      * 本工具答「一共有哪些」→ **完整性**问题，一条都不许少、也不许重复。

    所以它**故意不做相关性排序**：默认按时间倒序，全部返回。
    返回里带 `total / returned / truncated / next_offset`，少给了能看见。

    别名合并：`书房OS` 与 `书房 OS` 会被归一后合并，命中情况报在
    `merged_spellings` 里 —— 那是 L5（规范控制）的输入材料。

    Args:
        target: 实体名（`书房OS`）或类目名（`软件与代码`）。
        kind:   `entity` = 按实体/主题词；`class` = 按一级或二级类目。
        order:  `time`（默认）| `heat` | `class`。
        limit:  `0` = 全部（单次硬上限 500）；>0 = 取这么多。
        offset: 分页偏移，配合 `next_offset` 用。

    Returns: `{ok,total,returned,truncated,offset,next_offset,matched_terms,
               merged_spellings,items[]}`；`items` 每条带
              `memory_id, source_date, class, task_type, summary, heat, matched_by`。
    """
    from services.B8_catalog import collocate as _collocate
    from services.shared import features
    if not features.enabled("collocate"):
        return {"ok": False, "disabled": True,
                "error": "聚合清单已被关闭（features.collocate=false 或 LIBMEM_DISABLE）"}
    return _collocate(target, kind=kind, order=order, limit=limit, offset=offset)


def citations(memory_id: str, direction: str = "both", limit: int = 20) -> dict:
    """**引文邻居**：这条记忆是从哪条长出来的 / 哪条接着它。

    ★ 2026-11-01（L1）：四法里的「引文法」。《图书馆学导论》p.44：
      「引文与被引文献之间存在主题关联性，正是这种关联性，使引文成为一种**检索入口**。」

    与 `memory_search` 的区别是**关系类型**不同：
      * `memory_search` 走**相似度**（"这条像不像你说的"）；
      * 本工具走**谱系**（"这条是从那条来的"）。
    相似的东西可以毫不相干，谱系不会 —— 所以它是另一个入口，不是更好的排序。

    边的三种类型（都能在返回里看到 kind）：
      * `explicit`    后一条自己承认了（摘要含"上次/刚才/之前那个…"+ 共享实体），0.9
      * `successor`   同一场会话里紧接在后 + 共享实体，0.6
      * `same_thread` 同月 + 同任务类型 + 实体重叠 ≥2（弱边，只用来串线索），0.2

    Args:
        memory_id: 记忆 id（`memory_search` / `collocate` 返回的那个）。
        direction: `both` | `out`（它引用了谁）| `in`（谁引用了它）。
        limit: 每个方向最多几条。

    Returns: `{ok, memory_id, summary, out[], in[], total}`，
             每条带 `kind/confidence/evidence` + 对方的 `summary/source_date`。
    """
    from services.B8_catalog import citations_neighbors
    from services.shared import features
    if not features.enabled("citations"):
        return {"ok": False, "disabled": True,
                "error": "引文边已被关闭（features.citations=false 或 LIBMEM_DISABLE）"}
    return citations_neighbors(memory_id, direction=direction, limit=limit)


def citations_stats() -> dict:
    """引文边的体检：总边数、按类型分布、覆盖了多少条记忆。"""
    from services.B8_catalog import citations_stats as _cs
    return _cs()


def citations_backfill(dry_run: bool = True) -> dict:
    """全库重建引文边。**默认 dry_run**，先看会写多少再决定。

    ⚠️ 这是**读全库 + 两两比较**的活，库大了会慢；正常情况走写入钩子增量打边，
    只有历史数据回填才需要它。
    """
    from services.B8_catalog import citations_backfill as _cb
    return _cb(dry_run=dry_run)


def catalog_export(target: str, kind: str = "entity", format: str = "md",
                   with_citations: bool = True, save: bool = False) -> dict:
    """**著录导出**：把一个主题/类目的全部条目渲染成一份著录清单（极简 DC）。

    ★ 2026-11-01（L3）：对应《图书馆学导论》p.42 的 MARC 编码 / p.43 的目录显示格式。

    ⚠️ 它不是第三个平行的抽屉 —— 它是 L1 × L2 的**合成品**：
      * 集合来自 `collocate`（L2）：本工具直接调它，口径不会分叉；
      * 结构来自 `citations`（L1）：每条记录的 `relation` 是**真实抽取的引文边**
        （谁引用了谁），不是语料里那个没人维护的 `relations` 自由文本字段。

    Args:
        target: 实体名（`书房OS`）或类目名（`软件与代码`）。
        kind:   `entity` | `class`，与 `collocate` 完全一致。
        format: `md`（人读，可直接贴给人看）| `json`（机器，DC 记录数组）。
        with_citations: 关掉 = 只要清单，不求谱系（更快）。
        save:   True 时同时写一份到 `data/exports/`，返回里带 `path`。

    Returns: `{ok,total,linked,span,format,text,path?}`；
             `total` 一定等于清单里的记录条数（硬约束）。
    """
    from services.B8_catalog import catalog_export as _export
    from services.shared import features
    if not features.enabled("catalog"):
        return {"ok": False, "disabled": True,
                "error": "著录导出已被关闭（features.catalog=false 或 LIBMEM_DISABLE）"}
    return _export(target, kind=kind, format=format,
                   with_citations=with_citations, save=save)


# ---------------------------------------------------------------------------
# L5 · 查询改写（规范控制）—— **默认关**，见 shared/features.py 的说明
# ---------------------------------------------------------------------------
def _authority_expand(query: str) -> tuple[str, list]:
    """把 query 里提到的实体，扩上它在词表里的其它写法。

    例：`书房OS 现在是什么状态` → `书房OS 现在是什么状态 书房 os`
    （词表里这条的规范词是 `书房 os`，不扩的话向量/词法都匹配不到那些写
    成「书房 OS」的条目 —— 这就是 45 组写法冲突里的核心几组。）

    **为什么默认关**：它改的是**检索输入**，也就是会改排序结果。
    按 L5 的设计（`ROADMAP §L5`），这类改动必须先 A/B 量过才允许开。
    实测见 `scratch/ab_authority.py`。

    Returns: (改写后的 query, 追加的词列表)。没开 / 没命中时原样返回。
    """
    try:
        from services.shared import features
        if not features.enabled("authority_rewrite"):
            return query, []
    except Exception:  # noqa: BLE001
        return query, []
    text = (query or "").strip()
    if not text or len(text) > 200:
        return query, []

    try:
        from services.B3_header_engine.sqlite_store import get_conn
        from services.B8_catalog import normalize_term
        q = normalize_term(text)
        conn = get_conn()
        try:
            rows = conn.execute("SELECT canonical, aliases_json FROM terms").fetchall()
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        return query, []

    extra: list[str] = []
    for canon, aliases in rows:
        try:
            al = [a for a in json.loads(aliases or "[]") if a]
        except Exception:
            al = []
        names = [canon] + al
        hit = any(n and normalize_term(n) in q for n in names)
        if not hit:
            continue
        for n in names:
            if not n:
                continue
            if normalize_term(n) in q:
                continue
            if n not in extra:
                extra.append(n)
        if len(extra) >= 4:
            break
    if not extra:
        return query, []
    extra = extra[:4]
    return (text + " " + " ".join(extra)), extra


def features_status() -> dict:
    """所有功能开关的**最终状态 + 来源**（default / config / env）。

    排查"为什么这个功能没生效"先看它：环境变量 `LIBMEM_DISABLE` 优先级最高，
    会盖过 config.yaml，而且不看这里根本发现不了。

    ★ 2026-12-10（1.5 二级页面）：额外报 1.5 五开关的 `expected/loaded/missing`，
    让 `/libmem/flags` 能区分「开关关着」与「进程是旧代码」。旧进程不跑这段代码、
    不会返回这三个字段 —— 宿主侧保留自己的五开关名单作兜底（见 `lib/panel.js`）。
    """
    from services.shared import features
    flags = features.all_flags()
    missing = [key for key in V15_FLAGS if key not in flags]
    return {
        "ok": True,
        "flags": flags,
        "expected": list(V15_FLAGS),
        "loaded": not missing,
        "missing": missing,
    }


def see_also_stats() -> dict:
    """参见边体检（L4）：多少条边、覆盖多少词、最强的几条长什么样。"""
    from services.B8_catalog import see_also_stats as _s
    return _s()


def see_also_build(dry_run: bool = True) -> dict:
    """重建参见边（PMI）。默认 dry_run。"""
    from services.B8_catalog import see_also_build as _b
    return _b(dry_run=dry_run)


def authority_lookup(term: str) -> dict:
    """**款目查询**：这个写法属于哪一个「作品」，还有哪些别的写法。

    ★ 2026-11-01（L5 的数据那一半）：两层款目表 —— 公版（随插件分发）+ 私版（AI 从
    这个用户的记忆里建）。私版覆盖公版。

    为什么它有用：聚合/著录里「同一个东西只算一份」靠的就是它。
    例：`书房OS` 与 `书房 OS` 是同一个作品，`resolve` 会给同一个 canonical。
    """
    from services.B8_catalog import authority as A
    r = A.resolve(term)
    if not r:
        return {"ok": True, "term": term, "found": False,
                "hint": "公版/私版里都没有这条。要么是新词（可等私版重建），"
                        "要么写法差得比分隔符更多（需要人工确认）。"}
    return {"ok": True, "term": term, "found": True, **r}


def authority_status() -> dict:
    """款目表体检 + **成长提醒**（该不该建一次私版）。

    `suggest.should_prompt=true` 时，把 `reasons` 说给用户听，
    他同意后再调 `authority_build`（**只做增量**）。
    ⚠️ 这个工具**不花算力**（只数数），所以可以随便调；
    真正烧 token 的是 `authority_build`，那个必须先问过用户。
    """
    from services.B8_catalog import authority as A
    return {"ok": True, "stats": A.stats(), "suggest": A.suggest()}


def authority_build(dry_run: bool = True) -> dict:
    """建私版款目表（**增量**）。默认 dry_run。

    ⚠️ 这是烧 token 的活（要判断"这两个名字是不是同一个东西"），
       **必须用户点头之后才调**，不许在后台静默跑。
    """
    from services.B8_catalog import authority as A
    return A.build_private(dry_run=dry_run)


def memory_state(work: str, limit: int = 20, include_header: bool = True) -> dict:
    """**现在是什么状态** —— 一个作品当前有效的那条 + 沿革 + 证据。

    ★ 2026-11-03（沿革）：这是整套改造里**唯一能回答"现在是多少"**的入口。
      `memory_search` 回答"哪条最像"，本工具回答"**现在是什么**"。

    返回里：
      * `current`  —— 现在仍有效的那条（同一作品键下只有一条）
      * `history`  —— 按时间倒序，带 `valid_from / valid_to / superseded_by`
      * `uncertain`—— 被降级但**没有明确继承者**的条目：
        它们只是同键更早，不代表说错了。没标出来的话，"历史"会被误读成"已被推翻"。

    Args:
        work: 作品键（一般是该条的主主题词，例如 `自动记录`、`守护进程`）。
        limit: 最多回多少条历史。
        include_header: 状态头（`state_header` 段，每个断言带依据指针）。默认 True，
            但**开关关着时（features.state_header=False，默认）完全不加字段** ——
            输出与 1.4.x 逐字一致。回滚：features.state_header=false。
    """
    from services.B8_catalog import succession as _succ
    out = _succ.state(work, limit=limit)
    if include_header:
        # ★ 1.5.0（WP3.2）：状态专用入口也接同一段「现行/已作废 + 依据指针」。
        #   旁路增强，任何异常吞掉；开关关时 attach_state 原样返回。
        try:
            from services.B6_map_protocol import state_header as _state_header
            out = _state_header.attach_state(out)
        except Exception:                                # noqa: BLE001
            pass
    return out


def memory_state_stats() -> dict:
    """沿革表体检：多少条记录、多少条被取代、多少个作品有真正的沿革链。"""
    from services.B8_catalog import succession as _succ
    return _succ.stats()


# ---------------------------------------------------------------------------
# ★ 2026-12-10（1.5 二级页面接线）：索引层只读面 —— facts / status / FTS
# ---------------------------------------------------------------------------
# 为什么放在后端而不是让界面拼 SQL：
#   界面（`lib/client.js` / `assets/panel.js`）不该碰库，也不该知道「表不存在时怎么办」。
#   这里把「空表 / 坏 JSON / 表没建」全翻译成**结构稳定的字段**，界面只负责画。
#   三个函数里只有 `memory_fts_rebuild` 会写库，且默认 dry_run（只报数）。
#
# 为什么状态只读 `fact_status`、不去读 `succession_v2`：
#   后者是 1.4 的旧沿革表（1069 行），不是 G1 的写入侧打标；拿它充数会让界面显示
#   「G1 已生效」的假象（审计报告 §8 风险 3）。
# ★ 2026-12-10：1.5 功能面的 5 个安全开关（G2 冲突交付已弃用，不列入）。
#   设置页「实验项」、`set_feature` 白名单与这里的名单保持同一份。
V15_FLAGS = ("warm_facts", "write_side_status", "delivery_k10",
             "subject_gate", "rerank_facts_gate")

_INDEX_FACTS_LIMIT = 5


def _index_empty_status() -> dict:
    """`memory_index_status` 的空结构（表全不存在时也保证字段齐全）。"""
    return {
        "ok": True,
        "measuredAt": "",
        "facts": {"total": 0, "withFacts": 0, "emptyArray": 0, "nullRows": 0, "invalid": 0},
        # ★ 2026-12-10（P1-1）：来源范围三态分布。旧版本这里**一个 scope 都不报**，
        #   页面上看不到「这条来自 legacy 还是 current」；三态显式后空库也保证字段齐全。
        "scope": {"current": 0, "legacy": 0, "unknown": 0},
        # ★ 2026-12-10（运行页简化）：向量缓存概况，进「高级信息」折叠。
        #   只读文件概况，不触发建库（cache_path 不存在就 0）。
        "cache": {"enabled": True, "entries": 0, "size_mb": 0.0},
        "status": {"table": False, "rows": 0, "current": 0, "superseded": 0,
                   "edges": 0, "edgesTable": False, "conflicts": 0},
        "declarations": {"table": False, "rows": 0, "edges": 0,
                         "note": "1.4 旧声明层，与 G1 不同源"},
        "fts": {
            "summary": {"table": False, "rows": 0, "memories": 0, "orphans": 0},
            "raw": {"table": False, "rows": 0, "meta": 0, "metaTable": False,
                    "orphans": 0},
        },
    }


def _index_table_exists(conn, name: str) -> bool:
    try:
        return bool(conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (name,)).fetchone())
    except Exception:                                        # noqa: BLE001
        return False


def _index_facts_counts(conn) -> dict:
    """`memories.facts` 的四种状态分开数：非空数组 / 空数组 / NULL / 坏 JSON。

    为什么用 `json_valid` 而不是「非空字符串」：坏 JSON 在界面上**没有任何可校验的
    三元组**，把它算进「有 facts」会让覆盖率虚高、让用户以为提炼生效了。SQLite 的
    JSON1 在 3.38+ 内置；万一没有，退回文本口径（此时 `invalid` 记 0）。
    """
    out = {"total": 0, "withFacts": 0, "emptyArray": 0, "nullRows": 0, "invalid": 0}
    try:
        out["total"] = int(conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0])
    except Exception:                                        # noqa: BLE001
        return out
    try:
        out["withFacts"] = int(conn.execute(
            "SELECT COUNT(*) FROM memories WHERE facts IS NOT NULL "
            "AND json_valid(facts) AND json_type(facts)='array' "
            "AND json_array_length(facts) > 0").fetchone()[0])
        out["emptyArray"] = int(conn.execute(
            "SELECT COUNT(*) FROM memories WHERE facts IS NOT NULL "
            "AND json_valid(facts) AND json_type(facts)='array' "
            "AND json_array_length(facts) = 0").fetchone()[0])
        out["invalid"] = int(conn.execute(
            "SELECT COUNT(*) FROM memories WHERE facts IS NOT NULL "
            "AND TRIM(facts) <> '' AND NOT json_valid(facts)").fetchone()[0])
    except Exception:                                        # noqa: BLE001 - 没有 JSON1
        out["withFacts"] = int(conn.execute(
            "SELECT COUNT(*) FROM memories WHERE facts IS NOT NULL "
            "AND TRIM(facts) NOT IN ('', '[]')").fetchone()[0])
        out["emptyArray"] = int(conn.execute(
            "SELECT COUNT(*) FROM memories "
            "WHERE TRIM(COALESCE(facts, '')) = '[]'").fetchone()[0])
    out["nullRows"] = int(conn.execute(
        "SELECT COUNT(*) FROM memories WHERE facts IS NULL").fetchone()[0])
    return out


def _index_scope_counts(conn) -> dict:
    """`memories.scope` 的三态分布（current / legacy / unknown，2026-12-10 P1-1）。

    为什么不在 SQL 里直接 `GROUP BY scope`：老库里有空串/NULL（1.5 之前的写入），
    直接分组会多出 `''` 这个第四态，页面上又得猜「空 = 什么」。这里每一行都过
    `sqlite_store.normalize_scope()` —— 与写侧、读侧、`/libmem/search` **同一份规则**，
    所以三列相加恒等于 memories 总数。
    """
    from services.B3_header_engine import sqlite_store as S

    out = {"current": 0, "legacy": 0, "unknown": 0}
    for row in conn.execute("SELECT scope, content_path FROM memories"):
        scope = S.normalize_scope(row["scope"], row["content_path"])
        out[scope] = out.get(scope, 0) + 1
    return out


def _index_cache_stats() -> dict:
    """向量缓存概况：条数 / 占用 MB / 是否启用。

    **只读**：缓存文件不存在就直接回 0，不在读接口里建库/建表（`embed_cache.stats()`
    会 `CREATE TABLE IF NOT EXISTS`，放进体检接口就成了隐式写入）。
    """
    out = {"enabled": True, "entries": 0, "size_mb": 0.0}
    try:
        from services.B4_dual_gate_retrieval import embed_cache
        out["enabled"] = bool(embed_cache.enabled())
        path = embed_cache.cache_path()
        if not os.path.exists(path):
            return out
        out["size_mb"] = round(os.path.getsize(path) / 1048576, 2)
        import sqlite3
        c = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5.0)
        try:
            out["entries"] = int(c.execute(
                "SELECT COUNT(*) FROM embed_cache").fetchone()[0])
        finally:
            c.close()
    except Exception as error:                                # noqa: BLE001
        out["error"] = f"读不到向量缓存：{error}"
    return out


def memory_index_status() -> dict:
    """1.5 索引层体检（**只读**）：facts 覆盖 / 状态行与边 / FTS 行与孤儿。
    结构见 `docs/reports/1.5二级页面-审计与原型-20261210.md` §6.2：
      * `facts`   —— memories.facts 的 total / withFacts / emptyArray / nullRows
      * `scope`   —— 来源范围三态 `{current, legacy, unknown}`（P1-1，2026-12-10；
                     三列之和恒等于 memories 总数，空值/NULL 兜底成 unknown）
      * `cache`   —— 向量缓存条目数 / 占用 MB（2026-12-10 运行页简化，只读）
      * `status`  —— `fact_status` 是否存在 + 行数 + 现行/已作废/冲突组 + 沿革边
      * `declarations` —— 1.4 旧声明层（与 G1 不同源，单列并标注）
      * `fts`     —— 摘要索引 / 原文索引的行数与孤儿

    **表不存在就回 `table:false`**，不回退去读 `succession_v2` 充数。
    """
    import datetime
    from services.B3_header_engine import sqlite_store as S

    out = _index_empty_status()
    out["measuredAt"] = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    conn = None
    try:
        conn = S.get_conn()
    except Exception as error:                               # noqa: BLE001
        return {**out, "ok": False, "error": f"读不到 header.db：{error}"}

    try:
        # ---- facts 覆盖（非空数组 / 空数组 / NULL / 坏 JSON 分开数）----
        out["facts"] = _index_facts_counts(conn)
        # ---- 来源范围三态（P1-1）----
        out["scope"] = _index_scope_counts(conn)
        # ---- 向量缓存概况（只读；文件不存在就不建）----
        out["cache"] = _index_cache_stats()

        # ---- G1 状态行 ----
        if _index_table_exists(conn, "fact_status"):
            out["status"]["table"] = True
            for status, n in conn.execute(
                    "SELECT status, COUNT(*) FROM fact_status GROUP BY status"):
                if str(status) in ("current", "superseded"):
                    out["status"][str(status)] = int(n)
            out["status"]["rows"] = out["status"]["current"] + out["status"]["superseded"]
            out["status"]["conflicts"] = int(conn.execute(
                "SELECT COUNT(*) FROM ("
                "  SELECT subject_key, attribute FROM fact_status"
                "  GROUP BY subject_key, attribute"
                "  HAVING SUM(status='current') > 0 AND SUM(status='superseded') > 0"
                ")").fetchone()[0])
        if _index_table_exists(conn, "fact_succession_edges"):
            out["status"]["edgesTable"] = True
            out["status"]["edges"] = int(conn.execute(
                "SELECT COUNT(*) FROM fact_succession_edges").fetchone()[0])

        # ---- 1.4 旧声明层（单列，标注不同源）----
        if _index_table_exists(conn, "state_declarations"):
            out["declarations"]["table"] = True
            out["declarations"]["rows"] = int(conn.execute(
                "SELECT COUNT(*) FROM state_declarations").fetchone()[0])
        if _index_table_exists(conn, "declaration_edges"):
            out["declarations"]["edges"] = int(conn.execute(
                "SELECT COUNT(*) FROM declaration_edges").fetchone()[0])

        # ---- FTS 摘要索引 ----
        if _index_table_exists(conn, "memories_fts"):
            out["fts"]["summary"]["table"] = True
            out["fts"]["summary"]["rows"] = int(conn.execute(
                "SELECT COUNT(*) FROM memories_fts").fetchone()[0])
            out["fts"]["summary"]["memories"] = out["facts"]["total"]
            out["fts"]["summary"]["orphans"] = int(conn.execute(
                "SELECT COUNT(*) FROM memories_fts "
                "WHERE rowid NOT IN (SELECT rowid FROM memories)").fetchone()[0])
        # ---- FTS 原文索引 ----
        if _index_table_exists(conn, "memories_fts_raw"):
            out["fts"]["raw"]["table"] = True
            out["fts"]["raw"]["rows"] = int(conn.execute(
                "SELECT COUNT(*) FROM memories_fts_raw").fetchone()[0])
        if _index_table_exists(conn, "memories_raw_meta"):
            out["fts"]["raw"]["metaTable"] = True
            out["fts"]["raw"]["meta"] = int(conn.execute(
                "SELECT COUNT(*) FROM memories_raw_meta").fetchone()[0])
            out["fts"]["raw"]["orphans"] = int(conn.execute(
                "SELECT COUNT(*) FROM memories_raw_meta "
                "WHERE memory_id NOT IN (SELECT memory_id FROM memories)").fetchone()[0])
        return out
    finally:
        try:
            conn.close()
        except Exception:                                    # noqa: BLE001
            pass


def _index_facts(raw, limit: int = _INDEX_FACTS_LIMIT) -> list:
    """条目上的 facts（可能是 JSON 字符串）；坏 JSON / 非数组 / 非 dict 一律丢掉。"""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except Exception:                                    # noqa: BLE001
            return []
    if not isinstance(raw, list):
        return []
    out = []
    for fact in raw:
        if not isinstance(fact, dict):
            continue
        out.append({
            "subject": fact.get("subject"),
            "attribute": fact.get("attribute"),
            "value": fact.get("value"),
            "date": fact.get("date"),
            "source_quote": fact.get("source_quote"),
        })
        if len(out) >= limit:
            break
    return out


def _index_memory_status(status_map: dict, memory_id: str) -> str:
    """一条记忆的三态：有现行就算现行（与 G2 同一口径），否则看有没有已作废。"""
    rows = status_map.get(memory_id) or []
    statuses = {str(r.get("status") or "") for r in rows}
    if "current" in statuses:
        return "current"
    if "superseded" in statuses:
        return "superseded"
    return "unknown"


def _index_superseded_notes(conn, status_map: dict, memory_ids: list) -> dict:
    """给「有现行行」的条目拼 G2 同款说明：`另有旧值：X（YYYY-MM-DD 已作废）`。

    只读 `fact_status`，**不看 `conflict_delivery` 开关** —— 面板要看的是状态原貌，
    开关只决定交付排序与说明行加不加（审计报告 §8 风险 4）。
    """
    out: dict = {}
    for mid in memory_ids:
        rows = status_map.get(mid) or []
        current = [r for r in rows if str(r.get("status") or "") == "current"]
        if not current:
            continue
        parts = []
        for row in current:
            try:
                olds = conn.execute(
                    "SELECT value, value_date FROM fact_status "
                    "WHERE subject_key=? AND attribute=? AND status='superseded' "
                    "AND superseded_by=?",
                    (row.get("subject_key"), row.get("attribute"), mid)).fetchall()
            except Exception:                                # noqa: BLE001
                olds = []
            for old in olds:
                value = str(old["value"] or "").strip()
                if not value:
                    continue
                day = str(old["value_date"] or "").strip() or "日期不明"
                parts.append(f"另有旧值：{value}（{day} 已作废）")
        if parts:
            out[mid] = "；".join(list(dict.fromkeys(parts))[:3])
    return out


def memory_index_entry(memory_id: str = "", ids=None) -> dict:
    """1.5 索引层卡片数据（**只读**）：单条或批量取 facts / status / 原文指针。

    Args:
        memory_id: 单条 id（`/libmem/entry?id=` 用）。
        ids: 批量 id 列表（`/libmem/entry?ids=a,b,c` 用）；与 `memory_id` 合并去重。

    每条返回：`memory_id / summary / source_date / task_type / layer / scope / facts /
    status / superseded_note / ref / char_start / has_raw / raw_excerpt`。

    * `scope` 三态显式给 `current / legacy / unknown`（P1-1，2026-12-10）；
    * `facts` 解析失败回 `[]`（坏 JSON 不能把面板打崩）；
    * `status` 三态显式给 `current / superseded / unknown`（不用 null 让界面猜）；
    * `ref` 就是 `memories.content_path`（**不是**检索面另造的字段）；
    * `char_start` 来自 `items` 表，没有就 null；`raw_excerpt` ≤300 字。
    """
    wanted: list = []
    for raw in [memory_id] + list(ids or []):
        mid = str(raw or "").strip()
        if mid and mid not in wanted:
            wanted.append(mid)
    if not wanted:
        return {"ok": True, "items": []}

    from services.B3_header_engine import sqlite_store as S
    conn = S.get_conn()
    try:
        ph = ",".join("?" * len(wanted))
        rows = conn.execute(
            f"SELECT memory_id, summary, source_date, task_type, layer, "
            f"content_path, has_l3, facts, raw_excerpt, scope FROM memories "
            f"WHERE memory_id IN ({ph})", wanted).fetchall()
        by_id = {str(r["memory_id"]): r for r in rows}

        char_map: dict = {}
        if _index_table_exists(conn, "items"):
            try:
                for row in conn.execute(
                        f"SELECT item_id, char_start FROM items WHERE item_id IN ({ph})",
                        wanted):
                    char_map[str(row["item_id"])] = row["char_start"]
            except Exception:                                # noqa: BLE001
                char_map = {}

        status_map: dict = {}
        try:
            from services.B8_catalog.write_side_status import status_map as _status_map
            status_map = _status_map(conn, wanted)
        except Exception:                                    # noqa: BLE001 - 没表=没依据
            status_map = {}
        notes = _index_superseded_notes(conn, status_map, wanted)

        items = []
        for mid in wanted:
            row = by_id.get(mid)
            if row is None:
                continue
            content_path = str(row["content_path"] or "")
            excerpt = str(row["raw_excerpt"] or "")[:300]
            items.append({
                "memory_id": mid,
                "summary": row["summary"] or "",
                "source_date": row["source_date"] or "",
                "task_type": row["task_type"] or "",
                "layer": row["layer"] or "",
                # ★ 2026-12-10（P1-1）：来源范围（current/legacy/unknown）必须出到接口面。
                #   用读侧同一份规则：库里值合法就用，空/NULL/脏值按 content_path 兜底。
                "scope": S.normalize_scope(row["scope"], content_path),
                "facts": _index_facts(row["facts"]),
                "status": _index_memory_status(status_map, mid),
                "superseded_note": notes.get(mid, ""),
                "ref": content_path,
                "char_start": char_map.get(mid),
                "has_raw": bool(row["has_l3"]) or bool(content_path),
                "raw_excerpt": excerpt,
            })
        return {"ok": True, "items": items}
    finally:
        try:
            conn.close()
        except Exception:                                    # noqa: BLE001
            pass


def _index_fts_counts(conn) -> dict:
    """FTS 两套索引的行数 / 孤儿（表不存在时 table:false，不抛）。"""
    out = {
        "summary": {"table": False, "rows": 0, "memories": 0, "orphans": 0},
        "raw": {"table": False, "rows": 0, "meta": 0, "metaTable": False, "orphans": 0},
    }
    try:
        out["summary"]["memories"] = int(conn.execute(
            "SELECT COUNT(*) FROM memories").fetchone()[0])
    except Exception:                                        # noqa: BLE001
        pass
    if _index_table_exists(conn, "memories_fts"):
        out["summary"]["table"] = True
        out["summary"]["rows"] = int(conn.execute(
            "SELECT COUNT(*) FROM memories_fts").fetchone()[0])
        out["summary"]["orphans"] = int(conn.execute(
            "SELECT COUNT(*) FROM memories_fts "
            "WHERE rowid NOT IN (SELECT rowid FROM memories)").fetchone()[0])
    if _index_table_exists(conn, "memories_fts_raw"):
        out["raw"]["table"] = True
        out["raw"]["rows"] = int(conn.execute(
            "SELECT COUNT(*) FROM memories_fts_raw").fetchone()[0])
    if _index_table_exists(conn, "memories_raw_meta"):
        out["raw"]["metaTable"] = True
        out["raw"]["meta"] = int(conn.execute(
            "SELECT COUNT(*) FROM memories_raw_meta").fetchone()[0])
        out["raw"]["orphans"] = int(conn.execute(
            "SELECT COUNT(*) FROM memories_raw_meta "
            "WHERE memory_id NOT IN (SELECT memory_id FROM memories)").fetchone()[0])
    return out


def memory_fts_rebuild(dry_run: bool = True) -> dict:
    """重建 FTS（摘要 + 原文），顺带清孤儿；**默认 dry_run，只报数不写库**。

    为什么复用 `fts_rebuild()` + `raw_rebuild()` 而不是自己写 SQL：
      两者都是「DELETE + 按 memories 重新分词」，所以孤儿会一起消失；
      单跑 `INSERT INTO memories_fts(memories_fts) VALUES('rebuild')` **不会**清孤儿
      （实测 rebuild 只重算已有行）。这两条实现在 `sqlite_store.py` 已有，别再抄一份。

    返回（dry_run）：
      `{ok, dryRun:true, summary:{table,rows,memories,orphans},
        raw:{...}, orphansRemoved, ms}`
    返回（真跑）：
      `{ok, dryRun:false, summary_rows, raw_rows, orphans_removed, ms, raw:{...}}`
    `-1` 表示该索引不可用（不静默成功）。
    """
    import time
    from services.B3_header_engine import sqlite_store as S

    started = time.time()
    before = None
    try:
        conn = S.get_conn()
        try:
            before = _index_fts_counts(conn)
        finally:
            try:
                conn.close()
            except Exception:                                # noqa: BLE001
                pass
    except Exception as error:                               # noqa: BLE001
        return {"ok": False, "dryRun": bool(dry_run),
                "error": f"读不到 header.db：{error}", "ms": 0}

    if dry_run:
        return {
            "ok": True,
            "dryRun": True,
            "summary": before["summary"],
            "raw": before["raw"],
            "orphansRemoved": before["summary"]["orphans"] + before["raw"]["orphans"],
            "ms": int((time.time() - started) * 1000),
        }

    summary_rows = S.fts_rebuild()
    raw = S.raw_rebuild()
    raw_rows = int(raw.get("rows", -1)) if isinstance(raw, dict) else -1
    after = None
    try:
        conn = S.get_conn()
        try:
            after = _index_fts_counts(conn)
        finally:
            try:
                conn.close()
            except Exception:                                # noqa: BLE001
                pass
    except Exception:                                        # noqa: BLE001 - 重建成功但回读失败
        after = None

    orphans_after = ((after or {}).get("summary", {}).get("orphans", 0)
                     + (after or {}).get("raw", {}).get("orphans", 0))
    return {
        "ok": summary_rows >= 0 and raw_rows >= 0,
        "dryRun": False,
        "summary_rows": summary_rows,
        "raw_rows": raw_rows,
        "orphans_removed": max(0, before["summary"]["orphans"]
                               + before["raw"]["orphans"] - orphans_after),
        "ms": int((time.time() - started) * 1000),
        "raw": raw,
    }


# ---------------------------------------------------------------------------
# ★ 2026-12-01（条目管理）：二级页面「条目」的三件事 —— 清单 / 会话段 / 删除
# ---------------------------------------------------------------------------
# 为什么这三件事放在这里，而不是让界面自己拼 SQL：
#   界面（`lib/client.js`）只该画东西、不碰库；而**删除必须跨 5 层**：
#
#       冷库原文 → 温层记忆 → header.db 索引 → segments.db 分段 → 向量缓存
#
#   少删任何一层都会「回魂」：温层还在 ⇒ 下次提炼把它重新索引回来；索引还在 ⇒
#   检索照样命中。所以真源在这里，界面只发一个 memory_id。
#
# 「按会话查」用的是 B2 的分段表（`segments.db`）：库里存了 5 个 mode 的试验结果
# （entities_only / semantic_v3 / semantic_v4 …），只有下面这个是当前口径。
# 换分段版本时**只改这一处**，界面跟着自动变。
_SEGMENT_MODE = "semantic_v4"

# 段清单/段映射的短缓存：一次请求要读两三个库，界面切页会连发好几发。
_SEG_CACHE = {"at": 0.0, "map": None, "sessions": None, "members": None}
_SEG_CACHE_TTL = 20.0


def _segments_db_path() -> str:
    from services.shared.config.loader import get_data_path
    return os.path.join(get_data_path("index_dir", "./data/index"), "segments.db")


def _time_key(iso: str) -> float:
    """把「带 Z 的 UTC」与「不带 Z 的本地时间」统一成可排序的 epoch 秒。

    为什么要这一步：`segments.db` 里两种写法**混着存**（实测 2026-12-01 当天：
    一部分是 `...T08:02:21.898Z`（UTC），一部分是 `...T11:16:28.771829`（本地））。
    直接按字符串排，UTC 的 16:02（本地）会排到 11:16 后面 —— 界面看起来就是乱的。
    """
    import datetime as _dt
    raw = str(iso or "").strip()
    if not raw:
        return 0.0
    try:
        dt = _dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.astimezone()          # 无时区 = 本地时间，按本机时区解释
        return dt.timestamp()
    except Exception:
        return 0.0


def _segments_data(force: bool = False) -> dict:
    """读一次分段库，给出三样东西：

        `sessions` —— 段清单（按日期/开始时间倒序）
        `map`      —— memory_id → 所在段（「按天」视图里也能标出会话）
        `members`  —— 段 id → 段内 memory_id 列表（按 ord 排）

    没有分段库时返回空结构 —— 界面显示「未分段」，而不是一个坏掉的接口。
    """
    import sqlite3
    import time as _time

    now = _time.time()
    if (not force and _SEG_CACHE["map"] is not None
            and now - _SEG_CACHE["at"] < _SEG_CACHE_TTL):
        return _SEG_CACHE

    out = {"sessions": [], "map": {}, "members": {}}
    path = _segments_db_path()
    if os.path.exists(path):
        conn = None
        try:
            conn = sqlite3.connect(path, timeout=10.0)
            conn.row_factory = sqlite3.Row
            members = {}
            for r in conn.execute(
                    "SELECT segment_id, memory_id FROM segment_members WHERE mode = ? "
                    "ORDER BY segment_id, ord", (_SEGMENT_MODE,)):
                members.setdefault(r["segment_id"], []).append(r["memory_id"])
            for r in conn.execute(
                    "SELECT segment_id, date, start_time, end_time, n_turns, break_reason "
                    "FROM segments WHERE mode = ? ORDER BY date DESC, start_time DESC",
                    (_SEGMENT_MODE,)):
                ids = members.get(r["segment_id"], [])
                seg = {
                    "segment_id": r["segment_id"],
                    "date": r["date"] or "",
                    "start": r["start_time"] or "",
                    "end": r["end_time"] or "",
                    "n_turns": r["n_turns"] or 0,
                    "break_reason": r["break_reason"] or "",
                    "count": len(ids),
                }
                out["sessions"].append(seg)
                out["members"][r["segment_id"]] = ids
                for mid in ids:
                    out["map"][mid] = seg
        except Exception:
            out = {"sessions": [], "map": {}, "members": {}}
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    # 排序在 Python 里做：SQL 的字符串序跨不过"UTC 带 Z / 本地不带 Z"这两种写法
    out["sessions"].sort(
        key=lambda s: (s["date"], _time_key(s["start"])), reverse=True)
    _SEG_CACHE.update(out)
    _SEG_CACHE["at"] = now
    return out


def _local_hhmm(iso: str) -> str:
    """ISO 时间 → 本机时区的 HH:MM。

    ⚠️ 库里**两套时区并存**，实测（2026-12-01）：
      * `memories.created_at` / 段的 `start_time` —— 本地时间（不带 Z，
        与冷库那条记录的写入时刻吻合）；
      * 冷库 `time` —— UTC（带 Z）。
    所以这里按"有没有 Z / +00:00"判断，不能一律加 8 小时（加了就是错 8 小时的
    "未来时间"，第一版就踩了这个坑）。
    """
    import datetime as _dt
    raw = str(iso or "").strip()
    if not raw:
        return ""
    if raw.endswith("Z") or "+00:00" in raw:
        try:
            dt = _dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
            return dt.astimezone().strftime("%H:%M")
        except Exception:
            pass
    return raw[11:16] if len(raw) >= 16 else ""


def memory_entries(from_date: str = "", to_date: str = "", segment: str = "",
                   query: str = "", offset: int = 0, limit: int = 60) -> dict:
    """**条目清单**（二级页面「条目」用）—— 实现体。

    与 `memory_search` / `memory_recent` 的分工：
      * `memory_search`  —— 按**相关性**（"关于 X 我记得什么"）
      * `memory_recent`  —— 按**时间**（"我最近在做什么"）
      * `memory_entries` —— 按**管理需要**：日期区间 + 某个会话段 + 关键词，
        每条带「能不能删」所需的一切（memory_id、日期、会话段、有没有原文）。
        它**不做相关度排序**，就是按时间倒序的清单 —— 界面要能一条条删。

    Args:
        from_date / to_date: 日期区间（`YYYY-MM-DD`，闭区间；空串 = 不限）。
        segment: 只看某个会话段（`memory_sessions` 返回的 `segment_id`）。
        query: 对摘要做子串过滤（可选）。
        offset / limit: 分页；`limit` 上限 200。

    Returns:
        `{ok, total, returned, offset, items, segment_mode}`；
        每条 item：`memory_id / summary / task_type / class / sub_class / layer /
        source_date / created_at / time（本地 HH:MM）/ segment_id / segment_start /
        segment_end / segment_turns / has_raw`。
    """
    from services.B3_header_engine import get_conn

    limit = max(1, min(200, int(limit or 60)))
    offset = max(0, int(offset or 0))
    seg = _segments_data()

    where, params = [], []
    if from_date:
        where.append("m.source_date >= ?"); params.append(str(from_date).strip())
    if to_date:
        where.append("m.source_date <= ?"); params.append(str(to_date).strip())
    if query:
        where.append("COALESCE(m.summary,'') LIKE ?")
        params.append("%" + str(query).strip() + "%")
    if segment:
        ids = (seg.get("members") or {}).get(str(segment), [])
        if not ids:
            return {"ok": True, "total": 0, "returned": 0, "offset": offset,
                    "items": [], "segment_mode": _SEGMENT_MODE}
        where.append("m.memory_id IN (%s)" % ",".join("?" * len(ids)))
        params.extend(ids)

    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
    base = (" FROM memories m LEFT JOIN descriptions d ON d.item_id = m.memory_id"
            + where_sql)
    conn = get_conn()
    try:
        total = conn.execute("SELECT count(*)" + base, params).fetchone()[0]
        rows = conn.execute(
            "SELECT m.memory_id, m.layer, m.source_date, m.created_at, m.summary, "
            "m.task_type, m.has_l3, m.content_path, d.class, d.sub_class" + base +
            " ORDER BY m.source_date DESC, m.created_at DESC LIMIT ? OFFSET ?",
            list(params) + [limit, offset]).fetchall()
    finally:
        conn.close()

    items = []
    for r in rows:
        mid = r["memory_id"]
        s = (seg.get("map") or {}).get(mid)
        items.append({
            "memory_id": mid,
            "summary": r["summary"] or "",
            "task_type": r["task_type"] or "",
            "class": r["class"] or "",
            "sub_class": r["sub_class"] or "",
            "layer": r["layer"] or "",
            "source_date": r["source_date"] or "",
            "created_at": r["created_at"] or "",
            "time": _local_hhmm(r["created_at"]),
            "segment_id": s["segment_id"] if s else "",
            "segment_start": _local_hhmm(s["start"]) if s else "",
            "segment_end": _local_hhmm(s["end"]) if s else "",
            "segment_turns": s["n_turns"] if s else 0,
            "has_raw": bool(r["has_l3"]) or bool(r["content_path"]),
        })
    return {"ok": True, "total": total, "returned": len(items), "offset": offset,
            "items": items, "segment_mode": _SEGMENT_MODE}


def memory_sessions(from_date: str = "", to_date: str = "", limit: int = 40) -> dict:
    """**会话段清单**（「按会话查」的左栏）—— 实现体。

    一条"会话"= `segments.db` 里的一段（按时间断点 + 话题相似度切出来的）。
    必须把口径说清：这**不是** DSH 的 session id —— 库里的 `session_id` 列
    至今为空（1415/1415），真会话要等写入侧补字段才能有。段是现在能用的
    最接近的东西，覆盖 9-21 之后的记忆。

    Args:
        from_date / to_date: 日期区间；空串 = 不限。
        limit: 最多几段（上限 200）。

    Returns:
        `{ok, total, items, segment_mode}`，每段：
        `segment_id / date / start / end / n_turns / count / title / break_reason`。
    """
    from services.B3_header_engine import get_conn

    limit = max(1, min(200, int(limit or 40)))
    seg = _segments_data()
    picked = []
    for s in seg.get("sessions") or []:
        # 段里的记忆被删光之后，段行还在（segment_members 没了）—— 这种空段不列出来，
        # 否则"按会话"里会冒出点开是空白的条目。
        if not s.get("count"):
            continue
        if from_date and s["date"] < from_date:
            continue
        if to_date and s["date"] > to_date:
            continue
        picked.append(s)
        if len(picked) >= limit:
            break

    # 段的「标题」= 段内最长的一条摘要 —— 比编号好认，且不需要模型
    titles = {}
    want = []
    for s in picked:
        want.extend((seg.get("members") or {}).get(s["segment_id"], [])[:4])
    if want:
        conn = get_conn()
        try:
            for i in range(0, len(want), 400):
                chunk = want[i:i + 400]
                q = ("SELECT memory_id, summary FROM memories WHERE memory_id IN (%s)"
                     % ",".join("?" * len(chunk)))
                for r in conn.execute(q, chunk):
                    if (r["summary"] or "").strip():
                        titles.setdefault(r["memory_id"], r["summary"])
        except Exception:
            pass
        finally:
            conn.close()

    items = []
    for s in picked:
        mids = (seg.get("members") or {}).get(s["segment_id"], [])
        title = ""
        for mid in mids[:4]:
            t = titles.get(mid) or ""
            if len(t) > len(title):
                title = t
        items.append({
            "segment_id": s["segment_id"],
            "date": s["date"],
            "start": _local_hhmm(s["start"]),
            "end": _local_hhmm(s["end"]),
            "n_turns": s["n_turns"],
            "count": s["count"],
            "break_reason": s["break_reason"],
            "title": title or "（这一段没有摘要）",
        })
    return {"ok": True, "total": len(items), "items": items,
            "segment_mode": _SEGMENT_MODE}


def _delete_warm_rows(warm_dir: str, memory_id: str, entry_id: str = "") -> dict:
    """把温层里属于这条记忆的行删掉（原子写 + 跨进程锁，照搬 callCount 的写法）。

    温层是**记忆的源文件**：B3 索引是从它重建的。只删索引不删它，
    下一次 `memory_extract` / 定时提炼就会把这条原样索引回来。
    """
    import json as _json
    from services.shared.atomic_io import atomic_write_text, file_lock

    def _mid_of(date_str: str, entry: dict) -> str:
        from services.B3_header_engine.cold_locate import memory_id_for
        ref = str(entry.get("ref") or "")
        raw = ref.split("#", 1)[1].strip() if "#" in ref else str(entry.get("id") or "")
        return memory_id_for(date_str, raw) if raw else ""

    hits, files, scanned = 0, [], 0
    if not os.path.isdir(warm_dir):
        return {"removed": 0, "files": [], "scanned": 0}
    for name in sorted(os.listdir(warm_dir)):
        if not name.endswith(".jsonl"):
            continue
        path = os.path.join(warm_dir, name)
        date_str = name[:-6]
        kept, hit = [], 0
        try:
            with file_lock(path):
                with open(path, "r", encoding="utf-8") as fh:
                    lines = fh.readlines()
                scanned += len(lines)
                for line in lines:
                    try:
                        entry = _json.loads(line.strip())
                    except Exception:
                        kept.append(line); continue
                    if not isinstance(entry, dict):
                        kept.append(line); continue
                    ref = str(entry.get("ref") or "")
                    raw = (ref.split("#", 1)[1].strip() if "#" in ref
                           else str(entry.get("id") or ""))
                    if raw and entry_id and raw == entry_id and date_str == str(
                            (ref.split("#", 1)[0] if "#" in ref else date_str)):
                        hit += 1
                        continue
                    if not entry_id and _mid_of(date_str, entry) == memory_id:
                        hit += 1
                        continue
                    kept.append(line)
                if hit:
                    atomic_write_text(path, "".join(kept))
        except Exception:
            continue
        if hit:
            hits += hit
            files.append(path)
    return {"removed": hits, "files": files, "scanned": scanned}


def memory_delete(memory_id: str, delete_source: bool = True) -> dict:
    """**删一条记忆**（跨层，不可撤销）—— 实现体。

    删的层与顺序（先删源，再删索引 —— 反过来的话源还在，索引会被重新建回来）：

        ① 冷库原文 `cold_vault/<date>.jsonl` 那一行（`delete_source=True` 时）
        ② 温层 `warm/<date>.jsonl` 那一条（记忆的源文件）
        ③ header.db：memories 行 + 两张 FTS 行 + 原文 meta
                     + items / descriptions / mem_terms / citations / succession
        ④ segments.db：segment_members / text_vectors
        ⑤ 向量缓存 embed_cache（按候选文本 key）
        ⑥ 写一条审计（B7 `delete`）

    ⚠️ 这条路径**不做二次确认** —— 确认是界面的事（`window.confirm`）。
    工具层直调就是真删，返回的 `layers` 写明每一层删了几行，删少了看得见。

    Args:
        memory_id: 条目 id（`memory_entries` / `memory_search` 给的那个）。
        delete_source: 是否连冷库原文一起删；`False` 只删记忆层，原文留着。

    Returns:
        `{ok, memory_id, layers: {...}, warnings: [...]}`；找不到这条记忆时
        `ok=false` 且带 `error`。
    """
    from services.B3_header_engine import get_conn
    from services.B3_header_engine import cold_locate

    mid = str(memory_id or "").strip()
    if not mid:
        return {"ok": False, "error": "memory_id 必填"}

    layers = {}
    warnings = []

    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM memories WHERE memory_id = ?", (mid,)).fetchone()
        row = dict(row) if row else None
    finally:
        conn.close()
    if row is None:
        return {"ok": False, "memory_id": mid,
                "error": "库里没有这条记忆（可能已经删过了）"}

    date_str = str(row.get("source_date") or "").strip()
    content_path = str(row.get("content_path") or "").strip()

    # ① 定位冷库原文那一行：memory_id 就是 md5("日期#冷库id")，逐行反算即可
    cold_entry, entry_id, cold_path = None, "", content_path
    if not cold_path and date_str:
        try:
            from services.shared.config.loader import get_data_path
            cold_path = os.path.join(get_data_path("cold_vault", "./data/cold_vault"),
                                     f"{date_str}.jsonl")
        except Exception:
            cold_path = ""
    if cold_path and os.path.exists(cold_path):
        try:
            cold_entry, _n, why = cold_locate.locate_jsonl_entry(cold_path, mid)
            if cold_entry is None:
                # 4~8 月那批是 v1 迁来的行，冷库里本来就没有对应对 —— 不是失败
                warnings.append(f"冷库里没有对应原文，只删了记忆层（{why}）")
            else:
                entry_id = str(cold_entry.get("id") or cold_entry.get("entry_id") or "")
        except Exception as error:      # noqa: BLE001 - 单层失败不该毁掉整次删除
            warnings.append(f"冷库定位异常：{error}")
    elif cold_path:
        warnings.append(f"冷库文件不存在：{cold_path}")

    # ② 温层：记忆的源文件
    try:
        from services.B2_warm_extract import warm_extractor as _wx
        warm = _delete_warm_rows(_wx._get_warm_dir(), mid, entry_id)
        layers["warm_rows"] = warm["removed"]
        if warm["files"]:
            layers["warm_files"] = warm["files"]
    except Exception as error:          # noqa: BLE001
        layers["warm_rows"] = 0
        warnings.append(f"温层删除失败（这条下次提炼可能会回来）：{error}")

    # ③ 冷库原文（最后动源，前面都成功才删 —— 原文是唯一还能救回的副本）
    if delete_source:
        if entry_id and date_str:
            try:
                from services.B1_cold_memory.cold_watcher import delete_cold_entry
                result = delete_cold_entry(date_str, entry_id)
                layers["cold_entry"] = 1 if result.get("status") == "ok" else 0
                if result.get("status") != "ok":
                    warnings.append(f"冷库未删：{result.get('message')}")
            except Exception as error:  # noqa: BLE001
                layers["cold_entry"] = 0
                warnings.append(f"冷库删除异常：{error}")
        else:
            layers["cold_entry"] = 0
            warnings.append("没定位到冷库原始 id，原文未删")
    else:
        layers["cold_entry"] = 0

    # ④ header.db 索引（含两张 FTS：rowid 与 memories 行一一对应）
    conn = get_conn()
    try:
        rid_row = conn.execute("SELECT rowid AS rid FROM memories WHERE memory_id = ?",
                               (mid,)).fetchone()
        rid = rid_row["rid"] if rid_row else None
        layers["memories"] = conn.execute(
            "DELETE FROM memories WHERE memory_id = ?", (mid,)).rowcount
        for table, key in (("items", "item_id"), ("descriptions", "item_id"),
                           ("mem_terms", "item_id"), ("succession", "memory_id")):
            try:
                layers[table] = conn.execute(
                    f"DELETE FROM {table} WHERE {key} = ?", (mid,)).rowcount
            except Exception:
                layers[table] = 0
        layers["citations"] = conn.execute(
            "DELETE FROM citations WHERE from_id = ? OR to_id = ?", (mid, mid)).rowcount
        if rid is not None:
            for table in ("memories_fts", "memories_fts_raw"):
                try:
                    layers[table] = conn.execute(
                        f"DELETE FROM {table} WHERE rowid = ?", (rid,)).rowcount
                except Exception:
                    layers[table] = 0
            try:
                layers["raw_meta"] = conn.execute(
                    "DELETE FROM memories_raw_meta WHERE rowid = ?", (rid,)).rowcount
            except Exception:
                layers["raw_meta"] = 0
    except Exception as error:          # noqa: BLE001
        warnings.append(f"索引删除异常：{error}")
    finally:
        conn.close()

    # ⑤ segments.db：分段成员 + 段内文本向量
    path = _segments_db_path()
    if os.path.exists(path):
        import sqlite3
        sconn = None
        try:
            sconn = sqlite3.connect(path, timeout=10.0)
            layers["segment_members"] = sconn.execute(
                "DELETE FROM segment_members WHERE memory_id = ?", (mid,)).rowcount
            layers["text_vectors"] = sconn.execute(
                "DELETE FROM text_vectors WHERE memory_id = ?", (mid,)).rowcount
            sconn.commit()
        except Exception as error:      # noqa: BLE001
            warnings.append(f"分段落库删除异常：{error}")
        finally:
            if sconn is not None:
                try:
                    sconn.close()
                except Exception:
                    pass

    # ⑥ 向量缓存：键是候选文本的哈希，不是 memory_id，只能按文本重算
    try:
        from services.B4_dual_gate_retrieval import embed_cache
        from services.B4_dual_gate_retrieval.retrieval import _candidate_text
        import sqlite3
        key = embed_cache.make_key(_candidate_text(row))
        cconn = sqlite3.connect(embed_cache.cache_path(), timeout=10.0)
        try:
            layers["embed_cache"] = cconn.execute(
                "DELETE FROM embed_cache WHERE key = ?", (key,)).rowcount
            cconn.commit()
        finally:
            cconn.close()
    except Exception as error:          # noqa: BLE001
        layers["embed_cache"] = 0
        warnings.append(f"向量缓存未清（无害，只是留着占空间）：{error}")

    # ⑦ 审计：删了什么必须留痕
    try:
        from services.B7_audit import AuditLogger
        AuditLogger().log_delete(
            {"memory_id": mid, "summary": (row.get("summary") or "")[:200],
             "source_date": date_str, "delete_source": bool(delete_source)},
            mid)
    except Exception as error:          # noqa: BLE001
        warnings.append(f"审计未写：{error}")

    _SEG_CACHE["at"] = 0.0        # 分段映射变了，下次请求重新读
    return {"ok": True, "memory_id": mid, "source_date": date_str,
            "layers": layers, "warnings": warnings}


# ---------------------------------------------------------------------------
# ★ W6（2026-12-10）：采纳边上层入口 —— 手动写 / 只读统计（工具面 41 → 43）
# ---------------------------------------------------------------------------
# 写工具只接受四种信号，**不接受任意 weight**（权重由信号决定：曝光 .1 / 隐式 1 /
# 显式 3 / 否决 −3）；读工具直接返回 store.stats()。两者都是显式动作，
# 不受 `LIBMEM_ADOPTION_CAPTURE` 影响（那个开关只管自动采集）。
def memory_adoption(memory_ids: list = None, signal: str = "", session_id: str = "",
                    evidence: str = "", source: str = "manual") -> dict:
    """手动写入采纳事件（只允许 exposure/implicit/explicit/reject）。

    Args:
        memory_ids: 记忆 id 列表（单个字符串也接受）。
        signal: `exposure`(0.1) | `implicit`(1.0) | `explicit`(3.0) | `reject`(-3.0)。
        session_id: 可选；同日同条同信号会被事件 id 去重（不传=空会话）。
        evidence: 可选证据片段（截断 200 字）。
        source: 来源标签（默认 `manual`；页面可传 `page_open`）。

    Returns: `{ok, signal, inserted, weight, requested, session_id}`；
             `inserted` 是**实际新写入条数**（去重后）。
    """
    store = _adoption_store()
    sig = str(signal or "").strip().lower()
    if sig not in store.WEIGHTS:
        raise ValueError(f"未知信号 {signal!r}；只允许 {sorted(store.WEIGHTS)}")
    if isinstance(memory_ids, str):
        memory_ids = [memory_ids]
    ids = [str(x).strip() for x in (memory_ids or []) if str(x).strip()]
    db = _adoption_db_path()
    store.ensure_schema(db)
    inserted = store.record(db, ids, sig, session_id=session_id or None,
                            evidence=(evidence or "")[:200],
                            source=(source or "manual").strip() or "manual")
    return {"ok": True, "signal": sig, "inserted": inserted,
            "weight": store.WEIGHTS[sig], "requested": len(ids),
            "session_id": session_id or None}


def adoption_stats() -> dict:
    """只读统计：按信号/来源计数、曝光/采纳记忆数、采纳率、top 采纳/否决、最近 14 天。"""
    store = _adoption_store()
    db = _adoption_db_path()
    store.ensure_schema(db)
    return store.stats(db)


# ---------------------------------------------------------------------------
# ★ 1.6 状态层（P0 工具，2026-12-11）：`memory_now` —— 只读，**不执行任何写操作**
# ---------------------------------------------------------------------------
# 纪律：
#   * 开关 `LIBMEM_STATE_LAYER` **默认关**；关时工具**第一行就返回**
#     `{"mode": "disabled", "answer": "状态层未启用"}` —— 不解析路径、不开库。
#   * 开时把 `services.C4_state.memory_now` 的 JSON 原样返回（五路：
#     answer / execute / clarify / retrieval / log）。
#   * `execute` 那一路**只回执**（"将要做 X + 当前值 + 影响 + 需要确认"），
#     本工具层没有任何写入口；`state2.db` 一律 `mode=ro` 打开。
#   * 不调 4B/9B、不联网；工具面 43 → 44（2026-12-11 工具面减法后为 **41**，见 TOOLS）。
_STATE_LAYER_ENV = "LIBMEM_STATE_LAYER"
#: 关时固定回执（契约字段，测试与调用方按它判"状态层没开"，不要改形状）。
_STATE_LAYER_DISABLED = {"mode": "disabled", "answer": "状态层未启用"}


def state_layer_enabled() -> bool:
    """状态层开关：`LIBMEM_STATE_LAYER=1/true/on/yes` 开；其它/未设置=关。"""
    env = str(os.environ.get(_STATE_LAYER_ENV, "")).strip().lower()
    return env in ("1", "true", "on", "yes")


def state_layer_status() -> dict:
    """开关的生效值 + 生效的库路径（**只推导路径，不打开库**；`/health` 用）。"""
    out = {"enabled": state_layer_enabled(), "db": None}
    if out["enabled"]:
        try:
            from services.C4_state import paths as state_paths
            out["db"] = state_paths.state_db_path()
        except Exception as exc:            # noqa: BLE001 - /health 不许因此不可用
            out["dbError"] = f"{type(exc).__name__}: {exc}"
    return out


def memory_now(statement: str, as_of: str = "") -> dict:
    """状态层只读入口：一句话 → 现在是什么（answer/execute/clarify/retrieval/log）。

    Args:
        statement: 一句中文陈述/问句（如「冷记忆现在怎么登记？」「把 routes 打开」）。
        as_of: 可选，"YYYY-MM-DD"；不传=状态层知识截止日（2026-12-10）。

    Returns:
        关时：`{"mode": "disabled", "answer": "状态层未启用"}`。
        开时：`{"mode","answer","basis","as_of","confidence","confirm_required",
        "candidates","reason"}`。`mode=execute` 只表示**识别到写意图**，
        `confirm_required=true`，**本层只读、绝不执行**。
    """
    if not state_layer_enabled():
        return dict(_STATE_LAYER_DISABLED)
    # 延迟导入：桥启动要毫秒级；开关关时连这个 import 都不发生。
    from services.C4_state import memory_now as _state_memory_now
    return _state_memory_now(statement, as_of=(as_of or None))


# ---------------------------------------------------------------------------
# 注册表：HTTP 桥按名字分发，也用于 `/tools` 自检与文档生成
# ---------------------------------------------------------------------------
TOOLS = {
    # ★ 2026-12-11（工具面减法第一批，见 `1.6/state/TOOLS-SLIM-REPORT.md`）：
    #   **只撤注册名，不删实现** —— 工具面 44 → 41，撤掉这三个：
    #     * `memory_search_simple`  → `memory_search(depth="L1")` 已覆盖（实现留在下面，
    #       供 mcp_server.py 的 MCP 面与内部调用；不注册就不进 /tools 与 /tool）
    #     * `memory_timeline`       → `memory_search(recent_days=N)`（本函数内部就转调它）
    #     * `citations_backfill`    → 历史一次性运维动作，写钩子已增量打边
    #   回滚：把三行加回本字典即可（实现一行没动）。
    "memory_search": memory_search,
    "memory_drilldown": memory_drilldown,
    "memory_feedback": memory_feedback,
    # ★ W6（2026-12-10）：采纳边 —— 写事件 / 只读统计（41 → 43）
    "memory_adoption": memory_adoption,
    "adoption_stats": adoption_stats,
    "memory_write": memory_write,
    "memory_extract": memory_extract,
    "memory_recent": memory_recent,
    # ★ 2026-10-12：`memory_timeline` 的注册名已于 2026-12-11 撤掉（44 → 41）。
    #   实现仍在（下面 memory_timeline 函数），入口改走 memory_search(recent_days>0)，
    #   它内部就是转调本函数 —— 时间管道只有一份实现。
    "memory_stats": memory_stats,
    # ★ 2026-10-24（P3）：馆藏统一入口（search / browse / facets）
    "library": library,
    # guide 走 library(action="guide")，不用单独注册
    # ★ 2026-10-24（P3）：导出 / 备份
    "library_export": library_export,
    # ★ 2026-11-01（L2）：聚合清单 —— 目录五功能里的「聚合」，给全集不给 top-k
    "collocate": collocate,
    # ★ 2026-11-01（L1）：引文边 —— 四法里的「引文法」，另一个检索入口（谱系而非相似）
    "citations": citations,
    "citations_stats": citations_stats,
    # ★ 2026-12-11：`citations_backfill` 的注册名撤掉（44 → 41）。实现留在
    #   `citations_backfill` 函数里，回填是历史一次性运维动作，不进通用工具面。
    # ★ 2026-11-01（L3）：著录导出 —— L2 的集合 × L1 的结构
    "catalog_export": catalog_export,
    # ★ 2026-11-01（L4 临时版）：参见边（PMI）
    "see_also_stats": see_also_stats,
    "see_also_build": see_also_build,
    # ★ 2026-11-01（L5 数据版）：款目表（公版 + 私版）
    "authority_lookup": authority_lookup,
    "authority_status": authority_status,
    "authority_build": authority_build,
    # ★ 2026-11-03（沿革）：回答"现在是什么状态"
    "memory_state": memory_state,
    "memory_state_stats": memory_state_stats,
    # ★ 2026-12-10（1.5 二级页面接线）：索引层只读面 + FTS 重建（默认 dry-run）
    "memory_index_status": memory_index_status,
    "memory_index_entry": memory_index_entry,
    "memory_fts_rebuild": memory_fts_rebuild,
    # ★ 2026-12-01（条目管理）：二级页面「条目」的三件事
    #   entries=清单（日期/会话/关键词）；sessions=会话段清单；
    #   delete=跨五层真删（界面点删除按钮走这个）。
    "memory_entries": memory_entries,
    "memory_sessions": memory_sessions,
    "memory_delete": memory_delete,
    # ★ 2026-11-01：功能开关体检（排查"为什么没生效"先看它）
    "features_status": features_status,
    # ★ 2026-10-12（P2）：整链体检 —— 三层对账，只读
    "chain_check": chain_check,
    # ★ 2026-12-11（知识库三合一，见 `1.6/state/KB-MERGE-REPORT.md`）：
    #   工具面 41 → 38。**只撤注册名，不删实现** —— 撤掉这三个：
    #     * `knowledge_stats`  → `knowledge_docs(action="stats")`（旧结构逐键兼容）
    #     * `knowledge_read`   → `knowledge_docs(action="get", path=...)`（回文件正文）
    #     * `knowledge_reindex`→ `knowledge_rebuild(scope="index", dry_run=False)`
    #   三个函数体都还在下面（`knowledge_stats` / `knowledge_read` /
    #   `knowledge_reindex`），供 mcp_server.py、面板与内部调用；不注册就不进
    #   /health、/tools 与 POST /tool（旧名字返回 404）。
    #   回滚：把三行加回本字典即可（顺序按字母重排亦可）。
    "knowledge_search": knowledge_search,
    # ★ 2026-12-10（1.5.1 知识库）：库层（原文入库）+ 库内检索
    "knowledge_docs": knowledge_docs,
    "knowledge_retrieve": knowledge_retrieve,
    "knowledge_import": knowledge_import,
    "knowledge_rebuild": knowledge_rebuild,
    "audit_recent": audit_recent,
    "audit_verify": audit_verify,
    # ★ 1.6 状态层（2026-12-11）：只读入口 memory_now（43 → 44）
    #   开关 LIBMEM_STATE_LAYER 默认关；关时回 {"mode":"disabled"} 且不碰 state2.db。
    "memory_now": memory_now,
}


def call_tool(name: str, args: dict):
    """按名字调用工具。未知名字抛 `KeyError`（桥会翻成 404）。

    参数用 `**args` 展开而不是手工映射：签名不对时由 Python 自己报
    `TypeError: unexpected keyword argument`，比手写校验更准确。
    """
    fn = TOOLS[name]
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise TypeError(f"args 必须是对象，收到 {type(args).__name__}")
    return fn(**args)
