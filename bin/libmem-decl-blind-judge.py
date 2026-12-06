# -*- coding: utf-8 -*-
"""独立模型盲复核：用本地 llama-server（9B，失败回退 4B）判声明真假。

目的：修交付书 #11「防自证」——云端抽取+云端自判，需要一个不同模型族的独立判断。
输入：沙箱当前通过集（batch-*.jsonl + validate/grounded），固定种子抽 15 条。
输出：逐条真/边界/假 + precision 区间；JSON 落 scratch。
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
sys.path.insert(0, os.path.join(ROOT, "bin"))

CLOUD = os.path.join(ROOT, "..", "scratch", "libmem-wp", "decl-cloud")
OUT = os.path.join(ROOT, "..", "scratch", "libmem-wp", "decl-audit", "blind-judge.json")
SERVER = "http://127.0.0.1:8089/v1/chat/completions"
MODEL = "Qwen3.5-9B-Q4_K_M"
FALLBACK = "Qwen3.5-4B-Q4_K_M"


def call_llm(prompt: str) -> str:
    import urllib.request
    for model in (MODEL, FALLBACK):
        body = json.dumps({"model": model, "messages": [{"role": "user", "content": prompt}],
                           "max_tokens": 120, "temperature": 0,
                           "chat_template_kwargs": {"enable_thinking": False}}).encode()
        req = urllib.request.Request(SERVER, data=body,
                                     headers={"Content-Type": "application/json"})
        try:
            r = json.loads(urllib.request.urlopen(req, timeout=180).read().decode())
            return r["choices"][0]["message"].get("content") or ""
        except Exception as error:                            # noqa: BLE001
            print(f"  [{model}] 失败: {type(error).__name__}", file=sys.stderr)
    return ""


def load_cold(date: str) -> dict:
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
            body = load_cold(date).get(str(d.get("record_id") or ""), "")
            decl = {"memory_id": "x", "object": d.get("object"), "attribute": d.get("attribute"),
                    "value": d.get("value"), "speech_act": d.get("speech_act")}
            ok, _ = D.validate(decl, allow_provisional=True)
            if ok and D.grounded(decl, [body]):
                rows.append(dict(d, _body=body))
    print(f"沙箱通过集 {len(rows)} 条；抽 15 条（seed=20261206）")
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=15)
    ap.add_argument("--seed", type=int, default=20261206)
    cli = ap.parse_args()
    random.Random(cli.seed).shuffle(rows)
    picked = rows[: cli.n]
    results = []
    for i, d in enumerate(picked, 1):
        prompt = (
            "你是独立的记忆审校员。只判断一条声明是否被原文显式支持，不要脑补。\n"
            f"声明：{d.get('object')}.{d.get('attribute')} = {d.get('value')}\n"
            f"原文：{(d.get('_body') or '')[:1200]}\n\n"
            "问题：原文有没有**显式说出**这个对象.属性=这个值？\n"
            "只回答三选一：真 / 边界 / 假，然后一句理由（≤20 字）。"
        )
        answer = call_llm(prompt).strip()
        label = "边界" if "边界" in answer else ("假" if "假" in answer else ("真" if "真" in answer else "?"))
        results.append({"object": d.get("object"), "attribute": d.get("attribute"),
                        "value": d.get("value"), "date": d.get("date"),
                        "record_id": d.get("record_id"), "label": label, "raw": answer[:120]})
        print(f"  {i:02d} {d.get('object')}.{d.get('attribute')}={d.get('value')} → {label}")
    real = sum(1 for r in results if r["label"] == "真")
    bound = sum(1 for r in results if r["label"] == "边界")
    fake = sum(1 for r in results if r["label"] == "假")
    import math
    n = real + fake
    p = real / n if n else 0
    z = 1.96
    d = 1 + z * z / n if n else 1
    lo = (p + z * z / (2 * n) - z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / 1) / d if n else 0
    hi = (p + z * z / (2 * n) + z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / 1) / d if n else 1
    out = {"sample": len(picked), "real": real, "boundary": bound, "fake": fake,
           "precision": p, "wilson95": [round(lo, 3), round(hi, 3)], "results": results}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump(out, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"\n独立模型盲复核：真 {real} / 边界 {bound} / 假 {fake}；precision {p:.1%} "
          f"Wilson [{lo:.1%}, {hi:.1%}]")
    print("JSON:", OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
