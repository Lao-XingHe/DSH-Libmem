r"""沿革边复核表（WP3.1 第一步，2026-12-04）

**为什么先做这个**
==================
WP3.1 要修 work 键，但交付书明确写：**重判存量边，LLM 可辅助但人工确认**
（ROADMAP 纪律 5：模型只当参谋）。规则初判只能给参考，不能直接改库。
本脚本把库内现有 supersede 边**逐条摊开**（新旧两条摘要 + 日期 + 现 work 键 + 规则初判），
产出 CSV/Markdown 给用户逐条标「真换值 / 假链」，作为校准规则与后续写 v2 边的 ground truth。

**只读**：不写 header.db、不改 succession、不调模型。
输出落 `scratch/libmem-wp/workkey-review/`（含记忆原文，属内部数据，不放进 docs、不外发）。

**规则初判（v2 口径，四条全满足才算真）**
    同对象 + 同可取值槽位（版本/数量+单位/百分比/开关/日期）+ 值不同 + 时间先后
抽不出对象或槽位 → 判「无法判定」，不硬猜。

用法：
    python bin/libmem-workkey-review.py
    python bin/libmem-workkey-review.py --out scratch/libmem-wp/workkey-review
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sqlite3
import sys

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_OUT = os.path.join(PLUGIN_ROOT, "..", "scratch", "libmem-wp", "workkey-review")

NUM = re.compile(r"(\d+(?:\.\d+)?)\s*(题|条|个|次|秒|ms|毫秒|分钟|小时|天|周|月|年|字|token|tokens|张|篇|轮|路|批|万|k|K)")
VER = re.compile(r"(?<![a-zA-Z0-9])([vV]\d+(?:\.\d+){0,3})")
PCT = re.compile(r"(\d+(?:\.\d+)?)\s*[%％]")
DATE = re.compile(r"(\d{4}-\d{2}-\d{2})")
ONOFF = re.compile(r"(开启|关闭|启用|禁用|自动执行|手动执行|自动记录|手动记录)")
GENERIC = {"记忆", "系统", "用户", "项目", "方案", "工具", "插件", "版本", "内容", "数据",
           "功能", "问题", "结果", "东西", "这个", "那个", "ai", "工作", "方法", "设计"}


def _norm(s) -> str:
    return re.sub(r"\s+", "", str(s or "")).lower()


def _object_of(summary: str, entities: list, terms: list) -> str:
    s = summary or ""
    cands = []
    for x in (entities or []) + (terms or []):
        x = str(x or "").strip()
        if x and x not in cands:
            cands.append(x)
    hits = [c for c in cands if c in s and len(c) >= 2 and c.lower() not in GENERIC]
    hits.sort(key=len, reverse=True)
    return hits[0] if hits else ""


def _slots_near(summary: str, obj: str) -> list:
    s = summary or ""
    pos = s.find(obj)
    if pos < 0:
        return []
    win = s[max(0, pos - 60): min(len(s), pos + len(obj) + 60)]
    out = []
    for m in VER.finditer(win):
        out.append(("版本", "版本", m.group(1).lower()))
    for m in NUM.finditer(win):
        unit = {"毫秒": "ms", "％": "%"}.get(m.group(2), m.group(2))
        out.append(("数量", "数量·" + unit, m.group(1)))
    for m in PCT.finditer(win):
        out.append(("百分比", "百分比", m.group(1)))
    for m in DATE.finditer(win):
        out.append(("日期", "日期", m.group(1)))
    m = ONOFF.search(win)
    if m:
        out.append(("开关", "开关状态", "自动" if "自动" in m.group(1) else "手动"))
    return out


def _triple(mem: dict) -> dict:
    obj = _object_of(mem["summary"], mem["entities"], mem["terms"])
    return {"obj": obj, "slots": _slots_near(mem["summary"], obj) if obj else []}


def _judge(a: dict, b: dict) -> tuple:
    """规则初判：返回 (真换值/假链/无法判定, 理由)。"""
    ta, tb = _triple(a), _triple(b)
    if not ta["obj"] or not tb["obj"]:
        return "无法判定", "有一侧抽不出具体对象"
    if not ta["slots"] or not tb["slots"]:
        return "无法判定", "有一侧抽不出可取值槽位"
    if _norm(ta["obj"]) != _norm(tb["obj"]):
        return "假链", f'对象不同（{ta["obj"]} ≠ {tb["obj"]}）'
    for (ta_, ka, va) in ta["slots"]:
        for (tb_, kb, vb) in tb["slots"]:
            if ta_ == tb_ and ka == kb and va != vb:
                return "真换值", f"{ka}：{va} → {vb}"
    return "假链", "同对象但没有「同一槽位、值不同」的证据"


def _load_rows(conn) -> dict:
    rows = {}
    for r in conn.execute(
            "SELECT m.memory_id, m.summary, m.source_date, m.core_entities, d.terms "
            "FROM memories m LEFT JOIN descriptions d ON d.item_id=m.memory_id"):
        ents = json.loads(r[3] or "[]") if r[3] else []
        terms = json.loads(r[4] or "[]") if r[4] else []
        rows[r[0]] = {"id": r[0], "summary": r[1] or "", "date": r[2] or "",
                      "entities": ents, "terms": terms}
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description="沿革边人工复核表（只读）")
    ap.add_argument("--out", default=os.path.abspath(DEFAULT_OUT))
    args = ap.parse_args()

    conn = sqlite3.connect(
        "file:%s?mode=ro" % os.path.join(PLUGIN_ROOT, "v2", "data", "index", "header.db")
        .replace("\\", "/"), uri=True)
    conn.row_factory = sqlite3.Row
    try:
        mem = _load_rows(conn)
        edges = list(conn.execute(
            "SELECT work, memory_id, superseded_by FROM succession "
            "WHERE superseded_by IS NOT NULL AND superseded_by<>'' "
            "ORDER BY work, valid_from"))
    finally:
        conn.close()

    os.makedirs(args.out, exist_ok=True)
    csv_path = os.path.join(args.out, "沿革边复核-自动填判断.csv")
    md_path = os.path.join(args.out, "沿革边复核.md")

    verdict_count = {"真换值": 0, "假链": 0, "无法判定": 0}
    csv_rows = []
    md = ["# 沿革边复核（WP3.1 第一步 · 2026-12-04）", "",
          f"> 库内现有 supersede 边 **{len(edges)} 条**；下面「规则初判」只是参考，",
          "> **请你在「人工判定」列填 真换值 / 假链**（拿不准写 无法判定）。", "",
          "| # | 日期 | 旧摘要 | 日期 | 新摘要 | 现 work 键 | 规则初判 | 理由 | 人工判定 |",
          "|---|---|---|---|---|---|---|---|---|"]
    for i, e in enumerate(edges, 1):
        a = mem.get(e["memory_id"], {})
        b = mem.get(e["superseded_by"], {})
        verdict, why = _judge(a, b)
        verdict_count[verdict] += 1
        csv_rows.append({
            "序号": i, "现work键": e["work"],
            "旧memory_id": e["memory_id"], "旧日期": a.get("date", ""),
            "旧摘要": a.get("summary", ""),
            "新memory_id": e["superseded_by"], "新日期": b.get("date", ""),
            "新摘要": b.get("summary", ""),
            "规则初判": verdict, "规则理由": why, "人工判定": "待填", "人工备注": "",
        })
        md.append("| {} | {} | {} | {} | {} | {} | {} | {} | 待填 |".format(
            i, a.get("date", ""), _cell(a.get("summary", "")),
            b.get("date", ""), _cell(b.get("summary", "")),
            _cell(e["work"]), verdict, _cell(why)))

    md += ["", "## 规则初判统计", "",
           f"- 真换值 {verdict_count['真换值']} · 假链 {verdict_count['假链']} · 无法判定 {verdict_count['无法判定']}",
           f"- 现有边的「真换值率（规则口径）」= {verdict_count['真换值']}/{len(edges)}"
           f" = {verdict_count['真换值']/len(edges):.1%}" if edges else "- 无边", "",
           "> 口径出处：`docs/LibMem-三项交付书-20261204.md` §3.2.1；"
           "规则见 `bin/libmem-workkey-review.py` 文件头。",
           "> 这份表含记忆原文，只放本地（`scratch/`），**不要外发**。"]

    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(csv_rows[0]) if csv_rows else [])
        w.writeheader()
        w.writerows(csv_rows)
    with open(md_path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(md) + "\n")

    print(f"✅ 复核表已生成（{len(edges)} 条边）：")
    print(f"   {csv_path}   ← 填「人工判定」列即可")
    print(f"   {md_path}")
    print(f"   规则初判：真换值 {verdict_count['真换值']} · 假链 {verdict_count['假链']} · "
          f"无法判定 {verdict_count['无法判定']}")
    return 0


def _cell(s: str) -> str:
    return (s or "").replace("|", "\\|").replace("\n", " ")[:120]


if __name__ == "__main__":
    sys.exit(main())
