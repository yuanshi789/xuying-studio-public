import json
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_autonomous_workflow as fixtures
import test_workflow as base_fixtures
import media_tools as media
from autonomous_workflow import AutonomousWorkflow
from run_store import RunCancelled
from workflow import Workflow, WorkflowBlocked
from test_pending_review import next_revision


class ControlledClient(fixtures.BatchClient):
    def __init__(self, owner, scope):
        super().__init__(owner.ctx, owner.frames)
        self.owner, self.scope = owner, scope
        self.closed = threading.Event()
        self.started = False
        self.last_frame_usage = 0

    def start(self):
        if self.closed.is_set():
            raise RunCancelled()
        self.started = True

    def close(self):
        self.closed.set()
        return True

    def ask(self, prompt, images, output_schema, session, timeout_seconds, frame_limit=None):
        if self.closed.is_set():
            raise RunCancelled()
        kind = output_schema["properties"]["kind"]["const"]
        if self.scope == "primary":
            if kind == "episode_body_batch":
                episodes, _ = json.JSONDecoder().raw_decode(prompt.split("本批次集号：", 1)[1])
                self.owner.author_batches.append(episodes)
                self.owner.before_author(episodes, prompt, self)
                if self.closed.is_set():
                    raise RunCancelled()
            if kind == "core_tables":
                self.owner.core_started = True
            return super().ask(prompt, images, output_schema, session, timeout_seconds, frame_limit)
        if kind == "body_patch":
            if not self.scope.startswith(("repair-", "resume-repair-")):
                raise AssertionError("reviewer must never write its own correction")
            current, _ = json.JSONDecoder().raw_decode(prompt.split("当前正文：", 1)[1])
            self.owner.before_repair(current["episode"], self)
            if self.closed.is_set():
                raise RunCancelled()
            return super().ask(prompt, images, output_schema, session, timeout_seconds, frame_limit)
        if kind != "body_review":
            raise AssertionError("review client received author or repair work")
        episode = int(session.split("-")[1])
        with self.owner.lock:
            self.owner.review_prompts[episode] = prompt
            self.owner.active_reviews += 1
            self.owner.max_active_reviews = max(self.owner.max_active_reviews, self.owner.active_reviews)
        try:
            self.owner.before_review(episode, self)
            if self.closed.is_set():
                raise RunCancelled()
            result = super().ask(prompt, images, output_schema, session, timeout_seconds, frame_limit)
            self.owner.after_review(episode, result)
            return result
        finally:
            with self.owner.lock:
                self.owner.active_reviews -= 1


