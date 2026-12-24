"""Already-written batch members reach review without preparing a shifted batch."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from autonomous_workflow import AutonomousWorkflow
import test_autonomous_workflow as fixtures


class IdentityBatchAlignmentTests(unittest.TestCase):
    setUp = fixtures.AutonomousWorkflowTests.setUp
    prefetch = fixtures.AutonomousWorkflowTests.prefetch

    def identity_batches(self):
        return [json.JSONDecoder().raw_decode(prompt.split("本批集号：", 1)[1])[0]
                for session, prompt in self.client.calls if session.startswith("identity-batch-")]

    def test_full_run_identifies_author_batches_once_and_reviews_staged_members_first(self):
        workflow = AutonomousWorkflow(self.ctx, self.client)
        result = workflow.run()
        self.assertEqual("completed", result["status"], result["issues"])
        self.assertEqual([[1, 2], [3, 4]], self.identity_batches())
        calls = [session for session, _ in self.client.calls]
        self.assertLess(calls.index("review-2-0-0"), calls.index("identity-batch-3"))
        self.assertEqual([1, 2, 3, 4], [row["episode"] for row in result["receipt"]["bodyPasses"]])

    def test_staged_member_does_not_prepare_later_video_or_identity(self):
        workflow = AutonomousWorkflow(self.ctx, self.client)
        workflow.prepare()
        ledger = workflow.identities([1])
        workflow.write_batch([1, 2], ledger)
        workflow.identities([2], ledger)
        self.assertEqual([[1, 2]], self.identity_batches())
        self.assertEqual([1, 2], self.prefetched)
        self.assertNotIn("3", ledger)

    def test_pending_body_keeps_current_identity_gate_without_looking_ahead(self):
        workflow = AutonomousWorkflow(self.ctx, self.client)
        workflow.prepare()
        workflow.save_pending_body(fixtures.body(2), writer_session="saved-author")
        ledger = workflow.identities([2])
        self.assertEqual([[2]], self.identity_batches())
        self.assertEqual([2], self.prefetched)
        self.assertEqual({"2"}, set(ledger))
        self.assertIsNotNone(workflow.load_pending_body(2))
        self.assertEqual([], workflow.passes)


if __name__ == "__main__":
    unittest.main()
