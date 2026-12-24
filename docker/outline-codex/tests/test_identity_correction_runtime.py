"""Exercise correction overlays through the real native transport, offline."""
from copy import deepcopy
import base64
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_gemini_writer_retry as fixtures
from test_gemini_writer_retry import reply, writer, v, RunnerError
import desktop_identity_correction_runtime as runtime
from desktop_identity_corrections import discover_correction_hints, correction_groups

PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=')


class CorrectionRuntimeTests(unittest.TestCase):
    setUpBase = fixtures.GeminiWriterRecovery.setUp
    opener = fixtures.GeminiWriterRecovery.opener

    def setUp(self):
        self.setUpBase()
        # These tests isolate the full-video correction ledger. Blind-image
        # HTTP receipts and citation revisions have their own integration suite.
        self.evidence_patches = []
        if not getattr(self, 'evidence_integration', False):
            self.evidence_patches = [
                patch('desktop_identity_evidence_runtime.ensure_proof', side_effect=lambda flow, proof: proof),
                patch('desktop_identity_evidence_runtime.validate_proof',
                    side_effect=lambda flow, proof: flow._native_identity_proof_material(proof)),
            ]
            for mocked in self.evidence_patches:
                mocked.start()
        self.flow.videos = {ep: {**self.video, 'episode': ep, 'durationSeconds': 100.}
            for ep in (1, 7, 8)}
        self.flow.sources = {
            1: {'persons': [{'name': '林小雨', 'description': '合成人物', 'nameEvidence': '00:01姓名字卡林小雨'}],
                'scenes': [{'start': 0., 'end': 99., 'summary': '姓名字卡'}]},
            7: {'persons': [{'name': '赵思思', 'description': '合成疑点', 'nameEvidence': '00:03电话称赵思思'}],
                'scenes': [{'start': 0., 'end': 30., 'summary': '电话否认'},
                    {'start': 30., 'end': 60., 'summary': '母亲猜测'},
                    {'start': 60., 'end': 99., 'summary': '房间醒来'}]},
            8: {'persons': [{'name': '林小雨', 'description': '合成人物', 'nameEvidence': '00:01延续前集'}],
                'scenes': [{'start': 0., 'end': 99., 'summary': '起身'}]},
        }
        texts = {'summary': '母亲致电赵思思。赵思思在房间醒来。',
            'synopsis': '母亲猜测是赵思思，电话中对方否认。房间的赵思思醒来。',
            'content': '赵思思接听电话并否认。赵思思在房间醒来。'}
        target = {'kind': 'episode_body', 'episode': 7,
            **{field: text + '情' * (size - v.count(text)) for (field, text), size in zip(texts.items(), [50, 200, 500])},
            'notes': ['旧备注的赵思思必须原样保留。']}
        trigger = {**fixtures.body(), 'episode': 8,
            'notes': ['女主身份核对：第7集女主误判为赵思思，现更正为林小雨。']}
        self.base = {7: target, 8: trigger}
        self.flow.bodies = deepcopy(self.base)
        self.flow.body_records = {7: {'old': 7}, 8: {'old': 8}}
        self.flow.notes = {ep: deepcopy(body['notes']) for ep, body in self.base.items()}
        self.context.checkpoints['desktop-body-7'] = {'immutable': 'original body'}
        self.context.checkpoints['desktop-identity-commit'] = {'immutable': 'ordinary identity overlay'}
        self.frame_calls = []
        self.flow.preloaded_frame = self.frame
        self.group, = correction_groups(discover_correction_hints(self.flow.sources, self.base), self.flow.sources, self.base)
        self.key = 'desktop-identity-correction-7'

    def tearDown(self):
        for mocked in reversed(getattr(self, 'evidence_patches', [])):
            mocked.stop()
        fixtures.GeminiWriterRecovery.tearDown(self)

    def frame(self, episode, seconds):
        self.frame_calls.append((episode, seconds))
        path = self.root / f'frame-{episode}-{seconds}.png'
        if not path.exists():
            path.write_bytes(PNG)
        return {'episode': episode, 'timeSeconds': seconds, 'path': str(path),
            'sha256': writer.media.sha256(path), 'videoSha256': self.video['sha256']}

    def decision(self, attempt=0, *, unresolved=False, global_name=False):
        scoped, frames, _ = runtime._evidence_frames(self.flow, self.group, attempt)
        card = next(frame for frame in frames if frame['episode'] == 1)
        target = next(frame for frame in frames if frame['episode'] == 7)
        rows = []
        for occurrence in scoped['occurrences']:
            positions = [row['start'] for row in scoped['occurrences'] if row['field'] == occurrence['field']]
            phone = occurrence['start'] == min(positions)
            rows.append({'occurrenceId': occurrence['occurrenceId'],
                'canonicalName': '赵思思' if phone else '林小雨',
                'evidence': ([{'frameId': target['frameId'], 'quote': '电话字幕赵思思'}] if phone else
                    [{'frameId': card['frameId'], 'quote': '姓名字卡林小雨'},
                     {'frameId': target['frameId'], 'quote': '相同人物在房间醒来'}])})
        decision = {'groupId': scoped['id'], 'resolution': 'contextual_people', 'canonicalName': '',
            'evidence': [{'frameId': target['frameId'], 'quote': '目标原片场景'}],
            'reason': '合成测试：保留真实电话提及与否定，仅处理房间人物。', 'occurrences': rows}
        if unresolved:
            decision.update(resolution='unresolved', occurrences=[], evidence=[])
        if global_name:
            decision.update(resolution='same_person', canonicalName='林小雨', occurrences=[],
                evidence=[{'frameId': card['frameId'], 'quote': '姓名字卡林小雨'}])
        return {'decisions': [decision]}

    def resolve(self, *results):
        with patch('urllib.request.build_opener', side_effect=[self.opener(reply(result=row)) for row in results]):
            runtime.resolve_corrections(self.flow)

    def no_http(self, code=None):
        with patch('urllib.request.build_opener', side_effect=AssertionError('No new HTTP authorized')):
            if code:
                with self.assertRaises(RunnerError) as error:
                    runtime.resolve_corrections(self.flow)
                self.assertEqual(error.exception.code, code)
            else:
                runtime.resolve_corrections(self.flow)

    def resume_through_empty_run(self):
        old_context, old_flow = self.context, self.flow
        old = {'request': deepcopy(old_context.request), 'checkpoints': deepcopy(old_context.checkpoints),
            'state': {**old_context.store.get(old_context.run_id), 'status': 'failed', 'quiescent': True}}
        middle_request = deepcopy(old['request'])
        middle_request['input'].update(resumeFromRunId=old_context.run_id,
            previousInputFingerprint=old['request']['inputFingerprint'])
        middle_request['inputFingerprint'] = v.digest(middle_request['input'])
        middle = {'request': middle_request, 'checkpoints': {}, 'state': {
            'runId': 'd' * 32, 'jobId': old_context.request['jobId'],
            'inputFingerprint': middle_request['inputFingerprint'], 'executionId': 'f' * 32,
            'status': 'failed', 'quiescent': True, 'sessions': {}}}
        archives = {old_context.run_id: old, 'd' * 32: middle}
        context = fixtures.Context(self.root)
        context.run_id, context.execution_id = 'a' * 32, 'b' * 32
        context.request = deepcopy(middle_request)
        context.request['input'].update(resumeFromRunId='d' * 32,
            previousInputFingerprint=middle_request['inputFingerprint'])
        context.request['inputFingerprint'] = v.digest(context.request['input'])
        context.draft_source_run_id = 'd' * 32
        current_get = context.store.get
        context.store = SimpleNamespace(
            get=lambda run: current_get(run) if run == context.run_id else deepcopy(archives[run]['state']),
            request=lambda run: deepcopy(context.request) if run == context.run_id else deepcopy(archives[run]['request']),
            require_job_not_deleted=lambda job: None,
            load_checkpoint=lambda run, key: context.load_checkpoint(key) if run == context.run_id
                else deepcopy(archives[run]['checkpoints'].get(key)))
        self.context = context
        self.flow = writer.GeminiDesktopWorkflow(context)
        self.flow.sources, self.flow.videos = deepcopy(old_flow.sources), deepcopy(old_flow.videos)
        self.flow.bodies, self.flow.body_records = deepcopy(self.base), {7: {'old': 7}, 8: {'old': 8}}
        self.flow.notes = deepcopy(old_flow.notes)
        self.flow.preloaded_frame = self.frame
        for client in old_context.clients:
            client.close()
        return archives

    def test_full_target_video_plus_original_images_only_exact_spans_change(self):
        original_checkpoints = deepcopy(self.context.checkpoints)
        before_notes = deepcopy(self.flow.notes)
        self.resolve(self.decision())
        self.assertEqual(self.context.calls, 1)
        self.assertEqual(self.flow.bodies[7]['summary'][:20], self.base[7]['summary'][:20].replace('。赵思思', '。林小雨'))
        for field in runtime.identity.BODY_FIELDS:
            self.assertEqual(self.flow.bodies[7][field].count('赵思思'), 1)
            self.assertEqual(self.flow.bodies[7][field].count('林小雨'), 1)
        self.assertIn('电话中对方否认', self.flow.bodies[7]['synopsis'])
        self.assertEqual(self.flow.bodies[8], self.base[8])
        self.assertEqual(self.flow.notes, before_notes)
        self.assertEqual(self.flow.bodies[7]['notes'], self.base[7]['notes'])
        for key, value in original_checkpoints.items():
            self.assertEqual(self.context.checkpoints[key], value)
        parts = self.requests[0]['contents'][0]['parts']
        self.assertEqual(base64.b64decode(parts[0]['inlineData']['data']), Path(self.video['path']).read_bytes())
        self.assertEqual(parts[0]['inlineData']['mimeType'], 'video/mp4')
        self.assertTrue(all(part['inlineData']['mimeType'] == 'image/png' for part in parts[1:-1]))
        self.assertIn((1, 2.), self.frame_calls)
        self.assertTrue(any(ep == 7 and second > 80 for ep, second in self.frame_calls))
        saved = self.context.checkpoints[self.key]
        self.assertTrue(self.flow.restore_session_valid(saved['proof']['sessionSummary'], saved['receipt'], saved['afterBody'], saved['proof']['runId']))
        self.assertEqual(json.loads((self.flow.root / 'episodes/7.json').read_text()), self.flow.bodies[7])

    def test_committed_overlay_replays_without_http_and_original_body_checkpoint_stays_unchanged(self):
        self.resolve(self.decision())
        after = deepcopy(self.flow.bodies[7])
        self.flow.bodies = deepcopy(self.base)
        self.no_http()
        self.assertEqual(self.flow.bodies[7], after)
        self.no_http()  # Already installed on the same in-memory flow.
        self.assertEqual(self.context.calls, 1)
        self.assertEqual(sum(row['type'] == 'identity-attribution-correction' for row in self.flow.repairs), 1)

    def test_committed_ancestor_overlay_crosses_empty_intermediate_run_without_http(self):
        self.resolve(self.decision())
        expected = deepcopy(self.flow.bodies[7])
        self.resume_through_empty_run()
        self.no_http()
        self.assertEqual(self.context.calls, 0)
        self.assertEqual(self.flow.bodies[7], expected)

    def test_failed_ancestor_request_counts_toward_second_and_final_attempt(self):
        with patch('urllib.request.build_opener', return_value=self.opener(reply('MAX_TOKENS'))):
            with self.assertRaises(RunnerError):
                runtime.resolve_corrections(self.flow)
        self.resume_through_empty_run()
        self.resolve(self.decision(1))
        self.assertEqual(self.context.calls, 1)
        self.assertEqual(self.context.checkpoints[self.key]['requestsUsed'], 2)

    def test_altered_ancestor_input_fingerprint_cannot_restore(self):
        self.resolve(self.decision())
        archives = self.resume_through_empty_run()
        archives['d' * 32]['request']['input']['previousInputFingerprint'] = '0' * 64
        self.no_http('DESKTOP_IDENTITY_CORRECTION_INVALID')

    def test_frozen_pending_proof_survives_interruption_without_repeating_call(self):
        checkpoint = self.context.checkpoint
        def interrupt_before_commit(key, value):
            if key == self.key and value['status'] == 'committed':
                raise RuntimeError('synthetic process crash before committed checkpoint')
            checkpoint(key, value)
        with patch.object(self.context, 'checkpoint', side_effect=interrupt_before_commit), self.assertRaises(RuntimeError):
            self.resolve(self.decision())
        self.assertEqual(self.context.checkpoints[self.key]['status'], 'pending')
        self.assertIsNotNone(self.context.checkpoints[self.key]['proof'])
        self.no_http()
        self.assertEqual(self.context.calls, 1)
        self.assertEqual(self.context.checkpoints[self.key]['status'], 'committed')

    def test_durable_commit_survives_interruption_before_body_install(self):
        with patch.object(runtime, '_install', side_effect=RuntimeError('synthetic install crash')), self.assertRaises(RuntimeError):
            self.resolve(self.decision())
        self.assertEqual(self.flow.bodies, self.base)
        self.no_http()
        self.assertEqual(self.context.calls, 1)

    def test_two_unresolved_calls_exhaust_budget_across_resume(self):
        with self.assertRaises(RunnerError):
            self.resolve(self.decision(0, unresolved=True), self.decision(1, unresolved=True))
        self.assertEqual(self.context.calls, 2)
        self.assertEqual(self.context.checkpoints[self.key]['requestsUsed'], 2)
        self.no_http('DESKTOP_IDENTITY_CORRECTION_UNRESOLVED')
        self.assertEqual(self.flow.bodies, self.base)

    def test_retained_phone_name_needs_target_evidence_but_not_a_name_card(self):
        raw = self.decision()
        for row in raw['decisions'][0]['occurrences']:
            if row['canonicalName'] == '赵思思':
                row['evidence'][0]['quote'] = '电话中对方否认，当前画面人物仍在听电话。'
        self.resolve(raw)
        for field in runtime.identity.BODY_FIELDS:
            self.assertEqual(self.flow.bodies[7][field].count('赵思思'), 1)
            self.assertEqual(self.flow.bodies[7][field].count('林小雨'), 1)

    def test_retained_name_without_target_frame_is_still_rejected(self):
        results = []
        for attempt in range(2):
            raw = self.decision(attempt)
            name_frame = next(row for row in raw['decisions'][0]['occurrences']
                if row['canonicalName'] == '林小雨')['evidence'][0]
            for row in raw['decisions'][0]['occurrences']:
                if row['canonicalName'] == '赵思思':
                    row['evidence'] = [deepcopy(name_frame)]
            results.append(raw)
        with self.assertRaises(RunnerError):
            self.resolve(*results)
        self.no_http('DESKTOP_IDENTITY_CORRECTION_UNRESOLVED')
        self.assertEqual(self.flow.bodies, self.base)

    def test_changed_name_still_needs_its_source_name_quote(self):
        results = []
        for attempt in range(2):
            raw = self.decision(attempt)
            for row in raw['decisions'][0]['occurrences']:
                if row['canonicalName'] == '林小雨':
                    row['evidence'] = [row['evidence'][-1]]
            results.append(raw)
        with self.assertRaises(RunnerError):
            self.resolve(*results)
        self.no_http('DESKTOP_IDENTITY_CORRECTION_UNRESOLVED')
        self.assertEqual(self.flow.bodies, self.base)

    def rejected_paid_calls(self):
        results = [self.decision(0), self.decision(1)]
        with patch.object(runtime, '_proof_valid', side_effect=runtime._invalid('synthetic old validator bug')):
            with self.assertRaises(RunnerError):
                self.resolve(*results)
        saved = self.context.checkpoints[self.key]
        self.assertEqual(saved['requestsUsed'], 2)
        self.assertIsNone(saved['proof'])
        self.assertEqual([row['status'] for row in saved['attempts']], ['rejected', 'rejected'])
        return results[-1]

    def test_completed_rejected_response_replays_after_validator_fix_without_http(self):
        last_result = self.rejected_paid_calls()
        original_sessions = deepcopy(self.context.sessions)
        errors = deepcopy(self.context.checkpoints[self.key]['errors'])
        self.no_http()
        saved = self.context.checkpoints[self.key]
        self.assertEqual(self.context.calls, 2)
        self.assertEqual(saved['requestsUsed'], 2)
        self.assertEqual(saved['status'], 'committed')
        self.assertEqual(saved['errors'], errors)
        self.assertEqual([row['status'] for row in saved['attempts']], ['rejected', 'rejected'])
        self.assertEqual(saved['evidenceRepair']['originalDisposition'], 'rejected')
        self.assertEqual(saved['proof']['decision'], last_result['decisions'][0])
        self.assertEqual(self.context.sessions, original_sessions)
        self.assertTrue(self.flow.restore_session_valid(saved['proof']['sessionSummary'],
            saved['receipt'], saved['afterBody'], saved['proof']['runId']))

    def test_rejected_ancestor_response_crosses_empty_run_without_new_http(self):
        self.rejected_paid_calls()
        self.resume_through_empty_run()
        self.no_http()
        self.assertEqual(self.context.calls, 0)
        saved = self.context.checkpoints[self.key]
        self.assertEqual(saved['requestsUsed'], 2)
        self.assertEqual(saved['status'], 'committed')
        for field in runtime.identity.BODY_FIELDS:
            self.assertEqual(saved['afterBody'][field].count('赵思思'), 1)
            self.assertEqual(saved['afterBody'][field].count('林小雨'), 1)

    def test_rejected_response_recovery_does_not_allow_contextual_name_claims(self):
        results = []
        for attempt in range(2):
            raw = self.decision(attempt)
            raw['decisions'][0]['nameClaims'] = [{'variant': '林小雨',
                'evidence': deepcopy(raw['decisions'][0]['occurrences'][1]['evidence'])}]
            results.append(raw)
        with self.assertRaises(RunnerError):
            self.resolve(*results)
        self.no_http('DESKTOP_IDENTITY_CORRECTION_UNRESOLVED')
        self.assertEqual(self.context.calls, 2)
        self.assertEqual(self.flow.bodies, self.base)

    def test_rejected_response_recovery_keeps_native_provenance_mandatory(self):
        self.rejected_paid_calls()
        saved = deepcopy(self.context.checkpoints[self.key])
        session = saved['attempts'][-1]['session']
        source = deepcopy(self.context.sessions[session])
        mutations = [
            lambda: self.context.checkpoints[self.key]['attempts'][-1].__setitem__('requestPrompt', 'forged'),
            lambda: self.context.checkpoints[self.key]['attempts'][-1].__setitem__('schemaSha256', '0' * 64),
            lambda: self.context.sessions[session]['result']['decisions'][0].__setitem__('reason', 'forged'),
            lambda: self.context.sessions[session]['responseDiagnostics'].__setitem__('nativeSTOPObserved', False),
        ]
        for mutate in mutations:
            self.context.checkpoints[self.key] = deepcopy(saved)
            self.context.sessions[session] = deepcopy(source)
            mutate()
            self.no_http('DESKTOP_IDENTITY_CORRECTION_INVALID')
        self.assertEqual(self.context.calls, 2)
        self.assertEqual(self.flow.bodies, self.base)

    def test_coherently_truncated_ledger_cannot_erase_real_requests(self):
        with self.assertRaises(RunnerError):
            self.resolve(self.decision(0, unresolved=True), self.decision(1, unresolved=True))
        saved = self.context.checkpoints[self.key]
        saved['requestsUsed'] = 1
        saved['attempts'] = saved['attempts'][:1]
        self.no_http('DESKTOP_IDENTITY_CORRECTION_INVALID')

    def test_deleted_checkpoint_cannot_erase_real_call_or_skip_by_removing_hint(self):
        self.resolve(self.decision())
        self.context.checkpoints.pop(self.key)
        self.flow.bodies = deepcopy(self.base)
        self.flow.bodies[8]['notes'] = []
        self.no_http('DESKTOP_IDENTITY_CORRECTION_INVALID')

    def test_failed_actual_transport_consumes_allowance(self):
        with patch('urllib.request.build_opener', return_value=self.opener(reply('MAX_TOKENS'))):
            with self.assertRaises(RunnerError):
                runtime.resolve_corrections(self.flow)
        self.assertEqual(self.context.calls, 1)
        self.assertEqual(self.context.checkpoints[self.key]['requestsUsed'], 1)
        self.resolve(self.decision(1))
        self.assertEqual(self.context.calls, 2)

    def test_safety_refusal_is_terminal_and_cannot_restart_on_resume(self):
        with patch('urllib.request.build_opener', return_value=self.opener(reply('SAFETY'))):
            with self.assertRaises(RunnerError):
                runtime.resolve_corrections(self.flow)
        self.no_http('DESKTOP_IDENTITY_CORRECTION_UNRESOLVED')
        self.assertEqual(self.context.calls, 1)

    def test_reserved_unknown_request_is_not_resent(self):
        with patch.object(self.flow, '_ask_native', side_effect=RuntimeError('synthetic crash before return')), self.assertRaises(RuntimeError):
            runtime.resolve_corrections(self.flow)
        saved = self.context.checkpoints[self.key]
        self.assertEqual(saved['requestsUsed'], 1)
        self.assertEqual(saved['attempts'][0]['status'], 'reserved')
        self.no_http('DESKTOP_IDENTITY_CORRECTION_INVALID')

    def test_global_name_decision_is_not_accepted(self):
        with self.assertRaises(RunnerError):
            self.resolve(self.decision(0, global_name=True), self.decision(1, global_name=True))
        self.assertEqual(self.flow.bodies, self.base)

    def test_tampered_prompt_scope_decision_counter_and_body_are_rejected(self):
        self.resolve(self.decision())
        saved = deepcopy(self.context.checkpoints[self.key])
        for mutate in [
            lambda x: x['proof'].__setitem__('requestPrompt', x['proof']['requestPrompt'] + 'forged'),
            lambda x: x['proof']['group']['occurrences'][0].__setitem__('start', 1),
            lambda x: x['proof']['decision'].__setitem__('resolution', 'same_person'),
            lambda x: x.__setitem__('requestsUsed', 0),
            lambda x: x['afterBody'].__setitem__('summary', x['afterBody']['summary'] + '新剧情'),
        ]:
            self.context.checkpoints[self.key] = deepcopy(saved)
            self.flow.bodies = deepcopy(self.base)
            mutate(self.context.checkpoints[self.key])
            self.no_http('DESKTOP_IDENTITY_CORRECTION_INVALID')

    def test_target_video_actual_receipt_and_original_image_bytes_must_match(self):
        self.resolve(self.decision())
        saved = deepcopy(self.context.checkpoints[self.key])
        session = saved['proof']['session']
        source = deepcopy(self.context.sessions[session])
        for key, value in [('episode', 8), ('videoSHA256', '0' * 64), ('videoIncluded', False)]:
            self.context.sessions[session] = deepcopy(source)
            self.context.sessions[session]['nativeVideoReceipt'][key] = value
            self.flow.bodies = deepcopy(self.base)
            self.no_http('DESKTOP_IDENTITY_CORRECTION_INVALID')
        self.context.sessions[session] = source
        Path(saved['proof']['frames'][0]['path']).write_bytes(PNG + b'tampered')
        self.no_http('DESKTOP_IDENTITY_CORRECTION_INVALID')

    def test_source_or_trigger_note_change_cannot_reuse_frozen_decision(self):
        self.resolve(self.decision())
        self.flow.bodies = deepcopy(self.base)
        self.flow.bodies[8]['notes'][0] += '追加说明'
        self.no_http('DESKTOP_IDENTITY_CORRECTION_INVALID')

    def test_no_hints_and_nonoriginal_workflows_make_no_requests(self):
        self.flow.bodies[8]['notes'] = []
        self.no_http()
        self.flow.bodies = deepcopy(self.base)
        self.flow.kind = 'replacement'
        self.no_http()
        self.assertEqual(self.context.calls, 0)


if __name__ == '__main__':
    unittest.main()
