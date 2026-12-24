"""Bounded single-image transcription and native citation-only correction.

The original video decisions and their allowance are immutable. This ledger
accounts for separate, blind image checks and at most one evidence revision.
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import threading
from types import SimpleNamespace

import desktop_identity_name_evidence as names
import desktop_identity_conflicts as identity
import validation as v
from native_video_evidence import provider_matches_bound_session
import desktop_identity_reservation as reservation
from native_gemini_video_transport import (TEXT_PROFILE, PROVIDER, native_transport_failure,
    wait_native_retry, NativeGeminiTextClient)
from run_store import RunnerError

PROTOCOL = 'identity-correction-name-evidence-v1'
ATTACHMENT_PROTOCOL = 'identity-evidence-current-run-frames-v1'
MAX_IMAGE_REQUESTS = 6
MAX_REVISION_REQUESTS = 3  # One semantic response; up to two proven transport failures.
VIDEO_PROTOCOL = 'identity-unresolved-video-v1'
SHARED_CHECK_PROTOCOL = 'identity-shared-native-name-text-v1'
_SHARED_LOCK_CREATION = threading.Lock()


def _video_mode(original):
    return original.get('group', {}).get('recoveryProtocol') == VIDEO_PROTOCOL


def _binding(flow, target, video_mode=False):
    value = {'protocol': PROTOCOL, 'contentKey': flow.content_key, 'targetEpisode': target,
        'model': flow.request['model'], 'targetVideoSha256': flow.videos[target]['sha256']}
    if video_mode:
        value['recoveryProtocol'] = VIDEO_PROTOCOL
    return value


def _namespace(target, kind, video_mode=False):
    prefix = 'identity-unresolved' if video_mode else 'identity'
    scope = f'{prefix}-name-text-{target}' if kind == 'name-text' else f'{prefix}-evidence-revision-{target}'
    return scope, 'identityUnresolvedEvidence' if video_mode else 'identityEvidence'


def _new_source_tag(flow, record, source):
    if record.get('recoveryProtocol') != VIDEO_PROTOCOL:
        return
    tag = source.get('identityUnresolvedEvidence')
    if tag is None and record.get('reservationRecovery'):
        recovery = record['reservationRecovery']
        if recovery.get('marker') != 'identityUnresolvedEvidence':
            raise _invalid('新视频核字未标记会话缺少完成请求对账绑定')
        tag = recovery.get('binding', {})
    if not isinstance(tag, dict):
        raise _invalid('新视频流程核字实际请求缺少独立账本绑定')
    target = tag.get('targetEpisode')
    if type(target) is not int or target not in flow.videos or tag != _binding(flow, target, True):
        raise _invalid('新视频流程核字实际请求缺少独立账本绑定')
    scope, _marker = _namespace(target, record.get('kind'), True)
    if not re.fullmatch('gemini-' + re.escape(scope) + '-[a-f0-9]{12}', str(record.get('session'))):
        raise _invalid('新视频流程核字实际请求阶段不一致')


def _evidence_key(target, video_mode=False):
    return f'desktop-identity-unresolved-evidence-{target}' if video_mode else f'desktop-identity-evidence-{target}'


def _pixel_lock(flow, key):
    with _SHARED_LOCK_CREATION:
        if not hasattr(flow, '_identity_video_pixel_locks'):
            flow._identity_video_pixel_locks = {}
        return flow._identity_video_pixel_locks.setdefault(key, threading.RLock())


def _invalid(message):
    return RunnerError('DESKTOP_IDENTITY_EVIDENCE_INVALID', message, 422)


def _base(proof):
    return proof.get('evidenceRevision', {}).get('originalProof',
        {key: deepcopy(value) for key, value in proof.items() if key != 'nameEvidenceReview'})


def _citation_plan(original, enabled=False):
    if enabled:
        from desktop_identity_citation_recovery import evidence_plan
        return evidence_plan(original['decision'], original['group'], original['frames'])
    return names.name_evidence_plan(original['decision'], original['group'], original['frames'])


def _original_material(flow, original, citation_recovery=False):
    if citation_recovery:
        return flow._native_identity_proof_material(original, citation_recovery=True)
    return flow._validated_identity_proof_material(original)


def _materialize_frames(flow, frames):
    """Extract the same original pixels in this run without rewriting old proof."""
    from desktop_identity_correction_runtime import _frames_valid
    _frames_valid(flow, frames)
    root = flow.ctx.run_dir.resolve(strict=True)
    attached = []
    for frame in frames:
        current = flow.preloaded_frame(frame['episode'], frame['timeSeconds'])
        path = Path(current['path'])
        if (names.frame_key(current) != names.frame_key(frame) or not path.is_absolute()
                or path.is_symlink() or path.resolve(strict=True) != path
                or not path.is_relative_to(root)):
            raise _invalid('姓名核证附件必须是本轮按原视频时点提取的同SHA原图')
        attached.append({**deepcopy(frame), 'path': str(path)})
    _frames_valid(flow, attached)
    return attached


def _attachment_binding(record):
    return {'protocol': ATTACHMENT_PROTOCOL,
        'originalProofSha256': record['originalProofSha256'],
        'sourceFramesSha256': v.digest(record['sourceFrames']),
        'attachmentFramesSha256': v.digest(record['frames']),
        'frameKeys': [names.frame_key(frame) for frame in record['frames']]}


def _mapped_frames_valid(flow, record, original=None):
    frames = record['frames']
    if record.get('attachmentProtocol') is None:
        if 'sourceFrames' in record:
            raise _invalid('姓名核证附件映射缺少协议')
        sources = frames
    else:
        if record.get('attachmentProtocol') != ATTACHMENT_PROTOCOL:
            raise _invalid('姓名核证附件映射协议无效')
        sources = record.get('sourceFrames')
        if not isinstance(sources, list) or len(sources) != len(frames):
            raise _invalid('姓名核证附件映射数量无效')
        for source, frame in zip(sources, frames):
            if (frame != {**source, 'path': frame.get('path')}
                    or names.frame_key(source) != names.frame_key(frame)):
                raise _invalid('姓名核证只允许原帧路径映射，不能改变时点或来源')
        from desktop_identity_correction_runtime import _frames_valid
        _frames_valid(flow, sources)
    if original is not None:
        allowed = {row['frameId']: row for row in original['frames']}
        if (record.get('originalProofSha256') != v.digest(original)
                or any(allowed.get(frame['frameId']) != frame for frame in sources)):
            raise _invalid('姓名核证附件映射不属于原完整视频裁决')
    return sources


def _source(flow, record):
    """Validate a completed image-only call against its immutable HTTP source."""
    from desktop_identity_correction_runtime import _frames_valid
    _mapped_frames_valid(flow, record)
    target = record.get('reservationRecovery', {}).get('scope', '')
    if record.get('reservationRecovery'):
        # The exact target/scope is authenticated by the stored stage binding.
        match = re.fullmatch(r'identity(?:-unresolved)?-(?:name-text|evidence-revision)-([1-9]\d*)', target)
        if not match:
            raise _invalid('姓名核字预留对账阶段无效')
        episode = int(match.group(1))
        video_mode = record.get('recoveryProtocol') == VIDEO_PROTOCOL
        scope, marker = _namespace(episode, record['kind'], video_mode)
        if target != scope:
            raise _invalid('姓名核字预留对账流程不一致')
        reservation.validate_recovery(flow, record, scope, marker=marker,
            binding=_binding(flow, episode, video_mode), frames=record['frames'])
    state = flow._content_block_ancestor(record['runId'])
    if not isinstance(state, dict):
        raise _invalid('姓名核字回执不属于当前输入前驱链')
    source = state.get('sessions', {}).get(record.get('session'), {})
    _new_source_tag(flow, record, source)
    receipt = source.get('nativeTextReceipt', {})
    actual = {(row.get('path'), row.get('sha256')) for row in receipt.get('originalImageAttachments', [])}
    expected = {(str(Path(row['path']).resolve(strict=True)), row['sha256']) for row in record['frames']}
    if (record.get('status') != 'completed' or v.digest(source) != record.get('sessionSha256')
            or source.get('profile') != TEXT_PROFILE or source.get('transport') != 'gemini-native-text'
            or source.get('executionId') != state.get('executionId') or source.get('inputVideos') != 0
            or receipt.get('videoIncluded') is not False or not provider_matches_bound_session(flow, record['runId'], record.get('session'), receipt, run=state)
            or receipt.get('model') != flow.request['model'] or receipt.get('effort') != 'provider_default'
            or receipt.get('promptSHA256') != hashlib.sha256(record['requestPrompt'].encode()).hexdigest()
            or receipt.get('schemaSHA256') != record['schemaSha256']
            or actual != expected or len(actual) != len(record['frames'])
            or source.get('inputImages') != len(record['frames'])
            or flow.completed_native_source(record['sessionSummary'], record['session'], record['runId']) != source):
        raise _invalid('姓名核字或证据修订缺少精确原图和真实HTTP完成回执')
    _frames_valid(flow, record['frames'])
    return source


def _failed_source(flow, record):
    _mapped_frames_valid(flow, record)
    state = flow._content_block_ancestor(record['runId'])
    source = state.get('sessions', {}).get(record.get('session'), {}) if isinstance(state, dict) else {}
    _new_source_tag(flow, record, source)
    receipt = source.get('nativeTextReceipt', {})
    expected = {(str(Path(row['path']).resolve(strict=True)), row['sha256']) for row in record['frames']}
    actual = {(row.get('path'), row.get('sha256')) for row in receipt.get('originalImageAttachments', [])}
    error = RunnerError(record.get('errorCode', 'MODEL_ERROR'), '已保存的姓名核证传输失败', 502)
    disposition = native_transport_failure(error, source)
    if (record.get('status') != 'failed' or v.digest(source) != record.get('sessionSha256')
            or source.get('executionId') != state.get('executionId')
            or source.get('profile') != TEXT_PROFILE or source.get('transport') != 'gemini-native-text'
            or source.get('status') != 'failed' or source.get('quiescent') is not True
            or source.get('httpRequests') != 1 or source.get('httpRequestBodySent') is not True
            or source.get('result') is not None or source.get('inputVideos') != 0
            or receipt.get('videoIncluded') is not False or not provider_matches_bound_session(flow, record['runId'], record.get('session'), receipt, run=state)
            or receipt.get('model') != flow.request['model'] or receipt.get('effort') != 'provider_default'
            or receipt.get('promptSHA256') != hashlib.sha256(record['requestPrompt'].encode()).hexdigest()
            or receipt.get('schemaSHA256') != record['schemaSha256'] or actual != expected
            or source.get('requestHash') != v.digest({'profile': TEXT_PROFILE,
                'executionId': source.get('executionId'), 'requestSHA256': receipt.get('requestSHA256')})
            or receipt.get('callId') != source.get('attemptId')
            or disposition.get('retryableTransport') is not True):
        raise _invalid('姓名核证前次失败不是已静止且可重试的真实传输失败')
    return disposition


def _blind_text_source(flow, record):
    if (record.get('kind') != 'name-text' or record.get('recoveryProtocol') != VIDEO_PROTOCOL
            or len(record.get('frames', [])) != 1):
        raise _invalid('共享核字只能引用新视频流程真实单图请求')
    frame, = record['frames']
    prompt, schema = names.single_frame_request(frame)
    from desktop_identity_correction_runtime import _wire
    if (record['requestPrompt'] != _wire(prompt, schema, None, [frame])
            or record['schemaSha256'] != v.digest(schema)):
        raise _invalid('共享核字不能引用含预期姓名或剧情的请求')
    source = _source(flow, record)
    return names.validate_name_text(source['result'], frame)


def _shared_result(flow, record, original):
    expected = {'kind', 'protocol', 'originalProofSha256', 'targetFrame',
        'sourceRecord', 'session', 'runId'}
    if (not _video_mode(original) or set(record) != expected
            or record.get('protocol') != SHARED_CHECK_PROTOCOL
            or record.get('originalProofSha256') != v.digest(original)):
        raise _invalid('共享核字引用未绑定当前完整视频裁决')
    frame, owner = record['targetFrame'], record['sourceRecord']
    by_id = {row['frameId']: row for row in original['frames']}
    if (by_id.get(frame.get('frameId')) != frame or len(owner.get('frames', [])) != 1
            or record['session'] != owner.get('session') or record['runId'] != owner.get('runId')
            or names.frame_key(frame) != names.frame_key(owner['frames'][0])):
        raise _invalid('共享核字不能替换原片、时点、像素或真实会话')
    from desktop_identity_correction_runtime import _frames_valid
    _frames_valid(flow, [frame])
    result = _blind_text_source(flow, owner)
    return frame, names.validate_name_text(result, frame)


def _shared_records(flow, cache_key, current_key, current_ledger):
    """Find original paid records, including reserved calls across a resume."""
    from desktop_identity_correction_runtime import _history
    targets = getattr(flow, 'identity_video_target_episodes', ())
    if (not isinstance(targets, (tuple, list)) or not targets
            or any(type(ep) is not int or ep not in flow.videos for ep in targets)
            or list(targets) != sorted(set(targets))):
        raise _invalid('共享姓名核字缺少冻结的目标集范围')
    history = _history(flow)
    found = {}
    for target in targets:
        key = _evidence_key(target, True)
        ledger = current_ledger if key == current_key else flow.desktop_checkpoint(key)[0]
        if not ledger:
            for run_id, _state in history[1:]:
                ledger = flow.ctx.store.load_checkpoint(run_id, key)
                if ledger:
                    break
        binding = _binding(flow, target, True)
        prefix, marker = _namespace(target, 'name-text', True)
        observed = {(run_id, name) for run_id, state in history
            for name, source in state.get('sessions', {}).items()
            if name.startswith('gemini-' + prefix + '-')
            or source.get(marker, {}).get('targetEpisode') == target
                and source.get(marker, {}).get('protocol') == PROTOCOL}
        if not ledger:
            if observed:
                raise _invalid('共享核字发现已付费请求但原账本缺失，禁止重发')
            continue
        if (any(ledger.get(name) != value for name, value in binding.items())
                or not isinstance(ledger.get('requests'), list)):
            raise _invalid('共享核字来源账本与冻结任务不一致')
        all_recorded = {(row.get('runId'), row.get('session')) for row in ledger['requests']}
        if observed - all_recorded:
            raise _invalid('共享核字实际请求未完整记账，禁止重发')
        for record in ledger['requests']:
            if record.get('kind') != 'name-text':
                continue
            if len(record.get('frames', [])) != 1 or record.get('recoveryProtocol') != VIDEO_PROTOCOL:
                raise _invalid('共享核字账本中的单图请求无效')
            if names.name_text_cache_key(record['frames'][0], flow.request['model']) != cache_key:
                continue
            value = deepcopy(record)
            if value.get('status') == 'reserved':
                value = reservation.recover_completed(flow, value, prefix,
                    marker=marker, binding=binding, frames=value['frames'])
            ident = value.get('runId'), value.get('session')
            if ident in found and found[ident] != value:
                raise _invalid('共享核字同一真实请求的记录不一致')
            found[ident] = value
    return list(found.values())


def _shared_name_text(flow, key, ledger, frame, original):
    """One in-flight call per exact original pixel; references keep owner receipts."""
    cache_key = names.name_text_cache_key(frame, flow.request['model'])
    with _pixel_lock(flow, cache_key):
        records = _shared_records(flow, cache_key, key, ledger)
        completed = []
        for record in records:
            if record.get('status') == 'completed':
                _blind_text_source(flow, record)
                completed.append(record)
            elif record.get('status') == 'failed':
                _failed_source(flow, record)
            else:
                raise _invalid('共享核字上次请求状态未知，禁止重复发送')
        if len(completed) > 1:
            raise _invalid('共享核字存在重复完成请求，不能伪装为单次调用')
        if completed:
            owner, = completed
            reference = {'kind': 'shared-name-text', 'protocol': SHARED_CHECK_PROTOCOL,
                'originalProofSha256': v.digest(original), 'targetFrame': deepcopy(frame),
                'sourceRecord': deepcopy(owner), 'session': owner['session'], 'runId': owner['runId']}
            _frame, raw = _shared_result(flow, reference, original)
            return raw, reference
        if len(records) >= MAX_IMAGE_REQUESTS:
            raise _invalid('同一原图跨目标核字已用完请求预算，禁止换集重置')
        prompt, schema = names.single_frame_request(frame)
        return _call(flow, key, ledger, 'name-text', prompt, schema, [frame], original)


def _checked_results(flow, review, original):
    results, seen = {}, set()
    for record in review['checks']:
        if record.get('kind') == 'shared-name-text':
            frame, result = _shared_result(flow, record, original)
            key = names.frame_key(frame)
            if key in seen:
                raise _invalid('姓名核字凭证重复')
            seen.add(key)
            results[key] = result
            continue
        if record.get('kind') != 'name-text' or len(record.get('frames', [])) != 1:
            raise _invalid('姓名核字必须逐张原图独立请求')
        frame, = record['frames']
        _mapped_frames_valid(flow, record, original)
        prompt, schema = names.single_frame_request(frame)
        from desktop_identity_correction_runtime import _wire
        if (record['requestPrompt'] != _wire(prompt, schema, None, [frame])
                or record['schemaSha256'] != v.digest(schema)):
            raise _invalid('姓名核字请求混入了预期姓名或非单图输入')
        source = _source(flow, record)
        key = names.frame_key(frame)
        if key in seen:
            raise _invalid('姓名核字凭证重复')
        seen.add(key)
        results[key] = names.validate_name_text(source['result'], frame)
    return results


def validate_proof(flow, proof):
    """Return the exact ordinary material only after all extra evidence binds."""
    review = proof.get('nameEvidenceReview')
    if not isinstance(review, dict) or review.get('protocol') != PROTOCOL:
        raise _invalid('人物纠正缺少单图姓名证据核证')
    if not isinstance(review.get('checks'), list) or len(review['checks']) > MAX_IMAGE_REQUESTS:
        raise _invalid('姓名核证引用超出独立请求预算')
    original = _base(proof)
    if (original.get('nameEvidenceReview') or original.get('evidenceRevision')
            or review.get('originalProofSha256') != v.digest(original)):
        raise _invalid('姓名核证没有绑定原始完整视频裁决')
    # This call uses the ordinary native validator. The original full-video
    # proof remains exactly as returned, including any incorrect citations.
    recovery = review.get('citationRecovery')
    if recovery:
        from desktop_identity_citation_recovery import PROTOCOL as CITATION_PROTOCOL
        if (recovery != {'protocol': CITATION_PROTOCOL, 'originalProofSha256': v.digest(original)}
                or not proof.get('evidenceRevision')):
            raise _invalid('姓名引用恢复必须绑定原始已付费裁决及真实引文修订')
    material = _original_material(flow, original, bool(recovery))
    source = flow.completed_native_source(original['sessionSummary'], original['session'], original['runId'])
    target = original['group']['targetEpisode']
    if (material is None or source is None or source.get('transport') != 'gemini-native-video'
            or source.get('inputVideos') != 1
            or source.get('nativeVideoReceipt', {}).get('episode') != target
            or source.get('nativeVideoReceipt', {}).get('videoSHA256') != flow.videos[target]['sha256']
            or source.get('nativeVideoReceipt', {}).get('videoIncluded') is not True):
        raise _invalid('姓名证据修订不能代替原始完整目标视频裁决')
    plan = _citation_plan(original, bool(recovery))
    if review.get('planSha256') != v.digest(plan):
        raise _invalid('姓名核字候选范围已变化')
    allowed = {names.frame_key(frame) for frame in plan['frames']}
    results = _checked_results(flow, review, original)
    if not set(results).issubset(allowed):
        raise _invalid('姓名核字引用了原请求之外的图片')
    names.validate_evidence_only_revision(original['decision'], proof['decision'],
        original['group'], original['frames'], results, citation_recovery=bool(recovery))
    if recovery:
        from desktop_identity_citation_recovery import validate_target_scene_preservation
        validate_target_scene_preservation(original['decision'], proof['decision'],
            original['group'], original['frames'])
    # The provisional original may have invalid name citations; the revised
    # decision must still pass the unchanged strict final scoped validator.
    identity._scoped_plan(proof['decision'], proof['group'], proof['frames'])
    if proof.get('group') != original['group'] or proof.get('frames') != original['frames']:
        raise _invalid('证据修订改变了原文位置或原图范围')
    revision = proof.get('evidenceRevision')
    if revision:
        record = revision['request']
        if record.get('kind') != 'revision':
            raise _invalid('证据修订请求类型无效')
        result = _source(flow, record)['result']
        sources = _mapped_frames_valid(flow, record, original)
        if sources != original['frames']:
            raise _invalid('证据修订必须保留完整原始附件范围及顺序')
        if (record['session'] != proof['session'] or record['runId'] != proof['runId']
                or record['requestPrompt'] != proof['requestPrompt']
                or record['sessionSummary'] != proof['sessionSummary']
                or v.digest(result) != proof['callResultSha256']
                or result != {'decisions': [proof['decision']]}):
            raise _invalid('证据修订未绑定实际模型响应')
        # The appended provenance is also in the actual revision prompt; a
        # different video decision or transcription cannot be substituted.
        mapped_proof = {**proof, 'frames': deepcopy(record['frames'])}
        revision_material = flow._native_identity_proof_material(mapped_proof)
        expected_binding = _revision_binding(original, plan, review['checks'])
        if revision_material is None or revision_material.get('evidenceRevisionBinding') != expected_binding:
            raise _invalid('证据修订请求没有绑定原裁决及单图凭证')
        if (record.get('attachmentProtocol') == ATTACHMENT_PROTOCOL
                and revision_material.get('evidenceAttachmentBinding') != _attachment_binding(record)):
            raise _invalid('证据修订请求没有绑定原帧与本轮附件的精确映射')
        return {**revision_material, 'originalFrames': deepcopy(original['frames'])}
    if proof['decision'] != original['decision']:
        raise _invalid('没有实际证据修订请求不得改变原模型裁决')
    return material


def _revision_binding(original, plan, checks):
    return {'protocol': PROTOCOL, 'originalProofSha256': v.digest(original),
        'originalCallResultSha256': original['callResultSha256'],
        'originalRequestPromptSha256': hashlib.sha256(original['requestPrompt'].encode()).hexdigest(),
        'planSha256': v.digest(plan), 'checksSha256': v.digest(checks)}


def _preflight_path_failure(flow, record, ledger, original):
    """Recognize only the retained, reproducible legacy out-of-run PNG failure."""
    if (record.get('status') != 'failed' or record.get('errorCode') != 'INVALID_NATIVE_IMAGES'
            or record.get('kind') != 'name-text' or len(record.get('frames', [])) != 1
            or record.get('attachmentProtocol') is not None or 'sourceFrames' in record
            or record.get('runId') == flow.ctx.run_id
            or not re.fullmatch(r'gemini-identity-name-text-' + str(ledger['targetEpisode'])
                + r'-[a-f0-9]{12}', str(record.get('session')))):
        return False
    state = flow._content_block_ancestor(record['runId'])
    tag = {name: ledger[name] for name in ('protocol', 'contentKey', 'targetEpisode', 'model', 'targetVideoSha256')}
    source = state.get('sessions', {}).get(record.get('session'))
    if (state.get('status') != 'failed' or state.get('quiescent') is not True
            or source != {'identityEvidence': tag} or record.get('sessionSha256') != v.digest(source)):
        return False
    _mapped_frames_valid(flow, record, original)
    frame, = record['frames']
    prompt, schema = names.single_frame_request(frame)
    from desktop_identity_correction_runtime import _wire, _frames_valid
    if (record.get('requestPrompt') != _wire(prompt, schema, None, [frame])
            or record.get('schemaSha256') != v.digest(schema)
            or flow._native_identity_proof_material(original) is None):
        return False
    _frames_valid(flow, [frame])
    root = flow.ctx.store.directory(record['runId']).resolve(strict=True)
    original_root = flow.ctx.store.directory(original['runId']).resolve(strict=True)
    path = Path(frame['path'])
    if (path.is_relative_to(root) or not path.is_relative_to(original_root)
            or path.is_symlink() or path.resolve(strict=True) != path):
        return False
    # Use the unchanged transport guard itself. It runs before model-call
    # reservation, session creation, request construction, or HTTP dispatch.
    probe = SimpleNamespace(context=SimpleNamespace(run_dir=root), request=flow.request)
    try:
        NativeGeminiTextClient._original_image_parts(probe,
            [{'path': str(path), 'sha256': frame['sha256']}])
    except RunnerError as error:
        return error.code == 'INVALID_NATIVE_IMAGES' and str(error) == '原图附件必须位于本任务目录'
    return False


def _load(flow, original):
    from desktop_identity_correction_runtime import _history
    target = original['group']['targetEpisode']
    video_mode = _video_mode(original)
    key, history = _evidence_key(target, video_mode), _history(flow)
    ledger, _ = flow.desktop_checkpoint(key)
    if not ledger:
        for run_id, _state in history[1:]:
            ledger = flow.ctx.store.load_checkpoint(run_id, key)
            if ledger:
                break
    binding = _binding(flow, target, video_mode)
    name_scope, marker = _namespace(target, 'name-text', video_mode)
    revision_scope, _ = _namespace(target, 'revision', video_mode)
    observed = set()
    for run_id, state in history:
        for session, source in state.get('sessions', {}).items():
            tag = source.get(marker, {})
            marked = tag.get('protocol') == PROTOCOL and tag.get('targetEpisode') == target
            if marked and any(tag.get(name) != value for name, value in binding.items()):
                raise _invalid('姓名核字历史内容绑定不一致')
            if marked or session.startswith((f'gemini-{name_scope}-', f'gemini-{revision_scope}-')):
                observed.add((run_id, session))
    if not ledger:
        if observed:
            raise _invalid('姓名核字实际请求已存在，禁止删除账本后重置预算')
        return key, {**binding, 'requests': [], 'checks': {}, 'proofs': {}}
    ledger = deepcopy(ledger)
    if any(ledger.get(name) != value for name, value in binding.items()):
        raise _invalid('姓名核字账本与当前输入不一致')
    records = ledger.get('requests', [])
    recovered = False
    if isinstance(records, list):
        for index, record in enumerate(records):
            if record.get('status') == 'reserved':
                scope, marker = _namespace(target, record.get('kind'), video_mode)
                records[index] = reservation.recover_completed(flow, record, scope,
                    marker=marker, binding=binding, frames=record['frames'])
                recovered = True
    if (not isinstance(records, list) or observed != {(row.get('runId'), row.get('session')) for row in records}
            or sum(row.get('kind') == 'name-text' for row in records) > MAX_IMAGE_REQUESTS
            or sum(row.get('kind') == 'revision' for row in records) > MAX_REVISION_REQUESTS
            or sum(row.get('kind') == 'revision' and row.get('status') == 'completed' for row in records) > 1
            or any(row.get('kind') not in {'name-text', 'revision'} for row in records)):
        raise _invalid('姓名核字请求历史不完整或超出预算')
    for record in records:
        if record.get('status') == 'failed':
            if _preflight_path_failure(flow, record, ledger, original):
                # Preserve the failed reservation unchanged and keep counting
                # it against the independent six-record image allowance.
                recovery = {'runId': record['runId'], 'session': record['session'],
                    'recordSha256': v.digest(record), 'httpRequests': 0,
                    'reason': 'legacy-original-frame-outside-run-before-native-session'}
                recoveries = ledger.setdefault('preflightRecoveries', [])
                if recovery not in recoveries:
                    recoveries.append(recovery)
                continue
            _failed_source(flow, record)
        elif record.get('status') == 'completed':
            _source(flow, record)
        else:
            raise _invalid('姓名核字前次请求失败或状态未知，禁止重复发送')
    if recovered:
        flow.ctx.checkpoint(key, ledger)
    return key, ledger


def _call(flow, key, ledger, kind, prompt, schema, frames, original, attached_frames=None):
    from desktop_identity_correction_runtime import _wire
    limit = MAX_IMAGE_REQUESTS if kind == 'name-text' else MAX_REVISION_REQUESTS
    if sum(row['kind'] == kind for row in ledger['requests']) >= limit:
        raise _invalid('姓名核字或证据修订已用完独立请求预算')
    if kind == 'revision' and any(row['kind'] == kind and row['status'] == 'completed'
            for row in ledger['requests']):
        raise _invalid('证据修订已有完整响应，不得再次请求')
    target = ledger['targetEpisode']
    video_mode = _video_mode(original)
    if video_mode and kind == 'name-text':
        cache_key = names.name_text_cache_key(frames[0], flow.request['model'])
        if len(_shared_records(flow, cache_key, key, ledger)) >= MAX_IMAGE_REQUESTS:
            raise _invalid('同一原图跨目标核字已用完请求预算，禁止换集重置')
    scope, marker = _namespace(target, kind, video_mode)
    attached = _materialize_frames(flow, frames) if attached_frames is None else attached_frames
    record = {'kind': kind, 'status': 'reserved', 'runId': flow.ctx.run_id, 'session': reservation.session_name(scope),
        'frames': deepcopy(attached), 'sourceFrames': deepcopy(frames),
        'attachmentProtocol': ATTACHMENT_PROTOCOL, 'schemaSha256': v.digest(schema),
        'requestPrompt': _wire(prompt, schema, None, attached),
        'originalProofSha256': v.digest(original)}
    if video_mode:
        record['recoveryProtocol'] = VIDEO_PROTOCOL
    _mapped_frames_valid(flow, record, original)
    if video_mode:
        flow.identity_video_budget_reserve(kind, target, record['session'])
    ledger['requests'].append(record)
    flow.active()
    flow.ctx.checkpoint(key, ledger)
    flow.publish(f'正在逐图核实第{target}集姓名引文' if kind == 'name-text' else
        f'正在修订第{target}集姓名证据引用', stage='identity-correction')
    tag = _binding(flow, target, video_mode)
    try:
        raw, session = flow._ask_native(scope, prompt, schema, images=[frame['path'] for frame in attached],
            request_session=record['session'])
    except RunnerError as error:
        session = getattr(error, 'native_writer_session', None)
        if session:
            flow.ctx.save_session(session, {marker: tag})
            record.update(session=session, sessionSha256=v.digest(flow.ctx.session(session)))
        record.update(status='failed', errorCode=error.code)
        flow.ctx.checkpoint(key, ledger)
        disposition = _failed_source(flow, record)
        if sum(row['kind'] == kind for row in ledger['requests']) < limit:
            wait_native_retry(flow.ctx, flow.ctx.deadline,
                sum(row['kind'] == kind for row in ledger['requests']) - 1, disposition, flow.active)
            return _call(flow, key, ledger, kind, prompt, schema, frames, original, attached)
        raise
    flow.ctx.save_session(session, {marker: tag})
    record.update(status='completed', session=session, sessionSha256=v.digest(flow.ctx.session(session)),
        sessionSummary=deepcopy(flow.sessions[session]))
    flow.ctx.checkpoint(key, ledger)
    _source(flow, record)
    return raw, record


def ensure_proof(flow, original, *, citation_recovery=False):
    """Freeze verified citations, or obtain one real citation-only revision."""
    key, ledger = _load(flow, original)
    digest = v.digest(original)
    if digest in ledger['proofs']:
        proof = deepcopy(ledger['proofs'][digest])
        validate_proof(flow, proof)
        return proof
    plan = _citation_plan(original, citation_recovery)
    if citation_recovery and _original_material(flow, original, True) is None:
        raise _invalid('姓名引用恢复缺少原视频请求、结果或附件绑定')
    by_id = {frame['frameId']: frame for frame in plan['frames']}
    checks, results = [], {}
    # Check original references first. Neighbors are consulted only when a
    # literal name is missing; a good original image costs one call total.
    for claim in plan['claims']:
        candidates = [claim['originalFrameId'], *[item for item in claim['candidateFrameIds']
            if item != claim['originalFrameId']]]
        supported = False
        for frame_id in candidates:
            frame = by_id[frame_id]
            cache_key = names.name_text_cache_key(frame, flow.request['model'])
            if _video_mode(original):
                raw, record = _shared_name_text(flow, key, ledger, frame, original)
            elif cache_key in ledger['checks']:
                record = ledger['requests'][ledger['checks'][cache_key]]
                raw = _source(flow, record)['result']
            else:
                existing = [(index, row) for index, row in enumerate(ledger['requests'])
                    if row['kind'] == 'name-text' and row['status'] == 'completed' and len(row['frames']) == 1
                    and names.name_text_cache_key(row['frames'][0], flow.request['model']) == cache_key]
                if len(existing) > 1:
                    raise _invalid('同图姓名核证请求重复')
                if existing:
                    index, record = existing[0]
                    raw = _source(flow, record)['result']
                else:
                    prompt, schema = names.single_frame_request(frame)
                    raw, record = _call(flow, key, ledger, 'name-text', prompt, schema, [frame], original)
                    index = len(ledger['requests']) - 1
                ledger['checks'][cache_key] = index
                flow.ctx.checkpoint(key, ledger)
            result = names.validate_name_text(raw, frame)
            results[names.frame_key(frame)] = result
            if not any(row['session'] == record['session'] and row['runId'] == record['runId'] for row in checks):
                checks.append(deepcopy(record))
            links = names.verified_name_links({**plan, 'claims': [claim]}, results)
            if links[0]['verifiedFrameIds']:
                supported = True
                break
        if not supported:
            raise _invalid('已附姓名来源与邻帧均未看清原引文，保留未解决状态')
    review = {'protocol': PROTOCOL, 'originalProofSha256': digest,
        'planSha256': v.digest(plan), 'checks': checks}
    if citation_recovery:
        from desktop_identity_citation_recovery import PROTOCOL as CITATION_PROTOCOL
        review['citationRecovery'] = {'protocol': CITATION_PROTOCOL, 'originalProofSha256': digest}
    proof = {**deepcopy(original), 'nameEvidenceReview': review}
    try:
        if citation_recovery:
            raise ValueError('原始姓名引用必须经真实模型修订')
        names.validate_evidence_only_revision(original['decision'], original['decision'],
            original['group'], original['frames'], results)
    except ValueError:
        material = deepcopy(_original_material(flow, original, citation_recovery))
        if material is None:
            raise _invalid('证据修订缺少原始视频裁决')
        material['evidenceRevisionBinding'] = _revision_binding(original, plan, checks)
        attached = _materialize_frames(flow, original['frames'])
        material['originalFrames'] = deepcopy(attached)
        material['evidenceAttachmentBinding'] = _attachment_binding({
            'originalProofSha256': digest, 'sourceFrames': original['frames'], 'frames': attached})
        material['originalDecision'] = deepcopy(original['decision'])
        material['singleImageTranscriptions'] = results
        material['verifiedNameLinks'] = names.verified_name_links(plan, results)
        prompt = ('只修正原裁决的evidence引用；本请求没有新视频，不能重新判断身份或改写剧情。'
            '原完整视频裁决的groupId、resolution、canonicalName、reason、每个occurrenceId及其canonicalName全部原样保留。'
            '只可调整evidence中的frameId与quote，删除不必要的错误引文；每个位置仍须保留其原目标集场景证据。'
            '原目标集场景证据的frameId与quote逐字原样保留，只修姓名字卡引用。'
            '姓名逐字引文只能使用singleImageTranscriptions已单图看清文字的对应原图，不能挪用相邻图的文字。'
            '每个实际改名位置仍须有对应姓名来源图和原目标集场景图；不改名位置无需增加姓名字卡。'
            '禁止新增nameClaims、新姓名或新位置。只返回JSON。\n<identity_material>\n'
            + json.dumps(material, ensure_ascii=False, separators=(',', ':')) + '\n</identity_material>')
        schema = identity.scoped_decision_schema([original['group']])
        existing = [row for row in ledger['requests'] if row['kind'] == 'revision' and row['status'] == 'completed']
        if existing:
            record, = existing
            if record.get('originalProofSha256') != digest:
                raise _invalid('已用证据修订预算不能移给另一原始裁决')
            raw = _source(flow, record)['result']
        else:
            raw, record = _call(flow, key, ledger, 'revision', prompt, schema,
                original['frames'], original, attached)
        v.conform(raw, schema)
        if len(raw['decisions']) != 1:
            raise _invalid('证据修订必须恰好返回原目标组')
        proof = {**deepcopy(original), 'decision': deepcopy(raw['decisions'][0]),
            'session': record['session'], 'sessionSummary': deepcopy(record['sessionSummary']),
            'runId': record['runId'], 'callResultSha256': v.digest(raw),
            'requestPrompt': record['requestPrompt'], 'nameEvidenceReview': review,
            'evidenceRevision': {'originalProof': deepcopy(original), 'request': deepcopy(record)}}
    validate_proof(flow, proof)
    ledger['proofs'][digest] = deepcopy(proof)
    flow.active()
    flow.ctx.checkpoint(key, ledger)
    return proof
