# -*- coding: utf-8 -*-
"""WP2 产品级度量 · 机制断言（2026-12-04，三项交付书 §二 WP2）

**判据（机制断言，不看模型回复 / 不碰真库）**
    1. 空库、极小样本都不崩；
    2. 分母为 0 → 输出「未测」，**不是 0/0、不是 0%**；
    3. 分母 <20 → 必须带 95% 区间（Wilson），并标小样本；
    4. 找回成本在无 audit 行（或没有终点）时为「未测」；
    5. 口径文档里的指标名与脚本输出键**同名一一对应**；
    6. 只读：跑完指标后库内行数一条不变；脚本里没有 LLM/网络入口。

**跑法**
    python test/test-wp2-metrics.py

**为什么不用真库**：`SHUFANG_DATA_DIR` 指向临时目录，config 自动生成、header.db 全新落地，
测试结束整目录删掉 —— 不碰 `v2/data` 一个字节。
"""
import datetime
import importlib.util
import json
import os
import shutil
import sys
import tempfile

# 必须在 import services 之前设：loader 在导入期解析 BASE_DIR
TMP = tempfile.mkdtemp(prefix="libmem-wp2-metrics-")
os.environ["SHUFANG_DATA_DIR"] = TMP
os.environ.pop("LIBMEM_DISABLE", None)

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
V2 = os.path.join(PLUGIN_ROOT, "v2")
METRICS_PATH = os.path.join(PLUGIN_ROOT, "bin", "libmem-metrics.py")
CIRC_DOC = os.path.join(PLUGIN_ROOT, "docs", "LibMem-产品度量-口径.md")
sys.path.insert(0, V2)

from services.B3_header_engine import init_db, get_conn, bulk_insert  # noqa: E402
from services.B7_audit.audit import _integrity_hash, ACTIONS, AuditLogger  # noqa: E402


