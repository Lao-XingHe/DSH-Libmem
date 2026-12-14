-- 采纳边事件表（1.6 W6；生产未执行）
-- 设计见 1.6/design/采纳边.md：L0 曝光 0.1 / L1 隐式采纳 1.0 / L2 显式确认 3.0 / L3 否决 -3.0
CREATE TABLE IF NOT EXISTS adoption_events (
  event_id   TEXT PRIMARY KEY,           -- md5(memory_id|session|signal|day[|event_key])，同天同信号去重
  memory_id  TEXT NOT NULL,
  session_id TEXT,
  turn_id    TEXT,
  signal     TEXT NOT NULL,              -- exposure | implicit | explicit | reject
  weight     REAL NOT NULL,
  evidence   TEXT,                       -- 引文/工具名/用户原话片段（≤200 字）
  source     TEXT NOT NULL,              -- feedback_tool | drilldown | memory_search | confirm_regex | reject_regex | audit_* | manual
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_adoption_memory  ON adoption_events(memory_id, created_at);
CREATE INDEX IF NOT EXISTS idx_adoption_session ON adoption_events(session_id, created_at);
CREATE INDEX IF NOT EXISTS idx_adoption_signal  ON adoption_events(signal, created_at);
