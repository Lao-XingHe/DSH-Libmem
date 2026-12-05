# -*- coding: utf-8 -*-
"""声明/边的「依据可复核」机械检查（WP3.1 §五.1：无声明依据的状态头 = 0 的前置）。

对每条 state_declarations：
  - content_path 存在、char_start/end 合法；
  - 切片 json.loads 成功；
  - 反算 memory_id_for(日期, 切片里的 id) == 本行 memory_id；
  - edge.basis 里的 decl id 都能在表里找到。
用法：python bin/libmem-decl-verify.py
"""
from __future__ import annotations

import json
import os
import sys

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(PLUGIN_ROOT, "v2"))


def main() -> int:
    import sqlite3
    from services.B3_header_engine.cold_locate import date_from_path, memory_id_for

    db = os.path.join(PLUGIN_ROOT, "v2", "data", "index", "header.db")
    conn = sqlite3.connect("file:%s?mode=ro" % db.replace("\\", "/"), uri=True)
    rows = list(conn.execute(
        "SELECT id, memory_id, content_path, char_start, char_end, object, attribute, value "
        "FROM state_declarations"))
    edges = list(conn.execute("SELECT id, old_decl_id, new_decl_id, basis FROM declaration_edges"))
    conn.close()

    bad, checked = [], 0
    for d in rows:
        did, mid, path, start, end, obj, attr, val = d
        if not path or not os.path.isfile(path) or start is None or end is None:
            bad.append((did, mid, "缺 content_path/char 区间"))
            continue
        try:
            text = open(path, encoding="utf-8", errors="replace").read()
            chunk = text[int(start):int(end)]
            rec = json.loads(chunk)
            date = date_from_path(path)
            rid = str(rec.get("id") or "")
            ok = bool(rid) and memory_id_for(date, rid) == mid
        except Exception as error:                           # noqa: BLE001
            bad.append((did, mid, f"切片/反算失败: {type(error).__name__}"))
            continue
        checked += 1
        if not ok:
            bad.append((did, mid, "切片反算 memory_id 不吻合"))

    ids = {r[0] for r in rows}
    edge_bad = []
    for e in edges:
        try:
            basis = json.loads(e[3] or "[]")
        except Exception:                                    # noqa: BLE001
            basis = []
        for b in basis:
            if b.get("id") not in ids:
                edge_bad.append((e[0], b.get("id"), "basis 里的声明 id 不在表里"))
        if e[1] not in ids or e[2] not in ids:
            edge_bad.append((e[0], None, "边的两端声明不在表里"))

    print(f"声明 {len(rows)} 条，依据可复核 {checked} 条")
    print(f"边 {len(edges)} 条，basis 可追溯 {len(edges)-len(edge_bad)} 条")
    for x in bad:
        print("  ✗ 声明", x)
    for x in edge_bad:
        print("  ✗ 边", x)
    ok = not bad and not edge_bad
    print("✅ 全部可复核" if ok else "❌ 有不可复核项")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
