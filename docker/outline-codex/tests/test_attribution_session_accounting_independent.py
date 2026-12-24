"""No network: retain orphan requests and the shared attribution slot ceiling."""
from copy import deepcopy
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

sys.path.insert(0, os.environ.get('OUTLINE_IDENTITY_RUNTIME',
    str(Path(__file__).resolve().parents[1] / 'candidate')))

import desktop_attribution_verification as verification
import desktop_attribution_verification_runtime as verifier
import desktop_identity_correction_runtime as identity
import desktop_semantic_recovery_runtime as completion
from run_store import RunnerError


class AttributionSessionAccountingIndependentTests(unittest.TestCase):
    def setUp(self):
        self.current, self.prior = 'c' * 32, 'a' * 32
        self.current_request = {'input': {'resumeFromRunId': self.prior,
            'previousInputFingerprint': 'f' * 64}}
        self.previous_request = {'input': {}, 'inputFingerprint': 'f' * 64}
        self.states = {self.current: {'sessions': {}}, self.prior: {'sessions': {}}}
        store = SimpleNamespace(load_checkpoint=Mock(return_value=None),
            request=Mock(return_value=self.previous_request))
        self.flow = SimpleNamespace(ctx=SimpleNamespace(run_id=self.current, store=store),
            request=self.current_request, _content_block_run=lambda run: self.states[run],
            _ask_native=Mock(side_effect=AssertionError('No native request is allowed')))

    def assert_orphan_rejected(self, run, name, session):
        self.states[run]['sessions'][name] = session
        original = deepcopy(self.states)
        history = identity._history(self.flow)
        with self.assertRaises(RunnerError):
            completion.validate_ledgers(self.flow, {},
                {'attributionCompletion': {}, verification.KEY: {}}, history, recover=True)
        self.assertEqual(self.states, original)
        self.flow._ask_native.assert_not_called()

    def test_history_includes_current_run_before_authenticated_ancestor(self):
        self.assertEqual([run for run, _ in identity._history(self.flow)],
            [self.current, self.prior])

    def test_current_real_verification_session_without_checkpoint_or_ledger_rejected(self):
        self.assert_orphan_rejected(self.current,
            'gemini-attribution-completion-70-123456789abc',
            {'status': 'completed', 'nameAssertion': {'protocol': verification.PROTOCOL}})

    def test_ancestor_real_verification_session_without_checkpoint_or_ledger_rejected(self):
        self.assert_orphan_rejected(self.prior,
            'gemini-attribution-completion-70-abcdef012345',
            {'status': 'completed', 'nameAssertion': {'protocol': verification.PROTOCOL}})

    def test_unknown_untagged_session_before_marker_save_still_retains_slot(self):
        self.assert_orphan_rejected(self.current,
            'gemini-attribution-completion-70-012345abcdef',
            {'status': 'running', 'quiescent': False})

    def test_verification_marker_is_counted_even_without_shared_name_prefix(self):
        self.assert_orphan_rejected(self.current, 'recorded-native-session',
            {'status': 'completed', 'nameAssertion': {'protocol': verification.PROTOCOL}})

    def test_failed_real_verification_session_cannot_be_deleted_to_allow_retry(self):
        self.assert_orphan_rejected(self.prior,
            'gemini-attribution-completion-70-fedcba012345',
            {'status': 'failed', 'nameAssertion': {'protocol': verification.PROTOCOL}})

    def test_shared_budget_counts_proven_unsent_and_completed_slots(self):
        old = {'limits': {'semanticRequests': 3},
            'requests': [{'status': 'not-sent'}, {'status': 'completed'}]}
        verifier.check_budget(old, {'requests': [{'status': 'reserved'}]})
        with self.assertRaises(RunnerError):
            verifier.check_budget(old, {'requests': [
                {'status': 'failed'}, {'status': 'reserved'}]})
        with self.assertRaises(RunnerError):
            verifier.check_budget({**old, 'requests': old['requests'] + [{'status': 'failed'}]},
                {'requests': [{'status': 'reserved'}]})


if __name__ == '__main__':
    unittest.main()
