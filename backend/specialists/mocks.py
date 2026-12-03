"""Mock specialists: deterministic, built on the sample data, with the same interface and
output envelope as the real agent. They're deliberately a bit naive in the ways real
specialists can be (Procurement trusts vendors' own compliance claims and assumes any lead
time is fine), which is what gives Amber disagreements to catch."""
from __future__ import annotations

import re
from datetime import date, timedelta

from .. import db
from ..clock import today
from ..config import DATA
from ..context import store
from ..context.search import read_document
from ..tools.registry import ToolContext, tool
from .base import canonical_subject, record, specialist

S = {"type": "string"}

# ====================================================================== vendor discovery
specialist("vendor_discovery", "Vendor Discovery Agent", False,
           "Finds qualified vendors for a package in the vendor directory and locates their quotations.",
           {"package": "e.g. switchgear"}, "vendors with contacts, rating and quote document (or missing)")


@tool("consult_vendor_discovery", "SPECIALIST (mock): Vendor Discovery Agent. Finds vendors for a package and locates their quotations.",
      {"package": {"type": "string", "description": "e.g. switchgear"}}, required=["package"], category="specialist")
def consult_vendor_discovery(ctx: ToolContext, package: str):
    quotes = sorted((DATA / "procurement" / "quotes").glob("*.pdf"))
    quote_text = {str(q.relative_to(DATA)): read_document(str(q.relative_to(DATA)))[0]["text"] for q in quotes}
    vendors, missing = [], []
    for v in store.read_register("vendors"):
        if package.lower() not in str(v["Packages"]).lower():
            continue
        q = next((p for p, t in quote_text.items() if v["Vendor Name"].split()[0].lower() in t.lower()), None)
        row = {"vendor": v["Vendor Name"], "email": v["Email"], "contact": v["Contact"], "rating": v["Rating"],
               "quote_doc": q, "_source": v["_source"]}
        (vendors if q else missing).append(row)
    result = {
        "summary": f"{len(vendors)} vendor(s) with quotes for '{package}'; {len(missing)} qualified vendor(s) without a quote.",
        "confidence": 0.9,
        "assessments": [],
        "data": {"vendors": vendors, "qualified_without_quote": missing},
    }
    return record(ctx, "vendor_discovery", "discover", {"package": package}, result)


# ====================================================================== procurement
specialist("procurement", "Procurement Agent", False,
           "Levels bids: price, exclusions, lead time, commercial terms, budget fit. Uses vendors' own compliance declarations.",
           {"package": "package name", "budget_usd": "budget", "quote_paths": "quote documents"},
           "bid leveling table, ranking and a recommended vendor")


def _money(s: str) -> float | None:
    m = re.search(r"USD\s*([\d,]+)", s)
    return float(m.group(1).replace(",", "")) if m else None


def parse_quote(path: str) -> dict:
    text = " ".join(p["text"] for p in read_document(path))
    flat = re.sub(r"\s+", " ", text)
    title = read_document(path)[0]["text"].splitlines()[0]
    vendor = canonical_subject(title.split(" - ")[0])
    price = _money(re.search(r"Total price[^U]*USD\s*[\d,]+", flat).group(0)) if re.search(r"Total price[^U]*USD", flat) else None
    excl = re.search(r"Excluded - available at USD\s*([\d,]+)", flat)
    lead = re.search(r"Lead time (\d+) weeks", flat)
    warranty = re.search(r"Warranty (\d+ months[^|]*?)(?= Parameter| Technical|$)", flat)
    qno = re.search(r"Quotation (\S+)", title)
    claim = re.search(r"Cover letter: (.*?)(?= Commercial)", flat)
    return {"vendor": vendor, "quote_no": qno.group(1) if qno else None, "doc": path, "price": price,
            "excluded_extras": float(excl.group(1).replace(",", "")) if excl else 0.0,
            "lead_time_weeks": int(lead.group(1)) if lead else None,
            "lead_time_basis": "after approved drawings" if "after approved drawings" in flat else "after order",
            "warranty": warranty.group(1).strip() if warranty else None,
            "compliance_claim": claim.group(1).strip() if claim else ""}


@tool("consult_procurement", "SPECIALIST (mock): Procurement Agent. Levels the bids (price + exclusions, terms, lead time), checks budget, ranks and recommends.",
      {"package": S, "budget_usd": {"type": "number"},
       "quote_paths": {"type": "array", "items": S, "description": "quote documents; default: all in procurement/quotes"}},
      required=["package", "budget_usd"], category="specialist")
