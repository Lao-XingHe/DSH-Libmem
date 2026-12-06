# -*- coding: utf-8 -*-
"""生成 30 条正式人工判题页（v3）：加四类机械过滤。

过滤：
  1) 估算/派生值：引文含 估算/≈/约/推算/大概/合并估算 → 不出题；
  2) 近义改写：状态/名称/选型/许可/版本/路径/阈值/调度 的 value 必须逐字出现在引文里（去掉 ** 后）；
  3) 任务/规则状态：对象是流程/规则/任务名 → 不出题；
  4) 计划句：下一步/计划/准备/将要/待/建议 → 不出题。
另外保留：缺主语/缺范围的泛称不出题（v2 已有）。
"""
from __future__ import annotations

import glob
import json
import os
import random
import re
import sys

ROOT = r"D:\Deepseek Harness\dsh-libmem"
sys.path.insert(0, os.path.join(ROOT, "v2"))
sys.stdout.reconfigure(encoding="utf-8")

CLOUD = os.path.join(ROOT, "..", "scratch", "libmem-wp", "decl-cloud")
OUT = os.path.join(ROOT, "..", "scratch", "libmem-wp", "decl-human", "判断页-30条-v3.html")
N = 30

PROCESS_OBJECTS = ("交付闸门", "沿革抽取", "验收指标", "工作区规矩", "评估红线", "引擎版本记录",
                   "补漏", "排查", "分析", "评估", "测试", "验收", "计划", "任务", "流程", "文档更新")
ESTIMATE_WORDS = ("估算", "≈", "约等于", "大概", "推算", "合并估算", "估计")
PLAN_WORDS = ("下一步", "计划", "准备", "将要", "待办", "建议", "接下来")
GENERIC_NEED_OWNER = ("许可证", "版本号", "向量源", "默认条数", "工具数量", "交付条数")
VALUE_EXACT_ATTRS = ("状态", "名称", "选型", "许可", "版本", "路径", "阈值", "调度")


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


def norm(s: str) -> str:
    return re.sub(r"[\s*`]", "", str(s or "")).lower()


def collect() -> list[dict]:
    from services.B8_catalog import state_declarations as D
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
            body = texts.get(str(d.get("record_id") or ""), "")
            decl = {"memory_id": "x", "object": d.get("object"), "attribute": d.get("attribute"),
                    "value": d.get("value"), "speech_act": d.get("speech_act")}
            ok, _ = D.validate(decl, allow_provisional=True)
            if not (ok and D.grounded(decl, [body])):
                continue
            obj = str(d.get("object") or "")
            quote = str(d.get("evidence_quote") or "")
            value = str(d.get("value") or "")
            owner = str(d.get("owner_raw") or "").strip()
            if any(w in obj for w in PROCESS_OBJECTS):
                continue
            if any(w in quote for w in ESTIMATE_WORDS):
                continue
            if any(w in quote for w in PLAN_WORDS):
                continue
            if any(w in quote for w in ("测试端", "实验台", "临时", "历史", "那天", "回顾", "汇总")):
                continue
            if obj in GENERIC_NEED_OWNER and not owner:
                continue
            if str(d.get("attribute")) in VALUE_EXACT_ATTRS and norm(value) not in norm(quote):
                continue
            d["_body"] = body
            rows.append(d)
    return rows


def build() -> list[dict]:
    rows = collect()
    # 去重：同对象+属性+值只留一条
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
        items.append({"seq": i, "object": d.get("object"), "attribute": d.get("attribute"),
                      "value": d.get("value"), "quote": (d.get("evidence_quote") or "").strip()[:160],
                      "date": d.get("date"), "record_id": d.get("record_id")})
    return items


def main() -> int:
    items = build()
    print(f"严格过滤后可用 {len(items)} 条（目标 {N}）")
    meta = {"title": "人工判断 · 30 条声明（正式）", "version": "v3",
            "question": "② 原文一句能不能支持 ① 机器的说法"}
    template_path = os.path.join(ROOT, "bin", "libmem-decl-human-page.py")
    src = open(template_path, encoding="utf-8").read()
    tmpl_start = src.index('TEMPLATE = r"""')
    tmpl_end = src.index('"""', src.index('</html>'))
    template = src[tmpl_start + len('TEMPLATE = r"""'):tmpl_end]
    html = template.replace("__DATA__", json.dumps({"meta": meta, "items": items}, ensure_ascii=False))
    html = html.replace("帮你判 15 条：原文有没有明确说这个值", "帮你判 30 条：原文能不能支持机器的说法")
    html = html.replace("人工判断 · 15 条", "人工判断 · 30 条")
    html = html.replace("开始（15 条）", "开始（30 条）")
    html = html.replace("0/15", "0/30")
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    open(OUT, "w", encoding="utf-8", newline="\n").write(html)
    print("已生成:", OUT)
    for it in items[:8]:
        print(f"  {it['seq']:02d} {it['object']}.{it['attribute']}={it['value']} | {it['quote'][:60]}")
    return 0 if len(items) >= N else 2


if __name__ == "__main__":
    sys.exit(main())
