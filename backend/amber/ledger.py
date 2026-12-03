"""Idempotent action ledger.

Every external action (email, tracker edit, purchase order) runs through `run()` under a
deterministic idempotency key:

    INTENDED -> (perform action) -> DONE

If the process dies between performing the action and writing DONE, the next attempt finds
INTENDED and *reconciles* with the external system (is the email in the outbox? is the PO in
the register?) instead of blindly doing it again. This is how "never send two emails to the
same vendor" survives crashes.
"""
from __future__ import annotations

import os
from typing import Any, Callable

from .. import db
from ..bus import audit


def get(key: str) -> dict | None:
    return db.q1("SELECT * FROM ledger WHERE idem_key=?", (key,))


def run(key: str, *, job_id: str, tool: str, payload_hash: str, perform: Callable[[], Any],
        reconcile: Callable[[str], Any] | None = None) -> tuple[Any, bool]:
    """Returns (result, executed_now). executed_now=False means a duplicate was prevented."""
    row = get(key)
    if row and row["status"] == "DONE":
        audit("duplicate_prevented", f"{tool} already done under key {key}; not repeated", job_id=job_id,
              actor="system", details={"idem_key": key})
        return db.loads(row["result_json"]), False
    if row and row["status"] == "INTENDED":
        found = reconcile(key) if reconcile else None
        if found:
            db.x("UPDATE ledger SET status='DONE', result_json=?, updated_at=? WHERE idem_key=?",
                 (db.dumps(found), db.now(), key))
            audit("reconciled", f"{tool}: found completed in external system after interruption; not repeated",
                  job_id=job_id, actor="system", details={"idem_key": key, "found": found})
            return found, False
        audit("retrying_action", f"{tool}: interrupted before completion and not found externally; performing now",
              job_id=job_id, actor="system", details={"idem_key": key})
    else:
        db.x("INSERT INTO ledger(idem_key,job_id,tool,payload_hash,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
             (key, job_id, tool, payload_hash, "INTENDED", db.now(), db.now()))

    result = perform()

    # Demo hook: simulate the process dying after the side effect but before it is recorded.
    if db.kv_get("crash_mode") == "after_next_action":
        db.kv_set("crash_mode", "")
        audit("crash", f"Simulated crash right after performing {tool} (before recording it)", job_id=job_id,
              actor="system")
        os._exit(3)

    db.x("UPDATE ledger SET status='DONE', result_json=?, updated_at=? WHERE idem_key=?",
         (db.dumps(result), db.now(), key))
    return result, True
