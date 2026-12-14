"""LibMem HTTP 桥 —— 给 DSH 插件 `dsh-libmem` 用的进程内接口面。

为什么需要它
------------
`mcp_server.py` 的 `--mcp-stdio` 是**管道**协议：dsh 起一个 Python 子进程，
父子之间用 stdin/stdout 传 JSON-RPC。这在 dsh 的**受限沙箱**下走不通 ——
沙箱禁止以管道方式 spawn 子进程（`EPERM`，只有 `inherit`/`ignore` 允许），
所以 `dsh-cold-memory-watcher/lib/vault.js` 才被迫把 B1 的落盘格式在 Node 里
重写了一遍。

HTTP 不受这条限制：插件用 `stdio: 'ignore'`（再加两个**文件描述符**收日志）
起本服务，然后走 127.0.0.1 的 HTTP 调工具。于是：

  * 工具面不必再抄一份 Python 实现（单一真源见 `libmem_tools.py`）；
  * 一个 Python 进程常驻，bge 相关缓存不会每次调用重建；
  * 插件能看到服务日志（文件描述符），不用再猜子进程为什么没起来。

为什么用标准库 `http.server` 而不是 FastAPI
-------------------------------------------
**实测**（2026-10-10，本机 Python 3.12.9）：这套环境里 fastapi 与 starlette
版本不匹配，`FastAPI(...)` 直接抛

    TypeError: Router.__init__() got an unexpected keyword argument 'on_startup'

也就是说 `mcp_server.py` 的 FastAPI（:8766）模式**本来就起不来**。桥只要有
三个路由、不想要任何依赖，标准库足够，而且顺带躲开了这颗版本地雷。

接口面（**四个**，故意不铺开）
---------------------------------
    GET  /health          探活：版本 / pid / 解析出的数据路径 / 工具数 / poller 状态
    GET  /tools           工具名单（自检与文档用）
    GET  /state           状态层四数（claims/verified/conflict/stale，只读快照；
                          1.6 面板「状态」页用；**不进** /tools，工具数仍为 38）
    POST /tool            {"name": "<工具名>", "args": {...}} → {"ok": true, "result": ...}
                          （撤注册名的 6 个旧名也走这里，由下方兼容垫片翻译；
                            它们**不进** /tools 名单，工具数仍为 38）

工具实现全部来自 `libmem_tools.py`，本文件只做转发与错误翻译。

启动
----
    python -m services.C2_mcp_server.libmem_bridge --host 127.0.0.1 --port 8768
    python -m services.C2_mcp_server.libmem_bridge --no-poller   # 并行验证期用
"""
import argparse
import json
import os
import signal
import sys
import threading
import time
import traceback
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# 与 mcp_server.py 一致的 path 推导
_HERE = os.path.dirname(os.path.abspath(__file__))
_SERVICES = os.path.dirname(_HERE)
_V2 = os.path.dirname(_SERVICES)
for _p in (_V2, _SERVICES):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from services.C2_mcp_server.libmem_tools import (  # noqa: E402
    SERVICE_VERSION,
    TOOLS,
    adoption_capture_enabled,
    call_tool,
    citations_backfill as _citations_backfill_impl,
    state_layer_status,
)

SERVICE_NAME = "libmem"

#: 进程启动时刻与 poller 状态，`/health` 报出去（诊断用）。
_STARTED_AT = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
_POLLER_STATE = {"state": "unknown", "detail": ""}

#: 工具调用的互斥量。
#:
#: 为什么要有：B3 的 SQLite 写（heat/count、审计）与向量缓存不是为多写并发的
#: 场景写的，而 HTTP 桥天然会并发（模型一轮里并发调多个工具）。这里把工具调用
#: **串行化** —— 检索 ~500ms 的量级，串行的代价远小于一处分叉写入的排查成本。
_TOOL_LOCK = threading.Lock()


