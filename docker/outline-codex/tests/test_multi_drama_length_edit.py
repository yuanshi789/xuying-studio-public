"""Bound text-only length edits: immutable good fields and notes, real native receipts.

Reuses the existing writer fake-provider transport. No external provider is called.
"""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

import test_gemini_writer_retry as fixtures
from test_gemini_writer_retry import body, reply, writer, v, RunnerError, RunCancelled
import test_gemini_length_recovery as recovery
from test_gemini_length_recovery import length_patch


class BoundLengthEditTests(unittest.TestCase):
    tearDown = fixtures.GeminiWriterRecovery.tearDown
    opener = fixtures.GeminiWriterRecovery.opener
    run_responses = fixtures.GeminiWriterRecovery.run_responses
    short = recovery.GeminiLengthRecovery.short

    def setUp(self):
        fixtures.GeminiWriterRecovery.setUp(self)
        self.bind_source()

    def bind_source(self):
        source = {'episode': 1, 'persons': [{'name': '甲', 'description': '守卫', 'nameEvidence': '姓名字卡'}],
            'scenes': [{'start': 0, 'end': 1, 'mode': '现在', 'description': '甲关闭城门，保护众人。',
                'dialogue': '甲说大家快走。'}], 'ending': '城门关闭，众人脱险。', 'uncertainties': []}
        session = 'desktop-read-1-synthetic'
        self.flow.sources[1] = source
        self.flow.source_sessions[1] = session
        self.flow.reads[session] = {'status': 'completed', 'session': session,
            'executionId': self.context.execution_id, 'videoSha256': self.video['sha256'],
            'observationSha256': v.digest(source)}

    def payload_data(self, index=-1):
        text = next(part['text'] for part in self.requests[index]['contents'][0]['parts'] if 'text' in part)
        return json.loads(text.split('<length_edit_data>\n', 1)[1].split('\n</length_edit_data>', 1)[0])

    def test_initial_sends_original_video_and_images_repair_has_no_media(self):
        image = self.root / 'source.png'
        image.write_bytes(b'\x89PNG\r\n\x1a\nsynthetic')
        self.flow.returned_body_prompt = lambda ep: ('synthetic unchanged original material', [str(image)])
        short = {**body(), 'synopsis': '事' * 179, 'notes': ['PRIVATE_NOTE_NOT_PLOT']}
        self.run_responses(reply(result=short), reply(result=length_patch(synopsis='因' * 200)))
        self.assertEqual(self.context.calls, 2)
        self.assertEqual([x['inlineData']['mimeType'] for x in self.requests[0]['contents'][0]['parts']
            if 'inlineData' in x], ['video/mp4', 'image/png'])
        self.assertTrue(all(set(x) == {'text'} for x in self.requests[1]['contents'][0]['parts']))
        final = self.context.checkpoints['desktop-body-1']
        self.assertEqual(final['session']['transport'], 'gemini-native-text')
        native_receipt = self.context.session(final['receipt']['session'])['nativeTextReceipt']
        self.assertFalse(native_receipt['videoIncluded'])
        self.assertEqual(native_receipt.get('originalImageAttachments', []), [])
        binding = final['receipt']['derivation']['textRepair']
        self.assertEqual(binding['observationSha256'], v.digest(self.flow.sources[1]))
        self.assertEqual(binding['videoSha256'], self.video['sha256'])
        self.assertNotIn('PRIVATE_NOTE_NOT_PLOT', json.dumps(self.requests[1]))
        self.assertEqual(self.flow.bodies[1]['notes'], short['notes'])
        self.assertEqual(self.flow.bodies[1]['summary'], short['summary'])
        self.assertEqual(self.flow.bodies[1]['content'], short['content'])
        self.assertEqual(self.payload_data()['sourceFacts']['scenes'], self.flow.sources[1]['scenes'])
        self.assertEqual(self.payload_data()['candidateText'], {key: short[key] for key in v.TARGETS})

    def test_no_source_receipt_stops_before_repair_http(self):
        self.flow.reads.clear()
        with self.assertRaises(RunnerError) as caught:
            self.run_responses(reply(result=self.short()))
        self.assertEqual(caught.exception.code, 'LENGTH_REPAIR_SOURCE_MISSING')
        self.assertEqual(self.context.calls, 1)
        self.assertIn('desktop-body-pending-1', self.context.checkpoints)
        self.assertNotIn(1, self.flow.body_records)

    def test_source_binding_detects_mismatched_video_and_observation(self):
        import gemini_length_repair as edit
        session = self.flow.source_sessions[1]
        original = deepcopy(self.flow.reads[session])
        for field, value in [('videoSha256', '0' * 64), ('observationSha256', '0' * 64),
                ('session', 'other-session'), ('executionId', ''), ('status', 'running')]:
            with self.subTest(field=field):
                self.flow.reads[session] = {**original, field: value}
                with self.assertRaises(RunnerError):
                    edit.source_facts(self.flow, 1)
        self.assertEqual(self.context.calls, 0)

    def test_malformed_or_other_episode_source_is_not_text_evidence(self):
        import gemini_length_repair as edit
        self.flow.sources[1]['episode'] = 2
        with self.assertRaises(RunnerError):
            edit.source_facts(self.flow, 1)
        self.assertEqual(self.context.calls, 0)

    def test_only_program_verified_fields_can_enter_length_prompt(self):
        import gemini_length_repair as edit
        short = self.short()
        repairs = v.body_length_repairs({'kind': 'episode_body_batch', 'episodes': [short]}, 10)
        with self.assertRaises(RunnerError):
            edit.prompt(self.flow, 1, short, repairs[:-1])
        with self.assertRaises(RunnerError):
            edit.prompt(self.flow, 2, short, repairs)
        with self.assertRaises(RunnerError):
            edit.prompt(self.flow, 1, body(), [])
        self.assertEqual(self.context.calls, 0)

    def test_patch_rejects_notes_extra_fields_wrong_episode_duplicates_and_blanks(self):
        short = self.short()
        batch = {'kind': 'episode_body_batch', 'episodes': [short]}
        before = deepcopy(batch)
        repairs = v.body_length_repairs(batch, 10)
        good = length_patch(summary='名' * 50, synopsis='因' * 200)
        cases = []
        value = deepcopy(good); value['notes'] = ['injection']; cases.append(value)
        value = deepcopy(good); value['patches'][0]['field'] = 'notes'; cases.append(value)
        value = deepcopy(good); value['patches'][0]['episode'] = 2; cases.append(value)
        value = deepcopy(good); value['patches'].append(deepcopy(value['patches'][0])); cases.append(value)
        value = deepcopy(good); value['patches'][0]['value'] = '  '; cases.append(value)
        for value in cases:
            with self.subTest(patch=value), self.assertRaises(v.InvalidOutput):
                v.merge_body_length_patch(batch, value, repairs)
            self.assertEqual(batch, before)

    def test_extra_length_repair_refusal_never_resends_video_after_resume(self):
        with self.assertRaises(RunnerError):
            self.run_responses(reply(result=self.short()), reply('PROHIBITED_CONTENT'))
        self.assertEqual(self.context.calls, 2)
        self.assertTrue(self.context.checkpoints['desktop-body-pending-1']['terminalFailure'])
        self.assertTrue(all(set(x) == {'text'} for x in self.requests[-1]['contents'][0]['parts']))
        with self.assertRaises(RunnerError):
            self.run_responses()
        self.assertEqual(self.context.calls, 2)

    def test_truncated_length_transport_retry_is_still_text_only(self):
        self.run_responses(reply(result=self.short()), reply('MAX_TOKENS'),
            reply(result=length_patch(summary='名' * 50, synopsis='因' * 200)))
        self.assertEqual(self.context.calls, 3)
        self.assertTrue(all(set(part) == {'text'} for req in self.requests[1:]
            for part in req['contents'][0]['parts']))
        self.assertEqual(self.flow.bodies[1]['content'], body()['content'])

    def test_exact_ranges_and_net_counts_are_unchanged(self):
        from desktop_agent_workflow import validate_body
        for field, low, high in [('summary', 45, 55), ('synopsis', 180, 220), ('content', 450, 550)]:
            for count in (low, high):
                value = {**body(), field: '中' * count + '，。 !?\n'}
                self.assertEqual(v.count(validate_body(value, 1, 10)[field]), count)
            for count in (low-1, high+1):
                with self.assertRaises(v.InvalidBodyLength):
                    validate_body({**body(), field: '中' * count + '，。'}, 1, 10)

    def test_initial_schema_targets_dynamic_tolerance_without_punctuation_minlength(self):
        import gemini_length_repair as edit
        base = v.schema('body'); before = deepcopy(base)
        for tolerance in (10, 5):
            changed = edit.initial_schema(base, tolerance)
            self.assertEqual(changed.keys(), base.keys())
            for field, target in v.TARGETS.items():
                low, high = v.length_bounds(target, tolerance)
                desc = changed['properties'][field]['description']
                self.assertIn(f'{target}净字', desc)
                self.assertIn(f'{low}至{high}净字', desc)
                self.assertIn('标点空白不计', desc)
                self.assertEqual({k: val for k, val in changed['properties'][field].items() if k != 'description'},
                    {k: val for k, val in base['properties'][field].items() if k != 'description'})
        self.assertEqual(base, before)

    def test_source_data_keeps_uncertainty_separate_and_notes_outside_prompt(self):
        source = self.flow.sources[1]
        source['uncertainties'] = [{'start': 0, 'end': 1, 'question': 'UNKNOWN_RELATION_ONLY'}]
        receipt = self.flow.reads[self.flow.source_sessions[1]]
        receipt['observationSha256'] = v.digest(source)
        self.run_responses(reply(result=self.short()),
            reply(result=length_patch(summary='名' * 50, synopsis='因' * 200)))
        data = self.payload_data()
        self.assertEqual(data['sourceFacts']['uncertainties'], source['uncertainties'])
        self.assertNotIn('notes', data['candidateText'])
        self.assertEqual(self.flow.bodies[1]['notes'], self.short()['notes'])

    def test_resume_after_text_patch_preserves_successful_field_and_remaining_budget(self):
        original = self.context.checkpoint
        def save_and_stop(key, value):
            original(key, value)
            if key == 'desktop-body-pending-1' and value.get('requestsUsed') == 2 and value['session'].get('transport') == 'gemini-native-text':
                self.context.cancelled = True
        self.context.checkpoint = save_and_stop
        with self.assertRaises(RunCancelled):
            self.run_responses(reply(result=self.short()),
                reply(result=length_patch(summary='名' * 50, synopsis='因' * 175)))
        self.assertEqual(self.context.calls, 2)
        pending = self.context.checkpoints['desktop-body-pending-1']
        self.assertEqual(pending['body']['summary'], '名' * 50)
        self.assertTrue(self.flow.restore_session_valid(pending['session'], pending['receipt'], pending['body'], None))
        self.context.cancelled = False
        self.context.checkpoint = original
        resumed = writer.GeminiDesktopWorkflow(self.context)
        for field in ('videos', 'sources', 'reads', 'source_sessions'):
            setattr(resumed, field, deepcopy(getattr(self.flow, field)))
        resumed.returned_body_prompt = self.flow.returned_body_prompt
        self.flow = resumed
        self.run_responses(reply(result=length_patch(synopsis='因' * 200)))
        self.assertEqual(self.context.calls, 3)
        self.assertEqual([row['field'] for row in self.payload_data()['authorizedFields']], ['synopsis'])
        self.assertEqual(self.flow.bodies[1]['summary'], '名' * 50)
        self.assertEqual(self.flow.bodies[1]['notes'], self.short()['notes'])
        self.assertTrue(all(set(part) == {'text'} for part in self.requests[-1]['contents'][0]['parts']))


if __name__ == '__main__':
    unittest.main()
