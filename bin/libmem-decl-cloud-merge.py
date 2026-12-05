# -*- coding: utf-8 -*-
"""WP3.1 · 云端历史声明：合并 + 校验 + 沙箱落库（不碰生产，2026-12-05）

输入：`scratch/libmem-wp/decl-cloud/batch-*.jsonl`（子代理/云端抽出的声明）
输出：`scratch/libmem-wp/decl-cloud/cloud-declarations.db`（沙箱 SQLite，绝不写生产 header.db）

校验（零 LLM）：
  1. evidence_quote 必须逐字出现在该条冷库原文里（防编造）；
  2. schema：闭集属性 / 值域 / 对象受控词表 / 言语行为；
  3. 接地守卫（值+状态标记同句）；
  4. 去重后建边，打印统计与样例。

用法：
    python bin/libmem-decl-cloud-merge.py            # 合并 + 校验 + 写沙箱
    python bin/libmem-decl-cloud-merge.py --stats     # 只看沙箱现状
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sqlite3
import sys

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(PLUGIN_ROOT, "v2"))
CLOUD_DIR = os.path.abspath(os.path.join(PLUGIN_ROOT, "..", "scratch", "libmem-wp", "decl-cloud"))
SANDBOX_DB = os.path.join(CLOUD_DIR, "cloud-declarations.db")


def _cold_texts(date: str) -> dict:
    """date → {record_id: (用户+助手文本, memory_id, content_path, char_start, char_end)}"""
    from services.B3_header_engine.cold_locate import memory_id_for
    path = os.path.join(PLUGIN_ROOT, "v2", "data", "cold_vault", f"{date}.jsonl")
    out = {}
    if not os.path.isfile(path):
        return out
    text = open(path, encoding="utf-8", errors="replace").read()
    pos = 0
    for line in text.splitlines(keepends=True):
        raw = line.strip()
        if raw:
            try:
                rec = json.loads(raw)
            except Exception:                                # noqa: BLE001
                rec = None
            if isinstance(rec, dict):
                rid = str(rec.get("id") or "")
                if rid:
                    body = (rec.get("user") or "") + "\n" + (rec.get("assistant") or "")
                    out[rid] = (body, memory_id_for(date, rid), path, pos,
                                pos + len(line.rstrip("\r\n")))
        pos += len(line)
    return out


def restore_sandbox(decls: list[dict]) -> dict:
    from services.B8_catalog import state_declarations as D
    conn = sqlite3.connect(SANDBOX_DB)
    conn.execute("CREATE TABLE IF NOT EXISTS cloud_declarations ("
                 "id TEXT PRIMARY KEY, date TEXT, memory_id TEXT, record_id TEXT, "
                 "object TEXT, attribute TEXT, value TEXT, speech_act TEXT, "
                 "confidence TEXT, evidence_quote TEXT, accepted INTEGER, reason TEXT)")
    conn.execute("DELETE FROM cloud_declarations")
    acc = rej = 0
    for i, d in enumerate(decls):
        import hashlib
        did = hashlib.md5(("|".join([str(d.get("date")), str(d.get("record_id")), str(d.get("object")),
                                     str(d.get("attribute")), str(d.get("value"))])).encode()).hexdigest()[:16]
        conn.execute(
            "INSERT OR REPLACE INTO cloud_declarations VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (did, d.get("date") or "", d.get("memory_id") or "",
             d.get("record_id") or "", d.get("object") or "", d.get("attribute") or "",
             d.get("value") or "", d.get("speech_act") or "", d.get("confidence") or "",
             (d.get("evidence_quote") or "")[:200], 1 if d.get("accepted") else 0,
             d.get("reason") or ""))
        acc += 1 if d.get("accepted") else 0
        rej += 0 if d.get("accepted") else 1
    conn.commit()
    return {"accepted": acc, "rejected": rej}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--dir", default=CLOUD_DIR, help="批次目录（默认 decl-cloud）")
    ap.add_argument("--pattern", default="batch-*.jsonl")
    args = ap.parse_args()
    from services.B8_catalog import state_declarations as D
    from services.B3_header_engine.sqlite_store import get_conn

    if args.stats:
        if not os.path.isfile(SANDBOX_DB):
            print("沙箱库不存在")
            return 0
        conn = sqlite3.connect(SANDBOX_DB)
        for row in conn.execute("SELECT accepted, COUNT(*) FROM cloud_declarations GROUP BY accepted"):
            print("accepted=", row[0], "count=", row[1])
        for row in conn.execute("SELECT object, attribute, value, speech_act, date FROM cloud_declarations "
                                "WHERE accepted=1 ORDER BY date LIMIT 20"):
            print("  ", row)
        return 0

    files = sorted(glob.glob(os.path.join(args.dir, args.pattern)))
    if not files:
        print("没有 batch-*.jsonl，先让云端抽")
        return 1
    raw = []
    for f in files:
        for line in open(f, encoding="utf-8-sig"):
            line = line.strip()
            if line:
                try:
                    raw.append(json.loads(line))
                except Exception:                            # noqa: BLE001
                    pass
    print(f"读入 {len(files)} 个文件，{len(raw)} 条原始声明")
    cache, checked = {}, []
    ok = bad = 0
    for d in raw:
        date, rid = str(d.get("date") or ""), str(d.get("record_id") or "")
        if not date or not rid:
            checked.append((d, False, "缺 date/record_id"))
            continue
        cache.setdefault(date, _cold_texts(date))
        info = cache[date].get(rid)
        if not info:
            checked.append((d, False, "record_id 不在冷库"))
            continue
        body, mid, path, start, end = info
        decl = {"memory_id": mid, "object": d.get("object"), "attribute": d.get("attribute"),
                "value": d.get("value"), "speech_act": d.get("speech_act"),
                "effective_time": body and "" or "", "content_path": path,
                "char_start": start, "char_end": end}
        # 原文随行时间
        try:
            rec = json.loads(open(path, encoding="utf-8").read()[start:end])
            decl["effective_time"] = str(rec.get("time") or date)
        except Exception:                                    # noqa: BLE001
            decl["effective_time"] = date
        vok, vwhy = D.validate(decl, allow_provisional=True)
        if vok:
            gok = D.grounded(decl, [body])
        else:
            gok = False
        quote = str(d.get("evidence_quote") or "").strip()
        qok = bool(quote) and quote in body
        accepted = bool(vok and gok and qok)
        reason = "ok" if accepted else (vwhy if not vok else ("原文不接地" if not gok else "evidence_quote 不在原文"))
        checked.append((dict(d, memory_id=mid, **{"accepted": accepted, "reason": reason,
                                                  "effective_time": decl["effective_time"]}),
                        accepted, reason))
        ok += accepted
        bad += 0 if accepted else 1
    print(f"校验：通过 {ok} 条，拒绝 {bad} 条")
    # 拒绝原因分布
    reasons = {}
    for _, a, r in checked:
        if not a:
            reasons[r.split("：")[0]] = reasons.get(r.split("：")[0], 0) + 1
    for r, n in sorted(reasons.items(), key=lambda x: -x[1])[:8]:
        print(f"  拒绝原因 {r}: {n}")
    print("  拒绝样例（前 12）:")
    shown = 0
    for c, a, r in checked:
        if not a and shown < 12:
            print(f"    ✗ {c.get('object')}.{c.get('attribute')} = {c.get('value')} [{c.get('speech_act')}] → {r}")
            shown += 1
    accepted_decls = [c for c, a, _ in checked if a]
    sandbox = restore_sandbox([c for c, _, _ in checked])
    print("沙箱写入:", sandbox, "->", SANDBOX_DB)
    if accepted_decls:
        conn = sqlite3.connect(SANDBOX_DB)
        try:
            db = os.path.join(CLOUD_DIR, "sandbox-header.db")
            import shutil
            if not os.path.isfile(db):
                shutil.copy2(os.path.join(PLUGIN_ROOT, "v2", "data", "index", "header.db"), db)
            sconn = sqlite3.connect(db)
            try:
                # 云端沙箱只放「云端抽出的声明」：先清掉从生产复制来的声明/边
                sconn.executescript("DROP TABLE IF EXISTS declaration_edges;"
                                    "DROP TABLE IF EXISTS state_declarations;")
                sconn.commit()
                res = D.insert_declarations(accepted_decls, dry_run=False, conn=sconn,
                                            allow_provisional=True)
                edges = D.build_edges(dry_run=False, conn=sconn)
                print("沙箱声明:", json.dumps(res, ensure_ascii=False)[:200])
                print("沙箱边:", json.dumps({k: v for k, v in edges.items() if k != "sample"}, ensure_ascii=False))
                print("沙箱边样例:")
                for row in sconn.execute("SELECT old_value, new_value, object_key, attribute FROM declaration_edges"):
                    print("  ", row)
            finally:
                sconn.close()
        finally:
            conn.close()
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
