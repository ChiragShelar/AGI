"""Planner, replanner and final report.

The planner gets the job in plain English and the capability catalogue (tools + specialists,
each with a description and permission level) and returns a dependency graph of steps.
There is no per-job workflow code: a new kind of job gets a new plan from the same catalogue.
"""
from __future__ import annotations

import json

from .. import db
from ..bus import audit, changed
from ..clock import today
from ..config import MAX_REPLANS
from ..context.search import list_documents
from ..context.store import REGISTERS
from ..llm import LLM_CLIENT
from ..specialists.base import SPECIALISTS
from ..tools.registry import REGISTRY
from . import jobs

PROJECT_BRIEF = """Project Alpha - 50 MW data center, Austin TX. GC PM: Dana Lee. Substantial completion 2027-10-15.
Systems Amber can reach: registers {registers}; documents in folders {folders}; project mailbox; simulated clock."""


def _catalogue() -> str:
    lines = []
    for t in REGISTRY.values():
        perm = {"approval": " [NEEDS PM APPROVAL]", "auto": "", "read": ""}[t.permission]
        lines.append(f"- {t.name}{perm}: {t.description}")
    return "\n".join(lines)


def _brief() -> str:
    folders = sorted({d["type"] for d in list_documents()})
    return PROJECT_BRIEF.format(registers=", ".join(REGISTERS), folders=", ".join(folders))


PLAN_SYSTEM = """You are the planning brain of Amber, an autonomous construction project engineer.
Turn the job into an executable plan of steps that a tool-using worker will carry out one by one.
{brief}
Today is {today}.

CAPABILITIES (tools and specialist agents):
{catalogue}

Planning rules:
- 3 to 9 steps. Each step is a coherent chunk of work with a clear output. Steps run when their dependencies are done; independent steps should not depend on each other.
- Gather and verify context before acting. Name the specific registers/documents to use when you know them.
- Hand work to specialists when it needs their expertise (technical compliance, bid leveling, schedule impact, vendor discovery, drafting). Plan to cross-check specialists rather than trust one.
- Irreversible or consequential actions (emails, register edits, purchase orders) are queued for PM approval automatically.
  The step that prepares an action also queues it (draft AND send_email in one step; there is no draft storage between steps).
  Any step that contacts people must resolve their addresses from the vendor directory (lookup_vendor) first.
- When the data has gaps (e.g. a blank date), plan to look for it in other sources (minutes, mail) before asking the PM.
- If the job requires following up on replies, include a step that waits for them (wait_for_reply, with a timeout in days) and a later step that acts on what comes back.
- If the job needs a decision only the PM can make, plan to ask_human.
- Amber writes the close-out report automatically when all steps finish, so do NOT add a final report step. But if the PM needs
  something before the job can close (e.g. a risk summary now, while replies are still awaited), add a step that saves it (save_document).
- For each step list only the tools it needs.
Return JSON:
{{"understanding": {{"goal": str, "deliverables": [str], "constraints": [str], "entities": [str], "assumptions": [str], "unknowns": [str]}},
 "title": "short job title",
 "steps": [{{"id": "T1", "title": str, "description": "specific instructions and expected output", "tools": [str], "depends_on": [str]}}]}}"""


def _clean_steps(steps: list[dict], existing_ids: set[str], job_id: str) -> list[dict]:
    known = set(existing_ids)
    out = []
    for s in steps[:12]:
        sid = str(s.get("id") or f"T{len(known) + 1}").strip()
        if sid in known:
            sid = f"T{len(known) + 1}"
        tools = [x for x in s.get("tools", []) if x in REGISTRY]
        dropped = [x for x in s.get("tools", []) if x not in REGISTRY]
        if dropped:
            audit("plan_fixed", f"Removed unknown tool(s) {dropped} from step '{s.get('title')}'", job_id=job_id, actor="system")
        deps = [d for d in s.get("depends_on", []) if d in known]  # only earlier steps: guarantees no cycles
        out.append({"id": sid, "title": str(s.get("title", sid))[:120], "description": str(s.get("description", "")),
                    "tools": tools, "depends_on": deps})
        known.add(sid)
    return out


def create_plan(job_id: str) -> None:
    job = jobs.get(job_id)
    system = PLAN_SYSTEM.format(brief=_brief(), today=today(), catalogue=_catalogue())
    out = LLM_CLIENT.json("reason", system, f"JOB: {job['instruction']}", job_id=job_id, purpose="plan job", max_tokens=6000)
    steps = _clean_steps(out.get("steps", []), set(), job_id)
    if not steps:
        raise RuntimeError("planner returned no steps")
    for s in steps:
        jobs.add_task(job_id, s["id"], s["title"], s["description"], s["tools"], s["depends_on"], "plan")
    jobs.set_status(job_id, "RUNNING", goal_json=out.get("understanding", {}), title=str(out.get("title") or job["title"])[:80])
    audit("plan_created", f"Plan created with {len(steps)} steps: " + " -> ".join(s["title"] for s in steps), job_id=job_id,
          actor="planner", details={"understanding": out.get("understanding"), "steps": steps})


