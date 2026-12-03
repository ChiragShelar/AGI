"""Checks specialist outputs and handles disagreements.

Specialists' outputs are opinions with evidence, not facts. After every step that used
specialists, the validator lines up their assessments by (subject, aspect). When one says
positive and another negative:

  1. record the disagreement (it is never passed along silently);
  2. ask each side to reassess, given the other side's claim and evidence
     (the real compliance agent re-reads the documents; mocks respond as their domain allows);
  3. if only one side still holds a position, and it has verified evidence, adopt it and log why;
  4. otherwise escalate both positions side by side to the PM as a decision.
"""
from __future__ import annotations

from .. import db
from ..bus import audit, changed
from ..specialists.mocks import procurement_reassess
from ..tools.registry import ToolContext
from ..tools.registry import call as call_tool
from . import approvals


def _latest_positions(job_id: str) -> dict[tuple[str, str], dict[str, dict]]:
    pos: dict[tuple[str, str], dict[str, dict]] = {}
    for c in db.q("SELECT * FROM specialist_calls WHERE job_id=? ORDER BY created_at", (job_id,)):
        out = db.loads(c["output_json"], {})
        for a in out.get("assessments", []):
            key = (a["subject"], a["aspect"])
            pos.setdefault(key, {})[c["agent"]] = {**a, "call_id": c["id"], "inputs": db.loads(c["inputs_json"], {}),
                                                   "real": out.get("real"), "confidence": out.get("confidence")}
    return pos


def _has_verified_evidence(a: dict) -> bool:
    return any(e.get("verified") for e in a.get("evidence", []))


def _reassess(ctx: ToolContext, agent: str, subject: str, aspect: str, mine: dict, opposing: dict) -> dict:
    if agent == "technical_compliance":
        inputs = mine["inputs"]
        focus = (f"Another specialist ({opposing['agent']}) says about {subject}: \"{opposing['claim']}\". "
                 f"Your earlier finding: \"{mine['claim']}\". Re-check the clauses involved against the exact document text.")
        out = call_tool("consult_technical_compliance", {"spec_path": inputs["spec_path"], "vendor_doc_path": inputs["vendor_doc_path"],
                                                         "focus": focus}, ctx)
        return next((a for a in out.get("assessments", []) if a["aspect"] == aspect), {"stance": "uncertain", "claim": "no answer"})
    if agent == "procurement":
        audit("specialist_call", f"consult_procurement(reassess {subject} / {aspect})", job_id=ctx.job_id, task_id=ctx.task_id,
              actor="specialist")
        out = procurement_reassess(ctx, subject, aspect, {"agent": opposing["agent"], "claim": opposing["claim"]})
        return out["assessments"][0]
    # deterministic specialists (schedule) recompute the same answer from the same data
    audit("specialist_call", f"{agent}: reassess {subject} / {aspect} -> position unchanged (deterministic calculation)",
          job_id=ctx.job_id, task_id=ctx.task_id, actor="specialist")
    return mine


def cross_check(job_id: str, task_id: str | None) -> list[str]:
    notes: list[str] = []
    ctx = ToolContext(job_id=job_id, task_id=task_id)
    for (subject, aspect), by_agent in _latest_positions(job_id).items():
        stances = {ag: a["stance"] for ag, a in by_agent.items()}
        pos = [ag for ag, s in stances.items() if s == "positive"]
        neg = [ag for ag, s in stances.items() if s == "negative"]
        if not pos or not neg:
            continue
        if db.q1("SELECT id FROM conflicts WHERE job_id=? AND subject=? AND aspect=?", (job_id, subject, aspect)):
            continue
        positions = [{"agent": ag, "stance": a["stance"], "claim": a["claim"], "evidence": a.get("evidence", [])}
                     for ag, a in by_agent.items() if ag in pos + neg]
        cid = db.new_id("CNF")
        db.x("INSERT INTO conflicts(id,job_id,subject,aspect,positions_json,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
             (cid, job_id, subject, aspect, db.dumps(positions), "OPEN", db.now(), db.now()))
        audit("disagreement_detected",
              f"Specialists disagree on {subject} ({aspect.replace('_', ' ')}): {', '.join(pos)} positive vs {', '.join(neg)} negative",
              job_id=job_id, task_id=task_id, actor="amber", details={"conflict_id": cid, "positions": positions})

        # 2. reassess each side against the other's claim
        after = {}
        for ag in pos + neg:
            other = by_agent[neg[0] if ag in pos else pos[0]]
            other = {**other, "agent": neg[0] if ag in pos else pos[0]}
            after[ag] = _reassess(ctx, ag, subject, aspect, by_agent[ag], other)
        still_pos = [ag for ag in after if after[ag]["stance"] == "positive"]
        still_neg = [ag for ag in after if after[ag]["stance"] == "negative"]
        reassessed = [{"agent": ag, "stance": a["stance"], "claim": a["claim"]} for ag, a in after.items()]

        # 3. resolve on evidence, or 4. escalate
        holders = still_pos or still_neg
        # a position survives only if it is backed by verified evidence (or is a deterministic calculation)
        if bool(still_pos) != bool(still_neg) and holders and all(
                _has_verified_evidence(after[h]) or h == "schedule" for h in holders):
            winner = holders[0]
            resolution = (f"Resolved in favour of {winner}: \"{after[winner]['claim']}\". "
                          f"Other side after reassessment: " + "; ".join(f"{r['agent']} -> {r['stance']}" for r in reassessed if r["agent"] != winner))
            db.x("UPDATE conflicts SET status='RESOLVED', resolution=?, positions_json=?, updated_at=? WHERE id=?",
                 (resolution, db.dumps(positions + [{"reassessment": reassessed}]), db.now(), cid))
            audit("disagreement_resolved", f"{subject} / {aspect}: {resolution}", job_id=job_id, task_id=task_id,
                  details={"conflict_id": cid})
            notes.append(f"Specialist disagreement on {subject} ({aspect}) {resolution}")
        else:
            q = f"Specialists still disagree on {subject} ({aspect.replace('_', ' ')}) after reassessment. Which position should Amber adopt?"
            context = " | ".join(f"{r['agent']}: {r['stance']} - {r['claim']}" for r in reassessed)
            approvals.ask(job_id, task_id, q, context, options=[f"Adopt {r['agent']}'s position" for r in reassessed],
                          key=f"conflict:{cid}", evidence=[e for p in positions for e in p["evidence"]][:6])
            db.x("UPDATE conflicts SET status='ESCALATED', positions_json=?, updated_at=? WHERE id=?",
                 (db.dumps(positions + [{"reassessment": reassessed}]), db.now(), cid))
            audit("disagreement_escalated", f"{subject} / {aspect}: unresolved, escalated to PM", job_id=job_id, task_id=task_id,
                  details={"conflict_id": cid})
            notes.append(f"Unresolved specialist disagreement on {subject} ({aspect}) escalated to PM.")
        changed("tasks", job_id)
    return notes
