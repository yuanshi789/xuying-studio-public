"""Experimental, model-free text-region proposals for uint8 BGR frames.

This module does not recognize text, classify dialogue, or prove text absence.
Bounds use original-image pixels, with exclusive right/bottom edges. A usable
horizontal crop is only a layout hypothesis; its score is not OCR confidence.
No production sidecar imports this candidate module.
"""

import math
from dataclasses import dataclass

import cv2
import numpy as np


MAX_COMPONENTS = 384
MAX_REGIONS = 12
MAX_COMPLEX_REGIONS = 12
MAX_PIXELS = 16_777_216


@dataclass
class _Component:
    bounds: list
    area: int
    sources: set

    @property
    def height(self):
        return self.bounds[3] - self.bounds[1]

    @property
    def width(self):
        return self.bounds[2] - self.bounds[0]


def _union(boxes):
    return [min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes)]


def _overlap_fraction(a, b):
    intersection = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(
        0, min(a[3], b[3]) - max(a[1], b[1]))
    smaller = min((a[2] - a[0]) * (a[3] - a[1]),
                  (b[2] - b[0]) * (b[3] - b[1]))
    return intersection / smaller if smaller else 0.0


def _padded(bounds, width, height, character_height):
    px = max(2, round(character_height * 0.20))
    py = max(2, round(character_height * 0.15))
    return [max(0, bounds[0] - px), max(0, bounds[1] - py),
            min(width, bounds[2] + px), min(height, bounds[3] + py)]


def _components(pixels):
    height, width = pixels.shape[:2]
    minimum_height = max(4, round(min(height, width) * 0.009))
    maximum_height = max(minimum_height, round(height * 0.18))
    hsv = cv2.cvtColor(pixels, cv2.COLOR_BGR2HSV)
    saturation, value = hsv[:, :, 1], hsv[:, :, 2]
    kernel_size = min(21, max(5, minimum_height * 2 + 1))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE,
                                     (kernel_size, kernel_size))
    local_minimum = cv2.erode(value, kernel)
    contrast = cv2.subtract(value, local_minimum)
    # Just two masks. Colour is not a subtitle label. Local contrast prevents
    # broad, uniformly saturated scenery from becoming one huge colour mask.
    masks = (
        ("bright_neutral", (value >= 165) & (saturation <= 85) & (contrast >= 18)),
        ("coloured", (value >= 110) & (saturation > 85) & (contrast >= 22)),
    )
    components = []
    raw_counts = {}
    for source, mask in masks:
        binary = mask.astype(np.uint8)
        _, _, stats, _ = cv2.connectedComponentsWithStats(binary, connectivity=8)
        raw_counts[source] = int(len(stats) - 1)
        for x, y, w, h, area in stats[1:]:
            x, y, w, h, area = map(int, (x, y, w, h, area))
            if not minimum_height <= h <= maximum_height:
                continue
            if w < 2 or w > max(4 * h, width * 0.40):
                continue
            if area < max(4, h * h * 0.015) or area > width * height * 0.06:
                continue
            components.append(_Component([x, y, x + w, y + h], area, {source}))
    qualified_count = len(components)
    # Discarding proposals is explicit in the result, never an empty-success.
    components.sort(key=lambda c: (-c.area, c.bounds[1], c.bounds[0]))
    components = components[:MAX_COMPONENTS]
    deduplicated = []
    for component in components:
        duplicate = next((other for other in deduplicated
                          if _overlap_fraction(component.bounds, other.bounds) >= 0.85
                          and abs(component.height - other.height) <= 2), None)
        if duplicate is not None:
            duplicate.sources.update(component.sources)
        else:
            deduplicated.append(component)
    return deduplicated, qualified_count, raw_counts


def _same_row(component, row):
    heights = [c.height for c in row]
    median_height = float(np.median(heights))
    if max(component.height, median_height) > min(component.height, median_height) * 2:
        return False
    middle = float(np.median([(c.bounds[1] + c.bounds[3]) / 2 for c in row]))
    component_middle = (component.bounds[1] + component.bounds[3]) / 2
    return abs(component_middle - middle) <= 0.35 * max(component.height, median_height)


def _group_rows(components):
    rows = []
    for component in sorted(components, key=lambda c: (
            (c.bounds[1] + c.bounds[3]) / 2, c.bounds[0])):
        matches = [row for row in rows if _same_row(component, row)]
        if matches:
            closest = min(matches, key=lambda row: abs(
                np.median([c.bounds[1] for c in row]) - component.bounds[1]))
            closest.append(component)
        else:
            rows.append([component])
    groups = []
    for row in rows:
        ordered = sorted(row, key=lambda c: c.bounds[0])
        group = []
        for component in ordered:
            if group:
                median_height = float(np.median([c.height for c in group]))
                gap = component.bounds[0] - max(c.bounds[2] for c in group)
                if gap > 1.5 * max(median_height, component.height):
                    groups.append(group)
                    group = []
            group.append(component)
        if group:
            groups.append(group)
    return groups


