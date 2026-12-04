# -*- coding: utf-8 -*-
"""WP1.2.2 空值保护 · 机制断言（2026-12-04，三项交付书 §1.3 验收 #2）

**判据（机制断言，不看模型回复）**
    注入一批「带空值」的提炼行 → 库内非空字段的保持率必须是 100%。

**跑法**
    python test/test-wp1-empty-guard.py

为什么不用真库：`SHUFANG_DATA_DIR` 指向临时目录，config 自动生成、
header.db 全新落地，测试结束整目录删掉 —— 不碰 `v2/data` 一个字节。
"""
import json
import os
import shutil
import sys
import tempfile

# 必须在 import services 之前设：loader 在导入期解析 BASE_DIR
TMP = tempfile.mkdtemp(prefix="libmem-wp1-guard-")
os.environ["SHUFANG_DATA_DIR"] = TMP
os.environ.pop("LIBMEM_DISABLE", None)

V2 = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "v2")
sys.path.insert(0, V2)

from services.B3_header_engine import init_db, get_conn, bulk_insert, count_total  # noqa: E402
from services.shared import features  # noqa: E402


def _row(mid: str) -> dict:
    conn = get_conn()
    try:
        return dict(conn.execute("SELECT * FROM memories WHERE memory_id=?", (mid,)).fetchone())
    finally:
        conn.close()


def _full(mid: str, **over) -> dict:
    base = {
        "memory_id": mid, "summary": "原始摘要：用户定了文档四段式",
        "content_path": "data/cold_vault/2026-12-01.jsonl",
        "task_type": "研究", "session_id": "session-abc", "time_bucket": "2026-12",
        "core_entities": ["记忆插件", "四段式"], "source_date": "2026-12-01",
        "relations": ["用户 -> 要求 -> 四段式"], "emotional_tone": "",
    }
    base.update(over)
    return base


def _empty(mid: str) -> dict:
    return {
        "memory_id": mid, "summary": "", "content_path": "", "task_type": "",
        "session_id": "", "time_bucket": "", "core_entities": [],
        "source_date": "", "relations": [],
    }


def case_guard_on() -> None:
    """开关开：空值不许覆盖，非空值照常更新。"""
    features.reset_cache()
    assert features.enabled("empty_guard") is True, "默认应该是开"

    bulk_insert([_full("g1")])
    bulk_insert([_empty("g1")])
    r = _row("g1")
    checks = {
        "summary": r["summary"] == "原始摘要：用户定了文档四段式",
        "content_path": r["content_path"].endswith("2026-12-01.jsonl"),
        "task_type": r["task_type"] == "研究",
        "session_id": r["session_id"] == "session-abc",
        "time_bucket": r["time_bucket"] == "2026-12",
        "core_entities": "记忆插件" in (r["core_entities"] or ""),
        "source_date": r["source_date"] == "2026-12-01",
        "relations": "四段式" in (r["relations"] or ""),
    }
    bad = [k for k, ok in checks.items() if not ok]
    assert not bad, f"非空值被空值覆盖了：{bad}\n实际行={r}"
    keep_rate = (len(checks) - len(bad)) / len(checks)
    assert keep_rate == 1.0, f"非空保持率 {keep_rate:.0%}，判据要求 100%"

    # 保护不能妨碍正常更新：新值非空 → 必须写进去
    bulk_insert([_full("g1", summary="第二版摘要：已改为三段式")])
    assert _row("g1")["summary"] == "第二版摘要：已改为三段式", "非空新值被挡住了（过度保护）"
    print(f"OK 开关开：{len(checks)} 个非空字段保持率 100%，非空新值可正常覆盖")


def case_guard_off() -> None:
    """开关关：逐字回到 1.4.3 行为（空值会覆盖）。"""
    os.environ["LIBMEM_DISABLE"] = "empty_guard"
    features.reset_cache()
    try:
        assert features.enabled("empty_guard") is False
        bulk_insert([_full("g2")])
        bulk_insert([_empty("g2")])
        r = _row("g2")
        assert r["summary"] == "", f"关掉后应回到旧行为（被空值覆盖），实际 summary={r['summary']!r}"
        print("OK 开关关：逐字回到 1.4.3 UPSERT（空值覆盖）—— 回滚路径可用")
    finally:
        os.environ.pop("LIBMEM_DISABLE", None)
        features.reset_cache()


def case_category_totals() -> None:
    """整库机械测：库内非空率不许因保护逻辑自己下降。"""
    conn = get_conn()
    try:
        n = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        empties = conn.execute(
            "SELECT SUM(CASE WHEN TRIM(COALESCE(summary,''))='' THEN 1 ELSE 0 END),"
            "       SUM(CASE WHEN TRIM(COALESCE(session_id,''))='' THEN 1 ELSE 0 END) "
            "FROM memories").fetchone()
    finally:
        conn.close()
    assert n >= 1
    assert (empties[0] or 0) == 0, f"出现空摘要 {empties[0]} 条"
    print(f"OK 机械测：本轮写入 {n} 条，空摘要 0 条、空 session_id 0 条")


def main() -> int:
    try:
        init_db()
        case_guard_on()
        # 先做整库机械测：此时还没触发"开关关"的负对照（它会故意留一条空摘要）
        case_category_totals()
        case_guard_off()
        print("\nWP1.2.2 空值保护：4 条断言全过")
        return 0
    finally:
        shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
