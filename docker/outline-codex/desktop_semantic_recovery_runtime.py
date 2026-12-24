"""One durable full-video attribution completion after unresolved discovery."""
from copy import deepcopy

import desktop_semantic_recovery as pure
import desktop_name_assertion_proof as proof
import desktop_name_evidence as evidence
import desktop_name_discovery_runtime as discovery
import desktop_identity_name_evidence as names
import desktop_identity_reservation as reservation
import desktop_semantic_unsent_recovery as unsent
from desktop_identity_correction_runtime import _frames_valid, _wire
from native_gemini_video_transport import NativeGeminiVideoClient, native_transport_failure
from run_store import RunnerError
import validation as v


def adaptive():
    import desktop_name_evidence_runtime
    return desktop_name_evidence_runtime


def parent_result(flow, plan, extension, group):
    ledger = extension.get(discovery.KEY, {}).get(str(group['targetEpisode']))
    if not ledger or not ledger['requests'] or ledger['requests'][-1]['status'] != 'completed':
        raise proof.invalid('归属收尾必须绑定已完成姓名发现')
    record = ledger['requests'][-1]
    discovery.context(flow, plan, extension, group, record)
    actual = proof.source(flow, ledger, record)
    frames = adaptive()._evidence_frames(flow, record, actual)
    discovery.frozen_supported(record, actual['result'])
    result = evidence.validate(actual['result'], record['group'], plan['beforeBodies'][group['targetEpisode']],
        frames, adaptive().verified_texts(flow, plan, extension, frames))
    if not result['unresolvedOccurrenceIds']:
        raise proof.invalid('归属收尾不能重做已通过的姓名发现')
    return record, actual['result']


def identity(extension, parent, raw, body, tolerance):
    value = {'protocol': pure.PROTOCOL, 'parentExtensionId': extension['id'],
        **{key: deepcopy(extension[key]) for key in ('contentKey', 'model', 'beforeBodySetSha256', 'sourceBindings')},
        'targetEpisode': parent['targetEpisode'], 'parentSource': discovery.binding(parent),
        'parentResultSha256': v.digest(raw), 'beforeBodySha256': v.digest(body), 'tolerance': tolerance,
        'limits': {'semanticRequests': 3, 'completedSemanticResponses': 1,
            'newTargetPixelsShared': 12, 'namePixelsShared': 12, 'maximumAttachments': 48}}
    return {**value, 'id': v.digest(value)}


def catalog(flow, plan, extension):
    result, seen = [], set()
    # Use all authenticated original name pixels, including opening name cards.
    # No distance cutoff or matching against an obsolete unresolved spelling.
    for frame, text, reference, _new in adaptive().references(flow, plan, extension):
        key = names.frame_key(frame)
        if key in seen or not text.get('visibleTexts'):
            continue
        seen.add(key)
        result.append({'frame': deepcopy(frame), 'visibleTexts': deepcopy(text['visibleTexts']),
            'reference': deepcopy(reference)})
    return sorted(result, key=lambda row: (row['frame']['episode'], row['frame']['timeSeconds'], names.frame_key(row['frame'])))


def select_frames(parent, raw, rows):
    base = parent['frames'] + parent.get('evidenceFrames', [])
    required_ids = {item['frameId'] for row in raw['decisions'] if row['resolution'] == 'supported'
        for key in ('nameEvidence', 'sceneEvidence') for item in row[key] if item['frameId']}
    required_times = {item['timeSeconds'] for row in raw['decisions'] if row['resolution'] == 'supported'
        for key in ('nameEvidence', 'sceneEvidence') for item in row[key] if not item['frameId']}
    required = [frame for frame in base if frame['frameId'] in required_ids
        or frame['episode'] == parent['targetEpisode'] and frame['timeSeconds'] in required_times]
    selected, seen = [], set()
    for frame in required + [row['frame'] for row in rows] + [frame for frame in base if frame['episode'] == parent['targetEpisode']]:
        key = names.frame_key(frame)
        if key not in seen:
            selected.append(deepcopy(frame))
            seen.add(key)
    if len(selected) > 48:
        raise proof.invalid('全剧已认证姓名目录超过本次附件预算，禁止静默丢弃姓名原图')
    return selected


