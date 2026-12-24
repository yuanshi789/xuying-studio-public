"""Internal, CPU-only speech transcription for the outline video workflow."""

import os
import json
import hashlib
import math
from importlib.metadata import version
import subprocess
import sys
import tempfile
import threading
import time
import wave
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from faster_whisper import WhisperModel
from subtitle_ocr import (MAX_BYTES as OCR_MAX_BYTES,
                          MAX_RESPONSE_BYTES as OCR_MAX_RESPONSE_BYTES,
                          RECOGNITION_VERSION)

MODEL_NAME = os.environ.get("ASR_MODEL", "small")
MODEL_REVISION = os.environ.get("ASR_MODEL_REVISION") or None
ASR_LANGUAGE = os.environ.get("ASR_LANGUAGE") or None
# Include every recognition setting and library version in the cache identity.
# Bump this version when preprocessing or recognition behavior changes.
ASR_PROFILE_VERSION = "whisper-asr-v3-boundary"
TRANSCRIBE_OPTIONS = {
    "language": ASR_LANGUAGE, "beam_size": 5, "temperature": 0,
    "vad_filter": True, "vad_parameters": {"min_silence_duration_ms": 500},
    "condition_on_previous_text": False,
    "no_speech_threshold": 0.6, "log_prob_threshold": -1.0,
    "compression_ratio_threshold": 2.4,
}


def recognition_profile():
    settings = {"version": ASR_PROFILE_VERSION, "engine": "faster-whisper",
                "engineVersion": version("faster-whisper"), "backendVersion": version("ctranslate2"),
                "model": MODEL_NAME, "modelRevision": MODEL_REVISION,
                "device": "cpu", "computeType": "int8", "options": TRANSCRIBE_OPTIONS}
    encoded = json.dumps(settings, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return {"id": hashlib.sha256(encoded).hexdigest(), **settings}


MAX_BYTES = 24 * 1024 * 1024
MAX_SECONDS = 600
LOCK_WAIT_SECONDS = 120
LOCK_POLL_SECONDS = 0.1
model = None
inference_lock = threading.Lock()
ocr_lock = threading.Lock()
OCR_TIMEOUT_SECONDS = 1200


@asynccontextmanager
async def lifespan(app: FastAPI):
    global model
    model = WhisperModel(
        MODEL_NAME,
        device="cpu",
        compute_type="int8",
        cpu_threads=int(os.environ.get("ASR_CPU_THREADS", "8")),
        num_workers=1,
        download_root="/models",
        revision=MODEL_REVISION,
    )
    yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None)


@app.get("/health")
def health():
    if model is None:
        raise HTTPException(503, "Speech model is loading")
    return {"ready": True, "model": MODEL_NAME, "device": "cpu", "profile": recognition_profile()}


def validate_audio(path: Path):
    try:
        with wave.open(str(path), "rb") as audio:
            if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, 16000):
                raise HTTPException(400, "Expected mono 16 kHz PCM16 WAV")
            duration = audio.getnframes() / audio.getframerate()
            if duration <= 0 or duration > MAX_SECONDS + 0.1:
                raise HTTPException(400, "Audio duration must be between 0 and 600 seconds")
            return duration
    except (wave.Error, EOFError) as exc:
        raise HTTPException(400, "Invalid WAV audio") from exc


def ensure_connected(request: Request):
    # FastAPI executes this synchronous handler in an AnyIO worker thread.
    if anyio.from_thread.run(request.is_disconnected):
        raise HTTPException(499, "Transcription request disconnected")


def acquire_inference(request: Request):
    deadline = time.monotonic() + LOCK_WAIT_SECONDS
    while True:
        ensure_connected(request)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise HTTPException(503, "Speech recognition is busy; waiting timed out")
        if inference_lock.acquire(timeout=min(LOCK_POLL_SECONDS, remaining)):
            return


