"""Changing ASR configuration never reuses an old empty transcription cache."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import media_tools as media
from asr_fixtures import profile, response
from run_store import RunCancelled


class ASRProfileCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.video = self.root / "video.mp4"
        self.video.write_bytes(b"original video")
        self.work = self.root / "work"
        self.work.mkdir()
        stat = self.video.stat()
        self.manifest = {"sourceRoot": str(self.root), "runDir": str(self.work), "videos": [
            {"episode": 2, "path": str(self.video), "sha256": media.sha256(self.video),
             "sourceStat": [stat.st_size, stat.st_mtime_ns], "durationSeconds": 139.158,
             "hasAudio": True}]}
        self.request = {"episode": 2, "videoSha256": media.sha256(self.video), "start": 119.158, "end": 139.158}
        self.profile = profile()
        self.responses, self.posts = [], []
        self.lookups = 0

    def process(self, argv, check, timeout=180):
        check()
        if "_asr-profile" in argv:
            self.lookups += 1
            return json.dumps(self.profile).encode()
        if argv[0] == "ffmpeg":
            Path(argv[-1]).write_bytes(b"audio fixture")
            return b""
        self.assertIn("_asr-http", argv)
        self.assertEqual(self.profile["id"], argv[argv.index("--profile-id") + 1])
        self.posts.append(argv)
        self.assertTrue(self.responses, "unexpected ASR inference")
        return json.dumps(self.responses.pop(0)).encode()

    def transcribe(self):
        with patch.object(media, "run_process", side_effect=self.process):
            return media.transcribe_segment(self.manifest, self.request, lambda: None)

    def test_same_profile_reuses_empty_cache_but_changed_profile_retranscribes(self):
        self.responses = [response([], 20, self.profile, after_vad=0)]
        first = self.transcribe()
        original = Path(first["file"]).read_bytes()
        self.assertEqual("uncertain", first["data"]["recognitionStatus"])
        self.assertEqual("vad_removed_all_audio", first["data"]["emptyReason"])
        self.assertEqual(first, self.transcribe())
        self.assertEqual(1, len(self.posts))
        self.profile = profile("fixture-v2")
        self.responses = [response([{"start": 15, "end": 17, "text": "老夫人您怎么来了"}], 20, self.profile)]
        second = self.transcribe()
        self.assertNotEqual(first["file"], second["file"])
        self.assertEqual("text_detected", second["data"]["recognitionStatus"])
        self.assertEqual(2, len(self.posts))
        self.assertEqual(3, self.lookups)
        self.assertEqual(original, Path(first["file"]).read_bytes())

    def test_legacy_cache_is_preserved_but_not_reused_as_current_profile(self):
        request = self.request
        stamp = hashlib.sha256(json.dumps([request["videoSha256"], request["start"], request["end"]],
                                          separators=(",", ":")).encode()).hexdigest()[:24]
        legacy = self.work / "evidence" / "ep-2" / f"subtitle-{stamp}.json"
        media.write_json(legacy, {**request, "source": "asr", "segments": []})
        original = legacy.read_bytes()
        self.responses = [response([], 20, self.profile, after_vad=15)]
        current = self.transcribe()
        self.assertNotEqual(str(legacy), current["file"])
        self.assertEqual(original, legacy.read_bytes())
        self.assertEqual(1, len(self.posts))
        self.assertEqual("no_text_after_vad", current["data"]["emptyReason"])
        self.assertEqual(2, len(media.collect_subtitles(self.work, self.manifest)))

    def test_configuration_race_or_missing_metadata_never_creates_cache(self):
        valid = response([], 20, self.profile, after_vad=0)
        variants = []
        wrong_profile = deepcopy(valid); wrong_profile["profile"] = profile("changed-during-post")
        variants.append(wrong_profile)
        for field in ("profile", "durationAfterVad", "segments", "recognitionStatus"):
            missing = deepcopy(valid); missing.pop(field)
            variants.append(missing)
        invalid_status = deepcopy(valid); invalid_status["recognitionStatus"] = "text_detected"
        variants.append(invalid_status)
        for data in variants:
            self.responses = [data]
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.transcribe()
            self.assertFalse(list(self.work.rglob("subtitle-*.json")))
            self.assertFalse(list(self.work.rglob("*.wav")))

    def test_cache_cannot_claim_another_profile_or_drop_diagnostics(self):
        self.responses = [response([], 20, self.profile, after_vad=15)]
        item = self.transcribe()
        path = Path(item["file"])
        for field, value in (("profile", profile("other")), ("durationAfterVad", None)):
            bad = deepcopy(item["data"]); bad[field] = value
            media.write_json(path, bad)
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.transcribe()
        self.assertEqual(1, len(self.posts))

    def test_segment_diagnostics_survive_absolute_time_conversion(self):
        segments = [{"start": 15, "end": 17, "text": "老夫人", "avgLogProbability": -0.3,
                     "noSpeechProbability": 0.1, "compressionRatio": 1.5}]
        self.responses = [response(segments, 19.999, self.profile, after_vad=2.5)]
        result = self.transcribe()["data"]
        self.assertEqual(19.999, result["duration"])
        self.assertEqual(2.5, result["durationAfterVad"])
        expected = {**segments[0], "start": 134.158, "end": 136.158}
        self.assertEqual(expected, result["segments"][0])

    def test_cancelled_profile_lookup_does_not_start_transcription_or_create_cache(self):
        with patch.object(media, "run_process", side_effect=RunCancelled()) as process:
            with self.assertRaises(RunCancelled):
                media.transcribe_segment(self.manifest, self.request, lambda: None)
        self.assertIn("_asr-profile", process.call_args.args[0])
        self.assertEqual(10, process.call_args.kwargs["timeout"])
        self.assertFalse(list(self.work.rglob("*.wav")))
        self.assertFalse(list(self.work.rglob("subtitle-*.json")))

    def test_boundary_diagnostics_are_preserved_and_require_visual_check(self):
        self.profile = profile("whisper-asr-v3-boundary")
        data = response([{"start": 15, "end": 20, "text": "片内内容"}], 20, self.profile)
        data["segmentDiagnostics"] = {"clippedEndCount": 1, "discardedStartOutsideCount": 3}
        self.responses = [data]
        item = self.transcribe()
        self.assertEqual(data["segmentDiagnostics"], item["data"]["segmentDiagnostics"])
        self.assertEqual({"start": 119.158, "end": 139.158},
                         media.asr_boundary_window(item["data"], 139.158))
        self.assertEqual(item, self.transcribe())
        self.assertEqual(1, len(self.posts))

    def test_boundary_profile_missing_or_forged_diagnostics_is_not_cached(self):
        self.profile = profile("whisper-asr-v3-boundary")
        for diagnostic in (None, {}, {"clippedEndCount": -1, "discardedStartOutsideCount": 0},
                           {"clippedEndCount": True, "discardedStartOutsideCount": 0}):
            data = response([], 20, self.profile)
            if diagnostic is not None:
                data["segmentDiagnostics"] = diagnostic
            self.responses = [data]
            with self.subTest(diagnostic=diagnostic), self.assertRaisesRegex(ValueError, "边界诊断"):
                self.transcribe()
            self.assertFalse(list(self.work.rglob("subtitle-*.json")))

    def test_legacy_health_response_requires_upgrade_instead_of_using_legacy_cache(self):
        http = MagicMock()
        http.__enter__.return_value.read.return_value = b'{"ready":true,"model":"small"}'
        with patch.object(media.urllib.request, "urlopen", return_value=http):
            with self.assertRaisesRegex(ValueError, "升级ASR"):
                media.asr_profile_http()

    def test_health_validates_profile_hash(self):
        http = MagicMock()
        http.__enter__.return_value.read.return_value = json.dumps({"ready": True, "profile": self.profile}).encode()
        with patch.object(media.urllib.request, "urlopen", return_value=http):
            self.assertEqual(self.profile, media.asr_profile_http())
            changed = deepcopy(self.profile); changed["options"]["vad_filter"] = False
            http.__enter__.return_value.read.return_value = json.dumps({"ready": True, "profile": changed}).encode()
            with self.assertRaisesRegex(ValueError, "配置校验"):
                media.asr_profile_http()

    def test_post_binds_profile_header_without_changing_audio(self):
        audio = self.root / "audio.wav"; audio.write_bytes(b"RIFF fixture")
        http = MagicMock()
        http.__enter__.return_value.read.return_value = b'{"segments":[]}'
        with patch.object(media.urllib.request, "urlopen", return_value=http) as opener:
            media.asr_http(audio, self.profile["id"])
        request = opener.call_args.args[0]
        self.assertEqual(self.profile["id"], request.get_header("X-outline-asr-profile"))
        self.assertIn(b"RIFF fixture", request.data)
        self.assertTrue(request.full_url.endswith("/transcribe"))


if __name__ == "__main__":
    unittest.main()
