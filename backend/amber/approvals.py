"""Approval gate, enforced by the backend regardless of what the model asks for.

Rules:
- Every `approval` tool call becomes an approval request; nothing runs until a person approves.
- The approved payload is hashed. If Amber later proposes the same action (same idempotency
  key) with a different payload, it needs approval again.
- An action that already ran is never re-proposed: the ledger answers "already done".
- A person can approve as is, approve an edited payload, or reject with a note. A note is
  passed back to Amber as an instruction and triggers a replan.
- `decision` approvals are questions for the person (missing data, an unresolved specialist
  disagreement); the answer goes back to the job.
"""
from __future__ import annotations

import hashlib
import json

from .. import db
from ..bus import audit, changed
from . import inbox, ledger


def _hash(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()[:16]


def get(approval_id: str) -> dict | None:
    a = db.q1("SELECT * FROM approvals WHERE id=?", (approval_id,))
    return _hydrate(a) if a else None


def _hydrate(a: dict) -> dict:
    a["payload"] = db.loads(a.pop("payload_json"), {})
    a["evidence"] = db.loads(a.pop("evidence_json"), [])
    a["result"] = db.loads(a.pop("result_json"), None)
    return a


def list_for(job_id: str | None = None, status: str | None = None) -> list[dict]:
    sql, args = "SELECT * FROM approvals WHERE 1=1", []
    if job_id:
        sql += " AND job_id=?"
        args.append(job_id)
    if status:
        sql += " AND status=?"
        args.append(status)
    return [_hydrate(a) for a in db.q(sql + " ORDER BY created_at", args)]


def _create(job_id: str, task_id: str | None, kind: str, tool: str | None, key: str, payload: dict,
            reason: str, evidence: list, summary: str) -> dict:
    from ..clock import today
    aid = db.new_id("APR")
    db.x("""INSERT INTO approvals(id,job_id,task_id,kind,tool,idem_key,payload_json,payload_hash,reason,evidence_json,
            status,created_sim,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
         (aid, job_id, task_id, kind, tool, key, db.dumps(payload), _hash(payload), reason, db.dumps(evidence),
          "PENDING", today(), db.now()))
    audit("approval_requested", f"Approval needed: {summary}", job_id=job_id, task_id=task_id,
          details={"approval_id": aid, "kind": kind, "tool": tool, "reason": reason})
    changed("approvals", job_id)
    return {"status": "PENDING_APPROVAL", "approval_id": aid,
            "note": "Queued for a person to approve. The system will perform it exactly as approved; do not call it again."}


def request(t, args: dict, ctx) -> dict:
    """Called by the registry for permission='approval' tools."""
    payload = {k: v for k, v in args.items() if k not in ("reason", "evidence")}
    reason = str(args.get("reason") or "")
    evidence = args.get("evidence") or []
    if isinstance(evidence, str):
        evidence = [evidence]
    key = t.idem(payload, ctx)
    h = _hash(payload)
    summary = t.preview(payload) if t.preview else f"{t.name} {payload}"

    done = ledger.get(key)
    if done and done["status"] == "DONE":
        audit("duplicate_prevented", f"Already done earlier, not repeating: {summary}", job_id=ctx.job_id,
              task_id=ctx.task_id, actor="system", details={"idem_key": key})
        return {"status": "ALREADY_DONE", "result": db.loads(done["result_json"]),
                "note": "This exact action was already performed. Do not repeat it."}

    prev = db.q1("SELECT * FROM approvals WHERE idem_key=? AND status NOT IN ('SUPERSEDED') ORDER BY created_at DESC",
                 (key,))
    if prev:
        same = prev["payload_hash"] == h
        st = prev["status"]
        if st == "PENDING" and same:
            return {"status": "PENDING_APPROVAL", "approval_id": prev["id"], "note": "Already awaiting approval."}
        if st in ("APPROVED", "EXECUTED") and same:
            return {"status": st, "approval_id": prev["id"], "result": db.loads(prev["result_json"])}
        if st == "REJECTED" and same:
            return {"status": "REJECTED", "approval_id": prev["id"], "note": prev["decision_note"] or "Rejected by the PM."}
        if st == "PENDING" and not same:
            db.x("UPDATE approvals SET status='SUPERSEDED' WHERE id=?", (prev["id"],))
            audit("approval_superseded", f"Amber revised a pending request ({prev['id']}); the new version replaces it",
                  job_id=ctx.job_id, task_id=ctx.task_id, actor="system")
        if st == "APPROVED" and not same:
            db.x("UPDATE approvals SET status='SUPERSEDED' WHERE id=?", (prev["id"],))
            audit("reapproval_required", f"Approved action {prev['id']} was changed by Amber, so it needs approval again",
                  job_id=ctx.job_id, task_id=ctx.task_id, actor="system")

    return _create(ctx.job_id, ctx.task_id, "action", t.name, key, payload, reason, evidence, summary)


def ask(job_id: str, task_id: str | None, question: str, context: str, options: list[str] | None = None,
        key: str | None = None, evidence: list | None = None) -> dict:
    payload = {"question": question, "context": context, "options": options or []}
    key = key or f"ask:{job_id}:{_hash({'q': question})}"
    prev = db.q1("SELECT * FROM approvals WHERE idem_key=? ORDER BY created_at DESC", (key,))
    if prev:
        if prev["status"] == "PENDING":
            return {"status": "PENDING_APPROVAL", "approval_id": prev["id"], "note": "Question already asked; waiting."}
        return {"status": "ANSWERED", "approval_id": prev["id"], "answer": prev["decision_note"]}
    return _create(job_id, task_id, "decision", None, key, payload, context, evidence or [], question)


# ------------------------------------------------------------------ human side (API thread)
def decide(approval_id: str, decision: str, *, note: str | None = None, edited_payload: dict | None = None) -> dict:
    a = get(approval_id)
    if not a:
        raise ValueError("no such approval")
    if a["status"] != "PENDING":
        raise ValueError(f"approval is {a['status']}, not pending")
    if decision not in ("approve", "reject", "answer"):
        raise ValueError("decision must be approve, reject or answer")
    if a["kind"] == "decision":
        status = "ANSWERED"
        note = note or ("approved" if decision == "approve" else "rejected")
    else:
        status = "APPROVED" if decision == "approve" else "REJECTED"
    payload = a["payload"]
    if edited_payload and status == "APPROVED":
        payload = {**payload, **edited_payload}
        db.x("UPDATE approvals SET payload_json=?, payload_hash=? WHERE id=?", (db.dumps(payload), _hash(payload), approval_id))
        audit("approval_edited", f"PM edited {a['tool']} before approving", job_id=a["job_id"], task_id=a["task_id"],
              actor="human", details={"approval_id": approval_id, "edited": edited_payload})
    db.x("UPDATE approvals SET status=?, decision_note=?, decided_at=? WHERE id=?",
         (status, note, db.now(), approval_id))
    audit("approval_decided", f"PM {status.lower()} {a['id']}" + (f": {note}" if note else ""), job_id=a["job_id"],
          task_id=a["task_id"], actor="human", details={"approval_id": approval_id, "status": status})
    changed("approvals", a["job_id"])
    inbox.push(a["job_id"], {"type": "approval", "approval_id": approval_id, "status": status, "note": note})
    return get(approval_id)


# ------------------------------------------------------------------ job side (job thread)
def execute(a: dict) -> dict:
    """Perform an APPROVED action through the ledger. Safe to call more than once."""
    from ..tools.registry import REGISTRY, ToolContext, ToolFailure, check_fault

    t = REGISTRY[a["tool"]]
    ctx = ToolContext(job_id=a["job_id"], task_id=a["task_id"])
    payload = a["payload"]

    def perform():
        check_fault(t.name)
        return t.fn(ctx, approval_id=a["id"], idem_key=a["idem_key"], **payload)

    try:
        result, executed = ledger.run(a["idem_key"], job_id=a["job_id"], tool=t.name, payload_hash=a["payload_hash"],
                                      perform=perform, reconcile=t.reconcile)
    except ToolFailure as e:
        audit("tool_failure", f"{t.name} failed while executing approved action {a['id']}: {e}. Will retry.",
              job_id=a["job_id"], task_id=a["task_id"], actor="system")
        return {"error": str(e), "retryable": True}
    db.x("UPDATE approvals SET status='EXECUTED', result_json=? WHERE id=?", (db.dumps(result), a["id"]))
    if executed:
        audit("action_executed", f"Executed approved {t.name}: {t.preview(payload) if t.preview else ''}",
              job_id=a["job_id"], task_id=a["task_id"], details={"approval_id": a["id"], "result": result})
    changed("approvals", a["job_id"])
    return result
