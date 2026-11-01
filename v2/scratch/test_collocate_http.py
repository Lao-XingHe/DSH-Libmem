# -*- coding: utf-8 -*-
"""通过真实链路（HTTP 桥）验证 L2 的 collocate 工具。"""
import json
import time
import urllib.request

URL = "http://127.0.0.1:8768/tool"


def call(name, args, timeout=60):
    body = json.dumps({"name": name, "args": args}).encode("utf-8")
    req = urllib.request.Request(URL, data=body, headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    return (time.perf_counter() - t0) * 1000, payload


def main():
    # 0) 工具是否注册
    with urllib.request.urlopen("http://127.0.0.1:8768/tools", timeout=10) as r:
        names = [t["name"] for t in json.loads(r.read().decode())["tools"]]
    print("collocate 已注册:", "collocate" in names, "| 工具总数:", len(names))

    ms, p = call("collocate", {"target": "书房OS"})
    r = p["result"]
    print("\n[书房OS] RTT %.1f ms  total=%s returned=%s truncated=%s"
          % (ms, r["total"], r["returned"], r["truncated"]))
    print("  合并写法:", r["merged_spellings"], " 命中的规范词:", r["matched_terms"])
    for it in r["items"][:3]:
        print("   - [%s] %-6s %s" % (it["source_date"], it["matched_by"], (it["summary"] or "")[:40]))

    ms, p = call("collocate", {"target": "软件与代码", "kind": "class", "limit": 3})
    r = p["result"]
    print("\n[软件与代码] RTT %.1f ms  total=%s 本页=%s next_offset=%s"
          % (ms, r["total"], r["returned"], r["next_offset"]))


if __name__ == "__main__":
    main()
