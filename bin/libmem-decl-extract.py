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

PROMPT = """你是记忆系统的「状态声明抽取器」。输入是一轮真实对话（用户 + 助手全文）。
任务：只抽取**显式状态声明或状态变更**，输出 JSON 对象（不要解释、不要代码块）。

输出格式：
{"declarations":[{"object":"…","attribute":"…","value":"…","speech_act":"…","effective_time":"YYYY-MM-DD"}]}

规则（必须遵守）：
1) object：具体东西（例：重排模型 / 记忆插件 / 守护进程 / 许可证 / 提示词策略）。不要抽泛化主题。
2) attribute：只能从这 10 个里选：版本、数量、路径、开关、选型、阈值、调度、名称、状态、许可。
3) value：原文**明确写出**的取值（如 bge-reranker-v2-m3 / v1.4 / 每 3 小时 / MIT / 50 题）。不要概括。
4) speech_act 五选一：
   - declare：明确说「现在是什么值」（例：重排模型用 bge-reranker-v2-m3）
   - mutate：明确说「从 A 改成 B / 改为 / 换回 / 推翻 / 不再用」（例：从 Qwen3 改为 bge）
   - narrate：只是叙述发生了什么事件（例：跑了 1.3 冒烟测试、16:00 开会）
   - hypothesize：假设/如果（例：需要的话可以换成 Kimi K3）
   - procedure：操作流程说明（例：回滚就是把开关改回关）
5) 抽不出就输出 {"declarations":[]}；**不许编造**；最多 5 条。
6) **只是提到/引用/对比某个值不算声明**（例：聊天里出现「1.4.4 页面」「配置键 write.empty_guard」——
   这不是在说「现在是什么值」）。只有出现「现在/当前/已经/从 A 改成 B/改为/换回/推翻」这类
   明确的现状断言，才算 declare/mutate。
7) value 只写**取值本身**，不要写配置键名、命令、文件名（除非 attribute=路径）。
8) 示例：
   用户：「重排模型现在用 bge-reranker-v2-m3」→ declare 重排模型.选型 = bge-reranker-v2-m3
   用户：「把守护进程从 30 秒改为每 3 小时」→ mutate 守护进程.调度 = 每 3 小时
   助手：「页面是用 1.4.4 版本做的」→ 不算（只是提到）→ []
   助手：「如果你需要，可以换成 Kimi K3」→ hypothesize，不落表

对话原文：
【用户】{user}
【助手】{assistant}
"""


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
            decls = data.get("declarations") or []
        except Exception as error:                           # noqa: BLE001
            errors.append({"memory_id": e["memory_id"], "error": f"{type(error).__name__}: {error}"})
            continue
        for d in decls if isinstance(decls, list) else []:
            if not isinstance(d, dict):
                continue
            decl = dict(d)
            decl.update({"memory_id": e["memory_id"], "content_path": e["content_path"],
                         "char_start": e["char_start"], "char_end": e["char_end"],
                         "source_turn": e["source_turn"],
                         # ★ 不信模型编的日期：生效时间一律用冷库这条的日期
                         "effective_time": e["date"]})
            ok, why = D.validate(decl)
            if ok and not D.grounded(decl, [e["user"], e["assistant"]]):
                ok, why = False, "原文不接地（没有一句同时出现 对象+值+状态标记）"
            if ok:
                found.append(decl)
            else:
                refused.append({"memory_id": e["memory_id"][:12], "decl": d, "reason": why})
        if i % 10 == 0:
            print(f"  {i}/{len(todo)} 声明 {len(found)} 拒绝 {len(refused)}", flush=True)

    print(f"\n抽到合格声明 {len(found)} 条；被拒 {len(refused)} 条；调用失败 {len(errors)} 条")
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