def _log(message: str) -> None:
    """所有诊断走 stderr：stdout 留给启动横幅。"""
    sys.stderr.write(f"[libmem-bridge] {message}\n")
    sys.stderr.flush()


# 日志编码钉死 UTF-8。
#
# 为什么必须显式钉：Windows 上 Python 的 stderr 在被重定向到文件时用的是
# **本地编码**（本机 cp936）。插件把 stdout/stderr 都指向同一个日志文件，
# 混着 cp936 的中文会让日志在 UTF-8 阅读器里变成乱码 —— 而这份日志正是
# 「服务为什么没起来」的唯一线索。PYTHONIOENCODING 也设了，双保险。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # 不是 TextIOWrapper（被别的宿主接管）时就算了
        pass


def _resolved_paths() -> dict:
    """把生效的数据路径报出来。

    存在的理由和 `knowledge_stats` 一样：路径解析错了**不会报错**，只会
    「什么都搜不到」。冷记忆监听那边踩过一整类这种坑（vault 解析成 null
    却照常运行），所以让 /health 直接把生效值打出来。
    """
    try:
        from services.shared.config import loader
        base = loader.get_base_dir()
        return {
            "baseDir": base,
            "configPath": os.path.join(base, "config.yaml"),
            "dataRoot": loader.get_data_path("data_root"),
            "coldVault": loader.get_data_path("cold_vault"),
            "warmDir": loader.get_data_path("warm_dir"),
            "indexDir": loader.get_data_path("index_dir"),
        }
    except Exception as exc:  # 路径解析失败不该让服务不可用，但必须被看见
        return {"error": f"{type(exc).__name__}: {exc}"}


# ---------------------------------------------------------------------------
# session_id 覆盖率（v1.4.3）
# ---------------------------------------------------------------------------
#
# 为什么放在 /health，而不是加一个定时任务：漏带 session_id 是**写入侧**的缺陷，
# 定期任务只能事后重跑掩盖它，不能让人看见。这里只做**只读计数**，让"漏了多少"
# 一眼可见；修数据是人的决定，不是后台任务偷偷做的事（也符合"不新增定时任务"）。
#
# 30 秒缓存：/health 是插件启动时的就绪探针（每 400ms 轮询一次），不能每次都打 SQL。
_SESSION_COVERAGE_TTL = 30.0
_SESSION_COVERAGE = {"at": 0.0, "payload": None}

_SESSION_COVERAGE_SQL = (
    "SELECT count(*) AS total,"
    " sum(CASE WHEN session_id IS NULL OR session_id='' THEN 1 ELSE 0 END) AS empty"
    " FROM memories"
)


def _session_id_coverage() -> dict:
    """回 `session_id` 的空值覆盖情况（v1.4.3 的"漏了能看见"入口）。

    Returns:
        ``{total, empty, recent7, recent7Empty, ratio, cached}``；
        口径：`recent7` 按记忆自己的日期列 `source_date` 取最近 7 天
        （不是按写入时刻 —— 补录/重提炼会让"写入时刻"失真）。
        读库失败时返回 ``{"error": ...}``，**绝不让 /health 因此不可用**。
    """
    now = time.time()
    if _SESSION_COVERAGE["payload"] is not None and now - _SESSION_COVERAGE["at"] < _SESSION_COVERAGE_TTL:
        cached = dict(_SESSION_COVERAGE["payload"])
        cached["cached"] = True
        return cached

    out: dict = {"total": None, "empty": None, "recent7": None, "recent7Empty": None,
                 "ratio": None, "cached": False}
    try:
        from services.B3_header_engine import get_conn
        conn = get_conn()
        try:
            all_row = conn.execute(_SESSION_COVERAGE_SQL).fetchone()
            recent_row = conn.execute(
                _SESSION_COVERAGE_SQL + " WHERE source_date >= date('now','-7 day')"
            ).fetchone()
        finally:
            conn.close()
        total = int(all_row["total"] or 0)
        empty = int(all_row["empty"] or 0)
        recent7 = int(recent_row["total"] or 0)
        recent7_empty = int(recent_row["empty"] or 0)
        out.update(
            total=total,
            empty=empty,
            recent7=recent7,
            recent7Empty=recent7_empty,
            # 有值的比例（空值口径下这个数掉了就是写入侧在漏）
            ratio=(round((total - empty) / total, 4) if total else None),
        )
    except Exception as exc:                # noqa: BLE001 - 覆盖率查不到不该让服务不可用
        out["error"] = f"{type(exc).__name__}: {exc}"
    _SESSION_COVERAGE["at"] = now
    _SESSION_COVERAGE["payload"] = out
    return out


