"""Bounded, source-backed correction overlays for explicit attribution hints.

The original body and ordinary identity checkpoints remain immutable. Notes
locate questions; only completed video calls can authorize exact name spans.
"""
from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
import re

import desktop_identity_conflicts as identity
from desktop_identity_corrections import (discover_correction_hints, correction_groups,
    validate_correction_resolution)
from desktop_agent_workflow import validate_body
import media_tools as media
from desktop_media_validation_cache import digest as media_digest
import validation as v
from native_video_evidence import provider_matches_bound_session
import desktop_identity_reservation as reservation
from compact_native_patch_schema import generation_config, source_patch_wire_prompt
from gemini_writer_contract import bind_prompt
from native_gemini_video_transport import native_schema, PROFILE as VIDEO_PROFILE, PROVIDER
from run_store import RunnerError, atomic_json

PROTOCOL = 'identity-correction-video-v1'
UNRESOLVED_PROTOCOL = 'identity-unresolved-video-v1'
MAX_REQUESTS = 2


def _invalid(message):
    return RunnerError('DESKTOP_IDENTITY_CORRECTION_INVALID', message, 422)


def _mode(group=None, target=None):
    """Keep note corrections and unresolved-video recovery in separate ledgers."""
    protocol = (group or {}).get('recoveryProtocol')
    if protocol is None:
        return {'protocol': PROTOCOL, 'key': f'desktop-identity-correction-{target}',
            'scope': 'identity', 'marker': 'identityCorrection'}
    if protocol != UNRESOLVED_PROTOCOL or type(target) is not int or target < 1:
        raise _invalid('人物目标恢复协议或目标集无效')
    return {'protocol': protocol, 'key': f'desktop-identity-unresolved-target-{target}',
        'scope': f'identity-unresolved-video-{target}', 'marker': 'identityUnresolvedVideo'}


def _binding(flow, group, before):
    target = group['targetEpisode']
    return {'protocol': _mode(group, target)['protocol'], 'contentKey': flow.content_key,
        'targetEpisode': target, 'beforeBodySha256': v.digest(before),
        'sourcesSha256': v.digest(flow.sources),
        'hintsSha256': v.digest(group.get('correctionHints', [])), 'groupSha256': v.digest(group),
        'targetVideo': _video(flow, target)}


def _load(flow, target, history, *, group=None):
    key = _mode(group, target)['key']
    saved, origin = flow.desktop_checkpoint(key)
    if saved:
        return saved, origin
    # A skipped intermediate run must not reset the durable request allowance.
    for prior, _state in history[1:]:
        saved = flow.ctx.store.load_checkpoint(prior, key)
        if saved:
            return saved, prior
    return None, None


def _video(flow, target):
    video = flow.videos[target]
    path = Path(video['path'])
    if (video.get('episode') != target or not path.is_file() or path.is_symlink()
            or path.stat().st_size != video['sizeBytes'] or media_digest(flow, path) != video['sha256']):
        raise _invalid('人物纠正目标原MP4已变化')
    return {key: video[key] for key in ('episode', 'sha256', 'sizeBytes', 'durationSeconds')}


def _frames_valid(flow, frames):
    seen = set()
    for frame in frames:
        episode, second, frame_id = frame['episode'], frame['timeSeconds'], frame['frameId']
        video = flow.videos[episode]
        path = Path(frame['path'])
        if (frame_id in seen or not path.is_file() or path.is_symlink()
                or frame.get('videoSha256') != video['sha256']
                or type(second) not in (int, float) or not math.isfinite(second)
                or not 0 <= second < video['durationSeconds'] or media_digest(flow, path) != frame['sha256']):
            raise _invalid('人物纠正原图字节或来源绑定不一致')
        original = flow.preloaded_frame(episode, second)
        if original['sha256'] != frame['sha256'] or original['videoSha256'] != frame['videoSha256']:
            raise _invalid('人物纠正原图不属于绑定原视频')
        seen.add(frame_id)


