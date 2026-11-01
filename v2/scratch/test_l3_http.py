# -*- coding: utf-8 -*-
"""L3 真实链路验证：著录导出通过 HTTP 桥能不能用、和其它两个工具是否自洽。"""
import json
import time
import urllib.request

URL = "http://127.0.0.1:8768/tool"


def call(name, args, timeout=120):
    body = json.dumps({"name": name, "args": args}).encode("utf-8")
    req = urllib.request.Request(URL, data=body, headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        p = json.loads(resp.read().decode("utf-8"))
    return (time.perf_counter() - t0) * 1000, p


def main():
    for _ in range(30):
        try:
            with urllib.request.urlopen("http://127.0.0.1:8768/tools", timeout=3) as r:
                names = [t["name"] for t in json.loads(r.read().decode())["tools"]]
            break
        except Exception:
            time.sleep(1)
    print("工具总数:", len(names))
    print("L1/L2/L3 都在:", all(n in names for n in ("citations", "collocate", "catalog_export")))

    ms1, p1 = call("collocate", {"target": "书房OS"})
    ms2, p2 = call("catalog_export", {"target": "书房OS", "format": "json"})
    r1, r2 = p1["result"], p2["result"]
    doc = json.loads(r2["text"])
    print("\nL2 total=%s (%.0f ms) | L3 total=%s (%.0f ms) | 一致: %s"
          % (r1["total"], ms1, r2["total"], ms2, r1["total"] == r2["total"]))
    print("L3 有引文记录:", r2["linked"], "/", r2["total"])

    # 三工具互证：从 L3 取一条，去 L1 查邻居，再回 L2 找同一条
    rec = next(r for r in doc["records"] if r["relation"]["cites"] or r["relation"]["cited_by"])
    ms3, p3 = call("citations", {"memory_id": rec["identifier"]})
    nb = p3["result"]
    print("\n互证 memory_id=%s" % rec["identifier"])
    print("  L3 记录: cites=%d cited_by=%d" % (len(rec["relation"]["cites"]), len(rec["relation"]["cited_by"])))
    print("  L1 邻居: out=%d in=%d (%.0f ms)" % (len(nb["out"]), len(nb["in"]), ms3))
    same = ({x["id"] for x in rec["relation"]["cites"]} == {x["memory_id"] for x in nb["out"]})
    print("  两边一致:", same)

    ms4, p4 = call("catalog_export", {"target": "书房OS", "format": "md"})
    print("\nmd 版前 12 行：")
    for line in p4["result"]["text"].splitlines()[:12]:
        print("   ", line)


if __name__ == "__main__":
    main()