def _warn_missing_session_ids() -> None:
    """启动时一次**极轻**检查（v1.4.3）：近 24h 新增里有没有缺 session_id 的。

    纪律（写死的）：
      * 不做全量扫描（6k 行也会扫，但这不是它存在的理由 —— 全量是人的活）；
      * **不自动改库**：只打一条日志 / 落进 /health，修不修由人决定；
      * 失败不阻塞启动。
    """
    try:
        from services.B3_header_engine import get_conn
        conn = get_conn()
        try:
            row = conn.execute(
                "SELECT count(*) AS total,"
                " sum(CASE WHEN session_id IS NULL OR session_id='' THEN 1 ELSE 0 END) AS empty"
                " FROM memories"
                " WHERE replace(created_at, 'T', ' ') >= datetime('now','localtime','-1 day')"
            ).fetchone()
        finally:
            conn.close()
        total = int(row["total"] or 0)
        empty = int(row["empty"] or 0)
        if empty:
            _log(
                f"⚠️ session_id 告警：近 24h 新增 {total} 条中有 {empty} 条缺 session_id "
                f"（只告警，不自动改库；写入侧应已带 id，见 v1.4.3）"
            )
        else:
            _log(f"session_id 自检：近 24h 新增 {total} 条，缺 id 0 条")
    except Exception as exc:                # noqa: BLE001 - 自检不许拖垮启动
        _log(f"session_id 自检跳过（{type(exc).__name__}: {exc}）")


def _health() -> dict:
    return {
        "status": "ok",
        "service": SERVICE_NAME,
        "version": SERVICE_VERSION,
        "pid": os.getpid(),
        "python": sys.executable,
        "cwd": os.getcwd(),
        # ★ 1.6 隔离标记（W1b）：模块实际所在代码根。生产 8768 报 `...\dsh-libmem\v2`，
        #   1.6 必须报 `...\dsh-libmem\1.6\code\v2`。boot.ps1/check.ps1 用它复核
        #   「进程真的从 1.6 代码树导入」，光靠 cwd 不够（cwd 可以被改）。
        "codeTree": _V2,
        "startedAt": _STARTED_AT,
        "tools": sorted(TOOLS),
        "toolCount": len(TOOLS),
        # ★ W6（2026-12-10）：采纳采集开关的生效值（只读 env，不碰库）。
        #   开关默认关；关时三处 hook 零 DB 访问，`adoption_events` 保持 0 行。
        "adoptionCapture": adoption_capture_enabled(),
        # ★ 1.6 状态层（2026-12-11）：只读工具 `memory_now` 的开关生效值。
        #   默认关；关时工具回 {"mode":"disabled"} 且不解析路径、不开 state2.db。
        #   开时把生效的库路径也报出来（路径错了不该只表现为"什么都查不到"）。
        "stateLayer": state_layer_status(),
        "poller": dict(_POLLER_STATE),
        "paths": _resolved_paths(),
        # ★ v1.4.3：空值可见 —— 缺 session_id 的条数 / 最近 7 天新增里缺多少。
        "sessionIdCoverage": _session_id_coverage(),
    }


