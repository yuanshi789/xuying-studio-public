"""Overlap unchanged per-episode materials without leaking work or partial readiness."""
import copy
import json
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import media_tools as media
import name_evidence as names
import tail_evidence as tails
from autonomous_workflow import AutonomousWorkflow
from run_store import RunCancelled
from workflow import WorkflowBlocked
from test_workflow import Context
from asr_fixtures import profile, response


class ParallelMediaPreparationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.context = Context(Path(self.temp.name))
        self.workflow = AutonomousWorkflow(self.context, object())
        self.workflow.manifest = {"videos": [{"episode": 1, "sha256": "b" * 64}],
                                  "runDir": str(self.context.run_dir)}
        self.overview = {"overview": "native-navigation.jpg", "frames": [
            {"file": "native-0.jpg", "sha256": "c" * 64, "timeSeconds": 0},
            {"file": "native-9.jpg", "sha256": "d" * 64, "timeSeconds": 9}]}
        self.prepared = {"evidence": [{"file": "subtitle-fixed.json", "sha256": "e" * 64,
                                      "data": {"profile": {"id": "fixed-profile"},
                                               "start": 0, "end": 10,
                                               "segments": [{"start": 1, "end": 2, "text": "原台词"}]}}],
                         "coverage": {"episode": 1, "tailCoverageUncertain": True}}
        self.name_result = [{"frames": [{"file": "name-native.jpg"}]}]
        self.tail_result = {"status": "ready", "locations": [{"file": "tail-native.jpg"}]}
        self.owner = threading.get_ident()
        self.active_threads = []

        def require_active():
            self.active_threads.append(threading.get_ident())
            self.assertEqual(self.owner, threading.get_ident())

        self.context.require_active = require_active
        self.name_patch = patch.object(names, "prepare", return_value=self.name_result)
        self.tail_patch = patch.object(tails, "prepare", return_value=self.tail_result)
        self.name_mock = self.name_patch.start()
        self.tail_mock = self.tail_patch.start()
        self.addCleanup(self.name_patch.stop)
        self.addCleanup(self.tail_patch.stop)

    def assert_unregistered(self):
        self.assertEqual({}, self.workflow.media_ready)
        self.assertEqual([], self.workflow.docs)
        self.assertEqual({}, self.workflow.media_coverage)
        self.assertEqual({}, self.workflow.name_evidence)
        self.assertEqual({}, self.workflow.tail_evidence)
        self.name_mock.assert_not_called()
        self.tail_mock.assert_not_called()

    def test_steps_overlap_same_episode_and_publish_identical_materials_in_order(self):
        navigation_started = threading.Event()
        subtitles_started = threading.Event()
        finished = set()
        postprocessing = []
        original_materials = copy.deepcopy((self.overview, self.prepared))

        def navigation(manifest, episode, check):
            self.assertIs(manifest, self.workflow.manifest)
            self.assertEqual(1, episode)
            navigation_started.set()
            self.assertTrue(subtitles_started.wait(3), "ASR never overlapped navigation")
            check()
            finished.add("navigation")
            return self.overview

        def subtitles(manifest, episode, check, *, asr_timeout):
            self.assertIs(manifest, self.workflow.manifest)
            self.assertEqual((1, 90), (episode, asr_timeout))
            subtitles_started.set()
            self.assertTrue(navigation_started.wait(3), "navigation never overlapped ASR")
            check()
            finished.add("subtitles")
            return self.prepared

        def prepare_names(manifest, episode, evidence, check):
            self.assertEqual({"navigation", "subtitles"}, finished)
            self.assertEqual(self.prepared["evidence"], self.workflow.docs)
            self.assertEqual(self.prepared["coverage"], self.workflow.media_coverage[1])
            self.assertEqual({}, self.workflow.media_ready)
            self.assertIs(evidence, self.prepared["evidence"])
            postprocessing.append("names")
            check()
            return self.name_result

        def prepare_tail(manifest, episode, evidence, coverage, check):
            self.assertEqual(["names"], postprocessing)
            self.assertIs(self.name_result, self.workflow.name_evidence[1])
            self.assertIs(evidence, self.prepared["evidence"])
            self.assertIs(coverage, self.prepared["coverage"])
            self.assertEqual({}, self.workflow.media_ready)
            postprocessing.append("tail")
            check()
            return self.tail_result

        self.name_mock.side_effect = prepare_names
        self.tail_mock.side_effect = prepare_tail
        with patch.object(media, "initial_overview", side_effect=navigation) as overview_mock, \
                patch.object(media, "prefetch_subtitles", side_effect=subtitles) as subtitle_mock:
            self.assertIs(self.overview, self.workflow.prepare_media(1))
            # A ready episode retains its existing in-run cache; no new ASR.
            self.assertIs(self.overview, self.workflow.prepare_media(1))
        overview_mock.assert_called_once()
        subtitle_mock.assert_called_once()
        self.assertEqual(["names", "tail"], postprocessing)
        self.assertEqual(original_materials, (self.overview, self.prepared))
        self.assertIs(self.tail_result, self.workflow.tail_evidence[1])
        self.assertEqual({self.owner}, set(self.active_threads))

    def process_capture(self):
        processes = []
        started = threading.Event()
        real_spawn = media.subprocess.Popen

        def spawn(*args, **kwargs):
            process = real_spawn(*args, **kwargs)
            processes.append(process)
            started.set()
            return process

        return processes, started, patch.object(media.subprocess, "Popen", side_effect=spawn)

    @staticmethod
    def run_waiting_process(check):
        return media.run_process([sys.executable, "-c", "import time; time.sleep(20)"], check)

    def test_navigation_failure_cancels_and_joins_real_asr_process_preserving_error(self):
        processes, started, capture = self.process_capture()
        subtitles_exited = threading.Event()
        original_error = ValueError("original navigation failure")

        def subtitles(manifest, episode, check, **kwargs):
            try:
                self.run_waiting_process(check)
            finally:
                subtitles_exited.set()

        def navigation(*args):
            self.assertTrue(started.wait(3))
            raise original_error

        with capture, patch.object(media, "initial_overview", side_effect=navigation), \
                patch.object(media, "prefetch_subtitles", side_effect=subtitles):
            with self.assertRaises(ValueError) as caught:
                self.workflow.prepare_media(1)
        self.assertIs(original_error, caught.exception)
        self.assertTrue(subtitles_exited.is_set())
        self.assertTrue(processes)
        self.assertTrue(all(process.poll() is not None for process in processes))
        self.assert_unregistered()

    def test_asr_failure_stops_real_navigation_process_and_preserves_error(self):
        processes, started, capture = self.process_capture()
        navigation_exited = threading.Event()
        original_error = TimeoutError("original ASR timeout")

        def navigation(manifest, episode, check):
            try:
                self.run_waiting_process(check)
            finally:
                navigation_exited.set()

        def subtitles(*args, **kwargs):
            self.assertTrue(started.wait(3))
            raise original_error

        with capture, patch.object(media, "initial_overview", side_effect=navigation), \
                patch.object(media, "prefetch_subtitles", side_effect=subtitles):
            with self.assertRaises(TimeoutError) as caught:
                self.workflow.prepare_media(1)
        self.assertIs(original_error, caught.exception)
        self.assertTrue(navigation_exited.is_set())
        self.assertTrue(all(process.poll() is not None for process in processes))
        self.assert_unregistered()

    def test_cancellation_while_waiting_for_subtitles_joins_process(self):
        processes, started, capture = self.process_capture()
        navigation_finished = threading.Event()
        cancelled = RunCancelled()

        def navigation(*args):
            self.assertTrue(started.wait(3))
            navigation_finished.set()
            return self.overview

        def require_active():
            self.assertEqual(self.owner, threading.get_ident())
            if navigation_finished.is_set():
                raise cancelled

        self.context.require_active = require_active
        with capture, patch.object(media, "initial_overview", side_effect=navigation), \
                patch.object(media, "prefetch_subtitles", side_effect=lambda m, e, check, **kw: self.run_waiting_process(check)):
            with self.assertRaises(RunCancelled) as caught:
                self.workflow.prepare_media(1)
        self.assertIs(cancelled, caught.exception)
        self.assertTrue(all(process.poll() is not None for process in processes))
        self.assert_unregistered()

    def test_stop_during_navigation_drains_both_real_processes(self):
        processes, _, capture = self.process_capture()
        cancelled = RunCancelled()

        def require_active():
            self.assertEqual(self.owner, threading.get_ident())
            if len(processes) == 2:
                raise cancelled

        self.context.require_active = require_active
        with capture, patch.object(media, "initial_overview", side_effect=lambda m, e, check: self.run_waiting_process(check)), \
                patch.object(media, "prefetch_subtitles", side_effect=lambda m, e, check, **kw: self.run_waiting_process(check)):
            with self.assertRaises(RunCancelled) as caught:
                self.workflow.prepare_media(1)
        self.assertIs(cancelled, caught.exception)
        self.assertEqual(2, len(processes))
        self.assertTrue(all(process.poll() is not None for process in processes))
        self.assert_unregistered()

    def test_incomplete_tail_keeps_existing_gate_and_never_marks_ready(self):
        self.tail_mock.return_value = {"status": "incomplete", "reason": "needs original image"}
        with patch.object(media, "initial_overview", return_value=self.overview), \
                patch.object(media, "prefetch_subtitles", return_value=self.prepared):
            with self.assertRaisesRegex(WorkflowBlocked, "尾段补证尚未完成"):
                self.workflow.prepare_media(1)
        self.assertEqual({}, self.workflow.media_ready)
        self.assertEqual({}, self.workflow.tail_evidence)
        self.name_mock.assert_called_once()
        self.tail_mock.assert_called_once()

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg is required")
    def test_real_ffmpeg_frames_and_subtitle_materials_equal_serial_preparation(self):
        # Both paths decode the same generated video in independent run dirs.
        # Only the ASR HTTP response is fixed; this is no model/ASR speed claim.
        video_path = self.context.source_root / "synthetic.mp4"
        media.run_process(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                           "testsrc2=size=96x160:rate=10", "-f", "lavfi", "-i",
                           "sine=frequency=440:sample_rate=16000", "-t", "3", "-c:v", "mpeg4",
                           "-q:v", "3", "-c:a", "aac", "-threads", "1", str(video_path)], lambda: None)
        stat = video_path.stat()
        video = {"episode": 1, "path": str(video_path), "sha256": media.sha256(video_path),
                 "sourceStat": [stat.st_size, stat.st_mtime_ns], **media.probe_video(video_path, lambda: None)}
        fixed_profile = profile()
        fixed_response = response([{"start": 0.1, "end": 2.5, "text": "天气晴朗。"}],
                                  video["durationSeconds"], fixed_profile)
        real_process = media.run_process
        asr_requests = []

        def fixed_asr(argv, check, **kwargs):
            if len(argv) > 2 and argv[2] == "_asr-http":
                check()
                audio_path = Path(argv[argv.index("--audio") + 1])
                self.assertTrue(audio_path.is_file())  # Audio extraction is real FFmpeg too.
                self.assertEqual(fixed_profile["id"], argv[argv.index("--profile-id") + 1])
                asr_requests.append(str(audio_path))
                return json.dumps(fixed_response, ensure_ascii=False).encode()
            return real_process(argv, check, **kwargs)

        captures = []
        for mode in ("serial", "parallel"):
            root = Path(self.temp.name) / mode
            root.mkdir()
            context = Context(root)
            workflow = AutonomousWorkflow(context, object())
            workflow.manifest = {"sourceRoot": str(self.context.source_root),
                                 "runDir": str(context.run_dir), "videos": [copy.deepcopy(video)]}
            postprocessing = []

            def prepare_names(manifest, episode, evidence, check):
                postprocessing.append("names")
                check()
                return []

            def prepare_tail(manifest, episode, evidence, coverage, check):
                postprocessing.append("tail")
                check()
                return {"status": "skipped", "locations": [], "reason": "fixture"}

            self.name_mock.side_effect = prepare_names
            self.tail_mock.side_effect = prepare_tail
            if mode == "serial":
                def serial(episode):
                    overview = media.initial_overview(workflow.manifest, episode, workflow.active)
                    prepared = media.prefetch_subtitles(workflow.manifest, episode, workflow.active, asr_timeout=90)
                    return overview, prepared
                workflow._prepare_navigation_and_subtitles = serial
            with patch.object(media, "current_asr_profile", return_value=fixed_profile), \
                    patch.object(media, "run_process", side_effect=fixed_asr):
                overview = workflow.prepare_media(1)
            frames = [{**{key: frame[key] for key in ("timeSeconds", "sha256", "videoSha256", "evidenceId")},
                       "bytes": Path(frame["file"]).read_bytes()} for frame in overview["frames"]]
            captures.append({"frames": frames, "overview": Path(overview["overview"]).read_bytes(),
                             "subtitles": [{"sha256": doc["sha256"], "data": doc["data"]} for doc in workflow.docs],
                             "coverage": workflow.media_coverage, "postprocessing": postprocessing})
        self.assertEqual(captures[0], captures[1])
        self.assertTrue(captures[0]["frames"])
        self.assertEqual(["names", "tail"], captures[1]["postprocessing"])
        self.assertEqual(2, len(asr_requests))  # Exactly one request per serial/parallel run.


if __name__ == "__main__":
    unittest.main()
