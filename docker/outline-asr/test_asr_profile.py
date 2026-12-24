"""Recognition diagnostics and configuration identity without running Whisper."""
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import HTTPException
import app as sidecar
from test_app import Request, invoke, upload


class ASRProfileTests(unittest.TestCase):
    def transcribe(self, segments, after_vad):
        def generated():
            yield from segments
        with patch.object(sidecar, "model") as model:
            model.transcribe.return_value = (generated(), SimpleNamespace(language="zh", duration_after_vad=after_vad))
            return invoke(Request(), upload())

    def test_empty_vad_and_empty_decoder_outputs_are_both_uncertain_but_distinguishable(self):
        for after_vad, reason in [(0, "vad_removed_all_audio"), (0.75, "no_text_after_vad")]:
            with self.subTest(after_vad=after_vad):
                result = self.transcribe([], after_vad)
                self.assertEqual("uncertain", result["recognitionStatus"])
                self.assertEqual(reason, result["emptyReason"])
                self.assertEqual(after_vad, result["durationAfterVad"])
                self.assertEqual(1, result["duration"])
                self.assertEqual([], result["segments"])
                self.assertEqual(sidecar.recognition_profile(), result["profile"])

    def test_whitespace_is_not_reported_as_recognized_speech(self):
        result = self.transcribe([SimpleNamespace(start=0, end=1, text=" \n ")], 1)
        self.assertEqual("uncertain", result["recognitionStatus"])
        self.assertEqual("no_text_after_vad", result["emptyReason"])

    def test_recognized_text_retains_vad_and_available_segment_diagnostics(self):
        result = self.transcribe([SimpleNamespace(start=0.2, end=0.9, text=" 老夫人 ",
            avg_logprob=-0.2, no_speech_prob=0.15, compression_ratio=1.3)], 0.8)
        self.assertEqual("text_detected", result["recognitionStatus"])
        self.assertIsNone(result["emptyReason"])
        self.assertEqual(0.8, result["durationAfterVad"])
        self.assertEqual({"start": 0.2, "end": 0.9, "text": "老夫人", "avgLogProbability": -0.2,
                          "noSpeechProbability": 0.15, "compressionRatio": 1.3}, result["segments"][0])

    def test_boundary_tail_is_clipped_or_discarded_with_explicit_diagnostics(self):
        result = self.transcribe([
            SimpleNamespace(start=0.2, end=1.2, text="保留的对白"),
            SimpleNamespace(start=1.4, end=2.0, text="越界重复"),
        ], 0.8)
        self.assertEqual(1, len(result["segments"]))
        self.assertEqual({"start": 0.2, "end": 1.0, "text": "保留的对白"}, result["segments"][0])
        self.assertEqual({"clippedEndCount": 1, "discardedStartOutsideCount": 1}, result["segmentDiagnostics"])

    def test_invalid_cross_zero_nan_and_reversed_boundaries_fail_closed(self):
        invalid = [
            SimpleNamespace(start=-0.1, end=0.5, text="跨零"),
            SimpleNamespace(start=float("nan"), end=0.5, text="非数"),
            SimpleNamespace(start=0.8, end=0.7, text="倒序"),
            SimpleNamespace(start=1.4, end=1.0, text="越界倒序也不接受"),
        ]
        for segment in invalid:
            with self.subTest(segment=segment), self.assertRaises(HTTPException) as caught:
                self.transcribe([segment], 0.8)
            self.assertEqual(502, caught.exception.status_code)

    def test_missing_segment_text_fails_closed(self):
        with self.assertRaises(HTTPException) as caught:
            self.transcribe([SimpleNamespace(start=0, end=0.5, text=None)], 0.8)
        self.assertEqual(502, caught.exception.status_code)

    def test_only_outside_speech_stays_uncertain_instead_of_claiming_no_dialogue(self):
        result = self.transcribe([SimpleNamespace(start=1.4, end=2.0, text="越界")], 0.8)
        self.assertEqual([], result["segments"])
        self.assertEqual("uncertain", result["recognitionStatus"])
        self.assertEqual({"clippedEndCount": 0, "discardedStartOutsideCount": 1}, result["segmentDiagnostics"])

    def test_missing_or_invalid_vad_diagnostics_fail_instead_of_claiming_silence(self):
        for value in (None, -1, float("nan"), float("inf"), True, 2):
            with self.subTest(value=value), self.assertRaises(HTTPException) as caught:
                self.transcribe([], value)
            self.assertEqual(502, caught.exception.status_code)

    def test_profile_changes_for_model_revision_options_and_engine_version(self):
        original = sidecar.recognition_profile()
        changes = {"MODEL_NAME": "medium", "MODEL_REVISION": "new-revision",
                   "ASR_PROFILE_VERSION": "whisper-asr-v3"}
        for name, value in changes.items():
            with self.subTest(name=name), patch.object(sidecar, name, value):
                self.assertNotEqual(original["id"], sidecar.recognition_profile()["id"])
        options = deepcopy(sidecar.TRANSCRIBE_OPTIONS)
        options["vad_parameters"]["min_silence_duration_ms"] = 300
        with patch.object(sidecar, "TRANSCRIBE_OPTIONS", options):
            self.assertNotEqual(original["id"], sidecar.recognition_profile()["id"])
        with patch.object(sidecar, "version", return_value="new-engine-version"):
            self.assertNotEqual(original["id"], sidecar.recognition_profile()["id"])
        self.assertEqual(original, sidecar.recognition_profile())

    def test_health_profile_matches_transcription_and_options_used(self):
        with patch.object(sidecar, "model") as model:
            model.transcribe.return_value = ((row for row in ()), SimpleNamespace(language="zh", duration_after_vad=0))
            health = sidecar.health()
            result = invoke(Request(), upload())
            self.assertEqual(health["profile"], result["profile"])
            self.assertEqual(health["profile"]["options"], model.transcribe.call_args.kwargs)

    def test_profile_change_between_lookup_and_post_does_not_run_inference(self):
        request, file = Request(), upload()
        request.headers = {"x-outline-asr-profile": "0" * 64}
        with patch.object(sidecar, "model") as model:
            with self.assertRaises(HTTPException) as caught:
                invoke(request, file)
            self.assertEqual(409, caught.exception.status_code)
            model.transcribe.assert_not_called()
        self.assertTrue(file.file.closed)


if __name__ == "__main__":
    unittest.main()
