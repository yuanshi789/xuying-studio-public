"""Real native receipt replay after interruption; no external model requests."""
from copy import deepcopy
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
RUNTIME = Path(os.environ.get('OUTLINE_GEMINI_WRITER_RUNTIME') or HERE.parent)
os.environ['OUTLINE_GEMINI_WRITER_RUNTIME'] = str(RUNTIME)
sys.path.insert(0, str(RUNTIME))
LOCAL_TESTS = next((parent / 'docker/outline-codex/tests' for parent in HERE.parents
    if (parent / 'docker/outline-codex/tests').is_dir()), None)
if LOCAL_TESTS is not None:
    sys.path.insert(1, str(LOCAL_TESTS))
import test_gemini_content_block as harness
from test_gemini_writer_retry import body, reply, v, RunnerError


class SafeBodyResumeDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.h = harness.GeminiContentBlockTests('test_real_native_refusal_recovers_with_one_text_only_request')
        self.h.setUp()

    def tearDown(self):
        self.h.tearDown()

    def restore(self, original, *, empty_intermediate=False):
        h = self.h
        original_sha = v.digest(original)
        h.resume(original)
        parent = original
        if empty_intermediate:
            parent = h.archive()
            h.resume(parent, ancestors={original['state']['runId']: original})
        h.flow.sources[1] = h._valid_source_observation()
        with patch('urllib.request.build_opener', side_effect=AssertionError('Paid safe result must not be sent again')):
            h.flow.write_returned_body(1)
        record = h.flow.body_records[1]
        summary = h.flow.sessions[record['session']]
        for row in (record, summary):
            self.assertEqual(row['reusedFromRunId'], parent['state']['runId'])
            self.assertEqual(row['originalRunId'], original['state']['runId'])
        self.assertEqual(record['session'], original['checkpoints']['desktop-body-safe-recovery-1']['session'])
        self.assertEqual(summary['executionId'], original['state']['executionId'])
        self.assertNotEqual(summary['executionId'], h.context.execution_id)
        self.assertTrue(h.flow.restore_session_valid(summary, record, h.flow.bodies[1], parent['state']['runId']))
        self.assertEqual(h.context.checkpoints['desktop-body-1']['receipt'], record)
        self.assertEqual(h.context.checkpoints['desktop-body-1']['session'], summary)
        self.assertEqual(h.context.calls, 0)
        self.assertEqual(v.digest(original), original_sha)
        self.assertEqual(h.context.checkpoints['desktop-body-safe-recovery-1']['transportAttempts'],
            original['checkpoints']['desktop-body-safe-recovery-1']['transportAttempts'])
        self.assertFalse(record['sourceRecovery']['imagesSent'])
        self.assertFalse(record['sourceRecovery']['videoSent'])
        return record, summary

    def test_completed_safe_body_before_body_commit_has_matching_public_provenance(self):
        self.h.safe_checkpoint_without_body_commit()
        original = self.h.archive()
        self.assertNotIn('desktop-body-1', original['checkpoints'])
        self.restore(original)
        self.assertEqual(self.h.flow.bodies[1], body())

    def test_completed_safe_body_crosses_empty_parent_without_losing_direct_parent(self):
        self.h.safe_checkpoint_without_body_commit()
        self.restore(self.h.archive(), empty_intermediate=True)
        self.assertEqual(self.h.flow.bodies[1], body())

    def test_completed_safe_length_patch_crosses_empty_parent_with_matching_receipt(self):
        before, _ = self.h.safe_patch_checkpoint_without_body_commit()
        self.restore(self.h.archive(), empty_intermediate=True)
        self.assertEqual(self.h.flow.bodies[1], {**before, 'synopsis': '事' * 200})

    def test_reused_body_record_rejects_wrong_or_missing_direct_parent(self):
        h = self.h
        h.safe_checkpoint_without_body_commit()
        original = h.archive()
        h.resume(original)
        h.flow.sources[1] = h._valid_source_observation()
        with patch('urllib.request.build_opener', side_effect=AssertionError('No new HTTP')):
            raw, session = h.flow._safe_summary_fallback(1, h.flow.returned_body_schema())
        good = deepcopy(h.flow.sessions[session])
        for bad in ({'reusedFromRunId': '9' * 32}, {'reusedFromRunId': None}, {'originalRunId': '9' * 32}):
            with self.subTest(bad=bad):
                h.flow.sessions[session] = {**deepcopy(good), **bad}
                with self.assertRaises(RunnerError):
                    h.flow.body_candidate_record(1, raw, session, raw, None)

    def test_explicit_reserved_native_session_is_used_once_and_existing_call_is_immutable(self):
        h = self.h
        session = 'gemini-identity-safe-continuity-1-abcdef123456'
        with patch('urllib.request.build_opener', return_value=h.opener(reply())):
            raw, actual = h.flow._ask_native('identity-safe-continuity-1', 'synthetic data',
                v.schema('body'), request_session=session)
        self.assertEqual(actual, session)
        original = deepcopy(h.context.sessions[session])
        with patch('urllib.request.build_opener', side_effect=AssertionError('Reserved call cannot be resent')):
            with self.assertRaisesRegex(RunnerError, '已有实际请求'):
                h.flow._ask_native('identity-safe-continuity-1', 'synthetic data',
                    v.schema('body'), request_session=session)
        self.assertEqual(h.context.sessions[session], original)
        self.assertEqual(h.context.calls, 1)

    def test_invalid_reserved_native_session_never_starts_transport(self):
        h = self.h
        with patch('urllib.request.build_opener', side_effect=AssertionError('Invalid reservation cannot start HTTP')):
            for session in ('', 'gemini-core-abcdef123456', 'gemini-identity-safe-continuity-1-nothex', 42):
                with self.subTest(session=session), self.assertRaises(RunnerError):
                    h.flow._ask_native('identity-safe-continuity-1', 'synthetic data',
                        v.schema('body'), request_session=session)
        self.assertEqual(h.context.calls, 0)


if __name__ == '__main__':
    unittest.main()