class ParallelWorkflowTests(unittest.TestCase):
    prefetch = fixtures.AutonomousWorkflowTests.prefetch
    select_episodes = fixtures.AutonomousWorkflowTests.select_episodes

    def setUp(self):
        fixtures.AutonomousWorkflowTests.setUp(self)
        self.ctx.request["reviewConcurrency"] = 2
        self.lock = threading.RLock()
        self.cancelled = threading.Event()
        self.clients = []
        self.block_new_reviews = False
        self.cancel_reviews_calls = 0
        self.author_batches = []
        self.review_prompts = {}
        self.active_reviews = self.max_active_reviews = 0
        self.core_started = False
        self.before_author = lambda episodes, prompt, client: None
        self.before_review = lambda episode, client: None
        self.before_repair = lambda episode, client: None
        self.after_review = lambda episode, result: None
        self.client = ControlledClient(self, "primary")
        self.ctx.create_client = self.create_client
        self.ctx.cancel_review_clients = self.cancel_review_clients
        self.ctx.require_active = self.require_active
        self.addCleanup(self.cancel_review_clients)

    def require_active(self):
        if self.cancelled.is_set():
            raise RunCancelled()

    def create_client(self, scope):
        with self.lock:
            self.require_active()
            if self.block_new_reviews:
                raise RunCancelled()
            client = ControlledClient(self, scope)
            self.clients.append(client)
            return client

    def cancel_review_clients(self):
        with self.lock:
            self.block_new_reviews = True
            self.cancel_reviews_calls += 1
            clients = list(self.clients)
        for client in clients:
            client.close()

    def wait(self, event):
        self.assertTrue(event.wait(3), "pipeline synchronization timed out")

    def test_two_reviewers_overlap_with_next_author_using_a_checked_prefix(self):
        second_review = threading.Event()
        second_author = threading.Event()

        def review(episode, client):
            if episode == 1:
                self.wait(second_review)
            elif episode == 2:
                second_review.set()
                self.wait(second_author)

        def author(episodes, prompt, client):
            if episodes == [3, 4]:
                history = json.JSONDecoder().raw_decode(prompt.split("最近已审前文：", 1)[1])[0]
                self.assertEqual([1], [row["episode"] for row in history])
                self.assertFalse(self.core_started)
                second_author.set()

        self.before_review, self.before_author = review, author
        workflow = AutonomousWorkflow(self.ctx, self.client)
        with patch.object(workflow, "resume_pending_body", side_effect=AssertionError("fresh batch must not resume")):
            result = workflow.run()
        self.assertEqual("completed", result["status"], result["issues"])
        self.assertEqual([[1, 2], [3, 4]], self.author_batches)
        self.assertEqual(2, self.max_active_reviews)
        self.assertEqual([1, 2, 3, 4], [row["episode"] for row in result["receipt"]["bodyPasses"]])
        self.assertGreater(result["receipt"]["coreTables"]["startSequence"],
                           max(row["sequence"] for row in result["receipt"]["bodyPasses"]))
        self.assertEqual({f"review-{episode}-0-0" for episode in range(1, 5)}, {client.scope for client in self.clients})
        self.assertTrue(all(client.started and client.closed.is_set() for client in self.clients))
        for episode, prompt in self.review_prompts.items():
            notes = json.JSONDecoder().raw_decode(prompt.split("作者待核问题（未经核实，只是检索线索；不属于事实、可引用证据或当前工具预算凭证）：", 1)[1])[0]
            self.assertEqual([f"第{episode}集待核线索"], notes)

    def test_review_exception_interrupts_running_author_without_later_batches(self):
        second_review = threading.Event()
        second_author = threading.Event()

        def review(episode, client):
            if episode == 1:
                self.wait(second_review)
            elif episode == 2:
                second_review.set()
                self.wait(second_author)
                raise WorkflowBlocked("fixture review evidence failure")

        def author(episodes, prompt, client):
            if episodes == [3, 4]:
                second_author.set()
                self.wait(client.closed)

        self.before_review, self.before_author = review, author
        result = AutonomousWorkflow(self.ctx, self.client).run()
        self.assertEqual("needs_review", result["status"])
        self.assertTrue(any("fixture review evidence failure" in issue for issue in result["issues"]))
        self.assertFalse(result["receipt"]["passed"])
        self.assertFalse(self.core_started)
        self.assertTrue(self.client.closed.is_set())
        self.assertEqual({"review-1-0-0", "review-2-0-0"}, {client.scope for client in self.clients})
        self.assertTrue(all(client.closed.is_set() for client in self.clients))
        self.assertFalse(self.cancelled.is_set())

    def test_later_review_failure_interrupts_waiting_earlier_reviewer(self):
        first_review = threading.Event()

        def review(episode, client):
            if episode == 1:
                first_review.set()
                self.wait(client.closed)
            elif episode == 2:
                self.wait(first_review)
                raise WorkflowBlocked("fixture second review failed")

        self.before_review = review
        result = AutonomousWorkflow(self.ctx, self.client).run()
        self.assertEqual("needs_review", result["status"])
        self.assertEqual([[1, 2]], self.author_batches)
        self.assertFalse(self.core_started)
        self.assertTrue(all(client.closed.is_set() for client in self.clients))

    def test_failed_quality_verdict_defers_episode_without_cancelling_sibling_review(self):
        self.ctx.request["maxRepairRounds"] = 0
        second_review = threading.Event()
        next_author = threading.Event()

        def before(episode, client):
            if episode == 1:
                self.wait(second_review)
            elif episode == 2:
                second_review.set()
                self.wait(next_author)

        def author(episodes, prompt, client):
            if episodes == [3, 4]:
                self.assertEqual([], workflow.approved_prefix())
                self.assertFalse(client.closed.is_set())
                next_author.set()

        def verdict(episode, result):
            if episode == 1:
                checked = next(row for row in result["checks"] if row["field"] == "summary")
                checked["status"] = "needs_revision"
                result.update(passed=False, issues=[{"field": "summary", "code": "attribution",
                    "quote": "甲" * 50, "detail": "fixture speaker attribution remains wrong",
                    "references": checked["references"]}])

        self.before_review, self.after_review, self.before_author = before, verdict, author
        workflow = AutonomousWorkflow(self.ctx, self.client)
        result = workflow.run()
        self.assertEqual("needs_review", result["status"])
        self.assertTrue(any("speaker attribution" in issue for issue in result["issues"]))
        self.assertEqual([[1, 2], [3, 4]], self.author_batches)
        self.assertFalse(self.core_started)
        self.assertEqual([2, 3, 4], [row["episode"] for row in workflow.passes])
        self.assertEqual([2, 3, 4], result["receipt"]["recoveryProgress"]["approvedEpisodes"])
        self.assertFalse(self.client.closed.is_set())
        self.assertTrue(all(client.closed.is_set() for client in self.clients))
        saved = self.ctx.checkpoints[workflow.pending_body_key(1)]
        self.assertTrue(saved["pending"])
        self.assertEqual("attribution", saved["issues"][0]["code"])

    def test_user_stop_cancels_both_reviews_and_does_not_become_needs_review(self):
        two_started = threading.Event()
        entered = set()

        def review(episode, client):
            with self.lock:
                entered.add(episode)
                if len(entered) == 2:
                    two_started.set()
            self.wait(client.closed)

        self.before_review = review
        errors = []
        def run():
            try:
                AutonomousWorkflow(self.ctx, self.client).run()
            except Exception as error:
                errors.append(error)
        worker = threading.Thread(target=run)
        worker.start()
        try:
            self.wait(two_started)
            self.cancelled.set()
        finally:
            worker.join(3)
            self.cancel_review_clients()
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(1, len(errors))
        self.assertIsInstance(errors[0], RunCancelled)
        self.assertEqual([[1, 2]], self.author_batches)
        self.assertFalse(self.core_started)
        self.assertTrue(all(client.closed.is_set() for client in self.clients))

    def test_interrupted_reviews_resume_candidates_without_reauthoring(self):
        self.select_episodes([1, 2])
        self.before_review = lambda episode, client: (_ for _ in ()).throw(WorkflowBlocked("fixture interrupted"))
        first = AutonomousWorkflow(self.ctx, self.client).run()
        self.assertEqual("needs_review", first["status"])
        next_revision(self.ctx)
        self.block_new_reviews = False
        self.before_review = lambda episode, client: None
        self.client = ControlledClient(self, "primary")
        self.clients.clear()
        result = AutonomousWorkflow(self.ctx, self.client).run()
        self.assertEqual("completed", result["status"], result["issues"])
        self.assertEqual([[1, 2]], self.author_batches)
        self.assertEqual([1, 2], [row["episode"] for row in result["receipt"]["bodyPasses"]])
        resumed_calls = self.client.calls + [call for client in self.clients for call in client.calls]
        self.assertEqual({"review-1-0-0", "review-2-0-0"},
                         {session for session, _ in resumed_calls if session.startswith("review-")})

    def test_invalid_review_concurrency_is_rejected_instead_of_enabling_parallelism(self):
        for value in (0, 5, True, False, "2", 2.0, None):
            with self.subTest(value=value):
                self.ctx.request["reviewConcurrency"] = value
                with self.assertRaisesRegex(ValueError, "并发数"):
                    AutonomousWorkflow(self.ctx, self.client)

    def test_subtitle_merge_preserves_a_concurrently_registered_review_document(self):
        workflow = AutonomousWorkflow(self.ctx, self.client)
        workflow.prepare()
        reading_documents = threading.Event()
        resume_prefetch = threading.Event()
        review_started = threading.Event()
        review_finished = threading.Event()
        errors = []

        class PausedDocuments(list):
            def __iter__(rows):
                if threading.current_thread().name == "fixture-prefetch":
                    reading_documents.set()
                    if not resume_prefetch.wait(3):
                        raise AssertionError("prefetch document snapshot was not released")
                return super().__iter__()

        workflow.docs = PausedDocuments(workflow.docs)
        def prefetch():
            try:
                workflow.prepare_media(3)
            except Exception as error:
                errors.append(error)
        def register_review():
            review_started.set()
            try:
                workflow.document("review-body-1", "source", {"episode": 1, "content": "待审正文"})
            except Exception as error:
                errors.append(error)
            finally:
                review_finished.set()

        author = threading.Thread(target=prefetch, name="fixture-prefetch")
        reviewer = threading.Thread(target=register_review, name="fixture-review")
        author.start()
        try:
            self.wait(reading_documents)
            # If a writer failed to hold the shared lock, deterministically
            # finish the competing write inside its read/replace window.
            unlocked = workflow._document_lock.acquire(blocking=False)
            if unlocked:
                workflow._document_lock.release()
            reviewer.start()
            self.wait(review_started)
            if unlocked:
                self.wait(review_finished)
        finally:
            resume_prefetch.set()
            author.join(3)
            if reviewer.ident is not None:
                reviewer.join(3)
        self.assertFalse(author.is_alive() or reviewer.is_alive())
        self.assertEqual([], errors)
        registered = {Path(row["file"]).name for row in workflow.docs}
        self.assertTrue({"template-structure.json", "subtitle-test.json", "review-body-1.json"}.issubset(registered))

    def test_scoped_retry_budget_ignores_frames_created_by_other_reviewers(self):
        workflow = AutonomousWorkflow(self.ctx, self.client)
        workflow.prepare()
        limits = []

        def response(prompt, images, output_schema, session, timeout_seconds, frame_limit=None):
            limits.append(frame_limit)
            if len(limits) == 1:
                self.client.last_frame_usage = 1
                # Another scoped reviewer adds five frames during this turn.
                # None may consume the author's remaining correction quota.
                for index in range(5):
                    path = self.ctx.run_dir / "evidence" / "ep-2" / f"frame-other-{index}.jpg"
                    media.write_json(path, {"otherReviewer": index})
                    record = {**self.frames[2], "file": str(path), "sha256": media.sha256(path), "timeSeconds": index + 1}
                    media.write_json(path.with_suffix(".json"), record)
                return {"invalid": True}
            self.client.last_frame_usage = 0
            return fixtures.body(1)

        with patch.object(self.client, "ask", side_effect=response):
            answer = workflow.ask("scoped author", "fixture", "body", lambda value: fixtures.v.body(value, 1),
                                  session="writer", frame_limit=4)
        self.assertEqual([4, 3], limits)
        self.assertEqual(1, answer["episode"])


