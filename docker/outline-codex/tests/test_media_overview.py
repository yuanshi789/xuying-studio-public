import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import media_tools as media
from compact_evidence import evidence_id


class OverviewEvidenceTests(unittest.TestCase):
    def test_regenerating_overview_preserves_native_evidence_and_citations(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            manifest = {"runDir": str(root), "videos": [{"episode": 1, "durationSeconds": 150,
                        "width": 720, "height": 1280, "sha256": "a" * 64}]}

            def extract(_manifest, episode, seconds, _check):
                target = root / "evidence" / f"ep-{episode}" / f"frame-{int(seconds * 1000)}-fixture.jpg"
                target.parent.mkdir(parents=True, exist_ok=True)
                if not target.exists():
                    Image.new("RGB", (720, 1280), "navy").save(target)
                record = {"kind": "frame", "file": str(target), "sha256": media.sha256(target),
                          "episode": episode, "timeSeconds": seconds, "videoSha256": "a" * 64}
                record["evidenceId"] = evidence_id(record)
                media.write_json(target.with_suffix(".json"), record)
                return record

            with patch.object(media, "extract_frame", side_effect=extract):
                first = media.initial_overview(manifest, 1, lambda: None)
                # A saved review may cite any navigation frame, including one
                # outside the first/middle/last subset sent as initial images.
                citation = first["frames"][1]
                before = Path(citation["file"]).read_bytes()
                media.initial_overview(manifest, 1, lambda: None)
            self.assertEqual(before, Path(citation["file"]).read_bytes())
            registered = media.collect_frames(root, manifest)
            self.assertIn(citation, registered)
            self.assertEqual(citation, json.loads(Path(citation["file"]).with_suffix(".json").read_text()))
            with Image.open(first["overview"]) as overview:
                self.assertGreater(overview.height, overview.width)


if __name__ == "__main__":
    unittest.main()
