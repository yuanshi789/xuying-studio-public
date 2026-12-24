"""Name assertions through the actual native wire, ledger and receipt validators.

Only the historical read cache and frame extraction use synthetic fixtures.
The HTTP opener returns synthetic Gemini responses; no model service is called.
"""
from copy import deepcopy
import base64
import hashlib
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
import io

HERE = Path(__file__).resolve().parent
RUNTIME = Path(os.environ.get('OUTLINE_IDENTITY_RUNTIME', str(HERE.parent / 'candidate')))
sys.dont_write_bytecode = True
sys.path.insert(0, str(RUNTIME))
sys.path.append(str(HERE.parents[1] / 'delivery-provenance-release' / 'independent-tests'))
os.environ['OUTLINE_GEMINI_WRITER_RUNTIME'] = str(RUNTIME)
import test_gemini_writer_retry as wire
import desktop_name_assertions as pure
import desktop_name_assertion_runtime as runtime
import desktop_name_assertion_proof as proof
import desktop_name_assertion_commit as commit
import validation as v
from run_store import RunnerError, RunCancelled

PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aDXkAAAAASUVORK5CYII=')


class NameAssertionRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.f = wire.GeminiWriterRecovery('test_max_tokens_retries_only_failed_episode_and_preserves_original_media')
        self.f.setUp()
        self.ctx, self.flow = self.f.context, self.f.flow
        body = wire.body()
        body.update(summary='林昭远来到客厅。' + '人' * 42,
            synopsis='林昭远递交文件。' + '事' * 192,
            content='林昭远解释情况。' + '情' * 492, notes=['林昭远是未核实的历史备注，不得修改'])
        with patch('urllib.request.build_opener', return_value=self.f.opener(wire.reply(result=body))):
            raw, session = self.flow._ask_native('write-1', 'synthetic original body', v.schema('body'))
        receipt = self.flow.body_candidate_record(1, raw, session, raw, None)
        self.base = deepcopy(body)
        self.flow.bodies, self.flow.body_records = {1: deepcopy(body)}, {1: deepcopy(receipt)}
        self.flow.notes = {1: deepcopy(body['notes'])}
        self.body_checkpoint = {'profile': 'desktop-agent-v1', 'contentKey': self.flow.content_key,
            'body': deepcopy(body), 'receipt': deepcopy(receipt), 'session': deepcopy(self.flow.sessions[session])}
        self.ctx.checkpoint('desktop-body-1', self.body_checkpoint)
        self.flow.sources = {1: {'episode': 1, 'persons': [
            {'name': '林昭远', 'description': '穿西装的男子', 'nameEvidence': '0.10秒字幕只称林先生'},
            {'name': '顾清禾', 'description': '同一穿西装的男子', 'nameEvidence': '0.25秒姓名字卡顾清禾'}],
            'scenes': [{'start': .50, 'end': .90, 'description': '男子在客厅递交文件。', 'dialogue': '文件在这里。'}]}}
        self.flow.source_sessions = {1: 'synthetic-source-1'}
        self.flow.reads = {'synthetic-source-1': {'session': 'synthetic-source-1',
            'observationSha256': v.digest(self.flow.sources[1]), 'videoSha256': self.f.video['sha256'],
            'nativeMediaReceipt': {'syntheticSourceOnly': 1}, 'originalRunId': self.ctx.run_id}}
        self.source_check = patch.object(wire.writer.GeminiDesktopWorkflow, '_validate_flash_source_cache', return_value={})
        self.source_check.start()
        self.flow.preloaded_frame = self.frame
        self.responses = []
        self.visible_texts = ['顾清禾']

    def tearDown(self):
        self.source_check.stop()
        self.f.tearDown()

    def frame(self, episode, second):
        with self.flow.preload_image_lock:
            path = self.f.root / f'name-frame-{episode}-{second:.9f}.png'
            if not path.exists():
                path.write_bytes(PNG)
            return {'episode': episode, 'timeSeconds': second, 'path': str(path),
                'sha256': hashlib.sha256(PNG).hexdigest(), 'videoSha256': self.flow.videos[episode]['sha256']}

    @staticmethod
    def material(text, tag):
        return json.JSONDecoder().raw_decode(text.split(f'\n<{tag}>\n', 1)[1])[0]

    def verdict(self, material, unresolved=False):
        group = material['group']
        frame = next(frame for frame in material['frames'] if frame['timeSeconds'] == .25)
        return {'kind': pure.RESPONSE_KIND, 'targetEpisode': group['targetEpisode'], 'decisions': [
            {'occurrenceId': row['occurrenceId'], 'resolution': 'unresolved' if unresolved else 'supported',
                'canonicalName': '' if unresolved else '顾清禾',
                'referenceKind': 'unresolved' if unresolved else 'on_screen',
                'evidence': [] if unresolved else [{'frameId': frame['frameId'], 'quote': '顾清禾'}],
                'reason': '合成原图与目标场景支持同一角色' if not unresolved else '合成未决响应'}
            for row in group['occurrences']]}

    def opener(self, *, unresolved=False, failures=None, reason='STOP'):
        test = self
        failures = list(failures or [])
        class DynamicOpener:
            def open(self, request, timeout):
                payload = json.loads(request.data)
                text = '\n'.join(part.get('text', '') for part in payload['contents'][0]['parts'])
                kind = 'name-text' if '<single_image_binding>' in text else 'video'
                test.responses.append(kind)
                if failures and failures[0] == kind:
                    failures.pop(0)
                    test.ctx.clients[-1]._record_body_sent()
                    test.f.requests.append(payload)
                    raise HTTPError(request.full_url, 503, 'Synthetic unavailable',
                        {'Content-Type': 'application/json'}, io.BytesIO(b'{}'))
                if kind == 'name-text':
                    material = test.material(text, 'single_image_binding')
                    result = {'kind': 'identity_name_text', 'frameKey': material['frameKey'],
                        'imageSha256': material['imageSha256'], 'visibleTexts': test.visible_texts, 'uncertain': False}
                else:
                    material = test.material(text, 'name_assertion_material')
                    result = test.verdict(material, unresolved)
                return test.f.opener(wire.reply(reason if kind == 'video' else 'STOP', result=result)).open(request, timeout)
        return DynamicOpener()

    def resolve(self, **options):
        with patch('urllib.request.build_opener', return_value=self.opener(**options)):
            runtime.resolve_name_assertions(self.flow)

    def no_http(self, fails=False):
        with patch('urllib.request.build_opener', side_effect=AssertionError('No repeat HTTP')):
            if fails:
                with self.assertRaises((RunnerError, ValueError, KeyError)):
                    runtime.resolve_name_assertions(self.flow)
            else:
                runtime.resolve_name_assertions(self.flow)

    def plan(self):
        return self.ctx.checkpoints[runtime.KEY]

    def replace_original_body(self, body):
        """Create a genuine synthetic native source for a different fixture."""
        with patch('urllib.request.build_opener', return_value=self.f.opener(wire.reply(result=body))):
            raw, session = self.flow._ask_native('write-1', 'synthetic updated fixture body', v.schema('body'))
        receipt = self.flow.body_candidate_record(1, raw, session, raw, None)
        self.base = deepcopy(body)
        self.flow.bodies, self.flow.body_records = {1: deepcopy(body)}, {1: deepcopy(receipt)}
        self.flow.notes = {1: deepcopy(body['notes'])}
        self.body_checkpoint = {'profile': 'desktop-agent-v1', 'contentKey': self.flow.content_key,
            'body': deepcopy(body), 'receipt': deepcopy(receipt), 'session': deepcopy(self.flow.sessions[session])}
        self.ctx.checkpoint('desktop-body-1', self.body_checkpoint)

    def resume(self):
        old_ctx, old_flow = self.ctx, self.flow
        old_state = {**old_ctx.store.get(old_ctx.run_id), 'status': 'failed', 'quiescent': True}
        old_request = deepcopy(old_ctx.request)
        old_checks = json.loads(json.dumps(old_ctx.checkpoints))
        ctx = wire.Context(self.f.root)
        ctx.run_id, ctx.execution_id = 'a' * 32, 'b' * 32
        ctx.request = deepcopy(old_request)
        ctx.request['input'].update(resumeFromRunId=old_ctx.run_id,
            previousInputFingerprint=old_request['inputFingerprint'])
        ctx.request['inputFingerprint'] = v.digest(ctx.request['input'])
        ctx.draft_source_run_id = old_ctx.run_id
        local_get = ctx.store.get
        ctx.store = SimpleNamespace(get=lambda run: local_get(run) if run == ctx.run_id else deepcopy(old_state),
            request=lambda run: deepcopy(ctx.request) if run == ctx.run_id else deepcopy(old_request),
            require_job_not_deleted=lambda job: None,
            load_checkpoint=lambda run, key: ctx.load_checkpoint(key) if run == ctx.run_id else deepcopy(old_checks.get(key)))
        flow = wire.writer.GeminiDesktopWorkflow(ctx)
        for name in ('sources', 'videos', 'reads', 'source_sessions', 'bodies', 'body_records', 'notes', 'sessions'):
            setattr(flow, name, deepcopy(getattr(old_flow, name)))
        flow.preloaded_frame = self.frame
        self.ctx, self.flow, self.f.context, self.f.flow = ctx, flow, ctx, flow
        self.old_checks, self.old_state = old_checks, old_state
        for client in old_ctx.clients:
            client.close()

    def test_success_only_patches_original_spans_and_authenticates_receipt(self):
        self.resolve()
        self.assertEqual(self.ctx.calls, 3)
        self.assertEqual(self.responses, ['video', 'name-text'])
        for field in v.TARGETS:
            self.assertEqual(self.flow.bodies[1][field], self.base[field].replace('林昭远', '顾清禾'))
        self.assertEqual(self.flow.bodies[1]['notes'], self.base['notes'])
        self.assertEqual(self.flow.notes[1], self.base['notes'])
        self.assertEqual(self.ctx.checkpoints['desktop-body-1'], self.body_checkpoint)
        self.assertEqual(self.plan()['status'], 'committed')
        self.assertEqual(self.plan()['supportedNames'], [])
        self.assertEqual(self.plan()['initialTextKeys'], [])
        video_record = next(row for row in self.plan()['requests'] if row['kind'] == 'video')
        self.assertEqual(video_record['nameTexts'], {})
        self.assertEqual(len(video_record['verificationKeys']), 1)
        receipt = self.flow.body_records[1]
        self.assertFalse(receipt['factualAccuracyVerified'])
        self.assertTrue(self.flow.restore_session_valid(self.flow.sessions[receipt['session']], receipt,
            self.flow.bodies[1], self.ctx.run_id))
        for record in self.plan()['requests']:
            actual = proof.source(self.flow, self.plan(), record)
            self.assertTrue(actual['httpRequestBodySent'])
            self.assertEqual(actual['httpRequests'], 1)
            self.assertEqual(actual['status'], 'completed')
        video_request = next(payload for payload in self.f.requests
            if payload['contents'][0]['parts'][0].get('inlineData', {}).get('mimeType') == 'video/mp4')
        self.assertEqual(base64.b64decode(video_request['contents'][0]['parts'][0]['inlineData']['data']),
            Path(self.f.video['path']).read_bytes())

    def test_same_run_replay_has_zero_new_http(self):
        self.resolve()
        before = deepcopy(self.ctx.sessions)
        self.no_http()
        self.assertEqual(self.ctx.calls, 3)
        self.assertEqual(self.ctx.sessions, before)

    def test_json_ancestor_replay_has_zero_new_http(self):
        self.resolve()
        self.resume()
        self.flow.reads['synthetic-source-1']['reused'] = True
        self.no_http()
        self.assertEqual(self.ctx.calls, 0)
        receipt = self.flow.body_records[1]
        self.assertEqual(receipt['originalRunId'], 'c' * 32)
        self.assertTrue(self.flow.restore_session_valid(self.flow.sessions[receipt['session']], receipt,
            self.flow.bodies[1], 'c' * 32))

    def test_completed_reservation_crash_reconciles_without_http(self):
        self.resolve()
        plan = self.plan()
        record = next(row for row in plan['requests'] if row['kind'] == 'video')
        record['status'] = 'reserved'
        for key in ('sessionSummary', 'sessionSha256', 'verificationKeys'):
            record.pop(key, None)
        plan['status'] = 'sources-checked'
        for key in ('afterBodies', 'afterBodySetSha256', 'receipts', 'changedEpisodes'):
            plan.pop(key, None)
        self.flow.bodies[1] = deepcopy(self.base)
        self.flow.body_records[1] = deepcopy(self.body_checkpoint['receipt'])
        self.no_http()
        self.assertEqual(self.ctx.calls, 3)
        self.assertEqual(self.plan()['status'], 'committed')
        self.assertIn('reservationRecovery', next(row for row in self.plan()['requests'] if row['kind'] == 'video'))
        self.no_http()
        self.assertEqual(self.ctx.calls, 3)
        self.resume()
        self.no_http()
        self.assertEqual(self.ctx.calls, 0)
        self.assertEqual(self.plan()['status'], 'committed')

    def test_unknown_reservation_never_reissues(self):
        class SimulatedCrash(Exception):
            pass
        real_ask = self.flow._ask_native
        def crash(scope, *args, **kwargs):
            if scope.startswith('name-assertion-video-'):
                raise SimulatedCrash()
            return real_ask(scope, *args, **kwargs)
        with patch.object(self.flow, '_ask_native', side_effect=crash):
            with self.assertRaises(SimulatedCrash):
                self.resolve()
        self.assertEqual(self.ctx.calls, 1)
        self.assertEqual(self.plan()['requests'][-1]['status'], 'reserved')
        self.no_http(fails=True)
        self.assertEqual(self.ctx.calls, 1)
        self.assertEqual(self.flow.bodies[1], self.base)

    def test_two_semantic_failures_never_commit_and_persist_budget(self):
        with self.assertRaisesRegex(RunnerError, '姓名来源仍未解决'):
            self.resolve(unresolved=True)
        self.assertEqual(self.ctx.calls, 3)
        self.assertNotEqual(self.plan()['status'], 'committed')
        self.assertEqual(self.flow.bodies[1], self.base)
        self.assertEqual(self.ctx.checkpoints['desktop-body-1'], self.body_checkpoint)
        video = [row for row in self.plan()['requests'] if row['kind'] == 'video']
        self.assertEqual(len(video), 2)
        self.assertEqual(len(video[1]['group']['retryFeedback']), 1)
        self.resume()
        self.no_http(fails=True)
        self.assertEqual(self.ctx.calls, 0)

    def test_video_transport_failure_retries_same_round(self):
        self.resolve(failures=['video'])
        self.assertEqual(self.ctx.calls, 4)
        records = [row for row in self.plan()['requests'] if row['kind'] == 'video']
        self.assertEqual([row['status'] for row in records], ['failed', 'completed'])
        self.assertEqual(self.plan()['status'], 'committed')
        self.no_http()

    def test_text_transport_failure_retries_same_round(self):
        self.resolve(failures=['name-text'])
        self.assertEqual(self.ctx.calls, 4)
        records = [row for row in self.plan()['requests'] if row['kind'] == 'name-text']
        self.assertEqual([row['status'] for row in records], ['failed', 'completed'])
        self.no_http()

    def test_tampered_prompt_rejected_without_http(self):
        self.resolve()
        saved = deepcopy(self.plan())
        for kind in ('name-text', 'video'):
            with self.subTest(kind=kind):
                self.ctx.checkpoints[runtime.KEY] = deepcopy(saved)
                record = next(row for row in self.plan()['requests'] if row['kind'] == kind)
                record['requestPrompt'] += ' altered'
                self.no_http(fails=True)

    def test_tampered_frame_rejected_without_http(self):
        self.resolve()
        Path(self.plan()['requests'][-1]['frames'][0]['path']).write_bytes(b'wrong pixels')
        self.no_http(fails=True)

    def test_tampered_result_rejected_without_http(self):
        self.resolve()
        record = next(row for row in self.plan()['requests'] if row['kind'] == 'video')
        self.ctx.sessions[record['session']]['result']['decisions'][0]['canonicalName'] = '林昭远'
        self.no_http(fails=True)

    def test_tampered_source_rejected_without_http(self):
        self.resolve()
        self.flow.sources[1]['persons'][0]['nameEvidence'] += '改写'
        self.no_http(fails=True)

    def test_tampered_plan_rejected_without_http(self):
        self.resolve()
        self.plan()['limits']['videoRequestsPerTarget'] = 200
        self.no_http(fails=True)

    def test_tampered_original_notes_rejected_without_http(self):
        self.resolve()
        self.flow.bodies[1]['notes'].append('extra note')
        self.no_http(fails=True)

    def test_safety_failure_never_retries(self):
        with self.assertRaises(RunnerError):
            self.resolve(reason='SAFETY')
        self.assertEqual(self.ctx.calls, 2)
        self.assertEqual(self.flow.bodies[1], self.base)
        self.no_http(fails=True)

    def test_stop_never_opens_http(self):
        self.ctx.cancelled = True
        with patch('urllib.request.build_opener', side_effect=AssertionError('No HTTP')):
            with self.assertRaises(RunCancelled):
                runtime.resolve_name_assertions(self.flow)
        self.assertEqual(self.ctx.calls, 1)

    def test_initial_supported_name_stays_preloaded_without_duplicate_pixel(self):
        body = deepcopy(self.base)
        body['summary'] = body['summary'].replace('林昭远', '顾清禾')
        self.replace_original_body(body)
        self.resolve()
        self.assertEqual(self.ctx.calls, 4)
        self.assertEqual(self.responses, ['name-text', 'video'])
        plan = self.plan()
        self.assertEqual(plan['supportedNames'], ['顾清禾'])
        self.assertEqual(len(plan['initialTextKeys']), 1)
        video = next(row for row in plan['requests'] if row['kind'] == 'video')
        self.assertEqual(len(video['nameTexts']), 1)
        self.assertEqual(video['verificationKeys'], [])
        self.assertEqual(len([row for row in plan['requests'] if row['kind'] == 'name-text']), 1)
        self.no_http()
        self.assertEqual(self.plan()['initialTextKeys'], plan['initialTextKeys'])

    def test_independent_names_share_one_concurrent_pixel_request(self):
        body = deepcopy(self.base)
        for field in v.TARGETS:
            body[field] = body[field].replace('林昭远', '顾清禾与何知秋')
        self.replace_original_body(body)
        self.flow.sources[1]['persons'].append({'name': '何知秋',
            'nameEvidence': '0.25秒姓名字卡何知秋', 'description': '另一名角色'})
        self.flow.reads['synthetic-source-1']['observationSha256'] = v.digest(self.flow.sources[1])
        self.visible_texts = ['顾清禾', '何知秋']
        self.resolve()
        self.assertEqual(self.responses, ['name-text'])
        self.assertEqual(self.ctx.calls, 3)
        self.assertEqual(self.plan()['supportedNames'], ['何知秋', '顾清禾'])
        self.assertEqual(len(self.plan()['initialTextKeys']), 1)
        self.assertEqual(self.plan()['changedEpisodes'], [])
        self.assertEqual(self.flow.bodies[1], self.base)
        self.no_http()

    def test_crash_after_completed_native_before_marker_never_repeats_http(self):
        body = deepcopy(self.base)
        body['summary'] = body['summary'].replace('林昭远', '顾清禾')
        self.replace_original_body(body)
        class SimulatedCrash(Exception):
            pass
        real_save = self.ctx.save_session
        def crash(name, update):
            if name.startswith('gemini-name-assertion-video-') and proof.MARKER in update:
                raise SimulatedCrash()
            return real_save(name, update)
        with patch.object(self.ctx, 'save_session', side_effect=crash):
            with self.assertRaises(SimulatedCrash):
                self.resolve()
        record = next(row for row in self.plan()['requests'] if row['kind'] == 'video')
        self.assertEqual(record['status'], 'reserved')
        self.assertEqual(self.ctx.sessions[record['session']]['status'], 'completed')
        self.assertNotIn(proof.MARKER, self.ctx.sessions[record['session']])
        self.assertEqual(self.ctx.calls, 4)
        self.no_http()
        self.assertEqual(self.ctx.calls, 4)
        self.assertEqual(self.plan()['status'], 'committed')
        self.no_http()
        self.resume()
        self.no_http()
        self.assertEqual(self.ctx.calls, 0)


if __name__ == '__main__':
    unittest.main()
