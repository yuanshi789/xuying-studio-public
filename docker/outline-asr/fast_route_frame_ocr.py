"""Fast experimental OCR routing for vertical short-drama frames.

The route deliberately spends the expensive detector only on stable, bounded
screen regions.  Dialogue is sampled from the lower subtitle band on every
slot; the right hand character-card lane is sampled independently; a full
frame probe remains in the schedule for titles, scene signs and unexpected
overlay text.  This is a candidate experiment and is not imported by the
production subtitle API.
"""

import hashlib
import math
import time

import cv2
import numpy as np


TRIAL_VERSION = "fast-routes-trial-v1"


def _crop(pixels, box):
    return np.ascontiguousarray(pixels[box[1]:box[3], box[0]:box[2]])


def _box_from_points(points, offset, width, height):
    values = np.asarray(points, dtype=float)
    if values.shape != (4, 2) or not np.isfinite(values).all():
        return None
    left = max(0.0, min(width, float(values[:, 0].min()) + offset[0]))
    top = max(0.0, min(height, float(values[:, 1].min()) + offset[1]))
    right = max(0.0, min(width, float(values[:, 0].max()) + offset[0]))
    bottom = max(0.0, min(height, float(values[:, 1].max()) + offset[1]))
    if right <= left or bottom <= top:
        return None
    return [round(left, 2), round(top, 2), round(right, 2), round(bottom, 2)]


class FastRouteFrameOCR:
    """Run bounded OCR routes while retaining explicit route provenance."""

    def __init__(self, engine, *, probe_interval=20, card_interval=1,
                 subtitle_band=(0.54, 0.82), card_lane=(0.64, 0.10, 0.995, 0.42)):
        if not 1 <= probe_interval <= 120 or not 1 <= card_interval <= 20:
            raise ValueError("invalid OCR route intervals")
        if len(subtitle_band) != 2 or not 0 <= subtitle_band[0] < subtitle_band[1] <= 1:
            raise ValueError("invalid subtitle band")
        if len(card_lane) != 4 or not (0 <= card_lane[0] < card_lane[2] <= 1
                                       and 0 <= card_lane[1] < card_lane[3] <= 1):
            raise ValueError("invalid card lane")
        self.engine = engine
        self.probe_interval = probe_interval
        self.card_interval = card_interval
        self.subtitle_band = subtitle_band
        self.card_lane = card_lane
        self.last_slot = None

    def _route_box(self, pixels, fractions):
        height, width = pixels.shape[:2]
        left, top, right, bottom = fractions
        return [max(0, math.floor(width * left)), max(0, math.floor(height * top)),
                min(width, math.ceil(width * right)), min(height, math.ceil(height * bottom))]

    def _recognize(self, pixels, crop_box, route, result):
        height, width = pixels.shape[:2]
        crop = _crop(pixels, crop_box)
        started = time.perf_counter()
        rows, _ = self.engine(crop)
        result["metrics"]["detectorCalls"] += 1
        result["metrics"]["pixelsProcessed"] += int(crop.shape[0] * crop.shape[1])
        result["metrics"]["routeSeconds"][route] = round(
            result["metrics"]["routeSeconds"].get(route, 0.0) + time.perf_counter() - started, 6)
        result["routes"].append({"name": route, "bboxXYXY": crop_box})
        for row in rows or []:
            if not isinstance(row, (list, tuple)) or len(row) < 3:
                result["uncertainties"].append({"reason": "invalid-detector-row", "bboxXYXY": crop_box})
                continue
            bounds = _box_from_points(row[0], (crop_box[0], crop_box[1]), width, height)
            text = str(row[1]).strip() if row[1] is not None else ""
            try:
                confidence = float(row[2])
            except (TypeError, ValueError):
                confidence = float("nan")
            if bounds is None or not text or not math.isfinite(confidence) or not 0 <= confidence <= 1:
                result["uncertainties"].append({"reason": "unreadable-detector-row", "bboxXYXY": crop_box})
                continue
            detection = {"text": text, "confidence": confidence, "bboxXYXY": bounds,
                         "route": route, "status": "unverified-ocr"}
            # Keep duplicate strings from overlapping routes only once while
            # retaining the strongest evidence and its route.
            duplicate = next((item for item in result["detections"]
                              if item["text"] == text and self._overlap(item["bboxXYXY"], bounds) >= 0.65), None)
            if duplicate is None:
                result["detections"].append(detection)
            elif confidence > duplicate["confidence"]:
                duplicate.update(detection)
            if confidence < 0.70:
                result["uncertainties"].append({"reason": "low-recognition-confidence",
                                                "bboxXYXY": bounds, "text": text})

    @staticmethod
    def _overlap(left, right):
        intersection = max(0, min(left[2], right[2]) - max(left[0], right[0])) * max(
            0, min(left[3], right[3]) - max(left[1], right[1]))
        smaller = min((left[2] - left[0]) * (left[3] - left[1]),
                      (right[2] - right[0]) * (right[3] - right[1]))
        return intersection / smaller if smaller else 0.0

    def recognize(self, pixels, slot):
        if (not isinstance(pixels, np.ndarray) or pixels.dtype != np.uint8
                or pixels.ndim != 3 or pixels.shape[2] != 3
                or min(pixels.shape[:2]) <= 0 or max(pixels.shape[:2]) > 8192):
            raise ValueError("expected bounded original uint8 BGR frame")
        if not isinstance(slot, int) or isinstance(slot, bool) or slot < 0:
            raise ValueError("slot must be a nonnegative integer")
        if self.last_slot is not None and slot <= self.last_slot:
            raise ValueError("frame slots must be strictly increasing")
        self.last_slot = slot
        height, width = pixels.shape[:2]
        result = {"detections": [], "uncertainties": [], "routes": [],
                  "coverageStatus": "bounded-routes-needs-full-video-validation",
                  "metrics": {"detectorCalls": 0, "pixelsProcessed": 0, "routeSeconds": {}}}
        # The dialogue band is intentionally wide enough to cover subtitle
        # motion and two-line captions in the frozen vertical source.
        self._recognize(pixels, self._route_box(pixels, (0, self.subtitle_band[0], 1,
                                                         self.subtitle_band[1])),
                        "subtitle-band", result)
        if slot % self.card_interval == 0:
            self._recognize(pixels, self._route_box(pixels, self.card_lane), "character-card-lane", result)
        if self.last_slot == 0 or slot % self.probe_interval == 0:
            self._recognize(pixels, [0, 0, width, height], "full-frame-probe", result)
        result["routeCount"] = len(result["routes"])
        return result
