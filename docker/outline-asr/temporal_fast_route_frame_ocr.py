"""Temporal OCR routing for the isolated throughput experiment.

The regular fast route runs a detector on the subtitle crop for every sampled
frame.  In a short drama, a caption normally remains on screen for several
samples.  This candidate keeps the expensive detector result while a cheap
low-resolution text-presence signature is unchanged, then refreshes it as soon
as the subtitle/card pixels change or a bounded refresh interval is reached.

This module is deliberately separate from the production subtitle API.  A
temporal reuse is labelled as reused evidence in the result and never silently
turns an unresolved frame into a confirmed OCR result.  Periodic full-frame
probes remain mandatory for text outside the two bounded lanes.
"""

import math
import time

import cv2
import numpy as np

from fast_route_frame_ocr import FastRouteFrameOCR


TRIAL_VERSION = "temporal-fast-routes-trial-v1"


def _crop(pixels, box):
    return np.ascontiguousarray(pixels[box[1]:box[3], box[0]:box[2]])


class TemporalFastRouteFrameOCR:
    """Bounded OCR route with conservative temporal reuse.

    ``max_hold_slots`` limits how long a route can be reused without a model
    call.  The low-resolution signature is only a scheduling hint: every
    signature change triggers a real OCR call, while a cache miss also forces a
    call.  Consequently a transient subtitle cannot be copied from an empty
    cache, and periodic probes preserve evidence outside the subtitle lane.
    """

    def __init__(self, engine, *, probe_interval=20, card_interval=2,
                 subtitle_band=(0.54, 0.82), card_lane=(0.64, 0.10, 0.995, 0.42),
                 subtitle_refresh_slots=4, card_refresh_slots=2,
                 change_threshold=0.045, card_change_threshold=0.055):
        self._base = FastRouteFrameOCR(
            engine, probe_interval=probe_interval, card_interval=card_interval,
            subtitle_band=subtitle_band, card_lane=card_lane)
        if not 1 <= subtitle_refresh_slots <= 20 or not 1 <= card_refresh_slots <= 20:
            raise ValueError("invalid temporal refresh interval")
        if not 0.0 < change_threshold <= 1.0 or not 0.0 < card_change_threshold <= 1.0:
            raise ValueError("invalid temporal change threshold")
        self.probe_interval = probe_interval
        self.card_interval = card_interval
        self.subtitle_band = subtitle_band
        self.card_lane = card_lane
        self.subtitle_refresh_slots = subtitle_refresh_slots
        self.card_refresh_slots = card_refresh_slots
        self.change_threshold = change_threshold
        self.card_change_threshold = card_change_threshold
        self.last_slot = None
        self._cache = {}

    @staticmethod
    def _signature(crop):
        """Return a compact high-pass signature for scheduling only.

        A 96px-wide grayscale thumbnail and its local contrast mask avoid an
        OCR/model call.  Local contrast retains white, outlined, and coloured
        glyph strokes while reducing changes caused by broad illumination.
        """
        height, width = crop.shape[:2]
        target_width = 96
        target_height = max(16, round(target_width * height / max(1, width)))
        small = cv2.resize(crop, (target_width, target_height),
                           interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        blur = cv2.GaussianBlur(gray, (5, 5), 0)
        detail = cv2.absdiff(gray, blur)
        # Quantize to tolerate one-pixel motion and codec noise but retain
        # newly appearing/disappearing subtitle strokes.
        quantized = (detail // 16).astype(np.uint8)
        return quantized.tobytes(), quantized.shape

    @staticmethod
    def _changed(previous, current, threshold):
        if previous is None or previous[1] != current[1]:
            return True, 1.0
        old = np.frombuffer(previous[0], dtype=np.uint8)
        new = np.frombuffer(current[0], dtype=np.uint8)
        if old.size != new.size:
            return True, 1.0
        ratio = float(np.count_nonzero(old != new)) / max(1, old.size)
        return ratio >= threshold, ratio

    def _route_box(self, pixels, fractions):
        height, width = pixels.shape[:2]
        left, top, right, bottom = fractions
        return [max(0, math.floor(width * left)), max(0, math.floor(height * top)),
                min(width, math.ceil(width * right)), min(height, math.ceil(height * bottom))]

    @staticmethod
    def _copy_detections(cache, route):
        copied = []
        for item in cache or []:
            detection = dict(item)
            detection["route"] = route
            detection["status"] = "temporal-reuse"
            copied.append(detection)
        return copied

    @staticmethod
    def _overlap(left, right):
        intersection = max(0, min(left[2], right[2]) - max(left[0], right[0])) * max(
            0, min(left[3], right[3]) - max(left[1], right[1]))
        smaller = min((left[2] - left[0]) * (left[3] - left[1]),
                      (right[2] - right[0]) * (right[3] - right[1]))
        return intersection / smaller if smaller else 0.0

    def _merge_detections(self, result, detections):
        """Deduplicate the same OCR box returned by a probe and a crop.

        The delegated base parser can only deduplicate within one route call.
        Temporal routing invokes it separately for the full probe and bounded
        crops, so the merge is repeated here before a frame is emitted.
        """
        for detection in detections:
            duplicate = next((item for item in result["detections"]
                              if item["text"] == detection["text"]
                              and self._overlap(item["bboxXYXY"], detection["bboxXYXY"]) >= 0.65), None)
            if duplicate is None:
                result["detections"].append(detection)
            elif detection["confidence"] > duplicate["confidence"]:
                duplicate.update(detection)

    def _recognize_route(self, pixels, crop_box, route, result):
        # Delegate parsing, duplicate handling, and coordinate provenance to
        # the already-tested route implementation.  Its result is scoped to a
        # synthetic one-slot call, so we copy only the detections/uncertainty
        # fields and keep this recognizer's own metrics.
        started = time.perf_counter()
        single = {"detections": [], "uncertainties": [], "routes": [],
                  "metrics": {"detectorCalls": 0, "pixelsProcessed": 0, "routeSeconds": {}}}
        # ``_recognize`` is the existing parser and accepts an arbitrary crop
        # box.  It records coordinates against the full source frame.
        self._base._recognize(pixels, crop_box, route, single)
        self._merge_detections(result, single["detections"])
        result["uncertainties"].extend(single["uncertainties"])
        result["routes"].extend(single["routes"])
        result["metrics"]["detectorCalls"] += single["metrics"]["detectorCalls"]
        result["metrics"]["pixelsProcessed"] += single["metrics"]["pixelsProcessed"]
        result["metrics"]["routeSeconds"][route] = round(
            result["metrics"]["routeSeconds"].get(route, 0.0)
            + time.perf_counter() - started, 6)
        return single["detections"]

    def _maybe_route(self, pixels, slot, route, crop_box, refresh_slots,
                     threshold, result, force=False):
        crop = _crop(pixels, crop_box)
        signature = self._signature(crop)
        previous = self._cache.get(route)
        changed, ratio = self._changed(previous["signature"] if previous else None,
                                       signature, threshold)
        age = slot - previous["slot"] if previous else refresh_slots
        # An empty cache is not evidence that the next frame is empty.  Force
        # the following sample so a short-lived caption (for example a single
        # number or one-character insert) cannot be hidden by temporal reuse.
        short_cached_text = previous and any(
            len(str(item.get("text", "")).strip()) <= 3
            for item in previous["detections"])
        due = (force or previous is None or not previous["detections"]
               or bool(short_cached_text) or changed or age >= refresh_slots)
        result["metrics"]["temporalChecks"] += 1
        result["metrics"]["changeRatios"][route] = round(ratio, 6)
        if due:
            detections = self._recognize_route(pixels, crop_box, route, result)
            self._cache[route] = {"slot": slot, "signature": signature,
                                  "detections": detections}
            if changed and previous is not None:
                result["metrics"]["changeRefreshes"] += 1
            elif previous is not None:
                result["metrics"]["intervalRefreshes"] += 1
            return
        # A reused result remains explicitly provisional.  Low-confidence
        # evidence is copied into uncertainties so downstream validation can
        # request an original frame if needed.
        self._merge_detections(result, self._copy_detections(previous["detections"],
                                                             "temporal-reuse-" + route))
        result["routes"].append({"name": "temporal-reuse-" + route,
                                 "bboxXYXY": crop_box,
                                 "evidence": "cached-prior-frame"})
        result["metrics"]["temporalReuse"] += 1
        if not previous["detections"]:
            result["uncertainties"].append({"reason": "temporal-reuse-empty-cache",
                                            "bboxXYXY": crop_box})

    def recognize(self, pixels, slot):
        if (not isinstance(pixels, np.ndarray) or pixels.dtype != np.uint8
                or pixels.ndim != 3 or pixels.shape[2] != 3
                or min(pixels.shape[:2]) <= 0 or max(pixels.shape[:2]) > 8192):
            raise ValueError("expected bounded original uint8 BGR frame")
        if (not isinstance(slot, int) or isinstance(slot, bool) or slot < 0
                or self.last_slot is not None and slot <= self.last_slot):
            raise ValueError("frame slots must be strictly increasing")
        first = self.last_slot is None
        self.last_slot = slot
        height, width = pixels.shape[:2]
        result = {"detections": [], "uncertainties": [], "routes": [],
                  "coverageStatus": "temporal-reuse-needs-independent-evidence",
                  "metrics": {"detectorCalls": 0, "pixelsProcessed": 0,
                               "routeSeconds": {}, "temporalChecks": 0,
                               "temporalReuse": 0, "changeRefreshes": 0,
                               "intervalRefreshes": 0, "changeRatios": {}}}
        subtitle_box = self._route_box(pixels, (0, self.subtitle_band[0], 1,
                                                 self.subtitle_band[1]))
        card_box = self._route_box(pixels, self.card_lane)
        periodic_probe = first or slot % self.probe_interval == 0
        # Keep the full-frame probe schedule exactly bounded.  Region routes
        # still run on the first/probe frame when their cheap signatures say
        # they changed, preserving the high-quality subtitle/card paths.
        if periodic_probe:
            self._recognize_route(pixels, [0, 0, width, height],
                                  "full-frame-probe", result)
        self._maybe_route(pixels, slot, "subtitle-band", subtitle_box,
                          self.subtitle_refresh_slots, self.change_threshold,
                          result, force=first)
        if slot % self.card_interval == 0 or first:
            self._maybe_route(pixels, slot, "character-card-lane", card_box,
                              self.card_refresh_slots, self.card_change_threshold,
                              result, force=first)
        result["routeCount"] = len(result["routes"])
        return result
