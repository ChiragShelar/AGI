"""SQLite persistence: the source of truth for jobs, tasks, approvals, the action ledger,
audit log, waits, the job inboxes and the simulated world (mail, events, faults)."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from typing import Any

from .config import DB_PATH

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY, instruction TEXT, title TEXT, status TEXT, goal_json TEXT,
  report_md TEXT, replans INTEGER DEFAULT 0, created_sim TEXT, created_at REAL, updated_at REAL);
CREATE TABLE IF NOT EXISTS tasks (
  id TEXT PRIMARY KEY, job_id TEXT, seq INTEGER, title TEXT, description TEXT,
  tools_json TEXT, deps_json TEXT, status TEXT, output_json TEXT, error TEXT,
  attempts INTEGER DEFAULT 0, origin TEXT, created_at REAL, updated_at REAL);
CREATE TABLE IF NOT EXISTS approvals (
  id TEXT PRIMARY KEY, job_id TEXT, task_id TEXT, kind TEXT, tool TEXT, idem_key TEXT,
  payload_json TEXT, payload_hash TEXT, reason TEXT, evidence_json TEXT, status TEXT,
  decision_note TEXT, decided_at REAL, result_json TEXT, created_sim TEXT, created_at REAL);
CREATE TABLE IF NOT EXISTS ledger (
  idem_key TEXT PRIMARY KEY, job_id TEXT, tool TEXT, payload_hash TEXT, status TEXT,
  result_json TEXT, created_at REAL, updated_at REAL);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, sim_date TEXT, job_id TEXT, task_id TEXT,
  actor TEXT, kind TEXT, message TEXT, details_json TEXT);
CREATE TABLE IF NOT EXISTS waits (
  id TEXT PRIMARY KEY, job_id TEXT, task_id TEXT, from_email TEXT, ref TEXT, reason TEXT,
  deadline_sim TEXT, status TEXT, result_json TEXT, created_at REAL);
CREATE TABLE IF NOT EXISTS watches (
  id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT, token TEXT, reason TEXT, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS inbox (
  id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT, event_json TEXT, processed INTEGER DEFAULT 0, created_at REAL);
CREATE TABLE IF NOT EXISTS world_events (
  id TEXT PRIMARY KEY, sim_date TEXT, type TEXT, title TEXT, payload_json TEXT, source TEXT,
  routed_json TEXT, created_at REAL);
CREATE TABLE IF NOT EXISTS mail (
  id TEXT PRIMARY KEY, folder TEXT, date TEXT, sender TEXT, recipient TEXT, subject TEXT,
  body TEXT, job_id TEXT, idem_key TEXT);
CREATE TABLE IF NOT EXISTS specialist_calls (
  id TEXT PRIMARY KEY, job_id TEXT, task_id TEXT, agent TEXT, mode TEXT, inputs_json TEXT,
  output_json TEXT, created_at REAL);
CREATE TABLE IF NOT EXISTS conflicts (
  id TEXT PRIMARY KEY, job_id TEXT, subject TEXT, aspect TEXT, positions_json TEXT, status TEXT,
  resolution TEXT, created_at REAL, updated_at REAL);
CREATE TABLE IF NOT EXISTS tracker_changes (
  id TEXT PRIMARY KEY, job_id TEXT, register TEXT, record_id TEXT, field TEXT, old_value TEXT,
  new_value TEXT, approval_id TEXT, sim_date TEXT, created_at REAL);
CREATE TABLE IF NOT EXISTS faults (tool TEXT PRIMARY KEY, remaining INTEGER);
CREATE TABLE IF NOT EXISTS llm_cache (hash TEXT PRIMARY KEY, response_json TEXT, created_at REAL);
CREATE INDEX IF NOT EXISTS ix_tasks_job ON tasks(job_id);
CREATE INDEX IF NOT EXISTS ix_audit_job ON audit(job_id);
CREATE INDEX IF NOT EXISTS ix_inbox_job ON inbox(job_id, processed);
"""

_local = threading.local()
_write_lock = threading.RLock()


def conn() -> sqlite3.Connection:
    c = getattr(_local, "conn", None)
    if c is None:
        c = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA busy_timeout=30000")
        _local.conn = c
    return c


def init() -> None:
    with _write_lock:
        conn().executescript(SCHEMA)
        conn().commit()


def q(sql: str, args: tuple | list = ()) -> list[dict]:
    return [dict(r) for r in conn().execute(sql, args).fetchall()]


def q1(sql: str, args: tuple | list = ()) -> dict | None:
    r = conn().execute(sql, args).fetchone()
    return dict(r) if r else None


def x(sql: str, args: tuple | list = ()) -> int:
    with _write_lock:
        cur = conn().execute(sql, args)
        conn().commit()
        return cur.lastrowid or 0


def now() -> float:
    return time.time()


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8].upper()}"


def dumps(v: Any) -> str:
    return json.dumps(v, default=str)


def loads(s: str | None, default: Any = None) -> Any:
    if not s:
        return default
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        return default


def kv_get(key: str, default: str | None = None) -> str | None:
    r = q1("SELECT value FROM kv WHERE key=?", (key,))
    return r["value"] if r else default


def kv_set(key: str, value: str) -> None:
    x("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
