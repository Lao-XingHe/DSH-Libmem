# -*- coding: utf-8 -*-
"""B7 actor 来源自检（P0-4，2026-12-13）。跑法：python test_actor.py

验四件事：
  1. env 解析：缺省 agent / LIBMEM_ACTOR=human|eval / 非法值回落 agent（带留痕）；
  2. 真实落库：三个独立子进程（env 在**进程启动时**给定）各写一条，actor 对得上；
  3. 100 条抽样：human 40 + agent 30 + eval 30 写进临时库，按 actor 列能 100/100 分出来；
  4. 零写入生产：全程临时库；跑前跑后 1.6/data/work/state2.db 的 sha256 必须不变。

约束：只写 tempfile.mkdtemp() 下的库；不 import 桥、不碰 8768/8791、不写 1.6/data。
"""
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))          # .../code/v2/services/B7_audit
CODE_ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))  # .../code/v2
LIB16 = os.path.abspath(os.path.join(CODE_ROOT, "..", ".."))  # .../dsh-libmem/1.6
sys.path.insert(0, CODE_ROOT)

from services.B3_header_engine import init_db                       # noqa: E402
from services.B7_audit import AuditLogger                           # noqa: E402
from services.B7_audit.audit import resolve_actor, resolve_env_actor  # noqa: E402

STATE2 = os.path.join(LIB16, "data", "work", "state2.db")
PASS = 0
TOTAL = 0

CHILD_SRC = '''# -*- coding: utf-8 -*-
import sys
sys.path.insert(0, sys.argv[1])
from services.B7_audit import AuditLogger
db, n, tag = sys.argv[2], int(sys.argv[3]), sys.argv[4]
logger = AuditLogger(db)
for i in range(n):
    logger.log("search", {"query": "p0-actor-%s-%03d" % (tag, i)}, "[]")
'''


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def ok(name, cond, detail=""):
    global PASS, TOTAL
    TOTAL += 1
    if not cond:
        print(f"FAIL {name}" + (f"  [{detail}]" if detail else ""))
        raise SystemExit(1)
    PASS += 1
    print(f"OK   {name}" + (f"  [{detail}]" if detail else ""))


def fresh_db(tmp, name="header.db"):
    db = os.path.join(tmp, name)
    init_db(db)
    return db


def run_child(tmp, child_script, db, n, tag, actor_env):
    """子进程写 n 条（actor_env=None 表示**不设** LIBMEM_ACTOR）。"""
    env = {k: v for k, v in os.environ.items() if k != "LIBMEM_ACTOR"}
    env["PYTHONPATH"] = CODE_ROOT + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env["SHUFANG_DATA_DIR"] = tmp          # 让 loader 只看到临时目录，规避任何数据根猜测
    if actor_env is not None:
        env["LIBMEM_ACTOR"] = actor_env
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", child_script, CODE_ROOT, db, str(n), tag],
        env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise SystemExit(f"子进程失败 rc={proc.returncode}\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}")
    return proc


def fetch(db, sql, params=()):
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def actor_of(db):
    return [r["actor"] for r in fetch(db, "SELECT actor FROM audit_log ORDER BY rowid")]


