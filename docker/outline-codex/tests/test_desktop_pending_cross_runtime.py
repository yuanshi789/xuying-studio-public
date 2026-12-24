"""Cross-runtime pending bodies retain their input identity and native receipt gates."""
from copy import deepcopy
from unittest.mock import patch
import unittest

import test_gemini_writer_retry as fixtures
import test_gemini_content_block as archive_fixtures
from test_gemini_writer_retry import body, reply, RunCancelled, RunnerError


class PendingBodyCrossRuntimeTests(unittest.TestCase):
    tearDown = fixtures.GeminiWriterRecovery.tearDown
    opener = fixtures.GeminiWriterRecovery.opener
    run_responses = fixtures.GeminiWriterRecovery.run_responses
    archive = archive_fixtures.GeminiContentBlockTests.archive
    resume = archive_fixtures.GeminiContentBlockTests.resume

    def setUp(self):
        fixtures.GeminiWriterRecovery.setUp(self)
        self.candidate = {**body(), 'synopsis': '事' * 179, 'notes': ['保持原始备注']}
        checkpoint = self.context.checkpoint

        def save_then_stop(key, value):
            checkpoint(key, value)
            if key == 'desktop-body-pending-1':
                self.context.cancelled = True
                raise RunCancelled()

        self.context.checkpoint = save_then_stop
        with self.assertRaises(RunCancelled):
            self.run_responses(reply(result=self.candidate))
        self.prior = self.archive()
        for client in self.context.clients:
            client.close()
        self.resume(self.prior)

    def test_valid_pending_is_restored_without_certifying_or_calling_provider(self):
        before = deepcopy(self.archives)
        with patch('urllib.request.build_opener', side_effect=AssertionError('read-only restore')):
            restored = self.flow.pending_length_body(1)
        self.assertIsNotNone(restored)
        candidate, used, checkpoint = restored
        self.assertEqual(candidate, self.candidate)
        self.assertEqual(used, 1)
        self.assertEqual(checkpoint['originRunId'], self.prior['state']['runId'])
        self.assertEqual(self.context.calls, 0)
        self.assertEqual(self.flow.body_records, {})
        self.assertEqual(self.context.checkpoints, {})
        self.assertEqual(self.archives, before)

    def test_input_job_model_and_explicit_predecessor_binding_still_required(self):
        mutations = {
            'job': lambda request: request.update(jobId='another-job'),
            'source_model': lambda request: request.update(nativeSourceModel='different-model'),
            'writer_model': lambda request: request.update(model='different-model'),
            'effort': lambda request: request.update(effort='different-effort'),
            'input_fingerprint': lambda request: request.update(inputFingerprint='0' * 64),
            'source_input': lambda request: request['input']['template'].update(sha256='0' * 64),
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                self.resume(self.prior)
                prior_request = self.archives[self.prior['state']['runId']]['request']
                self.assertTrue(self.flow.source_execution_compatible(prior_request))
                mutate(prior_request)
                if name in {'source_model', 'writer_model', 'effort'}:
                    self.assertFalse(self.flow.source_execution_compatible(prior_request))
                self.assertEqual(self.flow.desktop_checkpoint('desktop-body-pending-1'), (None, None))
        self.resume(self.prior)
        self.context.draft_source_run_id = '0' * 32
        self.assertEqual(self.flow.desktop_checkpoint('desktop-body-pending-1'), (None, None))
        self.resume(self.prior)
        self.context.store.require_job_not_deleted = lambda _job: (_ for _ in ()).throw(
            RunnerError('JOB_DELETED', 'synthetic deleted job'))
        self.assertEqual(self.flow.desktop_checkpoint('desktop-body-pending-1'), (None, None))

    def test_no_other_checkpoint_names_gain_cross_runtime_access(self):
        for key in ('desktop-body-pending', 'desktop-body-pending-1-extra',
                'desktop-body-pending-../1', 'desktop-body-pending-x',
                'desktop-body-terminal-1', 'desktop-provider-recovery', 'unrelated-key'):
            with self.subTest(key=key):
                self.archives[self.prior['state']['runId']]['checkpoints'][key] = {'foreign': True}
                self.assertEqual(self.flow.desktop_checkpoint(key), (None, None))

    def test_body_episode_and_native_result_receipt_hashes_are_not_bypassed(self):
        mutations = {
            'body_episode': lambda saved, _state: saved['body'].update(episode=2),
            'receipt_episode': lambda saved, _state: saved['receipt'].update(episode=2),
            'body_text': lambda saved, _state: saved['body'].update(content='异' * 500),
            'receipt_hash': lambda saved, _state: saved['session'].update(nativeReceiptSHA256='0' * 64),
            'request_hash': lambda saved, _state: saved['session'].update(requestHash='0' * 64),
            'session_model': lambda saved, _state: saved['session'].update(model='different-model'),
            'source_execution': lambda _saved, state: state.update(executionId='0' * 32),
            'native_result': lambda saved, state: state['sessions'][saved['receipt']['session']]['result'].update(
                synopsis='异' * 179),
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                self.resume(self.prior)
                archive = self.archives[self.prior['state']['runId']]
                mutate(archive['checkpoints']['desktop-body-pending-1'], archive['state'])
                with self.assertRaises(RunnerError) as caught:
                    self.flow.pending_length_body(1)
                self.assertEqual(caught.exception.code, 'DESKTOP_BODY_RECOVERY_BLOCKED')
                self.assertEqual(self.context.calls, 0)
                self.assertEqual(self.flow.body_records, {})

    def test_terminal_pending_candidate_cannot_be_reopened_by_runtime_change(self):
        saved = self.archives[self.prior['state']['runId']]['checkpoints']['desktop-body-pending-1']
        saved['terminalFailure'] = 'TOTAL_CALL_BUDGET'
        with self.assertRaises(RunnerError) as caught:
            self.flow.pending_length_body(1)
        self.assertEqual(caught.exception.code, 'DESKTOP_BODY_RECOVERY_BLOCKED')
        self.assertEqual(self.context.calls, 0)


if __name__ == '__main__':
    unittest.main()
