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
  7. WP3.1 最后一段（2026-12-06）：include_declare（默认关）、同义值不建边、
     状态头 compact 开关（默认关；单 work 现行头 ≤800）。
"""
from __future__ import annotations

import os
import sqlite3
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "v2"))
sys.stdout.reconfigure(encoding="utf-8")

from services.B8_catalog import state_declarations as D  # noqa: E402
from services.B6_map_protocol import state_header as H  # noqa: E402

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

    # 7) WP3.1 最后一段（2026-12-06）：include_declare / 同义值 / compact（全部默认关）
    # 7a) include_declare：默认 False 时后条 declare 不建边；True 时可接链
    conn_id = _conn()
    D.insert_declarations([
        _decl(memory_id="id1", value="1.4.1", speech_act="declare", scope="unknown",
              effective_time="2026-12-02T04:00:00"),
        _decl(memory_id="id2", value="1.4.6", speech_act="declare", scope="unknown",
              effective_time="2026-12-04T10:34:00"),
    ], dry_run=False, conn=conn_id)
    off = D.build_edges(dry_run=True, conn=conn_id)
    on = D.build_edges(dry_run=True, conn=conn_id, include_declare=True)
    check(off["edges"] == 0 and not off["include_declare"]
          and on["edges"] == 1 and on["include_declare"],
          "include_declare：默认关（declare 尾无边）/ 打开后可接链", f"off={off} on={on}")

    # 7b) include_declare 只放宽言语行为，不放宽范围：跨 scope 不建边
    conn_isc = _conn()
    D.insert_declarations([
        _decl(memory_id="isc1", value="1.4.1", speech_act="declare", scope="prod",
              effective_time="2026-12-02T04:00:00"),
        _decl(memory_id="isc2", value="1.4.6", speech_act="declare", scope="unknown",
              effective_time="2026-12-04T10:34:00"),
    ], dry_run=False, conn=conn_isc)
    check(D.build_edges(dry_run=True, conn=conn_isc, include_declare=True)["edges"] == 0,
          "include_declare：跨 scope 仍不建边（同 scope 是硬条件）")

    # 7c) 同值判定：别名族 / 子串（短者≥3）/ 数字不误判
    check(D.same_value("bge", "bge-reranker-v2-m3")
          and D.same_value("开启", "开")
          and not D.same_value("1.4.5", "1.4.6")
          and not D.same_value("3", "34"),
          "same_value：模型粗细写法/开关口语算同值；版本尾号、短数字不算")

    # 7d) 同义值不建边；真换值仍建边
    conn_sv = _conn()
    D.insert_declarations([
        _decl(memory_id="sv1", object="重排模型", attribute="选型", value="bge",
              speech_act="mutate", scope="unknown", effective_time="2026-11-06T01:05:00"),
        _decl(memory_id="sv2", object="重排模型", attribute="选型", value="bge-reranker-v2-m3",
              speech_act="declare", scope="unknown", effective_time="2026-11-06T12:32:00"),
    ], dry_run=False, conn=conn_sv)
    conn_sv2 = _conn()
    D.insert_declarations([
        _decl(memory_id="sv3", object="重排模型", attribute="选型", value="Qwen3-Reranker-0.6B",
              speech_act="declare", scope="unknown", effective_time="2026-11-06T00:41:00"),
        _decl(memory_id="sv4", object="重排模型", attribute="选型", value="bge-reranker-v2-m3",
              speech_act="declare", scope="unknown", effective_time="2026-11-06T12:32:00"),
    ], dry_run=False, conn=conn_sv2)
    e_syn = D.build_edges(dry_run=True, conn=conn_sv, include_declare=True)
    e_real = D.build_edges(dry_run=True, conn=conn_sv2, include_declare=True)
    check(e_syn["edges"] == 0 and e_real["edges"] == 1,
          "建边：bge→bge-reranker 同值不建边；Qwen3→bge-reranker 真换值仍建边",
          f"syn={e_syn} real={e_real}")

    # 7e) compact 默认关（不设环境变量 → 旧口径）
    env_compact = os.environ.pop("LIBMEM_STATE_HEADER_COMPACT", None)
    lim_off = H._limits()
    check(lim_off["snippet"] == 600 and lim_off["max_expired"] == 3
          and lim_off["compact"] is False and lim_off["note"] == H._NOTE,
          "compact：默认关（snippet 600 / 每 work 3 条作废 / 旧 note）", str(lim_off))

    # 7f) compact=1：snippet 200 / 每 work 1 条作废 / 单 work 现行头 ≤800
    os.environ["LIBMEM_STATE_HEADER_COMPACT"] = "1"
    try:
        lim_on = H._limits()
        one = {
            "work": "版本号·版本",
            "current": {"memory_id": "c64cd9ad332c", "summary": "x" * 50,
                        "valid_from": "2026-12-04T10:34:20.423Z"},
            "expired": [],
            "as_of": "2026-12-04T10:34:20.423Z",
            "evidence": [{
                "memory_id": "c64cd9ad332c",
                "content_path": "D:\\Deepseek Harness\\dsh-libmem\\v2\\data\\cold_vault\\2026-12-04.jsonl",
                "char_start": 50266, "char_end": 51800, "snippet": "y" * 200,
                "role": "current"}],
        }
        size = H._header_size([one], lim_on, {})
        check(lim_on["snippet"] == 200 and lim_on["max_expired"] == 1
              and lim_on["compact"] is True and size <= 800,
              "compact=1：snippet 200 / 每 work 1 条作废 / 单头 ≤800 字符", f"size={size}")
    finally:
        os.environ.pop("LIBMEM_STATE_HEADER_COMPACT", None)
        if env_compact is not None:
            os.environ["LIBMEM_STATE_HEADER_COMPACT"] = env_compact

    # 8) WP3.1 二轮（2026-12-06）：沿边追链尾 + 主体隔离（同名不同物）
    # 8a) chain_tail：从命中的旧声明继续追到没有后继的链尾（同 object+attribute+scope）
    conn_ct = _conn()
    D.insert_declarations([
        _decl(memory_id="ct1", value="1.4.1", speech_act="declare", scope="unknown",
              effective_time="2026-12-02T04:00:00"),
        _decl(memory_id="ct2", value="1.4.5", speech_act="mutate", scope="unknown",
              effective_time="2026-12-04T09:19:00"),
        _decl(memory_id="ct3", value="1.4.6", speech_act="declare", scope="unknown",
              effective_time="2026-12-04T10:34:00"),
    ], dry_run=False, conn=conn_ct)
    D.build_edges(dry_run=False, conn=conn_ct, include_declare=True)
    ct_ids = {mid: did for mid, did in conn_ct.execute(
        "SELECT memory_id, id FROM state_declarations")}
    tail_mid = D.chain_tail(conn_ct, ct_ids["ct2"])
    tail_head = D.chain_tail(conn_ct, ct_ids["ct1"])
    check(tail_mid["tail"] == ct_ids["ct3"]
          and tail_mid["path"] == [ct_ids["ct2"], ct_ids["ct3"]] and not tail_mid["cycle"],
          "chain_tail：从旧声明 1.4.5 追到链尾 1.4.6（现行不再停在旧值）", str(tail_mid))
    check(tail_head["path"] == [ct_ids["ct1"], ct_ids["ct2"], ct_ids["ct3"]]
          and tail_head["steps"] == 2,
          "chain_tail：从链头 1.4.1 一路追到尾（三节点，steps=2）", str(tail_head))

    # 8b) chain_tail 不跨 scope：prod 链停在 prod 尾，不会追到 lab 的更新值
    conn_cs = _conn()
    D.insert_declarations([
        _decl(memory_id="cs1", value="2.0", speech_act="mutate", scope="prod",
              effective_time="2026-12-01T10:00:00"),
        _decl(memory_id="cs2", value="2.1", speech_act="mutate", scope="prod",
              effective_time="2026-12-02T10:00:00"),
        _decl(memory_id="cs3", value="2.2", speech_act="mutate", scope="lab",
              effective_time="2026-12-03T10:00:00"),
    ], dry_run=False, conn=conn_cs)
    D.build_edges(dry_run=False, conn=conn_cs)          # 默认建边（分组不看 scope）
    cs_ids = {mid: did for mid, did in conn_cs.execute(
        "SELECT memory_id, id FROM state_declarations")}
    tail_cs = D.chain_tail(conn_cs, cs_ids["cs1"])
    check(tail_cs["tail"] == cs_ids["cs2"] and tail_cs["steps"] == 1,
          "chain_tail：跨 scope 不追（prod 链止于 2.1，不接 lab 的 2.2）", str(tail_cs))

    # 8c) chain_tail 防环：a→b、b→a 不走死循环
    conn_cy = _conn()
    D.insert_declarations([
        _decl(memory_id="cy1", value="3.0", speech_act="mutate", scope="unknown",
              effective_time="2026-12-01T10:00:00"),
        _decl(memory_id="cy2", value="3.1", speech_act="mutate", scope="unknown",
              effective_time="2026-12-02T10:00:00"),
    ], dry_run=False, conn=conn_cy)
    D.build_edges(dry_run=False, conn=conn_cy)
    cy_ids = {mid: did for mid, did in conn_cy.execute(
        "SELECT memory_id, id FROM state_declarations")}
    ok_row = conn_cy.execute(
        "SELECT object_key, attribute, old_value, new_value FROM declaration_edges").fetchone()
    conn_cy.execute(
        "INSERT OR IGNORE INTO declaration_edges (id, old_decl_id, new_decl_id, object_key, "
        "attribute, old_value, new_value, created_at) VALUES (?,?,?,?,?,?,?,?)",
        ("rev0000000000000", cy_ids["cy2"], cy_ids["cy1"], ok_row[0], ok_row[1],
         ok_row[3], ok_row[2], "2026-12-06T00:00:00"))
    conn_cy.commit()
    tail_cy = D.chain_tail(conn_cy, cy_ids["cy1"], max_steps=8)
    check(tail_cy["cycle"] and len(tail_cy["path"]) <= 9,
          "chain_tail：环上不死循环（cycle=True，步数有上限）", str(tail_cy))

    # 8d) 主体隔离：Jina Reranker v3.5 的 CC-BY-NC-4.0 与 bge-m3/项目的 MIT 不建边
    conn_lc = _conn()
    D.insert_declarations([
        _decl(memory_id="lc1", object="许可证", attribute="许可", value="CC-BY-NC-4.0",
              owner_raw="Jina Reranker v3.5", scope="unknown",
              effective_time="2026-11-06T00:41:00"),
        _decl(memory_id="lc2", object="许可证", attribute="许可", value="MIT",
              owner_raw="bge-m3", scope="unknown",
              effective_time="2026-11-16T12:44:00"),
    ], dry_run=False, conn=conn_lc)
    e_lc = D.build_edges(dry_run=True, conn=conn_lc, include_declare=True)
    lc_keys = dict(conn_lc.execute("SELECT memory_id, object_key FROM state_declarations"))
    check(e_lc["edges"] == 0 and lc_keys["lc1"] != lc_keys["lc2"],
          "主体隔离：Jina 的 CC 与 bge-m3 的 MIT 不建边（主体进对象键，各走各的链）", str(e_lc))

    # 8e) 同主体仍可建边：不是「许可证一律不建边」
    conn_lc2 = _conn()
    D.insert_declarations([
        _decl(memory_id="lj1", object="许可证", attribute="许可", value="CC-BY-NC-4.0",
              owner_raw="Jina Reranker v3.5", scope="unknown",
              effective_time="2026-11-06T00:41:00"),
        _decl(memory_id="lj2", object="许可证", attribute="许可", value="MIT",
              owner_raw="Jina Reranker v3.5", scope="unknown",
              effective_time="2026-11-16T12:44:00"),
    ], dry_run=False, conn=conn_lc2)
    e_lj = D.build_edges(dry_run=True, conn=conn_lc2, include_declare=True)
    check(e_lj["edges"] == 1,
          "主体隔离：同一主体（Jina）的 CC → MIT 是真换值，仍建边", str(e_lj))

    # 8f) 老行（object_key 没带主体）也挡得住：build_edges 自己比对 owner
    conn_lg = _conn()
    D.insert_declarations([
        _decl(memory_id="lg1", object="许可证", attribute="许可", value="CC-BY-NC-4.0",
              owner_raw="Jina Reranker v3.5", scope="unknown",
              effective_time="2026-11-06T00:41:00"),
        _decl(memory_id="lg2", object="许可证", attribute="许可", value="MIT",
              owner_raw="bge-m3", scope="unknown",
              effective_time="2026-11-16T12:44:00"),
    ], dry_run=False, conn=conn_lg)
    conn_lg.execute("UPDATE state_declarations SET object_key='许可证'")   # 模拟旧写入
    conn_lg.commit()
    e_lg = D.build_edges(dry_run=True, conn=conn_lg, include_declare=True)
    e_lg_off = D.build_edges(dry_run=True, conn=conn_lg, include_declare=True,
                             owner_gate=False)
    check(e_lg["edges"] == 0 and e_lg["owner_skipped"] >= 1 and e_lg_off["edges"] == 1,
          "主体隔离：旧对象键 + 不同 owner → 不建边（owner_gate=False 时才建，可回退）",
          f"on={e_lg} off={e_lg_off}")

    # 8g) 泛称对象无主体 → 不建边（宁可不出段，不把两个不同的许可说成一前一后）
    conn_lz = _conn()
    D.insert_declarations([
        _decl(memory_id="lz1", object="许可证", attribute="许可", value="Apache-2.0",
              scope="unknown", effective_time="2026-11-06T00:41:00"),
        _decl(memory_id="lz2", object="许可证", attribute="许可", value="MIT",
              scope="unknown", effective_time="2026-11-16T12:44:00"),
    ], dry_run=False, conn=conn_lz)
    conn_lz.execute("UPDATE state_declarations SET object_key='许可证'")
    conn_lz.commit()
    e_lz = D.build_edges(dry_run=True, conn=conn_lz, include_declare=True)
    check(e_lz["edges"] == 0,
          "主体隔离：泛称对象两边都没主体 → 不建边（宁漏勿假）", str(e_lz))

    # 8h) 具体对象（版本号）：owner 不同仍拦；两边都空则照旧建边
    conn_vo = _conn()
    D.insert_declarations([
        _decl(memory_id="vo1", value="5.0", owner_raw="组件甲", scope="unknown",
              effective_time="2026-12-01T10:00:00"),
        _decl(memory_id="vo2", value="5.1", owner_raw="组件乙", scope="unknown",
              effective_time="2026-12-02T10:00:00"),
    ], dry_run=False, conn=conn_vo)
    e_vo = D.build_edges(dry_run=True, conn=conn_vo, include_declare=True)
    conn_vo2 = _conn()
    D.insert_declarations([
        _decl(memory_id="vp1", value="5.0", scope="unknown",
              effective_time="2026-12-01T10:00:00"),
        _decl(memory_id="vp2", value="5.1", scope="unknown",
              effective_time="2026-12-02T10:00:00"),
    ], dry_run=False, conn=conn_vo2)
    e_vp = D.build_edges(dry_run=True, conn=conn_vo2, include_declare=True)
    check(e_vo["edges"] == 0 and e_vp["edges"] == 1,
          "主体隔离：具体对象 owner 不同不建边；两边都空仍建边（旧行为不变）",
          f"diff={e_vo} empty={e_vp}")

    # 8i) 状态头链尾开关默认关（只改环境变量时生效，可回退）
    env_tail = os.environ.pop("LIBMEM_STATE_HEADER_CHAIN_TAIL", None)
    check(H._limits()["chain_tail"] is False, "链尾开关：默认关（LIBMEM_STATE_HEADER_CHAIN_TAIL 不设）")
    os.environ["LIBMEM_STATE_HEADER_CHAIN_TAIL"] = "1"
    try:
        check(H._limits()["chain_tail"] is True, "链尾开关：环境变量=1 时打开")
    finally:
        os.environ.pop("LIBMEM_STATE_HEADER_CHAIN_TAIL", None)
        if env_tail is not None:
            os.environ["LIBMEM_STATE_HEADER_CHAIN_TAIL"] = env_tail

    conn.close(); conn2.close(); conn3.close(); conn4.close()
    conn_s.close(); conn_g.close(); conn_u.close(); conn_u2.close()
    conn_id.close(); conn_isc.close(); conn_sv.close(); conn_sv2.close()
    conn_ct.close(); conn_cs.close(); conn_cy.close(); conn_lc.close(); conn_lc2.close()
    conn_lg.close(); conn_lz.close(); conn_vo.close(); conn_vo2.close()

    print(f"\nWP3.1 声明优先：{ok}/{total} 条断言通过")
    return 0 if ok == total else 1


if __name__ == "__main__":
    sys.exit(main())
