"""Shared restore validation is single-flight, isolated, and never final approval."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve()
sys.path.insert(0, os.environ.get('OUTLINE_IDENTITY_RUNTIME', str(HERE.parents[1] / 'candidate')))
sys.path.append(str(HERE.parents[2] / 'delivery-provenance-release/independent-tests'))
import test_identity_delivery_provenance as fixtures
from desktop_agent_workflow import DesktopWorkflow
from gemini_desktop_workflow import GeminiDesktopWorkflow
from run_store import RunnerError


class SharedIdentityRestoreTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.IdentityDeliveryProvenance()
        self.f.setUp()
        # This fixture creates a valid prior identity commit. The later new
        # name assertion stage has separate native-wire integration coverage.
        with patch('desktop_name_assertion_runtime.resolve_name_assertions'):
            self.f.prepare_commit()
        self.f.resume()
        self.flow = self.f.flow

    def tearDown(self):
        self.f.tearDown()

    def test_81_parallel_restores_validate_shared_commit_once(self):
        original = self.flow.identity_commit_checkpoint
        with self.f.no_new_model(), patch.object(self.flow, 'identity_commit_checkpoint', wraps=original) as checked:
            with ThreadPoolExecutor(max_workers=6) as pool:
                values = list(pool.map(lambda _: self.flow.identity_commit_for_body_restore(), range(81)))
        self.assertEqual(checked.call_count, 1)
        self.assertTrue(all(value == values[0] for value in values))
        self.assertEqual(self.f.context.calls, 0)
        values[0][0]['bodies']['1']['body']['notes'].append('private consumer edit')
        self.assertNotEqual(values[0], values[1])
        self.assertEqual(self.flow.identity_commit_for_body_restore(), values[1])

    def test_source_input_cannot_mutate_cached_copy(self):
        value = self.flow.identity_commit_for_body_restore()
        self.f.archives[self.f.middle_run]['checkpoints']['desktop-identity-commit']['bodies']['1']['body']['notes'].append('tampered')
        self.assertEqual(self.flow.identity_commit_for_body_restore(), value)
        with self.assertRaises(RunnerError):
            self.flow.identity_commit_checkpoint()

    def test_final_resolution_revalidates_native_proof_after_cache(self):
        self.flow.identity_commit_for_body_restore()
        self.flow.bodies = deepcopy(self.f.after)
        self.f.archives[self.f.source_run]['state']['sessions'][self.f.source_session]['result']['decisions'][0]['canonicalName'] = '伪造名'
        with self.f.no_new_model(), self.assertRaises(RunnerError):
            DesktopWorkflow.resolve_identity_conflicts(self.flow)

    def test_exception_is_not_cached_and_repaired_proof_is_revalidated(self):
        source = self.f.archives[self.f.source_run]['state']['sessions'][self.f.source_session]['result']
        original_source = deepcopy(source)
        source['decisions'][0]['canonicalName'] = '伪造名'
        original = self.flow.identity_commit_checkpoint
        with patch.object(self.flow, 'identity_commit_checkpoint', wraps=original) as checked:
            with self.assertRaises(RunnerError):
                self.flow.identity_commit_for_body_restore()
            source.clear(); source.update(original_source)
            self.assertIsNotNone(self.flow.identity_commit_for_body_restore()[0])
            self.assertEqual(checked.call_count, 2)

    def test_absence_is_not_cached(self):
        original = self.flow.identity_commit_checkpoint()
        with patch.object(self.flow, 'identity_commit_checkpoint', side_effect=[(None, None), original]) as checked:
            self.assertEqual(self.flow.identity_commit_for_body_restore(), (None, None))
            self.assertEqual(self.flow.identity_commit_for_body_restore(), original)
            self.assertEqual(self.flow.identity_commit_for_body_restore(), original)
            self.assertEqual(checked.call_count, 2)

    def test_new_execution_revalidates(self):
        original = self.flow.identity_commit_checkpoint
        with patch.object(self.flow, 'identity_commit_checkpoint', wraps=original) as checked:
            self.flow.identity_commit_for_body_restore()
            self.flow.ctx.execution_id = '8' * 32
            self.flow.identity_commit_for_body_restore()
        self.assertEqual(checked.call_count, 2)

    def test_new_flow_does_not_inherit_memory_cache(self):
        self.flow.identity_commit_for_body_restore()
        new = GeminiDesktopWorkflow(self.f.context)
        new.videos = deepcopy(self.flow.videos)
        new.sources = deepcopy(self.flow.sources)
        new.preloaded_frame = self.flow.preloaded_frame
        original = new.identity_commit_checkpoint
        with patch.object(new, 'identity_commit_checkpoint', wraps=original) as checked:
            self.assertEqual(new.identity_commit_for_body_restore(), self.flow.identity_commit_for_body_restore())
        self.assertEqual(checked.call_count, 1)

    def test_each_restored_body_still_checks_own_receipt(self):
        self.flow.identity_commit_for_body_restore()
        validator = self.flow.restore_session_valid
        with self.f.no_new_model(), patch.object(self.flow, 'restore_session_valid', wraps=validator) as checked:
            self.flow.write_batch([1])
        self.assertGreaterEqual(checked.call_count, 1)
        self.f.assert_projected()


if __name__ == '__main__':
    unittest.main()
