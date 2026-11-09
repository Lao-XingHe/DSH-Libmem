"""导入对话到冷库（给「DeepSeek 历史导入」铺路）。

默认 **dry-run**：只统计，不写盘。加 --apply 才写。

支持的输入格式（自动判断，也可用 --format 指定）：
  pairs-json   JSON 数组，或 {"conversations": [...]}，每条 {user, assistant[, date]}
  pairs-jsonl  一行一个 {user, assistant[, date]}（DeepSeek 导出的适配器吐这个格式）
  cold-jsonl   已有的冷库格式：{id, time, user, assistant}

写入格式与 `B1.record_conversation` 一致：{id, time, user, assistant}，
按 `date` 落到 data/cold_vault/<date>.jsonl（只追加，不改不删）。

去重：按 (user + assistant) 归一化后的 md5 判重，**对全库**（不只是当天文件），
所以重复跑同一批文件不会产生重复条目。

用法：
    python bin/libmem-import.py --file export.json                  # 先看统计
    python bin/libmem-import.py --file export.json --apply          # 真写入
    python bin/libmem-import.py --file export.json --apply --extract # 写完顺手触发温提炼
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import urllib.request
from datetime import datetime

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
V2 = os.path.join(PLUGIN_ROOT, "v2")
VAULT = os.path.join(V2, "data", "cold_vault")
MIN_USER_CHARS = 10          # 与 watch-status 里 watcher.min_user_chars 一致
MIN_ASSISTANT_CHARS = 15     # 与 B2 的 _is_error_response 门槛一致


def norm(text: str) -> str:
    t = (text or "").replace("\r\n", "\n").strip().lower()
    return re.sub(r"\s+", " ", t)


def fingerprint(user: str, assistant: str) -> str:
    return hashlib.md5((norm(user) + "\n" + norm(assistant)).encode("utf-8")).hexdigest()


def load_existing() -> set[str]:
    seen = set()
    if not os.path.isdir(VAULT):
        return seen
    for name in os.listdir(VAULT):
        if not name.endswith(".jsonl"):
            continue
        try:
            with open(os.path.join(VAULT, name), encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        e = json.loads(line)
                    except Exception:
                        continue
                    seen.add(fingerprint(e.get("user", ""), e.get("assistant", "")))
        except Exception as exc:
            print(f"  ⚠ 读 {name} 失败（跳过）: {exc}")
    return seen


def detect_format(path: str, hint: str) -> str:
    if hint != "auto":
        return hint
    if path.endswith(".jsonl"):
        return "pairs-jsonl"
    with open(path, encoding="utf-8") as f:
        head = f.read(4096)
    try:
        data = json.loads(open(path, encoding="utf-8").read())
    except Exception:
        return "pairs-jsonl"
    sample = data[0] if isinstance(data, list) and data else (
        (data.get("conversations") or [{}])[0] if isinstance(data, dict) else {})
    if isinstance(sample, dict) and "user" in sample and "assistant" in sample:
        return "pairs-json"
    if isinstance(sample, dict) and ("user_message" in sample or "userMessage" in sample):
        return "cold-json"
    return "pairs-json"


def load_records(path: str, fmt: str) -> list[dict]:
    if fmt in ("pairs-json",):
        data = json.load(open(path, encoding="utf-8"))
        if isinstance(data, dict):
            data = data.get("conversations") or data.get("data") or []
        return data
    if fmt == "cold-json":
        data = json.load(open(path, encoding="utf-8"))
        return data if isinstance(data, list) else data.get("entries", [])
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def pick(rec: dict) -> tuple[str, str, str]:
    user = rec.get("user") or rec.get("user_message") or rec.get("userMessage") or ""
    assist = (rec.get("assistant") or rec.get("assistant_message")
              or rec.get("assistantMessage") or "")
    stamp = rec.get("time") or rec.get("date") or rec.get("created_at") or ""
    day = ""
    if stamp:
        try:
            day = datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).date().isoformat()
        except Exception:
            m = re.match(r"(\d{4}-\d{2}-\d{2})", str(stamp))
            day = m.group(1) if m else ""
    return user, assist, day


def trigger_extract() -> None:
    req = urllib.request.Request(
        "http://127.0.0.1:8768/tool",
        data=json.dumps({"name": "memory_extract", "args": {}}).encode("utf-8"),
        headers={"content-type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            print("  温提炼已触发:", resp.read().decode("utf-8")[:120])
    except Exception as exc:
        print(f"  ⚠ 触发温提炼失败（不影响已导入的数据）: {exc}")


def main() -> int:
    ap = argparse.ArgumentParser(description="导入对话到冷库")
    ap.add_argument("--file", required=True)
    ap.add_argument("--format", default="auto",
                    choices=["auto", "pairs-json", "pairs-jsonl", "cold-json"])
    ap.add_argument("--date", default="", help="没有时间戳时落到哪一天（默认今天）")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--extract", action="store_true")
    args = ap.parse_args()

    if not os.path.exists(args.file):
        print(f"❌ 找不到 {args.file}")
        return 2
    fmt = detect_format(args.file, args.format)
    records = load_records(args.file, fmt)
    print(f"读入 {len(records)} 条（格式判定: {fmt}）")

    seen = load_existing()
    today = args.date or datetime.now().date().isoformat()
    stats = {"empty": 0, "short": 0, "dupe": 0, "ok": 0}
    pending: dict[str, list[dict]] = {}

    for rec in records:
        if not isinstance(rec, dict):
            stats["empty"] += 1
            continue
        user, assist, day = pick(rec)
        if not user.strip() or not assist.strip():
            stats["empty"] += 1
            continue
        if len(user.strip()) < MIN_USER_CHARS or len(assist.strip()) < MIN_ASSISTANT_CHARS:
            stats["short"] += 1
            continue
        fp = fingerprint(user, assist)
        if fp in seen:
            stats["dupe"] += 1
            continue
        seen.add(fp)
        stats["ok"] += 1
        target = day or today
        pending.setdefault(target, []).append({
            "id": datetime.now().strftime("%H%M%S%f")[:12],
            "time": datetime.now().isoformat(),
            "user": user,
            "assistant": assist,
        })

    print(f"  空/缺字段 {stats['empty']} · 过短 {stats['short']} · 重复 {stats['dupe']} "
          f"· 可导入 {stats['ok']}")
    for day, rows in sorted(pending.items()):
        print(f"    {day}: {len(rows)} 条")

    if not args.apply:
        print("\n（dry-run，没有写盘。确认无误后加 --apply）")
        return 0

    os.makedirs(VAULT, exist_ok=True)
    written = 0
    for day, rows in sorted(pending.items()):
        path = os.path.join(VAULT, f"{day}.jsonl")
        with open(path, "a", encoding="utf-8", newline="\n") as f:
            for row in rows:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
                written += 1
    print(f"\n✅ 已写入 {written} 条到 {VAULT}")
    print("   下一步：温提炼会自动跑（冷库轮询每 10 分钟），也可以现在手动触发 --extract")
    if args.extract:
        trigger_extract()
    return 0


if __name__ == "__main__":
    sys.exit(main())