def _state_stats() -> dict:
    """状态层四个总账数字（1.6 面板「状态」页用，**只读**）。

    为什么不是工具：工具面 38 是验收硬条件（`check.ps1` 会数 `/tools`），而这是
    给界面看的总账，不是给模型调的能力。放在 GET /state 上，工具面一个都不多。

    失败不抛：库不在 / 读不动时，四数回 None + error，面板显示空态，
    `/health` 与其余接口照常（一个统计面不允许把诊断面拖挂）。
    """
    try:
        from services.C4_state import stats as state_stats
        return state_stats.read_state_stats()
    except Exception as exc:                # noqa: BLE001 - 统计面不许抛
        return {
            "claims": None, "verified": None, "conflict": None, "stale": None,
            "enabled": False, "db": None, "as_of": None,
            "source": "fact_state_v2", "readOnly": True,
            "error": f"{type(exc).__name__}: {exc}",
        }


def _tools() -> dict:
    return {
        "service": SERVICE_NAME,
        "version": SERVICE_VERSION,
        "tools": [
            {
                "name": name,
                "doc": (fn.__doc__ or "").strip().splitlines()[0] if fn.__doc__ else "",
            }
            for name, fn in sorted(TOOLS.items())
        ],
    }


# ---------------------------------------------------------------------------
# 模型服务真探活（GET /health/models）
# ---------------------------------------------------------------------------
#
# ★ 2026-10-10 移植自 `LibMem-AML` 踩过的 B1 坑：
#   「/health 报 embed_reachable=True 而实际不可用 —— 只探了端口，没真调」。
#   一个 200 的健康检查掩盖了一场 0 分的灾难。
#
# 为什么这条在本插件里更要紧：`phase2_rank` 的 fail-open 护栏（同日移植）生效后，
# 嵌入服务挂掉**不再表现为「查不到」**，而是「查到了但全是噪声」—— 从工具的响应
# 上比空结果更难分辨。所以探活必须真调一次。
#
# 为什么单独开一个端点而不是塞进 /health：`/health` 是插件启动时的就绪探针
# （每 400ms 轮询一次），不能让它每次都去等两个模型服务的往返。诊断时才付这个钱。
_MODEL_PROBE_TTL = 30.0
_MODEL_PROBE = {"at": 0.0, "payload": None}


def _post_json(url: str, payload: dict, timeout: float = 2.0):
    """POST 一个 JSON 并解析响应；返回 (毫秒, body)。stdlib，不引依赖。"""
    import urllib.request
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    started = time.perf_counter()
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = json.loads(response.read().decode("utf-8", "replace"))
    return int((time.perf_counter() - started) * 1000), body


def _probe_models() -> dict:
    """真调一次嵌入与重排，回报各自可用性与往返耗时（30 秒内复用上次结果）。"""
    now = time.time()
    if _MODEL_PROBE["payload"] is not None and now - _MODEL_PROBE["at"] < _MODEL_PROBE_TTL:
        cached = dict(_MODEL_PROBE["payload"])
        cached["cached"] = True
        return cached

    try:
        from services.shared.config import loader
        cfg = (loader.get_config() or {}).get("retrieval", {}) or {}
    except Exception:                       # noqa: BLE001 - 读不到配置就用默认地址
        cfg = {}

    embed_base = str(cfg.get("embed_llama_base") or "http://127.0.0.1:18099").rstrip("/")
    rerank_base = str(cfg.get("rerank_base") or "http://127.0.0.1:18098").rstrip("/")
    out = {"cached": False, "ttlSec": _MODEL_PROBE_TTL}

    # 嵌入：真算一条 1 个字符的向量（够证明"能算"，又不给服务添负担）
    try:
        ms, body = _post_json(f"{embed_base}/v1/embeddings",
                              {"model": str(cfg.get("embed_model") or "bge-m3"),
                               "input": ["探活"]})
        vec = ((body.get("data") or [{}])[0] or {}).get("embedding") or []
        out["embed"] = {"ok": bool(vec), "ms": ms, "dim": len(vec), "base": embed_base}
    except Exception as exc:                # noqa: BLE001
        out["embed"] = {"ok": False, "ms": None, "base": embed_base,
                        "error": f"{type(exc).__name__}: {exc}"}

    # 重排：真算一条 query/文档对的分数
    try:
        ms, body = _post_json(f"{rerank_base}/v1/rerank",
                              {"model": str(cfg.get("rerank_model") or "bge-reranker-v2-m3"),
                               "query": "探活", "documents": ["探活"]})
        results = body.get("results") or []
        out["rerank"] = {"ok": bool(results), "ms": ms, "base": rerank_base}
    except Exception as exc:                # noqa: BLE001
        out["rerank"] = {"ok": False, "ms": None, "base": rerank_base,
                         "error": f"{type(exc).__name__}: {exc}"}

    # 两边都挂 = 检索会退化成"全是噪声"（护栏兜住不返回空，但分数不可信）
    out["degraded"] = not (out["embed"]["ok"] and out["rerank"]["ok"])
    _MODEL_PROBE["at"] = now
    _MODEL_PROBE["payload"] = out
    return out


