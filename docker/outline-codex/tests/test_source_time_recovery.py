"""Model-owned time correction preserves full source text and HTTP provenance."""
from copy import deepcopy
import base64
import hashlib
import json
from synthetic_clock_fixture import adapt_synthetic_native_response
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import desktop_agent_workflow as desktop
import gemini_desktop_workflow as workflow
import effective_execution_config as config
from run_store import RunCancelled, RunnerError
import test_gemini_provider_recovery as fixtures
from test_gemini_provider_recovery import _Context


class SourceTimeRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.ctx = _Context(self.root)
        self.ctx.request = fixtures.GeminiProviderRecoveryTests._actual_request()
        raw = b'\x00\x00\x00\x18ftypisom' + b'synthetic-complete-original-video'
        path = self.root / 'original.mp4'
        path.write_bytes(raw)
        self.video = {'path': str(path), 'sha256': hashlib.sha256(raw).hexdigest(),
            'sizeBytes': len(raw), 'episode': 1, 'durationSeconds': 10.0}
        self.flow = workflow.GeminiDesktopWorkflow(self.ctx)
        self.flow.videos = {1: self.video}
        self.bad = {'episode': 1, 'persons': [{'name': '甲', 'description': '守卫', 'nameEvidence': '原字卡甲'}],
            'scenes': [{'start': 0, 'end': 8, 'mode': '当下', 'description': '甲守住城门。', 'dialogue': '守住！'},
                       {'start': 8, 'end': 7, 'mode': '当下', 'description': '乙走近。', 'dialogue': '我来了。'}],
            'ending': '乙来到门前。', 'uncertainties': [{'start': 8, 'end': 11, 'question': '是否递出物品？'}]}
        self.good = deepcopy(self.bad)
        self.good['scenes'][1].update(start=8, end=9)
        self.good['uncertainties'][0].update(start=8, end=9.5)
        token = self.root / 'token'; token.write_text('SYNTHETIC_NOT_SECRET')
        self.env = patch.dict(os.environ, {'CODEX_GATEWAY_URL': 'http://synthetic.invalid',
            'GATEWAY_AUTH_TOKEN_FILE': str(token)})
        self.env.start()
        self.sent = []

    def tearDown(self):
        for client in self.ctx.control.snapshot_clients():
            if callable(getattr(client, 'close', None)):
                client.close()
        self.env.stop()
        self.temp.cleanup()

    def opener(self, result, reason='STOP'):
        owner = self
        class Opener:
            def open(self, request, timeout):
                owner.ctx.control.clients[-1]._record_body_sent()
                payload = json.loads(request.data)
                owner.sent.append(payload)
                header = config.gateway_configuration(base_url=config.PROVIDER_ORIGIN,
                    endpoint='v1beta/' + request.full_url.split('/v1beta/', 1)[1], payload=payload, route='direct_https')
                response = {'candidates': [{'content': {'role': 'model',
                    'parts': [{'text': json.dumps(result, ensure_ascii=False)}]}, 'finishReason': reason}]}
                class Reply:
                    status = 200
                    headers = {'Content-Type': 'application/json', config.HEADER: config.gateway_configuration_header(header)}
                    def __enter__(self): return self
                    def __exit__(self, *args): pass
                    def read(self, _limit): return json.dumps(adapt_synthetic_native_response(response, request)).encode()
                return Reply()
        return Opener()

    def state(self):
        return next(value for key, value in self.ctx.checkpoints.items() if key.startswith('desktop-source-time-'))

    def run_responses(self, *results):
        with patch('urllib.request.build_opener', side_effect=[self.opener(result) for result in results]):
            return self.flow.observe(1)

    def test_two_time_corrections_keep_source_text_and_actual_full_response_receipt(self):
        value = self.run_responses(self.bad, self.bad, self.good)
        self.assertEqual(value, self.good)
        self.assertEqual(desktop.source_time_projection(value), desktop.source_time_projection(self.bad))
        self.assertEqual(self.ctx.calls, 3)
        self.assertEqual(self.state()['correctionsUsed'], 2)
        self.assertEqual(self.state()['phase'], 'completed')
        source_key = self.flow._source_request(1)[1]
        saved = self.ctx.checkpoints[source_key]
        session = self.ctx.session(saved['receipt']['session'])
        self.assertEqual(session['result'], value)
        self.assertEqual(saved['receipt']['observationSha256'], session['nativeVideoReceipt']['resultSHA256'])
        self.assertEqual(saved['receipt']['session'], 'desktop-read-1-time-repair-2')
        self.assertTrue(any('自动重试（2/2）' in row.get('progress', '') for row in self.ctx.published))
        for payload in self.sent:
            self.assertEqual(base64.b64decode(payload['contents'][0]['parts'][0]['inlineData']['data']),
                Path(self.video['path']).read_bytes())

    def test_changed_words_or_deleted_scenes_never_become_completed_source(self):
        changed = deepcopy(self.good)
        changed['scenes'][0]['description'] = '未经允许重写剧情'
        with self.assertRaises(RunnerError) as caught:
            self.run_responses(self.bad, changed, self.bad)
        # The changed correction is recorded as a scope violation and the
        # one fresh full-source rebuild is attempted.  A bad rebuild remains
        # terminal; it must never be accepted as a source or retried again.
        self.assertNotEqual(caught.exception.code, 'DESKTOP_SOURCE_TIME_SCOPE')
        self.assertEqual(self.ctx.calls, 3)
        self.assertNotIn(self.flow._source_request(1)[1], self.ctx.checkpoints)
        self.assertEqual(self.state()['phase'], 'failed')
        self.assertTrue(self.state()['rebuildUsed'])

    def test_deleted_scene_is_not_accepted_as_time_correction(self):
        changed = deepcopy(self.good)
        changed['scenes'].pop()
        with self.assertRaises(RunnerError) as caught:
            self.run_responses(self.bad, changed, self.bad)
        self.assertNotEqual(caught.exception.code, 'DESKTOP_SOURCE_TIME_SCOPE')
        self.assertEqual(self.ctx.calls, 3)
        self.assertNotIn(self.flow._source_request(1)[1], self.ctx.checkpoints)
        self.assertEqual(self.state()['phase'], 'failed')
        self.assertTrue(self.state()['rebuildUsed'])

    def test_scope_failure_uses_one_fresh_full_video_rebuild(self):
        changed = deepcopy(self.good)
        changed['scenes'][0]['description'] = '未经允许改变的剧情'
        value = self.run_responses(self.bad, changed, self.good)
        self.assertEqual(value, self.good)
        self.assertEqual(self.ctx.calls, 3)
        self.assertEqual(self.ctx.sessions['desktop-read-1-rebuild-1']['status'], 'completed')
        self.assertEqual(self.state()['phase'], 'completed')
        self.assertTrue(self.state()['rebuildUsed'])
        self.assertEqual(self.flow._source_request(1)[1], next(k for k in self.ctx.checkpoints if k.startswith('desktop-read-')))
        self.assertTrue(any(row.get('errorCode') == 'DESKTOP_SOURCE_TIME_SCOPE'
            for row in self.flow.repairs))
        last_prompt = self.sent[-1]['contents'][0]['parts'][-1]['text']
        self.assertNotIn('待重定位的完整未批准候选', last_prompt)
        self.assertNotIn('未经允许改变的剧情', last_prompt)

    def test_scope_failure_fresh_rebuild_is_bounded(self):
        changed = deepcopy(self.good)
        changed['scenes'][0]['description'] = '未经允许改变的剧情'
        with self.assertRaises(desktop.DesktopSourceValidationError):
            self.run_responses(self.bad, changed, self.bad)
        self.assertEqual(self.ctx.calls, 3)
        self.assertEqual(self.state()['phase'], 'failed')
        self.assertTrue(self.state()['rebuildUsed'])
        with patch('urllib.request.build_opener', side_effect=AssertionError('second fresh rebuild')):
            with self.assertRaises(RunnerError) as caught:
                self.flow.observe(1)
        self.assertEqual(caught.exception.code, 'DESKTOP_SOURCE_TIME_RECOVERY_EXHAUSTED')
        self.assertEqual(self.ctx.calls, 3)

    def interrupted_rebuild(self, phase):
        original = self.ctx.checkpoint
        def checkpoint(key, value):
            original(key, value)
            if key.startswith('desktop-source-time-') and value.get('phase') == phase:
                self.ctx.cancel_event.set()
        self.ctx.checkpoint = checkpoint
        changed = deepcopy(self.good)
        changed['ending'] = '不允许时间修复改写结尾'
        try:
            with self.assertRaises(RunCancelled):
                self.run_responses(self.bad, changed)
        finally:
            self.ctx.checkpoint = original
            self.ctx.cancel_event.clear()
        self.assertEqual(self.ctx.calls, 2)
        self.assertEqual(self.state()['phase'], phase)

    def test_stop_before_rebuild_reservation_resumes_only_fresh_read(self):
        self.interrupted_rebuild('rebuild-ready')
        self.assertFalse(self.state()['rebuildUsed'])
        self.assertNotIn('desktop-read-1-rebuild-1', self.ctx.sessions)
        value = self.run_responses(self.good)
        self.assertEqual(value, self.good)
        self.assertEqual(self.ctx.calls, 3)
        self.assertEqual(self.state()['correctionsUsed'], 1)

    def test_stop_after_rebuild_reservation_resumes_same_unsent_session(self):
        self.interrupted_rebuild('rebuild-inflight')
        self.assertTrue(self.state()['rebuildUsed'])
        self.assertEqual(self.state()['rebuildSession'], 'desktop-read-1-rebuild-1')
        self.assertNotIn('desktop-read-1-rebuild-1', self.ctx.sessions)
        value = self.run_responses(self.good)
        self.assertEqual(value, self.good)
        self.assertEqual(self.ctx.calls, 3)
        self.assertEqual(self.ctx.sessions['desktop-read-1-rebuild-1']['status'], 'completed')

    def test_budget_exhaustion_cannot_revive_fresh_rebuild(self):
        self.ctx.request['maxModelCalls'] = 2
        changed = deepcopy(self.good)
        changed['ending'] = '未经允许的新结尾'
        with self.assertRaises(RunnerError) as caught:
            self.run_responses(self.bad, changed)
        self.assertEqual(caught.exception.code, 'CALL_BUDGET_EXHAUSTED')
        self.assertEqual(self.ctx.calls, 2)
        self.assertEqual(self.state()['phase'], 'failed')
        self.ctx.request['maxModelCalls'] = 100
        with patch('urllib.request.build_opener', side_effect=AssertionError('budget failure revived')):
            with self.assertRaises(RunnerError) as caught:
                self.flow.observe(1)
        self.assertEqual(caught.exception.code, 'DESKTOP_SOURCE_TIME_RECOVERY_EXHAUSTED')
        self.assertEqual(self.ctx.calls, 2)

    def test_scope_after_second_correction_is_terminal_without_rebuild(self):
        changed = deepcopy(self.good)
        changed['scenes'][0]['description'] = '第二次修复越权改写'
        with self.assertRaises(RunnerError) as caught:
            self.run_responses(self.bad, self.bad, changed)
        self.assertEqual(caught.exception.code, 'DESKTOP_SOURCE_TIME_SCOPE')
        self.assertEqual(self.ctx.calls, 3)
        self.assertEqual(self.state()['correctionsUsed'], 2)
        self.assertEqual(self.state()['phase'], 'failed')
        self.assertFalse(self.state().get('rebuildUsed', False))
        with patch('urllib.request.build_opener', side_effect=AssertionError('terminal source retry')):
            resumed = workflow.GeminiDesktopWorkflow(self.ctx)
            resumed.videos = {1: self.video}
            with self.assertRaises(RunnerError) as blocked:
                resumed.observe(1)
        self.assertEqual(blocked.exception.code, 'DESKTOP_SOURCE_TIME_RECOVERY_EXHAUSTED')
        self.assertEqual(self.ctx.calls, 3)

    def test_completed_rebuild_session_is_reused_if_source_checkpoint_write_was_lost(self):
        changed = deepcopy(self.good)
        changed['scenes'][0]['description'] = '时间修复越权后应触发全量读取'
        self.run_responses(self.bad, changed, self.good)
        source_key = self.flow._source_request(1)[1]
        self.ctx.checkpoints.pop(source_key)
        resumed = workflow.GeminiDesktopWorkflow(self.ctx)
        resumed.videos = {1: self.video}
        with patch('urllib.request.build_opener', side_effect=AssertionError('completed rebuild replay sent HTTP')):
            value = resumed.observe(1)
        self.assertEqual(value, self.good)
        self.assertEqual(self.ctx.calls, 3)
        self.assertEqual(self.state()['phase'], 'completed')
        self.assertEqual(self.ctx.checkpoints[source_key]['receipt']['session'],
            'desktop-read-1-rebuild-1')

    def test_rebuild_inflight_nonquiescent_session_blocks_before_http(self):
        self.interrupted_rebuild('rebuild-inflight')
        self.ctx.save_session('desktop-read-1-rebuild-1',
            {'status': 'running', 'quiescent': False})
        before = self.ctx.calls
        with patch('urllib.request.build_opener', side_effect=AssertionError('nonquiescent rebuild retried')):
            resumed = workflow.GeminiDesktopWorkflow(self.ctx)
            resumed.videos = {1: self.video}
            with self.assertRaises(RunnerError) as caught:
                resumed.observe(1)
        self.assertEqual(caught.exception.code, 'RPC_NOT_QUIESCENT')
        self.assertEqual(self.ctx.calls, before)

    def test_rebuild_ready_waits_for_quiescent_scope_failure(self):
        self.interrupted_rebuild('rebuild-ready')
        self.ctx.save_session(self.state()['rebuildTriggerSession'], {'quiescent': False})
        with patch('urllib.request.build_opener', side_effect=AssertionError('scope failure still running')):
            with self.assertRaises(RunnerError) as caught:
                self.flow.observe(1)
        self.assertEqual(caught.exception.code, 'RPC_NOT_QUIESCENT')
        self.assertEqual(self.ctx.calls, 2)

    def interrupted_pending(self):
        original = self.ctx.checkpoint
        def checkpoint(key, value):
            original(key, value)
            if key.startswith('desktop-source-time-') and value.get('phase') == 'ready':
                self.ctx.cancel_event.set()
        self.ctx.checkpoint = checkpoint
        with self.assertRaises(RunCancelled):
            self.run_responses(self.bad)
        self.ctx.checkpoint = original
        self.ctx.cancel_event.clear()

    def test_pending_correction_resumes_original_rejected_candidate_without_reread(self):
        self.interrupted_pending()
        resumed = workflow.GeminiDesktopWorkflow(self.ctx)
        resumed.videos = {1: self.video}
        with patch('urllib.request.build_opener', return_value=self.opener(self.good)):
            value = resumed.observe(1)
        self.assertEqual(value, self.good)
        self.assertEqual(self.ctx.calls, 2)
        self.assertEqual(self.state()['correctionsUsed'], 1)
        self.assertIn('desktop-read-1-time-repair-1', self.ctx.sessions)

    def test_nonquiescent_previous_call_blocks_before_creating_client(self):
        self.interrupted_pending()
        state = self.state()
        key = next(key for key in self.ctx.checkpoints if key.startswith('desktop-source-time-'))
        state.update(correctionsUsed=1, phase='inflight', session='time-still-running')
        self.flow._save_source_time_recovery(key, state)
        self.ctx.save_session('time-still-running', {'status': 'running', 'quiescent': False})
        before = len(self.ctx.control.clients)
        with patch('urllib.request.build_opener', side_effect=AssertionError('must remain quiet')):
            with self.assertRaises(RunnerError) as caught:
                self.flow.observe(1)
        self.assertEqual(caught.exception.code, 'RPC_NOT_QUIESCENT')
        self.assertEqual(len(self.ctx.control.clients), before)

    def test_malformed_time_candidate_is_bounded_scope_error(self):
        self.interrupted_pending()
        rejected = self.ctx.load_checkpoint(self.state()['rejectedCheckpoint'])
        with self.assertRaises(RunnerError) as caught:
            self.flow._validate_source_observation({'episode': 1}, self.video,
                rejected['nativeVideoReceipt'], 'malformed', self.bad)
        self.assertEqual(caught.exception.code, 'DESKTOP_SOURCE_TIME_SCOPE')

    def test_exhausted_two_corrections_cannot_reset_on_next_observe(self):
        with self.assertRaises(RunnerError):
            self.run_responses(self.bad, self.bad, self.bad)
        self.assertEqual(self.ctx.calls, 3)
        self.assertEqual(self.state()['correctionsUsed'], 2)
        with patch('urllib.request.build_opener', side_effect=AssertionError('budget reset')):
            with self.assertRaises(RunnerError) as caught:
                resumed = workflow.GeminiDesktopWorkflow(self.ctx)
                resumed.videos = {1: self.video}
                resumed.observe(1)
        # The new flow needs its verified manifest before any observation.
        self.assertEqual(caught.exception.code, 'DESKTOP_SOURCE_TIME_RECOVERY_EXHAUSTED')

    def test_global_call_budget_is_not_relaxed_for_time_correction(self):
        self.ctx.request['maxModelCalls'] = 1
        with self.assertRaises(RunnerError) as caught:
            self.run_responses(self.bad)
        self.assertEqual(caught.exception.code, 'CALL_BUDGET_EXHAUSTED')
        self.assertEqual(self.ctx.calls, 1)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.state()['correctionsUsed'], 1)
        self.assertEqual(self.state()['phase'], 'failed')

    def test_safety_rejection_does_not_retry_time_correction(self):
        with patch('urllib.request.build_opener', side_effect=[self.opener(self.bad), self.opener(self.good, 'SAFETY')]):
            with self.assertRaises(RunnerError):
                self.flow.observe(1)
        self.assertEqual(self.ctx.calls, 2)
        self.assertEqual(self.state()['phase'], 'failed')
        resumed = workflow.GeminiDesktopWorkflow(self.ctx)
        resumed.videos = {1: self.video}
        with patch('urllib.request.build_opener', side_effect=AssertionError('ordinary failed source revived')):
            with self.assertRaises(RunnerError) as caught:
                resumed.observe(1)
        self.assertEqual(caught.exception.code, 'DESKTOP_SOURCE_TIME_RECOVERY_EXHAUSTED')
        self.assertEqual(self.ctx.calls, 2)

    def test_stop_after_persisted_reservation_sends_no_second_request(self):
        original = self.ctx.checkpoint
        def checkpoint(key, value):
            original(key, value)
            if key.startswith('desktop-source-time-') and value.get('phase') == 'inflight':
                self.ctx.cancel_event.set()
        self.ctx.checkpoint = checkpoint
        with self.assertRaises(RunCancelled):
            self.run_responses(self.bad)
        self.assertEqual(self.ctx.calls, 1)
        self.assertEqual(self.state()['correctionsUsed'], 1)
        self.assertEqual(self.state()['phase'], 'inflight')
        self.assertNotIn(self.flow._source_request(1)[1], self.ctx.checkpoints)
        # Native ask saves a session before reserving/sending its HTTP call.
        # There is no session here, so continuing is safe but the already
        # persisted correction slot remains spent.
        self.assertNotIn(self.state()['session'], self.ctx.sessions)
        self.ctx.checkpoint = original
        self.ctx.cancel_event.clear()
        resumed = workflow.GeminiDesktopWorkflow(self.ctx)
        resumed.videos = {1: self.video}
        with patch('urllib.request.build_opener', return_value=self.opener(self.good)):
            value = resumed.observe(1)
        self.assertEqual(value, self.good)
        self.assertEqual(self.state()['correctionsUsed'], 2)
        self.assertEqual(self.ctx.calls, 2)
        self.assertEqual(self.state()['session'], 'desktop-read-1-time-repair-2')

    def test_successful_time_corrected_source_is_reused_without_http(self):
        self.run_responses(self.bad, self.good)
        resumed = workflow.GeminiDesktopWorkflow(self.ctx)
        resumed.videos = {1: self.video}
        with patch('urllib.request.build_opener', side_effect=AssertionError('successful source re-read')):
            value = resumed.observe(1)
        self.assertEqual(value, self.good)
        self.assertEqual(self.ctx.calls, 2)
        self.assertEqual(resumed.source_sessions[1], 'desktop-read-1-time-repair-1')

    def test_non_time_source_error_retains_original_two_call_limit(self):
        wrong_episode = {**deepcopy(self.good), 'episode': 2}
        with self.assertRaises(RunnerError) as caught:
            self.run_responses(wrong_episode, wrong_episode)
        self.assertEqual(caught.exception.code, 'DESKTOP_SOURCE_VALIDATION')
        self.assertEqual(self.ctx.calls, 2)
        self.assertFalse(any(key.startswith('desktop-source-time-') for key in self.ctx.checkpoints))


if __name__ == '__main__':
    unittest.main()
