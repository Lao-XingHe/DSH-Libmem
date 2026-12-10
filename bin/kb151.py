# -*- coding: utf-8 -*-
"""1.5.1 知识库命令行（沙箱用；不安装、不联网）。

用法：
    set SHUFANG_DATA_DIR=D:\\Deepseek Harness\\scratch\\kb151
    python bin/kb151.py schema
    python bin/kb151.py stats
    python bin/kb151.py rebuild --dry-run          # 只报数
    python bin/kb151.py rebuild                    # 增量入库（158 文件）
    python bin/kb151.py import <文件…> [--dry-run] [--kind plan]
    python bin/kb151.py search "关键词" [--top 5] [--project X] [--kind plan] [--days 30]
    python bin/kb151.py list [--limit 20] [--kind plan]
    python bin/kb151.py open <doc_id> [--seq 0] [--count 2]
    python bin/kb151.py legacy-reindex             # 1.4 Whoosh 全量重建（对照用）

所有命令都**只作用于 SHUFANG_DATA_DIR 指向的数据根**；生产根（v2/data）要显式
设置才会碰到，脚本里不做任何默认生产路径。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
V2 = os.path.join(os.path.dirname(HERE), "v2")
if V2 not in sys.path:
    sys.path.insert(0, V2)


def _dump(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def main() -> int:
    ap = argparse.ArgumentParser(description="LibMem 1.5.1 知识库（沙箱 CLI）")
    ap.add_argument("--data-dir", default=os.environ.get("SHUFANG_DATA_DIR", ""),
                    help="数据根（等同 SHUFANG_DATA_DIR）；不给就用环境变量")
    ap.add_argument("--allow-production", action="store_true",
                    help="允许对生产数据根 v2/data 操作（默认拒绝：这个 CLI 是沙箱工具）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("schema")
    sub.add_parser("stats")
    p_rb = sub.add_parser("rebuild")
    p_rb.add_argument("--dry-run", action="store_true")
    p_rb.add_argument("--no-embed", action="store_true")

    p_im = sub.add_parser("import")
    p_im.add_argument("files", nargs="+")
    p_im.add_argument("--dry-run", action="store_true")
    p_im.add_argument("--kind", default=None)
    p_im.add_argument("--scope", default="library")
    p_im.add_argument("--no-embed", action="store_true")

    p_s = sub.add_parser("search")
    p_s.add_argument("query")
    p_s.add_argument("--top", type=int, default=5)
    p_s.add_argument("--project", default="")
    p_s.add_argument("--kind", default="")
    p_s.add_argument("--days", type=int, default=0)
    p_s.add_argument("--prefix", default="")

    p_l = sub.add_parser("list")
    p_l.add_argument("--limit", type=int, default=20)
    p_l.add_argument("--offset", type=int, default=0)
    p_l.add_argument("--project", default="")
    p_l.add_argument("--kind", default="")
    p_l.add_argument("--q", default="")

    p_o = sub.add_parser("open")
    p_o.add_argument("doc_id")
    p_o.add_argument("--seq", type=int, default=0)
    p_o.add_argument("--count", type=int, default=2)

    sub.add_parser("legacy-reindex")
    sub.add_parser("legacy-stats")

    args = ap.parse_args()

    if args.data_dir:
        os.environ["SHUFANG_DATA_DIR"] = args.data_dir
        # loader 在 import 期就读环境变量，所以必须在导入前设好
        from services.shared.config import loader as _loader
        _loader.reload_config()

    # ★ 安全闸：这个 CLI 是**沙箱工具**。不显式给数据根时，配置会解析到生产的
    #   `v2/data`；那样一条 `rebuild` 就直接写生产库了。默认拒绝，要显式 --allow-production。
    from services.shared.config.loader import get_data_path
    index_dir = os.path.abspath(get_data_path("index_dir", "./data/index"))
    prod_root = os.path.abspath(os.path.join(V2, "data"))
    if index_dir.lower().startswith(prod_root.lower()) and not args.allow_production:
        print(f"拒绝执行：数据根解析到了生产路径 {index_dir}\n"
              f"这个 CLI 只用于沙箱。请设 SHUFANG_DATA_DIR 指向沙箱数据根"
              f"（或用 --data-dir），确实要动生产库再加 --allow-production。",
              file=sys.stderr)
        return 2

    from services.C1_knowledge import kb151

    if args.cmd == "schema":
        _dump(kb151.ensure_schema())
    elif args.cmd == "stats":
        _dump(kb151.stats())
    elif args.cmd == "rebuild":
        _dump(kb151.reindex(dry_run=args.dry_run, embed=not args.no_embed))
    elif args.cmd == "import":
        files = [os.path.abspath(f) for f in args.files]
        _dump(kb151.import_paths(files, dry_run=args.dry_run, kind=args.kind,
                                 scope=args.scope, embed=not args.no_embed))
    elif args.cmd == "search":
        _dump(kb151.search(args.query, top_k=args.top, project=args.project,
                           kind=args.kind, days=args.days, path_prefix=args.prefix))
    elif args.cmd == "list":
        _dump(kb151.list_docs(limit=args.limit, offset=args.offset,
                              project=args.project, kind=args.kind, q=args.q))
    elif args.cmd == "open":
        _dump(kb151.get_doc(args.doc_id, seq_from=args.seq, count=args.count))
    elif args.cmd == "legacy-reindex":
        from services.C1_knowledge import reindex_knowledge
        _dump(reindex_knowledge())
    elif args.cmd == "legacy-stats":
        from services.C1_knowledge import knowledge_stats
        _dump(knowledge_stats())
    return 0


if __name__ == "__main__":
    sys.exit(main())
