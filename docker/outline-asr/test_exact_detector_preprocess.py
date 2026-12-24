"""Prove the pinned detector's float32 inputs, layout and ownership unchanged."""

from types import SimpleNamespace
import unittest
from unittest.mock import patch

import cv2
import numpy as np
from rapidocr_onnxruntime.ch_ppocr_det import TextDetector
from rapidocr_onnxruntime.ch_ppocr_det.utils import DetPreProcess

from exact_detector_preprocess import ExactUint8DetectorPreprocess, use_exact_detector_preprocess


class ExactDetectorPreprocessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cv2.setNumThreads(1)

    def assert_same_tensor(self, original, candidate, pixels):
        expected, actual = original(pixels), candidate(pixels)
        self.assertEqual(expected.dtype, actual.dtype)
        self.assertEqual(expected.dtype, np.dtype(np.float32))
        self.assertEqual(expected.shape, actual.shape)
        self.assertEqual(expected.strides, actual.strides)
        np.testing.assert_array_equal(expected.view(np.uint32), actual.view(np.uint32))

    def test_every_uint8_value_in_every_channel_matches_original_bits_and_layout(self):
        # Different channel values also exercise correct channel lookup. Both
        # dimensions are multiples of 32, making the original resize identity.
        grid = np.tile(np.arange(256, dtype=np.uint16), (32, 1))
        pixels = np.stack((grid, (grid + 85) % 256, (grid + 170) % 256), axis=2).astype(np.uint8)
        for mean, std in ((None, None), ([0.485, 0.456, 0.406], [0.229, 0.224, 0.225])):
            with self.subTest(mean=mean):
                original = DetPreProcess(1500, "max", mean, std)
                candidate = ExactUint8DetectorPreprocess(original)
                self.assert_same_tensor(original, candidate, pixels)
                self.assertFalse(candidate.table.flags.writeable)
                self.assertEqual(candidate.uniform, mean is None)

    def test_resize_rounding_and_noncontiguous_video_pixels_keep_exact_tensor(self):
        random = np.random.default_rng(617)
        for shape in ((1280, 720, 3), (721, 1281, 3), (33, 47, 3)):
            with self.subTest(shape=shape):
                padded = random.integers(0, 256, (shape[0], shape[1] + 16, 3), dtype=np.uint8)
                pixels = padded[:, :shape[1], :]
                self.assertFalse(pixels.flags.c_contiguous)
                for limit_type in ("max", "min"):
                    original = DetPreProcess(960, limit_type)
                    self.assert_same_tensor(original, ExactUint8DetectorPreprocess(original), pixels)

    def test_invalid_pixel_contract_fails_instead_of_changing_recognition(self):
        candidate = ExactUint8DetectorPreprocess(DetPreProcess())
        for pixels in (None, np.zeros((32, 32, 3), dtype=np.float32),
                       np.zeros((32, 32), dtype=np.uint8), np.zeros((32, 32, 4), dtype=np.uint8),
                       np.zeros((0, 32, 3), dtype=np.uint8), np.zeros((32, 0, 3), dtype=np.uint8)):
            with self.subTest(shape=getattr(pixels, "shape", None)):
                with self.assertRaisesRegex(ValueError, "uint8 BGR"):
                    candidate(pixels)

    def test_original_too_small_resize_is_preserved(self):
        original = DetPreProcess(1500, "max")
        pixels = np.zeros((1, 1, 3), dtype=np.uint8)
        self.assertIsNone(original(pixels))
        self.assertIsNone(ExactUint8DetectorPreprocess(original)(pixels))

    def make_engine_without_loading_models(self):
        # Use the pinned class's real preprocessing factory and type checks;
        # model execution is covered by the separately stored real-video run.
        detector = TextDetector.__new__(TextDetector)
        detector.limit_side_len, detector.limit_type = 1280, "max"
        detector.mean, detector.std, detector.preprocess_op = None, None, None
        detector.infer, detector.postprocess_op = object(), object()
        return SimpleNamespace(text_det=detector, text_cls=object(), text_rec=object())

    def test_adapter_preserves_models_and_only_replaces_its_own_detector(self):
        engine, untouched = self.make_engine_without_loading_models(), self.make_engine_without_loading_models()
        original, classifier, recognizer = engine.text_det, engine.text_cls, engine.text_rec
        result = use_exact_detector_preprocess(engine)
        self.assertIs(result, engine)
        self.assertIs(engine.text_det.infer, original.infer)
        self.assertIs(engine.text_det.postprocess_op, original.postprocess_op)
        self.assertIs(engine.text_cls, classifier)
        self.assertIs(engine.text_rec, recognizer)
        self.assertIs(type(untouched.text_det), TextDetector)
        for max_wh in (720, 960, 1280, 1500, 1920):
            with self.subTest(max_wh=max_wh):
                expected = original.get_preprocess(max_wh)
                actual = engine.text_det.get_preprocess(max_wh)
                self.assertIsInstance(actual, ExactUint8DetectorPreprocess)
                self.assertEqual(actual.original.limit_side_len, expected.limit_side_len)
                self.assertEqual(actual.original.limit_type, expected.limit_type)

    def test_unknown_version_or_custom_detector_fails_before_mutating_engine(self):
        engine = self.make_engine_without_loading_models()
        original = engine.text_det
        with patch("exact_detector_preprocess.version", return_value="1.5.0"):
            with self.assertRaisesRegex(ValueError, "requires RapidOCR 1.4.4"):
                use_exact_detector_preprocess(engine)
        self.assertIs(engine.text_det, original)
        engine.text_det = object()
        with self.assertRaisesRegex(ValueError, "unmodified RapidOCR"):
            use_exact_detector_preprocess(engine)
        class ChangedPreprocess(DetPreProcess):
            pass
        with self.assertRaisesRegex(ValueError, "RapidOCR 1.4.4 DetPreProcess"):
            ExactUint8DetectorPreprocess(ChangedPreprocess())


if __name__ == "__main__":
    unittest.main()
