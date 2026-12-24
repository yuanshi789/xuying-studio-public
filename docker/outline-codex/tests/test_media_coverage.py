import json
import math
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import media_tools as media
from run_store import RunCancelled
from asr_fixtures import profile, response as asr_response


class SubtitleCoverageTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.source_root = self.root / "source"
        self.source_root.mkdir()
        self.video = self.source_root / "video.mp4"
        self.video.write_bytes(b"immutable video fixture")
        self.run_dir = self.root / "work"
        self.run_dir.mkdir()
        stat = self.video.stat()
        self.manifest = {"sourceRoot": str(self.source_root), "runDir": str(self.run_dir), "videos": [
            {"episode": 1, "path": str(self.video), "sha256": media.sha256(self.video),
             "sourceStat": [stat.st_size, stat.st_mtime_ns], "durationSeconds": 50.0,
             "hasAudio": True, "width": 96, "height": 64}]}
        self.responses, self.windows, self.timeouts = [], [], []
        profile_patch = patch.object(media, "current_asr_profile", return_value=profile())
        profile_patch.start()
        self.addCleanup(profile_patch.stop)

    def process(self, argv, check, timeout=180):
        check()
        if argv[0] == "ffmpeg":
            start = float(argv[argv.index("-ss") + 1])
            end = start + float(argv[argv.index("-t") + 1])
            self.windows.append((start, end))
            Path(argv[-1]).write_bytes(b"audio fixture")
            return b""
        self.assertIn("_asr-http", argv)
        self.timeouts.append(timeout)
        self.assertTrue(self.responses, "unexpected additional ASR request")
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        start, end = self.windows[-1]
        payload = response if isinstance(response, dict) else asr_response(response, end-start)
        return json.dumps(payload, ensure_ascii=False).encode()

    def prefetch(self, check=lambda: None):
        with patch.object(media, "run_process", side_effect=self.process):
            return media.prefetch_subtitles(self.manifest, 1, check, asr_timeout=45)

    def text(self, end, value="真实台词", start=0):
        return {"start": start, "end": end, "text": value}

    def test_blank_final_segments_do_not_hide_a_missing_text_tail(self):
        self.responses = [[self.text(10), self.text(50, " \n\t", 10)], [self.text(18)]]
        result = self.prefetch()
        self.assertEqual([(0, 50), (30, 50)], self.windows)
        self.assertEqual(2, len(self.timeouts))
        self.assertTrue(all(44 < timeout <= 45 for timeout in self.timeouts))
        self.assertEqual(2, len(result["evidence"]))
        coverage = result["coverage"]
        self.assertEqual(10, coverage["initialLastTextEndSeconds"])
        self.assertEqual(40, coverage["initialTailGapSeconds"])
        self.assertTrue(coverage["tailSupplementRequested"])
        self.assertEqual({"start": 30, "end": 50}, coverage["tailWindow"])
        self.assertEqual(48, coverage["lastTextEndSeconds"])
        self.assertEqual(2, coverage["tailGapSeconds"])
        self.assertFalse(coverage["tailCoverageUncertain"])
        first, tail = result["evidence"]
        self.assertNotEqual(first["file"], tail["file"])
        self.assertEqual(" \n\t", first["data"]["segments"][-1]["text"])
        self.assertEqual(50, first["data"]["segments"][-1]["end"])
        for item in result["evidence"]:
            self.assertEqual(item["data"], json.loads(Path(item["file"]).read_text()))
            self.assertEqual(item["sha256"], media.sha256(Path(item["file"])))
        self.assertEqual(b"immutable video fixture", self.video.read_bytes())

    def test_long_video_is_split_and_tail_is_supplemented_only_once(self):
        self.manifest["videos"][0]["durationSeconds"] = 385
        self.responses = [[self.text(179)], [self.text(179)], [self.text(5)], [self.text(19)]]
        result = self.prefetch()
        self.assertEqual([(0, 180), (180, 360), (360, 385), (365, 385)], self.windows)
        self.assertEqual(4, len(result["evidence"]))
        self.assertEqual(365, result["coverage"]["initialLastTextEndSeconds"])
        self.assertEqual(384, result["coverage"]["lastTextEndSeconds"])

    def test_exact_threshold_does_not_request_supplement(self):
        self.responses = [[self.text(38)]]
        result = self.prefetch()
        self.assertEqual([(0, 50)], self.windows)
        self.assertEqual(12, result["coverage"]["tailGapSeconds"])
        self.assertFalse(result["coverage"]["tailSupplementRequested"])
        self.assertFalse(result["coverage"]["tailCoverageUncertain"])

    def test_boundary_anomalies_require_frame_checks_even_when_retained_text_reaches_eof(self):
        data = asr_response([self.text(50)], 50)
        data["segmentDiagnostics"] = {"clippedEndCount": 1, "discardedStartOutsideCount": 3}
        self.responses = [data]
        result = self.prefetch()
        self.assertEqual([(0, 50)], self.windows)
        self.assertEqual(0, result["coverage"]["tailGapSeconds"])
        self.assertTrue(result["coverage"]["tailCoverageUncertain"])
        self.assertEqual([{"start": 30, "end": 50}], result["coverage"]["timestampBoundaryWindows"])

    def test_long_video_preserves_boundary_check_at_each_affected_chunk(self):
        self.manifest["videos"][0]["durationSeconds"] = 385
        first = asr_response([self.text(180)], 180)
        first["segmentDiagnostics"] = {"clippedEndCount": 1, "discardedStartOutsideCount": 1}
        second = asr_response([self.text(180)], 180)
        second["segmentDiagnostics"] = {"clippedEndCount": 0, "discardedStartOutsideCount": 1}
        self.responses = [first, second, [self.text(25)]]
        result = self.prefetch()
        self.assertEqual([{"start": 160, "end": 180}, {"start": 340, "end": 360}],
                         result["coverage"]["timestampBoundaryWindows"])

    def test_short_empty_video_does_not_repeat_an_identical_whole_video_request(self):
        self.manifest["videos"][0]["durationSeconds"] = 18
        self.responses = [[]]
        result = self.prefetch()
        self.assertEqual([(0, 18)], self.windows)
        self.assertIsNone(result["coverage"]["lastTextEndSeconds"])
        self.assertEqual(18, result["coverage"]["tailGapSeconds"])
        self.assertTrue(result["coverage"]["tailCoverageUncertain"])
        self.assertFalse(result["coverage"]["tailSupplementRequested"])
        self.assertEqual("same_as_full_segment", result["coverage"]["tailSupplementSkippedReason"])

    def test_tail_identical_to_last_split_segment_is_not_retranscribed(self):
        self.manifest["videos"][0]["durationSeconds"] = 200
        self.responses = [[self.text(179)], []]
        result = self.prefetch()
        self.assertEqual([(0, 180), (180, 200)], self.windows)
        self.assertEqual(21, result["coverage"]["tailGapSeconds"])
        self.assertEqual("same_as_full_segment", result["coverage"]["tailSupplementSkippedReason"])

    def test_empty_supplement_preserves_uncertainty_without_a_third_request(self):
        self.responses = [[self.text(10)], []]
        result = self.prefetch()
        self.assertEqual(2, len(self.windows))
        self.assertEqual(40, result["coverage"]["tailGapSeconds"])
        self.assertTrue(result["coverage"]["tailCoverageUncertain"])

    def test_no_audio_requires_no_asr_or_fake_coverage_claim(self):
        self.manifest["videos"][0]["hasAudio"] = False
        result = self.prefetch()
        self.assertEqual([], result["evidence"])
        self.assertEqual([], self.windows)
        self.assertIsNone(result["coverage"]["tailGapSeconds"])
        self.assertFalse(result["coverage"]["tailCoverageUncertain"])
        self.assertEqual("no_audio", result["coverage"]["tailSupplementSkippedReason"])

    def test_existing_bound_full_and_tail_caches_are_reused_unchanged(self):
        self.responses = [[self.text(10)], [self.text(19)]]
        first = self.prefetch()
        original_files = {item["file"]: Path(item["file"]).read_bytes() for item in first["evidence"]}
        self.windows = []
        second = self.prefetch()
        self.assertEqual([], self.windows)
        self.assertEqual(first, second)
        self.assertEqual(original_files, {name: Path(name).read_bytes() for name in original_files})

    def test_cached_evidence_with_wrong_video_sha_is_rejected(self):
        self.responses = [[self.text(49)]]
        result = self.prefetch()
        path = Path(result["evidence"][0]["file"])
        data = json.loads(path.read_text())
        data["videoSha256"] = "a" * 64
        media.write_json(path, data)
        with self.assertRaisesRegex(ValueError, "缓存与原视频"):
            self.prefetch()
        self.assertEqual(1, len(self.windows))

    def test_modified_source_is_rejected_even_when_asr_cache_exists(self):
        self.responses = [[self.text(49)]]
        self.prefetch()
        self.video.write_bytes(b"changed video")
        with self.assertRaisesRegex(ValueError, "原视频已改变"):
            self.prefetch()

    def test_prefetched_cache_cannot_escape_the_run_directory(self):
        outside = self.root / "outside-subtitle.json"
        outside.write_text("{}")
        with patch.object(media, "transcribe_segment", return_value={"file": str(outside)}):
            with self.assertRaisesRegex(ValueError, "文件路径超出"):
                media.prefetch_subtitles(self.manifest, 1, lambda: None)

    def test_asr_timeout_propagates_and_keeps_source_untouched(self):
        self.responses = [TimeoutError("ASR timeout")]
        with self.assertRaisesRegex(TimeoutError, "ASR timeout"):
            self.prefetch()
        self.assertEqual(b"immutable video fixture", self.video.read_bytes())
        self.assertFalse(list(self.run_dir.rglob("*.wav")))
        self.assertFalse(list(self.run_dir.rglob("subtitle-*.json")))

    def test_cancellation_during_tail_keeps_completed_full_evidence(self):
        self.responses = [[self.text(10)], RunCancelled()]
        with self.assertRaises(RunCancelled):
            self.prefetch()
        records = media.collect_subtitles(self.run_dir, self.manifest)
        self.assertEqual(1, len(records))
        self.assertEqual(10, records[0]["data"]["segments"][0]["end"])
        self.assertFalse(list(self.run_dir.rglob("*.wav")))

    def test_initial_cancellation_and_invalid_duration_do_no_work(self):
        def cancelled():
            raise RunCancelled()
        with self.assertRaises(RunCancelled):
            self.prefetch(cancelled)
        for duration in [0, -1, float("nan"), float("inf"), True]:
            self.manifest["videos"][0]["durationSeconds"] = duration
            with self.subTest(duration=duration), self.assertRaises(ValueError):
                self.prefetch()
        self.assertEqual([], self.windows)


