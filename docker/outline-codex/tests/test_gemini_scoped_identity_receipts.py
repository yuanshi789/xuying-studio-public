"""Native HTTP receipts remain independently verifiable after scoped identity repair."""
from copy import deepcopy
import base64
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_gemini_writer_retry as native_fixtures
from test_gemini_writer_retry import reply, writer, v
from test_identity_scoped_recovery import fixture
import desktop_identity_conflicts as identity

# 1x1 PNG used only as transport attachment, never as a production image.
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=')


class NativeScopedReceiptControls(unittest.TestCase):
    setUp = native_fixtures.GeminiWriterRecovery.setUp
    tearDown = native_fixtures.GeminiWriterRecovery.tearDown
    opener = native_fixtures.GeminiWriterRecovery.opener

    def scoped_call(self):
        self.context.run_id = 'c' * 32
        _, bodies, frames, group, decision = fixture()
        images = []
        for frame in frames:
            path = self.root / (frame['frameId'] + '.png')
            path.write_bytes(PNG)
            frame.update(path=str(path), sha256=writer.media.sha256(path))
            images.append(str(path))
        raw = {'decisions': [decision]}
        material = {'suspectedConflicts': [group], 'originalFrames': frames,
            'originalBodySha256': {str(ep): v.digest(body) for ep, body in bodies.items()}}
        prompt = '合成证据\n<identity_material>\n' + json.dumps(material, ensure_ascii=False) + '\n</identity_material>'
        with patch('urllib.request.build_opener', return_value=self.opener(reply(result=raw))):
            result, session = self.flow._ask_native('identity', prompt, identity.scoped_decision_schema(), images=images)
        proof = {'group': group, 'decision': decision, 'frames': frames,
            'session': session, 'sessionSummary': deepcopy(self.flow.sessions[session]),
            'runId': self.context.run_id, 'callResultSha256': v.digest(raw),
            'requestPrompt': self.flow.identity_request_prompt(session, prompt)}
        before = bodies[1]
        after = identity.replay_scoped_body(before, [proof])
        self.flow.identity_group_proofs = [proof]
        record = self.flow.identity_body_receipt({'episode': 1, 'session': session}, before, after, result)
        return session, record, before, after, proof

    def test_complete_http_call_replays_exact_occurrence_body(self):
        session, record, before, after, proof = self.scoped_call()
        self.assertEqual(record['derivation']['kind'], 'native-identity-scoped-patch')
        self.assertEqual(self.context.calls, 1)
        self.assertTrue(self.flow.restore_session_valid(self.flow.sessions[session], record, after, None))
        self.assertEqual(after['notes'], before['notes'])

    def test_fake_or_altered_decision_rejected_against_actual_raw_response(self):
        session, record, _, after, _ = self.scoped_call()
        record['derivation']['groupProofs'][0]['decision']['reason'] = 'altered after model response'
        self.assertFalse(self.flow.restore_session_valid(self.flow.sessions[session], record, after, None))

    def test_occurrence_ids_cannot_be_reassigned_to_different_spans(self):
        session, record, before, after, _ = self.scoped_call()
        proof = record['derivation']['groupProofs'][0]
        rows = [row for row in proof['group']['occurrences'] if row['field'] == 'summary']
        rows[0]['occurrenceId'], rows[1]['occurrenceId'] = rows[1]['occurrenceId'], rows[0]['occurrenceId']
        forged = identity.replay_scoped_body(before, [proof])
        self.assertNotEqual(forged, after)
        self.assertFalse(self.flow.identity_proof_valid(proof))
        self.assertFalse(self.flow.restore_session_valid(self.flow.sessions[session], record, forged, None))

    def test_frame_episode_metadata_is_bound_even_when_png_attachment_matches(self):
        session, record, _, after, _ = self.scoped_call()
        proof = record['derivation']['groupProofs'][0]
        proof['frames'][0]['episode'] = 9
        self.assertFalse(self.flow.identity_proof_valid(proof))
        self.assertFalse(self.flow.restore_session_valid(self.flow.sessions[session], record, after, None))

    def test_request_prompt_is_bound_to_native_receipt(self):
        session, record, _, after, _ = self.scoped_call()
        proof = record['derivation']['groupProofs'][0]
        proof['requestPrompt'] += ' forged scope'
        self.assertFalse(self.flow.identity_proof_valid(proof))
        self.assertFalse(self.flow.restore_session_valid(self.flow.sessions[session], record, after, None))

    def test_unchanged_fields_cannot_be_forged_in_before_and_after_bodies(self):
        session, record, _, after, _ = self.scoped_call()
        record['derivation']['beforeBody']['content'] = '未经模型生成的新剧情。'
        record['derivation']['beforeBodySha256'] = v.digest(record['derivation']['beforeBody'])
        after['content'] = '未经模型生成的新剧情。'
        self.assertFalse(self.flow.restore_session_valid(self.flow.sessions[session], record, after, None))

    def test_actual_call_receipt_required_for_every_group(self):
        for mutation in ('session', 'hash', 'summary', 'run'):
            with self.subTest(mutation=mutation):
                session, record, _, after, _ = self.scoped_call()
                proof = record['derivation']['groupProofs'][0]
                if mutation == 'session': proof['session'] = 'invented'
                elif mutation == 'hash': proof['callResultSha256'] = '0' * 64
                elif mutation == 'summary': proof['sessionSummary']['nativeReceiptSHA256'] = '0' * 64
                else: proof['runId'] = '0' * 32
                self.assertFalse(self.flow.restore_session_valid(self.flow.sessions[session], record, after, None))

    def test_evidence_image_must_be_bound_to_its_native_http_attachment(self):
        session, record, _, after, _ = self.scoped_call()
        proof = record['derivation']['groupProofs'][0]
        proof['frames'][0]['sha256'] = '0' * 64
        self.assertFalse(self.flow.restore_session_valid(self.flow.sessions[session], record, after, None))

    def test_body_cannot_gain_unmodeled_plot_during_restore(self):
        session, record, _, after, _ = self.scoped_call()
        altered = deepcopy(after)
        altered['summary'] += '并捡到珍宝。'
        self.assertFalse(self.flow.restore_session_valid(self.flow.sessions[session], record, altered, None))

    def test_duplicate_proof_rejected(self):
        session, record, _, after, _ = self.scoped_call()
        record['derivation']['groupProofs'].append(deepcopy(record['derivation']['groupProofs'][0]))
        self.assertFalse(self.flow.restore_session_valid(self.flow.sessions[session], record, after, None))

    def test_historical_same_job_source_keeps_verifiable_receipt(self):
        session, record, _, after, proof = self.scoped_call()
        old_run, old_execution = self.context.run_id, self.context.execution_id
        old_sessions, old_request = deepcopy(self.context.sessions), deepcopy(self.context.request)
        summary = deepcopy(self.flow.sessions[session])
        self.context.execution_id, self.context.run_id = 'd' * 32, 'e' * 32
        self.context.sessions.clear()
        self.context.store = SimpleNamespace(request=lambda run: old_request,
            get=lambda run: {'executionId': old_execution, 'sessions': old_sessions},
            require_job_not_deleted=lambda job: None)
        self.assertTrue(self.flow.restore_session_valid(summary, record, after, old_run))
        old_request['jobId'] = 'other-job'
        self.assertFalse(self.flow.restore_session_valid(summary, record, after, old_run))

    def test_frozen_historical_group_can_join_current_run_completion(self):
        session1, record, before, after, proof = self.scoped_call()
        old_execution = self.context.execution_id
        old_sessions, old_request = deepcopy(self.context.sessions), deepcopy(self.context.request)
        self.context.execution_id, self.context.run_id = 'd' * 32, 'e' * 32
        self.context.sessions.clear()
        self.context.store = SimpleNamespace(request=lambda run: old_request,
            get=lambda run: {'executionId': old_execution, 'sessions': old_sessions},
            require_job_not_deleted=lambda job: None)
        other = deepcopy(proof['decision'])
        other.update(groupId='another-group', resolution='distinct_people', occurrences=[])
        with patch('urllib.request.build_opener', return_value=self.opener(reply(result={'decisions': [other]}))):
            result2, session2 = self.flow._ask_native('identity', '合成后续回合', identity.scoped_decision_schema())
        record = self.flow.identity_body_receipt({'episode': 1, 'session': session2}, before, after, result2)
        self.assertTrue(self.flow.identity_proof_valid(proof))
        self.assertTrue(self.flow.restore_session_valid(self.flow.sessions[session2], record, after, None))

    def test_last_response_does_not_replace_earlier_group_http_proof(self):
        session1, record, before, after, proof = self.scoped_call()
        other = deepcopy(proof['decision'])
        other.update(groupId='another-group', resolution='distinct_people', occurrences=[])
        raw2 = {'decisions': [other]}
        with patch('urllib.request.build_opener', return_value=self.opener(reply(result=raw2))):
            result2, session2 = self.flow._ask_native('identity', '合成第二回合', identity.scoped_decision_schema())
        # One body's change was made by round 1; round 2 handled a different
        # group. Its completion summary must not pretend it authored round 1.
        record = self.flow.identity_body_receipt({'episode': 1, 'session': session2}, before, after, result2)
        self.assertTrue(self.flow.restore_session_valid(self.flow.sessions[session2], record, after, None))
        self.context.sessions[session1]['nativeTextReceipt']['resultSHA256'] = '0' * 64
        self.assertFalse(self.flow.restore_session_valid(self.flow.sessions[session2], record, after, None))


if __name__ == '__main__':
    unittest.main()