# ---------------------------------------------------------------------------
# /tool 旧名兼容垫片（2026-12-13，工具面 41 → 38 之后）
# ---------------------------------------------------------------------------
#
# 背景：1.6 把 6 个名字从**注册表**撤了（38 是验收硬条件，check.ps1 会判
# `/tools` 名单与 `/health.toolCount`）。但生产宿主 `lib/{tools,panel,recall}.js`
# 仍按旧名调 `POST /tool` —— 直接切 1.6 桥就有 6 个 404。
#
# 取舍：**只在 HTTP 边界做兼容，不把旧名注册回 `TOOLS`**。
#   * 旧名不进注册表 ⇒ `/tools` 与 `/health.toolCount` 仍是 38（减法不破）；
#   * `/tool` 收到旧名 ⇒ 翻译成「新工具 + 新参数」，仍走同一条
#     `call_tool` / 错误码 / `_TOOL_LOCK` 路径（不做第二套实现）。
#
# 映射（旧名 → 新实现）：
#   memory_timeline      → memory_search(recent_days=days, top_k=limit, depth=L1)
#   memory_search_simple → memory_search(depth=L1)，结果再摊回旧的裸 list 形状
#   citations_backfill   → 保留的等价实现（默认 dry_run，只报数；无新工具可并）
#   knowledge_stats      → knowledge_docs(action="stats")
#   knowledge_read       → knowledge_docs(action="get", path=..., max_chars=...)
#   knowledge_reindex    → knowledge_rebuild(scope="index", dry_run=False)
#
# 回滚：删掉本段与 `_run_tool` 里的三处引用（或在 `/tool` 入口前短路）。
_LEGACY_UNLIMITED_DAYS = 36500     # 旧 memory_timeline 里 days<=0 = 不限
_LEGACY_DIRECT = {
    # 没有对应的新注册名，只有保留下来的等价实现。
    "citations_backfill": _citations_backfill_impl,
}


