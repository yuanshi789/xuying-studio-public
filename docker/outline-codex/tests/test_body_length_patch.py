import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import validation as v
import test_autonomous_workflow as fixtures
from autonomous_workflow import AutonomousWorkflow


def mixed_length_batch():
    return {"kind": "episode_body_batch", "episodes": [
        {**fixtures.body(1), "summary": "甲" * 51, "synopsis": "乙" * 189, "content": "丙" * 444},
        {**fixtures.body(2), "summary": "丁" * 56, "synopsis": "戊" * 188, "content": "己" * 460}]}


def corrected_fields():
    return {"kind": "body_length_patch", "patches": [
        {"episode": 1, "field": "content", "value": "修" * 450},
        {"episode": 2, "field": "summary", "value": "订" * 50}]}


class LengthPatchValidationTests(unittest.TestCase):
    def setUp(self):
        self.original = mixed_length_batch()
        self.repairs = v.body_length_repairs(self.original, 10)

    def test_merge_changes_only_whitelisted_fields_and_does_not_mutate_original(self):
        before = copy.deepcopy(self.original)
        merged = v.merge_body_length_patch(self.original, corrected_fields(), self.repairs)
        self.assertEqual(before, self.original)
        self.assertEqual([(1, "content", 444, 450, 550), (2, "summary", 56, 45, 55)], [
            (row["episode"], row["field"], row["actual"], row["minimum"], row["maximum"]) for row in self.repairs])
        for old, new in zip(before["episodes"], merged["episodes"]):
            allowed = "content" if old["episode"] == 1 else "summary"
            for field in old:
                if field != allowed:
                    self.assertEqual(json.dumps(old[field], ensure_ascii=False).encode(),
                                     json.dumps(new[field], ensure_ascii=False).encode())
            self.assertFalse(v.length_issues(new, 10))

    def test_duplicate_missing_extra_and_wrong_episode_field_patches_are_rejected(self):
        valid = corrected_fields()
        invalid = []
        invalid.append({**valid, "patches": valid["patches"][:1]})
        invalid.append({**valid, "patches": [valid["patches"][0], valid["patches"][0]]})
        invalid.append({**valid, "patches": valid["patches"] + [{"episode": 1, "field": "summary", "value": "额" * 50}]})
        invalid.append({**valid, "patches": [{"episode": 1, "field": "summary", "value": "额" * 50},
                                             {"episode": 2, "field": "content", "value": "外" * 500}]})
        for field, value in (("episode", 99), ("episode", True), ("field", "notes"), ("value", " ")):
            changed = copy.deepcopy(valid)
            changed["patches"][0][field] = value
            invalid.append(changed)
        invalid.append({**valid, "notes": ["unauthorized"]})
        invalid.append(self.original)
        for value in invalid:
            with self.subTest(value=str(value)[:80]), self.assertRaises(v.InvalidOutput):
                v.merge_body_length_patch(self.original, value, self.repairs)
        self.assertEqual(mixed_length_batch(), self.original)

    def test_whitelist_uses_current_tolerance_and_handles_every_body_field(self):
        original = {"kind": "episode_body_batch", "episodes": [{
            **fixtures.body(7), "summary": "甲" * 44, "synopsis": "乙" * 221, "content": "丙" * 551}]}
        self.assertEqual(["summary", "synopsis", "content"], [row["field"] for row in v.body_length_repairs(original, 10)])
        self.assertEqual([], v.body_length_repairs(original, 20))


