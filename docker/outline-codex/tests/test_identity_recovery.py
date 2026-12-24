"""A retry reuses checked identity evidence, never its body approval."""
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from autonomous_workflow import AutonomousWorkflow
from workflow import WorkflowBlocked
import media_tools as media
import validation as v
import test_autonomous_workflow as fixtures
from test_pending_review import next_revision


class IdentityRecoveryTests(unittest.TestCase):
    setUp = fixtures.AutonomousWorkflowTests.setUp
    prefetch = fixtures.AutonomousWorkflowTests.prefetch

    def start(self):
        workflow = AutonomousWorkflow(self.ctx, self.client)
        workflow.prepare()
        ledger = workflow.identities([1])
        self.client.calls.clear()
        return workflow, ledger

    def test_later_revision_reuses_ledger_without_model_call_or_body_pass(self):
        _, original = self.start()
        next_revision(self.ctx)
        workflow = AutonomousWorkflow(self.ctx, self.client)
        workflow.prepare()
        restored = workflow.identities([1])
        self.assertEqual(original, restored)
        self.assertEqual([], self.client.calls)
        self.assertEqual([], workflow.passes)
        self.assertEqual([], workflow.approved)
        # A second failure must not lose the identity through another revision.
        next_revision(self.ctx)
        again = AutonomousWorkflow(self.ctx, self.client)
        again.prepare()
        self.assertEqual(original["1"], again.restore_identity(1))

    def test_relocation_revalidates_original_video_and_file_sha(self):
        _, original = self.start()
        previous_dir = self.ctx.run_dir
        next_revision(self.ctx)
        self.ctx.previous_run_dir = previous_dir
        self.ctx.run_dir = previous_dir.parent / "next-work"
        workflow = AutonomousWorkflow(self.ctx, self.client)
        workflow.prepare()
        restored = workflow.restore_identity(1)
        before = original["1"]["scenes"][0]["references"][0]
        after = restored["scenes"][0]["references"][0]
        self.assertNotEqual(before["file"], after["file"])
        self.assertTrue(Path(after["file"]).is_relative_to(self.ctx.run_dir))
        self.assertEqual(before["sha256"], media.sha256(Path(after["file"])))
        self.assertEqual({k: val for k, val in before.items() if k != "file"},
                         {k: val for k, val in after.items() if k != "file"})
        self.assertEqual([], self.client.calls)

    def test_relocated_identity_survives_real_prepare_media_and_cache_revalidation(self):
        """A new run may prepare media after ledger relocation; it must not
        replace or trust the relocated source-bound frame."""
        _, original = self.start()
        previous_dir = self.ctx.run_dir
        original_reference = original["1"]["scenes"][0]["references"][0]
        next_revision(self.ctx)
        self.ctx.previous_run_dir = previous_dir
        self.ctx.run_dir = previous_dir.parent / "next-work-with-media"
        workflow = AutonomousWorkflow(self.ctx, self.client)
        workflow.prepare()
        # The fixture's static prepare_videos response models a server that
        # keeps the source manifest immutable; bind only its working directory
        # to this new revision before running the real media preparation.
        workflow.manifest["runDir"] = str(self.ctx.run_dir)
        restored = workflow.restore_identity(1)
        relocated = restored["scenes"][0]["references"][0]
        self.assertTrue(Path(relocated["file"]).is_relative_to(self.ctx.run_dir))
        self.assertEqual(original_reference["sha256"], media.sha256(Path(relocated["file"])))
        self.prefetched.clear()
        prepared = workflow.prepare_media(1)
        self.assertEqual([1], self.prefetched)
        self.assertEqual(prepared["overview"], self.overviews[1]["overview"])
        current_frames = media.collect_frames(self.ctx.run_dir, workflow.manifest)
        self.assertTrue(any(item["sha256"] == original_reference["sha256"]
                            and item["episode"] == 1 for item in current_frames))
        self.assertEqual(original_reference["sha256"], media.sha256(Path(relocated["file"])))
        self.assertEqual([], self.client.calls)

    def test_runtime_input_and_effort_changes_invalidate_identity(self):
        self.start()
        for target, key, new in ((self.ctx.runtime_identity, "runtimeFingerprint", "d" * 64),
                                 (self.ctx.request, "effort", "medium"),
                                 (self.ctx.request["input"]["videos"][0], "sha256", "e" * 64)):
            old = target[key]
            target[key] = new
            try:
                workflow = AutonomousWorkflow(self.ctx, self.client)
                self.assertIsNone(workflow.restore_identity(1))
            finally:
                target[key] = old

    def test_tampered_ledger_is_not_reused(self):
        workflow, _ = self.start()
        self.ctx.checkpoints[workflow.identity_key(1)]["ledger"]["scenes"][0]["mode"] = "flashback"
        with self.assertRaisesRegex(WorkflowBlocked, "身份账本检查点不匹配"):
            workflow.restore_identity(1)

    def test_rehashed_wrong_episode_is_still_rejected_by_identity_validation(self):
        workflow, _ = self.start()
        saved = self.ctx.checkpoints[workflow.identity_key(1)]
        saved["ledger"]["episode"] = 2
        saved["sha256"] = v.digest({k: val for k, val in saved.items() if k != "sha256"})
        with self.assertRaises(v.InvalidOutput):
            workflow.restore_identity(1)

    def test_changed_original_frame_cannot_be_hidden_by_ledger_checkpoint(self):
        workflow, original = self.start()
        file = Path(original["1"]["scenes"][0]["references"][0]["file"])
        file.write_text("changed image")
        with self.assertRaises((ValueError, v.InvalidOutput)):
            workflow.restore_identity(1)

    def test_unknown_identity_remains_unknown_after_restore(self):
        workflow, ledger = self.start()
        row = copy.deepcopy(ledger["1"])
        row["scenes"][0]["mode"] = "unknown"
        row["unresolved"] = ["原片无法确认发话人"]
        workflow.save_identity(row)
        self.assertEqual(row, workflow.restore_identity(1))
        self.assertEqual([], workflow.passes)

    def test_approved_history_is_carried_through_retries_without_prefetch_or_model(self):
        first = AutonomousWorkflow(self.ctx, self.client)
        result = first.run()
        self.assertEqual("completed", result["status"])
        self.client.calls.clear()
        self.prefetched.clear()
        for _ in range(2):
            next_revision(self.ctx)
            workflow = AutonomousWorkflow(self.ctx, self.client)
            workflow.prepare()
            for episode in range(1, 5):
                self.assertIsNotNone(workflow.restore_body(episode))
            self.assertEqual({"1", "2", "3", "4"}, set(workflow.restored_identities))
            self.assertEqual([2, 3], [row["episode"] for row in
                workflow.identity_history(workflow.restored_identities, 4)["recentEpisodes"]])
        self.assertEqual([], self.client.calls)
        self.assertEqual([], self.prefetched)

    def test_malformed_rehashed_checkpoint_is_a_safe_workflow_failure(self):
        workflow, _ = self.start()
        saved = self.ctx.checkpoints[workflow.identity_key(1)]
        del saved["ledger"]["scenes"]
        saved["sha256"] = v.digest({k: val for k, val in saved.items() if k != "sha256"})
        with self.assertRaisesRegex(WorkflowBlocked, "检查点结构无效"):
            workflow.restore_identity(1)


if __name__ == "__main__":
    unittest.main()