def _region(group, width, height):
    raw = _union([c.bounds for c in group])
    heights = np.asarray([c.height for c in group], dtype=float)
    widths = np.asarray([c.width for c in group], dtype=float)
    areas = np.asarray([c.area for c in group], dtype=float)
    median_height = float(np.median(heights))
    centers = [(c.bounds[1] + c.bounds[3]) / 2 for c in group]
    alignment = max(0.0, 1.0 - float(np.std(centers)) / median_height)
    height_consistency = float(np.min(heights) / np.max(heights))
    aspect = (raw[2] - raw[0]) / (raw[3] - raw[1])
    density = float(np.sum(areas) / max(1, (raw[2] - raw[0]) * (raw[3] - raw[1])))
    reasons = []
    if len(group) == 1:
        # One component can be a legitimate one-character subtitle. Keep it.
        reasons.append("isolated_component")
    if aspect < 1.3:
        reasons.append("orientation_ambiguous")
    if raw[0] == 0 or raw[1] == 0 or raw[2] == width or raw[3] == height:
        reasons.append("touches_image_edge")
    if height_consistency < 0.60 or alignment < 0.78:
        reasons.append("inconsistent_glyph_geometry")
    if len(group) >= 4 and all(float(np.std(values) / np.mean(values)) < 0.08
                               for values in (heights, widths, areas)):
        # Repeated letters also satisfy this. It is ambiguity, not rejection.
        reasons.append("repetitive_shapes")
    if any(c.area / (c.width * c.height) > 0.90 for c in group):
        reasons.append("solid_shape_ambiguity")
    if (raw[2] - raw[0]) * (raw[3] - raw[1]) > width * height * 0.12:
        reasons.append("oversized_candidate")
    score = min(1.0, 0.40 * alignment + 0.35 * height_consistency
                + 0.25 * min(1.0, aspect / 4))
    if len(group) == 1:
        score *= 0.72
    if density > 0.55:
        score *= 0.65
    return {
        "bounds": _padded(raw, width, height, median_height),
        "orientation": "horizontal",
        # A single connected blob may be a whole subtitle row, but it is also
        # the dominant false-positive shape in scenic frames. Keep it for a
        # local detector audit instead of sending it straight to recognition.
        "eligibleForLineRecognition": (len(group) >= 2 and not any(reason in {
            "touches_image_edge", "inconsistent_glyph_geometry", "repetitive_shapes",
            "solid_shape_ambiguity", "orientation_ambiguous", "oversized_candidate",
            "dense_or_complex_layout", "possible_vertical_text"} for reason in reasons)),
        "uncertaintyReasons": reasons,
        "evidence": {
            "rawBounds": raw,
            "componentCount": len(group),
            "medianComponentHeight": round(median_height, 3),
            "heightConsistency": round(height_consistency, 3),
            "baselineAlignment": round(alignment, 3),
            "aspectRatio": round(aspect, 3),
            "inkDensity": round(density, 3),
            "sources": sorted(set().union(*(c.sources for c in group))),
            "localizationScore": round(score, 3),
            "scoreIsProbability": False,
        },
    }


def _mark_vertical_stacks(regions):
    """Flag local stacks instead of treating each vertical glyph as dialogue."""
    for region in regions:
        a = region["evidence"]["rawBounds"]
        aw = a[2] - a[0]
        if aw > 2 * (a[3] - a[1]):
            continue
        column = []
        for other in regions:
            b = other["evidence"]["rawBounds"]
            bw = b[2] - b[0]
            overlap = max(0, min(a[2], b[2]) - max(a[0], b[0]))
            vertical_distance = max(a[1] - b[3], b[1] - a[3], 0)
            if (bw <= 2 * (b[3] - b[1]) and overlap >= 0.55 * min(aw, bw)
                    and vertical_distance <= 3 * max(a[3] - a[1], b[3] - b[1])):
                column.append(other)
        if len(column) >= 3:
            for other in column:
                if "possible_vertical_text" not in other["uncertaintyReasons"]:
                    other["uncertaintyReasons"].append("possible_vertical_text")
                other["eligibleForLineRecognition"] = False


