"""Live Responses counters are bounded, private and never a success signal."""
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import math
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
from run_store import RunCancelled, RunnerError
import test_direct_strict_schema_transport as fixture

PRIVATE = 'SYNTHETIC_REASONING_OR_OUTPUT_MUST_NOT_ENTER_DIAGNOSTICS'


def frame(value):
    return b'data: ' + json.dumps(value).encode() + b'\n\n'


def completed():
    return {'type': 'response.completed', 'response': {'status': 'completed', 'error': None,
        'incomplete_details': None, 'output': [{'type': 'message', 'role': 'assistant',
            'status': 'completed', 'phase': 'final_answer',
            'content': [{'type': 'output_text', 'text': '{"value":1}'}]}]}}


class Clock:
    value = 0.0

    def __call__(self):
        return self.value


class TimedStream:
    headers = {'Content-Type': 'text/event-stream'}

    def __init__(self, clock, events):
        self.clock, self.lines = clock, []
        for at, value in events:
            self.lines.extend((at, line) for line in frame(value).splitlines(keepends=True))

    def readline(self, limit):
        if not self.lines:
            return b''
        at, line = self.lines.pop(0)
        self.clock.value = at
        return line


class RecordingContext(fixture.Context):
    def __init__(self, root):
        super().__init__(root)
        self.updates, self.samples_ready = [], threading.Event()

    def save_session(self, name, value):
        super().save_session(name, value)
        with self.lock:
            self.updates.append(deepcopy(value))
            if len(self.live_updates()) >= 3:
                self.samples_ready.set()

    def live_updates(self):
        with self.lock:
            return [row for row in self.updates
                if set(row) == {'responseDiagnostics', 'responseDiagnosticsObservedSeconds'}]


