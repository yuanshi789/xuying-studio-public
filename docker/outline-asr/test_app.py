"""Sidecar cancellation tests; no Whisper model is instantiated or downloaded."""

import io
import threading
import unittest
import wave
from types import SimpleNamespace
from unittest.mock import patch

import anyio
from fastapi import HTTPException, UploadFile

import app as sidecar


class Request:
    def __init__(self):
        self.disconnected = threading.Event()
        self.polling = threading.Event()
        self.checks = 0

    async def is_disconnected(self):
        self.checks += 1
        if self.checks >= 4:
            self.polling.set()
        return self.disconnected.is_set()


def upload():
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(b"\0\0" * 16000)
    buffer.seek(0)
    return UploadFile(file=buffer, filename="fixture.wav")


def invoke(request, file):
    async def execute():
        return await anyio.to_thread.run_sync(sidecar.transcribe, request, file)

    return anyio.run(execute)


def start_request(request, file):
    outcome = {}

    def execute():
        try:
            outcome["result"] = invoke(request, file)
        except BaseException as error:
            outcome["error"] = error

    thread = threading.Thread(target=execute, daemon=True)
    thread.start()
    return thread, outcome


class CancellationTests(unittest.TestCase):
    def setUp(self):
        self.lock = threading.Lock()
        self.lock_patch = patch.object(sidecar, "inference_lock", self.lock)
        self.lock_patch.start()
        self.addCleanup(self.lock_patch.stop)

    def assert_disconnected(self, error):
        self.assertIsInstance(error, HTTPException)
        self.assertEqual(error.status_code, 499)

    def test_disconnected_upload_does_not_start_inference(self):
        request, file = Request(), upload()
        request.disconnected.set()
        with patch.object(sidecar, "model") as model:
            with self.assertRaises(HTTPException) as caught:
                invoke(request, file)
            self.assert_disconnected(caught.exception)
            model.transcribe.assert_not_called()
        self.assertFalse(self.lock.locked())
        self.assertTrue(file.file.closed)

    def test_disconnect_during_segment_closes_generator_and_releases_lock(self):
        request, file = Request(), upload()
        consumed, closed = [], []

        def segments():
            try:
                consumed.append(1)
                request.disconnected.set()
                yield SimpleNamespace(start=0, end=0.5, text="partial")
                consumed.append(2)
                yield SimpleNamespace(start=0.5, end=1, text="must not consume")
            finally:
                closed.append(True)

        with patch.object(sidecar, "model") as model:
            model.transcribe.return_value = (segments(), SimpleNamespace(language="zh"))
            with self.assertRaises(HTTPException) as caught:
                invoke(request, file)
            self.assert_disconnected(caught.exception)
        self.assertEqual(consumed, [1])
        self.assertEqual(closed, [True])
        self.assertFalse(self.lock.locked())
        self.assertTrue(file.file.closed)

    def test_disconnected_waiter_exits_without_releasing_another_request_lock(self):
        request, file = Request(), upload()
        self.lock.acquire()
        with patch.object(sidecar, "model") as model:
            thread, outcome = start_request(request, file)
            try:
                self.assertTrue(request.polling.wait(3))
                request.disconnected.set()
                thread.join(3)
                self.assertFalse(thread.is_alive())
                self.assert_disconnected(outcome.get("error"))
                self.assertTrue(self.lock.locked())
                model.transcribe.assert_not_called()
                self.assertTrue(file.file.closed)
            finally:
                request.disconnected.set()
                self.lock.release()
                thread.join(3)

    def test_waiter_runs_after_disconnected_predecessor_releases_segment(self):
        first_request, second_request = Request(), Request()
        first_file, second_file = upload(), upload()
        segment_started, release_segment = threading.Event(), threading.Event()
        closed = []

        def old_segments():
            try:
                segment_started.set()
                if not release_segment.wait(5):
                    raise AssertionError("Test did not release the active segment")
                yield SimpleNamespace(start=0, end=1, text="cancelled")
                raise AssertionError("Cancelled request consumed another segment")
            finally:
                closed.append(True)

        def new_segments():
            yield SimpleNamespace(start=0.12345, end=1.5, text=" 新对白 ")

        with patch.object(sidecar, "model") as model:
            model.transcribe.side_effect = [
                (old_segments(), SimpleNamespace(language="zh")),
                (new_segments(), SimpleNamespace(language="zh", duration_after_vad=1.0)),
            ]
            first_thread, first = start_request(first_request, first_file)
            second_thread = None
            try:
                self.assertTrue(segment_started.wait(3))
                second_thread, second = start_request(second_request, second_file)
                self.assertTrue(second_request.polling.wait(3))
                self.assertEqual(model.transcribe.call_count, 1)
                first_request.disconnected.set()
                release_segment.set()
                first_thread.join(3)
                second_thread.join(3)
                self.assertFalse(first_thread.is_alive())
                self.assertFalse(second_thread.is_alive())
                self.assert_disconnected(first.get("error"))
                self.assertNotIn("error", second)
                self.assertEqual(second["result"], {
                    "text": "新对白", "language": "zh",
                    "segments": [{"start": 0.123, "end": 1.0, "text": "新对白"}],
                    "profile": sidecar.recognition_profile(), "duration": 1.0,
                    "durationAfterVad": 1.0, "recognitionStatus": "text_detected", "emptyReason": None,
                    "segmentDiagnostics": {"clippedEndCount": 1, "discardedStartOutsideCount": 0},
                })
                self.assertEqual(model.transcribe.call_count, 2)
                self.assertEqual(closed, [True])
                self.assertFalse(self.lock.locked())
                self.assertTrue(first_file.file.closed)
                self.assertTrue(second_file.file.closed)
            finally:
                first_request.disconnected.set()
                second_request.disconnected.set()
                release_segment.set()
                first_thread.join(3)
                if second_thread is not None:
                    second_thread.join(3)

    def test_waiting_has_explicit_deadline_and_never_reports_success(self):
        request, file = Request(), upload()
        self.lock.acquire()
        try:
            with patch.object(sidecar, "model") as model, patch.object(sidecar, "LOCK_WAIT_SECONDS", 0.05):
                with self.assertRaises(HTTPException) as caught:
                    invoke(request, file)
                self.assertEqual(caught.exception.status_code, 503)
                model.transcribe.assert_not_called()
            self.assertTrue(self.lock.locked())
            self.assertTrue(file.file.closed)
        finally:
            self.lock.release()


if __name__ == "__main__":
    unittest.main()