def consult_procurement(ctx: ToolContext, package: str, budget_usd: float, quote_paths: list | None = None):
    paths = quote_paths or [str(p.relative_to(DATA)) for p in sorted((DATA / "procurement" / "quotes").glob("*.pdf"))]
    bids, assessments = [], []
    for p in paths:
        b = parse_quote(p)
        # price revisions that arrived by email after the quote
        for m in db.q("SELECT * FROM mail WHERE folder='inbox' ORDER BY date"):
            v, conf = store.match_vendor(m["sender"])
            if v and v["Vendor Name"] == b["vendor"] and "revised to" in m["body"].lower():
                newp = _money(m["body"])
                if newp:
                    b["price_revision"] = {"from": b["price"], "to": newp, "source": f"mail {m['id']}", "date": m["date"]}
                    b["price"] = newp
        b["leveled_price"] = (b["price"] or 0) + b["excluded_extras"]
        b["within_budget"] = b["leveled_price"] <= budget_usd
        declares = "compl" in b["compliance_claim"].lower()
        bids.append(b)
        ev = [{"ref": f"{p} p.1", "quote": b["compliance_claim"], "verified": True}]
        assessments.append({"subject": b["vendor"], "aspect": "technical_compliance",
                            "stance": "positive" if declares else "uncertain",
                            "claim": f"Vendor declares: \"{b['compliance_claim']}\"", "evidence": ev})
        assessments.append({"subject": b["vendor"], "aspect": "delivery", "stance": "positive",
                            "claim": f"Lead time {b['lead_time_weeks']} weeks {b['lead_time_basis']}; standard for this equipment.",
                            "evidence": [{"ref": f"{p} p.1", "quote": f"{b['lead_time_weeks']} weeks", "verified": True}]})
        assessments.append({"subject": b["vendor"], "aspect": "commercial",
                            "stance": "positive" if b["within_budget"] else "negative",
                            "claim": f"Leveled price USD {b['leveled_price']:,.0f} vs budget USD {budget_usd:,.0f}",
                            "evidence": [{"ref": f"{p} p.1", "quote": f"{b['price']:,.0f}" if b["price"] else "", "verified": True}]})
    ranked = sorted([b for b in bids if b["within_budget"]], key=lambda b: b["leveled_price"])
    rec = ranked[0]["vendor"] if ranked else None
    result = {
        "summary": (f"Recommend {rec} at leveled USD {ranked[0]['leveled_price']:,.0f} (lowest within budget, vendor-declared compliant)."
                    if rec else "No bid within budget."),
        "confidence": 0.7,
        "assessments": assessments,
        "data": {"bids": bids, "ranking": [b["vendor"] for b in ranked], "recommended": rec, "budget_usd": budget_usd,
                 "basis": "price + excluded extras; technical compliance taken from vendor declarations (not verified)"},
    }
    return record(ctx, "procurement", "level_bids", {"package": package, "budget_usd": budget_usd, "quote_paths": paths}, result)


def procurement_reassess(ctx, subject: str, aspect: str, opposing: dict) -> dict:
    """Mock behaviour when challenged: it knows its compliance/delivery views were unverified."""
    if aspect in ("technical_compliance", "delivery"):
        stance, claim = "uncertain", (f"Withdrawn: my {aspect.replace('_', ' ')} view on {subject} came from the vendor's own "
                                      "statements and was not independently checked. Defer to the specialist with verified evidence.")
    else:
        stance, claim = "positive", "Commercial position unchanged."
    out = {"summary": claim, "confidence": 0.8, "assessments": [{"subject": subject, "aspect": aspect, "stance": stance,
                                                                  "claim": claim, "evidence": []}], "data": {}}
    return record(ctx, "procurement", "reassess", {"subject": subject, "aspect": aspect, "opposing": opposing}, out)


# ====================================================================== schedule
specialist("schedule", "Schedule Intelligence Agent", False,
           "Critical-path reasoning over the project schedule: submittal risk, delivery options vs need dates, and impact of activity slips.",
           {"mode": "submittal_risk | delivery_options | activity_delay"},
           "per-item delay, float consumed, completion impact and downstream activities")

REVIEW_DAYS = 14


def _sched() -> dict[str, dict]:
    return {r["Activity ID"]: r for r in store.read_register("schedule")}


def _succ(sched: dict) -> dict[str, list[str]]:
    s: dict[str, list[str]] = {}
    for aid, r in sched.items():
        for p in re.split(r"[;,]\s*", str(r.get("Predecessors") or "")):
            p = p.strip()
            if p in sched:
                s.setdefault(p, []).append(aid)
    return s