class LiveDiagnosticsTests(unittest.TestCase):
    def test_only_explicit_nonempty_output_text_delta_is_visible(self):
        clock = Clock()
        diagnostics = transport._ResponseDiagnostics(started=0.0, clock=clock)
        clock.value = 1.0
        diagnostics.timing('headers')
        stream = TimedStream(clock, [
            (2.0, {'type': 'response.created'}),
            (3.0, {'type': 'response.reasoning_text.delta', 'delta': PRIVATE}),
            (4.0, {'type': 'response.output_text.delta', 'delta': ''}),
            (5.0, {'type': 'response.output_text.delta', 'delta': PRIVATE}),
            (7.0, completed())])
        self.assertEqual(({'value': 1}, {}), transport._parse_response(stream, diagnostics=diagnostics))
        meta = diagnostics.snapshot()
        self.assertEqual([1., 2., 2., 5., 7.], [meta[key] for key in ('responseHeadersSeconds',
            'firstResponseByteSeconds', 'firstDataSeconds', 'firstVisibleContentSeconds', 'naturalFinishSeconds')])
        self.assertEqual(2., meta['maxDataGapSeconds'])
        self.assertNotIn(PRIVATE, json.dumps(meta))
        self.assertFalse(meta['streamEOFObserved'])

    def test_visible_delta_without_completed_response_is_still_failed(self):
        clock = Clock()
        diagnostics = transport._ResponseDiagnostics(started=0., clock=clock)
        stream = TimedStream(clock, [(2., {'type': 'response.output_text.delta', 'delta': '{"value":1}'})])
        with self.assertRaises(RunnerError):
            transport._parse_response(stream, diagnostics=diagnostics)
        meta = diagnostics.snapshot()
        self.assertEqual(2., meta['firstVisibleContentSeconds'])
        self.assertFalse(meta['completedResponseParsed'])
        self.assertEqual(0, meta['completedEvents'])
        self.assertIsNone(meta['naturalFinishSeconds'])

    def test_json_completion_has_finish_time_but_does_not_invent_delta_time(self):
        clock = Clock()
        clock.value = 4.
        diagnostics = transport._ResponseDiagnostics(started=0., clock=clock)
        response = io.BytesIO(json.dumps(completed()['response']).encode())
        response.headers = {'Content-Type': 'application/json'}
        self.assertEqual(({'value': 1}, {}), transport._parse_response(response, diagnostics=diagnostics))
        meta = diagnostics.snapshot()
        self.assertEqual(4., meta['naturalFinishSeconds'])
        self.assertIsNone(meta['firstVisibleContentSeconds'])

    def run_owned_scenario(self, outcome):
        release, headers_sent = threading.Event(), threading.Event()
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                requests.append(self.rfile.read(int(self.headers['Content-Length'])))
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.end_headers()
                self.wfile.write(b': ping\n\n' + frame({'type': 'response.reasoning_text.delta', 'delta': PRIVATE}))
                self.wfile.flush()
                headers_sent.set()
                release.wait(5)
                if outcome == 'completed':
                    self.wfile.write(frame({'type': 'response.output_text.delta', 'delta': '{"value":1}'}))
                    self.wfile.write(frame(completed()))
                    self.wfile.flush()

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                token = root / 'token'
                token.write_text('synthetic-token')
                context, answers, failures = RecordingContext(root), [], []
                interval = .03
                with patch.dict(os.environ, CODEX_GATEWAY_URL=f'http://127.0.0.1:{server.server_port}',
                        GATEWAY_AUTH_TOKEN_FILE=str(token)), patch.object(
                        transport, 'DIAGNOSTICS_SNAPSHOT_INTERVAL_SECONDS', interval):
                    client = transport.DirectReviewClient(context, stage_deadline=time.monotonic() + 5)

                    def ask():
                        try:
                            answers.append(client.ask('synthetic source', session='live', output_schema={
                                'type': 'object', 'properties': {'value': {'type': 'integer'}},
                                'required': ['value'], 'additionalProperties': False}))
                        except Exception as error:
                            failures.append(error)

                    caller = threading.Thread(target=ask)
                    caller.start()
                    self.assertTrue(headers_sent.wait(2))
                    self.assertTrue(context.samples_ready.wait(2))
                    running = context.session('live')
                    self.assertEqual('running', running['status'])
                    self.assertIsNone(running['result'])
                    self.assertGreater(running['responseDiagnostics']['bytesRead'], 0)
                    self.assertIsNotNone(running['responseDiagnostics']['firstResponseByteSeconds'])
                    self.assertIsNotNone(running['responseDiagnostics']['firstDataSeconds'])
                    self.assertIsNone(running['responseDiagnostics']['firstVisibleContentSeconds'])
                    self.assertFalse(running['responseDiagnostics']['completedResponseParsed'])
                    if outcome == 'cancelled':
                        self.assertTrue(client.cancel())
                    release.set()
                    caller.join(2)
                    self.assertFalse(caller.is_alive())
                    self.assertTrue(client.close())
                    saved, live = context.session('live'), context.live_updates()
                    self.assertEqual(outcome, saved['status'])
                    self.assertTrue(saved['quiescent'])
                    self.assertEqual(1, context.calls)
                    self.assertEqual(1, len(requests))
                    self.assertGreaterEqual(len(live), 3)
                    self.assertLessEqual(len(live), math.ceil(saved['durationSeconds'] / interval) + 1)
                    times = [row['responseDiagnosticsObservedSeconds'] for row in live]
                    self.assertTrue(all(later - earlier >= interval - .001 for earlier, later in zip(times, times[1:])))
                    self.assertNotIn(PRIVATE, json.dumps(context.updates))
                    self.assertEqual(saved['responseDiagnostics'], saved['turnMetrics'][0]['responseDiagnostics'])
                    if outcome == 'completed':
                        self.assertEqual([{'value': 1}], answers)
                        self.assertEqual([], failures)
                        self.assertIsNotNone(saved['responseDiagnostics']['firstVisibleContentSeconds'])
                        self.assertIsNotNone(saved['responseDiagnostics']['naturalFinishSeconds'])
                    else:
                        self.assertEqual([], answers)
                        self.assertEqual(1, len(failures))
                        self.assertIsInstance(failures[0], RunCancelled if outcome == 'cancelled' else RunnerError)
                        self.assertIsNone(saved['result'])
                        self.assertFalse(saved['responseDiagnostics']['completedResponseParsed'])
                        self.assertIsNone(saved['responseDiagnostics']['naturalFinishSeconds'])
        finally:
            release.set()
            server.shutdown()
            server.server_close()
            thread.join(2)

    def test_owned_response_publishes_bounded_live_counters_and_only_then_completes(self):
        self.run_owned_scenario('completed')

    def test_owned_response_failure_remains_failed_after_live_snapshots(self):
        self.run_owned_scenario('failed')

    def test_owned_response_cancel_quiesces_after_live_snapshots(self):
        self.run_owned_scenario('cancelled')


if __name__ == '__main__':
    unittest.main()
