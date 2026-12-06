# -*- coding: utf-8 -*-
"""把金标 v1 反推的机器规则 v5 应用到全部 178 条声明，看通过数（不写库）。"""
from __future__ import annotations

import glob
import json
import os
import sys

ROOT = r"D:\Deepseek Harness\dsh-libmem"
sys.path.insert(0, os.path.join(ROOT, "v2"))
sys.path.insert(0, os.path.join(ROOT, "bin"))
sys.stdout.reconfigure(encoding="utf-8")

import importlib.util  # noqa: E402

spec = importlib.util.spec_from_file_location("mj", os.path.join(ROOT, "bin", "libmem-decl-machine-judge-v5.py"))
mj = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mj)

CLOUD = os.path.join(ROOT, "..", "scratch", "libmem-wp", "decl-cloud")


def main() -> int:
    from services.B8_catalog import state_declarations as D
    rows = []
    for f in sorted(glob.glob(os.path.join(CLOUD, "batch-*.jsonl"))):
        date = os.path.basename(f)[len("batch-"):-len(".jsonl")]
        for line in open(f, encoding="utf-8-sig"):
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except Exception:                                # noqa: BLE001
                continue
            d.setdefault("date", date)
            decl = {"memory_id": "x", "object": d.get("object"), "attribute": d.get("attribute"),
                    "value": d.get("value"), "speech_act": d.get("speech_act")}
            ok, _ = D.validate(decl, allow_provisional=True)
            if not ok:
                continue
            item = {"object": d.get("object"), "attribute": d.get("attribute"),
                    "value": d.get("value"), "quote": d.get("evidence_quote") or ""}
            machine, why = mj.judge(item)
            rows.append((item, machine, why))
    accepted = [r for r in rows if r[1] == "能支持"]
    print(f"schema 合格 {len(rows)} 条；机器 v5 接受 {len(accepted)} 条（{len(accepted)/max(1,len(rows)):.1%}）")
    reasons = {}
    for _, m, why in rows:
        if m != "能支持":
            key = why.split("（")[0]
            reasons[key] = reasons.get(key, 0) + 1
    for k, v in sorted(reasons.items(), key=lambda x: -x[1]):
        print(f"  拒绝原因 {k}: {v}")
    print("\n接受样例:")
    for it, _, _ in accepted[:15]:
        print(f"  {it['object']}.{it['attribute']}={it['value']} | {it['quote'][:60]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
