"""Append-only, bounded citation recovery without another semantic/video call."""
from copy import deepcopy

import desktop_name_citation_recovery as pure
import desktop_name_evidence as evidence
import desktop_name_assertion_proof as proof
import desktop_identity_name_evidence as names
import desktop_identity_reservation as reservation
from desktop_identity_correction_runtime import _frames_valid, _wire
from native_gemini_video_transport import native_transport_failure
from run_store import RunnerError
import validation as v


def _adaptive():
    import desktop_name_evidence_runtime
    return desktop_name_evidence_runtime


def _identity(extension, parent, raw):
    value = {'protocol': pure.PROTOCOL, 'parentExtensionId': extension['id'],
        **{key: deepcopy(extension[key]) for key in ('contentKey', 'model', 'beforeBodySetSha256', 'sourceBindings')},
        'targetEpisode': parent['targetEpisode'], 'parentSource': {key: parent[key] for key in ('runId', 'session', 'sessionSha256')},
        'parentResultSHA256': v.digest(raw), 'frozenSHA256': v.digest(pure.frozen(raw)),
        'limits': {'citationRequests': 3, 'completedCitationResponses': 1,
            'newPixelsPerTarget': 12, 'namePixelsPerTarget': 12, 'offsets': list(pure.OFFSETS)}}
    return {**value, 'id': v.digest(value)}


def _save(flow, plan):
    _adaptive()._save(flow, plan)


def _parent(flow, plan, extension, group, parent):
    adaptive = _adaptive()
    adaptive._context(flow, plan, extension, group, parent)
    actual = proof.source(flow, adaptive.source_owner(extension, parent), parent)
    if parent['status'] != 'completed':
        raise proof.invalid('仅引文恢复必须绑定已完成原视频语义')
    frames = adaptive._evidence_frames(flow, parent, actual)
    texts = adaptive.verified_texts(flow, plan, extension, frames)
    raw = actual['result']
    if parent.get('requestProtocol') == 'desktop-name-discovery-v1':
        from desktop_name_discovery_runtime import frozen_supported
        frozen_supported(parent, raw)
    # The typed failure is emitted only AFTER every other validation has run.
    try:
        evidence.validate(raw, parent['group'], plan['beforeBodies'][group['targetEpisode']],
            frames, texts, prior=parent.get('priorDecision'))
    except evidence.MissingNameText:
        pure.frozen(raw)
        return raw, frames
    raise proof.invalid('仅引文恢复不能重做已成功或未决语义')


def _budget(extension, parent, ledger, raw, duration):
    attempts = ledger['requests']
    if len(attempts) > 3 or any(row['kind'] != 'citation-repair' for row in attempts):
        raise proof.invalid('仅引文修复真实请求预算超限')
    if any(row['status'] == 'completed' for row in attempts[:-1]):
        raise proof.invalid('仅引文修复完成响应后不能继续请求')
    expected = pure.candidates(raw, parent['frames'] + parent.get('evidenceFrames', []), duration)
    nav = ledger['navigation']
    if (len(nav) > len(expected) or any({key: value for key, value in row.items() if key != 'frame'} != expected[index]
            for index, row in enumerate(nav))):
        raise proof.invalid('仅引文邻近导航超出统一有界策略')
    target = parent['targetEpisode']
    attached_times = {(frame['episode'], frame['timeSeconds']) for frame in parent['frames']}
    from desktop_name_discovery_runtime import shared_times
    original_times = {(target, second) for second in shared_times(extension, parent, raw,
        duration[target] if isinstance(duration, dict) else duration)}
    new_times = original_times | ({(row.get('episode', target), row['timeSeconds']) for row in nav} - attached_times)
    pixels = {names.frame_key(row['frames'][0]) for row in extension['requests']
        if row['kind'] == 'name-text' and row.get('targetEpisode') == target}
    pixels.update(names.frame_key(row['frame']) for row in nav if 'frame' in row)
    pixels.update(('reserved-time', row.get('episode', target), row['timeSeconds']) for row in nav if 'frame' not in row)
    if len(new_times) > 12 or len(pixels) > 12:
        raise proof.invalid('仅引文恢复与原补证共享像素预算已超限')
    for row in nav:
        if 'frame' in row:
            frame = row['frame']
            if frame.get('episode') != row.get('episode', target) or frame.get('timeSeconds') != row['timeSeconds']:
                raise proof.invalid('邻近搜索不能移动原图时点')


def _record(flow, plan, extension, ledger, record):
    if (record.get('requestProtocol') != pure.PROTOCOL or record.get('kind') != 'citation-repair'
            or record.get('targetEpisode') != ledger['targetEpisode']
            or v.digest(record.get('parentDecision')) != ledger['parentResultSHA256']):
        raise proof.invalid('仅引文请求与冻结原裁决不同')
    sources = record.get('sourceFrames')
    frames = record.get('frames')
    if (not isinstance(sources, list) or not isinstance(frames, list) or not 0 < len(frames) <= 24
            or len(sources) != len(frames)
            or any({k: v for k, v in old.items() if k != 'path'} != {k: v for k, v in new.items() if k != 'path'}
                for old, new in zip(sources, frames))):
        raise proof.invalid('仅引文请求原图物化改变像素身份')
    _frames_valid(flow, sources)
    actual_texts = _adaptive().verified_texts(flow, plan, extension, frames)
    if record.get('nameTexts') != actual_texts:
        raise proof.invalid('仅引文请求核字不属于真实已完成盲核')
    return proof.source(flow, ledger, record)


