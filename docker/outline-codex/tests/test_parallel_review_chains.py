import json
from pathlib import Path
import sys
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from autonomous_workflow import AutonomousWorkflow
from run_store import RunCancelled
from workflow import WorkflowBlocked
import test_parallel_workflow as parallel
from test_pending_review import next_revision


class CompleteReviewChainTests(unittest.TestCase):
    setUp = parallel.ParallelWorkflowTests.setUp
    prefetch = parallel.ParallelWorkflowTests.prefetch
    select_episodes = parallel.ParallelWorkflowTests.select_episodes
    wait = parallel.ParallelWorkflowTests.wait
    require_active = parallel.ParallelWorkflowTests.require_active
    create_client = parallel.ParallelWorkflowTests.create_client
    cancel_review_clients = parallel.ParallelWorkflowTests.cancel_review_clients

    def require_first_review_repairs(self, episodes=(1, 2)):
        counts = {}
        def before(episode, client):
            with self.lock:
                counts[episode] = counts.get(episode, 0) + 1
        def after(episode, result):
            if episode in episodes and counts[episode] == 1:
                check = next(row for row in result["checks"] if row["field"] == "content")
                check["status"] = "needs_revision"
                result.update(passed=False, issues=[{"field": "content", "code": "identity",
                    "quote": "丙" * 500, "detail": "fixture identity needs an evidence-based correction",
                    "references": check["references"]}])
        self.before_review, self.after_review = before, after
        return counts

    def second_pass_event(self):
        second_passed = threading.Event()
        checkpoint = self.ctx.checkpoint
        def save(key, value):
            checkpoint(key, value)
            if key.startswith("approved-body-") and value["body"]["episode"] == 2:
                second_passed.set()
        self.ctx.checkpoint = save
        return second_passed

    def assert_isolated_repairs(self):
        primary_sessions = [session for session, _ in self.client.calls]
        self.assertFalse(any(session.startswith(("review-", "repair-", "resume-repair-"))
                             for session in primary_sessions), primary_sessions)
        scopes = [client.scope for client in self.clients]
        self.assertEqual(len(scopes), len(set(scopes)))
        self.assertTrue(all(client.started and client.closed.is_set() for client in self.clients))
        for client in self.clients:
            sessions = [session for session, _ in client.calls]
            if client.scope.startswith("review-"):
                self.assertTrue(all(session.startswith("review-") for session in sessions))
            else:
                self.assertTrue(all(session == client.scope for session in sessions))

    def test_later_episode_completes_repair_and_recheck_while_first_repair_waits(self):
        self.select_episodes([1, 2])
        counts = self.require_first_review_repairs()
        first_repair = threading.Event()
        second_passed = self.second_pass_event()
        def repair(episode, client):
            if episode == 1:
                first_repair.set()
                self.wait(second_passed)
            else:
                self.wait(first_repair)
        self.before_repair = repair

        result = AutonomousWorkflow(self.ctx, self.client).run()

        self.assertEqual("completed", result["status"], result["issues"])
        self.assertEqual({1: 2, 2: 2}, counts)
        self.assertEqual(["丁" * 500] * 2, [row["content"] for row in result["result"]["episodes"]])
        passes = result["receipt"]["bodyPasses"]
        self.assertEqual([1, 2], [row["episode"] for row in passes])
        self.assertLess(passes[1]["sequence"], passes[0]["sequence"])
        self.assertEqual([[1, 2]], self.author_batches)
        self.assert_isolated_repairs()

    def test_failure_preserves_later_pass_and_pending_feedback_then_resumes_without_reauthoring(self):
        self.select_episodes([1, 2])
        self.require_first_review_repairs()
        first_repair = threading.Event()
        second_passed = self.second_pass_event()
        def repair(episode, client):
            if episode == 1:
                first_repair.set()
                self.wait(second_passed)
                raise WorkflowBlocked("fixture first repair interrupted")
            self.wait(first_repair)
        self.before_repair = repair
        workflow = AutonomousWorkflow(self.ctx, self.client)

        first = workflow.run()

        self.assertEqual("needs_review", first["status"])
        self.assertEqual([2], first["receipt"]["recoveryProgress"]["approvedEpisodes"])
        pending = self.ctx.checkpoints[workflow.pending_body_key(1)]
        self.assertTrue(pending["pending"])
        self.assertEqual("identity", pending["issues"][0]["code"])
        approved = self.ctx.checkpoints[workflow.body_key(2)]
        self.assertFalse(self.ctx.checkpoints[workflow.pending_body_key(2)]["pending"])
        self.assertEqual("丁" * 500, approved["body"]["content"])
        self.assertEqual([], workflow.approved_prefix())
        self.assertTrue(all(client.closed.is_set() for client in self.clients))

        next_revision(self.ctx)
        self.block_new_reviews = False
        self.before_repair = lambda episode, client: None
        self.client = parallel.ControlledClient(self, "primary")
        self.clients.clear()
        resumed = AutonomousWorkflow(self.ctx, self.client).run()

        self.assertEqual("completed", resumed["status"], resumed["issues"])
        self.assertEqual([[1, 2]], self.author_batches)
        self.assertEqual(approved, self.ctx.checkpoints[workflow.body_key(2)])
        scopes = {client.scope for client in self.clients}
        self.assertEqual({"review-1-0-0", "resume-repair-1-1"}, scopes)
        self.assert_isolated_repairs()

    def test_next_author_uses_frozen_checked_prefix_while_second_episode_repairs(self):
        self.require_first_review_repairs((2,))
        before_review = self.before_review
        second_repair = threading.Event()
        next_author = threading.Event()
        def review(episode, client):
            before_review(episode, client)
            if episode == 1:
                self.wait(second_repair)
        def repair(episode, client):
            self.assertEqual(2, episode)
            second_repair.set()
            self.wait(next_author)
        def author(episodes, prompt, client):
            if episodes == [3, 4]:
                history = json.JSONDecoder().raw_decode(prompt.split("最近已审前文：", 1)[1])[0]
                self.assertEqual([1], [row["episode"] for row in history])
                self.assertFalse(self.core_started)
                next_author.set()
        self.before_review, self.before_repair, self.before_author = review, repair, author

        result = AutonomousWorkflow(self.ctx, self.client).run()

        self.assertEqual("completed", result["status"], result["issues"])
        self.assertTrue(next_author.is_set())
        self.assertEqual([[1, 2], [3, 4]], self.author_batches)
        self.assertEqual([1, 2, 3, 4], [row["episode"] for row in result["receipt"]["bodyPasses"]])
        self.assert_isolated_repairs()

    def test_user_stop_during_parallel_repairs_closes_all_clients_and_keeps_drafts(self):
        self.select_episodes([1, 2])
        self.require_first_review_repairs()
        both_repairs = threading.Event()
        entered = set()
        def repair(episode, client):
            with self.lock:
                entered.add(episode)
                if len(entered) == 2:
                    both_repairs.set()
            self.wait(client.closed)
        self.before_repair = repair
        workflow = AutonomousWorkflow(self.ctx, self.client)
        errors = []
        def run():
            try:
                workflow.run()
            except Exception as error:
                errors.append(error)
        worker = threading.Thread(target=run)
        worker.start()
        try:
            self.wait(both_repairs)
            self.cancelled.set()
        finally:
            worker.join(3)
            self.cancel_review_clients()
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(1, len(errors))
        self.assertIsInstance(errors[0], RunCancelled)
        self.assertTrue(all(client.closed.is_set() for client in self.clients))
        self.assertFalse(self.core_started)
        for episode in (1, 2):
            pending = self.ctx.checkpoints[workflow.pending_body_key(episode)]
            self.assertTrue(pending["pending"])
            self.assertEqual("identity", pending["issues"][0]["code"])

    def test_simultaneous_passes_have_unique_sequences_and_preview_is_a_snapshot(self):
        self.select_episodes([1, 2])
        together = threading.Barrier(2)
        self.before_review = lambda episode, client: together.wait(3)
        workflow = AutonomousWorkflow(self.ctx, self.client)

        result = workflow.run()

        self.assertEqual("completed", result["status"], result["issues"])
        passes = result["receipt"]["bodyPasses"]
        self.assertEqual(2, len({row["sequence"] for row in passes}))
        self.assertGreater(result["receipt"]["coreTables"]["startSequence"], max(row["sequence"] for row in passes))
        snapshot = workflow.preview()
        original = snapshot["episodes"][0]["content"]
        workflow.approved[0]["content"] = "later mutation"
        workflow.candidates[1]["content"] = "later candidate mutation"
        self.assertEqual(original, snapshot["episodes"][0]["content"])

    def test_a_delayed_preview_write_cannot_overwrite_a_siblings_newer_draft(self):
        workflow = AutonomousWorkflow(self.ctx, self.client)
        original = {"episode": 1, "summary": "甲" * 50, "synopsis": "乙" * 200, "content": "旧" * 500}
        workflow._replace_approved(original)
        writing_old = threading.Event()
        release_old = threading.Event()
        new_saved = threading.Event()
        errors = []
        update = self.ctx.update
        def delayed(progress, **values):
            if progress == "older":
                writing_old.set()
                self.wait(release_old)
            update(progress, **values)
        self.ctx.update = delayed
        def publish_old():
            try:
                workflow._publish_preview("older")
            except Exception as error:
                errors.append(error)
        def publish_new():
            try:
                workflow._replace_approved({**original, "content": "新" * 500})
                workflow._publish_preview("newer")
            except Exception as error:
                errors.append(error)
            finally:
                new_saved.set()
        older = threading.Thread(target=publish_old)
        newer = threading.Thread(target=publish_new)
        older.start()
        try:
            self.wait(writing_old)
            # If persistence loses the snapshot lock, force the newer write
            # to finish first. No scheduler timing or sleeps are required.
            unlocked = workflow._workflow_lock.acquire(blocking=False)
            if unlocked:
                workflow._workflow_lock.release()
            newer.start()
            if unlocked:
                self.wait(new_saved)
        finally:
            release_old.set()
            older.join(3)
            if newer.ident is not None:
                newer.join(3)
        self.assertFalse(older.is_alive() or newer.is_alive())
        self.assertEqual([], errors)
        self.assertEqual("newer", self.ctx.updates[-1][0])
        self.assertEqual("新" * 500, self.ctx.updates[-1][1]["preview"]["episodes"][0]["content"])


if __name__ == "__main__":
    unittest.main()
