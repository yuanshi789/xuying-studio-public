"""Synthetic GPT receipts backed by local files; no production media or models."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

from compact_evidence import evidence_id
import native_video_evidence as native
import validation as v


def call_receipt(video, result, *, directory, supplement=False, windows=None, audio=False):
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    spans = deepcopy(windows if windows is not None else [
        {'start': 0.0, 'end': video['durationSeconds']}])
    frames = []
    for index, span in enumerate(spans):
        stamp = (span['start'] + span['end']) / 2
        image = root / ('supplement' if supplement else 'primary') / f'frame-{index}.png'
        image.parent.mkdir(exist_ok=True)
        image.write_bytes(f'synthetic-png-{index}-{stamp}'.encode())
        original_sha = hashlib.sha256(f'synthetic-original-frame-{index}-{stamp}'.encode()).hexdigest()
        frames.append({'path': str(image), 'sha256': v.sha256(image),
            'sourceFrameSHA256': original_sha,
            'id': evidence_id({'kind': 'frame', 'episode': video['episode'],
                              'sha256': original_sha, 'timeSeconds': stamp}),
            'episode': video['episode'], 'timeSeconds': stamp, 'videoSha256': video['sha256']})
    call = {'callId': 'supplement-call' if supplement else 'primary-call',
        'requestSHA256': 'c' * 64, 'responseSHA256': 'd' * 64, 'resultSHA256': v.digest(result),
        'requestHash': 'e' * 64, 'requestSHA256Scope': 'http-request-body',
        'responseSHA256Scope': 'json-body', 'videoSHA256': video['sha256'],
        'videoBytes': video['sizeBytes'], 'episode': video['episode'], 'durationSeconds': video['durationSeconds'],
        'videoIncluded': False, 'derivedMediaIncluded': True, 'completeVideoRead': False,
        'model': native.SOURCE_MODEL, 'effort': native.SOURCE_EFFORT, 'provider': native.PROVIDER,
        'finishReason': 'completed', 'candidateCount': 1, 'candidateCountScope': 'parsed-final-message',
        'status': 'completed', 'transport': 'gpt-local-media-responses', 'mediaProfile': native.MEDIA_PROFILE,
        'sourceReadMode': 'local-asr-and-png', 'sampledVisualSource': True,
        'inputImages': len(frames), 'localFramesExtracted': len(frames), 'frameBudget': 12,
        'sourceFrames': frames, 'subtitleSources': [], 'subtitleSegments': [], 'subtitleCount': 0,
        'subtitleMaterialSHA256': v.digest([]), 'subtitleTruncated': False,
        'subtitleCoverage': {'hasAudio': audio},
        'completedResponseParsed': True, 'quiescent': True, 'httpRequests': 1,
        'authorizedWindows': spans,
        'responseDiagnostics': {'completedResponseParsed': True,
            'responseSHA256': 'd' * 64, 'responseSHA256Scope': 'json-body'}}
    if audio:
        profile = {'version': 'whisper-test', 'model': 'small'}
        profile['id'] = v.digest(profile)
        for index, span in enumerate(spans):
            payload = {'episode': video['episode'], 'videoSha256': video['sha256'], **span,
                'profile': profile, 'recognitionStatus': 'text_detected', 'emptyReason': None,
                'segments': [{**span, 'text': '纯测试语音'}]}
            path = root / f'fixture-asr-{index}.json'
            path.write_text(json.dumps(payload, ensure_ascii=False))
            sha = v.sha256(path)
            call['subtitleSources'].append({'path': str(path), 'sha256': sha,
                'episode': video['episode'], 'videoSHA256': video['sha256'], **span,
                'profile': profile, 'segmentCount': 1, 'recognitionStatus': 'text_detected', 'emptyReason': None})
            call['subtitleSegments'].append({'id': evidence_id({'kind': 'subtitle',
                'episode': video['episode'], 'sha256': sha}, segment_index=0), **payload['segments'][0]})
        call['subtitleCount'] = len(call['subtitleSegments'])
        call['subtitleMaterialSHA256'] = v.digest(call['subtitleSegments'])
    return call
