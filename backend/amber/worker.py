"""Runs one step of a plan: a bounded tool-calling loop on Groq.

The model chooses concrete tool calls for the step. The registry validates and gates every
call; approval actions only queue. When the loop ends, the step's status comes from the
system state (pending approvals? open waits? an unrecovered tool failure?), not from what
the model claims.
"""
from __future__ import annotations

import json

from .. import db
from ..bus import audit
from ..clock import today
from ..config import MAX_WORKER_TURNS
from ..llm import LLM_CLIENT, LLMError, parse_json
from ..tools.registry import REGISTRY, ToolContext, schemas
from ..tools.registry import call as call_tool
from . import jobs, validator

BASE_TOOLS = ["search_documents", "read_register", "lookup_vendor", "ask_human"]

SYSTEM = """You are Amber, an autonomous project engineer on Project Alpha (50 MW data center, Austin TX).
Today is {today} (simulated project date). You are carrying out ONE step of a larger job. Do the work with the tools; do not just describe it.
Rules:
- Ground every claim in a source (register cell range, document page, mail id). Never invent dates, prices, names or contacts.
  Copy dates and numbers exactly from the tool results / earlier-step data; never retype them from memory.
- Before reporting anything as missing, search for it (search_documents over minutes and mail, register remarks). Report it missing only
  if it is still not found, and say where you looked.
- Email addresses must come from the vendor directory (lookup_vendor) or the mailbox. Address people by their contact name.
- send_email `ref` is the record id (e.g. SUB-104); `purpose` is e.g. followup_1. Draft the email text yourself (or with the
  communication specialist) and queue it in the same step: no separate "store drafts" step.
- send_email, update_register and place_purchase_order only QUEUE a request for the PM's approval. That is expected. Never repeat an action.
- Specialist outputs are opinions with evidence; mention their verdicts and confidence.
- Be economical: few, well-chosen tool calls. Use specialists for their expertise rather than redoing their work.
When the step is done, reply with ONLY a JSON object (no prose around it):
{{"summary": "2-4 sentences", "findings": [{{"claim": "...", "sources": ["..."]}}], "missing": ["what could not be found, and where you looked"], "outputs": {{"key data later steps need": "..."}}}}"""


def _dep_context(t: dict) -> str:
    parts = []
    for d in t["deps"]:
        dt = jobs.task(d)
        if not dt:
            continue
        out = dt["output"] or {}
        slim = {k: out.get(k) for k in ("summary", "findings", "missing", "outputs", "approvals", "waits") if out.get(k)}
        part = f"### {dt['title']} [{dt['status']}]\n{json.dumps(slim, default=str)[:2000]}"
        # exact tool data from that step, so later steps don't depend on the model's retelling
        budget = 2400
        for a in out.get("artifacts", []):
            s = f"\n[data from {a['tool']}] {a['result']}"
            if len(s) > budget:
                s = s[:budget] + "..."
            part += s
            budget -= len(s)
            if budget <= 0:
                break
        parts.append(part)
    return "\n\n".join(parts) or "(no earlier steps)"


ARTIFACT_TOOLS = {"find_overdue_submittals", "lookup_vendor", "read_register", "search_mail"}


def _artifact(name: str, args: dict, res) -> dict | None:
    from ..tools.registry import REGISTRY as R
    if name not in ARTIFACT_TOOLS and R[name].category != "specialist":
        return None
    if isinstance(res, dict) and "error" in res:
        return None
    if isinstance(res, dict) and R[name].category == "specialist":
        res = {"summary": res.get("summary"), "data": res.get("data")}
    return {"tool": name, "args": args, "result": json.dumps(res, default=str)[:1800]}


def _compress(msgs: list[dict]) -> None:
    """Keep the context small for free-tier token budgets: shorten tool results already seen."""
    last_assistant = max((i for i, m in enumerate(msgs) if m["role"] == "assistant"), default=-1)
    for i, m in enumerate(msgs):
        if m["role"] == "tool" and i < last_assistant and len(m["content"]) > 700:
            m["content"] = m["content"][:700] + "...(truncated; already read)"


