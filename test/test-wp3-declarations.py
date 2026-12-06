# -*- coding: utf-8 -*-
"""WP3.1 声明优先 · 机制断言（2026-12-04）

测什么（全部临时 sqlite，不碰生产）：
  1. 闭集 schema：属性不在闭集 / 值域不符 / 对象不在受控词表 → 拒绝；
  2. 言语行为：narrate / hypothesize / procedure 不落表（宁漏勿假）；declare/mutate 落表；
  3. 建边：同对象+同属性+值不同+时间先后+后条 mutate → 有边；否则无边；
  4. 存量隔离：succession_v2 标 unverified（只加不删，行数不变）；
  5. 干跑无副作用（不建表/不写行）；
  6. A 范围规则（2026-12-06）：scope 推断（prod/test/lab/history/unknown）、落库、
     scope 闸门（同 scope 且 prod 才建边）、unknown 降 provisional、探针 prod 过滤。
"""
from __future__ import annotations

import os
import sqlite3
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "v2"))
sys.stdout.reconfigure(encoding="utf-8")

from services.B8_catalog import state_declarations as D  # noqa: E402

OBJ = "记忆插件"          # 受控词表里已有的规范词（authority 实测存在）


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.executescript("""
        CREATE TABLE succession_v2 (memory_id TEXT, superseded_by TEXT, object TEXT,
            property TEXT, old_value TEXT, new_value TEXT, valid_from TEXT, superseded_at TEXT);
        INSERT INTO succession_v2 VALUES ('a1','a2','旧对象','版本','v1','v2','2026-01-01','2026-01-02');
    """)
    return conn


def _decl(**kw):
    base = {"memory_id": "m000000001", "object": OBJ, "attribute": "版本",
            "value": "v1.4", "speech_act": "mutate", "effective_time": "2026-12-04T10:00:00"}
    base.update(kw)
    return base


