"""Bounded, run-scoped recovery for the native Gemini workflow.

These tests do not call a remote provider.  They drive the public recovery
coordinator with a flow double and assert the durable state contract around
the real ``GeminiDesktopWorkflow.run`` boundary.  The native HTTP transport
tests cover wire-level provider classification separately.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from synthetic_clock_fixture import adapt_synthetic_native_response
import os
import threading
import tempfile
import io
import urllib.error
from pathlib import Path
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import gemini_desktop_workflow as workflow
import effective_execution_config as config
from run_store import RunCancelled, RunnerError


class _Client:
    def __init__(self, quiet=True):
        self.quiet = quiet

    def is_quiescent(self):
        return self.quiet


class _Control:
    def __init__(self, quiet=True):
        self.cancel_event = threading.Event()
        self.provider_unavailable = threading.Event()
        self.provider_failure = {'code': 'PROVIDER_UNAVAILABLE'}
        self.provider_failure_lock = threading.RLock()
        self.clients = [_Client(quiet)]

    def snapshot_clients(self):
        return list(self.clients)


class _Context:
    def __init__(self, root, *, budget=60):
        self.run_dir = Path(root)
        self.source_root = self.run_dir
        self.run_id = 'a' * 32
        self.execution_id = 'b' * 32
        self.runtime_identity = {'runtimeFingerprint': 'c' * 64}
        self.request = {
            'jobId': 'job-recovery', 'inputFingerprint': 'd' * 64,
            'kind': 'original', 'title': '合成恢复任务', 'maxModelCalls': 100,
        }
        self.deadline = time.monotonic() + budget
        self.control = _Control()
        self.cancel_event = self.control.cancel_event = threading.Event()
        self.checkpoints = {}
        self.sessions = {}
        self.calls = 0
        self.published = []
        self.manager = SimpleNamespace(register_client=self._register_client)
        self.store = SimpleNamespace(get=lambda run: {'runId': self.run_id,
            'jobId': self.request['jobId'], 'inputFingerprint': self.request.get('inputFingerprint'),
            'executionId': self.execution_id, 'status': 'running', 'quiescent': False,
            'sessions': deepcopy(self.sessions)},
            request=lambda run: deepcopy(self.request),
            require_job_not_deleted=lambda job: None,
            load_checkpoint=lambda run, key: self.load_checkpoint(key))

    def _register_client(self, _run, client):
        self.control.clients.append(client)

    def require_active(self):
        if self.cancel_event.is_set():
            raise RunCancelled()

    def load_checkpoint(self, key):
        return deepcopy(self.checkpoints.get(key))

    def load_previous_checkpoint(self, _key):
        return None

    def checkpoint(self, key, value):
        self.require_active()
        self.checkpoints[key] = deepcopy(value)

    def session(self, name):
        return deepcopy(self.sessions.get(name, {}))

    def save_session(self, name, update):
        self.sessions.setdefault(name, {}).update(deepcopy(update))

    def reserve_model_call(self):
        if self.calls >= self.request['maxModelCalls']:
            raise RunnerError('CALL_BUDGET_EXHAUSTED', '任务达到模型调用预算，已保存完成阶段', 422)
        self.calls += 1

    def persist(self, **values):
        self.require_active()
        self.published.append(deepcopy(values))

    def trip_provider_breaker(self, error):
        self.control.provider_unavailable.set()
        error.code = 'PROVIDER_UNAVAILABLE'
        return True


class _Flow:
    """A narrow stand-in for the real Desktop.run boundary."""
    calls = []
    outcomes = []
    context = None

    def __init__(self, context, client=None):
        self.ctx = context
        self.provider_stage_failures = []
        self.repairs = []
        self.body_records = {1: {'episode': 1}}
        self.provider_recovery_attempt = 0
        _Flow.calls.append(self)

    def run(self):
        # Every real source/body/core call reserves from the run-global budget;
        # recovery must never reset this counter.
        self.ctx.reserve_model_call()
        outcome = _Flow.outcomes.pop(0)
        if outcome == 'provider':
            self.provider_stage_failures = [{'stage': 'read-video', 'episodes': [1],
                                             'errorCode': 'PROVIDER_UNAVAILABLE'}]
            self.ctx.control.provider_unavailable.set()
            raise RunnerError('PROVIDER_UNAVAILABLE', '供应商无可用账号', 503)
        if isinstance(outcome, tuple) and outcome[0] == 'mixed':
            self.provider_stage_failures = [
                {'stage': 'read-video', 'episodes': [1], 'errorCode': 'PROVIDER_UNAVAILABLE'},
                {'stage': 'write-outline', 'episodes': [1], 'errorCode': outcome[1]},
            ]
            self.ctx.control.provider_unavailable.set()
            raise RunnerError('DESKTOP_BODY_INCOMPLETE', '混合失败', 422)
        if outcome == 'non-quiescent':
            self.ctx.control.clients[0].quiet = False
            self.provider_stage_failures = [{'stage': 'read-video', 'episodes': [1],
                                             'errorCode': 'PROVIDER_UNAVAILABLE'}]
            self.ctx.control.provider_unavailable.set()
            raise RunnerError('PROVIDER_UNAVAILABLE', '供应商无可用账号', 503)
        elapsed = time.monotonic() - getattr(self, 'started_clock', time.monotonic())
        return {'receipt': {'repairs': [], 'elapsedSeconds': elapsed}, 'status': 'completed'}


class GeminiProviderRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        _Flow.calls, _Flow.outcomes = [], []

    def tearDown(self):
        self.temp.cleanup()

    def run_coordinator(self, context, outcomes, delays=(0, 0, 0)):
        _Flow.outcomes = list(outcomes)
        with patch.object(workflow, 'GeminiDesktopWorkflow', _Flow), \
             patch.object(workflow, 'PROVIDER_RECOVERY_DELAYS', delays):
            return workflow.run_gemini_desktop_workflow(context)

    @staticmethod
    def _actual_request():
        request = {
            'jobId': 'job-native-run', 'revision': 1,
            'inputFingerprint': 'd' * 64, 'kind': 'original',
            'title': '合成原生真实边界', 'model': 'gemini-3.8-flash-high',
            'effort': 'provider_default', 'desktopAgentWorkflow': 'desktop-agent-v1',
            'nativeWorkflowProfile': 'original-gemini-flash-writer-v1',
            'workflowPlanVersion': config.PLAN_VERSION,
            'nativeSourceModel': 'gemini-3.8-flash-high',
            'nativeSourceEffort': 'provider_default',
            'nativeVideoMediaProfile': 'native-video-fps2-high-v1',
            'nativeGatewayTransportRoute': 'direct_https',
            'originalNativeVideoEvidence': True, 'originalNativeAllGemini': True,
            'originalNativeOnePass': False, 'actualEngine': 'gemini-native',
            'tolerancePercent': 10, 'maxModelCalls': 100,
            'input': {'expectedEpisodes': [1], 'template': {'sha256': 'a' * 64},
                      'videos': []},
        }
        request['inputFingerprint'] = workflow.v.digest(request['input'])
        return request

    @staticmethod
    def _actual_observation():
        return {'episode': 1, 'persons': [{'name': '甲', 'description': '守卫',
                'nameEvidence': '第1集 0秒'}],
            'scenes': [{'start': 0, 'end': 1, 'mode': '当下',
                        'description': '甲守城门', 'dialogue': '守住。'}],
            'ending': '甲守住城门。', 'uncertainties': []}

    @staticmethod
    def _actual_body():
        return {'kind': 'episode_body', 'episode': 1, 'summary': '甲' * 50,
            'synopsis': '乙' * 200, 'content': '丙' * 500, 'notes': []}

    @staticmethod
    def _actual_core():
        return {'kind': 'core_tables',
            'events': [{'id': 1, 'event': '守城', 'episodes': '1', 'characters': '甲',
                        'description': '甲守住城门。', 'result': '众人脱险。'}],
            'characters': [{'id': 1, 'name': '甲', 'identity': '守卫', 'traits': '勇敢',
                            'arc': '带领众人守城。', 'outcome': '留守城门。'}],
            'notes': []}

    def test_real_gemini_desktop_run_uses_video_writer_and_core_http_contract(self):
        """The recovery boundary is exercised through the actual Desktop.run.

        Only the HTTP opener is replaced.  Media preparation is replaced with
        a pre-bound one-file manifest so this test remains deterministic and
        never shells out to ffprobe.
        """
        context = _Context(self.temp.name)
        context.request = self._actual_request()
        raw = b'\x00\x00\x00\x18ftypisom' + b'synthetic-complete-video'
        video_path = Path(self.temp.name).resolve() / 'video.mp4'
        video_path.write_bytes(raw)
        video = {'episode': 1, 'path': str(video_path),
                 'sha256': hashlib.sha256(raw).hexdigest(), 'sizeBytes': len(raw),
                 'durationSeconds': 1.0}

        flow = workflow.GeminiDesktopWorkflow(context)
        flow.prepare = lambda: (setattr(flow, 'template_rows', [{'sheetName': '原文大纲'},
                                                                  {'sheetName': '核心事件'},
                                                                  {'sheetName': '核心人物'}]),
                                setattr(flow, 'videos', {1: video}),
                                setattr(flow, 'media_manifest', {'videos': [video]}))
        flow.returned_body_prompt = lambda _episode: ('合成原片材料', [])
        values = [self._actual_observation(), self._actual_body(), self._actual_core()]
        token = Path(self.temp.name).resolve() / 'token'
        token.write_text('SYNTHETIC_NOT_SECRET')

        def opener_for(result):
            class Opener:
                def open(_self, request, timeout):
                    context.control.clients[-1]._record_body_sent()
                    endpoint = 'v1beta/' + request.full_url.split('/v1beta/', 1)[1]
                    payload = json.loads(request.data)
                    header = config.gateway_configuration(base_url=config.PROVIDER_ORIGIN,
                        endpoint=endpoint, payload=payload, route='direct_https')
                    response = {'candidates': [{'content': {'role': 'model',
                        'parts': [{'text': json.dumps(result, ensure_ascii=False)}]},
                        'finishReason': 'STOP'}]}
                    class Reply:
                        status = 200
                        headers = {'Content-Type': 'application/json',
                                   config.HEADER: config.gateway_configuration_header(header)}
                        def __enter__(self): return self
                        def __exit__(self, *args): pass
                        def read(self, _limit): return json.dumps(adapt_synthetic_native_response(response, request)).encode()
                    return Reply()
            return Opener()

        with patch.dict(os.environ, {'CODEX_GATEWAY_URL': 'http://synthetic.invalid',
                                     'GATEWAY_AUTH_TOKEN_FILE': str(token)}), \
             patch('urllib.request.build_opener', side_effect=[opener_for(value) for value in values]):
            result = flow.run()
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['receipt']['expectedEpisodes'], [1])
        self.assertEqual(len(result['receipt']['sources']), 1)
        self.assertEqual(result['receipt']['bodyResults'][0]['episode'], 1)
        # A recovery label changes the native session name but not the source
        # checkpoint key.  A completed source is therefore read once and
        # reused without another HTTP request.
        sessions_before = set(context.sessions)
        flow.provider_recovery_attempt = 1
        with patch('urllib.request.build_opener', side_effect=AssertionError('source re-read')):
            cached = flow.observe(1)
        self.assertEqual(cached, self._actual_observation())
        self.assertEqual(set(context.sessions), sessions_before)

    def test_real_run_provider_http_exhaustion_restarts_and_reuses_checkpoint(self):
        """A real Desktop.run failure is resumed by the coordinator.

        The first native HTTP request is an explicit no-account response; the
        resumed flow then receives source/body/core responses.  The video is
        bound once and the coordinator retains the same run/checkpoint store.
        """
        context = _Context(self.temp.name)
        context.request = self._actual_request()
        raw = b'\x00\x00\x00\x18ftypisom' + b'synthetic-complete-video'
        video_path = Path(self.temp.name).resolve() / 'retry-video.mp4'
        video_path.write_bytes(raw)
        video = {'episode': 1, 'path': str(video_path),
                 'sha256': hashlib.sha256(raw).hexdigest(), 'sizeBytes': len(raw),
                 'durationSeconds': 1.0}
        values = [self._actual_observation(), self._actual_body(), self._actual_core()]
        token = Path(self.temp.name).resolve() / 'token-retry'
        token.write_text('SYNTHETIC_NOT_SECRET')

        def prepare(flow):
            flow.template_rows = [{'sheetName': '原文大纲'}, {'sheetName': '核心事件'},
                                  {'sheetName': '核心人物'}]
            flow.videos, flow.media_manifest = {1: video}, {'videos': [video]}

        def success_opener(result):
            class Opener:
                def open(_self, request, timeout):
                    context.control.clients[-1]._record_body_sent()
                    endpoint = 'v1beta/' + request.full_url.split('/v1beta/', 1)[1]
                    payload = json.loads(request.data)
                    header = config.gateway_configuration(base_url=config.PROVIDER_ORIGIN,
                        endpoint=endpoint, payload=payload, route='direct_https')
                    response = {'candidates': [{'content': {'role': 'model',
                        'parts': [{'text': json.dumps(result, ensure_ascii=False)}]},
                        'finishReason': 'STOP'}]}
                    class Reply:
                        status = 200
                        headers = {'Content-Type': 'application/json',
                                   config.HEADER: config.gateway_configuration_header(header)}
                        def __enter__(self): return self
                        def __exit__(self, *args): pass
                        def read(self, _limit): return json.dumps(adapt_synthetic_native_response(response, request)).encode()
                    return Reply()
            return Opener()

        class NoAccounts:
            def open(_self, request, timeout):
                capture = {'error': {'message': 'No available Gemini accounts: no available accounts'}}
                headers = {'Content-Type': 'application/json'}
                raise urllib.error.HTTPError(request.full_url, 503, 'unavailable', headers,
                    io.BytesIO(json.dumps(capture).encode()))

        with patch.dict(os.environ, {'CODEX_GATEWAY_URL': 'http://synthetic.invalid',
                                     'GATEWAY_AUTH_TOKEN_FILE': str(token)}), \
             patch.object(workflow.GeminiDesktopWorkflow, 'prepare', prepare), \
             patch.object(workflow.GeminiDesktopWorkflow, 'returned_body_prompt',
                          lambda _self, _episode: ('合成原片材料', [])), \
             patch.object(workflow, 'PROVIDER_RECOVERY_DELAYS', (0, 0, 0)), \
             patch('urllib.request.build_opener', side_effect=[NoAccounts(),
                 success_opener(values[0]), success_opener(values[1]), success_opener(values[2])]):
            result = workflow.run_gemini_desktop_workflow(context)
        self.assertEqual(result['status'], 'completed')
        state = context.checkpoints[workflow.PROVIDER_RECOVERY_KEY]
        self.assertEqual(state['requestsUsed'], 1)
        self.assertEqual(state['phase'], 'completed')
        # The failed first source call has no completion checkpoint.  The
        # resumed flow writes exactly one source/body/core result.
        self.assertIn('desktop-read-1', context.sessions)
        self.assertEqual(len([key for key in context.sessions if key.startswith('gemini-write-')]), 1)

    def test_real_run_core_outage_reuses_source_and_body_exactly(self):
        """If core alone loses the provider, the second run only calls core."""
        context = _Context(self.temp.name)
        context.request = self._actual_request()
        raw = b'\x00\x00\x00\x18ftypisom' + b'synthetic-complete-video'
        video_path = Path(self.temp.name).resolve() / 'core-retry-video.mp4'
        video_path.write_bytes(raw)
        video = {'episode': 1, 'path': str(video_path),
                 'sha256': hashlib.sha256(raw).hexdigest(), 'sizeBytes': len(raw),
                 'durationSeconds': 1.0}
        values = [self._actual_observation(), self._actual_body(), self._actual_core()]
        token = Path(self.temp.name).resolve() / 'token-core-retry'
        token.write_text('SYNTHETIC_NOT_SECRET')
        http_calls = []

        def prepare(flow):
            flow.template_rows = [{'sheetName': '原文大纲'}, {'sheetName': '核心事件'},
                                  {'sheetName': '核心人物'}]
            flow.videos, flow.media_manifest = {1: video}, {'videos': [video]}

        def success_opener(result, stage):
            class Opener:
                def open(_self, request, timeout):
                    context.control.clients[-1]._record_body_sent()
                    http_calls.append(stage)
                    endpoint = 'v1beta/' + request.full_url.split('/v1beta/', 1)[1]
                    payload = json.loads(request.data)
                    header = config.gateway_configuration(base_url=config.PROVIDER_ORIGIN,
                        endpoint=endpoint, payload=payload, route='direct_https')
                    response = {'candidates': [{'content': {'role': 'model',
                        'parts': [{'text': json.dumps(result, ensure_ascii=False)}]},
                        'finishReason': 'STOP'}]}
                    class Reply:
                        status = 200
                        headers = {'Content-Type': 'application/json',
                                   config.HEADER: config.gateway_configuration_header(header)}
                        def __enter__(self): return self
                        def __exit__(self, *args): pass
                        def read(self, _limit): return json.dumps(adapt_synthetic_native_response(response, request)).encode()
                    return Reply()
            return Opener()

        class NoAccounts:
            def open(_self, request, timeout):
                http_calls.append('core-failure')
                capture = {'error': {'message': 'No available Gemini accounts: no available accounts'}}
                raise urllib.error.HTTPError(request.full_url, 503, 'unavailable',
                    {'Content-Type': 'application/json'},
                    io.BytesIO(json.dumps(capture).encode()))

        with patch.dict(os.environ, {'CODEX_GATEWAY_URL': 'http://synthetic.invalid',
                                     'GATEWAY_AUTH_TOKEN_FILE': str(token)}), \
             patch.object(workflow.GeminiDesktopWorkflow, 'prepare', prepare), \
             patch.object(workflow.GeminiDesktopWorkflow, 'returned_body_prompt',
                          lambda _self, _episode: ('合成原片材料', [])), \
             patch.object(workflow, 'PROVIDER_RECOVERY_DELAYS', (0, 0, 0)), \
             patch('urllib.request.build_opener', side_effect=[success_opener(values[0], 'source'),
                 success_opener(values[1], 'body'), NoAccounts(), success_opener(values[2], 'core-retry')]):
            result = workflow.run_gemini_desktop_workflow(context)
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(http_calls, ['source', 'body', 'core-failure', 'core-retry'])
        state = context.checkpoints[workflow.PROVIDER_RECOVERY_KEY]
        self.assertEqual(state['phase'], 'completed')
        self.assertEqual(state['requestsUsed'], 1)
        body_checkpoint = context.checkpoints['desktop-body-1']['body']
        result_body = result['result']['episodes'][0]
        delivered = {key: body_checkpoint[key] for key in ('episode', 'summary', 'synopsis', 'content')}
        self.assertEqual(delivered, result_body)
        self.assertEqual(delivered, {key: self._actual_body()[key]
                                     for key in ('episode', 'summary', 'synopsis', 'content')})

    def test_account_exhaustion_waits_then_resumes_same_run(self):
        context = _Context(self.temp.name)
        result = self.run_coordinator(context, ['provider', 'success'])
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(len(_Flow.calls), 2)
        self.assertEqual([flow.provider_recovery_attempt for flow in _Flow.calls], [0, 1])
        state = context.checkpoints[workflow.PROVIDER_RECOVERY_KEY]
        self.assertEqual(state['phase'], 'completed')
        self.assertEqual(state['requestsUsed'], 1)
        self.assertTrue(any(row['type'] == 'provider-recovery-wait' for row in state['records']))
        self.assertTrue(any(row['type'] == 'provider-recovery-complete' for row in state['records']))

    def test_completed_material_is_available_to_recovery_without_rewriting(self):
        context = _Context(self.temp.name)
        original = {'profile': 'desktop-v1', 'body': {'episode': 1}, 'receipt': {'session': 's1'}}
        context.checkpoint('desktop-body-1', original)
        result = self.run_coordinator(context, ['provider', 'success'])
        self.assertEqual(context.checkpoints['desktop-body-1'], original)
        # The recovery flow receives the same context/checkpoints; source and
        # body cache keys remain independent of the retry label.
        self.assertIs(_Flow.calls[0].ctx, _Flow.calls[1].ctx)
        self.assertIn('receipt', result)

    def test_three_provider_failures_terminate_and_persist_exhaustion(self):
        context = _Context(self.temp.name)
        with self.assertRaisesRegex(RunnerError, '自动恢复已达3次') as caught:
            self.run_coordinator(context, ['provider', 'provider', 'provider', 'provider'])
        self.assertEqual(caught.exception.code, 'PROVIDER_RECOVERY_EXHAUSTED')
        # Initial call plus three bounded recovery attempts (30/60/120s).
        self.assertEqual(len(_Flow.calls), 4)
        state = context.checkpoints[workflow.PROVIDER_RECOVERY_KEY]
        self.assertEqual(state['phase'], 'exhausted')
        self.assertEqual(state['requestsUsed'], 3)

    def test_stop_during_cooldown_is_preserved(self):
        context = _Context(self.temp.name)
        errors = []
        def target():
            try:
                self.run_coordinator(context, ['provider', 'success'], delays=(30, 0, 0))
            except BaseException as error:  # RunCancelled is the contract here.
                errors.append(error)
        thread = threading.Thread(target=target)
        thread.start()
        deadline = time.time() + 2
        while not context.checkpoints.get(workflow.PROVIDER_RECOVERY_KEY) and time.time() < deadline:
            time.sleep(.01)
        context.cancel_event.set()
        thread.join(2)
        self.assertTrue(errors and isinstance(errors[0], RunCancelled))
        state = context.checkpoints[workflow.PROVIDER_RECOVERY_KEY]
        self.assertEqual(state['phase'], 'waiting')
        self.assertEqual(state['requestsUsed'], 1)

    def test_restart_keeps_attempt_count_and_original_deadline(self):
        context = _Context(self.temp.name, budget=7)
        _Flow.outcomes = ['provider']
        with patch.object(workflow, 'GeminiDesktopWorkflow', _Flow), \
             patch.object(workflow, 'PROVIDER_RECOVERY_DELAYS', (30, 60, 120)), \
             patch.object(workflow, '_wait_provider_recovery', side_effect=RunCancelled()):
            with self.assertRaises(RunCancelled):
                workflow.run_gemini_desktop_workflow(context)
        saved = deepcopy(context.checkpoints[workflow.PROVIDER_RECOVERY_KEY])
        restarted = _Context(self.temp.name, budget=999)
        restarted.checkpoints = context.checkpoints
        restarted.run_id, restarted.execution_id = context.run_id, 'e' * 32
        resumed_wait = []
        def capture_wait(ctx, state):
            resumed_wait.append({'requestsUsed': state['requestsUsed'],
                'nextRetryAt': state['nextRetryAt'],
                'remainingBudget': ctx.deadline - time.monotonic(),
                'deadlineUnix': state['deadlineUnix']})
            raise RunCancelled()
        with patch.object(workflow, 'GeminiDesktopWorkflow', _Flow), \
             patch.object(workflow, '_wait_provider_recovery', side_effect=capture_wait):
            with self.assertRaises(RunCancelled):
                workflow.run_gemini_desktop_workflow(restarted)
        self.assertEqual(len(resumed_wait), 1)
        self.assertEqual(resumed_wait[0]['requestsUsed'], saved['requestsUsed'])
        self.assertEqual(resumed_wait[0]['nextRetryAt'], saved['nextRetryAt'])
        self.assertEqual(resumed_wait[0]['deadlineUnix'], saved['deadlineUnix'])
        self.assertLessEqual(resumed_wait[0]['remainingBudget'], 7)
        self.assertGreater(resumed_wait[0]['remainingBudget'], 0)
        # No model attempt may begin before the persisted cooldown is handled.
        self.assertEqual(len(_Flow.calls), 1)
        self.assertEqual(restarted.calls, 0)

    def test_global_model_call_limit_is_not_refreshed_by_provider_recovery(self):
        context = _Context(self.temp.name)
        context.request['maxModelCalls'] = 2
        with self.assertRaises(RunnerError) as caught:
            self.run_coordinator(context, ['provider', 'provider', 'success'])
        self.assertEqual(caught.exception.code, 'CALL_BUDGET_EXHAUSTED')
        self.assertEqual(context.calls, 2)
        self.assertEqual(len(_Flow.calls), 3)
        self.assertEqual(context.checkpoints[workflow.PROVIDER_RECOVERY_KEY]['requestsUsed'], 2)

    def test_real_source_body_and_core_recovery_share_global_call_limit(self):
        for failed_stage in ('source', 'body', 'core'):
            with self.subTest(failed_stage=failed_stage):
                root = Path(self.temp.name).resolve() / failed_stage
                root.mkdir()
                context = _Context(root)
                context.request = self._actual_request()
                context.request['maxModelCalls'] = 3
                raw = b'\x00\x00\x00\x18ftypisom' + b'synthetic-complete-video'
                video_path = root / 'budget-video.mp4'
                video_path.write_bytes(raw)
                video = {'episode': 1, 'path': str(video_path),
                    'sha256': hashlib.sha256(raw).hexdigest(), 'sizeBytes': len(raw),
                    'durationSeconds': 1.0}
                token = root / 'token'
                token.write_text('SYNTHETIC_NOT_SECRET')
                http_calls = []

                def prepare(flow):
                    flow.template_rows = [{'sheetName': name}
                        for name in ('原文大纲', '核心事件', '核心人物')]
                    flow.videos, flow.media_manifest = {1: video}, {'videos': [video]}

                def success_opener(result, stage):
                    class Opener:
                        def open(_self, request, timeout):
                            context.control.clients[-1]._record_body_sent()
                            http_calls.append(stage)
                            payload = json.loads(request.data)
                            header = config.gateway_configuration(base_url=config.PROVIDER_ORIGIN,
                                endpoint='v1beta/' + request.full_url.split('/v1beta/', 1)[1],
                                payload=payload, route='direct_https')
                            response = {'candidates': [{'content': {'role': 'model',
                                'parts': [{'text': json.dumps(result, ensure_ascii=False)}]},
                                'finishReason': 'STOP'}]}
                            class Reply:
                                status = 200
                                headers = {'Content-Type': 'application/json',
                                    config.HEADER: config.gateway_configuration_header(header)}
                                def __enter__(self): return self
                                def __exit__(self, *args): pass
                                def read(self, _limit): return json.dumps(adapt_synthetic_native_response(response, request)).encode()
                            return Reply()
                    return Opener()

                class NoAccounts:
                    def open(_self, request, timeout):
                        http_calls.append(failed_stage + '-failure')
                        capture = {'error': {'message':
                            'No available Gemini accounts: no available accounts'}}
                        raise urllib.error.HTTPError(request.full_url, 503, 'unavailable',
                            {'Content-Type': 'application/json'},
                            io.BytesIO(json.dumps(capture).encode()))

                source = success_opener(self._actual_observation(), 'source')
                body = success_opener(self._actual_body(), 'body')
                responses = {'source': [NoAccounts(), source, body],
                    'body': [source, NoAccounts(), body],
                    'core': [source, body, NoAccounts()]}[failed_stage]
                with patch.dict(os.environ, {'CODEX_GATEWAY_URL': 'http://synthetic.invalid',
                                             'GATEWAY_AUTH_TOKEN_FILE': str(token)}), \
                     patch.object(workflow.GeminiDesktopWorkflow, 'prepare', prepare), \
                     patch.object(workflow.GeminiDesktopWorkflow, 'returned_body_prompt',
                                  lambda _self, _episode: ('合成原片材料', [])), \
                     patch.object(workflow, 'PROVIDER_RECOVERY_DELAYS', (0, 0, 0)), \
                     patch('urllib.request.build_opener', side_effect=responses):
                    with self.assertRaises(RunnerError) as caught:
                        workflow.run_gemini_desktop_workflow(context)
                self.assertEqual(caught.exception.code, 'CALL_BUDGET_EXHAUSTED')
                self.assertEqual(context.calls, 3)
                self.assertEqual(len(http_calls), 3)
                self.assertEqual(context.checkpoints[workflow.PROVIDER_RECOVERY_KEY]['requestsUsed'], 1)

    def test_mixed_safety_failure_is_not_retried(self):
        context = _Context(self.temp.name)
        with self.assertRaisesRegex(RunnerError, '混合失败'):
            self.run_coordinator(context, [('mixed', 'SAFETY'), 'success'])
        self.assertEqual(len(_Flow.calls), 1)

    def test_non_quiescent_client_blocks_recovery(self):
        context = _Context(self.temp.name)
        with self.assertRaisesRegex(RunnerError, '仍有请求未退出') as caught:
            self.run_coordinator(context, ['non-quiescent', 'success'])
        self.assertEqual(caught.exception.code, 'RPC_NOT_QUIESCENT')
        self.assertEqual(len(_Flow.calls), 1)

    def test_receipt_elapsed_includes_first_attempt_and_cooldown(self):
        context = _Context(self.temp.name)
        result = self.run_coordinator(context, ['provider', 'success'], delays=(.03, 0, 0))
        self.assertGreater(result['receipt']['elapsedSeconds'], .02)


if __name__ == '__main__':
    unittest.main()
