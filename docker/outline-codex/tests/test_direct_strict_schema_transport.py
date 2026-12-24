"""Local HTTP schema adaptation, result receipts and closed failure contracts."""
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import direct_review_transport as transport
from native_gpt_media_transport import NativeGptMediaClient
from run_store import RunnerError, digest
from strict_output_schema import PROFILE, compile_schema


SCHEMA = {'type': 'object', 'properties': {
    'requiredText': {'type': 'string'},
    'nameRelation': {'type': 'object', 'properties': {'relation': {'type': 'string'}},
        'required': ['relation'], 'additionalProperties': False},
    'knownNull': {'anyOf': [{'type': 'string'}, {'type': 'null'}]}},
    'required': ['requiredText'], 'additionalProperties': False}
WIRE_RESULT = {'requiredText': 'synthetic text', 'nameRelation': None, 'knownNull': None}
LOCAL_RESULT = {'requiredText': 'synthetic text', 'knownNull': None}


class Context:
    def __init__(self, root):
        self.run_dir = root
        self.execution_id = 'synthetic-execution'
        self.request = {'kind': 'original', 'model': 'gpt-6.1-sol', 'effort': 'max'}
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


class StrictSchemaTransportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.token = self.root / 'token'
        self.token.write_text('synthetic-token')
        self.requests, self.responses, self.clients = [], [], []
        self.output = deepcopy(WIRE_RESULT)
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                request_raw = self.rfile.read(int(self.headers['Content-Length']))
                owner.requests.append(request_raw)
                if self.path.endswith('/chat/completions'):
                    response = {'object': 'chat.completion.chunk', 'id': 'synthetic-output',
                        'choices': [{'index': 0, 'delta': {'content': json.dumps(owner.output)},
                            'finish_reason': 'stop'}]}
                    raw = b'data: ' + json.dumps(response).encode() + b'\n\n'
                    content_type = 'text/event-stream'
                else:
                    response = {'status': 'completed', 'error': None, 'incomplete_details': None,
                        'output': [{'type': 'message', 'role': 'assistant', 'status': 'completed',
                            'phase': 'final_answer', 'content': [{'type': 'output_text',
                                'text': json.dumps(owner.output)}]}]}
                    raw = json.dumps(response).encode()
                    content_type = 'application/json'
                owner.responses.append(raw)
                self.send_response(200)
                self.send_header('Content-Type', content_type)
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.environment = patch.dict(os.environ,
            CODEX_GATEWAY_URL=f'http://127.0.0.1:{self.server.server_port}',
            GATEWAY_AUTH_TOKEN_FILE=str(self.token))
        self.environment.start()

    def tearDown(self):
        for client in self.clients:
            client.close()
        self.environment.stop()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)
        self.temporary.cleanup()

    def direct(self, protocol='responses'):
        context = Context(self.root)
        client = transport.DirectReviewClient(context, stage_deadline=time.monotonic() + 10, protocol=protocol)
        self.clients.append(client)
        return context, client

    def test_wire_payload_and_normalized_result_have_distinct_audited_hashes(self):
        for protocol in ('responses', 'chat-completions'):
            with self.subTest(protocol=protocol):
                context, client = self.direct(protocol)
                original_schema = deepcopy(SCHEMA)
                self.assertEqual(LOCAL_RESULT, client.ask('synthetic source', output_schema=SCHEMA, session='schema'))
                self.assertEqual(original_schema, SCHEMA)
                saved = context.session('schema')
                request = json.loads(self.requests[-1])
                wire_schema = (request['text']['format']['schema'] if protocol == 'responses'
                    else request['response_format']['json_schema']['schema'])
                self.assertEqual(compile_schema(SCHEMA), wire_schema)
                self.assertEqual(LOCAL_RESULT, saved['result'])
                self.assertEqual(digest(WIRE_RESULT), saved['wireOutputSHA256'])
                self.assertEqual(digest(LOCAL_RESULT), saved['decodedOutputSHA256'])
                self.assertNotEqual(saved['wireOutputSHA256'], saved['decodedOutputSHA256'])
                self.assertEqual(hashlib.sha256(self.requests[-1]).hexdigest(), saved['requestBodySHA256'])
                meta = saved['responseDiagnostics']
                self.assertEqual(hashlib.sha256(self.responses[-1]).hexdigest(), meta['responseSHA256'])
                for key in ('decoderProfile', 'decoderLocalSchemaSHA256', 'decoderWireSchemaSHA256',
                            'wireOutputSHA256', 'decodedOutputSHA256'):
                    self.assertEqual(saved[key], meta[key])
                self.assertEqual(PROFILE, meta['decoderProfile'])
                self.assertEqual(digest(SCHEMA), meta['decoderLocalSchemaSHA256'])
                self.assertEqual(digest(wire_schema), meta['decoderWireSchemaSHA256'])
                self.assertEqual(meta, saved['turnMetrics'][0]['responseDiagnostics'])
                self.assertTrue(saved['quiescent'])
                # Same request returns the same normalized object without an additional HTTP call.
                before = len(self.requests)
                self.assertEqual(LOCAL_RESULT, client.ask('synthetic source', output_schema=SCHEMA, session='schema'))
                self.assertEqual(before, len(self.requests))
                self.assertEqual(1, context.calls)

    def test_missing_wire_required_field_stays_failed_not_transport_retry(self):
        self.output = {'requiredText': 'synthetic text', 'knownNull': None}
        for protocol in ('responses', 'chat-completions'):
            with self.subTest(protocol=protocol):
                context, client = self.direct(protocol)
                with self.assertRaises(RunnerError) as caught:
                    client.ask('synthetic source', output_schema=SCHEMA, session='invalid')
                self.assertEqual('INVALID_RESULT', caught.exception.code)
                saved = context.session('invalid')
                self.assertEqual('failed', saved['status'])
                self.assertIsNone(saved['result'])
                self.assertTrue(saved['responseDiagnostics']['completedResponseParsed'])
                self.assertEqual('invalid_output_schema', saved['responseDiagnostics']['failureClassification'])
                self.assertFalse(transport.transport_failure(caught.exception, saved)['retryableTransport'])
                self.assertEqual(1, context.calls)

    def test_request_identity_includes_local_semantics_even_when_wire_is_identical(self):
        first = {'type': 'object', 'properties': {'optional': {'type': 'string'}},
            'required': [], 'additionalProperties': False}
        second = compile_schema(first)
        self.assertEqual(compile_schema(first), compile_schema(second))
        self.output = {'optional': None}
        context, client = self.direct()
        self.assertEqual({}, client.ask('synthetic source', output_schema=first, session='same'))
        old = context.session('same')
        self.assertEqual({'optional': None}, client.ask('synthetic source', output_schema=second, session='same'))
        new = context.session('same')
        # The schema is identical, but the first local contract additionally
        # requires the wire-null absence instruction in its final prompt.
        self.assertEqual(json.loads(self.requests[-2])['text']['format']['schema'],
            json.loads(self.requests[-1])['text']['format']['schema'])
        self.assertNotEqual(old['requestBodySHA256'], new['requestBodySHA256'])
        self.assertNotEqual(old['requestHash'], new['requestHash'])
        self.assertNotEqual(old['decoderLocalSchemaSHA256'], new['decoderLocalSchemaSHA256'])
        self.assertEqual(2, context.calls)

    def test_failed_new_request_does_not_keep_previous_decoded_result_hash(self):
        context, client = self.direct()
        self.assertEqual(LOCAL_RESULT, client.ask('first source', output_schema=SCHEMA, session='same'))
        self.output = {'requiredText': 'synthetic new source', 'knownNull': None}
        with self.assertRaises(RunnerError):
            client.ask('second source', output_schema=SCHEMA, session='same')
        saved = context.session('same')
        self.assertEqual('failed', saved['status'])
        self.assertIsNone(saved['result'])
        self.assertIsNone(saved['decodedOutputSHA256'])
        self.assertNotIn('decodedOutputSHA256', saved['responseDiagnostics'])
        self.assertEqual(digest(self.output), saved['wireOutputSHA256'])

    def test_invalid_local_schema_fails_before_any_http_call(self):
        context, client = self.direct()
        schema = {'type': 'object', 'properties': {}, 'required': ['undeclared'], 'additionalProperties': False}
        with self.assertRaises(RunnerError) as caught:
            client.ask('synthetic source', output_schema=schema, session='schema')
        self.assertEqual('INVALID_OUTPUT_SCHEMA', caught.exception.code)
        self.assertEqual([], self.requests)
        self.assertEqual(0, context.calls)
        self.assertEqual({}, context.session('schema'))

    def test_native_receipt_binds_normalized_result_and_original_response_bytes(self):
        context = Context(self.root)
        video = {'path': '/synthetic/video.mp4', 'sha256': 'a' * 64, 'sizeBytes': 30,
            'episode': 1, 'durationSeconds': 10.0}
        native = NativeGptMediaClient(context, manifest={'videos': [video]}, video=video,
            stage_deadline=time.monotonic() + 10)
        self.clients.append(native)
        # This isolates receipt integration; source extraction is covered by its own tests.
        prepared = {'frames': [], 'subtitles': [], 'authorizedWindows': [{'start': 0.0, 'end': 10.0}],
            'subtitleMaterial': {'sources': [], 'coverage': {}, 'segments': '[]'}}
        native._prepare = lambda windows=None: prepared
        native._prompt = lambda prompt, material: prompt
        self.assertEqual(LOCAL_RESULT, native.ask('synthetic source', output_schema=SCHEMA, session='native'))
        receipt = native.last_call_receipt
        self.assertEqual(digest(LOCAL_RESULT), receipt['resultSHA256'])
        self.assertEqual(digest(WIRE_RESULT), receipt['responseDiagnostics']['wireOutputSHA256'])
        self.assertEqual(hashlib.sha256(self.responses[-1]).hexdigest(), receipt['responseSHA256'])
        self.assertEqual(hashlib.sha256(self.requests[-1]).hexdigest(), receipt['requestSHA256'])
        self.assertEqual(LOCAL_RESULT, context.session('native')['result'])
        self.assertTrue(receipt['quiescent'])


if __name__ == '__main__':
    unittest.main()
