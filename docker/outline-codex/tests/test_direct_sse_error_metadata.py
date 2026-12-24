"""Responses SSE failures expose only closed provider labels, never results."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import direct_review_transport as transport
from run_store import RunnerError

PRIVATE = 'SYNTHETIC_TOKEN_URL_REQUEST_BODY_DO_NOT_PERSIST'
KINDS = {'error': 'upstream_error', 'response.failed': 'upstream_failed',
         'response.incomplete': 'upstream_incomplete'}


def frame(value):
    return b'data: ' + json.dumps(value).encode() + b'\n\n'


def completed():
    return {'type': 'response.completed', 'response': {'status': 'completed', 'error': None,
        'incomplete_details': None, 'output': [{'type': 'message', 'role': 'assistant',
            'status': 'completed', 'phase': 'final_answer',
            'content': [{'type': 'output_text', 'text': '{"value":1}'}]}]}}


def envelope(kind, source):
    if kind == 'error':
        return {'type': kind, 'error': source, 'providerDynamicField': PRIVATE}
    return {'type': kind, 'response': {'status': kind.split('.')[1], 'error': source,
        'output': completed()['response']['output'], 'providerDynamicField': PRIVATE}}


class SseErrorMetadataTests(unittest.TestCase):
    def reject(self, value, *, prefix=b''):
        raw = prefix + frame(value)
        later_completion = frame(completed())
        response = io.BytesIO(raw + later_completion)
        response.headers = {'Content-Type': 'text/event-stream'}
        diagnostics = transport._ResponseDiagnostics(started=0., clock=lambda: 1.)
        before = set(diagnostics.snapshot())
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output), self.assertRaises(RunnerError) as failure:
            transport._parse_response(response, diagnostics=diagnostics)
        self.assertEqual('', output.getvalue())
        self.assertEqual('MODEL_ERROR', failure.exception.code)
        self.assertNotIn(PRIVATE, str(failure.exception))
        meta = diagnostics.snapshot()
        self.assertNotIn(PRIVATE, json.dumps(meta))
        self.assertFalse(meta['completedResponseParsed'])
        self.assertEqual(0, meta['completedEvents'])
        self.assertIsNone(meta['naturalFinishSeconds'])
        self.assertEqual(later_completion, response.read())
        self.assertEqual({'providerErrorCategory', 'providerErrorCode'}, set(meta) - before)
        # The existing raw HTTP-byte receipt remains unchanged. There is no
        # new hash of a parsed error, private message or reconstructed body.
        self.assertEqual(hashlib.sha256(raw).hexdigest(), meta['responseSHA256'])
        saved = {'status': 'failed', 'errorCode': 'MODEL_ERROR', 'httpRequests': 1,
            'result': None, 'quiescent': True, 'responseDiagnostics': meta,
            'transport': 'responses-direct'}
        self.assertFalse(transport.transport_failure(failure.exception, saved)['retryableTransport'])
        self.assertFalse(transport.overloaded_transport_failure(failure.exception, saved)['retryableTransport'])
        return meta

    def test_all_three_error_envelopes_classify_nested_error_with_fixed_labels(self):
        for kind, classification in KINDS.items():
            with self.subTest(kind=kind):
                meta = self.reject(envelope(kind, {'code': 'overloaded_error', 'message': PRIVATE,
                    'privateUrl': PRIVATE, 'request': {'authorization': PRIVATE}}))
                self.assertEqual(classification, meta['failureClassification'])
                self.assertEqual('overloaded', meta['providerErrorCategory'])
                self.assertEqual('overloaded_error', meta['providerErrorCode'])
                self.assertIsNone(meta['firstVisibleContentSeconds'])

    def test_standard_root_error_event_uses_code_and_never_echoes_provider_fields(self):
        meta = self.reject({'type': 'error', 'code': 'no_available_channel',
            'message': PRIVATE, 'param': PRIVATE, 'event_id': PRIVATE})
        self.assertEqual('no_available_channel', meta['providerErrorCategory'])
        self.assertEqual('no_available_channel', meta['providerErrorCode'])

    def test_error_type_and_message_are_classified_only_to_closed_values(self):
        examples = [({'type': 'invalid_request_error', 'code': None,
            'message': 'Invalid schema ' + PRIVATE}, 'invalid_request'),
            ({'code': PRIVATE, 'type': PRIVATE, 'message': 'No available channel ' + PRIVATE}, 'no_available_channel')]
        for source, expected in examples:
            for kind in KINDS:
                with self.subTest(kind=kind, category=expected):
                    meta = self.reject(envelope(kind, source))
                    self.assertEqual(expected, meta['providerErrorCategory'])
                    self.assertEqual('other', meta['providerErrorCode'])

    def test_missing_malformed_and_dynamic_errors_remain_unknown_and_fail(self):
        for source in (None, [], 1, {'code': [PRIVATE], 'message': {'private': PRIVATE}},
                       {'code': PRIVATE, 'type': PRIVATE, 'message': PRIVATE},
                       {'code': 'x' * 81, 'message': PRIVATE}):
            for kind in KINDS:
                with self.subTest(kind=kind, source_type=type(source).__name__):
                    meta = self.reject(envelope(kind, source))
                    self.assertEqual('unknown', meta['providerErrorCategory'])
                    self.assertEqual('other', meta['providerErrorCode'])
        # incomplete_details is not itself an error object or proof of cause.
        meta = self.reject({'type': 'response.incomplete', 'response': {
            'error': None, 'incomplete_details': {'reason': PRIVATE}}})
        self.assertEqual('unknown', meta['providerErrorCategory'])

    def test_partial_visible_json_then_error_never_becomes_completed(self):
        prefix = frame({'type': 'response.output_text.delta', 'delta': '{"value":1}'})
        meta = self.reject(envelope('response.failed', {'code': 'server_error', 'message': PRIVATE}), prefix=prefix)
        self.assertEqual(1., meta['firstVisibleContentSeconds'])
        self.assertEqual('provider_internal', meta['providerErrorCategory'])

    def test_error_event_cannot_smuggle_a_completed_response(self):
        value = envelope('response.incomplete', {'code': 'timeout', 'message': PRIVATE})
        value['response']['status'] = 'completed'
        meta = self.reject(value)
        self.assertEqual('provider_timeout', meta['providerErrorCategory'])

    def test_refusal_and_invalid_completed_contract_still_fail_without_error_reclassification(self):
        values = []
        refused = completed()
        refused['response']['output'][0]['content'] = [{'type': 'refusal', 'refusal': PRIVATE}]
        values.append(refused)
        invalid = completed()
        invalid['response']['error'] = {'code': 'overloaded_error', 'message': PRIVATE}
        values.append(invalid)
        for value in values:
            with self.subTest(kind=value['response']['output'][0]['content'][0]['type']):
                response = io.BytesIO(frame(value))
                response.headers = {'Content-Type': 'text/event-stream'}
                diagnostics = transport._ResponseDiagnostics()
                with self.assertRaises(RunnerError):
                    transport._parse_response(response, diagnostics=diagnostics)
                meta = diagnostics.snapshot()
                self.assertFalse(meta['completedResponseParsed'])
                self.assertEqual('invalid_completed_response', meta['failureClassification'])
                self.assertNotIn('providerErrorCategory', meta)
                self.assertNotIn(PRIVATE, json.dumps(meta))

    def test_response_budget_rejects_error_before_classifying_or_adopting_output(self):
        response = io.BytesIO(frame(envelope('error', {'code': 'server_error', 'message': PRIVATE})))
        response.headers = {'Content-Type': 'text/event-stream'}
        diagnostics = transport._ResponseDiagnostics()
        with patch.object(transport, 'MAX_RESPONSE_BYTES', 10), self.assertRaises(RunnerError):
            transport._parse_response(response, diagnostics=diagnostics)
        meta = diagnostics.snapshot()
        self.assertEqual('response_budget_exceeded', meta['failureClassification'])
        self.assertFalse(meta['completedResponseParsed'])
        self.assertNotIn('providerErrorCategory', meta)


if __name__ == '__main__':
    unittest.main()
