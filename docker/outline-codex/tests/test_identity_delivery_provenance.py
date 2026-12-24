"""Source-bound identity delivery projection using synthetic native HTTP receipts.

Only the HTTP endpoint is a local fixture. Actual native request/response,
proof, media SHA, ancestor and deterministic body replay validators execute.
"""
from copy import deepcopy
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import desktop_identity_conflicts as identity
import test_gemini_writer_retry as fixtures
from test_gemini_scoped_identity_receipts import PNG
from test_gemini_writer_retry import body, reply, writer, v, RunnerError


class IdentityDeliveryProvenance(unittest.TestCase):
    setUp = fixtures.GeminiWriterRecovery.setUp
    tearDown = fixtures.GeminiWriterRecovery.tearDown
    opener = fixtures.GeminiWriterRecovery.opener

    def prepare_commit(self):
        self.flow.expected = [1, 2]
        self.flow.videos[1]['durationSeconds'] = 5.
        self.flow.sources = {1: {'persons': [
            {'name': name, 'description': '合成来源', 'nameEvidence': '00:01 字卡“' + name + '”'}
            for name in ('林晴', '林睛')]}}
        self.flow.bodies = {1: body(), 2: {**body(), 'episode': 2}}
        self.flow.bodies[1]['summary'] = '林晴和林睛' + '甲' * 45
        self.flow.bodies[1]['notes'] = ['旧备注“林睛”保持原文。']
        self.before = deepcopy(self.flow.bodies)
        def frame(episode, seconds):
            path = self.root / (str(episode) + '-' + str(seconds) + '.png')
            path.write_bytes(PNG)
            return {'episode': episode, 'timeSeconds': seconds, 'path': str(path),
                'sha256': writer.media.sha256(path), 'videoSha256': self.video['sha256']}
        self.flow.preloaded_frame = frame
        original_ask = self.flow.ask_agent
        def ask(stage, prompt, schema, images):
            material = json.loads(prompt.split('<identity_material>\n')[1].split('\n</identity_material>')[0])
            decisions = [{'groupId': group['id'], 'resolution': 'same_person',
                'canonicalName': '林晴', 'evidence': [{'frameId': group['allowedFrameIds'][0], 'quote': '林晴'}],
                'reason': '合成原图字卡辨认', 'occurrences': []} for group in material['suspectedConflicts']]
            with patch('urllib.request.build_opener', return_value=self.opener(reply(result={'decisions': decisions}))):
                return original_ask(stage, prompt, schema, images=images)
        self.flow.ask_agent = ask
        self.flow.resolve_identity_conflicts()
        self.assertEqual(self.context.calls, 1)
        self.commit = deepcopy(self.context.checkpoints['desktop-identity-commit'])
        self.proof = deepcopy(self.commit['record']['groupProofs'][0])
        self.source_run = self.context.run_id
        self.source_session = self.proof['session']
        self.after = deepcopy(self.flow.bodies)

    def resume(self, *, keep_commit=True, current_commit=False):
        old_context, old_flow = self.context, self.flow
        old = {'request': deepcopy(old_context.request), 'checkpoints': deepcopy(old_context.checkpoints),
            'state': {**old_context.store.get(old_context.run_id), 'status': 'failed', 'quiescent': True}}
        middle_request = deepcopy(old['request'])
        middle_request['input'].update(resumeFromRunId=old_context.run_id,
            previousInputFingerprint=old['request']['inputFingerprint'])
        middle_request['inputFingerprint'] = v.digest(middle_request['input'])
        self.middle_run = 'd' * 32
        middle = {'request': middle_request,
            'checkpoints': {'desktop-identity-commit': deepcopy(self.commit)} if keep_commit else {},
            'state': {'runId': self.middle_run, 'jobId': old_context.request['jobId'],
                'inputFingerprint': middle_request['inputFingerprint'], 'executionId': 'f' * 32,
                'status': 'completed', 'quiescent': True, 'sessions': {}}}
        self.archives = {self.source_run: old, self.middle_run: middle}
        context = fixtures.Context(self.root)
        context.run_id, context.execution_id = 'a' * 32, 'b' * 32
        context.request = deepcopy(middle_request)
        context.request['input'].update(resumeFromRunId=self.middle_run,
            previousInputFingerprint=middle_request['inputFingerprint'])
        context.request['inputFingerprint'] = v.digest(context.request['input'])
        context.draft_source_run_id = self.middle_run
        current_get = context.store.get
        context.store = SimpleNamespace(
            get=lambda run: current_get(run) if run == context.run_id else deepcopy(self.archives[run]['state']),
            request=lambda run: deepcopy(context.request) if run == context.run_id else deepcopy(self.archives[run]['request']),
            require_job_not_deleted=lambda job: None,
            load_checkpoint=lambda run, key: context.load_checkpoint(key) if run == context.run_id
                else deepcopy(self.archives[run]['checkpoints'].get(key)))
        if current_commit:
            context.checkpoints['desktop-identity-commit'] = deepcopy(self.commit)
        self.context = context
        self.flow = writer.GeminiDesktopWorkflow(context)
        self.flow.sources, self.flow.videos = deepcopy(old_flow.sources), deepcopy(old_flow.videos)
        self.flow.expected = [1, 2]
        self.flow.bodies = deepcopy(self.before)
        self.flow.notes = {ep: deepcopy(value['notes']) for ep, value in self.before.items()}
        self.flow.preloaded_frame = old_flow.preloaded_frame
        for client in old_context.clients:
            client.close()

    def no_new_model(self):
        return patch.object(self.context, 'reserve_model_call', side_effect=AssertionError('New model call forbidden'))

    def assert_projected(self):
        expected = {'reusedFromRunId': self.middle_run, 'originalRunId': self.source_run}
        for value in (self.flow.body_records[1], self.flow.sessions[self.source_session]):
            self.assertEqual({key: value[key] for key in expected}, expected)
        self.assertEqual(self.flow.bodies, self.after)
        self.assertEqual(self.flow.notes[1], self.before[1]['notes'])
        self.assertEqual(self.context.calls, 0)

    def test_current_run_commit_keeps_current_execution_without_inherited_owner_flags(self):
        self.prepare_commit()
        for value in (self.commit['bodies']['1']['receipt'], self.commit['bodies']['1']['session']):
            self.assertNotIn('reusedFromRunId', value)
            self.assertNotIn('originalRunId', value)
            if 'executionId' in value:
                self.assertEqual(value['executionId'], self.context.execution_id)
        self.assertEqual(self.commit['bodies']['1']['originRunId'], self.source_run)

    def test_fresh_commit_from_historical_proof_projects_both_public_copies(self):
        self.prepare_commit()
        self.resume(keep_commit=False)
        archives_before = deepcopy(self.archives)
        proofs = deepcopy(self.commit['record']['groupProofs'])
        accepted = [identity.validate_scoped_group(proof['decision'], proof['group'],
            self.before, proof['frames']) for proof in proofs]
        raw = self.archives[self.source_run]['state']['sessions'][self.source_session]['result']
        prompt = self.proof['requestPrompt']
        material = json.loads(prompt.split('<identity_material>\n')[1].split('\n</identity_material>')[0])
        with self.no_new_model(), patch('urllib.request.build_opener', side_effect=AssertionError('New HTTP forbidden')):
            self.flow.commit_identity_resolutions(material, accepted, proofs, [], [self.source_session],
                raw, self.source_session)
        self.assert_projected()
        saved = self.context.checkpoints['desktop-identity-commit']
        self.assertEqual(saved['bodies']['1']['originRunId'], self.source_run)
        self.assertEqual(saved['record']['groupProofs'], proofs)
        self.assertEqual(self.archives, archives_before)
        self.assertEqual(self.flow.sessions[self.source_session]['completedAt'], self.proof['sessionSummary']['completedAt'])

    def test_restore_legacy_commit_uses_proof_owner_and_preserves_body_time_notes_and_http(self):
        self.prepare_commit()
        self.resume()
        archives_before = deepcopy(self.archives)
        with self.no_new_model(), patch('urllib.request.build_opener', side_effect=AssertionError('New HTTP forbidden')):
            self.flow.write_batch([1])
        self.assert_projected()
        self.assertEqual(self.flow.body_records[1]['completedAt'], self.commit['bodies']['1']['receipt']['completedAt'])
        self.assertEqual(self.flow.sessions[self.source_session]['completedAt'], self.proof['sessionSummary']['completedAt'])
        self.assertEqual(self.archives, archives_before)

    def test_same_run_checkpoint_can_hold_genuine_historical_proof(self):
        self.prepare_commit()
        self.resume(current_commit=True)
        with self.no_new_model():
            _, origin = self.flow.identity_commit_checkpoint()
            self.assertIsNone(origin)
            self.flow.write_batch([1])
        self.assert_projected()

    def test_payload_owner_cannot_substitute_checkpoint_owner(self):
        self.prepare_commit()
        self.resume()
        self.archives[self.middle_run]['checkpoints']['desktop-identity-commit']['bodies']['1']['originRunId'] = self.middle_run
        with self.no_new_model(), self.assertRaises(RunnerError) as error:
            self.flow.identity_commit_checkpoint()
        self.assertEqual(error.exception.code, 'DESKTOP_IDENTITY_RECOVERY_INVALID')
        self.assertEqual(self.flow.bodies, self.before)

    def test_changed_real_native_response_is_rejected_before_restore(self):
        self.prepare_commit()
        self.resume()
        self.archives[self.source_run]['state']['sessions'][self.source_session]['result']['decisions'][0]['canonicalName'] = '伪造名'
        with self.no_new_model(), self.assertRaises(RunnerError) as error:
            self.flow.identity_commit_checkpoint()
        self.assertEqual(error.exception.code, 'DESKTOP_IDENTITY_RECOVERY_INVALID')
        self.assertEqual(self.flow.bodies, self.before)

    def test_broken_ancestor_fingerprint_cannot_project_valid_proof(self):
        self.prepare_commit()
        self.resume()
        self.archives[self.middle_run]['request']['input']['previousInputFingerprint'] = '0' * 64
        with self.no_new_model(), self.assertRaises(RunnerError):
            self.flow.identity_commit_checkpoint()
        self.assertEqual(self.flow.bodies, self.before)

    def test_matching_unrelated_run_cannot_be_claimed_as_original_owner(self):
        self.prepare_commit()
        self.resume()
        foreign = '9' * 32
        self.archives[foreign] = deepcopy(self.archives[self.source_run])
        self.archives[foreign]['state']['runId'] = foreign
        with self.no_new_model(), self.assertRaises(RunnerError):
            self.flow.identity_delivery_provenance(foreign)
        self.assertEqual(self.context.calls, 0)


if __name__ == '__main__':
    unittest.main()
