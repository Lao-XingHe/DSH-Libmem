r"""workkey v2 · 由 LLM 三元组合成候选边（WP3.1，2026-12-04）

**输入**：`bin/libmem-workkey-extract.py` 产出的 `triples.jsonl`（对象/属性/值）。
**输出**：候选「真换值」边 CSV/Markdown（**只供人工确认，不写库**）。

**建边规则（交付书 §3.2.1 四条全满足）**
    同对象 + 同属性 + 值不同 + 时间先后
实现口径：
* 对象/属性用 `B8_catalog.authority._key` 归一（「书房 OS」/「书房OS」同键）；
* 只连**时间相邻**的两条（同对象同属性序列里，前一条 → 后一条），不跨跳跃连；
* 值归一后相同 → 不连；日期相同 → 不连（同一天分不出先后）；
* 差值只说「改成了什么」：候选边附两侧摘要原文，人工确认它是真换值还是假链。

**复用既有边复核**：`--judge-existing` 会用三元组重判库里现有 supersede 边，
输出「现有边 × v2 判据」对照（用于回答"修键后能救回多少"）。

用法：
    python bin/libmem-workkey-edges.py
    python bin/libmem-workkey-edges.py --judge-existing
输出（默认 `scratch/libmem-wp/workkey-extract/`）：
    candidate-edges.csv / candidate-edges.md
    judged-existing.csv（--judge-existing 时）
"""
from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import os
import sqlite3
import sys

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
V2 = os.path.join(PLUGIN_ROOT, "v2")
sys.path.insert(0, V2)
DEFAULT_DIR = os.path.join(PLUGIN_ROOT, "..", "scratch", "libmem-wp", "workkey-extract")
DB = os.path.join(PLUGIN_ROOT, "v2", "data", "index", "header.db")


def _key(text: str) -> str:
    from services.B8_catalog.authority import _key as auth_key
    return auth_key(text)


def _load_triples(path: str) -> dict:
    out = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("triples"):
                out[rec["memory_id"]] = rec
    return out


def _load_memories(ids: set) -> dict:
    conn = sqlite3.connect("file:%s?mode=ro" % DB.replace("\\", "/"), uri=True)
    conn.row_factory = sqlite3.Row
    try:
        q = "SELECT memory_id, summary, source_date FROM memories WHERE memory_id IN (%s)" % (
            ",".join("?" * len(ids)))
        return {r[0]: dict(r) for r in conn.execute(q, list(ids))} if ids else {}
    finally:
        conn.close()


def build_candidates(triples: dict, mem: dict) -> list[dict]:
    groups: dict = {}
    for mid, rec in triples.items():
        date = (mem.get(mid) or {}).get("source_date") or rec.get("date") or ""
        for t in rec["triples"]:
            ok, oa = _key(t["对象"]), _key(t["属性"])
            if not ok or not oa:
                continue
            groups.setdefault((ok, oa), []).append({
                "mid": mid, "date": date, "obj": t["对象"], "attr": t["属性"],
                "val": t["值"], "val_key": _key(t["值"]),
                "summary": (mem.get(mid) or {}).get("summary", ""),
            })
    edges = []
    for (ok, oa), items in groups.items():
        items.sort(key=lambda x: (x["date"], x["mid"]))
        for i in range(len(items) - 1):
            a, b = items[i], items[i + 1]
            if a["mid"] == b["mid"] or a["date"] == b["date"]:
                continue
            if not a["val_key"] or a["val_key"] == b["val_key"]:
                continue
            edges.append({"obj": a["obj"], "attr": a["attr"],
                          "va": a["val"], "vb": b["val"],
                          "da": a["date"], "db": b["date"],
                          "from": a["mid"], "to": b["mid"],
                          "from_summary": a["summary"], "to_summary": b["summary"]})
    return edges


