# -*- coding: utf-8 -*-
"""实验台对照：动态候选 schema（有短名单）vs 基线（无短名单）。

对比两批云端声明文件：
  基线 batch-<date>.jsonl（之前跑的）
  试点 dyn-<date>.jsonl（带候选对象短名单）
指标（零模型）：
  - 声明条数（declare+mutate）与总条数
  - 对象命中受控词表比例
  - 对象不在词表但像具体名词（provisional 可收）比例
  - 纯乱写对象比例（既不在词表也不像名词）
  - object_new=true 数量（试点特有）
用法：python bin/libmem-decl-dyn-compare.py --dates 2026-11-06 2026-12-04
"""
from __future__ import annotations

import argparse
import json
import os
import sys

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(PLUGIN_ROOT, "v2"))
CLOUD = os.path.abspath(os.path.join(PLUGIN_ROOT, "..", "scratch", "libmem-wp", "decl-cloud"))


def load(path: str) -> list[dict]:
    out = []
    if not os.path.isfile(path):
        return out
    for line in open(path, encoding="utf-8-sig"):
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except Exception:                                # noqa: BLE001
                pass
    return out


def metrics(rows: list[dict]) -> dict:
    from services.B8_catalog import state_declarations as D
    decls = [r for r in rows if str(r.get("speech_act")) in ("declare", "mutate")]
    vocab_hit = provisional = junk = 0
    unknown = []
    for r in decls:
        obj = str(r.get("object") or "")
        if D._object_canonical(obj):
            vocab_hit += 1
        elif D.plausible_object(obj):
            provisional += 1
            unknown.append(obj)
        else:
            junk += 1
            unknown.append(obj)
    return {"total": len(rows), "decls": len(decls), "vocab_hit": vocab_hit,
            "provisional": provisional, "junk": junk,
            "vocab_rate": round(vocab_hit / len(decls), 3) if decls else 0,
            "provisional_rate": round(provisional / len(decls), 3) if decls else 0,
            "unknown": unknown}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dates", nargs="+", required=True)
    args = ap.parse_args()
    print(f"{'日期':<12}{'批次':<8}{'总数':>5}{'声明':>5}{'词表命中':>8}{'长尾可收':>8}{'乱写':>5}")
    for date in args.dates:
        for kind, name in (("基线", f"batch-{date}.jsonl"), ("动态候选", f"dyn-{date}.jsonl")):
            rows = load(os.path.join(CLOUD, name))
            if not rows:
                print(f"{date:<12}{kind:<8}  （无文件）")
                continue
            m = metrics(rows)
            print(f"{date:<12}{kind:<8}{m['total']:>5}{m['decls']:>5}{m['vocab_hit']:>8}"
                  f"{m['provisional']:>8}{m['junk']:>5}")
    # 打印两批的未知对象，便于看差异
    for date in args.dates:
        base = metrics(load(os.path.join(CLOUD, f"batch-{date}.jsonl")))
        dyn = metrics(load(os.path.join(CLOUD, f"dyn-{date}.jsonl")))
        if dyn["decls"]:
            print(f"\n{date} 动态批次未知对象：", sorted(set(dyn["unknown"])))
            print(f"{date} 基线批次未知对象：", sorted(set(base["unknown"])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
