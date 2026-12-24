"""Count-only Chat latency contracts; no provider requests or plot data."""
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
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
from chat_stream_transport import parse_chat_stream
from run_store import RunnerError


def chunk(content=None, finish=None, **delta):
    if content is not None:
        delta['content'] = content
    return {'object': 'chat.completion.chunk', 'id': 'synthetic-completion',
        'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}]}


def frame(value):
    return b'data: ' + json.dumps(value, ensure_ascii=False).encode() + b'\n\n'


class Clock:
    value = 0.0

    def __call__(self):
        return self.value


class TimedStream:
    headers = {'Content-Type': 'text/event-stream'}

    def __init__(self, clock, events):
        self.clock = clock
        self.lines = []
        self.reads = 0
        for at, value in events:
            self.lines.extend((at, line) for line in frame(value).splitlines(keepends=True))

    def readline(self, limit):
        self.reads += 1
        if not self.lines:
            raise AssertionError('natural STOP must not wait for EOF or an idle tail')
        at, line = self.lines.pop(0)
        self.clock.value = at
        return line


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


class ChatLatencyContracts(unittest.TestCase):
    def test_count_only_times_distinguish_visible_content_and_stop_without_eof(self):
        clock = Clock()
        diagnostic = transport._ResponseDiagnostics(started=0.0, clock=clock)
        clock.value = 1.0
        diagnostic.timing('headers')
        private = 'SYNTHETIC_HIDDEN_CONTENT_MUST_NOT_PERSIST'
        stream = TimedStream(clock, [(2.0, chunk(role='assistant', reasoning_content=private)),
            (7.0, chunk(content='')), (9.0, chunk('{"value":1}')), (10.0, chunk(finish='stop'))])
        result, usage = parse_chat_stream(stream, diagnostics=diagnostic, check=lambda: None,
            read_response=transport._read_response, max_response_bytes=transport.MAX_RESPONSE_BYTES)
        self.assertEqual(({'value': 1}, {}), (result, usage))
        meta = diagnostic.snapshot()
        self.assertEqual(1.0, meta['responseHeadersSeconds'])
        self.assertEqual(2.0, meta['firstResponseByteSeconds'])
        self.assertEqual(2.0, meta['firstDataSeconds'])
        self.assertEqual(9.0, meta['firstVisibleContentSeconds'])
        self.assertEqual(10.0, meta['naturalFinishSeconds'])
        self.assertEqual(5.0, meta['maxDataGapSeconds'])
        times = [meta[key] for key in ('responseHeadersSeconds', 'firstResponseByteSeconds',
            'firstDataSeconds', 'firstVisibleContentSeconds', 'naturalFinishSeconds')]
        self.assertEqual(sorted(times), times)
        self.assertEqual(8, stream.reads)
        self.assertFalse(meta['streamEOFObserved'])
        self.assertTrue(meta['completedResponseParsed'])
        self.assertNotIn(private, json.dumps(meta))

    def test_noncontent_events_never_set_first_visible_or_finish(self):
        clock = Clock()
        diagnostic = transport._ResponseDiagnostics(started=0.0, clock=clock)
        body = frame(chunk(role='assistant', reasoning_content='SYNTHETIC_PRIVATE'))
        body += frame(chunk(content=''))
        stream = io.BytesIO(body)
        stream.headers = {'Content-Type': 'text/event-stream'}
        clock.value = 2.0
        with self.assertRaises(RunnerError):
            parse_chat_stream(stream, diagnostics=diagnostic, check=lambda: None,
                read_response=transport._read_response, max_response_bytes=transport.MAX_RESPONSE_BYTES)
        meta = diagnostic.snapshot()
        self.assertEqual(2.0, meta['firstResponseByteSeconds'])
        self.assertEqual(2.0, meta['firstDataSeconds'])
        self.assertIsNone(meta['firstVisibleContentSeconds'])
        self.assertIsNone(meta['naturalFinishSeconds'])
        self.assertEqual(0, meta['chatContentDeltaCount'])
        self.assertFalse(meta['completedResponseParsed'])
        self.assertNotIn('SYNTHETIC_PRIVATE', json.dumps(meta))

    def test_untimed_historical_diagnostics_keep_original_field_contract(self):
        diagnostic = transport._ResponseDiagnostics()
        before = diagnostic.snapshot()
        for milestone in ('headers', 'bytes', 'data', 'visible_content', 'natural_finish'):
            diagnostic.timing(milestone)
        self.assertEqual(before, diagnostic.snapshot())
        self.assertNotIn('firstVisibleContentSeconds', before)
        with self.assertRaises(ValueError):
            diagnostic.timing('provider-controlled-field')

    def test_actual_owned_chat_session_persists_monotonic_timings_without_payload_change(self):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                requests.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                raw = frame(chunk(role='assistant', reasoning_content='SYNTHETIC_PRIVATE'))
                raw += frame(chunk('{"value":1}', 'stop'))
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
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
                token.write_text('synthetic-token')
                context = Context(root)
                schema = {'type': 'object', 'properties': {'value': {'type': 'integer'}},
                    'required': ['value'], 'additionalProperties': False}
                with patch.dict(os.environ, CODEX_GATEWAY_URL=f'http://127.0.0.1:{server.server_port}',
                                GATEWAY_AUTH_TOKEN_FILE=str(token)):
                    client = transport.DirectReviewClient(context, stage_deadline=time.monotonic() + 10,
                        protocol='chat-completions')
                    self.assertEqual({'value': 1}, client.ask('synthetic source', output_schema=schema, session='latency'))
                    self.assertTrue(client.close())
                saved = context.session('latency')
                meta = saved['responseDiagnostics']
                times = [meta[key] for key in ('responseHeadersSeconds', 'firstResponseByteSeconds',
                    'firstDataSeconds', 'firstVisibleContentSeconds', 'naturalFinishSeconds')]
                self.assertTrue(all(type(value) is float and value >= 0 for value in times))
                self.assertEqual(sorted(times), times)
                self.assertLessEqual(times[-1], saved['durationSeconds'] + .001)
                self.assertEqual(meta, saved['turnMetrics'][0]['responseDiagnostics'])
                self.assertTrue(saved['quiescent'])
                self.assertEqual(1, saved['httpRequests'])
                self.assertEqual(1, context.calls)
                self.assertEqual(hashlib.sha256(json.dumps({
                    'model': 'gpt-6.1-sol', 'reasoning_effort': 'max',
                    'messages': [{'role': 'user', 'content': 'synthetic source'}], 'n': 1,
                    'response_format': {'type': 'json_schema', 'json_schema': {
                        'name': 'independent_original_review', 'strict': True, 'schema': schema}},
                    'stream': True, 'stream_options': {'include_usage': True}, 'store': False},
                    ensure_ascii=False, separators=(',', ':')).encode()).hexdigest(), saved['requestBodySHA256'])
                raw_response = frame(chunk(role='assistant', reasoning_content='SYNTHETIC_PRIVATE'))
                raw_response += frame(chunk('{"value":1}', 'stop'))
                self.assertEqual(hashlib.sha256(raw_response).hexdigest(), meta['responseSHA256'])
                self.assertEqual('sse-through-chat-stop-event', meta['responseSHA256Scope'])
                self.assertNotIn('SYNTHETIC_PRIVATE', json.dumps(meta))
                self.assertEqual([{'model': 'gpt-6.1-sol', 'reasoning_effort': 'max',
                    'messages': [{'role': 'user', 'content': 'synthetic source'}], 'n': 1,
                    'response_format': {'type': 'json_schema', 'json_schema': {
                        'name': 'independent_original_review', 'strict': True, 'schema': schema}},
                    'stream': True, 'stream_options': {'include_usage': True}, 'store': False}], requests)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)


if __name__ == '__main__':
    unittest.main()
