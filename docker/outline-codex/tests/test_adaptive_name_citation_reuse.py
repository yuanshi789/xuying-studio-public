"""Paid v1 decisions and rejected-boundary text are reused by real v2 wire."""
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
RUNTIME = Path(os.environ.get('OUTLINE_IDENTITY_RUNTIME', str(HERE.parent / 'candidate')))
sys.path.insert(0, str(RUNTIME))
sys.path.insert(1, str(HERE.parent / 'baseline-tests') if (HERE.parent / 'baseline-tests').is_dir() else str(HERE))
os.environ['OUTLINE_IDENTITY_RUNTIME'] = str(RUNTIME)
os.environ['OUTLINE_GEMINI_WRITER_RUNTIME'] = str(RUNTIME)
import test_name_assertion_runtime as fixture
import desktop_name_assertion_runtime as legacy
import desktop_name_evidence_runtime as adaptive
import desktop_name_assertion_proof as proof
from run_store import RunnerError


class CitationReuseNativeTests(unittest.TestCase):
    def setUp(self):
        self.h = fixture.NameAssertionRuntimeTests('test_success_only_patches_original_spans_and_authenticates_receipt')
        self.h.setUp()
        self.plan = legacy._load(self.h.flow, legacy._history(self.h.flow))
        self.h.flow._name_assertion_ledger_lock = threading.RLock()
        self.h.flow._name_assertion_pixel_locks = {}
        self.supported = legacy._check_sources(self.h.flow, self.plan)
        # This is a real synthetic paid blind response that v1's linguistic
        # right-boundary heuristic rejects. Its original bytes stay immutable.
        self.h.visible_texts = ['顾清禾那小子']
        with patch('urllib.request.build_opener', return_value=self.h.opener()):
            legacy._text(self.h.flow, self.plan, legacy._frame(self.h.flow, 1, .4))
        self.h.visible_texts = []
        group, = legacy._pending_groups(self.plan)
        with patch('urllib.request.build_opener', return_value=self.h.opener()):
            with self.assertRaises(RunnerError):
                legacy._legacy_resolve_target(self.h.flow, self.plan, group, self.supported)
        self.old_requests = deepcopy(self.plan['requests'])
        self.calls_before = self.h.ctx.calls
        self.request_types = []

    def tearDown(self):
        self.h.tearDown()

    def opener(self, transient=False):
        test = self
        remaining = [transient]
        class Opener:
            def open(self, request, timeout):
                payload = json.loads(request.data)
                parts = payload['contents'][0]['parts']
                text = '\n'.join(part.get('text', '') for part in parts)
                if '<single_image_binding>' in text:
                    raise AssertionError('Previously paid name pixels must never be read again')
                material = test.h.material(text, 'name_assertion_material')
                test.request_types.append(material['mode'])
                if material['mode'] != 'citation-only':
                    raise AssertionError('No repeated full video is needed when actual name pixels exist')
                if any(part.get('inlineData', {}).get('mimeType') == 'video/mp4' for part in parts):
                    raise AssertionError('Citation-only repair unexpectedly sends full video')
                if remaining.pop() if remaining else False:
                    test.h.ctx.clients[-1]._record_body_sent()
                    test.h.f.requests.append(payload)
                    raise HTTPError(request.full_url, 503, 'Synthetic unavailable',
                        {'Content-Type': 'application/json'}, io.BytesIO(b'{}'))
                frame = next(frame for frame in material['frames'] if frame['timeSeconds'] == .4)
                by_id = {frame['frameId']: frame for frame in material['frames']}
                raw = {'kind': 'name_evidence_patch_v1', 'targetEpisode': 1, 'decisions': [
                    {key: row[key] for key in ('occurrenceId', 'resolution', 'canonicalName', 'referenceKind')}
                    | {'nameKind': 'full_name', 'nameEvidence': [{'frameId': frame['frameId'], 'timeSeconds': .4,
                         'quote': '顾清禾那小子', 'nameStart': 0, 'nameEnd': 3}],
                       'sceneEvidence': [{**item, 'timeSeconds': by_id[item['frameId']]['timeSeconds']}
                           for item in row['evidence']], 'reason': '保留原完整视频语义，仅补全已有逐字文字证据。'}
                    for row in material['priorDecision']['decisions']]}
                return test.h.f.opener(fixture.wire.reply(result=raw)).open(request, timeout)
        return Opener()

    def run_recovery(self, transient=False):
        with patch('urllib.request.build_opener', return_value=self.opener(transient)):
            legacy.resolve_name_assertions(self.h.flow)
        plan = self.h.ctx.checkpoints[legacy.KEY]
        self.assertEqual(plan['requests'], self.old_requests)
        self.assertEqual(len([row for row in plan['requests'] if row['kind'] == 'video']), 2)
        self.assertEqual(plan['limits']['videoRequestsPerTarget'], 2)
        self.assertFalse(any(row['kind'] == 'name-text' for row in plan[adaptive.KEY]['requests']))
        self.assertEqual(plan['status'], 'committed')
        return plan

    def test_citation_only_uses_existing_real_blind_text_with_zero_new_video_or_ocr(self):
        plan = self.run_recovery()
        self.assertEqual(self.request_types, ['citation-only'])
        self.assertEqual(self.h.ctx.calls - self.calls_before, 1)
        record = plan[adaptive.KEY]['requests'][0]
        actual = proof.source(self.h.flow, plan[adaptive.KEY], record)
        self.assertEqual(actual['transport'], 'gemini-native-text')
        self.assertEqual(actual['inputVideos'], 0)
        self.assertEqual(self.h.flow.bodies[1]['notes'], self.h.base['notes'])
        with patch('urllib.request.build_opener', side_effect=AssertionError('No repeat HTTP')):
            legacy.resolve_name_assertions(self.h.flow)

    def test_citation_only_transient_failure_keeps_consumption_and_retries_same_wire(self):
        plan = self.run_recovery(transient=True)
        self.assertEqual(self.request_types, ['citation-only', 'citation-only'])
        records = plan[adaptive.KEY]['requests']
        self.assertEqual([row['status'] for row in records], ['failed', 'completed'])
        self.assertEqual(records[0]['requestPrompt'], records[1]['requestPrompt'])
        self.assertEqual(self.h.ctx.calls - self.calls_before, 2)
        self.h.resume()
        with patch('urllib.request.build_opener', side_effect=AssertionError('No repeat HTTP after restart')):
            legacy.resolve_name_assertions(self.h.flow)


if __name__ == '__main__':
    unittest.main()
