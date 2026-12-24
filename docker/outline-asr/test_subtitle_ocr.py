"""OCR boundaries and cancellation; no native model needed for unit tests."""

import io
import json
import tempfile
import threading
import unittest
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException, UploadFile

import app as sidecar
from subtitle_ocr import SegmentCollector, SubtitleError, extract_subtitles, ocr_cpu_threads, sample_slot, RECOGNITION_VERSION
from test_app import Request
import anyio


def add(collector, timestamp, detections):
    collector.add(timestamp, detections, sample_slot(timestamp))


def invoke(request, file):
    async def execute():
        return await anyio.to_thread.run_sync(sidecar.subtitles, request, file)
    return anyio.run(execute)


class SubtitleTests(unittest.TestCase):
    def test_ocr_thread_budget_is_configurable_and_bounded(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(ocr_cpu_threads(), 6)
        with patch.dict("os.environ", {"OCR_CPU_THREADS": "4"}):
            self.assertEqual(ocr_cpu_threads(), 4)
        for value in ("0", "9", "-1", "many", "1.5"):
            with self.subTest(value=value), patch.dict("os.environ", {"OCR_CPU_THREADS": value}):
                with self.assertRaisesRegex(SubtitleError, "OCR_CPU_THREADS"):
                    ocr_cpu_threads()

    def extract_timeline(self, frame_times, *, video_duration=2000, container_duration=6000000,
                         stream_start=2000, average_rate=2, frame_duration=500, captured_samples=None):
        stream = SimpleNamespace(duration=video_duration, start_time=stream_start,
                                 time_base=Fraction(1, 1000), average_rate=average_rate,
                                 codec_context=SimpleNamespace(width=720, height=1280))

        class Frame:
            width, height = 720, 1280
            duration, time_base = frame_duration, Fraction(1, 1000)
            def __init__(self, timestamp): self.time = timestamp
            def reformat(self, **kwargs):
                self.assert_full_frame = kwargs == {"width": 720, "height": 1280, "format": "bgr24"}
                assert self.assert_full_frame
                return SimpleNamespace(to_ndarray=lambda: SimpleNamespace(shape=(1280, 720), timestamp=self.time))

        class Container:
            start_time, duration = 1000000, container_duration
            streams = SimpleNamespace(video=[stream])
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def decode(self, selected_stream):
                assert selected_stream is stream
                return (Frame(timestamp) for timestamp in frame_times)

        av = SimpleNamespace(time_base=1000000, open=lambda *args, **kwargs: Container())
        def recognize(pixels):
            if captured_samples is not None:
                captured_samples.append(pixels.timestamp - 1)
            return [[[[0, 0], [20, 0], [20, 10], [0, 10]], "不付", 0.9]], []
        ocr = SimpleNamespace(RapidOCR=lambda **kwargs: recognize)
        with tempfile.TemporaryDirectory() as directory, patch.dict(
                "sys.modules", {"av": av, "rapidocr_onnxruntime": ocr,
                                "exact_detector_preprocess": SimpleNamespace(use_exact_detector_preprocess=lambda engine: engine)}):
            source = Path(directory) / "test.mp4"
            source.write_bytes(b"video")
            return extract_subtitles(source)

    def test_real_25fps_pts_merge_same_line_without_replacing_actual_sample_times(self):
        fixture = json.loads((Path(__file__).parent / "testdata" / "synthetic-ep01-pts.json").read_text())
        captured = []
        result = self.extract_timeline([1 + value for value in fixture["ptsSeconds"]],
            stream_start=1000, average_rate=25, frame_duration=40, video_duration=2120,
            container_duration=4000000, captured_samples=captured)
        self.assertEqual(result["recognitionVersion"], RECOGNITION_VERSION)
        self.assertEqual([round(value, 8) for value in captured], [0, 0.52, 1, 1.52, 2])
        self.assertEqual(len(result["segments"]), 1)
        self.assertEqual(result["segments"][0]["sampleCount"], 5)
        collector = SegmentCollector(3)
        for timestamp in captured:
            add(collector, timestamp, [{"text": "原始字幕", "confidence": 0.99 if timestamp == 1.52 else 0.9,
                                       "bounds": [0.1, 0.7, 0.9, 0.9]}])
        self.assertEqual(collector.segments[0]["representativeTimestampSeconds"], 1.52)

    def test_boundary_epsilon_does_not_sample_the_same_half_second_twice(self):
        captured = []
        result = self.extract_timeline([1 + value for value in [0, 0.52, 0.99999999, 1.04, 1.52, 2]],
            stream_start=1000, average_rate=25, frame_duration=40, video_duration=2040,
            container_duration=4000000, captured_samples=captured)
        self.assertEqual([round(value, 8) for value in captured], [0, 0.52, 0.99999999, 1.52, 2])
        self.assertEqual(result["segments"][0]["sampleCount"], 5)
        self.assertEqual(len(result["segments"]), 1)

    def test_delayed_video_keeps_container_origin_and_allows_longer_audio(self):
        result = self.extract_timeline([2, 2.5, 3, 3.5])
        segment = result["segments"][0]
        self.assertEqual((segment["start"], segment["end"], segment["text"], segment["sampleCount"]), (1, 3, "不付", 4))
        self.assertEqual(segment["representativeTimestampSeconds"], 2.5)
        self.assertEqual(segment["bounds"], [0.0, 0.0, 0.027778, 0.007812])

    def test_parallel_full_extraction_keeps_actual_pts_sampling_and_delayed_video_end(self):
        with patch.dict("os.environ", {"OCR_FRAME_WORKERS": "1"}):
            serial = self.extract_timeline([2, 2.4, 2.5, 2.8, 3, 3.3, 3.5])
        with patch.dict("os.environ", {"OCR_FRAME_WORKERS": "4"}):
            parallel = self.extract_timeline([2, 2.4, 2.5, 2.8, 3, 3.3, 3.5])
        self.assertEqual(parallel, serial)
        self.assertEqual(parallel["segments"][0]["sampleCount"], 4)
        self.assertEqual(parallel["segments"][0]["start"], 1)
        self.assertEqual(parallel["segments"][0]["end"], 3)

    def test_truncated_decode_fails_instead_of_returning_partial_ocr(self):
        with self.assertRaisesRegex(SubtitleError, "ends before"):
            self.extract_timeline([2, 2.5])

    def test_container_duration_enforces_limit_even_when_video_is_short(self):
        with self.assertRaisesRegex(SubtitleError, "600 seconds"):
            self.extract_timeline([2, 2.5, 3, 3.5], container_duration=601000000)

    def test_repeated_lines_merge_only_while_continuously_visible(self):
        collector = SegmentCollector(3)
        def line(text, left=0):
            return {"text": text, "confidence": 0.9, "bounds": [left, 0, left + 0.2, 0.1]}
        add(collector, 0, [line("SyntheticCharacter"), line("顶部标题", 0.7)])
        add(collector, 0.5, [line("SyntheticCharacter"), line("Synthetic Award"), line("顶部标题", 0.7)])
        add(collector, 1, [line("Synthetic Award")])
        add(collector, 1.5, [])
        add(collector, 2, [line("SyntheticCharacter"), line("不付")])
        self.assertEqual([(x["start"], x["end"], x["text"], x["sampleCount"]) for x in collector.segments], [
            (0, 1, "SyntheticCharacter", 2), (0, 1, "顶部标题", 2),
            (0.5, 1.5, "Synthetic Award", 2),
            (2, 2.5, "SyntheticCharacter", 1), (2, 2.5, "不付", 1),
        ])

    def test_last_interval_is_clamped_and_excessive_text_fails(self):
        collector = SegmentCollector(0.8)
        add(collector, 0.5, [{"text": "一万二", "confidence": 0.9, "bounds": [0, 0, 1, 1]}])
        self.assertEqual(collector.segments[0]["end"], 0.8)
        with self.assertRaisesRegex(SubtitleError, "text limit"):
            add(SegmentCollector(1), 0.7, [{"text": "字" * 20001, "confidence": 0.9, "bounds": [0, 0, 1, 1]}])

    def test_spatial_consensus_keeps_variants_and_selects_best_frame(self):
        collector = SegmentCollector(2)
        add(collector, 0, [{"text": "六万三", "confidence": 0.61, "bounds": [0, 0.8, 0.4, 0.95]}])
        add(collector, 0.5, [{"text": "六万三", "confidence": 0.94, "bounds": [0.01, 0.8, 0.41, 0.95]}])
        add(collector, 1, [{"text": "六万二", "confidence": 0.99, "bounds": [0.01, 0.8, 0.41, 0.95]}])
        self.assertEqual([(x["text"], x["sampleCount"], x["representativeTimestampSeconds"]) for x in collector.segments], [
            ("六万三", 2, 0.5), ("六万二", 1, 1),
        ])

    def test_spatial_consensus_does_not_merge_same_text_in_different_regions(self):
        collector = SegmentCollector(2)
        add(collector, 0, [
            {"text": "请君入我怀", "confidence": 0.9, "bounds": [0.1, 0.1, 0.4, 0.2]},
            {"text": "请君入我怀", "confidence": 0.8, "bounds": [0.1, 0.8, 0.4, 0.9]},
        ])
        add(collector, 0.5, [{"text": "请君入我怀", "confidence": 0.9, "bounds": [0.1, 0.1, 0.4, 0.2]}])
        self.assertEqual(len(collector.segments), 2)
        self.assertEqual([x["sampleCount"] for x in collector.segments], [2, 1])

    def test_spatial_consensus_requires_adjacent_samples(self):
        collector = SegmentCollector(4)
        line = {"text": "不付", "confidence": 0.9, "bounds": [0, 0.8, 0.4, 0.95]}
        add(collector, 0, [line])
        add(collector, 1.0, [line])
        self.assertEqual([x["sampleCount"] for x in collector.segments], [1, 1])

    def test_missing_sample_slot_and_empty_detection_each_break_continuity(self):
        line = {"text": "连续对白", "confidence": 0.9, "bounds": [0, 0.8, 0.4, 0.95]}
        for times, empty in (([0, 0.52, 1.52, 2], None), ([0, 0.52, 1, 1.52, 2], 1)):
            with self.subTest(times=times):
                collector = SegmentCollector(3)
                for timestamp in times:
                    add(collector, timestamp, [] if timestamp == empty else [line])
                self.assertEqual([x["sampleCount"] for x in collector.segments], [2, 2])
                self.assertEqual([x["start"] for x in collector.segments], [0, 1.52])

    def test_sample_slot_metadata_rejects_invalid_duplicate_and_reversed_values(self):
        for slot in (True, False, -1, 0.5, "1", None):
            with self.subTest(slot=slot), self.assertRaisesRegex(SubtitleError, "sample slots"):
                SegmentCollector(2).add(0, [], slot)
        for slot in (0, 1):
            with self.subTest(slot=slot):
                collector = SegmentCollector(2)
                collector.add(0.52, [], 1)
                with self.assertRaisesRegex(SubtitleError, "strictly increasing"):
                    collector.add(1, [], slot)

    def test_spatial_consensus_deduplicates_overlapping_boxes_within_frame(self):
        collector = SegmentCollector(2)
        add(collector, 0, [
            {"text": "一万二", "confidence": 0.4, "bounds": [0, 0.8, 0.4, 0.95]},
            {"text": "一万二", "confidence": 0.9, "bounds": [0.01, 0.8, 0.41, 0.95]},
        ])
        self.assertEqual(len(collector.segments), 1)
        self.assertEqual(collector.segments[0]["sampleCount"], 1)
        self.assertEqual(collector.segments[0]["confidence"], 0.9)

    def test_empty_ocr_is_success_only_when_child_completed(self):
        request = Request()
        file = UploadFile(file=io.BytesIO(b"video"), filename="video.mp4")
        lock = threading.Lock()

        class Completed:
            returncode = 0
            def __init__(self, arguments, **kwargs):
                Path(arguments[-1]).write_text('{"recognitionVersion":"spatial-consensus-v3","segments":[],"sampleIntervalSeconds":0.5}')
            def poll(self): return 0

        with patch.object(sidecar, "ocr_lock", lock), patch.object(sidecar.subprocess, "Popen", Completed):
            self.assertEqual(invoke(request, file), {"recognitionVersion":"spatial-consensus-v3","segments": [], "sampleIntervalSeconds": 0.5})
        self.assertFalse(lock.locked())
        self.assertTrue(file.file.closed)

    def test_disconnect_terminates_native_child_before_releasing_lock(self):
        request, lock = Request(), threading.Lock()
        file = UploadFile(file=io.BytesIO(b"video"), filename="video.mp4")
        processes = []

        class Running:
            returncode = None
            terminated = False
            def __init__(self, arguments, **kwargs):
                processes.append(self)
                self.source = Path(arguments[-3])
                request.disconnected.set()
            def poll(self): return self.returncode
            def terminate(self):
                self.terminated = True
                self.returncode = -15
                assert lock.locked()
                assert self.source.exists()
            def wait(self, timeout): return self.returncode

        with patch.object(sidecar, "ocr_lock", lock), patch.object(sidecar.subprocess, "Popen", Running):
            with self.assertRaises(HTTPException) as caught:
                invoke(request, file)
        self.assertEqual(caught.exception.status_code, 499)
        self.assertTrue(processes[0].terminated)
        self.assertFalse(lock.locked())
        self.assertTrue(file.file.closed)

    def test_failed_child_never_becomes_an_empty_transcript(self):
        file = UploadFile(file=io.BytesIO(b"video"), filename="video.mp4")

        class Failed:
            returncode = 1
            def __init__(self, *args, **kwargs): pass
            def poll(self): return 1

        with patch.object(sidecar, "ocr_lock", threading.Lock()), patch.object(sidecar.subprocess, "Popen", Failed):
            with self.assertRaises(HTTPException) as caught:
                invoke(Request(), file)
        self.assertEqual(caught.exception.status_code, 502)
        self.assertTrue(file.file.closed)

    def test_waiting_timeout_does_not_release_active_request_lock(self):
        lock = threading.Lock()
        lock.acquire()
        file = UploadFile(file=io.BytesIO(b"video"), filename="video.mp4")
        try:
            with patch.object(sidecar, "ocr_lock", lock), patch.object(sidecar, "LOCK_WAIT_SECONDS", 0.01), \
                    patch.object(sidecar.subprocess, "Popen") as process:
                with self.assertRaises(HTTPException) as caught:
                    invoke(Request(), file)
                self.assertEqual(caught.exception.status_code, 503)
                process.assert_not_called()
                self.assertTrue(lock.locked())
        finally:
            lock.release()


if __name__ == "__main__":
    unittest.main()
