"""Current GPT source admission rejects MP4 claims and unbound local media."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
import native_video_evidence as native
import validation as v
from gpt_local_media_test_support import call_receipt


class GptLocalMediaReceiptAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.video = {'episode': 1, 'sha256': 'a' * 64, 'sizeBytes': 100, 'durationSeconds': 10.0}
        self.call = call_receipt(self.video, {'episode': 1}, directory=self.directory.name, audio=True)

    def test_current_call_admitted_and_retired_source_modes_rejected(self):
        self.assertEqual(native.validate_call(self.call, self.video), self.call)
        for fields in ({'model': 'gemini-3.1-pro-low', 'effort': 'provider_default'}, {'videoIncluded': True},
                {'derivedMediaIncluded': False}, {'audioTrackIncluded': False},
                {'completeVideoSubmitted': False}, {'finishReason': 'STOP'},
                {'transport': 'gemini-native-video'}, {'localFramesExtracted': 0},
                {'sourceReadMode': 'complete-original-mp4-with-audio'}, {'providerWindowVerified': True},
                {'windowSelection': 'provider_trimmed'}, {'providerSamplingVerified': True},
                {'sourceFrames': []}, {'subtitleSources': []}, {'subtitleSegments': []},
                {'quiescent': False}, {'httpRequests': 2}, {'responseSHA256Scope': 'result-object'}):
            with self.subTest(fields=fields), self.assertRaises(v.InvalidOutput):
                native.validate_call({**self.call, **fields}, self.video)

    def test_response_bytes_and_video_binding_cannot_be_replaced(self):
        for key, value in (('videoSHA256', 'b' * 64), ('videoBytes', 99), ('episode', 2),
                ('durationSeconds', 20.0), ('responseSHA256', self.call['resultSHA256'])):
            changed = {**deepcopy(self.call), key: value}
            with self.subTest(key=key), self.assertRaises(v.InvalidOutput):
                native.validate_call(changed, self.video)
        changed = deepcopy(self.call)
        changed['responseDiagnostics']['completedResponseParsed'] = False
        with self.assertRaises(v.InvalidOutput):
            native.validate_call(changed, self.video)

    def test_actual_frames_are_bound_to_authorized_windows_and_original_duration(self):
        focused = call_receipt(self.video, {'episode': 1}, directory=self.directory.name,
                               windows=[{'start': 1.0, 'end': 2.0}])
        self.assertEqual(native.validate_call(focused, self.video), focused)
        self.assertEqual(focused['sourceFrames'][0]['timeSeconds'], 1.5)
        self.assertNotIn('sourceVideoObservations', focused)
        for windows in ([], [{'start': -1, 'end': 2}], [{'start': 9, 'end': 11}],
                [{'start': 0, 'end': 5}, {'start': 4, 'end': 6}]):
            with self.subTest(windows=windows), self.assertRaises(v.InvalidOutput):
                native.validate_call({**focused, 'authorizedWindows': windows}, self.video)

    def test_gemini_observations_cannot_replace_actual_frame_and_asr_bytes(self):
        forged = deepcopy(self.call)
        forged['sourceVideoObservations'] = []
        with self.assertRaisesRegex(v.InvalidOutput, '完整MP4'):
            native.validate_call(forged, self.video)

if __name__ == '__main__':
    unittest.main()
