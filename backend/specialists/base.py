"""Specialist registry and the common output envelope.

Every specialist, real or mock, returns the same shape so Amber can check and combine them:

  {agent, real, summary, confidence,
   assessments: [{subject, aspect, stance: positive|negative|uncertain, claim, evidence:[{ref, quote, verified}]}],
   data: {...}}

`assessments` is what the validator uses to catch disagreements between specialists.
"""
from __future__ import annotations

import re

from .. import db
from ..context import store

SPECIALISTS: dict[str, dict] = {}


def specialist(agent_id: str, name: str, real: bool, description: str, inputs: dict, outputs: str):
    SPECIALISTS[agent_id] = {"id": agent_id, "name": name, "real": real, "description": description,
                             "inputs": inputs, "outputs": outputs, "tool": f"consult_{agent_id}"}


def canonical_subject(name: str) -> str:
    v, conf = store.match_vendor(name)
    return v["Vendor Name"] if v and conf >= 0.75 else name.strip()


def record(ctx, agent: str, mode: str, inputs: dict, output: dict) -> dict:
    output.setdefault("agent", agent)
    output["real"] = SPECIALISTS[agent]["real"]
    cid = db.new_id("SPC")
    db.x("INSERT INTO specialist_calls(id,job_id,task_id,agent,mode,inputs_json,output_json,created_at) VALUES(?,?,?,?,?,?,?,?)",
         (cid, ctx.job_id, ctx.task_id, agent, mode, db.dumps(inputs), db.dumps(output), db.now()))
    output["call_id"] = cid
    return output


def norm_text(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9.]+", " ", (s or "").lower())).strip()


def verify_quote(quote: str, source_text: str) -> bool:
    q = norm_text(quote)
    return bool(q) and len(q) >= 4 and q in norm_text(source_text)
