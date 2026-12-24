"""Low-resolution horizontal text-band proposals for the OCR trial.

The v3 locator classifies individual connected components before it knows
whether they belong to a line.  On drama frames, ornaments and textured
backgrounds therefore consume the region budget and turn the whole frame into
an expensive unresolved request.  This candidate first finds horizontal ink
bands on a small image, then maps only those bands back to source pixels.

This module is an experiment.  It does not recognise text and an empty result
never proves that a frame contains no text.  It intentionally keeps any
coverage gap explicit without adding an implicit full-frame inference request.
"""

from dataclasses import dataclass
import math

import cv2
import numpy as np


TRIAL_VERSION = "adaptive-regions-trial-v4"
MAX_PIXELS = 16_777_216
MAX_REGIONS = 8
MAX_BAND_HEIGHT_RATIO = 0.10
MAX_LOCALIZATION_SIDE = 640


@dataclass(frozen=True)
class _Band:
    left: int
    top: int
    right: int
    bottom: int
    ink: int
    density: float
    aspect: float
    support: float
    mask_sources: tuple

    @property
    def width(self):
        return self.right - self.left

    @property
    def height(self):
        return self.bottom - self.top


def _validate(pixels):
    if (not isinstance(pixels, np.ndarray) or pixels.dtype != np.uint8
            or pixels.ndim != 3 or pixels.shape[2] != 3
            or not pixels.shape[0] or not pixels.shape[1]):
        raise ValueError("Expected a nonempty uint8 HxWx3 BGR frame")
    height, width = pixels.shape[:2]
    if height * width > MAX_PIXELS:
        raise ValueError("Frame exceeds the candidate pixel budget")
    return width, height


def _resize(pixels):
    height, width = pixels.shape[:2]
    scale = min(1.0, MAX_LOCALIZATION_SIDE / max(width, height))
    if scale == 1.0:
        return pixels, scale
    resized = cv2.resize(pixels, (max(1, round(width * scale)),
                                  max(1, round(height * scale))),
                         interpolation=cv2.INTER_AREA)
    return resized, scale


def _masks(small):
    """Build cheap bright/colour masks without a detector or model call."""
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    saturation, value = hsv[:, :, 1], hsv[:, :, 2]
    short_side = min(small.shape[:2])
    radius = max(3, min(15, round(short_side * 0.018)))
    if radius % 2 == 0:
        radius += 1
    local_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE,
                                              (radius, radius))
    # Top-hat/black-hat remove slow illumination changes and retain text
    # strokes.  Both polarities matter for outlined and shadowed subtitles.
    top_hat = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, local_kernel)
    black_hat = cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, local_kernel)
    local_contrast = cv2.max(top_hat, black_hat)
    bright = (((value >= 145) & (saturation <= 125) & (local_contrast >= 10))
              | (top_hat >= 20))
    coloured = ((saturation >= 70) & (value >= 85) & (local_contrast >= 14))
    # A conservative morphological clean-up removes isolated texture without
    # erasing small Chinese glyphs at the 640px localization scale.
    clean_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 2))
    bright = cv2.morphologyEx(bright.astype(np.uint8), cv2.MORPH_OPEN,
                              clean_kernel).astype(bool)
    coloured = cv2.morphologyEx(coloured.astype(np.uint8), cv2.MORPH_OPEN,
                                clean_kernel).astype(bool)
    return (("bright_neutral", bright), ("coloured", coloured))


