"""Job and task state (repository functions)."""
from __future__ import annotations

from .. import db
from ..bus import audit, changed
from ..clock import today

TERMINAL = ("COMPLETED", "CANCELLED", "FAILED")
DEP_SATISFIED = ("COMPLETED", "CANCELLED")


def create(instruction: str) -> dict:
    n = db.q1("SELECT COUNT(*) n FROM jobs")["n"] + 1
    jid = f"JOB-{n:03d}"
    db.x("INSERT INTO jobs(id,instruction,title,status,created_sim,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
         (jid, instruction, instruction[:80], "PLANNING", today(), db.now(), db.now()))
    audit("job_received", f"Job received: {instruction}", job_id=jid, actor="human")
    changed("jobs", jid)
    return get(jid)


def get(job_id: str) -> dict | None:
    j = db.q1("SELECT * FROM jobs WHERE id=?", (job_id,))
    if j:
        j["goal"] = db.loads(j.pop("goal_json"), {})
    return j


def all_jobs() -> list[dict]:
    out = []
    for j in db.q("SELECT * FROM jobs ORDER BY created_at DESC"):
        j["goal"] = db.loads(j.pop("goal_json"), {})
        c = db.q1("""SELECT COUNT(*) total, SUM(status='COMPLETED') done, SUM(status IN ('WAITING','AWAITING_APPROVAL')) waiting
                     FROM tasks WHERE job_id=?""", (j["id"],))
        j["progress"] = {k: c[k] or 0 for k in c}
        j["pending_approvals"] = db.q1("SELECT COUNT(*) n FROM approvals WHERE job_id=? AND status='PENDING'", (j["id"],))["n"]
        out.append(j)
    return out


def set_status(job_id: str, status: str, **fields) -> None:
    sets, args = ["status=?", "updated_at=?"], [status, db.now()]
    for k, v in fields.items():
        sets.append(f"{k}=?")
        args.append(db.dumps(v) if k.endswith("_json") else v)
    db.x(f"UPDATE jobs SET {', '.join(sets)} WHERE id=?", (*args, job_id))
    changed("jobs", job_id)


def tasks(job_id: str) -> list[dict]:
    out = []
    for t in db.q("SELECT * FROM tasks WHERE job_id=? ORDER BY seq", (job_id,)):
        t["tools"] = db.loads(t.pop("tools_json"), [])
        t["deps"] = db.loads(t.pop("deps_json"), [])
        t["output"] = db.loads(t.pop("output_json"), None)
        out.append(t)
    return out


def task(task_id: str) -> dict | None:
    t = db.q1("SELECT * FROM tasks WHERE id=?", (task_id,))
    if t:
        t["tools"] = db.loads(t.pop("tools_json"), [])
        t["deps"] = db.loads(t.pop("deps_json"), [])
        t["output"] = db.loads(t.pop("output_json"), None)
    return t


