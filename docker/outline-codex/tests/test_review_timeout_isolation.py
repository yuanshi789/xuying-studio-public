"""One timed-out independent review must not cancel useful sibling work."""
import copy
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from autonomous_workflow import AutonomousWorkflow
from run_store import RunCancelled, RunnerError
import test_parallel_workflow as parallel
from test_pending_review import next_revision
import test_quality_failure_isolation as quality
import validation as v
from workflow import EpisodeReviewTimedOut, Workflow, WorkflowBlocked


class ReviewTimeoutIsolationTests(unittest.TestCase):
    setUp = parallel.ParallelWorkflowTests.setUp
    prefetch = parallel.ParallelWorkflowTests.prefetch
    select_episodes = parallel.ParallelWorkflowTests.select_episodes
    wait = parallel.ParallelWorkflowTests.wait
    require_active = parallel.ParallelWorkflowTests.require_active
    create_client = parallel.ParallelWorkflowTests.create_client
    cancel_review_clients = parallel.ParallelWorkflowTests.cancel_review_clients
    reject_first_episode = quality.QualityFailureIsolationTests.reject_first_episode

    @staticmethod
    def timeout():
        return RunnerError("TURN_TIMEOUT", "当前模型阶段超过时间预算", 504)

    def test_timeout_keeps_running_author_and_later_passes_then_resumes_only_missing_review(self):
        author_entered = threading.Event()
        timeout_finished = threading.Event()
        workflow = AutonomousWorkflow(self.ctx, self.client)
        callback = workflow._review_finished
        attempts = []

        def review(episode, client):
            attempts.append(episode)
            if episode == 1:
                self.wait(author_entered)
                raise self.timeout()

        def finished(future):
            callback(future)
            if isinstance(future.exception(), EpisodeReviewTimedOut):
                timeout_finished.set()

        def author(episodes, prompt, client):
            if episodes == [3, 4]:
                author_entered.set()
                self.wait(timeout_finished)
                self.assertFalse(client.closed.is_set())
                self.assertFalse(workflow._review_abort.is_set())
                self.assertIsNone(workflow._review_failure)
                self.assertFalse(self.core_started)

        self.before_review, self.before_author = review, author
        workflow._review_finished = finished
        first = workflow.run()

        self.assertEqual("needs_review", first["status"], first["issues"])
        self.assertEqual([1, 2, 3, 4], sorted(attempts))
        self.assertEqual([[1, 2], [3, 4]], self.author_batches)
        progress = first["receipt"]["recoveryProgress"]
        self.assertEqual([2, 3, 4], progress["approvedEpisodes"])
        self.assertFalse(first["receipt"]["passed"])
        self.assertFalse(self.core_started)
        self.assertFalse((self.ctx.run_dir / "result.json").exists())
        self.assertEqual([], workflow.approved_prefix())
        self.assertEqual({}, workflow._deferred_quality_failures)
        self.assertEqual({1}, set(workflow._deferred_review_timeouts))
        saved = copy.deepcopy(self.ctx.checkpoints[workflow.pending_body_key(1)])
        self.assertTrue(saved["pending"])
        self.assertEqual([], saved["issues"])
        self.assertEqual([], saved["feedback"])
        trace = progress["deferredReviewTimeouts"][0]
        self.assertEqual("TURN_TIMEOUT", trace["errorCode"])
        self.assertEqual("review-1-0-0", trace["reviewSession"])
        self.assertEqual(v.digest(saved["body"]), trace["bodySha256"])
        self.assertEqual(saved["sha256"], trace["pendingSha256"])
        self.assertIn(trace, self.ctx.checkpoints.values())
        later = {ep: copy.deepcopy(self.ctx.checkpoints[workflow.body_key(ep)]) for ep in (2, 3, 4)}

        next_revision(self.ctx)
        self.block_new_reviews = False
        self.before_author = lambda episodes, prompt, client: None
        self.before_review = lambda episode, client: None
        self.client = parallel.ControlledClient(self, "primary")
        self.clients.clear()
        resumed = AutonomousWorkflow(self.ctx, self.client).run()

        self.assertEqual("completed", resumed["status"], resumed["issues"])
        self.assertEqual([[1, 2], [3, 4]], self.author_batches)
        self.assertEqual({"review-1-0-0"}, {client.scope for client in self.clients})
        self.assertEqual(saved["body"], resumed["result"]["episodes"][0])
        for episode in later:
            self.assertEqual(later[episode], self.ctx.checkpoints[workflow.body_key(episode)])
        self.assertTrue(resumed["receipt"]["passed"])

    def test_timeout_does_not_interrupt_a_running_sibling_reviewer(self):
        self.select_episodes([1, 2])
        sibling_entered, timed_out = threading.Event(), threading.Event()
        workflow = AutonomousWorkflow(self.ctx, self.client)
        callback = workflow._review_finished

        def finished(future):
            callback(future)
            if isinstance(future.exception(), EpisodeReviewTimedOut):
                timed_out.set()

        def review(episode, client):
            if episode == 1:
                self.wait(sibling_entered)
                raise self.timeout()
            sibling_entered.set()
            self.wait(timed_out)
            self.assertFalse(client.closed.is_set())
            self.assertEqual(0, self.cancel_reviews_calls)

        workflow._review_finished = finished
        self.before_review = review
        result = workflow.run()
        self.assertEqual("needs_review", result["status"])
        self.assertEqual([2], result["receipt"]["recoveryProgress"]["approvedEpisodes"])
        self.assertTrue(all(client.closed.is_set() for client in self.clients))
        self.assertFalse(self.core_started)

    def assert_broken_pending_aborts(self, damage):
        self.select_episodes([1, 2])
        workflow = AutonomousWorkflow(self.ctx, self.client)

        def review(episode, client):
            if episode == 1:
                key = workflow.pending_body_key(1)
                damage(self.ctx.checkpoints, key)
                raise self.timeout()

        self.before_review = review
        output = workflow.run()
        self.assertEqual("needs_review", output["status"], output["issues"])
        self.assertIn("不能延后", "；".join(output["issues"]))
        self.assertEqual({}, workflow._deferred_review_timeouts)
        self.assertTrue(self.client.closed.is_set())
        self.assertFalse(self.core_started)
        self.assertFalse((self.ctx.run_dir / "result.json").exists())

    def test_missing_pending_is_global_failure_despite_in_memory_draft(self):
        self.assert_broken_pending_aborts(lambda checkpoints, key: checkpoints.pop(key))

    def test_tampered_pending_body_is_global_failure(self):
        self.assert_broken_pending_aborts(lambda checkpoints, key: checkpoints[key]["body"].update(content="篡" * 500))

    def test_wrong_binding_is_global_failure_even_with_matching_digest(self):
        def damage(checkpoints, key):
            saved = checkpoints[key]
            saved["binding"] = "wrong-runtime"
            saved["sha256"] = v.digest({k: val for k, val in saved.items() if k != "sha256"})
        self.assert_broken_pending_aborts(damage)

    def test_malformed_prior_feedback_is_not_hidden_by_timeout(self):
        def damage(checkpoints, key):
            saved = checkpoints[key]
            saved["feedback"] = [{"field": "content", "detail": "incomplete issue"}]
            saved["sha256"] = v.digest({k: val for k, val in saved.items() if k != "sha256"})
        self.select_episodes([1, 2])
        workflow = AutonomousWorkflow(self.ctx, self.client)
        def review(episode, client):
            if episode == 1:
                damage(self.ctx.checkpoints, workflow.pending_body_key(1))
                raise self.timeout()
        self.before_review = review
        result = workflow.run()
        self.assertEqual("needs_review", result["status"])
        self.assertEqual({}, workflow._deferred_review_timeouts)
        self.assertTrue(self.client.closed.is_set())
        self.assertFalse(self.core_started)

    def test_missing_timeout_receipt_is_global_failure(self):
        self.select_episodes([1, 2])
        checkpoint = self.ctx.checkpoint
        self.ctx.checkpoint = lambda key, value: None if key.startswith("review-timeout-") else checkpoint(key, value)
        self.before_review = lambda episode, client: (_ for _ in ()).throw(self.timeout()) if episode == 1 else None
        workflow = AutonomousWorkflow(self.ctx, self.client)
        result = workflow.run()
        self.assertEqual("needs_review", result["status"])
        self.assertIn("超时记录未持久保存", "；".join(result["issues"]))
        self.assertEqual({}, workflow._deferred_review_timeouts)
        self.assertTrue(self.client.closed.is_set())
        self.assertFalse(self.core_started)

    def test_timeout_after_factual_repair_preserves_feedback_without_fabricating_an_issue(self):
        self.select_episodes([1, 2])
        calls = {}
        def review(episode, client):
            calls[episode] = calls.get(episode, 0) + 1
            if episode == 1 and calls[episode] == 2:
                raise self.timeout()
        self.before_review = review
        self.after_review = self.reject_first_episode
        workflow = AutonomousWorkflow(self.ctx, self.client)
        result = workflow.run()
        self.assertEqual("needs_review", result["status"], result["issues"])
        saved = self.ctx.checkpoints[workflow.pending_body_key(1)]
        self.assertEqual("丁" * 500, saved["body"]["content"])
        self.assertEqual([], saved["issues"])
        self.assertEqual("cause", saved["feedback"][0]["code"])
        self.assertEqual(["repair-1-0-1"], saved["repairSessions"])
        self.assertEqual([2], result["receipt"]["recoveryProgress"]["approvedEpisodes"])

    def test_nonquiescent_timed_out_client_still_aborts_all_work(self):
        self.select_episodes([1, 2])
        def review(episode, client):
            if episode == 1:
                client.close = lambda: False
                raise self.timeout()
        self.before_review = review
        workflow = AutonomousWorkflow(self.ctx, self.client)
        try:
            result = workflow.run()
        except RunnerError as error:
            self.assertEqual("RPC_NOT_QUIESCENT", error.code)
        else:
            self.assertEqual("needs_review", result["status"])
            self.assertIn("不能局部延期", "；".join(result["issues"]))
        self.assertEqual({}, workflow._deferred_review_timeouts)
        self.assertTrue(self.client.closed.is_set())
        self.assertFalse(self.core_started)

    def test_repair_timeout_is_not_misclassified_using_saved_old_feedback(self):
        self.select_episodes([1, 2])
        self.after_review = self.reject_first_episode
        self.before_repair = lambda episode, client: (_ for _ in ()).throw(self.timeout())
        workflow = AutonomousWorkflow(self.ctx, self.client)
        try:
            result = workflow.run()
        except RunnerError as error:
            self.assertEqual("TURN_TIMEOUT", error.code)
        else:
            self.assertEqual("needs_review", result["status"])
        self.assertEqual({}, workflow._deferred_review_timeouts)
        self.assertTrue(self.client.closed.is_set())
        self.assertFalse(self.core_started)

    def isolated_call(self, workflow):
        body = {"episode": 1, "summary": "甲" * 50, "synopsis": "乙" * 200, "content": "丙" * 500}
        workflow.save_pending_body(body, writer_session="writer")
        return lambda: workflow._ask_body_review(body, "0-0", "prompt", "body_review", lambda value: value,
            session="review-1-0-0", images=[], client=parallel.ControlledClient(self, "review-1-0-0"))

    def test_transport_broker_and_global_budget_errors_keep_original_identity(self):
        workflow = AutonomousWorkflow(self.ctx, self.client)
        call = self.isolated_call(workflow)
        for code in ("RPC_EXITED", "BROKER_FAILED", "MODEL_CALL_BUDGET", "TURN_FAILED"):
            with self.subTest(code=code):
                error = RunnerError(code, "global error")
                with patch.object(workflow, "ask", side_effect=error):
                    with self.assertRaises(RunnerError) as raised:
                        call()
                self.assertIs(error, raised.exception)
                self.assertEqual({}, workflow._deferred_review_timeouts)
                self.assertEqual(set(), workflow._review_timeout_episodes)

    def test_global_time_budget_and_cancel_override_local_turn_timeout(self):
        workflow = AutonomousWorkflow(self.ctx, self.client)
        call = self.isolated_call(workflow)
        with patch.object(workflow, "ask", side_effect=self.timeout()):
            workflow.started -= workflow.seconds + 1
            with self.assertRaisesRegex(WorkflowBlocked, "总处理时间"):
                call()
            workflow.started += workflow.seconds + 1
            self.cancelled.set()
            with self.assertRaises(RunCancelled):
                call()
        self.assertEqual(set(), workflow._review_timeout_episodes)

    def test_model_call_budget_and_same_run_second_timeout_are_not_deferred(self):
        workflow = AutonomousWorkflow(self.ctx, self.client)
        call = self.isolated_call(workflow)
        with patch.object(workflow, "ask", side_effect=self.timeout()):
            workflow.usage["calls"] = workflow.max_calls
            with self.assertRaises(RunnerError):
                call()
            workflow.usage["calls"] = 1
            with self.assertRaises(EpisodeReviewTimedOut) as raised:
                call()
            workflow._defer_review_timeout(raised.exception)
            with self.assertRaisesRegex(WorkflowBlocked, "延期一次"):
                workflow._defer_review_timeout(raised.exception)
            with self.assertRaises(RunnerError):
                call()
        self.assertEqual({1}, set(workflow._deferred_review_timeouts))
        self.assertEqual(1, workflow.usage["calls"])

    def test_serial_timeout_does_not_bypass_global_stop_or_core_gate(self):
        workflow = AutonomousWorkflow(self.ctx, self.client)
        body = {"episode": 1, "summary": "甲" * 50, "synopsis": "乙" * 200, "content": "丙" * 500}
        workflow.save_pending_body(body, writer_session="writer")
        with patch.object(workflow, "ask", side_effect=self.timeout()):
            with self.assertRaises(RunnerError):
                workflow._ask_body_review(body, "0-0", "prompt", "body_review", lambda value: value,
                    session="review-1-0-0", images=[], client=None)
        self.assertEqual({}, workflow._deferred_review_timeouts)
        self.assertFalse(self.core_started)


