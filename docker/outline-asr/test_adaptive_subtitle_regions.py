"""Candidate geometry regressions using synthetic pixels, never OCR models.

These tests establish routing/geometry properties, not real-drama accuracy.
"""

import json
import unittest

import cv2
import numpy as np

from adaptive_subtitle_regions import MAX_COMPLEX_REGIONS, MAX_REGIONS, locate_text_regions


def canvas(width=480, height=320):
    return np.zeros((height, width, 3), dtype=np.uint8)


def draw_line(image, text, origin, color=(255, 255, 255), scale=0.9):
    cv2.putText(image, text, origin, cv2.FONT_HERSHEY_SIMPLEX, scale, color, 2, cv2.LINE_8)


def covers(region, point):
    x, y = point
    left, top, right, bottom = region["bounds"]
    return left <= x < right and top <= y < bottom


class AdaptiveSubtitleRegionTests(unittest.TestCase):
    def test_line_is_found_at_top_middle_and_bottom_without_fixed_roi(self):
        for baseline in (40, 165, 285):
            with self.subTest(baseline=baseline):
                pixels = canvas()
                draw_line(pixels, "Abc 12", (60, baseline))
                result = locate_text_regions(pixels)
                self.assertTrue(any(covers(r, (80, baseline - 10)) for r in result["regions"]))
                self.assertFalse(result["noTextConfirmed"])

    def test_two_lines_are_separate_and_top_to_bottom(self):
        pixels = canvas()
        draw_line(pixels, "First 12", (80, 120))
        draw_line(pixels, "Second 3", (80, 175))
        regions = locate_text_regions(pixels)["regions"]
        first = [r for r in regions if covers(r, (100, 110))]
        second = [r for r in regions if covers(r, (100, 165))]
        self.assertTrue(first and second)
        self.assertLess(first[0]["bounds"][3], second[0]["bounds"][1])
        self.assertLess(regions.index(first[0]), regions.index(second[0]))

    def test_single_character_is_retained_with_local_uncertainty(self):
        pixels = canvas()
        draw_line(pixels, "A", (150, 180))
        result = locate_text_regions(pixels)
        matches = [r for r in result["regions"] if covers(r, (160, 170))]
        self.assertTrue(matches)
        self.assertIn("isolated_component", matches[0]["uncertaintyReasons"])
        self.assertFalse(matches[0]["eligibleForLineRecognition"])
        self.assertTrue(result["regions"])
        self.assertNotEqual(result["requiresFullDetection"][0]["bounds"], [0, 0, 480, 320])

    def test_white_yellow_red_and_cyan_have_candidates(self):
        for color in ((255, 255, 255), (0, 220, 220), (0, 0, 190), (190, 190, 0)):
            with self.subTest(color=color):
                pixels = canvas()
                draw_line(pixels, "Ab 12", (90, 160), color=color)
                result = locate_text_regions(pixels)
                self.assertTrue(any(covers(r, (105, 150)) for r in result["regions"]))

    def test_relative_font_size_across_resolutions(self):
        for factor in (0.5, 1.0, 2.0):
            with self.subTest(factor=factor):
                pixels = canvas(round(480 * factor), round(320 * factor))
                draw_line(pixels, "Abc", (round(80 * factor), round(170 * factor)),
                          scale=0.9 * factor)
                result = locate_text_regions(pixels)
                self.assertTrue(any(covers(r, (round(90 * factor), round(160 * factor)))
                                    for r in result["regions"]))

    def test_clipped_edge_is_not_accepted_as_complete_line(self):
        pixels = canvas()
        draw_line(pixels, "ABC", (-9, 120))
        result = locate_text_regions(pixels)
        edge = [r for r in result["regions"] if r["bounds"][0] == 0]
        self.assertTrue(edge)
        self.assertTrue(any("touches_image_edge" in r["uncertaintyReasons"] for r in edge))
        self.assertTrue(any(not r["eligibleForLineRecognition"] for r in edge))
        for region in result["regions"] + result["requiresFullDetection"]:
            x0, y0, x1, y1 = region["bounds"]
            self.assertTrue(0 <= x0 < x1 <= 480 and 0 <= y0 < y1 <= 320)

    def test_vertical_name_like_stack_requires_local_detection(self):
        pixels = canvas()
        for baseline, letter in zip((75, 125, 175), "ABC"):
            draw_line(pixels, letter, (340, baseline))
        result = locate_text_regions(pixels)
        vertical = [r for r in result["regions"]
                    if "possible_vertical_text" in r["uncertaintyReasons"]]
        self.assertGreaterEqual(len(vertical), 3)
        self.assertTrue(all(not r["eligibleForLineRecognition"] for r in vertical))
        self.assertTrue(all(r["bounds"][0] > 250 for r in result["requiresFullDetection"]))

    def test_repeated_embroidery_like_diamonds_remain_uncertain(self):
        pixels = canvas()
        for y in (85, 125, 165):
            for x in range(60, 361, 40):
                polygon = np.array([[x, y - 10], [x + 10, y], [x, y + 10], [x - 10, y]])
                cv2.polylines(pixels, [polygon], True, (0, 210, 240), 2)
        result = locate_text_regions(pixels)
        self.assertTrue(result["regions"])
        self.assertTrue(all(r["uncertaintyReasons"] for r in result["regions"]))
        self.assertTrue(any("repetitive_shapes" in r["uncertaintyReasons"]
                            for r in result["regions"]))
        self.assertTrue(any("repetitive_shapes" in r["uncertaintyReasons"]
                            for r in result["regions"]))
        self.assertFalse(result["noTextConfirmed"])

    def test_blank_image_is_not_reported_as_verified_no_text(self):
        result = locate_text_regions(canvas())
        self.assertEqual(result["regions"], [])
        self.assertFalse(result["noTextConfirmed"])
        self.assertIn("no_candidate_not_proof_of_no_text",
                      result["requiresFullDetection"][0]["reasons"])

    def test_output_is_bounded_when_frame_is_full_of_shapes(self):
        pixels = canvas(720, 1280)
        for y in range(20, 1260, 22):
            for x in range(20, 700, 22):
                cv2.rectangle(pixels, (x, y), (x + 9, y + 12), (255, 255, 255), 1)
        result = locate_text_regions(pixels)
        self.assertTrue(result["truncated"])
        self.assertLessEqual(len(result["regions"]), MAX_REGIONS)
        self.assertLessEqual(len(result["requiresFullDetection"]), MAX_COMPLEX_REGIONS + 1)
        self.assertFalse(result["diagnostics"]["coverageComplete"])
        self.assertGreater(result["diagnostics"]["qualifiedComponentCount"],
                           result["diagnostics"]["retainedComponentCount"])

    def test_deterministic_json_output_and_input_not_mutated(self):
        pixels = canvas()
        draw_line(pixels, "Ab 12", (90, 160))
        before = pixels.copy()
        first = locate_text_regions(pixels)
        second = locate_text_regions(pixels)
        self.assertEqual(json.dumps(first, sort_keys=True), json.dumps(second, sort_keys=True))
        np.testing.assert_array_equal(pixels, before)
        self.assertFalse(any("text" in r for r in first["regions"]))

    def test_invalid_inputs_fail_explicitly(self):
        invalid = [None, np.zeros((0, 10, 3), np.uint8), np.zeros((10, 10), np.uint8),
                   np.zeros((10, 10, 4), np.uint8), np.zeros((10, 10, 3), np.float32)]
        for pixels in invalid:
            with self.subTest(shape=getattr(pixels, "shape", None)):
                with self.assertRaises(ValueError):
                    locate_text_regions(pixels)


if __name__ == "__main__":
    unittest.main()
