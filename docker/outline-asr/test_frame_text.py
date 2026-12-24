"""Contract tests for the bounded frame-text hint endpoint.

These tests validate request/auth/lock boundaries only; they never instantiate
RapidOCR or call the worker.
"""

import base64
import asyncio
import hashlib
import io
import os
import tempfile
import unittest
from unittest.mock import patch

import anyio
from starlette.requests import Request as ASGIRequest

from fastapi import HTTPException
from PIL import Image

import frame_ocr


def jpeg_bytes(size=(320, 180), color=(30, 40, 50)):
    output = io.BytesIO()
    Image.new("RGB", size, color).save(output, format="JPEG", quality=90)
    return output.getvalue()


def item(identifier="ep-1-1"):
    raw = jpeg_bytes()
    return {"id": identifier, "sha256": hashlib.sha256(raw).hexdigest(),
            "jpegBase64": base64.b64encode(raw).decode()}


class Request:
    def __init__(self, authorization=""):
        self.headers = {"authorization": authorization}


class FrameTextContractTests(unittest.TestCase):
    def test_asgi_body_first_chunk_is_not_consumed_by_disconnect_probe(self):
        for chunks in ([b'{"frames":[]}'], [b'{"frames":', b'[]}']):
            async def read_body():
                messages = [{'type': 'http.request', 'body': chunk,
                             'more_body': index < len(chunks) - 1}
                            for index, chunk in enumerate(chunks)]

                async def receive():
                    if messages:
                        return messages.pop(0)
                    await anyio.sleep_forever()

                request = ASGIRequest({'type': 'http', 'method': 'POST', 'path': '/frame-text',
                                       'headers': []}, receive)
                return await anyio.to_thread.run_sync(frame_ocr._read_request_body, request)

            with self.subTest(chunks=len(chunks)):
                self.assertEqual(b''.join(chunks), asyncio.run(read_body()))

    def test_valid_jpeg_is_decoded_and_no_path_is_retained(self):
        frames = frame_ocr._validate_frames({"frames": [item()]})
        self.assertEqual(frames[0]["id"], "ep-1-1")
        self.assertEqual(frames[0]["width"], 320)
        self.assertEqual(frames[0]["height"], 180)
        self.assertNotIn("path", frames[0])

    def test_sha_and_jpeg_validation_reject_tampering(self):
        bad_sha = item()
        bad_sha["sha256"] = "0" * 64
        with self.assertRaisesRegex(HTTPException, "sha256"):
            frame_ocr._validate_frames({"frames": [bad_sha]})
        non_jpeg = item()
        non_jpeg["jpegBase64"] = base64.b64encode(b"not an image").decode()
        non_jpeg["sha256"] = hashlib.sha256(b"not an image").hexdigest()
        with self.assertRaises(HTTPException):
            frame_ocr._validate_frames({"frames": [non_jpeg]})

    def test_count_duplicate_and_budget_limits(self):
        with self.assertRaisesRegex(HTTPException, "between 1 and 9"):
            frame_ocr._validate_frames({"frames": []})
        with self.assertRaisesRegex(HTTPException, "between 1 and 9"):
            frame_ocr._validate_frames({"frames": [item(str(index)) for index in range(10)]})
        duplicate = item("same")
        with self.assertRaisesRegex(HTTPException, "unique"):
            frame_ocr._validate_frames({"frames": [duplicate, dict(duplicate)]})

    def test_auth_is_dedicated_and_missing_configuration_is_unavailable(self):
        with tempfile.NamedTemporaryFile(mode="w", delete=False) as token:
            token.write("frame-secret\n")
            token_path = token.name
        try:
            with patch.dict(os.environ, {"FRAME_OCR_AUTH_TOKEN_FILE": token_path}):
                frame_ocr._require_auth(Request("Bearer frame-secret"))
                with self.assertRaisesRegex(HTTPException, "authentication"):
                    frame_ocr._require_auth(Request("Bearer runner-secret"))
            with patch.dict(os.environ, {}, clear=True):
                with self.assertRaisesRegex(HTTPException, "not configured"):
                    frame_ocr._require_auth(Request("Bearer frame-secret"))
        finally:
            os.unlink(token_path)

    def test_busy_lock_returns_immediately_and_does_not_queue(self):
        frame_ocr.sidecar.inference_lock.acquire()
        try:
            with self.assertRaisesRegex(HTTPException, "busy") as caught:
                frame_ocr._acquire_pair()
            self.assertEqual(caught.exception.status_code, 503)
            self.assertEqual(caught.exception.headers.get("Retry-After"), "1")
        finally:
            frame_ocr.sidecar.inference_lock.release()


if __name__ == "__main__":
    unittest.main()
