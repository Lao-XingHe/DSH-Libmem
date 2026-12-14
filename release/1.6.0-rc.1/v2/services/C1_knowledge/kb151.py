# -*- coding: utf-8 -*-
"""C1 · 1.5.1 知识库：**原文进库 + 索引层**（2026-12-10）

为什么另起一层，而不是再加一个 Whoosh 索引
==========================================
1.4/1.5 的知识库只有「索引」，没有「库」：

```
载体 carrier   v2/data/knowledge/ 下的 158 个原文件   ← 一直在
索引 index     Whoosh 里 1304 条块（重建即全丢，只留一份）
```

于是「这份文件当初解析成了什么」无处可查：Whoosh 重建要靠原文件重解析，
一段被截断/读不出来的正文，在索引里和在库里长得一样。

1.5.1 按用户的说法补一层 —— **原文进知识库数据库，再用索引层索引**：

```
载体 carrier   原文件（不动一个字节，仍保存在 v2/data/knowledge/）
库   docs      knowledge_docs    一份文件一行：内容 hash / 题名 / 体裁 / 项目 / 类型
库   chunks    knowledge_chunks  正文按小节切成块，带页码与字符区间（原文可在库内定位）
索引 fts       knowledge_fts     FTS5(trigram) 关键词索引
索引 vec       knowledge_embeddings  bge-m3 1024 维向量（可选，服务不在时自动关）
```

**DB 不替代原文件**：`knowledge_docs.path` 永远指着原文件；`knowledge_read`
仍按原文件路径读全文。库里多一份正文，是为了「重建索引不用重解析」「被删掉的
文件也能说清当初解析成什么」。删除动作不做，也就不存在「库里有、盘上没了」的
误伤路径。

三条纪律
--------
1. **不覆盖旧版**：内容变了的同名文件算**新文档**（新 id），旧行保留并标
   `superseded`。宁可库里多一行，也不让一次重新导入悄悄改掉上一次的正文。
2. **失败可重试**：每份文件的写入是一个事务；解析/入库失败进 `skipped` 并带原因，
   下一次重跑只补它，不会把已入库的一起重写。
3. **不编**：页码只在 PDF 能逐页取文时给，其余 `NULL`；找不到就说「未找到」，
   不说「可能相关」。
"""
from __future__ import annotations

import array
import datetime
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from typing import Iterable, Optional

__all__ = [
    "ensure_schema", "stats", "list_docs", "get_doc", "import_paths",
    "reindex", "search", "SUPPORTED_EXTS",
]

# ---------------------------------------------------------------- 常量

#: 1.5.1 主支持的四种格式（与 ima 对齐：pdf / docx / txt / md）
PRIMARY_EXTS = (".md", ".txt", ".docx", ".pdf")

#: 顺手也当纯文本读的补充格式。
#: 为什么要有这一档：库里现存的 158 个文件里有 2 个 `.csv`，1.4 的索引层本来就能读它们；
#: 1.5.1 若只认四种，会凭空少 16 块，验收时「158 文件仍可搜」就不成立了。
#: 这不是扩大了能力，是**不让新层比旧层少**。
TEXT_EXTRA_EXTS = (".csv", ".json", ".yaml", ".yml", ".log")

SUPPORTED_EXTS = PRIMARY_EXTS + TEXT_EXTRA_EXTS

_MIME = {
    ".md": "text/markdown",
    ".txt": "text/plain",
    ".csv": "text/csv",
    ".json": "application/json",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pdf": "application/pdf",
}

#: 分块参数与 1.4 的 `kb_indexer.chunk_text` 保持一致（同一套切法，块数才对得上）
CHUNK_TARGET = 1500
CHUNK_MAX = 2500
_CHUNK_HEAD = re.compile(
    r"^(?:#{1,6}\s+|第[一二三四五六七八九十百]+[章节]|[一二三四五六七八九十]+、|（[一二三四五六七八九十]+）|\d+(?:\.\d+)+\s)")

EMBED_MODEL = "bge-m3"
EMBED_DIM = 1024

#: kind 规则（只在**题名 + 正文前 800 字**上判，判不出来就 `doc`，不硬猜）
_KIND_RULES = (
    ("plan", ("计划书", "实施计划", "计划", "路线图", "roadmap", "plan", "规划",
              "排期", "里程碑", "方案")),
    ("spec", ("设定集", "设定", "世界观", "人物表", "体系")),
    ("note", ("笔记", "拆解", "备忘", "随手记", "草稿")),
)
KIND_ORDER = ("plan", "spec", "note", "doc")
KIND_LABEL = {"plan": "AI 计划", "spec": "设定", "note": "笔记", "doc": "文档"}

#: 检索融合参数（RRF，Reciprocal Rank Fusion；k=60 是文献里的常用值）
RRF_K = 60

#: 「算不算找到」的门槛。**语义路永远能返回 top-k**，不给门槛就永远没有「未找到」，
#: 那等于把「不相干」伪装成「命中」—— 这条是 ima 那套原则里最要紧的一条。
#:   · 关键词命中（FTS 真匹配到了词）→ 直接算找到，不受门槛影响；
#:   · 只有语义命中时：有重排分就看重排分（bge-reranker 的 logit，0 约等于分界），
#:     没有重排分就看余弦（实测同题多在 0.60 以上，不同题多在 0.45–0.55）。
SIM_FLOOR = 0.55
RERANK_FLOOR = 0.0

_FTS_TOKEN_MIN = 3      # trigram 至少要 3 个字符才能匹配


# ---------------------------------------------------------------- 小工具

def _now_iso() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


def _eprint(*args) -> None:
    """诊断一律走 stderr：stdio MCP 模式下 stdout 是协议通道。"""
    print(*args, file=sys.stderr)


def _kb_dir() -> str:
    from services.C1_knowledge.kb_indexer import _get_kb_dir
    return _get_kb_dir()


def _conn(conn: Optional[sqlite3.Connection] = None):
    if conn is not None:
        return conn, False
    from services.B3_header_engine.sqlite_store import get_conn
    return get_conn(), True


def _rel(path: str) -> str:
    try:
        return os.path.relpath(path, _kb_dir()).replace("\\", "/")
    except Exception:  # noqa: BLE001
        return path


def _cfg() -> dict:
    try:
        from services.shared.config.loader import get_config
        return (get_config() or {}).get("knowledge", {}) or {}
    except Exception:  # noqa: BLE001
        return {}


def _cfg151() -> dict:
    return (_cfg().get("kb151", {}) or {})


# ---------------------------------------------------------------- schema

