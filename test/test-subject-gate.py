# -*- coding: utf-8 -*-
"""B 线 · 检索侧主体过滤（`features.subject_gate`，1.5 默认开）单测。

2026-12-10 起安全默认打开（用户拍板）：缺省 True；关掉走显式 False / env=0。

覆盖六件事：
1. **默认开**：`subject_gate_enabled()` 缺省为 True；显式/环境变量优先级正确。
2. **主体归一**：我/我的猫/我的用药 → `__self__`；我弟/我妈/同事/邻居/公司 → 各自键；
   `小模型` 这类对象主体**不**被当成"他人"。
3. **查询识别**：第一人称 → self；明确他人 → 该他人；无信号 → 不启用；
   多个他人 → 歧义不启用。
4. **否定窗**：col-14「我老婆那个别算进来」、col-15「不是公司的」→ 仍按 self
   （把否定词当主体会当场删掉金标，这是本块最危险的误判）。
5. **过滤口径**：self 目标只删"整条都属于他人"的条目；我的猫/技术对象/无 facts 条目保留；
   他人目标只留该主体；池里没有目标主体 facts 时自动失效（`no_matching_facts`）。
6. **与 G1 主体表一致**：`_SELF_SUBJECTS` 必须与 `write_side_status._SELF_SUBJECTS` 同表。

跑法：python test/test-subject-gate.py
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
V2 = os.path.abspath(os.path.join(HERE, "..", "v2"))
sys.path.insert(0, V2)

from services.B4_dual_gate_retrieval import retrieval as R  # noqa: E402
from services.B8_catalog import write_side_status as W  # noqa: E402

PASS = 0


def ok(name, cond, detail=""):
    global PASS
    if not cond:
        print(f"FAIL {name} {detail}")
        raise SystemExit(1)
    PASS += 1
    print(f"OK {name}")


def _fact(subject, attribute="睡眠作息", value="十点半睡", date="2024-06-23"):
    return {"subject": subject, "attribute": attribute, "value": value,
            "date": date, "source_quote": "原文证据"}


def _ids(rows):
    return [str(r.get("memory_id") or "") for r in rows]


# ---------------------------------------------------------------- ① 默认关 / 优先级
def test_switch():
    saved = os.environ.pop("LIBMEM_SUBJECT_GATE", None)
    try:
        ok("1.5 默认开：subject_gate_enabled() == True", R.subject_gate_enabled() is True)
        os.environ["LIBMEM_SUBJECT_GATE"] = "1"
        ok("env=1 打开", R.subject_gate_enabled() is True)
        os.environ["LIBMEM_SUBJECT_GATE"] = "0"
        ok("env=0 关闭", R.subject_gate_enabled() is False)
        os.environ["LIBMEM_SUBJECT_GATE"] = "1"
        ok("显式 False 压过 env", R.subject_gate_enabled(False) is False)
        ok("显式 True 可用", R.subject_gate_enabled(True) is True)
    finally:
        os.environ.pop("LIBMEM_SUBJECT_GATE", None)
        if saved is not None:
            os.environ["LIBMEM_SUBJECT_GATE"] = saved


# ---------------------------------------------------------------- ② 主体归一
def test_subject_owner():
    cases = [
        ("我", "__self__"),
        ("本人", "__self__"),
        ("用户", "__self__"),
        ("我的猫", "__self__"),           # 自我所属对象：不是"他人"
        ("我的用药", "__self__"),
        ("我的路由器", "__self__"),
        ("我的备用机", "__self__"),
        ("我家路由器", "__self__"),
        ("我弟", "我弟"),
        ("我妈的用药", "我妈"),
        ("我老婆的记账", "我老婆"),
        ("我老婆的手机", "我老婆"),
        ("同事", "同事"),
        ("我同事", "同事"),               # 去「我」前缀归到同一键
        ("邻居的猫", "邻居"),
        ("公司路由器", "公司"),
        ("小模型", "小模型"),             # 技术对象：原样，不是他人
        ("", ""),
    ]
    for raw, want in cases:
        got = R.subject_owner(raw)
        ok(f"subject_owner({raw!r}) == {want!r}", got == want, f"got={got!r}")

    ok("技术对象不算他人：小模型", R._is_other_owner("小模型") is False)
    ok("他人判定：我弟", R._is_other_owner("我弟") is True)
    ok("他人判定：公司", R._is_other_owner("公司") is True)
    ok("self 不算他人", R._is_other_owner("__self__") is False)


def test_self_alias_parity():
    a = set(R._SELF_SUBJECTS)
    b = set(W._SELF_SUBJECTS)
    ok("第一人称别名表与 G1 同表", a == b, f"{sorted(a)} vs {sorted(b)}")


# ---------------------------------------------------------------- ③ 查询识别
def test_detect_query_subject():
    cases = [
        ("我住哪儿？", True, "__self__", "first_person"),
        ("我几点睡？", True, "__self__", "first_person"),
        ("我家猫怎么喂？", True, "__self__", "first_person"),
        ("我我家猫怎么喂？", True, "__self__", "first_person"),
        ("我弟的睡眠是怎样的？", True, "我弟", "other_subject"),
        ("我妈的用药是什么？", True, "我妈", "other_subject"),
        ("同事每天早上喝什么？", True, "同事", "other_subject"),
        ("那个后来怎么样了？", False, "", "no_subject_signal"),
        ("上次那个方案最后定了吗？", False, "", "no_subject_signal"),
        ("我弟和我妈分别几点睡？", False, "", "ambiguous_other_subjects"),
    ]
    for q, en, target, why in cases:
        d = R.detect_query_subject(q)
        ok(f"detect({q!r})", (d["enabled"], d["target"], d["why"]) == (en, target, why),
           f'got={(d["enabled"], d["target"], d["why"])}')


def test_negation_window():
    # col-14：问的是自己的主力机，我老婆是"别算进来"的对象
    q14 = "手机那个，我的主力机换成什么了？我老婆那个别算进来"
    d14 = R.detect_query_subject(q14)
    ok("col-14 否定提及仍按 self", (d14["enabled"], d14["target"]) == (True, "__self__"),
       f'got={(d14["enabled"], d14["target"], d14["why"])}')
    ok("col-14 记下被排除的提及", any(m["word"] == "我老婆" for m in d14["excluded"]),
       str(d14["excluded"]))
    # col-15：家里那台，不是公司的（**没有**第一人称信号 → 按设计不启用，只加不减）
    q15 = "路由器那个型号，家里那台，不是公司的"
    d15 = R.detect_query_subject(q15)
    ok("col-15 无第一人称 → 不启用", d15["enabled"] is False, str(d15))
    ok("col-15 否定提及被排除、不按公司", any(m["word"] == "公司" for m in d15["excluded"])
       and d15["target"] == "", str(d15))
    # 后置「不是」是陈述、不是排除：`我弟不是学生` 仍按我弟
    d16 = R.detect_query_subject("我弟不是学生，他几点睡？")
    ok("后置「不是」不算否定", (d16["enabled"], d16["target"]) == (True, "我弟"),
       str(d16))


# ---------------------------------------------------------------- ④ 过滤口径
def test_apply_self():
    rows = [
        {"memory_id": "self-sleep", "facts": [_fact("我")]},
        {"memory_id": "bro-sleep", "facts": [_fact("我弟", value="凌晨一点才睡")]},
        {"memory_id": "cat", "facts": [_fact("我的猫", attribute="饮食习惯", value="冻干")]},
        {"memory_id": "object", "facts": [_fact("小模型", attribute="选型", value="qwen")]},
        {"memory_id": "nofact", "facts": []},
        {"memory_id": "mixed", "facts": [_fact("我"), _fact("我弟")]},
    ]
    kept, st = R.apply_subject_gate("我几点睡？", rows)
    ok("self 目标：删整条他人的", "bro-sleep" not in _ids(kept), _ids(kept))
    ok("self 目标：保留自我的", "self-sleep" in _ids(kept), _ids(kept))
    ok("self 目标：我的猫保留（自我所属对象）", "cat" in _ids(kept), _ids(kept))
    ok("self 目标：技术对象保留", "object" in _ids(kept), _ids(kept))
    ok("self 目标：无 facts 保留", "nofact" in _ids(kept), _ids(kept))
    ok("self 目标：混主体条目保留", "mixed" in _ids(kept), _ids(kept))
    ok("self 目标：只删 1 条", st["dropped"] == 1 and st["after"] == 5, str(st))
    ok("self 目标：报出被删主体", st["dropped_subjects"] == ["我弟"], str(st))


def test_apply_other():
    rows = [
        {"memory_id": "self-sleep", "facts": [_fact("我")]},
        {"memory_id": "bro-sleep", "facts": [_fact("我弟", value="凌晨一点才睡")]},
        {"memory_id": "nofact", "facts": []},
    ]
    kept, st = R.apply_subject_gate("我弟的睡眠是怎样的？", rows)
    ok("他人目标：只留该主体", _ids(kept) == ["bro-sleep", "nofact"], _ids(kept))
    ok("他人目标：无 facts 保留", "nofact" in _ids(kept))
    ok("他人目标：stats 记 dropped", st["dropped"] == 1, str(st))


def test_apply_no_signal():
    rows = [{"memory_id": "bro-sleep", "facts": [_fact("我弟")]},
            {"memory_id": "self-sleep", "facts": [_fact("我")]}]
    before = _ids(rows)
    kept, st = R.apply_subject_gate("那个后来怎么样了？", rows)
    ok("无信号：一条不删", _ids(kept) == before, _ids(kept))
    ok("无信号：enabled=False", st["enabled"] is False, str(st))


def test_guard_no_matching():
    rows = [{"memory_id": "self-sleep", "facts": [_fact("我")]},
            {"memory_id": "nofact", "facts": []}]
    kept, st = R.apply_subject_gate("我妈的用药是什么？", rows)
    ok("兜底：池里没有目标主体 facts → 不启用", st["enabled"] is False, str(st))
    ok("兜底：一条不删", _ids(kept) == ["self-sleep", "nofact"], _ids(kept))
    ok("兜底：原因如实", st["why"] == "no_matching_facts", str(st))


def test_json_string_facts():
    row = {"memory_id": "json-row",
           "facts": json.dumps([_fact("我弟")], ensure_ascii=False)}
    kept, st = R.apply_subject_gate("我几点睡？", [
        {"memory_id": "self-sleep", "facts": json.dumps([_fact("我")], ensure_ascii=False)},
        row,
    ])
    ok("DB 里的 JSON 字符串 facts 也能解析", _ids(kept) == ["self-sleep"], _ids(kept))
    ok("JSON 字符串：drop 1", st["dropped"] == 1, str(st))


# ---------------------------------------------------------------- ⑤ 关闭时零副作用
def test_disabled_identity():
    rows = [{"memory_id": "a", "facts": [_fact("我弟")]},
            {"memory_id": "b", "facts": [_fact("我")]}]
    plan = R.subject_gate_plan("我几点睡？")
    stats_rows = list(rows)
    # plan 本身不认识"开关"；retrieve 只在开关打开时才调用它。这里断言 plan 的纯函数性：
    plan["enabled"] = False
    kept, st = R.apply_subject_gate_plan(plan, rows)
    ok("plan 关闭时原样返回", _ids(kept) == _ids(stats_rows), _ids(kept))
    ok("plan 关闭时 stats.enabled=False", st["enabled"] is False, str(st))


def main():
    tests = [test_switch, test_subject_owner, test_self_alias_parity,
             test_detect_query_subject, test_negation_window,
             test_apply_self, test_apply_other, test_apply_no_signal,
             test_guard_no_matching, test_json_string_facts, test_disabled_identity]
    for t in tests:
        print(f"\n== {t.__name__} ==")
        t()
    print(f"\n全部通过：{PASS} 项")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
