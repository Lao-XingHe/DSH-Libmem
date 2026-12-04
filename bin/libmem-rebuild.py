r"""libmem 一条命令重建 header.db（1.4.4 / 2026-12-04，三项交付书 WP1.2.4）

**定位（先说清楚，避免被误用）**
================================
`data/index/header.db` 是**派生缓存**：真正的证据在 `data/cold_vault/*.jsonl`
（只追加）和 `data/warm/*.jsonl`（提炼结果）。所以"库坏了/值被覆盖了"的正确
第一动作是**从冷库重建**，不是回填、不是手工 UPDATE。

这个脚本只是把已有的两段重建包成一条命令（不新建层、不改抓取链路）：
    ① `raw_rebuild()`        —— 路4 原文索引（`memories_fts_raw`）
    ② `warm_indexer.index_warm()` —— 温层 → memories（1.4.4 起自动走 staging 整批提交）

**安全设计**
============
* 默认 **dry-run**：只报「重建前 / 预计点亮什么」，一行不写；加 `--apply` 才动。
* 重建前先记基线（行数 / 三个非空率）；重建后逐项比对，**任何一项下降就报红**
  并给出回滚提示（header.db 在备份包里）。
* 对冷库**只读**：本脚本只调用 `raw_rebuild` / `index_warm`，两者都不写 jsonl。
* 不动 FTS 摘要索引（`fts_upsert_ids` 增量维护）：它不是"重建"的必要一环，
  强行全量重建只增加风险窗口。

**用法**
========
    # 先看现状（不动库）
    python bin/libmem-rebuild.py

    # 真重建
    python bin/libmem-rebuild.py --apply

    # 沙箱：SHUFANG_DATA_DIR 指到副本目录，一键隔离
    set SHUFANG_DATA_DIR=D:\Deepseek Harness\scratch\libmem-wp\sandbox
    python bin/libmem-rebuild.py --apply

**回滚**
========
用 `bin/libmem-backup.py` 打包的 zip 里的 `data/index/header.db` 换回来即可；
或直接再跑一次本脚本（幂等：重建只是把派生层按冷库重算一遍）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
V2 = os.path.join(PLUGIN_ROOT, "v2")
sys.path.insert(0, V2)

# Windows 控制台默认 GBK，`✅` 会直接把收尾打印打崩（1.3.x 踩过）
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                       # noqa: BLE001
        pass


def _rates() -> dict:
    """派生层的健康基线：行数 + 三个非空率（W1 验收 #4 的口径）。"""
    from services.B3_header_engine import get_conn
    conn = get_conn()
    try:
        n = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        row = conn.execute(
            "SELECT "
            " SUM(CASE WHEN TRIM(COALESCE(session_id,''))<>'' THEN 1 ELSE 0 END),"
            " SUM(CASE WHEN TRIM(COALESCE(source_date,''))<>'' THEN 1 ELSE 0 END),"
            " SUM(CASE WHEN TRIM(COALESCE(summary,''))<>'' THEN 1 ELSE 0 END) "
            "FROM memories").fetchone()
    finally:
        conn.close()

    def rate(x):
        return (x or 0) / n if n else 0.0

    return {"rows": n,
            "session_id": rate(row[0]),
            "source_date": rate(row[1]),
            "summary": rate(row[2])}


def _db_path() -> str:
    from services.B3_header_engine import get_conn
    conn = get_conn()
    try:
        for r in conn.execute("PRAGMA database_list"):
            return r[2] or "(memory)"
    finally:
        conn.close()
    return "?"


def _fmt(r: dict) -> str:
    return (f"行数 {r['rows']} · session_id 非空 {r['session_id']:.1%} · "
            f"source_date 非空 {r['source_date']:.1%} · summary 非空 {r['summary']:.1%}")


def main() -> int:
    ap = argparse.ArgumentParser(description="libmem 一条命令重建 header.db（派生缓存）")
    ap.add_argument("--apply", action="store_true", help="真重建（默认 dry-run，一行不写）")
    ap.add_argument("--skip-raw", action="store_true", help="跳过原文索引重建")
    ap.add_argument("--skip-warm", action="store_true", help="跳过温层→memories 重建")
    ap.add_argument("--json", action="store_true", help="只输出 JSON（给脚本用）")
    args = ap.parse_args()

    from services.B3_header_engine import ensure_schema
    if args.apply:
        # schema 对齐（补 staging 表等新表），幂等
        try:
            ensure_schema()
        except Exception as error:          # noqa: BLE001
            print(f"⚠️ schema 对齐失败（继续用现有结构）：{error}", file=sys.stderr)

    before = _rates()
    started = time.time()
    report = {"db": _db_path(), "apply": args.apply, "before": before}

    if not args.apply:
        # dry-run：只读，靠温层条目数给一个"重建后大概会是什么样"的参考
        from services.B2_warm_extract import load_all_warm_entries
        warm = load_all_warm_entries()
        report["warm_entries"] = len(warm)
        report["plan"] = ["raw_rebuild()（原文索引）", "index_warm()（温层→memories，走 staging）"]
        if not args.json:
            print(f"库文件：{report['db']}")
            print(f"重建前：{_fmt(before)}")
            print(f"温层条目：{len(warm)} 条 → 重建会把派生层按冷库+温层重算一遍")
            print("\n计划（dry-run，未写库；加 --apply 执行）：")
            for step in report["plan"]:
                print(f"  · {step}")
        else:
            print(json.dumps(report, ensure_ascii=False))
        return 0

    # ---------- 真重建 ----------
    details = {}
    if not args.skip_raw:
        from services.B3_header_engine import raw_rebuild
        t0 = time.time()
        details["raw"] = raw_rebuild()
        details["raw"]["elapsed_s"] = round(time.time() - t0, 2)
    if not args.skip_warm:
        from services.B3_header_engine.warm_indexer import index_warm
        t0 = time.time()
        details["warm"] = index_warm()
        details["warm"]["elapsed_s"] = round(time.time() - t0, 2)

    after = _rates()
    elapsed = round(time.time() - started, 2)
    report.update({"after": after, "elapsed_s": elapsed, "details": details})

    # ---------- 验收比对（WP1 §1.3 #4） ----------
    checks = {
        "行数不减少": after["rows"] >= before["rows"],
        "session_id 非空率不降": after["session_id"] + 1e-9 >= before["session_id"],
        "source_date 非空率不降": after["source_date"] + 1e-9 >= before["source_date"],
        "summary 非空率不降": after["summary"] + 1e-9 >= before["summary"],
    }
    staging_failed = bool((details.get("warm") or {}).get("batch_failed"))
    checks["提炼批次未整批失败"] = not staging_failed
    report["checks"] = checks
    report["ok"] = all(checks.values())

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=1))
        return 0 if report["ok"] else 1

    print(f"库文件：{report['db']}")
    print(f"重建前：{_fmt(before)}")
    print(f"重建后：{_fmt(after)}   （耗时 {elapsed}s）")
    for k, ok in checks.items():
        print(f"  {'PASS' if ok else 'FAIL'}  {k}")
    if staging_failed:
        print(f"\n⚠️ 提炼批次整批回滚：{(details.get('warm') or {}).get('error')}")
        print("   memories 未动（staging 保证），修好报错原因后重跑即可。")
    print("\n" + ("✅ 重建通过：派生层与重建前一致或更好" if report["ok"]
                  else "❌ 重建后出现下降 —— 先别接生产，用备份包里的 header.db 回滚并排查"))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