_DDL = """
CREATE TABLE IF NOT EXISTS knowledge_docs (
  id          TEXT PRIMARY KEY,   -- 内容 hash 前 16 位（同内容 = 同一条，天然去重）
  hash        TEXT NOT NULL,      -- 正文 sha256（整份，去重依据）
  title       TEXT,               -- 题名（文件名去扩展名，去模型前缀）
  genre       TEXT,               -- 体裁（沿用 1.4 编目规则：大纲/设定集/…）
  project     TEXT,               -- 所属馆（knowledge_dir 下的一级目录）
  subjects    TEXT,               -- JSON 数组（主题词）
  path        TEXT,               -- 原文件相对路径（相对 knowledge_dir）
  mime        TEXT,
  size        INTEGER,            -- 原文件字节数
  created_at  TEXT,               -- 入库时间
  scope       TEXT,               -- 范围（默认 library；给多库/工作区分层留位）
  kind        TEXT,               -- plan / spec / note / doc（AI 计划标 plan）
  status      TEXT DEFAULT 'active',   -- active / superseded（不覆盖旧版）
  replaced_by TEXT                -- 被谁取代（新文档 id）
);
CREATE INDEX IF NOT EXISTS idx_kdocs_hash    ON knowledge_docs(hash);
CREATE INDEX IF NOT EXISTS idx_kdocs_path    ON knowledge_docs(path);
CREATE INDEX IF NOT EXISTS idx_kdocs_project ON knowledge_docs(project);
CREATE INDEX IF NOT EXISTS idx_kdocs_kind    ON knowledge_docs(kind);

CREATE TABLE IF NOT EXISTS knowledge_chunks (
  doc_id      TEXT NOT NULL,
  seq         INTEGER NOT NULL,   -- 块号，从 0 起
  text        TEXT NOT NULL,      -- 正文片段（原文本的精确切片）
  page        INTEGER,            -- 页码（只有 PDF 逐页取文时才有，其余 NULL）
  char_start  INTEGER,            -- 在原文件全文里的起始字符（含）
  char_end    INTEGER,            -- 结束字符（不含）
  token_count INTEGER,            -- 分词数（jieba，非 BPE，见报告）
  PRIMARY KEY (doc_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_kchunks_doc ON knowledge_chunks(doc_id);

CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts USING fts5(
  text,
  title,
  doc_id UNINDEXED,
  seq    UNINDEXED,
  tokenize='trigram'
);

CREATE TABLE IF NOT EXISTS knowledge_embeddings (
  doc_id TEXT NOT NULL,
  seq    INTEGER NOT NULL,
  model  TEXT NOT NULL,
  dim    INTEGER NOT NULL,
  vec    BLOB NOT NULL,           -- float32 小端
  PRIMARY KEY (doc_id, seq, model)
);
"""


def ensure_schema(conn: Optional[sqlite3.Connection] = None) -> dict:
    """建表（幂等）。返回每张表的行数与是否新建成（`fts` 建不了的会如实说出来）。"""
    c, own = _conn(conn)
    created, errors = [], {}
    try:
        # 分语句执行：FTS5 不可用时只有它失败，普通表照建
        for stmt in [s.strip() for s in _DDL.split(";") if s.strip()]:
            try:
                c.execute(stmt)
            except sqlite3.Error as error:
                name = stmt.split("EXISTS", 1)[-1].strip().split("(")[0].strip()
                errors[name] = f"{type(error).__name__}: {error}"
        c.commit()
        return {"ok": not errors, "tables": _table_counts(c), "errors": errors}
    finally:
        if own:
            c.close()


def _table_counts(c: sqlite3.Connection) -> dict:
    out = {}
    for t in ("knowledge_docs", "knowledge_chunks", "knowledge_fts", "knowledge_embeddings"):
        try:
            out[t] = c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        except sqlite3.Error as error:
            out[t] = f"表不可用：{error}"
    return out


# ---------------------------------------------------------------- 解析（带页码）

def extract_segments(path: str) -> list:
    """把文件解析成 `[(page|None, text), …]`。

    **PDF 逐页取**，所以页码是真的；docx/txt/md 解析器不提供分页，page 一律 None
    —— 宁可空着，也不按「每 3000 字一页」编一个页码出来。
    """
    ext = os.path.splitext(path)[1].lower()
    if ext in (".md", ".txt", ".csv", ".json", ".yaml", ".yml", ".log"):
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return [(None, f.read())]
    if ext == ".docx":
        try:
            import docx2txt
            return [(None, docx2txt.process(path) or "")]
        except ImportError:
            import pymupdf
            with pymupdf.open(path) as doc:
                return [(None, "".join(page.get_text() for page in doc))]
    if ext == ".pdf":
        try:
            import pymupdf
            with pymupdf.open(path) as doc:
                return [(i + 1, page.get_text()) for i, page in enumerate(doc)]
        except ImportError:
            import PyPDF2
            reader = PyPDF2.PdfReader(path)
            return [(i + 1, (p.extract_text() or "")) for i, p in enumerate(reader.pages)]
    raise ValueError(f"不支持的扩展名 {ext or '(无)'}")


def _compose(segments: list) -> tuple:
    """拼成全文 + 每段的字符区间（页码随区间走）。"""
    parts, spans, cursor = [], [], 0
    for page, text in segments:
        text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
        if cursor:
            parts.append("\n")
            cursor += 1
        start = cursor
        parts.append(text)
        cursor += len(text)
        spans.append((start, cursor, page))
    return "".join(parts), spans


def _tok_count(text: str) -> int:
    try:
        import jieba
        return len([w for w in jieba.lcut(text or "") if w.strip()])
    except Exception:  # noqa: BLE001
        return len(text or "")


def chunk_spans(text: str, target: int = CHUNK_TARGET, max_len: int = CHUNK_MAX) -> list:
    """把全文切成块，返回 `[(char_start, char_end), …]`（**精确切片**）。

    与 1.4 `kb_indexer.chunk_text` 同一套规则（按小节标题断开、目标 1500 / 上限
    2500、< 200 字的尾巴并入上一块），区别只有一点：这里给的是**原文的字符区间**，
    所以 `text[a:b] == 块正文`，检索返回的 char_start 能直接在原文里定位。
    """
    text = text or ""
    if not text.strip():
        return []
    lines = text.split("\n")
    offs, cursor = [], 0
    for ln in lines:
        offs.append((cursor, cursor + len(ln)))
        cursor += len(ln) + 1

    raw, cur_start, cur_end = [], None, None

    def flush():
        nonlocal cur_start, cur_end
        if cur_start is not None and cur_end is not None and cur_end > cur_start:
            raw.append((cur_start, cur_end))
        cur_start, cur_end = None, None

    for idx, ln in enumerate(lines):
        s = ln.strip()
        line_start, line_end = offs[idx]
        if cur_start is not None and _CHUNK_HEAD.match(s) and (cur_end - cur_start) >= target * 0.5:
            flush()
        if cur_start is None:
            cur_start = line_start
        cur_end = line_end
        if (cur_end - cur_start) >= max_len:
            flush()
    flush()

    out = []
    for a, b in raw:
        if not text[a:b].strip():
            continue
        if out and len(text[a:b].strip()) < 200:
            out[-1] = (out[-1][0], b)        # 尾巴并进上一块
        else:
            out.append((a, b))
    return out or [(0, len(text))]


def _page_for(offset: int, spans: list) -> Optional[int]:
    """字符区间 → 页码。只有解析时分了页（PDF）才给值。"""
    page = None
    for start, end, pg in spans:
        if start <= offset < end:
            return pg
        if offset >= end:
            page = pg
    return page if page is not None else None


