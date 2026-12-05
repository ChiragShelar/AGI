"""Opt-in test of the real planner -> LangGraph -> workers -> specialists -> report.

Uses a disposable copy of Project Alpha and never auto-approves actions. All model responses
are real Groq responses or cached real responses; no planner, worker or specialist is stubbed.
"""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))



def report_integrity_checks(view, document_reader=None):
    """Fail-closed checks for canonical price rows and resolvable page references.

    This is not a general natural-language fact checker. Price claims must be in
    `Vendor | Leveled price (USD) | Sources` rows. Unstructured vendor price prose
    is rejected instead of being accepted on substring occurrence.
    """
    import re
    from decimal import Decimal, InvalidOperation
    if document_reader is None:
        from backend.context.search import read_document
        document_reader = read_document
    report = view.get('report_md') or ''
    bids = {}
    for call in view.get('specialist_calls', []):
        if call['agent'] == 'procurement':
            for bid in call['output'].get('data', {}).get('bids', []):
                bids[bid['vendor']] = bid
    permitted = {}
    for bid in bids.values():
        try:
            pages = document_reader(bid['doc'])
        except (FileNotFoundError, ValueError, OSError):
            pages = []
        permitted[bid['vendor']] = {p['ref'] for p in pages}
    seen = {vendor: [] for vendor in bids}
    valid_rows = set()
    row_sources = {}
    for line in report.splitlines():
        cells = [c.strip() for c in line.strip().strip('|').split('|')]
        if len(cells) != 3 or cells[0] not in bids:
            continue
        vendor = cells[0]
        try:
            if not re.fullmatch(r'(?:USD\s*|\$)?[\d,]+(?:\.\d{1,2})?', cells[1]):
                continue
            amount = Decimal(re.sub(r'USD|\$|,|\s', '', cells[1]))
        except InvalidOperation:
            continue
        seen[vendor].append(amount)
        row_sources.setdefault(vendor, []).extend(re.findall(r'\[([^\]]+)\]', cells[2]))
        valid_rows.add(line)
    price_ok = bool(bids) and all(b.get('leveled_price') is not None and
        seen[v] == [Decimal(str(b['leveled_price']))] for v, b in bids.items())
    # Unstructured price assertions may contradict a correct table. Fail closed.
    for line in report.splitlines():
        if line not in valid_rows and any(v.split()[0].lower() in line.lower() for v in bids):
            if re.search(r'USD\s*\d|\$\s*\d|\d{1,3},\d{3}', line):
                price_ok = False
    citation_ok = bool(bids) and all(row_sources.get(v) and
        all(ref in permitted[v] for ref in row_sources[v]) for v in bids)
    # Every quote-page citation anywhere must resolve to a real page, not just look plausible.
    all_refs = set().union(*permitted.values()) if permitted else set()
    for citation in re.findall(r'\[([^\]]+)\]', report):
        if any(Path(b['doc']).name in citation for b in bids.values()) and citation not in all_refs:
            citation_ok = False
    return [
        {'name': 'final report preserves each vendor leveled price', 'passed': bool(price_ok),
         'detail': {'expected': {v: b.get('leveled_price') for v, b in bids.items()}, 'policy': 'exact canonical rows; unstructured price prose rejected'}},
        {'name': 'final report cites actual quote pages', 'passed': bool(citation_ok), 'detail': None},
        {'name': 'final report avoids vague tool-response citations', 'passed': not bool(re.search(r'\[consult_[^\]]*response', report, re.I)), 'detail': None},
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--cache-from', type=Path, help='Reuse only cached real LLM responses from another verification database')
    parser.add_argument('--resume-state', type=Path, help='Resume only unfinished tasks in an earlier disposable test sandbox')
    parser.add_argument('--instruction-file', type=Path, help='Explicit input documents and job constraints; still planned by the real model')
    parser.add_argument('--max-tokens', type=int, default=65000)
    parser.add_argument('--report', type=Path, default=ROOT / 'state' / 'procurement_job_verification.json')
    args = parser.parse_args()
    if not args.live:
        parser.error('--live is required (spends Groq quota)')
    tmp = args.resume_state or Path(tempfile.mkdtemp(prefix='amber_procurement_job_'))
    if not args.resume_state:
        shutil.copytree(ROOT / 'data' / 'project_alpha', tmp / 'data')
        (tmp / 'state').mkdir()
    os.environ['AMBER_DATA'] = str(tmp / 'data')
    os.environ['AMBER_STATE'] = str(tmp / 'state')
    from backend import db
    from backend.amber import jobs, inbox
    from backend.amber.graph import GRAPH
    from backend.llm import LLM_CLIENT, LLMError
    from backend.specialists import verticals, technical_compliance
    from backend.tools import project_tools
    from backend.config import GROQ_API_KEY
    from groq import Groq
    db.init()
    inbox.set_waker(lambda jid: None)
    if args.cache_from:
        conn = sqlite3.connect(f'file:{args.cache_from.resolve()}?mode=ro', uri=True)
        for row in conn.execute('SELECT hash,response_json,created_at FROM llm_cache'):
            db.x('INSERT OR IGNORE INTO llm_cache(hash,response_json,created_at) VALUES(?,?,?)', row)
        conn.close()
    client = Groq(api_key=GROQ_API_KEY, max_retries=0, timeout=45)
    LLM_CLIENT._client = client
    usage = {'api_attempts': 0, 'prompt_tokens': 0, 'completion_tokens': 0}
    create = client.chat.completions.create
    def bounded_create(**kwargs):
        if usage['api_attempts'] >= 120 or usage['prompt_tokens'] + usage['completion_tokens'] >= args.max_tokens:
            raise LLMError('Live verification quota budget exhausted; state retained for inspection')
        usage['api_attempts'] += 1
        response = create(**kwargs)
        if response.usage:
            usage['prompt_tokens'] += response.usage.prompt_tokens
            usage['completion_tokens'] += response.usage.completion_tokens
        print(f"API {usage['api_attempts']} via {kwargs['model']}: total {usage['prompt_tokens'] + usage['completion_tokens']} tokens", flush=True)
        return response
    client.chat.completions.create = bounded_create
    chat = LLM_CLIENT.chat
    def bounded_chat(role, messages, **kwargs):
        purpose = kwargs.get('purpose', '')
        cap = 3000 if purpose in ('plan job', 'technical compliance review') else (2000 if purpose == 'final report' else 1500)
        kwargs['max_tokens'] = min(kwargs.get('max_tokens', cap), cap)
        print(f"CALL {purpose or role}", flush=True)
        return chat(role, messages, **kwargs)
    LLM_CLIENT.chat = bounded_chat
    # Read-only procurement assessment is a complete job, with no real or simulated awards.
    instruction = (
        'Complete a procurement readiness assessment for the 480V switchgear package, budget USD 500,000. '
        'Use the vendor directory and all three project quotes; level prices including excluded required options, '
        'check each submission clause by clause against specs/26_24_13_low_voltage_switchgear.pdf, '
        'and assess delivery using the planned award date and delivery need from the project schedule. '
        'Use the vendor discovery, procurement, technical compliance, schedule, and communication specialists. '
        'Ask the communication specialist for one draft follow-up covering the missing/ambiguous information. '
        'Do not send the draft, place orders, select an award, update trackers, or ask for approval: '
        'missing information belongs in the final report, this job is assessment only. '
        'Finish with a source-backed report explaining the commercial ranking, technical disqualifications, '
        'latest feasible order dates, and unresolved approval-dependent lead times.'
    )
    if args.instruction_file:
        instruction = args.instruction_file.read_text()
    job = jobs.get('JOB-001') if args.resume_state else jobs.create(instruction)
    if args.resume_state:
        for task in jobs.tasks(job['id']):
            if task['status'] == 'FAILED' and 'verification quota budget' in (task.get('error') or ''):
                jobs.set_task(task['id'], 'PENDING', error='')
    error = None
    try:
        GRAPH.invoke(None if args.resume_state else {'job_id': job['id'], 'reasons': [], 'inbox_ids': [], 'cycles': 0},
                     {'configurable': {'thread_id': job['id']}, 'recursion_limit': 60})
    except Exception as exc:
        error = type(exc).__name__ + ': ' + str(exc)[:500]
        print('ERROR ' + error, flush=True)
    view = jobs.view(job['id'])
    calls = view.get('specialist_calls', [])
    agents = {c['agent'] for c in calls}
    checks = []
    def check(name, condition, detail=None):
        checks.append({'name': name, 'passed': bool(condition), 'detail': detail})
        print(('PASS ' if condition else 'FAIL ') + name, flush=True)
    check('real planner created tasks', bool(view['tasks']) and bool(db.q1("SELECT id FROM audit WHERE kind='plan_created'")))
    check('graph finished complete job', view['status'] == 'COMPLETED', view['status'])
    check('all five specialists called', agents >= {'vendor_discovery', 'procurement', 'technical_compliance', 'schedule', 'communication'}, sorted(agents))
    check('all planned steps completed', bool(view['tasks']) and all(t['status'] == 'COMPLETED' for t in view['tasks']), [(t['title'], t['status']) for t in view['tasks']])
    compliance = [c['output']['data'] for c in calls if c['agent'] == 'technical_compliance']
    check('technical review covered all three vendors', {c.get('vendor') for c in compliance} >= {'Voltline Power Systems', 'Northstar Electric', 'Meridian Switchgear Co.'})
    check('Voltline noncompliance detected', any(c.get('vendor') == 'Voltline Power Systems' and c.get('overall') == 'NON_COMPLIANT' for c in compliance))
    schedules = [c['output']['data'] for c in calls if c['agent'] == 'schedule' and 'scenario' in c['output']['data']]
    check('delivery checked against switchgear activity', bool(schedules) and all(c['scenario']['need_activity'] == 'PROC-111' for c in schedules))
    check('delivery date grounded in schedule', bool(schedules) and all(c['scenario']['order_date'] == '2027-03-15' for c in schedules))
    check('approval-dependent delivery stays unknown', any(c.get('unknown_count', 0) >= 1 for c in schedules))
    check('final report produced', bool(view.get('report_md')))
    for finding in report_integrity_checks(view):
        check(finding['name'], finding['passed'], finding['detail'])
    check('no external or consequential actions', not view['actions'] and not db.q1("SELECT id FROM mail WHERE folder='sent'") and not view['approvals'])
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps({'checks': checks, 'usage': usage, 'token_cap': args.max_tokens, 'resumed': bool(args.resume_state), 'explicit_document_inputs': bool(args.instruction_file) or bool(args.resume_state), 'error': error, 'state_directory': str(tmp), 'job': view,
        'limitations': ['Generated Project Alpha data; no private project submissions supplied', 'Read-only procurement assessment, not an approved purchase/order execution']}, indent=2, default=str))
    print('Report: ' + str(args.report), flush=True)
    return 0 if not error and all(c['passed'] for c in checks) else 1

if __name__ == '__main__':
    raise SystemExit(main())