class ParallelReplacementTests(unittest.TestCase):
    setUp = base_fixtures.ReplacementTests.setUp
    tearDown = base_fixtures.ReplacementTests.tearDown

    def test_reviewer_failure_preserves_replacement_draft_for_next_revision(self):
        self.ctx.request["reviewConcurrency"] = 2
        clients = []
        self.client.close = lambda: None

        class FailedReviewer:
            def __init__(client, scope):
                client.scope = scope
                client.closed = False
            def start(client):
                pass
            def close(client):
                client.closed = True
            def ask(client, *args, **kwargs):
                raise WorkflowBlocked("fixture replacement reviewer interrupted")

        def create_client(scope):
            client = FailedReviewer(scope)
            clients.append(client)
            return client

        def cancel_review_clients():
            for client in clients:
                client.close()

        self.ctx.create_client = create_client
        self.ctx.cancel_review_clients = cancel_review_clients
        workflow = Workflow(self.ctx, self.client)
        first = workflow.run()
        self.assertEqual("needs_review", first["status"])
        self.assertFalse(first["receipt"]["passed"])
        saved = self.ctx.checkpoints[workflow.pending_body_key(1)]
        self.assertTrue(saved["pending"])
        self.assertEqual("body-1", saved["writerSession"])
        self.assertEqual("丙" * 500, saved["body"]["content"])
        self.assertTrue(all(client.closed for client in clients))

        next_revision(self.ctx)
        self.client = base_fixtures.ReplacementClient(self.ctx, {"kind": "frame", "file": "unused", "sha256": "unused"})
        # Pending candidates now resume through the same isolated chain as
        # fresh work, so the second run needs a healthy scoped reviewer too.
        self.client.close = lambda: None
        def healthy_reviewer(scope):
            client = base_fixtures.ReplacementClient(self.ctx, {"kind": "frame", "file": "unused", "sha256": "unused"})
            client.start = lambda: None
            client.close = lambda: None
            clients.append(client)
            return client
        self.ctx.create_client = healthy_reviewer
        result = Workflow(self.ctx, self.client).run()
        self.assertEqual("completed", result["status"], result["issues"])
        calls = dict(self.client.calls + [call for client in clients if hasattr(client, "calls") for call in client.calls])
        self.assertNotIn("body-1", calls)
        self.assertIn("review-1-0-0", calls)
        self.assertEqual(saved["body"], result["result"]["episodes"][0])
        self.assertEqual("review-1-0-0", result["receipt"]["bodyPasses"][0]["reviewSession"])


if __name__ == "__main__":
    unittest.main()
