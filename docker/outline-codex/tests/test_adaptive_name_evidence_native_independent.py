"""Independent new-entry crash/budget controls using real native receipt code.

Only source acquisition, pixels and HTTP replies use synthetic test fixtures.
No actual model, server task or production file is touched.
"""
from copy import deepcopy
import json
import io
import os
from pathlib import Path
import sys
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
import test_name_assertion_runtime as fixtures
import desktop_name_assertion_runtime as runtime
import desktop_name_assertion_proof as proof
import desktop_name_evidence_runtime as recovery
import validation as validation
from run_store import RunnerError, RunCancelled


class AdaptiveNativeBoundaryControls(unittest.TestCase):
    def setUp(self):
        self.h = fixtures.NameAssertionRuntimeTests(
            'test_success_only_patches_original_spans_and_authenticates_receipt')
        self.h.setUp()
        self.responses = []
        self.canonical = '顾清禾'
        self.name_kind = 'full_name'
        self.unresolved_episodes = set()
        self.video_targets = []
        self.failures = []
        self.blind_texts = None
        self.canonicals = {}
        self.reuse_name_pixels = False
        self.name_time = .4

    def tearDown(self):
        self.h.tearDown()

    def opener(self):
        test = self

        class Opener:
            def open(self, request, timeout):
                payload = json.loads(request.data)
                text = '\n'.join(item.get('text', '') for item in payload['contents'][0]['parts'])
                if '<single_image_binding>' in text:
                    test.responses.append('name-text')
                    material = test.h.material(text, 'single_image_binding')
                    raw = {'kind': 'identity_name_text', 'frameKey': material['frameKey'],
                           'imageSha256': material['imageSha256'],
                           'visibleTexts': test.blind_texts or [test.canonical], 'uncertain': False}
                else:
                    material = test.h.material(text, 'name_assertion_material')
                    if material.get('mode') != 'video' and 'nameCatalog' not in material:
                        raise AssertionError('An unseen target must enter adaptive video directly, not v1')
                    test.responses.append('video')
                    group = material['group']
                    test.video_targets.append(group['targetEpisode'])
                    canonical = test.canonicals.get(group['targetEpisode'], test.canonical)
                    name_kind = 'screen_alias' if canonical == '小顾' else test.name_kind
                    scene = next(frame for frame in material['frames'] if frame['episode'] == group['targetEpisode'])
                    name_id, name_time = '', test.name_time
                    if test.reuse_name_pixels:
                        name_id = next((key for key, value in material['nameTexts'].items()
                            if canonical in value['visibleTexts']), '')
                        if name_id:
                            name_time = next(frame['timeSeconds'] for frame in material['frames'] if frame['frameId'] == name_id)
                    raw = {'kind': 'name_evidence_patch_v1', 'targetEpisode': group['targetEpisode'],
                           'decisions': [
                        {'occurrenceId': row['occurrenceId'], 'resolution': 'supported',
                         'canonicalName': canonical, 'referenceKind': 'on_screen',
                         'nameKind': name_kind,
                         'nameEvidence': [{'frameId': name_id, 'timeSeconds': name_time,
                                           'quote': canonical, 'nameStart': 0,
                                           'nameEnd': len(canonical)}],
                         'sceneEvidence': [{'frameId': scene['frameId'],
                                            'timeSeconds': scene['timeSeconds'], 'quote': '目标人物递交文件'}],
                         'reason': '合成视频决定身份，并选择目标原片中的精确姓名时点。'}
                        for row in group['occurrences']]}
                    if group['targetEpisode'] in test.unresolved_episodes:
                        for row in raw['decisions']:
                            row.update(resolution='unresolved', canonicalName='', referenceKind='unresolved',
                                nameKind='unresolved', nameEvidence=[], sceneEvidence=[], reason='合成原片确实无法判定')
                    if 'nameCatalog' in material:
                        raw.update(kind='attribution_completion_v1', attributionCorrections=[], edits=[])
                if test.failures and test.failures[0] == test.responses[-1]:
                    test.failures.pop(0)
                    test.h.ctx.clients[-1]._record_body_sent()
                    test.h.f.requests.append(payload)
                    raise HTTPError(request.full_url, 503, 'Synthetic unavailable',
                        {'Content-Type': 'application/json'}, io.BytesIO(b'{}'))
                return test.h.f.opener(fixtures.wire.reply(result=raw)).open(request, timeout)

        return Opener()

    def resolve(self):
        with patch('urllib.request.build_opener', return_value=self.opener()):
            runtime.resolve_name_assertions(self.h.flow)

    def plan(self):
        return self.h.ctx.checkpoints[runtime.KEY]

    def extension(self):
        return self.plan()[recovery.KEY]

    def resume_in_distinct_real_directory(self):
        self.h.resume()
        root = self.h.f.root / 'resumed-run'
        root.mkdir()
        self.h.ctx.run_dir = root

        def frame(episode, second):
            old = self.h.frame(episode, second)
            target = root / Path(old['path']).name
            target.write_bytes(Path(old['path']).read_bytes())
            return {**old, 'path': str(target)}

        self.h.flow.preloaded_frame = frame
        return root

    def add_second_episode(self, *, original_name='林昭远', remove_locations=False):
        old = self.h.flow
        self.h.ctx.request['input']['expectedEpisodes'] = [1, 2]
        self.h.ctx.request['inputFingerprint'] = validation.digest(self.h.ctx.request['input'])
        flow = fixtures.wire.writer.GeminiDesktopWorkflow(self.h.ctx)
        for key in ('videos', 'sources', 'reads', 'source_sessions', 'bodies', 'body_records', 'notes', 'sessions'):
            setattr(flow, key, deepcopy(getattr(old, key)))
        flow.videos[2] = {**deepcopy(flow.videos[1]), 'episode': 2}
        flow.sources[2] = {**deepcopy(flow.sources[1]), 'episode': 2}
        flow.source_sessions[2] = 'synthetic-source-2'
        flow.reads['synthetic-source-2'] = {**deepcopy(flow.reads['synthetic-source-1']),
            'session': 'synthetic-source-2', 'observationSha256': validation.digest(flow.sources[2])}
        if remove_locations:
            for episode in (1, 2):
                for person in flow.sources[episode]['persons']:
                    person['nameEvidence'] = '没有提供完整姓名字幕定位'
                flow.reads[f'synthetic-source-{episode}']['observationSha256'] = validation.digest(flow.sources[episode])
        self.h.flow = self.h.f.flow = flow
        flow.preloaded_frame = self.h.frame
        body = {**deepcopy(self.h.base), 'episode': 2}
        for field in validation.TARGETS:
            body[field] = body[field].replace('林昭远', original_name)
        with patch('urllib.request.build_opener', return_value=self.h.f.opener(fixtures.wire.reply(result=body))):
            raw, session = flow._ask_native('write-2', 'synthetic original body two', validation.schema('body'))
        flow.bodies[2] = deepcopy(raw)
        flow.body_records[2] = flow.body_candidate_record(2, raw, session, raw, None)
        flow.notes[2] = deepcopy(raw['notes'])

    def no_http(self, error=False):
        with patch('urllib.request.build_opener', side_effect=AssertionError('No new HTTP allowed')) as opener:
            if error:
                with self.assertRaises((RunnerError, ValueError, KeyError)):
                    runtime.resolve_name_assertions(self.h.flow)
            else:
                runtime.resolve_name_assertions(self.h.flow)
            opener.assert_not_called()

    def test_new_target_directly_uses_adaptive_video_and_true_blind_pixels(self):
        with patch.object(runtime, '_legacy_resolve_target', side_effect=AssertionError('No paid legacy route')):
            self.resolve()
        self.assertEqual(self.responses, ['video', 'name-text'])
        self.assertEqual(self.h.ctx.calls, 3)  # one original body fixture + two real synthetic native calls
        self.assertFalse(any(row['kind'] == 'video' for row in self.plan()['requests']))
        self.assertEqual(self.plan()['status'], 'committed')
        rows = self.extension()['requests']
        self.assertEqual([row['kind'] for row in rows], ['video', 'name-text'])
        self.assertEqual(rows[0]['mode'], 'video')
        for row in rows:
            actual = proof.source(self.h.flow, self.extension(), row)
            self.assertTrue(actual['httpRequestBodySent'])
            self.assertEqual(actual['httpRequests'], 1)

    def test_screen_alias_from_model_and_pixels_commits_without_inventing_fullname(self):
        self.canonical, self.name_kind = '小顾', 'screen_alias'
        self.resolve()
        self.assertEqual(self.h.flow.bodies[1]['content'], self.h.base['content'].replace('林昭远', '小顾'))
        self.assertEqual(self.h.flow.bodies[1]['notes'], self.h.base['notes'])

    def test_final_adaptive_body_receipt_replays_through_real_restore(self):
        self.resolve()
        record = self.h.flow.body_records[1]
        self.assertTrue(self.h.flow.restore_session_valid(self.h.flow.sessions[record['session']],
            record, self.h.flow.bodies[1], self.h.ctx.run_id))
        self.assertFalse(record['factualAccuracyVerified'])

    def test_same_run_committed_replay_does_not_repeat_paid_requests(self):
        self.resolve()
        sessions, count = deepcopy(self.h.ctx.sessions), self.h.ctx.calls
        self.no_http()
        self.assertEqual(self.h.ctx.sessions, sessions)
        self.assertEqual(self.h.ctx.calls, count)

    def test_cross_run_json_replay_preserves_old_paid_requests(self):
        self.resolve()
        prior = deepcopy(self.extension()['requests'])
        self.h.resume()
        self.no_http()
        self.assertEqual(self.h.ctx.calls, 0)
        self.assertEqual(self.extension()['requests'], prior)

    def test_stopped_job_cannot_open_http(self):
        self.h.ctx.cancelled = True
        with patch('urllib.request.build_opener', side_effect=AssertionError('Stopped')) as opener:
            with self.assertRaises(RunCancelled):
                runtime.resolve_name_assertions(self.h.flow)
            opener.assert_not_called()
        self.assertEqual(self.h.ctx.calls, 1)

    def test_unknown_reserved_request_is_not_reissued_after_crash(self):
        class SimulatedCrash(Exception):
            pass
        original = self.h.flow._ask_native

        def crash(scope, *args, **kwargs):
            if scope.startswith('name-evidence-video-'):
                raise SimulatedCrash()
            return original(scope, *args, **kwargs)

        with patch.object(self.h.flow, '_ask_native', side_effect=crash), self.assertRaises(SimulatedCrash):
            self.resolve()
        self.assertEqual(self.h.ctx.calls, 1)
        self.assertEqual(self.extension()['requests'][0]['status'], 'reserved')
        self.no_http(error=True)
        self.assertEqual(self.h.ctx.calls, 1)

    def test_completed_video_before_marker_reuses_video_and_only_finishes_blind_text(self):
        original = self.h.ctx.save_session

        def interrupted(name, value):
            if name.startswith('gemini-name-evidence-video-') and proof.MARKER in value:
                raise RunCancelled()
            return original(name, value)

        with patch.object(self.h.ctx, 'save_session', side_effect=interrupted), self.assertRaises(RunCancelled):
            self.resolve()
        self.assertEqual(self.responses, ['video'])
        self.h.resume()
        self.resolve()
        self.assertEqual(self.responses, ['video', 'name-text'])
        self.assertEqual(self.h.ctx.calls, 1)
        self.assertEqual(self.plan()['status'], 'committed')

    def test_completed_blind_text_before_marker_recovers_without_any_new_http(self):
        original = self.h.ctx.save_session

        def interrupted(name, value):
            if name.startswith('gemini-name-evidence-text-') and proof.MARKER in value:
                raise RunCancelled()
            return original(name, value)

        with patch.object(self.h.ctx, 'save_session', side_effect=interrupted), self.assertRaises(RunCancelled):
            self.resolve()
        self.assertEqual(self.responses, ['video', 'name-text'])
        self.h.resume()
        self.no_http()
        self.assertEqual(self.h.ctx.calls, 0)
        self.assertEqual(self.plan()['status'], 'committed')

    def test_missing_extension_cannot_reset_real_consumed_requests(self):
        self.resolve()
        self.plan().pop(recovery.KEY)
        self.no_http(error=True)

    def test_tampered_extension_budget_is_rejected_without_request(self):
        self.resolve()
        self.extension()['limits']['semanticRequestsPerTarget'] = 100
        self.no_http(error=True)

    def test_duplicate_semantic_record_cannot_create_second_budget_slot(self):
        self.resolve()
        first = next(row for row in self.extension()['requests'] if row['kind'] == 'video')
        self.extension()['requests'].append(deepcopy(first))
        self.no_http(error=True)

    def test_unresolved_first_target_does_not_prevent_later_target_but_never_commits(self):
        self.add_second_episode()
        before = deepcopy(self.h.flow.bodies)
        self.unresolved_episodes = {1}
        with self.assertRaises(RunnerError) as caught:
            self.resolve()
        self.assertEqual(caught.exception.code, 'DESKTOP_NAME_ASSERTION_UNRESOLVED')
        self.assertEqual(self.video_targets, [1, 1, 1, 2])
        self.assertEqual(self.responses, ['video', 'video', 'video', 'video', 'name-text'])
        self.assertNotEqual(self.plan()['status'], 'committed')
        self.assertEqual(self.h.flow.bodies, before)
        self.assertEqual(len([row for row in self.extension()['requests'] if row['kind'] == 'video']), 2)
        self.no_http(error=True)

    def test_final_receipt_cannot_tamper_parent_source_or_prior_semantics(self):
        self.resolve()
        saved = deepcopy(self.h.flow.body_records[1])
        for field, value in (
                ('parentSource', {'runId': '1' * 32, 'session': 'invented', 'sessionSha256': 'f' * 64}),
                ('priorDecision', {'kind': 'name_assertion_patch_v1', 'targetEpisode': 1, 'decisions': []})):
            bad = deepcopy(saved)
            bad['derivation']['record'][field] = value
            capsule_record = bad['derivation']['adaptiveEvidence']['extension']['requests'][0]
            capsule_record[field] = deepcopy(value)
            with self.subTest(field=field):
                self.assertFalse(self.h.flow.restore_session_valid(self.h.flow.sessions[bad['session']],
                    bad, self.h.flow.bodies[1], self.h.ctx.run_id))

    def test_video_503_retries_exact_intent_and_preserves_failed_request(self):
        self.failures = ['video']
        self.resolve()
        self.assertEqual(self.responses, ['video', 'video', 'name-text'])
        records = [row for row in self.extension()['requests'] if row['kind'] == 'video']
        self.assertEqual([row['status'] for row in records], ['failed', 'completed'])
        self.assertEqual(records[0]['requestPrompt'], records[1]['requestPrompt'])
        self.assertEqual(records[0]['schemaSha256'], records[1]['schemaSha256'])
        self.no_http()

    def test_blind_text_503_retries_same_pixel_without_repeating_video(self):
        self.failures = ['name-text']
        self.resolve()
        self.assertEqual(self.responses, ['video', 'name-text', 'name-text'])
        self.assertEqual(len([row for row in self.extension()['requests'] if row['kind'] == 'video']), 1)
        self.no_http()

    def test_cross_run_video_503_retry_sends_only_current_run_images_and_keeps_prior_record(self):
        self.failures = ['video']
        save = recovery._save

        def interrupted(flow, plan):
            save(flow, plan)
            if any(row['status'] == 'failed' for row in plan.get(recovery.KEY, {}).get('requests', [])):
                raise RunCancelled()

        with patch.object(recovery, '_save', side_effect=interrupted), self.assertRaises(RunCancelled):
            self.resolve()
        self.assertEqual(self.responses, ['video'])
        old = deepcopy(self.extension()['requests'][0])
        self.assertEqual(old['status'], 'failed')
        root = self.resume_in_distinct_real_directory()
        self.resolve()
        self.assertEqual(self.responses, ['video', 'video', 'name-text'])
        self.assertEqual(self.h.ctx.calls, 2)
        rows = self.extension()['requests']
        self.assertEqual(rows[0], old)
        for record in rows[1:]:
            self.assertTrue(all(Path(frame['path']).is_relative_to(root) for frame in record['frames']))
            self.assertTrue(proof.source(self.h.flow, self.extension(), record)['httpRequestBodySent'])
        self.assertEqual(rows[1]['sourceFrames'], old['sourceFrames'])
        self.assertEqual(recovery._intent(rows[1], portable=True), recovery._intent(old, portable=True))
        self.assertEqual(self.plan()['status'], 'committed')
        self.no_http()

    def test_cross_run_completed_video_waiting_blind_uses_current_run_pixels_without_new_video(self):
        # Choose a frame already attached to the old video request, so the
        # pending blind call must migrate that old path before native transport.
        self.name_time = .25
        save = self.h.ctx.save_session

        def interrupted(name, value):
            if name.startswith('gemini-name-evidence-video-') and proof.MARKER in value:
                raise RunCancelled()
            return save(name, value)

        with patch.object(self.h.ctx, 'save_session', side_effect=interrupted), self.assertRaises(RunCancelled):
            self.resolve()
        self.assertEqual(self.responses, ['video'])
        old_frames = deepcopy(self.extension()['requests'][0]['frames'])
        self.assertTrue(any(frame['timeSeconds'] == .25 for frame in old_frames))
        root = self.resume_in_distinct_real_directory()
        self.resolve()
        self.assertEqual(self.responses, ['video', 'name-text'])
        self.assertEqual(self.h.ctx.calls, 1)
        rows = self.extension()['requests']
        self.assertEqual(rows[0]['frames'], old_frames)
        self.assertEqual(len([row for row in rows if row['kind'] == 'video']), 1)
        blind = next(row for row in rows if row['kind'] == 'name-text')
        self.assertTrue(all(Path(frame['path']).is_relative_to(root) for frame in blind['frames']))
        self.assertTrue(proof.source(self.h.flow, self.extension(), blind)['httpRequestBodySent'])
        self.assertEqual(self.plan()['status'], 'committed')
        self.no_http()

    def test_three_transport_failures_exhaust_budget_and_resume_cannot_reset_it(self):
        self.failures = ['video', 'video', 'video']
        with self.assertRaises(RunnerError) as caught:
            self.resolve()
        self.assertEqual(caught.exception.code, 'DESKTOP_NAME_ASSERTION_UNRESOLVED')
        self.assertEqual(self.responses, ['video', 'video', 'video'])
        self.h.resume()
        self.no_http(error=True)
        self.assertEqual(self.h.ctx.calls, 0)

    def test_other_target_paid_blind_text_is_reusable_but_remains_authenticated_in_capsule(self):
        self.add_second_episode(original_name='顾清禾', remove_locations=True)
        self.blind_texts = ['顾清禾', '小顾']
        self.canonicals = {2: '小顾'}
        self.reuse_name_pixels = True
        self.resolve()
        self.assertEqual(self.responses, ['video', 'name-text', 'video'])
        receipt = self.h.flow.body_records[2]
        capsule = receipt['derivation']['adaptiveEvidence']['extension']
        self.assertEqual(len(capsule['externalTextReferences']), 1)
        self.assertEqual(capsule['externalTextReferences'][0]['targetEpisode'], 1)
        self.assertTrue(self.h.flow.restore_session_valid(self.h.flow.sessions[receipt['session']],
            receipt, self.h.flow.bodies[2], self.h.ctx.run_id))
        for mode in ('missing', 'changed-owner'):
            bad = deepcopy(receipt)
            refs = bad['derivation']['adaptiveEvidence']['extension']['externalTextReferences']
            if mode == 'missing':
                refs.clear()
            else:
                refs[0]['targetEpisode'] = 99
            with self.subTest(mode=mode):
                self.assertFalse(self.h.flow.restore_session_valid(self.h.flow.sessions[bad['session']],
                    bad, self.h.flow.bodies[2], self.h.ctx.run_id))


if __name__ == '__main__':
    unittest.main()
