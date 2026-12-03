"""The Amber conductor as a LangGraph state machine, checkpointed to SQLite.

    plan -> run -> (replan -> run) | (wait -> run) | finalize

- run:      perform approved actions, then execute every step whose dependencies are done.
- replan:   revise the plan after replies, timeouts, failures, PM notes, disagreements.
- wait:     the job sleeps (LangGraph interrupt) until its inbox has something: an approval,
            a reply, a timeout, a document, a PM message. Days can pass here.
- finalize: close-out report.

The checkpoint records where the graph is; the Amber tables record what the job knows and
what it has done. After a restart the runner resumes each job's graph from its checkpoint.
"""
from __future__ import annotations

import operator
import sqlite3
from typing import Annotated, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from ..bus import audit
from ..config import CHECKPOINT_PATH, MAX_REPLANS
from . import events, inbox, jobs, planner, worker


class JobState(TypedDict, total=False):
    job_id: str
    reasons: list[str]
    inbox_ids: list[int]
    cycles: Annotated[int, operator.add]


def plan_node(s: JobState) -> dict:
    if not jobs.tasks(s["job_id"]):
        planner.create_plan(s["job_id"])
    return {"reasons": [], "cycles": 0}


def run_node(s: JobState) -> dict:
    jid = s["job_id"]
    if s.get("inbox_ids"):
        inbox.mark_processed(s["inbox_ids"])
    jobs.set_status(jid, "RUNNING")
    reasons = list(s.get("reasons") or [])
    worker.execute_approved(jid)
    job = jobs.get(jid)
    while True:
        ready = jobs.ready(jid)
        if not ready:
            break
        for t in ready:
            reasons += worker.run_task(job, t)
    return {"reasons": reasons, "inbox_ids": [], "cycles": 1}


def route(s: JobState) -> str:
    jid = s["job_id"]
    job = jobs.get(jid)
    p = jobs.progress(jid)
    can_replan = job["replans"] < MAX_REPLANS
    if s.get("reasons") and can_replan:
        return "replan"
    if p["blocked"] and not p["active"] and not p["pending"]:
        if can_replan:
            return "replan"
        for tid in p["blocked"]:
            jobs.set_task(tid, "CANCELLED", error="blocked by a failed step and no replans left")
    if jobs.progress(jid)["all_terminal"]:
        return "finalize"
    return "wait"


def replan_node(s: JobState) -> dict:
    reasons = list(s.get("reasons") or [])
    p = jobs.progress(s["job_id"])
    if not reasons and p["blocked"]:
        reasons = [f"Steps {p['blocked']} are blocked because a step they depend on FAILED."]
    planner.replan(s["job_id"], reasons)
    return {"reasons": []}


def wait_node(s: JobState) -> dict:
    jid = s["job_id"]
    items = inbox.pending(jid)
    if not items:
        jobs.set_status(jid, "WAITING")
        waiting = [t["title"] for t in jobs.tasks(jid) if t["status"] in ("WAITING", "AWAITING_APPROVAL")]
        audit("job_waiting", "Waiting on: " + "; ".join(waiting), job_id=jid, actor="system")
        interrupt({"waiting_on": waiting})
        items = inbox.pending(jid)
    jobs.set_status(jid, "RUNNING")
    reasons = events.apply_to_job(jid, items)
    return {"reasons": reasons, "inbox_ids": [i["id"] for i in items]}


def finalize_node(s: JobState) -> dict:
    planner.finalize(s["job_id"])
    return {}


def build():
    g = StateGraph(JobState)
    g.add_node("plan", plan_node)
    g.add_node("run", run_node)
    g.add_node("replan", replan_node)
    g.add_node("wait", wait_node)
    g.add_node("finalize", finalize_node)
    g.add_edge(START, "plan")
    g.add_edge("plan", "run")
    g.add_conditional_edges("run", route, {"replan": "replan", "wait": "wait", "finalize": "finalize"})
    g.add_edge("replan", "run")
    g.add_edge("wait", "run")
    g.add_edge("finalize", END)
    saver = SqliteSaver(sqlite3.connect(CHECKPOINT_PATH, check_same_thread=False))
    return g.compile(checkpointer=saver)


GRAPH = build()