# ---------------------------------------------------------------- 元数据

def _meta_for(path: str, text: str, kind: Optional[str]) -> dict:
    """题名 / 体裁 / 主题词 / 项目 / 类型 —— 复用 1.4 编目规则，不另造一套。"""
    kb = _kb_dir()
    name = os.path.basename(path)
    try:
        from services.C1_knowledge.catalog import infer as _infer
        info = _infer(name, (text or "")[:800], kb, path)
    except Exception as error:  # noqa: BLE001 - 编目失败不能挡住入库
        _eprint(f"  [KB151] 编目推断失败，退回文件名: {type(error).__name__}: {error}")
        info = {"title": os.path.splitext(name)[0], "genre": "未分类",
                "subjects": [], "project": "根目录"}
    if kind is None:
        hay = (info.get("title") or "") + " " + (text or "")[:800]
        low = hay.lower()
        kind = "doc"
        for k, words in _KIND_RULES:
            if any(w.lower() in low for w in words):
                kind = k
                break
    if kind not in KIND_ORDER:
        kind = "doc"
    ext = os.path.splitext(path)[1].lower()
    return {
        "title": info.get("title") or os.path.splitext(name)[0],
        "genre": info.get("genre") or "未分类",
        "project": info.get("project") or "根目录",
        "subjects": info.get("subjects") or [],
        "mime": _MIME.get(ext, "application/octet-stream"),
        "kind": kind,
    }


# ---------------------------------------------------------------- 向量

def _embed_base() -> str:
    try:
        from services.shared.config.loader import get_config
        cfg = (get_config() or {}).get("retrieval", {}) or {}
        return str(cfg.get("embed_llama_base") or "http://127.0.0.1:18099").rstrip("/")
    except Exception:  # noqa: BLE001
        return "http://127.0.0.1:18099"


#: 单条送入嵌入服务的字符上限。
#: 2026-12-10 实测：本机 llama.cpp 的 physical batch 是 512 token，一段 1344 汉字
#: 的块被分成 987 token，服务直接回 500（"input is too large to process"）。
#: 600 汉字 ≈ 440 token，留出余量；再长就切窗求平均（见 `_embed_adaptive`）。
EMBED_MAX_CHARS = 600
EMBED_BATCH = 8
EMBED_SPLIT_FLOOR = 160     # 切到这个长度还失败，就认输（返回 None），不无限递归


def _norm(vec) -> list:
    s = sum(float(x) * float(x) for x in vec) ** 0.5
    if s <= 0:
        return list(vec)
    return [float(x) / s for x in vec]


def _mean_vec(vecs: list) -> list:
    n = len(vecs)
    if n == 1:
        return list(vecs[0])
    dim = len(vecs[0])
    acc = [0.0] * dim
    for v in vecs:
        for i, x in enumerate(v):
            acc[i] += float(x)
    return _norm([x / n for x in acc])


def _post_embeddings(texts: list, timeout: float) -> tuple:
    """一次 HTTP 请求。返回 `(vectors|None, error)`。"""
    try:
        import requests
    except ImportError as error:  # noqa: BLE001
        return None, f"requests 不可用：{error}"
    base = _embed_base()
    try:
        resp = requests.post(f"{base}/v1/embeddings",
                             json={"model": EMBED_MODEL, "input": texts},
                             timeout=timeout)
        if resp.status_code != 200:
            short = (resp.text or "")[:160].replace("\n", " ")
            return None, f"HTTP {resp.status_code} @ {base}：{short}"
        data = (resp.json() or {}).get("data") or []
        ordered = [None] * len(texts)
        for j, item in enumerate(data):
            idx = item.get("index", j)
            if isinstance(idx, int) and 0 <= idx < len(texts):
                ordered[idx] = item.get("embedding")
        if any(v is None for v in ordered):
            return None, "返回向量条数与输入不符"
        return ordered, None
    except Exception as error:  # noqa: BLE001
        return None, f"{type(error).__name__}: {error}"


def _embed_adaptive(text: str, timeout: float, _depth: int = 0):
    """单条取向量（服务端仍可能嫌长时**对半切、各取向量再平均**）。

    为什么要切窗而不是截断：一块 2500 字的正文，后半段往往是结论。截断等于
    「这段只在语义上搜得到前半段」，属于静默丢内容。
    """
    got, _err = _post_embeddings([text], timeout)
    if got:
        return got[0]
    if len(text) <= EMBED_SPLIT_FLOOR or _depth >= 3:
        return None
    mid = len(text) // 2
    left = _embed_adaptive(text[:mid], timeout, _depth + 1)
    right = _embed_adaptive(text[mid:], timeout, _depth + 1)
    if left and right:
        return _mean_vec([left, right])
    return left or right


def _embed_long(text: str, timeout: float):
    """长文本：按 `EMBED_MAX_CHARS` 切窗（**不截断**），向量求平均后归一化。"""
    windows = [text[i:i + EMBED_MAX_CHARS]
               for i in range(0, len(text), EMBED_MAX_CHARS)]
    got, _err = _post_embeddings(windows, timeout)
    if got and all(v is not None for v in got):
        return _mean_vec(got)
    vecs = []
    for w in windows:
        v = _embed_adaptive(w, timeout)
        if v is not None:
            vecs.append(v)
    return _mean_vec(vecs) if vecs else None


def embed_texts(texts: list, batch: int = EMBED_BATCH,
                timeout: float = 60.0) -> tuple:
    """批量取向量，返回 `(vectors|None, error)`。

    * 短文本（≤ `EMBED_MAX_CHARS`）走批量请求；
    * 长文本切窗求平均（**不截断**）；
    * 整批失败 → 逐条自适应重试，真的取不到才留 None；
    * 整体不可用（服务没起）返回 `(None, 原因)`，调用方据此**关掉语义路**，
      知识库仍可用关键词检索 —— 嵌不进去不该让入库整体失败。
    """
    texts = [t or "" for t in texts]
    if not texts:
        return [], None
    out = [None] * len(texts)
    cache, errors = {}, []
    pending = []
    for i, t in enumerate(texts):
        if t in cache:
            out[i] = cache[t]
        elif len(t) <= EMBED_MAX_CHARS:
            pending.append((i, t))
        # 长文本后面单独走切窗
    for start in range(0, len(pending), max(1, batch)):
        group = pending[start:start + max(1, batch)]
        got, err = _post_embeddings([t for _, t in group], timeout)
        if got is None:
            errors.append(err)
            for i, t in group:
                out[i] = _embed_adaptive(t, timeout)
                cache[t] = out[i]
        else:
            for (i, t), vec in zip(group, got):
                out[i] = vec
                cache[t] = vec
    for i, t in enumerate(texts):
        if out[i] is None:
            vec = cache.get(t)
            if vec is None and len(t) > EMBED_MAX_CHARS:
                vec = _embed_long(t, timeout)
                cache[t] = vec
            out[i] = vec
    if all(v is None for v in out):
        return None, (errors[0] if errors else "嵌入服务不可用")
    return out, None




