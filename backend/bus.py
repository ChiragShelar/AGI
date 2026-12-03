"""Audit log + live event bus.

Every action Amber takes, every specialist call, every human decision and every world event
goes through `audit()`. Entries are persisted first, then pushed to SSE subscribers.
"""
from __future__ import annotations

import asyncio
import threading
from typing import Any

from . import db

_subscribers: set[asyncio.Queue] = set()
_loop: asyncio.AbstractEventLoop | None = None
_lock = threading.Lock()


def bind_loop(loop: asyncio.AbstractEventLoop) -> None:
    global _loop
    _loop = loop


def subscribe() -> asyncio.Queue:
    q: asyncio.Queue = asyncio.Queue(maxsize=1000)
    with _lock:
        _subscribers.add(q)
    return q


def unsubscribe(q: asyncio.Queue) -> None:
    with _lock:
        _subscribers.discard(q)


def publish(message: dict) -> None:
    if _loop is None:
        return
    with _lock:
        subs = list(_subscribers)
    for q in subs:
        try:
            _loop.call_soon_threadsafe(q.put_nowait, message)
        except Exception:  # queue full or loop closed: drop for that subscriber
            pass


def audit(kind: str, message: str, *, job_id: str | None = None, task_id: str | None = None,
          actor: str = "amber", details: Any = None) -> dict:
    from .clock import today  # local import: clock depends on db only

    entry = {
        "ts": db.now(), "sim_date": today(), "job_id": job_id, "task_id": task_id,
        "actor": actor, "kind": kind, "message": message, "details": details,
    }
    entry["id"] = db.x(
        "INSERT INTO audit(ts,sim_date,job_id,task_id,actor,kind,message,details_json) VALUES(?,?,?,?,?,?,?,?)",
        (entry["ts"], entry["sim_date"], job_id, task_id, actor, kind, message, db.dumps(details)),
    )
    publish({"type": "audit", "entry": entry})
    return entry


def changed(what: str, job_id: str | None = None) -> None:
    """Tell the UI to refetch something (job, approvals, clock, context)."""
    publish({"type": "changed", "what": what, "job_id": job_id})
