# -*- coding: utf-8 -*-
"""WP3.1 · 写入时抽状态声明（声明优先，2026-12-04）

**做什么**：对冷库里的**原始轮次**（user + assistant 全文，不是摘要）调本地 4B，
按闭集 schema 抽「对象.属性 = 值 + 言语行为」，合格（declare/mutate）的落
`state_declarations`；再从声明机械建边（同对象+同属性+值不同+时间先后+后条 mutate）。

**为什么不在摘要上抽**：外部问诊 §一结论——摘要已把言语行为压平，事后反推是病态反问题。

**默认干跑**：不加 `--apply` 只抽取+校验+打印，不写库。

用法：
    python bin/libmem-decl-extract.py --date 2026-12-04            # 干跑
    python bin/libmem-decl-extract.py --date 2026-12-04 --apply    # 落表 + 建边
    python bin/libmem-decl-extract.py --stats
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
V2 = os.path.join(PLUGIN_ROOT, "v2")
sys.path.insert(0, V2)

# v5（2026-12-05，P2 言语行为兜底）：先把「这句话在干什么」判对，再抽值。
# 为什么要专门写反例：178 条云端声明里 32 条被拒是 narrate/hypothesize 误标，
# 其中 27 条本来就该拒（事件播报/假设/流程），5 条是决策句被标成叙述——错误集中在
# 「结论/不换」被当成 narrate、「决定/改成」被当成 hypothesize。仅说「五类」不够，
# 必须给具体句子 + 正确标签，模型才会照抄判断。
PROMPT = """你是记忆系统的「状态声明抽取器」。输入是一轮真实对话（用户 + 助手全文）。
只抽取**显式状态声明**，输出 JSON：{"declarations":[...]}，不要解释、不要代码块。

每条字段（全部必填）：
{"object":"规范名","object_raw":"原文里逐字出现的对象 span","owner_raw":"原文里逐字出现的主体 span（没有就空串）",
 "kind":"模型|服务|组件|配置项|文档|项目|数据表|接口","attribute":"版本|数量|路径|开关|选型|阈值|调度|名称|状态|许可",
 "value":"取值本身（照抄原文写法）","speech_act":"declare|mutate|narrate|hypothesize|procedure","evidence_quote":"原文逐字一句（≤120字，必须同时含 value 和状态标记）"}

硬性要求：
1) **evidence_quote 必须逐字摘自原文**（连续子串，不要改写、不要补字），我会程序校验；编造直接拒。
2) **evidence_quote 里必须同时能找到 value 和至少一个状态标记**，长度 ≤120 字。
   状态标记闭集：现在/当前/已经/改为/改成/换回/推翻/不再用/停用/启用/调整为/更新为/替换为/改回/调到/调为/变成/结论/决定。
3) **一句写不下就抄整句，不要为了短而截断**：优先把「同时含 value 和状态标记」的那一句**完整**抄下来；
   整句超过 120 字时，截取一段仍**同时含 value 和状态标记**的连续子串。截完 value 或标记掉到引文外的，不要输出这条。
4) **object_raw 必须是 evidence_quote 里的连续子串**（严格逐字包含）；写不出就不输出这条。
   例：原文「重排模型最终结论 = 不换，保留 bge」，object_raw 只能写「重排模型」；
   原文「许可证从 PolyForm 改为 MIT」，「许可证」可以，但要判断这是谁的许可证。
5) owner_raw 同样必须逐字出现在 evidence_quote 里；用于回答「谁的版本/谁的许可证/谁的条数」。
   泛称或名词化对象（许可证/版本/数量/默认条数/开关）**必须**填 owner_raw，否则不输出。
6) kind 只能从 8 类里选；判不准就选最接近的，别空着。
7) object（规范名）可以比 object_raw 更规范（例如 object_raw「bge-m3 模型卡」→ object「bge-m3」），但必须有原文依据。
8) attribute 闭集：版本/数量/路径/开关/选型/阈值/调度/名称/状态/许可。
9) value 只写取值（bge-reranker-v2-m3 / v1.4 / 9B / 关闭 / 每 3 小时 / MIT / 50 条 / 3）；不许句子、箭头、配置键名。
   value 的写法要在 evidence_quote 里**逐字**找得到：开关用 开/关/开启/关闭/启用/禁用；原文写「开着」value 就写「开」、
   写「关着」就写「关」；状态用 2~8 字原文词（保留/已删除/封存/生效）。
