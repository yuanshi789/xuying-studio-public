"""Finished reviewers release capacity without advancing an unapproved prefix."""
import json
from pathlib import Path
import sys
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from autonomous_workflow import AutonomousWorkflow
import test_autonomous_workflow as autonomous_fixtures
import test_parallel_workflow as parallel_fixtures
from workflow import WorkflowBlocked


class ReviewSlotReclamationTests(unittest.TestCase):
    prefetch = autonomous_fixtures.AutonomousWorkflowTests.prefetch
    select_episodes = autonomous_fixtures.AutonomousWorkflowTests.select_episodes
    setUp = parallel_fixtures.ParallelWorkflowTests.setUp
    require_active = parallel_fixtures.ParallelWorkflowTests.require_active
    create_client = parallel_fixtures.ParallelWorkflowTests.create_client
    cancel_review_clients = parallel_fixtures.ParallelWorkflowTests.cancel_review_clients
    wait = parallel_fixtures.ParallelWorkflowTests.wait

    def test_later_success_releases_slot_while_first_review_is_still_blocked(self):
        first_review_started = threading.Event()
        next_author_started = threading.Event()

        def review(episode, client):
            if episode == 1:
                first_review_started.set()
                # Old head-of-line collection waits on this first future
                # forever instead of consuming episode 2's finished slot.
                self.wait(next_author_started)
            elif episode == 2:
                self.wait(first_review_started)

        def author(episodes, prompt, client):
            if episodes == [3, 4]:
                self.assertEqual([2], [row["episode"] for row in workflow.passes])
                self.assertEqual([], workflow.approved_prefix())
                recent = json.JSONDecoder().raw_decode(prompt.split("最近已审前文：", 1)[1])[0]
                all_prior = json.JSONDecoder().raw_decode(prompt.split(
                    "全部前文已审正文只读索引（仅供同人名和连续性核对，不能替代本集原片证据）：", 1)[1])[0]
                self.assertEqual([], recent)
                self.assertEqual([], all_prior)
                self.assertFalse(self.core_started)
                next_author_started.set()

        self.before_review, self.before_author = review, author
        workflow = AutonomousWorkflow(self.ctx, self.client)
        result = workflow.run()
        self.assertEqual("completed", result["status"], result["issues"])
        self.assertTrue(next_author_started.is_set())
        self.assertEqual([[1, 2], [3, 4]], self.author_batches)
        self.assertLessEqual(self.max_active_reviews, self.ctx.request["reviewConcurrency"])
        self.assertEqual([1, 2, 3, 4], [row["episode"] for row in result["receipt"]["bodyPasses"]])
        self.assertGreater(result["receipt"]["coreTables"]["startSequence"],
                           max(row["sequence"] for row in result["receipt"]["bodyPasses"]))
        self.assertTrue(all(client.closed.is_set() for client in self.clients))

    def test_earlier_failure_after_slot_reclamation_still_interrupts_author(self):
        first_review_started = threading.Event()
        next_author_started = threading.Event()

        def review(episode, client):
            if episode == 1:
                first_review_started.set()
                self.wait(next_author_started)
                raise WorkflowBlocked("slow first review found invalid source evidence")
            elif episode == 2:
                self.wait(first_review_started)

        def author(episodes, prompt, client):
            if episodes == [3, 4]:
                self.assertEqual([], workflow.approved_prefix())
                next_author_started.set()
                self.wait(client.closed)

        self.before_review, self.before_author = review, author
        workflow = AutonomousWorkflow(self.ctx, self.client)
        result = workflow.run()
        self.assertEqual("needs_review", result["status"])
        self.assertTrue(any("invalid source evidence" in issue for issue in result["issues"]))
        self.assertFalse(self.core_started)
        self.assertFalse(result["receipt"]["passed"])
        self.assertEqual([2], result["receipt"]["recoveryProgress"]["approvedEpisodes"])
        self.assertTrue(self.ctx.checkpoints[workflow.pending_body_key(1)]["pending"])
        self.assertTrue(self.client.closed.is_set())
        self.assertTrue(all(client.closed.is_set() for client in self.clients))


if __name__ == "__main__":
    unittest.main()
