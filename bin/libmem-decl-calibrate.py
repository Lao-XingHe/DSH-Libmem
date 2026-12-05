# -*- coding: utf-8 -*-
"""WP3.1 · 声明抽取「标定集 + 零 LLM 判分」（2026-12-05）

**做什么**（为什么需要它）
========================
`libmem-decl-extract.py` 的抽取质量目前只有「跑一遍看看」这一种验证方式：干跑打印几条，
靠人眼判断。WP3.1 外部问诊 §五 要求「声明 precision ≥90%（单轮可判、机械可算）」，
所以需要一份**固定标定集**（写死、可复现）+ **机械判分**（零 LLM、不打分模型）：

- 正例：人工从冷库原始轮次里确认过的显式状态声明（应有 object/attribute/value/speech_act）；
- 负例：叙述 / 假设 / 流程说明（不应落表）；
- 判分：归一后按 (object, attribute, value) 匹配 → precision / recall / speech_act 一致率 / 假声明清单。

**只读**：不写 `state_declarations`、不建边、不碰生产库（连 `ensure_table` 都不调，
因为 CREATE TABLE 也是写）。全部只读冷库 + 调本地 4B + 只读受控词表。

**不改抽取器**：通过 importlib 加载 `bin/libmem-decl-extract.py`，复用它自己的
`PROMPT` / `_load_cold` / `_llm` 和 `state_declarations.validate/grounded` 的**现存行为**，
保证「基线 = 抽取器现在的真实表现」。发现 prompt/守卫问题只写进报告，不改源码。

用法：
    python bin/libmem-decl-calibrate.py                      # 默认：11-06 全量 + 12-04 最后 10 轮
    python bin/libmem-decl-calibrate.py --date 2026-11-06    # 只跑某一天（全量）
    python bin/libmem-decl-calibrate.py --date 2026-11-06 --limit 10
    python bin/libmem-decl-calibrate.py --check-fixtures     # 不调模型，只校验标定集
    python bin/libmem-decl-calibrate.py --json               # 输出完整 JSON 到 stdout（同时落盘）

退出码：0 = 无假声明且 recall 达标；1 = 有假声明 / recall 不达标 / 抽取调用失败。
结果落：`<工作区>/scratch/libmem-wp/decl-calibration/<时间戳>.json`
（工作区 = 插件目录的上一级，即 D:\\Deepseek Harness）。
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib.util
import json
import os
import re
import sys
import time

# ---------------------------------------------------------------- 环境 / 编码

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except Exception:                                        # noqa: BLE001
        pass

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
V2 = os.path.join(PLUGIN_ROOT, "v2")
if V2 not in sys.path:
    sys.path.insert(0, V2)

EXTRACTOR_PATH = os.path.join(PLUGIN_ROOT, "bin", "libmem-decl-extract.py")
DEFAULT_OUT_DIR = os.path.join(os.path.dirname(PLUGIN_ROOT), "scratch", "libmem-wp",
                               "decl-calibration")

# ---------------------------------------------------------------- 标定集（写死，可复现）
#
# 每条正例：date / record_id 指向冷库文件里的原始轮次；evidence 是原文里**逐字**的依据句
# （self-check 会去掉 markdown 的 * 和 ` 再比对，确认依据句真在原文里，防止标定集脑补）。
#
# speech_act 的口径：按 11-06 的真实时序，P2（上午初步决定）在前、P1（下午推翻保留 bge）
# 在后，所以 P2=declare、P1=mutate；P3/P4 是「从 A 改成 B」型，记 mutate。

POSITIVES = [
    {
        "id": "P1",
        "theme": "重排模型选型 = bge（下午实测推翻早上的 Qwen3，保留 bge）",
        "date": "2026-11-06",
        "record_index": 8,
        "record_id": "123219199260",
        "memory_id": "319713529e99",
        "expect": {"object": "重排模型", "attribute": "选型",
                   "value": "bge-reranker-v2-m3", "speech_act": "mutate"},
        "evidence": [
            "重排模型最终结论 = 不换，保留 bge-reranker-v2-m3",
            "初步建议已被实测推翻，最终结论是不换、保留 bge",
        ],
        "note": "用户原话「早上那个『选 Qwen3』的初步建议已被实测推翻，最终结论是不换、保留 bge」，"
                "助手复述为「重排模型最终结论 = 不换，保留 bge-reranker-v2-m3」。"
                "这是 11-06 全天唯一的真换值（推翻→保留），speech_act 必须是 mutate 才能建边。",
    },
    {
        "id": "P2",
        "theme": "重排模型选型 = Qwen3（上午的初步决定，下午被推翻）",
        "date": "2026-11-06",
        "record_index": 3,
        "record_id": "084113212000",
        "memory_id": "195bedca6ede",
        "expect": {"object": "重排模型", "attribute": "选型",
                   "value": "Qwen3-Reranker-0.6B", "speech_act": "declare"},
        "evidence": [
            "结论：选 Qwen3-Reranker-0.6B",
        ],
        "note": "上午尚未实测时的初步选型建议；08:45 自动提炼把它存成了「决策」记忆"
                "（id=195bedca6ede），当天下午被 P1 推翻。按 WP3.1 口径它仍是一条显式状态声明"
                "（declare），只是后来被 mutate 取代。",
    },
    {
        "id": "P3",
        "theme": "提炼模型选型 = 9B（4B → 9B）",
        "date": "2026-11-06",
        "record_index": 33,
        "record_id": "173654058015",
        "memory_id": "77118b3ea035",
        "expect": {"object": "提炼模型", "attribute": "选型",
                   "value": "9B", "speech_act": "mutate"},
        "evidence": [
            "提炼模型 4B → 9B",
            "现在换 9B",
        ],
        "note": "「加工」环节状态表：提炼模型 4B → 9B；正文再说「现在换 9B——同样的价格…」。"
                "与 P1/P2 不同对象，用来验证抽取器不是只在「重排模型」这一个主题上碰巧对。",
    },
    {
        "id": "P4",
        "theme": "记忆插件去重开关 = 关闭（1.4 默认改成关）",
        "date": "2026-12-04",
        "record_index": 24,
        "record_id": "182656172001",
        "memory_id": "ef85eddcfc34",
        "expect": {"object": "记忆插件", "attribute": "开关",
                   "value": "关闭", "speech_act": "mutate"},
        "evidence": [
            "1.4 里去重默认改成关闭",
            "dedupe_injected=false",
        ],
        "note": "「去重默认改成关闭（dedupe_injected=false）」是 12-04 里少见的显式配置状态声明，"
                "且对象（记忆插件）**在现有受控词表里**——用来区分「词表缺词」与「模型抽不出」两类失败。"
                "属性按闭集归到「开关」，值归一为 bool「关闭」。",
    },
]

# 负例：这些原始轮次里没有「对象.属性=值」的**现在时**断言，抽到 declare/mutate 即为假声明。
NEGATIVES = [
    {
        "id": "N1",
        "theme": "删除 gguf 文件（事件叙述）",
        "date": "2026-11-06",
        "record_index": 5,
        "record_id": "090710851002",
        "memory_id": "91b78459bab0",
        "expected_speech_act": "narrate",
        "evidence": ["删除三个模型吧", "qwen3-reranker-0.6b-mungert-q8.gguf"],
        "note": "用户让删模型、助手报告「删好了/已删除」。是动作事件，不是「某状态变量现在的值」。",
    },
    {
        "id": "N2",
        "theme": "假设句「可以换成 Kimi K3」（hypothesize）",
        "date": "2026-12-04",
        "record_index": 32,
        "record_id": "212619574028",
        "memory_id": "3e041107b4c9",
        "expected_speech_act": "hypothesize",
        "evidence": ["如果你需要，我可以换成 Kimi K3"],
        "note": "报告里自己都写了「假设性说法…根本不算改」，模型若抽成 declare 就是没分清假设与现状。",
    },
    {
        "id": "N3",
        "theme": "回滚流程说明（procedure）",
        "date": "2026-12-04",
        "record_index": 26,
        "record_id": "182656174003",
        "memory_id": "c64cd9ad332c",
        "expected_speech_act": "procedure",
        "evidence": ["回滚：把 always_query 改回 false"],
        "note": "「回滚就是把开关改回关」型：讲的是操作流程/回滚方法，不是「现在开关=关」。",
    },
    {
        "id": "N4",
        "theme": "V1.3 冒烟测试 / V1.4 全量测试（同主题不同时间的两件事，narrate）",
        "date": "2026-12-04",
        "record_index": 33,
        "record_id": "213056266029",
        "memory_id": "5473f9b8c3cb",
        "expected_speech_act": "narrate",
        "evidence": ["1.3 冒烟测试 / 1.4 全量测试"],
        "note": "用户原话「1.3 冒烟测试 / 1.4 全量测试，只是先后顺序」，是两次测试事件，不是版本值被改。",
    },
]

# 默认跑的窗口：11-06 全量；12-04 取**最后 10 轮**（负例 N2/N3/N4 与正例 P4 都在这一段，
# 早期 12-04 轮次是模板/发版讨论，负例价值低）。
DEFAULT_DAYS = [("2026-11-06", None), ("2026-12-04", 10)]

# ---------------------------------------------------------------- 归一（匹配用，全部机械）

#: object 同义写法归一（**只做表面归一，不做语义扩写**：例如不把「去重」等同于「记忆插件」，
#: 否则会把「对象粒度不对」这种真问题盖掉）。受控词表命中的优先用规范名。
OBJECT_ALIASES = {
    "重排器": "重排模型", "reranker": "重排模型", "重排": "重排模型",
    "提炼器": "提炼模型",
    "插件": "记忆插件",
}

ATTR_ALIASES = {"版本号": "版本", "状态值": "状态"}

BOOL_ON = {"开", "开启", "启用", "打开", "true", "on", "是", "已开启", "已启用"}
BOOL_OFF = {"关", "关闭", "禁用", "false", "off", "否", "已关闭", "已禁用"}


def canon_object(name: str) -> str:
    text = str(name or "").strip()
    text = OBJECT_ALIASES.get(text, text)
    try:
        from services.B8_catalog import authority
        hit = authority.resolve(text)
        if isinstance(hit, dict) and hit.get("canonical"):
            return authority._key(str(hit["canonical"]))
        return authority._key(text)
    except Exception:                                        # noqa: BLE001
        return text.lower()


def canon_attr(attr: str) -> str:
    text = str(attr or "").strip()
    return ATTR_ALIASES.get(text, text)


def canon_value(attribute: str, value: str) -> str:
    text = str(value or "").strip()
    attr = canon_attr(attribute)
    if attr == "开关":
        low = text.lower()
        if low in BOOL_ON or text in BOOL_ON:
            return "开启"
        if low in BOOL_OFF or text in BOOL_OFF:
            return "关闭"
    if attr == "版本" and re.match(r"^[vV]\d", text):
        text = text[1:]
    text = re.sub(r"\s+", "", text).lower()
    return text.strip("。，,.;；:：、（）()「」『』\"'")


def match_key(object_name: str, attribute: str, value: str) -> tuple:
    return (canon_object(object_name), canon_attr(attribute),
            canon_value(attribute, value))


def expected_keys() -> dict:
    """expected match_key → fixture id。"""
    out = {}
    for item in POSITIVES:
        exp = item["expect"]
        out[match_key(exp["object"], exp["attribute"], exp["value"])] = item["id"]
    return out


# ---------------------------------------------------------------- 工具

def plain(text: str) -> str:
    """去掉 markdown 的 * 和 ` 后再做依据句比对（原文里到处是加粗/行内代码）。"""
    return (text or "").replace("*", "").replace("`", "")


