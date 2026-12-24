"""Local Chinese OCR for complete video frames, isolated in a cancellable process."""

import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import json
import math
import os
import threading
from pathlib import Path

SAMPLE_INTERVAL = 0.5
SAMPLE_EPSILON = 0.00001
MAX_BYTES = 100 * 1024 * 1024
MAX_SECONDS = 600
MAX_SAMPLES = 1201
MAX_SEGMENTS = 10000
MAX_TEXT_CHARS = 200000
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_DECODED_FRAMES = 180000
RECOGNITION_VERSION = "spatial-consensus-v3"


def sample_slot(timestamp):
    """Use the same boundary tolerance for sampling and continuity, retaining actual PTS."""
    return math.floor((timestamp + SAMPLE_EPSILON) / SAMPLE_INTERVAL)


def _box_bounds(box):
    """Normalize a RapidOCR quadrilateral to [left, top, right, bottom]."""
    if not isinstance(box, (list, tuple)) or len(box) < 4:
        return None
    points = []
    for point in box:
        if not isinstance(point, (list, tuple)) or len(point) < 2:
            return None
        try:
            x, y = float(point[0]), float(point[1])
        except (TypeError, ValueError):
            return None
        if not math.isfinite(x) or not math.isfinite(y):
            return None
        points.append((x, y))
    left = min(point[0] for point in points)
    top = min(point[1] for point in points)
    right = max(point[0] for point in points)
    bottom = max(point[1] for point in points)
    if right <= left or bottom <= top:
        return None
    return [left, top, right, bottom]


def _bounds_overlap(left, right):
    """Return intersection over the smaller box area for OCR jitter."""
    ix = max(0.0, min(left[2], right[2]) - max(left[0], right[0]))
    iy = max(0.0, min(left[3], right[3]) - max(left[1], right[1]))
    intersection = ix * iy
    left_area = max(0.0, left[2] - left[0]) * max(0.0, left[3] - left[1])
    right_area = max(0.0, right[2] - right[0]) * max(0.0, right[3] - right[1])
    smaller = min(left_area, right_area)
    return smaller > 0 and intersection / smaller >= 0.30


class SubtitleError(ValueError):
    """The source cannot yield a complete, bounded subtitle transcript."""


def ocr_cpu_threads():
    """Bound native inference threads per independently owned OCR engine."""
    try:
        threads = int(os.environ.get("OCR_CPU_THREADS", "6"))
    except ValueError as exc:
        raise SubtitleError("OCR_CPU_THREADS must be an integer between 1 and 8") from exc
    if not 1 <= threads <= 8:
        raise SubtitleError("OCR_CPU_THREADS must be an integer between 1 and 8")
    return threads


def ocr_frame_workers():
    """Independent frame workers; keep the default unchanged until benchmarked."""
    try:
        workers = int(os.environ.get("OCR_FRAME_WORKERS", "1"))
    except ValueError as exc:
        raise SubtitleError("OCR_FRAME_WORKERS must be an integer between 1 and 6") from exc
    if not 1 <= workers <= 6:
        raise SubtitleError("OCR_FRAME_WORKERS must be an integer between 1 and 6")
    return workers


def recognize_frame(engine, pixels):
    """Recognize every full-frame detection with the original normalization."""
    recognized, _ = engine(pixels)
    detections = []
    for item in recognized or []:
        if not isinstance(item, (list, tuple)) or len(item) < 3:
            continue
        bounds = _box_bounds(item[0])
        text = str(item[1]).strip() if item[1] is not None else ""
        try:
            confidence = float(item[2])
        except (TypeError, ValueError):
            continue
        if not text or bounds is None or not math.isfinite(confidence) or not 0 <= confidence <= 1:
            continue
        image_width, image_height = pixels.shape[1], pixels.shape[0]
        bounds = [round(bounds[0] / image_width, 6), round(bounds[1] / image_height, 6),
                  round(bounds[2] / image_width, 6), round(bounds[3] / image_height, 6)]
        detections.append({"text": text, "confidence": confidence, "bounds": bounds})
    return detections


