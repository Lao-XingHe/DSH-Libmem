# -*- coding: utf-8 -*-
"""等价性校验：新的 dedupe_near（bigram 只建一次 + 长度比预筛）与旧实现逐条一致。

旧实现在这里照抄一份（原始 5 行：每对重算 bigram、构造并集），
新的从模块里取。两者对同一输入必须给出同一个 kept 序列、同一个 dropped 集合。
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
V2 = os.path.dirname(HERE)
sys.path.insert(0, V2)
os.chdir(V2)

from services.B4_dual_gate_retrieval import retrieval as R  # noqa: E402


def old_dedupe(items, threshold=0.9):
    """2026-10-28 之前的实现，逐字照抄。"""
    kept, dropped = [], []
    for it in items:
        text = R._candidate_text(it)
        if any(R._near_dup_text(text, R._candidate_text(k), threshold) for k in kept):
            dropped.append(it.get("memory_id"))
            continue
        kept.append(it)
    return [i.get("memory_id") for i in kept], dropped


def new_dedupe(items, threshold=0.9):
    stats = {}
    kept = R.dedupe_near(items, threshold, stats)
    return [i.get("memory_id") for i in kept], stats["near_dedupe"]["dropped_ids"]


QUERIES = [
    "最深刻的记忆 最难忘 印象最深",
    "为什么开始做这个项目 初衷",
    "记忆插件的架构是怎么设计的",
    "LoCoMo 的分数是多少",
    "书房OS 的代码丢了怎么恢复",
    "上次改 README 改了什么",
    "重排和融合哪个更重要",
    "记忆系统现状小结 梳理记忆插件状态",
    "梳理一下记忆插件现在的状态",
    "今天干了什么",
]

# 边界用例：空摘要 / 完全同文 / 单字 / 只在空白上不同 / 阈值附近
EDGE = [
    [{"memory_id": "a", "summary": "", "core_entities": []},
     {"memory_id": "b", "summary": "", "core_entities": []},
     {"memory_id": "c", "summary": "x", "core_entities": []},
     {"memory_id": "d", "summary": "   ", "core_entities": []}],
    [{"memory_id": "e", "summary": "梳理记忆插件状态", "core_entities": ["记忆"]},
     {"memory_id": "f", "summary": "梳理记忆插件状态", "core_entities": ["记忆"]},
     {"memory_id": "g", "summary": "梳理 记忆插件 状态", "core_entities": ["记忆"]},
     {"memory_id": "h", "summary": "梳理记忆插件的状态", "core_entities": []}],
    [{"memory_id": "i", "summary": "一二三四五六七八九十", "core_entities": []},
     {"memory_id": "j", "summary": "一二三四五六七八九", "core_entities": []},
     {"memory_id": "k", "summary": "一二三四五六七八九十一二", "core_entities": []}],
]


def main():
    cases = list(EDGE)
    for q in QUERIES:
        res = R.retrieve(q, max_items=30, apply_heat=False)
        cases.append(res["items"])

    bad = 0
    total = 0
    for i, items in enumerate(cases):
        for th in (0.9, 0.95, 0.85, 0.5):
            if not items:
                continue
            a, ad = old_dedupe(items, th)
            b, bd = new_dedupe(items, th)
            total += 1
            if a != b or ad != bd:
                bad += 1
                print("[NG] case#%d th=%.2f\n  old %s / dropped %s\n  new %s / dropped %s"
                      % (i, th, a, ad, b, bd))
    print("\ncompare %d groups (%d datasets x 4 thresholds): %s"
          % (total, len(cases), "ALL SAME" if bad == 0 else "%d DIFFER" % bad))

    # 顺带报一下真实数据里到底有没有触发过去重（否则"等价"是空转）
    hits = 0
    for items in cases:
        kept, _ = old_dedupe(items, 0.9)
        if len(kept) < len([i for i in items if i.get("memory_id")]):
            hits += 1
    print("batches where dedupe actually dropped something: %d/%d" % (hits, len(cases)))


if __name__ == "__main__":
    main()
