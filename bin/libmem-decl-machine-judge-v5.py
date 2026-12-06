# -*- coding: utf-8 -*-
"""机器判据 v5：按金标校准（R2 只针对配置清单；开关允许 0/1 近义）。"""
from __future__ import annotations

import json
import re
import sys

sys.stdout.reconfigure(encoding="utf-8")
GOLD = r"D:\Deepseek Harness\scratch\libmem-wp\decl-human\gold-v1.json"
OUT = r"D:\Deepseek Harness\scratch\libmem-wp\decl-human\machine-v5.json"

EXACT_ATTRS = ("状态", "开关", "选型", "名称", "许可", "版本", "路径", "阈值", "调度", "数量")
PROCESS_OBJECTS = ("评测基准", "写入方式", "沿革抽取", "交付闸门", "验收指标", "工作区规矩",
                   "评估红线", "引擎版本记录")
GENERIC_NEED_OBJ = ("评测基准", "写入方式", "路由模型", "记忆插件", "评测尺子", "交付形态", "许可证")


def norm(s: str) -> str:
    return re.sub(r"[\s*`]", "", str(s or "")).lower()


def switch_ok(val: str, quote: str) -> bool:
    """开关值必须字面出现「关着/关闭/开着/开启」，不接受“0/1”或“开关”里的“关”字。"""
    v = norm(val)
    if v in ("关", "关闭", "关着"):
        return any(x in quote for x in ("关着", "关闭"))
    if v in ("开", "开启", "开着"):
        return any(x in quote for x in ("开着", "开启", "全查"))
    return False


def config_dump(quote: str) -> bool:
    return ("=" in quote or "+" in quote or "models_" in quote) and not any(
        w in quote for w in ("是", "为", "现在", "当前", "已经", "默认", "等于", "改", "关着", "开着"))


def judge(item: dict) -> tuple[str, str]:
    obj = item.get("object", "")
    attr = item.get("attribute", "")
    val = item.get("value", "")
    quote = item.get("quote", "")
    if any(w in obj for w in PROCESS_OBJECTS):
        return "不能支持", "R4 过程/规则名不是状态变量"
    if attr in EXACT_ATTRS:
        if attr == "开关":
            if not switch_ok(val, quote):
                return "不能支持", "R1 开关值没有逐字/近义出现在引文"
        elif norm(val) not in norm(quote):
            return "不能支持", "R1 值没有逐字出现在引文"
    if attr == "版本" and "版本" not in quote and "version" not in quote.lower():
        return "不能支持", "R1 版本值缺少“版本”语境（只是名称里的 v2）"
    if attr == "状态" and config_dump(quote):
        return "不能支持", "R2 配置清单不是状态断言"
    if obj in GENERIC_NEED_OBJ and norm(obj) not in norm(quote):
        return "不能支持", "R3 泛称对象没有在引文里出现"
    return "能支持", "规则通过"


def main() -> int:
    gold = json.load(open(GOLD, encoding="utf-8"))
    items = gold["items"]
    rows = []
    agree = 0
    for it in items:
        machine, why = judge(it)
        human = it.get("human", "?")
        ok = machine == human
        agree += ok
        rows.append(dict(it, machine=machine, machine_reason=why, agree=ok))
    n = len(items)
    accepted = [r for r in rows if r["machine"] == "能支持"]
    good = [r for r in accepted if r["human"] == "能支持"]
    prec = len(good) / len(accepted) if accepted else 0
    print(f"金标 {n} 条；机器 vs 人工一致 {agree}/{n} = {agree/n:.1%}")
    for r in rows:
        if not r["agree"]:
            print(f"  分歧 {r['seq']:02d} {r['object']}.{r['attribute']}={r['value']} | 人工={r['human']} 机器={r['machine']}（{r['machine_reason']}）")
    print(f"机器接受 {len(accepted)} 条，其中人工也支持 {len(good)} 条 → 机器过滤后 precision = {prec:.1%}")
    json.dump({"n": n, "agree": agree, "agreement": round(agree / n, 4),
               "machine_accepted": len(accepted), "precision_after_filter": round(prec, 4),
               "rows": rows}, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("JSON:", OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
