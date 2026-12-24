import copy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import validation as v
import test_workflow as fixtures
from run_store import RunCancelled
from workflow import Workflow, WorkflowBlocked
from test_pending_review import next_revision


class RecoveryProgressTests(unittest.TestCase):
    setUp = fixtures.WorkflowTests.setUp
    tearDown = fixtures.WorkflowTests.tearDown

    def approved_then_blocked(self):
        workflow = Workflow(self.ctx, self.client)
        with patch.object(workflow, "make_core", side_effect=WorkflowBlocked("core not yet approved")):
            result = workflow.run()
        self.assertEqual("needs_review", result["status"])
        self.assertFalse(result["receipt"]["passed"])
        return workflow, result["receipt"]["recoveryProgress"]

    def test_needs_review_receipt_reports_only_durably_approved_episodes(self):
        workflow, progress = self.approved_then_blocked()
        self.assertEqual([1], progress["approvedEpisodes"])
        self.assertEqual(workflow.content_binding, progress["contentBinding"])
        self.assertEqual(v.digest({"kind": "original", "input": self.ctx.request["input"]}),
                         progress["sourceFingerprint"])
        # Even a complete, long enough preview does not establish approval.
        workflow.passes.clear()
        self.assertTrue(workflow.preview()["episodes"])
        self.assertEqual([], workflow.recovery_progress()["approvedEpisodes"])

    def test_pending_revocation_excludes_the_old_saved_approval(self):
        workflow, _ = self.approved_then_blocked()
        old_pass = copy.deepcopy(workflow.passes[0])
        workflow.save_pending_body(workflow.approved[0], writer_session="body-1")
        # Independently check the durable revocation even if memory is stale.
        workflow.passes.append(old_pass)
        self.assertEqual([], workflow.recovery_progress()["approvedEpisodes"])

    def test_corrupt_hash_length_pass_binding_or_pending_cannot_purchase_retry(self):
        workflow, _ = self.approved_then_blocked()
        approved_key, pending_key = workflow.body_key(1), workflow.pending_body_key(1)
        original = copy.deepcopy(self.ctx.checkpoints)
        changes = [
            lambda: self.ctx.checkpoints[approved_key].update(binding="wrong"),
            lambda: self.ctx.checkpoints[approved_key].update(sha256="0" * 64),
            lambda: self.ctx.checkpoints[approved_key]["body"].update(content="short"),
            lambda: self.ctx.checkpoints[approved_key]["pass"].update(passed=False),
            lambda: self.ctx.checkpoints[pending_key].update(sha256="0" * 64),
        ]
        for change in changes:
            with self.subTest(change=changes.index(change)):
                self.ctx.checkpoints = copy.deepcopy(original)
                change()
                self.assertEqual([], workflow.recovery_progress()["approvedEpisodes"])

    def test_revisions_keep_source_identity_but_changed_runtime_cannot_reuse_passes(self):
        old, progress = self.approved_then_blocked()
        next_revision(self.ctx)
        current, resumed = self.approved_then_blocked()
        self.assertEqual(progress, resumed)
        self.ctx.runtime_identity["runtimeFingerprint"] = "e" * 64
        changed = Workflow(self.ctx, self.client)
        changed.passes = copy.deepcopy(current.passes)
        proof = changed.recovery_progress()
        self.assertNotEqual(old.content_binding, proof["contentBinding"])
        self.assertEqual(progress["sourceFingerprint"], proof["sourceFingerprint"])
        self.assertEqual([], proof["approvedEpisodes"])

    def test_matching_hashes_and_flags_do_not_make_a_short_body_valid_progress(self):
        workflow, _ = self.approved_then_blocked()
        saved = self.ctx.checkpoints[workflow.body_key(1)]
        saved["body"]["content"] = "短" * 100
        saved["sha256"] = v.digest(saved["body"])
        saved["pass"]["bodySha256"] = saved["sha256"]
        saved["pass"]["counts"] = {field: v.count(saved["body"][field]) for field in v.TARGETS}
        workflow.passes = [copy.deepcopy(saved["pass"])]
        self.assertEqual([], workflow.recovery_progress()["approvedEpisodes"])

    def test_stop_is_not_swallowed_as_an_accounting_failure(self):
        workflow, _ = self.approved_then_blocked()
        with patch.object(self.ctx, "load_checkpoint", side_effect=RunCancelled()):
            with self.assertRaises(RunCancelled):
                workflow.recovery_progress()


if __name__ == "__main__":
    unittest.main()
