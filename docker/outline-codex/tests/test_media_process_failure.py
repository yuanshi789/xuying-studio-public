"""Failed media subprocesses retain useful safe diagnostics, never broken evidence."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import media_tools as media
from asr_fixtures import profile


class MediaProcessDiagnosticTests(unittest.TestCase):
    def failure(self, stderr, *extra_args):
        script = "import sys; sys.stderr.write(" + repr(stderr) + "); sys.exit(23)"
        with self.assertRaises(ValueError) as failure:
            media.run_process([sys.executable, "-c", script, *extra_args], lambda: None)
        return str(failure.exception)

    def test_real_failed_process_reports_code_and_redacts_credentials_without_command_or_environment(self):
        stderr = 'ff_frame_thread_encoder_init failed\napi_key=fixture-key password="fixture pass" Bearer fixture-token sk-fixture-secret'
        with patch.dict(os.environ, {"MEDIA_TEST_PRIVATE": "environment-must-not-be-logged"}):
            message = self.failure(stderr, "argument-must-not-be-logged")
        self.assertIn("退出码23", message)
        self.assertIn("ff_frame_thread_encoder_init failed", message)
        self.assertIn("[REDACTED]", message)
        for private in ("fixture-key", "fixture pass", "fixture-token", "sk-fixture-secret",
                        "argument-must-not-be-logged", "environment-must-not-be-logged", "sys.stderr.write"):
            self.assertNotIn(private, message)

    def test_only_bounded_stderr_tail_is_read_and_entire_message_is_limited(self):
        stderr = "discarded-start-marker\n" + "earlier line\n" * 600 + "x" * 1500 + "\nResource temporarily unavailable\n"
        message = self.failure(stderr)
        self.assertNotIn("discarded-start-marker", message)
        self.assertIn("Resource temporarily unavailable", message)
        self.assertLessEqual(len(message), 1200)
        # A failure without stderr still preserves the exit status and source guarantee.
        empty = self.failure("")
        self.assertIn("退出码23", empty)
        self.assertIn("原视频保留", empty)

    def test_truncation_cannot_expose_secret_after_its_prefix_was_cut(self):
        secret = "private" * 800
        message = self.failure("api_key=" + secret + "\nResource temporarily unavailable\n")
        self.assertNotIn("private", message)
        self.assertIn("Resource temporarily unavailable", message)


class MediaTimeoutDiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.spawned = []
        original = subprocess.Popen

        def spawn(*args, **kwargs):
            process = original(*args, **kwargs)
            self.spawned.append(process)
            return process

        self.patch = patch.object(media.subprocess, "Popen", side_effect=spawn)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_real_timeout_identifies_stage_and_limit_without_leaking_arguments_paths_or_stderr(self):
        script = self.root / "media_tools.py"
        script.write_text("import sys,time\n"
                          "sys.stderr.write('api_key=fixture-key /private/audio.wav Bearer fixture-token\\n')\n"
                          "sys.stderr.flush()\ntime.sleep(30)\n")
        for name in ("ffprobe", "ffmpeg", "private-executable-name"):
            (self.root / name).symlink_to(sys.executable)
        cases = [
            ([str(self.root / "ffprobe"), str(script)], "ffprobe 视频探测"),
            ([str(self.root / "ffmpeg"), str(script), "-frames:v", "1"], "ffmpeg 抽帧"),
            ([str(self.root / "ffmpeg"), str(script), "-vn"], "ffmpeg 音频提取"),
            ([str(self.root / "ffmpeg"), str(script)], "ffmpeg 媒体处理"),
            ([sys.executable, str(script), "_asr-profile"], "ASR 健康检查"),
            ([sys.executable, str(script), "_asr-http"], "ASR 语音转写"),
            ([str(self.root / "private-executable-name"), str(script)], "媒体子进程"),
        ]
        for argv, stage in cases:
            with self.subTest(stage=stage), patch.dict(os.environ, {"PRIVATE_MEDIA_SECRET": "private-environment-value"}):
                with self.assertRaises(TimeoutError) as error:
                    media.run_process(argv + ["--api-key=private-argument", "/private/source.mp4"], lambda: None, timeout=.2)
                message = str(error.exception)
                self.assertIn(stage + "超时", message)
                self.assertIn("时限0.2秒", message)
                self.assertIn("原视频保留", message)
                self.assertIsNotNone(self.spawned[-1].poll())
                for secret in (str(self.root), "/private/", "fixture-key", "fixture-token", "private-argument",
                               "private-environment-value", "private-executable-name", "_asr-http", "_asr-profile"):
                    self.assertNotIn(secret, message)

    def test_timeout_without_stderr_still_has_stage_and_limit_and_reaps_child(self):
        with self.assertRaisesRegex(TimeoutError, r"媒体子进程超时（时限0.1秒）"):
            media.run_process([sys.executable, "-c", "import time; time.sleep(30)"], lambda: None, timeout=.1)
        self.assertIsNotNone(self.spawned[-1].poll())

    def test_timeout_still_kills_and_reaps_a_child_ignoring_terminate(self):
        ready = self.root / "ready"
        script = ("import signal,time\nfrom pathlib import Path\n"
                  "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                  f"Path({str(ready)!r}).write_text('ready')\ntime.sleep(30)\n")

        def ready_check():
            deadline = time.monotonic() + 3
            while not ready.exists() and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertTrue(ready.exists())

        with self.assertRaises(TimeoutError):
            media.run_process([sys.executable, "-c", script], ready_check, timeout=.2)
        self.assertEqual(-signal.SIGKILL, self.spawned[-1].returncode)

    def test_cancellation_keeps_original_exception_and_reaps_real_child(self):
        from run_store import RunCancelled

        def cancel():
            raise RunCancelled()

        with self.assertRaises(RunCancelled):
            media.run_process([sys.executable, "-c", "import time; time.sleep(30)"], cancel, timeout=60)
        self.assertIsNotNone(self.spawned[-1].poll())


class MediaFailureCleanupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.source = self.root / "video.mp4"
        self.source.write_bytes(b"original video must remain unchanged")
        self.original = self.source.read_bytes()
        self.work = self.root / "work"
        self.work.mkdir()
        stat = self.source.stat()
        self.manifest = {"sourceRoot": str(self.root), "runDir": str(self.work), "videos": [
            {"episode": 1, "path": str(self.source), "sha256": media.sha256(self.source),
             "sourceStat": [stat.st_size, stat.st_mtime_ns], "durationSeconds": 10,
             "width": 1920, "height": 1080, "hasAudio": True}]}
        executable = self.root / "ffmpeg"
        executable.write_text("#!" + sys.executable + "\n"
                              "from pathlib import Path\nimport sys\n"
                              "Path(sys.argv[-1]).write_bytes(b'partial output')\n"
                              "sys.stderr.write('Resource temporarily unavailable\\n')\n"
                              "sys.exit(1)\n")
        executable.chmod(0o700)
        self.environment = patch.dict(os.environ, {"PATH": str(self.root) + os.pathsep + os.environ.get("PATH", "")})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_failed_frame_cleans_partial_image_and_releases_budget_without_changing_source(self):
        media.begin_frame_budget(self.work, "review", limit=1)
        with self.assertRaisesRegex(ValueError, "Resource temporarily unavailable"):
            media.extract_frame(self.manifest, 1, 2, lambda: None)
        self.assertEqual(self.original, self.source.read_bytes())
        self.assertFalse(list(self.work.rglob("frame-*.jpg")))
        self.assertFalse(list(self.work.rglob("frame-*.json")))
        self.assertEqual(0, json.loads(media.frame_budget_path(self.work).read_text())["used"])

    def test_failed_audio_cleans_partial_wav_and_never_publishes_subtitle(self):
        request = {"episode": 1, "videoSha256": media.sha256(self.source), "start": 0, "end": 5}
        with patch.object(media, "current_asr_profile", return_value=profile()):
            with self.assertRaisesRegex(ValueError, "Resource temporarily unavailable"):
                media.transcribe_segment(self.manifest, request, lambda: None)
        self.assertEqual(self.original, self.source.read_bytes())
        self.assertFalse(list(self.work.rglob("*.wav")))
        self.assertFalse(list(self.work.rglob("subtitle-*.json")))

    def timeout_executable(self):
        (self.root / "ffmpeg").write_text("#!" + sys.executable + "\n"
                              "from pathlib import Path\nimport sys,time\n"
                              "Path(sys.argv[-1]).write_bytes(b'partial output')\ntime.sleep(30)\n")
        original = media.run_process
        return patch.object(media, "run_process", side_effect=lambda argv, check, timeout=180:
                            original(argv, check, timeout=.2))

    def test_timed_out_frame_cleans_partial_image_and_releases_budget(self):
        media.begin_frame_budget(self.work, "review", limit=1)
        with self.timeout_executable():
            with self.assertRaisesRegex(TimeoutError, "ffmpeg 抽帧超时"):
                media.extract_frame(self.manifest, 1, 2, lambda: None)
        self.assertEqual(self.original, self.source.read_bytes())
        self.assertFalse(list(self.work.rglob("frame-*.jpg")))
        self.assertFalse(list(self.work.rglob("frame-*.json")))
        self.assertEqual(0, json.loads(media.frame_budget_path(self.work).read_text())["used"])

    def test_timed_out_audio_cleans_partial_wav_and_never_publishes_subtitle(self):
        request = {"episode": 1, "videoSha256": media.sha256(self.source), "start": 0, "end": 5}
        with self.timeout_executable(), patch.object(media, "current_asr_profile", return_value=profile()):
            with self.assertRaisesRegex(TimeoutError, "ffmpeg 音频提取超时"):
                media.transcribe_segment(self.manifest, request, lambda: None)
        self.assertEqual(self.original, self.source.read_bytes())
        self.assertFalse(list(self.work.rglob("*.wav")))
        self.assertFalse(list(self.work.rglob("subtitle-*.json")))


if __name__ == "__main__":
    unittest.main()
