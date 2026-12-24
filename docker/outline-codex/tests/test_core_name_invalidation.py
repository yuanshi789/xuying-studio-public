"""Core invalidation boundary; native name proofs are tested by their owner."""
from copy import deepcopy
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve()
BASE_TESTS = HERE.parents[2] / 'delivery-provenance-release/independent-tests'
os.environ.setdefault('OUTLINE_CORE_RECOVERY_RUNTIME', str(HERE.parents[1] / 'candidate'))
sys.path.append(str(BASE_TESTS))
import test_completed_core_recovery as fixtures
v, RunnerError = fixtures.v, fixtures.RunnerError
from desktop_core_recovery import completed_core, ERROR


class CoreNameInvalidationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.f = fixtures.Fixture(Path(self.temp.name))
        self.flow = self.f.flow
        self.before = deepcopy(self.flow.bodies)
        self.records = deepcopy(self.flow.body_records)
        self.notes = deepcopy(self.flow.notes)

    def tearDown(self):
        self.temp.cleanup()

    def change(self):
        self.flow.bodies[1]['summary'] = '将军' * 25
        bodies = [{key: self.flow.bodies[ep][key] for key in ('episode', 'summary', 'synopsis', 'content')}
            for ep in self.flow.expected]
        self.flow.body_records[1]['bodySha256'] = v.digest(bodies[0])
        self.flow.body_records[1]['completedAt'] = fixtures.stamp(10)
        proof = {'sourceRunId': fixtures.OLD, 'bodies': deepcopy(self.before),
            'bodyRecords': deepcopy(self.records), 'notes': deepcopy(self.notes),
            'proofSHA256': '7' * 64, 'beforeBodySetSHA256': v.digest(self.f.bodies),
            'afterBodySetSHA256': v.digest(bodies)}
        return bodies, proof

    def recover(self, bodies, proof):
        with patch('desktop_name_assertion_runtime.core_preimage', return_value=proof):
            return completed_core(self.flow, bodies)

    def rejects(self, bodies, proof):
        sessions, states, repairs = deepcopy(self.flow.sessions), deepcopy(self.f.states), deepcopy(self.flow.repairs)
        with self.assertRaises(RunnerError) as caught:
            self.recover(bodies, proof)
        self.assertEqual(caught.exception.code, ERROR)
        self.assertEqual(sessions, self.flow.sessions)
        self.assertEqual(states, self.f.states)
        self.assertEqual(repairs, self.flow.repairs)
        self.flow.ask_agent.assert_not_called()

    def test_verified_change_invalidates_without_projecting_old_core(self):
        bodies, proof = self.change()
        current = deepcopy((self.flow.bodies, self.flow.notes, self.flow.body_records, self.flow.sessions, self.f.states))
        self.assertIsNone(self.recover(bodies, proof))
        self.assertEqual(current, (self.flow.bodies, self.flow.notes, self.flow.body_records, self.flow.sessions, self.f.states))
        self.assertEqual(self.flow.repairs[-1]['type'], 'core-invalidated-after-name-assertion')
        self.assertEqual(self.flow.repairs[-1]['proofSHA256'], proof['proofSHA256'])
        self.flow.ask_agent.assert_not_called()

    def test_unchanged_core_keeps_existing_reuse(self):
        with patch('desktop_name_assertion_runtime.core_preimage', side_effect=AssertionError('not needed')):
            core, record = completed_core(self.flow, self.f.bodies)
        self.assertEqual(core, v.core(fixtures.core(), self.flow.expected))
        self.assertEqual(record['reusedFromRunId'], fixtures.OLD)

    def test_unverified_change_rejected(self):
        bodies, _ = self.change()
        self.rejects(bodies, None)

    def test_proof_validation_failure_not_swallowed(self):
        bodies, _ = self.change()
        with patch('desktop_name_assertion_runtime.core_preimage', side_effect=RunnerError('BAD_PROOF', 'bad', 422)):
            with self.assertRaises(RunnerError) as caught:
                completed_core(self.flow, bodies)
        self.assertEqual(caught.exception.code, ERROR)
        self.assertNotIn(fixtures.SESSION, self.flow.sessions)

    def test_wrong_preimage_bindings_rejected(self):
        bodies, proof = self.change()
        for key, value in [('sourceRunId', fixtures.ANCESTOR), ('beforeBodySetSHA256', '0' * 64),
                ('afterBodySetSHA256', '0' * 64), ('proofSHA256', 'unverified')]:
            with self.subTest(key=key):
                changed = deepcopy(proof)
                changed[key] = value
                self.rejects(bodies, changed)

    def test_public_current_body_disagreement_rejected(self):
        bodies, proof = self.change()
        self.flow.bodies[1]['summary'] = '兵士' * 25
        self.rejects(bodies, proof)

    def test_preimage_cannot_hide_changed_notes(self):
        bodies, proof = self.change()
        proof['notes'][1] = ['not original']
        self.rejects(bodies, proof)

    def test_preimage_cannot_hide_changed_receipt(self):
        bodies, proof = self.change()
        proof['bodyRecords'][1]['completedAt'] = fixtures.stamp(9)
        self.rejects(bodies, proof)

    def test_preimage_cannot_hide_changed_full_body(self):
        bodies, proof = self.change()
        proof['bodies'][1]['notes'].append('not original')
        self.rejects(bodies, proof)

    def test_old_core_source_corruption_rejected(self):
        bodies, proof = self.change()
        self.f.old['sessions'][fixtures.SESSION]['result']['characters'][0]['name'] = '伪造'
        self.rejects(bodies, proof)

    def test_old_core_schema_corruption_rejected(self):
        bodies, proof = self.change()
        self.f.old['sessions'][fixtures.SESSION]['nativeTextReceipt']['schemaSHA256'] = '0' * 64
        self.rejects(bodies, proof)

    def test_old_delivery_corruption_rejected(self):
        bodies, proof = self.change()
        self.f.old['result']['characters'][0]['name'] = '伪造'
        self.f.result_digest()
        self.rejects(bodies, proof)

    def test_old_aggregate_notes_corruption_rejected(self):
        bodies, proof = self.change()
        self.f.old['result']['notes'].append('not original')
        self.f.result_digest()
        self.rejects(bodies, proof)

    def test_old_body_file_corruption_rejected(self):
        bodies, proof = self.change()
        p = self.f.root / fixtures.OLD / 'work/episodes/1.json'
        p.write_text('{}')
        self.rejects(bodies, proof)

    def test_inherited_core_authenticated_then_invalidated(self):
        self.f.inherited()
        self.records = deepcopy(self.flow.body_records)
        bodies, proof = self.change()
        self.assertIsNone(self.recover(bodies, proof))
        self.assertNotIn(fixtures.SESSION, self.flow.sessions)

    def test_inherited_owner_corruption_rejected(self):
        self.f.inherited()
        bodies, proof = self.change()
        self.f.states[fixtures.ANCESTOR]['sessions'][fixtures.SESSION]['result']['events'][0]['event'] = '伪造'
        self.rejects(bodies, proof)

    def test_verified_old_cell_patch_also_requires_new_core(self):
        self.f.cell_patch()
        bodies, proof = self.change()
        self.assertIsNone(self.recover(bodies, proof))
        self.assertNotIn(fixtures.SESSION, self.flow.sessions)
        self.assertEqual([row['type'] for row in self.flow.repairs], ['core-invalidated-after-name-assertion'])


if __name__ == '__main__':
    unittest.main()
