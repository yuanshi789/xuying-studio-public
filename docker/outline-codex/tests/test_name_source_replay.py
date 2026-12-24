"""Source-name typo recovery from authenticated, already consumed native calls.

Synthetic Gemini HTTP responses use the real wire, receipts and reservation
machinery. The published validator creates the old two-call failure ledger;
the candidate must replay it with no model request and retain both calls.
"""
from copy import deepcopy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
AUDIT = HERE.parents[1]
RELEASE = HERE.parent
RUNTIME = Path(os.environ.get('OUTLINE_IDENTITY_RUNTIME', str(HERE.parent / 'candidate')))
BASE = RELEASE
sys.dont_write_bytecode = True
sys.path.insert(0, str(RUNTIME))
os.environ['OUTLINE_IDENTITY_RUNTIME'] = str(RUNTIME)
os.environ['OUTLINE_GEMINI_WRITER_RUNTIME'] = str(RUNTIME)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


helpers = load('source_replay_wire_helpers', BASE / 'tests/legacy_test_name_assertion_runtime.py')
fixtures = load('source_replay_pure_helpers', BASE / 'tests/legacy_test_name_assertions.py')
legacy = load('source_replay_published_assertions', BASE / 'tests/legacy_desktop_name_assertions.py')
legacy_runtime = load('source_replay_published_runtime', BASE / 'tests/legacy_desktop_name_assertion_runtime.py')
import desktop_name_assertions as pure
import desktop_name_assertion_runtime as runtime
import desktop_name_assertion_proof as proof
import validation as v
from run_store import RunnerError


class SourceTypoPureTests(unittest.TestCase):
    def fixture(self):
        before, group, frames, texts, raw = fixtures.fixture(canonical='顾清禾')
        for row in group['sourcePersons']:
            if row['episode'] == 2 and row['person']['name'] == '顾清禾':
                row['person']['name'] = '顾青禾'
        group = pure._bind_group(group)
        return before, group, frames, texts, raw

    def test_observation_typo_cannot_veto_verified_original_name_pixels(self):
        before, group, frames, texts, raw = self.fixture()
        with self.assertRaisesRegex(legacy.InvalidNameAssertion, '来源集'):
            legacy.validate_name_assertion(raw, group, before, frames, texts)
        result = pure.validate_name_assertion(raw, group, before, frames, texts)
        self.assertEqual(result['unresolvedOccurrenceIds'], [])
        self.assertTrue(all('顾清禾' in result['body'][field] for field in pure.BODY_FIELDS))
        self.assertEqual(result['body']['notes'], before['notes'])

    def test_source_typo_exception_still_requires_independent_text(self):
        before, group, frames, texts, raw = self.fixture()
        with self.assertRaises(ValueError):
            pure.validate_name_assertion(raw, group, before, frames, {})

    def test_source_typo_exception_rejects_wrong_pixel_or_transcription(self):
        for mode in ('image-sha', 'frame-key', 'time', 'wrong-spelling'):
            before, group, frames, texts, raw = self.fixture()
            if mode == 'image-sha':
                texts['name']['imageSha256'] = 'f' * 64
            elif mode == 'frame-key':
                texts['name']['frameKey'] = 'f' * 64
            elif mode == 'time':
                frames[0]['timeSeconds'] += .1
            else:
                texts['name']['visibleTexts'] = ['顾青禾']
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                pure.validate_name_assertion(raw, group, before, frames, texts)