def run_task(job: dict, t: dict) -> list[str]:
    """Execute a step. Returns reasons the plan may need revising."""
    ctx = ToolContext(job_id=job["id"], task_id=t["id"])
    jobs.set_task(t["id"], "RUNNING", bump_attempt=True)
    audit("task_started", f"Step {t['seq']}: {t['title']}", job_id=job["id"], task_id=t["id"])

    allowed = [n for n in dict.fromkeys((t["tools"] or []) + BASE_TOOLS) if n in REGISTRY]
    goal = job.get("goal") or {}
    user = (f"JOB: {job['instruction']}\n"
            f"UNDERSTANDING: {json.dumps(goal, default=str)[:1200]}\n\n"
            f"THIS STEP: {t['title']}\n{t['description']}\n\n"
            f"RESULTS OF EARLIER STEPS:\n{_dep_context(t)}")
    if t.get("error"):
        user += f"\n\nPREVIOUS ATTEMPT FAILED: {t['error']}"
    msgs = [{"role": "system", "content": SYSTEM.format(today=today())}, {"role": "user", "content": user}]

    used_specialist = False
    failures: dict[str, int] = {}
    artifacts: list[dict] = []
    final: dict | None = None
    try:
        for turn in range(MAX_WORKER_TURNS):
            _compress(msgs)
            out = LLM_CLIENT.chat("worker", msgs, tools=schemas(allowed), job_id=job["id"], task_id=t["id"],
                                  purpose=f"step {t['seq']} turn {turn + 1}", max_tokens=3000)
            if not out["tool_calls"]:
                try:
                    final = parse_json(out["content"])
                except LLMError:
                    final = {"summary": out["content"][:1500]}
                break
            msgs.append({"role": "assistant", "content": out["content"] or "",
                         "tool_calls": [{"id": tc["id"], "type": "function",
                                         "function": {"name": tc["name"], "arguments": tc["arguments"]}} for tc in out["tool_calls"]]})
            for tc in out["tool_calls"]:
                try:
                    args = json.loads(tc["arguments"] or "{}")
                except json.JSONDecodeError:
                    args = None
                if tc["name"] not in allowed:
                    res = {"error": f"tool '{tc['name']}' is not available in this step; available: {allowed}"}
                elif args is None:
                    res = {"error": "arguments were not valid JSON"}
                else:
                    res = call_tool(tc["name"], args, ctx)
                    if REGISTRY[tc["name"]].category == "specialist":
                        used_specialist = True
                    if isinstance(res, dict) and res.get("retryable"):
                        failures[tc["name"]] = failures.get(tc["name"], 0) + 1
                    elif isinstance(res, dict) and "error" not in res:
                        failures.pop(tc["name"], None)
                    art = _artifact(tc["name"], args, res)
                    if art:
                        artifacts.append(art)
                msgs.append({"role": "tool", "tool_call_id": tc["id"], "content": json.dumps(res, default=str)[:2800]})
        if final is None:
            msgs.append({"role": "user", "content": "Stop calling tools now and give the final JSON for this step."})
            out = LLM_CLIENT.chat("worker", msgs, job_id=job["id"], task_id=t["id"], purpose=f"step {t['seq']} wrap-up",
                                  max_tokens=2000)
            try:
                final = parse_json(out["content"])
            except LLMError:
                final = {"summary": out["content"][:1500]}
    except LLMError as e:
        jobs.set_task(t["id"], "FAILED", error=f"LLM unavailable: {e}")
        audit("task_failed", f"Step {t['seq']} failed: {e}", job_id=job["id"], task_id=t["id"], actor="system")
        raise

    if not isinstance(final, dict):
        final = {"summary": str(final)}
    final["artifacts"] = artifacts[-6:]
    reasons: list[str] = []
    if used_specialist:
        reasons += validator.cross_check(job["id"], t["id"])

    if failures:
        err = f"Tool(s) unavailable after retries: {', '.join(failures)}"
        jobs.set_task(t["id"], "FAILED", output=final, error=err)
        audit("task_failed", f"Step {t['seq']} '{t['title']}' failed: {err}", job_id=job["id"], task_id=t["id"], actor="system")
        return reasons + [f"Step '{t['title']}' ({t['id'].split(':')[-1]}) FAILED: {err}. Its partial result: {final.get('summary', '')}"]

    jobs.set_task(t["id"], "AWAITING_APPROVAL", output=final)  # provisional; refresh decides
    status = jobs.refresh_task(t["id"])
    audit("task_done" if status == "COMPLETED" else "task_parked",
          f"Step {t['seq']} '{t['title']}' -> {status}: {str(final.get('summary', ''))[:220]}",
          job_id=job["id"], task_id=t["id"], details={"missing": final.get("missing")})
    missing = [m for m in (final.get("missing") or []) if str(m).strip()]
    if missing:
        audit("missing_info", "Missing information: " + "; ".join(map(str, missing))[:400],
              job_id=job["id"], task_id=t["id"])
        # a gap is a reason to revise the plan (look elsewhere, ask the PM), once per step
        if t["attempts"] == 0:  # value from before this run
            reasons.append(f"Step '{t['title']}' reported missing information: {'; '.join(map(str, missing))[:600]}")
    return reasons


def execute_approved(job_id: str) -> None:
    """Perform approved-but-not-yet-executed actions (also the recovery path after a crash)."""
    from . import approvals
    for a in approvals.list_for(job_id, "APPROVED"):
        if a["kind"] != "action":
            continue
        approvals.execute(a)
        if a["task_id"]:
            jobs.refresh_task(a["task_id"])