def add_task(job_id: str, local_id: str, title: str, description: str, tools: list[str], deps: list[str], origin: str) -> str:
    seq = (db.q1("SELECT MAX(seq) m FROM tasks WHERE job_id=?", (job_id,))["m"] or 0) + 1
    tid = f"{job_id}:{local_id}"
    db.x("""INSERT INTO tasks(id,job_id,seq,title,description,tools_json,deps_json,status,origin,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
         (tid, job_id, seq, title, description, db.dumps(tools), db.dumps([f"{job_id}:{d}" for d in deps]),
          "PENDING", origin, db.now(), db.now()))
    return tid


def set_task(task_id: str, status: str, *, output=None, error: str | None = None, bump_attempt: bool = False) -> None:
    sets, args = ["status=?", "updated_at=?"], [status, db.now()]
    if output is not None:
        sets.append("output_json=?")
        args.append(db.dumps(output))
    if error is not None:
        sets.append("error=?")
        args.append(error)
    if bump_attempt:
        sets.append("attempts=attempts+1")
    db.x(f"UPDATE tasks SET {', '.join(sets)} WHERE id=?", (*args, task_id))
    t = db.q1("SELECT job_id FROM tasks WHERE id=?", (task_id,))
    changed("tasks", t["job_id"] if t else None)


def ready(job_id: str) -> list[dict]:
    ts = tasks(job_id)
    status = {t["id"]: t["status"] for t in ts}
    return [t for t in ts if t["status"] == "PENDING" and all(status.get(d) in DEP_SATISFIED for d in t["deps"])]


def progress(job_id: str) -> dict:
    ts = tasks(job_id)
    status = {t["id"]: t["status"] for t in ts}
    blocked = [t["id"] for t in ts if t["status"] == "PENDING" and any(status.get(d) == "FAILED" for d in t["deps"])]
    active = [t for t in ts if t["status"] in ("WAITING", "AWAITING_APPROVAL", "RUNNING")]
    pending = [t for t in ts if t["status"] == "PENDING" and t["id"] not in blocked]
    approved_unexecuted = db.q1("SELECT COUNT(*) n FROM approvals WHERE job_id=? AND status='APPROVED'", (job_id,))["n"]
    return {"all_terminal": bool(ts) and all(t["status"] in TERMINAL for t in ts) and not approved_unexecuted,
            "blocked": blocked, "active": len(active), "pending": len(pending)}


def refresh_task(task_id: str) -> str:
    """Recompute a task's status from its approvals and waits (after a decision or a reply)."""
    t = task(task_id)
    if not t or t["status"] in ("COMPLETED", "CANCELLED", "FAILED", "PENDING", "RUNNING"):
        return t["status"] if t else "MISSING"
    aps = db.q("SELECT id,tool,kind,status,decision_note,result_json,payload_json FROM approvals WHERE task_id=? AND status!='SUPERSEDED'", (task_id,))
    waits = db.q("SELECT * FROM waits WHERE task_id=?", (task_id,))
    if any(a["status"] in ("PENDING", "APPROVED") for a in aps):
        new = "AWAITING_APPROVAL"
    elif any(w["status"] == "OPEN" for w in waits):
        new = "WAITING"
    else:
        new = "COMPLETED"
    out = dict(t["output"] or {})
    out["approvals"] = [{"id": a["id"], "tool": a["tool"], "kind": a["kind"], "status": a["status"],
                         "note": a["decision_note"], "result": db.loads(a["result_json"]),
                         "about": (db.loads(a["payload_json"], {}) or {}).get("ref") or (db.loads(a["payload_json"], {}) or {}).get("question")}
                        for a in aps]
    out["waits"] = [{"id": w["id"], "from": w["from_email"], "ref": w["ref"], "status": w["status"],
                     "result": db.loads(w["result_json"])} for w in waits]
    set_task(task_id, new, output=out)
    if new != t["status"]:
        audit("task_status", f"Step '{t['title']}' -> {new}", job_id=t["job_id"], task_id=task_id, actor="system")
    return new


def view(job_id: str) -> dict:
    from . import approvals
    j = get(job_id)
    if not j:
        return {}
    j["tasks"] = tasks(job_id)
    j["approvals"] = approvals.list_for(job_id)
    j["waits"] = db.q("SELECT * FROM waits WHERE job_id=? ORDER BY created_at", (job_id,))
    j["conflicts"] = [{**c, "positions": db.loads(c.pop("positions_json"), [])}
                      for c in db.q("SELECT * FROM conflicts WHERE job_id=? ORDER BY created_at", (job_id,))]
    j["specialist_calls"] = [{**s, "inputs": db.loads(s.pop("inputs_json"), {}), "output": db.loads(s.pop("output_json"), {})}
                             for s in db.q("SELECT * FROM specialist_calls WHERE job_id=? ORDER BY created_at", (job_id,))]
    j["actions"] = db.q("SELECT * FROM ledger WHERE job_id=? ORDER BY created_at", (job_id,))
    return j
