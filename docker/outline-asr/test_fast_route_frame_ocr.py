import unittest
from unittest.mock import Mock

import numpy as np

from fast_route_frame_ocr import FastRouteFrameOCR


class FastRouteTests(unittest.TestCase):
    def test_route_boxes_and_original_coordinates_are_preserved(self):
        engine = Mock()
        engine.side_effect = [
            ([[[[10, 20], [200, 20], [200, 50], [10, 50]], "字幕", 0.95]], None),
            ([[[[2, 10], [40, 10], [40, 80], [2, 80]], "SyntheticCharacter", 0.9]], None),
            ([], None),
        ]
        recognizer = FastRouteFrameOCR(engine, probe_interval=20)
        pixels = np.zeros((1000, 500, 3), dtype=np.uint8)
        result = recognizer.recognize(pixels, 0)
        self.assertEqual([route["name"] for route in result["routes"]],
                         ["subtitle-band", "character-card-lane", "full-frame-probe"])
        self.assertEqual(result["detections"][0]["text"], "字幕")
        self.assertEqual(result["detections"][0]["bboxXYXY"], [10.0, 560.0, 200.0, 590.0])
        self.assertEqual(result["detections"][1]["text"], "SyntheticCharacter")
        self.assertEqual(result["detections"][1]["bboxXYXY"], [322.0, 110.0, 360.0, 180.0])

    def test_every_slot_gets_dialogue_and_card_routes_but_probe_is_periodic(self):
        engine = Mock(return_value=([], None))
        recognizer = FastRouteFrameOCR(engine, probe_interval=3, card_interval=2)
        pixels = np.zeros((100, 100, 3), dtype=np.uint8)
        for slot in range(5):
            result = recognizer.recognize(pixels, slot)
            names = [route["name"] for route in result["routes"]]
            self.assertIn("subtitle-band", names)
            self.assertEqual("character-card-lane" in names, slot % 2 == 0)
            self.assertEqual("full-frame-probe" in names, slot in (0, 3))
        self.assertEqual(engine.call_count, 5 + 3 + 2)

    def test_slots_are_monotonic(self):
        recognizer = FastRouteFrameOCR(Mock(return_value=([], None)))
        pixels = np.zeros((10, 10, 3), dtype=np.uint8)
        recognizer.recognize(pixels, 2)
        with self.assertRaises(ValueError):
            recognizer.recognize(pixels, 2)


if __name__ == "__main__":
    unittest.main()
