"""OCR sidecars cannot become video evidence or hide corrupt video frames."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import media_tools as media


class FrameRegistrySeparationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.directory = self.root / 'evidence/ep-1'
        self.directory.mkdir(parents=True)
        self.image = self.directory / 'frame-1000-aaaaaaaaaaaa.jpg'
        from PIL import Image
        Image.new('RGB', (80, 80), 'white').save(self.image, format='JPEG')
        self.manifest = {'videos': [{'episode': 1, 'sha256': 'a' * 64, 'durationSeconds': 30}]}
        self.frame = {'kind': 'frame', 'file': str(self.image), 'episode': 1,
                      'videoSha256': 'a' * 64, 'timeSeconds': 1.0, 'sha256': media.sha256(self.image)}
        media.write_json(self.image.with_suffix('.json'), self.frame)
        self.cache = self.directory / ('frame-text-hints-' + 'b' * 32 + '.json')
        media.write_json(self.cache, {'recognitionStatus': 'unverified-ocr', 'frames': []})

    def test_legacy_ocr_cache_preserved_and_not_registered_as_image_evidence(self):
        raw = self.cache.read_bytes()
        frames = media.collect_frames(self.root, self.manifest)
        self.assertEqual([str(self.image)], [row['file'] for row in frames])
        self.assertEqual(raw, self.cache.read_bytes())

    def test_ocr_cache_does_not_hide_tampered_registered_image(self):
        self.image.write_bytes(b'changed source image')
        with self.assertRaisesRegex(ValueError, '画面证据校验失败'):
            media.collect_frames(self.root, self.manifest)

    def test_unrecognized_frame_sidecar_remains_a_hard_failure(self):
        media.write_json(self.directory / 'frame-broken.json', {'kind': 'frame'})
        with self.assertRaises(ValueError):
            media.collect_frames(self.root, self.manifest)


if __name__ == '__main__':
    unittest.main()