@app.post("/transcribe")
def transcribe(request: Request, file: UploadFile = File(...)):
    acquired = False
    segments = None
    try:
        ensure_connected(request)
        if model is None:
            raise HTTPException(503, "Speech model is loading")
        profile = recognition_profile()
        expected_profile = getattr(request, "headers", {}).get("x-outline-asr-profile")
        if expected_profile and expected_profile != profile["id"]:
            raise HTTPException(409, "Speech recognition profile changed; refresh before retrying")
        acquire_inference(request)
        acquired = True
        ensure_connected(request)
        with tempfile.TemporaryDirectory(prefix="outline-asr-") as temporary:
            path = Path(temporary) / "audio.wav"
            size = 0
            with path.open("wb") as target:
                while True:
                    ensure_connected(request)
                    chunk = file.file.read(1024 * 1024)
                    if not chunk:
                        break
                    ensure_connected(request)
                    size += len(chunk)
                    if size > MAX_BYTES:
                        raise HTTPException(413, "Audio exceeds 24 MB")
                    target.write(chunk)
            duration = validate_audio(path)
            ensure_connected(request)
            segments, info = model.transcribe(
                str(path),
                **TRANSCRIBE_OPTIONS,
            )
            ensure_connected(request)
            result = []
            boundary_diagnostics = {
                "clippedEndCount": 0,
                "discardedStartOutsideCount": 0,
            }
            # A currently executing C++ segment is not preemptible. Check on both
            # sides of each boundary and close the generator before releasing its lock.
            iterator = iter(segments)
            while True:
                ensure_connected(request)
                try:
                    segment = next(iterator)
                except StopIteration:
                    break
                ensure_connected(request)
                # Whisper occasionally emits a final repetition whose start is
                # after the short WAV's real end (for example start=83.62 for
                # an 83.058 second clip).  It is outside the source and must
                # never become evidence.  Keep valid text and disclose the
                # discarded count so coverage can trigger native-frame review.
                segment_start = getattr(segment, "start", None)
                segment_end = getattr(segment, "end", None)
                segment_text = getattr(segment, "text", None)
                if not isinstance(segment_text, str):
                    raise HTTPException(502, "Speech model returned invalid subtitle text")
                if (type(segment_start) not in {int, float}
                        or type(segment_end) not in {int, float}
                        or not math.isfinite(segment_start)
                        or not math.isfinite(segment_end)
                        or segment_start < 0
                        or segment_end <= segment_start):
                    raise HTTPException(502, "Speech model returned invalid subtitle boundaries")
                if segment_start >= duration:
                    boundary_diagnostics["discardedStartOutsideCount"] += 1
                    continue
                clipped_end = min(segment_end, duration)
                if segment_end > duration:
                    boundary_diagnostics["clippedEndCount"] += 1
                if clipped_end <= segment_start:
                    boundary_diagnostics["discardedStartOutsideCount"] += 1
                    continue
                if segment_text.strip():
                    record = {"start": round(segment_start, 3),
                              "end": round(clipped_end, 3), "text": segment_text.strip()}
                    for source, target in (("avg_logprob", "avgLogProbability"),
                                           ("no_speech_prob", "noSpeechProbability"),
                                           ("compression_ratio", "compressionRatio")):
                        value = getattr(segment, source, None)
                        if type(value) in {int, float} and math.isfinite(value):
                            record[target] = round(value, 6)
                    result.append(record)
            ensure_connected(request)
            after_vad = getattr(info, "duration_after_vad", None)
            if (type(after_vad) not in {int, float} or not math.isfinite(after_vad)
                    or not 0 <= after_vad <= duration + 0.1):
                raise HTTPException(502, "Speech model returned invalid VAD duration")
            return {"text": "\n".join(segment["text"] for segment in result), "segments": result,
                    "language": info.language, "profile": profile, "duration": round(duration, 3),
                    "durationAfterVad": round(after_vad, 3),
                    "segmentDiagnostics": boundary_diagnostics,
                    "recognitionStatus": "text_detected" if result else "uncertain",
                    "emptyReason": None if result else ("vad_removed_all_audio" if after_vad == 0 else "no_text_after_vad")}
    finally:
        try:
            if segments is not None:
                segments.close()
        finally:
            if acquired:
                inference_lock.release()
            file.file.close()


