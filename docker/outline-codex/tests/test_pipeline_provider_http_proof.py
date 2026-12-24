"""HTTP recovery needs the actual final exception and a closed owned request."""
from copy import deepcopy
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import urllib.error

from desktop_agent_workflow import DesktopWorkflow
import gemini_desktop_workflow as workflow
from native_gemini_video_transport import NativeProviderHttpError
from run_store import RunnerError, RunCancelled
from server import WorkflowContext
import test_gemini_writer_retry as writer_fixture
import test_gemini_provider_recovery as source_fixture


def http_error(status=502):
    return NativeProviderHttpError(status, {})


def state(status=502):
    return {'executionId': 'a' * 32, 'status': 'failed', 'quiescent': True,
        'errorCode': 'MODEL_ERROR', 'httpRequests': 1, 'httpRequestBodySent': True,
        'result': None, 'request': 'PRIVATE_REQUEST',
        'responseDiagnostics': {'profile': 'direct-response-metadata-v1',
            'nativeProtocol': 'gemini-native', 'failureClassification': 'http_transport_error',
            'transportExceptionType': 'HTTPError', 'httpStatus': status, 'bytesRead': 0,
            'completedEvents': 0, 'completedResponseParsed': False, 'nativeSTOPObserved': False,
            'providerHttpError': {'message': 'PRIVATE_PROVIDER'}}}


def flow(saved=None, error=None, phase='read'):
    error = http_error() if error is None else error
    session = 'desktop-read-64-retry-1' if phase == 'read' else 'gemini-write-64-' + 'b' * 12
    if phase == 'write':
        error.native_writer_session = session
    target = SimpleNamespace(kind='original', lock=threading.RLock(),
        repairs=[{'type': 'source', 'episode': 64, 'session': session,
            'errorCode': error.code, 'error': str(error)[:500]}], expected=[64, 65],
        body_records={}, errors=[], ctx=SimpleNamespace(execution_id='a' * 32,
            session=lambda name: deepcopy(state() if saved is None else saved)))
    return target, error


def detail(target, error, phase='read'):
    return DesktopWorkflow.pipeline_failure(target, 64, phase, error)


