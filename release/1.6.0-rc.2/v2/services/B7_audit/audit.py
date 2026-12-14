"""B7 审计与数据主权

规格：《书房 OS 迁入 dsh · 执行任务清单 P1-5》
integrity_hash = sha256(header_snapshot || payload_ref)
覆盖 search / write / drilldown / export / delete 全动作
API：审计查询 / 导出 / 单条删除

与 B3 共用同一个 SQLite（audit_log + frames 表在同一份 header.db 里）。
"""
import uuid, json, datetime, os, sys
from typing import Optional


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _integrity_hash(header_snapshot: str, payload_ref: str) -> str:
    """P1-5 规定：sha256(header_snapshot + payload_ref)"""
    import hashlib
    raw = (header_snapshot or "") + "|" + (payload_ref or "")
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# 审计动作白名单。2026-12-04（WP2 · 三项交付书 §2.2）新增 `repeat_tell`：
# 重复交代检测事件（纯规则，零 LLM）落审计，供产品度量回算/计数。**只加不改**：
# 原有 5 个动作与 `log()` / hash 语义逐字未动；非白名单动作本来就只跳过不报错。
ACTIONS = {"search", "write", "drilldown", "export", "delete", "repeat_tell"}


# ---------- actor 来源解析（P0-4，2026-12-13）----------
#
# 背景：1.6 之前 4 个落盘点全部硬编码 `actor="agent"`，于是 audit_log 里
# `human` / `eval` 一条都没有，人问与脚本跑无法区分（见 `1.6/out/P0-actor日志.md`）。
# 这里只解决**进程级来源**，优先级：
#
#     显式参数（如 system） > 环境变量 LIBMEM_ACTOR > "agent"
#
# 合法 env 值只认 human / agent / eval；非法值一律回落 `agent`，且**不静默**：
#   ① stderr 打一行告警（每个非法值只打一次）；
#   ② 该条记录的 header_snapshot 里钉一个 `actor_invalid: <原始值>`，
#      事后可用 SQL 反查（存量行不带这个键，历史数据零改动）。
# 存量 40570 行**一行不动**：本段只影响新写入。
ACTOR_ENV = "LIBMEM_ACTOR"
LEGAL_ENV_ACTORS = ("human", "agent", "eval")
_WARNED_ACTOR_VALUES: set = set()


def resolve_env_actor() -> tuple:
    """读 env → (落库 actor, 被拒的原始值)。

    缺省（未设置/空串）= ("agent", "")；合法值 = (值, "")；
    非法值 = ("agent", 原始值) —— 原始值供调用方写进快照留痕。
    """
    raw = os.environ.get(ACTOR_ENV)
    if raw is None or not str(raw).strip():
        return "agent", ""
    value = str(raw).strip().lower()
    if value in LEGAL_ENV_ACTORS:
        return value, ""
    if raw not in _WARNED_ACTOR_VALUES:
        _WARNED_ACTOR_VALUES.add(raw)
        print(f"[B7] {ACTOR_ENV}={raw!r} 非法（只认 human/agent/eval），"
              f"本进程回落 agent", file=sys.stderr)
    return "agent", str(raw)


def resolve_actor(actor: Optional[str] = None) -> tuple:
    """统一 actor 解析 → (落库值, 被拒的原始值)。

    显式参数（含 `system` 这类既有值）原样保留，语义不变；
    只有未显式给出时才读 env —— 4 个落盘点删掉硬编码后都走这里。
    """
    if actor is not None and str(actor).strip():
        return str(actor).strip(), ""
    return resolve_env_actor()


