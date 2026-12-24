"""Independent discovery controls using actual native receipts; no network."""
from copy import deepcopy
import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import test_name_discovery_native as fixtures
import desktop_name_assertion_runtime as runtime
import desktop_name_discovery_runtime as discovery
import desktop_name_citation_recovery as citation
from run_store import RunnerError


class DiscoveryNativeIndependentControls(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.DiscoveryNativeTests('test_unresolved_discovers_then_repairs_citation')
        self.f.setUp()
        self.h = self.f.h
        self.mixed = False
        self.mutate_frozen = None
        self.failures = 0
        self.block = False
        self.invalid = False
        self.discovery_payloads = []

    def tearDown(self): self.f.tearDown()

    def supported(self, material, row):
        scene = next(frame for frame in material['frames'] if frame['episode'] == material['group']['targetEpisode'])
        return {'occurrenceId': row['occurrenceId'], 'resolution': 'supported',
            'canonicalName': self.f.base.canonical, 'referenceKind': 'on_screen', 'nameKind': 'full_name',
            'nameEvidence': [{'frameId': '', 'timeSeconds': .4, 'quote': self.f.base.canonical,
                'nameStart': 0, 'nameEnd': len(self.f.base.canonical)}],
            'sceneEvidence': [{'frameId': scene['frameId'], 'timeSeconds': scene['timeSeconds'], 'quote': '人物递文件'}],
            'reason': '合成原视频已支持语义但字幕取点为空'}

    def opener(self):
        test, normal = self, self.f.base.opener()
        class Opener:
            def open(self, request, timeout):
                payload = json.loads(request.data)
                text = '\n'.join(row.get('text', '') for row in payload['contents'][0]['parts'])
                if '<name_assertion_material>' not in text:
                    return normal.open(request, timeout)
                material = test.h.material(text, 'name_assertion_material')
                is_discovery = 'priorUnresolvedDecision' in material
                if is_discovery:
                    test.discovery_payloads.append(deepcopy(payload))
                    if test.block:
                        return test.h.f.opener(fixtures.fixtures.wire.reply('SAFETY')).open(request, timeout)
                    if test.failures:
                        test.failures -= 1
                        test.h.ctx.clients[-1]._record_body_sent()
                        test.h.f.requests.append(payload)
                        raise HTTPError(request.full_url, 503, 'Synthetic unavailable',
                            {'Content-Type': 'application/json'}, io.BytesIO(b'{}'))
                test.f.calls.append('discovery' if is_discovery else 'video')
                rows = []
                prior = {row['occurrenceId']: row for row in material.get('priorUnresolvedDecision', {}).get('decisions', [])}
                for index, row in enumerate(material['group']['occurrences']):
                    if is_discovery:
                        old = prior[row['occurrenceId']]
                        value = deepcopy(old) if old['resolution'] == 'supported' else test.supported(material, row)
                        if old['resolution'] == 'supported' and test.mutate_frozen:
                            field, changed = test.mutate_frozen
                            value[field] = deepcopy(changed)
                    elif test.mixed and index == 0:
                        value = test.supported(material, row)
                    else:
                        value = {'occurrenceId': row['occurrenceId'], 'resolution': 'unresolved',
                            'canonicalName': '', 'referenceKind': 'unresolved', 'nameKind': 'unresolved',
                            'nameEvidence': [], 'sceneEvidence': [], 'reason': '原拼写不成立，需原片发现'}
                    rows.append(value)
                if is_discovery and test.invalid:
                    rows[0]['sceneEvidence'] = []
                raw = {'kind': 'name_evidence_patch_v1', 'targetEpisode': material['group']['targetEpisode'], 'decisions': rows}
                return test.h.f.opener(fixtures.fixtures.wire.reply(result=raw)).open(request, timeout)
        return Opener()

    def resolve(self):
        with patch('urllib.request.build_opener', return_value=self.opener()):
            runtime.resolve_name_assertions(self.h.flow)

    def extension(self): return self.f.plan()['adaptiveNameEvidence']

    def test_mixed_supported_missing_text_and_unresolved_automatically_finishes(self):
        self.mixed = True
        self.resolve()
        self.assertEqual(self.f.calls, ['video', 'blind', 'discovery', 'blind', 'citation'])
        self.assertEqual(self.f.plan()['status'], 'committed')
        self.assertEqual(self.h.flow.bodies[1]['notes'], self.h.base['notes'])
        self.assertFalse(self.h.flow.body_records[1]['factualAccuracyVerified'])
        self.h.resume()
        self.h.no_http()
        self.assertEqual(self.h.ctx.calls, 0)

    def test_discovery_cannot_change_frozen_supported_reason(self):
        self.mixed, self.mutate_frozen = True, ('reason', '重新编造的理由')
        with self.assertRaises(RunnerError): self.resolve()
        self.assertNotIn('citation', self.f.calls)
        self.assertEqual(self.h.flow.bodies[1], self.h.base)
        self.h.resume(); self.h.no_http(fails=True)

    def test_discovery_cannot_change_frozen_supported_scene(self):
        self.mixed, self.mutate_frozen = True, ('sceneEvidence', [])
        with self.assertRaises(RunnerError): self.resolve()
        self.assertNotIn('citation', self.f.calls)
        self.assertEqual(self.h.flow.bodies[1], self.h.base)

    def test_discovery_cannot_change_frozen_supported_name_type(self):
        self.mixed, self.mutate_frozen = True, ('nameKind', 'screen_alias')
        with self.assertRaises(RunnerError): self.resolve()
        self.assertNotIn('citation', self.f.calls)
        self.assertEqual(self.h.flow.bodies[1], self.h.base)

    def test_completed_structurally_valid_but_invalid_scene_never_retries(self):
        self.invalid = True
        with self.assertRaises(RunnerError): self.resolve()
        ledger = self.extension()[discovery.KEY]['1']
        self.assertEqual(ledger['requests'][0]['status'], 'completed')
        self.assertEqual(len(self.discovery_payloads), 1)
        self.assertEqual(self.h.flow.bodies[1], self.h.base)
        self.h.no_http(fails=True)
        self.h.resume(); self.h.no_http(fails=True)
        self.assertEqual(self.h.ctx.calls, 0)

    def test_explicit_transport_retry_reuses_same_discovery_payload_only(self):
        self.failures = 1
        self.resolve()
        self.assertEqual(len(self.discovery_payloads), 2)
        self.assertEqual(self.discovery_payloads[0], self.discovery_payloads[1])
        ledger = self.extension()[discovery.KEY]['1']
        self.assertEqual([row['status'] for row in ledger['requests']], ['failed', 'completed'])
        self.assertEqual(self.f.calls.count('video'), 1)
        self.assertEqual(self.f.plan()['status'], 'committed')
        self.h.resume(); self.h.no_http()

    def test_three_transports_consume_budget_and_resume_does_not_reset(self):
        self.failures = 8
        with self.assertRaises(RunnerError): self.resolve()
        self.assertEqual(len(self.discovery_payloads), 3)
        self.assertTrue(all(row == self.discovery_payloads[0] for row in self.discovery_payloads))
        self.h.resume(); self.h.no_http(fails=True)
        self.assertEqual(self.h.ctx.calls, 0)

    def test_provider_safety_is_not_a_transport_retry(self):
        self.block = True
        with self.assertRaises(RunnerError): self.resolve()
        self.assertEqual(len(self.discovery_payloads), 1)
        self.assertEqual(self.f.calls.count('video'), 1)
        self.h.resume(); self.h.no_http(fails=True)

    def test_deleted_discovery_ledger_does_not_erase_paid_history(self):
        self.resolve()
        self.extension().pop(discovery.KEY)
        self.h.no_http(fails=True)

    def test_discovery_capsule_cannot_omit_parent_video(self):
        self.resolve()
        receipt = deepcopy(self.h.flow.body_records[1])
        extension = receipt['derivation']['adaptiveEvidence']['extension']
        extension['requests'] = [row for row in extension['requests'] if row['kind'] != 'video']
        self.assertFalse(self.h.flow.restore_session_valid(self.h.flow.sessions[receipt['session']],
            receipt, self.h.flow.bodies[1], self.h.ctx.run_id))

    def test_discovery_capsule_cannot_omit_discovery_ledger(self):
        self.resolve()
        receipt = deepcopy(self.h.flow.body_records[1])
        receipt['derivation']['adaptiveEvidence']['extension'].pop(discovery.KEY)
        self.assertFalse(self.h.flow.restore_session_valid(self.h.flow.sessions[receipt['session']],
            receipt, self.h.flow.bodies[1], self.h.ctx.run_id))

    def test_discovery_identity_is_bound_to_original_result(self):
        self.resolve()
        self.extension()[discovery.KEY]['1']['parentResultSHA256'] = 'f' * 64
        self.h.no_http(fails=True)


if __name__ == '__main__': unittest.main()
