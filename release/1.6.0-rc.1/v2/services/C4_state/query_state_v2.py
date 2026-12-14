# -*- coding: utf-8 -*-
"""状态层 v2 查询：证据层，三档（记录 / 候选 / 已核实）。

默认只看 kind=state；事件/计划不进“当前值”池。
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
try:                                     # 作为包导入（桥：services.C4_state）
    from . import paths  # noqa: E402
except ImportError:                      # 直接 `python query_state_v2.py ...`
    import paths  # noqa: E402
DB = paths.state_db_path()               # 由数据根推导（1.6\data\work\state2.db），只读
SNAPSHOT = date(2026, 12, 10)


def d(s):
    return date.fromisoformat(str(s)[:10]) if s else None


def load_alias():
    p = os.path.join(HERE, "alias_seed.json")
    return json.load(open(p, encoding="utf-8"))["map"] if os.path.exists(p) else {}


def resolve(con, q, alias):
    nq = "".join((q or "").lower().split())
    for k, v in alias.items():
        body = "".join(k.replace("ent:", "").split())
        if body == nq or body.startswith(nq) or nq in body:
            nq = v.replace("ent:", "")
            break
    rows = con.execute("""SELECT DISTINCT subject_id,subject_label,
                          replace(lower(subject_id),' ','') nid,
                          replace(lower(subject_label),' ','') nlb FROM fact_state_v2""").fetchall()
    exact = [r for r in rows if r["nid"] == "ent:" + nq or r["nlb"] == nq]
    if exact:
        return exact[:5], True
    part = [r for r in rows if nq in r["nid"] or nq in r["nlb"]]
    part.sort(key=lambda r: (len(r["subject_label"] or ""), r["subject_label"] or ""))
    return part[:5], False


def query(con, subject, attribute=None, as_of=None, kind="state"):
    as_of = as_of or SNAPSHOT.isoformat()
    alias = load_alias()
    subs, exact = resolve(con, subject, alias)
    out = {"query": {"subject": subject, "attribute": attribute, "as_of": as_of, "kind": kind},
           "matched_subjects": [dict(r) for r in subs], "tiers": {"record": [], "candidate": None,
                                                                   "verified": None}, "notes": []}
    if not subs:
        out["notes"].append("没找到这个主体。")
        return out
    if not exact and len(subs) > 1:
        out["ambiguous"] = True
        out["notes"].append("匹配到多个主体：" + "、".join(sorted({r["subject_label"] for r in subs})) + "；请指定。")
        return out
    s = subs[0]
    attrs = [attribute] if attribute else [
        r[0] for r in con.execute("SELECT DISTINCT attribute FROM fact_state_v2 "
                                  "WHERE subject_id=? AND kind=?", (s["subject_id"], kind))]
    if not attribute and len(attrs) > 1:
        out["ambiguous_attributes"] = True
        out["notes"].append("这个主体有多个属性：" + "、".join(attrs) + "；请指定。")
        return out
    for attr in attrs:
        rows = list(con.execute("""SELECT * FROM fact_state_v2
            WHERE subject_id=? AND attribute=? AND kind=?
              AND valid_from<=? AND (valid_to IS NULL OR valid_to>?)
            ORDER BY valid_from""", (s["subject_id"], attr, kind, as_of, as_of)))
        # 记录档：该时点有效
        out["tiers"]["record"].extend([{
            "claim_id": r["claim_id"], "value": r["value"], "kind": r["kind"], "scope": r["scope"],
            "valid_from": r["valid_from"], "valid_to": r["valid_to"], "status": r["status"],
            "stale": bool(r["is_stale"]), "source": r["source_memory_id"],
            "quote": (r["source_quote"] or "")[:160]} for r in rows])
        # 候选档：最后一条未 superseded 的 state
        cand = con.execute("""SELECT * FROM fact_state_v2
            WHERE subject_id=? AND attribute=? AND kind=? AND status!='superseded'
            ORDER BY valid_from DESC LIMIT 1""", (s["subject_id"], attr, kind)).fetchone()
        if cand:
            out["tiers"]["candidate"] = {
                "claim_id": cand["claim_id"], "value": cand["value"], "kind": cand["kind"],
                "scope": cand["scope"], "valid_from": cand["valid_from"],
                "source": cand["source_memory_id"], "quote": (cand["source_quote"] or "")[:160],
                "status": cand["status"], "basis": "同主体同属性里最后一条未被推翻的状态记录"}
        ver = con.execute("""SELECT * FROM fact_state_v2
            WHERE subject_id=? AND attribute=? AND kind=? AND verified=1
            ORDER BY valid_from DESC LIMIT 1""", (s["subject_id"], attr, kind)).fetchone()
        if ver:
            out["tiers"]["verified"] = {"claim_id": ver["claim_id"], "value": ver["value"],
                                        "valid_from": ver["valid_from"],
                                        "source": ver["source_memory_id"],
                                        "quote": (ver["source_quote"] or "")[:160],
                                        "basis": "用户显式确认"}
        # 同日事件提示
        ev = con.execute("""SELECT COUNT(*) FROM fact_state_v2
            WHERE subject_id=? AND attribute=? AND kind IN ('event','plan') AND valid_from=?""",
            (s["subject_id"], attr, rows[0]["valid_from"] if rows else cand["valid_from"] if cand else ""))
        if rows and ev.fetchone()[0]:
            out["notes"].append("同一日期还有事件/计划记录（已排除出状态池），可能是试验或计划。")
        age = None
        if cand and cand["valid_from"]:
            age = (d(as_of) - d(cand["valid_from"])).days
            if age > (7 if attr in ("开关", "阈值", "状态", "调度") else 30 if attr in ("版本", "选型", "模型", "名称") else 14):
                out["notes"].append(f"候选记录在 {age} 天前，可能已过时。")
        # 冲突
        vals = {r["value"] for r in rows if r["kind"] == "state"}
        if len(vals) > 1:
            out["notes"].append("该时点有多个状态值（冲突），不要替用户选。")
        if not rows and not cand:
            out["notes"].append(f"没有 kind={kind} 的记录。")
    if not out["tiers"]["verified"]:
        out["notes"].append("verified 为空：该属性尚无用户显式确认/权威源写入。")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--subject", required=True)
    ap.add_argument("--attribute")
    ap.add_argument("--as-of", dest="as_of")
    ap.add_argument("--kind", default="state")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--db", default=DB)
    args = ap.parse_args()
    con = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    out = query(con, args.subject, args.attribute, args.as_of, args.kind)
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 0
    print(f"{args.subject} @ {args.as_of or SNAPSHOT}（kind={args.kind}）")
    rec, cand = out["tiers"]["record"], out["tiers"]["candidate"]
    if rec:
        print("记录档（该时点有效）：")
        for r in rec:
            print(f"  - {r['value']}（{r['valid_from']} ~ {r['valid_to'] or '未关闭'}，{r['status']}）")
    ver = out["tiers"]["verified"]
    if ver:
        print(f"已核实（用户确认）：{ver['value']}（{ver['valid_from']}）")
    elif cand:
        print(f"候选档（规则推导）：{cand['value']}（{cand['valid_from']}，{cand['basis']}）")
    if not rec and not cand:
        print("  没有状态记录。")
    for n in out["notes"]:
        print("  ! " + n)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