def _pack(vec: Iterable[float]) -> bytes:
    a = array.array("f", vec)
    if sys.byteorder != "little":
        a.byteswap()
    return a.tobytes()


def _unpack(buf: bytes) -> array.array:
    a = array.array("f")
    a.frombytes(buf)
    if sys.byteorder != "little":
        a.byteswap()
    return a


def _cosine(a, b) -> float:
    num = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        num += x * y
        na += x * x
        nb += y * y
    if na <= 0 or nb <= 0:
        return 0.0
    return num / ((na ** 0.5) * (nb ** 0.5))


# ---------------------------------------------------------------- 导入

def _fts_available(c: sqlite3.Connection) -> bool:
    try:
        c.execute("SELECT COUNT(*) FROM knowledge_fts").fetchone()
        return True
    except sqlite3.Error:
        return False


def import_paths(paths: list, dry_run: bool = True, kind: Optional[str] = None,
                 scope: str = "library", project: Optional[str] = None,
                 embed: Optional[bool] = None,
                 conn: Optional[sqlite3.Connection] = None) -> dict:
    """把若干文件导入知识库（docs + chunks + FTS + 向量）。

    Args:
        dry_run: True 只**报数**，一行不写（导入按钮的第一下走这里）。
        kind: 显式指定类型；不传就按规则判（AI 计划书 → `plan`）。
        embed: 是否建向量；不传看 config `knowledge.kb151.embed`（默认开）。

    Returns: 一份**可解释**的报告 —— 导入了谁、谁重复、谁跳过、为什么。
    """
    t0 = time.time()
    c, own = _conn(conn)
    if embed is None:
        embed = bool(_cfg151().get("embed", True))
    report = {
        "ok": True, "dry_run": bool(dry_run), "kb_dir": _kb_dir(),
        "scanned": 0, "imported": [], "duplicates": [], "skipped": [],
        "chunks_added": 0, "embed_ok": False, "embed_model": EMBED_MODEL,
        "errors": [],
    }
    try:
        ensure_schema(c)
        fts_ok = _fts_available(c)
        report["fts_ok"] = fts_ok
        max_mb = float(_cfg().get("max_file_size_mb", 50) or 50)

        for path in paths:
            report["scanned"] += 1
            name = os.path.basename(path)
            if not os.path.isfile(path):
                report["skipped"].append({"name": name, "path": path, "reason": "文件不存在"})
                continue
            ext = os.path.splitext(path)[1].lower()
            if ext not in SUPPORTED_EXTS:
                report["skipped"].append({"name": name, "path": path,
                                          "reason": f"不支持的格式 {ext or '(无)'}"})
                continue
            size = os.path.getsize(path)
            if size > max_mb * 1024 * 1024:
                report["skipped"].append({"name": name, "path": path,
                                          "reason": f"超过 {max_mb:g} MB 上限"})
                continue
            try:
                segments = extract_segments(path)
                text, spans = _compose(segments)
            except Exception as error:  # noqa: BLE001 - 读不了的必须留痕
                report["skipped"].append({"name": name, "path": path,
                                          "reason": f"解析失败 {type(error).__name__}: {error}"})
                continue
            if not (text or "").strip():
                report["skipped"].append({"name": name, "path": path, "reason": "读出来是空的"})
                continue

            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
            doc_id = digest[:16]
            hit = c.execute(
                "SELECT id, path, status FROM knowledge_docs WHERE hash=? LIMIT 1",
                (digest,)).fetchone()
            if hit:
                report["duplicates"].append({
                    "name": name, "path": path, "doc_id": hit[0],
                    "existing_path": hit[1],
                    "reason": "重复导入" if hit[1] == _rel(path) else "同内容已在库里",
                })
                continue

            meta = _meta_for(path, text, kind)
            if project:
                meta["project"] = project
            parts = chunk_spans(text)
            rows = []
            for seq, (a, b) in enumerate(parts):
                body = text[a:b]
                rows.append({
                    "seq": seq, "text": body,
                    "page": _page_for(a, spans),
                    "char_start": a, "char_end": b,
                    "token_count": _tok_count(body),
                })
            report["chunks_added"] += len(rows)
            report["imported"].append({
                "doc_id": doc_id, "name": name, "title": meta["title"],
                "kind": meta["kind"], "genre": meta["genre"], "project": meta["project"],
                "chunks": len(rows), "size": size,
                "chars": len(text), "pages": len(segments) if spans else 0,
            })
            if dry_run:
                continue

            # ---- 写库（一份文件一个事务：失败可只重试这一份） ----
            vectors = None
            if embed:
                vectors, embed_err = embed_texts([r["text"] for r in rows])
                if embed_err:
                    report["errors"].append({"name": name, "embed": embed_err})
            now = _now_iso()
            replaced = c.execute(
                "SELECT id FROM knowledge_docs WHERE path=? AND status='active'",
                (_rel(path),)).fetchall()
            try:
                c.execute("BEGIN")
                c.execute(
                    "INSERT OR REPLACE INTO knowledge_docs(id, hash, title, genre, project,"
                    " subjects, path, mime, size, created_at, scope, kind, status, replaced_by)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?, 'active', NULL)",
                    (doc_id, digest, meta["title"], meta["genre"], meta["project"],
                     json.dumps(meta["subjects"], ensure_ascii=False), _rel(path),
                     meta["mime"], size, now, scope, meta["kind"]))
                c.executemany(
                    "INSERT OR REPLACE INTO knowledge_chunks(doc_id, seq, text, page,"
                    " char_start, char_end, token_count) VALUES(?,?,?,?,?,?,?)",
                    [(doc_id, r["seq"], r["text"], r["page"], r["char_start"],
                      r["char_end"], r["token_count"]) for r in rows])
                if fts_ok:
                    c.execute("DELETE FROM knowledge_fts WHERE doc_id=?", (doc_id,))
                    c.executemany(
                        "INSERT INTO knowledge_fts(text, title, doc_id, seq) VALUES(?,?,?,?)",
                        [(r["text"], meta["title"], doc_id, r["seq"]) for r in rows])
                if vectors:
                    c.executemany(
                        "INSERT OR REPLACE INTO knowledge_embeddings"
                        "(doc_id, seq, model, dim, vec) VALUES(?,?,?,?,?)",
                        [(doc_id, r["seq"], EMBED_MODEL, len(v), _pack(v))
                         for r, v in zip(rows, vectors)])
                # 同路径的旧版 → 标 superseded，**不删**（不覆盖旧版）
                for old_id, in replaced:
                    if old_id != doc_id:
                        c.execute("UPDATE knowledge_docs SET status='superseded',"
                                  " replaced_by=? WHERE id=?", (doc_id, old_id))
                c.execute("COMMIT")
                if vectors:
                    report["embed_ok"] = True
                    report["embedded"] = report.get("embedded", 0) + len(vectors)
            except Exception as error:  # noqa: BLE001
                try:
                    c.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                report["skipped"].append({"name": name, "path": path,
                                          "reason": f"写库失败（可重试）{type(error).__name__}: {error}"})
                report["chunks_added"] -= len(rows)
                report["imported"] = [i for i in report["imported"] if i["doc_id"] != doc_id]

        report["tables"] = _table_counts(c)
        # embed_ok 说的是「**现在**库里块与向量是不是齐的」，不是「这一轮有没有新算」：
        # 第二轮重跑（全是重复、没有新导入）时若还报 False，会让人以为向量坏了。
        try:
            n_chunks = c.execute("SELECT COUNT(*) FROM knowledge_chunks").fetchone()[0]
            n_vec = c.execute("SELECT COUNT(*) FROM knowledge_embeddings").fetchone()[0]
            report["embed_ok"] = bool(n_chunks) and n_vec >= n_chunks
            report["embeddings"] = {"rows": n_vec, "chunks": n_chunks}
        except sqlite3.Error:
            pass
        report["elapsed_ms"] = round((time.time() - t0) * 1000, 1)
        report["ok"] = not report["skipped"]
        return report
    finally:
        if own:
            c.close()


