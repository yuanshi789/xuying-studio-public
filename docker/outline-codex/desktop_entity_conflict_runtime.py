"""Bounded original-frame entity spelling overlays, after person resolution.

Suspicion detection never selects a spelling. Immutable native responses alone
authorize exact body spans; paid/unknown reservations survive process restart.
"""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re

import desktop_entity_conflicts as entity
import desktop_identity_reservation as reservation
from desktop_identity_correction_runtime import _history, _frames_valid, _wire, _delivery_provenance
from native_gemini_video_transport import TEXT_PROFILE, PROVIDER, native_transport_failure
from run_store import RunnerError, atomic_json
import validation as v
from native_video_evidence import provider_matches_bound_session

PROTOCOL = 'native-entity-scoped-patch-v1'
MAX_REQUESTS = 2
COMMIT_KEY = 'desktop-entity-commit'


def _invalid(message):
    return RunnerError('DESKTOP_ENTITY_PATCH_INVALID', message, 422)


def _stable(value):
    return {key: deepcopy(item) for key, item in value.items()
        if key not in ('reusedFromRunId', 'originalRunId', 'reused')}


def _json(value):
    return json.loads(json.dumps(value, ensure_ascii=False))


def _origin(flow, value):
    return value.get('originalRunId', value.get('reusedFromRunId', flow.ctx.run_id))


def _source_bindings(flow, groups):
    episodes = {row['episode'] for group in groups for row in group['windows']}
    bindings = {}
    for episode in sorted(episodes):
        name = flow.source_sessions[episode]
        read = flow.reads[name]
        origin = _origin(flow, read)
        flow._content_block_ancestor(origin)
        flow._validate_flash_source_cache(read, flow.videos[episode], origin)
        if (read.get('observationSha256') != v.digest(flow.sources[episode])
                or read.get('videoSha256') != flow.videos[episode]['sha256']):
            raise _invalid('实体原读与已验证原视频来源不一致')
        bindings[str(episode)] = {'observationSha256': v.digest(flow.sources[episode]),
            'sourceReceiptSha256': v.digest(_stable(read)), 'videoSha256': flow.videos[episode]['sha256']}
    return bindings


def _frames(flow, groups, previous):
    """Round-robin variants and episodes, using only unsampled source locations."""
    used = {(row['episode'], row['timeSeconds']) for row in previous}
    lanes = []
    for group in groups:
        for variant in group['variants']:
            windows = [row for row in group['windows'] if row['variant'] == variant
                or group.get('nameEvidenceMissing') and row.get('navigationOnly')]
            # Window order is source episode/scene order; no spelling preference.
            candidates = []
            fractions = (.5, .25, .75, 0.) if not previous else (.5, .125, .375, .625, .875)
            for fraction in fractions:
                for row in windows:
                    duration = flow.videos[row['episode']]['durationSeconds']
                    second = min(row['start'] + (row['end'] - row['start']) * fraction,
                        max(0., duration - .01))
                    location = (row['episode'], second)
                    if row['start'] <= second <= row['end'] and location not in used:
                        candidates.append(location)
            if candidates:
                lanes.append(candidates)
    frames = []
    while lanes and len(frames) < 12:
        next_lanes = []
        for lane in lanes:
            while lane and lane[0] in used:
                lane.pop(0)
            if lane and len(frames) < 12:
                episode, second = lane.pop(0)
                original = flow.preloaded_frame(episode, second)
                frames.append({'frameId': 'entity-frame-' + v.digest({
                    'episode': episode, 'second': second, 'sha256': original['sha256']})[:24], **original})
                used.add((episode, second))
            if lane:
                next_lanes.append(lane)
        lanes = next_lanes
    if not frames:
        return []
    _frames_valid(flow, frames)
    return frames


def _tag(flow, batch):
    return {'protocol': PROTOCOL, 'contentKey': flow.content_key, 'batchId': batch['id'],
        'groupSha256': v.digest(batch['groups']), 'beforeBodySha256': v.digest(batch['beforeBodies'])}


def _scope(batch):
    return 'entity-name-' + batch['id']


