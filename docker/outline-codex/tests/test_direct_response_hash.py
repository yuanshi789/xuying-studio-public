"""Response receipts hash real HTTP bytes, never a reconstructed result object."""
import hashlib
import http.client
import io
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import direct_review_transport as transport
from run_store import RunnerError


def completed(value):
    return {'status': 'completed', 'error': None, 'incomplete_details': None,
        'output': [{'type': 'message', 'role': 'assistant', 'status': 'completed',
            'phase': 'final_answer', 'content': [{'type': 'output_text', 'text': json.dumps(value)}]}]}


def stream(raw, content_type):
    result = io.BytesIO(raw)
    result.headers = {'Content-Type': content_type}
    return result


class DirectResponseHashTests(unittest.TestCase):
    def test_json_hash_preserves_raw_whitespace_and_wire_order(self):
        raw = json.dumps(completed({'value': 1}), indent=3).encode() + b'\n'
        diagnostic = transport._ResponseDiagnostics()
        self.assertEqual(({'value': 1}, {}), transport._parse_response(
            stream(raw, 'application/json'), diagnostics=diagnostic))
        meta = diagnostic.snapshot()
        self.assertEqual(len(raw), meta['bytesRead'])
        self.assertEqual(hashlib.sha256(raw).hexdigest(), meta['responseSHA256'])
        self.assertEqual('json-body', meta['responseSHA256Scope'])
        self.assertNotEqual(hashlib.sha256(b'{"value":1}').hexdigest(), meta['responseSHA256'])

    def test_sse_hash_contains_raw_delimiters_and_stops_at_valid_terminal(self):
        prefix = b': keepalive\r\n\r\n'
        prefix += b'data: ' + json.dumps({'type': 'response.completed',
            'response': completed({'value': 1})}).encode() + b'\r\n\r\n'
        tail = b'data: [DONE]\r\n\r\nPRIVATE-UNREAD-TAIL'
        body = stream(prefix + tail, 'text/event-stream')
        diagnostic = transport._ResponseDiagnostics()
        self.assertEqual(({'value': 1}, {}), transport._parse_response(body, diagnostics=diagnostic))
        meta = diagnostic.snapshot()
        self.assertEqual(hashlib.sha256(prefix).hexdigest(), meta['responseSHA256'])
        self.assertEqual(len(prefix), meta['bytesRead'])
        self.assertEqual(tail, body.read())
        self.assertEqual('sse-through-completed-event', meta['responseSHA256Scope'])
        self.assertFalse(meta['streamEOFObserved'])
        self.assertNotIn('PRIVATE-', json.dumps(meta))

    def test_failed_partial_body_keeps_only_observed_prefix_hash(self):
        class Broken:
            def read(self, limit):
                raise http.client.IncompleteRead(b'PRIVATE-PARTIAL-BYTES', 40)
        diagnostic = transport._ResponseDiagnostics()
        with self.assertRaises(RunnerError):
            transport._read_response(Broken(), diagnostic)
        meta = diagnostic.snapshot()
        self.assertEqual(hashlib.sha256(b'PRIVATE-PARTIAL-BYTES').hexdigest(), meta['responseSHA256'])
        self.assertEqual('read-http-body-prefix', meta['responseSHA256Scope'])
        self.assertFalse(meta['completedResponseParsed'])
        self.assertNotIn('PRIVATE-', json.dumps(meta))


if __name__ == '__main__':
    unittest.main()
