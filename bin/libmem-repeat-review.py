r"""重复交代 · 人工抽检表（WP2 §2.3 验收 #4，2026-12-04）

**为什么要人工**
================
交付书要求：repeat 检测人工抽检 ≥30 条，量化误报率（目标 <10%，达不到就报实际值）。
规则（同实体 + 同值 token）一定会误报：同一个数字在不同语境里出现会被算成"重复交代"。
本脚本把被规则判为「重复陈述」的记忆逐条摊开（含它命中的更早那条），产出 CSV 给用户标
「真重复 / 误报」，标完用 `--score` 复算误报率。

**只读**：不写 header.db；口径复用 `bin/libmem-metrics.py`（不另写一份规则）。

用法：
    python bin/libmem-repeat-review.py                 # 抽 30 条 → CSV/MD
    python bin/libmem-repeat-review.py --n 40 --days 30
    python bin/libmem-repeat-review.py --score <已填 CSV>
"""
from __future__ import annotations

import argparse
import csv
import glob
import importlib.util
import math
import os
import sys

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
V2 = os.path.join(PLUGIN_ROOT, "v2")
sys.path.insert(0, V2)
sys.path.insert(0, os.path.join(PLUGIN_ROOT, "bin"))

DEFAULT_OUT = os.path.join(PLUGIN_ROOT, "..", "scratch", "libmem-wp", "repeat-review")


def _load_metrics():
    """按文件路径加载 bin/libmem-metrics.py（复用同一份口径实现）。"""
    path = os.path.join(PLUGIN_ROOT, "bin", "libmem-metrics.py")
    spec = importlib.util.spec_from_file_location("libmem_metrics", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _wilson(k: float, n: int, z: float = 1.96):
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def build(days: int, n: int, out_dir: str) -> str:
    M = _load_metrics()
    from services.B3_header_engine import get_conn
    conn = get_conn()
    conn.execute("PRAGMA query_only = ON")
    try:
        since_date = (M.datetime.date.today() - M.datetime.timedelta(days=days)).isoformat()
        rows = [dict(r) for r in conn.execute(
            "SELECT memory_id, summary, core_entities, source_date, created_at "
            "FROM memories WHERE COALESCE(source_date,'') >= ? "
            "ORDER BY COALESCE(source_date,''), COALESCE(created_at,''), memory_id",
            (since_date,))]
    finally:
        conn.close()

    # 与 metric_repeat_tell 完全同一条规则：pair 首次出现的那条记下来
    seen: dict = {}
    flagged = []          # [(本条, 被重复条, 命中 pair)]
    for row in rows:
        pairs = M._repeat_pairs(row)
        hit = None
        for pair in pairs:
            if pair in seen and hit is None:
                hit = (pair, seen[pair])
        if hit:
            flagged.append((row, hit[1], hit[0]))
        for pair in pairs:
            seen.setdefault(pair, row)
    total = len(rows)

    picked = flagged[:n] if n > 0 else flagged
    os.makedirs(out_dir, exist_ok=True)
    csv_path = os.path.join(out_dir, f"重复交代抽检-{len(picked)}条.csv")
    md_path = os.path.join(out_dir, f"重复交代抽检-{len(picked)}条.md")
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["序号", "重复条日期", "重复条摘要", "被重复条日期", "被重复条摘要",
                    "命中(实体+值)", "重复条id", "被重复条id", "人工判定", "人工备注"])
        for i, (cur, prev, pair) in enumerate(picked, 1):
            w.writerow([i, cur.get("source_date") or "", cur.get("summary") or "",
                        prev.get("source_date") or "", prev.get("summary") or "",
                        f"{pair[0]} + {pair[1]}", cur.get("memory_id"),
                        prev.get("memory_id"), "待填", ""])
    md = ["# 重复交代抽检（WP2 · 2026-12-04）", "",
          f"> 规则判「重复陈述」共 {len(flagged)} 条（窗口 {days} 天 {total} 条记忆），"
          f"这里抽 {len(picked)} 条。",
          "> 请在「人工判定」列填 **真重复** 或 **误报**（拿不准写 待判）。",
          "> 判据：后一条是否在**说同一件事的同一个值**（不是同数字就行，要看语境）。", "",
          "| # | 重复条 | 被重复条 | 命中 | 人工判定 |", "|---|---|---|---|---|"]
    for i, (cur, prev, pair) in enumerate(picked, 1):
        md.append(f"| {i} | [{cur.get('source_date')}] {_cell(cur.get('summary'))} | "
                  f"[{prev.get('source_date')}] {_cell(prev.get('summary'))} | "
                  f"{_cell(pair[0])} + {_cell(pair[1])} | 待填 |")
    md += ["", "标完跑：`python bin/libmem-repeat-review.py --score <这个 CSV 的路径>`",
           "", "> 含记忆原文，只放本地（scratch/），不要外发。"]
    with open(md_path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(md) + "\n")

    print(f"✅ 抽检表已生成：{len(picked)} 条（规则判重复 {len(flagged)} / 窗口 {total} 条记忆）")
    print(f"   {csv_path}")
    print(f"   {md_path}")
    print("   标完跑：python bin/libmem-repeat-review.py --score \"<csv>\"")
    return csv_path


def score(path: str) -> int:
    if path.lower().endswith(".md"):
        raise SystemExit("请给 CSV，不要给 md")
    rows = list(csv.DictReader(open(path, encoding="utf-8-sig")))
    real = sum(1 for r in rows if (r.get("人工判定") or "").strip() == "真重复")
    fake = sum(1 for r in rows if (r.get("人工判定") or "").strip() == "误报")
    pending = sum(1 for r in rows if (r.get("人工判定") or "").strip() in ("", "待填"))
    print(f"表：{path}")
    print(f"总 {len(rows)} 条 = 真重复 {real} + 误报 {fake} + 待填 {pending}")
    if real + fake == 0:
        print("❌ 没有已判定样本，算不了误报率")
        return 1
    rate = fake / (real + fake)
    lo, hi = _wilson(fake, real + fake)
    verdict = "✅ 达标（<10%）" if rate < 0.10 else "⚠️ 未达标（≥10%），按交付书报实际值并调阈值"
    print(f"误报率 = {fake}/{real+fake} = {rate:.1%}  Wilson 95% [{lo:.1%}, {hi:.1%}]  {verdict}")
    if real + fake < 30:
        print("⚠️ 已判定 <30 条：按避坑指南 五#6 只报区间，不当点估计")
    if pending:
        print(f"⚠️ 还有 {pending} 条待填")
    return 0


def _cell(s) -> str:
    return (s or "").replace("|", "\\|").replace("\n", " ")[:110]


def main() -> int:
    ap = argparse.ArgumentParser(description="重复交代人工抽检（只读）")
    ap.add_argument("--days", type=int, default=30, help="窗口天数（默认 30）")
    ap.add_argument("--n", type=int, default=30, help="抽检条数（默认 30，交付书口径）")
    ap.add_argument("--out", default=os.path.abspath(DEFAULT_OUT))
    ap.add_argument("--score", metavar="CSV", help="复算误报率（读已填 CSV）")
    args = ap.parse_args()
    if args.score:
        return score(args.score)
    build(args.days, args.n, os.path.abspath(args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
