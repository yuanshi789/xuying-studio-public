"""Closed HTTP failure labels; local synthetic transport only, no model calls."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import direct_review_transport as transport
from run_store import RunCancelled, RunnerError

PRIVATE = 'SYNTHETIC_PRIVATE_KEY_URL_PROMPT_DO_NOT_PERSIST'


class Body(io.BytesIO):
    def __init__(self, raw):
        super().__init__(raw)
        self.limits = []

    def read(self, limit=-1):
        self.limits.append(limit)
        return super().read(limit)


class Context:
    def __init__(self, root):
        self.run_dir = root
        self.execution_id = 'synthetic-execution'
        self.request = {'kind': 'original', 'model': 'gpt-6.1-sol', 'effort': 'ultra'}
        self.sessions, self.calls = {}, 0
        self.lock = threading.RLock()

    def require_active(self):
        pass

    def reserve_model_call(self):
        self.calls += 1

    def session(self, name):
        with self.lock:
            return deepcopy(self.sessions.get(name, {}))

    def save_session(self, name, value):
        with self.lock:
            self.sessions[name] = {**self.sessions.get(name, {}), **deepcopy(value)}


class HttpErrorMetadataTests(unittest.TestCase):
    def classify(self, raw, *, body=None, check=lambda: None):
        body = Body(raw) if body is None else body
        error = urllib.error.HTTPError('http://private.invalid/' + PRIVATE, 400, PRIVATE, {}, body)
        diagnostics = transport._ResponseDiagnostics()
        diagnostics.failure('http_transport_error', error)
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            transport._http_error_metadata(error, diagnostics, check)
        self.assertEqual('', output.getvalue())
        meta = diagnostics.snapshot()
        self.assertNotIn(PRIVATE, json.dumps(meta))
        self.assertEqual(400, meta['httpStatus'])
        self.assertEqual('http_transport_error', meta['failureClassification'])
        self.assertFalse(meta['completedResponseParsed'])
        self.assertEqual(0, meta['completedEvents'])
        self.assertEqual(0, meta['bytesRead'])
        self.assertIsNone(meta['responseSHA256'])
        self.assertTrue(body.closed)
        return meta, body

    def test_known_error_codes_emit_only_closed_labels(self):
        for code, category in [('invalid_json_schema', 'invalid_request'),
                ('no_available_channel', 'no_available_channel'),
                ('invalid_api_key', 'authentication'), ('overloaded_error', 'overloaded')]:
            with self.subTest(code=code):
                raw = json.dumps({'error': {'code': code, 'message': PRIVATE,
                    'url': PRIVATE, 'request': {'apiKey': PRIVATE}}}).encode()
                meta, body = self.classify(raw)
                self.assertEqual(code, meta['providerErrorCode'])
                self.assertEqual(category, meta['providerErrorCategory'])
                self.assertEqual([transport.MAX_HTTP_ERROR_BYTES + 1], body.limits)

    def test_message_classification_never_preserves_dynamic_code_or_message(self):
        for source in [{'code': PRIVATE, 'message': 'No available channel ' + PRIVATE},
                       'No available channel ' + PRIVATE]:
            with self.subTest(source_type=type(source).__name__):
                meta, _ = self.classify(json.dumps({'error': source}).encode())
                self.assertEqual('other', meta['providerErrorCode'])
                self.assertEqual('no_available_channel', meta['providerErrorCategory'])

    def test_known_type_classifies_missing_or_unknown_code_without_inventing_code(self):
        for code in (None, PRIVATE, {'private': PRIVATE}, 'x' * 81):
            for error_type, expected in [('invalid_request_error', 'invalid_request'),
                    ('INVALID_JSON_SCHEMA', 'invalid_request'), ('no_available_channel', 'no_available_channel')]:
                with self.subTest(code_type=type(code).__name__, error_type=error_type):
                    source = {'type': error_type, 'message': 'Invalid schema for response_format ' + PRIVATE}
                    if code is not None:
                        source['code'] = code
                    meta, _ = self.classify(json.dumps({'error': source}).encode())
                    self.assertEqual(expected, meta['providerErrorCategory'])
                    self.assertEqual('other', meta['providerErrorCode'])

    def test_known_code_takes_precedence_over_type_and_message(self):
        source = {'code': 'invalid_api_key', 'type': 'invalid_request_error',
            'message': 'No available channel ' + PRIVATE}
        meta, _ = self.classify(json.dumps({'error': source}).encode())
        self.assertEqual('authentication', meta['providerErrorCategory'])
        self.assertEqual('invalid_api_key', meta['providerErrorCode'])

    def test_dynamic_overlong_and_malformed_types_stay_unrecorded(self):
        for error_type in (PRIVATE, 'x' * 81, ['invalid_request_error'], {'code': 'invalid_request_error'}, 400, None):
            with self.subTest(type=type(error_type).__name__):
                meta, _ = self.classify(json.dumps({'error': {'code': PRIVATE,
                    'type': error_type, 'message': PRIVATE}}).encode())
                self.assertEqual('unknown', meta['providerErrorCategory'])
                self.assertEqual('other', meta['providerErrorCode'])

    def test_top_level_error_object_is_classified(self):
        meta, _ = self.classify(json.dumps({'code': 'invalid_request_error', 'message': PRIVATE}).encode())
        self.assertEqual('invalid_request', meta['providerErrorCategory'])
        self.assertEqual('invalid_request_error', meta['providerErrorCode'])

    def test_oversize_complete_prefix_is_not_classified_or_hashed(self):
        prefix = b'{"error":{"code":"invalid_json_schema"}}'
        exact = prefix + b' ' * (transport.MAX_HTTP_ERROR_BYTES - len(prefix))
        meta, _ = self.classify(exact)
        self.assertEqual('invalid_request', meta['providerErrorCategory'])
        meta, body = self.classify(exact + PRIVATE.encode())
        self.assertEqual('unknown', meta['providerErrorCategory'])
        self.assertEqual('other', meta['providerErrorCode'])
        self.assertEqual([transport.MAX_HTTP_ERROR_BYTES + 1], body.limits)

    def test_malformed_nonobject_and_deep_bodies_remain_unknown(self):
        for raw in [b'', b'<html>' + PRIVATE.encode(), b'\xff', b'{"error":',
                    b'[{"code":"invalid_request_error"}]', b'null', b'42',
                    b'"invalid request ' + PRIVATE.encode() + b'"',
                    b'[' * 2000 + b'0' + b']' * 2000,
                    json.dumps({'error': {'code': ['invalid_request_error'], 'message': {PRIVATE: 1}}}).encode()]:
            with self.subTest(size=len(raw)):
                meta, _ = self.classify(raw)
                self.assertEqual('unknown', meta['providerErrorCategory'])
                self.assertEqual('other', meta['providerErrorCode'])

    def test_read_failure_and_partial_error_never_replace_http_failure(self):
        for failure in [OSError(PRIVATE), http.client.IncompleteRead(
                b'{"error":{"code":"invalid_json_schema"}}', 80)]:
            class Broken(Body):
                def read(self, limit=-1):
                    self.limits.append(limit)
                    raise failure
            meta, _ = self.classify(b'', body=Broken(b''))
            self.assertEqual('unknown', meta['providerErrorCategory'])
            self.assertEqual('HTTPError', meta['transportExceptionType'])

    def test_cancel_before_error_read_closes_without_read(self):
        def cancelled():
            raise RunCancelled()
        meta, body = self.classify(b'{"error":{"code":"invalid_json_schema"}}', check=cancelled)
        self.assertEqual([], body.limits)
        self.assertEqual('unknown', meta['providerErrorCategory'])

    def test_actual_owned_http_failure_persists_safe_labels_without_retry(self):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers['Content-Length']))
                requests.append(self.path)
                raw = json.dumps({'error': {'code': 'invalid_json_schema',
                    'message': PRIVATE, 'requestBody': PRIVATE, 'authorization': PRIVATE}}).encode()
                self.send_response(400, PRIVATE)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                token = root / 'token'
                token.write_text(PRIVATE)
                with patch.dict(os.environ, CODEX_GATEWAY_URL=f'http://127.0.0.1:{server.server_port}',
                                GATEWAY_AUTH_TOKEN_FILE=str(token)):
                    for protocol in ('responses', 'chat-completions'):
                        with self.subTest(protocol=protocol):
                            context = Context(root)
                            client = transport.DirectReviewClient(context, stage_deadline=time.monotonic() + 10,
                                protocol=protocol)
                            output = io.StringIO()
                            with redirect_stdout(output), redirect_stderr(output), self.assertRaises(RunnerError) as caught:
                                client.ask('synthetic source', output_schema={'type': 'object', 'properties': {},
                                    'required': [], 'additionalProperties': False}, session='failure')
                            self.assertEqual('MODEL_ERROR', caught.exception.code)
                            self.assertNotIn(PRIVATE, str(caught.exception))
                            self.assertEqual('', output.getvalue())
                            self.assertTrue(client.close())
                            saved = context.session('failure')
                            meta = saved['responseDiagnostics']
                            self.assertEqual('failed', saved['status'])
                            self.assertIsNone(saved['result'])
                            self.assertTrue(saved['quiescent'])
                            self.assertEqual(1, saved['httpRequests'])
                            self.assertEqual(1, context.calls)
                            self.assertEqual(400, meta['httpStatus'])
                            self.assertEqual('invalid_request', meta['providerErrorCategory'])
                            self.assertEqual('invalid_json_schema', meta['providerErrorCode'])
                            self.assertEqual(meta, saved['turnMetrics'][0]['responseDiagnostics'])
                            self.assertNotIn(PRIVATE, json.dumps(saved))
                            self.assertFalse(transport.transport_failure(caught.exception, saved)['retryableTransport'])
                            self.assertFalse(transport.overloaded_transport_failure(caught.exception, saved)['retryableTransport'])
                self.assertEqual(['/extract/v1/responses', '/extract/v1/chat/completions'], requests)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)

    def test_cancel_during_error_body_read_stops_owned_socket_without_persisting_body(self):
        sent, release = threading.Event(), threading.Event()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers['Content-Length']))
                self.send_response(400)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', '60000')
                self.end_headers()
                self.wfile.write(b'{"error":{"message":"' + PRIVATE.encode())
                self.wfile.flush()
                sent.set()
                release.wait(5)

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                token = root / 'token'
                token.write_text('synthetic-token')
                context, failures = Context(root), []
                with patch.dict(os.environ, CODEX_GATEWAY_URL=f'http://127.0.0.1:{server.server_port}',
                                GATEWAY_AUTH_TOKEN_FILE=str(token)):
                    client = transport.DirectReviewClient(context, stage_deadline=time.monotonic() + 10)

                    def ask():
                        try:
                            client.ask('synthetic source', output_schema={'type': 'object', 'properties': {},
                                'required': [], 'additionalProperties': False}, session='cancel')
                        except Exception as error:
                            failures.append(error)

                    caller = threading.Thread(target=ask)
                    caller.start()
                    self.assertTrue(sent.wait(2))
                    started = time.monotonic()
                    self.assertTrue(client.cancel())
                    caller.join(2)
                    self.assertFalse(caller.is_alive())
                    self.assertLess(time.monotonic() - started, 2)
                    self.assertEqual(1, len(failures))
                    self.assertIsInstance(failures[0], RunCancelled)
                    saved = context.session('cancel')
                    self.assertEqual('cancelled', saved['status'])
                    self.assertTrue(saved['quiescent'])
                    self.assertIsNone(saved['result'])
                    self.assertEqual(1, context.calls)
                    self.assertNotIn(PRIVATE, json.dumps(saved))
        finally:
            release.set()
            server.shutdown()
            server.server_close()
            thread.join(2)


if __name__ == '__main__':
    unittest.main()
