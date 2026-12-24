"""Complete unresolved body mentions using the existing full-video proof path.

Original sources, notes, completed body checkpoints and prior proofs remain
immutable. Target proofs are frozen independently and committed together.
"""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
import re
import threading

import desktop_identity_conflicts as identity
import desktop_identity_correction_runtime as correction
from desktop_identity_corrections import (unresolved_target_groups, _people,
    _witness_eligible, _witness_rank)
from run_store import RunnerError
import validation as v

PROTOCOL = 'identity-unresolved-video-v1'
KEY = 'desktop-identity-unresolved-video-plan'
MAX_SHARED_IMAGE_REQUESTS = 12
MAX_SHARED_REVISION_REQUESTS = 2
MAX_SHARED_VIDEO_REPAIRS = 2
WRITER_CONCURRENCY = 6


def _invalid(message):
    return RunnerError('DESKTOP_IDENTITY_VIDEO_INVALID', message, 422)


def _normalized(groups):
    result = []
    for group in groups:
        result.append({'id': group['id'], 'variants': deepcopy(group['variants']),
            'sourcePersons': deepcopy(group['sourcePersons']),
            'occurrences': [{key: deepcopy(row[key]) for key in
                ('episode', 'field', 'variant', 'start', 'end', 'before')}
                for row in group['occurrences']]})
    return sorted(result, key=lambda group: group['id'])


def _target_groups(flow, groups, preserved_proofs):
    targets = unresolved_target_groups(groups, flow.sources, flow.bodies)
    people, _names = _people(flow.sources)
    for proof in preserved_proofs:
        if not flow.identity_proof_valid(proof):
            raise _invalid('未决原视频复核不能复用无效的历史人物凭证')
    for group in targets:
        target = group['targetEpisode']
        # This searches the whole season, but only a bounded set of locally
        # relevant witnesses enters this target's request.
        proposed, = flow.identity_witness_candidates([group])
        witnesses = deepcopy(proposed.get('witnessSourcePersons', []))
        verified_frames = []
        for proof in preserved_proofs:
            decision = proof['decision']
            claimed = {decision.get('canonicalName')} - {None, ''}
            claimed.update(row.get('canonicalName') for row in decision.get('occurrences', []))
            claimed.discard(None)
            for name in sorted(claimed):
                candidates = [row for row in people if row['episode'] != target
                    and row['person']['name'] == name and _witness_eligible(row)]
                for row in sorted(candidates, key=lambda row: _witness_rank(row, {target}))[:1]:
                    witnesses.append({**deepcopy(row), 'witness': True,
                        'selectionReason': '已认证历史裁决的原读姓名候选；本次正文指代仍须完整目标原片核证'})
            quoted = {row['frameId'] for row in decision.get('evidence', [])}
            quoted.update(row['frameId'] for occurrence in decision.get('occurrences', [])
                for row in occurrence.get('evidence', []))
            verified_frames.extend(deepcopy(frame) for frame in proof['frames']
                if frame['frameId'] in quoted)
        unique = {}
        for row in witnesses:
            key = (row['episode'], row['sourcePersonIndex'])
            expected = flow.sources[row['episode']]['persons'][row['sourcePersonIndex']]
            if row['person'] != expected or row.get('sourceObservationSha256') != v.digest(flow.sources[row['episode']]):
                raise _invalid('未决原视频候选不是现有全季原读人物')
            unique.setdefault(key, row)
        group['witnessSourcePersons'] = list(unique.values())
        allowed_episodes = {row['episode'] for row in group['sourcePersons'] + group['witnessSourcePersons']}
        group['verifiedWitnessFrames'] = [frame for frame in verified_frames if frame['episode'] in allowed_episodes]
        group['preservedProofSHA256'] = [v.digest(proof) for proof in preserved_proofs]
        group['id'] = 'identity-video-target-' + v.digest({key: value for key, value in group.items() if key != 'id'})[:24]
    return targets


def _load(flow, history):
    for run_id, _state in history:
        saved = flow.ctx.store.load_checkpoint(run_id, KEY)
        if saved:
            return deepcopy(saved)
    return None


def _observed(history):
    result = {}
    prefixes = ('gemini-identity-unresolved-video-', 'gemini-identity-unresolved-name-text-',
        'gemini-identity-unresolved-evidence-revision-')
    for run_id, state in history:
        for session, row in state.get('sessions', {}).items():
            if session.startswith(prefixes):
                result[(run_id, session)] = row
    return result


