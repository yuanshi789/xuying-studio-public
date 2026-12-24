"""Discovery plus citation through actual native HTTP/receipt boundaries."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

import test_name_citation_recovery_native as citation_fixture
import test_name_assertion_runtime as fixtures
import desktop_name_assertion_runtime as runtime
import desktop_name_discovery_runtime as discovery
import desktop_name_citation_recovery as citation
import desktop_identity_name_evidence as names
import validation as v
from run_store import RunnerError


class DiscoveryNativeTests(unittest.TestCase):
    def setUp(self):
        self.base = citation_fixture.CitationRecoveryNativeTests('test_empty_sample_nearby_blind_then_one_citation_commits')
        self.base.setUp()
        self.h = self.base.h
        self.calls = self.base.calls
        self.unresolved_discovery = False
        self.mixed = False

    def tearDown(self): self.base.tearDown()

    def opener(self):
        test, supported = self, self.base.opener()
        class Opener:
            def open(self, request, timeout):
                payload = json.loads(request.data)
                text = '\n'.join(row.get('text', '') for row in payload['contents'][0]['parts'])
                if '<name_assertion_material>' not in text:
                    return supported.open(request, timeout)
                material = test.h.material(text, 'name_assertion_material')
                is_discovery = 'priorUnresolvedDecision' in material
                if is_discovery and not test.unresolved_discovery:
                    reply = supported.open(request, timeout)
                    test.calls[-1] = 'discovery'
                    return reply
                test.calls.append('discovery' if is_discovery else 'video')
                group = material['group']
                raw = {'kind': 'name_evidence_patch_v1', 'targetEpisode': group['targetEpisode'], 'decisions': [
                    {'occurrenceId': row['occurrenceId'], 'resolution': 'unresolved', 'canonicalName': '',
                        'referenceKind': 'unresolved', 'nameKind': 'unresolved', 'nameEvidence': [], 'sceneEvidence': [],
                        'reason': '没有旧拼写，但需要继续原片发现'} for row in group['occurrences']]}
                return test.h.f.opener(fixtures.wire.reply(result=raw)).open(request, timeout)
        return Opener()

    def resolve(self):
        with patch('urllib.request.build_opener', return_value=self.opener()):
            runtime.resolve_name_assertions(self.h.flow)

    def plan(self): return self.h.ctx.checkpoints[runtime.KEY]

    def test_unresolved_discovers_then_repairs_citation(self):
        self.resolve()
        self.assertEqual(self.calls, ['video', 'discovery', 'blind', 'blind', 'citation'])
        extension = self.plan()['adaptiveNameEvidence']
        self.assertEqual(len(extension[discovery.KEY]['1']['requests']), 1)
        self.assertEqual(len(extension[citation.KEY]['1']['requests']), 1)
        self.assertEqual(self.plan()['status'], 'committed')
        self.assertEqual(self.h.flow.repairs[-1]['httpRequests'], 5)
        self.assertEqual(self.h.flow.repairs[-1]['discoveryHttpRequests'], 1)
        self.assertEqual(self.h.flow.repairs[-1]['citationHttpRequests'], 1)

    def test_discovery_and_citation_same_run_replay_zero_http(self):
        self.resolve()
        before = deepcopy(self.h.ctx.sessions)
        self.h.no_http()
        self.assertEqual(self.h.ctx.sessions, before)

    def test_discovery_and_citation_cross_run_replay_zero_http(self):
        self.resolve()
        self.h.resume()
        self.h.no_http()
        self.assertEqual(self.h.ctx.calls, 0)

    def test_discovery_capsule_restores_original_parent_and_both_children(self):
        self.resolve()
        receipt = self.h.flow.body_records[1]
        self.assertTrue(self.h.flow.restore_session_valid(self.h.flow.sessions[receipt['session']],
            receipt, self.h.flow.bodies[1], self.h.ctx.run_id))
        extension = receipt['derivation']['adaptiveEvidence']['extension']
        self.assertIn(discovery.KEY, extension)
        self.assertIn(citation.KEY, extension)

    def test_completed_unresolved_discovery_never_repeats(self):
        self.unresolved_discovery = True
        with self.assertRaises(RunnerError): self.resolve()
        self.assertEqual(self.calls, ['video', 'discovery', 'video'])
        self.h.no_http(fails=True)
        self.h.resume()
        self.h.no_http(fails=True)
        self.assertEqual(self.h.ctx.calls, 0)

    def test_unknown_discovery_reservation_never_reissues(self):
        class Crash(Exception): pass
        original = self.h.flow._ask_native
        def crash(scope, *args, **kwargs):
            if scope.startswith('name-discovery-'): raise Crash()
            return original(scope, *args, **kwargs)
        with patch.object(self.h.flow, '_ask_native', side_effect=crash), self.assertRaises(Crash): self.resolve()
        self.h.no_http(fails=True)
        self.assertEqual(self.calls, ['video'])

    def test_completed_discovery_before_marker_recovers_then_finishes(self):
        class Crash(Exception): pass
        original = self.h.flow._ask_native
        def crash(scope, *args, **kwargs):
            result = original(scope, *args, **kwargs)
            if scope.startswith('name-discovery-'): raise Crash()
            return result
        with patch.object(self.h.flow, '_ask_native', side_effect=crash), self.assertRaises(Crash): self.resolve()
        self.resolve()
        self.assertEqual(self.calls, ['video', 'discovery', 'blind', 'blind', 'citation'])

    def test_cross_episode_citation_uses_same_video_and_replays_across_run(self):
        self.h.flow.videos[2] = {**self.h.flow.videos[1], 'episode': 2}
        source = {'episode': 2, 'persons': [{'name': '别处旧名', 'description': '同一个穿西装男子',
            'nameEvidence': '0.4秒字幕称呼'}], 'scenes': [{'start': .2, 'end': .6, 'description': '男子接电话'}]}
        self.h.flow.sources[2] = source
        self.h.flow.source_sessions[2] = 'synthetic-source-2'
        self.h.flow.reads['synthetic-source-2'] = {'session': 'synthetic-source-2',
            'observationSha256': v.digest(source), 'videoSha256': self.h.flow.videos[2]['sha256'],
            'nativeMediaReceipt': {'syntheticSourceOnly': 2}, 'originalRunId': self.h.ctx.run_id}
        original, test = self.opener(), self
        class Opener:
            def open(self, request, timeout):
                payload = json.loads(request.data)
                text = '\n'.join(row.get('text', '') for row in payload['contents'][0]['parts'])
                if '<single_image_binding>' in text:
                    test.calls.append('blind')
                    material = test.h.material(text, 'single_image_binding')
                    raw = {'kind': 'identity_name_text', 'frameKey': material['frameKey'],
                        'imageSha256': material['imageSha256'], 'uncertain': False,
                        'visibleTexts': [test.base.canonical] if material['frameKey'] == names.frame_key(test.h.frame(2, .9)) else []}
                elif '<name_assertion_material>' in text and 'priorUnresolvedDecision' in text:
                    test.calls.append('discovery')
                    material = test.h.material(text, 'name_assertion_material')
                    target = next(row for row in material['frames'] if row['episode'] == 1)
                    other = next(row for row in material['frames'] if row['episode'] == 2 and row['timeSeconds'] == .4)
                    raw = {'kind': 'name_evidence_patch_v1', 'targetEpisode': 1, 'decisions': [
                        {'occurrenceId': row['occurrenceId'], 'resolution': 'supported', 'canonicalName': test.base.canonical,
                            'referenceKind': 'on_screen', 'nameKind': 'full_name',
                            'nameEvidence': [{'frameId': other['frameId'], 'timeSeconds': .4,
                                'quote': test.base.canonical, 'nameStart': 0, 'nameEnd': 3}],
                            'sceneEvidence': [{'frameId': target['frameId'], 'timeSeconds': target['timeSeconds'],
                                'quote': '目标完整视频确认同人'}], 'reason': '邻集原图姓名与目标角色连续'}
                        for row in material['group']['occurrences']]}
                else:
                    return original.open(request, timeout)
                return test.h.f.opener(fixtures.wire.reply(result=raw)).open(request, timeout)
        with patch('urllib.request.build_opener', return_value=Opener()):
            runtime.resolve_name_assertions(self.h.flow)
        self.assertEqual(self.calls, ['video', 'discovery', 'blind', 'blind', 'citation'])
        ledger = self.plan()['adaptiveNameEvidence'][citation.KEY]['1']
        self.assertEqual(ledger['navigation'][0]['episode'], 2)
        self.assertEqual(ledger['navigation'][0]['frame']['episode'], 2)
        self.assertEqual(ledger['navigation'][0]['frame']['timeSeconds'], .9)
        self.h.resume()
        self.h.no_http()
        self.assertEqual(self.h.ctx.calls, 0)


if __name__ == '__main__': unittest.main()
