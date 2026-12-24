import base64
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frame_text_hints as hints
import media_tools as media
import tail_evidence as tail
from run_store import RunCancelled


class TailEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.source = self.root / "source"; self.source.mkdir()
        self.run = self.root / "work"; self.run.mkdir()
        self.video = self.source / "episode.mp4"; self.video.write_bytes(b"immutable input video")
        stat = self.video.stat()
        self.manifest = {"sourceRoot": str(self.source), "runDir": str(self.run), "videos": [
            {"episode": 1, "path": str(self.video), "sha256": media.sha256(self.video),
             "sourceStat": [stat.st_size, stat.st_mtime_ns], "durationSeconds": 90, "hasAudio": True}]}
        self.profile = {"id": "test-ocr-v1"}
        self.coverage = {"episode": 1, "durationSeconds": 90, "tailCoverageUncertain": True, "lastTextEndSeconds": 75}
        self.documents = [self.document("full", [{"start": 70, "end": 75, "text": "已经转写的结尾"},
                                                   {"start": 75, "end": 90, "text": "  "}])]
        self.extractions = []; self.ocr_calls = 0
        self.texts = ["已经转写的结尾", "已经转写的结尾", "已经转写的结尾",
                      "新字幕甲", "新字幕甲", "新字幕乙", "新字幕乙", "新字幕丙", "新字幕丙"]
        self.profiles = patch.object(hints, "profile", return_value=self.profile)
        self.processes = patch.object(media, "run_process", side_effect=self.process)
        self.profiles.start(); self.processes.start()
        self.addCleanup(self.profiles.stop); self.addCleanup(self.processes.stop)

    def document(self, name, segments, *, video_sha=None):
        data = {"episode": 1, "videoSha256": video_sha or self.manifest["videos"][0]["sha256"], "segments": segments}
        file = self.run / "evidence" / "ep-1" / f"subtitle-{name}.json"
        media.write_json(file, data)
        return {"kind": "subtitle", "episode": 1, "file": str(file), "sha256": media.sha256(file), "data": data}

    def process(self, command, check, timeout=180):
        check()
        if command[0] == "ffmpeg":
            from PIL import Image
            stamp = float(command[command.index("-ss") + 1])
            self.extractions.append(stamp)
            Image.new("RGB", (160, 100), (len(self.extractions), 10, 20)).save(command[-1], format="JPEG")
            return b""
        request = json.loads(Path(command[-1]).read_text())
        self.ocr_calls += 1
        output = []
        for index, frame in enumerate(request["frames"]):
            self.assertTrue(base64.b64decode(frame["jpegBase64"]).startswith(b"\xff\xd8"))
            text = self.texts[index]
            output.append({"id": frame["id"], "sha256": frame["sha256"], "width": 160, "height": 100,
                           "cropBox": [0, 72, 160, 100], "lines": [] if text is None else [
                               {"text": text, "confidence": 0.95, "box": [[1, 73], [150, 73], [150, 95], [1, 95]]}]})
        return json.dumps({"recognitionStatus": "unverified-ocr", "engineProfile": self.profile, "frames": output}).encode()

    def prepare(self, check=lambda: None):
        return tail.prepare(self.manifest, 1, self.documents, self.coverage, check)

    def test_uniform_uncovered_bins_select_three_distinct_native_frames_and_reuse_real_caches(self):
        result = self.prepare()
        self.assertEqual("ready", result["status"])
        self.assertEqual(9, len(result["sampledFrames"]))
        expected = tail.sample_times(result["window"])
        self.assertEqual(expected, self.extractions)
        self.assertTrue(all(75 < stamp < 90 for stamp in expected))
        selected = [row["frames"][0] for row in result["locations"]]
        self.assertEqual([expected[index] for index in (3, 5, 7)], [row["timeSeconds"] for row in selected])
        self.assertEqual(3, len(tail.image_details(result["locations"])))
        self.assertTrue(all(row["recognitionStatus"] == "unverified-ocr"
                            for location in result["locations"] for row in location["frameTextHints"]))
        self.assertEqual(9, len(media.collect_frames(self.run, self.manifest)))
        before = {row["file"]: Path(row["file"]).read_bytes() for row in result["sampledFrames"]}
        self.assertEqual(result, self.prepare())
        self.assertEqual(9, len(self.extractions)); self.assertEqual(1, self.ocr_calls)
        self.assertEqual(before, {name: Path(name).read_bytes() for name in before})
        self.assertEqual(b"immutable input video", self.video.read_bytes())

    def test_all_verified_full_and_tail_segments_define_actual_uncovered_window(self):
        self.documents.append(self.document("tail", [{"start": 80, "end": 84, "text": "补充ASR"},
                                                     {"start": 84, "end": 90, "text": ""}]))
        self.coverage["lastTextEndSeconds"] = 84
        result = self.prepare()
        self.assertEqual(84, result["window"]["start"])
        self.assertTrue(all(row["timeSeconds"] > 84 for row in result["sampledFrames"]))

    def test_clipped_asr_to_eof_cannot_hide_outside_timestamp_anomalies(self):
        data = self.documents[0]["data"]
        data.update(start=0, duration=90, segmentDiagnostics={"clippedEndCount": 1,
                                                           "discardedStartOutsideCount": 3})
        data["segments"] = [{"start": 82, "end": 90, "text": "ASR可能重复的尾部台词"}]
        path = Path(self.documents[0]["file"])
        media.write_json(path, data)
        self.documents[0].update(sha256=media.sha256(path), data=data)
        self.coverage.update(lastTextEndSeconds=90,
                             timestampBoundaryWindows=[{"start": 70, "end": 90}])
        result = self.prepare()
        self.assertEqual("ready", result["status"])
        self.assertEqual({"start": 70, "end": 89.999}, result["window"])
        self.assertTrue(all(70 < row["timeSeconds"] < 90 for row in result["sampledFrames"]))
        self.assertEqual(89.899, result["sampledFrames"][-1]["timeSeconds"])
        self.assertTrue(result["locations"])
        self.coverage["timestampBoundaryWindows"] = []
        with self.assertRaisesRegex(ValueError, "异常时间窗不一致"):
            self.prepare()
        self.coverage["tailCoverageUncertain"] = False
        with self.assertRaisesRegex(ValueError, "边界异常不能标记"):
            self.prepare()

    def test_audio_chunk_boundary_in_middle_of_video_receives_its_own_frame_checks(self):
        self.manifest["videos"][0]["durationSeconds"] = 380
        first = self.documents[0]["data"]
        first.update(start=0, duration=180, segmentDiagnostics={"clippedEndCount": 0,
                                                               "discardedStartOutsideCount": 1})
        path = Path(self.documents[0]["file"])
        media.write_json(path, first)
        self.documents[0].update(sha256=media.sha256(path), data=first)
        self.documents.append(self.document("later", [{"start": 370, "end": 379, "text": "正常片尾"}]))
        self.coverage.update(durationSeconds=380, lastTextEndSeconds=379,
                             timestampBoundaryWindows=[{"start": 160, "end": 180}])
        result = self.prepare()
        self.assertEqual({"start": 160, "end": 180}, result["window"])
        self.assertTrue(all(160 < row["timeSeconds"] < 180 for row in result["sampledFrames"]))

    def test_multiple_audio_boundaries_keep_independent_bounded_ocr_calls(self):
        self.manifest["videos"][0]["durationSeconds"] = 380
        self.documents = []
        for start in (0, 180):
            document = self.document(str(start), [{"start": start, "end": start + 180, "text": "待核对台词"}])
            document["data"].update(start=start, duration=180,
                                    segmentDiagnostics={"clippedEndCount": 1, "discardedStartOutsideCount": 1})
            media.write_json(Path(document["file"]), document["data"])
            document["sha256"] = media.sha256(Path(document["file"]))
            self.documents.append(document)
        self.documents.append(self.document("normal-end", [{"start": 370, "end": 379, "text": "片内台词"}]))
        self.coverage.update(durationSeconds=380, lastTextEndSeconds=379,
                             timestampBoundaryWindows=[{"start": 160, "end": 180}, {"start": 340, "end": 360}])
        result = self.prepare()
        self.assertEqual("ready", result["status"])
        self.assertEqual(2, self.ocr_calls)
        self.assertEqual(18, len(result["sampledFrames"]))
        self.assertEqual(2, len(result["windows"]))
        self.assertEqual({160, 340}, {row["window"]["start"] for row in result["locations"]})

    def test_empty_asr_uses_only_bounded_last_twenty_seconds_without_inventing_coverage(self):
        self.documents = [self.document("empty", [{"start": 0, "end": 90, "text": ""}])]
        self.coverage["lastTextEndSeconds"] = None
        result = self.prepare()
        self.assertEqual(70, result["window"]["start"])
        self.assertLessEqual(len(result["sampledFrames"]), 9)
        self.assertLessEqual(len(result["locations"]), 3)

    def test_missing_or_invalid_ocr_is_explicitly_incomplete_with_no_frame_selection(self):
        for value in (None, self.profile):
            with self.subTest(profile=value), patch.object(hints, "profile", return_value=value), patch.object(
                    hints.media, "run_process", return_value=b"{}"):
                # Pre-existing real JPEG sidecars avoid mocking extraction.
                if value is None:
                    with patch.object(media, "run_process", side_effect=self.process):
                        result = self.prepare()
                else:
                    result = self.prepare()
                self.assertEqual("incomplete", result["status"])
                self.assertEqual("ocr_unavailable_or_invalid", result["reason"])
                self.assertEqual([], result["locations"])

    def test_successful_empty_ocr_is_labelled_for_visual_verification_not_asserted_silence(self):
        self.texts = [None] * 9
        result = self.prepare()
        self.assertEqual("ready", result["status"])
        self.assertEqual(1, len(result["locations"]))
        self.assertEqual("completed_ocr_found_no_new_text_candidate", result["locations"][0]["selectionReason"])
        self.assertTrue(result["locations"][0]["frames"])

    def test_many_text_changes_keep_early_middle_and_late_native_frames_within_three_images(self):
        self.texts = [f"新候选{index}" for index in range(9)]
        result = self.prepare()
        times = [frame["timeSeconds"] for frame in result["sampledFrames"]]
        self.assertEqual([times[index] for index in (0, 4, 8)],
                         [location["frames"][0]["timeSeconds"] for location in result["locations"]])

    def test_tampered_cached_frame_is_not_hidden_by_a_valid_ocr_cache(self):
        result = self.prepare()
        Path(result["sampledFrames"][0]["file"]).write_bytes(b"changed image")
        with self.assertRaisesRegex(ValueError, "画面证据校验失败"):
            self.prepare()
        self.assertEqual(1, self.ocr_calls)

    def test_cross_video_modified_asr_stale_diagnostic_and_modified_source_fail_closed(self):
        for mutation in ("sha", "video", "diagnostic", "source"):
            with self.subTest(mutation=mutation):
                documents, coverage = copy.deepcopy(self.documents), copy.deepcopy(self.coverage)
                if mutation == "sha":
                    documents[0]["sha256"] = "0" * 64
                elif mutation == "video":
                    documents = [self.document("foreign", [{"start": 70, "end": 75, "text": "另一视频"}], video_sha="0" * 64)]
                elif mutation == "diagnostic":
                    coverage["lastTextEndSeconds"] = 74
                else:
                    self.video.write_bytes(b"changed video input")
                with self.assertRaises(ValueError):
                    tail.prepare(self.manifest, 1, documents, coverage, lambda: None)
        self.assertEqual([], self.extractions)

    def test_no_uncertainty_does_no_sampling_and_cancellation_propagates(self):
        self.coverage["tailCoverageUncertain"] = False
        self.assertEqual("skipped", self.prepare()["status"])
        self.assertEqual([], self.extractions)
        def stop():
            raise RunCancelled()
        with self.assertRaises(RunCancelled):
            self.prepare(stop)

    def test_exhausted_sampling_budget_is_explicitly_incomplete(self):
        with patch.object(tail.time, "monotonic", side_effect=[0, 31]):
            result = self.prepare()
        self.assertEqual("incomplete", result["status"])
        self.assertEqual("prepare_time_budget_exhausted", result["reason"])
        self.assertEqual([], result["locations"])
        self.assertEqual([], self.extractions)


if __name__ == "__main__":
    unittest.main()
