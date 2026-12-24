"""Independent negative migration checks; no production or model calls."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

import desktop_semantic_unsent_recovery as unsent
import desktop_semantic_recovery_runtime as runtime
import desktop_semantic_recovery as pure
from run_store import RunnerError
from test_semantic_unsent_recovery import make_flow, FIXTURE


class IndependentUnsentMigrationTests(unittest.TestCase):
    def setUp(self):
        self.flow, self.ledger, self.record, self.run, self.plan, self.saved = make_flow(
            json.loads(FIXTURE.read_text()))

    def test_boolean_or_integer_lookalikes_cannot_authorize_zero_http(self):
        for key, value in [('modelCalls', False), ('quiescent', 1), ('stopRequested', 0)]:
            with self.subTest(key=key):
                original = self.run[key]
                self.run[key] = value
                with self.assertRaises(RunnerError): unsent.recover(self.flow, self.ledger, self.record)
                self.run[key] = original

    def test_request_runtime_binding_required_independently_of_state(self):
        request = self.flow.ctx.store.request(self.run['runId'])
        request['expectedRuntimeFingerprint'] = '0' * 64
        with self.assertRaises(RunnerError): unsent.recover(self.flow, self.ledger, self.record)

    def test_state_change_during_reconciliation_never_returns_unsent(self):
        original = self.flow._content_block_ancestor
        calls = 0
        def read(run):
            nonlocal calls
            value = original(run)
            calls += 1
            if calls == 2:
                value = deepcopy(value)
                value['progress'] = 'changed during authentication'
            return value
        self.flow._content_block_ancestor = read
        with self.assertRaises(RunnerError): unsent.recover(self.flow, self.ledger, self.record)

    def test_retained_reservation_must_remain_first_and_unique(self):
        projected = unsent.recover(self.flow, self.ledger, self.record)
        next_record = {**deepcopy(self.record), 'runId': self.flow.ctx.run_id,
            'session': 'gemini-attribution-completion-70-' + 'f' * 12}
        self.ledger['requests'] = [next_record, projected]
        with self.assertRaises(RunnerError): unsent.validate(self.flow, self.ledger, projected)
        self.ledger['requests'] = [projected, deepcopy(projected)]
        with self.assertRaises(RunnerError):
            unsent.assert_retained_history(self.flow, {'70': self.ledger}, [(self.run['runId'], self.run)])

    def test_changed_intent_cannot_follow_proven_unsent(self):
        projected = unsent.recover(self.flow, self.ledger, self.record)
        following = deepcopy(self.record)
        following.update(status='completed', runId=self.flow.ctx.run_id,
            session='gemini-attribution-completion-70-' + 'f' * 12)
        following['tolerance'] = 11
        self.ledger['requests'] = [projected, following]
        extension = {pure.KEY: {'70': self.ledger}}
        with patch.object(runtime, 'parent_result', return_value=({}, {})), \
                patch.object(runtime, 'identity', return_value={}), patch.object(runtime, 'context'), \
                patch.object(runtime.proof, 'source', return_value={'result': {'decisions': []}}):
            with self.assertRaises(RunnerError):
                runtime.check(self.flow, {'beforeBodies': {70: {}}}, extension, {'targetEpisode': 70})

    def test_completed_prefix_forbids_another_attempt(self):
        first = deepcopy(self.record)
        first['status'] = 'completed'
        self.ledger['requests'] = [first, deepcopy(self.record)]
        extension = {pure.KEY: {'70': self.ledger}}
        with patch.object(runtime, 'parent_result', return_value=({}, {})), \
                patch.object(runtime, 'identity', return_value={}), \
                patch.object(runtime, 'context', side_effect=AssertionError('must fail before replay')):
            with self.assertRaises(RunnerError):
                runtime.check(self.flow, {'beforeBodies': {70: {}}}, extension, {'targetEpisode': 70})


if __name__ == '__main__': unittest.main()
