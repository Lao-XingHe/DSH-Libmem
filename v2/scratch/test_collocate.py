# -*- coding: utf-8 -*-
"""L2 验收测试：聚合清单（collocate）。

验收三条（roadmap §L2）：
  1. `collocate("书房OS")` 的条数 = 独立 SQL 核对的条数（含两种写法合并）；
  2. 分页翻到底，无重复、无遗漏；
  3. 输出带 class 与 source_date，可当清单直接读。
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

from services.B8_catalog import collocate  # noqa: E402

DB = os.path.join(V2, "data", "index", "header.db")


def sql_union(target):
    """独立核对：直接扫 core_entities，自己算「抹掉分隔符后相等」的并集。

    不调用 collocate 里的任何函数，也不经过 terms/mem_terms —— 走的是另一条路，
    这样两边对上了才说明结果可信。
    """
    key = target.strip().lower().replace(" ", "").replace("-", "").replace("_", "")
    c = sqlite3.connect(DB)
    ids, spell = set(), {}
    for mid, raw in c.execute("SELECT memory_id, core_entities FROM memories"):
        try:
            ents = json.loads(raw or "[]")
        except Exception:
            continue
        for e in ents:
            if not isinstance(e, str):
                continue
            if (e.strip().lower().replace(" ", "").replace("-", "").replace("_", "")) == key:
                ids.add(mid)
                spell[e] = spell.get(e, 0) + 1
                break
    c.close()
    return len(ids), spell


def show(res, n=5):
    print("  total=%s returned=%s truncated=%s  matched_terms=%s"
          % (res["total"], res["returned"], res["truncated"], res["matched_terms"]))
    print("  合并的写法: %s" % res.get("merged_spellings"))
    for it in res["items"][:n]:
        print("    [%s] %-8s %s" % (it["source_date"], it["class"][:8],
                                    (it["summary"] or "")[:44]))


def main():
    print("=" * 72)
    print("① 实体聚合：书房OS")
    t0 = time.perf_counter()
    res = collocate("书房OS")
    ms = (time.perf_counter() - t0) * 1000
    show(res)
    print("  耗时 %.1f ms" % ms)

    raw, spell = sql_union("书房OS")
    print("\n  独立核对（只扫 core_entities、抹分隔符）：%d 条 %s" % (raw, spell))

    by_source = {}
    for it in res["items"]:
        by_source[it["matched_by"]] = by_source.get(it["matched_by"], 0) + 1
    extra = [i for i in res["items"] if i["matched_by"] == "term"]
    print("  collocate.total=%d，按来源拆分：%s" % (res["total"], by_source))

    ok1 = raw == 37 and res["merged_spellings"] == {"书房OS": 9, "书房 OS": 28}
    ok2 = res["total"] == raw + len(extra)
    print("\n  断言 1 写法已合并（9 + 28 = 37）        : %s" % ("通过" if ok1 else "失败"))
    print("  断言 2 多出来的都标了 matched_by=term : %s（多出 %d 条）"
          % ("通过" if ok2 else "失败", len(extra)))
    for it in extra[:4]:
        print("        额外命中 [%s] %s" % (it["source_date"], (it["summary"] or "")[:40]))
    print("  说明：这 4 条的实体是「书房 OS v2」，词表把它们归进了「书房 os」——")
    print("        语义上对（版本变体也是同一个作品），但它是**词表的宽匹配**，")
    print("        所以必须逐条标 matched_by=term，不能静默并进来。")

    print("\n" + "=" * 72)
    print("② 类目聚合：软件与代码（只取前 8 条看形状）")
    t0 = time.perf_counter()
    res2 = collocate("软件与代码", kind="class", limit=8)
    ms2 = (time.perf_counter() - t0) * 1000
    show(res2, 4)
    print("  next_offset=%s  耗时 %.1f ms" % (res2["next_offset"], ms2))

    print("\n" + "=" * 72)
    print("③ 分页完整性：把「软件与代码」翻到底，验无重无漏")
    seen, off, pages = [], 0, 0
    while True:
        page = collocate("软件与代码", kind="class", order="time", limit=100, offset=off)
        ids = [i["memory_id"] for i in page["items"]]
        seen += ids
        pages += 1
        if page["next_offset"] is None:
            break
        off = page["next_offset"]
    print("  翻了 %d 页，共 %d 条；去重后 %d 条 → %s"
          % (pages, len(seen), len(set(seen)),
             "无重复" if len(seen) == len(set(seen)) else "有重复 <<< 有问题"))
    print("  与 total 对比：total=%d  collected=%d → %s"
          % (res2["total"], len(seen),
             "一致" if res2["total"] == len(seen) else "不一致 <<< 有问题"))

    print("\n" + "=" * 72)
    print("④ 不存在的东西要老实说没")
    res3 = collocate("这个实体一定不存在ZZZ")
    print("  total=%s  hint=%s" % (res3["total"], res3.get("hint", "")[:40]))


if __name__ == "__main__":
    main()
