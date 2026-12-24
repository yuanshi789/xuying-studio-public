import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import media_tools as media
from codex_rpc import CodexClient
from run_store import RunCancelled, RunnerError
from workflow import Workflow
from test_rpc import Context as RPCContext
from test_workflow import Context as WorkflowContext


class FrameBudgetAPITests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.context = WorkflowContext(Path(self.temporary.name))
        self.rpc_context = RPCContext(self.context.run_dir)
        self.rpc_context.request = self.context.request
        self.rpc_context.source_root = self.context.source_root
        self.client = CodexClient(self.rpc_context, ["unused-transport"], {"PATH": os.environ["PATH"]})
        self.addCleanup(self.client.close)
        self.video = self.context.source_root / "fixture.mp4"
        self.video.write_bytes(b"immutable frame source")
        stat = self.video.stat()
        self.manifest = {"sourceRoot": str(self.context.source_root), "runDir": str(self.context.run_dir),
                         "videos": [{"episode": 1, "path": str(self.video), "sha256": media.sha256(self.video),
                                     "sourceStat": [stat.st_size, stat.st_mtime_ns], "durationSeconds": 40}]}
        self.workflow = Workflow(self.context, self.client)
        self.workflow.manifest = self.manifest
        self.extracted = []
        process_patch = patch.object(media, "run_process", side_effect=self.fake_extract)
        process_patch.start()
        self.addCleanup(process_patch.stop)
        self.answer = {"kind": "episode_body", "episode": 1, "summary": "甲" * 50,
                       "synopsis": "乙" * 200, "content": "丙" * 500, "notes": []}

    def fake_extract(self, argv, check, timeout=180):
        check()
        self.assertEqual("ffmpeg", argv[0])
        stamp = argv[argv.index("-ss") + 1]
        self.extracted.append(float(stamp))
        Path(argv[-1]).write_bytes(("actual fixture frame at " + stamp).encode())
        return b""

    @property
    def budget_file(self):
        return self.context.run_dir / media.FRAME_BUDGET_FILE

    def current_budget(self):
        return json.loads(self.budget_file.read_text())

    def frame(self, second):
        return media.extract_frame(self.manifest, 1, second, self.rpc_context.require_active)

    def ask_workflow(self, **options):
        return self.workflow.ask("原文候选", "按源证据输出本集", "body", lambda answer: None,
                                 session="writer", **options)

    def test_rpc_explicit_twelve_allows_twelve_new_frames_but_not_thirteen(self):
        def model_turn(*args, **kwargs):
            self.assertEqual(12, self.current_budget()["limit"])
            for second in range(12):
                self.frame(second)
            self.assertEqual(12, self.current_budget()["used"])
            with self.assertRaisesRegex(ValueError, "上限"):
                self.frame(12)
            return self.answer
        with patch.object(self.client, "_ask", side_effect=model_turn):
            self.assertEqual(self.answer, self.client.ask("candidate", frame_limit=12))
        self.assertFalse(self.budget_file.exists())
        self.assertEqual(12, len(media.collect_frames(self.context.run_dir, self.manifest)))

    def test_rpc_zero_reuses_existing_frame_and_rejects_new_frame(self):
        existing = self.frame(0)
        def model_turn(*args, **kwargs):
            self.assertEqual(0, self.current_budget()["limit"])
            self.assertEqual(existing, self.frame(0))
            with self.assertRaisesRegex(ValueError, "上限"):
                self.frame(1)
            self.assertEqual(0, self.current_budget()["used"])
            return self.answer
        with patch.object(self.client, "_ask", side_effect=model_turn):
            self.client.ask("reuse evidence", frame_limit=0)
        self.assertEqual([0], self.extracted)
        self.assertFalse(self.budget_file.exists())

    def test_rpc_omitted_budget_keeps_the_four_frame_default(self):
        def model_turn(*args, **kwargs):
            self.assertEqual(4, self.current_budget()["limit"])
            for second in range(4):
                self.frame(second)
            with self.assertRaisesRegex(ValueError, "上限"):
                self.frame(4)
            return self.answer
        with patch.object(self.client, "_ask", side_effect=model_turn):
            self.client.ask("default behavior")
        self.assertEqual(4, len(self.extracted))
        self.assertFalse(self.budget_file.exists())

    def test_rpc_invalid_budget_never_overwrites_an_existing_marker(self):
        media.begin_frame_budget(self.context.run_dir, "owned-turn", 4)
        before = self.budget_file.read_bytes()
        with patch.object(self.client, "_ask", side_effect=AssertionError("invalid budget reached model")):
            for invalid in (-1, 13, True, False, 0.0, 1.5, "12", None):
                with self.subTest(frame_limit=invalid), self.assertRaises(RunnerError) as error:
                    self.client.ask("invalid", frame_limit=invalid)
                self.assertEqual("INVALID_FRAME_BUDGET", error.exception.code)
                self.assertEqual(before, self.budget_file.read_bytes())
        media.end_frame_budget(self.context.run_dir, "owned-turn")

    def test_rpc_failure_and_cancellation_remove_marker_without_deleting_valid_evidence(self):
        for error in (RunnerError("MODEL_ERROR", "failed request"), RunCancelled()):
            def model_turn(*args, **kwargs):
                self.frame(0)
                raise error
            with self.subTest(error=type(error).__name__), patch.object(self.client, "_ask", side_effect=model_turn):
                with self.assertRaises(type(error)):
                    self.client.ask("failed turn", frame_limit=12)
            self.assertFalse(self.budget_file.exists())
            self.assertEqual(1, len(media.collect_frames(self.context.run_dir, self.manifest)))

    def test_format_correction_receives_only_remaining_new_frame_allowance(self):
        # Existing navigation is free; repeated use of newly created frames
        # is also free. Only the eight actual new files reduce round two.
        self.frame(20)
        self.frame(21)
        limits = []
        def model_turn(*args, **kwargs):
            limits.append(self.current_budget()["limit"])
            if len(limits) == 1:
                for second in range(8):
                    self.frame(second)
                self.frame(0)
                self.frame(20)
                raise RunnerError("INVALID_RESULT", "not JSON")
            self.frame(0)
            self.frame(21)
            for second in range(8, 12):
                self.frame(second)
            with self.assertRaisesRegex(ValueError, "上限"):
                self.frame(12)
            return self.answer
        with patch.object(self.client, "_ask", side_effect=model_turn):
            self.assertEqual(self.answer, self.ask_workflow(frame_limit=12))
        self.assertEqual([12, 4], limits)
        self.assertEqual(14, len(media.collect_frames(self.context.run_dir, self.manifest)))
        self.assertEqual(2, self.workflow.usage["calls"])
        self.assertFalse(self.budget_file.exists())

    def test_schema_correction_after_exhaustion_has_zero_new_frames(self):
        limits = []
        def model_turn(*args, **kwargs):
            limits.append(self.current_budget()["limit"])
            if len(limits) == 1:
                for second in range(12):
                    self.frame(second)
                return {"wrong": "schema"}
            self.frame(0)
            with self.assertRaisesRegex(ValueError, "上限"):
                self.frame(12)
            return self.answer
        with patch.object(self.client, "_ask", side_effect=model_turn):
            self.assertEqual(self.answer, self.ask_workflow(frame_limit=12))
        self.assertEqual([12, 0], limits)
        self.assertEqual(12, len(self.extracted))
        self.assertFalse(self.budget_file.exists())

    def test_workflow_default_keeps_legacy_four_per_turn_behavior(self):
        limits = []
        def model_turn(*args, **kwargs):
            limits.append(self.current_budget()["limit"])
            base = 0 if len(limits) == 1 else 4
            for second in range(base, base + 4):
                self.frame(second)
            return {"wrong": "schema"} if len(limits) == 1 else self.answer
        with patch.object(self.client, "_ask", side_effect=model_turn):
            self.ask_workflow()
        self.assertEqual([4, 4], limits)
        self.assertEqual(8, len(self.extracted))

    def test_cached_workflow_result_does_not_start_a_new_budget_or_model_call(self):
        with patch.object(self.client, "_ask", return_value=self.answer):
            self.ask_workflow(frame_limit=12)
        calls = self.workflow.usage["calls"]
        with patch.object(self.client, "_ask", side_effect=AssertionError("cached result called model")):
            self.assertEqual(self.answer, self.ask_workflow(frame_limit=12))
        self.assertEqual(calls, self.workflow.usage["calls"])
        self.assertFalse(self.budget_file.exists())

    def test_workflow_rejects_invalid_explicit_budget_before_counting_a_model_call(self):
        with patch.object(self.client, "_ask", side_effect=AssertionError("invalid budget reached model")):
            for invalid in (-1, 13, True, False, 0.0, 1.5, "12"):
                with self.subTest(frame_limit=invalid), self.assertRaises((RunnerError, ValueError)):
                    self.ask_workflow(frame_limit=invalid)
                self.assertEqual(0, self.workflow.usage["calls"])
                self.assertFalse(self.budget_file.exists())


if __name__ == "__main__":
    unittest.main()
