"""Project tools: general capabilities over the project's systems, not per-job workflows."""
from __future__ import annotations

import re
from datetime import date

from .. import db
from ..bus import audit, changed
from ..clock import add_days, today
from ..config import AGENT_EMAIL, DATA, WAIT_DEFAULT_DAYS
from ..context import store
from ..context.search import INDEX, list_documents, read_document
from .registry import ToolContext, ToolInputError, tool

S = {"type": "string"}


def _compact(rec: dict, fields: list[str] | None = None) -> dict:
    return {k: v for k, v in rec.items() if v not in (None, "") and (not fields or k in fields or k == "_source")}


# ====================================================================== context
@tool("list_sources", "List every project source Amber can read: spreadsheet registers (with their fields) and documents (specs, quotes, minutes, daily reports, RFIs, mail).",
      {})
def list_sources(ctx: ToolContext):
    regs = {}
    for name in store.REGISTERS:
        rows = store.read_register(name)
        regs[name] = {"file": store.REGISTERS[name][0], "rows": len(rows),
                      "fields": [k for k in (rows[0] if rows else {}) if not k.startswith("_")]}
    return {"registers": regs, "documents": [d for d in list_documents() if d["format"] != "xlsx"],
            "mailbox_messages": db.q1("SELECT COUNT(*) n FROM mail")["n"]}


@tool("read_register", "Read rows from a project register (spreadsheet). Every row includes its exact cell range in _source.",
      {"register": {"type": "string", "enum": list(store.REGISTERS), "description": "which register"},
       "filters": {"type": "object", "description": "optional {field: text} case-insensitive contains-match, e.g. {\"Package\": \"Electrical\"}"},
       "fields": {"type": "array", "items": S, "description": "optional subset of fields to return"}},
      required=["register"])
def read_register(ctx: ToolContext, register: str, filters: dict | None = None, fields: list | None = None):
    rows = store.read_register(register)
    for f, v in (filters or {}).items():
        rows = [r for r in rows if str(v).lower() in str(r.get(f, "")).lower()]
    return {"register": register, "count": len(rows), "rows": [_compact(r, fields) for r in rows]}


@tool("search_documents", "Search project documents and the mailbox (keyword + semantic). Returns passages with exact references (file + page or mail id).",
      {"query": {"type": "string"},
       "doc_type": {"type": "string", "enum": ["specs", "procurement", "minutes", "daily_reports", "rfis", "mail", "workspace"],
                    "description": "optional filter"},
       "k": {"type": "integer", "description": "number of passages (default 5)"}},
      required=["query"])
def search_documents(ctx: ToolContext, query: str, doc_type: str | None = None, k: int = 5):
    return {"mode": INDEX.mode, "hits": INDEX.search(query, k=min(max(k, 1), 8), doc_type=doc_type)}


@tool("read_document", "Read the text of a project document (PDF or text) by its path, e.g. 'specs/26_24_13_low_voltage_switchgear.pdf'.",
      {"path": S, "page": {"type": "integer", "description": "optional 1-based page"}}, required=["path"])
def read_document_tool(ctx: ToolContext, path: str, page: int | None = None):
    pages = read_document(path)
    if page:
        pages = [p for i, p in enumerate(pages) if i + 1 == page]
    text = "\n\n".join(f"[{p['ref']}]\n{p['text']}" for p in pages)
    return {"path": path, "text": text[:3500], "truncated": len(text) > 3500}


@tool("search_mail", "Search the project mailbox by sender, reference (e.g. SUB-104) or free text.",
      {"sender": S, "ref": S, "text": S, "folder": {"type": "string", "enum": ["inbox", "sent"]}})
def search_mail(ctx: ToolContext, sender: str | None = None, ref: str | None = None, text: str | None = None,
                folder: str | None = None):
    rows = db.q("SELECT * FROM mail ORDER BY date, id")
    out = []
    for m in rows:
        blob = f"{m['subject']} {m['body']}".lower()
        if sender and sender.lower() not in (m["sender"] or "").lower():
            continue
        if ref and ref.lower() not in blob:
            continue
        if text and not all(w in blob for w in text.lower().split()):
            continue
        if folder and m["folder"] != folder:
            continue
        out.append({"id": m["id"], "folder": m["folder"], "date": m["date"], "from": m["sender"], "to": m["recipient"],
                    "subject": m["subject"], "body": m["body"][:600], "_source": f"mail {m['id']}"})
    return {"count": len(out), "messages": out[-15:]}


@tool("lookup_vendor", "Find a vendor in the vendor directory by (possibly misspelled) name or email. Returns contact details and match confidence.",
      {"name_or_email": S}, required=["name_or_email"])
