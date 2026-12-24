"""Explicit experimental OCR routes; never used by the production /subtitles API.

Horizontal candidates use the existing FP32 line recognizer. Complex regions
use the existing detector on original pixels. Coverage gaps remain explicit;
neither an empty candidate set nor a periodic full-frame probe proves that all
video text has been read. The caller must resolve gaps using original evidence.
"""

import math
import time

import numpy as np

TRIAL_VERSION = "adaptive-regions-trial-v1"


def _box(value, width, height):
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise ValueError("Expected XYXY region bounds")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in value):
        raise ValueError("Region bounds must be finite numbers")
    left, top, right, bottom = value
    if not 0 <= left < right <= width or not 0 <= top < bottom <= height:
        raise ValueError("Region bounds must lie inside the original frame")
    return [math.floor(left), math.floor(top), math.ceil(right), math.ceil(bottom)]


def _overlap(a, b):
    width = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    height = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    return width * height / min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))


def _padded(box, width, height):
    # Original colour pixels, not the binary localization mask. Padding is
    # relative to the line height so the crop is not tied to one resolution.
    margin = max(2, round((box[3] - box[1]) * 0.12))
    return [max(0, box[0] - margin), max(0, box[1] - margin),
            min(width, box[2] + margin), min(height, box[3] + margin)]


def _crop(pixels, box):
    return np.ascontiguousarray(pixels[box[1]:box[3], box[0]:box[2]])