class LengthPatchWorkflowTests(unittest.TestCase):
    prefetch = fixtures.AutonomousWorkflowTests.prefetch
    select_episodes = fixtures.AutonomousWorkflowTests.select_episodes

    def setUp(self):
        fixtures.AutonomousWorkflowTests.setUp(self)
        self.select_episodes([1, 2])
        self.original = mixed_length_batch()
        self.patch_answer = corrected_fields()
        self.correction_calls = []
        self.author_calls = 0
        delegate = self.client.ask

        def response(prompt, images, output_schema, session, timeout_seconds, frame_limit=None):
            kind = output_schema["properties"]["kind"]["const"]
            if kind == "episode_body_batch":
                self.author_calls += 1
                return copy.deepcopy(self.original)
            if kind == "body_length_patch":
                self.correction_calls.append({"prompt": prompt, "images": images, "schema": output_schema,
                                              "session": session, "frameLimit": frame_limit})
                return copy.deepcopy(self.patch_answer)
            return delegate(prompt, images, output_schema, session, timeout_seconds, frame_limit)

        response_patch = patch.object(self.client, "ask", side_effect=response)
        response_patch.start()
        self.addCleanup(response_patch.stop)

    def test_short_patch_resumes_same_session_merges_full_candidate_and_still_reviews(self):
        result = AutonomousWorkflow(self.ctx, self.client).run()
        self.assertEqual("completed", result["status"], result["issues"])
        self.assertEqual(1, self.author_calls)
        self.assertEqual(1, len(self.correction_calls))
        correction = self.correction_calls[0]
        self.assertEqual(AutonomousWorkflow.AUTHOR_SESSION, correction["session"])
        self.assertEqual([], correction["images"])
        self.assertEqual(0, correction["frameLimit"])
        fields = json.loads(correction["prompt"].split("授权字数修订列表：", 1)[1])
        self.assertEqual({(1, "content"), (2, "summary")}, {(row["episode"], row["field"]) for row in fields})
        self.assertNotIn("己" * 460, correction["prompt"])
        self.assertNotIn("上一份候选JSON", correction["prompt"])
        expected = v.merge_body_length_patch(self.original, self.patch_answer, fields)
        candidates = [saved["candidate"] for key, saved in self.ctx.checkpoints.items() if key.startswith("candidate-body-")]
        self.assertEqual(expected["episodes"], sorted(candidates, key=lambda row: row["episode"]))
        self.assertEqual(["review-1-0-0", "review-2-0-0"], self.client.compact_reference_calls)
        # Payload reduction, not a claim about real provider latency: this
        # observed error shape needs only 500 replacement text characters.
        self.assertEqual(500, sum(v.count(row["value"]) for row in self.patch_answer["patches"]))
        self.assertEqual(1388, sum(v.count(row[field]) for row in expected["episodes"] for field in v.TARGETS))

    def test_bad_length_after_merge_is_saved_but_never_reaches_fact_review(self):
        self.patch_answer["patches"][0]["value"] = "修" * 449
        workflow = AutonomousWorkflow(self.ctx, self.client)
        result = workflow.run()
        self.assertEqual("needs_review", result["status"])
        self.assertEqual(1, self.author_calls)
        # The mock keeps returning the same short patch. The workflow retries
        # the focused repair up to its bounded limit, then preserves the
        # pending draft without entering factual review.
        self.assertEqual(2, len(self.correction_calls))
        self.assertFalse(result["receipt"]["passed"])
        self.assertEqual([], self.client.compact_reference_calls)
        self.assertFalse(any(key.startswith("candidate-body-") for key in self.ctx.checkpoints))
        saved = self.ctx.checkpoints[workflow.pending_body_key(1)]
        self.assertEqual("修" * 449, saved["body"]["content"])
        self.assertEqual(["content"], [issue["field"] for issue in saved["issues"]])
        self.assertEqual("订" * 50, self.ctx.checkpoints[workflow.pending_body_key(2)]["body"]["summary"])

    def test_multiple_focused_patches_converge_without_reopening_media(self):
        """A model may fix one field per turn; repeated turns still pass."""
        responses = [
            {"kind": "body_length_patch", "patches": [
                {"episode": 1, "field": "content", "value": "修" * 449},
                {"episode": 2, "field": "summary", "value": "订" * 44},
            ]},
            {"kind": "body_length_patch", "patches": [
                {"episode": 1, "field": "content", "value": "修" * 450},
                {"episode": 2, "field": "summary", "value": "订" * 45},
            ]},
        ]
        # Start from the mixed candidate but replace the fixture's single
        # correction response with two successive focused responses. The
        # first leaves both fields just below the minimum, the second reaches
        # the allowed range and should be the final patch.
        self.patch_answer = responses[0]
        calls = []
        original = self.client.ask

        def response(prompt, images, output_schema, session, timeout_seconds, frame_limit=None):
            kind = output_schema["properties"]["kind"]["const"]
            if kind == "body_length_patch":
                calls.append({"prompt": prompt, "images": images, "frameLimit": frame_limit})
                return copy.deepcopy(responses.pop(0))
            return original(prompt, images, output_schema, session, timeout_seconds, frame_limit)

        with patch.object(self.client, "ask", side_effect=response):
            result = AutonomousWorkflow(self.ctx, self.client).run()
        self.assertEqual("completed", result["status"], result["issues"])
        self.assertEqual(2, len(calls))
        self.assertTrue(all(not call["images"] and call["frameLimit"] == 0 for call in calls))
        for row in result["result"]["episodes"]:
            self.assertFalse(v.length_issues(row, 10))

    def test_unauthorized_patch_cannot_overwrite_preserved_draft(self):
        self.patch_answer["patches"].append({"episode": 1, "field": "summary", "value": "越" * 50})
        workflow = AutonomousWorkflow(self.ctx, self.client)
        result = workflow.run()
        self.assertEqual("needs_review", result["status"])
        self.assertFalse(result["receipt"]["passed"])
        self.assertEqual([], self.client.compact_reference_calls)
        self.assertEqual("甲" * 51, self.ctx.checkpoints[workflow.pending_body_key(1)]["body"]["summary"])
        self.assertEqual("丙" * 444, self.ctx.checkpoints[workflow.pending_body_key(1)]["body"]["content"])
        self.assertFalse((self.ctx.run_dir / "result.json").exists())


if __name__ == "__main__":
    unittest.main()
