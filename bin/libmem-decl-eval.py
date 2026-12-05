# -*- coding: utf-8 -*-
"""声明抽取/校验的只读评估器（沙箱实验台用；P1/P2 共用口径）。

读原始声明批次（默认 178 条基线批次），用当前 `state_declarations` 的规则跑一遍：
  validate（含 allow_provisional）+ grounded，统计通过数、拒绝原因分布、样例。
可选 `--speech-fallback`：对 narrate/hypothesize 做「证据句有明确变更标记就升级」的机械兜底，
用来评估 P2 的收益（不写库）。

用法：
    python bin/libmem-decl-eval.py                 # 基线规则
    python bin/libmem-decl-eval.py --speech-fallback
    python bin/libmem-decl-eval.py --dir <批次目录> --pattern 'dyn-*.jsonl'
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(PLUGIN_ROOT, "v2"))
CLOUD = os.path.abspath(os.path.join(PLUGIN_ROOT, "..", "scratch", "libmem-wp", "decl-cloud"))

_MUTATE_HINTS = ("改成", "改为", "换回", "换成", "推翻", "不再用", "停用", "启用",
                 "调整为", "更新为", "替换为", "改回", "调到", "调为", "降为", "升为",
                 "变成", "统一为", "结论", "决定", "最终定")


def cold_texts(date: str) -> dict:
    path = os.path.join(PLUGIN_ROOT, "v2", "data", "cold_vault", f"{date}.jsonl")
    out = {}
    if not os.path.isfile(path):
        return out
    for line in open(path, encoding="utf-8", errors="replace"):
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except Exception:                                    # noqa: BLE001
            continue
        rid = str(rec.get("id") or "")
        if rid:
            out[rid] = (rec.get("user") or "") + "\n" + (rec.get("assistant") or "")
    return out


def load(dir_path: str, pattern: str) -> list[dict]:
    rows = []
    for f in sorted(glob.glob(os.path.join(dir_path, pattern))):
        date = os.path.basename(f)
        for pre in ("batch-", "dyn-"):
            if date.startswith(pre):
                date = date[len(pre):]
                break
        date = date[: -len(".jsonl")]
        for line in open(f, encoding="utf-8-sig"):
            line = line.strip()
            if line:
                try:
                    d = json.loads(line)
                except Exception:                            # noqa: BLE001
                    continue
                d.setdefault("date", date)
                rows.append(d)
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=CLOUD)
    ap.add_argument("--pattern", default="batch-*.jsonl")
    ap.add_argument("--speech-fallback", action="store_true")
    ap.add_argument("--show", type=int, default=10)
    args = ap.parse_args()

    from services.B8_catalog import state_declarations as D
    rows = load(args.dir, args.pattern)
    cache = {}
    passed = []
    refused = []
    for d in rows:
        date = str(d.get("date") or "")
        body = cache.setdefault(date, cold_texts(date)).get(str(d.get("record_id") or ""), "")
        decl = {"memory_id": "x", "object": d.get("object"), "attribute": d.get("attribute"),
                "value": d.get("value"), "speech_act": d.get("speech_act")}
        if args.speech_fallback and str(decl["speech_act"]) not in ("declare", "mutate"):
            if body and any(h in body for h in _MUTATE_HINTS):
                decl["speech_act"] = "mutate"
        ok, why = D.validate(decl, allow_provisional=True)
        if ok and not D.grounded(decl, [body]):
            ok, why = False, "原文不接地"
        if ok:
            passed.append(decl)
        else:
            refused.append((decl, why))
    print(f"总 {len(rows)}；通过 {len(passed)}（{len(passed)/max(1,len(rows)):.1%}）；拒绝 {len(refused)}")
    reasons = {}
    for _, why in refused:
        key = why.split("：")[0].split(" ")[0]
        reasons[key] = reasons.get(key, 0) + 1
    for r, n in sorted(reasons.items(), key=lambda x: -x[1]):
        print(f"  {r}: {n}")
    if passed:
        print("\n通过样例:")
        for d in passed[: args.show]:
            print("  ", d.get("object"), d.get("attribute"), "=", d.get("value"), "[", d.get("speech_act"), "]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
