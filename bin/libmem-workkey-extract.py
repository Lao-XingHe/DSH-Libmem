r"""workkey v2 · 本地模型辅助抽三元组（WP3.1，2026-12-04）

**它是什么**
============
WP3.1 要把沿革 work 键从「主题词」改成「对象 + 属性」，并只对「同对象 + 同属性 +
不同值 + 时间先后」建边。纯规则抽不出足够真边（实测最严规则 2~5 条），所以按交付书
允许的「LLM 可辅助，但人工确认」走到这一步：**本地 4B 当参谋**，抽「对象/属性/值」三元组，
下一步再由规则合成候选边、最后由人确认。

**边界（硬约束）**
==================
* 只读 `header.db`；不写库、不改 succession、不动交付路径；
* 只调**本机** llama.cpp（`127.0.0.1:8089`），不出网、不花钱；
* 模型输出只当**候选**：本脚本把三元组落 JSONL，后续 `bin/libmem-workkey-review.py`
  的候选边仍要人工确认才允许写库（ROADMAP 纪律 5）；
* 断点续跑：同 `--out` 再跑一次会跳过已抽过的 memory_id。

用法：
    python bin/libmem-workkey-extract.py                     # 528 条候选（含值 token）
    python bin/libmem-workkey-extract.py --limit 20          # 先试抽 20 条
    python bin/libmem-workkey-extract.py --all-summaries     # 1450 条全抽（更慢）

输出（默认 `scratch/libmem-wp/workkey-extract/`）：
    triples.jsonl   每行 {memory_id, date, summary, triples:[{对象,属性,值}], model}
    failures.jsonl  抽失败/解析失败的条目（不静默丢）
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sqlite3
import sys
import time
import urllib.request

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_OUT = os.path.join(PLUGIN_ROOT, "..", "scratch", "libmem-wp", "workkey-extract")
DB = os.path.join(PLUGIN_ROOT, "v2", "data", "index", "header.db")
API = "http://127.0.0.1:8089/v1/chat/completions"
MODEL = "Qwen3.5-4B-Q4_K_M"

PROMPT = (
    "任务：从记忆摘要里抽取「可取值的事实」三元组。只输出 JSON 数组。\n"
    "对象 = 具体东西（2-10字，如 守护进程 / 提示词策略 / 重排模型）；\n"
    "属性 = 这个对象的哪个可取值属性（尽量用这组词之一：版本 / 数量 / 频率 / 选型 / 开关 / "
    "路径 / 阈值 / 模型 / 配置 / 时间 / 其他）；\n"
    "值 = 摘要里明确写出的取值（如 每 3 小时 / v6 / bge-reranker-v2-m3）。\n"
    "规则：抽不出就输出 []；不许编造；不要解释；不要代码块。\n"
    "示例：\n摘要：将守护进程调度策略从 30 秒改为每 3 小时触发。\n"
    "输出：[{\"对象\":\"守护进程\",\"属性\":\"频率\",\"值\":\"每 3 小时\"}]\n\n"
    "摘要："
)


def _load_metrics():
    spec = importlib.util.spec_from_file_location(
        "libmem_metrics", os.path.join(PLUGIN_ROOT, "bin", "libmem-metrics.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _extract_json_array(text: str) -> list:
    s = (text or "").strip()
    s = re.sub(r"^```(?:json)?|```$", "", s, flags=re.M).strip()
    i, j = s.find("["), s.rfind("]")
    if i < 0 or j < i:
        return []
    try:
        data = json.loads(s[i:j + 1])
    except json.JSONDecodeError:
        return []
    out = []
    if not isinstance(data, list):
        return []
    for item in data:
        if not isinstance(item, dict):
            continue
        obj = str(item.get("对象") or "").strip()
        attr = str(item.get("属性") or "").strip()
        val = str(item.get("值") or "").strip()
        if not obj or not attr or not val:
            continue
        if len(obj) > 20 or len(attr) > 20 or len(val) > 40:
            continue
        out.append({"对象": obj, "属性": attr, "值": val})
    return out


def ask(summary: str, timeout: int = 120):
    body = {
        "model": MODEL,
        "messages": [{"role": "user", "content": PROMPT + summary}],
        "temperature": 0, "max_tokens": 400, "stream": False,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    req = urllib.request.Request(API, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    raw = json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode())
    content = raw["choices"][0]["message"].get("content") or ""
    return _extract_json_array(content), round(time.time() - t0, 2)


def load_candidates(all_summaries: bool) -> list[dict]:
    M = _load_metrics()
    conn = sqlite3.connect("file:%s?mode=ro" % DB.replace("\\", "/"), uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT memory_id, summary, source_date FROM memories "
            "WHERE TRIM(COALESCE(summary,''))<>'' ORDER BY source_date, memory_id")]
    finally:
        conn.close()
    if all_summaries:
        return rows
    return [r for r in rows if M.value_tokens(r["summary"])]


def main() -> int:
    ap = argparse.ArgumentParser(description="workkey v2 三元组抽取（本地模型辅助）")
    ap.add_argument("--out", default=os.path.abspath(DEFAULT_OUT))
    ap.add_argument("--limit", type=int, default=0, help="只抽前 N 条（0=全部候选）")
    ap.add_argument("--all-summaries", action="store_true", help="不筛候选，全部有摘要的都抽")
    ap.add_argument("--model", default=MODEL)
    ap.add_argument("--timeout", type=int, default=120)
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    trips_path = os.path.join(args.out, "triples.jsonl")
    fail_path = os.path.join(args.out, "failures.jsonl")
    done = set()
    if os.path.exists(trips_path):
        for line in open(trips_path, encoding="utf-8"):
            try:
                done.add(json.loads(line)["memory_id"])
            except Exception:                    # noqa: BLE001 - 坏行跳过不重跑全部
                continue

    cands = load_candidates(args.all_summaries)
    todo = [r for r in cands if r["memory_id"] not in done]
    if args.limit > 0:
        todo = todo[: args.limit]
    print(f"候选 {len(cands)} 条；已抽 {len(done)} 条；本轮待抽 {len(todo)} 条", flush=True)

    ok = fail = empty = 0
    t_start = time.time()
    with open(trips_path, "a", encoding="utf-8") as ft, open(fail_path, "a", encoding="utf-8") as ff:
        for i, r in enumerate(todo, 1):
            try:
                triples, sec = ask(r["summary"], args.timeout)
                rec = {"memory_id": r["memory_id"], "date": r["source_date"] or "",
                       "summary": r["summary"], "triples": triples,
                       "model": args.model, "seconds": sec}
                ft.write(json.dumps(rec, ensure_ascii=False) + "\n")
                ft.flush()
                ok += 1
                if not triples:
                    empty += 1
            except Exception as error:           # noqa: BLE001 - 单条失败不拖垮整批
                fail += 1
                ff.write(json.dumps({"memory_id": r["memory_id"],
                                     "error": f"{type(error).__name__}: {error}"},
                                    ensure_ascii=False) + "\n")
                ff.flush()
            if i % 20 == 0:
                el = time.time() - t_start
                print(f"  {i}/{len(todo)}  ok={ok} empty={empty} fail={fail} "
                      f"（{el:.0f}s，约 {el/i:.2f}s/条）", flush=True)
    print(f"完成：ok={ok}（其中抽不出三元组 {empty}）fail={fail}；输出 {trips_path}", flush=True)
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