class ProviderHttpProofTests(unittest.TestCase):
    def test_real_exception_502_503_504_and_source_writer_proofs_are_fixed_metadata(self):
        for status in (502, 503, 504):
            for phase in ('read', 'write'):
                with self.subTest(status=status, phase=phase):
                    target, error = flow(state(status), http_error(status), phase)
                    proof = detail(target, error, phase)
                    self.assertEqual(proof['transportFailure'], {
                        'profile': 'owned-empty-provider-http-failure-v1', 'errorCode': 'MODEL_ERROR',
                        'httpStatus': status, 'transportExceptionType': 'HTTPError',
                        'bytesRead': 0, 'sameExecution': True, 'quiescent': True})
                    self.assertIn('HTTP ' + str(status), proof['message'])
                    self.assertNotIn('PRIVATE_', json.dumps(proof))
                    self.assertNotIn('desktop-read', json.dumps(proof))

    def test_non_http_exception_or_non_allowlisted_status_never_authorizes_recovery(self):
        for error in [RunnerError('MODEL_ERROR', 'HTTP 502'),
                RunnerError('CALL_BUDGET_EXHAUSTED', 'HTTP 502'),
                RunnerError('TURN_TIMEOUT', 'HTTP 502'),
                *[http_error(status) for status in (200, 400, 401, 403, 408, 429, 500, True, '502')]]:
            with self.subTest(error=error, status=getattr(error, 'provider_http_status', None)):
                target, error = flow(error=error)
                self.assertNotIn('transportFailure', detail(target, error))

    def test_wrong_owner_unclosed_unused_or_partial_session_rejects_http_proof(self):
        changes = [{'executionId': 'b' * 32}, {'status': 'running'}, {'status': 'completed'},
            {'quiescent': False}, {'quiescent': 1}, {'errorCode': 'TURN_TIMEOUT'},
            {'httpRequests': 0}, {'httpRequests': 2}, {'httpRequests': True},
            {'httpRequestBodySent': False}, {'httpRequestBodySent': 1},
            {'result': {}}, {'responseDiagnostics': None}]
        for change in changes:
            with self.subTest(change=change):
                saved = state(); saved.update(change)
                target, error = flow(saved)
                self.assertNotIn('transportFailure', detail(target, error))

    def test_mismatched_non_native_partial_safety_and_protocol_diagnostics_reject(self):
        changes = [{'profile': None}, {'nativeProtocol': 'other'}, {'httpStatus': 503},
            {'httpStatus': '502'}, {'failureClassification': 'native_non_http_failure'},
            {'transportExceptionType': 'TimeoutError'}, {'bytesRead': 1}, {'bytesRead': False},
            {'completedEvents': 1}, {'completedEvents': False}, {'completedResponseParsed': True},
            {'nativeSTOPObserved': True}, {'nativeBlockReason': 'SAFETY'},
            {'nativeFinishReason': 'MAX_TOKENS'}, {'nativeFinishReason': 'STOP'}]
        for change in changes:
            with self.subTest(change=change):
                saved = state(); saved['responseDiagnostics'].update(change)
                target, error = flow(saved)
                self.assertNotIn('transportFailure', detail(target, error))

    def test_latest_exact_source_repair_and_exception_writer_episode_are_required(self):
        for change in [{'episode': 65}, {'session': 'desktop-read-65'},
                {'errorCode': 'TURN_TIMEOUT'}, {'error': 'previous HTTP 502'}, {'session': None}]:
            target, error = flow(); target.repairs[-1].update(change)
            self.assertNotIn('transportFailure', detail(target, error))
        target, error = flow(); target.repairs.append({'type': 'source', 'episode': 64,
            'errorCode': 'DESKTOP_SOURCE_VALIDATION', 'error': 'invalid source'})
        self.assertNotIn('transportFailure', detail(target, error))
        target, error = flow(phase='write')
        error.native_writer_session = 'gemini-write-65-' + 'b' * 12
        self.assertNotIn('transportFailure', detail(target, error, 'write'))

    def test_every_unfinished_episode_needs_proof_and_mixed_failure_stays_terminal(self):
        target, error = flow()
        proof = detail(target, error)
        proven = {'episode': 64, 'phase': 'read', 'errorCode': proof['code'],
            'error': proof['message'], 'transportFailure': proof['transportFailure']}
        target.errors = [proven]
        self.assertTrue(DesktopWorkflow.pipeline_incomplete_message(target).startswith('自动恢复未授权'))
        target.body_records[65] = {'episode': 65}
        self.assertFalse(DesktopWorkflow.pipeline_incomplete_message(target).startswith('自动恢复未授权'))
        target.body_records.clear()
        for code in ('DESKTOP_SOURCE_VALIDATION', 'DESKTOP_IDENTITY_UNRESOLVED',
                'PROVIDER_CONTENT_BLOCKED', 'CALL_BUDGET_EXHAUSTED', 'TURN_TIMEOUT', 'MODEL_ERROR'):
            target.errors = [proven, {'episode': 65, 'errorCode': code, 'error': 'HTTP 502'}]
            self.assertTrue(DesktopWorkflow.pipeline_incomplete_message(target).startswith('自动恢复未授权'))

    def test_actual_writer_exhaustion_has_proof_without_budget_or_result_mutation(self):
        fixture = writer_fixture.GeminiWriterRecovery()
        fixture.setUp()
        try:
            fixture.context.trip_provider_breaker = lambda error: WorkflowContext.trip_provider_breaker(fixture.context, error)
            def opener():
                class Opener:
                    def open(self, request, timeout):
                        fixture.context.clients[-1]._record_body_sent()
                        raise urllib.error.HTTPError(request.full_url, 502, 'synthetic unavailable',
                            {'Content-Type': 'application/json'}, io.BytesIO(b'{"error":{"message":"temporary outage"}}'))
                return Opener()
            deadline = fixture.context.deadline
            with patch('urllib.request.build_opener', side_effect=[opener() for _ in range(3)]), \
                    patch.object(workflow, 'wait_native_retry'):
                with self.assertRaises(NativeProviderHttpError) as caught:
                    fixture.flow.write_returned_body(1)
            proof = fixture.flow.pipeline_failure(1, 'write', caught.exception)
            self.assertEqual(proof['transportFailure']['httpStatus'], 502)
            self.assertEqual(fixture.context.calls, 3)
            self.assertEqual(fixture.context.deadline, deadline)
            self.assertNotIn('desktop-body-1', fixture.context.checkpoints)
            self.assertEqual(fixture.flow.bodies, {})
            self.assertTrue(all(row['quiescent'] and row['result'] is None for row in fixture.context.sessions.values()))
            # A subsequent user stop is still a cancellation, never proof.
            self.assertNotIn('transportFailure', fixture.flow.pipeline_failure(1, 'write', RunCancelled()))
        finally:
            fixture.tearDown()

    def test_actual_source_exhaustion_pipeline_retains_proof(self):
        with tempfile.TemporaryDirectory() as tmp:
            context = source_fixture._Context(tmp)
            context.trip_provider_breaker = lambda error: WorkflowContext.trip_provider_breaker(context, error)
            context.request = source_fixture.GeminiProviderRecoveryTests._actual_request()
            raw = b'\x00\x00\x00\x18ftypisomsynthetic-complete-video'
            video_path = Path(tmp).resolve() / 'source.mp4'; video_path.write_bytes(raw)
            token = Path(tmp) / 'token'; token.write_text('SYNTHETIC_NOT_SECRET')
            target = workflow.GeminiDesktopWorkflow(context)
            target.videos = {1: {'episode': 1, 'path': str(video_path),
                'sha256': hashlib.sha256(raw).hexdigest(), 'sizeBytes': len(raw), 'durationSeconds': 1.0}}
            class Opener:
                def open(self, request, timeout):
                    owner = next(client for client in context.control.clients
                        if getattr(client, '_worker', None) is threading.current_thread())
                    owner._record_body_sent()
                    raise urllib.error.HTTPError(request.full_url, 503, 'synthetic unavailable',
                        {'Content-Type': 'application/json'}, io.BytesIO(b'{"error":{"message":"temporary outage"}}'))
            deadline = context.deadline
            with patch.dict(os.environ, {'CODEX_GATEWAY_URL': 'http://synthetic.invalid',
                    'GATEWAY_AUTH_TOKEN_FILE': str(token)}), \
                    patch('urllib.request.build_opener', return_value=Opener()):
                target.run_original_pipeline()
            self.assertEqual(context.calls, 2)
            self.assertEqual(context.deadline, deadline)
            self.assertEqual(len(target.errors), 1)
            self.assertEqual(target.errors[0]['transportFailure']['httpStatus'], 503)
            self.assertFalse(target.pipeline_incomplete_message().startswith('自动恢复未授权'))
            self.assertEqual(target.stages[1]['error']['transportFailure'], target.errors[0]['transportFailure'])
            self.assertEqual(target.sources, {})
            self.assertTrue(all(row['quiescent'] and row['result'] is None for row in context.sessions.values()))


if __name__ == '__main__':
    unittest.main()
