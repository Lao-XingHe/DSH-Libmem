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
先判断这句话在干什么（言语行为），再抽「对象.属性 = 值」。
只抽取**显式状态声明**，输出 JSON：{"declarations":[...]}，不要解释、不要代码块。

每条：{"object":"单个具体名词","attribute":"版本|数量|路径|开关|选型|阈值|调度|名称|状态|许可","value":"取值本身","speech_act":"declare|mutate|narrate|hypothesize|procedure","evidence_quote":"原文里逐字出现、含该值的一句话（≤60 字，不要改写）"}

五种言语行为（先判行为，拿不准就不抽）：
- declare：**现在就等于**这个值，没有改动动作（结论/决定/采用/定为/设为/现在是/当前是/已经是/默认是）。
- mutate：**值被改动或旧方案被推翻**（改成/改为/换回/换成/推翻/不再用/停用/启用/调整为/更新为/替换为/改回/调到/调为/降为/升为/变成/统一为；「不换、保留 bge」也是否掉旧方案 → mutate）。
- narrate：只是在**叙述发生了什么**（删文件、跑测试、汇报进度、事件播报），或**回顾/汇总/引述旧事**。
- hypothesize：**假设/建议/如果/可以/目标值**，不是已发生。
- procedure：**操作流程说明**（回滚该怎么做），不是当前值。

正例（应抽，照这个风格判）：
1. 用户问「换 Qwen3 吗」→ 助手：「结论：选 Qwen3-Reranker-0.6B」→ 重排模型.选型=Qwen3-Reranker-0.6B [declare]
2. 「许可证是 MIT」→ 许可证.许可=MIT [declare]
3. 「摘要：决定把 k 从 5 改成 3」→ 默认条数.数量=3 [mutate]
4. 「初步建议已被实测推翻，最终结论是不换、保留 bge-reranker-v2-m3」→ 重排模型.选型=bge-reranker-v2-m3 [mutate]
5. 「版本号我按交付书建议升到了 1.4.4」→ 版本号.版本=1.4.4 [mutate]

反例（不许当声明，按括号里的行为输出后会被丢弃）：
1. 「| 1 | 许可证从 PolyForm 改为 MIT | 2 条 |」「10-24 那天把许可证改成 MIT」「汇总：本周改了 3 处」→ 这是回顾/表格/汇总，不是当前状态 → [narrate]
2. 「如果你需要，我可以换成 Kimi K3」「降池 50→30 能省 ~55ms」→ 假设/收益，不是已经换 → [hypothesize]
3. 「回滚就是把开关改回关」→ 讲操作步骤，不是现在关着 → [procedure]

硬规则：
- **决策句必须算声明**：「结论：…」「决定…」「定了…」「采用…」→ declare 或 mutate，绝不标 narrate/hypothesize。
- 同一句里出现变更动词 → 标 mutate；出现「现在是/当前是/已经是/默认是」且无变更动词 → 标 declare。
- 总结/回顾/引述旧事（「那天/之前/汇总/回顾/总结」）、表格行（含 |）→ 不抽，输出空数组。
- object 只能是**一个具体名词**（重排模型 / 提示词策略 / 守护进程 / 向量源 / 检索池 / 许可证），
  **不许把属性拼进去**（反例：重排模型选型、去重默认开关），不要用泛化词，不要用英文标识符/文件名。
- value 只写取值（bge-reranker-v2-m3 / v1.4 / 每 3 小时 / MIT / 50 条）；**不许写 A → B 箭头表达式**、不许写句子。
- evidence_quote 必须从原文逐字复制，不许概括。
- 最多输出 3 条；宁可 0 条不要凑数。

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
