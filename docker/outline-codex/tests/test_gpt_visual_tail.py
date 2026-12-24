"""Real FFmpeg regression for an audio/container tail after the last video frame."""
from copy import deepcopy
import json
from pathlib import Path
import shutil
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))

from PIL import Image
from compact_evidence import evidence_id
import media_tools as media
import native_gpt_media_transport as transport
from run_store import RunnerError
from asr_fixtures import profile


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "real FFmpeg/ffprobe required")
class GptVisualTailTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.root = Path(cls.directory.name)
        cls.source = cls.root / "longer-audio.mp4"
        media.run_process(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
            "testsrc=size=64x64:rate=25:duration=1", "-f", "lavfi", "-i",
            "sine=frequency=440:sample_rate=44100:duration=1.6", "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", "mjpeg", "-pix_fmt", "yuvj420p", "-q:v", "2", "-c:a", "aac", "-y", str(cls.source)], lambda: None, 30)
        cls.probe = media.probe_video(cls.source, lambda: None)
        cls.source_sha = media.sha256(cls.source)

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def setUp(self):
        self.work = self.root / self._testMethodName
        self.work.mkdir()
        stat = self.source.stat()
        self.video = {"episode": 1, "path": str(self.source), "sha256": self.source_sha,
            "sizeBytes": stat.st_size, "sourceStat": [stat.st_size, stat.st_mtime_ns], **deepcopy(self.probe)}
        self.manifest = {"sourceRoot": str(self.root), "runDir": str(self.work), "videos": [self.video]}

    def client(self):
        context = SimpleNamespace(request={"model": "gpt-6.1-sol", "effort": "max"},
            execution_id="no-http-media-test", require_active=lambda: None, run_dir=self.work)
        with patch.object(transport, "DirectReviewClient") as direct:
            instance = transport.NativeGptMediaClient(context, manifest=self.manifest, video=self.video,
                stage_deadline=time.monotonic() + 30)
        self.direct = direct.return_value
        return instance

    def full_asr_cache(self, manifest, episode, check, **kwargs):
        end = self.video["durationSeconds"]
        payload = {"episode": 1, "videoSha256": self.source_sha, "start": 0.0, "end": end,
            "profile": profile(), "recognitionStatus": "text_detected", "emptyReason": None,
            "segments": [{"start": 1.2, "end": min(1.5, end), "text": "fixture audio-only tail"}]}
        path = self.work / "complete-audio-asr.json"
        path.write_text(json.dumps(payload, ensure_ascii=False))
        record = {"kind": "subtitle", "file": str(path), "sha256": media.sha256(path),
                  "episode": 1, "data": payload}
        record["segmentIds"] = [evidence_id(record, segment_index=0)]
        return {"evidence": [record], "coverage": {"hasAudio": True,
            "requestedWindows": [{"start": 0.0, "end": end}], "tailCoverageUncertain": False}}

    def test_probe_records_actual_tail_pts_without_shortening_audio_or_container(self):
        self.assertGreater(self.probe["durationSeconds"], 1.5)
        self.assertAlmostEqual(self.probe["videoStreamDurationSeconds"], 1.0, places=3)
        self.assertAlmostEqual(self.probe["videoLastFrameSeconds"], 0.960, places=3)
        self.assertEqual(self.probe["videoAverageFrameRate"], "25/1")
        self.assertEqual(self.probe["videoFrameTimelineSource"], "ffprobe-decoded-tail-pts-v1")
        self.assertLess(self.probe["videoLastFrameSeconds"], self.probe["durationSeconds"])
        self.assertEqual(media.sha256(self.source), self.source_sha)

    def test_actual_prepare_extracts_decodable_pngs_and_keeps_entire_audio_asr_window(self):
        instance = self.client()
        with patch.object(transport.media, "prefetch_subtitles", side_effect=self.full_asr_cache) as prefetch:
            prepared = instance._prepare()
        prefetch.assert_called_once()
        self.assertTrue(prepared["frames"])
        self.assertLessEqual(len(prepared["frames"]), 12)
        self.assertEqual(max(frame["timeSeconds"] for frame in prepared["frames"]), 0.960)
        for frame in prepared["frames"]:
            self.assertEqual(frame["sha256"], media.sha256(Path(frame["path"])))
            with Image.open(frame["path"]) as image:
                image.verify()
        self.assertEqual(prepared["authorizedWindows"], [{"start": 0.0, "end": self.probe["durationSeconds"]}])
        self.assertEqual(prepared["subtitleMaterial"]["sources"][0]["end"], self.probe["durationSeconds"])
        self.assertGreater(prepared["subtitles"][0]["end"], self.probe["videoLastFrameSeconds"])
        self.assertFalse(prepared["subtitleMaterial"]["truncated"])
        self.direct.ask.assert_not_called()
        self.assertEqual(media.sha256(self.source), self.source_sha)

    def test_ffmpeg_exit_zero_without_image_is_structured_error_and_keeps_source(self):
        stamp = self.video["durationSeconds"] - .001
        with self.assertRaises(RunnerError) as failure:
            media.extract_frame(self.manifest, 1, stamp, lambda: None, _budget_reserved=True)
        self.assertEqual(failure.exception.code, "NO_VIDEO_FRAME")
        self.assertNotIsInstance(failure.exception, FileNotFoundError)
        self.assertFalse(list(self.work.rglob("frame-*.jpg")))
        self.assertFalse(list(self.work.rglob("frame-*.json")))
        self.assertEqual(media.sha256(self.source), self.source_sha)

    def test_audio_only_risk_window_fails_explicitly_without_expansion_or_asr_call(self):
        instance = self.client()
        windows = [{"start": 1.1, "end": 1.3}]
        with patch.object(transport.media, "prefetch_subtitles") as prefetch, \
                patch.object(transport.media, "transcribe_segment") as transcribe:
            with self.assertRaises(RunnerError) as failure:
                instance._prepare(windows, windows)
        self.assertEqual(failure.exception.code, "NO_VISUAL_SOURCE_IN_WINDOW")
        prefetch.assert_not_called()
        transcribe.assert_not_called()
        self.assertEqual(windows, [{"start": 1.1, "end": 1.3}])
        self.direct.ask.assert_not_called()

    def test_submillisecond_measured_last_frame_cannot_round_seek_past_visual_end(self):
        times = transport._times(10.0, visual_end=9.983667)
        self.assertEqual(times[-1], 9.983)
        self.assertTrue(all(round(stamp * 1000) / 1000 <= 9.983667 for stamp in times))
        with self.assertRaises(RunnerError):
            transport._times(10.0, [{"start": 9.9838, "end": 9.984}], visual_end=9.983667)

    def test_narrow_risk_focus_keeps_actual_visual_points_with_full_media_authorization(self):
        duration = self.probe["durationSeconds"]
        scope = [{"start": 0.0, "end": duration}]
        risk = [{"start": .900, "end": 1.1}]
        points = transport._times(duration, scope, risk,
            visual_start=self.probe["videoFirstFrameSeconds"], visual_end=self.probe["videoLastFrameSeconds"])
        self.assertTrue(any(.900 <= point <= .960 for point in points))
        self.assertLessEqual(max(points), .960)
        self.assertEqual(scope, [{"start": 0.0, "end": duration}])
        self.assertEqual(risk, [{"start": .900, "end": 1.1}])


if __name__ == "__main__":
    unittest.main(verbosity=2)
