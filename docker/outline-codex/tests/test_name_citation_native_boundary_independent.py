"""Independent hostile-response and transport controls on actual native code."""
from copy import deepcopy
import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import test_name_citation_recovery_native as fixtures
import desktop_name_assertion_runtime as runtime
import desktop_name_citation_recovery as citation
import validation as v
from run_store import RunnerError, RunCancelled


class CitationNativeAdversarialControls(unittest.TestCase):
    def setUp(self):
        self.h = fixtures.CitationRecoveryNativeTests('test_empty_sample_nearby_blind_then_one_citation_commits')
        self.h.setUp()
        self.citation_requests = []
        self.failures = 0
        self.block = False
        self.invalid_quote = False

    def tearDown(self):
        self.h.tearDown()

    def opener(self):
        test = self
        normal = self.h.opener()
        class Opener:
            def open(self, request, timeout):
                payload = json.loads(request.data)
                text = '\n'.join(row.get('text', '') for row in payload['contents'][0]['parts'])
                if '<name_citation_material>' in text:
                    test.citation_requests.append(deepcopy(payload))
                    test.assertFalse(any(row.get('inlineData', {}).get('mimeType') == 'video/mp4'
                        for row in payload['contents'][0]['parts']))
                    if test.block:
                        return test.h.h.f.opener(fixtures.fixtures.wire.reply('SAFETY')).open(request, timeout)
                    if test.failures:
                        test.failures -= 1
                        test.h.h.ctx.clients[-1]._record_body_sent()
                        test.h.h.f.requests.append(payload)
                        raise HTTPError(request.full_url, 503, 'Synthetic transport unavailable',
                            {'Content-Type': 'application/json'}, io.BytesIO(b'{}'))
                    if test.invalid_quote:
                        material = test.h.h.material(text, 'name_citation_material')
                        parent = material['parentDecision']
                        matches = citation.supports(parent, material['frames'], material['nameTexts'])
                        raw = {'kind': citation.RESPONSE_KIND, 'targetEpisode': parent['targetEpisode'],
                            'parentResultSHA256': v.digest(parent), 'citations': [
                                {'occurrenceId': row['occurrenceId'],
                                 'nameEvidence': deepcopy(matches[row['occurrenceId']][:1])}
                                for row in parent['decisions']]}
                        raw['citations'][0]['nameEvidence'][0]['quote'] = '未见的名字'
                        return test.h.h.f.opener(fixtures.fixtures.wire.reply(result=raw)).open(request, timeout)
                return normal.open(request, timeout)
        return Opener()

    def resolve(self):
        with patch('urllib.request.build_opener', return_value=self.opener()):
            runtime.resolve_name_assertions(self.h.h.flow)

    def test_completed_invalid_citation_does_not_rerun_semantics_or_citation(self):
        self.invalid_quote = True
        with self.assertRaises(RunnerError): self.resolve()
        self.assertEqual(self.h.calls, ['video', 'blind', 'blind'])
        self.assertEqual(len(self.citation_requests), 1)
        ledger = self.h.plan()['adaptiveNameEvidence'][citation.KEY]['1']
        self.assertEqual(ledger['requests'][0]['status'], 'completed')
        self.assertEqual(self.h.h.flow.bodies[1], self.h.h.base)
        self.h.h.no_http(fails=True)
        self.h.h.resume()
        self.h.h.no_http(fails=True)
        self.assertEqual(self.h.h.ctx.calls, 0)

    def test_provider_block_is_not_treated_as_retryable_transport(self):
        self.block = True
        with self.assertRaises(RunnerError): self.resolve()
        self.assertEqual(len(self.citation_requests), 1)
        self.assertEqual(self.h.calls.count('video'), 1)
        self.assertEqual(self.h.h.flow.bodies[1], self.h.h.base)
        self.h.h.no_http(fails=True)
        self.h.h.resume()
        self.h.h.no_http(fails=True)
        self.assertEqual(self.h.h.ctx.calls, 0)

    def test_retryable_transport_repeats_only_same_citation_intent(self):
        self.failures = 1
        self.resolve()
        self.assertEqual(len(self.citation_requests), 2)
        self.assertEqual(self.citation_requests[0], self.citation_requests[1])
        self.assertEqual(self.h.calls.count('video'), 1)
        ledger = self.h.plan()['adaptiveNameEvidence'][citation.KEY]['1']
        self.assertEqual([row['status'] for row in ledger['requests']], ['failed', 'completed'])
        self.assertEqual(self.h.plan()['status'], 'committed')
        self.h.h.no_http()

    def test_three_transport_failures_exhaust_budget_across_resume(self):
        self.failures = 9
        with self.assertRaises(RunnerError): self.resolve()
        self.assertEqual(len(self.citation_requests), 3)
        self.assertEqual(self.h.calls.count('video'), 1)
        self.assertTrue(all(payload == self.citation_requests[0] for payload in self.citation_requests))
        self.h.h.resume()
        self.h.h.no_http(fails=True)
        self.assertEqual(self.h.h.ctx.calls, 0)

    def test_deleted_citation_ledger_cannot_reset_consumed_request_history(self):
        self.resolve()
        self.h.plan()['adaptiveNameEvidence'].pop(citation.KEY)
        self.h.h.no_http(fails=True)

    def test_altered_parent_result_binding_is_rejected(self):
        self.resolve()
        ledger = self.h.plan()['adaptiveNameEvidence'][citation.KEY]['1']
        ledger['parentResultSHA256'] = 'f' * 64
        self.h.h.no_http(fails=True)

    def test_altered_neighbor_coordinate_is_rejected(self):
        self.resolve()
        ledger = self.h.plan()['adaptiveNameEvidence'][citation.KEY]['1']
        ledger['navigation'][0]['timeSeconds'] += .1
        self.h.h.no_http(fails=True)

    def test_body_capsule_cannot_omit_its_citation_subledger(self):
        self.resolve()
        receipt = deepcopy(self.h.h.flow.body_records[1])
        receipt['derivation']['adaptiveEvidence']['extension'].pop(citation.KEY)
        self.assertFalse(self.h.h.flow.restore_session_valid(self.h.h.flow.sessions[receipt['session']],
            receipt, self.h.h.flow.bodies[1], self.h.h.ctx.run_id))


if __name__ == '__main__':
    unittest.main()