class AdaptiveFrameOCR:
    """Bound one frame's work and preserve unresolved evidence requests.

    All inference belongs to the caller's cancellable child process. No retry,
    temporal text copying, approximate text deduplication, or model substitution
    is performed. This candidate intentionally uses a distinct output protocol.
    """

    def __init__(self, engine, locator, *, probe_interval=20, max_lines=24,
                 max_complex_regions=4, line_batch_size=6):
        if not 1 <= probe_interval <= 120 or not 1 <= max_lines <= 24:
            raise ValueError("Invalid adaptive OCR bounds")
        if not 1 <= max_complex_regions <= 8 or not 1 <= line_batch_size <= 6:
            raise ValueError("Invalid adaptive OCR batch bounds")
        self.engine, self.locator = engine, locator
        self.probe_interval = probe_interval
        self.max_lines, self.max_complex_regions = max_lines, max_complex_regions
        self.line_batch_size = line_batch_size
        self.last_slot = None

    def recognize(self, pixels, slot):
        if (not isinstance(pixels, np.ndarray) or pixels.dtype != np.uint8
                or pixels.ndim != 3 or pixels.shape[2] != 3
                or min(pixels.shape[:2]) <= 0 or max(pixels.shape[:2]) > 8192):
            raise ValueError("Expected a bounded original uint8 BGR frame")
        if (not isinstance(slot, int) or isinstance(slot, bool) or slot < 0
                or self.last_slot is not None and slot <= self.last_slot):
            raise ValueError("Frame slots must be strictly increasing")
        first = self.last_slot is None
        self.last_slot = slot
        height, width = pixels.shape[:2]
        result = {"detections": [], "uncertainties": [], "routes": [],
                  "coverageStatus": "candidate-needs-independent-evidence",
                  "metrics": {"fullFrameCalls": 0, "regionalDetectorCalls": 0,
                              "lineRecognitionCalls": 0, "lineCrops": 0}}
        started = time.perf_counter()
        plan = self.locator(pixels)
        result["localizationSeconds"] = time.perf_counter() - started
        result["plan"] = plan
        if not isinstance(plan, dict) or not isinstance(plan.get("regions"), list):
            raise ValueError("Invalid localization plan")
        complex_regions = plan.get("requiresFullDetection")
        if not isinstance(complex_regions, list):
            raise ValueError("Localization plan must preserve explicit complex regions")

        if first or slot % self.probe_interval == 0:
            self._detect(pixels, [0, 0, width, height], "full-frame-probe", result)
            result["metrics"]["fullFrameCalls"] += 1
            result["routes"].append("full-frame-probe")
            return result

        eligible = []
        for region in plan["regions"]:
            bounds = _box(region.get("bounds"), width, height)
            if region.get("eligibleForLineRecognition") is True:
                eligible.append((bounds, _padded(bounds, width, height)))
            elif not any(_overlap(bounds, _box(item.get("bounds"), width, height)) >= 0.8
                         for item in complex_regions):
                complex_regions = [*complex_regions, {"bounds": bounds, "reasons": ["line-not-localized"]}]

        if len(eligible) > self.max_lines:
            result["uncertainties"].append({"reason": "line-budget-exceeded",
                "bboxXYXY": [0, 0, width, height]})
        selected = eligible[:self.max_lines]
        for offset in range(0, len(selected), self.line_batch_size):
            group = selected[offset:offset + self.line_batch_size]
            rows, elapsed = self.engine.text_rec([_crop(pixels, crop_box) for _, crop_box in group])
            if not isinstance(rows, list) or len(rows) != len(group):
                raise ValueError("Line recognizer result count does not match its inputs")
            result["metrics"]["lineRecognitionCalls"] += 1
            result["metrics"]["lineCrops"] += len(group)
            for (bounds, _), row in zip(group, rows):
                self._add(row, bounds, "line-recognizer", result)
        if selected:
            result["routes"].append("line-recognizer")

        # Merge overlapping complex proposals before paying for detector work.
        # This is spatial bookkeeping only; it never merges recognized strings.
        merged = []
        for region in complex_regions:
            bounds = _box(region.get("bounds"), width, height)
            joined = [bounds]
            retained = []
            for previous in merged:
                if _overlap(previous, bounds) > 0:
                    joined.append(previous)
                else:
                    retained.append(previous)
            retained.append([min(b[0] for b in joined), min(b[1] for b in joined),
                             max(b[2] for b in joined), max(b[3] for b in joined)])
            merged = retained

        for index, bounds in enumerate(merged):
            # A global uncertainty is an evidence request, not permission to
            # quietly switch every frame back to the expensive full-frame path.
            area = (bounds[2] - bounds[0]) * (bounds[3] - bounds[1])
            if index >= self.max_complex_regions or area > width * height * 0.45:
                result["uncertainties"].append({"reason": "requires-full-frame-evidence",
                                                "bboxXYXY": bounds})
                continue
            self._detect(pixels, _padded(bounds, width, height), "regional-detector", result)
            result["metrics"]["regionalDetectorCalls"] += 1
        if result["metrics"]["regionalDetectorCalls"]:
            result["routes"].append("regional-detector")
        if not plan["regions"] and not complex_regions:
            result["uncertainties"].append({"reason": "no-candidate-does-not-confirm-no-text",
                                            "bboxXYXY": [0, 0, width, height]})
        if plan.get("truncated"):
            result["uncertainties"].append({"reason": "localization-budget-exceeded",
                                            "bboxXYXY": [0, 0, width, height]})
        return result

    def _add(self, row, bounds, route, result):
        if not isinstance(row, (list, tuple)) or len(row) < 2:
            raise ValueError("Invalid text recognition result")
        text, confidence = row[:2]
        if not isinstance(text, str) or not isinstance(confidence, (int, float, np.floating)):
            raise ValueError("Invalid text recognition types")
        if not math.isfinite(confidence) or not 0 <= confidence <= 1:
            raise ValueError("Invalid text recognition confidence")
        if not text.strip():
            result["uncertainties"].append({"reason": "candidate-not-readable", "bboxXYXY": bounds})
            return
        detection = {"text": text.strip(), "confidence": float(confidence),
                     "bboxXYXY": bounds, "route": route, "status": "unverified-ocr"}
        if not any(item["text"] == detection["text"] and _overlap(item["bboxXYXY"], bounds) >= 0.8
                   for item in result["detections"]):
            result["detections"].append(detection)
        if confidence < 0.7:
            result["uncertainties"].append({"reason": "low-recognition-confidence", "bboxXYXY": bounds,
                                            "text": text.strip()})

    def _detect(self, pixels, crop_box, route, result):
        raw, _ = self.engine(_crop(pixels, crop_box))
        if raw is None:
            result["uncertainties"].append({"reason": "detector-returned-no-text", "bboxXYXY": crop_box})
            return
        if not isinstance(raw, list):
            raise ValueError("Invalid detector result")
        height, width = pixels.shape[:2]
        for row in raw:
            if not isinstance(row, (list, tuple)) or len(row) < 3:
                raise ValueError("Invalid detector row")
            points = np.asarray(row[0], dtype=float)
            if points.shape != (4, 2) or not np.isfinite(points).all():
                raise ValueError("Invalid detector quadrilateral")
            bounds = [float(points[:, 0].min()) + crop_box[0], float(points[:, 1].min()) + crop_box[1],
                      float(points[:, 0].max()) + crop_box[0], float(points[:, 1].max()) + crop_box[1]]
            self._add(row[1:3], _box(bounds, width, height), route, result)
