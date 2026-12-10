# -*- coding: utf-8 -*-
"""方案 C（facts 重排门控）单元测试：默认开 / 值类判定 / 重排文本分流 / 诊断字段。

2026-12-10 起 1.5 安全默认打开（用户拍板）；关掉的行为用显式 False / env=0 验证。
进生产后被测代码就是本仓库 `v2/`。
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CODE = os.path.join(os.path.dirname(HERE), "v2")
sys.path.insert(0, CODE)
sys.stdout.reconfigure(encoding="utf-8")

from services.B4_dual_gate_retrieval import retrieval as R  # noqa: E402
from services.shared import features  # noqa: E402

checks = []


def check(ok, name, detail=""):
    checks.append((ok, name))
    print(("✅ " if ok else "❌ ") + name + (("  " + str(detail)) if detail else ""))


ROW = {
    "memory_id": "m1",
    "summary": "上下文压缩阈值改成 80%",
    "core_entities": ["压缩"],
    "facts": [{"subject": "压缩阈值", "attribute": "阈值", "value": "80%",
               "date": "2026-11-02"}],
}
BASE = "上下文压缩阈值改成 80% 压缩"
FACTS = "上下文压缩阈值改成 80% 压缩阈值 阈值 80% 2026-11-02 压缩"


def main() -> int:
    # ① 1.5 默认开（安全默认）；关掉靠显式 False / env / LIBMEM_DISABLE
    check(features.DEFAULTS.get("rerank_facts_gate") is True,
          "1.5 默认开：features.DEFAULTS['rerank_facts_gate'] is True")
    check(features.enabled("rerank_facts_gate") is True, "默认走 features → 开")
    os.environ["LIBMEM_DISABLE"] = "rerank_facts_gate"
    check(features.enabled("rerank_facts_gate") is False, "LIBMEM_DISABLE 可一票关掉")
    os.environ.pop("LIBMEM_DISABLE", None)
    os.environ.pop("LIBMEM_RERANK_FACTS_GATE", None)
    check(R.rerank_facts_gate_enabled(False) is False, "显式 False 优先（关）")
    check(R.rerank_facts_gate_enabled(True) is True, "显式 True 优先（开）")
    os.environ["LIBMEM_RERANK_FACTS_GATE"] = "0"
    check(R.rerank_facts_gate_enabled() is False, "env=0 强制关")
    os.environ["LIBMEM_RERANK_FACTS_GATE"] = "1"
    check(R.rerank_facts_gate_enabled() is True, "env=1 强制开")
    os.environ.pop("LIBMEM_RERANK_FACTS_GATE", None)
    # config 层：features.enabled 走 config.yaml 的 features: 段（这里替换配置段，不碰文件）
    _orig_cfg = features._config_section
    try:
        features._config_section = lambda: {"rerank_facts_gate": True}
        check(R.rerank_facts_gate_enabled() is True, "config 层 features.rerank_facts_gate=true 生效")
        os.environ["LIBMEM_DISABLE"] = "rerank_facts_gate"
        check(R.rerank_facts_gate_enabled() is False, "LIBMEM_DISABLE 可一票关掉")
        os.environ.pop("LIBMEM_DISABLE", None)
    finally:
        features._config_section = _orig_cfg

    # ② 值类判定（词面 / 值形状 / 规则档位）
    pos = ["上下文压缩阈值现在设成多少？", "沿革表里当前生效的版本号是哪个？",
           "项目许可证换成 MIT 是哪天？", "data/cold_vault/", "200行/25KB",
           "每轮对话结束自动追加", "~/.claude/skills/xilian-memory/SKILL.md"]
    neg = ["那天后来怎么样了，我们把整件事从头到尾又复盘了一遍，最后还是决定先不动。",
           "数据库备份恢复演练的记录还在不在"]  # 长句 >40 字 / 无疑问标记但有疑问语气
    for q in pos:
        check(R.is_value_query(q), f"判值类：{q[:24]}")
    check(not R.is_value_query(neg[0]), "长陈述句不判值类（>40 字或非片段）")
    check(R.is_value_query("data/cold_vault/", "shape"), "rule=shape：值片段命中")
    check(not R.is_value_query("data/cold_vault/", "word"), "rule=word：值片段不命中")
    check(not R.is_value_query("阈值设成多少", "shape"), "rule=shape：问句不命中")
    check(R.is_value_query("阈值设成多少", "word"), "rule=word：问句命中（词面）")
    hits = R.value_query_hits("上下文压缩阈值现在设成多少？")
    check(hits["value_query"] and "多少" in hits["words"] and "阈值" in hits["words"],
          "判定返回命中词（诊断用）", hits["words"])

    # ③ 重排文本分流（只改这一层：facts 不进/进）
    off = R._rerank_docs([ROW], query_text="定时那个后来怎么弄的？", facts_gate=False)[0]
    on_val = R._rerank_docs([ROW], query_text="阈值现在设成多少？", facts_gate=True)[0]
    on_non = R._rerank_docs([ROW], query_text="定时那个后来怎么弄的？", facts_gate=True)[0]
    check(off == BASE, "关：重排文本 = summary+entities（与 _candidate_text 一致）", off)
    check(on_val == FACTS, "开 + 值类：重排文本带 facts", on_val)
    check(on_non == BASE, "开 + 非值类：重排文本仍不带 facts", on_non)
    check(R._candidate_text(ROW) == BASE, "_candidate_text 未被本开关改动（向量面不变）")
    check(R._candidate_text_with_facts(ROW) == FACTS, "_candidate_text_with_facts 为 12-08 口径")

    # ④ 接线：retrieve / rerank_top 接受开关，且不进 features 白名单外的名字
    check("rerank_facts_gate" in R.retrieve.__code__.co_varnames, "retrieve 接受 rerank_facts_gate 参数")
    check("facts_gate" in R.rerank_top.__code__.co_varnames, "rerank_top 接受 facts_gate 参数")
    check("facts_gate" in R._rerank_docs.__code__.co_varnames,
          "_rerank_docs 接受 facts_gate 参数")
    check("rerank_facts_gate" in features.DEFAULTS, "开关登记在 shared/features.DEFAULTS")

    print(f"\n方案 C 门控：{sum(1 for ok, _ in checks if ok)}/{len(checks)} 条断言通过")
    return 0 if all(ok for ok, _ in checks) else 1


if __name__ == "__main__":
    sys.exit(main())
