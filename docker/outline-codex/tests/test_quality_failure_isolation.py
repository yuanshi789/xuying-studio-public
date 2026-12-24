"""Durable local quality failures release slots; technical failures still abort."""
import copy
import json
from pathlib import Path
import sys
import threading
import unittest
from concurrent.futures import Future

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from autonomous_workflow import AutonomousWorkflow
import test_parallel_workflow as parallel
import test_workflow as base
from test_pending_review import next_revision
from run_store import RunCancelled
import validation as v
from workflow import EpisodeQualityBlocked, Workflow, WorkflowBlocked


class QualityFailureIsolationTests(unittest.TestCase):
    setUp = parallel.ParallelWorkflowTests.setUp
    prefetch = parallel.ParallelWorkflowTests.prefetch
    select_episodes = parallel.ParallelWorkflowTests.select_episodes
    wait = parallel.ParallelWorkflowTests.wait
    require_active = parallel.ParallelWorkflowTests.require_active
    create_client = parallel.ParallelWorkflowTests.create_client
    cancel_review_clients = parallel.ParallelWorkflowTests.cancel_review_clients

    def reject_first_episode(self, episode, result):
        if episode != 1:
            return
        current = json.JSONDecoder().raw_decode(self.review_prompts[1].split("当前待审稿：", 1)[1])[0]
        checked = next(row for row in result["checks"] if row["field"] == "content")
        checked["status"] = "needs_revision"
        result.update(passed=False, issues=[{"field": "content", "code": "cause",
            "quote": current["content"], "detail": "当前正文因果仍有问题，需要依据原片修订",
            "references": checked["references"]}])

    def test_quality_failure_does_not_interrupt_running_author_and_next_revision_only_repairs_failed_episode(self):
        self.ctx.request["maxRepairRounds"] = 0
        author_entered = threading.Event()
        quality_finished = threading.Event()
        workflow = AutonomousWorkflow(self.ctx, self.client)
        callback = workflow._review_finished

        def review(episode, client):
            if episode == 1:
                self.wait(author_entered)

        def finished(future):
            callback(future)
            if isinstance(future.exception(), EpisodeQualityBlocked):
                quality_finished.set()

        def author(episodes, prompt, client):
            if episodes == [3, 4]:
                self.assertEqual([], workflow.approved_prefix())
                author_entered.set()
                self.wait(quality_finished)
                self.assertFalse(client.closed.is_set())
                self.assertFalse(workflow._review_abort.is_set())
                self.assertIsNone(workflow._review_failure)
                self.assertFalse(self.core_started)

        self.before_review, self.after_review, self.before_author = review, self.reject_first_episode, author
        workflow._review_finished = finished
        first = workflow.run()

        self.assertEqual("needs_review", first["status"], first["issues"])
        self.assertTrue(quality_finished.is_set())
        self.assertEqual([[1, 2], [3, 4]], self.author_batches)
        self.assertEqual([2, 3, 4], first["receipt"]["recoveryProgress"]["approvedEpisodes"])
        self.assertEqual([], workflow.approved_prefix())
        self.assertFalse(first["receipt"]["passed"])
        self.assertFalse(self.core_started)
        self.assertFalse((self.ctx.run_dir / "result.json").exists())
        self.assertNotIn(workflow.body_key(1), self.ctx.checkpoints)
        self.assertTrue(self.ctx.checkpoints[workflow.pending_body_key(1)]["pending"])
        later = {episode: copy.deepcopy(self.ctx.checkpoints[workflow.body_key(episode)]) for episode in (2, 3, 4)}
        self.assertTrue(all(client.closed.is_set() for client in self.clients))

        next_revision(self.ctx)
        self.block_new_reviews = False
        self.before_review = lambda episode, client: None
        self.after_review = lambda episode, result: None
        self.before_author = lambda episodes, prompt, client: None
        self.client = parallel.ControlledClient(self, "primary")
        self.clients.clear()
        resumed = AutonomousWorkflow(self.ctx, self.client).run()

        self.assertEqual("completed", resumed["status"], resumed["issues"])
        self.assertEqual([[1, 2], [3, 4]], self.author_batches)
        self.assertEqual({"review-1-0-0", "resume-repair-1-1"}, {client.scope for client in self.clients})
        for episode in later:
            self.assertEqual(later[episode], self.ctx.checkpoints[workflow.body_key(episode)])
        self.assertEqual([1, 2, 3, 4], [row["episode"] for row in resumed["receipt"]["bodyPasses"]])

    def test_repair_transport_failure_with_saved_old_issues_still_interrupts_author(self):
        author_entered = threading.Event()
        self.after_review = self.reject_first_episode

        def repair(episode, client):
            if episode == 1:
                self.wait(author_entered)
                raise WorkflowBlocked("模拟修订服务传输失败，不能按旧质量问题延后")

        def author(episodes, prompt, client):
            if episodes == [3, 4]:
                author_entered.set()
                self.wait(client.closed)

        self.before_repair, self.before_author = repair, author
        workflow = AutonomousWorkflow(self.ctx, self.client)
        output = workflow.run()
        self.assertEqual("needs_review", output["status"])
        self.assertIn("传输失败", "；".join(output["issues"]))
        self.assertTrue(self.ctx.checkpoints[workflow.pending_body_key(1)]["issues"])
        self.assertEqual({}, workflow._deferred_quality_failures)
        self.assertTrue(self.client.closed.is_set())
        self.assertTrue(all(client.closed.is_set() for client in self.clients))
        self.assertFalse(self.core_started)

    def test_missing_durable_quality_checkpoint_is_a_global_failure_even_when_memory_has_issues(self):
        self.ctx.request["maxRepairRounds"] = 0
        self.select_episodes([1, 2])
        self.after_review = self.reject_first_episode
        save = self.ctx.checkpoint
        def drop_final_pending(key, value):
            if key.startswith("pending-body-") and value.get("issues"):
                return
            save(key, value)
        self.ctx.checkpoint = drop_final_pending
        workflow = AutonomousWorkflow(self.ctx, self.client)
        output = workflow.run()
        self.assertEqual("needs_review", output["status"])
        self.assertIn("不能延后", "；".join(output["issues"]))
        self.assertTrue(workflow.pending_bodies[1]["issues"])
        self.assertEqual({}, workflow._deferred_quality_failures)
        self.assertTrue(self.client.closed.is_set())
        self.assertFalse(self.core_started)

    def test_stale_typed_failure_cannot_defer_a_different_current_body_or_issue_set(self):
        workflow = AutonomousWorkflow(self.ctx, self.client)
        body = {"episode": 1, "summary": "甲" * 50, "synopsis": "乙" * 200, "content": "丙" * 500}
        issue = {"field": "content", "code": "cause", "quote": "丙", "detail": "需核对因果", "references": []}
        workflow.save_pending_body(body, writer_session="writer", issues=[issue])
        error = EpisodeQualityBlocked(1, v.digest(body), v.digest([issue]), "旧质量结果")
        workflow.save_pending_body({**body, "content": "丁" * 500}, writer_session="writer", issues=[issue])
        future = Future()
        future.set_exception(error)
        workflow._review_finished(future)
        self.assertTrue(workflow._review_abort.is_set())
        self.assertTrue(self.client.closed.is_set())
        self.assertIsNotNone(workflow._review_failure)
        self.assertEqual({}, workflow._deferred_quality_failures)


