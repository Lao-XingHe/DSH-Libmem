# -*- coding: utf-8 -*-
"""动态候选 schema（业界调研建议 B）：给某天的云端抽取生成「当前相关对象」短名单。

做法（零模型、可复现）：读当天冷库原文，统计受控词表里每个 canonical/alias 的出现次数，
按次数取前 N（默认 15）；再补当天「最近出现」的 5 个，去重。
输出 JSON：{date, candidates:[{canonical, hits, aliases_hit}], other_objects_allowed: true}

用途：把这份短名单塞进云端抽取 prompt（「优先用这些对象；不在名单的具体名词也可，标 new」），
降低长尾对象漏抽/乱写，同时不把词表当闸门。

用法：python bin/libmem-decl-candidates.py --date 2026-12-04 [--top 15] [--json]
"""
from __future__ import annotations

import argparse
import json
import os
import sys

#: 不作为状态对象的泛化词（与 state_declarations 的 provisional 门槛保持一致思路）
_GENERIC_OBJ = {"模型", "记忆", "摘要", "检索", "索引", "标签", "内容", "数据", "信息", "系统",
                "配置", "方案", "项目", "功能", "问题", "状态", "结果", "过程", "文本", "任务",
                "工具", "文件", "代码", "文档", "提示", "回答", "问题", "用户", "助手"}
_TOOLISH = {"AI", "llm", "python", "markdown", "json", "git", "github", "github.com", "token",
            "DSH", "SillyTavern", "9B", "4B", "35B"}

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(PLUGIN_ROOT, "v2"))


def day_text(date: str) -> str:
    path = os.path.join(PLUGIN_ROOT, "v2", "data", "cold_vault", f"{date}.jsonl")
    if not os.path.isfile(path):
        return ""
    parts = []
    for line in open(path, encoding="utf-8", errors="replace"):
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except Exception:                                    # noqa: BLE001
            continue
        parts.append((rec.get("user") or "") + "\n" + (rec.get("assistant") or ""))
    return "\n".join(parts)


def candidates_for(date: str, top: int = 15, recent: int = 5) -> dict:
    from services.B8_catalog import authority as A
    text = day_text(date)
    if not text:
        return {"date": date, "candidates": [], "error": "冷库没有这一天"}
    scored = []
    for rec in A.records():
        canon = rec.get("canonical") or ""
        if not canon:
            continue
        names = [canon] + list(rec.get("aliases") or [])
        if canon in _GENERIC_OBJ or canon in _TOOLISH or len(canon) < 3:
            continue
        hits = sum(text.count(n) for n in names if n)
        if hits:
            scored.append({"canonical": canon, "hits": hits,
                           "aliases_hit": [n for n in names if n != canon and text.count(n)]})
    scored.sort(key=lambda x: -x["hits"])
    picked = scored[:top]
    # 最近出现：按最后出现位置补 recent 个
    tail = sorted(scored, key=lambda x: -text.rfind(x["canonical"]))[:recent]
    seen = {x["canonical"] for x in picked}
    for t in tail:
        if t["canonical"] not in seen:
            picked.append(t)
            seen.add(t["canonical"])
    return {"date": date, "candidates": picked, "records_scanned": len(scored),
            "other_objects_allowed": True}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True)
    ap.add_argument("--top", type=int, default=15)
    ap.add_argument("--recent", type=int, default=5)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--save", help="写到文件（JSON）")
    args = ap.parse_args()
    res = candidates_for(args.date, args.top, args.recent)
    if args.save:
        os.makedirs(os.path.dirname(os.path.abspath(args.save)), exist_ok=True)
        json.dump(res, open(args.save, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print("已写:", args.save)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        print(f"{args.date} 候选对象（{len(res['candidates'])} 个，命中 {res.get('records_scanned', 0)} 个词表词）:")
        for c in res["candidates"]:
            aliases = ("｜别名:" + "/".join(c["aliases_hit"])) if c["aliases_hit"] else ""
            print(f"  - {c['canonical']}（{c['hits']} 次）{aliases}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