def _material(flow, batch, record):
    discovered = {group['id']: group for group in batch['groups']}
    groups = []
    for selected in record['material']['groups']:
        original = deepcopy(discovered[selected['id']])
        selected_ids = {row['occurrenceId'] for row in selected['occurrences']}
        original['occurrences'] = [row for row in original['occurrences'] if row['occurrenceId'] in selected_ids]
        if not original['occurrences']:
            raise _invalid('实体请求没有授权原文位置')
        groups.append(original)
    expected = entity.contract(groups, batch['beforeBodies'], _source_bindings(flow, groups), record['frames'])
    if expected != record['material']:
        raise _invalid('实体请求与原文、原读、授权位置或原图不一致')
    return expected


def _request_source(flow, batch, record):
    expected = _material(flow, batch, record)
    # Checkpoint JSON sorts nested object keys. Preserve the actual request's
    # serialization only after reconstructing and authenticating its complete
    # semantic material; the exact wire and native prompt hash still bind it.
    try:
        prompt = record['requestPrompt']
        opening = '<entity_material>\n'
        start = prompt.index(opening) + len(opening)
        material, end = json.JSONDecoder().raw_decode(prompt[start:])
        if (not prompt[start + end:].startswith('\n</entity_material>')
                or v.digest(material) != v.digest(expected)):
            raise ValueError('material')
    except (KeyError, TypeError, ValueError) as error:
        raise _invalid('实体原请求材料与当前重放合同不一致') from error
    schema = entity.schema(material)
    wire = _wire(entity.prompt(material), schema, None, record['frames'])
    run = flow._content_block_ancestor(record['runId'])
    source = run.get('sessions', {}).get(record.get('session'), {})
    receipt = source.get('nativeTextReceipt', {})
    recovered = reservation.validate_recovery(flow, record, _scope(batch),
        marker='entityCorrection', binding=_tag(flow, batch), frames=record['frames'])
    expected_images = [(str(Path(frame['path']).resolve(strict=True)), frame['sha256']) for frame in record['frames']]
    actual_images = [(frame.get('path'), frame.get('sha256')) for frame in receipt.get('originalImageAttachments', [])]
    if (record.get('requestPrompt') != wire or record.get('schemaSha256') != v.digest(schema)
            or record.get('sessionSha256') != v.digest(source)
            or not recovered and source.get('entityCorrection') != _tag(flow, batch)
            or source.get('executionId') != run.get('executionId')
            or source.get('profile') != TEXT_PROFILE or source.get('transport') != 'gemini-native-text'
            or source.get('inputImages') != len(record['frames']) or source.get('inputVideos') != 0
            or source.get('httpRequests') != 1 or source.get('httpRequestBodySent') is not True
            or source.get('quiescent') is not True or receipt.get('videoIncluded') is not False
            or actual_images != expected_images or not provider_matches_bound_session(flow, record['runId'], record.get('session'), receipt, run=run)
            or receipt.get('model') != flow.request['model'] or receipt.get('effort') != 'provider_default'
            or receipt.get('promptSHA256') != hashlib.sha256(wire.encode()).hexdigest()
            or receipt.get('schemaSHA256') != v.digest(schema)
            or receipt.get('callId') != source.get('attemptId')
            or source.get('requestHash') != v.digest({'profile': TEXT_PROFILE,
                'executionId': source.get('executionId'), 'requestSHA256': receipt.get('requestSHA256')})):
        raise _invalid('实体修复缺少绑定实际原图和请求的原生HTTP凭据')
    _frames_valid(flow, record['frames'])
    if record['status'] == 'completed':
        if flow.completed_native_source(record.get('sessionSummary', {}), record['session'], record['runId']) != source:
            raise _invalid('实体修复响应不是实际完成的原生调用')
    elif record['status'] == 'failed':
        if source.get('status') != 'failed' or source.get('result') is not None:
            raise _invalid('实体失败请求仍有未知结果')
    else:
        raise _invalid('实体请求状态未知，禁止重复发送')
    return source