class ReplacementClient(base.ReplacementClient):
    def __init__(self, owner, scope):
        super().__init__(owner.ctx, {"kind": "frame", "file": "unused", "sha256": "unused"})
        self.owner, self.scope = owner, scope
        self.closed = threading.Event()

    def start(self):
        if self.closed.is_set():
            raise RunCancelled()

    def close(self):
        self.closed.set()

    def ask(self, prompt, images, output_schema, session, timeout_seconds):
        if self.closed.is_set():
            raise RunCancelled()
        kind = output_schema["properties"]["kind"]["const"]
        if kind == "episode_body" and session == "body-2":
            self.owner.second_author.set()
            if self.owner.conflict_field == "mapping":
                self.owner.wait(self.closed)
                raise RunCancelled()
        if kind == "body_review" and session.startswith("review-1-") and self.owner.conflict_field == "mapping":
            self.owner.wait(self.owner.second_author)
        result = super().ask(prompt, images, output_schema, session, timeout_seconds)
        if kind == "mapping":
            result["rows"][0]["episodes"] = [1, 2]
        elif kind == "episode_body":
            result["episode"] = int(session.split("-")[1])
        elif kind == "body_review":
            episode = int(session.split("-")[1])
            for check in result["checks"]:
                for reference in check["references"]:
                    if set(reference) == {"id"}:
                        continue  # The prompt index already binds the actual episode.
                    reference["episode"] = episode
                    if reference["kind"] == "source":
                        reference["pointer"] = f"/episodes/{episode - 1}/content"
            if episode == 1:
                field = self.owner.conflict_field
                check = next(row for row in result["checks"] if row["field"] == field)
                check["status"] = "needs_revision"
                result.update(passed=False, issues=[{"field": field, "code": "mapping",
                    "quote": "" if field == "mapping" else "丙", "detail": "替换规则的对应关系需要修订",
                    "references": copy.deepcopy(result["ruleChecks"][0]["references"])}])
        return result