def _check(flow, plan, extension, group, parent, ledger, *, recover):
    raw, frames = _parent(flow, plan, extension, group, parent)
    identity = _identity(extension, parent, raw)
    if any(ledger.get(key) != value for key, value in identity.items()):
        raise proof.invalid('仅引文恢复账本身份或预算被改变')
    _budget(extension, parent, ledger, raw, {ep: video['durationSeconds'] for ep, video in flow.videos.items()})
    for nav in ledger['navigation']:
        if 'frame' in nav:
            _frames_valid(flow, [nav['frame']])
            if nav['frame'].get('videoSha256') != flow.videos[nav.get('episode', parent['targetEpisode'])]['sha256']:
                raise proof.invalid('邻近搜索原图不是同一原视频')
    for index, record in enumerate(ledger['requests']):
        if record['status'] == 'reserved':
            if not recover:
                raise proof.invalid('仅引文提交仍含未知预留')
            ledger['requests'][index] = record = reservation.recover_completed(flow, record, proof.scope(record),
                marker=proof.MARKER, binding=proof.tag(flow, ledger), frames=record['frames'])
            _save(flow, plan)
        _record(flow, plan, extension, ledger, record)
        if index:
            previous = ledger['requests'][index - 1]
            old = _record(flow, plan, extension, ledger, previous)
            if (previous['status'] != 'failed' or not native_transport_failure(
                    RunnerError(previous.get('errorCode', 'MODEL_ERROR'), ''), old).get('retryableTransport')
                    or _intent(previous, portable=True) != _intent(record, portable=True)):
                raise proof.invalid('仅引文只允许明确传输失败的同请求重试')
    return raw, frames


def validate_ledgers(flow, plan, extension, history, *, recover):
    ledgers = extension.get(pure.KEY, {})
    if not isinstance(ledgers, dict):
        raise proof.invalid('仅引文恢复账本结构无效')
    observed = {(run, name) for run, state in history for name, row in state.get('sessions', {}).items()
        if name.startswith('gemini-name-citation-repair-') or row.get(proof.MARKER, {}).get('protocol') == pure.PROTOCOL}
    recorded = {(row['runId'], row['session']) for ledger in ledgers.values() for row in ledger['requests']}
    if observed != recorded:
        raise proof.invalid('仅引文实际请求与持久账本不同，不能重置预算')
    for target, ledger in ledgers.items():
        discoveries = extension.get('nameDiscovery', {}).get(target, {}).get('requests', [])
        parents = discoveries or [row for row in extension['requests'] if row['kind'] == 'video' and str(row['targetEpisode']) == target]
        if not parents or parents[-1]['status'] != 'completed':
            raise proof.invalid('仅引文账本没有已完成原语义')
        parent = parents[-1]
        _check(flow, plan, extension, parent['group'], parent, ledger, recover=recover)


def _intent(record, *, portable=False):
    result = {key: deepcopy(record[key]) for key in ('kind', 'targetEpisode', 'parentDecision', 'frames', 'sourceFrames', 'nameTexts', 'requestProtocol')}
    if portable:
        result['frames'] = [{k: v for k, v in frame.items() if k != 'path'} for frame in result['frames']]
    return result


def _call(flow, plan, extension, ledger, intent):
    record = {**deepcopy(intent), 'frames': _adaptive()._materialize(flow, intent['frames']),
        'status': 'reserved', 'runId': flow.ctx.run_id}
    scope = proof.scope(record)
    record['session'] = reservation.session_name(scope)
    prompt, schema = pure.request(record)
    record.update(requestPrompt=_wire(prompt, schema, None, record['frames']), schemaSha256=v.digest(schema))
    ledger['requests'].append(record)
    _save(flow, plan)
    try:
        _, session = flow._ask_native(scope, prompt, schema, images=[row['path'] for row in record['frames']], request_session=record['session'])
    except RunnerError as error:
        session, state = getattr(error, 'native_writer_session', None), getattr(error, 'native_writer_state', None)
        if not session or not state:
            raise proof.invalid('仅引文请求状态未知，保留预留且不得重发') from error
        flow.ctx.save_session(session, {proof.MARKER: proof.tag(flow, ledger)})
        record.update(status='failed', errorCode=error.code, sessionSha256=v.digest(flow.ctx.session(session)))
        _save(flow, plan)
        raise
    flow.ctx.save_session(session, {proof.MARKER: proof.tag(flow, ledger)})
    record.update(status='completed', sessionSummary=deepcopy(flow.sessions[session]), sessionSha256=v.digest(flow.ctx.session(session)))
    _save(flow, plan)
    _record(flow, plan, extension, ledger, record)
    return record


