"""Reconcile a reserved identity slot with one already completed native call.

No transport is started here. Original sessions and paid request counts remain
immutable. A cancellation, unknown request or ambiguous match cannot complete a
reservation. Existing validators still replay the semantic result afterwards.
"""
from copy import deepcopy
import hashlib
from pathlib import Path
import re
import uuid

from native_gemini_video_transport import PROFILE, TEXT_PROFILE, PROVIDER
from run_store import RunnerError
import validation as v
from native_video_evidence import provider_matches_bound_session

PROTOCOL = 'identity-completed-reservation-reconciliation-v1'


def session_name(scope):
    return 'gemini-' + scope + '-' + uuid.uuid4().hex[:12]


def _invalid(message):
    return RunnerError('DESKTOP_IDENTITY_RESERVATION_INVALID', message, 422)


def _summary(flow, source):
    receipt = source['nativeVideoReceipt' if source['inputVideos'] else 'nativeTextReceipt']
    result_sha = v.digest(source['result'])
    return {'status': 'completed', 'transport': source['transport'], 'profile': flow.writer_profile,
        'model': receipt['model'], 'effort': receipt['effort'], 'executionId': source['executionId'],
        'resultSha256': result_sha, 'callResultSha256': result_sha,
        'startedAt': source['startedAt'], 'completedAt': source['completedAt'],
        **{key: receipt[key] for key in ('requestSHA256', 'responseSHA256', 'callId', 'finishReason', 'candidateCount')},
        'quiescent': True, 'httpRequests': 1, 'requestHash': source['requestHash'],
        'nativeReceiptSHA256': v.digest(receipt), 'toolCount': 0}


def recover_completed(flow, reservation, scope, *, marker, binding, video=None, frames=(), status='completed'):
    """Return a verified ledger projection, preserving the original reservation."""
    if (not isinstance(reservation, dict) or reservation.get('status') != 'reserved'
            or any(key in reservation for key in ('reservationRecovery', 'sessionSummary', 'sessionSha256'))
            or status not in {'completed', 'rejected'}
            or not isinstance(reservation.get('requestPrompt'), str)
            or not re.fullmatch('[a-f0-9]{64}', str(reservation.get('schemaSha256', '')))):
        raise _invalid('身份预留请求结构无效，不能对账为完成')
    flow.active()  # A user stop remains effective; no stopped workflow is advanced.
    run_id = reservation.get('runId')
    run = flow._content_block_ancestor(run_id)
    if not isinstance(run, dict):
        raise _invalid('身份预留请求不属于当前输入前驱链')
    pattern = re.compile('gemini-' + re.escape(scope) + '-[a-f0-9]{12}')
    reserved_name = reservation.get('session')
    if reserved_name is not None and (not isinstance(reserved_name, str) or not pattern.fullmatch(reserved_name)):
        raise _invalid('身份预留会话不属于绑定阶段')
    expected_images = [(str(Path(row['path']).resolve(strict=True)), row['sha256']) for row in frames]
    if len(set(expected_images)) != len(expected_images):
        raise _invalid('身份预留原图重复')
    receipt_key = 'nativeVideoReceipt' if video is not None else 'nativeTextReceipt'
    profile = PROFILE if video is not None else TEXT_PROFILE
    transport = 'gemini-native-video' if video is not None else 'gemini-native-text'
    prompt_sha = hashlib.sha256(reservation['requestPrompt'].encode()).hexdigest()
    matches = []
    for name, source in run.get('sessions', {}).items():
        if not pattern.fullmatch(name) or reserved_name is not None and name != reserved_name:
            continue
        receipt = source.get(receipt_key, {})
        # Match request identity before considering completion. This also
        # prevents an unrelated finished call from filling a missing slot.
        attachments = receipt.get('originalImageAttachments', [])
        if not isinstance(attachments, list):
            continue
        actual_images = [(item.get('path'), item.get('sha256')) for item in attachments]
        if (receipt.get('promptSHA256') != prompt_sha
                or receipt.get('schemaSHA256') != reservation['schemaSha256']
                or actual_images != expected_images or source.get('inputImages') != len(frames)
                or source.get('inputVideos') != int(video is not None)
                or receipt.get('videoIncluded') is not (video is not None)
                or source.get('profile') != profile or source.get('transport') != transport
                or marker in source and source[marker] != binding):
            continue
        if video is not None and any(receipt.get(left) != video.get(right) for left, right in
                (('episode', 'episode'), ('videoSHA256', 'sha256'), ('videoBytes', 'sizeBytes'),
                 ('durationSeconds', 'durationSeconds'))):
            continue
        matches.append((name, source))
    if len(matches) != 1:
        raise _invalid('身份预留请求缺少唯一匹配的实际回执，禁止重复发送')
    name, source = matches[0]
    receipt = source[receipt_key]
    diagnostics = source.get('responseDiagnostics', {})
    if (source.get('status') != 'completed' or source.get('quiescent') is not True
            or not isinstance(source.get('result'), dict) or source.get('executionId') != run.get('executionId')
            or source.get('httpRequests') != 1 or source.get('httpRequestBodySent') is not True
            or receipt.get('status') != 'completed' or receipt.get('finishReason') != 'STOP'
            or receipt.get('candidateCount') != 1 or not provider_matches_bound_session(flow, run_id, name, receipt, run=run)
            or receipt.get('model') != flow.request['model'] or receipt.get('effort') != 'provider_default'
            or receipt.get('callId') != source.get('attemptId')
            or receipt.get('resultSHA256') != v.digest(source['result'])
            or source.get('requestHash') != v.digest({'profile': profile,
                'executionId': source.get('executionId'), 'requestSHA256': receipt.get('requestSHA256')})
            or diagnostics.get('nativeSTOPObserved') is not True
            or diagnostics.get('completedResponseParsed') is not True):
        raise _invalid('身份预留请求尚无真实完整静止响应，禁止当作成功或重发')
    summary = _summary(flow, source)
    if flow.completed_native_source(summary, name, run_id) != source:
        raise _invalid('身份预留请求完成回执无法通过原生来源验证')
    return {**deepcopy(reservation), 'status': status, 'session': name,
        'sessionSha256': v.digest(source), 'sessionSummary': summary,
        'reservationRecovery': {'protocol': PROTOCOL, 'reservation': deepcopy(reservation),
            'scope': scope, 'marker': marker, 'binding': deepcopy(binding),
            'sourceRunId': run_id, 'sourceSession': name,
            'sourceSessionSha256': v.digest(source)}}


def validate_recovery(flow, record, scope, *, marker, binding, video=None, frames=(), status='completed'):
    """Recreate the public ledger projection from its immutable native source."""
    recovery = record.get('reservationRecovery')
    if recovery is None:
        return False
    if not isinstance(recovery, dict) or recovery.get('protocol') != PROTOCOL:
        raise _invalid('身份预留对账凭证协议无效')
    expected = recover_completed(flow, recovery.get('reservation'), scope,
        marker=marker, binding=binding, video=video, frames=frames, status=status)
    if record != expected:
        raise _invalid('身份预留对账凭证已变化')
    return True