class AuditLogger:
    """审计日志落盘 + 数据主权 API。

    全动作覆盖：search / write / drilldown / export / delete。
    """

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path  # None = 使用 B3 默认路径
        self._trace_stack = []  # 可选：嵌套 trace

    def _get_conn(self):
        from services.B3_header_engine import get_conn
        return get_conn(self.db_path)

    def push_trace(self, trace_id: str):
        self._trace_stack.append(trace_id)

    def pop_trace(self) -> Optional[str]:
        return self._trace_stack.pop() if self._trace_stack else None

    # ---------- 核心落盘 ----------

    def log(
        self,
        action: str,
        header_snapshot: dict,
        payload_ref: str,
        request_id: str = "",
        session_id: str = "",
        actor: Optional[str] = None,
        trace_id: str = "",
        decided_by: str = "user",
        conn=None,
    ) -> str:
        """写一条审计记录。返回 trace_id。

        `actor`：**不传**时才读环境变量 LIBMEM_ACTOR（human/agent/eval，缺省 agent），
        解析规则见 `resolve_actor()`；显式传入（如 `"system"`）保持原样，语义不变。
        非法 env 值回落 agent，并在本条 `header_snapshot["actor_invalid"]` 留痕。

        `conn`：由调用方给出时复用**这条**连接且不关闭它 —— 一次检索要写
        `search` + `write(heat)` 两条记录，原先各开一次连接（每次含 3 条 PRAGMA），
        而 B4 的升温写库也要连接。2026-10-28 起这三笔副作用共用一条连接。

        刻意**不做**"丢给后台线程"的异步化：审计是证据链，丢了就等于没发生，
        而 B6 的"重试不重复升温"正是靠它和升温同 trace 落盘来证明的。
        省时间靠减少连接往返，不靠放弃落盘。
        """
        if action not in ACTIONS:
            # 非标准动作也允许（扩展），但记个 warning
            pass

        if not trace_id:
            trace_id = self._trace_stack[-1] if self._trace_stack else uuid.uuid4().hex[:16]

        actor, actor_rejected = resolve_actor(actor)
        snapshot = header_snapshot
        if actor_rejected:
            # 非法 env 回落 agent：原始值钉进本条快照，事后可 SQL 反查（存量行不受影响）
            snapshot = dict(header_snapshot or {})
            snapshot.setdefault("actor_invalid", actor_rejected)
        hs_json = json.dumps(snapshot, ensure_ascii=False, default=str)
        ihash = _integrity_hash(hs_json, payload_ref)

        sql = """INSERT OR REPLACE INTO audit_log
                 (trace_id, request_id, session_id, ts, actor, action,
                  header_snapshot, payload_ref, decided_by, integrity_hash)
                 VALUES (?,?,?,?,?,?,?,?,?,?)"""
        row = (
            trace_id, request_id, session_id, _now_iso(), actor, action,
            hs_json, payload_ref, decided_by, ihash,
        )
        conn_ = conn if conn is not None else self._get_conn()
        try:
            conn_.execute(sql, row)
        finally:
            if conn is None:
                conn_.close()
        return trace_id

    # ---------- 便捷方法（全动作覆盖） ----------

    def log_search(self, header_snapshot: dict, memory_ids: list,
                   request_id: str = "", **kw) -> str:
        return self.log("search", header_snapshot,
                        json.dumps(memory_ids, ensure_ascii=False),
                        request_id=request_id, **kw)

    def log_write(self, header_snapshot: dict, memory_ids: list,
                  request_id: str = "", **kw) -> str:
        return self.log("write", header_snapshot,
                        json.dumps(memory_ids, ensure_ascii=False),
                        request_id=request_id, **kw)

    def log_drilldown(self, header_snapshot: dict, memory_id: str,
                      request_id: str = "", **kw) -> str:
        return self.log("drilldown", header_snapshot,
                        memory_id, request_id=request_id, **kw)

    def log_export(self, header_snapshot: dict, path: str,
                   request_id: str = "", **kw) -> str:
        return self.log("export", header_snapshot, path,
                        request_id=request_id, **kw)

    def log_delete(self, header_snapshot: dict, memory_id: str,
                   request_id: str = "", **kw) -> str:
        return self.log("delete", header_snapshot, memory_id,
                        request_id=request_id, **kw)

    # ---------- 审计查询 ----------

    def query(
        self,
        trace_id: str = "",
        action: str = "",
        actor: str = "",
        session_id: str = "",
        limit: int = 100,
    ) -> list[dict]:
        where = []
        params: list = []
        if trace_id:
            where.append("trace_id LIKE ?")
            params.append(f"%{trace_id}%")
        if action:
            where.append("action = ?")
            params.append(action)
        if actor:
            where.append("actor = ?")
            params.append(actor)
        if session_id:
            where.append("session_id = ?")
            params.append(session_id)

        sql = "SELECT * FROM audit_log"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY ts DESC LIMIT ?"
        params.append(limit)

        conn = self._get_conn()
        try:
            rows = conn.execute(sql, params).fetchall()
        finally:
            conn.close()
        return [dict(r) for r in rows]

    # ---------- 数据主权 API ----------

    def export_all(self, output_path: Optional[str] = None) -> str:
        """全量导出（含表头 JSONL）。

        Returns: 导出文件路径（output_path 或临时路径）
        """
        conn = self._get_conn()
        try:
            rows = conn.execute(
                "SELECT * FROM memories ORDER BY updated_at DESC"
            ).fetchall()
        finally:
            conn.close()

        path = output_path or os.path.join(
            os.path.dirname(self.db_path) if self.db_path else "data/index",
            f"export_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.jsonl"
        )
        with open(path, "w", encoding="utf-8") as f:
            for r in rows:
                d = dict(r)
                f.write(json.dumps(d, ensure_ascii=False) + "\n")

        self.log_export({"total": len(rows)}, path)
        return path

    def delete_entry(self, memory_id: str) -> bool:
        """单条删除（数据主权操作）。会写 audit_log(action=delete)。"""
        conn = self._get_conn()
        try:
            row = conn.execute(
                "SELECT * FROM memories WHERE memory_id = ?",
                (memory_id,)
            ).fetchone()
            if not row:
                return False

            # 先写审计（保留删除动作证据链）
            hs = json.dumps(dict(row), ensure_ascii=False, default=str)
            self.log_delete({"action": "delete_entry_pre",
                             "memory_id": memory_id},
                            memory_id)

            conn.execute("DELETE FROM memories WHERE memory_id = ?",
                         (memory_id,))
        finally:
            conn.close()
        return True

    # ---------- hash 校验 ----------

    def verify_integrity(self, trace_id: str) -> tuple[bool, str]:
        """复算 hash 校验完整性。

        一条 trace 可能有多个动作（search + write …），**逐条校验**，
        全部通过才算通过 —— 只查第一行会漏掉被篡改的那条。
        """
        conn = self._get_conn()
        try:
            rows = conn.execute(
                "SELECT * FROM audit_log WHERE trace_id = ? ORDER BY action",
                (trace_id,)
            ).fetchall()
        finally:
            conn.close()
        if not rows:
            return (False, "trace_id 不存在")

        broken = []
        for row in rows:
            recomputed = _integrity_hash(row["header_snapshot"], row["payload_ref"])
            if recomputed != row["integrity_hash"]:
                broken.append(row["action"])
        if broken:
            return (False, f"hash 不匹配的动作：{', '.join(broken)}")
        return (True, f"完整性校验通过（{len(rows)} 条动作：{', '.join(r['action'] for r in rows)}）")