def _plan(flow, groups, targets, preserved_proofs, history):
    limits = {'video': len(targets) + min(MAX_SHARED_VIDEO_REPAIRS, len(targets)),
        'name-text': MAX_SHARED_IMAGE_REQUESTS,
        'revision': min(MAX_SHARED_REVISION_REQUESTS, len(targets))}
    binding = {'protocol': PROTOCOL, 'contentKey': flow.content_key,
        'model': flow.request['model'], 'effort': flow.request['effort'],
        'sourcesSha256': v.digest(flow.sources), 'bodySetSha256': v.digest(flow.bodies),
        'pendingGroupsSha256': v.digest(groups), 'targetGroupsSha256': v.digest(targets),
        'preservedProofsSha256': v.digest(preserved_proofs),
        'targetEpisodes': [group['targetEpisode'] for group in targets], 'limits': limits}
    saved = _load(flow, history)
    observed = _observed(history)
    if saved is None:
        if observed:
            raise _invalid('未决原视频真实请求已存在但总预算账本缺失')
        saved = {**binding, 'reservations': [], 'status': 'pending'}
        flow.active()
        flow.ctx.checkpoint(KEY, saved)
    if any(saved.get(key) != value for key, value in binding.items()):
        raise _invalid('未决原视频计划与原始正文、来源、凭证或预算不一致')
    records = saved.get('reservations')
    if not isinstance(records, list) or saved.get('status') not in ('pending', 'proved'):
        raise _invalid('未决原视频总预算账本无效')
    indexed = {}
    counts = Counter()
    for row in records:
        key = (row.get('runId'), row.get('session'))
        kind, target = row.get('kind'), row.get('targetEpisode')
        if (kind not in limits or target not in binding['targetEpisodes'] or key in indexed
                or not isinstance(key[0], str) or not isinstance(key[1], str)):
            raise _invalid('未决原视频总预算预留记录无效')
        label = {'video': 'video', 'name-text': 'name-text', 'revision': 'evidence-revision'}[kind]
        if not re.fullmatch(r'gemini-identity-unresolved-' + label + '-' + str(target) + r'-[a-f0-9]{12}', key[1]):
            raise _invalid('未决原视频总预算与实际请求阶段或目标不一致')
        if kind == 'video' and row.get('attemptNumber') not in (1, 2):
            raise _invalid('未决原视频总预算缺少原目标请求序号')
        indexed[key] = row
        counts[kind] += 1
    if any(counts[kind] > maximum for kind, maximum in limits.items()) or set(observed) != set(indexed):
        raise _invalid('未决原视频真实请求与持久总预算不一致')
    if sum(row['kind'] == 'video' and row['attemptNumber'] > 1 for row in records) > MAX_SHARED_VIDEO_REPAIRS:
        raise _invalid('未决人物完整视频共享修复次数超限')
    for target in binding['targetEpisodes']:
        numbers = [row['attemptNumber'] for row in records if row['kind'] == 'video' and row['targetEpisode'] == target]
        if numbers != list(range(1, len(numbers) + 1)) or len(numbers) > 2:
            raise _invalid('未决人物目标请求序号重复或预算重置')
    # A crash after a plan reservation but before a target reservation is not
    # permission to create another session. Unknown work stops all new I/O.
    if any(row.get('quiescent') is not True or row.get('status') not in ('completed', 'failed')
            for row in observed.values()):
        raise _invalid('未决原视频前次请求仍在途或状态未知')
    return saved


