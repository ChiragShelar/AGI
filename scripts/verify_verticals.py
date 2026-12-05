"""Opt-in live verification of specialists and conductor handoff on isolated project data.

Run: .venv/bin/python scripts/verify_verticals.py --live [--manufacturer-pdf /path/to/ABB.pdf]
API credentials come only from the normal ignored .env. Outputs contain no credentials.
"""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--live', action='store_true', help='Allow a bounded set of real Groq calls')
    ap.add_argument('--manufacturer-pdf', type=Path)
    ap.add_argument('--reuse-state', type=Path, help='Reuse a previous verification sandbox and its LLM cache')
    ap.add_argument('--report', type=Path, default=ROOT / 'state' / 'vertical_verification.json')
    args = ap.parse_args()
    if not args.live:
        ap.error('--live is required; offline regressions are tests.test_verticals')
    # All project state, mail, and documents are disposable. Never mutate the demo project.
    tmp = args.reuse_state or Path(tempfile.mkdtemp(prefix='amber_vertical_verification_'))
    if not args.reuse_state:
        shutil.copytree(ROOT / 'data' / 'project_alpha', tmp / 'data')
        (tmp / 'state').mkdir()
    os.environ['AMBER_DATA'] = str(tmp / 'data')
    os.environ['AMBER_STATE'] = str(tmp / 'state')
    from backend import db
    from backend.amber import jobs, worker
    from backend.llm import LLM_CLIENT
    from backend.specialists import verticals, technical_compliance
    from backend.tools import project_tools
    from backend.tools.registry import ToolContext, call
    db.init()
    # Disable SDK retries; the application retains its model cooldown/fallback behaviour.
    from groq import Groq
    from backend.config import GROQ_API_KEY
    LLM_CLIENT._client = Groq(api_key=GROQ_API_KEY, max_retries=0, timeout=40)
    job = jobs.create('Verify switchgear specialists without committing any purchase or sending email')
    tid = jobs.add_task(job['id'], 'verify', 'Review specialist outputs', '', [], [], 'verification')
    ctx = ToolContext(job['id'], tid)
    checks = []
    def check(name, condition, detail=None):
        checks.append({'name': name, 'passed': bool(condition), 'detail': detail})
        print(('PASS ' if condition else 'FAIL ') + name, flush=True)
    def consult(name, payload):
        result = call(name, payload, ctx)
        if 'error' in result:
            raise RuntimeError(f'{name}: {result["error"]}')
        check(name + ' recorded envelope', result.get('real') and result.get('call_id') and isinstance(result.get('data'), dict))
        return result
    try:
        discovered = consult('consult_vendor_discovery', {'package': '480V switchgear package'})
        check('directory vendor discovery', len(discovered['data']['vendors']) == 3)
        bids = consult('consult_procurement', {'package': 'switchgear', 'budget_usd': 500000})
        meridian = next(b for b in bids['data']['bids'] if 'Meridian' in b['vendor'])
        check('technical-page option leveled', meridian['leveled_price'] == 500000)
        schedule = consult('consult_schedule', {'mode': 'delivery_options', 'options': bids['data']['bids']})
        # Bids use vendor+lead_time_weeks+lead_time_basis, the exact downstream contract.
        check('approval-based lead time remains unknown', schedule['data']['unknown_count'] == 1)
        check('schedule returns known options', len(schedule['assessments']) == 2)
        custom = tmp / 'data' / 'procurement' / 'irregular_quote.txt'
        custom.write_text('Northstar Electric - commercial offer N-DEC\nCurrency USD. Quoted package price: USD 486,900.50.\n'
                          'Field start-up is excluded, available at USD 12,400.25.\n'
                          'Shipment lead time is 16 weeks after receipt of order.\nWarranty: 24 months from energization.\n')
        irregular = consult('consult_procurement', {'package': 'switchgear', 'budget_usd': 500000, 'quote_paths': ['procurement/irregular_quote.txt']})
        check('live unfamiliar quote decimal extraction', irregular['data']['bids'][0]['leveled_price'] == 499300.75, irregular['data']['bids'][0]['leveled_price'])
        for vendor, expected in [('voltline', 'NON_COMPLIANT'), ('northstar', 'INCOMPLETE')]:
            compliance = consult('consult_technical_compliance', {'spec_path': 'specs/26_24_13_low_voltage_switchgear.pdf',
                                      'vendor_doc_path': f'procurement/quotes/quote_{vendor}.pdf'})
            if vendor == 'voltline':
                check('live detects 50 vs 65 kA deviation', compliance['data']['overall'] == expected and any(i['verdict'] == 'DEVIATES' and '50' in i['vendor_quote'] for i in compliance['data']['items']), compliance['data']['overall'])
            else:
                check('live compliant clauses carry page evidence', any(i['verdict'] == 'COMPLIES' for i in compliance['data']['items']) and bool(compliance['assessments'][0]['evidence']), compliance['data']['overall'])
        if args.manufacturer_pdf:
            from pypdf import PdfReader, PdfWriter
            original = PdfReader(args.manufacturer_pdf)
            w = PdfWriter()
            w.add_page(original.pages[4])
            manufacturer = tmp / 'data' / 'procurement' / 'abb_original_page_5.pdf'
            w.write(manufacturer)
            (tmp / 'data' / 'specs' / 'public_test_requirements.txt').write_text(
                'Test requirements (synthetic, not ABB requirements):\n'
                'R1. Equipment construction must be outdoor.\n'
                'R2. Warranty must be 24 months from energization.\n'
                'R3. Selected voltage must be 480 V; a catalog offering 480 V/600 V does not confirm the selected configuration.\n')
            public = consult('consult_technical_compliance', {'spec_path': 'specs/public_test_requirements.txt', 'vendor_doc_path': 'procurement/abb_original_page_5.pdf'})
            check('real ABB PDF indoor vs outdoor deviation', any(i['verdict'] == 'DEVIATES' and 'Indoor' in i['vendor_quote'] for i in public['data']['items']), public['data']['overall'])
            check('real ABB PDF missing warranty not approved', any('warranty' in i['requirement'].lower() and i['verdict'] in ('NOT_ADDRESSED', 'UNCLEAR') for i in public['data']['items']))
        extraction = consult('consult_communication', {'mode': 'extract_commitments', 'text':
            'SUB-104: We cannot commit to 2026-12-10. We hope to submit on 2026-12-12, subject to approval. '
            'For SUB-106, we confirm submission by 2026-12-15.'})
        check('tentative and negated dates are not confirmed commitments', extraction['data']['dates'] == ['2026-12-15'], extraction['data'])
        draft = consult('consult_communication', {'mode': 'draft_followup', 'recipient_name': 'Sam Okafor', 'ref': 'SUB-104',
                         'details': 'Submission is overdue. Please request a confirmed submission date. No delivery impact has been established.'})
        check('live draft references requested item', 'SUB-104' in draft['data']['subject'] + draft['data']['body'])
        # Real worker tool loop, actual tools and recording; no worker/model stubs.
        worker_tid = jobs.add_task(job['id'], 'handoff', 'Find switchgear vendors',
            'Call consult_vendor_discovery exactly once with package switchgear. Summarize the returned vendor names and sources. No other work.',
            ['consult_vendor_discovery'], [], 'verification')
        worker.run_task(jobs.get(job['id']), jobs.task(worker_tid))
        completed = jobs.task(worker_tid)
        check('live conductor worker completed', completed['status'] == 'COMPLETED', completed['status'])
        check('live conductor retained specialist artifact', any(a['tool'] == 'consult_vendor_discovery' for a in completed['output'].get('artifacts', [])))
        bid_tid = jobs.add_task(job['id'], 'bid_handoff', 'Level switchgear bids',
            'Call consult_procurement exactly once for package switchgear with budget_usd 500000. Return the bids with exact prices, lead times and lead_time_basis. No other work.',
            ['consult_procurement'], [], 'verification')
        worker.run_task(jobs.get(job['id']), jobs.task(bid_tid))
        check('live conductor bid task completed', jobs.task(bid_tid)['status'] == 'COMPLETED')
        sched_tid = jobs.add_task(job['id'], 'schedule_handoff', 'Check delivery of leveled bids',
            'Use the exact bid data from the earlier step. Call consult_schedule mode delivery_options for ALL THREE vendors. '
            'Preserve each vendor name, lead_time_weeks and lead_time_basis; never assume an approval date. Summarize late and unknown options. No other work.',
            ['consult_schedule'], ['bid_handoff'], 'verification')
        worker.run_task(jobs.get(job['id']), jobs.task(sched_tid))
        check('live conductor dependent schedule task completed', jobs.task(sched_tid)['status'] == 'COMPLETED')
        calls = db.q('SELECT inputs_json,output_json FROM specialist_calls WHERE task_id=? AND agent=?', (sched_tid, 'schedule'))
        handed = db.loads(calls[-1]['output_json'], {}) if calls else {}
        check('live procurement-to-schedule handoff kept all three bids', len(handed.get('data', {}).get('items', [])) == 3)
        check('live handoff preserved approval-date uncertainty', handed.get('data', {}).get('unknown_count') == 1)
        check('no emails sent or orders placed', db.q1("SELECT COUNT(*) n FROM mail WHERE folder='sent'")['n'] == 0 and db.q1('SELECT COUNT(*) n FROM approvals')['n'] == 0)
    except Exception as e:
        check('live execution completed', False, type(e).__name__ + ': ' + str(e)[:400])
    usage = [db.loads(r['details_json'], {}) for r in db.q("SELECT details_json FROM audit WHERE kind='llm_call'")]
    report = {'checks': checks, 'usage': usage, 'prompt_tokens': sum(x.get('usage', {}).get('prompt', 0) for x in usage),
              'completion_tokens': sum(x.get('usage', {}).get('completion', 0) for x in usage),
              'state_directory': str(tmp), 'public_source': 'https://library.e.abb.com/public/248acbc0a0724fd29f351be845319f43/16_BuyLog_Switchgear-LV.pdf' if args.manufacturer_pdf else None,
              'limitations': ['Synthetic project and test requirements; no actual project owner data', 'One real manufacturer catalog page, not a selected vendor submission', 'Live vendor lookup and procurement-to-schedule worker handoffs tested; planner-generated autonomous procurement job not tested', 'Worker may supply an unsupported order date or select the wrong schedule activity; scenario inputs require review']}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2))
    print(f'Report: {args.report}; tokens {report["prompt_tokens"]} input / {report["completion_tokens"]} output', flush=True)
    return 0 if all(c['passed'] for c in checks) else 1

if __name__ == '__main__':
    raise SystemExit(main())
