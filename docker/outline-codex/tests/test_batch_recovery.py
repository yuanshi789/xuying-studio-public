import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import validation as v
from autonomous_workflow import AutonomousWorkflow
from run_store import RunCancelled
from workflow import WorkflowBlocked
import test_autonomous_workflow as fixtures
from test_autonomous_workflow import BatchClient, body
from test_pending_review import next_revision


class RecoveryClient(BatchClient):
    def __init__(self, context, frames):
        super().__init__(context, frames)
        self.author_attempts = []
        self.repair_attempts = []
        self.author_reply = lambda attempt: [{**body(1), "summary": "初" * 80}, body(2)]
        self.repair_size = 50

    def ask(self, prompt, images, output_schema, session, timeout_seconds, frame_limit=None):
        kind = output_schema["properties"]["kind"]["const"]
        if kind in {"episode_body_batch", "body_length_patch"}:
            self.calls.append((session, prompt))
            self.author_attempts.append(prompt)
            rows = copy.deepcopy(self.author_reply(len(self.author_attempts)))
            if kind == "episode_body_batch":
                return {"kind": kind, "episodes": rows}
            repairs = json.loads(prompt.split("授权字数修订列表：", 1)[1])
            drafts = {row["episode"]: row for row in rows}
            return {"kind": kind, "patches": [{"episode": row["episode"], "field": row["field"],
                "value": drafts[row["episode"]][row["field"]]} for row in repairs]}
        if kind == "body_patch":
            self.calls.append((session, prompt))
            self.repair_attempts.append(session)
            return {"kind": kind, "patches": [{"field": "summary", "value": "修" * self.repair_size}]}
        return super().ask(prompt, images, output_schema, session, timeout_seconds, frame_limit)


