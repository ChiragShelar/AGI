"""Technical Compliance Agent (the real vertical agent).

Checks a vendor submission (quote / product data / shop drawings) against a specification,
clause by clause. Its rules of evidence:
- every verdict must quote the spec clause and the vendor text it relied on;
- quotes are checked against the source documents; a deviation whose quotes can't be found
  is downgraded to UNCLEAR (no hallucinated non-compliance, no hallucinated compliance);
- the overall verdict is computed from verified items, not taken from the model.
"""
from __future__ import annotations

from ..context.search import read_document
from ..llm import LLM_CLIENT
from ..tools.registry import ToolContext, tool
from .base import canonical_subject, record, specialist, verify_quote

specialist("technical_compliance", "Technical Compliance Agent", True,
           "Reviews a vendor submission against a specification clause by clause and returns verified evidence for every deviation.",
           {"spec_path": "specification document", "vendor_doc_path": "vendor quote / submittal", "focus": "optional clauses or dispute to re-check"},
           "overall verdict (COMPLIANT / NON_COMPLIANT / INCOMPLETE), per-clause items with spec and vendor quotes")

SYSTEM = """You are a senior electrical engineer doing a technical compliance review of a vendor submission against a project specification.
Rules:
- Review every requirement clause in the specification that the vendor's offer can be checked against (technical clauses, plus warranty and inclusions).
- For each clause give: clause id, the requirement, what the vendor offers, and a verdict:
  COMPLIES | DEVIATES | UNCLEAR (vendor text is ambiguous / offers alternatives) | NOT_ADDRESSED (vendor is silent).
- spec_quote and vendor_quote MUST be short exact substrings copied from the documents (no paraphrase). Use "" if the vendor is silent.
- Do not trust the vendor's own claims of compliance in cover letters: judge only on the technical data.
- Do not assess price or delivery dates; another specialist does that.
Return JSON: {"vendor": str, "items": [{"clause": str, "requirement": str, "offered": str, "verdict": str,
"spec_quote": str, "vendor_quote": str, "note": str}], "summary": str}"""


@tool("consult_technical_compliance",
      "SPECIALIST (real): Technical Compliance Agent. Checks a vendor submission/quote against a specification clause by clause, with verified evidence. "
      "Use `focus` to re-check specific clauses or a disputed claim.",
      {"spec_path": {"type": "string", "description": "e.g. specs/26_24_13_low_voltage_switchgear.pdf"},
       "vendor_doc_path": {"type": "string", "description": "e.g. procurement/quotes/quote_voltline.pdf"},
       "focus": {"type": "string", "description": "optional: clauses or a disputed claim to re-check"}},
      required=["spec_path", "vendor_doc_path"], category="specialist")
def consult_technical_compliance(ctx: ToolContext, spec_path: str, vendor_doc_path: str, focus: str | None = None):
    spec_pages = read_document(spec_path)
    vendor_pages = read_document(vendor_doc_path)
    spec_text = "\n".join(f"[{p['ref']}] {p['text']}" for p in spec_pages)
    vendor_text = "\n".join(f"[{p['ref']}] {p['text']}" for p in vendor_pages)
    user = f"SPECIFICATION ({spec_path}):\n{spec_text}\n\nVENDOR SUBMISSION ({vendor_doc_path}):\n{vendor_text}"
    if focus:
        user += f"\n\nRE-CHECK REQUEST: {focus}\nRe-examine the relevant clauses carefully and report what the documents actually say."
    out = LLM_CLIENT.json("reason", SYSTEM, user, job_id=ctx.job_id, task_id=ctx.task_id,
                          purpose="technical compliance review", max_tokens=6000)

    items = []
    for it in out.get("items", []):
        verdict = str(it.get("verdict", "UNCLEAR")).upper()
        spec_ok = verify_quote(it.get("spec_quote", ""), spec_text)
        vend_ok = verify_quote(it.get("vendor_quote", ""), vendor_text) if it.get("vendor_quote") else verdict == "NOT_ADDRESSED"
        verified = spec_ok and vend_ok
        if verdict in ("DEVIATES", "COMPLIES") and not verified:
            it["note"] = (it.get("note", "") + " [quotes not found in source documents; downgraded to UNCLEAR]").strip()
            verdict = "UNCLEAR"
        it.update(verdict=verdict, verified=verified)
        items.append(it)

    deviations = [i for i in items if i["verdict"] == "DEVIATES"]
    unclear = [i for i in items if i["verdict"] in ("UNCLEAR", "NOT_ADDRESSED")]
    overall = "NON_COMPLIANT" if deviations else ("INCOMPLETE" if unclear else ("COMPLIANT" if items else "INCOMPLETE"))
    vendor = canonical_subject(out.get("vendor") or vendor_doc_path)

    def ev(i):
        return [{"ref": spec_path, "quote": i.get("spec_quote", ""), "verified": i["verified"]},
                {"ref": vendor_doc_path, "quote": i.get("vendor_quote", ""), "verified": i["verified"]}]

    if overall == "NON_COMPLIANT":
        claim = "Deviates from spec: " + "; ".join(f"{i['clause']} requires {i['requirement']}, offered {i['offered']}" for i in deviations)
        evidence = [e for i in deviations for e in ev(i)]
        stance = "negative"
    elif overall == "COMPLIANT":
        claim, evidence, stance = f"All {len(items)} checked clauses comply (verified against source text).", [], "positive"
    else:
        claim = "Cannot confirm: " + "; ".join(f"{i['clause']} {i['verdict'].lower()} ({i['offered']})" for i in unclear)
        evidence = [e for i in unclear for e in ev(i)]
        stance = "uncertain"

    result = {
        "summary": f"{vendor}: {overall}. {len(deviations)} deviation(s), {len(unclear)} unclear. {out.get('summary', '')}".strip(),
        "confidence": round(sum(i["verified"] for i in items) / max(len(items), 1), 2),
        "assessments": [{"subject": vendor, "aspect": "technical_compliance", "stance": stance, "claim": claim, "evidence": evidence}],
        "data": {"vendor": vendor, "overall": overall, "items": items, "spec": spec_path, "submission": vendor_doc_path},
    }
    return record(ctx, "technical_compliance", "reassess" if focus else "review",
                  {"spec_path": spec_path, "vendor_doc_path": vendor_doc_path, "focus": focus}, result)