def backfill_embeddings(limit: int = 0, conn: Optional[sqlite3.Connection] = None) -> dict:
    """给还没向量的块补算（**失败可重试**靠的就是这一步）。

    为什么要有它：导入时嵌入服务若不可用，正文与关键词索引照常入库，只有向量缺。
    没有回填，一次服务掉线就意味着「这批块永远搜不到语义路」。
    """
    c, own = _conn(conn)
    try:
        ensure_schema(c)
        rows = c.execute(
            "SELECT ch.doc_id, ch.seq, ch.text FROM knowledge_chunks ch"
            " LEFT JOIN knowledge_embeddings e"
            "   ON e.doc_id=ch.doc_id AND e.seq=ch.seq AND e.model=?"
            " WHERE e.doc_id IS NULL" + (" LIMIT ?" if limit else ""),
            ([EMBED_MODEL, int(limit)] if limit else [EMBED_MODEL])).fetchall()
        if not rows:
            return {"ok": True, "missing": 0, "written": 0}
        vectors, err = embed_texts([r[2] for r in rows])
        if vectors is None:
            return {"ok": False, "missing": len(rows), "written": 0, "error": err}
        pairs = [(r[0], r[1], v) for r, v in zip(rows, vectors) if v is not None]
        c.executemany(
            "INSERT OR REPLACE INTO knowledge_embeddings(doc_id, seq, model, dim, vec)"
            " VALUES(?,?,?,?,?)",
            [(d, s, EMBED_MODEL, len(v), _pack(v)) for d, s, v in pairs])
        c.commit()
        return {"ok": True, "missing": len(rows), "written": len(pairs),
                "skipped": len(rows) - len(pairs)}
    finally:
        if own:
            c.close()


def _all_kb_files() -> list:
    kb = _kb_dir()
    out = []
    for root, _dirs, names in os.walk(kb):
        for name in sorted(names):
            out.append(os.path.join(root, name))
    return sorted(out)


def reindex(dry_run: bool = True, embed: Optional[bool] = None,
            conn: Optional[sqlite3.Connection] = None) -> dict:
    """扫整个知识库目录，把**还没入库/内容变了的**文件补进库（增量，不重建）。

    与 `knowledge_reindex`（Whoosh 全量重建）的区别：那个是「索引层重建」，
    这个是「库的增量入库」。两者共用同一套分块规则，所以块数对得上。
    """
    files = _all_kb_files()
    report = import_paths(files, dry_run=dry_run, embed=embed, conn=conn)
    report["mode"] = "reindex"
    report["files_on_disk"] = len(files)
    if not dry_run and (embed if embed is not None else bool(_cfg151().get("embed", True))):
        # 上一轮若因嵌入服务不可用漏了向量，这里补上（失败也不影响入库结果）
        try:
            report["embed_backfill"] = backfill_embeddings(conn=conn)
        except Exception as error:  # noqa: BLE001
            report["embed_backfill"] = {"ok": False, "error": f"{type(error).__name__}: {error}"}
    return report


# ---------------------------------------------------------------- 读

def stats(conn: Optional[sqlite3.Connection] = None) -> dict:
    """知识库现状：库里有多少文件/块/索引行，按类型与项目分布。"""
    c, own = _conn(conn)
    try:
        ensure_schema(c)
        docs = c.execute("SELECT COUNT(*) FROM knowledge_docs").fetchone()[0]
        active = c.execute("SELECT COUNT(*) FROM knowledge_docs WHERE status='active'").fetchone()[0]
        chunks = c.execute("SELECT COUNT(*) FROM knowledge_chunks").fetchone()[0]
        by_kind = dict(c.execute(
            "SELECT kind, COUNT(*) FROM knowledge_docs WHERE status='active' GROUP BY kind").fetchall())
        by_project = dict(c.execute(
            "SELECT project, COUNT(*) FROM knowledge_docs WHERE status='active' GROUP BY project").fetchall())
        by_mime = dict(c.execute(
            "SELECT mime, COUNT(*) FROM knowledge_docs WHERE status='active' GROUP BY mime").fetchall())
        try:
            fts_rows = c.execute("SELECT COUNT(*) FROM knowledge_fts").fetchone()[0]
        except sqlite3.Error as error:
            fts_rows = f"表不可用：{error}"
        try:
            emb = c.execute("SELECT COUNT(*), COUNT(DISTINCT model) FROM knowledge_embeddings").fetchone()
            emb_rows, emb_models = emb[0], emb[1]
            models = [r[0] for r in c.execute(
                "SELECT DISTINCT model FROM knowledge_embeddings").fetchall()]
        except sqlite3.Error:
            emb_rows, models = 0, []
        kb = _kb_dir()
        files = len(_all_kb_files())
        return {
            "ok": True,
            "kb_dir": kb,
            "files_on_disk": files,
            "docs": docs, "docs_active": active,
            "chunks": chunks,
            "fts_rows": fts_rows,
            "embed_rows": emb_rows, "embed_models": models,
            "by_kind": by_kind, "by_project": by_project, "by_mime": by_mime,
            "kind_label": KIND_LABEL,
            "pending": max(0, files - docs),
            "hint": ("files_on_disk 与 docs 不等时，说明有文件还没入库或解析失败："
                     "跑一次 knowledge_rebuild（dry-run 先看数）"),
        }
    finally:
        if own:
            c.close()


def _doc_row_to_item(row) -> dict:
    return {
        "doc_id": row["id"], "title": row["title"], "genre": row["genre"],
        "project": row["project"], "kind": row["kind"], "kind_label": KIND_LABEL.get(row["kind"], row["kind"]),
        "subjects": _safe_json(row["subjects"]),
        "path": row["path"], "source": _abs_path(row["path"]),
        "mime": row["mime"], "size": row["size"], "created_at": row["created_at"],
        "scope": row["scope"], "status": row["status"] or "active",
        "replaced_by": row["replaced_by"],
    }


def _safe_json(text) -> list:
    try:
        v = json.loads(text or "[]")
        return v if isinstance(v, list) else []
    except Exception:  # noqa: BLE001
        return []


