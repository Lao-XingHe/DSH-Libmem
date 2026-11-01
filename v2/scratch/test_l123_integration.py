# -*- coding: utf-8 -*-
"""L1 + L2 + L3 联测：会不会打架？是不是各自平行？

分三组断言：
  A. 关联性 —— L3 必须是 L1×L2 的合成品，不是第三个抽屉
  B. 冲突   —— 三处口径必须一致，且互不改变对方的结果
  C. 可追溯 —— 每条记录都能回到原文
"""
import json
import os
import sqlite3
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
V2 = os.path.dirname(HERE)
sys.path.insert(0, V2)
os.chdir(V2)

from services.B8_catalog import (  # noqa: E402
    collocate, catalog_export, citations_neighbors, citations_stats, citations_backfill)
from services.B4_dual_gate_retrieval.retrieval import retrieve  # noqa: E402
from services.B3_header_engine import get_conn  # noqa: E402

DB = os.path.join(V2, "data", "index", "header.db")
TARGET = "书房OS"
QT = "记忆插件的架构是怎么设计的"       # 用来验"L1 建边后检索不变"

PASS, FAIL = [], []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print("  %s %-44s %s" % ("[OK]" if ok else "[X ]", name, detail))


def main():
    print("=" * 74)
    print("A. 关联性：L3 是不是 L1×L2 的合成品")
    t0 = time.perf_counter()
    cat = catalog_export(TARGET, format="json")
    ms_cat = (time.perf_counter() - t0) * 1000
    col = collocate(TARGET)
    doc = json.loads(cat["text"])

    check("L3 记录数 == L2 聚合 total",
          cat["total"] == col["total"],
          "L3=%d L2=%d" % (cat["total"], col["total"]))
    check("L3 的 meta 继承了 L2 的合并写法",
          doc["meta"]["merged_spellings"] == col["merged_spellings"],
          str(doc["meta"]["merged_spellings"]))
    ids_l3 = {r["identifier"] for r in doc["records"]}
    ids_l2 = {i["memory_id"] for i in col["items"]}
    check("L3 与 L2 是同一批 id（集合完全一致）", ids_l3 == ids_l2,
          "L3=%d L2=%d 交集=%d" % (len(ids_l3), len(ids_l2), len(ids_l3 & ids_l2)))

    # L3 的 relation 必须与 L1 查出来的边一致
    linked = [r for r in doc["records"] if r["relation"]["cites"] or r["relation"]["cited_by"]]
    check("L3 里有引文的记录 > 0", len(linked) > 0, "%d / %d" % (len(linked), len(doc["records"])))
    bad = 0
    for r in linked[:8]:
        nb = citations_neighbors(r["identifier"], "both", 20)
        l3_out = {x["id"] for x in r["relation"]["cites"]}
        l1_out = {x["memory_id"] for x in nb["out"]}
        l3_in = {x["id"] for x in r["relation"]["cited_by"]}
        l1_in = {x["memory_id"] for x in nb["in"]}
        if l3_out != l1_out or l3_in != l1_in:
            bad += 1
            print("     差异 %s: L3=%s/%s  L1=%s/%s"
                  % (r["identifier"], l3_out, l3_in, l1_out, l1_in))
    check("L3 的引文 == L1 的邻居（抽 8 条）", bad == 0, "不一致 %d 条" % bad)

    print("\n" + "=" * 74)
    print("B. 冲突：三处口径一致、互不干扰")

    # B1 同一 id 在三处的字段一致
    sample = doc["records"][0]["identifier"]
    c2 = sqlite3.connect(DB)
    row = c2.execute("SELECT summary, source_date FROM memories WHERE memory_id=?",
                     (sample,)).fetchone()
    in_l2 = next(i for i in col["items"] if i["memory_id"] == sample)
    check("同一 id 的 summary/date 三处一致",
          row[0] == in_l2["summary"] == doc["records"][0]["title"]
          and row[1] == in_l2["source_date"] == doc["records"][0]["date"],
          sample)
    c2.close()

    # B2 L3 是只读的：跑两次 total 不变
    again = catalog_export(TARGET, format="json")
    check("L3 可重复执行（只读，不漂移）",
          again["total"] == cat["total"], "%d == %d" % (again["total"], cat["total"]))

    # B3 L1 建边不改变检索结果
    before = [i["memory_id"] for i in retrieve(QT, max_items=8, apply_heat=False)["items"]]
    st = citations_backfill(dry_run=False)
    after = [i["memory_id"] for i in retrieve(QT, max_items=8, apply_heat=False)["items"]]
    check("L1 全库重建后 top-8 逐条不变", before == after,
          "边 %d 条" % (st.get("edges", 0)))

    # B4 L2 与 L3 的集合运算不互相污染
    col2 = collocate(TARGET)
    check("跑完 L3 后 L2 的 total 不变", col2["total"] == col["total"],
          "%d == %d" % (col2["total"], col["total"]))

    print("\n" + "=" * 74)
    print("C. 可追溯 / 性能")
    conn = get_conn()
    try:
        ph = ",".join("?" * len(ids_l3))
        n_raw = conn.execute(
            f"SELECT COUNT(*) FROM memories WHERE memory_id IN ({ph}) AND has_l3=1",
            list(ids_l3)).fetchone()[0]
    finally:
        conn.close()
    check("每条记录都能回到原文（has_l3=1）", n_raw == len(ids_l3),
          "%d / %d" % (n_raw, len(ids_l3)))
    check("L3 耗时在可接受范围（<300ms）", ms_cat < 300, "%.1f ms" % ms_cat)

    # 大集合：类目级
    t0 = time.perf_counter()
    big = catalog_export("软件与代码", kind="class", format="md", with_citations=False)
    ms_big = (time.perf_counter() - t0) * 1000
    check("类目级导出（453 条）不炸", big["ok"] and big["total"] > 400,
          "%d 条 / %.0f ms / %d 字符" % (big["total"], ms_big, len(big["text"])))

    print("\n" + "=" * 74)
    print("结论：通过 %d 项，失败 %d 项" % (len(PASS), len(FAIL)))
    for name in FAIL:
        print("   失败：", name)


if __name__ == "__main__":
    main()
