"""P0 受控词表构建：把 2,411 个自由实体归并成规范词。

做法（不依赖 numpy，纯 Python + bge-m3 批量嵌入）：
  1. 只对 **出现 ≥2 次**的实体做聚类（≈600 个）；出现 1 次的直接各自成为规范词（无需聚类）；
  2. 候选对先用便宜规则筛（编辑相似度 / 包含关系 / 共享 bigram），再算余弦；
     余弦 ≥ --cos（默认 0.88）且编辑相似度 ≥ --edit（0.55）才并；
  3. 并查集分组合并；每组选 doc_freq 最高的当规范词，其余进 aliases；
  4. 写 terms（词表）+ mem_terms（倒排），并把 descriptions.terms 改写成规范词。

为什么先筛再算余弦：等价于全量两两比较，但 600² 全算要几分钟；筛完通常只剩几千对。

用法：
    python bin/build-vocab.py                 # dry-run：只报告会并多少组
    python bin/build-vocab.py --apply         # 写词表 + 倒排 + 改写标目
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
import urllib.request

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.environ.get("LIBMEM_DB") or os.path.join(PLUGIN_ROOT, "v2", "data", "index", "header.db")
EMBED = "http://127.0.0.1:18099/v1/embeddings"


# ---------------------------------------------------------------- 文本工具
def norm(t: str) -> str:
    import unicodedata
    s = unicodedata.normalize("NFKC", str(t or "")).strip().lower()
    s = re.sub(r"\s+", " ", s)
    return s.strip("，,。.;；:：!！?？、()（）[]【】\"'“”‘’")


def bigrams(s: str) -> set:
    s = re.sub(r"\s+", "", s)
    if len(s) <= 1:
        return {s} if s else set()
    return {s[i:i + 2] for i in range(len(s) - 1)}


def edit_sim(a: str, b: str) -> float:
    """归一化编辑相似度（1 - 编辑距离/较长者长度），短字符串够用。"""
    if a == b:
        return 1.0
    la, lb = len(a), len(b)
    if not la or not lb:
        return 0.0
    prev = list(range(lb + 1))
    for i in range(1, la + 1):
        cur = [i] + [0] * lb
        for j in range(1, lb + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
        prev = cur
    return 1.0 - prev[lb] / max(la, lb)



_DIGITS = re.compile(r"\d+(?:\.\d+)*")


def num_tokens(s: str) -> list[str]:
    return _DIGITS.findall(s)


def conflict(a: str, b: str) -> bool:
    """两条实体能不能合并：数字/扩展名不同的一律不并。

    实测（2026-10-24）：不加这道闸，会把 v1.2 和 v1.3、config.yaml 和 settings.yaml、
    qwen3.5-9b 和 qwen2.5:3b 并成一组 —— 余弦很接近，但它们是**不同东西**。
    图书馆编目里这叫"同形异义"，必须人工兜住；自动聚类只能并"同义同形"的。
    """
    na, nb = num_tokens(a), num_tokens(b)
    if na and nb and na != nb:
        return True
    ea = a.rsplit(".", 1)[-1] if "." in a else ""
    eb = b.rsplit(".", 1)[-1] if "." in b else ""
    if ea and eb and ea != eb:
        return True
    # 两个都是文件名时，主名必须高度相似（config.yaml vs settings.yaml 不并）
    if "." in a and "." in b:
        sa, sb = a.rsplit(".", 1)[0], b.rsplit(".", 1)[0]
        if edit_sim(sa, sb) < 0.8:
            return True
    return False


def embed_batch(texts: list[str]) -> list[list[float]]:
    out: list[list[float]] = []
    for i in range(0, len(texts), 64):
        chunk = texts[i:i + 64]
        body = json.dumps({"model": "bge-m3", "input": chunk}).encode("utf-8")
        req = urllib.request.Request(EMBED, data=body,
                                     headers={"content-type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        out.extend([d["embedding"] for d in data["data"]])
        print(f"  嵌入 {min(i + 64, len(texts))}/{len(texts)}", flush=True)
    return out


def cosine(a, b) -> float:
    s = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(y * y for y in b) ** 0.5
    return s / (na * nb) if na and nb else 0.0


# ---------------------------------------------------------------- 主流程
def load_entities(conn) -> collections.Counter:
    cnt = collections.Counter()
    for (raw,) in conn.execute("select core_entities from memories"):
        try:
            ents = json.loads(raw or "[]")
        except Exception:
            continue
        for e in ents:
            t = norm(e)
            if len(t) >= 2:
                cnt[t] += 1
    return cnt


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--cos", type=float, default=0.88)
    ap.add_argument("--edit", type=float, default=0.55)
    ap.add_argument("--df-ratio", type=float, default=0.05,
                    help="倒排只收 df ≤ 条目数×该比例的「专指词」；泛词不标引（前辈的铁律）")
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        from services.B3_header_engine.sqlite_store import ensure_schema  # noqa: F401
    except Exception:
        pass

    # 建表（幂等）
    sys.path.insert(0, os.path.join(PLUGIN_ROOT, "v2"))
    from services.B8_catalog import ensure_tables
    ensure_tables()

    cnt = load_entities(conn)
    print(f"实体总数 {len(cnt)}，其中出现≥2次 {sum(1 for v in cnt.values() if v >= 2)}")

    # 1) 只对高频实体聚类
    hot = sorted([e for e, v in cnt.items() if v >= 2], key=lambda e: -cnt[e])
    t0 = time.time()
    vecs = embed_batch(hot)
    print(f"嵌入完成，{len(hot)} 个，{time.time() - t0:.0f}s")

    parent = {e: e for e in hot}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    merged_pairs = []
    n = len(hot)
    for i in range(n):
        a = hot[i]
        ba = bigrams(a)
        for j in range(i + 1, n):
            b = hot[j]
            # 便宜的候选筛：编辑相似度够、或包含关系、或共享 ≥2 个 bigram
            es = edit_sim(a, b)
            share = len(ba & bigrams(b))
            if es < 0.4 and share < 2 and not (a in b or b in a):
                continue
            if es < args.edit and share < 2:
                continue
            cos = cosine(vecs[i], vecs[j])
            if cos >= args.cos and not conflict(a, b):
                union(a, b)
                merged_pairs.append((a, b, round(cos, 3), round(es, 2)))

    groups: dict[str, list[str]] = collections.defaultdict(list)
    for e in hot:
        groups[find(e)].append(e)
    multi = {k: v for k, v in groups.items() if len(v) > 1}
    print(f"候选对 {len(merged_pairs)}，合并组 {len(multi)}，涉及 {sum(len(v) for v in multi.values())} 个实体")
    for root, members in sorted(multi.items(), key=lambda kv: -len(kv[1]))[:10]:
        print("  ", members)

    # 2) 生成规范词：每组取频次最高的成员
    canonical_of: dict[str, str] = {}
    terms = []  # (term_id, canonical, aliases, doc_freq)
    for e in cnt:
        canonical_of[e] = e
    for root, members in groups.items():
        canon = max(members, key=lambda m: cnt[m])
        for m in members:
            canonical_of[m] = canon
    alias_map: dict[str, list[str]] = collections.defaultdict(list)
    for e, c in canonical_of.items():
        if e != c:
            alias_map[c].append(e)

    # doc_freq：含该规范词的 item 数
    item_terms: dict[str, list[str]] = {}
    df: collections.Counter = collections.Counter()
    for mid, raw in conn.execute("select memory_id, core_entities from memories"):
        try:
            ents = json.loads(raw or "[]")
        except Exception:
            ents = []
        cans = []
        for e in ents:
            c = canonical_of.get(norm(e))
            if c and c not in cans:
                cans.append(c)
        cans = cans[:8]
        item_terms[mid] = cans
        for c in cans:
            df[c] += 1
    for c in sorted(set(canonical_of.values())):
        tid = hashlib.sha1(c.encode("utf-8")).hexdigest()[:12]
        terms.append((tid, c, json.dumps(sorted(alias_map.get(c, [])), ensure_ascii=False), df.get(c, 0)))
    print(f"规范词 {len(terms)} 个（原 {len(cnt)} 个自由实体）")

    if not args.apply:
        print("\n（dry-run：没写库。确认后加 --apply）")
        return 0

    # 3) 写库
    conn.execute("DELETE FROM mem_terms")
    conn.execute("DELETE FROM terms")
    conn.executemany(
        "INSERT OR REPLACE INTO terms(term_id, canonical, kind, aliases_json, doc_freq) "
        "VALUES(?,?,'entity',?,?)", terms)
    term_id_of = {c: tid for tid, c, _a, _d in terms}
    # ★ A1（2026-10-24）：只把「专指词」写进倒排 —— 泛词（df 超阈值）不标引。
    #   依据：主题标引规则「选专指词、不标泛词」。实测第五路失败的根因就是
    #   命中全是"记忆/模型/插件"这类泛词，FTS 本就能命中，加进来只会稀释。
    n_items = max(1, len(item_terms))
    df_cap = max(2, int(n_items * args.df_ratio))
    generic = {c for c, d in df.items() if d > df_cap}
    rows = []
    for mid, cans in item_terms.items():
        for c in cans:
            if c in generic:
                continue
            rows.append((mid, term_id_of[c], 1.0))
    print(f"专指词上限 df ≤ {df_cap}（库 {n_items} 条）；剔除泛词 {len(generic)} 个："
          f"{sorted(generic, key=lambda c: -df[c])[:8]}")
    conn.executemany("INSERT OR REPLACE INTO mem_terms(item_id, term_id, weight) VALUES(?,?,?)", rows)
    # 改写 descriptions.terms 为规范词（原词进 aliases 已保留）
    for mid, cans in item_terms.items():
        conn.execute("UPDATE descriptions SET terms=? WHERE item_id=?",
                     (json.dumps(cans, ensure_ascii=False), mid))
    conn.commit()

    print(f"\n✅ 写入 terms {len(terms)} 条、mem_terms {len(rows)} 条，descriptions 已改写")
    merged = sum(len(v) - 1 for v in multi.values())
    print(f"   合并掉 {merged} 个重复实体")
    return 0


if __name__ == "__main__":
    sys.exit(main())