def lookup_vendor(ctx: ToolContext, name_or_email: str):
    v, conf = store.match_vendor(name_or_email)
    if not v:
        return {"found": False, "confidence": conf, "note": "No confident match in the vendor directory."}
    return {"found": True, "confidence": conf, "vendor": _compact(v)}


# ====================================================================== analysis
REVIEW_DAYS = 14  # stated assumption: engineer review period for a submittal


@tool("find_overdue_submittals", "Age the submittal register against today's date: which submittals are outstanding with the vendor and how late they are. Also reports rows with missing data instead of guessing.",
      {"min_days_late": {"type": "integer", "description": "only include items at least this many days late (default 0)"}},
      category="analysis")
def find_overdue_submittals(ctx: ToolContext, min_days_late: int = 0):
    t = date.fromisoformat(today())
    overdue, missing, excluded = [], [], []
    for r in store.read_register("submittals"):
        status = (r.get("Status") or "").strip()
        bic = (r.get("Ball in Court") or "").strip().lower()
        outstanding = status in ("Pending", "Revise & Resubmit") and bic == "vendor"
        if not outstanding:
            if status not in ("Approved",):
                excluded.append({"submittal": r["Submittal No"], "status": status, "ball_in_court": r.get("Ball in Court"),
                                 "why": "not with the vendor", "_source": r["_source"]})
            continue
        if not r.get("Required By"):
            missing.append({"submittal": r["Submittal No"], "vendor": r.get("Vendor"), "field": "Required By",
                            "remarks": r.get("Remarks"), "_source": r["_source"],
                            "note": "No required date in the register; look in other sources (minutes, mail) before deciding."})
            continue
        days = (t - date.fromisoformat(str(r["Required By"])[:10])).days
        if days >= min_days_late:
            overdue.append({"submittal": r["Submittal No"], "description": r["Description"], "vendor": r["Vendor"],
                            "required_by": r["Required By"], "days_late": days, "status": status,
                            "linked_activity": r.get("Linked Activity"), "remarks": r.get("Remarks"), "_source": r["_source"]})
    overdue.sort(key=lambda o: -o["days_late"])
    return {"as_of": today(), "min_days_late": min_days_late, "overdue": overdue, "missing_data": missing,
            "not_with_vendor": excluded}


# ====================================================================== actions (approval required)
def _email_reconcile(key: str):
    m = db.q1("SELECT id, date FROM mail WHERE idem_key=?", (key,))
    return {"mail_id": m["id"], "sent": m["date"]} if m else None


_REF = re.compile(r"\b([A-Z]{2,5}(?:-[A-Z]{1,4})?-\d[\w-]*)\b")


def known_contacts() -> dict[str, str]:
    """Every address Amber may write to: vendor directory, project team, anyone in the mailbox."""
    import json
    out = {str(v["Email"]).lower(): f"{v['Contact']} ({v['Vendor Name']})" for v in store.read_register("vendors")}
    pj = DATA / "project.json"
    if pj.exists():
        for c in json.loads(pj.read_text()).get("contacts", []):
            out[c["email"].lower()] = f"{c['name']} ({c['role']})"
    for m in db.q("SELECT sender, recipient FROM mail"):
        for a in (m["sender"], m["recipient"]):
            if a and a.lower() != AGENT_EMAIL:
                out.setdefault(a.lower(), a)
    return out


def _email_precheck(p: dict) -> dict:
    """Grounding guard, enforced in code: no invented recipients, refs must be real record ids."""
    to = p["to"].strip().lower()
    contacts = known_contacts()
    if to not in contacts:
        v, conf = store.match_vendor(to)
        hint = f" Did you mean {v['Email']} ({v['Contact']}, {v['Vendor Name']})?" if v else ""
        raise ToolInputError(f"'{p['to']}' is not a known project contact (vendor directory, project team or mailbox). "
                             f"Never guess addresses; use lookup_vendor.{hint}")
    m = _REF.search(p["ref"].upper())
    if not m:
        raise ToolInputError("ref must be the record id the email is about, e.g. SUB-104, PO-2041, RFI-017")
    return {**p, "to": to, "ref": m.group(1), "purpose": re.sub(r"[^a-z0-9_]+", "_", p["purpose"].lower()).strip("_")}


