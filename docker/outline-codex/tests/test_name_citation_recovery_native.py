"""New citation recovery through native synthetic HTTP receipts and durable replay."""
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
RUNTIME = Path(os.environ.get('OUTLINE_IDENTITY_RUNTIME', str(HERE.parent / 'candidate')))
sys.dont_write_bytecode = True
sys.path.insert(0, str(RUNTIME))
sys.path.insert(1, str(HERE.parent / 'baseline-tests'))
os.environ['OUTLINE_IDENTITY_RUNTIME'] = str(RUNTIME)
os.environ['OUTLINE_GEMINI_WRITER_RUNTIME'] = str(RUNTIME)
import test_name_assertion_runtime as fixtures
import desktop_name_assertion_runtime as runtime
import desktop_name_assertion_commit as commit
import desktop_name_citation_recovery as citation
import desktop_name_citation_recovery_runtime as recovery
import desktop_identity_name_evidence as names
import validation as v
from run_store import RunnerError


class CitationRecoveryNativeTests(unittest.TestCase):
    def setUp(self):
        self.h = fixtures.NameAssertionRuntimeTests('test_success_only_patches_original_spans_and_authenticates_receipt')
        self.h.setUp()
        self.calls = []
        self.canonical = '程晚棠'
        self.good_time = .9
        self.bad_citation = False

    def tearDown(self):
        self.h.tearDown()

    def opener(self):
        test = self
        class Opener:
            def open(self, request, timeout):
                payload = json.loads(request.data)
                text = '\n'.join(row.get('text', '') for row in payload['contents'][0]['parts'])
                if '<single_image_binding>' in text:
                    test.calls.append('blind')
                    material = test.h.material(text, 'single_image_binding')
                    good_key = names.frame_key(test.h.frame(1, test.good_time))
                    raw = {'kind': 'identity_name_text', 'frameKey': material['frameKey'],
                        'imageSha256': material['imageSha256'], 'uncertain': False,
                        'visibleTexts': [test.canonical] if material['frameKey'] == good_key else []}
                elif '<name_citation_material>' in text:
                    test.calls.append('citation')
                    material = test.h.material(text, 'name_citation_material')
                    parent = material['parentDecision']
                    matches = citation.supports(parent, material['frames'], material['nameTexts'])
                    raw = {'kind': citation.RESPONSE_KIND, 'targetEpisode': parent['targetEpisode'],
                        'parentResultSHA256': v.digest(parent), 'citations': [
                            {'occurrenceId': row['occurrenceId'], 'nameEvidence': matches[row['occurrenceId']][:1]}
                            for row in parent['decisions']]}
                    if test.bad_citation:
                        raw['citations'][0]['canonicalName'] = '虚构名字'
                else:
                    test.calls.append('video')
                    material = test.h.material(text, 'name_assertion_material')
                    group = material['group']
                    scene = next(row for row in material['frames'] if row['episode'] == group['targetEpisode'])
                    raw = {'kind': 'name_evidence_patch_v1', 'targetEpisode': group['targetEpisode'], 'decisions': [
                        {'occurrenceId': row['occurrenceId'], 'resolution': 'supported', 'canonicalName': test.canonical,
                        'referenceKind': 'on_screen', 'nameKind': 'full_name',
                        'nameEvidence': [{'frameId': '', 'timeSeconds': .4, 'quote': test.canonical, 'nameStart': 0, 'nameEnd': 3}],
                        'sceneEvidence': [{'frameId': scene['frameId'], 'timeSeconds': scene['timeSeconds'], 'quote': '目标人物递文件'}],
                        'reason': '合成原视频语义已经完成，仅姓名采样落在无字帧'} for row in group['occurrences']]}
                return test.h.f.opener(fixtures.wire.reply(result=raw)).open(request, timeout)
        return Opener()

    def resolve(self):
        with patch('urllib.request.build_opener', return_value=self.opener()):
            runtime.resolve_name_assertions(self.h.flow)

    def plan(self):
        return self.h.ctx.checkpoints[runtime.KEY]

    def test_empty_sample_nearby_blind_then_one_citation_commits(self):
        self.resolve()
        self.assertEqual(self.calls, ['video', 'blind', 'blind', 'citation'])
        plan = self.plan()
        self.assertEqual(plan['status'], 'committed')
        extension = plan['adaptiveNameEvidence']
        self.assertEqual([row['kind'] for row in extension['requests']], ['video', 'name-text', 'name-text'])
        ledger = extension[citation.KEY]['1']
        self.assertEqual(len(ledger['requests']), 1)
        self.assertEqual(ledger['navigation'][0]['timeSeconds'], .9)
        self.assertEqual(ledger['navigation'][0]['origin'], 'program-neighbor-search')
        self.assertEqual(self.h.flow.bodies[1]['content'], self.h.base['content'].replace('林昭远', self.canonical))
        self.assertEqual(self.h.flow.bodies[1]['notes'], self.h.base['notes'])
        native = self.h.ctx.sessions[ledger['requests'][0]['session']]
        self.assertEqual(native['inputVideos'], 0)
        self.assertEqual(native['httpRequests'], 1)
        self.assertFalse(self.h.flow.body_records[1]['factualAccuracyVerified'])

    def test_same_run_replay_is_zero_new_http(self):
        self.resolve()
        before, calls = deepcopy(self.h.ctx.sessions), self.h.ctx.calls
        self.h.no_http()
        self.assertEqual(self.h.ctx.sessions, before)
        self.assertEqual(self.h.ctx.calls, calls)

    def test_cross_run_json_replay_keeps_all_paid_calls(self):
        self.resolve()
        before = deepcopy(self.plan()['adaptiveNameEvidence'])
        self.h.resume()
        self.h.no_http()
        self.assertEqual(self.h.ctx.calls, 0)
        self.assertEqual(self.plan()['adaptiveNameEvidence'], before)

    def test_body_receipt_restores_full_citation_proof(self):
        self.resolve()
        receipt = self.h.flow.body_records[1]
        self.assertTrue(self.h.flow.restore_session_valid(self.h.flow.sessions[receipt['session']],
            receipt, self.h.flow.bodies[1], self.h.ctx.run_id))
        self.assertIn(citation.KEY, receipt['derivation']['adaptiveEvidence']['extension'])

    def test_no_subtitle_in_bound_neighborhood_stays_uncommitted(self):
        self.good_time = .8
        with self.assertRaises(RunnerError): self.resolve()
        self.assertEqual(self.calls, ['video', 'blind', 'blind'])
        self.assertEqual(self.h.flow.bodies[1], self.h.base)
        self.h.no_http(fails=True)

    def test_unknown_citation_reservation_cannot_reissue(self):
        class Crash(Exception): pass
        original = self.h.flow._ask_native
        def crash(scope, *args, **kwargs):
            if scope.startswith('name-citation-repair-'): raise Crash()
            return original(scope, *args, **kwargs)
        with patch.object(self.h.flow, '_ask_native', side_effect=crash), self.assertRaises(Crash): self.resolve()
        self.h.no_http(fails=True)
        self.assertEqual(self.calls, ['video', 'blind', 'blind'])

    def test_http_completed_before_marker_recovers_without_new_http(self):
        class Crash(Exception): pass
        original = self.h.flow._ask_native
        def crash(scope, *args, **kwargs):
            result = original(scope, *args, **kwargs)
            if scope.startswith('name-citation-repair-'): raise Crash()
            return result
        with patch.object(self.h.flow, '_ask_native', side_effect=crash), self.assertRaises(Crash): self.resolve()
        self.h.no_http()
        self.assertEqual(self.calls, ['video', 'blind', 'blind', 'citation'])


if __name__ == '__main__': unittest.main()