def stop_ocr(process):
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=2)


@app.post("/subtitles")
def subtitles(request: Request, file: UploadFile = File(...)):
    """OCR stays separate from ASR, with at most one cancellable child model."""
    acquired, process = False, None
    try:
        deadline = time.monotonic() + LOCK_WAIT_SECONDS
        while not acquired:
            ensure_connected(request)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise HTTPException(503, "Subtitle recognition is busy; waiting timed out")
            acquired = ocr_lock.acquire(timeout=min(LOCK_POLL_SECONDS, remaining))
        with tempfile.TemporaryDirectory(prefix="outline-subtitles-") as temporary:
            path = Path(temporary) / "source.video"
            output = Path(temporary) / "subtitles.json"
            errors = Path(temporary) / "errors.log"
            size = 0
            with path.open("wb") as target:
                while True:
                    ensure_connected(request)
                    chunk = file.file.read(1024 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > OCR_MAX_BYTES:
                        raise HTTPException(413, "Video exceeds 100 MB")
                    target.write(chunk)
            if not size:
                raise HTTPException(400, "Video is empty")
            ensure_connected(request)
            try:
                with errors.open("wb") as error_output:
                    process = subprocess.Popen(
                        [sys.executable, str(Path(__file__).with_name("subtitle_ocr.py")),
                         "--video", str(path), "--output", str(output)],
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=error_output,
                    )
                    deadline = time.monotonic() + OCR_TIMEOUT_SECONDS
                    while process.poll() is None:
                        ensure_connected(request)
                        if time.monotonic() >= deadline:
                            raise HTTPException(504, "Subtitle recognition timed out")
                        if errors.stat().st_size > 65536:
                            raise HTTPException(502, "Subtitle recognition produced excessive errors")
                        time.sleep(LOCK_POLL_SECONDS)
                    ensure_connected(request)
                if process.returncode != 0:
                    raise HTTPException(502, "Subtitle recognition failed; no complete transcript was produced")
                if not output.is_file() or output.stat().st_size > OCR_MAX_RESPONSE_BYTES:
                    raise HTTPException(502, "Subtitle recognition returned an invalid result size")
                result = json.loads(output.read_text(encoding="utf-8"))
                if (result.get("recognitionVersion") != RECOGNITION_VERSION
                        or not isinstance(result.get("segments"), list)
                        or result.get("sampleIntervalSeconds") != 0.5):
                    raise HTTPException(502, "Subtitle recognition returned an invalid result")
                for segment in result["segments"]:
                    if (not isinstance(segment, dict) or not isinstance(segment.get("text"), str)
                            or not segment.get("text", "").strip()
                            or not isinstance(segment.get("start"), (int, float))
                            or not isinstance(segment.get("end"), (int, float))
                            or not 0 <= segment["start"] < segment["end"] <= 600.5):
                        raise HTTPException(502, "Subtitle recognition returned an invalid segment")
                    bounds = segment.get("bounds")
                    if (not isinstance(bounds, list) or len(bounds) != 4
                            or any(not isinstance(value, (int, float)) for value in bounds)
                            or not 0 <= bounds[0] < bounds[2] <= 1
                            or not 0 <= bounds[1] < bounds[3] <= 1
                            or not isinstance(segment.get("sampleCount"), int)
                            or segment["sampleCount"] <= 0
                            or not isinstance(segment.get("representativeTimestampSeconds"), (int, float))
                            or not segment["start"] <= segment["representativeTimestampSeconds"] < segment["end"]
                            or not isinstance(segment.get("confidence"), (int, float))
                            or not 0 <= segment["confidence"] <= 1):
                        raise HTTPException(502, "Subtitle recognition returned invalid spatial metadata")
                return result
            finally:
                # Stop the native model before temporary sources are removed or the lock is released.
                stop_ocr(process)
    finally:
        if acquired:
            ocr_lock.release()
        file.file.close()