10) speech_act：declare（明确现在是什么值）/ mutate（明确原值被改：改为/改成/换回/换成/推翻/不再用/停用/启用/调整为/更新为/替换为/改回）/ narrate（叙述事件）/ hypothesize（假设）/ procedure（流程）。只有 declare/mutate 算声明，其余也输出。
11) 历史汇总/回顾/表格行 → narrate；**一条对话最多 3 条**（多写的会被截掉），同一条声明不要重复输出；
    输出完 JSON 立刻停止，不要再解释；宁缺勿滥。

输出前逐条自检，任何一条不满足就删掉它：evidence_quote 逐字在原句里？≤120 字？value 和状态标记都在引文里？
object_raw 在引文里？

【用户】{user}
【助手】{assistant}
"""


_MUTATE_HINTS = ("推翻", "不换", "否决", "改成", "改为", "换回", "换成", "不再用",
                 "停用", "启用", "回退", "改回", "否定", "最终保留")


def _looks_mutate(decl: dict, texts: list[str]) -> bool:
    """机械复核：「值所在句」里出现推翻/改成类动词 → 言语行为升级为 mutate。

    为什么需要（2026-12-05 标定）：4B 会把「推翻早上建议、最终保留 bge」误标成 declare，
    而这句话本身就明确是「改判」，用规则兜底比让模型猜稳。
    """
    val = str(decl.get("value") or "").strip()
    if not val:
        return False
    cores = [val] + ([c for c in val.replace("_", "-").split("-") if len(c) >= 3] if "-" in val else [])
    for text in texts:
        for sent in __import__("re").split(r"[。；;\n！？!?]", text or ""):
            if any(c in sent for c in cores) and any(h in sent for h in _MUTATE_HINTS):
                return True
    return False


def _dedupe_decls(decls: list[dict]) -> list[dict]:
    """同一 (object, attribute, value) 只留一条：mutate 优先（同值若有一处是改判，按改判）。"""
    best = {}
    for d in decls:
        key = (str(d.get("object")), str(d.get("attribute")), str(d.get("value")))
        old = best.get(key)
        if old is None:
            best[key] = d
        elif d.get("speech_act") == "mutate" and old.get("speech_act") != "mutate":
            best[key] = d
    return list(best.values())


def _load_cold(date: str) -> list[dict]:
    path = os.path.join(PLUGIN_ROOT, "v2", "data", "cold_vault", f"{date}.jsonl")
    if not os.path.isfile(path):
        raise SystemExit(f"冷库没有这一天：{path}")
    out = []
    text = open(path, encoding="utf-8", errors="replace").read()
    pos = 0
    for line in text.splitlines(keepends=True):
        raw = line.strip()
        if raw:
            try:
                rec = json.loads(raw)
            except Exception:                                # noqa: BLE001
                rec = None
            if isinstance(rec, dict):
                import hashlib
                from services.B3_header_engine.cold_locate import memory_id_for
                rid = str(rec.get("id") or "")
                mid = memory_id_for(date, rid) if rid else ""
                if mid:
                    out.append({"memory_id": mid, "rid": rid, "date": date,
                                "time": str(rec.get("time") or date),
                                "user": rec.get("user") or "", "assistant": rec.get("assistant") or "",
                                "content_path": path, "char_start": pos,
                                "char_end": pos + len(line.rstrip("\r\n")),
                                "source_turn": f"{date}#{rid}"})
        pos += len(line)
    return out


def _existing_memory_ids(conn) -> set:
    from services.B8_catalog import state_declarations as D
    D.ensure_table(conn)
    return {r[0] for r in conn.execute("SELECT DISTINCT memory_id FROM state_declarations")}


def _llm():
    from services.shared.config import loader
    from services.shared.llm_router import create_llm_backend
    cfg = loader.get_config()
    return create_llm_backend(cfg)


def main() -> int:
    ap = argparse.ArgumentParser(description="写入时抽状态声明（默认干跑）")
    ap.add_argument("--date", default=datetime.date.today().isoformat())
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--stats", action="store_true")
    args = ap.parse_args()

    from services.B8_catalog import state_declarations as D
    from services.B3_header_engine.sqlite_store import get_conn

    if args.stats:
        print(json.dumps(D.stats(), ensure_ascii=False, indent=1))
        return 0

    entries = _load_cold(args.date)
    if args.limit:
        entries = entries[: args.limit]
    conn = get_conn()
    done = _existing_memory_ids(conn)
    conn.close()
    todo = [e for e in entries if e["memory_id"] not in done]
    print(f"{args.date} 冷库 {len(entries)} 轮；已抽过 {len(entries)-len(todo)}；本轮待抽 {len(todo)}（干跑={not args.apply}）")

    llm = _llm()
    found, refused, errors = [], [], []
    for i, e in enumerate(todo, 1):
        prompt = PROMPT.replace("{user}", (e["user"] or "")[:3000]).replace(
            "{assistant}", (e["assistant"] or "")[:4000])
        try:
            data = llm.small.infer_json(prompt, None, None) or {}
            decls = data.get("declarations") if isinstance(data, dict) else data
            if not isinstance(decls, list):
                decls = []
        except Exception as error:                           # noqa: BLE001
            errors.append({"memory_id": e["memory_id"], "error": f"{type(error).__name__}: {error}"})
            continue
        # ★ 标定建议：提示词里的「最多 3 条」模型不遵守 → 机械截断
        for d in (decls if isinstance(decls, list) else [])[:3]:
            if not isinstance(d, dict):
                continue
            decl = dict(d)
            decl.update({"memory_id": e["memory_id"], "content_path": e["content_path"],
                         "char_start": e["char_start"], "char_end": e["char_end"],
                         "source_turn": e["source_turn"],
                         # ★ 不信模型编的日期：用冷库这条的原始时间（同一天也要能排先后）
                         "effective_time": e.get("time") or e["date"]})
            ok, why = D.validate(decl)
            if ok and not D.grounded(decl, [e["user"], e["assistant"]]):
                ok, why = False, "原文不接地（没有一句同时出现 值+状态标记）"
            if ok and decl.get("speech_act") == "declare" and \
                    _looks_mutate(decl, [e["user"], e["assistant"]]):
                decl["speech_act"] = "mutate"      # 规则兜底：明确「推翻/改成」的按 mutate
            if ok:
                found.append(decl)
            else:
                refused.append({"memory_id": e["memory_id"][:12], "decl": d, "reason": why})
        if i % 10 == 0:
            print(f"  {i}/{len(todo)} 声明 {len(found)} 拒绝 {len(refused)}", flush=True)

    before = len(found)
    found = _dedupe_decls(found)
    print(f"\n抽到合格声明 {before} 条（去重后 {len(found)}）；被拒 {len(refused)} 条；调用失败 {len(errors)} 条")
    for d in found[:15]:
        print(f"  ✓ {d['object']}.{d['attribute']} = {d['value']} [{d['speech_act']}] {d['effective_time']} ({d['memory_id'][:10]})")
    for r in refused[:10]:
        print(f"  ✗ {r['decl']} → {r['reason']}")

    if found:
        conn = get_conn()
        try:
            res = D.insert_declarations(found, dry_run=not args.apply, conn=conn)
            print("落表:", json.dumps(res, ensure_ascii=False))
            if args.apply:
                edges = D.build_edges(dry_run=False, conn=conn)
                print("建边:", json.dumps({k: v for k, v in edges.items() if k != "sample"}, ensure_ascii=False))
                print("存量旧边隔离:", json.dumps(D.mark_legacy_unverified(conn), ensure_ascii=False))
                print("现状:", json.dumps(D.stats(conn), ensure_ascii=False))
        finally:
            conn.close()
    else:
        print("（没有合格声明；不落表）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
