# -*- coding: utf-8 -*-
"""provisional / 未知对象的「合并建议」（业界调研建议 A 的最小版）。

输入：沙箱 `scratch/libmem-wp/decl-cloud/cloud-declarations.db`（云端 178 条原始声明）
做法（零模型、可复现）：
  1. 收集未知对象（被拒原因=对象不在受控词表）+ 已落库的 provisional 对象；
  2. 归一：剥掉尾部属性词（版本/数量/开关/状态/选型/许可…）、去空白；
  3. 与词表做 difflib 相似度 + 别名精确匹配 → 分三档：
     auto_map（≥0.85 或别名命中）/ review（0.6~0.85）/ new_object（<0.6 且出现≥2 次才建议新增）；
  4. 输出 JSON + 终端摘要，供人工每周审 10~20 条。
用法：python bin/libmem-decl-merge-suggest.py [--out xxx.json] [--apply-sandbox]
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import sqlite3
import sys

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(PLUGIN_ROOT, "v2"))
CLOUD_DB = os.path.abspath(os.path.join(PLUGIN_ROOT, "..", "scratch", "libmem-wp",
                                        "decl-cloud", "cloud-declarations.db"))
#: 泛化 canonical 不作为归并目标（「作答模型→模型」这种映射没有信息量）
_GENERIC_CANON = {"模型", "记忆", "摘要", "检索", "索引", "标签", "内容", "数据", "信息", "系统",
                  "配置", "方案", "项目", "功能", "问题", "状态", "结果", "过程", "文本", "任务",
                  "工具", "文件", "代码", "文档", "提示", "回答", "用户", "助手"}

ATTR_SUFFIX = ("版本", "数量", "开关", "状态", "选型", "许可", "路径", "阈值", "调度", "名称")


def norm(name: str) -> str:
    name = re.sub(r"\s+", "", str(name or ""))
    for suf in ATTR_SUFFIX:
        if name.endswith(suf) and len(name) > len(suf):
            name = name[: -len(suf)]
            break
    return name


def vocab() -> tuple[list[str], dict[str, str]]:
    from services.B8_catalog import authority as A
    names, alias = [], {}
    for rec in A.records():
        canon = rec.get("canonical") or ""
        if not canon:
            continue
        names.append(canon)
        for a in rec.get("aliases") or []:
            if a:
                alias[str(a).lower()] = canon
    return names, alias


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(os.path.dirname(CLOUD_DB), "merge-suggestions.json"))
    args = ap.parse_args()
    if not os.path.isfile(CLOUD_DB):
        print("沙箱库不存在，先跑 merge")
        return 1
    conn = sqlite3.connect(CLOUD_DB)
    rows = list(conn.execute(
        "SELECT object, COUNT(*) FROM cloud_declarations GROUP BY object"))
    conn.close()
    names, alias = vocab()
    unknown = [(o, n) for o, n in rows if o and norm(o) not in {norm(x) for x in names}
               and (o not in names)]
    buckets = {"auto_map": [], "review": [], "new_object": []}
    for obj, cnt in unknown:
        base = norm(obj)
        hit_alias = alias.get(base.lower())
        if hit_alias:
            buckets["auto_map"].append({"unknown": obj, "count": cnt, "canonical": hit_alias,
                                        "how": "alias"})
            continue
        names_specific = [n for n in names if n not in _GENERIC_CANON and len(n) >= 3]
        close = difflib.get_close_matches(base, names_specific, n=3, cutoff=0.6)
        if close:
            best = close[0]
            score = difflib.SequenceMatcher(None, base, best).ratio()
            bucket = "auto_map" if score >= 0.85 else "review"
            buckets[bucket].append({"unknown": obj, "count": cnt, "canonical": best,
                                    "score": round(score, 3),
                                    "alternatives": close[1:]})
        else:
            buckets["new_object"].append({"unknown": obj, "count": cnt})
    # 同一对象的不同写法合并（base 相同）
    groups = {}
    for obj, cnt in unknown:
        groups.setdefault(norm(obj), []).append(obj)
    variants = {k: v for k, v in groups.items() if len(v) > 1}
    out = {"source_rows": len(rows), "unknown_objects": len(unknown),
           "buckets": buckets, "variant_groups": variants}
    json.dump(out, open(args.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"未知对象 {len(unknown)} 个；auto_map {len(buckets['auto_map'])}、"
          f"review {len(buckets['review'])}、new_object {len(buckets['new_object'])}")
    print(f"同对象不同写法 {len(variants)} 组")
    for b in ("auto_map", "review"):
        print(f"\n[{b}]")
        for x in buckets[b][:8]:
            print("  ", x)
    print("\n[new_object 出现≥2 次的（可考虑新增）]")
    for x in [y for y in buckets["new_object"] if y["count"] >= 2][:10]:
        print("  ", x)
    print("\n建议文件:", args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