def _intent(record, portable=False):
    keys = ('kind', 'targetEpisode', 'mode', 'group', 'frames', 'sourceFrames', 'nameTexts',
        'parentSource', 'parentDecision', 'priorDecision', 'requestProtocol', 'beforeBody', 'tolerance', 'nameCatalog')
    result = {key: deepcopy(record[key]) for key in keys}
    if portable:
        result['frames'] = [{k: value for k, value in row.items() if k != 'path'} for row in result['frames']]
    return result


def context(flow, plan, extension, group, record):
    from desktop_name_assertion_runtime import _target_group
    parent, raw = parent_result(flow, plan, extension, group)
    ledger = extension[pure.KEY][str(group['targetEpisode'])]
    body = plan['beforeBodies'][group['targetEpisode']]
    if any(ledger.get(key) != value for key, value in identity(extension, parent, raw, body, flow.tolerance).items()):
        raise proof.invalid('归属收尾父来源、正文、预算或身份改变')
    rows = catalog(flow, plan, extension)
    # Text calls made by this target after its request are evidence, not a new
    # input catalog. Only the frozen selected catalog may be replayed.
    available = {names.frame_key(row['frame']): row for row in rows}
    for row in record.get('nameCatalog', []):
        if available.get(names.frame_key(row['frame'])) != row:
            raise proof.invalid('归属收尾姓名目录不是既有真实原图盲核')
    if (record.get('requestProtocol') != pure.PROTOCOL or record.get('kind') != 'video' or record.get('mode') != 'video'
            or record.get('targetEpisode') != group['targetEpisode'] or record.get('parentSource') != discovery.binding(parent)
            or record.get('parentDecision') != raw or record.get('priorDecision') is not None
            or record.get('beforeBody') != body or record.get('tolerance') != flow.tolerance
            or proof.plain(record.get('group')) != proof.plain(_target_group(plan, group, record['frames']))):
        raise proof.invalid('归属收尾改变原位置、原正文或原响应')
    sources, frames = record.get('sourceFrames'), record['frames']
    if (sources != select_frames(parent, raw, record['nameCatalog'])
            or not isinstance(sources, list) or not 0 < len(sources) == len(frames) <= 48
            or any({k: value for k, value in old.items() if k != 'path'} != {k: value for k, value in new.items() if k != 'path'}
                for old, new in zip(sources, frames))):
        raise proof.invalid('归属收尾附件不是父视频原图与全剧真实姓名原图')
    _frames_valid(flow, sources)
    authenticated = adaptive().verified_texts(flow, plan, extension, frames)
    if any(authenticated.get(key) != value for key, value in record['nameTexts'].items()):
        raise proof.invalid('归属收尾预载文字不属于真实盲核')


def _shared_times(extension, record, raw, duration):
    parent = discovery.parent_record(extension, record['targetEpisode'])
    attached = {row['timeSeconds'] for row in parent['frames'] if row['episode'] == record['targetEpisode']}
    values = {row['timeSeconds'] for row in parent.get('evidenceFrames', [])}
    child = extension[discovery.KEY][str(record['targetEpisode'])]['requests'][-1]
    values.update(row['timeSeconds'] for row in child.get('evidenceFrames', []))
    values.update(pure.new_times(raw, record, duration))
    return values - attached