class OrderedFrameOCR:
    """Bound pixels in flight and merge OCR results in original sample order.

    Each thread constructs and owns its RapidOCR engine. Native calls never
    share a model session. The entire pool belongs to the existing cancellable
    child process, so terminating that process also terminates all its workers.
    """

    def __init__(self, engine_factory, collector, workers):
        if not 1 <= workers <= 4:
            raise SubtitleError("OCR frame workers must be between 1 and 6")
        self.engine_factory = engine_factory
        self.collector = collector
        self.workers = workers
        self.max_pending = workers * 2
        self.pending = deque()
        self.local = threading.local()
        self.executor = None

    def __enter__(self):
        if self.workers == 1:
            self.local.engine = self.engine_factory()
        else:
            self.executor = ThreadPoolExecutor(max_workers=self.workers,
                                               thread_name_prefix="subtitle-frame")
        return self

    def _recognize(self, pixels):
        if not hasattr(self.local, "engine"):
            self.local.engine = self.engine_factory()
        return recognize_frame(self.local.engine, pixels)

    def reserve(self):
        # Called before converting the next sampled frame to a pixel array.
        # At most max_pending arrays are queued or executing, never a full video.
        if len(self.pending) >= self.max_pending:
            self._collect_first()

    def submit(self, timestamp, pixels, slot):
        self.reserve()
        if self.executor is None:
            self.collector.add(timestamp, self._recognize(pixels), slot)
        else:
            self.pending.append((timestamp, slot, self.executor.submit(self._recognize, pixels)))

    def _collect_first(self):
        timestamp, slot, future = self.pending.popleft()
        self.collector.add(timestamp, future.result(), slot)

    def __exit__(self, exc_type, exc, traceback):
        failed = exc_type is not None
        try:
            if not failed:
                while self.pending:
                    self._collect_first()
        except BaseException:
            failed = True
            raise
        finally:
            if failed:
                for _, _, future in self.pending:
                    future.cancel()
            if self.executor is not None:
                self.executor.shutdown(wait=True, cancel_futures=failed)
            self.pending.clear()


class SegmentCollector:
    """Merge an exact line only while it remains in the same screen region."""

    def __init__(self, duration):
        self.duration = duration
        self.segments = []
        self.active = []
        self.characters = 0
        self.last_timestamp = None
        self.last_slot = None

    def add(self, timestamp, detections, slot):
        if not isinstance(slot, int) or isinstance(slot, bool) or slot < 0 or (
                self.last_slot is not None and slot <= self.last_slot):
            raise SubtitleError("OCR sample slots must be nonnegative and strictly increasing")
        if self.last_slot is not None and slot != self.last_slot + 1:
            self.active = []
        self.last_timestamp = timestamp
        self.last_slot = slot
        current = []
        # RapidOCR can return duplicate overlapping boxes for one line. Keep
        # only the clearest box from this frame; distinct screen regions stay
        # separate even when their text is identical (e.g. title card/watermark).
        unique = []
        for detection in detections:
            if any(item["text"] == detection["text"]
                   and _bounds_overlap(item["bounds"], detection["bounds"])
                   for item in unique):
                for item in unique:
                    if (item["text"] == detection["text"]
                            and _bounds_overlap(item["bounds"], detection["bounds"])
                            and detection["confidence"] > item["confidence"]):
                        item.update(detection)
                continue
            unique.append(detection)
        for detection in unique:
            text = detection["text"].strip()
            bounds = detection["bounds"]
            confidence = detection["confidence"]
            if len(text) > 20000:
                raise SubtitleError("A subtitle line exceeds the text limit")
            segment = next((item for item in self.active
                            if item["text"] == text and _bounds_overlap(item["bounds"], bounds)), None)
            if segment is None:
                self.characters += len(text)
                if len(self.segments) >= MAX_SEGMENTS or self.characters > MAX_TEXT_CHARS:
                    raise SubtitleError("Subtitle result exceeds its size limit")
                end = round(min(timestamp + SAMPLE_INTERVAL, self.duration), 3)
                if end <= round(timestamp, 3):
                    continue
                segment = {"start": round(timestamp, 3), "end": end, "text": text,
                           "confidence": confidence, "sampleCount": 0,
                           "representativeTimestampSeconds": round(timestamp, 3), "bounds": bounds}
                self.segments.append(segment)
            end = round(min(timestamp + SAMPLE_INTERVAL, self.duration), 3)
            if end <= segment["start"]:
                continue
            segment["end"] = end
            segment["sampleCount"] += 1
            if confidence >= segment["confidence"]:
                segment["confidence"] = confidence
                segment["representativeTimestampSeconds"] = round(timestamp, 3)
                segment["bounds"] = bounds
            current.append(segment)
        self.active = current