def _evidence_frames(flow, group, attempt):
    target = group['targetEpisode']
    unresolved = _mode(group, target)['protocol'] == UNRESOLVED_PROTOCOL
    prepared = identity.scoped_groups([group], flow.sources, [])
    navigation = flow.scoped_identity_frame_groups(prepared)
    frames, coverage = flow.identity_evidence_frames(navigation,
        offsets=(0., .5) if attempt == 0 else (-.5, 1., 0.),
        prefix=f'correction-{target}-{attempt + 1}-name-')
    verified_locations = set()
    if unresolved:
        for witness in group.get('verifiedWitnessFrames', []):
            current = flow.preloaded_frame(witness['episode'], witness['timeSeconds'])
            if any(current.get(key) != witness.get(key)
                    for key in ('episode', 'timeSeconds', 'videoSha256', 'sha256')):
                raise _invalid('已核准姓名见证原图与当前原片字节不一致')
            location = (current['episode'], current['timeSeconds'])
            verified_locations.add(location)
            if not any((row['episode'], row['timeSeconds']) == location for row in frames):
                frames.append({**current, 'conflictGroupIds': [group['id']]})
    locations = {(frame['episode'], frame['timeSeconds']) for frame in frames}
    # A name card can animate in after its reported timestamp. Include the
    # adjacent full frame immediately, not only after a paid failed attempt.
    for frame in list(frames):
        if frame['episode'] == target:
            continue
        second = frame['timeSeconds'] + 1.
        location = (frame['episode'], second)
        if second < flow.videos[frame['episode']]['durationSeconds'] and location not in locations:
            frames.append({'frameId': f'correction-{target}-{attempt + 1}-adjacent-{len(frames) + 1}',
                **flow.preloaded_frame(frame['episode'], second), 'conflictGroupIds': [group['id']]})
            locations.add(location)
    # Source nameEvidence may itself be the mistaken attribution. Always add
    # independent target scene locations; the complete target MP4 is also sent.
    scenes = flow.sources[target].get('scenes', [])
    duration = flow.videos[target]['durationSeconds']
    if unresolved:
        valid = [index for index, scene in enumerate(scenes)
            if isinstance(scene, dict)
            and type(scene.get('start')) in (int, float)
            and type(scene.get('end')) in (int, float)
            and 0 <= scene['start'] <= scene['end'] <= duration]
        # At most 12 scene midpoints plus the final scene's later frame leave
        # at least 11 of the 24 attachment slots for name witnesses.
        selected = valid if len(valid) <= 12 else [
            valid[round(index * (len(valid) - 1) / 11)] for index in range(12)]
    else:
        selected = sorted({0, len(scenes) // 2, len(scenes) - 1}) if scenes else []
    times = []
    for index in selected:
        scene = scenes[index]
        start, end = scene.get('start'), scene.get('end')
        if type(start) in (int, float) and type(end) in (int, float) and 0 <= start <= end <= duration:
            times.append(min((start + end) / 2, max(0., duration - .01)))
            if index == (selected[-1] if unresolved else len(scenes) - 1):
                times.append(min(start + (end - start) * .8, max(0., duration - .01)))
    if not times:
        raise _invalid('目标集缺少已读场景定位，不能仅按疑似错误姓名证据判断')
    if unresolved:
        coverage = {**coverage, 'targetSceneCoverage': {
            'episode': target, 'sceneIndexBase': 0, 'sceneCount': len(scenes),
            'validSceneIndexes': valid, 'selectedSceneIndexes': selected,
            'omittedSceneIndexes': [index for index in valid if index not in selected],
            'sampling': 'all-valid-midpoints' if len(valid) <= 12 else 'equally-spaced-valid-midpoints',
            'sceneMidpointLimit': 12, 'selectedTimesSeconds': list(dict.fromkeys(times))}}
    for second in dict.fromkeys(times):
        if (target, second) not in locations:
            frames.append({'frameId': f'correction-{target}-{attempt + 1}-scene-{len(frames) + 1}',
                **flow.preloaded_frame(target, second), 'conflictGroupIds': [group['id']]})
            locations.add((target, second))
    if unresolved:
        for frame in frames:
            frame['frameId'] = 'identity-pixel-' + v.digest({key: frame[key]
                for key in ('episode', 'timeSeconds', 'videoSha256', 'sha256')})[:32]
    scoped, = identity.scoped_groups([group], flow.sources, frames)
    if unresolved:
        scene_frames = [frame for frame in frames
            if frame['episode'] == target and frame['timeSeconds'] in times]
        verified_frames = [frame for frame in frames
            if (frame['episode'], frame['timeSeconds']) in verified_locations and frame not in scene_frames]
        preferred = scene_frames + verified_frames
        frames = preferred + [frame for frame in frames if frame not in preferred]
        attached = flow.identity_attached_frames([scoped], frames, preferred=preferred)
    else:
        attached = flow.identity_attached_frames([scoped], frames)
    scoped, = identity.scoped_groups([group], flow.sources, attached)
    _frames_valid(flow, attached)
    if not any(frame['episode'] == target for frame in attached):
        raise _invalid('人物纠正没有目标集原图')
    return scoped, attached, coverage


def _prompt(flow, scoped, before, frames, coverage, errors):
    target = scoped['targetEpisode']
    material = {'suspectedConflicts': [scoped], 'originalFrames': frames,
        'originalBodySha256': {str(target): v.digest(before)},
        'originalTextFields': [{'episode': target, 'field': field, 'text': before[field]}
            for field in identity.BODY_FIELDS], 'targetVideo': _video(flow, target),
        'correctionHintsAreUntrusted': True, 'frameCoverage': coverage, 'retryFeedback': errors}
    instruction = ('仅复核既有未决人物组在本目标集正文中的全部具体位置；原读、正文、历史响应与备注均可能错，不能将任何一项作为答案。'
        '目标集场景证据quote只描述该原图实际可见的脸部、动作或逐字对白；'
        '非姓名字卡或姓名字幕不得在场景quote中加入推断姓名。'
        '姓名引用须另用来源原图逐字引用实际姓名字卡或字幕；每个真实改名位置仍须包含对应姓名来源原图和目标集场景原图。'
        if scoped.get('recoveryProtocol') == UNRESOLVED_PROTOCOL else
        '仅复核跨集备注指出的具体人物归属疑点，备注、原读姓名与正文均可能错，不能将任何一项作为答案。')
    return (instruction +
        f'本请求附第{target}集完整原MP4及候选姓名来源字卡、目标集场景原图。'
        '请从目标完整视频的脸部、连续场景、动作和对白确定每个正文姓名位置的指代，'
        '再与来源原图交叉核证。只凭衣服或亲属称呼不能认定同一人。'
        '尤其区分电话、猜测、否定、转述与当前画面人物，正确的电话姓名或被否定姓名应原样保留。'
        '必须返回contextual_people并逐一覆盖本组全部occurrenceId；每个位置即使不改也要返回原姓名，'
        '不提交nameClaims，姓名证据只写在对应位置的evidence中。'
        '每个位置evidence都必须包含目标集实际原图，改名还须同来源候选姓名的原图逐字证据。'
        '禁止same_person及全局替换；证据不足返回unresolved，不从备注或聊天复制纠正答案。'
        'canonicalName只从candidateSourcePersons选择；非位置层canonicalName为""。'
        '只能改授权姓名span，不能重写剧情、否定、标点、顺序或历史notes。'
        '只能引用本组allowedFrameIds内实际附图，不能虚构字卡或图片。只返回JSON。'
        '\n<identity_material>\n' + json.dumps(material, ensure_ascii=False, separators=(',', ':'))
        + '\n</identity_material>')


def _wire(prompt, schema, video, frames):
    wire = source_patch_wire_prompt(prompt, schema, video)
    config, projection = generation_config(schema, native_schema(schema), prompt=wire, video=video)
    if projection is not None:
        raise _invalid('人物纠正不允许来源投影')
    attachments = [{'path': str(Path(row['path']).resolve(strict=True)), 'sha256': row['sha256'],
        'sizeBytes': Path(row['path']).stat().st_size, 'mimeType': 'image/png'}
        for row in frames]
    return bind_prompt(wire, config['responseSchema'], video, attachments)


def _attempt_source(flow, attempt, target, *, group=None):
    mode = _mode(group, target)
    run = flow._content_block_ancestor(attempt['runId'])
    if not isinstance(run, dict):
        raise _invalid('人物纠正回执不属于当前输入前驱链')
    state = run.get('sessions', {}).get(attempt.get('session'), {})
    receipt = state.get('nativeVideoReceipt', {})
    expected_video = _video(flow, target)
    if attempt.get('reservationRecovery'):
        recovery = attempt['reservationRecovery']
        binding = recovery.get('binding')
        reservation.validate_recovery(flow, attempt, mode['scope'], marker=mode['marker'],
            binding=binding, video=flow.videos[target], frames=attempt['frames'], status='rejected')
    expected_images = {(str(Path(row['path']).resolve(strict=True)), row['sha256']) for row in attempt['frames']}
    actual_images = {(row.get('path'), row.get('sha256')) for row in receipt.get('originalImageAttachments', [])}
    if (not re.fullmatch('gemini-' + re.escape(mode['scope']) + '-[a-f0-9]{12}', str(attempt.get('session', '')))
            or state.get('transport') != 'gemini-native-video' or state.get('profile') != VIDEO_PROFILE
            or state.get('executionId') != run.get('executionId') or state.get('quiescent') is not True
            or state.get('httpRequests') != 1 or state.get('httpRequestBodySent') is not True
            or receipt.get('videoIncluded') is not True or state.get('inputVideos') != 1
            or receipt.get('callId') != state.get('attemptId')
            or not provider_matches_bound_session(flow, attempt['runId'], attempt.get('session'), receipt, run=run) or receipt.get('model') != flow.request['model']
            or receipt.get('effort') != 'provider_default'
            or receipt.get('promptSHA256') != hashlib.sha256(attempt['requestPrompt'].encode()).hexdigest()
            or receipt.get('schemaSHA256') != attempt['schemaSha256']
            or any(receipt.get(left) != expected_video[right] for left, right in
                (('episode', 'episode'), ('videoSHA256', 'sha256'), ('videoBytes', 'sizeBytes'),
                 ('durationSeconds', 'durationSeconds')))
            or actual_images != expected_images or len(actual_images) != len(attempt['frames'])
            or state.get('requestHash') != v.digest({'profile': VIDEO_PROFILE,
                'executionId': state.get('executionId'), 'requestSHA256': receipt.get('requestSHA256')})
            or attempt.get('sessionSha256') != v.digest(state)):
        raise _invalid('人物纠正缺少绑定完整目标视频和原图的真实HTTP凭证')
    _frames_valid(flow, attempt['frames'])
    return state


def _history(flow):
    history, run_id, request, seen = [], flow.ctx.run_id, flow.request, set()
    for _ in range(128):
        if run_id in seen:
            raise _invalid('人物纠正传输历史前驱循环')
        seen.add(run_id)
        run = flow._content_block_run(run_id)
        if not isinstance(run, dict):
            raise _invalid('人物纠正传输历史输入不一致')
        history.append((run_id, run))
        prior = request.get('input', {}).get('resumeFromRunId')
        if not prior:
            return history
        if not isinstance(prior, str) or not re.fullmatch('[a-f0-9]{32}', prior):
            raise _invalid('人物纠正前驱运行编号无效')
        previous = flow.ctx.store.request(prior)
        if request['input'].get('previousInputFingerprint') != previous.get('inputFingerprint'):
            raise _invalid('人物纠正前驱输入绑定不一致')
        run_id, request = prior, previous
    raise _invalid('人物纠正传输历史超出允许长度')


def _untagged_video_target(flow, name, state, *, group=None):
    """Observe paid full-video calls even if the post-HTTP tag was never saved.

    This only accounts for an existing request; it never authorizes its result.
    Scoped identity requests with text/images must not consume this allowance.
    """
    mode = _mode(group, (group or {}).get('targetEpisode'))
    receipt = state.get('nativeVideoReceipt', {})
    if (not re.fullmatch('gemini-' + re.escape(mode['scope']) + '-[a-f0-9]{12}', name)
            or state.get('transport') != 'gemini-native-video' or state.get('profile') != VIDEO_PROFILE
            or state.get('inputVideos') != 1 or receipt.get('videoIncluded') is not True):
        return None
    target = receipt.get('episode')
    if (type(target) is not int or target not in flow.videos
            or mode['protocol'] == UNRESOLVED_PROTOCOL and target != group['targetEpisode']):
        raise _invalid('未标记人物纠正请求的目标集绑定无效')
    expected = _video(flow, target)
    if any(receipt.get(left) != expected[right] for left, right in
            (('videoSHA256', 'sha256'), ('videoBytes', 'sizeBytes'), ('durationSeconds', 'durationSeconds'))):
        raise _invalid('未标记人物纠正请求与目标原视频不一致')
    return target


def _observed_attempts(flow, target, history, attempts=(), *, group=None):
    mode = _mode(group, target)
    observed = set()
    for run_id, run in history:
        for name, state in run.get('sessions', {}).items():
            tag = state.get(mode['marker'], {})
            if tag.get('protocol') == mode['protocol'] and tag.get('targetEpisode') == target:
                if tag.get('contentKey') != flow.content_key:
                    raise _invalid('人物纠正历史内容绑定不一致')
                observed.add((run_id, name))
            elif any(row.get('reservationRecovery') and row.get('runId') == run_id
                    and row.get('session') == name for row in attempts):
                observed.add((run_id, name))
            elif _untagged_video_target(flow, name, state, group=group) == target:
                observed.add((run_id, name))
    return observed


def _proof_valid(flow, proof, attempt, base_group, before, *, citation_recovery=False):
    if attempt.get('reservationRecovery'):
        expected = _binding(flow, base_group, before)
        if attempt['reservationRecovery'].get('binding') != expected:
            raise _invalid('人物纠正预留对账与原文、来源或线索不一致')
    if proof.get('evidenceRevision'):
        from desktop_identity_evidence_runtime import validate_proof
        original = proof['evidenceRevision']['originalProof']
        _proof_valid(flow, original, attempt, base_group, before,
            citation_recovery=bool(proof.get('nameEvidenceReview', {}).get('citationRecovery')))
        validate_proof(flow, proof)
        try:
            resolution = validate_correction_resolution(proof['decision'], proof['group'],
                {base_group['targetEpisode']: before}, proof['frames'])
        except ValueError as error:
            raise _invalid('人物纠正裁决无效：' + str(error)) from error
        return validate_body(resolution['bodies'][base_group['targetEpisode']], base_group['targetEpisode'], flow.tolerance)
    source = _attempt_source(flow, attempt, base_group['targetEpisode'], group=base_group)
    expected, = identity.scoped_groups([base_group], flow.sources, attempt['frames'])
    if (source.get('status') != 'completed' or proof.get('group') != expected
            or proof.get('session') != attempt.get('session') or proof.get('runId') != attempt['runId']
            or proof.get('requestPrompt') != attempt['requestPrompt'] or proof.get('frames') != attempt['frames']
            or proof.get('callResultSha256') != v.digest(source.get('result'))):
        raise _invalid('人物纠正裁决与实际请求、原文位置不一致')
    # Preserve useful structural feedback before the native validator returns
    # its deliberately boolean provenance result. No payload or secret is used.
    if citation_recovery:
        from desktop_identity_citation_recovery import validate_candidate
        validate_candidate(proof['decision'], expected, proof['frames'], before)
        material = flow._native_identity_proof_material(proof, citation_recovery=True)
        if (material is None or material['originalBodySha256'].get(str(base_group['targetEpisode'])) != v.digest(before)):
            raise _invalid('姓名引用恢复未绑定原视频、原请求及目标原文')
        return None  # Admission only: never a valid or installable body.
    try:
        resolution = validate_correction_resolution(proof['decision'], expected,
            {base_group['targetEpisode']: before}, proof['frames'])
    except ValueError as error:
        raise _invalid('人物纠正裁决无效：' + str(error)) from error
    if not flow.identity_proof_valid(proof):
        raise _invalid('人物纠正裁决缺少一致的实际请求与原图凭证')
    material = flow._validated_identity_proof_material(proof)
    if material['originalBodySha256'].get(str(base_group['targetEpisode'])) != v.digest(before):
        raise _invalid('人物纠正未绑定目标原文')
    if resolution['unresolvedGroupIds']:
        raise _invalid('未解决的人物纠正不能冻结')
    return validate_body(resolution['bodies'][base_group['targetEpisode']], base_group['targetEpisode'], flow.tolerance)


def _rejected_proof(flow, attempt, base_group, before, *, citation_recovery=False):
    """Revalidate an already-paid response; never change its decision or scope."""
    if attempt.get('status') != 'rejected':
        raise _invalid('只有已完成但未冻结的裁决可以重新验证')
    source = _attempt_source(flow, attempt, base_group['targetEpisode'], group=base_group)
    scoped, = identity.scoped_groups([base_group], flow.sources, attempt['frames'])
    schema = identity.scoped_decision_schema([scoped])
    raw = source.get('result')
    if source.get('status') != 'completed' or attempt['schemaSha256'] != v.digest(schema):
        raise _invalid('人物纠正重新验证缺少原请求合同')
    v.conform(raw, schema)
    if len(raw['decisions']) != 1:
        raise _invalid('人物纠正重新验证必须恰好包含原目标组')
    receipt = source['nativeVideoReceipt']
    if receipt.get('status') != 'completed':
        raise _invalid('人物纠正重新验证缺少完成回执')
    call_digest = v.digest(raw)
    # This is the same deterministic summary produced after _ask_native.
    # Its source remains the immutable transport result and receipt, and the
    # ordinary native proof validator below independently rechecks that source.
    summary = {'status': 'completed', 'transport': source['transport'],
        'profile': flow.writer_profile, 'model': receipt['model'], 'effort': receipt['effort'],
        'executionId': source['executionId'], 'resultSha256': call_digest,
        'callResultSha256': call_digest, 'startedAt': source['startedAt'],
        'completedAt': source['completedAt'],
        **{name: receipt[name] for name in ('requestSHA256', 'responseSHA256', 'callId',
            'finishReason', 'candidateCount')},
        'quiescent': source['quiescent'], 'httpRequests': source['httpRequests'],
        'requestHash': source['requestHash'], 'nativeReceiptSHA256': v.digest(receipt), 'toolCount': 0}
    proof = {'group': scoped, 'decision': deepcopy(raw['decisions'][0]),
        'frames': deepcopy(attempt['frames']), 'session': attempt['session'],
        'sessionSummary': summary, 'runId': attempt['runId'],
        'callResultSha256': call_digest, 'requestPrompt': attempt['requestPrompt']}
    _proof_valid(flow, proof, attempt, base_group, before, citation_recovery=citation_recovery)
    return proof


def _proof_attempt(saved):
    """An earlier paid response stays bound to its own attempt, not the last."""
    recovery = saved.get('evidenceRepair', {})
    from desktop_identity_citation_recovery import PROTOCOL as CITATION_PROTOCOL
    if recovery.get('protocol') != CITATION_PROTOCOL:
        return saved['attempts'][-1]
    found = [row for row in saved['attempts'] if row['number'] == recovery.get('originalAttemptNumber')]
    if len(found) != 1:
        raise _invalid('姓名引用恢复缺少原视频请求序号')
    attempt, = found
    if (attempt.get('session') != recovery.get('session') or attempt.get('runId') != recovery.get('runId')
            or recovery.get('attemptsSha256') != v.digest(saved['attempts'])):
        raise _invalid('姓名引用恢复改变了已付费原视频账本')
    if saved.get('proof'):
        original = saved['proof'].get('evidenceRevision', {}).get('originalProof')
        if original is None or v.digest(original) != recovery.get('originalProofSha256'):
            raise _invalid('姓名引用恢复凭证未绑定所选原始响应')
    return attempt


def _recover_citations(flow, saved, group, before):
    """Reuse an eligible paid response; no video call or old record is changed."""
    from desktop_identity_citation_recovery import PROTOCOL as CITATION_PROTOCOL, semantic_projection
    from desktop_identity_evidence_runtime import ensure_proof
    if _mode(group, group['targetEpisode'])['protocol'] != UNRESOLVED_PROTOCOL:
        return False
    completed = [row for row in saved['attempts'] if row.get('status') == 'rejected']
    if not completed:
        return False
    projections = []
    for attempt in completed:
        source = _attempt_source(flow, attempt, group['targetEpisode'], group=group)
        scoped, = identity.scoped_groups([group], flow.sources, attempt['frames'])
        raw = source.get('result')
        try:
            v.conform(raw, identity.scoped_decision_schema([scoped]))
            if len(raw['decisions']) != 1 or raw['decisions'][0].get('resolution') != 'contextual_people':
                return False
            projection = semantic_projection(raw['decisions'][0])
        except (KeyError, ValueError, TypeError):
            # A structural rejection is not citation-only. Preserve the
            # ordinary bounded video repair path; native receipt failures
            # above remain hard errors rather than being swallowed here.
            return False
        projections.append(projection)
    if any(value != projections[0] for value in projections[1:]):
        raise _invalid('已付费原视频身份决定不一致，不能选择早期响应修引用')
    previous = saved.get('evidenceRepair', {})
    if previous.get('protocol') == CITATION_PROTOCOL:
        choices = [_proof_attempt(saved)]
    else:
        choices = completed
    selected = None
    for attempt in choices:
        try:
            original = _rejected_proof(flow, attempt, group, before, citation_recovery=True)
        except (KeyError, ValueError, RunnerError):
            if previous.get('protocol') == CITATION_PROTOCOL:
                raise
            continue
        selected = attempt, original
        break
    if selected is None:
        return False
    attempt, original = selected
    binding = {'protocol': CITATION_PROTOCOL, 'originalAttemptNumber': attempt['number'],
        'runId': attempt['runId'], 'session': attempt['session'],
        'originalProofSha256': v.digest(original), 'attemptsSha256': v.digest(saved['attempts'])}
    if previous.get('protocol') == CITATION_PROTOCOL and any(previous.get(k) != value for k, value in binding.items()):
        raise _invalid('姓名引用恢复的原始视频响应绑定已变化')
    saved['evidenceRepair'] = {**binding, 'status': 'pending'}
    flow.active()
    flow.ctx.checkpoint(_mode(group, group['targetEpisode'])['key'], saved)
    saved['proof'] = ensure_proof(flow, original, citation_recovery=True)
    saved['evidenceRepair']['status'] = 'completed'
    flow.active()
    flow.ctx.checkpoint(_mode(group, group['targetEpisode'])['key'], saved)
    return True


def _receipt(flow, before, after, proof):
    delivered = {key: after[key] for key in ('episode', 'summary', 'synopsis', 'content')}
    return {'episode': after['episode'], 'session': proof['session'], 'bodySha256': v.digest(delivered),
        'counts': {key: v.count(after[key]) for key in v.TARGETS},
        'completedAt': proof['sessionSummary']['completedAt'], 'factualAccuracyVerified': False,
        'derivation': {'kind': 'native-identity-scoped-patch', 'beforeBody': deepcopy(before),
            'beforeBodySha256': v.digest(before), 'groupProofs': [deepcopy(proof)],
            'callResultSha256': proof['callResultSha256']}}


def _delivery_provenance(flow, source_run):
    """Annotate public copies only after the original proof has been checked."""
    if source_run == flow.ctx.run_id:
        return {}
    previous = flow.request.get('input', {}).get('resumeFromRunId')
    if not previous:
        raise _invalid('复用裁决缺少当前直接前驱')
    flow._content_block_ancestor(previous)
    flow._content_block_ancestor(source_run)
    return {'reusedFromRunId': previous, 'originalRunId': source_run}


def _install(flow, saved):
    target, body, proof = saved['targetEpisode'], saved['afterBody'], saved['proof']
    from desktop_identity_evidence_runtime import validate_proof
    validate_proof(flow, proof)
    if not flow.restore_session_valid(proof['sessionSummary'], saved['receipt'], body, proof['runId']):
        raise _invalid('人物纠正正文不能沿实际原生回执重放')
    provenance = _delivery_provenance(flow, proof['runId'])
    flow.active()
    with flow.lock:
        flow.sessions[proof['session']] = {**deepcopy(proof['sessionSummary']), **provenance}
        flow.bodies[target] = deepcopy(body)
        flow.body_records[target] = {**deepcopy(saved['receipt']), **provenance}
        # Historical notes are deliberately neither cleared nor rewritten.
        if not any(record.get('type') == 'identity-attribution-correction'
                and record.get('groupId') == proof['group']['id'] for record in flow.repairs):
            flow.repairs.append({'type': 'identity-attribution-correction', 'targetEpisode': target,
                'groupId': proof['group']['id'], 'session': proof['session'],
                'requestsUsed': saved['requestsUsed'], 'reviewedSpanCount': len(proof['decision']['occurrences']),
                'beforeBodySha256': saved['beforeBodySha256'], 'afterBodySha256': v.digest(body),
                'factualAccuracyVerified': False, 'status': 'committed'})
    atomic_json(flow.root / 'episodes' / f'{target}.json', body)
    flow.publish(f'第{target}集人物归属已按原片逐位置核对，正在整理核心表', stage='build-core')


def resolve_corrections(flow):
    if (flow.kind != 'original' or flow.request.get('actualEngine') != 'gemini-native'
            or not flow.request.get('originalNativeAllGemini')):
        return
    base = deepcopy(flow.bodies)
    initial_hints = discover_correction_hints(flow.sources, base)
    history = _history(flow)
    targets = {hint['targetEpisode'] for hint in initial_hints}
    targets.update(state['identityCorrection']['targetEpisode'] for _, run in history
        for state in run.get('sessions', {}).values()
        if state.get('identityCorrection', {}).get('protocol') == PROTOCOL)
    targets.update(target for _, run in history for name, state in run.get('sessions', {}).items()
        if not state.get('identityCorrection')
        and (target := _untagged_video_target(flow, name, state)) is not None)
    saved_by_target = {}
    for target in sorted(targets):
        if target not in base:
            raise _invalid('人物纠正历史目标正文缺失')
        saved, _ = _load(flow, target, history)
        if not saved and _observed_attempts(flow, target, history):
            raise _invalid('人物纠正实际调用已存在但检查点缺失，禁止重新发送')
        if saved:
            saved_by_target[target] = saved
            if saved.get('status') == 'committed' and base[target] == saved.get('afterBody'):
                base[target] = deepcopy(saved['beforeBody'])
    hints = discover_correction_hints(flow.sources, base)
    groups = correction_groups(hints, flow.sources, base)
    if set(saved_by_target) - {group['targetEpisode'] for group in groups}:
        raise _invalid('历史人物纠正线索已变化，不能丢弃检查点或重置预算')
    for group in groups:
        resolve_target(flow, group, base[group['targetEpisode']], history, install=True)


def resolve_target(flow, group, before, history=None, *, install=False, reservation_guard=None):
    """Freeze one bounded full-video target proof; installation is caller-owned.

    A shared-plan guard must reserve its slot before this target reserves a call.
    Existing native receipts are replayed without calling that guard again.
    """
    if (flow.kind != 'original' or flow.request.get('actualEngine') != 'gemini-native'
            or not flow.request.get('originalNativeAllGemini')):
        raise _invalid('人物目标复核仅适用于显式原文Gemini流程')
    group, before = deepcopy(group), deepcopy(before)
    target = group['targetEpisode']
    mode = _mode(group, target)
    if mode['protocol'] == UNRESOLVED_PROTOCOL:
        if install:
            raise _invalid('未决目标只能返回已冻结证明，不能单独安装正文')
        occurrences = group.get('occurrences')
        if (not isinstance(occurrences, list) or not occurrences
                or any(row.get('episode') != target or row.get('field') not in identity.BODY_FIELDS
                    for row in occurrences)):
            raise _invalid('未决目标复核只允许本集全部授权正文位置，历史备注不改写')
    history = _history(flow) if history is None else history
    key = mode['key']
    binding = _binding(flow, group, before)
    saved, _origin = _load(flow, target, history, group=group)
    saved = deepcopy(saved)
    allowed_bodies = (before, saved.get('afterBody')) if install and saved else (before,)
    if flow.bodies.get(target) not in allowed_bodies:
        raise _invalid('人物目标复核不能覆盖已改变的正文')
    recovered = False
    if saved and isinstance(saved.get('attempts'), list):
        for index, attempt in enumerate(saved['attempts']):
            if attempt.get('status') == 'reserved':
                try:
                    saved['attempts'][index] = reservation.recover_completed(flow, attempt, mode['scope'],
                        marker=mode['marker'], binding=binding, video=flow.videos[target],
                        frames=attempt['frames'], status='rejected')
                except RunnerError as error:
                    raise _invalid(str(error)) from error
                recovered = True
    observed = _observed_attempts(flow, target, history, saved.get('attempts', []) if saved else (), group=group)
    if saved:
        if (any(saved.get(name) != value for name, value in binding.items())
                or saved.get('beforeBody') != before or saved.get('status') not in {'pending', 'committed'}
                or type(saved.get('requestsUsed')) is not int or not 0 <= saved['requestsUsed'] <= MAX_REQUESTS
                or not isinstance(saved.get('attempts'), list) or len(saved['attempts']) != saved['requestsUsed']):
            raise _invalid('人物纠正检查点与来源、线索或预算不一致')
        if observed != {(attempt.get('runId'), attempt.get('session')) for attempt in saved['attempts']}:
            raise _invalid('人物纠正传输历史不完整，禁止重置预算')
        for index, attempt in enumerate(saved['attempts']):
            if attempt.get('number') != index + 1 or attempt.get('status') not in {'failed', 'rejected', 'accepted'}:
                raise _invalid('人物纠正上次请求状态未知，禁止重复发送')
            if attempt.get('reservationRecovery') and attempt['reservationRecovery'].get('binding') != binding:
                raise _invalid('人物纠正预留对账与账本输入不一致')
            source = _attempt_source(flow, attempt, target, group=group)
            if source.get('status') != ('failed' if attempt['status'] == 'failed' else 'completed'):
                raise _invalid('人物纠正请求状态与实际HTTP不一致')
        if recovered:
            flow.ctx.checkpoint(key, saved)
        if saved.get('proof'):
            after = _proof_valid(flow, saved['proof'], _proof_attempt(saved), group, before)
            expected_receipt = _receipt(flow, before, after, saved['proof'])
            if saved['status'] == 'committed':
                if saved.get('afterBody') != after or saved.get('receipt') != expected_receipt:
                    raise _invalid('人物纠正提交结果被改变')
                if install:
                    _install(flow, saved)
                return saved
        elif saved['status'] == 'committed' or any(a['status'] == 'accepted' for a in saved['attempts']):
            raise _invalid('人物纠正冻结组缺少有效模型证明')
        if saved.get('terminalFailure'):
            raise RunnerError('DESKTOP_IDENTITY_CORRECTION_UNRESOLVED', '前次人物纠正因安全或预算限制终止', 422)
        if not saved.get('proof') and saved['attempts'] and saved['attempts'][-1]['status'] == 'rejected':
            # A validator repair must not discard a completed paid call or
            # reset its allowance. Recheck the last response against its
            # original prompt, schema, media, result and transport receipt.
            # Invalid responses stay rejected and retain the spent budget.
            try:
                proof = _rejected_proof(flow, saved['attempts'][-1], group, before)
            except (KeyError, ValueError, RunnerError):
                _recover_citations(flow, saved, group, before)
            else:
                from desktop_identity_evidence_runtime import ensure_proof
                saved['proof'] = ensure_proof(flow, proof)
                saved['evidenceRepair'] = {'status': 'completed',
                    'originalAttemptNumber': saved['attempts'][-1]['number'],
                    'originalDisposition': saved['attempts'][-1]['status']}
                flow.active()
                flow.ctx.checkpoint(key, saved)
    else:
        if observed:
            raise _invalid('人物纠正实际调用已存在但检查点缺失，禁止重新发送')
        saved = {**binding, 'status': 'pending', 'beforeBody': deepcopy(before),
            'requestsUsed': 0, 'attempts': [], 'errors': [], 'proof': None}
    while not saved.get('proof') and saved['requestsUsed'] < MAX_REQUESTS:
        attempt_index = saved['requestsUsed']
        scoped, frames, coverage = _evidence_frames(flow, group, attempt_index)
        prompt = _prompt(flow, scoped, before, frames, coverage, saved['errors'])
        schema = identity.scoped_decision_schema([scoped])
        wire = _wire(prompt, schema, flow.videos[target], frames)
        attempt = {'number': attempt_index + 1, 'status': 'reserved', 'runId': flow.ctx.run_id,
            'session': reservation.session_name(mode['scope']),
            'requestPrompt': wire, 'schemaSha256': v.digest(schema), 'frames': deepcopy(frames)}
        flow.active()
        if reservation_guard is not None:
            reservation_guard(target, attempt['number'], attempt['session'])
        saved['requestsUsed'] += 1
        saved['attempts'].append(attempt)
        flow.active()
        flow.ctx.checkpoint(key, saved)  # Durable allowance before any model I/O.
        flow.publish(f'正在核对第{target}集人物归属疑点（{attempt["number"]}/{MAX_REQUESTS}）',
            stage='identity-correction')
        try:
            raw, session = flow._ask_native(mode['scope'], prompt, schema,
                video=flow.videos[target], images=[row['path'] for row in frames],
                request_session=attempt['session'])
        except RunnerError as error:
            state = getattr(error, 'native_writer_state', {})
            session = getattr(error, 'native_writer_session', None)
            if session and state:
                flow.ctx.save_session(session, {mode['marker']: deepcopy(binding)})
                state = flow.ctx.session(session)
            attempt.update(status='failed', session=session, sessionSha256=v.digest(state))
            saved['errors'].append({'attempt': attempt['number'], 'code': error.code})
            if error.code == 'PROVIDER_CONTENT_BLOCKED' or 'BUDGET' in error.code:
                saved['terminalFailure'] = error.code
            flow.ctx.checkpoint(key, saved)
            raise
        flow.ctx.save_session(session, {mode['marker']: deepcopy(binding)})
        state = flow.ctx.session(session)
        attempt.update(status='rejected', session=session, sessionSha256=v.digest(state))
        try:
            v.conform(raw, schema)
            if len(raw['decisions']) != 1:
                raise v.InvalidOutput('人物纠正本轮必须恰好返回一个目标组')
            proof = {'group': scoped, 'decision': deepcopy(raw['decisions'][0]), 'frames': frames,
                'session': session, 'sessionSummary': deepcopy(flow.sessions[session]),
                'runId': flow.ctx.run_id, 'callResultSha256': v.digest(raw),
                'requestPrompt': flow.identity_request_prompt(session, prompt, schema, [row['path'] for row in frames])}
            _proof_valid(flow, proof, attempt, group, before)
        except (KeyError, ValueError, RunnerError) as error:
            saved['errors'].append({'attempt': attempt['number'], 'error': str(error)[:900]})
        else:
            # Preserve the completed full-video attempt before a separate
            # image evidence stage. Its failure must not trigger another
            # full-video request or erase this already-paid decision.
            flow.ctx.checkpoint(key, saved)
            from desktop_identity_evidence_runtime import ensure_proof
            saved['proof'] = ensure_proof(flow, proof)
            attempt['status'] = 'accepted'
        flow.ctx.checkpoint(key, saved)  # Freeze proof before installing any body overlay.
        if not saved.get('proof') and attempt['status'] == 'rejected':
            # A repairable paid response enters citation repair in this run;
            # it must not consume another complete video just for a bad cite.
            _recover_citations(flow, saved, group, before)
    if not saved.get('proof'):
        raise RunnerError('DESKTOP_IDENTITY_CORRECTION_UNRESOLVED',
            f'第{target}集人物归属仍未解决，已用完两次真实请求预算', 422)
    after = _proof_valid(flow, saved['proof'], _proof_attempt(saved), group, before)
    saved.update(status='committed', afterBody=after, receipt=_receipt(flow, before, after, saved['proof']))
    flow.ctx.checkpoint(key, saved)
    if install:
        _install(flow, saved)
    return saved
