"""Amber Computer API: REST for actions, Server-Sent Events for live updates."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from . import bus, db
from .clock import today
from .config import DATA, GROQ_API_KEY, STATE_DIR

# registering tools and specialists is an import side effect
from .tools import project_tools  # noqa: F401
from .specialists import technical_compliance, mocks  # noqa: F401
from .specialists.base import SPECIALISTS
from .tools.registry import catalogue
from .context import store
from .context.search import INDEX, list_documents, read_document
from .llm import LLM_CLIENT
from .amber import approvals, events, jobs
from .amber.runner import RUNNER

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("amber.app")
STATUS: dict = {"llm": "unknown"}


def _seed() -> None:
    if db.q1("SELECT COUNT(*) n FROM mail")["n"] == 0:
        for m in json.loads((DATA / "mail" / "mailbox.json").read_text()):
            db.x("INSERT INTO mail(id,folder,date,sender,recipient,subject,body) VALUES(?,?,?,?,?,?,?)",
                 (m["id"], m["folder"], m["date"], m["from"], m["to"], m["subject"], m["body"]))


def _warm() -> None:
    try:
        if GROQ_API_KEY:
            STATUS["models"] = LLM_CLIENT.refresh_models()["roles"]
            STATUS["llm"] = "ok"
        else:
            STATUS["llm"] = "missing GROQ_API_KEY"
    except Exception as e:
        STATUS["llm"] = f"error: {e}"
    INDEX.search("warm up", k=1)
    STATUS["retrieval"] = INDEX.mode


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init()
    _seed()
    bus.bind_loop(asyncio.get_running_loop())
    threading.Thread(target=_warm, daemon=True).start()
    STATUS["recovery"] = RUNNER.recover()
    bus.audit("system_start", f"Amber started (simulated date {today()})", actor="system")
    yield


app = FastAPI(title="Amber Computer", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


# ====================================================================== status / stream
@app.get("/api/status")
def status():
    return {"today": today(), "llm": STATUS.get("llm"), "models": STATUS.get("models", LLM_CLIENT.roles),
            "retrieval": STATUS.get("retrieval", "loading"), "recovery": db.loads(db.kv_get("last_recovery"), None),
            "crash_armed": db.kv_get("crash_mode") == "after_next_action"}


@app.get("/api/stream")
async def stream():
    q = bus.subscribe()

    async def gen():
        try:
            yield "event: hello\ndata: {}\n\n"
            while True:
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=15)
                    yield f"data: {json.dumps(msg, default=str)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            bus.unsubscribe(q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ====================================================================== jobs
class NewJob(BaseModel):
    instruction: str


@app.post("/api/jobs")
def create_job(body: NewJob):
    if not body.instruction.strip():
        raise HTTPException(400, "empty instruction")
    j = jobs.create(body.instruction.strip())
    RUNNER.wake(j["id"])
    return j


@app.get("/api/jobs")
def list_jobs():
    return jobs.all_jobs()


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    v = jobs.view(job_id)
    if not v:
        raise HTTPException(404, "no such job")
    v["busy"] = RUNNER.busy(job_id)
    return v


class Message(BaseModel):
    text: str


@app.post("/api/jobs/{job_id}/message")
def message_job(job_id: str, body: Message):
    if not jobs.get(job_id):
        raise HTTPException(404, "no such job")
    return events.pm_message(job_id, body.text)


@app.post("/api/jobs/{job_id}/resume")
def resume_job(job_id: str):
    RUNNER.resume(job_id)
    return {"ok": True}


@app.get("/api/audit")
def audit_log(job_id: str | None = None, limit: int = 300, include_llm: bool = True):
    sql, args = "SELECT * FROM audit WHERE 1=1", []
    if job_id:
        sql += " AND job_id=?"
        args.append(job_id)
    if not include_llm:
        sql += " AND kind NOT IN ('llm_call','llm_rate_limit')"
    rows = db.q(sql + " ORDER BY id DESC LIMIT ?", (*args, limit))
    for r in rows:
        r["details"] = db.loads(r.pop("details_json"), None)
    return list(reversed(rows))


# ====================================================================== approvals
@app.get("/api/approvals")
def list_approvals(status: str | None = "PENDING", job_id: str | None = None):
    return approvals.list_for(job_id, status)


class Decision(BaseModel):
    decision: str                   # approve | reject | answer
    note: str | None = None
    edited_payload: dict | None = None


@app.post("/api/approvals/{approval_id}")
def decide(approval_id: str, body: Decision):
    try:
        return approvals.decide(approval_id, body.decision, note=body.note, edited_payload=body.edited_payload)
    except ValueError as e:
        raise HTTPException(400, str(e))


# ====================================================================== world / simulation
class Advance(BaseModel):
    days: int = 1


@app.post("/api/clock/advance")
def advance(body: Advance):
    return events.advance(body.days)


@app.get("/api/world")
def world():
    ev = db.q("SELECT * FROM world_events ORDER BY created_at DESC LIMIT 100")
    for e in ev:
        e["payload"] = db.loads(e.pop("payload_json"), {})
        e["routed"] = db.loads(e.pop("routed_json"), [])
    return {"today": today(), "scenario": events.scenario(), "events": ev}


class Inject(BaseModel):
    type: str                       # email | document | schedule_change | tool_outage
    sender: str | None = None
    subject: str | None = None
    body: str | None = None
    name: str | None = None
    folder: str | None = None
    text: str | None = None
    activity_id: str | None = None
    field: str | None = None
    value: str | None = None
    note: str | None = None
    tool: str | None = None
    times: int | None = None


@app.post("/api/events")
def inject(e: Inject):
    try:
        if e.type == "email":
            return events.ingest_email(e.sender or "", e.subject or "", e.body or "")
        if e.type == "document":
            return events.ingest_document(e.name or "document.txt", e.folder or "rfis", e.text or "")
        if e.type == "schedule_change":
            return events.schedule_change(e.activity_id or "", e.field or "Finish", e.value or "", e.note or "")
        if e.type == "tool_outage":
            return events.tool_outage(e.tool or "*", e.times or 3)
    except ValueError as err:
        raise HTTPException(400, str(err))
    raise HTTPException(400, "unknown event type")


class Crash(BaseModel):
    mode: str = "now"               # now | after_next_action


@app.post("/api/admin/crash")
def crash(body: Crash):
    if body.mode == "after_next_action":
        db.kv_set("crash_mode", "after_next_action")
        bus.audit("crash_armed", "Crash armed: the process will die right after the next external action, before recording it",
                  actor="system")
        return {"armed": True}
    bus.audit("crash", "Simulated crash: backend process killed", actor="system")
    threading.Timer(0.3, lambda: os._exit(3)).start()
    return {"crashing": True}


@app.post("/api/admin/reset")
def reset():
    (STATE_DIR / "RESET").write_text("1")
    bus.audit("reset", "Resetting demo: wiping state and regenerating project data", actor="system")
    threading.Timer(0.3, lambda: os._exit(4)).start()
    return {"resetting": True}


# ====================================================================== project context
@app.get("/api/catalogue")
def get_catalogue():
    return {"tools": catalogue(), "specialists": list(SPECIALISTS.values())}


@app.get("/api/context/registers/{name}")
def get_register(name: str):
    try:
        return store.read_register(name)
    except ValueError as e:
        raise HTTPException(404, str(e))


@app.get("/api/context/documents")
def get_documents():
    return list_documents()


@app.get("/api/context/document")
def get_document(path: str):
    try:
        return read_document(path)
    except (FileNotFoundError, ValueError) as e:
        raise HTTPException(404, str(e))


@app.get("/api/context/mail")
def get_mail():
    return db.q("SELECT * FROM mail ORDER BY date DESC, id DESC")


@app.get("/api/context/changes")
def get_changes():
    return db.q("SELECT * FROM tracker_changes ORDER BY created_at DESC")


@app.get("/api/search")
def search(q: str, k: int = 6):
    return INDEX.search(q, k=k)
