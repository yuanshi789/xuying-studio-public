"""Synthetic in-memory native responses and owned cancellation; no provider/model."""
from copy import deepcopy
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import sys
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import native_gemini_video_transport as transport
from run_store import RunnerError, RunCancelled
import native_video_evidence as evidence
import native_cast_index as cast
import source_risk_checks as risk
import source_field_repair as repair
import timed_native_evidence as timed
import effective_execution_config as config
import original_native_one_pass_workflow as flow
from native_mp4_test_support import call_receipt
from test_effective_execution_config import current_request, gemini_payload
from test_source_field_repair import _facts
import test_source_risk_checks as risk_fixture

SCHEMA = {'type': 'object', 'properties': {'value': {'type': 'string'}},
          'required': ['value'], 'additionalProperties': False}
PRIVATE = 'private-hidden-input-must-not-enter-metadata'


def native(text='{"value":"observed"}', **candidate_updates):
    candidate = {'finishReason': 'STOP', 'content': {'role': 'model', 'parts': [
        {'thought': True, 'text': PRIVATE}, {'text': text}]}}
    candidate.update(candidate_updates)
    return {'candidates': [candidate], 'usageMetadata': {'promptTokenCount': 12,
        'candidatesTokenCount': 3, 'totalTokenCount': 15, 'opaque': PRIVATE}}


class Context:
    execution_id = 'synthetic-native-execution'
    client_scope = 'synthetic-native-stage'
    request = {**current_request(), 'input': {'expectedEpisodes': [1], 'template': {}, 'videos': []}}
    def __init__(self):
        self.sessions = {};self.calls = 0
    def require_active(self):
        pass
    def session(self, name):
        return deepcopy(self.sessions.get(name, {}))
    def save_session(self, name, update):
        self.sessions.setdefault(name, {}).update(deepcopy(update))
    def reserve_model_call(self):
        self.calls += 1


class Response:
    status = 200
    headers = {'Content-Type': 'application/json; charset=UTF-8', config.HEADER:
        config.gateway_configuration_header(config.gateway_configuration(base_url=config.PROVIDER_ORIGIN,
            endpoint='v1beta/models/gemini-3.1-pro-low:generateContent', payload=gemini_payload(), route='direct_https'))}
    def __init__(self, value, block=None):
        self.raw = json.dumps(value).encode();self.block = block
    def __enter__(self):
        return self
    def __exit__(self, *args):
        pass
    def read(self, limit):
        if self.block:
            self.block.wait(10)
        return self.raw[:limit]


class FakeSocket:
    def __init__(self, release):
        self.release = release
    def shutdown(self, mode):
        self.release.set()
    def close(self):
        self.release.set()


