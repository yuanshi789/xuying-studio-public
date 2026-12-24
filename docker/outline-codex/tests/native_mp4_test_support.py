"""Synthetic current full-MP4 receipts. No network, model, or production data."""
from copy import deepcopy
import native_video_evidence as native
import source_risk_checks as risk
import validation as v


def call_receipt(video, result, *, supplement=False, windows=None):
    call = {
        'callId': 'supplement-call' if supplement else 'primary-call',
        'requestSHA256': 'c' * 64, 'responseSHA256': 'd' * 64, 'resultSHA256': v.digest(result),
        'requestHash': 'e' * 64, 'requestSHA256Scope': 'http-request-body',
        'responseSHA256Scope': 'json-body', 'videoSHA256': video['sha256'],
        'videoBytes': video['sizeBytes'], 'episode': video['episode'], 'durationSeconds': video['durationSeconds'],
        'videoIncluded': True, 'derivedMediaIncluded': False, 'audioTrackIncluded': True,
        'originalAudioPreserved': True, 'completeVideoSubmitted': True, 'completeVideoRead': False,
        'model': native.SOURCE_MODEL, 'effort': native.SOURCE_EFFORT, 'provider': native.PROVIDER,
        'finishReason': 'STOP', 'candidateCount': 1, 'candidateCountScope': 'native-candidates',
        'status': 'completed', 'transport': 'gemini-native-video', 'mediaProfile': native.MEDIA_PROFILE,
        'nativeVideoMediaProfile': native.MEDIA_PROFILE,
        'nativeVideoMediaRequestedParameters': native.native_media_requested_parameters_values(),
        'sourceReadMode': 'complete-original-mp4-with-audio', 'inputImages': 0, 'localFramesExtracted': 0,
        'completedResponseParsed': True, 'quiescent': True, 'httpRequests': 1,
        'authorizedWindows': deepcopy(windows or [{'start': 0.0, 'end': video['durationSeconds']}]),
        'windowSelection': 'prompt_only', 'providerWindowVerified': False, 'providerSamplingVerified': False,
        'responseDiagnostics': {'completedResponseParsed': True, 'nativeSTOPObserved': True,
            'responseSHA256': 'd' * 64, 'responseSHA256Scope': 'json-body'},
    }
    call['sourceVideoObservations'] = risk.observations_from_result(result, call)
    return call


def visual_observation():
    return {'start': 1.0, 'end': 2.0, 'channel': 'visual', 'text': '', 'observation': '测试人物收到邀请'}


def subtitle_observation(text):
    return {'start': 1.0, 'end': 2.0, 'channel': 'subtitle', 'text': text, 'observation': ''}
