r"""W1 抓取率 · 人工标注表生成与复算（2026-12-04，三项交付书 WP1.2.1）

**它解决什么问题**
==================
三项交付书 WP1 的前置闸门：先测 W1（抓取率），≥90% 才允许动写入侧；<90% 说明
问题在"该抓的没抓"，那是抓取链路的事，要另立项。

W1 的定义（交付书 §1.3 验收 #1）：
    从真实会话抽 50 条人工标注「该抓的抓到了没」。
    W1 = 标为「该抓」的样本里，实际抓到的比例。

**为什么不能只按 ref 自动算**
============================
冷库每条记录都有 id，温层条目的 `ref` 形如 `2026-12-02#081610874000`，
所以"有没有对应温层条目"可以机械判断——但那只是**抓没抓**，不是**该不该抓**：
  * 寒暄 / 纯操作指令 / 只是"嗯""好的"，本来就不该抓；
  * 抓了但摘要认不出是哪件事，也算没抓到（JSON 里 summary 是空/错的人眼一看就知道）。
所以必须人工过一遍，机器只负责把两件事摆到一起：**原文** 和 **系统抓到了什么**。

**两步用法**
============
1. 出表（随机抽样，固定种子，可复现）：
       python bin/w1-sample.py --days 21 --n 50
   生成 `scratch/W1/W1-标注表-50条.csv`（UTF-8 BOM，Excel 直接开）。

2. 你标完后复算（会自动跳过「待填」并报样本量不足）：
       python bin/w1-sample.py --score scratch/W1/W1-标注表-50条.csv

**标注口径**（表里也会印一份）
==============================
`人工-该不该抓`：
    该抓    = 含下次还会用到的信息（事实/偏好/决定/状态/结论），不是寒暄、不是纯操作指令
    不该抓  = 寒暄、确认、纯指令、没有可复用信息
    说不准  = 拿不准就标它，**不猜**（不计入 W1 分母）
`人工-抓到没`（只对「该抓/说不准」有意义）：
    抓到    = 有对应温层条目，且摘要能认出是哪件事
    部分    = 抓了但摘要缺关键信息/走样
    没抓到  = 没有对应温层条目，或有条目但完全不是这件事

W1 = (抓到 + 0.5×部分) / 该抓条数；样本 <20 报 Wilson 区间，不当点估计
（避坑指南 五#6）。
"""
from __future__ import annotations

import argparse
import csv
import glob
import json
import math
import os
import random
import sys
from datetime import datetime, timedelta

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(PLUGIN_ROOT, "v2", "data")
DEFAULT_OUT = os.path.join(PLUGIN_ROOT, "..", "scratch", "W1")

HEADERS = [
    "序号", "日期", "时间", "用户原文(前160字)", "助手原文(前160字)",
    "系统是否抓", "抓到摘要(前120字)",
    "人工-该不该抓", "人工-抓到没", "人工-备注",
]


def _load_cold(days: int) -> list[dict]:
    """读冷库最近 N 天（按文件名日期）的全部记录，附上 ref 前缀。"""
    files = sorted(glob.glob(os.path.join(DATA, "cold_vault", "*.jsonl")))
    if not files:
        raise SystemExit(f"❌ 冷库为空：{os.path.join(DATA, 'cold_vault')}")
    dated = [(os.path.basename(p)[:-6], p) for p in files]
    dated = [(d, p) for d, p in dated if _is_date(d)]
    dated.sort()
    if days > 0:
        dated = dated[-days:]
    rows = []
    for date_str, path in dated:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                obj["_date"] = date_str
                obj["_ref"] = f"{date_str}#{obj.get('id', '')}"
                rows.append(obj)
    return rows


def _is_date(s: str) -> bool:
    try:
        datetime.strptime(s, "%Y-%m-%d")
        return True
    except ValueError:
        return False


def _load_warm() -> dict:
    """ref -> 温层条目（保持文件顺序，后写覆盖先写，与索引口径一致）。"""
    out = {}
    for path in sorted(glob.glob(os.path.join(DATA, "warm", "*.jsonl"))):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                ref = obj.get("ref") or ""
                if ref:
                    out[ref] = obj
    return out


def _clip(text, n: int) -> str:
    text = (text or "").replace("\r", " ").replace("\n", " ").strip()
    return text if len(text) <= n else text[:n] + "…"


