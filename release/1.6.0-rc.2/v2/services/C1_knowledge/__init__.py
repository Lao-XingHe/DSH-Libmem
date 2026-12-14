"""C1 知识库（架构书 §5.10）。

1.5.1 分两层，各自独立可回退：

| 层 | 模块 | 作用 |
|---|---|---|
| 索引层（1.4 起） | `kb_indexer` | Whoosh 全文索引 / 检索 / 读文件 / 清单 |
| 库层（1.5.1 新） | `kb151` | 原文入库（docs/chunks）+ FTS5/向量索引层 + 双路检索 |
"""
from .kb_indexer import (
    # 建索引
    scan_knowledge_base, reindex_knowledge,
    # 检索
    search_knowledge_index, related_memories_for,
    # 读文件
    read_any_file, read_kb_file_content,
    # 清单与现状
    list_kb_files, list_kb_tree, knowledge_stats,
    docs_in_index, reader_availability,
    TEXT_EXTS, DOC_EXTS, DEFAULT_MAX_CHARS,
)
from .kb151 import (
    # ★ 1.5.1：原文入库 + 索引层
    ensure_schema as kb151_ensure_schema,
    stats as kb151_stats,
    list_docs as kb151_list_docs,
    get_doc as kb151_get_doc,
    import_paths as kb151_import,
    reindex as kb151_reindex,
    search as kb151_search,
    SUPPORTED_EXTS as KB151_EXTS,
)

__all__ = [
    "scan_knowledge_base", "reindex_knowledge",
    "search_knowledge_index", "related_memories_for",
    "read_any_file", "read_kb_file_content",
    "list_kb_files", "list_kb_tree", "knowledge_stats",
    "docs_in_index", "reader_availability",
    "TEXT_EXTS", "DOC_EXTS", "DEFAULT_MAX_CHARS",
    # 1.5.1
    "kb151_ensure_schema", "kb151_stats", "kb151_list_docs", "kb151_get_doc",
    "kb151_import", "kb151_reindex", "kb151_search", "KB151_EXTS",
]
