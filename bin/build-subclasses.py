"""生成二级类目（类内主题词聚集，数据驱动）。幂等，可重复跑。

用法：
    python bin/build-subclasses.py            # dry-run：看每个类会分成哪些小类
    python bin/build-subclasses.py --apply    # 写入 descriptions.sub_class
"""
from __future__ import annotations

import argparse
import json
import os
import sys

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(PLUGIN_ROOT, "v2"))


def main() -> int:
    ap = argparse.ArgumentParser(description="生成二级类目")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--k", type=int, default=6, help="每个一级类最多几个小类")
    ap.add_argument("--min-items", type=int, default=3)
    args = ap.parse_args()

    from services.B8_catalog import build_subclasses, ensure_tables
    ensure_tables()
    rep = build_subclasses(k_per_class=args.k, min_items=args.min_items,
                           dry_run=not args.apply)
    for cls, info in rep["detail"].items():
        print(f"[{cls}] 共 {info['size']} 条")
        for name, n in sorted(info["subclasses"].items(), key=lambda kv: -kv[1]):
            print(f"    {name}: {n}")
    print(f"\n一级类 {rep['classes']} 个，条目 {rep['items']} 条"
          + ("（已写入）" if args.apply else "（dry-run，没写库）"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
