from copy import deepcopy
import ast
import base64
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

TEST_DIR = Path(__file__).resolve().parent
HERE = TEST_DIR.parent
RUNTIME = Path(os.environ.get('OUTLINE_IDENTITY_RUNTIME', str(HERE / 'candidate')))
ARTIFACTS = Path(os.environ.get('OUTLINE_CLOCK_TEST_ARTIFACTS',
    str(TEST_DIR) if (HERE / 'candidate').exists() else '/tmp/outline-source-clock-tests'))
ARTIFACTS.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(RUNTIME))
base_tests = HERE.parent / 'release-v2' / 'independent-tests'
if base_tests.exists():
    sys.path.append(str(base_tests))
import desktop_source_clock as clocks
import desktop_agent_workflow as desktop
import validation as v
from native_gemini_video_transport import NativeGeminiVideoClient, completed_native_response
from run_store import RunnerError, RunCancelled
import test_source_time_recovery as fixtures


def wire(value):
    result = deepcopy(value)
    for group in ('scenes', 'uncertainties'):
        for row in result[group]:
            for field in ('start', 'end'):
                row[field + 'Clock'] = clocks.duration_clock(row.pop(field))
    return result


class ClockWireTests(unittest.TestCase):
    setUp = fixtures.SourceTimeRecoveryTests.setUp
    tearDown = fixtures.SourceTimeRecoveryTests.tearDown
    opener = fixtures.SourceTimeRecoveryTests.opener

    def ask(self, value, *, session='desktop-read-1', source_clock=True, repair_base=None):
        prompt = desktop.observation_prompt(self.video)
        if repair_base is not None:
            prompt = desktop.source_time_repair_prompt(prompt, repair_base, [])
        client = NativeGeminiVideoClient(self.ctx, stage_deadline=time.monotonic() + 30, max_calls=1)
        self.ctx.manager.register_client(self.ctx.run_id, client)
        try:
            with patch('urllib.request.build_opener', return_value=self.opener(value)):
                return client.ask(prompt, video=self.video, output_schema=desktop.observation_schema(self.video),
                    session=session, source_clock=source_clock,
                    validate=lambda result, receipt: self.flow._validate_source_observation(
                        result, self.video, receipt, session, repair_base))
        finally:
            client.close()

    def test_clock_minutes_are_not_decimal_or_mmss(self):
        for text, expected in [('00:00.000', 0), ('01:30.000', 90),
                ('02:13.381', 133.381), ('99:59.999', 5999.999), ('100:00.000', 6000)]:
            with self.subTest(text=text):
                self.assertEqual(clocks.seconds(text), expected)

    def test_non_clock_values_seconds_60_and_ambiguous_precision_rejected(self):
        for value in [130, 130.5, None, True, '130.5', '01:60.000', '00:99.999',
                '-01:30.000', '+01:30.000', '1:30.000', '01:30', '01:30.00',
                '01:30.0000', '01:30.000\n', ' 01:30.000', '００:３０.０００', '1e2:30.000']:
            with self.subTest(value=value), self.assertRaises(ValueError):
                clocks.seconds(value)

    def test_only_new_clock_leaves_convert_text_count_and_order_are_exact(self):
        value = deepcopy(self.good)
        value['scenes'][0]['dialogue'] = '“没有！”\n00:60.000 是对白文字\t 保留空格 '
        value['persons'][0]['nameEvidence'] = '字幕：甲\n00:01.500'
        source_wire = wire(value)
        original = deepcopy(source_wire)
        result, adapter, evidence = clocks.adapt_final_text(json.dumps(source_wire, ensure_ascii=False),
            desktop.observation_schema(self.video), self.video)
        self.assertEqual(result, value)
        self.assertEqual(source_wire, original)
        self.assertEqual(desktop.source_time_projection(result), desktop.source_time_projection(value))
        self.assertFalse(adapter['programInferredFacts'])
        self.assertFalse(adapter['nonTimeFieldsChanged'])
        self.assertEqual(evidence['canonicalResult'], result)

    def test_old_numeric_wire_is_not_reinterpreted(self):
        with self.assertRaises(v.InvalidOutput):
            clocks.adapt_final_text(json.dumps(self.good), desktop.observation_schema(self.video), self.video)

    def test_duplicate_json_keys_rejected(self):
        text = json.dumps(wire(self.good)).replace('"episode": 1', '"episode": 1, "episode": 1')
        with self.assertRaises(ValueError):
            clocks.adapt_final_text(text, desktop.observation_schema(self.video), self.video)

    def test_capture_is_only_sole_non_thought_final_text(self):
        final_text = json.dumps(wire(self.good), ensure_ascii=False)
        response = {'candidates': [{'finishReason': 'STOP', 'content': {'role': 'model', 'parts': [
            {'thought': True, 'text': 'PRIVATE_THOUGHT_NOT_RETAINED'}, {'text': final_text}]}}]}
        captured = []
        schema, _, _ = clocks.contract(desktop.observation_schema(self.video), self.video)
        _, _, meta = completed_native_response(response, schema,
            retain_parsed_final_text=True, final_text_observer=captured.append)
        self.assertEqual(captured, [final_text])
        self.assertEqual(meta['wireFinalText'], final_text)
        self.assertNotIn('PRIVATE_THOUGHT_NOT_RETAINED', json.dumps(meta))
        response['candidates'][0]['content']['parts'].append({'text': final_text})
        captured.clear()
        with self.assertRaises(RunnerError):
            completed_native_response(response, schema, final_text_observer=captured.append)
        self.assertEqual(captured, [])

    def test_bounds_and_reverse_remain_original_validation_not_clamped(self):
        for start, end, code in [('00:00.000', '00:10.001', 'time_out_of_range'),
                ('00:08.000', '00:07.999', 'time_reversed')]:
            value = wire(self.good)
            value['scenes'][0].update(startClock=start, endClock=end)
            canonical, _, _ = clocks.adapt_final_text(json.dumps(value),
                desktop.observation_schema(self.video), self.video)
            with self.assertRaises(desktop.DesktopSourceValidationError) as caught:
                desktop.validate_observation(canonical, self.video)
            self.assertIn(code, [x['code'] for x in caught.exception.issues])
            self.assertEqual(canonical['scenes'][0]['end'], clocks.seconds(end))

    def test_real_transport_receipt_retains_exact_final_text_and_complete_mp4(self):
        import gateway
        value = self.ask(wire(self.good))
        self.assertEqual(value, self.good)
        state = self.ctx.session('desktop-read-1')
        receipt = state['nativeVideoReceipt']
        self.assertEqual(self.ctx.calls, 1)
        self.assertTrue(gateway.valid_native_video_payload(self.sent[0]))
        self.assertEqual(base64.b64decode(self.sent[0]['contents'][0]['parts'][0]['inlineData']['data']),
            Path(self.video['path']).read_bytes())
        props = self.sent[0]['generationConfig']['responseSchema']['properties']['scenes']['items']['properties']
        self.assertIn('startClock', props)
        self.assertNotIn('start', props)
        self.assertEqual(receipt['resultSHA256'], v.digest(value))
        self.assertEqual(receipt['responseSHA256'], hashlib.sha256(
            receipt['nativeOutputAdapterEvidence']['wireFinalText'].encode()).hexdigest())
        self.assertNotEqual(receipt['responseSHA256'], receipt['resultSHA256'])
        clocks.validate_session(state, desktop.observation_schema(self.video), self.video)
        source = {'nativeMediaReceiptSHA256': v.digest(receipt), 'videoSha256': self.video['sha256'],
            'observationSha256': v.digest(value)}
        artifact = {'request': self.ctx.request, 'source': source, 'read': {'nativeMediaReceipt': receipt},
            'video': self.video, 'episode': 1}
        (ARTIFACTS / 'java-gate-clock-input.json').write_text(json.dumps(artifact, ensure_ascii=False))

    def test_same_completed_call_replays_without_http(self):
        self.ask(wire(self.good))
        with patch('urllib.request.build_opener', side_effect=AssertionError('must not send HTTP')):
            client = NativeGeminiVideoClient(self.ctx, stage_deadline=time.monotonic() + 30, max_calls=1)
            value = client.ask(desktop.observation_prompt(self.video), video=self.video,
                output_schema=desktop.observation_schema(self.video), session='desktop-read-1', source_clock=True)
            client.close()
        self.assertEqual(value, self.good)
        self.assertEqual(self.ctx.calls, 1)

    def test_clock_cache_detects_raw_or_converted_field_tampering(self):
        self.ask(wire(self.good))
        state = self.ctx.session('desktop-read-1')
        for mutation in ('raw', 'result', 'schema', 'adapter', 'partial'):
            changed = deepcopy(state)
            receipt = changed['nativeVideoReceipt']
            if mutation == 'raw': receipt['nativeOutputAdapterEvidence']['wireFinalText'] += ' '
            if mutation == 'result': changed['result']['scenes'][0]['description'] += '伪造'
            if mutation == 'schema': receipt['nativeOutputSchemaProjection']['durationSeconds'] += 1
            if mutation == 'adapter': receipt['nativeOutputAdapter']['conversions'][0]['seconds'] += 1
            if mutation == 'partial': del receipt['nativeOutputAdapter']
            with self.subTest(mutation=mutation), self.assertRaises((ValueError, KeyError)):
                clocks.validate_session(changed, desktop.observation_schema(self.video), self.video)

    def test_rejected_clock_keeps_raw_final_text_not_a_completed_result(self):
        value = wire(self.good)
        value['scenes'][0]['endClock'] = '00:60.000'
        with self.assertRaises(RunnerError):
            self.ask(value)
        state = self.ctx.session('desktop-read-1')
        self.assertIsNone(state['result'])
        self.assertEqual(state['status'], 'failed')
        receipt = state['nativeVideoReceipt']
        rejected = receipt['nativeOutputRejectedEvidence']
        self.assertEqual(json.loads(rejected['wireFinalText']), value)
        self.assertEqual(receipt['responseSHA256'], rejected['wireResponseSHA256'])
        self.assertIsNone(receipt['resultSHA256'])

    def test_new_clock_time_failure_keeps_strict_rejection_evidence(self):
        value = wire(self.bad)
        with self.assertRaises(desktop.DesktopSourceValidationError):
            self.ask(value)
        rejection = next(value for key, value in self.ctx.checkpoints.items()
            if key.startswith('desktop-source-rejection-'))
        receipt = rejection['nativeVideoReceipt']
        self.assertEqual(rejection['observation'], self.bad)
        self.assertEqual(json.loads(receipt['nativeOutputAdapterEvidence']['wireFinalText']), value)
        self.assertEqual(receipt['resultSHA256'], v.digest(rejection['observation']))

    def test_time_repair_keeps_existing_protected_text_gate(self):
        changed = deepcopy(self.good)
        changed['scenes'][0]['description'] += '擅改剧情'
        with self.assertRaises(RunnerError) as caught:
            self.ask(wire(changed), repair_base=self.bad)
        self.assertEqual(caught.exception.code, 'DESKTOP_SOURCE_TIME_SCOPE')
        self.assertEqual(self.ctx.session('desktop-read-1')['status'], 'failed')

    def test_old_successful_numeric_cache_reuses_without_http_or_new_key(self):
        value = self.ask(self.good, source_clock=False)
        key = self.flow._source_request(1)[1]
        receipt = {'status': 'completed', 'videoSha256': self.video['sha256'],
            'observationSha256': v.digest(value), 'session': 'desktop-read-1',
            'completedAt': '2026-10-15T00:00:00Z', 'executionId': self.ctx.execution_id,
            'nativeMediaReceipt': self.ctx.session('desktop-read-1')['nativeVideoReceipt']}
        self.ctx.checkpoint(key, {'videoSha256': self.video['sha256'], 'observation': value, 'receipt': receipt})
        self.assertNotIn('nativeOutputAdapter', receipt['nativeMediaReceipt'])
        with patch('urllib.request.build_opener', side_effect=AssertionError('old cache must not reread')):
            actual = self.flow.observe(1)
        self.assertEqual(actual, value)
        self.assertEqual(self.ctx.calls, 1)
        self.assertEqual(self.flow._source_request(1)[1], key)

    def test_source_cache_identity_functions_unchanged_from_exact_baseline(self):
        baseline = json.loads((TEST_DIR / 'baseline-cache-key-ast.json').read_text())
        current = ast.parse((RUNTIME / 'desktop_agent_workflow.py').read_text())
        self.assertEqual(set(baseline['functionSources']), {'observation_prompt', '_source_request'})
        for name, original_source in baseline['functionSources'].items():
            expected = ast.parse(original_source).body[0]
            node = next(x for x in ast.walk(current) if isinstance(x, ast.FunctionDef) and x.name == name)
            self.assertEqual(ast.dump(node), ast.dump(expected))

    def test_other_paths_remain_numeric_and_cannot_opt_into_full_source_clock(self):
        self.assertEqual(self.ask(self.good, source_clock=False), self.good)
        receipt = self.ctx.session('desktop-read-1')['nativeVideoReceipt']
        self.assertNotIn('nativeOutputSchemaProjection', receipt)
        with self.assertRaises(ValueError):
            clocks.native_wire_request(desktop.observation_prompt(self.video, '确认名字'),
                desktop.observation_schema(self.video), self.video, self.ctx.request)
        request = {**self.ctx.request, 'kind': 'replacement'}
        with self.assertRaises((ValueError, RunnerError)):
            clocks.native_wire_request(desktop.observation_prompt(self.video),
                desktop.observation_schema(self.video), self.video, request)

    def test_gemini_source_gpt_writer_does_not_enter_gemini_writer_recovery(self):
        import native_video_evidence as native
        self.ctx.request.update(nativeWorkflowProfile=native.FLASH_DESKTOP_PROFILE,
            model='gpt-6.1-sol', effort='max', originalNativeAllGemini=False, actualEngine='codex-app-server')
        self.flow = desktop.DesktopWorkflow(self.ctx, None)
        self.flow.videos = {1: self.video}
        self.assertFalse(hasattr(self.flow, '_content_block_run'))
        with patch('desktop_source_clock_recovery.recover', side_effect=AssertionError('wrong recovery owner')), \
                patch('urllib.request.build_opener', return_value=self.opener(wire(self.good))):
            self.assertEqual(self.flow.observe(1), self.good)
        self.assertEqual(self.ctx.calls, 1)

    def test_pause_after_native_commit_before_source_checkpoint_reuses_one_call(self):
        original = self.ctx.checkpoint
        stopped = False
        def stop_after_commit(key, value):
            nonlocal stopped
            if key.startswith('desktop-read-') and not stopped:
                stopped = True
                self.ctx.cancel_event.set()
                raise RunCancelled()
            return original(key, value)
        self.ctx.checkpoint = stop_after_commit
        with patch('urllib.request.build_opener', return_value=self.opener(wire(self.good))):
            with self.assertRaises(RunCancelled):
                self.flow.observe(1)
        self.assertEqual(self.ctx.session('desktop-read-1')['status'], 'completed')
        self.ctx.cancel_event.clear()
        with patch('urllib.request.build_opener', side_effect=AssertionError('resume must not send HTTP')):
            self.assertEqual(self.flow.observe(1), self.good)
        self.assertEqual(self.ctx.calls, 1)


if __name__ == '__main__':
    unittest.main(verbosity=2)
