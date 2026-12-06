# -*- coding: utf-8 -*-
"""生成外部判官验证集 v2（全新 15 条，排除金标 30 + 已用外部 15）。"""
import glob
import json
import os
import random
import sys

ROOT = r"D:\Deepseek Harness\dsh-libmem"
sys.path.insert(0, os.path.join(ROOT, "v2"))
sys.stdout.reconfigure(encoding="utf-8")
from services.B8_catalog import state_declarations as D  # noqa: E402

CLOUD = os.path.join(ROOT, "..", "scratch", "libmem-wp", "decl-cloud")
EXT = os.path.join(ROOT, "..", "scratch", "libmem-wp", "external-judge")
GOLD = os.path.join(ROOT, "..", "scratch", "libmem-wp", "decl-human", "gold-v1.json")
DOC = os.path.join(ROOT, "docs", "reports", "外部判官-验证集-v2-20261206.md")


def cold(date):
    p = os.path.join(ROOT, "v2", "data", "cold_vault", f"{date}.jsonl")
    out = {}
    if os.path.isfile(p):
        for line in open(p, encoding="utf-8", errors="replace"):
            line = line.strip()
            if line:
                try:
                    r = json.loads(line)
                except Exception:                            # noqa: BLE001
                    continue
                out[str(r.get("id"))] = (r.get("user") or "") + "\n" + (r.get("assistant") or "")
    return out


def main() -> int:
    used = set()
    if os.path.isfile(GOLD):
        for it in json.load(open(GOLD, encoding="utf-8")).get("items", []):
            used.add(str(it.get("record_id")))
    for f in ("题目.jsonl",):
        p = os.path.join(EXT, f)
        if os.path.isfile(p):
            for line in open(p, encoding="utf-8"):
                line = line.strip()
                if line:
                    d = json.loads(line)
                    used.add(str(d.get("record_id") or d.get("id")))
    rows = []
    for f in sorted(glob.glob(os.path.join(CLOUD, "batch-*.jsonl"))):
        date = os.path.basename(f)[len("batch-"):-len(".jsonl")]
        texts = cold(date)
        for line in open(f, encoding="utf-8-sig"):
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except Exception:                                # noqa: BLE001
                continue
            if str(d.get("record_id")) in used:
                continue
            body = texts.get(str(d.get("record_id") or ""), "")
            decl = {"memory_id": "x", "object": d.get("object"), "attribute": d.get("attribute"),
                    "value": d.get("value"), "speech_act": d.get("speech_act")}
            ok, _ = D.validate(decl, allow_provisional=True)
            if not ok or not D.grounded(decl, [body]):
                continue
            q = str(d.get("evidence_quote") or "").strip()
            if q and len(q) <= 220:
                rows.append(dict(d, quote=q))
    seen, uniq = set(), []
    for r in rows:
        key = (r.get("object"), r.get("attribute"), r.get("value"))
        if key not in seen:
            seen.add(key)
            uniq.append(r)
    random.Random(20261207).shuffle(uniq)
    picked = uniq[:15]
    items = [{"id": f"F{i:02d}", "quote": d["quote"],
              "claim": f"{d.get('object')} · {d.get('attribute')} = {d.get('value')}"}
             for i, d in enumerate(picked, 1)]
    with open(os.path.join(EXT, "题目-v2.jsonl"), "w", encoding="utf-8", newline="\n") as fh:
        for it in items:
            fh.write(json.dumps(it, ensure_ascii=False) + "\n")
    with open(os.path.join(EXT, "答案模板-v2.jsonl"), "w", encoding="utf-8", newline="\n") as fh:
        for it in items:
            fh.write(json.dumps({"id": it["id"], "verdict": "", "reason": ""}, ensure_ascii=False) + "\n")
    lines = ["# 外部判官验证集 v2（2026-12-06）", "",
             "> 用途：验证机器判据 v6 是否在**没见过的样本**上也成立。",
             "> 判官只读本文，不要读项目对话；不要猜，拿不准判「看不懂」。", "",
             "## 你要做什么", "",
             "每题两样：**原文一句** 和 **机器说法**。只判：**原文这句能不能明确支持机器说法？**", "",
             "- **能支持**：原文能直接看到这个对象（或具体名字）和这个值，不用脑补；",
             "- **不能支持**：没提对象、值不同、只是计划/历史/估算、或需要猜；",
             "- **看不懂**：读不懂或拿不准。", "",
             "不是判机器说法对不对，是判原文这句够不够支持它。", "",
             "## 题目", ""]
    for it in items:
        lines += [f"### {it['id']}", "", f"- 原文一句：{it['quote']}", f"- 机器说法：{it['claim']}", ""]
    lines += ["## 输出格式", "", "只输出 JSONL，15 行：", "",
              "```json", '{"id":"F01","verdict":"能支持|不能支持|看不懂","reason":"不超过20字"}', "```", ""]
    open(DOC, "w", encoding="utf-8", newline="\n").write("\n".join(lines))
    print(f"已生成 {len(items)} 题：{DOC}")
    print("  ", os.path.join(EXT, "题目-v2.jsonl"))
    for it in items[:5]:
        print("  ", it["id"], it["claim"], "|", it["quote"][:40])
    return 0


if __name__ == "__main__":
    sys.exit(main())