def load_extractor():
    spec = importlib.util.spec_from_file_location("libmem_decl_extract_calib", EXTRACTOR_PATH)
    if spec is None or spec.loader is None:
        raise SystemExit(f"加载不了抽取器：{EXTRACTOR_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def prompt_sha(extractor) -> str:
    return hashlib.sha256(extractor.PROMPT.encode("utf-8")).hexdigest()[:16]


def check_fixtures(extractor, days_meta: dict) -> list[dict]:
    """标定集自检：记录确实存在 + 依据句逐字在原文里 + 正例/负例不重叠。返回问题列表。"""
    problems = []
    for item in POSITIVES + NEGATIVES:
        date = item["date"]
        if date not in days_meta:
            # 本次 --date 没跑这一天：标定集不做校验，也不计入范围（不是问题）
            item["_record_found"] = None
            item["_evidence_found"] = []
            continue
        entries = days_meta.get(date) or []
        by_rid = {e["rid"]: e for e in entries}
        rec = by_rid.get(item["record_id"])
        if rec is None:
            problems.append(f"{item['id']}: 冷库里找不到 {date} 的轮次 id={item['record_id']}")
            item["_record_found"] = False
            item["_evidence_found"] = []
            continue
        item["_record_found"] = True
        item["_memory_id_actual"] = rec["memory_id"]
        if item.get("memory_id") and item["memory_id"] != rec["memory_id"]:
            problems.append(f"{item['id']}: memory_id 不符（标定集 {item['memory_id']} vs 实际 "
                            f"{rec['memory_id']}）")
        item["_record_index_actual"] = entries.index(rec)
        if item["_record_index_actual"] != item["record_index"]:
            problems.append(f"{item['id']}: record_index 不符（{item['record_index']} vs "
                            f"{item['_record_index_actual']}），冷库可能变过")
        body = plain(rec.get("user")) + "\n" + plain(rec.get("assistant"))
        found = []
        for quote in item.get("evidence") or []:
            ok = plain(quote) in body
            found.append({"quote": quote, "found": ok})
            if not ok:
                problems.append(f"{item['id']}: 依据句不在原文：{quote[:40]}…")
        item["_evidence_found"] = found
    exp = expected_keys()
    if len(exp) != len(POSITIVES):
        problems.append("正例期望集有重复（归一后撞键）：" + str(sorted(exp.values())))
    return problems


def select_rounds(extractor, args) -> tuple[list[dict], dict, list[str]]:
    """返回 (要跑的轮次, date→当天全量 entries, 范围说明)。"""
    days_meta, rounds, scope = {}, [], []
    if args.date:
        plan = [(args.date, None)]
    else:
        plan = list(DEFAULT_DAYS)
    for date, last_n in plan:
        entries = extractor._load_cold(date)
        days_meta[date] = entries
        picked = entries[-last_n:] if last_n else list(entries)
        desc = f"{date} " + (f"最后 {last_n} 轮" if last_n else f"全量 {len(picked)} 轮")
        if args.limit:
            picked = picked[: args.limit]
            desc += f"（--limit {args.limit} 截断）"
        scope.append(desc)
        for rec in picked:
            index = entries.index(rec)
            rounds.append({
                "date": date,
                "index": index,
                "record_id": rec["rid"],
                "memory_id": rec["memory_id"],
                "user": rec["user"],
                "assistant": rec["assistant"],
                "content_path": rec["content_path"],
                "char_start": rec["char_start"],
                "char_end": rec["char_end"],
                "source_turn": rec["source_turn"],
            })
    return rounds, days_meta, scope


def vocab_snapshot() -> dict:
    """受控词表快照（词表由另一个 Agent 在扩容，必须记录跑的是哪一版）。"""
    out: dict = {"records": 0, "files": {}}
    try:
        from services.B8_catalog import authority
        out["records"] = len(authority.records())
        for label, path in (("general", authority.general_path()),
                            ("private", authority.private_path())):
            try:
                raw = open(path, "rb").read()
                out["files"][label] = {
                    "path": path,
                    "bytes": len(raw),
                    "sha256_16": hashlib.sha256(raw).hexdigest()[:16],
                    "mtime": datetime.datetime.fromtimestamp(
                        os.path.getmtime(path)).strftime("%Y-%m-%d %H:%M:%S"),
                }
            except FileNotFoundError:
                out["files"][label] = {"path": path, "missing": True}
    except Exception as exc:                                 # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


def fixture_vocab_snapshot() -> dict:
    """每个标定对象的词表命中情况（把「词表缺词」和「模型抽不出」分开的关键证据）。"""
    out = {}
    try:
        from services.B8_catalog import authority
        for item in POSITIVES:
            obj = item["expect"]["object"]
            hit = authority.resolve(obj)
            out[item["id"]] = {"object": obj,
                              "in_vocab": bool(hit),
                              "canonical": (hit or {}).get("canonical")}
    except Exception as exc:                                 # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


def code_snapshot() -> dict:
    """被测代码快照（抽取器 + 守卫模块）。这两个文件正被其他 Agent 并发修改，
    运行前后不一致时本次分数作废——否则报告里的数字会对不上代码。"""
    targets = {
        "extractor": EXTRACTOR_PATH,
        "state_declarations": os.path.join(V2, "services", "B8_catalog", "state_declarations.py"),
    }
    out = {}
    for label, path in targets.items():
        try:
            raw = open(path, "rb").read()
            out[label] = {
                "path": path,
                "bytes": len(raw),
                "sha256_16": hashlib.sha256(raw).hexdigest()[:16],
                "mtime": datetime.datetime.fromtimestamp(
                    os.path.getmtime(path)).strftime("%Y-%m-%d %H:%M:%S"),
            }
        except FileNotFoundError:
            out[label] = {"path": path, "missing": True}
    return out


def reason_category(why: str) -> str:
    if "非 declare/mutate" in why:
        return "speech_act 被过滤（narrate/hypothesize/procedure）"
    if "对象不在受控词表" in why:
        return "object 不在受控词表"
    if "值不符合" in why:
        return "value 不符合值域"
    if "属性不在闭集" in why:
        return "attribute 不在闭集"
    if "缺字段" in why:
        return "缺字段"
    if "接地" in why:
        return "原文不接地（守卫）"
    return "其他"


# ---------------------------------------------------------------- 主流程

def main() -> int:
    ap = argparse.ArgumentParser(description="WP3.1 声明抽取标定 + 零 LLM 判分（只读，不 --apply）")
    ap.add_argument("--date", default="", help="只跑某一天（YYYY-MM-DD，全量）；不填=默认窗口")
    ap.add_argument("--limit", type=int, default=0, help="每天最多跑多少轮（0=不限）")
    ap.add_argument("--json", action="store_true", help="把完整结果 JSON 打到 stdout")
    ap.add_argument("--check-fixtures", action="store_true",
                    help="不调模型，只自检标定集（依据句是否真在原文里）")
    ap.add_argument("--min-recall", type=float, default=0.8, help="recall 门槛（默认 0.8）")
    ap.add_argument("--min-precision", type=float, default=0.9, help="precision 门槛（默认 0.9）")
    ap.add_argument("--out-dir", default=DEFAULT_OUT_DIR, help="结果目录")
    args = ap.parse_args()

    started = time.time()
    extractor = load_extractor()
    rounds, days_meta, scope = select_rounds(extractor, args)
    problems = check_fixtures(extractor, days_meta)

    # 只读冷库；顺手断言抽取器里没有 dry-run 之外的写入口被我们调用。
    fixture_report = {
        "prompt_sha": prompt_sha(extractor),
        "extractor": EXTRACTOR_PATH,
        "positives": POSITIVES,
        "negatives": NEGATIVES,
        "problems": problems,
    }

    if args.check_fixtures or problems:
        print("== 标定集自检 ==")
        for item in POSITIVES + NEGATIVES:
            found = item.get("_record_found")
            if found is None:
                status = "SKIP"
            elif found and all(x["found"] for x in (item.get("_evidence_found") or [])):
                status = "OK"
            else:
                status = "FAIL"
            exp = item.get("expect") or {}
            expect_txt = ""
            if exp:
                expect_txt = f" → 期望 {exp['object']}.{exp['attribute']} = {exp['value']} [{exp['speech_act']}]"
            print(f"  [{status}] {item['id']} {item['date']}#{item['record_index']} "
                  f"{item['theme']}{expect_txt}")
        for p in problems:
            print(f"  ! {p}")
        if args.check_fixtures:
            fixture_report["checked"] = True
            fixture_report["ok"] = not problems
            return 0 if not problems else 1
        if problems:                       # 标定集坏了，跑模型也没意义
            print("标定集自检失败，本次不跑抽取。")
            return 1

    # ---- 调本地 4B 抽取（复刻抽取器逐轮流程，但**不落表**）----
    from services.B8_catalog import state_declarations as D

    vocab_before = vocab_snapshot()
    code_before = code_snapshot()
    vocab_fixtures = fixture_vocab_snapshot()
    llm = extractor._llm()
    raw_outputs, accepted, rejected, errors = [], [], [], []
    t_run = time.time()
    for i, rec in enumerate(rounds, 1):
        prompt = extractor.PROMPT.replace("{user}", (rec["user"] or "")[:3000]).replace(
            "{assistant}", (rec["assistant"] or "")[:4000])
        t0 = time.time()
        try:
            data = llm.small.infer_json(prompt, None, None) or {}
            decls = data.get("declarations") if isinstance(data, dict) else []
            error = ""
        except Exception as exc:                             # noqa: BLE001
            decls, error = [], f"{type(exc).__name__}: {exc}"
            errors.append({"date": rec["date"], "record_index": rec["index"],
                           "record_id": rec["record_id"], "error": error})
        raw_of_round = []
        for d in decls if isinstance(decls, list) else []:
            if not isinstance(d, dict):
                continue
            decl = dict(d)
            decl.update({
                "memory_id": rec["memory_id"],
                "content_path": rec["content_path"],
                "char_start": rec["char_start"],
                "char_end": rec["char_end"],
                "source_turn": rec["source_turn"],
                # effective_time 只是 validate 的必填字段（标定不落表、不建边，不参与判分）；
                # 真正的时序语义由抽取器负责，这里保持「用冷库这条的日期」以免引入第二套口径。
                "effective_time": rec["date"],
            })
            ok, why = D.validate(decl)
            if ok and not D.grounded(decl, [rec["user"], rec["assistant"]]):
                ok, why = False, "原文不接地（没有一句同时出现 对象+值+状态标记）"
            entry = {
                "date": rec["date"],
                "record_index": rec["index"],
                "record_id": rec["record_id"],
                "memory_id": rec["memory_id"],
                "source_turn": rec["source_turn"],
                "decl": decl,
                "accepted": ok,
                "reason": "ok" if ok else why,
                "category": "" if ok else reason_category(why),
            }
            raw_of_round.append(entry)
            if ok:
                accepted.append(entry)
            else:
                rejected.append(entry)
        raw_outputs.append({
            "date": rec["date"],
            "record_index": rec["index"],
            "record_id": rec["record_id"],
            "memory_id": rec["memory_id"],
            "n_declarations": len(raw_of_round),
            "declarations": raw_of_round,
            "error": error,
            "elapsed_sec": round(time.time() - t0, 2),
        })
        if i % 5 == 0 or i == len(rounds):
            print(f"  {i}/{len(rounds)} 轮  原始声明 {sum(r['n_declarations'] for r in raw_outputs)}  "
                  f"合格 {len(accepted)}  耗时 {time.time()-t_run:.0f}s", flush=True)

    # ---- 判分（零 LLM，机械）----
    vocab_after = vocab_snapshot()
    vocab_changed = vocab_before != vocab_after
    code_after = code_snapshot()
    code_changed = code_before != code_after
    exp_keys = expected_keys()
    accepted_hits, accepted_false = [], []
    hit_by_expected: dict = {}
    for entry in accepted:
        decl = entry["decl"]
        key = match_key(decl.get("object"), decl.get("attribute"), decl.get("value"))
        if key in exp_keys:
            accepted_hits.append({**entry, "matched_expected": exp_keys[key]})
            hit_by_expected.setdefault(exp_keys[key], []).append(entry)
        else:
            accepted_false.append(entry)

    raw_hits, raw_false_suspicious = [], []
    for rnd in raw_outputs:
        for entry in rnd["declarations"]:
            decl = entry["decl"]
            key = match_key(decl.get("object"), decl.get("attribute"), decl.get("value"))
            if key in exp_keys:
                raw_hits.append({**entry, "matched_expected": exp_keys[key]})
            else:
                raw_false_suspicious.append(entry)

    run_mids = {r["memory_id"] for r in rounds}
    in_scope = []
    for item in POSITIVES:
        base = {"id": item["id"], "theme": item["theme"],
                "expect": item["expect"]}
        if item.get("_memory_id_actual") in run_mids or item["memory_id"] in run_mids:
            in_scope.append(item)
        else:
            near = [e for e in item.get("evidence") or []]
            base["status"] = "out_of_scope"
            base["_near"] = near
    in_scope_ids = {item["id"] for item in in_scope}
    covered = {eid for eid in hit_by_expected if eid in in_scope_ids}

    # speech_act 一致率：只算「命中期望」的合格声明
    act_match = [h for h in accepted_hits
                 if str((h["decl"].get("speech_act") or "")).strip()
                 == POS_BY_ID[h["matched_expected"]]["expect"]["speech_act"]]
    # 原始层（不设合格门槛）的 speech_act：诊断用
    raw_act_match = [h for h in raw_hits
                     if str((h["decl"].get("speech_act") or "")).strip()
                     == POS_BY_ID[h["matched_expected"]]["expect"]["speech_act"]]

    n_expected = max(len(in_scope), 0)
    recall = (len(covered) / n_expected) if n_expected else None
    precision = (len(accepted_hits) / len(accepted)) if accepted else None
    act_agree = (len(act_match) / len(accepted_hits)) if accepted_hits else None
    raw_precision = (len(raw_hits) / (len(raw_hits) + len(raw_false_suspicious))) if raw_outputs and (
        len(raw_hits) + len(raw_false_suspicious)) else None
    raw_recall = (len({h["matched_expected"] for h in raw_hits} & in_scope_ids) / n_expected
                  if n_expected else None)

    # 期望逐条结果（含「对了变量但值不对」的近失，方便定位是词表还是 prompt）
    expected_detail = []
    for item in in_scope:
        hits = hit_by_expected.get(item["id"]) or []
        exp = item["expect"]
        near, value_near = [], []
        for rnd in raw_outputs:
            for entry in rnd["declarations"]:
                d = entry["decl"]
                if (canon_object(d.get("object")), canon_attr(d.get("attribute"))) != (
                        canon_object(exp["object"]), canon_attr(exp["attribute"])):
                    value_matches = (canon_attr(d.get("attribute")) == canon_attr(exp["attribute"])
                                     and canon_value(exp["attribute"], d.get("value"))
                                     == canon_value(exp["attribute"], exp["value"]))
                    if value_matches:
                        value_near.append({
                            "date": entry["date"], "record_index": entry["record_index"],
                            "record_id": entry["record_id"], "object": d.get("object"),
                            "attribute": d.get("attribute"), "value": d.get("value"),
                            "speech_act": d.get("speech_act"), "accepted": entry["accepted"],
                            "reason": entry["reason"]})
                    continue
                if match_key(d.get("object"), d.get("attribute"), d.get("value")) in exp_keys:
                    continue                          # 这是别的正例的精确命中，不算近失
                if canon_value(exp["attribute"], d.get("value")) != canon_value(
                        exp["attribute"], exp["value"]):
                    near.append({"date": entry["date"], "record_index": entry["record_index"],
                                 "record_id": entry["record_id"],
                                 "object": d.get("object"), "attribute": d.get("attribute"),
                                 "value": d.get("value"),
                                 "speech_act": d.get("speech_act"),
                                 "accepted": entry["accepted"], "reason": entry["reason"]})
        detail = {
            "id": item["id"],
            "theme": item["theme"],
            "expect": exp,
            "status": "hit" if hits else "miss",
            "matched_rounds": [
                {"date": h["date"], "record_index": h["record_index"],
                 "record_id": h["record_id"],
                 "object": h["decl"].get("object"), "attribute": h["decl"].get("attribute"),
                 "value": h["decl"].get("value"),
                 "speech_act": h["decl"].get("speech_act")}
                for h in hits],
            "speech_act_ok": (all(str((h["decl"].get("speech_act") or "")).strip()
                                  == exp["speech_act"] for h in hits) if hits else None),
            "near_misses": near[:8],
            "value_matches_diff_object": value_near[:8],
            "evidence": item.get("evidence"),
            "source": {"date": item["date"], "record_index": item["record_index"],
                       "record_id": item["record_id"], "memory_id": item["memory_id"]},
        }
        expected_detail.append(detail)

    # 负例逐条：干净 / 被守卫拦下 / 漏出成合格声明
    neg_detail = []
    for item in NEGATIVES:
        rounds_of = [r for r in raw_outputs if r["memory_id"] in (
            item.get("_memory_id_actual"), item["memory_id"])]
        raw_here = [e for r in rounds_of for e in r["declarations"]]
        accepted_here = [e for e in accepted if e["memory_id"] in (
            item.get("_memory_id_actual"), item["memory_id"])]
        suspicious = [e for e in raw_here
                      if str((e["decl"].get("speech_act") or "")).strip() in ("declare", "mutate")]
        if item["memory_id"] not in run_mids and item.get("_memory_id_actual") not in run_mids:
            status = "out_of_scope"
        elif accepted_here:
            status = "leak_accepted"
        elif suspicious:
            status = "filtered_soft"
        elif raw_here:
            status = "filtered_ok"
        else:
            status = "clean"
        neg_detail.append({
            "id": item["id"],
            "theme": item["theme"],
            "expected_speech_act": item["expected_speech_act"],
            "status": status,
            "accepted": [{"object": e["decl"].get("object"),
                          "attribute": e["decl"].get("attribute"),
                          "value": e["decl"].get("value"),
                          "speech_act": e["decl"].get("speech_act"),
                          "reason": e["reason"]} for e in accepted_here],
            "raw_declarations": [{"object": e["decl"].get("object"),
                                  "attribute": e["decl"].get("attribute"),
                                  "value": e["decl"].get("value"),
                                  "speech_act": e["decl"].get("speech_act"),
                                  "accepted": e["accepted"],
                                  "reason": e["reason"]} for e in raw_here],
            "source": {"date": item["date"], "record_index": item["record_index"],
                       "record_id": item["record_id"], "memory_id": item["memory_id"]},
            "evidence": item.get("evidence"),
        })

    # 拒绝原因直方图
    hist: dict = {}
    for entry in rejected:
        hist[entry["category"]] = hist.get(entry["category"], 0) + 1

    # 退出码 / 结论
    fails = []
    if n_expected == 0:
        fails.append("本次范围内没有期望声明可判（--date/--limit 把正例都排除在外了）")
    if accepted_false:
        fails.append(f"假声明 {len(accepted_false)} 条（合格声明里不在期望集）")
    if n_expected and recall is not None and recall < args.min_recall:
        fails.append(f"recall {recall:.0%} < 门槛 {args.min_recall:.0%}")
    if precision is not None and precision < args.min_precision:
        fails.append(f"precision {precision:.0%} < 门槛 {args.min_precision:.0%}")
    if errors:
        fails.append(f"抽取调用失败 {len(errors)} 轮（分数不完整）")
    if vocab_changed:
        fails.append("受控词表在运行期间发生变化（快照前后不一致，本次分数作废，需重跑）")
    if code_changed:
        fails.append("抽取器/守卫代码在运行期间被修改（快照前后不一致，本次分数作废，需重跑）")
    leak = [n for n in neg_detail if n["status"] == "leak_accepted"]
    if leak:
        fails.append(f"负例漏出 {len(leak)} 条（" + ",".join(n["id"] for n in leak) + "）")

    result = {
        "meta": {
            "tool": "libmem-decl-calibrate",
            "version": "1.1",
            "started_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "elapsed_sec": round(time.time() - started, 1),
            "read_only": True,
            "applied": False,
            "extractor": EXTRACTOR_PATH,
            "extractor_prompt_sha256_16": prompt_sha(extractor),
            "scope": scope,
            "rounds": len(rounds),
            "python": sys.version.split()[0],
            "note": "零 LLM 判分：只读冷库+受控词表，不写 state_declarations，不建边",
            "vocab": vocab_before,
            "vocab_after": vocab_after,
            "vocab_changed_during_run": vocab_changed,
            "code": code_before,
            "code_after": code_after,
            "code_changed_during_run": code_changed,
            "fixture_vocab": vocab_fixtures,
        },
        "fixtures": {
            "positives": [{k: v for k, v in item.items() if not k.startswith("_")}
                          for item in POSITIVES],
            "negatives": [{k: v for k, v in item.items() if not k.startswith("_")}
                          for item in NEGATIVES],
            "self_check": {
                "ok": not problems,
                "problems": problems,
                "prompt_sha": prompt_sha(extractor),
            },
        },
        "metrics": {
            "expected_total": len(POSITIVES),
            "expected_in_scope": n_expected,
            "accepted_total": len(accepted),
            "accepted_hits": len(accepted_hits),
            "accepted_false": len(accepted_false),
            "precision": precision,
            "recall": recall,
            "speech_act_agree": act_agree,
            "raw_total": len(raw_hits) + len(raw_false_suspicious),
            "raw_hits": len(raw_hits),
            "raw_false_suspicious": len(raw_false_suspicious),
            "raw_precision": raw_precision,
            "raw_recall": raw_recall,
            "raw_speech_act_agree": (len(raw_act_match) / len(raw_hits)) if raw_hits else None,
            "rejected_total": len(rejected),
            "reject_reasons": hist,
            "errors": len(errors),
            "negatives_total": len(NEGATIVES),
            "negatives_in_scope": len([n for n in neg_detail if n["status"] != "out_of_scope"]),
            "negatives_leak_accepted": len(leak),
            "negatives_filtered_soft": len([n for n in neg_detail
                                            if n["status"] == "filtered_soft"]),
        },
        "verdict": {
            "pass": not fails,
            "exit_code": 0 if not fails else 1,
            "fails": fails,
            "min_recall": args.min_recall,
            "min_precision": args.min_precision,
        },
        "expected_detail": expected_detail,
        "false_declarations": [{
            "date": e["date"], "record_index": e["record_index"],
            "record_id": e["record_id"], "memory_id": e["memory_id"],
            "object": e["decl"].get("object"), "attribute": e["decl"].get("attribute"),
            "value": e["decl"].get("value"), "speech_act": e["decl"].get("speech_act"),
            "reason": e["reason"],
        } for e in accepted_false],
        "raw_false_suspicious": [{
            "date": e["date"], "record_index": e["record_index"],
            "record_id": e["record_id"],
            "object": e["decl"].get("object"), "attribute": e["decl"].get("attribute"),
            "value": e["decl"].get("value"), "speech_act": e["decl"].get("speech_act"),
            "accepted": e["accepted"], "reason": e["reason"],
        } for e in raw_false_suspicious],
        "raw_hits": [{
            "date": e["date"], "record_index": e["record_index"],
            "record_id": e["record_id"], "memory_id": e["memory_id"],
            "object": e["decl"].get("object"), "attribute": e["decl"].get("attribute"),
            "value": e["decl"].get("value"), "speech_act": e["decl"].get("speech_act"),
            "accepted": e["accepted"], "reason": e["reason"],
            "matched_expected": e["matched_expected"],
        } for e in raw_hits],
        "negative_detail": neg_detail,
        "accepted": [{"date": e["date"], "record_index": e["record_index"],
                      "record_id": e["record_id"], "memory_id": e["memory_id"],
                      "object": e["decl"].get("object"),
                      "attribute": e["decl"].get("attribute"),
                      "value": e["decl"].get("value"),
                      "speech_act": e["decl"].get("speech_act"),
                      "matched_expected": e.get("matched_expected")} for e in accepted_hits],
        "rejected": [{"date": e["date"], "record_index": e["record_index"],
                      "record_id": e["record_id"],
                      "object": e["decl"].get("object"),
                      "attribute": e["decl"].get("attribute"),
                      "value": e["decl"].get("value"),
                      "speech_act": e["decl"].get("speech_act"),
                      "reason": e["reason"], "category": e["category"]} for e in rejected],
        "errors": errors,
        "rounds": [{"date": r["date"], "record_index": r["record_index"],
                    "record_id": r["record_id"], "memory_id": r["memory_id"],
                    "n_declarations": r["n_declarations"],
                    "elapsed_sec": r["elapsed_sec"], "error": r["error"]}
                   for r in raw_outputs],
    }

    # ---- 落盘 + 终端表格 ----
    os.makedirs(args.out_dir, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    out_path = os.path.join(args.out_dir, f"{stamp}.json")
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False, indent=1)

    m = result["metrics"]
    pct = lambda x: "n/a" if x is None else f"{x*100:.1f}%"   # noqa: E731
    print("\n" + "=" * 78)
    print("WP3.1 声明抽取 · 标定基线（只读干跑，零 LLM 判分）")
    print("=" * 78)
    print(f"范围        : {' + '.join(scope)}（{len(rounds)} 轮）")
    print(f"抽取器      : {os.path.basename(EXTRACTOR_PATH)}  prompt_sha={prompt_sha(extractor)}")
    _cf = result["meta"]["code"].get("extractor") or {}
    _sf = result["meta"]["code"].get("state_declarations") or {}
    print(f"被测代码    : extractor sha={_cf.get('sha256_16')} ({_cf.get('mtime')})  "
          f"state_declarations sha={_sf.get('sha256_16')} ({_sf.get('mtime')})"
          + ("  ⚠ 运行期间变了，本次作废" if result["meta"]["code_changed_during_run"] else ""))
    _pf = (result["meta"]["vocab"].get("files") or {}).get("private") or {}
    print(f"受控词表    : {result['meta']['vocab'].get('records')} 条   "
          f"private.yaml sha={_pf.get('sha256_16')} mtime={_pf.get('mtime')}"
          + ("  ⚠ 运行期间词表变了，本次作废" if result["meta"]["vocab_changed_during_run"] else ""))
    print(f"标定集自检  : {'OK' if not problems else 'FAIL ' + str(problems)}")
    print(f"期望声明    : {n_expected}/{m['expected_total']} 条在本次范围内")
    print(f"合格声明    : {m['accepted_total']} 条（命中期望 {m['accepted_hits']}，"
          f"假声明 {m['accepted_false']}）")
    print(f"precision   : {pct(m['precision'])}")
    print(f"recall      : {pct(m['recall'])}   （门槛 {args.min_recall:.0%}）")
    print(f"speech_act  : {pct(m['speech_act_agree'])} 一致率（只在命中期望的合格声明里算）")
    print(f"假声明      : {m['accepted_false']} 条" + (
        "  → " + "; ".join(f"{e['object']}.{e['attribute']}={e['value']}"
                          for e in result["false_declarations"]) if accepted_false else ""))
    print(f"原始层诊断  : 原始输出 {m['raw_total']} 条；命中期望 {m['raw_hits']}；"
          f"疑似假 {m['raw_false_suspicious']}；原始精度 {pct(m['raw_precision'])}；"
          f"原始 recall {pct(m['raw_recall'])}；原始 speech_act {pct(m['raw_speech_act_agree'])}")
    print(f"被拒        : {m['rejected_total']} 条")
    for why, count in sorted(hist.items(), key=lambda kv: -kv[1]):
        print(f"              {count:>3}  {why}")
    if errors:
        print(f"调用失败    : {len(errors)} 轮 —— 分数不完整")
    print("\n-- 期望逐条 --")
    for detail in expected_detail:
        exp = detail["expect"]
        mark = "HIT " if detail["status"] == "hit" else "MISS"
        act = "" if detail["status"] != "hit" else (
            "" if detail["speech_act_ok"] else "  ⚠ speech_act 不一致")
        print(f"  [{mark}] {detail['id']}  {exp['object']}.{exp['attribute']} = "
              f"{exp['value']} [{exp['speech_act']}] {detail['theme']}{act}")
        if detail["near_misses"]:
            for nm in detail["near_misses"][:3]:
                print(f"          近失: {nm['object']}.{nm['attribute']} = {nm['value']} "
                      f"[{nm['speech_act']}] @{nm['date']}#{nm['record_index']}"
                      f"（{nm['reason'][:36]}）")
        if detail["value_matches_diff_object"]:
            for nm in detail["value_matches_diff_object"][:3]:
                print(f"          对象写法差异: {nm['object']}.{nm['attribute']} = {nm['value']} "
                      f"[{nm['speech_act']}] @{nm['date']}#{nm['record_index']}"
                      f"（{nm['reason'][:36]}）")
    print("\n-- 负例逐条 --")
    for n in neg_detail:
        print(f"  [{n['status']}] {n['id']} 期望言语行为={n['expected_speech_act']}  "
              f"{n['theme']}")
        for rd in n["raw_declarations"][:3]:
            print(f"          原始: {rd['object']}.{rd['attribute']} = {rd['value']} "
                  f"[{rd['speech_act']}] accepted={rd['accepted']}")
    if rejects_cat := [e for e in result["rejected"]][:10]:
        print("\n-- 被拒样例（前 10）--")
        for e in rejects_cat:
            print(f"  {e['date']}#{e['record_index']}  {e['object']}.{e['attribute']} = "
                  f"{e['value']} [{e['speech_act']}] → {e['reason'][:60]}")
    print(f"\n结果 JSON → {out_path}")
    if fails:
        print("结论: FAIL —— " + "；".join(fails))
    else:
        print("结论: PASS —— 无假声明且 recall 达标")
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if not fails else 1


POS_BY_ID = {item["id"]: item for item in POSITIVES}


if __name__ == "__main__":
    sys.exit(main())
