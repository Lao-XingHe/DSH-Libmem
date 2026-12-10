# -*- coding: utf-8 -*-
"""facts 值形态护栏 + 沿革资格（2026-12-10）回归测试。

覆盖五件事：
1. 开关**默认关**；关时 `validate_facts` 的返回与加护栏之前逐字一致（同一批输入）。
2. 开时 `数量` 丢纯时长/次数/百分比/进度/变化/失败数/样本量，留带单位数量。
3. 开时 `选型` 丢整句决策/方案名/习惯，留模型/库/组件名。
4. 开时 `状态` 只留对象状态（过程词/决策词/长句丢）；`阈值` 丢统计区间；
   `调度` 丢无时间线索句；`开关` 丢功能描述；`许可` 丢非许可句。
5. 沿革白名单：单值配置属性可沿革；状态/名称/数量/健康状况一律不沿革；
   `NON_SUCCESSION_ATTRS` 与 `B8_catalog.write_side_status` 同表。

跑法：python test/test-facts-attr-guard.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
V2 = os.path.abspath(os.path.join(HERE, "..", "v2"))
sys.path.insert(0, V2)

from services.shared import features  # noqa: E402
from services.B2_warm_extract import facts as F  # noqa: E402

PASS = 0


def ok(name, cond, detail=""):
    global PASS
    if not cond:
        print(f"FAIL {name} {detail}")
        raise SystemExit(1)
    PASS += 1
    print(f"OK {name}")


def _reset():
    features.reset_cache()


def test_default_off_and_identical():
    os.environ.pop("LIBMEM_FACTS_ATTR_GUARD", None)
    _reset()
    ok("默认关：features.facts_attr_guard=false",
       features.DEFAULTS.get("facts_attr_guard") is False)
    ok("默认关：facts.attr_guard_enabled()=false", F.attr_guard_enabled() is False)
    ok("默认关：features.enabled 也是 false",
       features.enabled("facts_attr_guard") is False)

    raw = [
        {"subject": "9B 生成耗时", "attribute": "数量", "value": "约 1.5 秒/次",
         "date": "2026-05-03", "source_quote": "9B 生成约 1.5 秒/次"},
        {"subject": "回忆方案", "attribute": "选型", "value": "方案C",
         "date": "2026-05-03", "source_quote": "用方案C吧"},
    ]
    orig = "9B 生成约 1.5 秒/次。用方案C吧"
    got_off, st_off = F.validate_facts(raw, orig, "2026-05-03", strict=False)
    got_def, st_def = F.validate_facts(raw, orig, "2026-05-03")
    ok("关时输出与加护栏前逐字一致（strict=False 显式对照）", got_off == got_def)
    ok("关时 stats 不含护栏键", "dropped_value" not in st_off and "dropped_value" not in st_def)
    ok("关时噪声照样收（旧行为）", len(got_off) == 2, f"got={got_off}")


def test_value_guard_quantity():
    drop = ["约 1.5 秒/次", "3 小时", "两次", "80%", "3/5", "838 → 800 行",
            "9 项失败", "平均 9.1 万字", "4B/9B/35B"]
    keep = ["10.3 MB", "16GB", "191 条", "6 个端点", "两段", "n≥35", "1.0～1.3 米",
            "120 题", "5,871 rows"]
    for v in drop:
        ok(f"数量丢：{v}", F.value_guard("数量", v)[0] is False)
    for v in keep:
        ok(f"数量留：{v}", F.value_guard("数量", v)[0] is True, F.value_guard("数量", v))
    ok("数量：样本量按 subject 丢",
       F.value_guard("数量", "413 题", "冒烟测试样本量")[0] is False)
    ok("数量：试卷 120 题不按 subject 误丢",
       F.value_guard("数量", "120 题", "试卷")[0] is True)


def test_value_guard_selection():
    drop = ["方案C", "轮询 JSONL 的方案", "不做新用户特殊处理", "纯文本 + 简单颜色区分",
            "写小纲", "英文原文", "用子代理宽读", "双模型架构", "先不复制到技能库", "#F4B266"]
    keep = ["FastAPI + MCP", "Ollama", "qwen2.5:3b", "LFM2.5-1.2B", "后台 Node.js 脚本",
            "一键安装脚本", "MCP Server", "4b模型"]
    for v in drop:
        ok(f"选型丢：{v}", F.value_guard("选型", v)[0] is False, F.value_guard("选型", v))
    for v in keep:
        ok(f"选型留：{v}", F.value_guard("选型", v)[0] is True, F.value_guard("选型", v))


def test_value_guard_status_and_others():
    st_drop = ["已完成", "进行中", "正在部署", "不要去加强摘要，要修版本链",
               "卡片一律不进", "通的", "其实官方判分过严", "术语跨句不稳定",
               "方法论供应商", "没有唯一基线"]
    st_keep = ["只能读取", "本地服务", "恒为 false", "没有", "未启用", "已启用",
               "默认关", "没有那个开关"]
    for v in st_drop:
        ok(f"状态丢：{v}", F.value_guard("状态", v)[0] is False, F.value_guard("状态", v))
    for v in st_keep:
        ok(f"状态留：{v}", F.value_guard("状态", v)[0] is True, F.value_guard("状态", v))

    ok("阈值丢置信区间", F.value_guard("阈值", "[−0.001, +0.076]")[0] is False)
    ok("阈值留 2%", F.value_guard("阈值", "2%")[0] is True)
    ok("阈值留 hot_percentile=0.9", F.value_guard("阈值", "hot_percentile=0.9")[0] is True)
    ok("调度丢叙述句", F.value_guard("调度", "用户提到过去/之前/上次等时间词时")[0] is False)
    ok("调度留每 15 秒", F.value_guard("调度", "每 15 秒拉一次")[0] is True)
    ok("调度留每天 18:00", F.value_guard("调度", "每天 18:00")[0] is True)
    ok("开关丢功能描述", F.value_guard("开关", "输入框旁边现在会多出一个开关")[0] is False)
    ok("开关留 false", F.value_guard("开关", "false")[0] is True)
    ok("开关留 默认关", F.value_guard("开关", "默认关")[0] is True)
    ok("许可丢动作声明", F.value_guard("许可", "未经用户明确说「上传 / 发布 / 推送」")[0] is False)
    ok("许可留 Apache-2.0", F.value_guard("许可", "Apache-2.0")[0] is True)


def test_validate_strict_stats():
    raw = [
        {"subject": "9B 生成耗时", "attribute": "数量", "value": "约 1.5 秒/次",
         "date": "2026-05-03", "source_quote": "9B 生成约 1.5 秒/次"},
        {"subject": "小模型", "attribute": "选型", "value": "LFM2.5-1.2B",
         "date": "2026-05-03", "source_quote": "用 LFM2.5-1.2B"},
        {"subject": "回忆方案", "attribute": "选型", "value": "方案C",
         "date": "2026-05-03", "source_quote": "用方案C吧"},
    ]
    orig = "9B 生成约 1.5 秒/次。用 LFM2.5-1.2B。用方案C吧"
    got, st = F.validate_facts(raw, orig, "2026-05-03", strict=True)
    ok("开时只留一条", len(got) == 1 and got[0]["value"] == "LFM2.5-1.2B", f"got={got}")
    ok("开时 dropped_value=2", st["dropped_value"] == 2, st.get("value_reasons"))
    ok("开时原因码可核对", st["value_reasons"] == {"q_duration": 1, "s_decision": 1},
       st.get("value_reasons"))


def test_lineage_attrs():
    for a in ("版本", "路径", "开关", "选型", "阈值", "调度", "许可", "存储方案"):
        ok(f"沿革白名单：{a}", F.lineage_eligible(a) is True)
    for a in ("状态", "名称", "数量", "健康状况", "职业", "饮食习惯"):
        ok(f"不沿革：{a}", F.lineage_eligible(a) is False)
    ok("开放值黑名单与白名单不相交",
       not (set(F.NON_SUCCESSION_ATTRS) & set(F.SUCCESSION_ATTRS)))
    from services.B8_catalog import write_side_status as W
    ok("NON_SUCCESSION_ATTRS 与 G1 同表",
       set(F.NON_SUCCESSION_ATTRS) == set(W.NON_SUCCESSION_ATTRS),
       f"{F.NON_SUCCESSION_ATTRS} vs {W.NON_SUCCESSION_ATTRS}")


def test_filter_stored_facts():
    facts = [
        {"subject": "A", "attribute": "数量", "value": "10.3 MB", "source_quote": "x"},
        {"subject": "B", "attribute": "数量", "value": "约 1.5 秒/次", "source_quote": "x"},
        {"subject": "C", "attribute": "状态", "value": "已完成", "source_quote": "x"},
        {"subject": "D", "attribute": "路径", "value": "data/a.jsonl", "source_quote": "x"},
    ]
    kept, st = F.filter_stored_facts(facts)
    ok("存量重跑：留 2 条", len(kept) == 2, kept)
    ok("存量重跑：丢 2 条", st["dropped"] == 2, st)
    ok("存量重跑：分属性可核对",
       st["by_attr"]["数量"] == {"input": 2, "kept": 1, "dropped": 1})
    kept_off, st_off = F.filter_stored_facts(facts, strict=False)
    ok("存量重跑 strict=False 不丢", len(kept_off) == 4 and st_off["dropped"] == 0)


def main():
    test_default_off_and_identical()
    test_value_guard_quantity()
    test_value_guard_selection()
    test_value_guard_status_and_others()
    test_validate_strict_stats()
    test_lineage_attrs()
    test_filter_stored_facts()
    print(f"\nfacts 值形态护栏：{PASS} 项全过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