def _complex_regions(regions, global_reasons, width, height):
    # Only proposals that the cheap pass explicitly refuses to send to the
    # line recognizer need the slower local detector. A diagnostic note such
    # as ``dense_or_complex_layout`` on an otherwise eligible row is not a
    # reason to run another detector for every component.
    proposals = [{"bounds": r["bounds"][:], "reasons": r["uncertaintyReasons"][:]}
                 for r in regions if not r["eligibleForLineRecognition"]]
    # Merge only spatially overlapping local work; distant uncertainty does
    # not automatically become a full-image expensive detection request.
    merged = []
    for proposal in proposals:
        pending = proposal
        while True:
            overlapping = next((item for item in merged
                                if _overlap_fraction(item["bounds"], pending["bounds"]) > 0), None)
            if overlapping is None:
                break
            merged.remove(overlapping)
            pending = {"bounds": _union([pending["bounds"], overlapping["bounds"]]),
                       "reasons": sorted(set(pending["reasons"] + overlapping["reasons"]))}
        merged.append(pending)
    if len(merged) > MAX_COMPLEX_REGIONS:
        merged = [{"bounds": _union([r["bounds"] for r in merged]),
                   "reasons": sorted({"complex_region_budget_exceeded"}.union(
                       *(set(r["reasons"]) for r in merged)))}]
    full_reasons = {reason for reason in global_reasons
                    if reason in {"no_candidate_not_proof_of_no_text",
                                  "component_budget_exceeded", "region_budget_exceeded"}}
    if full_reasons:
        # These are explicit coverage gaps. The caller decides whether its
        # bounded audit budget can run a full-image probe; no model runs here.
        merged.append({"bounds": [0, 0, width, height], "reasons": sorted(full_reasons)})
    return sorted(merged, key=lambda r: (r["bounds"][1], r["bounds"][0]))


def locate_text_regions(pixels):
    """Return bounded candidate rows and explicit local/full-frame audit needs.

    ``pixels`` must be a nonempty uint8 HxWx3 BGR ndarray. Input is not mutated.
    ``regions`` may include uncertain single-character crops. Eligibility only
    authorizes a line-recognition experiment, never acceptance as real text.
    ``requiresFullDetection`` is a proposal for the caller, not a silent retry.
    ``noTextConfirmed`` is always False, even for blank-looking input.
    """
    if (not isinstance(pixels, np.ndarray) or pixels.dtype != np.uint8
            or pixels.ndim != 3 or pixels.shape[2] != 3
            or not pixels.shape[0] or not pixels.shape[1]):
        raise ValueError("Expected a nonempty uint8 HxWx3 BGR frame")
    height, width = pixels.shape[:2]
    if height * width > MAX_PIXELS:
        raise ValueError("Frame exceeds the candidate pixel budget")
    components, qualified_count, raw_counts = _components(pixels)
    regions = [_region(group, width, height) for group in _group_rows(components)]
    _mark_vertical_stacks(regions)
    # Dense layouts can be embroidery or paragraphs. Neither is a confidently
    # located subtitle. Keep local boxes and state the ambiguity explicitly.
    if len(regions) > 8:
        # Keep a small bounded set of line hypotheses. Mark only the lower
        # ranked tail as complex so every crowded frame does not force a full
        # detector probe.
        for region in regions[8:]:
            region["uncertaintyReasons"].append("dense_or_complex_layout")
            region["eligibleForLineRecognition"] = False
    global_reasons = set()
    if qualified_count > MAX_COMPONENTS:
        global_reasons.add("component_budget_exceeded")
    original_count = len(regions)
    if original_count > MAX_REGIONS:
        global_reasons.add("region_budget_exceeded")
        regions = sorted(regions, key=lambda r: (
            -r["evidence"]["localizationScore"], r["bounds"][1], r["bounds"][0]))[:MAX_REGIONS]
    if not regions:
        global_reasons.add("no_candidate_not_proof_of_no_text")
    regions.sort(key=lambda r: (r["bounds"][1], r["bounds"][0]))
    return {
        "imageSize": {"width": width, "height": height},
        "regions": regions,
        "requiresFullDetection": _complex_regions(regions, global_reasons, width, height),
        "noTextConfirmed": False,
        "truncated": qualified_count > MAX_COMPONENTS or original_count > MAX_REGIONS,
        "diagnostics": {
            "maskCount": 2,
            "rawComponentCounts": raw_counts,
            "qualifiedComponentCount": qualified_count,
            "retainedComponentCount": len(components),
            "candidateCountBeforeLimit": original_count,
            "geometryOnly": True,
            "coverageComplete": False,
        },
    }