def _available(flow, plan, extension, frames):
    available, texts, seen = [], {}, set()
    for frame, text, _ref, _new in _adaptive().references(flow, plan, extension):
        key = names.frame_key(frame)
        if key not in seen:
            seen.add(key)
            available.append(frame)
            texts[frame['frameId']] = text
    return available, texts


def replay(flow, plan, extension, group, parent):
    ledger = extension.get(pure.KEY, {}).get(str(parent['targetEpisode']))
    if ledger is None:
        return None
    raw, _frames = _check(flow, plan, extension, group, parent, ledger, recover=False)
    if not ledger['requests'] or ledger['requests'][-1]['status'] != 'completed':
        return None
    record = ledger['requests'][-1]
    actual = _record(flow, plan, extension, ledger, record)
    merged = pure.merge(raw, actual['result'])
    return evidence.validate(merged, parent['group'], plan['beforeBodies'][group['targetEpisode']],
        record['frames'], record['nameTexts'], prior=parent.get('priorDecision'))


def recover(flow, plan, extension, group, parent):
    raw, frames = _parent(flow, plan, extension, group, parent)
    target = group['targetEpisode']
    ledgers = extension.setdefault(pure.KEY, {})
    ledger = ledgers.get(str(target))
    if ledger is None:
        ledger = ledgers[str(target)] = {**_identity(extension, parent, raw), 'navigation': [], 'requests': []}
        _save(flow, plan)
    _check(flow, plan, extension, group, parent, ledger, recover=True)
    if ledger['requests'] and ledger['requests'][-1]['status'] == 'completed':
        return replay(flow, plan, extension, group, parent)
    available, texts = _available(flow, plan, extension, frames)
    supported = pure.supports(raw, available, texts, evidence.legacy._known_names(parent['group']))
    if not ledger['requests']:
        durations = {ep: video['durationSeconds'] for ep, video in flow.videos.items()}
        choices = pure.candidates(raw, frames, durations)
        for index, choice in enumerate(choices):
            if all(supported.values()):
                break
            if index < len(ledger['navigation']):
                nav = ledger['navigation'][index]
            else:
                prospective = {**ledger, 'navigation': ledger['navigation'] + [choice]}
                try:
                    _budget(extension, parent, prospective, raw, durations)
                except RunnerError:
                    break
                # A durable reservation counts this time even if extraction is interrupted.
                nav = deepcopy(choice)
                ledger['navigation'].append(nav)
                _save(flow, plan)
            if 'frame' not in nav:
                from desktop_name_assertion_runtime import _frame
                nav['frame'] = _frame(flow, nav.get('episode', target), nav['timeSeconds'])
                _budget(extension, parent, ledger, raw, durations)
                _save(flow, plan)
            _adaptive()._text(flow, plan, extension, nav['frame'], target)
            available, texts = _available(flow, plan, extension, frames)
            supported = pure.supports(raw, available, texts, evidence.legacy._known_names(parent['group']))
        if not all(supported.values()):
            raise ValueError('有界邻近原图仍无全部冻结姓名的独立字形支持')
        # Preserve every original scene; add already-paid supporting name pixels.
        selected = []
        for row in raw['decisions']:
            selected.extend(evidence.locate(item, parent['group'], frames) for item in row['sceneEvidence'])
            chosen = supported[row['occurrenceId']][0]
            selected.append(next(frame for frame in available if frame['frameId'] == chosen['frameId']))
        unique = {frame['frameId']: frame for frame in selected}
        if not 0 < len(unique) <= 24:
            raise proof.invalid('仅引文原场景和姓名原图超过附件上限')
        source_frames = list(unique.values())
        attached = _adaptive()._materialize(flow, source_frames)
        intent = {'kind': 'citation-repair', 'requestProtocol': pure.PROTOCOL, 'targetEpisode': target,
            'parentDecision': deepcopy(raw), 'frames': attached, 'sourceFrames': deepcopy(source_frames),
            'nameTexts': _adaptive().verified_texts(flow, plan, extension, attached)}
    else:
        intent = _intent(ledger['requests'][-1])
    while len(ledger['requests']) < 3:
        if ledger['requests']:
            previous = ledger['requests'][-1]
            actual = _record(flow, plan, extension, ledger, previous)
            if previous['status'] != 'failed' or not native_transport_failure(
                    RunnerError(previous.get('errorCode', 'MODEL_ERROR'), ''), actual).get('retryableTransport'):
                break
        try:
            _call(flow, plan, extension, ledger, intent)
        except RunnerError:
            if not ledger['requests'] or ledger['requests'][-1]['status'] != 'failed':
                raise
            continue
        return replay(flow, plan, extension, group, parent)
    raise ValueError('仅引文修复传输预算已耗尽或不可重试')