def _int_arg(value, default: int) -> int:
    """旧名参数宽松解析：旧调用方可能传字符串/None，解析不了就用默认值。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _translate_legacy(name, args):
    """旧工具名 + 旧参数 → (新工具名, 新参数)。

    只翻译**名字与参数键**，不复制业务逻辑 —— 业务仍由新工具实现。
    不是旧名返回 ``None``；未知/非法参数留给新工具的签名与校验去报 400。
    """
    if name == "memory_timeline":
        days = _int_arg(args.get("days"), 7)
        limit = _int_arg(args.get("limit"), 20)
        return "memory_search", {
            # 旧语义 days<=0 = 不限；memory_search 只在 recent_days>0 时切
            # 时间管道，所以用一个大窗口表达「不限」，而不是落回相关性检索。
            "recent_days": days if days > 0 else _LEGACY_UNLIMITED_DAYS,
            "top_k": limit if limit > 0 else 20,
            "depth": "L1",
            "query": "",
        }
    if name == "memory_search_simple":
        return "memory_search", {
            "query": args.get("query") or "",
            "top_k": _int_arg(args.get("top_k"), 20),
            "depth": "L1",
            "apply_heat": bool(args.get("apply_heat", True)),
        }
    if name == "knowledge_stats":
        return "knowledge_docs", {"action": "stats"}
    if name == "knowledge_read":
        return "knowledge_docs", {
            "action": "get",
            "path": args.get("path") or "",
            "max_chars": _int_arg(args.get("max_chars"), 3000),
        }
    if name == "knowledge_reindex":
        # 旧 knowledge_reindex 只有「真重建」一种行为（没有 dry_run 参数）。
        return "knowledge_rebuild", {"scope": "index", "dry_run": False}
    return None


def _legacy_simple_items(result):
    """把 memory_search 的 MAP 条目摊回旧 memory_search_simple 的裸 list 形状。

    旧接口（撤名之前）返回 list，memory_id/summary/score/sim/task_type/
    layer/heat 都在**顶层**；不摊平也不算错，但按旧键取值的调用方会静默拿到
    undefined。垫片的意义就是不让这种静默差异发生。
    """
    if not isinstance(result, dict):
        return result
    out = []
    for item in result.get("items") or []:
        if not isinstance(item, dict):
            continue
        header = item.get("header") or {}
        out.append({
            "memory_id": item.get("memory_id"),
            "summary": item.get("summary", ""),
            "score": header.get("score", 0),
            # MAP 的 confidence 就是相似度（_sim，钳到 [0,1]），与旧 sim 同义。
            "sim": item.get("confidence", 0),
            "task_type": header.get("task_type"),
            "layer": header.get("layer"),
            "heat": header.get("heat", 0),
        })
    return out


def _run_tool(name, args):
    """返回 `(http_status, payload)`。

    错误码分工是刻意的：未知工具 404、参数不对 400、工具自己炸了 500。
    混成一个码会让插件侧没法区分「我调错了」和「后端坏了」。
    """
    if not isinstance(name, str) or not name:
        return 400, {"ok": False, "error": "缺少 name", "errorType": "BadRequest"}

    # ★ 2026-12-13：旧名兼容（见上方「/tool 旧名兼容垫片」）。
    #   翻译发生在这里而不是注册表 —— 旧名永远不会出现在 /tools 名单里。
    legacy_name = name
    direct = _LEGACY_DIRECT.get(name)
    translated = _translate_legacy(name, args if isinstance(args, dict) else {})
    if translated is not None:
        name, args = translated
    elif direct is not None:
        args = args if isinstance(args, dict) else {}
    label = name if legacy_name == name else f"{legacy_name}(旧名)→{name}"

    if name not in TOOLS and direct is None:
        return 404, {
            "ok": False,
            "error": f"未知工具 {legacy_name!r}；可用：{', '.join(sorted(TOOLS))}",
            "errorType": "UnknownTool",
        }

    started = time.perf_counter()
    try:
        with _TOOL_LOCK:
            result = direct(args) if direct is not None else call_tool(name, args)
    except TypeError as exc:
        _log(f"{label} 参数错误: {exc}")
        return 400, {"ok": False, "error": str(exc), "errorType": "TypeError"}
    except ValueError as exc:
        # ★ W6：工具层的**取值校验**（如采纳信号不在四种里）是调用方问题，不是后端故障。
        _log(f"{label} 参数取值错误: {exc}")
        return 400, {"ok": False, "error": str(exc), "errorType": "ValueError"}
    except Exception as exc:
        _log(f"{label} 失败: {type(exc).__name__}: {exc}")
        _log(traceback.format_exc())
        return 500, {"ok": False, "error": str(exc), "errorType": type(exc).__name__}

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    _log(f"{label} ok {elapsed_ms}ms")
    # ★ 2026-12-13：旧名 memory_search_simple 撤名之前返回裸 list；新
    #   memory_search 返回 MAP 结构。先摊回旧形状，再走下面的统一包装 ——
    #   调用方拿到的仍是 {"ok":true,"result":{"ok":true,"items":[...],"count":N}}。
    if legacy_name == "memory_search_simple":
        result = _legacy_simple_items(result)
    # ★ 2026-11-04【P0-1】**工具返回形状统一**。
    #   毛病：`knowledge_search` 返回裸 list，`memory_search` 返回 {ok, items}。
    #   调用方按统一姿势写 `(r or {}).get("items")` 就会炸 —— 实测评测里
    #   B4 六题全崩在这（'list' object has no attribute 'get'），还被误判成
    #   "插件取不到路径"。
    #   现在：**列表一律包成 {"ok": true, "items": [...]}**，同时保留 `list`
    #   字段给老调用方（两者都能用）。
    if isinstance(result, list):
        result = {"ok": True, "items": result, "count": len(result)}
    return 200, {"ok": True, "result": result, "elapsedMs": elapsed_ms}


class _Handler(BaseHTTPRequestHandler):
    server_version = "libmem-bridge"
    protocol_version = "HTTP/1.1"

    # 默认日志会往 stderr 打每一行请求 —— 我们已经有自己的业务日志，关掉。
    def log_message(self, fmt, *args):  # noqa: A003
        return

    def _send(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            # 调用方在读回响应前就撤了（超时/被取消）。不是故障，别往日志里塞 traceback。
            pass

    def do_GET(self):  # noqa: N802
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        if path in ("/", "/health"):
            self._send(200, _health())
        elif path == "/health/models":
            self._send(200, _probe_models())
        elif path == "/state":
            # ★ 1.6（2026-12-14）：状态层四数（claims/verified/conflict/stale），只读。
            #   面板 buildStatus 取它拼成 /libmem/status 的 `state` 对象。
            self._send(200, _state_stats())
        elif path == "/tools":
            self._send(200, _tools())
        else:
            self._send(404, {"ok": False, "error": f"未知路径 {path}",
                             "errorType": "NotFound"})

    def do_POST(self):  # noqa: N802
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        if path != "/tool":
            self._send(404, {"ok": False, "error": f"未知路径 {path}",
                             "errorType": "NotFound"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            payload = json.loads(raw.decode("utf-8")) if raw else {}
            if not isinstance(payload, dict):
                raise ValueError("请求体必须是 JSON 对象")
        except Exception as exc:
            self._send(400, {"ok": False, "error": f"请求体解析失败: {exc}",
                             "errorType": type(exc).__name__})
            return

        status, result = _run_tool(payload.get("name"), payload.get("args") or {})
        self._send(status, result)


class _Server(ThreadingHTTPServer):
    """线程池 HTTP 服务，只把**真**故障写进日志。

    为什么必须有这个子类：`protocol_version = "HTTP/1.1"` 意味着连接会被复用，而客户端
    （Node 的 fetch/undici 连接池 —— 也就是本插件自己的探活）会关掉空闲连接。服务端线程
    此时正阻塞在读下一行请求（`raw_requestline = self.rfile.readline(...)`），于是收到
    RST 并抛出 `ConnectionResetError`，`socketserver` 默认把它连同整段 traceback 打到
    stderr —— 实测一天攒了 7 处。

    这份日志是排障时的**唯一门面**（"服务为什么没起来""检索为什么失败"都从这儿看），
    堆满无害 traceback 会让真故障沉底。所以：连接类异常一律忽略，其余照常打印。
    """

    daemon_threads = True

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        _log(f"请求处理失败（{client_address}）: {type(exc).__name__}: {exc}")
        super().handle_error(request, client_address)


def _ensure_schema() -> None:
    """启动时把库结构对齐到 schema.sql（幂等）。失败不阻塞启动。"""
    try:
        from services.B3_header_engine import ensure_schema
        report = ensure_schema()
        if report.get("skipped_columns"):
            _log(f"⚠️ schema 有列无法自动补：{report['skipped_columns']}")
    except Exception as exc:
        _log(f"schema 对齐失败（不影响启动）: {exc}")


def _ensure_adoption_schema() -> None:
    """启动时建 `adoption_events`（additive，不删不改旧表）。

    ★ W6（2026-12-10）：失败**只打日志**，不影响记忆主链路。表建在同一个
    header.db（与 memories 同库），由 `paths.index_dir` 解析。
    """
    try:
        from services.C3_adoption import store as adoption_store
        from services.shared.config import loader
        db_path = os.path.join(loader.get_data_path("index_dir", "./data/index"),
                               "header.db")
        adoption_store.ensure_schema(db_path)
        _log(f"采纳事件表就绪（adoption_capture="
             f"{'on' if adoption_capture_enabled() else 'off'}）: {db_path}")
    except Exception as exc:                # noqa: BLE001 - 旁路模块不许拖垮启动
        _log(f"采纳事件表初始化失败（不影响启动）: {type(exc).__name__}: {exc}")


def _start_poller() -> None:
    """起冷库轮询（B1 → B2 温提炼）。

    ★ 这一步以前是 `--mcp-stdio` 模式独有的副作用。摘掉 MCP 之后如果忘了搬，
    冷库会照常增长而**温提炼永远不再触发** —— 而且不报错，只是搜不到新记忆。
    """
    try:
        from mcp_tools.system import start_cold_vault_poller
        start_cold_vault_poller()
        _POLLER_STATE.update(state="started", detail="cold vault poller 已启动")
        _log("冷库轮询已启动")
    except Exception as exc:
        _POLLER_STATE.update(state="failed", detail=f"{type(exc).__name__}: {exc}")
        _log(f"⚠️ 冷库轮询启动失败（不影响服务）: {exc}")


def main() -> None:
    parser = argparse.ArgumentParser(description="LibMem HTTP 桥（DSH 插件 dsh-libmem 用）")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8768)
    parser.add_argument("--no-poller", action="store_true",
                        help="不起冷库轮询（并行验证期用，避免与另一个进程重复提炼）")
    args = parser.parse_args()

    _log(f"LibMem 桥启动中 -> {args.host}:{args.port} ({SERVICE_VERSION})")
    # ★ 1.6 隔离标记（W1b）：启动横幅直接打出代码根与 BASE_DIR，
    #   日志里就能分辨这次进程是从 1.6\code\v2 起的，还是掉回了 v2。
    _log(f"代码树={_V2}；SHUFANG_DATA_DIR={os.environ.get('SHUFANG_DATA_DIR', '未设置')}")
    _ensure_schema()
    # ★ W6（2026-12-10）：采纳事件表（additive；失败只打日志，不影响记忆主链路）
    _ensure_adoption_schema()
    # ★ v1.4.3：启动时一次极轻的 session_id 自检（只告警，不自动改库、不全量扫描）。
    _warn_missing_session_ids()
    if args.no_poller:
        _POLLER_STATE.update(state="skipped", detail="--no-poller")
        _log("冷库轮询按参数跳过")
    else:
        _start_poller()

    server = _Server((args.host, args.port), _Handler)

    # 收到终止信号时干净退出：插件的 ctx.effect 会 kill 子进程，走的是
    # taskkill/terminate；没有这段的话端口要等 TIME_WAIT 之外还可能留孤儿。
    def _stop(signum, _frame):
        _log(f"收到信号 {signum}，退出")
        threading.Thread(target=server.shutdown, daemon=True).start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _stop)
        except (ValueError, OSError):
            pass

    _log(f"就绪：{len(TOOLS)} 个工具；cwd={os.getcwd()}；pid={os.getpid()}")
    try:
        server.serve_forever()
    finally:
        server.server_close()
        _log("已停止")


if __name__ == "__main__":
    main()