class OverviewTailCoverageTests(unittest.TestCase):
    def test_original_navigation_is_preserved_and_tail_frames_are_added(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            for duration in (31.25, 2):
                manifest = {"runDir": str(root), "videos": [{"episode": 1, "durationSeconds": duration,
                            "width": 96, "height": 64, "sha256": "b" * 64}]}
                seen = []
                def frame(_manifest, episode, seconds, check):
                    check()
                    seen.append(seconds)
                    file = root / "evidence" / "ep-1" / f"frame-{round(seconds*1000)}.jpg"
                    file.parent.mkdir(parents=True, exist_ok=True)
                    if not file.exists():
                        Image.new("RGB", (96, 64), "navy").save(file)
                    return {"file": str(file), "timeSeconds": seconds, "sha256": media.sha256(file)}
                with patch.object(media, "extract_frame", side_effect=frame):
                    result = media.initial_overview(manifest, 1, lambda: None)
                count = min(12, max(3, math.ceil(duration / 12)))
                original = {round(min(duration - 0.01, index * duration / count), 3) for index in range(count)}
                original.add(round(max(0, duration - 0.1), 3))
                with self.subTest(duration=duration):
                    self.assertTrue(original.issubset(set(seen)))
                    self.assertIn(round(max(0, duration - 3), 3), seen)
                    self.assertIn(round(max(0, duration - 6), 3), seen)
                    self.assertEqual(len(seen), len(set(seen)))
                    self.assertTrue(all(0 <= second < duration for second in seen))
                    self.assertTrue(Path(result["overview"]).is_file())


if __name__ == "__main__":
    unittest.main()