def _outcome(flow, batch):
    remaining = {row['occurrenceId'] for group in batch['groups'] for row in group['occurrences']}
    plans, proofs, errors = [], [], []
    for record in batch['requests']:
        requested = {row['occurrenceId'] for group in record['material']['groups'] for row in group['occurrences']}
        if requested != remaining:
            raise _invalid('实体重试覆盖了已解决位置或遗漏待解决位置')
        source = _request_source(flow, batch, record)
        if record['status'] == 'failed':
            errors.append(record.get('errorCode', 'MODEL_ERROR'))
            continue
        try:
            resolved = entity.validate(source['result'], record['material'])
        except (ValueError, RunnerError) as error:
            errors.append(str(error)[:200])
            continue
        plans.extend(resolved['plans'])
        proofs.append(record)
        remaining = set(resolved['unresolvedOccurrenceIds'])
    return {'plans': plans, 'proofs': proofs, 'unresolvedOccurrenceIds': sorted(remaining), 'errors': errors}


def _load_batch(flow, groups, before, history):
    batch_id = v.digest(groups)[:24]
    key = 'desktop-entity-batch-' + batch_id
    relevant = {row['episode'] for group in groups for row in group['occurrences']}
    binding = {'id': batch_id, 'groups': deepcopy(groups),
        'beforeBodies': {episode: deepcopy(before[episode]) for episode in sorted(relevant)}}
    observed = {(run_id, name) for run_id, state in history for name, source in state.get('sessions', {}).items()
        if name.startswith('gemini-entity-name-' + batch_id + '-')
        or source.get('entityCorrection', {}).get('batchId') == batch_id}
    saved = next((value for run_id, _ in history
        if (value := flow.ctx.store.load_checkpoint(run_id, key))), None)
    if saved is None:
        if observed:
            raise _invalid('实体实际请求已存在但账本缺失，禁止重置预算')
        return key, {**binding, 'protocol': PROTOCOL, 'contentKey': flow.content_key, 'requests': []}
    saved = deepcopy(saved)
    saved['beforeBodies'] = {int(episode): body for episode, body in saved.get('beforeBodies', {}).items()}
    if (any(saved.get(name) != value for name, value in binding.items())
            or saved.get('protocol') != PROTOCOL or saved.get('contentKey') != flow.content_key
            or not isinstance(saved.get('requests'), list) or len(saved['requests']) > MAX_REQUESTS):
        raise _invalid('实体检查点输入或请求预算不一致')
    for index, record in enumerate(saved['requests']):
        if record.get('status') == 'reserved':
            saved['requests'][index] = reservation.recover_completed(flow, record, _scope(saved),
                marker='entityCorrection', binding=_tag(flow, saved), frames=record['frames'])
    if observed != {(row.get('runId'), row.get('session')) for row in saved['requests']}:
        raise _invalid('实体请求历史不完整，禁止重置预算')
    _outcome(flow, saved)
    flow.ctx.checkpoint(key, saved)
    return key, saved


def _resolve_batch(flow, groups, before, history):
    key, batch = _load_batch(flow, groups, before, history)
    while True:
        flow.active()
        outcome = _outcome(flow, batch)
        if not outcome['unresolvedOccurrenceIds']:
            return batch, outcome
        if len(batch['requests']) >= MAX_REQUESTS:
            batch['outcome'] = outcome
            flow.ctx.checkpoint(key, batch)
            raise RunnerError('DESKTOP_ENTITY_UNRESOLVED', '机构或地点名称原片证据仍不足；正文保留，暂不生成最终表', 422)
        if batch['requests'] and batch['requests'][-1]['status'] == 'failed':
            previous = batch['requests'][-1]
            source = _request_source(flow, batch, previous)
            if not native_transport_failure(RunnerError(previous.get('errorCode', 'MODEL_ERROR'), ''), source).get('retryableTransport'):
                raise RunnerError('DESKTOP_ENTITY_UNRESOLVED', '实体核对请求已终止且不可自动重复，保留正文与真实失败', 422)
        remaining = set(outcome['unresolvedOccurrenceIds'])
        selected = []
        for group in groups:
            partial = {**deepcopy(group), 'occurrences': [row for row in group['occurrences'] if row['occurrenceId'] in remaining]}
            if partial['occurrences']:
                selected.append(partial)
        frames = _frames(flow, selected, [frame for row in batch['requests'] for frame in row['frames']])
        if not frames:
            raise RunnerError('DESKTOP_ENTITY_UNRESOLVED', '实体疑点没有未采样的原片定位；保留正文，禁止空证据裁决', 422)
        material = entity.contract(selected, batch['beforeBodies'], _source_bindings(flow, selected), frames)
        schema, prompt = entity.schema(material), entity.prompt(material)
        record = {'status': 'reserved', 'runId': flow.ctx.run_id,
            'session': reservation.session_name(_scope(batch)), 'frames': frames, 'material': material,
            'requestPrompt': _wire(prompt, schema, None, frames), 'schemaSha256': v.digest(schema)}
        batch['requests'].append(record)
        flow.ctx.checkpoint(key, batch)  # Persist allowance before opening HTTP.
        flow.publish(f'正在按原片核对机构与地点字形（本批第{len(batch["requests"])}次）', stage='build-core')
        try:
            _, session = flow._ask_native(_scope(batch), prompt, schema,
                images=[row['path'] for row in frames], request_session=record['session'])
        except RunnerError as error:
            session = getattr(error, 'native_writer_session', None)
            if not session:
                raise _invalid('实体请求实际状态未知，保留预留并禁止重复发送') from error
            flow.ctx.save_session(session, {'entityCorrection': _tag(flow, batch)})
            record.update(status='failed', errorCode=error.code, sessionSha256=v.digest(flow.ctx.session(session)))
            flow.ctx.checkpoint(key, batch)
            continue
        flow.ctx.save_session(session, {'entityCorrection': _tag(flow, batch)})
        record.update(status='completed', sessionSummary=deepcopy(flow.sessions[session]),
            sessionSha256=v.digest(flow.ctx.session(session)))
        flow.ctx.checkpoint(key, batch)


