# -*- coding: utf-8 -*-
"""L1 真实链路验证：引文工具能不能用、查出来像不像话。"""
import json
import time
import urllib.request

URL = "http://127.0.0.1:8768/tool"


def call(name, args, timeout=60):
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
    print("工具总数:", len(names), "| citations 已注册:", "citations" in names)

    ms, p = call("citations_stats", {})
    print("\n边体检:", json.dumps(p["result"], ensure_ascii=False))

    ms, p = call("citations", {"memory_id": "3f430a11d798"})
    r = p["result"]
    print("\n[3f430a11d798] RTT %.1f ms  out=%d in=%d" % (ms, len(r["out"]), len(r["in"])))
    print("  这条:", (r["summary"] or "")[:44])
    for e in r["out"]:
        print("   → [%s] %s  (%s %.1f)" % (e["source_date"], e["summary"][:38],
                                           e["kind"], e["confidence"]))
    for e in r["in"]:
        print("   ← [%s] %s  (%s %.1f)" % (e["source_date"], e["summary"][:38],
                                           e["kind"], e["confidence"]))


if __name__ == "__main__":
    main()
