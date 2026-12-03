"""The outside world: the simulated clock, incoming email, new documents, schedule changes,
tool outages, and routing each event to the jobs that care about it."""
from __future__ import annotations

import json
import re

from .. import db
from ..bus import audit, changed
from ..clock import add_days, day_offset, set_today, today, today_date
from ..config import AGENT_EMAIL, DATA
from ..context import store
from ..context.search import INDEX
from ..tools.registry import inject_fault
from . import approvals, inbox, jobs

ACTIVE = ("PLANNING", "RUNNING", "WAITING", "ERROR")


def _active_jobs() -> list[str]:
    return [r["id"] for r in db.q(f"SELECT id FROM jobs WHERE status IN ({','.join('?' * len(ACTIVE))})", ACTIVE)]


def _watchers(text: str) -> dict[str, list[str]]:
    """job_id -> tokens matched, for active jobs watching any token that appears in text."""
    hits: dict[str, list[str]] = {}
    low = text.lower()
    active = set(_active_jobs())
    for w in db.q("SELECT job_id, token FROM watches WHERE active=1"):
        if w["job_id"] in active and w["token"] and w["token"].lower() in low:
            hits.setdefault(w["job_id"], [])
            if w["token"] not in hits[w["job_id"]]:
                hits[w["job_id"]].append(w["token"])
    return hits


def _log_world(etype: str, title: str, payload: dict, source: str, routed: list[str]) -> str:
    eid = db.new_id("EVT")
    db.x("INSERT INTO world_events(id,sim_date,type,title,payload_json,source,routed_json,created_at) VALUES(?,?,?,?,?,?,?,?)",
         (eid, today(), etype, title, db.dumps(payload), source, db.dumps(routed), db.now()))
    audit("world_event", f"{title}" + (f" -> routed to {', '.join(routed)}" if routed else " -> no active job is watching this"),
          actor="world", details={"event_id": eid, "type": etype, "payload": payload})
    changed("world")
    return eid


# ====================================================================== ingest
def ingest_email(sender: str, subject: str, body: str, source: str = "manual", title: str | None = None) -> dict:
    mid = db.new_id("M")
    db.x("INSERT INTO mail(id,folder,date,sender,recipient,subject,body) VALUES(?,?,?,?,?,?,?)",
         (mid, "inbox", today(), sender, AGENT_EMAIL, subject, body))
    INDEX.mark_dirty()
    changed("mail")
    text = f"{sender} {subject} {body}"
    routed: dict[str, str] = {}
    # 1. replies to open waits
    for w in db.q("SELECT * FROM waits WHERE status='OPEN'"):
        if w["from_email"] == sender.lower() or (w["ref"] and w["ref"].lower() in f"{subject} {body}".lower()):
            res = {"mail_id": mid, "from": sender, "subject": subject, "body": body, "date": today()}
            db.x("UPDATE waits SET status='RESOLVED', result_json=? WHERE id=?", (db.dumps(res), w["id"]))
            audit("wait_resolved", f"Reply from {sender} re {w['ref']} arrived", job_id=w["job_id"], task_id=w["task_id"],
                  actor="world", details={"mail_id": mid})
            routed[w["job_id"]] = "reply"
            inbox.push(w["job_id"], {"type": "reply", "wait_id": w["id"], "task_id": w["task_id"], "mail_id": mid,
                                     "from": sender, "subject": subject, "body": body}, wake=False)
    # 2. other jobs watching something it mentions
    for jid, toks in _watchers(text).items():
        if jid in routed:
            continue
        routed[jid] = "watch"
        inbox.push(jid, {"type": "mail", "mail_id": mid, "from": sender, "subject": subject, "body": body,
                         "matched": toks}, wake=False)
    _log_world("email", title or f"Email from {sender}: {subject}", {"mail_id": mid, "from": sender, "subject": subject},
               source, list(routed))
    for jid in routed:
        inbox.push_wake(jid)
    return {"mail_id": mid, "routed_to": list(routed)}


def ingest_document(name: str, folder: str, text: str, source: str = "manual", title: str | None = None) -> dict:
    d = DATA / re.sub(r"[^a-z0-9_]", "", folder.lower())
    d.mkdir(exist_ok=True)
    path = d / re.sub(r"[^A-Za-z0-9_.-]", "_", name)
    path.write_text(text)
    INDEX.mark_dirty()
    rel = str(path.relative_to(DATA))
    routed = _watchers(text + " " + name)
    for jid, toks in routed.items():
        inbox.push(jid, {"type": "document", "path": rel, "text": text[:1500], "matched": toks})
    _log_world("document", title or f"New document {rel}", {"path": rel}, source, list(routed))
    changed("context")
    return {"path": rel, "routed_to": list(routed)}


def schedule_change(activity_id: str, field: str, value: str, note: str = "", source: str = "manual") -> dict:
    old, cell = store.update_cell("schedule", activity_id, field, value)
    routed = _watchers(f"{activity_id} {note}")
    for jid, toks in routed.items():
        inbox.push(jid, {"type": "schedule_change", "activity_id": activity_id, "field": field, "old": old, "new": value,
                         "note": note, "cell": cell})
    _log_world("schedule_change", f"Schedule update: {activity_id} {field} {old} -> {value}. {note}",
               {"cell": cell, "old": old, "new": value}, source, list(routed))
    changed("context")
    return {"cell": cell, "old": old, "routed_to": list(routed)}