def _receipt(episode, after, before, basis, batches, result):
    related = [batch for batch in batches if any(plan['episode'] == episode
        for plan in result[batch['id']]['plans'])]
    proofs = [record for batch in related for record in result[batch['id']]['proofs']]
    record = max(proofs, key=lambda row: row['sessionSummary']['completedAt'])
    return {'episode': episode, 'session': record['session'],
        'bodySha256': v.digest({key: after[key] for key in ('episode', *v.TARGETS)}),
        'counts': {key: v.count(after[key]) for key in v.TARGETS},
        'completedAt': record['sessionSummary']['completedAt'], 'factualAccuracyVerified': False,
        'derivation': {'kind': PROTOCOL, 'beforeBody': deepcopy(before), 'beforeBodySha256': v.digest(before),
            'basis': deepcopy(basis), 'batches': deepcopy(related),
            'callResultSha256': record['sessionSummary']['callResultSha256']}}, record


def validate_receipt(flow, session, receipt, body, origin):
    derivation = receipt.get('derivation', {})
    before, basis = derivation['beforeBody'], derivation['basis']
    if (derivation.get('kind') != PROTOCOL or derivation.get('beforeBodySha256') != v.digest(before)
            or not flow.restore_session_valid(basis['session'], basis['receipt'], before, basis['origin'])):
        raise _invalid('实体正文没有有效原正文来源')
    batches, plans, outcomes = deepcopy(derivation['batches']), [], {}
    for batch in batches:
        batch['beforeBodies'] = {int(ep): value for ep, value in batch['beforeBodies'].items()}
        fresh = entity.discover(flow.sources, batch['beforeBodies'], flow.videos)
        # Other groups in the same body may belong to another batch.
        if any(group not in fresh for group in batch['groups']):
            raise _invalid('实体修复疑点不能从原来源和正文重建')
        outcome = _outcome(flow, batch)
        if outcome['unresolvedOccurrenceIds'] or batch['beforeBodies'].get(body['episode']) != before:
            raise _invalid('实体修复仍有未决位置或原正文不同')
        outcomes[batch['id']] = outcome
        plans.extend(row for row in outcome['plans'] if row['episode'] == body['episode'])
    merged = entity.apply(plans, {body['episode']: before}, flow.tolerance)
    expected, last = _receipt(body['episode'], merged['bodies'][body['episode']], before, basis, batches, outcomes)
    if (not plans or merged['bodies'][body['episode']] != body or _json(_stable(receipt)) != _json(expected)
            or _stable(session) != _stable(last['sessionSummary']) or origin != last['runId']):
        raise _invalid('实体正文不能由真实逐位置响应重放')
    for value in (receipt, session):
        if 'originalRunId' in value or 'reusedFromRunId' in value:
            if value.get('originalRunId') != last['runId'] or not value.get('reusedFromRunId'):
                raise _invalid('实体正文复用前驱绑定无效')
            flow._content_block_ancestor(value['reusedFromRunId'])
    return merged


