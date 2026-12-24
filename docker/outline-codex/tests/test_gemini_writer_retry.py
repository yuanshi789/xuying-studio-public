"""Native writer recovery through the real transport; no external model calls."""
from copy import deepcopy
import base64
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
sys.path.insert(0, os.environ.get('OUTLINE_GEMINI_WRITER_RUNTIME', str(Path(__file__).resolve().parents[1])))
import effective_execution_config as config
import gemini_desktop_workflow as writer
import native_gemini_video_transport as native
import validation as v
from run_store import RunCancelled, RunnerError

PRIVATE = 'thought-or-arbitrary-provider-value-must-not-be-retained'


def body():
    return {'kind': 'episode_body', 'episode': 1, 'summary': '人' * 50,
        'synopsis': '事' * 200, 'content': '情' * 500, 'notes': []}


def core():
    return {'kind': 'core_tables', 'events': [{'id': 1, 'event': '守城', 'episodes': '1',
        'characters': '甲', 'description': '甲守住城门。', 'result': '众人脱险。'}],
        'characters': [{'id': 1, 'name': '甲', 'identity': '守卫', 'traits': '勇敢',
            'arc': '带领众人守城。', 'outcome': '留守城门。'}], 'notes': []}


def reply(reason='STOP', result=None, block=None):
    candidate = {'content': {'role': 'model', 'parts': [
        {'thought': True, 'text': PRIVATE}, {'text': json.dumps(body() if result is None else result)}]}}
    if reason is not None:
        candidate['finishReason'] = reason
    return {'candidates': [candidate], 'promptFeedback': {'blockReason': block}}


class Context:
    def __init__(self, root):
        self.request = {'kind': 'original', 'desktopAgentWorkflow': 'desktop-agent-v1',
            'nativeWorkflowProfile': 'original-gemini-flash-writer-v1', 'workflowPlanVersion': config.PLAN_VERSION,
            'model': 'gemini-3.8-flash-high', 'effort': 'provider_default', 'originalNativeVideoEvidence': True,
            'originalNativeAllGemini': True, 'originalNativeOnePass': False, 'actualEngine': 'gemini-native',
            'nativeSourceModel': 'gemini-3.8-flash-high', 'nativeSourceEffort': 'provider_default',
            'nativeVideoMediaProfile': 'native-video-fps2-high-v1', 'nativeGatewayTransportRoute': 'direct_https',
            'tolerancePercent': 10, 'jobId': 'synthetic-only', 'title': '合成夹具',
            'input': {'expectedEpisodes': [1], 'template': {'sha256': 'a' * 64}}}
        self.request['inputFingerprint'] = v.digest(self.request['input'])
        self.execution_id, self.run_id = 'e' * 32, 'c' * 32
        self.run_dir = self.source_root = root
        self.deadline = time.monotonic() + 60
        self.runtime_identity = {'runtimeFingerprint': 'f' * 64}
        self.sessions, self.checkpoints, self.published, self.clients = {}, {}, [], []
        self.calls, self.cancelled = 0, False
        self.manager = SimpleNamespace(register_client=lambda run, client: self.clients.append(client))
        self.store = SimpleNamespace(get=lambda run: {'runId': self.run_id,
            'jobId': self.request['jobId'], 'inputFingerprint': self.request['inputFingerprint'],
            'executionId': self.execution_id, 'status': 'running', 'quiescent': False,
            'sessions': deepcopy(self.sessions)},
            request=lambda run: deepcopy(self.request),
            require_job_not_deleted=lambda job: None,
            load_checkpoint=lambda run, key: self.load_checkpoint(key))
    def require_active(self):
        if self.cancelled:
            raise RunCancelled()
    def session(self, name):
        return deepcopy(self.sessions.get(name, {}))
    def save_session(self, name, update):
        self.sessions.setdefault(name, {}).update(deepcopy(update))
    def reserve_model_call(self):
        self.calls += 1
    def checkpoint(self, key, value):
        self.require_active()
        self.checkpoints[key] = deepcopy(value)
    def load_checkpoint(self, key):
        return deepcopy(self.checkpoints.get(key))
    def load_previous_checkpoint(self, key):
        return None
    def persist(self, **values):
        self.require_active()
        self.published.append(deepcopy(values))