def check(flow, plan, extension, group, *, recover=False):
    ledger = extension[pure.KEY][str(group['targetEpisode'])]
    parent, raw = parent_result(flow, plan, extension, group)
    body = plan['beforeBodies'][group['targetEpisode']]
    if any(ledger.get(key) != value for key,value in identity(extension, parent, raw, body, flow.tolerance).items()):
        raise proof.invalid('归属收尾持久账本身份或预算改变')
    rows = ledger['requests']
    if len(rows) > 3 or any(row['status'] == 'completed' for row in rows[:-1]):
        raise proof.invalid('归属收尾语义响应预算超限')
    for index, record in enumerate(rows):
        context(flow, plan, extension, group, record)
        if record['status'] == 'reserved':
            if not recover:
                raise proof.invalid('归属收尾提交仍有未知请求')
            rows[index] = record = (unsent.recover(flow, ledger, record)
                if unsent.known_legacy(flow, record) else reservation.recover_completed(flow, record, proof.scope(record),
                    marker=proof.MARKER, binding=proof.tag(flow, ledger),
                    video=proof.request_video(flow, record), frames=record['frames']))
            adaptive()._save(flow, plan)
        if record['status'] == unsent.STATUS:
            unsent.validate(flow, ledger, record)
            actual = None
        else:
            actual = proof.source(flow, ledger, record)
        if index:
            previous = rows[index-1]
            retryable = previous['status'] == unsent.STATUS
            if previous['status'] == 'failed':
                old = proof.source(flow, ledger, previous)
                retryable = native_transport_failure(
                    RunnerError(previous.get('errorCode', 'MODEL_ERROR'), ''), old).get('retryableTransport')
            if not retryable or _intent(previous, True) != _intent(record, True):
                raise proof.invalid('归属收尾仅允许明确传输失败或已证未发送的同请求重试')
        if record['status'] == 'completed' and len(_shared_times(extension, record, actual['result'],
                flow.videos[group['targetEpisode']]['durationSeconds'])) > 12:
            raise proof.invalid('归属收尾与已有补证共享时点预算超限')
    return ledger


def validate_ledgers(flow, plan, extension, history, *, recover):
    ledgers = extension.get(pure.KEY, {})
    if not isinstance(ledgers, dict):
        raise proof.invalid('归属收尾账本结构无效')
    unsent.assert_retained_history(flow, ledgers, history)
    observed = {(run, name) for run,state in history for name,row in state.get('sessions', {}).items()
        if (name.startswith('gemini-attribution-completion-') and not name.startswith('gemini-attribution-completion-local-repair-'))
        or row.get(proof.MARKER, {}).get('protocol') in
            {pure.PROTOCOL, 'desktop-attribution-edit-verification-v1'}}
    for target, ledger in ledgers.items():
        parent = extension[discovery.KEY][target]['requests'][-1]
        check(flow, plan, extension, parent['group'], recover=recover)
    from desktop_attribution_verification_runtime import validate_ledgers as validate_verification
    validate_verification(flow, plan, extension, history, recover=recover)
    if extension.get('attributionLocalRepair') or not getattr(flow, '_authenticating_legacy_attribution_commit', False):
        from desktop_attribution_local_repair_runtime import validate_ledgers as validate_repair
        validate_repair(flow, plan, extension, history, recover=recover)
    recorded = {(row['runId'], row['session']) for ledger in ledgers.values() for row in ledger['requests']
        if row['status'] != unsent.STATUS}
    recorded.update((row['runId'], row['session'])
        for ledger in extension.get('attributionVerification', {}).values() for row in ledger['requests'])
    if observed != recorded:
        raise proof.invalid('归属收尾真实请求与持久账本不同，不能重置预算')


