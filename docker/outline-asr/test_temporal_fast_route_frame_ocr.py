import unittest
from unittest.mock import Mock

import cv2
import numpy as np

from temporal_fast_route_frame_ocr import TemporalFastRouteFrameOCR


def route_names(result):
    return [item["name"] if isinstance(item, dict) else item for item in result["routes"]]


def frame(value=0, *, subtitle=False, card=False):
    pixels = np.full((100, 100, 3), value, dtype=np.uint8)
    if subtitle:
        cv2.rectangle(pixels, (15, 62), (82, 72), (255, 255, 255), -1)
    if card:
        cv2.rectangle(pixels, (70, 12), (98, 28), (230, 230, 230), -1)
    return pixels


class TemporalRouteTests(unittest.TestCase):
    def test_stable_routes_are_reused_until_refresh_interval(self):
        engine = Mock(return_value=(
            [[[[10, 10], [30, 10], [30, 20], [10, 20]], "稳定字幕", 0.95]], None))
        recognizer = TemporalFastRouteFrameOCR(
            engine, probe_interval=100, card_interval=1,
            subtitle_refresh_slots=3, card_refresh_slots=3)
        for slot in range(4):
            result = recognizer.recognize(frame(subtitle=True, card=True), slot)
            if slot == 0:
                self.assertIn("full-frame-probe", route_names(result))
            if slot in (1, 2):
                self.assertIn("temporal-reuse-subtitle-band", route_names(result))
                self.assertIn("temporal-reuse-character-card-lane", route_names(result))
                self.assertEqual(result["metrics"]["detectorCalls"], 0)
            if slot == 3:
                self.assertEqual(result["metrics"]["intervalRefreshes"], 2)
        # First frame has full, subtitle, and card calls; slot 3 refreshes both.
        self.assertEqual(engine.call_count, 5)

    def test_subtitle_change_forces_only_changed_route(self):
        engine = Mock(return_value=(
            [[[[10, 10], [30, 10], [30, 20], [10, 20]], "稳定字幕", 0.95]], None))
        recognizer = TemporalFastRouteFrameOCR(
            engine, probe_interval=100, card_interval=1,
            subtitle_refresh_slots=5, card_refresh_slots=5)
        recognizer.recognize(frame(subtitle=True, card=True), 0)
        result = recognizer.recognize(frame(subtitle=False, card=True), 1)
        self.assertIn("subtitle-band", route_names(result))
        self.assertIn("temporal-reuse-character-card-lane", route_names(result))
        self.assertEqual(result["metrics"]["changeRefreshes"], 1)
        self.assertEqual(result["metrics"]["temporalReuse"], 1)

    def test_empty_cache_forces_next_sample_for_short_caption(self):
        engine = Mock(side_effect=[([], None), ([], None),
                                   ([[[[10, 10], [30, 10], [30, 20], [10, 20]],
                                      "短", 0.95]], None),
                                   ([], None)])
        recognizer = TemporalFastRouteFrameOCR(
            engine, probe_interval=100, card_interval=20,
            subtitle_refresh_slots=5, card_refresh_slots=5)
        recognizer.recognize(frame(), 0)
        result = recognizer.recognize(frame(), 1)
        self.assertIn("subtitle-band", route_names(result))
        self.assertEqual(result["metrics"]["temporalReuse"], 0)

    def test_short_cached_text_is_refreshed_for_replacement(self):
        engine = Mock(side_effect=[
            ([], None),
            ([[[[10, 10], [30, 10], [30, 20], [10, 20]], "81", 0.95]], None),
            ([], None),
            ([[[[10, 10], [30, 10], [30, 20], [10, 20]], "2877", 0.95]], None),
        ])
        recognizer = TemporalFastRouteFrameOCR(
            engine, probe_interval=100, card_interval=20,
            subtitle_refresh_slots=5, card_refresh_slots=5)
        recognizer.recognize(frame(), 0)
        first = recognizer.recognize(frame(), 1)
        self.assertEqual(first["detections"][0]["text"], "2877")
        second = recognizer.recognize(frame(), 2)
        self.assertEqual(second["detections"][0]["text"], "2877")
        self.assertEqual(second["detections"][0]["status"], "temporal-reuse")

    def test_probe_is_never_skipped_when_other_routes_are_stable(self):
        engine = Mock(return_value=(
            [[[[10, 10], [30, 10], [30, 20], [10, 20]], "稳定字幕", 0.95]], None))
        recognizer = TemporalFastRouteFrameOCR(
            engine, probe_interval=2, card_interval=1,
            subtitle_refresh_slots=5, card_refresh_slots=5)
        recognizer.recognize(frame(subtitle=True, card=True), 0)
        result = recognizer.recognize(frame(subtitle=True, card=True), 1)
        self.assertNotIn("full-frame-probe", route_names(result))
        result = recognizer.recognize(frame(subtitle=True, card=True), 2)
        self.assertIn("full-frame-probe", route_names(result))
        self.assertEqual(result["metrics"]["detectorCalls"], 1)

    def test_slots_must_be_strictly_increasing(self):
        recognizer = TemporalFastRouteFrameOCR(Mock(return_value=([], None)))
        recognizer.recognize(frame(), 1)
        with self.assertRaises(ValueError):
            recognizer.recognize(frame(), 1)


if __name__ == "__main__":
    unittest.main()
