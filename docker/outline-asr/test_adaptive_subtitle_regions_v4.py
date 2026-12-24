"""Regression tests for the low-resolution v4 locator.

These tests exercise geometry and routing only. They never load an OCR model
and therefore do not claim recognition accuracy.
"""

import json
import unittest

import cv2
import numpy as np

from adaptive_subtitle_regions_v4 import MAX_REGIONS, locate_text_regions_v4


def canvas(width=720, height=1280):
    return np.zeros((height, width, 3), dtype=np.uint8)


def draw_line(image, text, origin, color=(255, 255, 255), scale=1.2, thickness=3):
    cv2.putText(image, text, origin, cv2.FONT_HERSHEY_SIMPLEX, scale,
                color, thickness, cv2.LINE_AA)


def covers(region, point):
    x, y = point
    left, top, right, bottom = region["bounds"]
    return left <= x < right and top <= y < bottom


class AdaptiveSubtitleRegionV4Tests(unittest.TestCase):
    def test_dialogue_bands_at_multiple_positions_are_found(self):
        for baseline in (120, 640, 1120):
            with self.subTest(baseline=baseline):
                pixels = canvas()
                draw_line(pixels, "字幕 12", (120, baseline))
                result = locate_text_regions_v4(pixels)
                self.assertTrue(any(covers(region, (150, baseline - 24))
                                    for region in result["regions"]))
                self.assertFalse(result["noTextConfirmed"])

    def test_legal_notice_and_dialogue_do_not_trigger_global_budget(self):
        pixels = canvas()
        draw_line(pixels, "（陕）网微剧审字（2026）第004号", (60, 100), scale=0.8, thickness=2)
        draw_line(pixels, "发证机关：陕西省广播电视局", (60, 135), scale=0.8, thickness=2)
        draw_line(pixels, "我已经死了很久了", (170, 880), scale=1.5, thickness=3)
        result = locate_text_regions_v4(pixels)
        self.assertLessEqual(len(result["regions"]), MAX_REGIONS)
        self.assertFalse(result["diagnostics"]["fullFrameRequested"])
        self.assertFalse(any(item["bounds"] == [0, 0, 720, 1280]
                             for item in result["requiresFullDetection"]))
        self.assertTrue(any(covers(region, (300, 850)) for region in result["regions"]))
        baseline = next(region for region in result["regions"]
                        if "subtitle-band-baseline" in region["uncertaintyReasons"])
        self.assertEqual(baseline["recognizerRoute"], "regional-detector")

    def test_vertical_stack_is_local_uncertainty(self):
        pixels = canvas()
        for baseline, letter in zip((300, 390, 480), "甲乙丙"):
            draw_line(pixels, letter, (620, baseline), color=(0, 220, 240), scale=1.1)
        result = locate_text_regions_v4(pixels)
        self.assertFalse(result["noTextConfirmed"])
        self.assertFalse(any(item["bounds"] == [0, 0, 720, 1280]
                             for item in result["requiresFullDetection"]))

    def test_noisy_frame_never_reports_verified_no_text_or_hidden_full_scan(self):
        rng = np.random.default_rng(17)
        pixels = rng.integers(0, 255, size=(1280, 720, 3), dtype=np.uint8)
        result = locate_text_regions_v4(pixels)
        self.assertFalse(result["noTextConfirmed"])
        self.assertFalse(result["diagnostics"]["fullFrameRequested"])
        if not result["regions"]:
            self.assertTrue(result["coverageGaps"])

    def test_blank_frame_keeps_explicit_coverage_gap(self):
        result = locate_text_regions_v4(canvas())
        self.assertEqual(result["regions"], [])
        self.assertEqual(result["requiresFullDetection"], [])
        self.assertFalse(result["noTextConfirmed"])
        self.assertEqual(result["coverageGaps"][0]["reason"],
                         "no_horizontal_band_not_proof_of_no_text")

    def test_relative_resolution_and_input_are_stable(self):
        pixels = canvas(1440, 2560)
        draw_line(pixels, "Ab 12", (220, 1740), scale=2.4, thickness=6)
        before = pixels.copy()
        first = locate_text_regions_v4(pixels)
        second = locate_text_regions_v4(pixels)
        self.assertTrue(any(covers(region, (300, 1700)) for region in first["regions"]))
        self.assertEqual(json.dumps(first, sort_keys=True), json.dumps(second, sort_keys=True))
        np.testing.assert_array_equal(pixels, before)

    def test_invalid_inputs_fail_explicitly(self):
        invalid = [None, np.zeros((0, 10, 3), np.uint8), np.zeros((10, 10), np.uint8),
                   np.zeros((10, 10, 4), np.uint8), np.zeros((10, 10, 3), np.float32)]
        for pixels in invalid:
            with self.subTest(shape=getattr(pixels, "shape", None)):
                with self.assertRaises(ValueError):
                    locate_text_regions_v4(pixels)


if __name__ == "__main__":
    unittest.main()
