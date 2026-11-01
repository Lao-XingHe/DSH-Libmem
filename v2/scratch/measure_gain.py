# -*- coding: utf-8 -*-
"""「比原来提升了多少」——用可量化的四个问题量一遍。

口径：同一个问题，旧路（只有 memory_search）能答到什么程度，
新路（collocate / citations / catalog）又能答到什么程度。
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
V2 = os.path.dirname(HERE)
sys.path.insert(0, V2)
os.chdir(V2)

from services.B8_catalog import collocate, catalog_export, citations_neighbors  # noqa: E402
from services.B4_dual_gate_retrieval.retrieval import retrieve  # noqa: E402

TARGET = "书房OS"


def main():
    col = collocate(TARGET)
    want = {i["memory_id"] for i in col["items"]}
    print("L2 聚合全集: %d 条" % len(want))

    print("\n① 旧路能覆盖多少？")
    for q in ("书房OS 一共有多少条", "书房OS", "书房 OS 的全部记录"):
        for k in (5, 8, 20, 50):
            got = {i["memory_id"] for i in retrieve(q, max_items=k, apply_heat=False)["items"]}
            hit = len(got & want)
            print("  %-18s top_k=%-3d 命中 %2d 条  覆盖 %5.1f%%"
                  % (q, k, hit, hit / len(want) * 100))

    print("\n② 旧路根本答不了的三类问题")
    has_cit = sum(1 for i in col["items"]
                  if citations_neighbors(i["memory_id"], "both", 3)["total"] > 0)
    print("  「这条是从哪来的」  → citations 能答：%d/%d 条有引文" % (has_cit, len(want)))
    cat = catalog_export(TARGET, format="md")
    print("  「把这些整理成清单」→ catalog 产出：%d 条 / %d 字符" % (cat["total"], len(cat["text"])))
    print("  「X 一共有多少条」  → collocate 能答：%d 条（旧路最多给 top_k 条）" % col["total"])

    print("\n③ 仍然答不了的")
    for q in ("最深刻的记忆是什么", "记忆库现在有多少条"):
        items = retrieve(q, max_items=5, apply_heat=False)["items"]
        print("  %-18s 旧路给 %d 条摘要，答不出唯一答案" % (q, len(items)))


if __name__ == "__main__":
    main()
