"""Drives job graphs in background threads, one thread per job at a time, and recovers jobs
after a restart."""
from __future__ import annotations

import logging
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor

from langgraph.types import Command

from .. import db
from ..bus import audit, changed
from . import inbox, jobs
from .graph import GRAPH

log = logging.getLogger("amber.runner")


class Runner:
    def __init__(self) -> None:
        self.pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="job")
        self.lock = threading.Lock()
        self.active: set[str] = set()
        self.rewake: set[str] = set()

    def wake(self, job_id: str) -> None:
        with self.lock:
            if job_id in self.active:
                self.rewake.add(job_id)
                return
            self.active.add(job_id)
        self.pool.submit(self._drive, job_id)

    def busy(self, job_id: str) -> bool:
        return job_id in self.active

    def _drive(self, job_id: str) -> None:
        try:
            while True:
                self._step(job_id)
                with self.lock:
                    j = jobs.get(job_id)
                    terminal = j["status"] in ("COMPLETED", "FAILED", "CANCELLED", "ERROR")
                    if not terminal and (job_id in self.rewake or inbox.pending(job_id)):
                        self.rewake.discard(job_id)
                        continue
                    self.rewake.discard(job_id)
                    self.active.discard(job_id)
                    return
        except Exception as e:  # LLM down, bug, ...: park the job; the checkpoint lets it resume later
            log.error("job %s crashed: %s", job_id, traceback.format_exc())
            jobs.set_status(job_id, "ERROR")
            audit("job_error", f"Job paused after an error: {e}. It will resume from its last checkpoint when resumed.",
                  job_id=job_id, actor="system", details={"trace": traceback.format_exc()[-1500:]})
            with self.lock:
                self.active.discard(job_id)
                self.rewake.discard(job_id)

    def _step(self, job_id: str) -> None:
        config = {"configurable": {"thread_id": job_id}, "recursion_limit": 200}
        snap = GRAPH.get_state(config)
        if not snap.values:
            GRAPH.invoke({"job_id": job_id, "reasons": [], "inbox_ids": [], "cycles": 0}, config)
        elif any(t.interrupts for t in snap.tasks):
            GRAPH.invoke(Command(resume="wake"), config)
        elif snap.next:
            # the process stopped mid-step: continue from the last checkpoint
            GRAPH.invoke(None, config)

    def resume(self, job_id: str) -> None:
        j = jobs.get(job_id)
        if j and j["status"] == "ERROR":
            jobs.set_status(job_id, "RUNNING")
            audit("job_resumed", "Job resumed by PM", job_id=job_id, actor="human")
        self.wake(job_id)

    def recover(self) -> dict:
        """Startup: find unfinished jobs, repair interrupted steps, and resume them."""
        summary = []
        for j in db.q("SELECT * FROM jobs WHERE status NOT IN ('COMPLETED','FAILED','CANCELLED')"):
            jid = j["id"]
            interrupted = db.q("SELECT id,title FROM tasks WHERE job_id=? AND status='RUNNING'", (jid,))
            for t in interrupted:
                db.x("UPDATE tasks SET status='PENDING', error=? WHERE id=?",
                     ("interrupted by restart; re-running (completed actions will not repeat)", t["id"]))
            counts = {r["status"]: r["n"] for r in db.q("SELECT status, COUNT(*) n FROM tasks WHERE job_id=? GROUP BY status", (jid,))}
            done_actions = db.q1("SELECT COUNT(*) n FROM ledger WHERE job_id=? AND status='DONE'", (jid,))["n"]
            half_done = db.q1("SELECT COUNT(*) n FROM ledger WHERE job_id=? AND status='INTENDED'", (jid,))["n"]
            waits = db.q("SELECT from_email, ref FROM waits WHERE job_id=? AND status='OPEN'", (jid,))
            pending_apr = db.q1("SELECT COUNT(*) n FROM approvals WHERE job_id=? AND status='PENDING'", (jid,))["n"]
            item = {"job_id": jid, "title": j["title"], "status_before": j["status"], "tasks": counts,
                    "interrupted_steps": [t["title"] for t in interrupted], "actions_done": done_actions,
                    "actions_to_reconcile": half_done, "waiting_for": [f"{w['ref']} from {w['from_email']}" for w in waits],
                    "pending_approvals": pending_apr}
            summary.append(item)
            audit("job_recovered",
                  f"Recovered after restart: {counts.get('COMPLETED', 0)} steps done, {len(interrupted)} interrupted step(s) to re-run, "
                  f"{done_actions} completed action(s) will not be repeated, {half_done} to reconcile, "
                  f"{len(waits)} open wait(s), {pending_apr} pending approval(s).",
                  job_id=jid, actor="system", details=item)
            if j["status"] != "ERROR":
                self.wake(jid)
        db.kv_set("last_recovery", db.dumps({"at": db.now(), "jobs": summary}))
        changed("jobs")
        return {"jobs": summary}


RUNNER = Runner()
inbox.set_waker(RUNNER.wake)
