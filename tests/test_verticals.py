"""Vertical specialist regressions; all LLM responses stubbed, no network or API key."""
import unittest
from unittest.mock import patch
from backend.specialists import verticals as v, technical_compliance as tc
from backend.tools.registry import ToolContext

CTX = ToolContext('offline')


class Verticals(unittest.TestCase):
    def setUp(self):
        self.patches = [patch.object(v.db, 'q', return_value=[]), patch.object(v, 'today', return_value='2026-12-03'), patch.object(v, 'record', side_effect=lambda ctx, agent, mode, inputs, output: output),
                        patch.object(tc, 'record', side_effect=lambda ctx, agent, mode, inputs, output: output)]
        for p in self.patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in reversed(self.patches)])

    def test_discovery_plain_english_package_without_llm(self):
        with patch.object(v.LLM_CLIENT, 'json', side_effect=AssertionError('unnecessary LLM')):
            out = v.consult_vendor_discovery(CTX, '480V switchgear package')
        self.assertEqual(len(out['data']['vendors']), 3)

    def test_bid_leveling_no_false_clearance(self):
        with patch.object(v.db, 'q', return_value=[]), patch.object(v.LLM_CLIENT, 'json', side_effect=AssertionError('unnecessary LLM')):
            out = v.consult_procurement(CTX, 'switchgear', 500000)
        north = next(b for b in out['data']['bids'] if b['vendor'] == 'Northstar Electric')
        self.assertEqual(north['leveled_price'], 499300)
        self.assertTrue(all(a['stance'] == 'uncertain' for a in out['assessments'] if a['aspect'] == 'technical_compliance'))
        self.assertFalse(any(a['aspect'] == 'delivery' for a in out['assessments']))

    def test_unrelated_package_has_no_recommendation(self):
        with patch.object(v.db, 'q', return_value=[]), patch.object(v.LLM_CLIENT, 'json', side_effect=AssertionError('unnecessary LLM')):
            out = v.consult_procurement(CTX, 'chillers', 500000)
        self.assertEqual(out['data']['bids'], [])
        self.assertIsNone(out['data']['recommended'])

    def test_bid_handoff_fits_conductor_artifact(self):
        import json
        from backend.amber.worker import _artifact
        with patch.object(v.db, 'q', return_value=[]):
            out = v.consult_procurement(CTX, 'switchgear', 500000)
        artifact = _artifact('consult_procurement', {}, out)
        decoded = json.loads(artifact['result'])
        self.assertEqual(len(decoded['data']['bids']), 3)
        self.assertTrue(all('lead_time_basis' in b and 'leveled_price' in b for b in decoded['data']['bids']))

    def test_negated_date_is_not_confirmed(self):
        response = {'commitments': [{'claim': 'will deliver', 'quote': 'We will not deliver by 2027-01-01', 'status': 'firm'}]}
        with patch.object(v.LLM_CLIENT, 'json', return_value=response):
            out = v.consult_communication(CTX, 'extract_commitments', text='We will not deliver by 2027-01-01')
        self.assertEqual(out['data']['dates'], [])
        self.assertEqual(out['data']['commitments'][0]['status'], 'negated')

    def test_vendor_mentioned_in_body_is_not_issuer(self):
        vendor = {'Vendor Name': 'Northstar Electric', 'Packages': 'Switchgear', 'Email': 'n@example.test', 'Contact': 'N', 'Rating': 4, '_source': 'directory row 1'}
        with patch.object(v.store, 'read_register', return_value=[vendor]), patch.object(v, 'read_document', return_value=[{'ref': 'q', 'text': 'Other supplier - Quotation 1\nCompetitor: Northstar Electric'}]):
            out = v.consult_vendor_discovery(CTX, 'switchgear')
        self.assertEqual(out['data']['vendors'], [])
        self.assertEqual(len(out['data']['qualified_without_quote']), 1)

    def test_dropped_basis_recovered_from_procurement_record(self):
        import json
        record = {'output_json': json.dumps({'data': {'bids': [{'vendor': 'Meridian Switchgear Co.', 'lead_time_weeks': 20, 'lead_time_basis': 'after approved drawings'}]}})}
        with patch.object(v.db, 'q', return_value=[record]):
            out = v.consult_schedule(CTX, 'delivery_options', options=[{'vendor': 'Meridian Switchgear Co.', 'lead_time_weeks': 20}])
        self.assertEqual(out['data']['unknown_count'], 1)

    def test_job_order_date_requires_source(self):
        def query(sql, args=()):
            return [{'instruction': 'Review switchgear procurement'}] if 'FROM jobs' in sql else []
        with patch.object(v.db, 'q', side_effect=query):
            with self.assertRaisesRegex(ValueError, 'has no source'):
                v.consult_schedule(CTX, 'delivery_options', options=[], order_date='2026-12-01')

    def test_wrong_package_activity_rejected(self):
        import json
        recorded = {'inputs_json': json.dumps({'package': '480V switchgear'}), 'output_json': '{}'}
        with patch.object(v.db, 'q', return_value=[recorded]):
            with self.assertRaisesRegex(ValueError, 'conflicts with recorded procurement package'):
                v.consult_schedule(CTX, 'delivery_options', options=[], need_activity='PROC-104')

    def test_completed_job_with_corrupted_report_fails_verification(self):
        from scripts.verify_procurement_job import report_integrity_checks
        view = {'report_md': 'Northstar (USD 486,900) [consult_procurement response]',
                'specialist_calls': [{'agent': 'procurement', 'output': {'data': {'bids': [
                    {'vendor': 'Northstar Electric', 'leveled_price': 499300, 'doc': 'quote_northstar.pdf'}]}}}]}
        self.assertTrue(all(not c['passed'] for c in report_integrity_checks(view)))
        view['report_md'] = '| Northstar Electric | 499,300 | [quote_northstar.pdf p.1] |'
        self.assertTrue(all(c['passed'] for c in report_integrity_checks(view, lambda _: [{'ref': 'quote_northstar.pdf p.1', 'text': 'USD 486,900'}])))

    def test_decimal_usd_amount(self):
        self.assertEqual(v._money("USD 12,400.75"), 12400.75)

    def test_meridian_option_is_leveled(self):
        with patch.object(v.db, 'q', return_value=[]):
            out = v.consult_procurement(CTX, 'switchgear', 500000)
        bid = next(b for b in out['data']['bids'] if 'Meridian' in b['vendor'])
        self.assertEqual(bid['leveled_price'], 500000)

    def test_unpriced_exclusion_blocks_shortlist(self):
        text = 'Acme - Quotation A-1\nTotal price USD 100\nLead time 12 weeks after order\nInstallation excluded; price TBD'
        with patch.object(v, 'read_document', return_value=[{'ref': 'quote.txt', 'text': text}]), patch.object(v.db, 'q', return_value=[]):
            out = v.consult_procurement(CTX, 'switchgear', 200, ['quote.txt'])
        self.assertIsNone(out['data']['recommended'])

    def test_empty_scanned_document_requires_ocr(self):
        with patch.object(v, 'read_document', return_value=[{'ref': 'scan.pdf', 'text': ''}]):
            with self.assertRaisesRegex(ValueError, 'OCR'):
                v.parse_quote('scan.pdf', CTX)

    def test_missing_submission_does_not_assume_today(self):
        out = v.consult_schedule(CTX, 'submittal_risk', submittal_ids=['SUB-104'])
        self.assertEqual(out['data']['items'][0]['status'], 'UNKNOWN')
        self.assertFalse(out['assessments'])

    def test_approved_submittal_not_flagged_overdue(self):
        out = v.consult_schedule(CTX, 'submittal_risk', submittal_ids=['SUB-101'])
        self.assertEqual(out['data']['items'][0]['status'], 'APPROVED')

    def test_unsupported_schedule_basis_is_unknown(self):
        out = v.consult_schedule(CTX, 'delivery_options', options=[{'vendor': 'Acme', 'lead_time_weeks': 12, 'lead_time_basis': 'after deposit'}])
        self.assertEqual(out['data']['unknown_count'], 1)

    def test_nonfinite_budget_is_rejected(self):
        with self.assertRaises(ValueError):
            v.consult_procurement(CTX, 'switchgear', float('nan'))

    def test_nonfinite_lead_time_is_unknown(self):
        out = v.consult_schedule(CTX, 'delivery_options', options=[{'vendor': 'Acme', 'lead_time_weeks': float('inf')}])
        self.assertEqual(out['data']['unknown_count'], 1)

    def test_missing_price_not_zero_bid(self):
        pages = [{'ref': 'quote.txt', 'text': 'Acme quote: delivery subject to confirmation.'}]
        with patch.object(v, 'read_document', return_value=pages), patch.object(v.LLM_CLIENT, 'json', return_value={}), patch.object(v.db, 'q', return_value=[]):
            out = v.consult_procurement(CTX, 'switchgear', 100, ['quote.txt'])
        self.assertIsNone(out['data']['recommended'])
        self.assertIsNone(out['data']['bids'][0]['leveled_price'])

    def test_invented_number_rejected(self):
        pages = [{'ref': 'quote.txt', 'text': 'Quoted price USD 400; delivery pending.'}]
        with patch.object(v, 'read_document', return_value=pages), patch.object(v.LLM_CLIENT, 'json', return_value={'price': {'value': 1, 'quote': 'Quoted price USD 400'}}):
            self.assertIsNone(v.parse_quote('quote.txt', CTX)['price'])

    def test_unknown_lead_is_not_on_time(self):
        out = v.consult_schedule(CTX, 'delivery_options', options=[{'vendor': 'Unknown'}])
        self.assertEqual(out['data']['unknown_count'], 1)
        self.assertEqual(out['assessments'], [])
        self.assertIsNone(out['data']['items'][0]['days_late'])

    def test_approval_basis_needs_date(self):
        out = v.consult_schedule(CTX, 'delivery_options', options=[{'vendor': 'Acme', 'lead_time_weeks': 16, 'lead_time_basis': 'after approved drawings'}])
        self.assertEqual(out['data']['unknown_count'], 1)

    def test_communication_filters_invented_evidence(self):
        with patch.object(v.LLM_CLIENT, 'json', return_value={'commitments': [{'claim': 'invented', 'quote': 'will deliver tomorrow'}], 'dates': ['2027-01-01']}):
            out = v.consult_communication(CTX, 'extract_commitments', text='No delivery date confirmed.')
        self.assertEqual(out['data']['commitments'], [])
        self.assertEqual(out['data']['dates'], [])

    def test_compliance_invalid_verdict_cannot_pass(self):
        item = {'clause': '1', 'verdict': 'PASS', 'spec_quote': '65 kA', 'vendor_quote': '65 kA'}
        with patch.object(tc, 'read_document', return_value=[{'ref': 'source p.2', 'text': 'Rating 65 kA'}]), patch.object(tc.LLM_CLIENT, 'json', return_value={'items': [item]}):
            out = tc.consult_technical_compliance(CTX, 'spec.pdf', 'quote.pdf')
        self.assertEqual(out['data']['overall'], 'INCOMPLETE')

    def test_compliant_has_page_evidence(self):
        item = {'clause': '1', 'verdict': 'COMPLIES', 'spec_quote': '65 kA', 'vendor_quote': '65 kA'}
        with patch.object(tc, 'read_document', return_value=[{'ref': 'source p.2', 'text': 'Rating 65 kA'}]), patch.object(tc.LLM_CLIENT, 'json', return_value={'items': [item]}):
            out = tc.consult_technical_compliance(CTX, 'spec.pdf', 'quote.pdf')
        self.assertEqual(out['data']['overall'], 'COMPLIANT')
        self.assertEqual(out['assessments'][0]['evidence'][0]['ref'], 'source p.2')


if __name__ == '__main__':
    unittest.main()
