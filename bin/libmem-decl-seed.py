# -*- coding: utf-8 -*-
"""WP3.1 · 种子声明（人工确认的高置信声明，2026-12-05）

自动抽取（4B）精度还不到可落表标准；按外部问诊建议「已确认的 2~3 条真换值人工确认后转种子声明」，
先把**人工确认**的声明落表，用来端到端跑通「声明 → 建边」。

种子清单：`scratch/libmem-wp/decl-seeds/seed-declarations.json`
每条：memory_id + object + attribute + value + speech_act（证据指针由脚本从冷库自动定位）。

用法：
    python bin/libmem-decl-seed.py            # 干跑（校验 + 打印）
    python bin/libmem-decl-seed.py --apply    # 落表 + 建边 + 隔离存量旧边
"""
from __future__ import annotations

import argparse
import json
import os
import sys

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(PLUGIN_ROOT, "v2"))
DEFAULT_SEEDS = os.path.abspath(os.path.join(
    PLUGIN_ROOT, "..", "scratch", "libmem-wp", "decl-seeds", "seed-declarations.json"))


def _evidence_for(memory_id: str) -> dict:
    """memory_id → 冷库原文指针（content_path + char 区间 + 原始时间）。"""
    import sqlite3
    from services.B3_header_engine.cold_locate import date_from_path, memory_id_for
    db = os.path.join(PLUGIN_ROOT, "v2", "data", "index", "header.db")
    conn = sqlite3.connect("file:%s?mode=ro" % db.replace("\\", "/"), uri=True)
    try:
        row = conn.execute("SELECT content_path, source_date FROM memories WHERE memory_id=?",
                           (memory_id,)).fetchone()
    finally:
        conn.close()
    if not row:
        return {}
    path, date = row[0], row[1]
    if not path or not os.path.isfile(path):
        return {"content_path": path or "", "char_start": None, "char_end": None,
                "effective_time": date or ""}
    text = open(path, encoding="utf-8", errors="replace").read()
    pos = 0
    for line in text.splitlines(keepends=True):
        raw = line.strip()
        if raw:
            try:
                obj = json.loads(raw)
            except Exception:                                # noqa: BLE001
                obj = None
            if isinstance(obj, dict):
                rid = str(obj.get("id") or "")
                if rid and memory_id_for(date, rid) == memory_id:
                    return {"content_path": path, "char_start": pos,
                            "char_end": pos + len(line.rstrip("\r\n")),
                            "effective_time": str(obj.get("time") or date),
                            "source_turn": f"{date}#{rid}"}
        pos += len(line)
    return {"content_path": path, "char_start": None, "char_end": None,
            "effective_time": date or ""}


def main() -> int:
    ap = argparse.ArgumentParser(description="种子声明落表（默认干跑）")
    ap.add_argument("--seeds", default=DEFAULT_SEEDS)
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    from services.B8_catalog import state_declarations as D
    from services.B3_header_engine.sqlite_store import get_conn

    seeds = json.load(open(args.seeds, encoding="utf-8-sig"))
    if isinstance(seeds, dict):
        seeds = seeds.get("declarations") or []
    print(f"种子 {len(seeds)} 条（干跑={not args.apply}）")
    decls, refused = [], []
    for s in seeds:
        ev = _evidence_for(s["memory_id"])
        decl = dict(s)
        decl.update(ev)
        ok, why = D.validate(decl)
        print(("  ✓ " if ok else "  ✗ ") + f"{decl.get('object')}.{decl.get('attribute')} = "
              f"{decl.get('value')} [{decl.get('speech_act')}] {decl.get('effective_time')}"
              + ("" if ok else f"  → {why}"))
        if ok:
            decls.append(decl)
        else:
            refused.append({"seed": s, "reason": why})
    if refused:
        print("❌ 有种子没过 schema，先修数据，一条都不写")
        return 2

    conn = get_conn()
    try:
        res = D.insert_declarations(decls, dry_run=not args.apply, conn=conn)
        print("落表:", json.dumps(res, ensure_ascii=False))
        if args.apply:
            edges = D.build_edges(dry_run=False, conn=conn)
            print("建边:", json.dumps({k: v for k, v in edges.items() if k != "sample"}, ensure_ascii=False))
            print("存量隔离:", json.dumps(D.mark_legacy_unverified(conn), ensure_ascii=False))
            print("现状:", json.dumps(D.stats(conn), ensure_ascii=False))
            for row in conn.execute(
                    "SELECT old_value, new_value, object_key, attribute FROM declaration_edges"):
                print(f"  边: {row[2]}.{row[3]}  {row[0]} → {row[1]}")
        else:
            print("（干跑；--apply 才落表/建边）")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
