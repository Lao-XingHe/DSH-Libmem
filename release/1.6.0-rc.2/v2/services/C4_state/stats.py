# -*- coding: utf-8 -*-
"""C4_state · 状态层只读统计（1.6 面板「状态」页的数据源）。

为什么单独一份
--------------
`memory_now` 回答「现在是什么」，是**逐条**查询；面板只要四个**总账数字**。
把四数收在这里，桥的 `GET /state` 与面板的 `/libmem/status.state` 共用同一份
口径 —— 界面上不会出现两套算法、两个数。

四数口径（与 `1.6/state/build_state_v2.py` 落库时一致；这里**只数行，不重算状态**）：
  claims   = fact_state_v2 行数
  verified = verified = 1
  conflict = status = 'conflicted'
  stale    = is_stale = 1

只读纪律
--------
  * SQLite 一律 `mode=ro` 打开（URI），并 `PRAGMA query_only=ON`；不建表、不写、不改。
  * 库路径由 `paths.state_db_path()` 推导；解析到生产 `v2\\data` 会直接抛错（护栏）。
  * 库不存在 / 读不动 → 四个数返回 None + `error`，**不抛给调用方**（面板要空态）。
  * `as_of` 是状态层的知识截止日（`query_state_v2.SNAPSHOT`，2026-12-10），
    与 `memory_now` 的 as_of 同义；`enabled` 是开关 `LIBMEM_STATE_LAYER` 的生效值
    —— 读数本身**不依赖**该开关（快照只读，开关只管 `memory_now` 工具面）。
"""
from __future__ import annotations

import os
import sqlite3

try:                                      # 作为包导入（桥：services.C4_state）
    from . import paths  # noqa: E402
except ImportError:                       # 直接跑脚本/单测
    import paths  # noqa: E402

#: 状态层工具开关（与 `libmem_tools.state_layer_enabled` 同一规则）。
STATE_LAYER_ENV = "LIBMEM_STATE_LAYER"

#: 四个数的 SQL：一次扫描，避免同一个库开四次。
_SQL = """
SELECT COUNT(*),
       COALESCE(SUM(CASE WHEN verified = 1 THEN 1 ELSE 0 END), 0),
       COALESCE(SUM(CASE WHEN status = 'conflicted' THEN 1 ELSE 0 END), 0),
       COALESCE(SUM(CASE WHEN is_stale = 1 THEN 1 ELSE 0 END), 0)
  FROM fact_state_v2
"""


def state_layer_enabled() -> bool:
    """状态层开关：`LIBMEM_STATE_LAYER=1/true/on/yes` 开；其它/未设置=关。"""
    env = str(os.environ.get(STATE_LAYER_ENV, "")).strip().lower()
    return env in ("1", "true", "on", "yes")


def _as_of() -> str | None:
    try:
        from .query_state_v2 import SNAPSHOT
        return SNAPSHOT.isoformat()
    except Exception:                     # noqa: BLE001 - 拿不到截止日不影响四个数
        return None


def _empty(db=None, error=None) -> dict:
    return {
        "claims": None,
        "verified": None,
        "conflict": None,
        "stale": None,
        "enabled": state_layer_enabled(),
        "db": db,
        "as_of": _as_of(),
        "source": "fact_state_v2",
        "readOnly": True,
        "error": error,
    }


def _ro_uri(path: str) -> str:
    """`mode=ro` 的 SQLite URI。Windows 反斜杠要换成 `/` 才被识别成 URI 路径。"""
    return "file:" + path.replace("\\", "/") + "?mode=ro"


def read_state_stats(db_path: str | None = None) -> dict:
    """读 `state2.db` 的四个总账数字（只读）。

    Args:
        db_path: 显式指定库（诊断/测试用）；不传 = 从 1.6 数据根推导。

    Returns:
        `{claims, verified, conflict, stale, enabled, db, as_of, source, readOnly}`
        读不到库时四个数为 None 并带 `error`。
    """
    try:
        path = db_path or paths.state_db_path()
    except Exception as exc:              # noqa: BLE001 - 路径护栏抛错 → 空态
        return _empty(None, f"{type(exc).__name__}: {exc}")

    out = _empty(path)
    if not os.path.isfile(path):
        out["error"] = "NotFound: %s" % path
        return out

    con = None
    try:
        con = sqlite3.connect(_ro_uri(path), uri=True, timeout=2.0)
        con.execute("PRAGMA query_only = ON")
        row = con.execute(_SQL).fetchone()
        out["claims"], out["verified"], out["conflict"], out["stale"] = (
            int(row[0]), int(row[1]), int(row[2]), int(row[3]))
    except Exception as exc:              # noqa: BLE001 - 面板要空态，不要 500
        out["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:             # noqa: BLE001
                pass
    return out