def main() -> int:
    ok = total = 0

    def check(cond, name, detail=""):
        nonlocal ok, total
        total += 1
        if cond:
            ok += 1
            print(f"✅ {name}")
        else:
            print(f"❌ {name}  {detail}")

    # 1) schema
    check(D.validate(_decl())[0], "合法声明（declare/mutate + 闭集 + 受控对象）通过")
    check(not D.validate(_decl(attribute="心情"))[0], "属性不在闭集 → 拒绝")
    check(not D.validate(_decl(value="最新版"))[0], "版本值域不符 → 拒绝")
    check(not D.validate(_decl(value="v1.4", attribute="数量"))[0], "数量值域不符（v1.4）→ 拒绝")
    check(not D.validate(_decl(object="根本不存在的XYZ"))[0], "对象不在受控词表 → 拒绝")
    check(not D.validate(_decl(speech_act="narrate"))[0], "narrate 不落表")
    check(not D.validate(_decl(speech_act="hypothesize"))[0], "hypothesize 不落表")
    check(not D.validate(_decl(speech_act="procedure"))[0], "procedure 不落表")
    check(not D.validate(_decl(value=""))[0], "空值 → 拒绝")
    check(not D.validate(_decl(attribute="版本", value="每 3 小时", speech_act="mutate"))[0],
          "版本属性填调度值 → 拒绝")

    # 1b) 接地守卫：原文必须有一句同时出现 对象+值+状态标记
    d = _decl(value="v1.4")
    check(D.grounded(d, ["记忆插件 现在版本是 v1.4 了"]), "接地：现状句通过")
    check(not D.grounded(d, ["页面是用 v1.4 做的"]), "接地：只是提到值 → 不接地")
    check(not D.grounded(d, ["现在版本是 v1.5 了"]), "接地：值没出现 → 不接地")
    check(D.grounded(d, ["记忆插件在讨论升级。现在版本是 v1.4 了"]), "接地：值+标记同句 → 通过")
    check(D.grounded(d, ["决定选用 v1.4"]), "接地：选用 也算状态标记")
    check(not D.grounded(d, ["页面是用 1.4.4 做的"]), "接地：仅提到（无状态标记）→ 不接地")
    check(not D.grounded(_decl(value="Qwen3 → bge"), ["重排模型改成 Qwen3 → bge"]),
          "接地：箭头表达式（引述对比）→ 拒绝")
    check(not D.grounded(d, ["那天版本是 v1.4"]), "接地：历史转述（无强标记）→ 拒绝")
    check(D.grounded(d, ["那天版本是 v1.4，现在是 v1.6"]), "接地：历史转述 + 强现在时 → 通过")
    check(not D.grounded(d, ["| 1 | 版本从 v1.3 改为 v1.4 |"]), "接地：表格/汇总行 → 拒绝")
    check(D.validate(_decl(object="许可证", attribute="选型", value="MIT"))[0],
          "属性归一：许可证.选型 → 许可")
    check(D.validate(_decl(object="许可证", attribute="选型", value="MIT"))[0], "归一后可过值域")
    check(D.validate(_decl(object="重排模型选型", attribute="选型"))[0],
          "对象粒度：属性后缀拼进对象名 → 剥掉后命中词表")

    # 1c) 长尾对象：落库但不建边（业界调研建议：词表从落表闸门改建边白名单）
    long_tail = _decl(object="热层缓存", attribute="状态", value="关闭", speech_act="declare")
    check(not D.validate(long_tail)[0], "长尾对象默认拒（严格模式）")
    check(D.validate(long_tail, allow_provisional=True)[0], "长尾对象 provisional 模式可落库")
    check(not D.validate(_decl(object="系统"), allow_provisional=True)[0], "泛化词 provisional 也拒")
    check(D.plausible_object("热层缓存") and not D.plausible_object("写死在两处可以"), "对象像不像名词的机械门槛")

    # 1d) v7 值域（实验台验证发现必须支持）
    check(D.validate(_decl(attribute="状态", value="已推翻"))[0], "开放状态值（2~8 字）可过")
    check(D.validate(_decl(attribute="数量", value="118~140ms"))[0], "范围值（118~140ms）可过")
    check(D.validate(_decl(attribute="阈值", value="<1e-6"))[0], "科学计数/比较符可过")
    check(D.validate(_decl(attribute="开关", value="on"))[0], "布尔变体 on 可过")
    check(not D.validate(_decl(attribute="状态", value="写死在两处，而且不会自动整理"))[0],
          "长句状态仍拒")

    # 1e) v5 分级接地（P1，2026-12-05）：R1~R8 的接受/拒绝边界
    g = _decl(value="v1.4")
    check(D.grounded(g, ["记忆插件版本升到 v1.4 了"]), "R1 标记补全：升到 → 接受")
    check(not D.grounded(g, ["计划升到 v1.4"]), "R1 计划句：升到 + 计划 → 拒绝")
    check(D.grounded(g, ["记忆插件已经升级完。v1.4 跑在生产上"]),
          "R2 中证据：同段相邻两句、字距 ≤60 → 接受")
    check(not D.grounded(g, ["记忆插件已经升级完。v1.4 跑在生产上"], levels=("strong",)),
          "R2 中证据可按级别关掉（只开 strong → 拒绝）")
    check(not D.grounded(g, ["记忆插件已经升级完。接下来准备上 v1.4"]),
          "R2 中证据遇「接下来/准备」→ 拒绝")
    check(D.grounded(_decl(object="许可证", attribute="许可", value="CC-BY-NC-4.0"),
                     ["Jina Reranker v3.5 是 CC-BY-NC-4.0（非商用）"]),
          "R3 判断句：是 + 值 → 接受")
    check(D.grounded(_decl(object="许可证", attribute="许可", value="MIT"),
                     ["bge-m3 模型卡（MIT 许可）"]), "R4 属性锚：许可 → 接受")
    check(D.grounded(_decl(object="记忆插件", attribute="状态", value="不会自动重新整理"),
                     ["## 现在插件**不会**自动重新整理"]), "R5 值写法：去 Markdown 强调 → 接受")
    check(D.grounded(_decl(object="日期过滤", attribute="状态", value="已生效"),
                     ["T7 修复线上已经生效了"]), "R5 值别名：已生效 ↔ 已经生效 → 接受")
    check(D.grounded(_decl(value="1.4.2"), ["这次 = １.４.２，小版本"]),
          "R5 全角/大小写归一 → 接受")
    check(D.grounded(_decl(object="记忆插件", attribute="数量", value="1415 条"),
                     ["条目有日期：1415 条全部有日期"]), "R6 计数句 → 接受")
    check(D.grounded(_decl(object="判分器", attribute="版本", value="v2"),
                     ["- 判分器 v2：grade_exam_v2.py"]), "R7 对象+值相邻 → 接受")
    check(not D.grounded(_decl(object="全查开关", attribute="开关", value="开"),
                         ["所以“开了新会话你还记得”这件事，跟 DSH 无关"]),
          "R8 单字守卫：开了新会话 → 拒绝")
    check(D.grounded(_decl(object="全查开关", attribute="开关", value="开"),
                     ["它的默认值是开"]), "R8 单字守卫：默认值是开 → 接受")
    check(not D.grounded(g, ["| 1 | 版本从 v1.3 改为 v1.4 |"]), "表格行默认一票否决（现状保留）")
    check(D.grounded(g, ["| 1 | 版本从 v1.3 改为 v1.4 |"],
                     levels=("strong", "judgment", "medium", "table")),
          "表格行 opt-in（table 级，默认关）→ 接受")
    check(D.grounded(_decl(object="交付策略", attribute="选型", value="三段式"),
                     ["结论先行：选方案2（三段式）"]), "「结论」只算中证据 + 决策词 → 接受")
    check(not D.grounded(_decl(object="交付策略", attribute="选型", value="三段式"),
                         ["结论：三段式可能更好，还要再讨论"]), "「结论」纯讨论句 → 拒绝")

    # 2) 落表：合格入、不合格拒
    conn = _conn()
    r = D.insert_declarations([_decl(memory_id="m1"), _decl(memory_id="m2", speech_act="narrate")],
                              dry_run=False, conn=conn)
    check(r["accepted"] == 1 and r["written"] == 1, "只落合格声明（narrate 被拒）", str(r))
    check(conn.execute("SELECT COUNT(*) FROM state_declarations").fetchone()[0] == 1, "表里 1 条")
    # 幂等
    r2 = D.insert_declarations([_decl(memory_id="m1")], dry_run=False, conn=conn)
    check(r2["written"] == 0, "重复声明幂等（不重写）", str(r2))

    # 3) 建边
    conn2 = _conn()
    decls = [
        _decl(memory_id="m100", value="v1.3", speech_act="declare",
              effective_time="2026-12-01T10:00:00"),
        _decl(memory_id="m101", value="v1.4", speech_act="mutate",
              effective_time="2026-12-04T10:00:00"),
        _decl(memory_id="m102", value="v1.5", speech_act="declare",
              effective_time="2026-12-05T10:00:00"),
    ]
    D.insert_declarations(decls, dry_run=False, conn=conn2)
    e = D.build_edges(dry_run=False, conn=conn2)
    # v1.3 -> v1.4 (后条 mutate) 有边；v1.4 -> v1.5 (后条 declare) 无边
    check(e["edges"] == 1 and e["written"] == 1, "只给「后条 mutate」建边", str(e))
    row = conn2.execute("SELECT old_value, new_value FROM declaration_edges").fetchone()
    check(row == ("v1.3", "v1.4"), "边方向：旧值 → 新值", str(row))

    # 同值无边
    conn3 = _conn()
    D.insert_declarations([
        _decl(memory_id="n1", value="v1.4", speech_act="declare", effective_time="2026-12-01T10:00:00"),
        _decl(memory_id="n2", value="v1.4", speech_act="mutate", effective_time="2026-12-02T10:00:00"),
    ], dry_run=False, conn=conn3)
    check(D.build_edges(dry_run=False, conn=conn3)["edges"] == 0, "值相同 → 不建边")

    # 不同属性不串联
    conn4 = _conn()
    D.insert_declarations([
        _decl(memory_id="x1", attribute="版本", value="v1.3", effective_time="2026-12-01T10:00:00"),
        _decl(memory_id="x2", attribute="数量", value="50 条", speech_act="mutate",
              effective_time="2026-12-02T10:00:00"),
    ], dry_run=False, conn=conn4)
    check(D.build_edges(dry_run=False, conn=conn4)["edges"] == 0, "属性不同 → 不建边")

    # 3b) provisional：落库但不参与建边
    conn5 = _conn()
    r5 = D.insert_declarations([
        _decl(memory_id="p1", object="热层缓存", attribute="状态", value="关闭",
              effective_time="2026-12-01T10:00:00"),
        _decl(memory_id="p2", object="热层缓存", attribute="状态", value="开启",
              speech_act="mutate", effective_time="2026-12-02T10:00:00"),
    ], dry_run=False, conn=conn5, allow_provisional=True)
    check(r5["accepted"] == 2 and r5["provisional"] == 2, "provisional 声明落库 2 条", str(r5))
    check(D.build_edges(dry_run=False, conn=conn5)["edges"] == 0, "provisional 声明不建边")

    # 4) 存量隔离
    iso = D.mark_legacy_unverified(conn2)
    check(iso["succession_v2_marked"] == 1, "存量 v2 边标 unverified", str(iso))
    check(conn2.execute("SELECT COUNT(*) FROM succession_v2").fetchone()[0] == 1,
          "峰值隔离不删行（只加不删）")

    # 5) 干跑无副作用
    fresh = sqlite3.connect(":memory:")
    fresh.executescript("CREATE TABLE memories (memory_id TEXT PRIMARY KEY);")
    d = D.insert_declarations([_decl()], dry_run=True, conn=fresh)
    tables = [r[0] for r in fresh.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")]
    check(d["accepted"] == 1 and d["written"] == 0, "干跑：校验但不写", str(d))
    check("state_declarations" not in tables, "干跑不建表（无副作用）", str(tables))
    fresh.close()

    # 6) A 范围规则（2026-12-06）：scope 推断
    check(D.infer_scope("生产默认仍是 summary", value="summary") == "prod",
          "scope：生产默认 → prod")
    check(D.infer_scope("把测试端的向量换成原文", value="原文") == "test",
          "scope：测试端 → test")
    check(D.infer_scope("实验台路径 D:\\lab\\prod-lab", value="D:\\lab") == "lab",
          "scope：实验台 → lab")
    check(D.infer_scope("那天版本是 v1.4", value="v1.4") == "history",
          "scope：那天/回顾 → history")
    check(D.infer_scope("版本是 v1.4", value="v1.4") == "unknown",
          "scope：无范围标记 → unknown（不猜）")
    check(D.infer_scope("测试端已是原文，生产默认仍是摘要", value="原文") == "test",
          "scope：并列句按「值所在分句」判（测试端值 → test）")
    check(D.infer_scope("测试端已是原文，生产默认仍是摘要", value="摘要") == "prod",
          "scope：并列句按「值所在分句」判（生产值 → prod）")
    check(len(D._G3_NARROW) == 7 and "提示词策略" in D._G3_NARROW and "检索池" in D._G3_NARROW,
          "G3 窄口径 7 个对象（补提示词策略/检索池）", str(sorted(D._G3_NARROW)))

    # 6b) 落库存 scope
    conn_s = _conn()
    rs = D.insert_declarations([
        _decl(memory_id="sc1", value="v1.3", scope="prod", effective_time="2026-12-01T10:00:00"),
        _decl(memory_id="sc2", value="v1.4", scope="test", effective_time="2026-12-02T10:00:00"),
    ], dry_run=False, conn=conn_s)
    stored = dict(conn_s.execute(
        "SELECT memory_id, scope FROM state_declarations").fetchall())
    check(rs["by_scope"]["prod"] == 1 and rs["by_scope"]["test"] == 1
          and stored == {"sc1": "prod", "sc2": "test"},
          "落库：scope 存进 state_declarations（prod/test）", str(stored))
    check(D.stats(conn_s)["by_scope"] == {"prod": 1, "test": 1},
          "stats：by_scope 分布", str(D.stats(conn_s).get("by_scope")))

    # 6c) scope 闸门：同 scope 且 prod 才建边；跨 scope / unknown 不建
    conn_g = _conn()
    D.insert_declarations([
        _decl(memory_id="g1", value="v1.3", speech_act="declare", scope="prod",
              effective_time="2026-12-01T10:00:00"),
        _decl(memory_id="g2", value="v1.4", speech_act="mutate", scope="prod",
              effective_time="2026-12-02T10:00:00"),
        _decl(memory_id="g3", value="v1.5", speech_act="mutate", scope="test",
              effective_time="2026-12-03T10:00:00"),
        _decl(memory_id="g4", value="v1.6", speech_act="mutate", scope="unknown",
              effective_time="2026-12-04T10:00:00"),
    ], dry_run=False, conn=conn_g)
    eg = D.build_edges(dry_run=False, conn=conn_g, scope_gate=True)
    check(eg["edges"] == 1 and eg["edge_scopes"] == ["prod"],
          "范围闸门：只建 prod→prod 边（跨 scope / unknown 不建）", str(eg))
    check(conn_g.execute("SELECT COUNT(*) FROM declaration_edges").fetchone()[0] == 1,
          "范围闸门：边表实际只有 1 条")
    egoff = D.build_edges(dry_run=True, conn=conn_g)
    check(egoff["edges"] == 3 and not egoff["scope_gate"],
          "范围闸门默认关：跨 scope 仍按旧规则建边（行为不变）", str(egoff))

    # 6d) require_subject：scope=unknown 降 provisional（不参与建边）
    conn_u = _conn()
    ru = D.insert_declarations([
        _decl(memory_id="u1", value="v1.3", speech_act="declare", scope="unknown",
              effective_time="2026-12-01T10:00:00"),
        _decl(memory_id="u2", value="v1.4", speech_act="mutate", scope="unknown",
              effective_time="2026-12-02T10:00:00"),
    ], dry_run=False, conn=conn_u, require_subject=True)
    check(ru["provisional"] == 2 and ru["by_scope"]["unknown"] == 2,
          "require_subject：unknown → provisional", str(ru))
    check(D.build_edges(dry_run=False, conn=conn_u)["edges"] == 0,
          "require_subject：unknown 声明不建边")
    # 对照：不传 require_subject 时 unknown 仍是 canonical、仍建边（默认关）
    conn_u2 = _conn()
    D.insert_declarations([
        _decl(memory_id="u3", value="v1.3", speech_act="declare", scope="unknown",
              effective_time="2026-12-01T10:00:00"),
        _decl(memory_id="u4", value="v1.4", speech_act="mutate", scope="unknown",
              effective_time="2026-12-02T10:00:00"),
    ], dry_run=False, conn=conn_u2)
    check(D.build_edges(dry_run=False, conn=conn_u2)["edges"] == 1,
          "对照：require_subject 关 → unknown 不降级、照旧建边")

    # 6e) 探针 scope 过滤（纯函数）：默认关；prod 只留 prod；prod+unknown 留两者
    plugin_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "libmem_decl_probe", os.path.join(plugin_root, "bin", "libmem-decl-probe.py"))
    P = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(P)
    sample = [{"scope": "prod"}, {"scope": "test"}, {"scope": "lab"},
              {"scope": "history"}, {"scope": "unknown"}]
    check(len(P.filter_by_scope(sample, None)) == 5, "探针 scope 过滤默认关（不过滤）")
    check([x["scope"] for x in P.filter_by_scope(sample, P.PROBE_SCOPES)] == ["prod"],
          "探针 scope 过滤：只留 prod")
    check(len(P.filter_by_scope(sample, P.PROBE_SCOPES_WITH_UNKNOWN)) == 2,
          "探针 scope 过滤：prod+unknown 留 2 条")
    probe = {"id": "PX", "question": "", "objects": ["向量源"], "attribute": "选型",
             "value_type": "text", "must_have": ["summary"], "must_not": ["原文"]}
    decl_set = [
        {"object": "向量源", "attribute": "选型", "value": "原文", "speech_act": "mutate",
         "effective_time": "2026-09-30T00:00:00", "scope": "test", "id": "t1", "pointer": "p1"},
        {"object": "向量源", "attribute": "选型", "value": "summary", "speech_act": "declare",
         "effective_time": "2026-11-25T00:00:00", "scope": "prod", "id": "t2", "pointer": "p2"},
    ]
    r_off = P.resolve(decl_set, probe)
    r_on = P.resolve(decl_set, probe, scope_allow=P.PROBE_SCOPES)
    check(r_off["current"]["value"] == "summary",
          "探针：不过滤时按时间取最新（summary）")
    check(r_on["current"]["value"] == "summary",
          "探针：prod 过滤后测试端值不参与排序（仍是 summary）")
    test_only = [decl_set[0]]
    check(P.resolve(test_only, probe, scope_allow=P.PROBE_SCOPES)["current"] is None,
          "探针：只有测试端声明 → 无生产声明（P04 不再把测试端值当现行）")

    # 6f) scope 规则升级 V2（2026-12-06，默认关；rules="v2" / LIBMEM_SCOPE_RULES=v2 才生效）
    check(D._scope_rule() == "v1", "V2：默认规则集是 v1（行为默认关）")
    check(D.infer_scope("生产默认仍是 summary", value="summary") == "prod",
          "V2：默认口径仍是 v1（不加参数不加环境变量不改行为）")
    env_old = os.environ.pop("LIBMEM_SCOPE_RULES", None)
    os.environ["LIBMEM_SCOPE_RULES"] = "v2"
    check(D._scope_rule() == "v2" and D.infer_scope(
        "T7 修复线上已经生效了", value="已生效") == "prod",
        "V2：环境变量 LIBMEM_SCOPE_RULES=v2 生效（值变体「已生效/已经生效」可锚定）")
    os.environ.pop("LIBMEM_SCOPE_RULES", None)
    if env_old is not None:
        os.environ["LIBMEM_SCOPE_RULES"] = env_old
    check(D.infer_scope("T7 修复线上已经生效了", value="已生效", rules="v1") == "unknown",
          "V2：同一句 v1 判不出（值写法变体 → 锚不到 → unknown）")
    check(D.infer_scope("已经上线做小范围灰度观察", value="灰度观察中", rules="v2") == "prod",
          "V2：引文单标记兜底（值锚不到但引文只有一个「已经上线」）")
    check(D.infer_scope("分支线上写着 v1.4", value="v1.4", rules="v2") == "unknown",
          "V2：复合词守卫（「分支线上」不是线上环境）")
    check(D.infer_scope("1.3.2-preview 不发，闸门 v3 不并入生产", value="1.3.2-preview",
                        rules="v2") == "unknown",
          "V2：负向守卫（「不并入生产」不算 prod）")
    check(D.infer_scope("", "实验版已更新，生产一行没动。\n这次改成默认全查", value="默认全查",
                        rules="v2") == "unknown",
          "V2：正文只认值所在句（另一句的「生产一行没动」不算）")
    check(D.infer_scope("", "实验版已更新，生产一行没动。\n这次改成默认全查", value="默认全查",
                        rules="v2", position="window") == "prod",
          "V2：window 口径（整轮 ±120 字最近邻）会把上面这条误判成 prod——两种口径可对比")
    check(D.infer_scope("上次定的是 v1.4", value="v1.4", rules="v2",
                        effective_time="2026-10-01T10:00:00", today="2026-12-06") == "history",
          "V2：时间线索（「上次」+ 距今 >30 天 → history）")
    check(D.infer_scope("上次定的是 v1.4", value="v1.4", rules="v2",
                        effective_time="2026-12-05T10:00:00", today="2026-12-06") == "unknown",
          "V2：时间线索（距今 ≤30 天不判 history，不硬猜）")
    check(D.infer_scope("那天版本是 v1.4", value="v1.4", rules="v2") == "history",
          "V2：强回顾词（那天）不依赖时间距离")
    dm = D.demote_older_prod([
        {"object": OBJ, "attribute": "版本", "value": "v1.3", "scope": "prod",
         "effective_time": "2026-12-01T10:00:00"},
        {"object": OBJ, "attribute": "版本", "value": "v1.5", "scope": "unknown",
         "effective_time": "2026-12-03T10:00:00"},
    ])
    check(dm["demoted"] == 0, "V2：旧 prod 降级——没有「更晚 prod」时不降（unknown 不算）")
    dm2 = D.demote_older_prod([
        {"object": OBJ, "attribute": "版本", "value": "v1.3", "scope": "prod",
         "effective_time": "2026-12-01T10:00:00"},
        {"object": OBJ, "attribute": "版本", "value": "v1.4", "scope": "prod",
         "effective_time": "2026-12-02T10:00:00"},
    ])
    check(dm2["demoted"] == 1 and dm2["rows"][0]["value"] == "v1.3",
          "V2：旧 prod 降级——更晚 prod 存在时旧值降 history（可回退：默认不调用）")

    conn.close(); conn2.close(); conn3.close(); conn4.close()
    conn_s.close(); conn_g.close(); conn_u.close(); conn_u2.close()

    print(f"\nWP3.1 声明优先：{ok}/{total} 条断言通过")
    return 0 if ok == total else 1


if __name__ == "__main__":
    sys.exit(main())