def _downstream(aid: str, sched: dict) -> list[str]:
    succ, seen, order, stack = _succ(sched), set(), [], [aid]
    while stack:
        for n in succ.get(stack.pop(), []):
            if n not in seen:
                seen.add(n)
                order.append(n)
                stack.append(n)
    return order


def _d(s) -> date:
    return date.fromisoformat(str(s)[:10])


def _impact(aid: str, delay_days: int, sched: dict) -> dict:
    a = sched[aid]
    tf = int(a.get("Total Float (d)") or 0)
    completion = max(0, delay_days - tf)
    chain = _downstream(aid, sched)
    return {"activity": aid, "name": a["Activity Name"], "delay_days": delay_days, "total_float_days": tf,
            "critical": a.get("Critical") == "Y", "completion_impact_days": completion,
            "downstream": [f"{c} {sched[c]['Activity Name']}" for c in chain][:8],
            "risk": "HIGH" if completion > 0 else ("MEDIUM" if delay_days > 0 else "LOW"),
            "_source": a["_source"]}


@tool("consult_schedule", "SPECIALIST (mock): Schedule Intelligence Agent. Modes: "
      "submittal_risk (submittal_ids, optional expected_dates {SUB-x: YYYY-MM-DD}); "
      "delivery_options (options [{vendor, lead_time_weeks}], need_activity default PROC-111, order_date default PROC-110 finish); "
      "activity_delay (activity_id, new_finish).",
      {"mode": {"type": "string", "enum": ["submittal_risk", "delivery_options", "activity_delay"]},
       "submittal_ids": {"type": "array", "items": S}, "expected_dates": {"type": "object"},
       "options": {"type": "array", "items": {"type": "object"}}, "need_activity": S, "order_date": S,
       "activity_id": S, "new_finish": S},
      required=["mode"], category="specialist")
def consult_schedule(ctx: ToolContext, mode: str, submittal_ids: list | None = None, expected_dates: dict | None = None,
                     options: list | None = None, need_activity: str | None = None, order_date: str | None = None,
                     activity_id: str | None = None, new_finish: str | None = None):
    sched = _sched()
    assessments, data = [], {}
    if mode == "submittal_risk":
        subs = {r["Submittal No"]: r for r in store.read_register("submittals")}
        rows = []
        for sid in submittal_ids or []:
            s = subs.get(sid.upper())
            if not s or s.get("Linked Activity") not in sched:
                rows.append({"submittal": sid, "error": "unknown submittal or no linked activity"})
                continue
            exp = (expected_dates or {}).get(sid) or today()
            approval = _d(exp) + timedelta(days=REVIEW_DAYS)
            act = sched[s["Linked Activity"]]
            delay = max(0, (approval - _d(act["Start"])).days)
            imp = _impact(s["Linked Activity"], delay, sched)
            rows.append({"submittal": sid, "expected_submission": exp, "projected_approval": approval.isoformat(),
                         "activity_start": act["Start"], **imp})
            assessments.append({"subject": sid, "aspect": "schedule_risk",
                                "stance": "negative" if imp["risk"] == "HIGH" else ("uncertain" if imp["risk"] == "MEDIUM" else "positive"),
                                "claim": f"{sid} -> {imp['activity']} start slips {delay}d vs {imp['total_float_days']}d float; completion impact {imp['completion_impact_days']}d",
                                "evidence": [{"ref": imp["_source"], "quote": act["Activity Name"], "verified": True},
                                             {"ref": s["_source"], "quote": sid, "verified": True}]})
        rows.sort(key=lambda r: -r.get("completion_impact_days", 0))
        data = {"assumption": f"engineer review takes {REVIEW_DAYS} days after submission; unknown submission dates assumed today",
                "items": rows}
        summary = f"{sum(1 for r in rows if r.get('risk') == 'HIGH')} HIGH, {sum(1 for r in rows if r.get('risk') == 'MEDIUM')} MEDIUM risk of {len(rows)} submittals."
    elif mode == "delivery_options":
        need_id = need_activity or "PROC-111"
        need = _d(sched[need_id]["Finish"])
        od = _d(order_date or sched["PROC-110"]["Finish"])
        rows = []
        for o in options or []:
            weeks = int(o.get("lead_time_weeks") or 0)
            deliv = od + timedelta(weeks=weeks)
            late = (deliv - need).days
            latest = need - timedelta(weeks=weeks)
            vendor = canonical_subject(str(o.get("vendor", "")))
            rows.append({"vendor": vendor, "lead_time_weeks": weeks, "order_date": od.isoformat(), "delivery": deliv.isoformat(),
                         "need_date": need.isoformat(), "days_late": max(0, late), "latest_order_date": latest.isoformat()})
            assessments.append({"subject": vendor, "aspect": "delivery", "stance": "negative" if late > 0 else "positive",
                                "claim": (f"Ordered {od}, {weeks} wk lead time delivers {deliv}, {late}d after the {need} need date; must order by {latest}."
                                          if late > 0 else f"Ordered {od}, delivers {deliv}, {-late}d before need date {need}. Latest order date {latest}."),
                                "evidence": [{"ref": sched[need_id]["_source"], "quote": sched[need_id]["Activity Name"], "verified": True}]})
        data = {"need_activity": need_id, "items": rows}
        summary = f"{sum(r['days_late'] > 0 for r in rows)} of {len(rows)} options miss the {need} need date if ordered {od}."
    else:
        if not activity_id or activity_id not in sched or not new_finish:
            raise ValueError("activity_delay needs a known activity_id and new_finish")
        delay = (_d(new_finish) - _d(sched[activity_id]["Finish"])).days
        imp = _impact(activity_id, delay, sched)
        data = {"items": [imp]}
        assessments.append({"subject": activity_id, "aspect": "schedule_risk",
                            "stance": "negative" if imp["risk"] == "HIGH" else ("uncertain" if delay > 0 else "positive"),
                            "claim": f"{activity_id} slips {delay}d against {imp['total_float_days']}d float: completion impact {imp['completion_impact_days']}d",
                            "evidence": [{"ref": imp["_source"], "quote": imp["name"], "verified": True}]})
        summary = f"{activity_id} +{delay}d -> completion impact {imp['completion_impact_days']}d ({imp['risk']})."
    result = {"summary": summary, "confidence": 0.95, "assessments": assessments, "data": data}
    return record(ctx, "schedule", mode, {"mode": mode, "submittal_ids": submittal_ids, "options": options,
                                          "activity_id": activity_id, "new_finish": new_finish}, result)