def _load_metrics_module():
    """按路径加载 `bin/libmem-metrics.py`（文件名带连字符，不能普通 import）。"""
    spec = importlib.util.spec_from_file_location("libmem_metrics_under_test", METRICS_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


METRICS = _load_metrics_module()
TODAY = datetime.date.today()


def _say(text: str) -> None:
    print(f"OK {text}")


# ================================================================ 库操作（只在本测试的临时库）
def _make_succession_table() -> None:
    """沿革表不在 schema.sql 里（由 succession._ensure 建）；测试里按同一 DDL 落一张。"""
    conn = get_conn()
    try:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS succession (
              memory_id    TEXT PRIMARY KEY,
              work         TEXT NOT NULL,
              valid_from   TEXT,
              valid_to     TEXT,
              superseded_by TEXT,
              is_current   INTEGER DEFAULT 1,
              built_at     TEXT
            );
        """)
    finally:
        conn.close()


def _insert_succession(memory_id: str, work: str, is_current: int,
                       superseded_by: str = "", valid_from: str = "") -> None:
    conn = get_conn()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO succession(memory_id, work, valid_from, valid_to, "
            "superseded_by, is_current, built_at) VALUES(?,?,?,?,?,?,?)",
            (memory_id, work, valid_from, None, superseded_by or None,
             int(is_current), datetime.datetime.now().isoformat(timespec="seconds")))
    finally:
        conn.close()


def _insert_audit(trace_id: str, action: str, payload, ts: datetime.datetime,
                  header: dict | None = None) -> None:
    header_json = json.dumps(header or {}, ensure_ascii=False)
    payload_ref = json.dumps(payload, ensure_ascii=False) if not isinstance(payload, str) else payload
    conn = get_conn()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO audit_log(trace_id, request_id, session_id, ts, actor, "
            "action, header_snapshot, payload_ref, decided_by, integrity_hash) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (trace_id, "", "", ts.isoformat(), "agent", action, header_json, payload_ref,
             "user", _integrity_hash(header_json, payload_ref)))
    finally:
        conn.close()


def _counts() -> dict:
    conn = get_conn()
    try:
        out = {}
        for table in ("memories", "audit_log"):
            out[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        try:
            out["succession"] = conn.execute("SELECT COUNT(*) FROM succession").fetchone()[0]
        except Exception:                    # noqa: BLE001 - 表可能还没建
            out["succession"] = None
        return out
    finally:
        conn.close()


# ================================================================ 用例
def case_empty_db() -> None:
    """空库（有 schema、没有数据）：4 个输出键都在，全部「未测」，不崩、不出 0/0。"""
    result = METRICS.collect_metrics(days=30)
    metrics = result["metrics"]
    assert set(metrics) == set(METRICS.METRIC_KEYS), f"输出键少了/多了：{set(metrics)}"

    for key, metric in metrics.items():
        assert metric["available"] is False, f"空库 {key} 不该有数"
        assert metric["denominator"] == 0, f"空库 {key} 分母应为 0，实际 {metric['denominator']}"
        assert metric["rate"] is None, f"空库 {key} 不能给点估计"
        assert metric["ci95"] is None, f"空库 {key} 不能给区间（没有样本）"
        assert metric["unavailable_reason"], f"空库 {key} 必须说明为什么未测"

    text = METRICS.format_report(result)
    assert "未测" in text, "空库报告必须写「未测」"
    assert "0/0" not in text, "分母 0 时不许输出 0/0"
    assert "0.0%" not in text.split("找回完成率")[0], "空库不许把未测写成 0%"
    # JSON 里不能出现 NaN/Infinity（会把下游解析打挂）
    json.dumps(result, ensure_ascii=False, allow_nan=False)
    _say("空库：4 个输出键全「未测」，无 0/0、无 NaN，不崩")


def case_small_sample() -> None:
    """极小样本（分母 <20）：出数 + 必须带 Wilson 区间 + 标小样本；窗口过滤生效。"""
    today = TODAY.isoformat()
    old = (TODAY - datetime.timedelta(days=200)).isoformat()
    bulk_insert([
        # 同一事实陈述两次（版本+数量相同、实体相同）→ 1 次重复 / 5 条
        {"memory_id": "m1", "summary": "确认记忆库版本为 1.4.3，共 950 条记录",
         "core_entities": ["记忆库", "版本"], "source_date": today,
         "created_at": today + "T09:00:00", "session_id": "s1"},
        {"memory_id": "m2", "summary": "再次确认记忆库版本为 1.4.3，共 950 条记录",
         "core_entities": ["记忆库", "版本"], "source_date": today,
         "created_at": today + "T10:00:00", "session_id": "s1"},
        # 三条互不相同的陈述（不制造重复）
        {"memory_id": "m3", "summary": "检索 P95 为 280 ms", "core_entities": ["检索", "延迟"],
         "source_date": today, "created_at": today + "T11:00:00", "session_id": "s1"},
        {"memory_id": "m4", "summary": "评测卷 A 得分 64.3%", "core_entities": ["评测", "卷 A"],
         "source_date": today, "created_at": today + "T12:00:00", "session_id": "s1"},
        {"memory_id": "m5", "summary": "索引命中率 94.6%", "core_entities": ["检索", "命中率"],
         "source_date": today, "created_at": today + "T13:00:00", "session_id": "s1"},
        # 窗口外：与 m1 同一事实，但 200 天前 → 必须被窗口过滤掉（不进分母）
        {"memory_id": "m_old", "summary": "确认记忆库版本为 1.4.3，共 950 条记录",
         "core_entities": ["记忆库", "版本"], "source_date": old,
         "created_at": old + "T09:00:00", "session_id": "s0"},
    ])

    _make_succession_table()
    # 多值 work：m1（旧）→ m2（现行）；m1 的 summary 与 m2 值族相同但值不同（1.4.3 vs 1.4.4）
    bulk_insert([{"memory_id": "m6", "summary": "记忆库版本更新为 1.4.4，共 960 条记录",
                  "core_entities": ["记忆库", "版本"], "source_date": today,
                  "created_at": today + "T14:00:00", "session_id": "s1"}])
    _insert_succession("m1", "记忆库版本", is_current=0, superseded_by="m6", valid_from=today)
    _insert_succession("m6", "记忆库版本", is_current=1, valid_from=today)
    _insert_succession("m3", "检索延迟", is_current=1, valid_from=today)

    # 一次检索交付：返回 m1（该多值 work 的旧值、非现行）→ 交付未标现行
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    _insert_audit("t-search", "search", ["m1"],
                  now_utc, {"query": "记忆库版本现在是多少"})

    result = METRICS.collect_metrics(days=30)
    metrics = result["metrics"]

    repeat = metrics["repeat_tell_rate"]
    assert repeat["available"] is True, "有 6 条窗口内记忆，重复交代率应该可测"
    assert repeat["denominator"] == 6, f"窗口应只数 6 条（窗口外 m_old 不计），实际 {repeat['denominator']}"
    assert repeat["numerator"] == 1, f"应只判 1 次重复（m2 复述 m1），实际 {repeat['numerator']}"
    assert repeat["ci95"] is not None and len(repeat["ci95"]) == 2, "分母<20 必须给区间"
    assert 0.0 <= repeat["ci95"][0] <= repeat["rate"] <= repeat["ci95"][1] <= 1.0
    assert repeat["small_sample"] is True, "分母 6 <20 必须标小样本"
    assert repeat["caliber_source"] in ("memories_replay", "audit_log")

    raw = metrics["contradiction_rate_raw"]
    assert raw["available"] is True, "有 search 交付命中多值 work，原始矛盾率应该可测"
    assert raw["numerator"] == 1 and raw["denominator"] == 1
    assert raw["ci95"] is not None and raw["small_sample"] is True, "分母<20 必须给区间+小样本"
    assert raw["rate"] == 1.0

    chain = metrics["false_chain_rate"]
    assert chain["available"] is True, "有 supersede 边，假链率应该可测"
    assert chain["denominator"] == 1
    assert chain["ci95"] is not None and chain["small_sample"] is True, "分母<20 必须给区间+小样本"
    assert chain["true_edges"] + chain["numerator"] == chain["denominator"], \
        "真边 + 假边 必须等于全部边"

    cost = metrics["retrieval_cost"]
    assert cost["available"] is False, "有 search 但没有 drilldown L3 终点 → 找回成本必须未测"
    assert "没有一次跟到 drilldown L3" in cost["unavailable_reason"]

    text = METRICS.format_report(result)
    assert "[0" in text or "%," in text, "报告里要能看到区间"
    _say("极小样本：3 个数都出数、都带区间并标小样本；窗口外记忆被过滤；无终点找回成本=未测")


def case_retrieval_cost() -> None:
    """补一条 drilldown L3 → 找回成本可测（轮次/墙钟），仍然 <20 报区间。"""
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    start = now_utc - datetime.timedelta(seconds=3)
    _insert_audit("t-search", "search", ["m1"], start, {"query": "记忆库版本"})
    _insert_audit("t-dd", "drilldown", "m1", now_utc,
                  {"depth": "L3", "found": True, "layer": "warm"})

    result = METRICS.collect_metrics(days=30)
    cost = result["metrics"]["retrieval_cost"]
    assert cost["available"] is True, "有 search→drilldown L3，找回成本应该可测"
    assert cost["denominator"] == 1, f"只应有 1 次有终点找回，实际 {cost['denominator']}"
    assert cost["numerator"] == 2, f"1 次 search + 1 次 drilldown = 2 轮，实际 {cost['numerator']}"
    assert abs(cost["avg_rounds"] - 2.0) < 1e-9
    assert cost["avg_seconds"] >= 3.0, "墙钟应 ≥ search→drilldown 的秒差"
    assert cost["rounds_ci95"] and cost["seconds_ci95"], "分母<20 成本也要给区间"
    assert cost["small_sample"] is True
    _say("找回成本：search→drilldown L3 可测（2 轮 / 3s），<20 报区间")


def case_audit_action() -> None:
    """B7 审计只加不改：原有 5 个动作都在，新增 `repeat_tell` 可正常落盘。"""
    assert {"search", "write", "drilldown", "export", "delete"} <= ACTIONS, "原有动作被删了"
    assert "repeat_tell" in ACTIONS, "ACTIONS 里没有 repeat_tell（WP2 交付书 §2.2）"

    logger = AuditLogger()
    trace_id = logger.log("repeat_tell", {"rule": "entity+value normalized", "hit": 1},
                          "memory:demo", request_id="req-wp2")
    assert trace_id, "repeat_tell 审计没返回 trace_id"
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT action, decided_by FROM audit_log WHERE trace_id=?", (trace_id,)).fetchone()
    finally:
        conn.close()
    assert row and row["action"] == "repeat_tell", "repeat_tell 审计行没落盘"
    assert row["decided_by"] == "user", "log() 默认 decided_by 语义被改了"
    _say("B7 审计：原有 5 动作保留，repeat_tell 可落盘；log()/默认语义未变")


def case_readonly() -> None:
    """只读断言：跑一遍指标，库内行数一条不变；脚本里没有 LLM/网络入口。"""
    before = _counts()
    METRICS.collect_metrics(days=30)
    after = _counts()
    assert before == after, f"指标脚本写了库！{before} → {after}"

    with open(METRICS_PATH, "r", encoding="utf-8") as fh:
        source = fh.read()
    assert "query_only" in source, "指标脚本必须把连接锁成只读（PRAGMA query_only=ON）"
    for forbidden in ("import requests", "import httpx", "openai", "llm_router",
                      "urllib.request", "http://", "https://"):
        assert forbidden not in source, f"指标脚本里出现了网络/模型入口：{forbidden}"
    _say("只读：跑完指标库内行数不变；脚本无 requests/openai/llm/http 入口（零 LLM）")


def case_doc_keys() -> None:
    """口径文档 ↔ 脚本输出键：同名、一一对应（交付书 §2.3#1 / §2.3#5 可审查）。"""
    assert os.path.exists(CIRC_DOC), f"缺口径文档：{CIRC_DOC}"
    with open(CIRC_DOC, "r", encoding="utf-8") as fh:
        doc = fh.read()

    result = METRICS.collect_metrics(days=30)
    output_keys = set(result["metrics"])
    expected = set(METRICS.METRIC_KEYS)
    assert output_keys == expected, f"脚本输出键与 METRIC_KEYS 不一致：{output_keys} != {expected}"

    missing = [key for key in expected if key not in doc]
    assert not missing, f"口径文档里缺这些脚本输出键（必须同名）：{missing}"

    # 三个指标名（人话）必须都在：重复交代率 / 矛盾率 / 找回成本
    for name in ("重复交代率", "矛盾率", "找回成本"):
        assert name in doc, f"口径文档缺指标名：{name}"

    # 硬约束必须写进口径文档
    for phrase in ("纯规则", "零 LLM", "_norm", "_key", "零新增采集", "双口径", "Wilson"):
        assert phrase in doc, f"口径文档缺硬约束表述：{phrase}"

    # 脚本自己也声明口径文档路径，避免以后文档改名两边不一致
    assert result["caliber_doc"] in doc or "LibMem-产品度量-口径" in doc
    _say("口径文档：4 个输出键同名一一对应；三指标名、零 LLM/双口径/零新增采集均在文档里")


def main() -> int:
    try:
        init_db()
        case_empty_db()
        case_small_sample()
        case_retrieval_cost()
        case_audit_action()
        case_readonly()
        case_doc_keys()
        print("\nWP2 产品度量：6 组机制断言全过（覆盖交付书 §2.3 的 6 条判据）")
        return 0
    finally:
        shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
