"""Per-job durable inbox. Anything that should wake a job (approval decisions, vendor replies,
wait timeouts, new documents, messages from the PM) is written here first, then the job is
woken. Nothing is lost if the process dies in between."""
from __future__ import annotations

from typing import Callable

from .. import db

_waker: Callable[[str], None] | None = None


def set_waker(fn: Callable[[str], None]) -> None:
    global _waker
    _waker = fn


def push(job_id: str, event: dict, wake: bool = True) -> None:
    db.x("INSERT INTO inbox(job_id,event_json,created_at) VALUES(?,?,?)", (job_id, db.dumps(event), db.now()))
    if wake and _waker:
        _waker(job_id)


def push_wake(job_id: str) -> None:
    if _waker:
        _waker(job_id)


def pending(job_id: str) -> list[dict]:
    return [{"id": r["id"], **db.loads(r["event_json"], {})}
            for r in db.q("SELECT * FROM inbox WHERE job_id=? AND processed=0 ORDER BY id", (job_id,))]


def mark_processed(ids: list[int]) -> None:
    for i in ids:
        db.x("UPDATE inbox SET processed=1 WHERE id=?", (i,))