class GeminiWriterRecovery(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.context = Context(self.root)
        self.flow = writer.GeminiDesktopWorkflow(self.context)
        raw = b'\x00\x00\x00\x18ftypisom' + b'synthetic-complete-video'
        video = self.root / 'video.mp4'
        video.write_bytes(raw)
        self.video = {'path': str(video), 'sha256': hashlib.sha256(raw).hexdigest(),
            'sizeBytes': len(raw), 'episode': 1, 'durationSeconds': 1.0}
        self.flow.videos = {1: self.video}
        self.flow.returned_body_prompt = lambda ep: ('synthetic unchanged original material', [])
        token = self.root / 'token'
        token.write_text('SYNTHETIC_NOT_SECRET')
        self.env = patch.dict(os.environ, {'CODEX_GATEWAY_URL': 'http://synthetic.invalid',
            'GATEWAY_AUTH_TOKEN_FILE': str(token)})
        self.env.start()
        self.requests = []
    def tearDown(self):
        for client in self.context.clients:
            client.close()
        self.env.stop()
        self.temp.cleanup()
    def opener(self, response):
        test = self
        class Opener:
            def open(self, request, timeout):
                test.context.clients[-1]._record_body_sent()
                payload = json.loads(request.data)
                test.requests.append(payload)
                info = config.gateway_configuration(base_url=config.PROVIDER_ORIGIN,
                    endpoint='v1beta/models/gemini-3.8-flash-high:generateContent', payload=payload, route='direct_https')
                class Response:
                    status = 200
                    headers = {'Content-Type': 'application/json', config.HEADER: config.gateway_configuration_header(info)}
                    def __enter__(self):
                        return self
                    def __exit__(self, *args):
                        pass
                    def read(self, limit):
                        return json.dumps(response).encode()
                return Response()
        return Opener()
    def run_responses(self, *responses):
        with patch('urllib.request.build_opener', side_effect=[self.opener(value) for value in responses]):
            self.flow.write_returned_body(1)

    def test_max_tokens_retries_only_failed_episode_and_preserves_original_media(self):
        preserved = {**body(), 'episode': 2}
        self.flow.bodies[2], self.flow.body_records[2] = preserved, {'preserved': True}
        self.run_responses(reply('MAX_TOKENS'), reply())
        self.assertEqual(self.context.calls, 2)
        self.assertEqual(self.flow.bodies[2], preserved)
        self.assertEqual(self.flow.body_records[2], {'preserved': True})
        self.assertEqual(self.flow.repairs[0]['type'], 'native-output-truncated')
        self.assertEqual(self.flow.repairs[0]['finishReason'], 'MAX_TOKENS')
        self.assertTrue(any('自动重试（1/2）' in item.get('progress', '') for item in self.context.published))
        self.assertEqual(self.context.checkpoints['desktop-body-1']['session']['finishReason'], 'STOP')
        for payload in self.requests:
            encoded = payload['contents'][0]['parts'][0]['inlineData']['data']
            self.assertEqual(base64.b64decode(encoded), Path(self.video['path']).read_bytes())
        self.assertNotIn(PRIVATE, json.dumps(self.context.sessions))

    def test_max_tokens_exhausts_three_requests_without_certifying_partial_output(self):
        with self.assertRaises(RunnerError):
            self.run_responses(reply('MAX_TOKENS'), reply('MAX_TOKENS'), reply('MAX_TOKENS'))
        self.assertEqual(self.context.calls, 3)
        self.assertNotIn('desktop-body-1', self.context.checkpoints)
        self.assertEqual(len(self.flow.repairs), 2)
        self.assertTrue(all(row['quiescent'] for row in self.context.sessions.values()))
        self.assertTrue(all(row['nativeVideoReceipt']['finishReason'] == 'MAX_TOKENS'
            for row in self.context.sessions.values()))

    def test_safety_and_recitation_never_retry(self):
        for reason, block in [('SAFETY', None), ('RECITATION', None), ('BLOCKLIST', None),
                ('PROHIBITED_CONTENT', None), ('MAX_TOKENS', 'SAFETY'), ('MAX_TOKENS', 'UNKNOWN')]:
            with self.subTest(reason=reason, block=block):
                self.context.sessions.clear()
                self.context.checkpoints.clear()
                before = self.context.calls
                with self.assertRaises(RunnerError):
                    self.run_responses(reply(reason, block=block))
                self.assertEqual(self.context.calls - before, 1)
                self.assertNotIn('desktop-body-1', self.context.checkpoints)

    def test_missing_unknown_other_endings_do_not_invent_truncation(self):
        for reason in [None, PRIVATE, 'OTHER']:
            with self.subTest(reason=reason):
                before = self.context.calls
                with self.assertRaises(RunnerError):
                    self.run_responses(reply(reason))
                self.assertEqual(self.context.calls - before, 1)
        self.assertNotIn(PRIVATE, json.dumps(self.context.sessions))
        values = [row['responseDiagnostics']['nativeFinishReason'] for row in self.context.sessions.values()]
        self.assertEqual(values, [None, 'UNKNOWN', 'OTHER'])

    def test_legacy_missing_finish_metadata_not_reclassified_as_truncation(self):
        state = {'status': 'failed', 'errorCode': 'MODEL_ERROR', 'quiescent': True, 'httpRequests': 1,
            'result': None, 'responseDiagnostics': {'nativeProtocol': 'gemini-native', 'httpStatus': 200,
                'failureClassification': 'invalid_native_protocol', 'nativeSTOPObserved': False,
                'completedResponseParsed': False}}
        self.assertFalse(native.native_truncated_output(RunnerError('MODEL_ERROR', 'missing old metadata'), state))

    def test_stop_after_failed_response_prevents_retry(self):
        original = self.flow.retry_native_failure
        def stopping(*args):
            self.context.cancelled = True
            return original(*args)
        self.flow.retry_native_failure = stopping
        with self.assertRaises(RunCancelled):
            self.run_responses(reply('MAX_TOKENS'))
        self.assertEqual(self.context.calls, 1)
        self.assertNotIn('desktop-body-1', self.context.checkpoints)

    def test_nonquiescent_failure_cannot_retry(self):
        error = RunnerError('MODEL_ERROR', 'closed status unavailable')
        error.native_writer_state = {'quiescent': False}
        self.assertFalse(self.flow.retry_native_failure(error, 'write-1', 0))
        self.assertEqual(self.context.calls, 0)

    def test_truncation_and_length_repair_share_existing_finite_budget(self):
        short = {**body(), 'content': '情' * 400}
        correction = {'kind': 'body_length_patch', 'patches': [{'episode': 1, 'field': 'content', 'value': '情' * 500}]}
        self.run_responses(reply('MAX_TOKENS'), reply(result=short), reply(result=correction))
        self.assertEqual(self.context.calls, 3)
        self.assertEqual(self.flow.bodies[1], body())

    def test_safe_metadata_does_not_retain_thoughts_or_unbounded_labels(self):
        state = native.native_response_status(reply(PRIVATE, block=PRIVATE))
        self.assertEqual(state['nativeFinishReason'], 'UNKNOWN')
        self.assertEqual(state['nativeBlockReason'], 'UNKNOWN')
        self.assertNotIn(PRIVATE, json.dumps(state))
        self.assertEqual(native.native_response_status({'candidates': []})['nativeCandidateCount'], 0)

    def test_core_max_tokens_then_stop_uses_real_text_transport_and_preserves_bodies(self):
        completed_bodies = [body()]
        before = deepcopy(completed_bodies)
        with patch('urllib.request.build_opener', side_effect=[
                self.opener(reply('MAX_TOKENS', result=core())), self.opener(reply(result=core()))]):
            result, record = self.flow.build_original_core('synthetic completed bodies', completed_bodies)
        self.assertEqual(self.context.calls, 2)
        self.assertEqual(result, {key: core()[key] for key in ('events', 'characters', 'notes')})
        self.assertEqual(record['bodySetSha256'], v.digest(before))
        self.assertEqual(completed_bodies, before)
        self.assertEqual(self.flow.repairs[0]['scope'], 'core')
        self.assertEqual(self.flow.repairs[0]['type'], 'native-output-truncated')
        self.assertTrue(any('核心表模型输出未完成，正在自动重试（1/1）' in item.get('progress', '')
            for item in self.context.published))
        self.assertEqual(self.context.session(record['session'])['nativeTextReceipt']['finishReason'], 'STOP')
        self.assertTrue(all(state['transport'] == 'gemini-native-text' for state in self.context.sessions.values()))
        self.assertTrue(all(len(payload['contents'][0]['parts']) == 1 for payload in self.requests))
        self.assertNotIn(PRIVATE, json.dumps(self.context.sessions))

    def test_core_max_tokens_exhausts_two_requests_without_accepting_partial_table(self):
        completed_bodies = [body()]
        before = deepcopy(completed_bodies)
        with patch('urllib.request.build_opener', side_effect=[
                self.opener(reply('MAX_TOKENS', result=core())),
                self.opener(reply('MAX_TOKENS', result=core()))]):
            with self.assertRaises(RunnerError) as caught:
                self.flow.build_original_core('synthetic completed bodies', completed_bodies)
        self.assertEqual(caught.exception.code, 'MODEL_ERROR')
        self.assertEqual(self.context.calls, 2)
        self.assertEqual(completed_bodies, before)
        self.assertEqual(len(self.flow.repairs), 1)
        self.assertEqual(self.context.checkpoints, {})
        self.assertTrue(all(row['result'] is None and row['status'] == 'failed' and row['quiescent']
            for row in self.context.sessions.values()))
        self.assertTrue(all(row['nativeTextReceipt']['finishReason'] == 'MAX_TOKENS'
            for row in self.context.sessions.values()))


if __name__ == '__main__':
    unittest.main()
