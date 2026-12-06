# -*- coding: utf-8 -*-
"""生成「外部判官」题目包：15 条，自包含、一问一答、不带答案。

输出：
- scratch/libmem-wp/external-judge/题目.jsonl（每题一行：id / 原文一句 / 机器说法）
- scratch/libmem-wp/external-judge/答案模板.jsonl
- docs/reports/外部判官-题目-20261206.md（人读说明 + 题目 + 输出格式）
"""
from __future__ import annotations

import glob
import json
import os
import random
import sys

ROOT = r"D:\Deepseek Harness\dsh-libmem"
sys.path.insert(0, os.path.join(ROOT, "v2"))
sys.stdout.reconfigure(encoding="utf-8")

CLOUD = os.path.join(ROOT, "..", "scratch", "libmem-wp", "decl-cloud")
OUTDIR = os.path.join(ROOT, "..", "scratch", "libmem-wp", "external-judge")
GOLD = os.path.join(ROOT, "..", "scratch", "libmem-wp", "decl-human", "gold-v1.json")
DOC = os.path.join(ROOT, "docs", "reports", "外部判官-题目-20261206.md")
N = 15


def cold_texts(date: str) -> dict:
    path = os.path.join(ROOT, "v2", "data", "cold_vault", f"{date}.jsonl")
    out = {}
    if not os.path.isfile(path):
        return out
    for line in open(path, encoding="utf-8", errors="replace"):
        line = line.strip()
        if line:
            try:
                rec = json.loads(line)
            except Exception:                                # noqa: BLE001
                continue
            if rec.get("id"):
                out[str(rec["id"])] = (rec.get("user") or "") + "\n" + (rec.get("assistant") or "")
    return out


def main() -> int:
    from services.B8_catalog import state_declarations as D
    gold_ids = set()
    if os.path.isfile(GOLD):
        gold = json.load(open(GOLD, encoding="utf-8"))
        gold_ids = {str(it.get("record_id")) for it in gold.get("items", [])}
    rows = []
    for f in sorted(glob.glob(os.path.join(CLOUD, "batch-*.jsonl"))):
        date = os.path.basename(f)[len("batch-"):-len(".jsonl")]
        texts = cold_texts(date)
        for line in open(f, encoding="utf-8-sig"):
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except Exception:                                # noqa: BLE001
                continue
            d.setdefault("date", date)
            if str(d.get("record_id")) in gold_ids:
                continue
            body = texts.get(str(d.get("record_id") or ""), "")
            decl = {"memory_id": "x", "object": d.get("object"), "attribute": d.get("attribute"),
                    "value": d.get("value"), "speech_act": d.get("speech_act")}
            ok, _ = D.validate(decl, allow_provisional=True)
            if not ok or not D.grounded(decl, [body]):
                continue
            quote = str(d.get("evidence_quote") or "").strip()
            if not quote or len(quote) > 220:
                continue
            rows.append(dict(d, _body=body, quote=quote))
    # 去重（同对象+属性+值）
    seen, uniq = set(), []
    for r in rows:
        key = (r.get("object"), r.get("attribute"), r.get("value"))
        if key in seen:
            continue
        seen.add(key)
        uniq.append(r)
    random.Random(20261206).shuffle(uniq)
    picked = uniq[:N]
    items = []
    for i, d in enumerate(picked, 1):
        items.append({"id": f"E{i:02d}", "quote": d["quote"],
                      "claim": f"{d.get('object')} · {d.get('attribute')} = {d.get('value')}"})
    os.makedirs(OUTDIR, exist_ok=True)
    with open(os.path.join(OUTDIR, "题目.jsonl"), "w", encoding="utf-8", newline="\n") as fh:
        for it in items:
            fh.write(json.dumps(it, ensure_ascii=False) + "\n")
    with open(os.path.join(OUTDIR, "答案模板.jsonl"), "w", encoding="utf-8", newline="\n") as fh:
        for it in items:
            fh.write(json.dumps({"id": it["id"], "verdict": "", "reason": ""}, ensure_ascii=False) + "\n")

    lines = ["# 外部判官题目（2026-12-06）", "",
             "> 用途：让另一个大模型独立判断「机器抽的状态声明，原文有没有明确支持」。",
             "> 判官只需读本文，不要读项目对话历史；不要猜，拿不准判「看不懂」。", "",
             "## 你要做什么", "",
             "下面 15 题，每题给两样东西：",
             "- **原文一句**：从对话里逐字摘出来的一句；",
             "- **机器说法**：机器从这段对话里抽出来的状态声明（对象 · 属性 = 值）。", "",
             "你只判一件事：**原文这一句，能不能明确支持机器这个说法？**", "",
             "三个选项：",
             "- **能支持**：原文这句里能直接看到这个对象（或它的具体名字）和这个值，不用脑补；",
             "- **不能支持**：原文没提这个对象、值不一样、只是提到别的东西、只是计划/历史/估算，或者需要你猜；",
             "- **看不懂**：句子本身读不懂，或你拿不准。", "",
             "注意：不是判机器说法「对不对」，是判「原文这句够不够支持它」。不要用常识补全，不要跨句推断。", "",
             "## 两个例子", "",
             "例 1：原文「最终结论是不换，保留 bge-reranker-v2-m3」；机器「重排模型 · 选型 = bge-reranker-v2-m3」→ **能支持**。",
             "", "例 2：原文「bge-m3 模型卡（MIT 许可）」；机器「许可证 · 许可 = MIT」→ **不能支持**（原文说的是 bge-m3 这个模型的许可，不是项目许可证）。", "",
             "## 题目", ""]
    for it in items:
        lines += [f"### {it['id']}", "", f"- 原文一句：{it['quote']}", f"- 机器说法：{it['claim']}", ""]
    lines += ["## 输出格式", "",
              "只输出 JSONL（每题一行，不要别的话）：", "",
              "```json", '{"id":"E01","verdict":"能支持|不能支持|看不懂","reason":"不超过20字"}', "```", "",
              "15 行，id 从 E01 到 E15；verdict 只能是那三个词之一；reason 写一句理由即可。", ""]
    open(DOC, "w", encoding="utf-8", newline="\n").write("\n".join(lines))
    print(f"已生成 {len(items)} 题：")
    print("  ", os.path.join(OUTDIR, "题目.jsonl"))
    print("  ", os.path.join(OUTDIR, "答案模板.jsonl"))
    print("  ", DOC)
    for it in items[:5]:
        print(f"  {it['id']} {it['claim']} | {it['quote'][:50]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