class ReplacementTimeoutIsolationTests(unittest.TestCase):
    setUp = quality.ReplacementQualityIsolationTests.setUp
    tearDown = quality.ReplacementQualityIsolationTests.tearDown
    wait = quality.ReplacementQualityIsolationTests.wait
    create_client = quality.ReplacementQualityIsolationTests.create_client
    cancel_clients = quality.ReplacementQualityIsolationTests.cancel_clients

    def test_replacement_timeout_keeps_other_episode_but_cannot_export(self):
        ask = quality.ReplacementClient.ask
        close = quality.ReplacementClient.close
        def reply(client, prompt, images, output_schema, session, timeout_seconds):
            if output_schema["properties"]["kind"]["const"] == "body_review" and session.startswith("review-1-"):
                raise RunnerError("TURN_TIMEOUT", "当前模型阶段超过时间预算", 504)
            return ask(client, prompt, images, output_schema, session, timeout_seconds)
        def stop(client):
            close(client)
            return True
        with patch.object(quality.ReplacementClient, "ask", reply), patch.object(quality.ReplacementClient, "close", stop):
            workflow = Workflow(self.ctx, self.client)
            output = workflow.run()
        self.assertEqual("needs_review", output["status"], output["issues"])
        self.assertEqual([2], output["receipt"]["recoveryProgress"]["approvedEpisodes"])
        self.assertEqual({1}, set(workflow._deferred_review_timeouts))
        self.assertEqual({}, workflow._deferred_quality_failures)
        self.assertFalse(output["receipt"]["passed"])
        self.assertFalse((self.ctx.run_dir / "result.json").exists())
        self.assertFalse(any(name.startswith("core-") for name, _ in self.client.calls))
        self.assertFalse(self.client.closed.is_set())


if __name__ == "__main__":
    unittest.main()