REPLAN_SYSTEM = """You are the planning brain of Amber, an autonomous construction project engineer, revising a plan that is already running.
{brief}
Today is {today}.

CAPABILITIES:
{catalogue}

You will get the job, the current plan with each step's status and result, and what just happened.
Decide how the plan must change so the job still reaches its goal. Typical moves:
- a reply arrived -> add a step to act on it (extract commitments, update the register (approval), re-assess schedule impact, tell the PM if risk changed);
- no reply by the deadline -> add an escalation email step plus a new wait;
- a step FAILED because a system was down -> "retry" it (it will run again), or work around it;
- the PM rejected something with a note -> follow the note;
- the PM answered a question -> continue accordingly;
- a step is no longer needed -> cancel it.
Never add a step that repeats an action already done (emails already sent, updates already made). Keep changes minimal.
Return JSON:
{{"assessment": "what changed and why the plan does or doesn't need to change",
 "add": [{{"id": "new id like T12", "title": str, "description": str, "tools": [str], "depends_on": [existing or new ids]}}],
 "cancel": [{{"id": str, "reason": str}}],
 "retry": [str]}}"""


def _plan_snapshot(job_id: str) -> str:
    lines = []
    for t in jobs.tasks(job_id):
        o = t["output"] or {}
        extra = ""
        if o.get("approvals"):
            extra += " approvals=" + json.dumps([{k: a[k] for k in ("tool", "status", "about", "note")} for a in o["approvals"]])
        if o.get("waits"):
            extra += " waits=" + json.dumps([{k: w[k] for k in ("from", "ref", "status")} for w in o["waits"]])
        lines.append(f"- {t['id'].split(':')[-1]} [{t['status']}] {t['title']} (deps {[d.split(':')[-1] for d in t['deps']]})"
                     f": {str(o.get('summary', t.get('error') or ''))[:260]}{extra}")
    return "\n".join(lines)


def replan(job_id: str, reasons: list[str]) -> None:
    job = jobs.get(job_id)
    if job["replans"] >= MAX_REPLANS:
        audit("replan_skipped", "Replan budget used up; continuing with the current plan", job_id=job_id, actor="system")
        return
    system = REPLAN_SYSTEM.format(brief=_brief(), today=today(), catalogue=_catalogue())
    user = (f"JOB: {job['instruction']}\nGOAL: {json.dumps(job.get('goal'))[:800]}\n\nCURRENT PLAN:\n{_plan_snapshot(job_id)}\n\n"
            f"WHAT JUST HAPPENED:\n" + "\n".join(f"- {r}" for r in reasons))
    out = LLM_CLIENT.json("reason", system, user, job_id=job_id, purpose="replan", max_tokens=5000)
    existing = {t["id"].split(":")[-1]: t for t in jobs.tasks(job_id)}
    changes = []
    for c in out.get("cancel", []):
        t = existing.get(str(c.get("id")))
        if t and t["status"] in ("PENDING", "WAITING", "AWAITING_APPROVAL"):
            if t["status"] != "PENDING":
                db.x("UPDATE waits SET status='CANCELLED' WHERE task_id=? AND status='OPEN'", (t["id"],))
                db.x("UPDATE approvals SET status='SUPERSEDED' WHERE task_id=? AND status='PENDING'", (t["id"],))
            jobs.set_task(t["id"], "CANCELLED", error=c.get("reason"))
            changes.append(f"cancelled {t['title']}")
    for rid in out.get("retry", []):
        t = existing.get(str(rid))
        if t and t["status"] == "FAILED":
            jobs.set_task(t["id"], "PENDING")
            changes.append(f"retry {t['title']}")
    added = _clean_steps(out.get("add", []), set(existing), job_id)
    for s in added:
        jobs.add_task(job_id, s["id"], s["title"], s["description"], s["tools"], s["depends_on"], "replan")
        changes.append(f"added {s['title']}")
    db.x("UPDATE jobs SET replans=replans+1, updated_at=? WHERE id=?", (db.now(), job_id))
    audit("plan_updated", f"Plan revised: {out.get('assessment', '')[:300]}" + (f" Changes: {'; '.join(changes)}" if changes else " No changes."),
          job_id=job_id, actor="planner", details={"reasons": reasons, "changes": changes, "added": added})
    changed("tasks", job_id)


REPORT_SYSTEM = """You are Amber, writing the close-out report of a job for the project manager.
Write concise markdown: ## Outcome, ## What I did, ## Risks & decisions, ## Open items, ## Sources.
Every factual claim must cite its source in brackets (register cell range, document page, mail id) as given in the step results.
State clearly what was approved, rejected, sent, changed, what is still pending, and any specialist disagreements and how they were settled.
Do not invent anything not in the step results."""


def finalize(job_id: str) -> None:
    job = jobs.get(job_id)
    view = jobs.view(job_id)
    steps = []
    for t in view["tasks"]:
        o = t["output"] or {}
        steps.append({"step": t["title"], "status": t["status"], "summary": o.get("summary"), "findings": o.get("findings"),
                      "missing": o.get("missing"), "approvals": o.get("approvals"), "waits": o.get("waits")})
    conflicts = [{"subject": c["subject"], "aspect": c["aspect"], "status": c["status"], "resolution": c["resolution"]}
                 for c in view["conflicts"]]
    user = (f"JOB: {job['instruction']}\nDATE: {today()}\nSTEPS:\n{json.dumps(steps, default=str)[:9000]}\n"
            f"SPECIALIST DISAGREEMENTS: {json.dumps(conflicts)}")
    out = LLM_CLIENT.chat("reason", [{"role": "system", "content": REPORT_SYSTEM}, {"role": "user", "content": user}],
                          job_id=job_id, purpose="final report", max_tokens=4000)
    report = out["content"].strip()
    jobs.set_status(job_id, "COMPLETED", report_md=report)
    db.x("UPDATE watches SET active=0 WHERE job_id=?", (job_id,))
    audit("job_completed", "Job complete; report delivered to PM", job_id=job_id, details={"chars": len(report)})
