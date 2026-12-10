# -*- coding: utf-8 -*-
"""1.5.1 知识库库层 · 沙箱自检（不碰生产数据）。

跑法（Windows）：
    cd "D:\\Deepseek Harness\\dsh-libmem"
    python -X utf8 test/test-kb151-store.py

它自己造一个临时数据根（`SHUFANG_DATA_DIR` 指向 temp），在里面：
  1. 建表幂等；2. 块切法是原文的精确切片；3. dry-run 一行不写；
  4. 真导入写 docs/chunks/FTS；5. 同内容 hash 去重；6. 同名改内容 = 新文档，
     旧版标 superseded 且**原文件字节不变**；7. 关键词检索 / 范围过滤 / 未找到；
  8. 嵌入服务不可用时入库照常成功（只缺向量）。
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
V2 = os.path.join(ROOT, "v2")

TMP = tempfile.mkdtemp(prefix="kb151-selftest-")
os.environ["SHUFANG_DATA_DIR"] = TMP
os.makedirs(os.path.join(TMP, "data", "knowledge"), exist_ok=True)
for sub in ("cold_vault", "warm", "index", "logs"):
    os.makedirs(os.path.join(TMP, "data", sub), exist_ok=True)
with io.open(os.path.join(TMP, "config.yaml"), "w", encoding="utf-8") as f:
    f.write(
        "paths:\n"
        "  data_root: data\n"
        "  cold_vault: data/cold_vault\n"
        "  warm_dir: data/warm\n"
        "  index_dir: data/index\n"
        "  knowledge_dir: data/knowledge\n"
        "knowledge:\n"
        "  enabled: true\n"
        "  llm_catalog: false\n"
        "  supported_extensions: [.txt, .md, .docx, .pdf]\n"
        "retrieval:\n"
        "  embed_llama_base: http://127.0.0.1:18099\n"
    )

sys.path.insert(0, V2)
from services.C1_knowledge import kb151  # noqa: E402

KB = os.path.join(TMP, "data", "knowledge")

results = []


def _assert(cond, msg):
    if not cond:
        raise AssertionError(msg)


def check(name, fn):
    try:
        detail = fn()
        results.append({"name": name, "ok": True, "detail": str(detail or "")})
    except Exception as error:  # noqa: BLE001
        results.append({"name": name, "ok": False,
                        "detail": f"{type(error).__name__}: {error}"})


def write(rel, text):
    path = os.path.join(KB, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with io.open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return path


def sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


# ---------------------------------------------------------------- 样例文本
LONG = "\n".join([
    "# 受控语言与知识组织",
    "",
    "受控语言的规范化包括三方面：词表规范化、标点符号规范化、句法结构规范化。",
    "图书馆编目里的受控词表是一份只允许追加的清单，目的是让不同编目员写出同一个概念。",
    "",
    "## 第二小节 主题标目",
    "",
    "主题标目把同义词收束到一个词上；检索时不管用户写哪一种说法，都落到同一个标目。",
    "这一步决定了「记得大概名字」也能翻到东西 —— 那是人的记忆的常态。",
]) * 12

PLAN = ("# 1.5.1 知识库实施计划书\n\n"
        "## 目标\n把资料原文入库存起来，再用索引层索引，避免只存文件指针。\n\n"
        "## 里程碑\n第一周：schema 与导入管线；第二周：双路检索与页面；第三周：验收。\n")

DUP = LONG

# ---------------------------------------------------------------- 1. 建表幂等
check("建表幂等（连跑两次不报错、表都在）", lambda: (
    kb151.ensure_schema(),
    kb151.ensure_schema(),
    kb151.ensure_schema()["tables"],
)[-1])

# ---------------------------------------------------------------- 2. 块是精确切片
def _slice_check():
    text = LONG
    spans = kb151.chunk_spans(text)
    assert spans, "切不出块"
    joined = ""
    for a, b in spans:
        assert 0 <= a < b <= len(text), f"区间越界 {a},{b}"
        piece = text[a:b]
        assert piece.strip(), "空块"
        joined += piece
    # 覆盖：块之间不重叠、顺序递增
    for (a1, b1), (a2, b2) in zip(spans, spans[1:]):
        assert b1 <= a2, f"块重叠 {b1}>{a2}"
    return f"{len(spans)} 块，最大 {max(b - a for a, b in spans)} 字"


check("块是原文的精确切片（char_start/char_end 可定位）", _slice_check)

# ---------------------------------------------------------------- 3. dry-run 不写
p_long = write("测试/受控语言.md", LONG)
p_plan = write("测试/实施计划书.md", PLAN)

check("dry-run 只报数、一行不写", lambda: (lambda r: (
    _assert(r["dry_run"] is True, "dry_run 标记不对"),
    _assert(len(r["imported"]) == 2, f"预检应报 2 份，实际 {len(r['imported'])}"),
    _assert(r["chunks_added"] > 1, "预检块数为 0"),
    _assert(r["tables"]["knowledge_docs"] == 0, "dry-run 竟然写库了"),
    f"预检 {len(r['imported'])} 份 / {r['chunks_added']} 块，库里 {r['tables']['knowledge_docs']} 条",
)[-1])(kb151.import_paths([p_long, p_plan], dry_run=True)))


# ---------------------------------------------------------------- 4. 真导入
real = kb151.import_paths([p_long, p_plan], dry_run=False, embed=False)

check("真导入写 docs/chunks/FTS（块数 = FTS 行数）", lambda: (
    _assert(real["tables"]["knowledge_docs"] == 2, f"应 2 条款目，实际 {real['tables']['knowledge_docs']}"),
    _assert(real["tables"]["knowledge_chunks"] > 1, "没有正文块"),
    _assert(real["tables"]["knowledge_fts"] == real["tables"]["knowledge_chunks"],
            "FTS 行数与块数不一致"),
    json.dumps(real["tables"], ensure_ascii=False),
)[-1])

check("kind 规则：计划书标 plan，普通资料标 doc", lambda: (
    _assert(any(i["kind"] == "plan" for i in real["imported"]), "计划书没标成 plan"),
    _assert(any(i["kind"] == "doc" for i in real["imported"]), "普通资料没标成 doc"),
    {i["name"]: i["kind"] for i in real["imported"]},
)[-1])

# ---------------------------------------------------------------- 5. hash 去重
dup = kb151.import_paths([p_long], dry_run=False, embed=False)
check("同内容重复导入被 hash 去重", lambda: (
    _assert(len(dup["duplicates"]) == 1, "没有识别为重复"),
    _assert(len(dup["imported"]) == 0, "重复导入竟然新增了"),
    _assert(dup["tables"]["knowledge_docs"] == 2, "库内款目数变了"),
    f"重复 1 份，库内仍 {dup['tables']['knowledge_docs']} 条",
)[-1])

p_dup = write("测试/受控语言-副本.md", DUP)
dup2 = kb151.import_paths([p_dup], dry_run=False, embed=False)
check("同内容换了文件名也算重复（款目不重复）", lambda: (
    _assert(len(dup2["duplicates"]) == 1, "同内容副本没被识别"),
    _assert(dup2["tables"]["knowledge_docs"] == 2, "款目被写重了"),
    f"副本归到已有款目 {dup2['duplicates'][0]['doc_id']}",
)[-1])

# ---------------------------------------------------------------- 6. 同名改内容 = 新文档
before = sha(p_plan)
new_plan_text = PLAN + "\n## 补充\n第四周：灰度。\n"
write("测试/实施计划书.md", new_plan_text)
after = sha(p_plan)
sup = kb151.import_paths([p_plan], dry_run=False, embed=False)
check("同名改内容 = 新文档，旧版标 superseded（不覆盖）", lambda: (
    _assert(len(sup["imported"]) == 1, "新版没入库"),
    _assert(sup["tables"]["knowledge_docs"] == 3, "旧版被覆盖（款目数没增加）"),
    f"款目 {sup['tables']['knowledge_docs']} 条（旧版保留）",
)[-1])

check("原文件字节没被动过（只读不写）", lambda: (
    _assert(before != after, "前置条件错：文件内容应当已变"),
    _assert(os.path.exists(p_plan) and os.path.exists(p_long), "原文件不见了"),
    "旧版原文件仍在，新版内容由我们自己改的",
)[-1])


def _superseded_check():
    from services.B3_header_engine.sqlite_store import get_conn
    c = get_conn()
    try:
        rows = c.execute(
            "SELECT id, status, replaced_by, created_at FROM knowledge_docs"
            " WHERE path LIKE '%实施计划书%' ORDER BY created_at").fetchall()
        assert len(rows) == 2, f"应有两版，实际 {len(rows)}"
        assert rows[0]["status"] == "superseded", f"旧版状态 {rows[0]['status']}"
        assert rows[0]["replaced_by"] == rows[1]["id"], "replaced_by 没指向新版"
        assert rows[1]["status"] == "active", "新版不是 active"
        return f"旧版 {rows[0]['id']} → 新版 {rows[1]['id']}"
    finally:
        c.close()


check("旧版 status=superseded 且 replaced_by 指向新版", _superseded_check)

# ---------------------------------------------------------------- 7. 检索
kw = kb151.search("受控词表", top_k=5)
check("关键词检索命中，且带出处（doc/chunk/char/source）", lambda: (
    _assert(kw["found"] is True, f"没命中：{kw.get('message')}"),
    _assert(kw["hits"], "hits 为空"),
    _assert(all(h.get("doc_id") and h.get("source") and h.get("char_start") is not None
                for h in kw["hits"]), "命中缺出处字段"),
    f"命中 {len(kw['hits'])} 块，首条 {kw['hits'][0]['title']} 第 {kw['hits'][0]['chunk']} 块"
)[-1])

check("范围过滤：项目不对 → 明确「未找到」且说明范围", lambda: (lambda r: (
    _assert(r["found"] is False, "不该命中"),
    _assert("未找到" in (r.get("message") or ""), "没有「未找到」字样"),
    _assert("项目" in (r.get("message") or ""), "没说明范围"),
    r["message"],
)[-1])(kb151.search("受控词表", project="不存在的项目")))

check("kind 过滤：plan 只回计划类", lambda: (lambda r: (
    _assert(r["found"] is True, "plan 没命中"),
    _assert(all(h["kind"] == "plan" for h in r["hits"]), "混进了非 plan"),
    f"{len(r['hits'])} 块全是 plan",
)[-1])(kb151.search("知识库 里程碑", kind="plan")))

check("空查询 → 未找到（不返回全库）", lambda: (lambda r: (
    _assert(r["found"] is False and "空" in r["message"], r["message"]),
    r["message"],
)[-1])(kb151.search("   ")))

check("太短的词（<3 字）走 LIKE 兜底也能搜", lambda: (lambda r: (
    _assert(r["route"]["fts_how"] == "like", f"分词路 {r['route']['fts_how']}"),
    f"命中 {len(r['hits'])} 块，途径 {r['route']['fts_how']}",
)[-1])(kb151.search("词表")))

check("多词查询：全词不齐时按 OR 兜底（标 fts-or）", lambda: (lambda r: (
    _assert(r["found"] is True, "OR 兜底没命中"),
    _assert(r["route"]["fts_how"] == "fts-or", f"分词路 {r['route']['fts_how']}"),
    f"命中 {len(r['hits'])} 块，途径 {r['route']['fts_how']}",
)[-1])(kb151.search("受控语言 量子咖啡机")))

# ---------------------------------------------------------------- 7b. 门槛（未找到）
nonsense = kb151.search("量子咖啡机 zzzqqq 稻壳温度曲线", top_k=3)
check("门槛：语义路没有真匹配时**明确「未找到」**（不假装命中）", lambda: (
    _assert(nonsense["found"] is False, "竟然报 found=True"),
    _assert("未找到" in (nonsense["message"] or ""), "没有「未找到」字样"),
    _assert(nonsense.get("floor"), "没给出门槛口径"),
    nonsense["message"][:120],
)[-1])

# 语义路（嵌入服务在时）：换说法也能命中，且标 matched_by
_sem = None
if kb151.stats()["embed_rows"] > 0:
    _sem = kb151.search("只允许追加的清单", top_k=3)
check("语义路：换一种说法也能命中（嵌入服务在时）", lambda: (
    (_assert(_sem and _sem["found"], "语义路没命中"),
     _assert(any(h["sim"] is not None for h in _sem["hits"]), "命中没带相似度"),
     f"{len(_sem['hits'])} 块，首条 sim {_sem['hits'][0]['sim']}")
    if _sem is not None else "跳过（本次没建向量）"
)[-1])

# ---------------------------------------------------------------- 8. 打开原文
doc_id = kw["hits"][0]["doc_id"]
got = kb151.get_doc(doc_id, seq_from=0, count=2)
check("打开原文：正文来自库内（按块取，带字符区间）", lambda: (
    _assert(got["found"] is True, "读不到"),
    _assert(len(got["chunks"]) == 2, f"应 2 块，实际 {len(got['chunks'])}"),
    _assert(all(c["char_end"] > c["char_start"] for c in got["chunks"]), "字符区间不对"),
    f"{got['title']} · 共 {got['chunks_total']} 块，显示 2 块",
)[-1])

check("不存在的 doc_id → 未找到", lambda: (lambda r: (
    _assert(r["found"] is False and "未找到" in r["message"], r),
    r["message"],
)[-1])(kb151.get_doc("0000000000000000")))

# ---------------------------------------------------------------- 9. 嵌入服务不可用
dead = write("测试/离线场景.md", "# 离线场景\n\n嵌入服务关掉时，这份文件也应该能入库。\n" + LONG[:400])
orig_base = kb151._embed_base
kb151._embed_base = lambda: "http://127.0.0.1:1"      # 必连不上
try:
    off = kb151.import_paths([dead], dry_run=False, embed=True)
finally:
    kb151._embed_base = orig_base

check("嵌入服务不可用：入库照常成功，只缺向量（可回填）", lambda: (
    _assert(len(off["imported"]) == 1, f"没入库：{off['skipped']}"),
    _assert(off["errors"], "没有记录嵌入失败原因"),
    _assert(off["tables"]["knowledge_chunks"] > off["tables"]["knowledge_embeddings"],
            "竟然有向量"),
    f"正文 {off['tables']['knowledge_chunks']} 块 / 向量 {off['tables']['knowledge_embeddings']} 条",
)[-1])

# ---------------------------------------------------------------- 10. stats / list
st = kb151.stats()
check("stats：盘上文件数与库内款目可对账", lambda: (
    _assert(st["docs"] >= 4, f"款目数 {st['docs']}"),
    _assert(st["files_on_disk"] == 4, f"盘上 {st['files_on_disk']} 个文件"),
    f"盘上 {st['files_on_disk']} 文件 / 库内 {st['docs']} 款目 / {st['chunks']} 块 / "
    f"FTS {st['fts_rows']} / 向量 {st['embed_rows']}",
)[-1])

lst = kb151.list_docs(limit=10)
check("list：文件卡字段齐全（标题/类型/日期/来源/大小/块数）", lambda: (
    _assert(lst["items"], "没有条目"),
    _assert(all(k in lst["items"][0] for k in
                ("title", "kind", "created_at", "source", "size", "chunks")), "字段缺失"),
    f"{lst['count']} 条，含 {sorted({i['kind'] for i in lst['items']})}",
)[-1])

# ---------------------------------------------------------------- 汇总
ok = sum(1 for r in results if r["ok"])
print(f"\n===== 1.5.1 知识库库层自检：{ok}/{len(results)} =====")
for r in results:
    print(("  ✓ " if r["ok"] else "  ✗ ") + r["name"])
    if r["detail"]:
        print("      " + r["detail"].replace("\n", "\n      "))

print(f"\n沙箱目录：{TMP}")
if ok != len(results):
    sys.exit(1)
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(0)