# ---------- 模块级便捷函数 ----------

_default_logger = AuditLogger()


def get_recent_logs(limit: int = 20) -> list:
    """最近审计日志（便捷函数）。"""
    return _default_logger.query(limit=limit)


def verify_integrity(memory_id_or_trace_id: str) -> dict:
    """校验完整性。输入可以是 audit_log.trace_id 或 memory_id。

    Returns: {"ok": bool, "message": str, "mode": "memory"|"audit"|"unknown"}

    关于 memories 分支：`memories` 表**没有** integrity_hash 列
    （schema.sql 只在 audit_log 上定义了它），所以逐条记忆的完整性校验
    **当前无法进行**。原先这里直接 `SELECT integrity_hash FROM memories`，
    任何一次调用都会抛 `no such column: integrity_hash` —— 是段必崩的死代码。
    现在改为返回明确的限制说明，而不是崩掉。
    """
    from services.B3_header_engine import get_conn
    conn = get_conn()
    try:
        # 先看这个 id 是不是一条记忆
        row = conn.execute(
            "SELECT memory_id FROM memories WHERE memory_id = ?",
            (memory_id_or_trace_id,)
        ).fetchone()

        # 再试 audit_log（一条 trace 可能有多条动作，逐条校验）
        rows2 = conn.execute(
            "SELECT trace_id, action, integrity_hash, header_snapshot, payload_ref "
            "FROM audit_log WHERE trace_id = ? ORDER BY action",
            (memory_id_or_trace_id,)
        ).fetchall()
        if rows2:
            broken = [r["action"] for r in rows2
                      if _integrity_hash(r["header_snapshot"], r["payload_ref"]) != r["integrity_hash"]]
            ok = not broken
            return {
                "ok": ok,
                "message": (f"审计完整性通过（{len(rows2)} 条动作）" if ok
                            else f"hash 不匹配的动作：{', '.join(broken)}"),
                "mode": "audit",
                "trace_id": rows2[0]["trace_id"],
                "actions": [r["action"] for r in rows2],
            }

        # 是记忆，但记忆层没有可校验的 hash
        if row:
            return {
                "ok": False,
                "message": ("memories 表没有 integrity_hash 列，无法逐条校验记忆完整性；"
                            "请用审计 trace_id 校验（B7 的 hash 只覆盖 audit_log）"),
                "mode": "memory",
                "memory_id": row["memory_id"],
            }

        return {"ok": False, "message": "未找到该 ID 的记录", "mode": "unknown"}
    finally:
        conn.close()