def _abs_path(rel_or_abs: str) -> str:
    p = str(rel_or_abs or "")
    if os.path.isabs(p):
        return p
    return os.path.join(_kb_dir(), p.replace("/", os.sep))


def list_docs(limit: int = 50, offset: int = 0, project: str = "", kind: str = "",
              q: str = "", status: str = "active",
              conn: Optional[sqlite3.Connection] = None) -> dict:
    """浏览：文件卡列表（题名 / 类型 / 日期 / 来源 / 大小 / 块数）。"""
    c, own = _conn(conn)
    try:
        ensure_schema(c)
        where, args = [], []
        if status and status != "all":
            where.append("status=?")
            args.append(status)
        if project:
            where.append("project=?")
            args.append(project)
        if kind:
            where.append("kind=?")
            args.append(kind)
        if q:
            where.append("(title LIKE ? OR path LIKE ? OR subjects LIKE ?)")
            args += ["%" + q + "%"] * 3
        w = ("WHERE " + " AND ".join(where)) if where else ""
        total = c.execute(f"SELECT COUNT(*) FROM knowledge_docs {w}", args).fetchone()[0]
        rows = c.execute(
            f"SELECT * FROM knowledge_docs {w} ORDER BY created_at DESC, id LIMIT ? OFFSET ?",
            args + [max(1, int(limit)), max(0, int(offset))]).fetchall()
        items = []
        for row in rows:
            item = _doc_row_to_item(row)
            item["chunks"] = c.execute(
                "SELECT COUNT(*) FROM knowledge_chunks WHERE doc_id=?", (row["id"],)).fetchone()[0]
            items.append(item)
        return {"ok": True, "total": total, "count": len(items),
                "offset": offset, "items": items,
                "filters": {"project": project, "kind": kind, "q": q, "status": status}}
    finally:
        if own:
            c.close()


def get_doc(doc_id: str, seq_from: int = 0, count: int = 3,
            conn: Optional[sqlite3.Connection] = None) -> dict:
    """打开原文：文档元数据 + 连续若干块正文（正文在库里，不走原文件）。"""
    c, own = _conn(conn)
    try:
        ensure_schema(c)
        row = c.execute("SELECT * FROM knowledge_docs WHERE id=?", (doc_id,)).fetchone()
        if not row:
            return {"ok": False, "found": False, "doc_id": doc_id,
                    "message": f"未找到：库里没有 doc_id={doc_id}"}
        item = _doc_row_to_item(row)
        total = c.execute("SELECT COUNT(*) FROM knowledge_chunks WHERE doc_id=?",
                          (doc_id,)).fetchone()[0]
        rows = c.execute(
            "SELECT seq, text, page, char_start, char_end, token_count FROM knowledge_chunks"
            " WHERE doc_id=? AND seq>=? ORDER BY seq LIMIT ?",
            (doc_id, max(0, int(seq_from)), max(1, int(count)))).fetchall()
        item["chunks_total"] = total
        item["chunks"] = [{
            "seq": r["seq"], "text": r["text"], "page": r["page"],
            "char_start": r["char_start"], "char_end": r["char_end"],
            "token_count": r["token_count"],
        } for r in rows]
        item["exists_on_disk"] = os.path.exists(_abs_path(item["path"]))
        return {"ok": True, "found": True, **item}
    finally:
        if own:
            c.close()


# ---------------------------------------------------------------- 检索

def _route(query: str) -> dict:
    """按问题选路（借 ima 的原则：语义 vs 精确关键词按问题选，不硬混）。

    * 带引号 / 全大写编码 / 含数字或 ASCII 标识符 → 偏精确（keyword 权重高）
    * 6 个字以上的自然语言问句 → 偏语义
    * 其余 → 双路
    """
    q = (query or "").strip()
    exact_hits = 0
    if '"' in q or '“' in q or '”' in q:
        exact_hits += 2
    if re.search(r"[A-Za-z0-9_\-\.]{2,}", q):
        exact_hits += 1
    if len(q) <= 4:
        exact_hits += 1
    if exact_hits >= 2:
        return {"mode": "hybrid", "weight": {"fts": 1.0, "vec": 0.35},
                "why": "看起来像精确名/代码片段：关键词优先，语义做补充"}
    if len(q) >= 12 or q.endswith(("？", "?")):
        return {"mode": "hybrid", "weight": {"fts": 0.5, "vec": 1.0},
                "why": "是问句/长句：语义优先，关键词兜底"}
    return {"mode": "hybrid", "weight": {"fts": 1.0, "vec": 1.0},
            "why": "普通查询：语义 + 关键词双路，RRF 融合"}


def _fts_rows(c, query: str, where_doc: str, args: list, limit: int) -> tuple:
    """关键词路：FTS5 trigram。查询太短（<3 字）时退化成 LIKE 扫描。"""
    q = (query or "").strip()
    if not q:
        return [], 0, "empty"
    if len(q) < _FTS_TOKEN_MIN:
        rows = c.execute(
            "SELECT ch.doc_id, ch.seq FROM knowledge_chunks ch"
            " JOIN knowledge_docs d ON d.id=ch.doc_id " + where_doc +
            " AND ch.text LIKE ? LIMIT ?",
            args + ["%" + q + "%", limit]).fetchall()
        return [(r[0], r[1]) for r in rows], len(rows), "like"
    terms = [t for t in re.split(r"\s+", q) if t]
    match = " AND ".join('"' + t.replace('"', '""') + '"' for t in terms)
    try:
        rows = c.execute(
            "SELECT f.doc_id, f.seq FROM knowledge_fts f"
            " JOIN knowledge_docs d ON d.id=f.doc_id " + where_doc +
            " AND knowledge_fts MATCH ? ORDER BY bm25(knowledge_fts) LIMIT ?",
            args + [match, limit]).fetchall()
        # ★ 2026-12-10：多词查询先按 AND（全词齐）求精确，0 命中再按 OR 兜底。
        #   为什么：用户问「主题法 分类法 标目 主题词」时，库里有讲这些概念的章节，
        #   但四种写法不会同时出现在同一块里 → AND 得 0，语义路又过不了重排门槛，
        #   页面就报「未找到」。OR 兜底能把「命中其中几个词」的块捞回来，bm25 自然把
        #   命中词多的排前面；命中来源标成 fts-or，页面/调用方可以说明这次是放宽了。
        if not rows and len(terms) > 1:
            match_or = " OR ".join('"' + t.replace('"', '""') + '"' for t in terms)
            rows = c.execute(
                "SELECT f.doc_id, f.seq FROM knowledge_fts f"
                " JOIN knowledge_docs d ON d.id=f.doc_id " + where_doc +
                " AND knowledge_fts MATCH ? ORDER BY bm25(knowledge_fts) LIMIT ?",
                args + [match_or, limit]).fetchall()
            if rows:
                return [(r[0], r[1]) for r in rows], len(rows), "fts-or"
        return [(r[0], r[1]) for r in rows], len(rows), "fts"
    except sqlite3.Error as error:
        _eprint(f"  [KB151] FTS 检索失败，退化 LIKE: {error}")
        rows = c.execute(
            "SELECT ch.doc_id, ch.seq FROM knowledge_chunks ch"
            " JOIN knowledge_docs d ON d.id=ch.doc_id " + where_doc +
            " AND ch.text LIKE ? LIMIT ?",
            args + ["%" + q + "%", limit]).fetchall()
        return [(r[0], r[1]) for r in rows], len(rows), "like"


