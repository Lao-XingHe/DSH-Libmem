"""做梦模式（dream）：让 4B 小模型**复审馆藏目录**，提出二级类目改进方案。

为什么需要
----------
二级类目是「半通用」的：新库靠通用骨架，数据多了才长出自己的私人小类。
但自动生成的小类会随着数据增长变得重叠/含混（例如"检索与索引"和"架构与设计"
边界模糊）。图书馆的解法是**定期复审目录**；这里是让本地小模型当"参谋"：
每类抽样本 + 现有小类名 → 提出合并/改名/新增，**默认只出报告，不自动改库**。

设计纪律
--------
* 只读数据库；默认 dry-run，`--write-proposal` 只写一个 proposal 文件给人看；
* 不自动改分类：分类是长期结构，模型只提建议（和 B2 提炼的"协议校验"同一条思路：
  模型产出必须过协议/人工这道关）；
* 每类样本 ≤ N 条（默认 8），避免 prompt 过长把 4B 上下文挤爆。

用法：
    python bin/dream-catalog.py                        # 全部类目，只看报告
    python bin/dream-catalog.py --class 软件与代码      # 只看一个类
    python bin/dream-catalog.py --write-proposal        # 额外落一份 dream-proposal.json
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import urllib.request

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(PLUGIN_ROOT, "v2", "data", "index", "header.db")
LLM = "http://127.0.0.1:8089/v1/chat/completions"
MODEL = "Qwen3.5-4B-Q4_K_M"

PROMPT = """你是图书馆编目员，正在复审一个"个人馆藏"的二级类目。
一级类目：{cls}
现有二级类目：{subs}
该类的 {n} 条样本（摘要）：
{items}

请判断现有二级类目是否需要调整，只输出 JSON：
{{
  "keep": ["保留的旧名"],
  "rename": [{{"from": "旧名", "to": "新名", "why": "一句话"}}],
  "add": [{{"name": "新小类名", "terms": ["判定词1", "判定词2"], "why": "一句话"}}],
  "merge": [{{"into": "合并到哪个", "from": ["被合并的旧名"], "why": "一句话"}}]
}}
要求：小类名必须是人一眼能懂的短词；不要新增一级类目；没有要改的就返回空数组。
只输出 JSON，不要解释。"""


def call_llm(prompt: str, timeout: int = 180) -> str:
    body = json.dumps({"model": MODEL,
                       "messages": [{"role": "user", "content": prompt}],
                       "max_tokens": 700, "temperature": 0.2, "stream": False,
                       "chat_template_kwargs": {"enable_thinking": False}}).encode("utf-8")
    req = urllib.request.Request(LLM, data=body,
                                 headers={"content-type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    msg = data["choices"][0]["message"]
    return (msg.get("content") or msg.get("reasoning_content") or "").strip()


def parse_json(text: str) -> dict:
    t = text.strip()
    if t.startswith("```"):
        t = t.strip("`")
        t = t[t.find("{"):]
    i, j = t.find("{"), t.rfind("}")
    if i >= 0 and j > i:
        try:
            return json.loads(t[i:j + 1])
        except Exception:
            return {}
    return {}


def main() -> int:
    ap = argparse.ArgumentParser(description="做梦模式：复审二级类目")
    ap.add_argument("--class", dest="cls", default="")
    ap.add_argument("--sample", type=int, default=8)
    ap.add_argument("--write-proposal", action="store_true")
    args = ap.parse_args()

    if not os.path.exists(DB):
        print(f"❌ 找不到索引库: {DB}")
        return 2
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    classes = [r[0] for r in con.execute(
        "SELECT class, count(*) FROM descriptions GROUP BY class ORDER BY count(*) DESC")]
    if args.cls:
        classes = [c for c in classes if c == args.cls]
    proposals = {}
    for cls in classes:
        subs = [r[0] for r in con.execute(
            "SELECT sub_class, count(*) n FROM descriptions WHERE class=? "
            "AND sub_class IS NOT NULL AND sub_class!='' GROUP BY sub_class ORDER BY n DESC", (cls,))]
        items = [r[0] for r in con.execute(
            "SELECT summary FROM descriptions d JOIN items i ON i.item_id=d.item_id "
            "WHERE d.class=? ORDER BY i.created_at DESC LIMIT ?", (cls, args.sample))]
        if len(items) < 3:
            continue
        prompt = PROMPT.format(cls=cls, subs="、".join(subs) or "（无）",
                               n=len(items), items="\n".join(f"- {x[:80]}" for x in items))
        print(f"[{cls}] 现有二级 {len(subs)} 个，样本 {len(items)} 条 → 问 4B …", flush=True)
        try:
            raw = call_llm(prompt)
            prop = parse_json(raw)
        except Exception as error:  # noqa: BLE001
            print(f"  ⚠ 模型调用失败（跳过）: {error}")
            continue
        if not prop:
            print("  ⚠ 返回不是 JSON，原文:", raw[:160])
            continue
        proposals[cls] = prop
        for key in ("keep", "rename", "add", "merge"):
            val = prop.get(key) or []
            if val:
                print(f"  {key}: {json.dumps(val, ensure_ascii=False)[:220]}")
    con.close()

    if args.write_proposal and proposals:
        path = os.path.join(PLUGIN_ROOT, "v2", "dream-proposal.json")
        json.dump(proposals, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print(f"\n提案已写入 {path}（人工确认后再改 class_lexicon.yaml / 代码里的 SUB_CLASS_RULES）")
    else:
        print("\n（只出报告，没写任何文件。加 --write-proposal 落提案）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
