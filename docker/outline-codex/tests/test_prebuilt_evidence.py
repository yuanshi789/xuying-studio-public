import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import prebuilt_evidence as packed


def frame(episode, stamp, suffix="a"):
    return {"file": f"/run/evidence/ep-{episode}/frame-{stamp}-{suffix}.jpg",
            "episode": episode, "timeSeconds": stamp, "videoSha256": f"{episode:x}" * 64}


class PrebuiltEvidenceTests(unittest.TestCase):
    def test_default_off_preserves_existing_image_order(self):
        base = ["overview-1.jpg", "tail-1.jpg", "overview-1.jpg"]
        frames = [frame(1, 0), frame(1, 10), frame(1, 20)]
        self.assertEqual(base, packed.pack_images(base, frames, experiment=False))

    def test_opt_in_appends_evenly_spaced_native_frames_after_base(self):
        base = ["overview-1.jpg", "/run/evidence/ep-1/frame-0-a.jpg"]
        frames = [frame(1, stamp) for stamp in (20, 0, 10, 30, 40)]
        result = packed.pack_images(base, frames, experiment=True, count=3,
                                    episode=1, video_sha256="1" * 64)
        self.assertEqual(base + [
            "/run/evidence/ep-1/frame-20-a.jpg",
            "/run/evidence/ep-1/frame-40-a.jpg",
        ], result)
        self.assertEqual(len(result), len(set(result)))

    def test_episode_and_video_binding_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "集号"):
            packed.pack_images([], [frame(2, 1)], experiment=True, episode=1)
        with self.assertRaisesRegex(ValueError, "视频SHA"):
            packed.pack_images([], [frame(1, 1)], experiment=True, episode=1,
                               video_sha256="different")

    def test_environment_switch_and_count_are_bounded(self):
        old = dict(os.environ)
        try:
            os.environ[packed.ENABLE_ENV] = "1"
            os.environ[packed.COUNT_ENV] = "4"
            self.assertTrue(packed.enabled())
            self.assertEqual(4, packed.configured_count())
            os.environ[packed.COUNT_ENV] = "7"
            with self.assertRaises(ValueError):
                packed.configured_count()
        finally:
            os.environ.clear(); os.environ.update(old)


if __name__ == "__main__":
    unittest.main()

