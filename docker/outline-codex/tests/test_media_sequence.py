import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import media_tools as media
from run_store import RunCancelled


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg is required for real frame extraction")
class SequenceEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixtures = tempfile.TemporaryDirectory()
        cls.video = Path(cls.fixtures.name) / "fixture.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                        "testsrc2=size=96x64:rate=10", "-t", "5", "-c:v", "mpeg4", "-q:v", "2",
                        "-y", str(cls.video)], check=True, capture_output=True)

    @classmethod
    def tearDownClass(cls):
        cls.fixtures.cleanup()

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.source = self.root / "source"
        self.source.mkdir()
        self.video = self.source / "fixture.mp4"
        shutil.copyfile(type(self).video, self.video)
        self.run_dir = self.root / "run"
        self.run_dir.mkdir()
        stat = self.video.stat()
        self.manifest = {"sourceRoot": str(self.source), "runDir": str(self.run_dir), "videos": [
            {"episode": 1, "path": str(self.video), "sha256": media.sha256(self.video),
             "sourceStat": [stat.st_size, stat.st_mtime_ns], "durationSeconds": 5,
             "width": 96, "height": 64, "hasAudio": False}]}

    def sequence(self, start=0.0, end=3.0, count=4, check=lambda: None):
        return media.extract_sequence(self.manifest, 1, start, end, check, count)

    def budget_used(self):
        return json.loads((self.run_dir / media.FRAME_BUDGET_FILE).read_text())["used"]

    def test_real_native_frames_have_complete_evidence_and_millisecond_labels(self):
        from PIL import Image, ImageDraw
        labels = []
        original_text = ImageDraw.ImageDraw.text
        def record_text(draw, xy, text, *args, **kwargs):
            labels.append(text)
            return original_text(draw, xy, text, *args, **kwargs)
        source_sha = media.sha256(self.video)
        media.begin_frame_budget(self.run_dir, "review")
        with patch.object(ImageDraw.ImageDraw, "text", new=record_text):
            result = self.sequence(0.125, 3.125)
        self.assertEqual(4, result["count"])
        self.assertEqual([0.125, 1.125, 2.125, 3.125], [item["timeSeconds"] for item in result["frames"]])
        self.assertEqual([f"EP 1  {stamp:.3f}s" for stamp in [0.125, 1.125, 2.125, 3.125]], labels)
        self.assertEqual(source_sha, media.sha256(self.video))
        self.assertEqual(4, self.budget_used())
        self.assertEqual(result["boardSha256"], media.sha256(Path(result["board"])))
        with Image.open(result["board"]) as board:
            self.assertEqual((1280, 204), board.size)
        registered = media.collect_frames(self.run_dir, self.manifest)
        for frame in result["frames"]:
            self.assertIn(frame, registered)
            self.assertEqual(frame, json.loads(Path(frame["file"]).with_suffix(".json").read_text()))
            with Image.open(frame["file"]) as native:
                self.assertEqual((96, 64), native.size)
        self.assertEqual(4, len({frame["sha256"] for frame in result["frames"]}))

    def test_budget_rejects_whole_request_before_any_new_frame(self):
        existing = media.extract_frame(self.manifest, 1, 0, lambda: None)
        before = Path(existing["file"]).read_bytes()
        media.begin_frame_budget(self.run_dir, "review", limit=4)
        with self.assertRaisesRegex(ValueError, "需要新增5张"):
            self.sequence(count=6)
        self.assertEqual(0, self.budget_used())
        self.assertEqual([existing], media.collect_frames(self.run_dir, self.manifest))
        self.assertEqual(before, Path(existing["file"]).read_bytes())
        self.assertFalse(list(self.run_dir.rglob("sequence-*.jpg")))

    def test_repeated_sequences_reuse_native_frames_without_consuming_slots(self):
        media.begin_frame_budget(self.run_dir, "review")
        first = self.sequence()
        with patch.object(media, "run_process", side_effect=AssertionError("cached frames must be reused")):
            second = self.sequence()
        self.assertEqual(first, second)
        self.assertEqual(4, self.budget_used())

    def test_cancel_rolls_back_new_frames_and_budget_but_preserves_existing_evidence(self):
        existing = media.extract_frame(self.manifest, 1, 0, lambda: None)
        original_process = media.run_process
        calls = []
        def cancel_second(argv, check, timeout=180):
            calls.append(argv)
            if len(calls) == 2:
                Path(argv[-1]).write_bytes(b"partial frame")
                raise RunCancelled()
            return original_process(argv, check, timeout)
        media.begin_frame_budget(self.run_dir, "review")
        with patch.object(media, "run_process", side_effect=cancel_second):
            with self.assertRaises(RunCancelled):
                self.sequence()
        self.assertEqual(0, self.budget_used())
        self.assertEqual([existing], media.collect_frames(self.run_dir, self.manifest))
        self.assertEqual(1, len(list(self.run_dir.rglob("*.jpg"))))

    def test_cancel_during_board_render_leaves_no_batch_artifacts(self):
        from PIL import Image
        media.begin_frame_budget(self.run_dir, "review")
        with patch.object(Image, "new", side_effect=RunCancelled()):
            with self.assertRaises(RunCancelled):
                self.sequence()
        self.assertEqual(0, self.budget_used())
        self.assertEqual([], media.collect_frames(self.run_dir, self.manifest))
        self.assertFalse(list(self.run_dir.rglob("*.jpg")))

    def test_window_and_count_validation_do_not_clamp_or_silently_drop_frames(self):
        invalid = [(-1, 2, 4), (0, 4.001, 4), (2, 1, 4), (0, 0, 4), (1, 5, 4),
                   (4.9, 4.9996, 4), (float("nan"), 1, 4), (0, float("inf"), 4),
                   (False, 1, 4), (0, 1, 1), (0, 1, 13), (0, 1, True),
                   (0, 1, 4.0), (0, 0.001, 4)]
        with patch.object(media, "run_process", side_effect=AssertionError("invalid input reached ffmpeg")):
            for start, end, count in invalid:
                with self.subTest(start=start, end=end, count=count):
                    with self.assertRaises(ValueError):
                        self.sequence(start, end, count)
            with self.assertRaises(ValueError):
                media.extract_sequence(self.manifest, 2, 0, 1, lambda: None, 4)
        self.assertFalse((self.run_dir / "evidence").exists())

    def test_modified_source_is_rejected_before_new_evidence(self):
        with self.video.open("ab") as stream:
            stream.write(b"changed")
        with self.assertRaisesRegex(ValueError, "原视频发生变化"):
            self.sequence()
        self.assertFalse((self.run_dir / "evidence").exists())

    def test_maximum_sequence_is_complete_without_stage_budget(self):
        result = self.sequence(0, 4, 12)
        self.assertEqual(12, len(result["frames"]))
        self.assertEqual(12, len(media.collect_frames(self.run_dir, self.manifest)))
        self.assertEqual(0, result["frames"][0]["timeSeconds"])
        self.assertEqual(4, result["frames"][-1]["timeSeconds"])

    def test_cli_runs_real_sequence_and_default_count_is_explicitly_budgeted(self):
        context = self.run_dir / "media-context.json"
        media.write_json(context, self.manifest)
        command = [sys.executable, str(Path(media.__file__).resolve()), "sequence", "--context", str(context),
                   "--episode", "1", "--start", "0", "--end", "3"]
        media.begin_frame_budget(self.run_dir, "review")
        rejected = subprocess.run(command, text=True, capture_output=True, timeout=20)
        self.assertNotEqual(0, rejected.returncode)
        self.assertIn("需要新增6张", rejected.stderr)
        self.assertEqual(0, self.budget_used())
        accepted = subprocess.run(command + ["--count", "4"], text=True, capture_output=True, check=True, timeout=20)
        result = json.loads(accepted.stdout)
        self.assertEqual(4, result["count"])
        self.assertEqual(4, len(result["frames"]))
        self.assertTrue(Path(result["board"]).is_file())
        self.assertEqual(4, self.budget_used())

    def test_cli_termination_rolls_back_in_progress_batch(self):
        context = self.run_dir / "media-context.json"
        media.write_json(context, self.manifest)
        media.begin_frame_budget(self.run_dir, "review")
        command = [sys.executable, str(Path(media.__file__).resolve()), "sequence", "--context", str(context),
                   "--episode", "1", "--start", "0", "--end", "3", "--count", "4"]
        with subprocess.Popen(command, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            deadline = time.monotonic() + 5
            while not list(self.run_dir.rglob("frame-*.json")) and process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.005)
            self.assertIsNone(process.poll(), "sequence should still be extracting after its first frame")
            process.terminate()
            _, error = process.communicate(timeout=5)
        self.assertNotEqual(0, process.returncode)
        self.assertIn("连续抽帧已取消", error)
        self.assertEqual(0, self.budget_used())
        self.assertEqual([], media.collect_frames(self.run_dir, self.manifest))
        self.assertFalse(list(self.run_dir.rglob("*.jpg")))

    def test_cli_signal_during_child_registration_reaps_before_rollback(self):
        context = self.run_dir / "media-context.json"
        media.write_json(context, self.manifest)
        media.begin_frame_budget(self.run_dir, "review")
        argv = [str(Path(media.__file__).resolve()), "sequence", "--context", str(context),
                "--episode", "1", "--start", "0", "--end", "3", "--count", "4"]
        original_popen, original_unlink = subprocess.Popen, Path.unlink
        owned, rollback_statuses = [], []

        def spawn_then_signal(command, **kwargs):
            # Make the real child outlive spawn, and deliver SIGTERM before
            # run_process receives its Popen handle. No timing sleep in the
            # parent or unrelated process is needed to exercise this window.
            script = "import pathlib,time; time.sleep(.25); pathlib.Path(" + repr(command[-1]) + ").write_bytes(b'late frame')"
            child = original_popen([sys.executable, "-c", script], **kwargs)
            owned.append(child)
            os.kill(os.getpid(), signal.SIGTERM)
            return child

        def inspect_rollback(path, *args, **kwargs):
            if path.name.startswith("frame-") and path.suffix == ".jpg":
                rollback_statuses.append([child.poll() for child in owned])
            return original_unlink(path, *args, **kwargs)

        try:
            with patch.object(sys, "argv", argv), patch.object(media.subprocess, "Popen", side_effect=spawn_then_signal), \
                 patch.object(Path, "unlink", new=inspect_rollback):
                with self.assertRaisesRegex(InterruptedError, "连续抽帧已取消"):
                    media.main()
            self.assertTrue(owned)
            self.assertTrue(rollback_statuses)
            self.assertTrue(all(status is not None for states in rollback_statuses for status in states),
                            "batch rollback must follow child termination and wait")
            self.assertTrue(all(child.poll() is not None for child in owned))
            self.assertEqual(0, self.budget_used())
            self.assertFalse(list(self.run_dir.rglob("*.jpg")))
            self.assertEqual([], media.collect_frames(self.run_dir, self.manifest))
        finally:
            for child in owned:
                if child.poll() is None:
                    child.kill()
                child.wait(timeout=2)


if __name__ == "__main__":
    unittest.main()
