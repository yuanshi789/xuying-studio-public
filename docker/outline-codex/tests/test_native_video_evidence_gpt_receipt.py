"""Admission tests for GPT local-media source receipts."""
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parents[1]))

import native_video_evidence as native
import validation as v
from compact_evidence import evidence_id


class GptReceiptTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.image = Path(self.directory.name) / 'source.png'
        self.image.write_bytes(b'bound-png')
        self.video = {'episode': 2, 'sha256': 'a' * 64, 'sizeBytes': 1000,
                      'durationSeconds': 120.0}
        self.frame_sha = hashlib.sha256(self.image.read_bytes()).hexdigest()
        self.frame = {'path': str(self.image), 'sha256': self.frame_sha,
                      'sourceFrameSHA256': 'b' * 64, 'id': 'frame-2', 'episode': 2,
                      'timeSeconds': 60.0, 'videoSha256': self.video['sha256']}
        self.call = {
            'callId': 'call-2', 'requestSHA256': 'c' * 64, 'responseSHA256': 'd' * 64,
            'resultSHA256': 'e' * 64, 'requestHash': 'f' * 64,
            'requestSHA256Scope': 'http-request-body', 'responseSHA256Scope': 'json-body',
            'videoSHA256': self.video['sha256'], 'videoBytes': self.video['sizeBytes'],
            'videoIncluded': False, 'derivedMediaIncluded': True, 'episode': 2,
            'durationSeconds': 120.0, 'model': 'gpt-6.1-sol', 'effort': 'max',
            'provider': native.PROVIDER, 'finishReason': 'completed',
            'candidateCount': 1, 'candidateCountScope': 'parsed-final-message',
            'status': 'completed', 'transport': 'gpt-local-media-responses',
            'mediaProfile': native.MEDIA_PROFILE, 'sourceReadMode': 'local-asr-and-png',
            'sampledVisualSource': True, 'completeVideoRead': False,
            'completedResponseParsed': True, 'quiescent': True, 'httpRequests': 1,
            'inputImages': 1, 'localFramesExtracted': 1, 'frameBudget': 12,
            'sourceFrames': [copy.deepcopy(self.frame)], 'subtitleCount': 0,
            'subtitleSources': [], 'subtitleSegments': [], 'subtitleCoverage': {'hasAudio': False},
            'subtitleMaterialSHA256': v.digest([]), 'subtitleTruncated': False,
            'authorizedWindows': [{'start': 0.0, 'end': 120.0}],
            'responseDiagnostics': {'completedResponseParsed': True,
                'responseSHA256': 'd' * 64, 'responseSHA256Scope': 'json-body'},
        }

    def test_current_receipt_is_admitted(self):
        self.assertEqual(native.validate_call(self.call, self.video), self.call)

    def test_legacy_gemini_is_read_only_and_not_admitted_as_current(self):
        legacy = copy.deepcopy(self.call)
        legacy.update(model='gemini-3.1-pro-low', effort='provider_default', videoIncluded=True,
                      derivedMediaIncluded=False, finishReason='STOP', transport='gemini-generate-content')
        # Historical receipts do not need local derived-media evidence.
        self.assertEqual(native.validate_historical_call(legacy, self.video), legacy)
        with self.assertRaises(v.InvalidOutput):
            native.validate_call(legacy, self.video)

    def test_current_receipt_rejects_result_hash_reused_as_response_hash(self):
        broken = copy.deepcopy(self.call)
        broken['responseSHA256'] = broken['resultSHA256']
        broken['responseDiagnostics']['responseSHA256'] = broken['responseSHA256']
        with self.assertRaises(v.InvalidOutput):
            native.validate_call(broken, self.video)

    def test_current_receipt_rejects_omitted_window_frame(self):
        broken = copy.deepcopy(self.call)
        broken['authorizedWindows'] = [{'start': 0.0, 'end': 30.0}, {'start': 90.0, 'end': 120.0}]
        with self.assertRaises(v.InvalidOutput):
            native.validate_call(broken, self.video)

    def test_current_receipt_rejects_fake_frame_path_or_source_video(self):
        for mutation in ({'path': str(Path(self.directory.name) / 'missing.png')},
                         {'videoSha256': 'b' * 64}, {'episode': 1}, {'timeSeconds': 120.0}):
            with self.subTest(mutation=mutation):
                broken = copy.deepcopy(self.call)
                broken['sourceFrames'][0].update(mutation)
                with self.assertRaises(v.InvalidOutput):
                    native.validate_call(broken, self.video)

    def test_role_transport_hash_scope_and_completion_cannot_be_substituted(self):
        changes = [ {'model': 'gemini-3.1-pro-low'}, {'effort': 'ultra'}, {'effort': 'high'},
                    {'videoIncluded': True}, {'derivedMediaIncluded': False}, {'finishReason': 'STOP'},
                    {'transport': 'gemini-generate-content'}, {'completeVideoRead': True},
                    {'requestSHA256Scope': 'result-object'}, {'responseSHA256Scope': 'read-http-body-prefix'},
                    {'quiescent': False}, {'httpRequests': 2}, {'subtitleTruncated': True} ]
        for mutation in changes:
            with self.subTest(mutation=mutation), self.assertRaises(v.InvalidOutput):
                native.validate_call({**self.call, **mutation}, self.video)

    def test_empty_or_over_budget_frame_set_is_rejected(self):
        for count in (0, 13, 14):
            broken = copy.deepcopy(self.call)
            broken.update(sourceFrames=[{**self.frame, 'id': str(i), 'timeSeconds': float(i)} for i in range(count)],
                          inputImages=count, localFramesExtracted=count)
            with self.subTest(count=count), self.assertRaises(v.InvalidOutput):
                native.validate_call(broken, self.video)

    def audio_receipt(self):
        profile = {'version': 'whisper-test', 'model': 'small'}
        profile['id'] = hashlib.sha256(json.dumps(profile, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        payload = {'episode': 2, 'videoSha256': self.video['sha256'], 'start': 0.0, 'end': 120.0,
                   'profile': profile, 'recognitionStatus': 'text_detected', 'emptyReason': None,
                   'segments': [{'start': 1.0, 'end': 5.0, 'text': '本集原声'}]}
        path = Path(self.directory.name) / 'subtitle.json'
        path.write_text(json.dumps(payload))
        row = {'path': str(path), 'sha256': v.sha256(path), 'episode': 2, 'videoSHA256': self.video['sha256'],
               **{key: payload[key] for key in ('start', 'end', 'profile', 'recognitionStatus', 'emptyReason')},
               'segmentCount': 1}
        call = copy.deepcopy(self.call)
        segments = [{'id': evidence_id({'kind': 'subtitle', 'episode': 2, 'sha256': row['sha256']}, segment_index=0),
                     **payload['segments'][0]}]
        call.update(subtitleSources=[row], subtitleCoverage={'hasAudio': True}, subtitleCount=1,
                    subtitleSegments=segments, subtitleMaterialSHA256=v.digest(segments))
        return call

    def test_bound_full_audio_cache_is_admitted(self):
        call = self.audio_receipt()
        self.assertEqual(native.validate_call(call, self.video), call)

    def test_asr_file_bytes_metadata_and_profile_are_verified(self):
        for case in ('bytes_changed', 'metadata_changed', 'profile_changed', 'source_count_changed'):
            call = self.audio_receipt()
            row = call['subtitleSources'][0]
            if case == 'bytes_changed':
                Path(row['path']).write_text('{}')
            elif case == 'metadata_changed':
                row['end'] = 119.0
            elif case == 'profile_changed':
                row['profile']['model'] = 'different-model'
            else:
                row['segmentCount'] = 0
            with self.subTest(case=case), self.assertRaises(v.InvalidOutput):
                native.validate_call(call, self.video)

    def test_partial_asr_cache_is_not_full_window_coverage(self):
        call = self.audio_receipt()
        row = call['subtitleSources'][0]
        payload = json.loads(Path(row['path']).read_bytes())
        payload['end'] = row['end'] = 20.0
        Path(row['path']).write_text(json.dumps(payload))
        row['sha256'] = v.sha256(Path(row['path']))
        call['subtitleSegments'][0]['id'] = evidence_id({'kind': 'subtitle', 'episode': 2,
                                                        'sha256': row['sha256']}, segment_index=0)
        call['subtitleMaterialSHA256'] = v.digest(call['subtitleSegments'])
        with self.assertRaisesRegex(v.InvalidOutput, '完整授权'):
            native.validate_call(call, self.video)


if __name__ == '__main__':
    unittest.main(verbosity=2)
