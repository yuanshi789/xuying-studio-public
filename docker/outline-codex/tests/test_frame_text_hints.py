import base64
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frame_text_hints as hints
import media_tools as media
import name_evidence as names
from compact_evidence import evidence_id
from run_store import RunCancelled


class FrameTextHintTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.video_sha = "a" * 64
        self.profile = {"id": "ocr-v1", "modelSha256": "b" * 64, "version": "1"}
        self.image = self.root / "evidence" / "ep-1" / "frame-1000-aaaaaaaaaaaa.jpg"
        self.image.parent.mkdir(parents=True)
        from PIL import Image
        Image.new("RGB", (100, 100), "white").save(self.image, format="JPEG")
        self.frame = {"kind": "frame", "file": str(self.image), "episode": 1,
                      "videoSha256": self.video_sha, "timeSeconds": 1.0,
                      "sha256": media.sha256(self.image)}
        self.frame["evidenceId"] = evidence_id(self.frame)
        self.locations = [{"episode": 1, "videoSha256": self.video_sha, "segmentIndex": 1,
                          "cueKind": "self_introduction", "cue": "我叫", "frames": [self.frame]}]
        self.manifest = {"runDir": str(self.root), "videos": [{"episode": 1, "sha256": self.video_sha,
                                                                  "durationSeconds": 90}]}

    def response(self, *, lines=None, profile=None):
        return {"recognitionStatus": "unverified-ocr", "engineProfile": profile or self.profile,
                "frames": [{"id": self.frame["evidenceId"], "sha256": self.frame["sha256"],
                             "width": 100, "height": 100, "cropBox": [0, 72, 100, 100],
                             "lines": lines if lines is not None else [{"text": "姜月初", "confidence": 0.98,
                                                                          "box": [[1, 73], [90, 73], [90, 95], [1, 95]]}]}]}

    def run_process(self, argv, check, timeout):
        request = json.loads(Path(argv[-1]).read_text())
        self.assertEqual(set(request), {"frames"})
        self.assertNotIn("file", json.dumps(request))
        self.assertEqual(self.frame["evidenceId"], request["frames"][0]["id"])
        self.assertEqual(base64.b64encode(self.image.read_bytes()).decode(), request["frames"][0]["jpegBase64"])
        return json.dumps(self.response(), ensure_ascii=False).encode()

    def test_attaches_unverified_hint_and_writes_atomic_cache(self):
        with patch.object(hints, "profile", return_value=self.profile), patch.object(hints.media, "run_process", side_effect=self.run_process):
            result = hints.attach(self.manifest, 1, self.locations, lambda: None)
        self.assertEqual("姜月初", result[0]["frameTextHints"][0]["lines"][0]["text"])
        self.assertEqual("unverified-ocr", result[0]["frameTextHints"][0]["recognitionStatus"])
        caches = list((self.root / "evidence/ep-1").glob("ocr-text-hints-*.json"))
        self.assertEqual(1, len(caches))
        self.assertEqual(self.profile, json.loads(caches[0].read_text())["engineProfile"])

    def test_valid_cache_reused_when_engine_profile_same(self):
        with patch.object(hints, "profile", return_value=self.profile), patch.object(hints.media, "run_process", side_effect=self.run_process) as call:
            first = hints.attach(self.manifest, 1, self.locations, lambda: None)
            second = hints.attach(self.manifest, 1, self.locations, lambda: None)
        self.assertEqual(first, second)
        self.assertEqual(1, call.call_count)

    def test_profile_change_does_not_reuse_old_cache(self):
        newer = {**self.profile, "id": "ocr-v2"}
        with patch.object(hints, "profile", side_effect=[self.profile, newer]), patch.object(hints.media, "run_process", side_effect=self.run_process) as call:
            hints.attach(self.manifest, 1, self.locations, lambda: None)
            hints.attach(self.manifest, 1, self.locations, lambda: None)
        self.assertEqual(2, call.call_count)

    def test_bad_response_is_optional_and_does_not_write_cache(self):
        with patch.object(hints, "profile", return_value=self.profile), patch.object(hints.media, "run_process", return_value=b"{}"):
            result = hints.attach(self.manifest, 1, self.locations, lambda: None)
        self.assertNotIn("frameTextHints", result[0])
        self.assertEqual([], list((self.root / "evidence/ep-1").glob("ocr-text-hints-*.json")))

    def test_name_preparation_with_ocr_cache_keeps_real_frame_collection_and_resume_valid(self):
        # Exercise the production filesystem hand-off: real JPEG/sidecar and
        # subtitle files, real prepare/attach/collect functions. Only the OCR
        # network boundary is replaced with a source-bound response.
        sidecar = self.image.with_suffix(".json")
        media.write_json(sidecar, self.frame)
        sidecar_sha = media.sha256(sidecar)
        subtitle = self.image.parent / "subtitle-input.json"
        payload = {"episode": 1, "videoSha256": self.video_sha,
                   "segments": [{"start": 0.5, "end": 1.5, "text": "这是北辰王朝"}]}
        media.write_json(subtitle, payload)
        document = {"kind": "subtitle", "file": str(subtitle), "sha256": media.sha256(subtitle),
                    "episode": 1, "data": payload}
        self.assertEqual([self.frame], media.collect_frames(self.root, self.manifest))
        with patch.object(hints, "profile", return_value=self.profile), patch.object(
                hints.media, "run_process", side_effect=self.run_process) as request:
            first = names.prepare(self.manifest, 1, [document], lambda: None)
            self.assertEqual("unverified-ocr", first[0]["frameTextHints"][0]["recognitionStatus"])
            self.assertEqual([self.frame], media.collect_frames(self.root, self.manifest))
            second = names.prepare(self.manifest, 1, [document], lambda: None)
            self.assertEqual(first, second)
            self.assertEqual(1, request.call_count)
        self.assertEqual([self.frame], media.collect_frames(self.root, self.manifest))
        self.assertEqual(sidecar_sha, media.sha256(sidecar))
        self.assertEqual(1, len(list(self.image.parent.glob("ocr-text-hints-*.json"))))
        self.assertEqual([], list(self.image.parent.glob("frame-text-hints-*.json")))

    def test_cancellation_is_not_swallowed(self):
        def stop(_check):
            raise RunCancelled("stop")
        with patch.object(hints, "profile", side_effect=stop):
            with self.assertRaises(RunCancelled):
                hints.attach(self.manifest, 1, self.locations, lambda: None)

    def test_ten_frames_are_rejected_before_network(self):
        frames = [{**self.frame, "evidenceId": f"frame:1:abc:{i}"} for i in range(10)]
        locations = [{**self.locations[0], "frames": frames}]
        with patch.object(hints, "profile", return_value=self.profile), patch.object(hints.media, "run_process") as call:
            result = hints.attach(self.manifest, 1, locations, lambda: None)
        self.assertNotIn("frameTextHints", result[0])
        call.assert_not_called()


if __name__ == "__main__":
    unittest.main()