class NativeVideoContracts(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.token = self.root / 'token'
        self.token.write_text('synthetic-internal-token')
        self.raw = b'\x00\x00\x00\x18ftypisom' + b'original-synthetic-video-and-audio'
        self.video = self.root / 'original.mp4';self.video.write_bytes(self.raw)
        self.binding = {'path': str(self.video), 'sha256': hashlib.sha256(self.raw).hexdigest(),
            'sizeBytes': len(self.raw), 'episode': 1, 'durationSeconds': 21.5}
        self.env = patch.dict(os.environ, {'CODEX_GATEWAY_URL': 'http://10.252.0.1:8094',
            'GATEWAY_AUTH_TOKEN_FILE': str(self.token)})
        self.env.start()
    def tearDown(self):
        self.env.stop();self.temp.cleanup()

    def test_full_mp4_native_wire_and_receipt_preserve_source_with_no_frames(self):
        context = Context()
        client = transport.NativeGeminiVideoClient(context, stage_deadline=time.monotonic()+30)
        sent = []
        class Opener:
            def open(self, request, timeout):
                sent.append(request);client._record_body_sent()
                return Response(native())
        with patch.object(transport.urllib.request, 'build_opener', return_value=Opener()):
            result = client.ask('Read the entire original MP4.', video=self.binding, output_schema=SCHEMA)
        self.assertEqual(result, {'value': 'observed'})
        self.assertEqual(context.calls, 1);self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0].full_url, 'http://10.252.0.1:8094/native_video/v1beta/models/gemini-3.1-pro-low:generateContent')
        payload = json.loads(sent[0].data)
        import base64
        self.assertEqual(base64.b64decode(payload['contents'][0]['parts'][0]['inlineData']['data']), self.raw)
        self.assertEqual(payload['contents'][0]['parts'][0]['inlineData']['mimeType'], 'video/mp4')
        self.assertNotIn('thinkingConfig', payload['generationConfig'])
        self.assertNotIn('tools', payload)
        self.assertEqual(payload['generationConfig']['responseSchema']['type'], 'OBJECT')
        saved = context.session('native-video')
        self.assertEqual(saved['inputImages'], 0);self.assertEqual(saved['localFramesExtracted'], 0)
        self.assertTrue(saved['quiescent']);self.assertTrue(client.is_quiescent())
        receipt = saved['nativeVideoReceipt']
        self.assertEqual(receipt['videoSHA256'], self.binding['sha256'])
        self.assertEqual(receipt['resultSHA256'], transport.digest(result))
        self.assertEqual(receipt['schemaSHA256'], transport.digest(SCHEMA))
        self.assertEqual(receipt['candidateCount'], 1);self.assertEqual(receipt['finishReason'], 'STOP')
        self.assertEqual(receipt['effort'], 'provider_default')
        self.assertNotIn(PRIVATE, json.dumps(saved));self.assertNotIn('synthetic-internal-token', json.dumps(saved))
        self.assertEqual(self.video.read_bytes(), self.raw)
        self.assertEqual(evidence.validate_call(receipt, self.binding), receipt)
        self.assertEqual(receipt['responseSHA256'], hashlib.sha256(Response(native()).raw).hexdigest())
        self.assertTrue(receipt['audioTrackIncluded'])
        self.assertFalse(receipt['derivedMediaIncluded'])
        self.assertFalse(receipt['providerWindowVerified'])
        self.assertEqual(receipt['windowSelection'], 'prompt_only')

    def test_incomplete_wrapped_multiple_json_and_schema_invalid_responses_are_never_salvaged(self):
        bad = [native(finishReason='MAX_TOKENS'), native('```json\n{"value":"x"}\n```'),
            native('{"value":"x"}{"value":"y"}'), native('[]'), native('{"value":1}'),
            native('{"value":"x","extra":true}'), {'candidates': []},
            {'candidates': [native()['candidates'][0], native()['candidates'][0]]},
            native(content={'role':'model','parts':[{'thought':True,'text':PRIVATE}]}),
            native(content={'role':'model','parts':[{'functionCall': {'name': PRIVATE}}]})]
        for value in bad:
            with self.subTest(variant=len(json.dumps(value))):
                with self.assertRaises(RunnerError) as caught:
                    transport.completed_native_response(value, SCHEMA)
                self.assertIn(caught.exception.code, {'MODEL_ERROR','INVALID_RESULT'})
                self.assertNotIn(PRIVATE, str(caught.exception))
        context = Context()
        client = transport.NativeGeminiVideoClient(context, stage_deadline=time.monotonic()+30)
        class Opener:
            def open(self, request, timeout):
                return Response(native())
        with patch.object(transport.urllib.request, 'build_opener', return_value=Opener()):
            with self.assertRaises(RunnerError):
                client.ask('read', video=self.binding, output_schema=SCHEMA,
                    validate=lambda result, receipt: (_ for _ in ()).throw(ValueError(PRIVATE)))
        self.assertEqual(context.session('native-video')['status'], 'failed')
        self.assertTrue(context.session('native-video')['quiescent'])
        self.assertIsNone(client.last_call_receipt)
        self.assertNotIn(PRIVATE, json.dumps(context.sessions))

    def test_deadline_source_mismatch_budget_and_owned_cancel_block_further_posts(self):
        context = Context()
        expired = transport.NativeGeminiVideoClient(context, stage_deadline=time.monotonic()-1)
        with self.assertRaises(RunnerError):
            expired.ask('read', video=self.binding, output_schema=SCHEMA)
        self.assertEqual(context.calls, 0)
        wrong = dict(self.binding, sha256='0'*64)
        client = transport.NativeGeminiVideoClient(context, stage_deadline=time.monotonic()+30)
        with self.assertRaises(RunnerError):
            client.ask('read', video=wrong, output_schema=SCHEMA)
        self.assertEqual(context.calls, 0)
        release, entered = threading.Event(), threading.Event()
        errors = []
        class Opener:
            def open(self, request, timeout):
                client._own_socket(FakeSocket(release));entered.set()
                return Response(native(), block=release)
        def ask():
            try:
                client.ask('read', video=self.binding, output_schema=SCHEMA)
            except BaseException as error:
                errors.append(error)
        with patch.object(transport.urllib.request, 'build_opener', return_value=Opener()):
            worker = threading.Thread(target=ask)
            worker.start();self.assertTrue(entered.wait(2))
            self.assertTrue(client.cancel());worker.join(2)
        self.assertFalse(worker.is_alive());self.assertTrue(client.is_quiescent())
        self.assertEqual(context.calls, 1)
        self.assertTrue(errors and isinstance(errors[0], RunCancelled))
        self.assertEqual(context.session('native-video')['status'], 'cancelled')
        self.assertTrue(context.session('native-video')['quiescent'])
        with self.assertRaises(RunCancelled):
            client.ask('retry forbidden', video=self.binding, output_schema=SCHEMA)
        self.assertEqual(context.calls, 1)
        budget = transport.NativeGeminiVideoClient(Context(), stage_deadline=time.monotonic()+30, max_calls=1)
        budget.calls_started = 1
        with self.assertRaises(RunnerError) as caught:
            budget.ask('read', video=self.binding, output_schema=SCHEMA)
        self.assertEqual(caught.exception.code, 'MODEL_BUDGET_EXCEEDED')




