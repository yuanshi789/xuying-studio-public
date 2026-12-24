"""Candidate routing cannot turn incomplete recognition into successful coverage."""
import unittest

import numpy as np

from adaptive_frame_ocr import AdaptiveFrameOCR, TRIAL_VERSION


def plan(regions=(), complex_regions=()):
    return {"regions": list(regions), "requiresFullDetection": list(complex_regions),
            "truncated": False, "noTextConfirmed": False}


def line(bounds):
    return {"bounds": bounds, "eligibleForLineRecognition": True}


class Engine:
    def __init__(self):
        self.detect_shapes, self.recognized_shapes = [], []
        self.lines = None
    def __call__(self, pixels):
        self.detect_shapes.append(pixels.shape)
        return [[[[1, 2], [9, 2], [9, 10], [1, 10]], "姓名", 0.9]], []
    def text_rec(self, crops):
        self.recognized_shapes.extend(crop.shape for crop in crops)
        return self.lines or [(str(int(crop[:, :, 0].max())), 0.95) for crop in crops], 0.01


class AdaptiveFrameTests(unittest.TestCase):
    def setUp(self):
        self.pixels = np.zeros((100, 200, 3), dtype=np.uint8)

    def make(self, layout, **kwargs):
        engine = Engine()
        adaptive = AdaptiveFrameOCR(engine, lambda _: layout, **kwargs)
        adaptive.recognize(self.pixels, 0)
        engine.detect_shapes.clear()
        return adaptive, engine

    def test_shifted_two_lines_keep_original_boxes_and_crop_order(self):
        self.pixels[10:20, 60:100] = (17, 0, 0)
        self.pixels[50:60, 20:90] = (42, 0, 0)
        boxes = [[60, 10, 100, 20], [20, 50, 90, 60]]
        adaptive, engine = self.make(plan([line(b) for b in boxes]))
        result = adaptive.recognize(self.pixels, 1)
        self.assertEqual([(r["text"], r["bboxXYXY"]) for r in result["detections"]],
                         [("17", boxes[0]), ("42", boxes[1])])
        self.assertEqual(engine.detect_shapes, [])
        self.assertEqual(len(engine.recognized_shapes), 2)
        self.assertNotEqual(result["coverageStatus"], "complete")

    def test_complex_region_detection_maps_back_to_full_frame(self):
        adaptive, engine = self.make(plan(complex_regions=[{"bounds": [50, 30, 70, 50]}]))
        result = adaptive.recognize(self.pixels, 1)
        self.assertEqual(result["detections"][0]["bboxXYXY"], [49, 30, 57, 38])
        self.assertEqual(engine.detect_shapes, [(24, 24, 3)])
        self.assertEqual(result["metrics"]["regionalDetectorCalls"], 1)

    def test_empty_frame_never_reuses_previous_text_or_claims_no_text(self):
        adaptive, engine = self.make(plan())
        result = adaptive.recognize(self.pixels, 1)
        self.assertEqual(result["detections"], [])
        self.assertTrue(result["uncertainties"])
        self.assertEqual(engine.detect_shapes, [])
        self.assertNotEqual(TRIAL_VERSION, "spatial-consensus-v3")

    def test_empty_low_confidence_and_single_character_are_not_silently_dropped(self):
        adaptive, engine = self.make(plan([line([10, 20, 30, 30]), line([40, 20, 60, 30])]))
        engine.lines = [("", 0.0), ("不", 0.6)]
        result = adaptive.recognize(self.pixels, 1)
        self.assertEqual([r["text"] for r in result["detections"]], ["不"])
        self.assertEqual({r["reason"] for r in result["uncertainties"]},
                         {"candidate-not-readable", "low-recognition-confidence"})

    def test_line_limit_preserves_explicit_gap_and_bounded_batch(self):
        adaptive, engine = self.make(plan([line([i * 25, 20, i * 25 + 20, 30]) for i in range(7)]),
                                     max_lines=4, line_batch_size=2)
        result = adaptive.recognize(self.pixels, 1)
        self.assertEqual(len(engine.recognized_shapes), 4)
        self.assertEqual(result["metrics"]["lineRecognitionCalls"], 2)
        self.assertIn("line-budget-exceeded", [r["reason"] for r in result["uncertainties"]])

    def test_large_unresolved_region_does_not_silently_trigger_full_frame_inference(self):
        adaptive, engine = self.make(plan(complex_regions=[{"bounds": [0, 0, 200, 100]}]))
        result = adaptive.recognize(self.pixels, 1)
        self.assertEqual(engine.detect_shapes, [])
        self.assertEqual(result["uncertainties"][0]["reason"], "requires-full-frame-evidence")

    def test_backend_error_and_result_mismatch_propagate(self):
        adaptive, engine = self.make(plan([line([10, 20, 30, 30])]))
        engine.lines = [("甲", 0.9), ("乙", 0.9)]
        with self.assertRaisesRegex(ValueError, "count"):
            adaptive.recognize(self.pixels, 1)
        def unavailable(_):
            raise TimeoutError("real inference failed")
        engine.text_rec = unavailable
        with self.assertRaises(TimeoutError):
            adaptive.recognize(self.pixels, 2)

    def test_duplicate_sample_and_invalid_bounds_fail_before_inference(self):
        adaptive, engine = self.make(plan([line([-1, 2, 20, 30])]))
        with self.assertRaisesRegex(ValueError, "strictly increasing"):
            adaptive.recognize(self.pixels, 0)
        with self.assertRaisesRegex(ValueError, "inside"):
            adaptive.recognize(self.pixels, 1)
        self.assertEqual(engine.detect_shapes, [])


if __name__ == "__main__":
    unittest.main()
