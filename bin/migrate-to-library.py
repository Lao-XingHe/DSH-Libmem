"""P1 迁移：把现有 memories 编目成馆藏对象（items + descriptions）。

默认 dry-run，只统计不写库；--apply 才写。写之前请先跑 bin/libmem-backup.py。

用法：
    python bin/migrate-to-library.py                # 看会分出多少类、写多少条
    python bin/migrate-to-library.py --apply        # 真写
    python bin/migrate-to-library.py --stats        # 只看当前覆盖情况
"""
from __future__ import annotations

import argparse
import json
import os
import sys

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
V2 = os.path.join(PLUGIN_ROOT, "v2")
sys.path.insert(0, V2)


def main() -> int:
    ap = argparse.ArgumentParser(description="把 memories 迁移成馆藏对象")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    from services.B8_catalog import backfill, ensure_tables, stats

    report = ensure_tables()
    print("schema 对齐:", {k: v for k, v in report.items() if v} or "无新增")

    if args.stats:
        print(json.dumps(stats(), ensure_ascii=False, indent=1))
        return 0

    result = backfill(dry_run=not args.apply, limit=args.limit or None)
    print(json.dumps(result, ensure_ascii=False, indent=1))
    if args.apply:
        print("\n迁移后覆盖:", json.dumps(stats(), ensure_ascii=False))
    else:
        print("\n（dry-run，没有写库。确认后加 --apply）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
