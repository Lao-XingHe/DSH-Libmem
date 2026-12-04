# -*- coding: utf-8 -*-
"""WP1.2.3 提炼批次 staging · 机制断言（2026-12-04，三项交付书 §1.3 验收 #3）

**判据（机制断言）**
    1. 正常批次：整批进库，staging 状态 committed；
    2. 校验失败：整批不进库，memories 一行不多；
    3. **中途失败：半批残留必须 0 条**（这是交付书点名的那条）。

**跑法**
    python test/test-wp1-staging.py

隔离方式同 test-wp1-empty-guard.py：`SHUFANG_DATA_DIR` 指临时目录，不碰真库。
"""
import os
import shutil
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="libmem-wp1-staging-")
os.environ["SHUFANG_DATA_DIR"] = TMP
os.environ.pop("LIBMEM_DISABLE", None)

V2 = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "v2")
sys.path.insert(0, V2)

from services.B3_header_engine import init_db, count_total  # noqa: E402
from services.B3_header_engine import staging  # noqa: E402
from services.shared import features  # noqa: E402


def _mem(mid: str, **over) -> dict:
    base = {"memory_id": mid, "summary": f"摘要 {mid}", "task_type": "研究",
            "session_id": "s", "time_bucket": "2026-12", "core_entities": ["实体"],
            "source_date": "2026-12-01"}
    base.update(over)
    return base


def case_valid_batch() -> None:
    features.reset_cache()
    assert features.enabled("extract_staging") is True, "默认应该是开"
    before = count_total()
    rep = staging.apply_batch([_mem("s1"), _mem("s2"), _mem("s3")])
    assert rep["ok"], f"正常批次应成功：{rep}"
    assert rep["written"] == 3, rep
    assert count_total() == before + 3, f"应 +3 行，实际 {count_total() - before}"
    st = staging.batch_status(rep["batch_id"])
    assert st["counts"].get("committed") == 3, st
    print("OK 正常批次：3 条整批进库，staging 状态 committed=3")


def case_validate_reject() -> None:
    before = count_total()
    rep = staging.apply_batch([_mem("b1"), _mem("b2", summary="")])
    assert not rep["ok"], "有行缺 summary 应整批否决"
    assert rep["written"] == 0 and count_total() == before, "校验失败不许写库"
    print(f"OK 校验失败：整批未写入（memories 仍 {before} 行），原因={rep['error'][:60]}…")


def case_midway_failure() -> None:
    """模拟「写到一半炸了」：插入一半后抛异常，必须整批回滚、0 残留。"""
    before = count_total()
    orig = staging.upsert_rows
    calls = {"n": 0}

    def boom(rows, conn=None):
        calls["n"] += 1
        orig(rows[: max(1, len(rows) // 2)], conn=conn)   # 先真写一半
        raise RuntimeError("模拟 commit 中途失败")

    staging.upsert_rows = boom
    try:
        rep = staging.apply_batch([_mem("f1"), _mem("f2"), _mem("f3")])
    finally:
        staging.upsert_rows = orig

    assert calls["n"] == 1, "应走到提交阶段"
    assert not rep["ok"], f"中途失败必须报错：{rep}"
    after = count_total()
    assert after == before, f"半批残留！失败前 {before} 行，失败后 {after} 行（应相等）"
    st = staging.batch_status(rep["batch_id"])
    assert st["counts"].get("failed") == 3, f"批次应标 failed：{st}"
    print(f"OK 中途失败：半批残留 0 条（{before}→{after}），批次已标 failed=3")


def case_switch_off() -> None:
    os.environ["LIBMEM_DISABLE"] = "extract_staging"
    features.reset_cache()
    try:
        assert features.enabled("extract_staging") is False
        # index_warm 的 else 分支就是 1.4.3 的 bulk_insert 直写；这里只断言开关可关，
        # 直写语义在 test-wp1-empty-guard.py 里已有覆盖。
        print("OK 开关关：features.extract_staging=False（回滚到 bulk_insert 直写）")
    finally:
        os.environ.pop("LIBMEM_DISABLE", None)
        features.reset_cache()


def main() -> int:
    try:
        init_db()
        case_valid_batch()
        case_validate_reject()
        case_midway_failure()
        case_switch_off()
        print("\nWP1.2.3 staging：4 条断言全过（含「半批残留 0 条」）")
        return 0
    finally:
        shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