def _call(flow, plan, extension, ledger, intent):
    record = {**deepcopy(intent), 'frames': adaptive()._materialize(flow, intent['frames']),
        'status': 'reserved', 'runId': flow.ctx.run_id}
    scope = proof.scope(record)
    record['session'] = reservation.session_name(scope)
    prompt, schema = proof.request(record)
    video = proof.request_video(flow, record)
    record.update(requestPrompt=_wire(prompt, schema, video, record['frames']), schemaSha256=v.digest(schema))
    try:
        NativeGeminiVideoClient._original_image_limit(prompt, schema, record['session'], video,
            [{'path': row['path'], 'sha256': row['sha256']} for row in record['frames']])
    except RunnerError as error:
        # This check happens before the durable reservation and transport.
        # It reports a local refusal, never an unknown paid/model request.
        flow.ctx.checkpoint('attribution-preflight-' + record['session'], {
            'protocol': 'desktop-attribution-preflight-rejection-v1', 'runId': flow.ctx.run_id,
            'session': record['session'], 'requestSha256': v.digest(record), 'errorCode': error.code,
            'boundary': 'before-reservation-and-transport', 'httpRequests': 0, 'modelCallsReserved': 0})
        raise
    ledger['requests'].append(record)
    adaptive()._save(flow, plan)
    try:
        _, session = flow._ask_native(scope, prompt, schema, video=video,
            images=[row['path'] for row in record['frames']], request_session=record['session'])
    except RunnerError as error:
        session, state = getattr(error, 'native_writer_session', None), getattr(error, 'native_writer_state', None)
        if not session or not state:
            rejection = getattr(error, 'native_preflight_rejection', None)
            if (isinstance(rejection, dict)
                    and rejection.get('profile') == 'native-attribution-image-preflight-rejection-v1'
                    and rejection.get('runId') == record['runId'] and rejection.get('session') == record['session']
                    and rejection.get('currentAttemptHttpRequests') == 0
                    and rejection.get('nativeSessionCreatedForAttempt') is False
                    and rejection.get('modelCallReservedForAttempt') is False
                    and rejection.get('requestBodySentForAttempt') is False):
                flow.ctx.checkpoint('attribution-transport-rejection-' + record['session'], deepcopy(rejection))
                raise proof.invalid('归属收尾本地原图预检拒绝，已保留未发送凭证和原预留') from error
            raise proof.invalid('归属收尾请求状态未知，保留预留且禁止重发') from error
        flow.ctx.save_session(session, {proof.MARKER: proof.tag(flow, ledger)})
        record.update(status='failed', errorCode=error.code, sessionSha256=v.digest(flow.ctx.session(session)))
        adaptive()._save(flow, plan)
        raise
    flow.ctx.save_session(session, {proof.MARKER: proof.tag(flow, ledger)})
    record.update(status='completed', sessionSummary=deepcopy(flow.sessions[session]), sessionSha256=v.digest(flow.ctx.session(session)))
    adaptive()._save(flow, plan)
    return record


def evidence_frames(flow, record, raw, *, acquire=False):
    from desktop_name_assertion_runtime import _frame
    attached = {row['timeSeconds'] for row in record['frames'] if row['episode'] == record['targetEpisode']}
    required = sorted(set(pure.new_times(raw, record, flow.videos[record['targetEpisode']]['durationSeconds'])) - attached)
    if acquire and 'evidenceFrames' not in record:
        record['evidenceFrames'] = [_frame(flow, record['targetEpisode'], second) for second in required]
    frames = record.get('evidenceFrames')
    if (not isinstance(frames, list) or [row['timeSeconds'] for row in frames] != required
            or any(row['episode'] != record['targetEpisode'] for row in frames)):
        raise proof.invalid('归属收尾派生原图未精确绑定真实视频响应')
    _frames_valid(flow, frames)
    return record['frames'] + frames