def resolve_remaining(flow, pending, accepted, preserved_proofs, errors, sessions, material):
    """Resolve every remaining body span, then use the ordinary atomic commit."""
    if (not pending or flow.kind != 'original' or flow.request.get('actualEngine') != 'gemini-native'
            or not flow.request.get('originalNativeAllGemini')
            or not callable(getattr(flow, '_content_block_run', None))
            or not callable(getattr(flow, '_ask_native', None))):
        return False
    episodes = {row.get('episode') for group in pending for row in group.get('occurrences', [])
        if row.get('field') in identity.BODY_FIELDS}
    if not episodes or any(not flow.sources.get(episode, {}).get('scenes') for episode in episodes):
        # Keep the ordinary unresolved boundary when the required original
        # scene navigation does not exist. Never invent scene evidence.
        return False
    groups = _normalized(pending)
    targets = _target_groups(flow, groups, preserved_proofs)
    if not targets:
        raise _invalid('未决人物组没有可授权的正文位置')
    history = correction._history(flow)
    plan = _plan(flow, groups, targets, preserved_proofs, history)
    lock = threading.RLock()
    def reserve(kind, target, session, attempt_number=None):
        with lock:
            if kind not in plan['limits'] or target not in plan['targetEpisodes']:
                raise _invalid('未决原视频请求超出当前计划')
            key = (flow.ctx.run_id, session)
            if any((row['runId'], row['session']) == key for row in plan['reservations']):
                raise _invalid('未决原视频总预算重复预留')
            if sum(row['kind'] == kind for row in plan['reservations']) >= plan['limits'][kind]:
                raise RunnerError('DESKTOP_IDENTITY_VIDEO_BUDGET', '未决人物原视频计划已用完持久请求预算', 422)
            if (kind == 'video' and attempt_number is not None and attempt_number > 1
                    and sum(row['kind'] == 'video' and row.get('attemptNumber', 1) > 1
                        for row in plan['reservations']) >= MAX_SHARED_VIDEO_REPAIRS):
                raise RunnerError('DESKTOP_IDENTITY_VIDEO_BUDGET', '未决人物完整视频共享修复请求预算已耗尽', 422)
            plan['reservations'].append({'kind': kind, 'targetEpisode': target,
                'runId': flow.ctx.run_id, 'session': session,
                **({'attemptNumber': attempt_number} if kind == 'video' else {})})
            flow.active()
            flow.ctx.checkpoint(KEY, deepcopy(plan))
    if hasattr(flow, 'identity_video_budget_reserve'):
        raise _invalid('未决原视频计划已经在运行')
    flow.identity_video_budget_reserve = reserve
    flow.identity_video_target_episodes = tuple(plan['targetEpisodes'])
    completed, failures = {}, []
    def target_work(group):
        target = group['targetEpisode']
        return correction.resolve_target(flow, group, deepcopy(flow.bodies[target]), history,
            install=False, reservation_guard=lambda ep, number, session: reserve('video', ep, session, number))
    try:
        with ThreadPoolExecutor(max_workers=min(WRITER_CONCURRENCY, len(targets)),
                thread_name_prefix='identity-video-author') as pool:
            futures = {pool.submit(target_work, group): group['targetEpisode'] for group in targets}
            for future in as_completed(futures):
                target = futures[future]
                try:
                    completed[target] = future.result()
                except BaseException as error:
                    failures.append(error)
        if failures:
            raise failures[0]
    finally:
        del flow.identity_video_budget_reserve
    proofs = list(preserved_proofs)
    resolutions = list(accepted)
    final_source, final_proof = None, None
    for target in sorted(completed):
        saved = completed[target]
        proof = saved['proof']
        if not flow.identity_proof_valid(proof):
            raise _invalid('未决人物完整视频凭证不能沿真实调用重放')
        resolution = identity.validate_scoped_group(proof['decision'], proof['group'], flow.bodies, proof['frames'])
        if resolution['unresolvedGroupIds']:
            raise _invalid('未决人物完整视频仍有未处理位置')
        proofs.append(proof)
        resolutions.append(resolution)
        flow.sessions[proof['session']] = deepcopy(proof['sessionSummary'])
        final_source = flow.completed_native_source(proof['sessionSummary'], proof['session'], proof['runId'])
        if final_source is None:
            raise _invalid('未决人物完整视频缺少真实完成结果')
        final_proof = proof
        if proof['session'] not in sessions:
            sessions.append(proof['session'])
    if len(completed) != len(targets) or final_proof is None:
        raise _invalid('未决人物完整视频没有覆盖全部授权目标')
    plan['status'] = 'proved'
    plan['targetProofSHA256'] = {str(target): v.digest(saved['proof']) for target, saved in completed.items()}
    flow.active()
    flow.ctx.checkpoint(KEY, deepcopy(plan))
    record = {'type': PROTOCOL, 'targetEpisodes': plan['targetEpisodes'], 'limits': plan['limits'],
        'requestCounts': dict(Counter(row['kind'] for row in plan['reservations'])),
        'preservedProofCount': len(preserved_proofs), 'resolvedParentGroupIds': [group['id'] for group in groups],
        'allRequiredBodyOccurrences': sum(len(group['occurrences']) for group in targets)}
    flow.commit_identity_resolutions({**deepcopy(material), 'unresolvedVideoPlan': binding_summary(plan)},
        resolutions, proofs, list(errors) + [record], sessions,
        final_source['result'], final_proof['session'])
    return True


def binding_summary(plan):
    return {key: deepcopy(value) for key, value in plan.items() if key != 'reservations'}
