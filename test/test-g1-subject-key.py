# -*- coding: utf-8 -*-
"""G1 主体归一 + 同槽同日写序回归（2026-12-10 真实库断点修复）。

覆盖四件事：
1. **别名正例**：小模型/默认模型/提炼模型、压缩阈值/上下文压缩阈值、
   重排服务/llama-server 并发 → 同一 subject_key，且规则可解释（rule 带出处）。
2. **不误连**：本地模型/重排模型/温记忆索引/检索索引/判断作答模型 等相似名
   不得与「小模型」等合并；`9B/4B 小模型` 不做子串匹配（严格整串）。
3. **同日写序**：同一天同槽两条，按 created_at → 输入写序判新旧；
   **memory_id 字典序反着来也不影响**（旧实现会判反）。
4. **跨天不倒退**：新值日期早于旧值仍不建边（原有硬边界不许被写序改坏）。

跑法：python test/test-g1-subject-key.py
"""
import os
import sqlite3
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
V2 = os.path.abspath(os.path.join(HERE, "..", "v2"))
sys.path.insert(0, V2)

from services.B8_catalog import write_side_status as W  # noqa: E402

PASS = 0


def ok(name, cond, detail=""):
    global PASS
    if not cond:
        print(f"FAIL {name} {detail}")
        raise SystemExit(1)
    PASS += 1
    print(f"OK {name}")


def _fresh_conn():
    path = os.path.join(tempfile.mkdtemp(prefix="libmem-g1-subj-"), "header.db")
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    W.ensure_tables(conn)
    return conn


def _fact(subject, attribute, value, date, quote="原文证据"):
    return {"subject": subject, "attribute": attribute, "value": value,
            "date": date, "source_quote": quote}


def _mem(mid, date, facts, created_at=""):
    m = {"memory_id": mid, "source_date": date, "facts": facts}
    if created_at:
        m["created_at"] = created_at
    return m


def _run(mems, conn):
    os.environ["LIBMEM_WRITE_SIDE_STATUS"] = "1"
    return W.mark_batch(mems, conn=conn, existing_ids=set())


def _rows(conn):
    return [dict(r) for r in conn.execute(
        "SELECT memory_id, subject_key, subject, attribute, value, status, "
        "superseded_by, seq FROM fact_status ORDER BY subject_key, attribute, seq")]


def _edges(conn):
    return [dict(r) for r in conn.execute(
        "SELECT old_memory_id, new_memory_id, subject_key, attribute, old_value, new_value "
        "FROM fact_succession_edges")]


# ---------------------------------------------------------------- ① 别名正例
def test_alias_positive():
    same = [
        ("小模型", "默认模型"),
        ("小模型", "提炼模型"),
        ("压缩阈值", "上下文压缩阈值"),
        ("重排服务", "llama-server 并发"),
    ]
    for a, b in same:
        da, db = W.subject_key_detail(a), W.subject_key_detail(b)
        ok(f"同键：{a} == {b}", da["key"] == db["key"],
           f'{da} vs {db}')
        ok(f"别名规则可解释：{b}", db["rule"] != "identity", db["rule"])
    ok("英文大小写归一：LLAMA-SERVER 并发",
       W.subject_key("LLAMA-SERVER 并发") == W.subject_key("llama-server 并发"))
    ok("去空白：llama-server   并发 / llama-server 并发",
       W.subject_key("llama-server   并发") == "重排服务")
    ok("全半角归一：ｌｌａｍａ－ｓｅｒｖｅｒ 并发",
       W.subject_key("ｌｌａｍａ－ｓｅｒｖｅｒ 并发") == "重排服务")
    ok("去前缀：项目许可证 == 许可证",
       W.subject_key("项目许可证") == W.subject_key("许可证"))
    ok("去后缀：最大 Add 并发数 == 最大 add",
       W.subject_key("最大 Add 并发数") == W.subject_key("最大 add"))
    ok("第一人称仍归 __self__：我 == 用户", W.subject_key("我") == W.subject_key("用户"))
    ok("空主体仍返回空", W.subject_key("") == "")


# ---------------------------------------------------------------- ② 不误连
def test_alias_negative():
    diff = [
        ("本地模型", "小模型"),          # 9B 主力 vs 3B 小模型，两回事
        ("重排模型", "小模型"),          # 重排器 vs 提炼器
        ("温记忆索引", "检索索引"),      # Whoosh vs FTS5，两个选型
        ("最大 Add 并发数", "重排服务"),  # 入库并发 vs 重排并发
        ("判断/作答模型", "本地模型"),   # 云端判断 vs 本地运行
        ("9B/4B 小模型", "小模型"),      # 严格整串：不做子串包含
        ("定时任务", "守护进程"),        # 未收进别名表 —— 宁可漏链，不许猜
    ]
    for a, b in diff:
        ok(f"不误连：{a} != {b}", W.subject_key(a) != W.subject_key(b),
           f'{W.subject_key_detail(a)} vs {W.subject_key_detail(b)}')