class SourceReplayNativeTests(unittest.TestCase):
    # Reuse helpers without inheriting/importing another TestCase into discovery.
    tearDown = helpers.NameAssertionRuntimeTests.tearDown
    frame = helpers.NameAssertionRuntimeTests.frame
    material = staticmethod(helpers.NameAssertionRuntimeTests.material)
    opener = helpers.NameAssertionRuntimeTests.opener
    resolve = helpers.NameAssertionRuntimeTests.resolve
    no_http = helpers.NameAssertionRuntimeTests.no_http
    plan = helpers.NameAssertionRuntimeTests.plan
    resume = helpers.NameAssertionRuntimeTests.resume

    def setUp(self):
        helpers.NameAssertionRuntimeTests.setUp(self)
        self.flow.sources[1]['persons'][1]['nameEvidence'] = '0.1秒只称顾先生'
        video = self.f.root / 'source-2.mp4'
        raw = b'\x00\x00\x00\x18ftypisomsynthetic-source-two'
        video.write_bytes(raw)
        self.flow.videos[2] = {'path': str(video), 'sha256': hashlib.sha256(raw).hexdigest(),
            'sizeBytes': len(raw), 'episode': 2, 'durationSeconds': 1.0}
        self.flow.sources[2] = {'episode': 2, 'persons': [{'name': '顾青禾',
            'description': '同一穿西装男子', 'nameEvidence': '0.25秒字卡顾青禾'}], 'scenes': []}
        for episode in (1, 2):
            name = f'synthetic-source-{episode}'
            self.flow.source_sessions[episode] = name
            self.flow.reads[name] = {'session': name, 'observationSha256': v.digest(self.flow.sources[episode]),
                'videoSha256': self.flow.videos[episode]['sha256'],
                'nativeMediaReceipt': {'syntheticSourceOnly': episode}, 'originalRunId': self.ctx.run_id}
        self.video_attempt = 0
        self.later_mode = 'unresolved'
        self.first_partial = False

    def verdict(self, material, unresolved=False):
        self.video_attempt += 1
        later = self.video_attempt > 1
        unresolved = later and self.later_mode == 'unresolved'
        canonical = '顾青禾' if later and self.later_mode == 'conflicting-name' else '顾清禾'
        name_frame = next(frame for frame in material['frames'] if frame['episode'] == 2)
        target_frame = next(frame for frame in material['frames'] if frame['episode'] == 1)
        result = {'kind': pure.RESPONSE_KIND, 'targetEpisode': 1, 'decisions': [
            {'occurrenceId': row['occurrenceId'], 'resolution': 'unresolved' if unresolved else 'supported',
                'canonicalName': '' if unresolved else canonical,
                'referenceKind': 'unresolved' if unresolved else 'on_screen',
                'evidence': [] if unresolved else [
                    {'frameId': name_frame['frameId'], 'quote': canonical},
                    {'frameId': target_frame['frameId'], 'quote': '目标集男子递交文件'}],
                'reason': 'synthetic unresolved' if unresolved else 'synthetic observed identity'}
            for row in material['group']['occurrences']]}
        if later and self.later_mode == 'mixed-name':
            result['decisions'][0].update(canonicalName='顾青禾')
            result['decisions'][0]['evidence'][0]['quote'] = '顾青禾'
        if not later and self.first_partial:
            result['decisions'][-1].update(resolution='unresolved', canonicalName='',
                referenceKind='unresolved', evidence=[], reason='synthetic first attempt has one unresolved span')
        return result

    def old_ledger(self, later_mode='unresolved'):
        self.later_mode = later_mode
        # Only the old semantic validator/runtime builds the historical fixture.
        # Native ask, source authentication and HTTP wire are always real code.
        with patch.object(pure, 'validate_name_assertion', legacy.validate_name_assertion), \
                patch('urllib.request.build_opener', return_value=self.opener()):
            with self.assertRaises(RunnerError):
                legacy_runtime.resolve_name_assertions(self.flow)
        videos = [row for row in self.plan()['requests'] if row['kind'] == 'video']
        self.assertEqual(len(videos), 2)
        self.assertTrue(all(row['status'] == 'completed' for row in videos))
        self.assertEqual(videos[0]['validationError'], '画面姓名原图不属于该原读姓名候选的来源集')
        self.assertIn('来源集', videos[1]['group']['retryFeedback'][0]['programError'])
        self.assertEqual(videos[0]['frames'], videos[1]['frames'])
        self.assertEqual(videos[0]['nameTexts'], videos[1]['nameTexts'])
        self.assertEqual(self.flow.bodies[1], self.base)
        self.assertNotEqual(self.plan()['status'], 'committed')
        return deepcopy(self.plan())

    def test_first_supported_old_veto_replayed_with_all_consumed_requests(self):
        before = self.old_ledger()
        old_sessions = deepcopy(self.ctx.sessions)
        count = self.ctx.calls
        self.no_http()
        self.assertEqual(self.ctx.calls, count)
        self.assertEqual(self.ctx.sessions, old_sessions)
        self.assertEqual(self.plan()['requests'], before['requests'])
        self.assertEqual(self.plan()['status'], 'committed')
        for field in v.TARGETS:
            self.assertEqual(self.flow.bodies[1][field], self.base[field].replace('林昭远', '顾清禾'))
        self.assertEqual(self.ctx.checkpoints['desktop-body-1'], self.body_checkpoint)
        first = next(row for row in before['requests'] if row['kind'] == 'video')
        receipt = self.flow.body_records[1]
        self.assertEqual(receipt['session'], first['session'])
        self.assertTrue(self.flow.restore_session_valid(self.flow.sessions[receipt['session']], receipt,
            self.flow.bodies[1], self.ctx.run_id))
        self.no_http()
        self.assertEqual(self.ctx.calls, count)

    def test_cross_run_json_replay_preserves_both_paid_attempts(self):
        before = self.old_ledger()
        self.resume()
        self.no_http()
        self.assertEqual(self.ctx.calls, 0)
        self.assertEqual(proof.plain(self.plan()['requests']), proof.plain(before['requests']))
        self.assertEqual(len([row for row in self.plan()['requests'] if row['kind'] == 'video']), 2)
        receipt = self.flow.body_records[1]
        self.assertEqual(receipt['originalRunId'], 'c' * 32)
        self.assertTrue(self.flow.restore_session_valid(self.flow.sessions[receipt['session']], receipt,
            self.flow.bodies[1], 'c' * 32))
        self.no_http()
        self.assertEqual(self.ctx.calls, 0)

    def test_deleted_second_request_cannot_reset_consumed_budget(self):
        self.old_ledger()
        self.plan()['requests'].pop()
        self.no_http(fails=True)

    def test_damaged_second_request_is_not_ignored(self):
        original = self.old_ledger()
        for field in ('requestPrompt', 'sessionSha256', 'verificationKeys', 'retry-feedback'):
            with self.subTest(field=field):
                self.ctx.checkpoints[runtime.KEY] = deepcopy(original)
                second = [row for row in self.plan()['requests'] if row['kind'] == 'video'][1]
                if field == 'requestPrompt':
                    second[field] += ' altered'
                elif field == 'retry-feedback':
                    second['group']['retryFeedback'][0]['programError'] = 'forged failure'
                elif field == 'verificationKeys':
                    second[field] = ['f' * 64]
                else:
                    second[field] = 'f' * 64
                self.no_http(fails=True)

    def test_native_second_result_tampering_cannot_be_ignored(self):
        self.old_ledger()
        second = [row for row in self.plan()['requests'] if row['kind'] == 'video'][1]
        self.ctx.sessions[second['session']]['result']['decisions'][0]['reason'] = 'changed after completion'
        self.no_http(fails=True)

    def test_authenticated_blind_text_remains_required_during_recovery(self):
        self.old_ledger()
        text = next(row for row in self.plan()['requests'] if row['kind'] == 'name-text')
        self.ctx.sessions[text['session']]['result']['visibleTexts'] = ['顾青禾']
        self.no_http(fails=True)

    def test_conflicting_later_canonical_name_prevents_first_result_selection(self):
        self.old_ledger(later_mode='conflicting-name')
        self.no_http(fails=True)

    def test_any_later_supported_claim_prevents_historical_exception(self):
        self.old_ledger(later_mode='mixed-name')
        self.no_http(fails=True)

    def test_extra_actual_paid_attempt_after_success_is_rejected(self):
        self.old_ledger()
        self.no_http()
        first = next(row for row in self.plan()['requests'] if row['kind'] == 'video')
        prompt, schema = proof.request(first)
        with patch('urllib.request.build_opener', return_value=self.opener()):
            self.flow._ask_native('name-assertion-video-1', prompt, schema,
                video=self.flow.videos[1], images=[frame['path'] for frame in first['frames']],
                request_session=runtime.reservation.session_name('name-assertion-video-1'))
        self.no_http(fails=True)

    def test_forged_old_error_cannot_authorize_repeat_after_original_success(self):
        self.flow.sources[2]['persons'][0].update(name='顾清禾', nameEvidence='0.25秒字卡顾清禾')
        self.flow.reads['synthetic-source-2']['observationSha256'] = v.digest(self.flow.sources[2])
        self.resolve()
        plan = self.plan()
        first = next(row for row in plan['requests'] if row['kind'] == 'video')
        first['validationError'] = '画面姓名原图不属于该原读姓名候选的来源集'
        scoped = deepcopy(first['group'])
        scoped['retryFeedback'] = [{'attempt': 1, 'session': first['session'],
            'callResultSha256': first['sessionSummary']['callResultSha256'],
            'programError': first['validationError']}]
        with patch('urllib.request.build_opener', return_value=self.opener()):
            later = runtime._call(self.flow, plan, {'kind': 'video', 'targetEpisode': 1,
                'group': scoped, 'frames': first['frames'], 'nameTexts': first['nameTexts']})
        later['verificationKeys'] = []
        plan['status'] = 'sources-checked'
        for key in ('afterBodies', 'afterBodySetSha256', 'receipts', 'changedEpisodes'):
            plan.pop(key, None)
        self.ctx.checkpoint(runtime.KEY, plan)
        self.flow.bodies[1] = deepcopy(self.base)
        self.flow.body_records[1] = deepcopy(self.body_checkpoint['receipt'])
        self.no_http(fails=True)

    def test_new_retry_inherits_authenticated_prior_citation_text(self):
        self.first_partial, self.later_mode = True, 'supported'
        self.resolve()
        first, second = [row for row in self.plan()['requests'] if row['kind'] == 'video']
        self.assertEqual(first['nameTexts'], {})
        self.assertEqual(self.plan()['initialTextKeys'], [])
        self.assertEqual(second.get('requestTextPolicy'), 'prior-citations-v1')
        self.assertEqual(len(first['verificationKeys']), 1)
        self.assertEqual(second['verificationKeys'], [])
        self.assertEqual(len(second['nameTexts']), 1)
        text = next(row for row in self.plan()['requests'] if row['kind'] == 'name-text')
        actual = proof.source(self.flow, self.plan(), text)['result']
        self.assertEqual(list(second['nameTexts'].values()), [actual])
        material = self.material(second['requestPrompt'], 'name_assertion_material')
        self.assertEqual(material['nameTexts'], second['nameTexts'])
        self.assertEqual(self.responses, ['video', 'name-text', 'video'])
        self.assertEqual(self.ctx.calls, 4)
        self.no_http()
        self.resume()
        self.no_http()
        self.assertEqual(self.ctx.calls, 0)

    def test_new_request_text_policy_cannot_be_removed_or_forged(self):
        self.first_partial, self.later_mode = True, 'supported'
        self.resolve()
        original = deepcopy(self.plan())
        for policy in (None, 'unknown-policy'):
            with self.subTest(policy=policy):
                self.ctx.checkpoints[runtime.KEY] = deepcopy(original)
                record = [row for row in self.plan()['requests'] if row['kind'] == 'video'][1]
                if policy is None:
                    record.pop('requestTextPolicy', None)
                else:
                    record['requestTextPolicy'] = policy
                self.no_http(fails=True)



if __name__ == '__main__':
    unittest.main()