def extract_subtitles(path: Path, max_side=1280):
    # Imports stay inside the child; serving ASR does not load a second model.
    import av
    import cv2
    from rapidocr_onnxruntime import RapidOCR
    from exact_detector_preprocess import use_exact_detector_preprocess

    if not path.is_file() or not 0 < path.stat().st_size <= MAX_BYTES:
        raise SubtitleError("Video must be between 1 byte and 100 MB")
    if max_side not in (960, 1280):
        raise SubtitleError("Unsupported OCR image size")
    # OpenCV's own thread pool competes with ONNX inference. Six ONNX threads
    # and serial image preprocessing were fastest on the deployed CPU, while
    # retaining identical full-frame detections and the 0.5-second coverage.
    cv2.setNumThreads(1)
    native_threads, frame_workers = ocr_cpu_threads(), ocr_frame_workers()

    def engine_factory():
        engine = RapidOCR(intra_op_num_threads=native_threads, inter_op_num_threads=1,
                          det_limit_side_len=max_side, det_limit_type="max")
        return use_exact_detector_preprocess(engine)
    with av.open(str(path), options={"protocol_whitelist": "file",
                                    "format_whitelist": "mov,matroska,webm,avi,mpeg,mpegts"}) as container:
        if not container.streams.video:
            raise SubtitleError("Video has no video stream")
        stream = container.streams.video[0]
        if container.duration is None:
            raise SubtitleError("Video duration is unavailable")
        duration = float(container.duration / av.time_base)
        if not math.isfinite(duration) or not 0 < duration <= MAX_SECONDS + 0.1:
            raise SubtitleError("Video duration must be between 0 and 600 seconds")
        # ASR and frame extraction use the container's origin. A delayed video
        # stream must retain its offset instead of moving its first frame to 0.
        origin = float((container.start_time or 0) / av.time_base)
        if not math.isfinite(origin):
            raise SubtitleError("Video start timestamp is invalid")
        expected_end = None
        if stream.duration is not None:
            if stream.time_base is None or stream.start_time is None:
                raise SubtitleError("Video stream timeline is unavailable")
            expected_end = float((stream.start_time + stream.duration) * stream.time_base) - origin
            if not math.isfinite(expected_end) or not 0 < expected_end <= duration + 0.1:
                raise SubtitleError("Video stream duration is invalid")
        width, height = stream.codec_context.width, stream.codec_context.height
        if width <= 0 or height <= 0 or max(width, height) > 8192 or width * height > 16777216:
            raise SubtitleError("Video dimensions exceed the decoding limit")
        # Frame threading also parallelizes single-slice H.264 sources. PyAV
        # yields presentation order and flushes delayed frames at EOF; retain
        # the original PTS sampling and the decoded-end completeness check.
        stream.thread_type = "AUTO"
        stream.codec_context.thread_count = 8
        collector = SegmentCollector(duration)
        next_slot, samples, previous, decoded_end = 0, 0, -1.0, 0.0
        with OrderedFrameOCR(engine_factory, collector, frame_workers) as ocr:
            for decoded, frame in enumerate(container.decode(stream), start=1):
                if decoded > MAX_DECODED_FRAMES:
                    raise SubtitleError("Video exceeds the frame decoding limit")
                if frame.time is None:
                    raise SubtitleError("Video frame is missing a timestamp")
                timestamp = float(frame.time) - origin
                if (not math.isfinite(timestamp) or timestamp < -0.1 or timestamp < previous
                        or timestamp > duration + 0.1):
                    raise SubtitleError("Video frame timestamps are invalid")
                previous = timestamp
                frame_seconds = float(frame.duration * frame.time_base) if frame.duration else 0.0
                if frame_seconds == 0.0 and stream.average_rate:
                    frame_seconds = float(1 / stream.average_rate)
                if not math.isfinite(frame_seconds) or frame_seconds < 0:
                    raise SubtitleError("Video frame duration is invalid")
                decoded_end = max(decoded_end, timestamp + frame_seconds)
                slot = sample_slot(timestamp)
                if slot < next_slot:
                    continue
                if samples >= MAX_SAMPLES:
                    raise SubtitleError("Video exceeds the OCR sample limit")
                ocr.reserve()
                scale = min(1.0, max_side / max(frame.width, frame.height))
                pixels = frame.reformat(width=max(1, round(frame.width * scale)),
                                        height=max(1, round(frame.height * scale)), format="bgr24").to_ndarray()
                ocr.submit(max(0.0, min(timestamp, duration)), pixels, slot)
                samples += 1
                next_slot = slot + 1
        if samples == 0:
            raise SubtitleError("Video contains no decodable frames")
        # Check the declared video end, not the container end: audio may
        # legitimately continue after the last video frame.
        if expected_end is not None and decoded_end + 0.1 < expected_end:
            raise SubtitleError("Decoded video ends before its declared stream duration")
        result = {"recognitionVersion": RECOGNITION_VERSION,
                  "segments": collector.segments, "sampleIntervalSeconds": SAMPLE_INTERVAL}
        encoded = json.dumps(result, ensure_ascii=False).encode("utf-8")
        if len(encoded) > MAX_RESPONSE_BYTES:
            raise SubtitleError("Subtitle result exceeds the response limit")
        return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--video", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--max-side", type=int, default=1280, choices=(960, 1280))
    arguments = parser.parse_args()
    result = extract_subtitles(arguments.video, arguments.max_side)
    temporary = arguments.output.with_suffix(".tmp")
    temporary.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, arguments.output)


if __name__ == "__main__":
    main()
