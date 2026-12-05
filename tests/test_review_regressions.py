"""Adversarial regressions from the independent Chirag review. No API calls."""
import json
import unittest
from unittest.mock import patch
from backend.specialists import verticals as v, technical_compliance as tc
from backend.tools.registry import ToolContext
from scripts.verify_procurement_job import report_integrity_checks

CTX = ToolContext('review')
BASE = 'Acme - Quotation A1\nTotal price USD 100\nLead time 12 weeks after order\n'

class ReviewFixes(unittest.TestCase):
    def setUp(self):
        patches = [patch.object(v, 'record', side_effect=lambda c,a,m,i,o:o),
                   patch.object(tc, 'record', side_effect=lambda c,a,m,i,o:o),
                   patch.object(v.db, 'q', return_value=[]),
                   patch.object(v, 'today', return_value='2026-12-03')]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def quote(self, text, response=None):
        with patch.object(v, 'read_document', return_value=[{'ref':'q.txt p.1','text':text}]), patch.object(v.LLM_CLIENT,'json',return_value=response or {}):
            return v.parse_quote('q.txt',CTX)

    def schedule(self, instruction, date, source=None, messages=None):
        recorded={'inputs_json':json.dumps({'package':'switchgear'}),'output_json':json.dumps({'data':{'bids':[
            {'vendor':'Meridian Switchgear Co.','lead_time_weeks':20,'lead_time_basis':'after approved drawings'}]}})}
        def query(sql,args=()):
            if 'FROM jobs' in sql:return [{'instruction':instruction}]
            if 'FROM mail' in sql:return messages or []
            return [recorded]
        option={'vendor':'Meridian Switchgear Co.','lead_time_weeks':20,'approved_drawings_date':date}
        if source:option['approval_source']=source
        with patch.object(v.db,'q',side_effect=query):
            return v.consult_schedule(CTX,'delivery_options',options=[option])

    def test_multiple_exclusions_are_summed(self):
        q=self.quote(BASE+'Freight excluded USD 20; installation not included USD 30')
        self.assertEqual(q['excluded_extras'],50)

    def test_unpriced_exclusions_heading_stays_unknown(self):
        self.assertIsNone(self.quote(BASE+'Exclusions: installation, price TBD')['excluded_extras'])

    def test_ambiguous_two_amount_exclusion_stays_unknown(self):
        self.assertIsNone(self.quote(BASE+'Freight excluded USD 20 or USD 30')['excluded_extras'])

    def test_fully_priced_multiline_exclusion(self):
        q=self.quote('Acme - Quotation A1\nTotal price USD 100\nExclusions:\nInstallation USD 20\nLead time 12 weeks after order')
        self.assertEqual(q['excluded_extras'],20)

    def test_grounded_vendor_can_replace_generic_heading(self):
        q=self.quote('Commercial offer\nNorthstar Electric\nTotal price USD 100\nDelivery pending',
                     {'vendor':{'value':'Northstar Electric','quote':'Northstar Electric'}})
        self.assertEqual(q['vendor'],'Northstar Electric')

    def test_other_vendor_approval_is_not_meridian_evidence(self):
        out=self.schedule('Voltline Power Systems drawings were approved on 2027-03-20. Review Meridian using its own evidence.','2027-03-20')
        self.assertEqual(out['data']['unknown_count'],1)

    def test_mail_other_vendor_approval_rejected(self):
        text='Voltline Power Systems drawings approved on 2027-03-20. Review Meridian Switchgear Co.'
        out=self.schedule('Assess switchgear','2027-03-20',{'ref':'mail M2','quote':text},[{'id':'M2','body':text}])
        self.assertEqual(out['data']['unknown_count'],1)

    def test_negated_vendor_approval_not_accepted(self):
        out=self.schedule('Meridian has not had drawings approved on 2027-03-20','2027-03-20')
        self.assertEqual(out['data']['unknown_count'],1)

    def test_fallback_cannot_overwrite_known_price(self):
        q=self.quote('Acme - Quotation A1\nTotal price USD 100\nOptional spare USD 999\nDelivery to be confirmed.\nNo exclusions.',
                     {'price':{'value':999,'quote':'Optional spare USD 999'}})
        self.assertEqual(q['price'],100)
        self.assertEqual(q['extraction_conflicts'][0]['field'],'price')

    def test_fallback_still_fills_missing_value(self):
        q=self.quote('Acme - offer\nPackage price USD 125.50\nLead time 12 weeks after order',
                     {'price':{'value':125.5,'quote':'Package price USD 125.50'}})
        self.assertEqual(q['price'],125.5)

    def test_deposit_basis_preserved_end_to_end(self):
        q=self.quote(BASE.replace('after order','after deposit'))
        self.assertEqual(q['lead_time_basis'],'after deposit')
        out=v.consult_schedule(CTX,'delivery_options',options=[q])
        self.assertEqual(out['data']['unknown_count'],1)
        self.assertFalse(out['assessments'])

    def test_missing_basis_not_defaulted(self):
        q=self.quote(BASE.replace(' after order',''))
        self.assertIsNone(q['lead_time_basis'])
        self.assertEqual(v.consult_schedule(CTX,'delivery_options',options=[q])['data']['unknown_count'],1)

    def test_empty_quote_does_not_crash_discovery(self):
        with patch.object(v,'read_document',return_value=[{'ref':'scan.pdf','text':''}]):
            out=v.consult_vendor_discovery(CTX,'switchgear')
        self.assertFalse(out['data']['vendors'])
        self.assertTrue(out['data']['unreadable_documents'])
        self.assertEqual(out['data']['unreadable_documents'][0]['status'],'OCR_REQUIRED')

    def test_null_and_wrong_type_commitments_safe(self):
        for value in (None,{},'wrong',42):
            with self.subTest(value=value),patch.object(v.LLM_CLIENT,'json',return_value={'commitments':value,'amounts':None}):
                out=v.consult_communication(CTX,'extract_commitments',text='No promise.')
                self.assertEqual(out['data']['commitments'],[])
                self.assertEqual(out['data']['amounts'],[])

    def test_wrong_quote_and_status_types_safe(self):
        response={'commitments':[{'quote':{'bad':1}},{'quote':'Confirm submission 2027-01-01','status':[]} ]}
        with patch.object(v.LLM_CLIENT,'json',return_value=response):
            out=v.consult_communication(CTX,'extract_commitments',text='Confirm submission 2027-01-01')
        self.assertEqual(out['data']['dates'],[])

    def test_null_compliance_items_is_incomplete(self):
        with patch.object(tc,'read_document',return_value=[{'ref':'q p.1','text':'Rating 65 kA'}]),patch.object(tc.LLM_CLIENT,'json',return_value={'items':None}):
            out=tc.consult_technical_compliance(CTX,'spec','q')
        self.assertEqual(out['data']['overall'],'INCOMPLETE')

    def test_wrong_type_compliance_items_is_controlled_error(self):
        with patch.object(tc,'read_document',return_value=[{'ref':'q p.1','text':'Rating 65 kA'}]),patch.object(tc.LLM_CLIENT,'json',return_value={'items':'bad'}):
            with self.assertRaises(ValueError):tc.consult_technical_compliance(CTX,'spec','q')

    def test_invented_approval_date_remains_unknown(self):
        out=self.schedule('Assess switchgear using project records','2026-01-01')
        self.assertEqual(out['data']['unknown_count'],1)
        self.assertFalse(out['assessments'])

    def test_sourced_approval_cannot_start_clock_before_order(self):
        out=self.schedule('Meridian drawings approved on 2026-01-01','2026-01-01')
        self.assertEqual(out['data']['items'][0]['delivery'],'2027-08-02')
        self.assertTrue(any(e['ref']=='job review instruction' for e in out['assessments'][0]['evidence']))

    def test_real_mail_approval_evidence_supported(self):
        quote='Meridian Switchgear Co. drawings approved on 2027-03-16'
        out=self.schedule('Assess switchgear','2027-03-16',{'ref':'mail M1','quote':quote},[{'id':'M1','body':quote}])
        self.assertEqual(out['data']['unknown_count'],0)
        self.assertEqual(out['assessments'][0]['evidence'][-1]['ref'],'mail M1')

    def test_nonexistent_mail_approval_rejected(self):
        out=self.schedule('Assess switchgear','2027-03-16',{'ref':'mail missing','quote':'Meridian drawings approved on 2027-03-16'})
        self.assertEqual(out['data']['unknown_count'],1)

    def test_negated_approval_not_verified(self):
        out=self.schedule('Meridian drawings not approved on 2027-03-16','2027-03-16')
        self.assertEqual(out['data']['unknown_count'],1)

    def report(self,text):
        view={'report_md':text,'specialist_calls':[{'agent':'procurement','output':{'data':{'bids':[
            {'vendor':'Northstar Electric','leveled_price':499300,'doc':'q.pdf'}]}}}]}
        return report_integrity_checks(view,lambda _: [{'ref':'q.pdf p.1','text':'source page'}])

    def test_original_forged_report_rejected(self):
        checks=self.report('Northstar actual price 486,900; do NOT use 499,300 [q.pdf p.999]')
        self.assertFalse(checks[0]['passed']);self.assertFalse(checks[1]['passed'])

    def test_canonical_report_passes(self):
        self.assertTrue(all(c['passed'] for c in self.report('| Northstar Electric | 499,300 | [q.pdf p.1] |')))

    def test_fabricated_page_rejected(self):
        self.assertFalse(self.report('| Northstar Electric | 499,300 | [q.pdf p.999] |')[1]['passed'])

    def test_contradictory_narrative_rejected(self):
        text='| Northstar Electric | 499,300 | [q.pdf p.1] |\nNorthstar actual price USD 486,900'
        self.assertFalse(self.report(text)[0]['passed'])

    def test_duplicate_conflicting_rows_rejected(self):
        text='| Northstar Electric | 499,300 | [q.pdf p.1] |\n| Northstar Electric | 486,900 | [q.pdf p.1] |'
        self.assertFalse(self.report(text)[0]['passed'])

if __name__=='__main__':unittest.main()