def main():
    if not os.path.exists(STATE2):
        raise SystemExit(f"找不到 1.6 的 state2.db：{STATE2}（本测试不创建它，直接失败以免误跑）")
    state2_before = sha256(STATE2)
    state2_mtime = os.path.getmtime(STATE2)
    print(f"state2.db 跑前：sha256={state2_before[:16]}… mtime={state2_mtime:.0f}")

    tmp = tempfile.mkdtemp(prefix="p0-actor-16-")
    child_script = os.path.join(tmp, "_child_write.py")
    with open(child_script, "w", encoding="utf-8") as f:
        f.write(CHILD_SRC)
    print(f"临时目录：{tmp}")

    # ---------- 组 1：env 解析（不落库，纯函数）----------
    def env_case(raw, expect_actor, expect_rejected):
        old = os.environ.pop("LIBMEM_ACTOR", None)
        try:
            if raw is not None:
                os.environ["LIBMEM_ACTOR"] = raw
            actor, rejected = resolve_env_actor()
        finally:
            os.environ.pop("LIBMEM_ACTOR", None)
            if old is not None:
                os.environ["LIBMEM_ACTOR"] = old
        ok(f"resolve_env_actor({raw!r})", (actor, rejected) == (expect_actor, expect_rejected),
           f"{actor}/{rejected!r}")

    env_case(None, "agent", "")
    env_case("human", "human", "")
    env_case("eval", "eval", "")
    env_case(" EVAL ", "eval", "")
    env_case("robot", "agent", "robot")          # 非法 → 回落 agent，原始值可辨认
    os.environ["LIBMEM_ACTOR"] = "eval"
    try:
        ok("显式 system 优先于 env（既有语义不变）", resolve_actor("system") == ("system", ""))
        ok("显式 agent 优先于 env=eval", resolve_actor("agent") == ("agent", ""))
        ok("未显式给出时走 env=eval", resolve_actor() == ("eval", ""))
    finally:
        os.environ.pop("LIBMEM_ACTOR", None)

    # ---------- 组 2：进程级 env → 真实落库（1 条/进程）----------
    db_default = fresh_db(tmp, "default.db")
    run_child(tmp, child_script, db_default, 1, "default", None)
    ok("缺省 env → actor=agent", actor_of(db_default) == ["agent"], str(actor_of(db_default)))

    db_human = fresh_db(tmp, "human.db")
    run_child(tmp, child_script, db_human, 1, "human", "human")
    ok("LIBMEM_ACTOR=human → actor=human", actor_of(db_human) == ["human"], str(actor_of(db_human)))

    db_eval = fresh_db(tmp, "eval.db")
    run_child(tmp, child_script, db_eval, 1, "eval", "eval")
    ok("LIBMEM_ACTOR=eval → actor=eval", actor_of(db_eval) == ["eval"], str(actor_of(db_eval)))

    db_bad = fresh_db(tmp, "invalid.db")
    proc = run_child(tmp, child_script, db_bad, 1, "invalid", "robot")
    snapshot = json.loads(fetch(db_bad, "SELECT header_snapshot FROM audit_log")[0]["header_snapshot"])
    ok("LIBMEM_ACTOR=robot → 回落 agent", actor_of(db_bad) == ["agent"], str(actor_of(db_bad)))
    ok("非法值在快照里留痕 actor_invalid", snapshot.get("actor_invalid") == "robot",
       repr(snapshot.get("actor_invalid")))
    ok("非法值在 stderr 有告警", "非法" in (proc.stderr or "") and "robot" in (proc.stderr or ""),
       (proc.stderr or "").strip().splitlines()[-1][:80] if (proc.stderr or "").strip() else "无输出")

    db_sys = fresh_db(tmp, "system.db")
    logger = AuditLogger(db_sys)
    logger.log("search", {"query": "explicit-system"}, "[]", actor="system")
    ok("显式 actor=system 原样落库（降级审计回归）", actor_of(db_sys) == ["system"], str(actor_of(db_sys)))

    # ---------- 组 3：100 条抽样，三类可分类 ----------
    db_batch = fresh_db(tmp, "batch100.db")
    plan = (("human", 40), ("agent", 30), ("eval", 30))
    for actor_env, n in plan:
        run_child(tmp, child_script, db_batch, n, actor_env, actor_env)
    dist = {r["actor"]: r["n"] for r in
            fetch(db_batch, "SELECT actor, count(*) AS n FROM audit_log GROUP BY actor")}
    got = {a: dist.get(a, 0) for a in ("human", "agent", "eval")}
    total100 = sum(got.values())
    ok("100 条抽样全部写出", total100 == 100, f"{total100} 条")
    ok("按 actor 列可分三类且条数对得上", got == {"human": 40, "agent": 30, "eval": 30}, str(got))
    ok("无未分类（actor 空/异常）行",
       fetch(db_batch, "SELECT count(*) AS n FROM audit_log WHERE actor NOT IN ('human','agent','eval')")[0]["n"] == 0)
    unknown = fetch(db_batch, "SELECT count(*) AS n FROM audit_log WHERE header_snapshot LIKE '%actor_invalid%'")[0]["n"]
    ok("本批无非法回落行（100/100 干净）", unknown == 0, f"{unknown} 条")
    print(f"RESULT 100 条抽样分布：human={got['human']} / agent={got['agent']} / eval={got['eval']}")

    # ---------- 组 4：4 个落盘点不再硬编码 + 评测入口打标 ----------
    sites = {
        "services/B4_dual_gate_retrieval/retrieval.py": ('actor="agent"', "actor='agent'"),
        "services/B5_heat_state/heat_state.py": ('actor="agent"', "actor='agent'"),
        "services/B6_map_protocol/protocol.py": ('actor="agent"', "actor='agent'"),
    }
    leftovers = []
    for rel, needles in sites.items():
        text = open(os.path.join(CODE_ROOT, rel), encoding="utf-8").read()
        leftovers += [f"{rel}:{n}" for n in needles if n in text]
    ok("4 个落盘点已无硬编码 actor（agent）", not leftovers, "; ".join(leftovers) or "0 处")

    audit_src = open(os.path.join(CODE_ROOT, "services/B7_audit/audit.py"), encoding="utf-8").read()
    ok("audit.py 有 LIBMEM_ACTOR 解析", "LIBMEM_ACTOR" in audit_src and "resolve_env_actor" in audit_src)

    md = os.path.join(LIB16, "eval", "bench_v2", "make_delivery.py")
    md_src = open(md, encoding="utf-8").read()
    ok("make_delivery.py 入口强制 LIBMEM_ACTOR=eval",
       'os.environ["LIBMEM_ACTOR"] = "eval"' in md_src)

    # ---------- 组 5：零写入生产 ----------
    state2_after = sha256(STATE2)
    ok("state2.db sha256 未变（零写入）", state2_after == state2_before,
       f"{state2_before[:16]}… → {state2_after[:16]}…")
    ok("state2.db mtime 未变", os.path.getmtime(STATE2) == state2_mtime)
    ok("测试库全部在临时目录（不在 1.6/data 或 v2/data 下）",
       all(os.path.commonpath([tmp, p]) == tmp for p in (db_default, db_human, db_eval, db_bad, db_batch)))

    print(f"\nRESULT {PASS}/{TOTAL} 通过；临时库 = {tmp}")


if __name__ == "__main__":
    main()
