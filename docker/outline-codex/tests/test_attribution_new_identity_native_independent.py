"""Synthetic native receipts: correct a proposal name with a new blind pixel."""
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
RUNTIME = Path(os.environ.get('OUTLINE_IDENTITY_RUNTIME', str(HERE.parent / 'candidate')))
os.environ['OUTLINE_IDENTITY_RUNTIME'] = os.environ['OUTLINE_GEMINI_WRITER_RUNTIME'] = str(RUNTIME)
sys.path[:0] = [str(RUNTIME), str(HERE.parent / 'tests'),
    str(HERE.parents[1] / 'identity-scene-recovery-release-v4/independent-tests')]

import test_attribution_verification_native as fixture
import desktop_identity_name_evidence as names
import desktop_attribution_verification as verification
import desktop_semantic_recovery as semantic
import validation as v


class AttributionNewIdentityNativeIndependentTests(unittest.TestCase):
    def test_original_unresolved_identity_uses_new_blind_pixel_and_restores_without_http(self):
        f = fixture.VerificationNative(
            'test_one_response_repairs_only_proposed_edits_and_capsule_restores')
        f.setUp()
        self.addCleanup(f.doCleanups)
        synthetic_name, second = '陈若宁', .625
        new_frame = f.f.h.frame(1, second)
        new_key = names.frame_key(new_frame)
        blind_calls, frozen_decisions, proposals = [], [], []

        def revise(raw, material):
            if material.get('verificationProtocol') != verification.PROTOCOL:
                return
            proposals.append(deepcopy(material['revisionCandidate']))
            frozen_decisions.extend(deepcopy([row for row in material['parentDecision']['decisions']
                if row['resolution'] == 'supported']))
            self.assertEqual(len(raw['decisions']), 1)
            key = raw['decisions'][0]['occurrenceId']
            raw['decisions'][0] = {
                'occurrenceId': key, 'resolution': 'supported',
                'canonicalName': synthetic_name, 'referenceKind': 'on_screen',
                'nameKind': 'full_name', 'reason': '合成原片新时点显示被误认为母亲的实际人物姓名',
                'nameEvidence': [{'frameId': '', 'timeSeconds': second,
                    'quote': synthetic_name, 'nameStart': 0, 'nameEnd': len(synthetic_name)}],
                'sceneEvidence': [{'frameId': '', 'timeSeconds': second,
                    'quote': '合成原片人物说明此事'}]}
            raw['attributionCorrections'] = []

        f.f.mutate = revise
        delegate = f.f.opener()
        outer = self

        class Opener:
            def open(self, request, timeout):
                payload = json.loads(request.data)
                text = '\n'.join(part.get('text', '') for part in payload['contents'][0]['parts'])
                if '<single_image_binding>' in text:
                    material = f.f.h.material(text, 'single_image_binding')
                    if material['frameKey'] == new_key:
                        blind_calls.append(deepcopy(material))
                        reply = {'kind': 'identity_name_text', 'frameKey': material['frameKey'],
                            'imageSha256': material['imageSha256'], 'uncertain': False,
                            'visibleTexts': [synthetic_name]}
                        return f.f.h.f.opener(fixture.fixture.fixture.fixtures.wire.reply(
                            result=reply)).open(request, timeout)
                return delegate.open(request, timeout)

        with patch('urllib.request.build_opener', return_value=Opener()):
            fixture.fixture.runtime.resolve_name_assertions(f.f.h.flow)
        plan = f.f.plan()
        self.assertEqual(plan['status'], 'committed')
        self.assertEqual(len(proposals), 1)
        self.assertEqual(len(blind_calls), 1)
        self.assertEqual(blind_calls[0]['imageSha256'], new_frame['sha256'])
        extension = plan['adaptiveNameEvidence']
        parent = extension[semantic.KEY]['1']['requests'][-1]
        parent_actual = f.f.h.ctx.session(parent['session'])
        self.assertEqual(v.digest(parent_actual), proposals[0]['source']['sessionSha256'])
        self.assertEqual(parent_actual['result'], proposals[0]['response'])
        record = extension[verification.KEY]['1']['requests'][-1]
        self.assertEqual(record['verificationKeys'], [new_key])
        self.assertEqual([row['timeSeconds'] for row in record['evidenceFrames']], [second])
        self.assertEqual(len(extension[verification.KEY]['1']['requests']), 1)
        actual = f.f.h.ctx.session(record['session'])
        self.assertEqual(actual['result']['decisions'][0]['canonicalName'], synthetic_name)
        self.assertEqual(actual['inputVideos'], 1)
        self.assertEqual(actual['httpRequests'], 1)
        self.assertTrue(frozen_decisions)
        self.assertTrue(f.f.h.flow.bodies[1]['summary'].startswith('顾清禾'))
        self.assertTrue(f.f.h.flow.bodies[1]['synopsis'].startswith('顾清禾'))
        self.assertTrue(f.f.h.flow.bodies[1]['content'].startswith(synthetic_name + '说明此事'))
        self.assertEqual(f.f.h.flow.bodies[1]['notes'], f.f.h.base['notes'])
        receipt = f.f.h.flow.body_records[1]
        self.assertTrue(f.f.h.flow.restore_session_valid(f.f.h.flow.sessions[receipt['session']],
            receipt, f.f.h.flow.bodies[1], f.f.h.ctx.run_id))
        f.f.h.no_http()
        f.resume()
        f.f.h.no_http()
        self.assertEqual(f.f.h.ctx.calls, 0)


if __name__ == '__main__':
    unittest.main()