def _row_bands(small, masks):
    """Return horizontal connected bands from low-resolution masks."""
    sh, sw = small.shape[:2]
    merged_mask = np.logical_or.reduce([mask for _, mask in masks])
    # Horizontal closing joins glyphs in one subtitle while a narrow vertical
    # kernel prevents a tall sign or a character face from becoming a line.
    close_width = max(5, min(31, round(sw * 0.018)))
    if close_width % 2 == 0:
        close_width += 1
    horizontal = cv2.getStructuringElement(cv2.MORPH_RECT, (close_width, 3))
    merged_mask = cv2.morphologyEx(merged_mask.astype(np.uint8), cv2.MORPH_CLOSE,
                                   horizontal)
    # Connected components give x bounds; row projection prevents a stack of
    # vertical glyphs from being treated as one horizontal line.
    count_by_row = np.count_nonzero(merged_mask, axis=1)
    row_threshold = max(2, round(sw * 0.004))
    active = count_by_row >= row_threshold
    # One-pixel gaps occur in anti-aliased Chinese strokes. Bridge only tiny
    # gaps so separate lines remain separate.
    active_u8 = active.astype(np.uint8)[None, :]
    bridge = cv2.morphologyEx(active_u8, cv2.MORPH_CLOSE,
                              np.ones((1, 5), dtype=np.uint8))[0].astype(bool)
    spans = []
    start = None
    for index, value in enumerate(bridge):
        if value and start is None:
            start = index
        elif not value and start is not None:
            spans.append((start, index))
            start = None
    if start is not None:
        spans.append((start, sh))

    result = []
    max_height = max(3, round(sh * MAX_BAND_HEIGHT_RATIO))
    for top, bottom in spans:
        # Split broad projections at low-density valleys. This protects the
        # subtitle row when a bright face or a vertical sign touches it.
        if bottom - top > max_height:
            chunks = []
            sub = count_by_row[top:bottom]
            valley = max(1, round((bottom - top) * 0.08))
            cuts = [top]
            for y in range(valley, len(sub) - valley):
                window = sub[max(0, y - valley):min(len(sub), y + valley + 1)]
                if sub[y] <= max(1, round(float(np.max(sub)) * 0.15)) and sub[y] == int(np.min(window)):
                    cuts.append(top + y)
            cuts.append(bottom)
            chunks = [(a, b) for a, b in zip(cuts, cuts[1:]) if b - a >= 3]
        else:
            chunks = [(top, bottom)]
        for chunk_top, chunk_bottom in chunks:
            # A projection taller than one subtitle line is usually scenery,
            # a face, or a decorative vertical sign. The periodic full-frame
            # probe owns such evidence; do not send it to line recognition.
            if chunk_bottom - chunk_top > max_height:
                continue
            roi = merged_mask[chunk_top:chunk_bottom]
            x_counts = np.count_nonzero(roi, axis=0)
            x_active = x_counts >= max(1, round((chunk_bottom - chunk_top) * 0.14))
            x_active_u8 = x_active.astype(np.uint8)[None, :]
            x_active = cv2.morphologyEx(
                x_active_u8, cv2.MORPH_CLOSE,
                np.ones((1, max(3, round(sw * 0.01))), dtype=np.uint8))[0].astype(bool)
            xs = np.flatnonzero(x_active)
            if xs.size == 0:
                continue
            left, right = int(xs[0]), int(xs[-1] + 1)
            width = right - left
            height = chunk_bottom - chunk_top
            if width < max(8, round(sw * 0.025)) or height < 3:
                continue
            area = max(1, width * height)
            ink = int(np.count_nonzero(roi[:, left:right]))
            density = ink / area
            support = float(np.count_nonzero(np.count_nonzero(roi[:, left:right], axis=1))) / height
            aspect = width / height
            sources = tuple(name for name, mask in masks
                            if np.count_nonzero(mask[chunk_top:chunk_bottom, left:right]) >= 2)
            result.append(_Band(left, chunk_top, right, chunk_bottom, ink,
                                density, aspect, support, sources))
    return result, merged_mask


def _merge_bands(bands):
    """Merge only nearby rows with comparable height; never merge distant text."""
    merged = []
    for band in sorted(bands, key=lambda item: (item.top, item.left)):
        previous = merged[-1] if merged else None
        if (previous is not None and band.top - previous.bottom <= max(3, round(min(previous.height, band.height) * 0.45))
                and min(band.right, previous.right) - max(band.left, previous.left) > 0.15 * min(band.width, previous.width)):
            left, top = min(previous.left, band.left), min(previous.top, band.top)
            right, bottom = max(previous.right, band.right), max(previous.bottom, band.bottom)
            merged[-1] = _Band(left, top, right, bottom,
                               previous.ink + band.ink,
                               (previous.ink + band.ink) / max(1, (right - left) * (bottom - top)),
                               (right - left) / max(1, bottom - top),
                               max(previous.support, band.support),
                               tuple(sorted(set(previous.mask_sources + band.mask_sources))))
        else:
            merged.append(band)
    return merged