class BatchRecoveryTests(unittest.TestCase):
    prefetch = fixtures.AutonomousWorkflowTests.prefetch
    select_episodes = fixtures.AutonomousWorkflowTests.select_episodes

    def setUp(self):
        fixtures.AutonomousWorkflowTests.setUp(self)
        self.select_episodes([1, 2])
        self.client = RecoveryClient(self.ctx, self.frames)

    def pending(self):
        return {value["body"]["episode"]: value for key, value in self.ctx.checkpoints.items()
                if key.startswith("pending-body-") and value.get("pending")}

    def assert_unreleased(self, result, approved_episodes=()):
        self.assertEqual("needs_review", result["status"], result["issues"])
        self.assertFalse(result["receipt"]["passed"])
        actual = sorted(value["body"]["episode"] for key, value in self.ctx.checkpoints.items()
                        if key.startswith("approved-body-"))
        self.assertEqual(list(approved_episodes), actual)
        self.assertFalse((self.ctx.run_dir / "result.json").exists())

    def test_call_budget_after_first_answer_keeps_both_drafts_without_approval(self):
        # One call is reserved for the bounded identity ledger; the second
        # call submits the author batch before the workflow preserves drafts.
        self.ctx.request["maxModelCalls"] = 2
        workflow = AutonomousWorkflow(self.ctx, self.client)
        result = workflow.run()
        self.assert_unreleased(result)
        self.assertEqual(1, len(self.client.author_attempts))
        self.assertEqual([], workflow.passes)
        self.assertEqual([1, 2], [row["episode"] for row in result["preview"]["episodes"]])
        self.assertFalse(any(key.startswith("candidate-body-") for key in self.ctx.checkpoints))
        saved = self.pending()
        self.assertEqual({1, 2}, set(saved))
        self.assertEqual(["summary"], [issue["field"] for issue in saved[1]["issues"]])
        self.assertEqual([], saved[2]["issues"])
        self.assertEqual(body(2)["notes"], saved[2]["authorNotes"])
        self.assertEqual("初" * 80, saved[1]["body"]["summary"])
        self.assertTrue(any("阶段稿已保存" in label and len(data["preview"]["episodes"]) == 2
                            for label, data in self.ctx.updates))

    def test_time_budget_between_answer_and_correction_keeps_the_saved_drafts(self):
        workflow = AutonomousWorkflow(self.ctx, self.client)
        update = self.ctx.update

        def progress(label, **values):
            update(label, **values)
            if "阶段稿已保存" in label:
                workflow.started -= workflow.seconds

        with patch.object(self.ctx, "update", side_effect=progress):
            result = workflow.run()
        self.assert_unreleased(result)
        self.assertEqual(1, len(self.client.author_attempts))
        self.assertEqual({1, 2}, set(self.pending()))
        self.assertTrue(any("总处理时间" in issue for issue in result["issues"]))
        self.assertEqual([], workflow.passes)

    def test_repeated_failed_revisions_repair_latest_draft_without_rescanning_batch(self):
        self.ctx.request["maxRepairRounds"] = 0
        self.client.author_reply = lambda attempt: [
            {**body(1), "summary": ("初" * 70 if attempt == 1 else "新" * 80)}, body(2)]
        first = AutonomousWorkflow(self.ctx, self.client).run()
        self.assert_unreleased(first)
        self.assertEqual("新" * 80, self.pending()[1]["body"]["summary"])

        next_revision(self.ctx)
        self.client.repair_size = 60
        second = AutonomousWorkflow(self.ctx, self.client).run()
        self.assert_unreleased(second, approved_episodes=[2])
        self.assertEqual([1, 2], [row["episode"] for row in second["preview"]["episodes"]])
        self.assertEqual("修" * 60, self.pending()[1]["body"]["summary"])
        self.assertEqual({1}, set(self.pending()))
        self.assertEqual([2], second["receipt"]["recoveryProgress"]["approvedEpisodes"])
        self.assertEqual(body(2)["content"], second["preview"]["episodes"][1]["content"])

        next_revision(self.ctx)
        self.client.repair_size = 50
        result = AutonomousWorkflow(self.ctx, self.client).run()
        self.assertEqual("completed", result["status"], result["issues"])
        # The initial invalid body plus three focused length patches are all
        # recorded in the author channel before the revision is stopped.
        self.assertEqual(4, len(self.client.author_attempts))
        self.assertEqual(["resume-repair-1-1", "resume-repair-1-2"], self.client.repair_attempts)
        self.assertEqual([1, 2], [row["episode"] for row in result["receipt"]["bodyPasses"]])
        calls = dict(self.client.calls)
        self.assertIn("修" * 60, calls["resume-repair-1-2"])
        self.assertIn("第2集待核线索", calls["review-2-0-0"])
        self.assertTrue(all(row["reviewSession"] for row in result["receipt"]["bodyPasses"]))

    def test_recovered_length_repair_cannot_skip_independent_review(self):
        # Leave room for identity plus the initial author batch; the next
        # revision exercises the independent repair/review path.
        self.ctx.request["maxModelCalls"] = 2
        self.assert_unreleased(AutonomousWorkflow(self.ctx, self.client).run())
        next_revision(self.ctx)
        self.ctx.request["maxModelCalls"] = 120
        self.client.block_review = True
        result = AutonomousWorkflow(self.ctx, self.client).run()
        self.assert_unreleased(result)
        self.assertEqual(1, len(self.client.author_attempts))
        self.assertEqual(["resume-repair-1-1"], self.client.repair_attempts)
        self.assertTrue(any(session.startswith("review-") for session, _ in self.client.calls))
        self.assertFalse(any(session.startswith("core-") for session, _ in self.client.calls))

    def test_stop_between_episode_saves_prevents_later_checkpoint_writes(self):
        stopped = False
        checkpoint = self.ctx.checkpoint
        writes = []

        def active():
            if stopped:
                raise RunCancelled()

        def save(key, value):
            nonlocal stopped
            active()
            writes.append(key)
            checkpoint(key, value)
            if key.startswith("pending-body-"):
                stopped = True

        with patch.object(self.ctx, "require_active", side_effect=active), \
             patch.object(self.ctx, "checkpoint", side_effect=save):
            with self.assertRaises(RunCancelled):
                AutonomousWorkflow(self.ctx, self.client).run()
        self.assertEqual({1}, set(self.pending()))
        self.assertEqual(1, sum(key.startswith("pending-body-") for key in writes))
        self.assertFalse(any(key.startswith(("candidate-body-", "approved-body-")) for key in writes))
        self.assertEqual(1, len(self.client.author_attempts))

    def test_incomplete_episode_is_not_saved_but_other_complete_episode_is_retained(self):
        self.client.author_reply = lambda attempt: [{**body(1), "content": " "}, body(2)]
        result = AutonomousWorkflow(self.ctx, self.client).run()
        self.assert_unreleased(result)
        self.assertEqual({2}, set(self.pending()))
        self.assertEqual([2], [row["episode"] for row in result["preview"]["episodes"]])
        self.assertFalse(any(key.startswith("candidate-body-") for key in self.ctx.checkpoints))

    def test_next_revision_does_not_reauthor_the_following_pending_episode(self):
        self.client.author_reply = lambda attempt: [{**body(1), "content": " "}, body(2)]
        self.assert_unreleased(AutonomousWorkflow(self.ctx, self.client).run())
        next_revision(self.ctx)
        self.client.author_reply = lambda attempt: [body(1)]
        result = AutonomousWorkflow(self.ctx, self.client).run()
        self.assertEqual("completed", result["status"], result["issues"])
        resumed_prompt = self.client.author_attempts[-1]
        self.assertIn("本批次集号：[1]", resumed_prompt)
        self.assertNotIn('"episode": 2', resumed_prompt.split("本批原始证据：", 1)[1])
        self.assertEqual([1, 2], [row["episode"] for row in result["receipt"]["bodyPasses"]])
        self.assertIn("review-2-0-0", dict(self.client.calls))

    def test_failed_batch_checkpoints_remain_bound_to_inputs_runtime_and_content(self):
        self.ctx.request["maxModelCalls"] = 2
        workflow = AutonomousWorkflow(self.ctx, self.client)
        self.assert_unreleased(workflow.run())
        old_key = workflow.pending_body_key(1)
        self.ctx.runtime_identity["runtimeFingerprint"] = "d" * 64
        self.assertIsNone(AutonomousWorkflow(self.ctx, self.client).load_pending_body(1))
        self.ctx.runtime_identity["runtimeFingerprint"] = "c" * 64
        self.ctx.request["input"]["videos"][0]["sha256"] = "e" * 64
        self.assertIsNone(AutonomousWorkflow(self.ctx, self.client).load_pending_body(1))
        self.ctx.request["input"]["videos"][0]["sha256"] = "1" * 64
        self.ctx.checkpoints[old_key]["body"]["summary"] = "篡改"
        with self.assertRaisesRegex(WorkflowBlocked, "检查点不匹配"):
            AutonomousWorkflow(self.ctx, self.client).load_pending_body(1)


if __name__ == "__main__":
    unittest.main()