def _vec_rows(c, query: str, where_doc: str, args: list, limit: int) -> tuple:
    """语义路：查询向量 vs 库里块向量（全量在内存里算余弦，1300 块约 10ms）。"""
    if c.execute("SELECT COUNT(*) FROM knowledge_embeddings").fetchone()[0] == 0:
        return [], 0, "no-embeddings"
    qv, err = embed_texts([query])
    if err or not qv:
        return [], 0, err or "embed-failed"
    rows = c.execute(
        "SELECT e.doc_id, e.seq, e.vec FROM knowledge_embeddings e"
        " JOIN knowledge_docs d ON d.id=e.doc_id " + where_doc,
        args).fetchall()
    scored = []
    for doc_id, seq, blob in rows:
        scored.append((doc_id, seq, _cosine(qv[0], _unpack(blob))))
    scored.sort(key=lambda x: -x[2])
    return scored[:limit], len(scored), "vector"


def search(query: str, top_k: int = 8, project: str = "", kind: str = "",
           scope: str = "", days: int = 0, path_prefix: str = "",
           snippet: int = 180,
           conn: Optional[sqlite3.Connection] = None) -> dict:
    """知识库检索：语义 + 关键词双路，RRF 融合；**没结果就说「未找到」**。

    Returns: hits 里每条都带 `doc_id / chunk / page / char_start / char_end /
    source / title`，出处可直接跳回原文件与库内块。
    """
    t0 = time.time()
    q = (query or "").strip()
    c, own = _conn(conn)
    try:
        ensure_schema(c)
        stats_now = {
            "docs": c.execute("SELECT COUNT(*) FROM knowledge_docs WHERE status='active'").fetchone()[0],
            "chunks": c.execute("SELECT COUNT(*) FROM knowledge_chunks").fetchone()[0],
        }
        base = {"ok": True, "query": q, "top_k": int(top_k), "hits": [],
                "applied": {"project": project, "kind": kind, "scope": scope,
                            "days": int(days or 0), "path_prefix": path_prefix},
                "library": stats_now}
        if not q:
            return {**base, "found": False, "message": "未找到：查询是空的"}

        where, args = ["WHERE d.status='active'"], []
        if project:
            where.append("d.project=?"); args.append(project)
        if kind:
            where.append("d.kind=?"); args.append(kind)
        if scope:
            where.append("d.scope=?"); args.append(scope)
        if path_prefix:
            where.append("d.path LIKE ?"); args.append(path_prefix + "%")
        if days and int(days) > 0:
            since = (datetime.datetime.now() - datetime.timedelta(days=int(days))).isoformat(timespec="seconds")
            where.append("d.created_at>=?"); args.append(since)
        where_doc = " AND ".join(where)[len("WHERE "):]
        where_doc = "WHERE " + where_doc if where_doc else ""

        pool = max(40, int(top_k) * 6)
        route = _route(q)
        fts_hits, fts_n, fts_how = _fts_rows(c, q, where_doc, list(args), pool)
        vec_hits, vec_n, vec_how = _vec_rows(c, q, where_doc, list(args), pool)

        # ---- RRF 融合（rank 序号起 1；权重来自路由） ----
        w = route["weight"]
        fused = {}
        for rank, key in enumerate(fts_hits, start=1):
            fused.setdefault(key, {"fts": 0, "vec": 0, "fts_rank": rank, "vec_rank": None, "sim": None})
            fused[key]["fts"] = w["fts"] / (RRF_K + rank)
        for rank, (doc_id, seq, sim) in enumerate(vec_hits, start=1):
            key = (doc_id, seq)
            fused.setdefault(key, {"fts": 0, "vec": 0, "fts_rank": None, "vec_rank": rank, "sim": None})
            fused[key]["vec"] = w["vec"] / (RRF_K + rank)
            fused[key]["vec_rank"] = rank
            fused[key]["sim"] = sim
        ordered = sorted(fused.items(), key=lambda kv: -(kv[1]["fts"] + kv[1]["vec"]))

        # ---- 可选重排：把融合后的前 N 条交给 bge-reranker 再排一次 ----
        #   为什么要有这一步：纯语义路对中文长问句会给出"意思接近但不对题"的首位
        #   （实测「docx 重复导入 hash 去重」首位落到一篇英文论文块）。RRF 只看名次，
        #   看不出"这块到底答不答得上"；重排看得出。服务不在就退回 RRF 序，并**说出来**。
        rerank_state = {"used": False, "pool": 0}
        head = ordered[:min(len(ordered), max(8, int(top_k) * 2))]
        if head and _cfg151().get("rerank", True):
            texts = []
            for (doc_id, seq), _info in head:
                row = c.execute(
                    "SELECT text FROM knowledge_chunks WHERE doc_id=? AND seq=?",
                    (doc_id, seq)).fetchone()
                texts.append((row[0] if row else "") or "")
            scores, rerank_err = rerank_scores(q, texts)
            if scores:
                head = [kv for kv, _s in sorted(zip(head, scores), key=lambda p: -p[1])]
                for ((doc_id, seq), info), s in zip(head, sorted(scores, reverse=True)):
                    info["rerank"] = s
                rerank_state = {"used": True, "pool": len(head)}
            else:
                rerank_state = {"used": False, "pool": len(head), "error": rerank_err}
        ordered = head + ordered[len(head):]
        ordered = ordered[:max(1, int(top_k))]

        hits = []
        for (doc_id, seq), info in ordered:
            row = c.execute("SELECT * FROM knowledge_docs WHERE id=?", (doc_id,)).fetchone()
            ch = c.execute(
                "SELECT text, page, char_start, char_end FROM knowledge_chunks"
                " WHERE doc_id=? AND seq=?", (doc_id, seq)).fetchone()
            if not row or not ch:
                continue
            text = ch["text"] or ""
            hit = _doc_row_to_item(row)
            hit.update({
                "chunk": seq,
                "page": ch["page"],
                "char_start": ch["char_start"],
                "char_end": ch["char_end"],
                # 三个分数分开给，不混成一个「看起来很像相关度」的数：
                #   rrf    = 名次融合分（只用来排序）
                #   sim    = 语义余弦（可解释：0.6 以上通常同题）
                #   rerank = 重排器分（有就是最可靠的「答不答得上」）
                "rrf": round(info["fts"] + info["vec"], 6),
                "sim": round(info["sim"], 4) if info.get("sim") is not None else None,
                "rerank": round(info["rerank"], 4) if info.get("rerank") is not None else None,
                "score": round(info["rerank"] if info.get("rerank") is not None
                               else (info["fts"] + info["vec"]), 6),
                "matched_by": ("双路" if (info["fts"] and info["vec"])
                               else ("关键词" if info["fts"] else "语义")),
                "ranks": {"fts": info["fts_rank"], "vec": info["vec_rank"]},
                "snippet": _snippet(text, q, snippet),
            })
            hits.append(hit)

        out = {**base, "hits": hits, "found": bool(hits),
               "counts": {"docs": stats_now["docs"], "chunks": stats_now["chunks"],
                          "fts_matches": fts_n, "vec_matches": vec_n},
               "route": {**route, "fts_how": fts_how, "vec_how": vec_how,
                         "rerank": ("已重排前 %d 条" % rerank_state["pool"]) if rerank_state["used"]
                                   else ("未重排：%s" % rerank_state.get("error", "关着"))},
               "elapsed_ms": round((time.time() - t0) * 1000, 1)}
        # ---- 「算不算找到」：语义路永远有 top-k，所以必须有门槛 ----
        kept, near = [], []
        for hit in hits:
            keyword_hit = hit["ranks"]["fts"] is not None
            if keyword_hit:
                kept.append(hit)
            elif hit["rerank"] is not None:
                (kept if hit["rerank"] >= RERANK_FLOOR else near).append(hit)
            elif hit["sim"] is not None:
                (kept if hit["sim"] >= SIM_FLOOR else near).append(hit)
            else:
                near.append(hit)
        out["hits"] = kept
        out["found"] = bool(kept)
        out["floor"] = {"sim": SIM_FLOOR, "rerank": RERANK_FLOOR,
                        "rule": "关键词命中直接算；只有语义命中时按重排分（无重排则按余弦）过门槛"}
        if not kept and near:
            out["near_miss"] = [{"doc_id": h["doc_id"], "title": h["title"], "chunk": h["chunk"],
                                 "sim": h["sim"], "rerank": h["rerank"]} for h in near[:2]]
        if not out["found"]:
            scope_hint = []
            if project: scope_hint.append(f"项目「{project}」")
            if kind: scope_hint.append(f"类型「{kind}」")
            if days: scope_hint.append(f"最近 {days} 天")
            if path_prefix: scope_hint.append(f"目录「{path_prefix}」")
            rng = ("在" + "、".join(scope_hint) + "范围内") if scope_hint else "在知识库里"
            msg = (f"未找到：{rng}共 {stats_now['chunks']} 块正文里没有匹配。"
                   f"（关键词命中 {fts_n} 块，语义命中 {vec_n} 块）")
            if near:
                top = near[0]
                why = (f"重排分 {top['rerank']}" if top["rerank"] is not None
                       else f"相似度 {top['sim']}")
                msg += f"最接近的一块是「{top['title']}」（{why}），低于门槛，判为不相关。"
            out["message"] = msg
        return out
    finally:
        if own:
            c.close()