# ---------------------------------------------------------------- ③ 同日写序
def test_same_day_write_order():
    # 故意让「新值」的 id 字典序小于「旧值」：旧实现按 id 排会判反
    old_id, new_id = "ff00aa11bb22", "0000aa11bb22"
    conn = _fresh_conn()
    rep = _run([
        _mem(old_id, "2026-11-06",
             [_fact("小模型", "选型", "LFM2.5-1.2B", "2026-11-06")],
             created_at="2026-11-06T08:45:48"),
        _mem(new_id, "2026-11-06",
             [_fact("默认模型", "选型", "qwen2.5:3b", "2026-11-06")],
             created_at="2026-11-06T12:32:54"),
    ], conn)
    rows = {r["memory_id"]: r for r in _rows(conn)}
    ok("同日按 created_at：旧值=superseded", rows[old_id]["status"] == "superseded")
    ok("同日按 created_at：新值=current", rows[new_id]["status"] == "current")
    ok("同日按 created_at：边指向新值", rows[old_id]["superseded_by"] == new_id)
    ok("同日按 created_at：两条归一成同一 subject_key",
       rows[old_id]["subject_key"] == rows[new_id]["subject_key"] == "小模型")
    conn.close()

    # created_at 缺失时：保持输入列表顺序（bulk_insert 写序），仍不看 id
    conn = _fresh_conn()
    _run([
        _mem(old_id, "2026-11-06", [_fact("小模型", "选型", "LFM2.5-1.2B", "2026-11-06")]),
        _mem(new_id, "2026-11-06", [_fact("小模型", "选型", "qwen2.5:3b", "2026-11-06")]),
    ], conn)
    rows = {r["memory_id"]: r for r in _rows(conn)}
    ok("无 created_at：输入写序生效（旧=superseded）",
       rows[old_id]["status"] == "superseded" and rows[new_id]["status"] == "current")
    conn.close()

    # 输入序反了（新在前、旧在后）→ 按写入序应把「后写的」当新值
    conn = _fresh_conn()
    _run([
        _mem("aaaaaaaaaaaa", "2026-11-06",
             [_fact("小模型", "选型", "qwen2.5:3b", "2026-11-06")]),
        _mem("bbbbbbbbbbbb", "2026-11-06",
             [_fact("小模型", "选型", "LFM2.5-1.2B", "2026-11-06")]),
    ], conn)
    rows = {r["memory_id"]: r for r in _rows(conn)}
    ok("写序反输入：后写者=current、先写者=superseded",
       rows["aaaaaaaaaaaa"]["status"] == "superseded"
       and rows["bbbbbbbbbbbb"]["status"] == "current")
    conn.close()


# ---------------------------------------------------------------- ④ 跨天不倒退
def test_cross_day_still_guard():
    conn = _fresh_conn()
    _run([_mem("c1" * 6, "2026-06-01", [_fact("我", "主食", "米饭", "2026-06-01")])], conn)
    rep = _run([_mem("c2" * 6, "2026-01-01", [_fact("我", "主食", "低碳水", "2026-01-01")])], conn)
    ok("跨天日期倒退：skipped_out_of_order=1", rep["skipped_out_of_order"] == 1)
    ok("跨天日期倒退：不建边", _edges(conn) == [])
    ok("跨天日期倒退：旧值仍 current", _rows(conn)[0]["status"] == "current")
    conn.close()


# ---------------------------------------------------------------- ⑤ 真实负例不建边
NEG_PAIRS = [
    ("本地模型", "选型", "Qwen3.5-9B-Q4_K_M", "2026-10-16",
     "小模型", "选型", "qwen2.5:3b", "2026-05-16"),
    ("重排模型", "选型", "bge-reranker-v2-m3", "2026-11-06",
     "小模型", "选型", "qwen2.5:3b", "2026-05-16"),
    ("温记忆索引", "选型", "Whoosh", "2026-05-14",
     "检索索引", "选型", "FTS5", "2026-09-26"),
    ("最大 Add 并发数", "数量", "4", "2026-10-22",
     "重排服务", "数量", "1", "2026-12-07"),
    ("判断/作答模型", "选型", "云端模型", "2026-11-27",
     "本地模型", "选型", "Qwen3.5-9B-Q4_K_M", "2026-10-16"),
]


def test_negative_pairs_no_edge():
    for i, (sa, aa, va, da, sb, ab, vb, db) in enumerate(NEG_PAIRS, 1):
        conn = _fresh_conn()
        _run([
            _mem(f"n{i}a" + "0" * 8, da, [_fact(sa, aa, va, da)]),
            _mem(f"n{i}b" + "0" * 8, db, [_fact(sb, ab, vb, db)]),
        ], conn)
        rows = _rows(conn)
        ok(f"负例{i}：{sa} / {sb} 不建边", _edges(conn) == [])
        ok(f"负例{i}：两条各自 current、无 superseded",
           len(rows) == 2 and all(r["status"] == "current" for r in rows), rows)
        conn.close()


# ---------------------------------------------------------------- ⑥ 抽取窗口
def test_prompt_window():
    from services.B2_warm_extract import warm_extractor as WE
    old = os.environ.pop("LIBMEM_WARM_PROMPT_WINDOW", None)
    try:
        ok("抽取窗口默认 800", WE._prompt_window() == 800)
        os.environ["LIBMEM_WARM_PROMPT_WINDOW"] = "500"
        ok("抽取窗口可回退到 500", WE._prompt_window() == 500)
        os.environ["LIBMEM_WARM_PROMPT_WINDOW"] = "bad"
        ok("非法窗口回默认 800", WE._prompt_window() == 800)
    finally:
        os.environ.pop("LIBMEM_WARM_PROMPT_WINDOW", None)
        if old is not None:
            os.environ["LIBMEM_WARM_PROMPT_WINDOW"] = old


def main() -> int:
    os.environ["LIBMEM_WRITE_SIDE_STATUS"] = "1"
    test_alias_positive()
    test_alias_negative()
    test_same_day_write_order()
    test_cross_day_still_guard()
    test_negative_pairs_no_edge()
    test_prompt_window()
    print(f"\n全部通过：{PASS} 项")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