def main() -> int:
    ap = argparse.ArgumentParser(description="workkey v2 候选边（人工确认用，不写库）")
    ap.add_argument("--dir", default=os.path.abspath(DEFAULT_DIR))
    ap.add_argument("--triples", default="")
    ap.add_argument("--judge-existing", action="store_true")
    args = ap.parse_args()
    triples_path = args.triples or os.path.join(args.dir, "triples.jsonl")
    triples = _load_triples(triples_path)
    ids = set(triples)
    mem = _load_memories(ids)
    print(f"三元组记录 {len(triples)} 条（输入 {triples_path}）")
    edges = build_candidates(triples, mem)
    print(f"候选真换值边：{len(edges)} 条")

    os.makedirs(args.dir, exist_ok=True)
    csv_path = os.path.join(args.dir, "candidate-edges.csv")
    md_path = os.path.join(args.dir, "candidate-edges.md")
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["序号", "对象", "属性", "旧值", "新值", "旧日期", "新日期",
                    "旧id", "新id", "旧摘要", "新摘要", "人工判定", "人工备注"])
        for i, e in enumerate(edges, 1):
            w.writerow([i, e["obj"], e["attr"], e["va"], e["vb"], e["da"], e["db"],
                        e["from"], e["to"], e["from_summary"], e["to_summary"],
                        "待填", ""])
    md = ["# workkey v2 · 候选真换值边（待人工确认）", "",
          f"> 由本地 4B 抽三元组 + 四条规则合成，共 **{len(edges)} 条**；"
          "请在「人工判定」列填 **真换值 / 假链**。", "",
          "| # | 对象/属性 | 旧值（日期） | 新值（日期） | 人工判定 |", "|---|---|---|---|---|"]
    for i, e in enumerate(edges[:200], 1):
        md.append(f"| {i} | {e['obj']} / {e['attr']} | {e['va']}（{e['da']}） | "
                  f"{e['vb']}（{e['db']}） | 待填 |")
    with open(md_path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(md) + "\n")
    print(f"   {csv_path}")
    print(f"   {md_path}")

    # 抽样预览，便于当场判断精度
    for i, e in enumerate(edges[:12], 1):
        print(f"  #{i} {e['obj']}/{e['attr']}: {e['va']}（{e['da']}） → {e['vb']}（{e['db']}）")

    if args.judge_existing:
        conn = sqlite3.connect("file:%s?mode=ro" % DB.replace("\\", "/"), uri=True)
        conn.row_factory = sqlite3.Row
        try:
            cur = list(conn.execute(
                "SELECT work, memory_id, superseded_by FROM succession "
                "WHERE superseded_by IS NOT NULL AND superseded_by<>''"))
        finally:
            conn.close()
        out = []
        real = fake = unknown = 0
        for e in cur:
            a, b = triples.get(e["memory_id"]), triples.get(e["superseded_by"])
            verdict, why = "无法判定", "有一侧没有 LLM 三元组"
            if a and b:
                for ta in a["triples"]:
                    for tb in b["triples"]:
                        if _key(ta["对象"]) == _key(tb["对象"]) and _key(ta["属性"]) == _key(tb["属性"]) \
                                and _key(ta["值"]) != _key(tb["值"]):
                            verdict, why = "真换值", f'{ta["属性"]}：{ta["值"]} → {tb["值"]}'
                            break
                    if verdict == "真换值":
                        break
                if verdict != "真换值":
                    verdict, why = "假链", "三元组里没有「同对象同属性不同值」"
            real += verdict == "真换值"
            fake += verdict == "假链"
            unknown += verdict == "无法判定"
            out.append({"work": e["work"], "旧id": e["memory_id"], "新id": e["superseded_by"],
                        "v2判定": verdict, "理由": why})
        path = os.path.join(args.dir, "judged-existing.csv")
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(out[0]) if out else [])
            w.writeheader()
            w.writerows(out)
        print(f"\n现有 40 条边 v2 复判：真换值 {real} / 假链 {fake} / 无法判定 {unknown}"
              f"（真换值率 {real/len(cur):.1%}）→ {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