def _map_band(band, scale, width, height):
    if scale <= 0:
        raise ValueError("scale must be positive")
    pad_x = max(4, round((band.height / scale) * 0.55))
    pad_y = max(4, round((band.height / scale) * 0.35))
    return [max(0, round(band.left / scale) - pad_x),
            max(0, round(band.top / scale) - pad_y),
            min(width, round(band.right / scale) + pad_x),
            min(height, round(band.bottom / scale) + pad_y)]


def _candidate(band, bounds, width, height, *, retained_rank, scale):
    reasons = []
    if band.aspect < 2.0:
        reasons.append("orientation_ambiguous")
    if band.aspect < 1.35:
        reasons.append("possible_vertical_text")
    if band.support < 0.45:
        reasons.append("broken_horizontal_support")
    if band.density > 0.68:
        reasons.append("solid_shape_ambiguity")
    if band.width < max(10, round(width * 0.15)):
        reasons.append("short_line_ambiguity")
    if bounds[0] == 0 or bounds[2] == width:
        reasons.append("touches_image_edge")
    center_ratio = (bounds[1] + bounds[3]) / (2 * max(1, height))
    subtitle_band = 0.55 <= center_ratio <= 0.82
    if subtitle_band and (bounds[1] > round(height * 0.63)
                          or bounds[3] < round(height * 0.75)):
        reasons.append("partial-subtitle-band")
    if not subtitle_band:
        # Non-subtitle text remains visible in ``regions`` for diagnostics,
        # while periodic full-frame probes own cards, title overlays, and
        # scene signs. This is the main speed/false-positive boundary of v4.
        reasons.append("outside-subtitle-band")
    score = min(1.0, 0.35 * min(1.0, band.aspect / 8.0)
                + 0.30 * min(1.0, band.support)
                + 0.20 * min(1.0, band.width / max(1, width * 0.8))
                + 0.15 * (1.0 - min(1.0, band.density)))
    eligible = (subtitle_band and band.aspect >= 2.0 and band.support >= 0.40
                and "short_line_ambiguity" not in reasons
                and "partial-subtitle-band" not in reasons
                and "touches_image_edge" not in reasons
                and band.density < 0.70 and "possible_vertical_text" not in reasons)
    if retained_rank >= MAX_REGIONS:
        eligible = False
        reasons.append("region_budget_exceeded")
    return {
        "bounds": bounds,
        "orientation": "horizontal" if band.aspect >= 1.35 else "ambiguous",
        "recognizerRoute": "line-recognizer",
        "eligibleForLineRecognition": eligible,
        "uncertaintyReasons": reasons,
        "evidence": {
            "localizationScale": round(scale, 6),
            "bandWidth": band.width,
            "bandHeight": band.height,
            "aspectRatio": round(band.aspect, 3),
            "inkDensity": round(band.density, 4),
            "rowSupport": round(band.support, 4),
            "maskSources": list(band.mask_sources),
            "localizationScore": round(score, 3),
            "scoreIsProbability": False,
        },
    }


def _subtitle_band_baseline(width, height):
    """Return a bounded lower-screen candidate when contrast is inconclusive."""
    # The row is intentionally close to the common subtitle baseline. A
    # 0.22H crop is too tall for the line recognizer and often returns empty;
    # keeping 0.63H..0.72H retains a readable glyph scale while the detector
    # probe still covers cards and out-of-band captions.
    top = round(height * 0.63)
    bottom = round(height * 0.72)
    left = round(width * 0.06)
    right = round(width * 0.94)
    return {
        "bounds": [left, top, right, bottom],
        "orientation": "horizontal",
        "recognizerRoute": "regional-detector",
        "eligibleForLineRecognition": True,
        "uncertaintyReasons": ["subtitle-band-baseline"],
        "evidence": {
            "bandWidth": right - left,
            "bandHeight": bottom - top,
            "aspectRatio": round((right - left) / max(1, bottom - top), 3),
            "localizationScore": 0.25,
            "scoreIsProbability": False,
            "baselineOnly": True,
        },
    }