def tool_outage(tool: str, times: int) -> dict:
    inject_fault(tool, times)
    _log_world("tool_outage", f"Outage injected: next {times} call(s) to {tool} will fail", {"tool": tool, "times": times},
               "manual", [])
    return {"tool": tool, "times": times}


def pm_message(job_id: str, text: str) -> dict:
    audit("pm_message", f"PM: {text}", job_id=job_id, actor="human")
    inbox.push(job_id, {"type": "pm_message", "text": text})
    return {"ok": True}


# ====================================================================== clock
def scenario() -> list[dict]:
    data = json.loads((DATA / "scenario" / "events.json").read_text())
    fired = set(db.loads(db.kv_get("scenario_fired"), []) or [])
    out = []
    for i, e in enumerate(data["events"]):
        out.append({**e, "index": i, "date": add_days(data["project_start"], e["day"]), "fired": i in fired})
    return out


def _fire(e: dict) -> None:
    if e["type"] == "email":
        m = e["email"]
        ingest_email(m["from"], m["subject"], m["body"], source="scenario", title=e["title"])
    elif e["type"] == "document":
        d = e["document"]
        ingest_document(d["name"], d["folder"], d["text"], source="scenario", title=e["title"])
    elif e["type"] == "schedule_change":
        ingest = e["change"]
        schedule_change(ingest["activity_id"], ingest["field"], ingest["value"], ingest.get("note", ""), source="scenario")
    fired = set(db.loads(db.kv_get("scenario_fired"), []) or [])
    fired.add(e["index"])
    db.kv_set("scenario_fired", json.dumps(sorted(fired)))


def advance(days: int = 1) -> dict:
    fired, timeouts = [], []
    for _ in range(max(1, min(days, 30))):
        new = today_date().toordinal() + 1
        from datetime import date as _date
        set_today(_date.fromordinal(new))
        audit("clock", f"Simulated clock advanced to {today()} (day {day_offset()})", actor="system")
        for e in scenario():
            if not e["fired"] and e["day"] <= day_offset():
                _fire(e)
                fired.append(e["title"])
        for w in db.q("SELECT * FROM waits WHERE status='OPEN' AND deadline_sim < ?", (today(),)):
            db.x("UPDATE waits SET status='TIMEOUT', result_json=? WHERE id=?",
                 (db.dumps({"timed_out_on": today()}), w["id"]))
            audit("wait_timeout", f"No reply from {w['from_email']} re {w['ref']} by {w['deadline_sim']}", job_id=w["job_id"],
                  task_id=w["task_id"], actor="system")
            inbox.push(w["job_id"], {"type": "timeout", "wait_id": w["id"], "task_id": w["task_id"],
                                     "from": w["from_email"], "ref": w["ref"], "deadline": w["deadline_sim"]})
            timeouts.append(f"{w['ref']} ({w['from_email']})")
    changed("clock")
    return {"today": today(), "fired": fired, "timeouts": timeouts}


# ====================================================================== job side
def apply_to_job(job_id: str, items: list[dict]) -> list[str]:
    """Process a job's inbox inside the job's own thread. Idempotent. Returns replan reasons."""
    reasons: list[str] = []
    touched: set[str] = set()
    for ev in items:
        t = ev.get("type")
        if t == "approval":
            a = approvals.get(ev["approval_id"])
            if not a:
                continue
            if a["status"] == "APPROVED" and a["kind"] == "action":
                approvals.execute(a)
            elif a["status"] == "REJECTED" and a.get("decision_note"):
                reasons.append(f"PM rejected {a['tool']} ({a['payload'].get('ref') or a['payload'].get('record_id') or ''}) with note: {a['decision_note']}")
            elif a["status"] == "ANSWERED":
                reasons.append(f"PM answered \"{a['payload'].get('question')}\": {a['decision_note']}")
                if a["idem_key"].startswith("conflict:"):
                    db.x("UPDATE conflicts SET status='DECIDED', resolution=?, updated_at=? WHERE id=?",
                         (f"PM decided: {a['decision_note']}", db.now(), a["idem_key"].split(":", 1)[1]))
            if a["task_id"]:
                touched.add(a["task_id"])
        elif t == "reply":
            reasons.append(f"Reply from {ev['from']} (mail {ev['mail_id']}) \"{ev['subject']}\": {ev['body']}")
            touched.add(ev["task_id"])
        elif t == "timeout":
            reasons.append(f"No reply from {ev['from']} re {ev['ref']} by {ev['deadline']} (wait timed out).")
            touched.add(ev["task_id"])
        elif t == "mail":
            reasons.append(f"New email mentioning {ev['matched']} from {ev['from']} (mail {ev['mail_id']}) \"{ev['subject']}\": {ev['body']}")
        elif t == "document":
            reasons.append(f"New document {ev['path']} mentioning {ev['matched']}: {ev['text']}")
        elif t == "schedule_change":
            reasons.append(f"Schedule changed: {ev['activity_id']} {ev['field']} {ev['old']} -> {ev['new']} [{ev['cell']}]. {ev.get('note', '')}")
        elif t == "pm_message":
            reasons.append(f"Message from the PM: {ev['text']}")
    for tid in touched:
        jobs.refresh_task(tid)
    return reasons