def build_table(days: int, n: int, seed: int, out_dir: str) -> str:
    cold = _load_cold(days)
    warm = _load_warm()
    if not cold:
        raise SystemExit("❌ 抽样窗口内没有冷库记录")
    # 不设筛选条件：分母是「真实会话」，先抽样再看该不该抓 —— 先筛会把 W1 抬高。
    picked = random.Random(seed).sample(cold, min(n, len(cold)))
    picked.sort(key=lambda r: (r["_date"], r.get("time") or ""))

    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"W1-标注表-{len(picked)}条.csv")
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(HEADERS)
        for i, r in enumerate(picked, 1):
            hit = warm.get(r["_ref"])
            t = str(r.get("time") or "")
            w.writerow([
                i, r["_date"], t[11:16] if len(t) > 15 else "",
                _clip(r.get("user"), 160), _clip(r.get("assistant"), 160),
                "是" if hit else "否",
                _clip((hit or {}).get("summary"), 120),
                "待填", "待填", "",
            ])

    covered = sum(1 for r in picked if r["_ref"] in warm)
    by_date = {}
    for r in picked:
        by_date[r["_date"]] = by_date.get(r["_date"], 0) + 1
    print(f"✅ 标注表已生成：{path}")
    print(f"   窗口 {days} 天，冷库 {len(cold)} 条中随机抽 {len(picked)} 条（seed={seed}）")
    print(f"   抽样里已抓到 {covered}/{len(picked)} = {covered / len(picked):.1%}"
          f"（**这不是 W1**，只是粗略覆盖，W1 要看「该抓」那部分）")
    print(f"   日期分布：{dict(sorted(by_date.items()))}")
    print()
    print("   下一步：用 Excel 打开，只填「人工-该不该抓 / 人工-抓到没 / 人工-备注」三列；")
    print(f"   标完跑： python bin/w1-sample.py --score \"{path}\"")
    return path


def _wilson(k: float, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def score(path: str) -> int:
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        print("❌ 表是空的")
        return 2

    should, caught, partial, missed, skipped = 0, 0, 0, 0, 0
    unsure, not_should, pending = 0, 0, 0
    bad_rows = []
    for r in rows:
        a = (r.get("人工-该不该抓") or "").strip()
        b = (r.get("人工-抓到没") or "").strip()
        if a in ("待填", "") or b in ("待填", ""):
            pending += 1
            continue
        if a == "该抓":
            should += 1
            if b == "抓到":
                caught += 1
            elif b == "部分":
                partial += 1
            else:
                missed += 1
        elif a == "说不准":
            unsure += 1
        elif a == "不该抓":
            not_should += 1
        else:
            bad_rows.append(r.get("序号"))

    print(f"表：{path}")
    print(f"总 {len(rows)} 条 = 该抓 {should} + 不该抓 {not_should} + 说不准 {unsure} "
          f"+ 待填 {pending}")
    if bad_rows:
        print(f"⚠️ 「人工-该不该抓」有非法值，已忽略的行：{bad_rows}")
    if should == 0:
        print("❌ 没有「该抓」样本，算不了 W1")
        return 1

    score_sum = caught + 0.5 * partial
    w1 = score_sum / should
    lo, hi = _wilson(score_sum, should)
    verdict = "✅ 过闸门（≥90%）" if w1 >= 0.90 else "❌ 未过闸门（<90%，抓取链路需另立项）"
    print()
    print(f"W1 = {score_sum:.1f}/{should} = {w1:.1%}  "
          f"Wilson 95% 区间 [{lo:.1%}, {hi:.1%}]   {verdict}")
    print(f"   其中：抓到 {caught} / 部分 {partial} / 没抓到 {missed}")
    if should < 20:
        print("⚠️ 该抓样本 <20：按避坑指南 五#6 只能报区间，不当点估计")
    if unsure:
        print(f"⚠️ 还有 {unsure} 条「说不准」未计入分母，如实保留，不猜")
    if pending:
        print(f"⚠️ 还有 {pending} 条「待填」，标完再复算才作数")
    return 0 if w1 >= 0.90 else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="W1 抓取率：抽样标注表 / 复算")
    ap.add_argument("--days", type=int, default=21, help="冷库回溯天数（默认 21）")
    ap.add_argument("--n", type=int, default=50, help="抽样条数（默认 50，交付书口径）")
    ap.add_argument("--seed", type=int, default=20261204, help="随机种子（默认 20261204，可复现）")
    ap.add_argument("--out", default=os.path.abspath(DEFAULT_OUT), help="输出目录")
    ap.add_argument("--score", metavar="CSV", help="复算已标注的表")
    args = ap.parse_args()
    if args.score:
        return score(args.score)
    build_table(args.days, args.n, args.seed, os.path.abspath(args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