def locate_text_regions_v4(pixels):
    """Return bounded horizontal candidates using a low-resolution probe.

    ``requiresFullDetection`` contains only local ambiguous bands.  A blank or
    noisy frame has a ``coverageGaps`` entry instead of a hidden whole-frame
    detector request, allowing the caller to spend its periodic probe budget
    deliberately.
    """
    width, height = _validate(pixels)
    small, scale = _resize(pixels)
    masks = _masks(small)
    raw_bands, merged_mask = _row_bands(small, masks)
    bands = _merge_bands(raw_bands)
    max_height = max(5, round(small.shape[0] * MAX_BAND_HEIGHT_RATIO))
    max_area = small.shape[0] * small.shape[1] * 0.12
    # Reject scenic blobs before ranking. Keeping them as complex regions
    # recreates v3's full-frame budget failure and spends detector work on
    # evidence that belongs to the periodic probe.
    bands = [band for band in bands
             if band.height <= max_height
             and band.width * band.height <= max_area
             and band.aspect >= 1.35]
    # Horizontal lines are preferred; lower-screen rows get a modest tie-break
    # because dialogue subtitles commonly live there, while top cards remain.
    bands.sort(key=lambda band: (
        -(0.65 * min(1.0, band.aspect / 8.0)
          + 0.25 * band.support
          + 0.10 * (band.top / max(1, small.shape[0]))),
        band.top, band.left))
    truncated = len(bands) > MAX_REGIONS
    retained = bands[:MAX_REGIONS]
    regions = [_candidate(band, _map_band(band, scale, width, height), width, height,
                          retained_rank=index, scale=scale)
               for index, band in enumerate(retained)]
    lower_top = round(height * 0.58)
    lower_bottom = round(height * 0.80)
    dialogue_window_top = round(height * 0.63)
    dialogue_window_bottom = round(height * 0.75)
    lower_candidate = any(
        region["bounds"][1] <= dialogue_window_top
        and region["bounds"][3] >= dialogue_window_bottom
        and region["eligibleForLineRecognition"]
        and (region["bounds"][2] - region["bounds"][0]) >= round(width * 0.35)
        for region in regions)
    # A real scene can have no stable text mask for a particular frame. Keep
    # one baseline crop whenever the image has visible content; a truly blank
    # frame remains an explicit gap so callers do not confuse the baseline
    # with detected text.
    visible_scene = bool(raw_bands) or float(np.std(small)) > 3.0
    if not lower_candidate and len(regions) < MAX_REGIONS and visible_scene:
        regions.append(_subtitle_band_baseline(width, height))
    regions.sort(key=lambda region: (region["bounds"][1], region["bounds"][0]))
    complex_regions = []
    for region in regions:
        if (not region["eligibleForLineRecognition"]
                and "outside-subtitle-band" not in region["uncertaintyReasons"]):
            complex_regions.append({"bounds": region["bounds"][:],
                                    "reasons": region["uncertaintyReasons"][:]})
    coverage_gaps = []
    if not regions:
        coverage_gaps.append({"reason": "no_horizontal_band_not_proof_of_no_text",
                              "bboxXYXY": [0, 0, width, height]})
    if truncated:
        coverage_gaps.append({"reason": "horizontal_band_budget_exceeded",
                              "bboxXYXY": [0, 0, width, height],
                              "discardedBandCount": len(bands) - MAX_REGIONS})
    return {
        "imageSize": {"width": width, "height": height},
        "regions": regions,
        "requiresFullDetection": complex_regions,
        "coverageGaps": coverage_gaps,
        "noTextConfirmed": False,
        "truncated": truncated,
        "diagnostics": {
            "geometryOnly": True,
            "coverageComplete": False,
            "lowResolutionWidth": int(small.shape[1]),
            "lowResolutionHeight": int(small.shape[0]),
            "scale": round(scale, 6),
            "maskCount": len(masks),
            "rawBandCount": len(raw_bands),
            "mergedBandCount": len(bands),
            "retainedBandCount": len(regions),
            "localizationPixels": int(small.shape[0] * small.shape[1]),
            "fullFrameRequested": False,
        },
    }


class AdaptiveSubtitleLocatorV4:
    """Small stateful wrapper for future temporal-band experiments.

    The current implementation is deliberately stateless per call.  Keeping
    this wrapper makes that contract explicit and gives the integration layer a
    safe place to add a verified temporal prior later without global variables.
    """

    def __call__(self, pixels):
        return locate_text_regions_v4(pixels)


__all__ = ["TRIAL_VERSION", "AdaptiveSubtitleLocatorV4", "locate_text_regions_v4"]
