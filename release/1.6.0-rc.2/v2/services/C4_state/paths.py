# -*- coding: utf-8 -*-
"""C4_state 的数据路径推导（1.6 状态层专用）。

为什么要有这个文件
------------------
1.6 状态层的原始实现放在 `dsh-libmem/1.6/state/`，里面用
`os.path.join(HERE, "..", "data", "work", "state2.db")` 靠**文件位置**找库。
搬进代码树（`1.6/code/v2/services/C4_state/`）之后那条相对路径就不成立了 ——
所以这里把"库在哪"收成一个函数，**从数据根推导**，不用任何 `1.6/state` 绝对路径：

    数据根（loader 的 `paths.data_root`，即 `SHUFANG_DATA_DIR\\data`）
      -> <数据根>\\work\\state2.db

优先级（先到先得，**只读**）：
    1. 环境变量 `LIBMEM_STATE_DB`（测试/诊断用，显式指定一个库）
    2. loader 解析出的数据根（桥里 `SHUFANG_DATA_DIR = ...\\dsh-libmem\\1.6`）
    3. 兜底：本文件上溯三层 = `1.6\\`，再拼 `data\\work\\state2.db`

安全护栏：解析结果若落在**生产** `dsh-libmem/v2/data` 底下，直接抛错拒绝 ——
1.6 只允许读 1.6 自己的数据根（这条和 boot.ps1 的数据根断言同一意图）。
"""
from __future__ import annotations

import os

#: 显式指定状态层库（可选）。不设置时走 loader 的数据根推导。
ENV_DB = "LIBMEM_STATE_DB"

_HERE = os.path.dirname(os.path.abspath(__file__))            # ...\code\v2\services\C4_state
_SERVICES = os.path.dirname(_HERE)                            # ...\code\v2\services
_V2 = os.path.dirname(_SERVICES)                              # ...\code\v2
_BASE16 = os.path.dirname(os.path.dirname(_V2))               # ...\1.6
_LIB_ROOT = os.path.dirname(_BASE16)                          # ...\dsh-libmem

#: 生产数据根（**只读，禁止**）。用来拦"1.6 读到了生产状态库"这类事故。
PROD_DATA = os.path.join(_LIB_ROOT, "v2", "data")


def _norm(path: str) -> str:
    return os.path.abspath(os.path.normpath(path))


def _is_prod(path: str) -> bool:
    p = _norm(path).lower()
    return p == _norm(PROD_DATA).lower() or p.startswith(_norm(PROD_DATA).lower() + os.sep)


def data_root() -> str:
    """当前生效的数据根（loader 口径优先，失败才用 1.6 兜底）。"""
    try:
        from services.shared.config import loader
        root = loader.get_data_path("data_root", "./data")
        if root:
            return _norm(root)
    except Exception:                    # noqa: BLE001 - 读不到配置不该让工具不可用
        pass
    return _norm(os.path.join(_BASE16, "data"))


def _candidates():
    """按优先级产出 (来源, 库路径)。"""
    env = (os.environ.get(ENV_DB) or "").strip()
    if env:
        yield "env", _norm(env)
    yield "loader", os.path.join(data_root(), "work", "state2.db")
    yield "fallback", os.path.join(_BASE16, "data", "work", "state2.db")


def state_db_path() -> str:
    """状态层库（`state2.db`）的绝对路径；只读使用，绝不写入。

    Raises:
        ValueError: 解析结果落在生产 `v2\\data` 底下（拒绝启动式失败，不静默读生产）。
    """
    first = None
    for _src, cand in _candidates():
        if _is_prod(cand):
            raise ValueError(
                "拒绝：状态层库解析到生产 v2\\data（%s）—— 1.6 只允许读 1.6\\data" % cand)
        if first is None:
            first = cand
        if os.path.isfile(cand):
            return cand
    return first or os.path.join(_BASE16, "data", "work", "state2.db")


def state_db_exists() -> bool:
    """库文件在不在（探测用；**不打开**、不建库）。"""
    try:
        return os.path.isfile(state_db_path())
    except Exception:                    # noqa: BLE001
        return False
