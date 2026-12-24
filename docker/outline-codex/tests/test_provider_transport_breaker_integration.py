"""Provider account-exhaustion breaker exercised through the native HTTP client.

These tests never contact a model.  The fake opener raises the same bounded
JSON HTTP error the gateway exposes, while the native transport, WorkflowContext,
and Control execute their production paths.
"""
from copy import deepcopy
from email.message import Message
import hashlib
import io
import json
import pathlib
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch
import urllib.error

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import native_gemini_video_transport as transport
from run_store import RunnerError
from server import Control, WorkflowContext


CAPTURE = {
    'profile': 'bounded-json-provider-error-v1',
    'httpStatus': 503,
    'capture': 'projected',
    'error': {'message': 'No available Gemini accounts: no available accounts'},
}

SCHEMA = {
    'type': 'object', 'properties': {'value': {'type': 'string'}},
    'required': ['value'], 'additionalProperties': False,
}


def _headers(content_type='application/json'):
    headers = Message()
    headers['Content-Type'] = content_type
    return headers


def _native_ok(value='done'):
    return {'candidates': [{'finishReason': 'STOP', 'content': {
        'role': 'model', 'parts': [{'text': json.dumps({'value': value})}],
    }}]}


class _Store:
    def __init__(self, request):
        self.state = {
            'status': 'running', 'stopRequested': False, 'executionId': 'e' * 32,
            'modelCalls': 0, 'sessions': {},
        }
        self.request_value = request

    def get(self, _run_id):
        return deepcopy(self.state)

    def get_control(self, _run_id):
        return deepcopy(self.state)

    def update(self, _run_id, mutate, execution_id=None):
        mutate(self.state)
        return deepcopy(self.state)


def _context(root, control):
    request = {
        'jobId': 'job-' + '1' * 32, 'kind': 'original',
        'model': 'gemini-3.1-pro-low', 'effort': 'provider_default',
        'maxModelCalls': 3, 'input': {},
    }
    store = _Store(request)
    context = object.__new__(WorkflowContext)
    context.manager = SimpleNamespace(store=store, source_root=root)
    context.store = store
    context.control = control
    context.run_id = 'run-' + '2' * 32
    context.execution_id = store.state['executionId']
    context.request = request
    context.runtime_identity = {'runtimeFingerprint': 'f' * 64}
    context.source_root = context.run_dir = root
    context.cancel_event = control.cancel_event
    context.client_scope = 'primary'
    context.deadline = time.monotonic() + 60
    context._last_progress = (None, 0.0)
    return context


class ProviderTransportBreakerIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.temp.name).resolve()
        raw = b'\x00\x00\x00\x18ftypisom' + b'provider-breaker-video'
        path = self.root / 'episode.mp4'
        path.write_bytes(raw)
        self.video = {
            'path': str(path), 'sha256': hashlib.sha256(raw).hexdigest(),
            'sizeBytes': len(raw), 'episode': 1, 'durationSeconds': 2.0,
        }
        self.token = self.root / 'token'
        self.token.write_text('synthetic-internal-token')
        self.env = patch.dict('os.environ', {
            'CODEX_GATEWAY_URL': 'http://synthetic.invalid',
            'GATEWAY_AUTH_TOKEN_FILE': str(self.token),
        })
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def _client(self, context):
        return transport.NativeGeminiVideoClient(
            context, stage_deadline=time.monotonic() + 45, max_calls=3,
        )

    @staticmethod
    def _http_error(status, message):
        # The transport must project only the bounded reason; arbitrary raw
        # provider fields (including a token-shaped value) must not persist.
        body = json.dumps({'error': {'message': message,
                                     'rawProviderBody': 'raw-provider-body-secret',
                                     'api_key': 'synthetic-internal-token'}}).encode()
        return urllib.error.HTTPError(
            'http://synthetic.invalid/native_video', status, 'upstream',
            _headers(), io.BytesIO(body),
        )

    def test_account_exhaustion_trips_breaker_and_blocks_next_native_http_call(self):
        control = Control()
        context = _context(self.root, control)
        client = self._client(context)
        opens = []

        class Opener:
            def open(_self, request, timeout):
                opens.append(request)
                raise self._http_error(503, CAPTURE['error']['message'])

        with patch.object(transport.urllib.request, 'build_opener', return_value=Opener()):
            with self.assertRaises(RunnerError) as caught:
                client.ask('read the full episode', video=self.video,
                           output_schema=SCHEMA, session='first')
            self.assertEqual(caught.exception.code, 'PROVIDER_UNAVAILABLE')
            self.assertEqual(context.store.state['modelCalls'], 1)
            # A failed native client is intentionally owned and closed.  A
            # fresh scoped client must still be stopped at the run breaker
            # before it can open another HTTP request.
            client = self._client(context)
            with self.assertRaises(RunnerError) as blocked:
                client.ask('read the same episode again', video=self.video,
                           output_schema=SCHEMA, session='second')

        self.assertEqual(blocked.exception.code, 'PROVIDER_UNAVAILABLE')
        self.assertTrue(control.provider_unavailable.is_set())
        self.assertEqual(context.store.state['modelCalls'], 1)
        self.assertEqual(len(opens), 1)
        self.assertNotIn('synthetic-internal-token', json.dumps(context.store.state))
        self.assertNotIn('raw-provider-body-secret', json.dumps(context.store.state))

    def test_text_ask_uses_the_same_breaker_and_never_reposts(self):
        control = Control()
        context = _context(self.root, control)
        client = transport.NativeGeminiTextClient(
            context, stage_deadline=time.monotonic() + 45, max_calls=3,
        )
        opens = []

        class Opener:
            def open(_self, request, timeout):
                opens.append(request)
                raise self._http_error(503, CAPTURE['error']['message'])

        with patch.object(transport.urllib.request, 'build_opener', return_value=Opener()):
            with self.assertRaises(RunnerError) as caught:
                client.ask('produce the structured result', output_schema=SCHEMA,
                           session='text-first')
            self.assertEqual(caught.exception.code, 'PROVIDER_UNAVAILABLE')
            self.assertEqual(context.store.state['modelCalls'], 1)
            client = transport.NativeGeminiTextClient(
                context, stage_deadline=time.monotonic() + 45, max_calls=3,
            )
            with self.assertRaises(RunnerError) as blocked:
                client.ask('retry the structured result', output_schema=SCHEMA,
                           session='text-second')

        self.assertEqual(blocked.exception.code, 'PROVIDER_UNAVAILABLE')
        self.assertEqual(len(opens), 1)
        self.assertEqual(context.store.state['modelCalls'], 1)
        self.assertNotIn('raw-provider-body-secret', json.dumps(context.store.state))
        self.assertNotIn('synthetic-internal-token', json.dumps(context.store.state))

    def test_ordinary_5xx_keeps_existing_retry_budget_and_does_not_trip_breaker(self):
        for status, message in ((503, 'service unavailable'), (502, 'bad gateway')):
            with self.subTest(status=status):
                control = Control()
                context = _context(self.root, control)
                client = self._client(context)
                opens = []

                class Opener:
                    def open(_self, request, timeout):
                        opens.append(request)
                        raise self._http_error(status, message)

                with patch.object(transport.urllib.request, 'build_opener', return_value=Opener()):
                    with self.assertRaises(RunnerError) as caught:
                        client.ask('read the episode', video=self.video,
                                   output_schema=SCHEMA, session='ordinary')
                self.assertEqual(caught.exception.code, 'MODEL_ERROR')
                self.assertFalse(control.provider_unavailable.is_set())
                self.assertEqual(context.store.state['modelCalls'], 1)
                self.assertEqual(len(opens), 1)

                # A later call is still admitted by the real WorkflowContext
                # budget; the ordinary 5xx remains subject to the caller's
                # normal bounded retry policy.
                WorkflowContext.reserve_model_call(context)
                self.assertEqual(context.store.state['modelCalls'], 2)

    def test_breaker_does_not_cancel_in_flight_native_request(self):
        control = Control()
        context = _context(self.root, control)
        client = self._client(context)
        entered, release = threading.Event(), threading.Event()
        result, errors = [], []

        class Response:
            status = 200
            headers = _headers()

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, _limit):
                entered.set()
                release.wait(5)
                return json.dumps(_native_ok()).encode()

        class Opener:
            def open(_self, request, timeout):
                prompt = json.loads(request.data)['contents'][0]['parts'][-1]['text']
                if prompt == 'second caller':
                    raise self._http_error(503, CAPTURE['error']['message'])
                return Response()

        def run():
            try:
                result.append(client.ask('read the episode', video=self.video,
                                         output_schema=SCHEMA, session='in-flight'))
            except BaseException as error:  # report to the assertion below
                errors.append(error)

        with patch.object(transport.urllib.request, 'build_opener', return_value=Opener()):
            worker = threading.Thread(target=run)
            worker.start()
            self.assertTrue(entered.wait(3))
            try:
                with self.assertRaises(RunnerError) as caught:
                    self._client(context).ask('second caller', video=self.video,
                                              output_schema=SCHEMA, session='parallel-failed')
                self.assertEqual(caught.exception.code, 'PROVIDER_UNAVAILABLE')
                self.assertTrue(worker.is_alive())
                self.assertFalse(control.cancel_event.is_set())
                self.assertFalse(client._stop.is_set())
            finally:
                release.set()
                worker.join(5)

        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(result, [{'value': 'done'}])
        self.assertTrue(control.provider_unavailable.is_set())
        self.assertEqual(context.store.state['modelCalls'], 2)


if __name__ == '__main__':
    unittest.main()