def proposal(flow, plan, extension, group):
    ledger = check(flow, plan, extension, group)
    if not ledger['requests'] or ledger['requests'][-1]['status'] != 'completed':
        return None
    record = ledger['requests'][-1]
    if 'evidenceFrames' not in record or 'verificationKeys' not in record:
        return None
    actual = proof.source(flow, ledger, record)
    frames = evidence_frames(flow, record, actual['result'])
    keys = {names.frame_key(evidence.locate(item, record['group'], frames, name=True))
        for row in actual['result']['decisions'] for item in row.get('nameEvidence', [])}
    if record['verificationKeys'] != sorted(keys) or len(keys) > 12:
        raise proof.invalid('归属收尾核字清单与真实响应不同')
    result = pure.validate(actual['result'], record, frames, adaptive().verified_texts(flow, plan, extension, frames))
    return record, actual['result'], result


def replay(flow, plan, extension, group):
    proposed = proposal(flow, plan, extension, group)
    if proposed is None:
        return None
    record, raw, result = proposed
    if str(group['targetEpisode']) in extension.get('attributionLocalRepair', {}):
        from desktop_attribution_local_repair_runtime import replay as replay_repair
        return replay_repair(flow, plan, extension, group)
    if str(group['targetEpisode']) in extension.get('attributionVerification', {}):
        from desktop_attribution_verification_runtime import replay as replay_verification
        return replay_verification(flow, plan, extension, group)
    return result


def recover(flow, plan, extension, group):
    from desktop_name_assertion_runtime import _target_group
    target = group['targetEpisode']
    parent, raw = parent_result(flow, plan, extension, group)
    ledgers = extension.setdefault(pure.KEY, {})
    if str(target) not in ledgers:
        ledgers[str(target)] = {**identity(extension, parent, raw, plan['beforeBodies'][target], flow.tolerance), 'requests': []}
        adaptive()._save(flow, plan)
    ledger = check(flow, plan, extension, group, recover=True)
    if ledger['requests']:
        record = ledger['requests'][-1]
        intent = _intent(record)
    else:
        rows = catalog(flow, plan, extension)
        sources = select_frames(parent, raw, rows)
        frames = adaptive()._materialize(flow, sources)
        intent = {'kind': 'video', 'requestProtocol': pure.PROTOCOL, 'targetEpisode': target, 'mode': 'video',
            'group': _target_group(plan, group, frames), 'frames': frames, 'sourceFrames': deepcopy(sources),
            'nameTexts': adaptive().verified_texts(flow, plan, extension, frames), 'parentSource': discovery.binding(parent),
            'parentDecision': deepcopy(raw), 'priorDecision': None, 'nameCatalog': rows,
            'beforeBody': deepcopy(plan['beforeBodies'][target]), 'tolerance': flow.tolerance}
        record = None
    while record is None or record['status'] in {'failed', unsent.STATUS}:
        if record is not None:
            retryable = record['status'] == unsent.STATUS
            if record['status'] == 'failed':
                actual = proof.source(flow, ledger, record)
                retryable = native_transport_failure(
                    RunnerError(record.get('errorCode', 'MODEL_ERROR'), ''), actual).get('retryableTransport')
            if len(ledger['requests']) >= 3 or not retryable:
                raise ValueError('归属收尾传输预算耗尽或不可重试')
        try:
            record = _call(flow, plan, extension, ledger, intent)
        except RunnerError:
            if not ledger['requests'] or ledger['requests'][-1]['status'] != 'failed':
                raise
            record = ledger['requests'][-1]
    check(flow, plan, extension, group)
    actual = proof.source(flow, ledger, record)
    frames = evidence_frames(flow, record, actual['result'], acquire=True)
    adaptive()._save(flow, plan)
    keys, by_key = set(), {names.frame_key(row): row for row in frames}
    for row in actual['result']['decisions']:
        for item in row['nameEvidence']:
            keys.add(names.frame_key(evidence.locate(item, record['group'], frames, name=True)))
    if len(keys) > 12:
        raise proof.invalid('归属收尾姓名核字原图超限')
    for key in sorted(keys):
        adaptive()._text(flow, plan, extension, by_key[key], target)
    record['verificationKeys'] = sorted(keys)
    adaptive()._save(flow, plan)
    return replay(flow, plan, extension, group)