@tool("send_email", "Send an email from the project engineer mailbox. REQUIRES human approval: the call only queues it. "
      "Use a stable `ref` (e.g. SUB-104) and `purpose` (e.g. followup_1, escalation_1) so the same email is never sent twice.",
      {"to": S, "subject": S, "body": S, "ref": {"type": "string", "description": "record this email is about, e.g. SUB-104"},
       "purpose": {"type": "string", "description": "e.g. followup_1, escalation_1, notify_pm"},
       "reason": {"type": "string", "description": "why this email is needed (shown to the approver)"},
       "evidence": {"type": "array", "items": S, "description": "source references backing the reason"}},
      required=["to", "subject", "body", "ref", "purpose", "reason"], permission="approval", category="action",
      idem=lambda p, c: f"email:{c.job_id}:{p['to'].lower()}:{p['ref'].upper()}:{p['purpose'].lower()}",
      reconcile=_email_reconcile, precheck=_email_precheck,
      preview=lambda p: f"email to {p.get('to')}: \"{p.get('subject')}\"")
def send_email(ctx: ToolContext, to: str, subject: str, body: str, ref: str, purpose: str, approval_id: str = "",
               idem_key: str = ""):
    mid = db.new_id("M")
    db.x("INSERT INTO mail(id,folder,date,sender,recipient,subject,body,job_id,idem_key) VALUES(?,?,?,?,?,?,?,?,?)",
         (mid, "sent", today(), AGENT_EMAIL, to, subject, body, ctx.job_id, idem_key))
    db.x("INSERT INTO watches(job_id,token,reason) VALUES(?,?,?)", (ctx.job_id, to.lower(), f"emailed re {ref}"))
    db.x("INSERT INTO watches(job_id,token,reason) VALUES(?,?,?)", (ctx.job_id, ref.upper(), f"emailed re {ref}"))
    INDEX.mark_dirty()
    changed("mail")
    return {"mail_id": mid, "sent": today(), "to": to}


def _update_precheck(p: dict) -> dict:
    rec = store.get_record(p["register"], p["record_id"])
    if not rec:
        raise ToolInputError(f"record '{p['record_id']}' does not exist in {p['register']}")
    fields = [k for k in rec if not k.startswith("_")]
    if p["field"] not in fields:
        raise ToolInputError(f"field '{p['field']}' is not in {p['register']}; fields are {fields}")
    if str(rec.get(p["field"]) or "") == str(p["new_value"]):
        raise ToolInputError(f"{p['record_id']}.{p['field']} is already '{p['new_value']}'; no change needed")
    return {**p, "record_id": rec[store.REGISTERS[p["register"]][2]]}


def _tracker_reconcile(key: str):
    a = db.q1("SELECT id FROM approvals WHERE idem_key=? AND status IN ('APPROVED','EXECUTED') ORDER BY created_at DESC", (key,))
    if not a:
        return None
    c = db.q1("SELECT * FROM tracker_changes WHERE approval_id=?", (a["id"],))
    return {"change_id": c["id"], "cell": c["register"]} if c else None


@tool("update_register", "Change one field of one record in a project register (e.g. set SUB-106 Received to 2026-12-05). "
      "REQUIRES human approval. Every change is recorded with the old value so it can be reversed.",
      {"register": {"type": "string", "enum": ["submittals", "schedule", "purchase_orders", "rfis"]},
       "record_id": S, "field": S, "new_value": S,
       "reason": S, "evidence": {"type": "array", "items": S}},
      required=["register", "record_id", "field", "new_value", "reason"], permission="approval", category="action",
      idem=lambda p, c: f"update:{c.job_id}:{p['register']}:{p['record_id'].upper()}:{p['field']}:{p['new_value']}",
      reconcile=_tracker_reconcile, precheck=lambda p: _update_precheck(p),
      preview=lambda p: f"{p.get('register')}: set {p.get('record_id')}.{p.get('field')} = {p.get('new_value')}")
def update_register(ctx: ToolContext, register: str, record_id: str, field: str, new_value: str, approval_id: str = "",
                    idem_key: str = ""):
    old, cell = store.update_cell(register, record_id, field, new_value)
    cid = db.new_id("CHG")
    db.x("""INSERT INTO tracker_changes(id,job_id,register,record_id,field,old_value,new_value,approval_id,sim_date,created_at)
            VALUES(?,?,?,?,?,?,?,?,?,?)""", (cid, ctx.job_id, cell, record_id, field, old, new_value, approval_id, today(), db.now()))
    changed("context")
    return {"change_id": cid, "cell": cell, "old_value": old, "new_value": new_value}


def _po_reconcile(key: str):
    for r in store.read_register("purchase_orders"):
        if key in str(r.get("Notes") or ""):
            return {"po": r["PO No"], "_source": r["_source"]}
    return None


