# -*- coding: utf-8 -*-
"""WP3.1 验收 #2：无声明依据的状态头 = 0（全量机械断言，只读）。

做法：强制打开 `state_header` + `state_declarations` 两个开关（monkeypatch features，不改配置），
把生产库**全部记忆**分批喂给 `state_header.attach()`，检查产出的每个状态头：
  - 每条 evidence 的 memory_id 必须在 `state_declarations` 里有对应声明；
  - 每个 work 的 current.memory_id 必须能解析到 declaration；
  - 违规数必须 = 0。
输出：状态头数、证据数、违规数（exit 1 if >0）。
用法：python bin/libmem-decl-headers-audit.py [--batch 200]
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(PLUGIN_ROOT, "v2"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--batch", type=int, default=200)
    args = ap.parse_args()
    from services.B6_map_protocol import state_header
    from services.shared import features

    real_enabled = features.enabled

    def forced(name, *a, **k):
        if name in ("state_header", "state_declarations"):
            return True
        return real_enabled(name, *a, **k)

    features.enabled = forced
    db = os.path.join(PLUGIN_ROOT, "v2", "data", "index", "header.db")
    conn = sqlite3.connect("file:%s?mode=ro" % db.replace("\\", "/"), uri=True)
    try:
        ids = [r[0] for r in conn.execute("SELECT memory_id FROM memories")]
        decl_ids = {r[0] for r in conn.execute("SELECT memory_id FROM state_declarations")}
    finally:
        conn.close()

    headers, evidence, violations = 0, 0, []
    for i in range(0, len(ids), args.batch):
        chunk = [{"memory_id": m, "summary": ""} for m in ids[i:i + args.batch]]
        resp = state_header.attach({"items": chunk})
        sh = resp.get("state_header")
        if not sh:
            continue
        for w in sh.get("works") or []:
            headers += 1
            cur = (w.get("current") or {}).get("memory_id")
            if cur and cur not in decl_ids:
                violations.append(("current", w.get("work"), cur))
            for ev in w.get("evidence") or []:
                evidence += 1
                mid = ev.get("memory_id")
                if mid not in decl_ids:
                    violations.append((ev.get("role"), w.get("work"), mid))
    print(f"记忆 {len(ids)} 条；声明证据记忆 {len(decl_ids)} 条；"
          f"产出状态头 work {headers} 个、证据 {evidence} 条")
    if violations:
        print(f"❌ 无声明依据的状态头项 {len(violations)} 条：")
        for v in violations[:10]:
            print("  ", v)
        return 1
    print("✅ 无声明依据的状态头 = 0")
    return 0


if __name__ == "__main__":
    sys.exit(main())
