# -*- coding: utf-8 -*-
"""③④ 的前后对比：去重、升温、审计三段各自省了多少。

升温与审计会写库，所以全程在 header.db 的**临时副本**上跑
（sqlite3 backup API 拷贝，不碰线上库），结束即删。
"""
import os
import shutil
import sqlite3
import statistics
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
V2 = os.path.dirname(HERE)
sys.path.insert(0, V2)
os.chdir(V2)

from services.B4_dual_gate_retrieval import retrieval as R  # noqa: E402
from services.B3_header_engine import sqlite_store as S  # noqa: E402
from services.B3_header_engine import get_by_id, update_heat_count, get_conn  # noqa: E402
from services.B5_heat_state import HeatStateMachine  # noqa: E402
from services.B7_audit import AuditLogger  # noqa: E402

REAL_DB = os.path.join(V2, "data", "index", "header.db")
QUERY = "如果我想优化的话，就是优化第二次、第三次的那个检索，这个检索能不能优化？"


def med(xs):
    return statistics.median(xs)


def bench(label, fn, rounds=10):
    def timed():
        t0 = time.perf_counter()
        fn()
        return (time.perf_counter() - t0) * 1000

    timed()
    xs = [timed() for _ in range(rounds)]
    print("%-46s 中位 %7.2f ms   min %7.2f" % (label, med(xs), min(xs)))
    return med(xs)


def old_heat(items):
    machine = HeatStateMachine()
    for item in items:
        mid = item.get("memory_id")
        row = get_by_id(mid)
        heat = float((row or {}).get("heat") or 0.0)
        cnt = int((row or {}).get("count") or 0)
        nh, nc, _ = machine.apply_action(heat, cnt, "retrieval_hit")
        update_heat_count(mid, heat_delta=nh - heat, count_delta=nc - cnt)


def old_audit(items, trace_id):
    ids = [i.get("memory_id") for i in items]
    a = AuditLogger()
    a.log_search({"query": QUERY, "phase": "bench"}, ids, trace_id=trace_id)
    a.log("write", {"kind": "retrieval_heat", "applied": len(ids)}, "[]",
          trace_id=trace_id)


def new_audit(items, trace_id):
    ids = [i.get("memory_id") for i in items]
    conn = get_conn()
    try:
        a = AuditLogger()
        a.log_search({"query": QUERY, "phase": "bench"}, ids,
                     trace_id=trace_id, conn=conn)
        a.log("write", {"kind": "retrieval_heat", "applied": len(ids)}, "[]",
              trace_id=trace_id, conn=conn)
    finally:
        conn.close()


class _ConnReuse:
    """③ 的完整形态：升温 + 两条审计共用一条连接。"""

    def __init__(self, items, trace_id):
        self.items, self.trace_id = items, trace_id

    def __call__(self):
        conn = get_conn()
        try:
            R._apply_retrieval_heat(self.items, conn=conn)
            a = AuditLogger()
            ids = [i.get("memory_id") for i in self.items]
            a.log_search({"query": QUERY}, ids, trace_id=self.trace_id, conn=conn)
            a.log("write", {"kind": "retrieval_heat"}, "[]",
                  trace_id=self.trace_id, conn=conn)
        finally:
            conn.close()


def main():
    items = R.retrieve(QUERY, max_items=8, apply_heat=False)["items"]
    print("交付 %d 条；库 %s\n" % (len(items), REAL_DB))

    print("=== ④ 交付层去重（30 条列表）===")
    big = R.retrieve(QUERY, max_items=30, apply_heat=False)["items"]

    def old_dedupe():
        kept = []
        for it in big:
            t = R._candidate_text(it)
            if any(R._near_dup_text(t, R._candidate_text(k), 0.9) for k in kept):
                continue
            kept.append(it)
        return kept

    bench("旧：每对重算 bigram + 并集", old_dedupe, 30)
    bench("新：bigram 建一次 + 长度比预筛", lambda: R.dedupe_near(big, 0.9, {}), 30)

    # ---- 升温 / 审计：临时副本 ----
    tmpdir = tempfile.mkdtemp(prefix="libmem-perf-")
    tmp_db = os.path.join(tmpdir, "header.db")
    src = sqlite3.connect(REAL_DB)
    dst = sqlite3.connect(tmp_db)
    with dst:
        src.backup(dst)
    src.close()
    dst.close()
    S._get_db_path = lambda: tmp_db          # 这一进程内所有写操作落到副本

    try:
        print("\n=== ③ 升温（8 条交付）===")
        bench("旧：每条各开连接（读+写各一次）", lambda: old_heat(items), 8)
        bench("新：一次批量读 + 一个事务批量写",
              lambda: R._apply_retrieval_heat(items), 8)

        print("\n=== ③ 审计（search + write 两条）===")
        bench("旧：两条各开连接", lambda: old_audit(items, "bench-old"), 8)
        bench("新：两条共用一条连接", lambda: new_audit(items, "bench-new"), 8)

        print("\n=== ③ 合计（升温 + 两条审计）===")
        bench("旧路径", lambda: (old_heat(items), old_audit(items, "bench-o2")), 8)
        bench("新路径（共用一条连接）", _ConnReuse(items, "bench-n2"), 8)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    main()
