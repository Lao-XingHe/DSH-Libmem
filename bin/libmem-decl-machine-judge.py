# -*- coding: utf-8 -*-
"""机器判据 v4：用金标 v1 反推的规则，对「声明 + 证据句」判 能支持/不能支持。

规则（全部机械）：
  R1 开集值必须逐字出现在引文（状态/开关/选型/名称/许可/版本/路径/阈值/调度）；
  R2 引文必须有状态标记（是/为/现在/当前/已经/默认/等于/改/开/关/启用/停用/设为/版本/在跑/走）；
  R3 泛称对象（评测基准/写入方式/路由模型/记忆插件 等）必须对象或主语出现在引文；
  R4 过程/规则名对象（评测基准/写入方式/沿革抽取/交付闸门…）直接判不能支持。
输出：逐条机器判定 + 与人工一致率。
"""
from __future__ import annotations

import json
import re
import sys

sys.stdout.reconfigure(encoding="utf-8")
GOLD = r"D:\Deepseek Harness\scratch\libmem-wp\decl-human\gold-v1.json"
OUT = r"D:\Deepseek Harness\scratch\libmem-wp\decl-human\machine-v4.json"

EXACT_ATTRS = ("状态", "开关", "选型", "名称", "许可", "版本", "路径", "阈值", "调度")
MARKERS = ("是", "为", "现在", "当前", "已经", "默认", "等于", "改", "开", "关", "启用",
           "停用", "设为", "版本", "在跑", "走", "挂着", "有日期")
GENERIC_NEED_OBJ = ("评测基准", "写入方式", "路由模型", "记忆插件", "评测尺子", "交付形态")
PROCESS_OBJECTS = ("评测基准", "写入方式", "沿革抽取", "交付闸门", "验收指标", "工作区规矩",
                   "评估红线", "引擎版本记录", "任务", "流程", "计划")


def norm(s: str) -> str:
    return re.sub(r"[\s*`]", "", str(s or "")).lower()


def judge(item: dict) -> tuple[str, str]:
    obj, attr, val, quote = item.get("object", ""), item.get("attribute", ""), item.get("value", ""), item.get("quote", "")
    if any(w in obj for w in PROCESS_OBJECTS):
        return "不能支持", "R4 过程/规则名不是状态变量"
    if attr in EXACT_ATTRS and norm(val) not in norm(quote):
        return "不能支持", "R1 值没有逐字出现在引文"
    if not any(mk in quote for mk in MARKERS):
        return "不能支持", "R2 引文没有状态标记（只是名词/配置清单）"
    if obj in GENERIC_NEED_OBJ and norm(obj) not in norm(quote):
        return "不能支持", "R3 泛称对象没有在引文里出现"
    return "能支持", "规则通过"


def main() -> int:
    gold = json.load(open(GOLD, encoding="utf-8"))
    items = gold["items"]
    agree = 0
    rows = []
    for it in items:
        machine, why = judge(it)
        human = it.get("human", "?")
        ok = machine == human
        agree += ok
        rows.append(dict(it, machine=machine, machine_reason=why, agree=ok))
    n = len(items)
    print(f"金标 {n} 条；机器 vs 人工一致 {agree}/{n} = {agree/n:.1%}")
    for r in rows:
        if not r["agree"]:
            print(f"  分歧 {r['seq']:02d} {r['object']}.{r['attribute']}={r['value']} | 人工={r['human']} 机器={r['machine']}（{r['machine_reason']}）")
    accepted = [r for r in rows if r["machine"] == "能支持"]
    good = [r for r in accepted if r["human"] == "能支持"]
    prec = len(good) / len(accepted) if accepted else 0
    print(f"机器接受 {len(accepted)} 条，其中人工也支持 {len(good)} 条 → 机器过滤后 precision = {prec:.1%}")
    json.dump({"n": n, "agree": agree, "agreement": round(agree / n, 4),
               "machine_accepted": len(accepted), "precision_after_filter": round(prec, 4),
               "rows": rows}, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("JSON:", OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
