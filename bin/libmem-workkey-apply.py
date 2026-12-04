# -*- coding: utf-8 -*-
"""WP3.1 · 把「人工确认过的真换值边」写进 `succession_v2`（2026-12-04）

**它只做一件事**：读 `confirmed-edges.json` → 四条判据校验 → 写 `succession_v2`。
不碰 `succession`（旧边保留，只加不删）；不做抽取、不猜边（抽取见
`bin/libmem-workkey-extract.py`，候选见 `bin/libmem-workkey-edges.py`，人工确认见
`scratch/libmem-wp/workkey-review/沿革边复核-定稿.csv`）。

**默认干跑**：不加 `--apply` 只校验并打印，什么都不写。

用法：
    python bin/libmem-workkey-apply.py                 # 干跑
    python bin/libmem-workkey-apply.py --apply         # 写表
    python bin/libmem-workkey-apply.py --stats         # 只看表里已有多少
"""
from __future__ import annotations

import argparse
import json
import os
import sys

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(PLUGIN_ROOT, "v2"))

DEFAULT_EDGES = os.path.join(PLUGIN_ROOT, "..", "scratch", "libmem-wp",
                             "workkey-review", "confirmed-edges.json")


def main() -> int:
    ap = argparse.ArgumentParser(description="workkey v2 边写表（默认干跑）")
    ap.add_argument("--edges", default=os.path.abspath(DEFAULT_EDGES))
    ap.add_argument("--apply", action="store_true", help="真写库（默认只干跑）")
    ap.add_argument("--stats", action="store_true", help="只看 succession_v2 现状")
    args = ap.parse_args()

    from services.B8_catalog import workkey_v2 as W

    if args.stats:
        print(json.dumps(W.stats(), ensure_ascii=False, indent=1))
        return 0

    # 容错 BOM：Windows 侧工具（PowerShell Set-Content 等）常写出带 BOM 的 UTF-8，
    # 严格 utf-8 会直接报错（1.4.5 的 package.json 事故同源）。读入即剥。
    with open(args.edges, encoding="utf-8-sig") as fh:
        edges = json.load(fh)
    if isinstance(edges, dict):
        edges = edges.get("edges") or []
    print(f"读到 {len(edges)} 条人工确认边（{args.edges}）")
    for e in edges:
        print(f"  {e['memory_id'][:12]} → {e['superseded_by'][:12]} | "
              f"{e['object']}/{e['property']}: {e['old_value'][:20]} → {e['new_value'][:20]}")

    result = W.apply(edges, dry_run=not args.apply)
    print("\n结果:", json.dumps(result, ensure_ascii=False, indent=1))
    if result["refused"]:
        print("❌ 有边没过四条判据，一条都不会写（先修数据）")
        return 2
    if not args.apply:
        print("（干跑；加 --apply 才写 succession_v2）")
    else:
        print("已写入 succession_v2；旧 succession 未改动。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