@tool("place_purchase_order", "Issue a purchase order to a vendor. IRREVERSIBLE commercial commitment: REQUIRES human approval.",
      {"vendor": S, "package": S, "amount_usd": {"type": "number"}, "quote_ref": S,
       "need_date": {"type": "string", "description": "YYYY-MM-DD delivery need date"},
       "reason": S, "evidence": {"type": "array", "items": S}},
      required=["vendor", "package", "amount_usd", "quote_ref", "reason"], permission="approval", category="action",
      idem=lambda p, c: f"po:{c.job_id}:{p['package'].lower()}",
      reconcile=_po_reconcile,
      preview=lambda p: f"PO to {p.get('vendor')} for {p.get('package')}: USD {p.get('amount_usd'):,.0f}")
def place_purchase_order(ctx: ToolContext, vendor: str, package: str, amount_usd: float, quote_ref: str,
                         need_date: str | None = None, approval_id: str = "", idem_key: str = ""):
    existing = [r["PO No"] for r in store.read_register("purchase_orders")]
    n = max(int(re.sub(r"\D", "", p) or 0) for p in existing) + 1
    po = f"PO-{n}"
    ref = store.append_row("purchase_orders", {
        "PO No": po, "Vendor": vendor, "Item": package, "Qty": 1, "Unit": "lot", "Qty Delivered": 0,
        "Need Date": need_date, "Promised Date": "", "Value (USD)": amount_usd, "Status": "Issued",
        "Notes": f"Quote {quote_ref}; issued by Amber on approval {approval_id} [{idem_key}]"})
    changed("context")
    return {"po": po, "_source": ref}


# ====================================================================== control (auto)
@tool("wait_for_reply", "Hold this step open until a reply arrives from a sender about a reference, or the timeout passes (simulated days). "
      "The job sleeps meanwhile and is woken by the reply or the timeout.",
      {"from_email": S, "ref": S, "timeout_days": {"type": "integer"}, "reason": S},
      required=["from_email", "ref"], permission="auto", category="control")
def wait_for_reply(ctx: ToolContext, from_email: str, ref: str, timeout_days: int = WAIT_DEFAULT_DAYS, reason: str = ""):
    existing = db.q1("SELECT * FROM waits WHERE job_id=? AND lower(from_email)=? AND upper(ref)=? AND status='OPEN'",
                     (ctx.job_id, from_email.lower(), ref.upper()))
    if existing:
        return {"wait_id": existing["id"], "status": "already waiting", "deadline": existing["deadline_sim"]}
    wid = db.new_id("W")
    deadline = add_days(today(), max(1, timeout_days))
    db.x("INSERT INTO waits(id,job_id,task_id,from_email,ref,reason,deadline_sim,status,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
         (wid, ctx.job_id, ctx.task_id, from_email.lower(), ref.upper(), reason, deadline, "OPEN", db.now()))
    for tok in (from_email.lower(), ref.upper()):
        db.x("INSERT INTO watches(job_id,token,reason) VALUES(?,?,?)", (ctx.job_id, tok, f"waiting for reply re {ref}"))
    audit("wait_registered", f"Waiting for {from_email} re {ref} until {deadline}", job_id=ctx.job_id, task_id=ctx.task_id)
    return {"wait_id": wid, "deadline": deadline}


@tool("watch_for", "Subscribe this job to future events (emails, documents, schedule changes) that mention any of these tokens, e.g. ['RFI-017', 'PO-2041'].",
      {"tokens": {"type": "array", "items": S}, "reason": S}, required=["tokens"], permission="auto", category="control")
def watch_for(ctx: ToolContext, tokens: list, reason: str = ""):
    for tok in tokens:
        db.x("INSERT INTO watches(job_id,token,reason) VALUES(?,?,?)", (ctx.job_id, str(tok).strip(), reason))
    return {"watching": tokens}


@tool("ask_human", "Ask the project manager a question when information is missing or a judgement call is theirs. The step waits for the answer.",
      {"question": S, "context": {"type": "string", "description": "what you checked and why you need this"},
       "options": {"type": "array", "items": S}}, required=["question", "context"], permission="auto", category="control")
def ask_human(ctx: ToolContext, question: str, context: str, options: list | None = None):
    from ..amber import approvals
    return approvals.ask(ctx.job_id, ctx.task_id, question, context, options)


@tool("save_document", "Save a draft or report into the project workspace (reversible, no approval needed).",
      {"title": S, "content": {"type": "string", "description": "markdown"}}, required=["title", "content"],
      permission="auto", category="action")
def save_document(ctx: ToolContext, title: str, content: str):
    folder = DATA / "workspace"
    folder.mkdir(exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_")[:60]
    path = folder / f"{ctx.job_id}_{slug}.md"
    path.write_text(f"# {title}\n\n{content}")
    INDEX.mark_dirty()
    return {"path": str(path.relative_to(DATA))}
