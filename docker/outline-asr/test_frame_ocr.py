"""Parallel full-frame OCR keeps the serial transcript and bounds live pixels."""

import os
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from subtitle_ocr import OrderedFrameOCR, SegmentCollector, SubtitleError, ocr_frame_workers


def pixels(index):
    return SimpleNamespace(index=index, shape=(1280, 720))


def recognized(index):
    # Equal lines in different screen regions, confidence changes, a gap, and
    # first/last-only lines make ordering mistakes change real segment fields.
    box = [[10, 1000], [410, 1000], [410, 1100], [10, 1100]]
    title = [[10, 30], [410, 30], [410, 100], [10, 100]]
    text = "首帧" if index == 0 else "尾帧" if index == 18 else "六万三"
    if index == 8:
        return [], []
    return [[box, text, 0.61 + index / 100], [title, text, 0.9]], []


class FrameOCRTests(unittest.TestCase):
    def test_worker_configuration_defaults_to_serial_and_rejects_out_of_bounds(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(ocr_frame_workers(), 1)
        for value in (1, 2, 3, 4, 5, 6):
            with patch.dict(os.environ, {"OCR_FRAME_WORKERS": str(value)}):
                self.assertEqual(ocr_frame_workers(), value)
        for value in ("0", "7", "-1", "1.5", "many"):
            with self.subTest(value=value), patch.dict(os.environ, {"OCR_FRAME_WORKERS": value}):
                with self.assertRaisesRegex(SubtitleError, "OCR_FRAME_WORKERS"):
                    ocr_frame_workers()

    def test_out_of_order_four_workers_equal_every_serial_segment_field_and_keep_first_last(self):
        def execute(workers):
            collector = SegmentCollector(9.25)
            owners, finished, errors = [], [], []
            lock, later_done = threading.Lock(), threading.Event()

            def factory():
                owner = threading.get_ident()
                with lock:
                    owners.append(owner)

                def engine(frame):
                    if threading.get_ident() != owner:
                        errors.append("engine used from another thread")
                    if workers == 4 and frame.index == 0:
                        if not later_done.wait(5):
                            raise AssertionError("Other workers did not run")
                    with lock:
                        finished.append(frame.index)
                        if all(index in finished for index in (1, 2, 3)):
                            later_done.set()
                    return recognized(frame.index)
                return engine

            with OrderedFrameOCR(factory, collector, workers) as ocr:
                for index in range(19):
                    ocr.reserve()
                    ocr.submit(index * 0.5, pixels(index), index)
            self.assertEqual(errors, [])
            self.assertEqual(sorted(finished), list(range(19)))
            self.assertEqual(len(owners), len(set(owners)))
            if workers == 4:
                self.assertNotEqual(finished[0], 0)
                self.assertGreaterEqual(len(owners), 2)
            return collector.segments

        serial, parallel = execute(1), execute(4)
        self.assertEqual(parallel, serial)
        self.assertEqual(parallel[0]["text"], "首帧")
        self.assertEqual(parallel[-1]["text"], "尾帧")
        self.assertEqual(parallel[-1]["end"], 9.25)
        self.assertEqual(parallel[-1]["representativeTimestampSeconds"], 9)

    def test_each_of_four_concurrent_workers_constructs_its_own_engine(self):
        started = threading.Barrier(4, timeout=5)
        engines, calls = [], []
        lock = threading.Lock()

        def factory():
            owner = threading.get_ident()
            with lock:
                engines.append(owner)

            def engine(frame):
                self.assertEqual(threading.get_ident(), owner)
                started.wait()
                with lock:
                    calls.append((owner, frame.index))
                return recognized(frame.index)
            return engine

        with OrderedFrameOCR(factory, SegmentCollector(2), 4) as ocr:
            for index in range(4):
                ocr.submit(index * 0.5, pixels(index), index)
        self.assertEqual(len(set(engines)), 4)
        self.assertEqual(sorted(index for _, index in calls), list(range(4)))

    def test_parallel_queue_preserves_jittered_pts_and_missing_slot_metadata(self):
        def execute(workers):
            collector = SegmentCollector(3)
            later_done = threading.Event()
            def factory():
                def engine(frame):
                    if workers == 4 and frame.index == 0:
                        if not later_done.wait(5):
                            raise AssertionError("Later frame did not finish")
                    if frame.index > 0:
                        later_done.set()
                    return recognized(2)
                return engine
            with OrderedFrameOCR(factory, collector, workers) as ocr:
                for index, (timestamp, slot) in enumerate([(0, 0), (0.52, 1), (1.52, 3), (2, 4)]):
                    ocr.submit(timestamp, pixels(index), slot)
            return collector.segments
        serial, parallel = execute(1), execute(4)
        self.assertEqual(parallel, serial)
        self.assertEqual([line["sampleCount"] for line in parallel], [2, 2, 2, 2])
        self.assertEqual([line["representativeTimestampSeconds"] for line in parallel], [0.52, 0.52, 2, 2])

    def test_bounded_backpressure_happens_before_allocating_the_next_pixel_array(self):
        release, full, attempted_next = threading.Event(), threading.Event(), threading.Event()
        state = {"allocated": 0, "peak_pending": 0, "error": None}

        def factory():
            def engine(frame):
                if not release.wait(5):
                    raise AssertionError("Test did not release OCR")
                return recognized(frame.index)
            return engine

        def decode():
            try:
                with OrderedFrameOCR(factory, SegmentCollector(20), 4) as ocr:
                    for index in range(40):
                        if index == 8:
                            attempted_next.set()
                        ocr.reserve()
                        state["allocated"] += 1
                        ocr.submit(index * 0.5, pixels(index), index)
                        state["peak_pending"] = max(state["peak_pending"], len(ocr.pending))
                        if index == 7:
                            full.set()
            except BaseException as error:
                state["error"] = error

        producer = threading.Thread(target=decode)
        producer.start()
        try:
            self.assertTrue(full.wait(5))
            self.assertTrue(attempted_next.wait(5))
            self.assertEqual(state["allocated"], 8)
            self.assertLessEqual(state["peak_pending"], 8)
            release.set()
            producer.join(5)
            self.assertFalse(producer.is_alive())
            self.assertIsNone(state["error"])
            self.assertEqual(state["allocated"], 40)
            self.assertEqual(state["peak_pending"], 8)
        finally:
            release.set()
            producer.join(5)

    def test_frame_failure_is_not_silently_dropped_and_threads_exit_before_return(self):
        threads = []
        lock = threading.Lock()

        def factory():
            with lock:
                threads.append(threading.current_thread())

            def engine(frame):
                if frame.index == 1:
                    raise RuntimeError("真实帧识别失败")
                return recognized(frame.index)
            return engine

        with self.assertRaisesRegex(RuntimeError, "真实帧识别失败"):
            with OrderedFrameOCR(factory, SegmentCollector(5), 4) as ocr:
                for index in range(8):
                    ocr.submit(index * 0.5, pixels(index), index)
        self.assertTrue(threads)
        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertEqual(len(ocr.pending), 0)

    def test_engine_initialization_failure_is_not_an_empty_success(self):
        def factory():
            raise RuntimeError("模型不可用")
        for workers in (1, 4):
            with self.subTest(workers=workers), self.assertRaisesRegex(RuntimeError, "模型不可用"):
                with OrderedFrameOCR(factory, SegmentCollector(1), workers) as ocr:
                    ocr.submit(0, pixels(0), 0)

    def test_collector_failure_shuts_down_workers_and_does_not_return_partial_success(self):
        collector = SegmentCollector(2)
        with patch.object(collector, "add", side_effect=SubtitleError("Transcript limit")):
            with self.assertRaisesRegex(SubtitleError, "Transcript limit"):
                with OrderedFrameOCR(lambda: lambda frame: recognized(frame.index), collector, 4) as ocr:
                    for index in range(4):
                        ocr.submit(index * 0.5, pixels(index), index)
        self.assertEqual(len(ocr.pending), 0)

    def test_terminating_child_process_ends_all_four_worker_threads(self):
        script = '''
import threading, time
from types import SimpleNamespace
from subtitle_ocr import OrderedFrameOCR, SegmentCollector
barrier = threading.Barrier(4)
def factory():
    def engine(frame):
        if barrier.wait() == 0:
            print("READY", flush=True)
        time.sleep(60)
        return [], []
    return engine
with OrderedFrameOCR(factory, SegmentCollector(2), 4) as ocr:
    for index in range(4):
        ocr.submit(index * .5, SimpleNamespace(shape=(1280, 720)), index)
'''
        child = subprocess.Popen([sys.executable, "-c", script], cwd=Path(__file__).parent,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        ready = threading.Event()
        reader = threading.Thread(target=lambda: ready.set() if child.stdout.readline().strip() == "READY" else None)
        reader.start()
        try:
            self.assertTrue(ready.wait(5))
            child.terminate()
            child.wait(timeout=5)
            self.assertLess(child.returncode, 0)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)
            reader.join(5)
            child.stdout.close()
            child.stderr.close()


if __name__ == "__main__":
    unittest.main()
