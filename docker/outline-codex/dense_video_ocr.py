"""Isolated dense OCR source experiment; never imported by production hints.

All images retain decoded native RGB pixels in lossless PNG. OCR is advisory;
this module produces source observations, not identities or approved outlines.
"""
from __future__ import annotations

import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
import fcntl
import hashlib
from importlib.metadata import version
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

PROFILE = "dense-video-ocr-source-v1"
INTERVAL = 0.8
START_OFFSET = 0.1
MAX_SECONDS = 600
MAX_VIDEO_BYTES = 128 * 1024 * 1024
MAX_PIXELS = 8_294_400
MAX_SAMPLES = 751
MAX_DECODED_FRAMES = 180_000
MAX_OUTPUT_BYTES = 1024 * 1024 * 1024
MAX_JSON_BYTES = 16 * 1024 * 1024
MAX_TEXT_CHARS = 200_000
MAX_TIMEOUT = 1800
EPSILON = 0.00001


class SourceError(ValueError):
    def __init__(self, message, code="SOURCE_CONTRACT"):
        super().__init__(message)
        self.code = code


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def file_sha(path):
    with open(path, "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def atomic_json(path, value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
    if len(raw) > MAX_JSON_BYTES:
        raise SourceError("OCR source JSON exceeds capacity")
    temporary = path.with_name(path.name + ".tmp")
    if path.is_symlink() or temporary.is_symlink():
        raise SourceError("Atomic output symlinks unsupported", "OUTPUT_PATH")
    with open(temporary, "wb") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def check_output_path(root, relative):
    if Path(relative).is_absolute() or ".." in Path(relative).parts:
        raise SourceError("Evidence path leaves output directory")
    target = root / relative
    current = target
    while current != root:
        if current.is_symlink():
            raise SourceError("Evidence symlinks are unsupported")
        current = current.parent
    if not target.resolve().is_relative_to(root.resolve()):
        raise SourceError("Evidence path leaves output directory")
    return target


def settings(workers=1, cpu_threads=2, decode_threads=2):
    if (any(type(x) is not int for x in (workers, cpu_threads, decode_threads))
            or not 1 <= workers <= 3 or not 1 <= cpu_threads <= 8
            or not 1 <= decode_threads <= 4 or workers * cpu_threads > 8):
        raise SourceError("Bound workers1..3, CPU threads1..8, decode1..4, OCR total<=8")
    return {"workers": workers, "cpuThreadsPerEngine": cpu_threads,
            "decodeThreads": decode_threads, "maxPending": workers * 2,
            "intervalSeconds": INTERVAL, "startOffsetSeconds": START_OFFSET,
            "subtitleBand": [0.55, 0.80], "earlyFullProbeSeconds": 30,
            "earlyFullEverySamples": 3, "fullEverySamples": 12,
            "sourceFormat": "PNG", "sourceResize": False, "pngCompressionLevel": 1,
            "recognitionStatus": "unverified-ocr"}


def engine_identity(config):
    import rapidocr_onnxruntime
    root = Path(rapidocr_onnxruntime.__file__).parent
    models = {str(path.relative_to(root)): file_sha(path) for path in sorted(root.rglob("*.onnx"))}
    if not models:
        raise SourceError("OCR model files are missing")
    value = {"engine": "rapidocr-onnxruntime", "engineVersion": version("rapidocr-onnxruntime"),
             "backendVersion": version("onnxruntime"), "modelSHA256": models,
             "detLimitSideLen": 1280, "detLimitType": "max", "preprocess": "exact-uint8-v1",
             "settings": config, "implementationSHA256": file_sha(Path(__file__))}
    return {"id": digest(value), **value}


def make_engine(config):
    import cv2
    from rapidocr_onnxruntime import RapidOCR
    from exact_detector_preprocess import use_exact_detector_preprocess
    cv2.setNumThreads(1)
    return use_exact_detector_preprocess(RapidOCR(
        intra_op_num_threads=config["cpuThreadsPerEngine"], inter_op_num_threads=1,
        det_limit_side_len=1280, det_limit_type="max"))


def recognize(engine, rgb, slot, requested):
    import numpy as np
    height, width = rgb.shape[:2]
    bands = [("subtitle-band", [0, math.floor(height * .55), width, math.ceil(height * .80)])]
    if (requested < 30 and slot % 3 == 0) or slot % 12 == 0:
        bands.append(("full-frame-probe", [0, 0, width, height]))
    routes, observations = [], []
    for route, box in bands:
        left, top, right, bottom = box
        pixels = np.ascontiguousarray(rgb[top:bottom, left:right, ::-1])
        rows, _ = engine(pixels)
        routes.append({"route": route, "cropBoxXYXY": box})
        for item in rows or []:
            if not isinstance(item, (list, tuple)) or len(item) < 3:
                raise SourceError("OCR detection structure invalid", "OCR_DETECTION")
            points = np.asarray(item[0], dtype=float)
            text = item[1]
            try:
                confidence = float(item[2])
            except (TypeError, ValueError) as error:
                raise SourceError("OCR confidence invalid", "OCR_DETECTION") from error
            if (points.shape != (4, 2) or not np.isfinite(points).all()
                    or not isinstance(text, str) or not text.strip() or len(text) > 2000
                    or isinstance(item[2], bool) or not math.isfinite(confidence)
                    or not 0 <= confidence <= 1):
                raise SourceError("OCR detection values invalid", "OCR_DETECTION")
            if (np.any(points[:, 0] < 0) or np.any(points[:, 0] > right-left)
                    or np.any(points[:, 1] < 0) or np.any(points[:, 1] > bottom-top)):
                raise SourceError("OCR detection box outside source crop", "OCR_BOX")
            points[:, 0] += left
            points[:, 1] += top
            if points[:, 0].max() <= points[:, 0].min() or points[:, 1].max() <= points[:, 1].min():
                raise SourceError("OCR detection box is empty", "OCR_BOX")
            observations.append({"text": text, "confidence": confidence, "route": route,
                                 "box": points.tolist(), "recognitionStatus": "unverified-ocr"})
        if len(observations) > 256:
            raise SourceError("Too many observations in one source frame")
    return {"routes": routes, "observations": observations}


def source_identity(path, expected):
    path = path.resolve(strict=True)
    before = path.stat()
    if not path.is_file() or not 0 < before.st_size <= MAX_VIDEO_BYTES:
        raise SourceError("Video must be between1byte and128MiB")
    actual = file_sha(path)
    after = path.stat()
    if actual != expected or (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise SourceError("Original video SHA or stat changed", "SOURCE_SHA")
    return {"path": str(path), "sha256": actual, "sizeBytes": after.st_size, "mtimeNS": after.st_mtime_ns}


@contextmanager
def output_lock(root):
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    lock = check_output_path(root, ".worker.lock")
    with open(lock, "a") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise SourceError("An OCR worker already owns this output") from error
        yield


def validate_row(root, row, binding, slot=None, requested=None, actual=None):
    if (row.get("binding") != binding or row.get("sha256") != digest({k: x for k, x in row.items() if k != "sha256"})
            or slot is not None and row.get("slot") != slot
            or requested is not None and row.get("requestedTimeSeconds") != requested
            or actual is not None and row.get("actualTimeSeconds") != actual):
        raise SourceError("Resume row source binding changed")
    from PIL import Image
    frame = row["frame"]
    path = check_output_path(root, frame["file"])
    if file_sha(path) != frame["sha256"]:
        raise SourceError("Resume original frame SHA changed")
    with Image.open(path) as image:
        image.load()
        if (image.format != "PNG" or list(image.size) != [frame["width"], frame["height"]]
                or hashlib.sha256(image.convert("RGB").tobytes()).hexdigest() != frame["nativeRGBSHA256"]):
            raise SourceError("Resume original frame pixels changed")
    return row


def save_native(root, rgb, slot, actual, episode, video_sha, remaining_bytes):
    from PIL import Image
    pixel_sha = hashlib.sha256(rgb.tobytes()).hexdigest()
    relative = f"native-{slot:04d}-{pixel_sha[:16]}.png"
    path = check_output_path(root, relative)
    if path.exists():
        with Image.open(path) as saved:
            saved.load()
            if saved.mode != "RGB" or saved.size != (rgb.shape[1], rgb.shape[0]) or saved.tobytes() != rgb.tobytes():
                raise SourceError("Interrupted native frame cache conflicts with decoded original")
    else:
        temporary = check_output_path(root, relative + ".tmp")
        Image.fromarray(rgb).save(temporary, format="PNG", compress_level=1)
        if temporary.stat().st_size > remaining_bytes:
            temporary.unlink()
            raise SourceError("Native source PNGs exceed disk capacity")
        os.replace(temporary, path)
    return {"file": relative, "sha256": file_sha(path), "nativeRGBSHA256": pixel_sha,
            "width": rgb.shape[1], "height": rgb.shape[0], "episode": episode,
            "videoSHA256": video_sha, "timeSeconds": actual,
            "evidenceId": f"dense-frame:{episode}:{video_sha[:12]}:{slot}:{pixel_sha[:12]}"}


class OrderedSourceOCR:
    """Each worker owns one engine; only the caller persists ordered rows."""
    def __init__(self, root, binding, episode, video_sha, config, factory, check):
        self.root, self.binding, self.episode, self.video_sha = root, binding, episode, video_sha
        self.config, self.factory, self.check = config, factory, check
        self.local, self.pending, self.rows = threading.local(), deque(), []
        self.pool = ThreadPoolExecutor(max_workers=config["workers"], thread_name_prefix="dense-source")
        self.text_chars, self.output_bytes = 0, 0
        self.disk_bytes = sum(path.stat().st_size for path in root.glob("native-*.png"))
        if self.disk_bytes > MAX_OUTPUT_BYTES:
            raise SourceError("Existing native PNGs exceed disk capacity")

    def capacity(self):
        if len(self.pending) >= self.config["maxPending"]:
            self.collect()

    def run(self, rgb, slot, requested):
        if not hasattr(self.local, "engine"):
            self.local.engine = self.factory()
        return recognize(self.local.engine, rgb, slot, requested)

    def submit(self, rgb, slot, requested, actual, pts, time_base):
        self.capacity()
        name = f"sample-{slot:04d}.json"
        cache = check_output_path(self.root, name)
        if cache.exists():
            row = validate_row(self.root, json.loads(cache.read_text()), self.binding, slot, requested, actual)
            if row["actualPTS"] != pts or row["timeBase"] != time_base:
                raise SourceError("Resume frame PTS changed")
            if row["frame"]["nativeRGBSHA256"] != hashlib.sha256(rgb.tobytes()).hexdigest():
                raise SourceError("Resume decoded pixels changed")
            self.pending.append((row, None))
        else:
            before = self.disk_bytes
            frame = save_native(self.root, rgb, slot, actual, self.episode, self.video_sha,
                                MAX_OUTPUT_BYTES - before)
            self.disk_bytes = sum(path.stat().st_size for path in self.root.glob("native-*.png"))
            if self.disk_bytes > MAX_OUTPUT_BYTES:
                raise SourceError("Native source PNGs exceed disk capacity")
            row = {"binding": self.binding, "slot": slot, "episode": self.episode,
                   "requestedTimeSeconds": requested, "actualTimeSeconds": actual,
                   "actualPTS": pts, "timeBase": time_base, "frame": frame}
            self.pending.append((row, self.pool.submit(self.run, rgb, slot, requested)))

    def collect(self):
        row, future = self.pending.popleft()
        if future is not None:
            while not future.done():
                self.check()
                time.sleep(.02)
            row.update(future.result())
            row["sha256"] = digest(row)
            atomic_json(check_output_path(self.root, f"sample-{row['slot']:04d}.json"), row)
        self.text_chars += sum(len(x["text"]) for x in row["observations"])
        self.output_bytes += check_output_path(self.root, row["frame"]["file"]).stat().st_size
        if self.text_chars > MAX_TEXT_CHARS or self.output_bytes > MAX_OUTPUT_BYTES:
            raise SourceError("OCR source observations exceed capacity")
        self.rows.append(row)

    def close(self, failed):
        try:
            if not failed:
                while self.pending:
                    self.collect()
        finally:
            for _, future in self.pending:
                if future is not None:
                    future.cancel()
            self.pool.shutdown(wait=True, cancel_futures=True)
            self.pending.clear()


def extract(video, expected_sha, output, episode, config=None, *, engine_profile=None,
            factory=None, av_module=None, check=lambda: None):
    config = settings() if config is None else config
    if config != settings(config["workers"], config["cpuThreadsPerEngine"], config["decodeThreads"]):
        raise SourceError("Unknown dense OCR settings")
    if type(episode) is not int or not 1 <= episode <= 10000:
        raise SourceError("Episode must be a positive bounded integer")
    if av_module is None:
        import av as av_module
    engine_profile = engine_identity(config) if engine_profile is None else engine_profile
    factory = (lambda: make_engine(config)) if factory is None else factory
    output = Path(output)
    if output.is_symlink():
        raise SourceError("Output symlink unsupported")
    output = output.resolve()
    video = Path(video).resolve(strict=True)
    if video.is_relative_to(output):
        raise SourceError("Original video must stay outside derived output")
    source = source_identity(video, expected_sha)
    intent = {"profile": PROFILE, "source": source, "episode": episode,
              "engineProfile": engine_profile, "settings": config}
    binding = digest(intent)
    with output_lock(output):
        target = check_output_path(output, "intent.json")
        if target.exists() and json.loads(target.read_text()) != intent:
            raise SourceError("Resume original input/profile SHA changed")
        if not target.exists():
            atomic_json(target, intent)
        index = check_output_path(output, "index.json")
        if index.exists():
            saved = json.loads(index.read_text())
            if saved.get("binding") != binding or saved.get("sha256") != digest({k: x for k, x in saved.items() if k != "sha256"}):
                raise SourceError("Resume index binding changed")
            for row in saved["frames"]:
                check()
                validate_row(output, row, binding)
            source_identity(video, expected_sha)
            return saved
        with av_module.open(str(video), options={"protocol_whitelist": "file",
                                                "format_whitelist": "mov,matroska,webm,avi,mpeg,mpegts"}) as container:
            if not container.streams.video or container.duration is None:
                raise SourceError("Video stream or duration unavailable")
            stream = container.streams.video[0]
            duration = float(container.duration / av_module.time_base)
            origin = float((container.start_time or 0) / av_module.time_base)
            if not math.isfinite(duration) or not 0 < duration <= MAX_SECONDS or not math.isfinite(origin):
                raise SourceError("Video timeline outside capacity")
            if stream.duration is None or stream.start_time is None or stream.time_base is None:
                raise SourceError("Declared video stream timeline unavailable")
            start = float(stream.start_time * stream.time_base) - origin
            end = float((stream.start_time + stream.duration) * stream.time_base) - origin
            if not -0.1 <= start < end <= duration + .1:
                raise SourceError("Declared video stream timeline invalid")
            width, height = stream.codec_context.width, stream.codec_context.height
            if width <= 0 or height <= 0 or width * height > MAX_PIXELS or max(width, height) > 8192:
                raise SourceError("Native image dimensions exceed capacity")
            # Rotation would change ROI coordinates. Fail explicitly until a
            # source-coordinate transform is implemented and tested.
            if str(getattr(stream, "metadata", {}).get("rotate", "0")) not in ("0", "0.0"):
                raise SourceError("Nonzero video rotation needs an explicit source coordinate transform", "DECODE_ROTATION")
            stream.thread_type = "AUTO"
            stream.codec_context.thread_count = config["decodeThreads"]
            collector = OrderedSourceOCR(output, binding, episode, expected_sha, config, factory, check)
            slot, previous, decoded_end, failed = 0, -math.inf, start, True
            requested = round(max(0.0, start) + START_OFFSET, 6)
            try:
                for decoded, frame in enumerate(container.decode(stream), start=1):
                    check()
                    if decoded > MAX_DECODED_FRAMES or frame.time is None or frame.pts is None or frame.time_base is None:
                        raise SourceError("Decoded frame limit or timestamp missing", "DECODE_TIMESTAMPS")
                    actual = float(frame.time) - origin
                    frame_seconds = float(frame.duration * frame.time_base) if frame.duration else 0.0
                    if not frame_seconds and stream.average_rate:
                        frame_seconds = float(1 / stream.average_rate)
                    if (not math.isfinite(actual) or actual < -.1 or actual < previous or actual > duration + .1
                            or not math.isfinite(frame_seconds) or frame_seconds < 0):
                        raise SourceError("Decoded presentation timestamps invalid", "DECODE_TIMESTAMPS")
                    previous, decoded_end = actual, max(decoded_end, actual + frame_seconds)
                    if actual + EPSILON < requested or requested >= end:
                        continue
                    if actual - requested >= INTERVAL or slot >= MAX_SAMPLES:
                        raise SourceError("Dense sampling has a missing interval or exceeds capacity", "DECODE_SAMPLING")
                    collector.capacity()
                    if (frame.width, frame.height) != (width, height):
                        raise SourceError("Native video dimensions changed")
                    if (getattr(frame, "rotation", 0) not in (0, None)
                            or any("DISPLAYMATRIX" in str(getattr(item, "type", ""))
                                   for item in getattr(frame, "side_data", ()) )):
                        raise SourceError("Frame rotation matrix requires source coordinate transform", "DECODE_ROTATION")
                    rgb = frame.to_ndarray(format="rgb24")
                    if rgb.shape != (height, width, 3) or str(rgb.dtype) != "uint8":
                        raise SourceError("Native RGB representation invalid")
                    collector.submit(rgb, slot, requested, round(actual, 9), frame.pts,
                                     [frame.time_base.numerator, frame.time_base.denominator])
                    slot += 1
                    requested = round(max(0.0, start) + START_OFFSET + slot * INTERVAL, 6)
                if slot == 0 or decoded_end + .1 < end:
                    raise SourceError("Decoded video ends before declared stream end", "DECODE_EOF")
                if requested + .1 < end:
                    raise SourceError("Dense sampling omitted declared final interval", "DECODE_EOF")
                collector.close(False)
                failed = False
            finally:
                if failed:
                    collector.close(True)
            source_after = source_identity(video, expected_sha)
            if source_after != source:
                raise SourceError("Original input changed during recognition")
            result = {"profile": PROFILE, "recognitionStatus": "unverified-ocr", "binding": binding,
                      "source": source, "engineProfile": engine_profile, "settings": config,
                      "timeline": {"durationSeconds": duration, "containerOriginSeconds": origin,
                                   "streamStartSeconds": start, "streamEndSeconds": end,
                                   "decodedEndSeconds": decoded_end, "decodedFrames": decoded,
                                   "coordinateSpace": "unrotated-native-rgb", "width": width, "height": height},
                      "coverage": "sampled-source-observations-not-full-fact-verification",
                      "frames": collector.rows}
            result["sha256"] = digest(result)
            atomic_json(index, result)
            return result


def failure_record(error):
    """Fixed codes and exception types only: no paths, raw OCR or diagnostics."""
    code = (error.code if isinstance(error, SourceError) else "WORKER_TIMEOUT" if isinstance(error, TimeoutError)
            else "WORKER_CANCELLED" if isinstance(error, (InterruptedError, KeyboardInterrupt)) else "WORKER_RUNTIME")
    return {"status": "failed", "phaseCode": code, "exceptionType": type(error).__name__}


def append_journal(root, event):
    root = Path(root)
    if root.is_symlink():
        raise SourceError("Journal root symlink unsupported", "OUTPUT_PATH")
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    path = check_output_path(root, "worker-journal.jsonl")
    with open(path, "a", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        if handle.tell() > 128 * 1024:
            raise SourceError("Failure journal exceeds capacity", "JOURNAL_CAPACITY")
        handle.write(json.dumps({"atUnixNS": time.time_ns(), **event}, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def supervise(command, timeout, check=lambda: None, record=lambda event: None):
    """Hard boundary around one OCR process and all of its native threads.

    No worker subprocess is created by the dense decoder/recognizer. On any
    failure the isolated process group is killed and the direct child reaped;
    never report success while its group still exists.
    """
    if not isinstance(timeout, (float, int)) or not 0 < timeout <= MAX_TIMEOUT:
        raise SourceError("Worker timeout must be between0 and1800seconds")
    check()
    process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, start_new_session=True)
    deadline = time.monotonic() + timeout
    try:
        record({"role": "supervisor", "status": "started", "phaseCode": "WORKER_START", "workerPID": process.pid})
        while process.poll() is None:
            check()
            if time.monotonic() >= deadline:
                raise TimeoutError("Dense OCR worker exceeded timeout")
            time.sleep(.03)
        if process.returncode != 0:
            raise SourceError("Dense OCR worker failed; no completed index is certified", "WORKER_EXIT")
    except BaseException as error:
        record({"role": "supervisor", **failure_record(error), "workerPID": process.pid})
        raise
    finally:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=5)
        try:
            os.killpg(process.pid, 0)
        except ProcessLookupError:
            pass
        else:
            raise SourceError("OCR process group is not confirmed quiescent")
        record({"role": "supervisor", "status": "reaped", "phaseCode": "WORKER_REAPED",
                "workerPID": process.pid, "workerExitCode": process.returncode,
                "workerReaped": True, "processGroupAbsent": True})
    return {"workerPID": process.pid, "workerReaped": True, "processGroupAbsent": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--video", type=Path, required=True)
    parser.add_argument("--video-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--episode", type=int, required=True)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--cpu-threads", type=int, default=2)
    parser.add_argument("--decode-threads", type=int, default=2)
    parser.add_argument("--timeout", type=float, default=900)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    config = settings(args.workers, args.cpu_threads, args.decode_threads)
    if args.worker:
        append_journal(args.output, {"role": "worker", "status": "started", "phaseCode": "OCR_START"})
        try:
            extract(args.video, args.video_sha256, args.output, args.episode, config)
        except BaseException as error:
            append_journal(args.output, {"role": "worker", **failure_record(error), "workerExitCode": 1})
            raise SystemExit(1)
        append_journal(args.output, {"role": "worker", "status": "completed", "phaseCode": "OCR_COMPLETE", "workerExitCode": 0})
    else:
        cancelled = threading.Event()
        previous = signal.signal(signal.SIGTERM, lambda *_: cancelled.set())
        def check():
            if cancelled.is_set():
                raise InterruptedError("Dense OCR supervisor cancelled")
        try:
            receipt = supervise([sys.executable, str(Path(__file__).resolve()), *sys.argv[1:], "--worker"], args.timeout, check,
                                lambda event: append_journal(args.output, event))
        except BaseException as error:
            print(json.dumps(failure_record(error)))
            raise SystemExit(1)
        finally:
            signal.signal(signal.SIGTERM, previous)
        print(json.dumps(receipt))


if __name__ == "__main__":
    main()
