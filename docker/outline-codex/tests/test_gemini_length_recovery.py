"""Focused length recovery through the native transport with immutable good fields."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

import test_gemini_writer_retry as fixtures
from test_gemini_writer_retry import body, reply, writer, v, RunnerError, RunCancelled


def length_patch(episode=1, **fields):
    return {'kind': 'body_length_patch', 'patches': [
        {'episode': episode, 'field': field, 'value': value} for field, value in fields.items()]}


class GeminiLengthRecovery(unittest.TestCase):
    tearDown = fixtures.GeminiWriterRecovery.tearDown
    opener = fixtures.GeminiWriterRecovery.opener

    def setUp(self):
        fixtures.GeminiWriterRecovery.setUp(self)
        source = {'episode': 1, 'persons': [{'name': '甲', 'description': '守卫', 'nameEvidence': '姓名字卡'}],
            'scenes': [{'start': 0, 'end': 1, 'mode': '现在', 'description': '甲关闭城门，保护众人。',
                'dialogue': '甲说大家快走。'}], 'ending': '城门关闭，众人脱险。', 'uncertainties': []}
        session = 'desktop-read-1-synthetic'
        self.flow.sources[1] = source
        self.flow.source_sessions[1] = session
        self.flow.reads[session] = {'status': 'completed', 'session': session,
            'executionId': self.context.execution_id, 'videoSha256': self.video['sha256'],
            'observationSha256': v.digest(source)}

    def run_responses(self, *responses, episode=1):
        with patch('urllib.request.build_opener', side_effect=[self.opener(value) for value in responses]):
            self.flow.write_returned_body(episode)

    def pause_before_focused_recovery(self, *responses, episode=1):
        original = self.flow.publish
        def stopping(message, *args):
            original(message, *args)
            if '正在定向修复' in message:
                self.context.cancelled = True
        self.flow.publish = stopping
        with self.assertRaises(RunCancelled):
            self.run_responses(*responses, episode=episode)
        self.flow.publish = original
        self.context.cancelled = False
        self.assertEqual(self.context.checkpoints[f'desktop-body-pending-{episode}']['requestsUsed'], 6)

    def six_failed_responses(self):
        return self.first_three() + [
            reply(result=length_patch(summary='人' * 44, synopsis='事' * 173)) for _ in range(3)]

    def short(self):
        return {**body(), 'summary': '人' * 44, 'synopsis': '事' * 173,
            'notes': ['原始备注逐字保留']}

    def first_three(self):
        return [reply(result=self.short()),
            reply(result=length_patch(summary='人' * 44, synopsis='事' * 175)),
            reply(result=length_patch(summary='人' * 44, synopsis='事' * 173))]

    def test_fourth_request_recovers_exact_episode_without_touching_good_fields(self):
        other = {**body(), 'episode': 2}
        self.flow.bodies[2], self.flow.body_records[2] = deepcopy(other), {'existing': True}
        self.run_responses(*self.first_three(),
            reply(result=length_patch(summary='名' * 50, synopsis='因' * 200)))
        self.assertEqual(self.context.calls, 4)
        completed = self.flow.bodies[1]
        self.assertEqual(completed['content'], body()['content'])
        self.assertEqual(completed['notes'], self.short()['notes'])
        self.assertEqual(self.flow.bodies[2], other)
        self.assertEqual(self.flow.body_records[2], {'existing': True})
        final = self.context.checkpoints['desktop-body-1']
        self.assertTrue(self.flow.restore_session_valid(final['session'], final['receipt'], completed, None))
        progress = [row.get('progress', '') for row in self.context.published]
        self.assertIn('第1集字数不足，正在自动修复（1/3）', progress)
        receipt = [row for row in self.flow.repairs if row['type'] == 'body-length-auto-recovery'][-1]
        self.assertEqual(receipt['status'], 'completed')
        self.assertEqual(receipt['beforeCounts'], {'summary': 44, 'synopsis': 173, 'content': 500})
        self.assertEqual(receipt['afterCounts'], {'summary': 50, 'synopsis': 200, 'content': 500})
        final_prompt = self.requests[-1]['contents'][0]['parts'][0]['text']
        data = json.loads(final_prompt.split('<length_edit_data>\n', 1)[1].split('\n</length_edit_data>', 1)[0])
        self.assertEqual([row['changeToTarget'] for row in data['authorizedFields']], [6, 27])

    def test_mixed_length_patch_retains_successful_field_and_only_repairs_remaining(self):
        self.run_responses(*self.first_three(),
            reply(result=length_patch(summary='名' * 50, synopsis='因' * 175)),
            reply(result=length_patch(synopsis='因' * 200)))
        self.assertEqual(self.context.calls, 5)
        self.assertEqual(self.flow.bodies[1]['summary'], '名' * 50)
        last_schema = self.requests[-1]['generationConfig']['responseSchema']
        fields = last_schema['properties']['patches']['items']['properties']['field']['enum']
        self.assertEqual(fields, ['synopsis'])
        self.assertEqual(self.flow.bodies[1]['content'], body()['content'])
        self.assertEqual(self.flow.bodies[1]['notes'], self.short()['notes'])

    def test_length_recovery_exhausts_nine_requests_without_certifying_or_mutating_file(self):
        responses = self.first_three() + [
            reply(result=length_patch(summary='人' * 44, synopsis='事' * 173)) for _ in range(6)]
        with self.assertRaises(RunnerError) as caught:
            self.run_responses(*responses)
        self.assertEqual(caught.exception.code, 'DESKTOP_BODY_INCOMPLETE')
        self.assertEqual(self.context.calls, 9)
        self.assertIn('已用完9次请求', str(caught.exception))
        self.assertIn('synopsis为173净字（要求180–220）', str(caught.exception))
        self.assertNotIn('desktop-body-1', self.context.checkpoints)
        self.assertNotIn(1, self.flow.body_records)
        self.assertFalse((self.root / 'episodes' / '1.json').exists())
        pending = self.context.checkpoints['desktop-body-pending-1']
        self.assertEqual(pending['requestsUsed'], 9)
        self.assertEqual(pending['classification'], 'length')
        self.assertEqual(pending['recoveryPhase'], 'exhausted')
        # Automatic continuation cannot silently reset the exhausted budget.
        with self.assertRaises(RunnerError):
            self.run_responses()
        self.assertEqual(self.context.calls, 9)

    def test_stop_before_extra_repair_prevents_fourth_request(self):
        original = self.flow.publish
        def stopping(message, *args):
            if '正在自动修复' in message:
                self.context.cancelled = True
            return original(message, *args)
        self.flow.publish = stopping
        with self.assertRaises(RunCancelled):
            self.run_responses(*self.first_three())
        self.assertEqual(self.context.calls, 3)
        self.assertNotIn('desktop-body-1', self.context.checkpoints)

    def test_normal_body_has_one_request_and_no_pending_or_recovery(self):
        self.run_responses(reply())
        self.assertEqual(self.context.calls, 1)
        self.assertNotIn('desktop-body-pending-1', self.context.checkpoints)
        self.assertFalse(any(row['type'] == 'body-length-auto-recovery' for row in self.flow.repairs))

    def test_safety_at_extra_repair_does_not_trigger_more_requests(self):
        with self.assertRaises(RunnerError):
            self.run_responses(*self.first_three(), reply('SAFETY'))
        self.assertEqual(self.context.calls, 4)
        self.assertNotIn('desktop-body-1', self.context.checkpoints)
        pending = self.context.checkpoints['desktop-body-pending-1']
        self.assertEqual(pending['requestsUsed'], 4)
        self.assertTrue(pending['terminalFailure'])
        with self.assertRaises(RunnerError) as caught:
            self.run_responses()
        self.assertEqual(caught.exception.code, 'DESKTOP_BODY_RECOVERY_BLOCKED')
        self.assertEqual(self.context.calls, 4)

    def test_incomplete_native_response_consumes_slot_across_resume(self):
        with self.assertRaises(RunnerError):
            self.run_responses(*self.first_three(), reply('MAX_TOKENS'))
        self.assertEqual(self.context.calls, 4)
        self.assertEqual(self.context.checkpoints['desktop-body-pending-1']['requestsUsed'], 4)
        with self.assertRaises(RunnerError):
            self.run_responses(*[reply(result=length_patch(summary='人' * 44, synopsis='事' * 173))
                for _ in range(5)])
        self.assertEqual(self.context.calls, 9)
        self.assertEqual(self.context.checkpoints['desktop-body-pending-1']['requestsUsed'], 9)
        with self.assertRaises(RunnerError):
            self.run_responses()
        self.assertEqual(self.context.calls, 9)

    def test_invalid_patch_on_third_request_does_not_unlock_length_budget(self):
        unauthorized = length_patch(summary='人' * 50, synopsis='事' * 200, content='情' * 500)
        with self.assertRaises(RunnerError):
            self.run_responses(*self.first_three()[:2], reply(result=unauthorized))
        self.assertEqual(self.context.calls, 3)
        self.assertNotIn('desktop-body-1', self.context.checkpoints)
        self.assertTrue(self.context.checkpoints['desktop-body-pending-1']['terminalFailure'])
        with self.assertRaises(RunnerError):
            self.run_responses()
        self.assertEqual(self.context.calls, 3)

    def test_pending_resume_uses_verified_receipt_and_only_remaining_fields(self):
        original = self.context.checkpoint
        def save_and_stop(key, value):
            original(key, value)
            if key == 'desktop-body-pending-1':
                self.context.cancelled = True
        self.context.checkpoint = save_and_stop
        with self.assertRaises(RunCancelled):
            self.run_responses(reply(result=self.short()))
        self.assertEqual(self.context.calls, 1)
        self.context.checkpoint = original
        self.context.cancelled = False
        resumed = writer.GeminiDesktopWorkflow(self.context)
        for field in ('videos', 'sources', 'reads', 'source_sessions'):
            setattr(resumed, field, deepcopy(getattr(self.flow, field)))
        resumed.returned_body_prompt = self.flow.returned_body_prompt
        self.flow = resumed
        self.run_responses(reply(result=length_patch(summary='名' * 50, synopsis='因' * 200)))
        self.assertEqual(self.context.calls, 2)
        final_schema = self.requests[-1]['generationConfig']['responseSchema']
        self.assertEqual(final_schema['properties']['kind']['enum'], ['body_length_patch'])
        self.assertEqual(self.flow.bodies[1]['content'], body()['content'])
        self.assertEqual(self.flow.bodies[1]['notes'], self.short()['notes'])

    def test_tampered_pending_body_not_reused_as_facts_or_certified(self):
        original = self.context.checkpoint
        def save_and_stop(key, value):
            original(key, value)
            if key == 'desktop-body-pending-1':
                self.context.cancelled = True
        self.context.checkpoint = save_and_stop
        with self.assertRaises(RunCancelled):
            self.run_responses(reply(result=self.short()))
        self.context.checkpoint = original
        self.context.cancelled = False
        self.context.checkpoints['desktop-body-pending-1']['body']['content'] = '伪' * 500
        with self.assertRaises(RunnerError) as caught:
            self.run_responses()
        self.assertEqual(caught.exception.code, 'DESKTOP_BODY_RECOVERY_BLOCKED')
        self.assertEqual(self.context.calls, 1)
        self.assertNotIn('desktop-body-1', self.context.checkpoints)

    def test_episode_28_resumes_legacy_six_request_candidate_with_one_synopsis_patch(self):
        ep = 28
        self.flow.expected = list(range(1, 78))
        self.video['episode'] = ep
        self.flow.videos = {ep: self.video}
        source = self.flow.sources.pop(1)
        source['episode'] = ep
        self.flow.sources[ep] = source
        session = self.flow.source_sessions.pop(1)
        self.flow.source_sessions[ep] = session
        self.flow.reads[session]['observationSha256'] = v.digest(source)
        candidate = {**body(), 'episode': ep, 'synopsis': '事' * 171, 'notes': ['原始备注逐字保留']}
        for other in self.flow.expected:
            if other != ep:
                self.flow.bodies[other] = {**body(), 'episode': other}
                self.flow.body_records[other] = {'preservedEpisode': other}
        preserved_bodies = deepcopy(self.flow.bodies)
        preserved_records = deepcopy(self.flow.body_records)
        responses = [reply(result=candidate)] + [
            reply(result=length_patch(episode=ep, synopsis='事' * 171)) for _ in range(5)]
        self.pause_before_focused_recovery(*responses, episode=ep)
        pending = self.context.checkpoints[f'desktop-body-pending-{ep}']
        self.assertEqual(pending['body'], candidate)
        resumed = writer.GeminiDesktopWorkflow(self.context)
        for field in ('videos', 'sources', 'reads', 'source_sessions', 'bodies', 'body_records'):
            setattr(resumed, field, deepcopy(getattr(self.flow, field)))
        resumed.expected = self.flow.expected
        resumed.returned_body_prompt = self.flow.returned_body_prompt
        self.flow = resumed
        self.run_responses(reply(result=length_patch(episode=ep, synopsis='因' * 200)), episode=ep)
        self.assertEqual(self.context.calls, 7)
        self.assertEqual(self.flow.bodies[ep], {**candidate, 'synopsis': '因' * 200})
        self.assertEqual({k: value for k, value in self.flow.bodies.items() if k != ep}, preserved_bodies)
        self.assertEqual({k: value for k, value in self.flow.body_records.items() if k != ep}, preserved_records)
        final = self.context.checkpoints[f'desktop-body-{ep}']
        self.assertTrue(self.flow.restore_session_valid(final['session'], final['receipt'], self.flow.bodies[ep], None))
        self.assertEqual(final['session']['transport'], 'gemini-native-text')
        request = self.requests[-1]
        self.assertTrue(all(set(part) == {'text'} for part in request['contents'][0]['parts']))
        text = request['contents'][0]['parts'][0]['text']
        self.assertIn('synopsis当前171净字，目标200净字，需增加29净字', text)
        data = json.loads(text.split('<length_edit_data>\n', 1)[1].split('\n</length_edit_data>', 1)[0])
        self.assertEqual(data['sourceFacts']['scenes'], source['scenes'])
        self.assertEqual(data['sourceFacts']['ending'], source['ending'])
        self.assertEqual(data['focusedRecovery']['plans'][0]['sentenceNetTargets'], [40] * 5)
        self.assertEqual([row['field'] for row in data['authorizedFields']], ['synopsis'])
        self.assertNotIn('原始备注逐字保留', text)

    def test_focused_recovery_requires_untampered_candidate_receipt(self):
        self.pause_before_focused_recovery(*self.six_failed_responses())
        pending = self.context.checkpoints['desktop-body-pending-1']
        pending['receipt']['derivation']['callResultSha256'] = '0' * 64
        with self.assertRaises(RunnerError) as caught:
            self.run_responses()
        self.assertEqual(caught.exception.code, 'DESKTOP_BODY_RECOVERY_BLOCKED')
        self.assertEqual(self.context.calls, 6)

    def test_invalid_saved_request_count_never_resets_budget(self):
        self.pause_before_focused_recovery(*self.six_failed_responses())
        pending = self.context.checkpoints['desktop-body-pending-1']
        for count in (10, 0, -1, True, '6', None):
            with self.subTest(count=count):
                pending['requestsUsed'] = count
                with self.assertRaises(RunnerError) as caught:
                    self.run_responses()
                self.assertEqual(caught.exception.code, 'DESKTOP_BODY_RECOVERY_BLOCKED')
                self.assertEqual(self.context.calls, 6)

    def test_focused_recovery_requires_bound_source_receipt(self):
        self.pause_before_focused_recovery(*self.six_failed_responses())
        self.flow.reads.clear()
        with self.assertRaises(RunnerError) as caught:
            self.run_responses()
        self.assertEqual(caught.exception.code, 'LENGTH_REPAIR_SOURCE_MISSING')
        self.assertEqual(self.context.calls, 6)

    def test_focused_safety_stop_persists_across_resume(self):
        self.pause_before_focused_recovery(*self.six_failed_responses())
        with self.assertRaises(RunnerError):
            self.run_responses(reply('SAFETY'))
        self.assertEqual(self.context.calls, 7)
        self.assertTrue(self.context.checkpoints['desktop-body-pending-1']['terminalFailure'])
        with self.assertRaises(RunnerError):
            self.run_responses()
        self.assertEqual(self.context.calls, 7)

    def test_focused_invalid_patch_does_not_unlock_another_attempt(self):
        self.pause_before_focused_recovery(*self.six_failed_responses())
        invalid = length_patch(summary='名' * 50, synopsis='因' * 200, content='变' * 500)
        with self.assertRaises(RunnerError):
            self.run_responses(reply(result=invalid))
        self.assertEqual(self.context.calls, 7)
        self.assertTrue(self.context.checkpoints['desktop-body-pending-1']['terminalFailure'])
        with self.assertRaises(RunnerError):
            self.run_responses()
        self.assertEqual(self.context.calls, 7)

    def test_permissions_and_budget_stop_cannot_be_reinterpreted_as_length_failure(self):
        self.pause_before_focused_recovery(*self.six_failed_responses())
        saved = deepcopy(self.context.checkpoints['desktop-body-pending-1'])
        for code, status in [('MODEL_BUDGET_EXCEEDED', 429), ('MODEL_ERROR', 401), ('MODEL_ERROR', 403)]:
            with self.subTest(code=code, status=status):
                self.context.checkpoints['desktop-body-pending-1'] = deepcopy(saved)
                error = RunnerError(code, 'synthetic blocked call', status)
                error.native_writer_state = {'responseDiagnostics': {'httpStatus': status}}
                with patch.object(self.flow, '_ask_native', side_effect=error) as native_call:
                    with self.assertRaises(RunnerError):
                        self.run_responses()
                    self.assertEqual(native_call.call_count, 1)
                    with self.assertRaises(RunnerError):
                        self.run_responses()
                    self.assertEqual(native_call.call_count, 1)
                self.assertEqual(self.context.checkpoints['desktop-body-pending-1']['requestsUsed'], 7)
                self.assertEqual(self.context.checkpoints['desktop-body-pending-1']['terminalFailure'], code)


if __name__ == '__main__':
    unittest.main()
