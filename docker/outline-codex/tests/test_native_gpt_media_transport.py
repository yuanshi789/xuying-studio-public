"""Local media provenance, non-truncation and bounded supplement tests; no API calls."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parents[1]))

from PIL import Image
import native_gpt_media_transport as transport
from run_store import RunnerError
import validation as v


class SamplingTests(unittest.TestCase):
    def test_frame_limit_and_real_video_end_for_short_and_long_sources(self):
        for duration in (0.0001, 0.001, 0.01, 0.1, 1.0, 49.5, 144.0, 7200.1):
            with self.subTest(duration=duration):
                times = transport._times(duration)
                self.assertTrue(times)
                self.assertLessEqual(len(times), transport.MAX_FRAMES)
                self.assertEqual(times, sorted(set(times)))
                self.assertTrue(all(0 <= stamp < duration for stamp in times))
        self.assertEqual(len(transport._times(144.0)), 12)
        self.assertEqual(transport._times(144.0)[-1], 143.999)

    def test_supplement_frames_never_leave_the_explicit_windows(self):
        windows = [{'start': 2.1234, 'end': 3.2}, {'start': 90.0, 'end': 100.0}]
        times = transport._times(120.0, windows)
        self.assertLessEqual(len(times), transport.MAX_FRAMES)
        for window in windows:
            self.assertTrue(any(window['start'] <= stamp <= window['end'] for stamp in times))
        self.assertTrue(all(any(row['start'] <= stamp <= row['end'] for row in windows) for stamp in times))
        self.assertNotIn(0.0, times)

    def test_overlap_merges_without_expanding_scope(self):
        self.assertEqual(transport._authorized_windows(120, [
            {'start': 20, 'end': 25}, {'start': 24, 'end': 40}, {'start': 70, 'end': 80}]),
            [{'start': 20, 'end': 40}, {'start': 70, 'end': 80}])

    def test_broad_authorization_keeps_narrow_risk_sampling(self):
        focused = [{'start': 5.1, 'end': 7.1}, {'start': 42.2, 'end': 44.2},
                   {'start': 95.3, 'end': 97.3}]
        points = transport._times(120, [{'start': 0, 'end': 120}], focused)
        self.assertLessEqual(len(points), 12)
        for row in focused:
            self.assertIn(row['start'], points)
            self.assertIn(row['end'], points)
            self.assertTrue(any(row['start'] <= point <= row['end'] for point in points))
        with self.assertRaises(RunnerError):
            transport._times(120, [{'start': 0, 'end': 20}], focused)

    def test_invalid_or_unrepresentable_scope_cannot_be_clamped_or_omitted(self):
        bad_windows = [[], [{'start': -1, 'end': 3}], [{'start': 120, 'end': 120}],
                       [{'start': True, 'end': 3}], [{'start': 0.0001, 'end': 0.0002}]]
        for windows in bad_windows:
            with self.subTest(windows=windows), self.assertRaises(RunnerError):
                transport._times(120, windows)
        with self.assertRaises(RunnerError) as raised:
            transport._times(120, [{'start': i * 2, 'end': i * 2 + 1} for i in range(13)])
        self.assertEqual(raised.exception.code, 'INPUT_BUDGET_EXCEEDED')


class LocalMediaTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.video = {'episode': 1, 'sha256': 'a' * 64, 'path': str(self.root / 'original.mp4'),
                      'sizeBytes': 5, 'durationSeconds': 360.0, 'hasAudio': True}
        self.manifest = {'runDir': str(self.root), 'sourceRoot': str(self.root), 'videos': [self.video]}

    def subtitle(self, start=0.0, end=180.0, text='语音原句', index='one'):
        path = self.root / ('subtitle-' + index + '.json')
        data = {'episode': 1, 'videoSha256': self.video['sha256'], 'start': start, 'end': end,
                'profile': {'id': 'profile-a'}, 'recognitionStatus': 'text_detected', 'emptyReason': None,
                'segments': [{'start': start, 'end': end, 'text': text}]}
        raw = json.dumps(data, ensure_ascii=False).encode()
        path.write_bytes(raw)
        return {'kind': 'subtitle', 'file': str(path), 'sha256': hashlib.sha256(raw).hexdigest(),
                'episode': 1, 'data': data, 'segmentIds': [index]}

    def test_existing_partial_cache_does_not_skip_full_audio_and_long_json_is_not_sliced(self):
        rows = [self.subtitle(0.0, 180.0, '开头' * 13000), self.subtitle(180.0, 360.0, '最后一句', 'tail')]
        fetched = {'evidence': rows, 'coverage': {'tailCoverageUncertain': False}}
        with patch.object(transport.media, 'prefetch_subtitles', return_value=fetched) as fetch, \
                patch.object(transport.media, 'collect_subtitles', side_effect=AssertionError('partial cache shortcut')):
            segments, packet = transport._subtitle_material(self.manifest, 1, lambda: None,
                                                            stage_deadline=time.monotonic() + 900)
        fetch.assert_called_once()
        self.assertGreater(len(packet['segments']), 24000)
        self.assertEqual(json.loads(packet['segments']), segments)
        self.assertEqual(segments[-1]['text'], '最后一句')
        self.assertFalse(packet['truncated'])
        self.assertEqual(packet['sources'][1]['sha256'], rows[1]['sha256'])

    def test_supplement_asr_only_reads_authorized_windows_and_retains_each_complete_segment(self):
        windows = [{'start': 10.0, 'end': 14.0}, {'start': 210.0, 'end': 215.0}]
        requests = []
        def transcribe(manifest, request, check, **kwargs):
            requests.append(deepcopy(request))
            return self.subtitle(request['start'], request['end'], '补证' + str(request['start']), str(request['start']))
        with patch.object(transport.media, 'transcribe_segment', side_effect=transcribe), \
                patch.object(transport.media, 'prefetch_subtitles', side_effect=AssertionError('read whole video')):
            segments, material = transport._subtitle_material(self.manifest, 1, lambda: None,
                                                              stage_deadline=time.monotonic() + 900, windows=windows)
        self.assertEqual([(row['start'], row['end']) for row in requests], [(10.0, 14.0), (210.0, 215.0)])
        self.assertEqual(len(segments), 2)
        self.assertEqual(material['authorizedWindows'], windows)

    def test_asr_source_bytes_tampering_is_rejected(self):
        row = self.subtitle()
        Path(row['file']).write_text('{}')
        with patch.object(transport.media, 'prefetch_subtitles', return_value={'evidence': [row], 'coverage': {}}), \
                self.assertRaises(RunnerError) as raised:
            transport._subtitle_material(self.manifest, 1, lambda: None, stage_deadline=time.monotonic() + 900)
        self.assertEqual(raised.exception.code, 'INVALID_MEDIA')

    def test_missing_audio_is_explicit_and_does_not_trigger_asr(self):
        self.video['hasAudio'] = False
        with patch.object(transport.media, 'prefetch_subtitles', side_effect=AssertionError('no audio')):
            segments, material = transport._subtitle_material(self.manifest, 1, lambda: None,
                                                              stage_deadline=time.monotonic() + 900)
        self.assertEqual(segments, [])
        self.assertFalse(material['coverage']['hasAudio'])

    def test_tampered_valid_png_cache_is_rebuilt_from_verified_jpeg(self):
        source = self.root / 'frame.jpg'
        Image.new('RGB', (4, 4), (200, 20, 20)).save(source)
        frame = {'file': str(source), 'sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
                 'evidenceId': 'frame-1', 'episode': 1, 'timeSeconds': 1.0, 'videoSha256': 'a' * 64}
        expected = transport._png_from_frame(frame, self.root, lambda: None)
        Image.new('RGB', (4, 4), (20, 20, 200)).save(expected['path'])
        rebuilt = transport._png_from_frame(frame, self.root, lambda: None)
        self.assertEqual(rebuilt['sha256'], expected['sha256'])
        self.assertEqual(rebuilt['sourceFrameSHA256'], frame['sha256'])
        frame['sha256'] = 'b' * 64
        with self.assertRaises(RunnerError):
            transport._png_from_frame(frame, self.root, lambda: None)


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.video = {'path': '/immutable/ep1.mp4', 'sha256': 'a' * 64, 'sizeBytes': 500,
                      'durationSeconds': 120.0, 'episode': 1}
        self.result = {'kind': 'test-result'}
        self.frame = {'path': '/runner/evidence/ep1.png', 'sha256': 'd' * 64, 'id': 'frame1',
                      'timeSeconds': 2.0, 'episode': 1, 'videoSha256': 'a' * 64, 'sourceFrameSHA256': 'e' * 64}
        self.prepared = {'frames': [self.frame], 'subtitles': [], 'authorizedWindows': [{'start': 0.0, 'end': 120.0}],
                         'subtitleMaterial': {'segments': '[]', 'sources': [], 'coverage': {'hasAudio': False}}}
        self.saved = {'status': 'completed', 'result': self.result, 'quiescent': True,
                      'executionId': 'execution1', 'httpRequests': 1, 'httpRequestBodySent': True,
                      'cumulativeDurationComplete': True, 'requestedEffort': 'max', 'cliEffort': 'max',
                      'requestHash': 'f' * 64, 'requestBodySHA256': 'b' * 64, 'attemptId': 'attempt1',
                      'transport': 'responses-direct', 'inputImages': 1, 'attachedImages': [deepcopy(self.frame)],
                      'responseDiagnostics': {'completedResponseParsed': True, 'responseSHA256': 'c' * 64,
                                              'responseSHA256Scope': 'sse-through-completed-event'}}
        context = SimpleNamespace(request={'model': 'gpt-6.1-sol', 'effort': 'max'}, execution_id='execution1',
                                  require_active=lambda: None, session=lambda session: self.saved, run_dir='/runner')
        with patch.object(transport, 'DirectReviewClient') as direct_type:
            self.client = transport.NativeGptMediaClient(context, manifest={'videos': [self.video]}, video=self.video,
                                                         stage_deadline=time.monotonic() + 30)
            self.direct = direct_type.return_value
        self.direct.ask.return_value = self.result
        self.direct.is_quiescent.return_value = True
        self.client._prepare = lambda windows=None: self.prepared

    def test_receipt_reports_derived_input_and_true_distinct_body_response_hashes(self):
        self.assertEqual(self.client.ask('读取原始材料', video=self.video, output_schema={}), self.result)
        receipt = self.client.last_call_receipt
        self.assertEqual(receipt['requestSHA256'], 'b' * 64)
        self.assertEqual(receipt['responseSHA256'], 'c' * 64)
        self.assertEqual(receipt['resultSHA256'], v.digest(self.result))
        self.assertNotEqual(receipt['responseSHA256'], receipt['resultSHA256'])
        self.assertFalse(receipt['videoIncluded'])
        self.assertTrue(receipt['derivedMediaIncluded'])
        self.assertFalse(receipt['completeVideoRead'])
        self.assertTrue(receipt['sampledVisualSource'])
        self.assertEqual(receipt['model'], 'gpt-6.1-sol')
        self.assertEqual(receipt['effort'], 'max')
        self.assertEqual(receipt['finishReason'], 'completed')
        self.assertEqual(receipt['sourceFrames'], [self.frame])

    def test_missing_response_digest_or_attachment_cannot_be_fabricated_from_result(self):
        for field in ('response_digest', 'attachments', 'not_quiescent'):
            old = deepcopy(self.saved)
            with self.subTest(field=field):
                if field == 'response_digest':
                    self.saved['responseDiagnostics'].pop('responseSHA256')
                elif field == 'attachments':
                    self.saved['attachedImages'] = []
                else:
                    self.saved['quiescent'] = False
                with self.assertRaises(RunnerError):
                    self.client.ask('读取', video=self.video, output_schema={})
                self.assertIsNone(self.client.last_call_receipt)
            self.saved.clear()
            self.saved.update(old)

    def test_call_cannot_switch_to_a_different_video(self):
        with self.assertRaises(RunnerError):
            self.client.ask('读取', video={**self.video, 'sha256': 'z' * 64}, output_schema={})
        self.direct.ask.assert_not_called()


if __name__ == '__main__':
    unittest.main(verbosity=2)