def resolve_entities(flow):
    if (flow.kind != 'original' or flow.request.get('actualEngine') != 'gemini-native'
            or not flow.request.get('originalNativeAllGemini')):
        return
    history = _history(flow)
    saved = next((value for run_id, _ in history
        if (value := flow.ctx.store.load_checkpoint(run_id, COMMIT_KEY))), None)
    if saved:
        saved = deepcopy(saved)
        before = {int(ep): body for ep, body in saved['beforeBodies'].items()}
        if (saved.get('protocol') != PROTOCOL or saved.get('contentKey') != flow.content_key
                or any(flow.bodies.get(ep) not in (body, saved['afterBodies'].get(str(ep), saved['afterBodies'].get(ep)))
                    for ep, body in before.items())):
            raise _invalid('实体提交与当前正文输入不一致')
    else:
        before = deepcopy(flow.bodies)
    groups = entity.discover(flow.sources, before, flow.videos)
    historical = set()
    for _, state in history:
        for name, source in state.get('sessions', {}).items():
            tag = source.get('entityCorrection', {})
            if tag.get('protocol') == PROTOCOL:
                historical.add(tag['batchId'])
            elif match := re.fullmatch(r'gemini-entity-name-([a-f0-9]{24})-[a-f0-9]{12}', name):
                historical.add(match[1])
    chunks = [groups[index:index + 3] for index in range(0, len(groups), 3)]
    if historical - {v.digest(chunk)[:24] for chunk in chunks}:
        raise _invalid('实体历史请求的疑点已变化，禁止丢弃或重置预算')
    if not groups:
        return
    # Each batch has its own durable checkpoint; no shared ledger write races.
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda chunk: _resolve_batch(flow, chunk, before, history), chunks))
    batches = [batch for batch, _ in results]
    outcomes = {batch['id']: outcome for batch, outcome in results}
    plans = [plan for _, outcome in results for plan in outcome['plans']]
    overlay = entity.apply(plans, before, flow.tolerance)
    receipts = {}
    for episode in overlay['changedEpisodes']:
        if saved:
            basis = saved['receipts'].get(str(episode), saved['receipts'].get(episode))['derivation']['basis']
        else:
            old = flow.body_records[episode]
            old_session = flow.sessions[old['session']]
            basis = {'receipt': deepcopy(old), 'session': deepcopy(old_session), 'origin': _origin(flow, old)}
        receipt, record = _receipt(episode, overlay['bodies'][episode], before[episode], basis, batches, outcomes)
        validate_receipt(flow, record['sessionSummary'], receipt, overlay['bodies'][episode], record['runId'])
        receipts[episode] = receipt
    commit = {'protocol': PROTOCOL, 'contentKey': flow.content_key, 'beforeBodies': before,
        'afterBodies': overlay['bodies'], 'receipts': receipts, 'batchIds': [batch['id'] for batch in batches],
        'patches': overlay['patches'], 'factualAccuracyVerified': False}
    if saved and _json(saved) != _json(commit):
        raise _invalid('实体提交与原请求重放结果不一致')
    flow.active()
    flow.ctx.checkpoint(COMMIT_KEY, commit)
    with flow.lock:
        for batch, outcome in results:
            for record in outcome['proofs']:
                flow.sessions[record['session']] = {**deepcopy(record['sessionSummary']), **_delivery_provenance(flow, record['runId'])}
        for episode, receipt in receipts.items():
            source_run = next(record['runId'] for _, outcome in results for record in outcome['proofs']
                if record['session'] == receipt['session'])
            flow.bodies[episode] = deepcopy(overlay['bodies'][episode])
            flow.body_records[episode] = {**deepcopy(receipt), **_delivery_provenance(flow, source_run)}
            atomic_json(flow.root / 'episodes' / f'{episode}.json', flow.bodies[episode])
        flow.repairs.append({'type': PROTOCOL, 'status': 'committed', 'changedEpisodes': overlay['changedEpisodes'],
            'changedSpanCount': len(overlay['patches']), 'httpRequests': sum(len(batch['requests']) for batch in batches),
            'factualAccuracyVerified': False})