class CurrentSourceSchemaContracts(unittest.TestCase):
    def setUp(self):
        self.fixture = risk_fixture.SourceRiskChecksTests("runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.video, self.raw = self.fixture.video, self.fixture.raw

    def test_actual_cast_source_risk_and_supplement_schemas_translate(self):
        source = risk.with_risk_schema(timed.schema(self.video), self.video)
        facts, _ = risk.split_raw(self.raw)
        contract = repair.prepare(facts, self.video, {"anchors": []})
        risks = self.fixture.prepared()["contract"]
        supplement = repair.patch_schema(contract, self.video)
        supplement["properties"]["riskAnswers"] = risk.answers_schema(risks)
        supplement["required"].append("riskAnswers")
        for schema in (cast.schema(self.video), source, supplement):
            translated = transport.native_schema(schema)
            self.assertEqual(translated["type"], "OBJECT")
        request = transport.native_schema(source)["properties"]["evidenceRequests"]["items"]
        self.assertEqual(request["type"], "OBJECT")
        self.assertEqual(len(request["anyOf"]), 4)
        self.assertEqual(set(request["properties"]), set(timed.request_schema(self.video)["properties"]))
        event = next(row for row in request["anyOf"] if row["properties"]["targetKind"]["enum"] == ["event"])
        self.assertEqual(event["properties"]["field"]["enum"], ["speaker", "cause"])

    def test_complete_native_response_rejects_invalid_scene_speaker_combination(self):
        raw = deepcopy(self.raw)
        schema = risk.with_risk_schema(timed.schema(self.video), self.video)
        raw["evidenceRequests"] = [{"id": "request06", "targetKind": "scene", "targetId": "s1",
            "field": "speaker", "reason": "source attribution unknown", "start": 1.0, "end": 2.0}]
        with self.assertRaises(RunnerError) as caught:
            transport.completed_native_response(native(json.dumps(raw)), schema)
        self.assertEqual(caught.exception.code, 'INVALID_RESULT')
        raw["evidenceRequests"][0].update(targetKind="event", targetId="e1")
        parsed, _, _ = transport.completed_native_response(native(json.dumps(raw)), schema)
        self.assertEqual(parsed, raw)

    def test_optional_native_fields_stay_optional_without_gpt_null_sentinels(self):
        schema = timed.schema(self.video)
        local = schema["properties"]["persons"]["items"]["properties"]["referenceMatch"]
        native_schema = transport.native_schema(local)
        self.assertNotIn("nameRelation", native_schema["required"])
        self.assertNotIn("anyOf", native_schema["properties"]["nameRelation"])
        self.assertNotIn("NULL", json.dumps(native_schema))


class CurrentCompleteRiskTransport(NativeVideoContracts):
    def test_risk_focus_keeps_entire_original_mp4_and_binds_actual_observations(self):
        fixture = risk_fixture.SourceRiskChecksTests("runTest")
        fixture.setUp(); self.addCleanup(fixture.doCleanups)
        raw = {"riskAnswers": fixture.answer()}
        contract = fixture.prepared()["contract"]
        schema = evidence.v.obj({"riskAnswers": risk.answers_schema(contract)})
        context, requests = Context(), []
        client = transport.NativeGeminiVideoClient(context, stage_deadline=time.monotonic()+30)
        class Opener:
            def open(self, request, timeout):
                requests.append(request)
                return Response(native(json.dumps(raw)))
        with patch.object(transport.urllib.request, 'build_opener', return_value=Opener()):
            result = client.ask('review risk', video=self.binding, output_schema=schema,
                authorized_windows=[{'start': 1.0, 'end': 4.0}],
                sampling_focus_windows=[{'start': 1.0, 'end': 2.0}])
        import base64
        payload = json.loads(requests[0].data)
        part = payload['contents'][0]['parts'][0]
        self.assertEqual(base64.b64decode(part['inlineData']['data']), self.raw)
        self.assertEqual(part['videoMetadata'], {'fps': 2})
        self.assertEqual(part['mediaResolution'], {'level': 'MEDIA_RESOLUTION_HIGH'})
        self.assertNotIn('startOffset', json.dumps(part))
        receipt = evidence.validate_call(client.last_call_receipt, self.binding)
        self.assertEqual(receipt['sourceVideoObservations'], risk.observations_from_result(result, receipt))
        self.assertEqual(receipt['authorizedWindows'], [{'start': 1.0, 'end': 4.0}])
        self.assertEqual(receipt['sourceVideoObservations'][0]['callId'], receipt['callId'])
        self.assertFalse(receipt['sourceVideoObservations'][0]['factPass'])
        self.assertNotIn('sourceFrames', receipt)
        self.assertNotIn('subtitleSegments', receipt)

if __name__ == '__main__':
    unittest.main()
