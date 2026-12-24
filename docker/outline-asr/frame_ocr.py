"""Bounded OCR hints for already-registered video frames.

This module adds a separate, authenticated endpoint to the existing ASR app.
It never accepts paths or URLs and never writes source images or OCR text to
the service filesystem or logs.  The worker mode runs RapidOCR in a child so
disconnects and the hard timeout can reap native inference safely.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import io
import json
import os
import re
import math
import subprocess
import sys
import time
from functools import lru_cache
from importlib.metadata import version
from importlib.util import find_spec
from pathlib import Path


if __name__ == "__main__" and "--worker" in sys.argv:
    # Keep worker startup independent from FastAPI and the Whisper model.
    def _worker_main():
        import cv2
        import numpy as np
        from rapidocr_onnxruntime import RapidOCR
        from exact_detector_preprocess import use_exact_detector_preprocess
        from subtitle_ocr import _box_bounds, ocr_cpu_threads

        try:
            request = json.load(sys.stdin)
            frames = request["frames"]
            cv2.setNumThreads(1)
            threads = ocr_cpu_threads()
            engine = use_exact_detector_preprocess(RapidOCR(
                intra_op_num_threads=threads, inter_op_num_threads=1,
                det_limit_side_len=1280, det_limit_type="max"))
            output = []
            for item in frames:
                raw = base64.b64decode(item["jpegBase64"], validate=True)
                pixels = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
                if pixels is None:
                    raise ValueError("invalid jpeg")
                height, width = pixels.shape[:2]
                top = int(height * 0.72)
                recognized, _ = engine(pixels[top:height, :width])
                lines = []
                for detection in recognized or []:
                    if not isinstance(detection, (list, tuple)) or len(detection) < 3:
                        continue
                    bounds = _box_bounds(detection[0])
                    text = str(detection[1]).strip() if detection[1] is not None else ""
                    try:
                        confidence = float(detection[2])
                    except (TypeError, ValueError):
                        continue
                    if not text or bounds is None or not 0 <= confidence <= 1:
                        continue
                    left, upper, right, lower = bounds
                    left, right = max(0.0, min(float(width), left)), max(0.0, min(float(width), right))
                    upper, lower = max(float(top), min(float(height), upper + top)), max(float(top), min(float(height), lower + top))
                    if right <= left or lower <= upper:
                        continue
                    lines.append({
                        "text": text[:20000],
                        "confidence": round(confidence, 6),
                        "box": [[round(left, 3), round(upper, 3)],
                                [round(right, 3), round(upper, 3)],
                                [round(right, 3), round(lower, 3)],
                                [round(left, 3), round(lower, 3)]],
                    })
                output.append({"id": item["id"], "sha256": item["sha256"],
                               "width": width, "height": height,
                               "cropBox": [0, top, width, height], "lines": lines})
            json.dump({"frames": output}, sys.stdout, ensure_ascii=False, separators=(",", ":"))
        except BaseException:
            # Do not expose image content or model diagnostics on the wire.
            raise

    _worker_main()
    raise SystemExit(0)


import anyio
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from PIL import Image

import app as sidecar
from subtitle_ocr import ocr_cpu_threads


app = sidecar.app
MAX_FRAMES = 9
MAX_FRAME_BYTES = 2 * 1024 * 1024
MAX_TOTAL_BYTES = 12 * 1024 * 1024
MAX_PIXELS_PER_FRAME = 8_294_400
MAX_PIXELS_BATCH = 24_883_200
MAX_JSON_BYTES = 16 * 1024 * 1024 + 16 * 1024
FRAME_OCR_TIMEOUT_SECONDS = 60
ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,96}$")
SHA_PATTERN = re.compile(r"^[0-9a-f]{64}$")
MODEL_NAMES = (
    "ch_PP-OCRv4_det_infer.onnx",
    "ch_PP-OCRv4_rec_infer.onnx",
    "ch_ppocr_mobile_v2.0_cls_infer.onnx",
)


def _auth_token():
    token_path = os.environ.get("FRAME_OCR_AUTH_TOKEN_FILE")
    if not token_path:
        return None
    try:
        token = Path(token_path).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return None
    return token or None


def _require_auth(request: Request):
    token = _auth_token()
    if token is None:
        raise HTTPException(503, "Frame OCR is not configured")
    expected = "Bearer " + token
    if not hmac.compare_digest(request.headers.get("authorization", ""), expected):
        raise HTTPException(401, "Frame OCR authentication failed")


@lru_cache(maxsize=1)
def engine_profile():
    package_spec = find_spec("rapidocr_onnxruntime")
    model_dir = Path(package_spec.origin).resolve().parent / "models" if package_spec and package_spec.origin else Path("/")
    hashes = {}
    for name in MODEL_NAMES:
        path = model_dir / name
        digest = hashlib.sha256()
        try:
            with path.open("rb") as source:
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    digest.update(chunk)
            hashes[name] = digest.hexdigest()
        except OSError:
            hashes[name] = None
    settings = {
        "profileVersion": "frame-text-v1",
        "engine": "rapidocr-onnxruntime",
        "engineVersion": version("rapidocr-onnxruntime"),
        "backendVersion": version("onnxruntime"),
        "modelSha256": hashes,
        "cpuThreads": ocr_cpu_threads(),
        "opencvThreads": 1,
        "detLimitSideLen": 1280,
        "preprocessVersion": "exact-detector-uint8-v1",
        "regionRule": "bottom-28-percent",
        "status": "unverified-ocr",
    }
    encoded = json.dumps(settings, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return {"id": hashlib.sha256(encoded).hexdigest(), **settings}


def _read_request_body(request: Request):
    # is_disconnected() reads the ASGI receive channel. Calling it before
    # body() can discard the first http.request chunk, corrupting valid JSON.
    # Read the request first; body() itself detects an interrupted upload.
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > MAX_JSON_BYTES:
                raise HTTPException(413, "Frame OCR request is too large")
        except ValueError:
            raise HTTPException(400, "Invalid Content-Length")
    body = anyio.from_thread.run(request.body)
    sidecar.ensure_connected(request)
    if len(body) > MAX_JSON_BYTES:
        raise HTTPException(413, "Frame OCR request is too large")
    return body


def _validate_frames(payload):
    if not isinstance(payload, dict) or set(payload) != {"frames"} or not isinstance(payload["frames"], list):
        raise HTTPException(400, "Expected a frames array")
    frames, ids, total_bytes, total_pixels = [], set(), 0, 0
    if not 1 <= len(payload["frames"]) <= MAX_FRAMES:
        raise HTTPException(413, "Frame OCR accepts between 1 and 9 images")
    for item in payload["frames"]:
        if not isinstance(item, dict) or set(item) != {"id", "sha256", "jpegBase64"}:
            raise HTTPException(400, "Each frame requires id, sha256 and jpegBase64")
        identifier, expected = item["id"], item["sha256"]
        if not isinstance(identifier, str) or not ID_PATTERN.fullmatch(identifier) or identifier in ids:
            raise HTTPException(400, "Frame ids must be unique and use the documented format")
        if not isinstance(expected, str) or not SHA_PATTERN.fullmatch(expected):
            raise HTTPException(400, "Frame sha256 must be lowercase hexadecimal")
        encoded = item["jpegBase64"]
        if not isinstance(encoded, str) or len(encoded) > MAX_FRAME_BYTES * 2:
            raise HTTPException(413, "Frame image exceeds 2 MB")
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise HTTPException(400, "Invalid frame base64") from exc
        if not 1 <= len(raw) <= MAX_FRAME_BYTES:
            raise HTTPException(413, "Frame image exceeds 2 MB")
        if not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), expected):
            raise HTTPException(400, "Frame sha256 does not match bytes")
        try:
            with Image.open(io.BytesIO(raw)) as image:
                if image.format != "JPEG":
                    raise HTTPException(400, "Frame must be a JPEG image")
                image.load()
                width, height = image.size
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(400, "Invalid JPEG image") from exc
        if not (1 <= width <= 4096 and 1 <= height <= 4096) or width * height > MAX_PIXELS_PER_FRAME:
            raise HTTPException(413, "Frame dimensions exceed the OCR limit")
        total_bytes += len(raw)
        total_pixels += width * height
        if total_bytes > MAX_TOTAL_BYTES or total_pixels > MAX_PIXELS_BATCH:
            raise HTTPException(413, "Frame batch exceeds the OCR limit")
        ids.add(identifier)
        frames.append({"id": identifier, "sha256": expected, "jpegBase64": encoded,
                       "width": width, "height": height})
    return frames


def _acquire_pair():
    # Both locks are acquired without waiting: frame hints must never queue
    # behind a whole-video ASR/OCR operation.
    if not sidecar.inference_lock.acquire(blocking=False):
        raise HTTPException(503, "Frame OCR is busy", headers={"Retry-After": "1"})
    if not sidecar.ocr_lock.acquire(blocking=False):
        sidecar.inference_lock.release()
        raise HTTPException(503, "Frame OCR is busy", headers={"Retry-After": "1"})
    return True


def _run_worker(request: Request, frames):
    payload = json.dumps({"frames": frames}, ensure_ascii=False, separators=(",", ":")).encode()
    process = None
    started = time.monotonic()
    try:
        process = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--worker"],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL)
        try:
            process.stdin.write(payload)
            process.stdin.close()
        except (BrokenPipeError, OSError) as exc:
            raise HTTPException(502, "Frame OCR failed") from exc
        while process.poll() is None:
            ensure_connected = sidecar.ensure_connected
            ensure_connected(request)
            if time.monotonic() - started >= FRAME_OCR_TIMEOUT_SECONDS:
                raise HTTPException(504, "Frame OCR timed out")
            time.sleep(0.05)
        output = process.stdout.read()
        if process.returncode != 0 or not output:
            raise HTTPException(502, "Frame OCR failed")
        try:
            result = json.loads(output)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HTTPException(502, "Frame OCR returned an invalid result") from exc
        if not isinstance(result, dict) or not isinstance(result.get("frames"), list) or len(result["frames"]) != len(frames):
            raise HTTPException(502, "Frame OCR returned an invalid result")
        by_id = {frame["id"]: frame for frame in frames}
        returned_ids = []
        for item in result["frames"]:
            identifier = item.get("id") if isinstance(item, dict) else None
            if (not isinstance(identifier, str) or identifier not in by_id
                    or item.get("sha256") != by_id[item["id"]]["sha256"]
                    or item.get("width") != by_id[item["id"]]["width"]
                    or item.get("height") != by_id[item["id"]]["height"]
                    or item.get("cropBox") != [0, int(by_id[item["id"]]["height"] * 0.72),
                                                by_id[item["id"]]["width"], by_id[item["id"]]["height"]]
                    or not isinstance(item.get("lines"), list)):
                raise HTTPException(502, "Frame OCR returned invalid frame metadata")
            returned_ids.append(item["id"])
            if len(item["lines"]) > 256:
                raise HTTPException(502, "Frame OCR returned too many lines")
            for line in item["lines"]:
                if (not isinstance(line, dict) or set(line) != {"text", "confidence", "box"}
                        or not isinstance(line["text"], str) or not line["text"].strip()
                        or len(line["text"]) > 20000 or type(line["confidence"]) not in {int, float}
                        or not 0 <= line["confidence"] <= 1
                        or not isinstance(line["box"], list) or len(line["box"]) != 4
                        or any(not isinstance(point, list) or len(point) != 2
                               or any(type(coord) not in {int, float} or not math.isfinite(coord)
                                      for coord in point)
                               for point in line["box"])):
                    raise HTTPException(502, "Frame OCR returned invalid line metadata")
        if sorted(returned_ids) != sorted(by_id):
            raise HTTPException(502, "Frame OCR returned duplicate or missing frames")
        return {"recognitionStatus": "unverified-ocr", "engineProfile": engine_profile(),
                "frames": result["frames"]}
    finally:
        sidecar.stop_ocr(process)


@app.get("/frame-text/profile")
def frame_text_profile(request: Request):
    _require_auth(request)
    return {"recognitionStatus": "unverified-ocr", "engineProfile": engine_profile()}


@app.post("/frame-text")
def frame_text(request: Request):
    _require_auth(request)
    body = _read_request_body(request)
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(400, "Invalid JSON") from exc
    frames = _validate_frames(payload)
    _acquire_pair()
    try:
        result = _run_worker(request, frames)
        return JSONResponse(result)
    finally:
        sidecar.ocr_lock.release()
        sidecar.inference_lock.release()


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("frame_ocr:app", host="0.0.0.0", port=8000, log_config=None)
