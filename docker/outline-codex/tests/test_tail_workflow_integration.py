"""The selected ending image reaches each model role as real frame evidence."""
import copy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import media_tools as media
import tail_evidence as tails
import validation as v
from autonomous_workflow import AutonomousWorkflow
from compact_evidence import evidence_id
import test_autonomous_workflow as fixtures


class TailWorkflowIntegrationTests(unittest.TestCase):
    setUp = fixtures.AutonomousWorkflowTests.setUp
    prefetch = fixtures.AutonomousWorkflowTests.prefetch
    select_episodes = fixtures.AutonomousWorkflowTests.select_episodes

    def selected_tail(self):
        frame = dict(self.frames[1], timeSeconds=58.5)
        path = Path(frame["file"]).parent / "frame-tail-integration.jpg"
        path.write_bytes(b"native-frame-fixture")
        frame.update(file=str(path), sha256=media.sha256(path))
        media.write_json(path.with_suffix(".json"), frame)
        frame["evidenceId"] = evidence_id(frame)
        location = {"episode": 1, "frames": [frame], "cueKind": "uncovered_tail",
                    "selectionReason": "distinct_unverified_ocr_text_candidate", "window": {"start": 55, "end": 59.999},
                    "frameTextHints": [{"recognitionStatus": "unverified-ocr", "lines": [{"text": "未核实的OCR候选", "confidence": .9}]}]}
        return frame, {"status": "ready", "locations": [location]}

    def test_identity_author_review_and_repair_receive_selected_native_image(self):
        self.select_episodes([1])
        frame, prepared = self.selected_tail()
        actual_calls = []
        original_ask = self.client.ask
        reviews = 0

        def ask(prompt, images, output_schema, session, timeout_seconds, frame_limit=None):
            nonlocal reviews
            kind = output_schema["properties"]["kind"]["const"]
            actual_calls.append((kind, list(images), prompt))
            result = original_ask(prompt, images, output_schema, session, timeout_seconds, frame_limit)
            if kind == "body_review" and reviews == 0:
                result["passed"] = False
                result["checks"][-1]["status"] = "needs_revision"
                result["issues"] = [{"field": "content", "code": "missing", "quote": "",
                                     "detail": "片尾遗漏，需要回查原图", "references": [{"id": frame["evidenceId"]}]}]
                reviews += 1
            return result

        self.client.ask = ask
        with patch.object(tails, "prepare", return_value=prepared):
            workflow = AutonomousWorkflow(self.ctx, self.client)
            result = workflow.run()
        self.assertEqual("completed", result["status"], result["issues"])
        for role in ("identity_ledger_batch", "episode_body_batch", "body_review", "body_patch"):
            calls = [row for row in actual_calls if row[0] == role]
            self.assertTrue(calls, role)
            for _, images, prompt in calls:
                self.assertIn(frame["file"], images, role)
                self.assertIn("unverified-ocr", prompt, role)
                self.assertIn("抽样不证明片尾已完整覆盖", prompt, role)
        self.assertEqual(2, sum(kind == "body_review" for kind, _, _ in actual_calls))
        self.assertEqual([1], [row["episode"] for row in result["receipt"]["bodyPasses"]])
        # OCR navigation did not become an independently citable subtitle.
        subtitle_docs = [row for row in workflow.evidence().documents.values() if row["kind"] == "subtitle"]
        self.assertTrue(subtitle_docs)
        self.assertTrue(all("未核实的OCR候选" not in str(row["data"]) for row in subtitle_docs))

    def test_incomplete_tail_evidence_blocks_model_and_export(self):
        self.select_episodes([1])
        with patch.object(tails, "prepare", return_value={"status": "incomplete", "locations": [], "reason": "ocr_unavailable_or_invalid"}):
            result = AutonomousWorkflow(self.ctx, self.client).run()
        self.assertEqual("needs_review", result["status"])
        self.assertEqual([], self.client.calls)
        self.assertFalse(result["receipt"]["passed"])
        self.assertFalse((self.ctx.run_dir / "result.json").exists())
        self.assertIn("尾段补证尚未完成", result["issues"][0])

    def test_selected_tail_frame_cannot_change_before_review(self):
        self.select_episodes([1])
        frame, prepared = self.selected_tail()
        with patch.object(tails, "prepare", return_value=prepared):
            workflow = AutonomousWorkflow(self.ctx, self.client)
            workflow.prepare()
            workflow.prepare_media(1)
        Path(frame["file"]).write_bytes(b"changed after selection")
        with self.assertRaises(ValueError):
            workflow.review_body(v.body(fixtures.body(1), 1), 0)
        self.assertEqual([], self.client.calls)
        self.assertEqual([], workflow.passes)

    def test_repair_keeps_all_tail_images_when_name_evidence_fills_the_budget(self):
        self.select_episodes([1])
        workflow = AutonomousWorkflow(self.ctx, self.client)
        workflow.prepare()

        def native(seconds):
            frame = dict(self.frames[1], timeSeconds=seconds)
            path = Path(frame["file"]).parent / f"frame-budget-{seconds}.jpg"
            path.write_bytes(str(seconds).encode())
            frame.update(file=str(path), sha256=media.sha256(path))
            media.write_json(path.with_suffix(".json"), frame)
            frame["evidenceId"] = evidence_id(frame)
            return frame

        issue_frames = [native(second) for second in (10, 11, 12, 13)]
        name_frames = [native(second) for second in (20, 21, 22, 23, 24)]
        tail_frames = [native(second) for second in (56, 58, 59)]
        details = {row["file"]: {"id": row["evidenceId"], "episode": 1, "timeSeconds": row["timeSeconds"],
                               "cueKind": "uncovered_tail" if row in tail_frames else "self_introduction"}
                   for row in name_frames + tail_frames}
        issues = [{"references": [{**{key: row[key] for key in ("kind", "file", "sha256", "episode", "timeSeconds")},
                                   "pointer": "", "quote": ""}]} for row in issue_frames]
        with patch.object(workflow, "factual_image_details", return_value=details):
            images, _ = workflow.repair_images(1, issues)
        self.assertLessEqual(len(images), 9)
        self.assertTrue({row["file"] for row in issue_frames + tail_frames}.issubset(images))


if __name__ == "__main__":
    unittest.main()
