"""Offline tests of Amber's safety-critical machinery (no Groq calls).

Covers: approval gating, deduplication, re-approval on changed payloads, crash
reconciliation in the action ledger, wait/reply routing, timeouts, the specialists'
calculations and specialist-disagreement handling.

Run:  .venv/bin/python -m tests.test_core
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="amber_test_"))
shutil.copytree(ROOT / "data" / "project_alpha", TMP / "data")
os.environ["AMBER_DATA"] = str(TMP / "data")
os.environ["AMBER_STATE"] = str(TMP / "state")
(TMP / "state").mkdir()
os.environ["GROQ_API_KEY"] = ""  # make sure nothing reaches the network
shutil.copytree(ROOT / "state" / "embed_cache", TMP / "state" / "embed_cache", dirs_exist_ok=True) \
    if (ROOT / "state" / "embed_cache").exists() else None

from backend import db  # noqa: E402
from backend.amber import approvals, inbox, jobs, ledger, worker  # noqa: E402
from backend.amber import events  # noqa: E402
from backend.amber.validator import cross_check  # noqa: E402
from backend.specialists import mocks, technical_compliance  # noqa: E402,F401
from backend.tools import project_tools  # noqa: E402,F401
from backend.tools.registry import ToolContext, call, inject_fault  # noqa: E402

db.init()
inbox.set_waker(lambda job_id: None)  # no background runner in tests
PASSED = []


def check(name, cond, detail=""):
    if not cond:
        print(f"FAIL  {name}  {detail}")
        sys.exit(1)
    PASSED.append(name)
    print(f"ok    {name}")


job = jobs.create("test job")
jobs.add_task(job["id"], "T1", "step", "", [], [], "plan")
ctx = ToolContext(job["id"], f"{job['id']}:T1")
EMAIL = {"to": "s.okafor@abcelectricals.example", "subject": "SUB-104 overdue", "body": "Please submit.",
         "ref": "SUB-104", "purpose": "followup_1", "reason": "13 days late"}

# ---- context and analysis
od = call("find_overdue_submittals", {"min_days_late": 7}, ctx)
ids = {o["submittal"] for o in od["overdue"]}
check("overdue submittals found", ids == {"SUB-104", "SUB-106", "SUB-107", "SUB-109"}, ids)
check("missing required date reported, not guessed", [m["submittal"] for m in od["missing_data"]] == ["SUB-108"])
check("engineer-held submittal excluded", any(x["submittal"] == "SUB-103" for x in od["not_with_vendor"]))
v = call("lookup_vendor", {"name_or_email": "Safeguard Fire Protection"}, ctx)
check("fuzzy vendor match", v["found"] and v["vendor"]["Vendor Name"] == "SafeGuard Fire", v)
hits = call("search_documents", {"query": "SUB-108 UPS product data due"}, ctx)["hits"]
check("retrieval finds the OAC minutes for the missing date", any("minutes" in h["source"] for h in hits[:3]))

# ---- approval gate + dedup
r1 = call("send_email", EMAIL, ctx)
check("email is queued, not sent", r1["status"] == "PENDING_APPROVAL" and db.q1("SELECT COUNT(*) n FROM mail WHERE folder='sent' AND job_id=?", (job["id"],))["n"] == 0)
r2 = call("send_email", EMAIL, ctx)
check("same request reuses the pending approval", r2["approval_id"] == r1["approval_id"])
r3 = call("send_email", {**EMAIL, "body": "Please submit ASAP."}, ctx)
check("revised pending request supersedes the old one", r3["approval_id"] != r1["approval_id"]
      and approvals.get(r1["approval_id"])["status"] == "SUPERSEDED")
approvals.decide(r3["approval_id"], "approve")
worker.execute_approved(job["id"])
sent = db.q("SELECT * FROM mail WHERE folder='sent' AND job_id=?", (job["id"],))
check("approved email sent exactly once", len(sent) == 1 and approvals.get(r3["approval_id"])["status"] == "EXECUTED")
worker.execute_approved(job["id"])
check("re-running execution does not resend", len(db.q("SELECT * FROM mail WHERE folder='sent' AND job_id=?", (job["id"],))) == 1)
r4 = call("send_email", {**EMAIL, "body": "Third version"}, ctx)
check("a sent email is never re-proposed", r4["status"] == "ALREADY_DONE")

# ---- approved-then-changed needs re-approval
upd = {"register": "submittals", "record_id": "SUB-106", "field": "Received", "new_value": "2026-12-05", "reason": "vendor submitted"}
a1 = call("update_register", upd, ctx)
approvals.decide(a1["approval_id"], "approve")
a2 = call("update_register", {**upd, "reason": "vendor submitted (portal)"}, ctx)
check("reason-only change keeps the approval", a2["status"] == "APPROVED")
worker.execute_approved(job["id"])
from backend.context import store  # noqa: E402
check("register updated and change recorded", store.get_record("submittals", "SUB-106")["Received"] == "2026-12-05"
      and db.q1("SELECT old_value FROM tracker_changes WHERE record_id='SUB-106'") is not None)
po = {"vendor": "Northstar Electric", "package": "480V switchgear", "amount_usd": 499300, "quote_ref": "NE-Q-7713", "reason": "best"}
p1 = call("place_purchase_order", po, ctx)
approvals.decide(p1["approval_id"], "approve")
p2 = call("place_purchase_order", {**po, "amount_usd": 520000}, ctx)
check("approved action changed by Amber needs approval again", p2["status"] == "PENDING_APPROVAL"
      and approvals.get(p1["approval_id"])["status"] == "SUPERSEDED")

# ---- crash between side effect and ledger write -> reconcile, don't repeat
key = "email:test:crash@example.com:SUB-999:followup_1"
db.x("INSERT INTO ledger(idem_key,job_id,tool,payload_hash,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
     (key, job["id"], "send_email", "h", "INTENDED", db.now(), db.now()))
db.x("INSERT INTO mail(id,folder,date,sender,recipient,subject,body,job_id,idem_key) VALUES('M-CRASH','sent','2026-12-03','pe','crash@example.com','s','b',?,?)",
     (job["id"], key))
performed = []
res, executed = ledger.run(key, job_id=job["id"], tool="send_email", payload_hash="h",
                           perform=lambda: performed.append(1), reconcile=project_tools._email_reconcile)
check("interrupted action reconciled from outbox, not repeated", not performed and not executed and res["mail_id"] == "M-CRASH")

# a real crash: the process dies right after sending, before recording it
crash_script = f"""
import os, sys
sys.path.insert(0, {str(ROOT)!r})
os.environ.update(AMBER_DATA={str(TMP / 'data')!r}, AMBER_STATE={str(TMP / 'state')!r}, GROQ_API_KEY='')
from backend import db
from backend.amber import approvals, inbox, worker
from backend.tools import project_tools
inbox.set_waker(lambda j: None)
db.kv_set('crash_mode', 'after_next_action')
worker.execute_approved({job['id']!r})
"""
apr = call("send_email", {**EMAIL, "to": "lena.hart@polarflow.example", "ref": "SUB-106"}, ctx)
approvals.decide(apr["approval_id"], "approve")
proc = subprocess.run([sys.executable, "-c", crash_script], capture_output=True, text=True)
check("process really died mid-action", proc.returncode == 3, proc.stderr[-400:])
check("ledger left INTENDED after crash", ledger.get(approvals.get(apr["approval_id"])["idem_key"])["status"] == "INTENDED")
worker.execute_approved(job["id"])
n = db.q1("SELECT COUNT(*) n FROM mail WHERE folder='sent' AND recipient='lena.hart@polarflow.example'")["n"]
check("after restart the email exists exactly once", n == 1, n)

# ---- waits, replies, timeouts
w = call("wait_for_reply", {"from_email": "pnair@halden-gen.example", "ref": "SUB-107", "timeout_days": 3}, ctx)
w2 = call("wait_for_reply", {"from_email": "pnair@halden-gen.example", "ref": "SUB-107", "timeout_days": 3}, ctx)
check("duplicate wait not created", w2["wait_id"] == w["wait_id"])
call("wait_for_reply", {"from_email": "o.haddad@gridlink.example", "ref": "SUB-108", "timeout_days": 2}, ctx)
events.advance(1)   # day 1: Halden replies (scenario)
check("scenario reply resolves the wait", db.q1("SELECT status FROM waits WHERE id=?", (w["wait_id"],))["status"] == "RESOLVED")
events.advance(2)
check("no reply -> timeout routed to the job", db.q1("SELECT status FROM waits WHERE ref='SUB-108'")["status"] == "TIMEOUT"
      and any(e.get("type") == "timeout" for e in inbox.pending(job["id"])))
reasons = events.apply_to_job(job["id"], inbox.pending(job["id"]))
check("inbox events become replan reasons", any("Reply from pnair" in r for r in reasons) and any("timed out" in r for r in reasons))

# ---- tool outage -> automatic retries
inject_fault("read_register", 2)
rr = call("read_register", {"register": "rfis"}, ctx)
check("transient outage recovered by retry", rr.get("count") == 3)
inject_fault("read_register", 5)
rr = call("read_register", {"register": "rfis"}, ctx)
check("persistent outage reported as retryable", rr.get("retryable") is True)

# ---- specialists + disagreement handling
call("consult_procurement", {"package": "480V switchgear", "budget_usd": 500000}, ctx)
bids = {b["vendor"]: b for b in db.loads(db.q1("SELECT output_json FROM specialist_calls WHERE agent='procurement'")["output_json"])["data"]["bids"]}
check("bid leveling adds excluded start-up cost", bids["Northstar Electric"]["leveled_price"] == 499300.0, bids["Northstar Electric"])
events.advance(2)   # day 5: Voltline emails a price revision (scenario)
call("consult_procurement", {"package": "480V switchgear", "budget_usd": 500000}, ctx)
latest = db.loads(db.q1("SELECT output_json FROM specialist_calls WHERE agent='procurement' ORDER BY created_at DESC")["output_json"])
vol = next(b for b in latest["data"]["bids"] if b["vendor"] == "Voltline Power Systems")
check("procurement picks up the price revision emailed after the quote", vol["price"] == 456000.0 and "price_revision" in vol, vol)
db.x("UPDATE jobs SET instruction=? WHERE id=?", ("Test scenario: Meridian drawings approved on 2027-03-15", job["id"]))
call("consult_schedule", {"mode": "delivery_options", "options": [{"vendor": "Northstar Electric", "lead_time_weeks": 16},
                                                                 {"vendor": "Meridian Switchgear Co.", "lead_time_weeks": 20,
                                                                  "lead_time_basis": "after approved drawings", "approved_drawings_date": "2027-03-15"}]}, ctx)
# Inject an erroneous specialist claim to exercise conflict recovery. Production
# procurement no longer declares unverified delivery lead times acceptable.
mocks.record(ctx, "procurement", "review", {}, {
    "summary": "Deliberately wrong test claims", "confidence": 0.7,
    "assessments": [{"subject": name, "aspect": "delivery", "stance": "positive",
                     "claim": "Delivery acceptable (test fixture)", "evidence": []}
                    for name in ("Northstar Electric", "Meridian Switchgear Co.")], "data": {}})
notes = cross_check(job["id"], ctx.task_id)
conf = db.q("SELECT subject, aspect, status FROM conflicts WHERE job_id=?", (job["id"],))
check("delivery disagreements detected", {(c["subject"], c["aspect"]) for c in conf} >= {("Northstar Electric", "delivery"),
                                                                                        ("Meridian Switchgear Co.", "delivery")}, conf)
check("resolved on evidence after reassessment", all(c["status"] == "RESOLVED" for c in conf), conf)
check("conflict is handled once", cross_check(job["id"], ctx.task_id) == [])

print(f"\nall {len(PASSED)} checks passed")
shutil.rmtree(TMP, ignore_errors=True)