# ---------------------------------------------------------------- 重排（可选）

#: 重排器实测限制（2026-12-10 在本机重新量的，与 B4 2026-10 的记录不同）：
#: 单篇 700 字符 OK、1000 字符（771 token）回 500 —— 服务端 physical batch 512 token。
#: 所以**按 640 字符截断**（≈490 token，留余量），并按累计字符分批。
#: 截断只影响「重排打分」，返回给用户的 snippet 仍是原文片段。
_RERANK_DOC_MAX = 640
_RERANK_BATCH_CHARS = 4000
_RERANK_BATCH_SIZE = 8


def _rerank_base() -> str:
    try:
        from services.shared.config.loader import get_config
        cfg = (get_config() or {}).get("retrieval", {}) or {}
        return str(cfg.get("rerank_base") or "http://127.0.0.1:18098").rstrip("/")
    except Exception:  # noqa: BLE001
        return "http://127.0.0.1:18098"


def _rerank_call(query: str, batch: list, base: str, timeout: float) -> tuple:
    """一次 /v1/rerank 请求。返回 `(scores|None, error)`，错误里带服务端说的原因。"""
    try:
        import requests
        resp = requests.post(f"{base}/v1/rerank",
                             json={"model": "bge-reranker", "query": query,
                                   "documents": batch},
                             timeout=timeout)
        if resp.status_code != 200:
            short = (resp.text or "")[:140].replace("\n", " ")
            return None, f"HTTP {resp.status_code} @ {base}：{short}"
        out = [None] * len(batch)
        got = 0
        for item in (resp.json() or {}).get("results") or []:
            idx = item.get("index")
            s = item.get("relevance_score", item.get("score"))
            if isinstance(idx, int) and 0 <= idx < len(batch) and s is not None:
                out[idx] = float(s)
                got += 1
        if got != len(batch):
            return None, "返回条数与输入不符（半重排不采用）"
        return out, None
    except Exception as error:  # noqa: BLE001
        return None, f"{type(error).__name__}: {error}"


def rerank_scores(query: str, docs: list, timeout: float = 15.0) -> tuple:
    """调 llama.cpp `/v1/rerank`，返回 `(scores|None, error)`。**不抛异常**。

    重排是**可选**的：服务没起时退回 RRF 序，并在返回里写清是哪一种 ——
    「没有重排」和「重排过」不能长得一样，那正是当初最难查的那类静默降级。

    失败路径多兜一层：整批 500 时**逐条重试**，还不行就把该条正文减半再试一次。
    实测 500 的原因是服务端 physical batch 只有 512 token（一篇 771 token 的块就爆），
    所以这里送的是「命中处附近的片段」而不是整块，且上限 640 字符。
    """
    docs = [("" if d is None else str(d)) for d in docs]
    if not docs:
        return [], None
    base = _rerank_base()
    slugs = [(_snippet(t, query, _RERANK_DOC_MAX) or t[:120]) for t in docs]
    out = [None] * len(docs)
    batches, buf, blen = [], [], 0
    for i, t in enumerate(slugs):
        if buf and (blen + len(t) > _RERANK_BATCH_CHARS or len(buf) >= _RERANK_BATCH_SIZE):
            batches.append((i - len(buf), buf))
            buf, blen = [], 0
        buf.append(t)
        blen += len(t)
    if buf:
        batches.append((len(docs) - len(buf), buf))

    last_err = None
    for off, batch in batches:
        got, err = _rerank_call(query, batch, base, timeout)
        if got is not None:
            for k, s in enumerate(got):
                out[off + k] = s
            continue
        last_err = err
        for k, slug in enumerate(batch):
            single, err1 = _rerank_call(query, [slug], base, timeout)
            if single is None:
                half = slug[:max(80, len(slug) // 2)]
                single, err2 = _rerank_call(query, [half], base, timeout)
                if single is None:
                    return None, err2 or err1 or err
            out[off + k] = single[0]
    return out, None


def _snippet(text: str, query: str, width: int = 180) -> str:
    """命中处附近的原文片段（不是整块，也不是模型改写）。"""
    body = (text or "").replace("\n", " ").strip()
    if len(body) <= width:
        return body
    pos = body.find((query or "").strip()[:12])
    if pos < 0:
        return body[:width] + "…"
    start = max(0, pos - width // 3)
    return ("…" if start > 0 else "") + body[start:start + width] + "…"
