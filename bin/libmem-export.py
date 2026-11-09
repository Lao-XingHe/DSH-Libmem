"""导出记忆 —— Markdown（人读/备份）和 JSONL（机器/迁移）。

用法：
    python bin/libmem-export.py --format md   --out exports/            # 全部，按日期分文件
    python bin/libmem-export.py --format jsonl --out exports/all.jsonl  # 一行一条，便于迁移
    python bin/libmem-export.py --format md --days 30 --layer warm,hot  # 只导最近的
    python bin/libmem-export.py --format md --out exports/ --with-raw   # 附上原文片段（L3）

设计取舍：
* 数据源是 header.db（一条记忆一行），**不读冷库**——冷库是原始对话，导出记忆要的是提炼结果；
* `--with-raw` 才去冷库取原文，默认不带（原文动辄几 KB，会撑爆导出文件）；
* 不写任何库，纯只读。
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import date, datetime, timedelta

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
V2 = os.path.join(PLUGIN_ROOT, "v2")
DATA = os.path.join(V2, "data")
DB = os.path.join(DATA, "index", "header.db")

COLS = ("memory_id, layer, summary, task_type, core_entities, relations, "
        "source_date, time_bucket, heat, count, created_at, content_path, has_l3")


def load(rows_filter: dict) -> list[dict]:
    where, params = [], []
    if rows_filter.get("days"):
        cutoff = (date.today() - timedelta(days=rows_filter["days"])).isoformat()
        where.append("coalesce(source_date, substr(created_at,1,10)) >= ?")
        params.append(cutoff)
    if rows_filter.get("layers"):
        where.append("layer in (%s)" % ",".join("?" * len(rows_filter["layers"])))
        params.extend(rows_filter["layers"])
    sql = f"SELECT {COLS} FROM memories"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY coalesce(source_date, substr(created_at,1,10)), memory_id"
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        out = []
        for r in con.execute(sql, params):
            d = dict(r)
            for key in ("core_entities", "relations"):
                try:
                    d[key] = json.loads(d.get(key) or "[]")
                except Exception:
                    d[key] = []
            out.append(d)
        return out
    finally:
        con.close()


def raw_text(item: dict) -> str:
    """从冷库按 content_path + 记忆 id 找原文（L3 片段）。"""
    path = item.get("content_path") or ""
    if not path or not os.path.exists(path):
        return ""
    want = item.get("memory_id")
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except Exception:
                    continue
                blob = json.dumps(entry, ensure_ascii=False)
                if want and want not in blob:
                    continue
                user = entry.get("user") or entry.get("user_message") or ""
                assist = entry.get("assistant") or entry.get("assistant_message") or ""
                return (f"**用户**：{user}\n\n**助手**：{assist}").strip()
    except Exception:
        return ""
    return ""


def to_md(items: list[dict], with_raw: bool, out_dir: str) -> str:
    os.makedirs(out_dir, exist_ok=True)
    groups: dict[str, list[dict]] = {}
    for it in items:
        key = it.get("source_date") or (it.get("created_at") or "")[:10] or "未知日期"
        groups.setdefault(key, []).append(it)

    paths = []
    for day, rows in groups.items():
        path = os.path.join(out_dir, f"{day}.md")
        lines = [f"# 记忆导出 · {day}", "",
                 f"> 导出时间 {datetime.now():%Y-%m-%d %H:%M} · 共 {len(rows)} 条", ""]
        for it in rows:
            ents = "、".join(it.get("core_entities") or []) or "—"
            rels = "；".join(it.get("relations") or []) or "—"
            lines += [
                f"## {it.get('task_type') or '其他'} · {it.get('memory_id')}",
                "",
                f"- 层：{it.get('layer')}　热度：{it.get('heat'):.1f}　采用：{it.get('count')}",
                f"- 实体：{ents}",
                f"- 关系：{rels}",
                "",
                f"{it.get('summary') or ''}".strip(),
                "",
            ]
            if with_raw:
                raw = raw_text(it)
                if raw:
                    lines += ["> 原文：", "", raw, ""]
        open(path, "w", encoding="utf-8", newline="\n").write("\n".join(lines))
        paths.append(path)
    return f"{len(items)} 条 / {len(paths)} 个文件 → {out_dir}"


def to_jsonl(items: list[dict], out_path: str, with_raw: bool) -> str:
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        for it in items:
            if with_raw:
                it = dict(it, raw=raw_text(it))
            f.write(json.dumps(it, ensure_ascii=False) + "\n")
    return f"{len(items)} 条 → {out_path}"


def main() -> int:
    ap = argparse.ArgumentParser(description="导出记忆")
    ap.add_argument("--format", choices=["md", "jsonl"], default="md")
    ap.add_argument("--out", required=True)
    ap.add_argument("--days", type=int, default=0, help="只要最近 N 天（0=全部）")
    ap.add_argument("--layer", default="", help="逗号分隔：cold,warm,hot")
    ap.add_argument("--with-raw", action="store_true")
    args = ap.parse_args()

    if not os.path.exists(DB):
        print(f"❌ 找不到索引库: {DB}")
        return 2
    layers = [x.strip() for x in args.layer.split(",") if x.strip()]
    items = load({"days": args.days, "layers": layers})
    if not items:
        print("没有符合条件的记忆")
        return 0
    if args.format == "md":
        print("✅", to_md(items, args.with_raw, args.out))
    else:
        print("✅", to_jsonl(items, args.out, args.with_raw))
    return 0


if __name__ == "__main__":
    sys.exit(main())