# ====================================================================== communication
specialist("communication", "Communication Agent", False,
           "Drafts vendor follow-ups / escalations in house style and extracts commitments (dates, amounts, references) from replies.",
           {"mode": "draft_followup | draft_escalation | extract_commitments"}, "email draft or extracted commitments")

_DATE = re.compile(r"\b(20\d\d-\d\d-\d\d)\b")


@tool("consult_communication", "SPECIALIST (mock): Communication Agent. draft_followup / draft_escalation (recipient_name, ref, details) "
      "or extract_commitments (text) -> dates, amounts and references promised in a message.",
      {"mode": {"type": "string", "enum": ["draft_followup", "draft_escalation", "extract_commitments"]},
       "recipient_name": S, "ref": S, "details": S, "text": S}, required=["mode"], category="specialist")
def consult_communication(ctx: ToolContext, mode: str, recipient_name: str = "", ref: str = "", details: str = "", text: str = ""):
    if mode == "extract_commitments":
        dates = _DATE.findall(text)
        amounts = re.findall(r"USD\s*[\d,]+", text)
        refs = sorted(set(re.findall(r"\b(?:SUB|PO|RFI|QT-VL|NE-Q|MSC)-[\w-]+\b", text)))
        data = {"dates": dates, "amounts": amounts, "refs": refs,
                "slip_language": bool(re.search(r"\b(slip|moves|delay|revised|now)\b", text, re.I))}
        summary = f"Found dates {dates}, amounts {amounts}, refs {refs}."
    else:
        first = (recipient_name or "there").split()[0]
        if mode == "draft_followup":
            subject = f"{ref}: submittal overdue - please confirm submission date"
            body = (f"Hi {first},\n\n{ref} is now overdue. {details}\n\nPlease reply with the date you will submit it, "
                    f"and let us know of anything that could affect fabrication or delivery.\n\nThanks,\nProject Engineer, Project Alpha")
        else:
            subject = f"ESCALATION - {ref}: no response, schedule at risk"
            body = (f"Hi {first},\n\nWe have not received a response on {ref}. {details}\n\nThis now affects the project schedule. "
                    f"Please confirm a submission date by return, or let us know who we should speak to.\n\nRegards,\nProject Engineer, Project Alpha")
        data = {"subject": subject, "body": body}
        summary = f"Drafted {mode.replace('draft_', '')} for {ref}."
    result = {"summary": summary, "confidence": 0.9, "assessments": [], "data": data}
    return record(ctx, "communication", mode, {"mode": mode, "ref": ref}, result)