class ReplacementQualityIsolationTests(unittest.TestCase):
    tearDown = base.ReplacementTests.tearDown
    wait = parallel.ParallelWorkflowTests.wait

    def setUp(self):
        base.ReplacementTests.setUp(self)
        self.ctx.request.update(reviewConcurrency=2, maxRepairRounds=0)
        self.ctx.request["input"]["expectedEpisodes"] = [1, 2]
        self.conflict_field = "content"
        self.second_author = threading.Event()
        self.clients = []
        self.ctx.create_client = self.create_client
        self.ctx.cancel_review_clients = self.cancel_clients
        self.client = ReplacementClient(self, "primary")
        self.addCleanup(self.cancel_clients)

    def create_client(self, scope):
        client = ReplacementClient(self, scope)
        self.clients.append(client)
        return client

    def cancel_clients(self):
        for client in self.clients:
            client.close()

    def test_body_mapping_issue_with_valid_rule_evidence_defers_only_that_episode(self):
        workflow = Workflow(self.ctx, self.client)
        output = workflow.run()
        self.assertEqual("needs_review", output["status"], output["issues"])
        self.assertEqual({1}, set(workflow._deferred_quality_failures))
        self.assertEqual([2], output["receipt"]["recoveryProgress"]["approvedEpisodes"])
        self.assertFalse(output["receipt"]["passed"])
        self.assertFalse((self.ctx.run_dir / "result.json").exists())
        self.assertFalse(any(name.startswith("core-") for name, _ in self.client.calls))
        self.assertFalse(self.client.closed.is_set())
        pending = self.ctx.checkpoints[workflow.pending_body_key(1)]
        self.assertEqual("content", pending["issues"][0]["field"])
        self.assertEqual("mapping", pending["issues"][0]["code"])
        self.assertEqual("rule", pending["issues"][0]["references"][0]["kind"])

    def test_mapping_scope_conflict_still_interrupts_in_progress_author_and_blocks_all_export(self):
        self.conflict_field = "mapping"
        workflow = Workflow(self.ctx, self.client)
        output = workflow.run()
        self.assertEqual("needs_review", output["status"], output["issues"])
        self.assertTrue(self.second_author.is_set())
        self.assertTrue(self.client.closed.is_set())
        self.assertEqual({}, workflow._deferred_quality_failures)
        self.assertEqual([], output["receipt"]["recoveryProgress"]["approvedEpisodes"])
        self.assertFalse(output["receipt"]["passed"])
        self.assertFalse((self.ctx.run_dir / "result.json").exists())
        self.assertFalse(any(name.startswith("core-") for name, _ in self.client.calls))
        saved = self.ctx.checkpoints[workflow.mapping_review_key()]
        self.assertTrue(saved["pending"])
        self.assertEqual("mapping", saved["issues"][0]["field"])


if __name__ == "__main__":
    unittest.main()
