"""Bounded evidence acquisition, separate from the immutable v1 request budget."""
from copy import deepcopy

import desktop_name_assertion_proof as proof
import desktop_name_evidence as pure
import desktop_identity_name_evidence as names
import desktop_identity_reservation as reservation
from desktop_identity_correction_runtime import _frames_valid, _wire
from native_gemini_video_transport import native_transport_failure
from run_store import RunnerError
import validation as v

KEY = 'adaptiveNameEvidence'
IDENTITY_KEYS = ('protocol', 'parentPlanId', 'contentKey', 'model', 'effort',
    'beforeBodySetSha256', 'sourceBindings', 'limits', 'id')


def _identity(plan):
    value = {'protocol': pure.PROTOCOL, 'parentPlanId': plan['id'],
        **{key: deepcopy(plan[key]) for key in ('contentKey', 'model', 'effort',
            'beforeBodySetSha256', 'sourceBindings')},
        'limits': {'semanticRequestsPerTarget': 3, 'completedSemanticResponsesPerTarget': 1, 'textRequestsPerPixel': 2,
            'newPixelsPerTarget': pure.MAX_PIXELS, 'namePixelsPerTarget': pure.MAX_PIXELS,
            'additionalExistingPixelsPerTarget': pure.MAX_PIXELS}}
    return {**value, 'id': v.digest(value)}


def _budget(extension):
    semantics, pixels, target_pixels, completed = {}, {}, {}, set()
    for row in extension['requests']:
        if row.get('requestProtocol') != pure.PROTOCOL:
            raise proof.invalid('补证请求没有版本绑定')
        if row['kind'] == 'video':
            target = row['targetEpisode']
            if type(target) is not int or target <= 0 or row.get('mode') not in {'video', 'citation-only'}:
                raise proof.invalid('补证目标或模式无效')
            semantics[target] = semantics.get(target, 0) + 1
            if target in completed:
                raise proof.invalid('补证已有完整响应后不得重复消耗语义请求')
            if row.get('status') == 'completed':
                completed.add(target)
        elif row['kind'] == 'name-text':
            if len(row['frames']) != 1:
                raise proof.invalid('补证盲核必须是单张原图')
            key = names.frame_key(row['frames'][0])
            pixels[key] = pixels.get(key, 0) + 1
            target_pixels.setdefault(row.get('targetEpisode'), set()).add(key)
        else:
            raise proof.invalid('补证账本请求类型无效')
    if (any(value > 3 for value in semantics.values()) or any(value > 2 for value in pixels.values())
            or any(target not in semantics or len(keys) > pure.MAX_PIXELS for target, keys in target_pixels.items())
            or len(pixels) > len(semantics) * pure.MAX_PIXELS):
        raise proof.invalid('补证持久请求预算超限')


def _save(flow, plan):
    from desktop_name_assertion_runtime import KEY as parent_key
    flow.active()
    from desktop_attribution_local_repair_upgrade import save_working
    if not save_working(flow, plan):
        flow.ctx.checkpoint(parent_key, deepcopy(plan))


def load(flow, plan, history, *, create=False, recover=True):
    observed = {(run_id, session) for run_id, state in history
        for session, row in state.get('sessions', {}).items()
        if session.startswith('gemini-name-evidence-')
        or row.get(proof.MARKER, {}).get('protocol') == pure.PROTOCOL}
    extension = plan.get(KEY)
    if extension is None:
        if any(name.startswith(('gemini-name-citation-repair-', 'gemini-name-discovery-', 'gemini-attribution-completion-')) for _run, state in history
                for name in state.get('sessions', {})):
            raise proof.invalid('仅引文真实请求存在但父账本丢失，不能重置预算')
        if observed:
            raise proof.invalid('补证真实请求存在而子账本丢失，禁止重置预算')
        if not create:
            return None
        extension = plan[KEY] = {**_identity(plan), 'requests': []}
        _save(flow, plan)
    if any(proof.plain(extension.get(key)) != proof.plain(value) for key, value in _identity(plan).items()):
        raise proof.invalid('补证子账本身份、原正文或上限已变化')
    if not isinstance(extension.get('requests'), list):
        raise proof.invalid('补证子账本缺少持久请求清单')
    _budget(extension)
    changed = False
    for index, record in enumerate(extension['requests']):
        if record.get('status') == 'reserved':
            if not recover:
                raise proof.invalid('已提交补证账本不能含未决预留')
            extension['requests'][index] = reservation.recover_completed(flow, record, proof.scope(record),
                marker=proof.MARKER, binding=proof.tag(flow, extension),
                video=proof.request_video(flow, record), frames=record['frames'])
            changed = True
    if observed != {(row.get('runId'), row.get('session')) for row in extension['requests']}:
        raise proof.invalid('补证真实HTTP请求与子账本不一致')
    for record in extension['requests']:
        proof.source(flow, extension, record)
    from desktop_name_discovery_runtime import validate_ledgers as validate_discovery
    validate_discovery(flow, plan, extension, history, recover=recover)
    from desktop_name_citation_recovery_runtime import validate_ledgers
    validate_ledgers(flow, plan, extension, history, recover=recover)
    from desktop_semantic_recovery_runtime import validate_ledgers as validate_semantic
    validate_semantic(flow, plan, extension, history, recover=recover)
    if changed:
        _save(flow, plan)
    return extension


def _materialize(flow, frames):
    result = []
    for frame in frames:
        current = flow.preloaded_frame(frame['episode'], frame['timeSeconds'])
        if any(current[key] != frame[key] for key in ('episode', 'timeSeconds', 'sha256', 'videoSha256')):
            raise proof.invalid('补证原图迁入当前运行时像素或坐标变化')
        result.append({**frame, 'path': current['path']})
    _frames_valid(flow, result)
    return result


def _call(flow, plan, extension, record):
    # A new HTTP request always uploads this run's originals. Old request
    # records are never rewritten; pixel identity survives ancestor reuse.
    frames = _materialize(flow, record['frames'])
    record = {**deepcopy(record), 'requestProtocol': pure.PROTOCOL,
        'frames': frames, 'status': 'reserved', 'runId': flow.ctx.run_id}
    scope = proof.scope(record)
    record['session'] = reservation.session_name(scope)
    prompt, schema = proof.request(record)
    video = proof.request_video(flow, record)
    record.update(requestPrompt=_wire(prompt, schema, video, record['frames']), schemaSha256=v.digest(schema))
    extension['requests'].append(record)
    _budget(extension)
    _save(flow, plan)
    try:
        _, session = flow._ask_native(scope, prompt, schema, video=video,
            images=[frame['path'] for frame in record['frames']], request_session=record['session'])
    except RunnerError as error:
        session = getattr(error, 'native_writer_session', None)
        state = getattr(error, 'native_writer_state', None)
        if not session or not state:
            raise proof.invalid('补证请求状态未知，保留原预留且禁止重发') from error
        flow.ctx.save_session(session, {proof.MARKER: proof.tag(flow, extension)})
        record.update(status='failed', errorCode=error.code, sessionSha256=v.digest(flow.ctx.session(session)))
        _save(flow, plan)
        raise
    flow.ctx.save_session(session, {proof.MARKER: proof.tag(flow, extension)})
    record.update(status='completed', sessionSummary=deepcopy(flow.sessions[session]),
        sessionSha256=v.digest(flow.ctx.session(session)))
    _save(flow, plan)
    proof.source(flow, extension, record)
    return record


def references(flow, plan, extension):
    from desktop_name_assertion_runtime import _references
    result = []
    for reference in _references(plan):
        frame, text = proof.text_result(flow, plan, reference)
        result.append((frame, text, reference, False))
    for row in extension['requests'] + extension.get('externalTextReferences', []):
        if row['kind'] == 'name-text' and row['status'] == 'completed':
            frame, text = proof.text_result(flow, extension, row)
            result.append((frame, text, row, True))
    return result


def verified_texts(flow, plan, extension, frames):
    by_key = {}
    for frame, text, _reference, _new in references(flow, plan, extension):
        key = names.frame_key(frame)
        if key in by_key and by_key[key] != text:
            raise proof.invalid('补证同一原图出现冲突盲核结果')
        by_key[key] = text
    return {frame['frameId']: names.validate_name_text(by_key[names.frame_key(frame)], frame)
        for frame in frames if names.frame_key(frame) in by_key}


def _text(flow, plan, extension, frame, target):
    key = names.frame_key(frame)
    if any(names.frame_key(old) == key for old, _text, _record, _new in references(flow, plan, extension)):
        return
    previous = [row for row in extension['requests'] if row['kind'] == 'name-text'
        and names.frame_key(row['frames'][0]) == key]
    while len(previous) < 2:
        if previous:
            actual = proof.source(flow, extension, previous[-1])
            error = RunnerError(previous[-1].get('errorCode', 'MODEL_ERROR'), '')
            if not native_transport_failure(error, actual).get('retryableTransport'):
                raise proof.invalid('补证前次盲核不可自动重发')
        try:
            _call(flow, plan, extension, {'kind': 'name-text', 'frames': [frame], 'targetEpisode': target})
            return
        except RunnerError as error:
            previous = [row for row in extension['requests'] if row['kind'] == 'name-text'
                and names.frame_key(row['frames'][0]) == key]
            if not previous or previous[-1]['status'] != 'failed':
                raise
            actual = proof.source(flow, extension, previous[-1])
            if not native_transport_failure(error, actual).get('retryableTransport'):
                raise
    raise proof.invalid('补证同一像素盲核预算已耗尽')


def _prior(flow, plan, group):
    previous = [row for row in plan['requests'] if row['kind'] == 'video'
        and row['targetEpisode'] == group['targetEpisode']]
    if not previous or previous[-1]['status'] != 'completed':
        return None, None
    record = previous[-1]
    actual = proof.source(flow, plan, record)
    raw = actual['result']
    try:
        projection = pure.semantic_projection(raw)
    except ValueError:
        return None, None
    if (raw.get('kind') != 'name_assertion_patch_v1' or raw.get('targetEpisode') != group['targetEpisode']
            or {row['occurrenceId'] for row in projection} != {row['occurrenceId'] for row in group['occurrences']}
            or not all(row['resolution'] == 'supported' and row['canonicalName']
                and row['referenceKind'] in {'mention', 'on_screen'} for row in projection)):
        return None, None
    return record, raw


def _parent_binding(record):
    return None if record is None else {key: record[key] for key in ('runId', 'session', 'sessionSha256')}


def _mode(prior, frames, texts, target):
    if prior is None:
        return 'video'
    by_id = {frame['frameId']: frame for frame in frames}
    for row in prior['decisions']:
        if not any(row['canonicalName'] in block
                and (row['referenceKind'] != 'mention' or by_id[key]['episode'] == target)
                for key, text in texts.items() for block in text['visibleTexts']):
            return 'video'
    return 'citation-only'


def _frames(flow, plan, extension, group, supported, prior_record, prior):
    from desktop_name_assertion_runtime import _target_frames
    frames = deepcopy(prior_record['frames']) if prior_record else _target_frames(flow, plan, group, supported)
    wanted = set(group['variants']) | ({row['canonicalName'] for row in prior['decisions']} if prior else set())
    existing = {names.frame_key(frame) for frame in frames}
    candidates = []
    for frame, text, _reference, _new in references(flow, plan, extension):
        if names.frame_key(frame) not in existing and any(name in block
                for name in wanted for block in text['visibleTexts']):
            candidates.append(frame)
    candidates.sort(key=lambda row: (row['episode'] != group['targetEpisode'],
        abs(row['episode'] - group['targetEpisode']), row['timeSeconds'], names.frame_key(row)))
    # Native transport accepts at most 24 originals. Keep every cited old
    # pixel, then prioritize already-paid useful text, then navigation images.
    required = {item['frameId'] for row in prior['decisions'] for item in row['evidence']} if prior else set()
    prioritized = [frame for frame in frames if frame['frameId'] in required]
    prioritized += candidates[:pure.MAX_PIXELS]
    prioritized += frames
    sources, seen = [], set()
    for frame in prioritized:
        key = names.frame_key(frame)
        if key not in seen:
            sources.append(deepcopy(frame))
            seen.add(key)
            if len(sources) == 24:
                break
    if not required.issubset({frame['frameId'] for frame in sources}):
        raise proof.invalid('补证附件上限不能容纳原裁决必要引用')
    return _materialize(flow, sources), sources


def _context(flow, plan, extension, group, record):
    if record.get('requestProtocol') == 'desktop-name-discovery-v1':
        from desktop_name_discovery_runtime import context
        return context(flow, plan, extension, group, record)
    from desktop_name_assertion_runtime import _target_group
    if any(proof.plain(extension.get(key)) != proof.plain(value) for key, value in _identity(plan).items()):
        raise proof.invalid('补证上下文与原姓名计划不一致')
    expected = _target_group(plan, group, record['frames'])
    if proof.plain(expected) != proof.plain(record['group']):
        raise proof.invalid('补证请求改变原文位置或候选导航')
    prior_record, prior = _prior(flow, plan, group)
    if (record.get('parentSource') != _parent_binding(prior_record)
            or record.get('priorDecision') != prior
            or record['mode'] != _mode(prior, record['frames'], record['nameTexts'], group['targetEpisode'])):
        raise proof.invalid('补证请求未绑定真实旧视频语义或错误选择请求模式')
    authenticated = verified_texts(flow, plan, extension, record['frames'])
    source_frames = record.get('sourceFrames')
    if (not isinstance(source_frames, list) or len(source_frames) != len(record['frames'])
            or not 0 < len(source_frames) <= 24
            or any({key: value for key, value in old.items() if key != 'path'}
                != {key: value for key, value in current.items() if key != 'path'}
                for old, current in zip(source_frames, record['frames']))):
        raise proof.invalid('补证附件来源映射不能改变原像素、坐标或编号')
    _frames_valid(flow, source_frames)
    # Later text may be added, but every preloaded block must be an immutable
    # real blind transcription. No model is allowed to prefill its own text.
    if any(authenticated.get(key) != value for key, value in record['nameTexts'].items()):
        raise proof.invalid('补证预载核字不是实际已付费盲核')
    if prior_record:
        by_key = {names.frame_key(frame): frame for frame in source_frames}
        required = {item['frameId'] for row in prior['decisions'] for item in row['evidence']}
        if any(by_key.get(names.frame_key(frame)) != frame for frame in prior_record['frames']
                if frame['frameId'] in required):
            raise proof.invalid('仅引文补全改变原视频已引用原图')
        prior_ids = {frame['frameId'] for frame in prior_record['frames']}
        if record['mode'] == 'citation-only' and any(frame['frameId'] not in prior_ids and frame['frameId'] not in record['nameTexts']
                for frame in record['frames']):
            raise proof.invalid('仅引文补全引入未经盲核的新原图')


def _evidence_frames(flow, record, actual, *, acquire=False):
    from desktop_name_assertion_runtime import _frame
    target = record['targetEpisode']
    times = pure.new_times(actual['result'], record, flow.videos[target]['durationSeconds'])
    attached = {frame['timeSeconds'] for frame in record['frames'] if frame['episode'] == target}
    needed = set(times) - attached
    if acquire and 'evidenceFrames' not in record:
        record['evidenceFrames'] = [_frame(flow, target, second) for second in sorted(needed)]
    frames = record.get('evidenceFrames')
    if (not isinstance(frames, list) or len(frames) != len(needed)
            or {frame.get('timeSeconds') for frame in frames} != needed
            or any(frame.get('episode') != target
                or frame.get('videoSha256') != flow.videos[target]['sha256'] for frame in frames)):
        raise proof.invalid('补证派生原图未精确绑定真实视频响应时点')
    _frames_valid(flow, frames)
    return record['frames'] + frames


def source_owner(extension, record):
    if record.get('requestProtocol') == 'desktop-name-discovery-v1':
        return extension['nameDiscovery'][str(record['targetEpisode'])]
    return extension


def outcome(flow, plan, extension, group, record):
    _context(flow, plan, extension, group, record)
    actual = proof.source(flow, source_owner(extension, record), record)
    if record['status'] != 'completed':
        return None
    frames = _evidence_frames(flow, record, actual)
    keys = {names.frame_key(pure.locate(item, record['group'], frames, name=True))
        for row in actual['result']['decisions'] for item in row.get('nameEvidence', [])}
    if len(keys) > pure.MAX_PIXELS or record.get('verificationKeys') != sorted(keys):
        raise proof.invalid('补证核字清单与真实视频或引文响应不一致')
    discovery = record.get('requestProtocol') == 'desktop-name-discovery-v1'
    if discovery:
        from desktop_name_discovery_runtime import frozen_supported
        frozen_supported(record, actual['result'])
    if not discovery and str(group['targetEpisode']) in extension.get('nameDiscovery', {}):
        from desktop_name_discovery_runtime import replay as replay_discovery
        return replay_discovery(flow, plan, extension, group)
    if discovery and str(group['targetEpisode']) in extension.get('attributionCompletion', {}):
        from desktop_semantic_recovery_runtime import replay as replay_semantic
        return replay_semantic(flow, plan, extension, group)
    if str(group['targetEpisode']) in extension.get('citationRecovery', {}):
        from desktop_name_citation_recovery_runtime import replay as replay_citation
        repaired = replay_citation(flow, plan, extension, group, record)
        if repaired is not None:
            return repaired
    return pure.validate(actual['result'], record['group'], plan['beforeBodies'][group['targetEpisode']],
        frames, verified_texts(flow, plan, extension, frames), prior=record.get('priorDecision'))


def replay(flow, plan, group):
    extension = plan.get(KEY)
    if extension is None:
        return None
    records = [row for row in extension['requests'] if row['kind'] == 'video'
        and row['targetEpisode'] == group['targetEpisode']]
    if not records:
        return None
    _attempts(flow, extension, records)
    record = records[-1]
    try:
        result = outcome(flow, plan, extension, group, record)
    except ValueError:
        return None
    if result is not None and not result['unresolvedOccurrenceIds']:
        return record, result
    return None


def _intent(record, *, portable=False):
    result = {key: deepcopy(record[key]) for key in ('kind', 'targetEpisode', 'mode', 'group', 'frames',
        'sourceFrames', 'nameTexts', 'parentSource', 'priorDecision', 'requestProtocol')}
    if portable:
        result['frames'] = [{key: value for key, value in frame.items() if key != 'path'} for frame in result['frames']]
    return result


def _attempts(flow, extension, records):
    if len(records) > 3:
        raise proof.invalid('补证目标真实传输预算超限')
    for index, record in enumerate(records):
        proof.source(flow, extension, record)
        if index:
            previous = records[index - 1]
            actual = proof.source(flow, extension, previous)
            error = RunnerError(previous.get('errorCode', 'MODEL_ERROR'), '')
            if (previous['status'] != 'failed' or _intent(previous, portable=True) != _intent(record, portable=True)
                    or not native_transport_failure(error, actual).get('retryableTransport')):
                raise proof.invalid('补证仅允许明确临时传输失败的同请求重试')


def _complete(flow, plan, extension, group, record):
    _context(flow, plan, extension, group, record)
    actual = proof.source(flow, source_owner(extension, record), record)
    if record['status'] != 'completed':
        raise RunnerError('DESKTOP_NAME_ASSERTION_UNRESOLVED',
            f'第{group["targetEpisode"]}集补证请求未完成，保留已消耗预算，不能重复发送', 422)
    frames = _evidence_frames(flow, record, actual, acquire=True)
    _save(flow, plan)
    keys, by_key = set(), {names.frame_key(frame): frame for frame in frames}
    for row in actual['result']['decisions']:
        for item in row.get('nameEvidence', []):
            keys.add(names.frame_key(pure.locate(item, record['group'], frames, name=True)))
    if len(keys) > pure.MAX_PIXELS:
        raise proof.invalid('补证目标姓名核字原图数量超限')
    for key in sorted(keys):
        _text(flow, plan, extension, by_key[key], group['targetEpisode'])
    record['verificationKeys'] = sorted(keys)
    _save(flow, plan)
    try:
        result = outcome(flow, plan, extension, group, record)
    except pure.MissingNameText:
        if (record.get('requestProtocol') == pure.PROTOCOL
                and any(row['resolution'] == 'unresolved' for row in actual['result']['decisions'])):
            from desktop_name_discovery_runtime import recover as discover
            result = discover(flow, plan, extension, group)
        else:
            from desktop_name_citation_recovery_runtime import recover
            result = recover(flow, plan, extension, group, record)
    if (result is None or result['unresolvedOccurrenceIds']) and record.get('requestProtocol') == pure.PROTOCOL:
        from desktop_name_discovery_runtime import recover as discover
        result = discover(flow, plan, extension, group)
    if (result is None or result['unresolvedOccurrenceIds']) and record.get('requestProtocol') == 'desktop-name-discovery-v1':
        from desktop_semantic_recovery_runtime import recover as complete_attribution
        result = complete_attribution(flow, plan, extension, group)
    if result is None or result['unresolvedOccurrenceIds']:
        raise ValueError('姓名补证仍有未决位置')
    return record, result


def resolve_target(flow, plan, group, supported):
    from desktop_name_assertion_runtime import (_verify_citations, _replay_target_outcome,
        _target_group)
    from desktop_identity_correction_runtime import _history
    previous = [row for row in plan['requests'] if row['kind'] == 'video'
        and row['targetEpisode'] == group['targetEpisode']]
    for record in previous:
        if record['status'] == 'completed' and 'verificationKeys' not in record:
            _verify_citations(flow, plan, record)
    old = _replay_target_outcome(flow, plan, group, previous)
    if old is not None:
        if any(row['kind'] == 'video' and row['targetEpisode'] == group['targetEpisode']
                for row in plan.get(KEY, {}).get('requests', [])):
            raise proof.invalid('已成功旧目标不应再消耗补证请求')
        return old
    extension = plan.get(KEY) or load(flow, plan, _history(flow), create=True)
    records = [row for row in extension['requests'] if row['kind'] == 'video'
        and row['targetEpisode'] == group['targetEpisode']]
    _attempts(flow, extension, records)
    if records:
        record = records[-1]
    else:
        prior_record, prior = _prior(flow, plan, group)
        frames, source_frames = _frames(flow, plan, extension, group, supported, prior_record, prior)
        scoped = _target_group(plan, group, frames)
        texts = verified_texts(flow, plan, extension, frames)
        flow.publish(f'正在补全第{group["targetEpisode"]}集姓名证据', stage='identity-correction')
        record = {'kind': 'video', 'targetEpisode': group['targetEpisode'],
            'mode': _mode(prior, frames, texts, group['targetEpisode']), 'group': scoped,
            'frames': frames, 'sourceFrames': source_frames, 'nameTexts': texts,
            'parentSource': _parent_binding(prior_record), 'priorDecision': deepcopy(prior),
            'requestProtocol': pure.PROTOCOL}
    while not records or record['status'] == 'failed':
        if records:
            actual = proof.source(flow, extension, record)
            retryable = native_transport_failure(RunnerError(record.get('errorCode', 'MODEL_ERROR'), ''), actual)
            if len(records) >= 3 or not retryable.get('retryableTransport'):
                raise RunnerError('DESKTOP_NAME_ASSERTION_UNRESOLVED',
                    f'第{group["targetEpisode"]}集补证传输预算已耗尽或不可重试，保留全部请求', 422)
        try:
            record = _call(flow, plan, extension, _intent(record))
        except RunnerError:
            records = [row for row in extension['requests'] if row['kind'] == 'video'
                and row['targetEpisode'] == group['targetEpisode']]
            if not records or records[-1]['status'] != 'failed':
                raise
            record = records[-1]
            continue
        records.append(record)
        break
    try:
        return _complete(flow, plan, extension, group, record)
    except ValueError as error:
        record['validationError'] = str(error)[:500]
        _save(flow, plan)
        raise RunnerError('DESKTOP_NAME_ASSERTION_UNRESOLVED',
            f'第{group["targetEpisode"]}集姓名证据仍未解决，已保留原正文和全部真实请求预算', 422) from error


def capsule(flow, plan, record):
    extension = plan[KEY]
    keys = set(record['verificationKeys']) | {names.frame_key(frame) for frame in record['frames']}
    discovery = extension.get('nameDiscovery', {}).get(str(record['targetEpisode']))
    if discovery is not None:
        keys.update(names.frame_key(frame) for row in discovery['requests']
            for frame in row['frames'] + row.get('evidenceFrames', []))
    semantic = extension.get('attributionCompletion', {}).get(str(record['targetEpisode']))
    if semantic is not None:
        keys.update(names.frame_key(frame) for row in semantic['requests']
            for frame in row['frames'] + row.get('evidenceFrames', []))
    verification = extension.get('attributionVerification', {}).get(str(record['targetEpisode']))
    if verification is not None:
        keys.update(names.frame_key(frame) for row in verification['requests']
            for frame in row['frames'] + row.get('evidenceFrames', []))
    local_repair = extension.get('attributionLocalRepair', {}).get(str(record['targetEpisode']))
    if local_repair is not None:
        keys.update(names.frame_key(frame) for row in local_repair['requests']
            for frame in row['frames'] + row.get('evidenceFrames', []))
    citation = extension.get('citationRecovery', {}).get(str(record['targetEpisode']))
    if citation is not None:
        keys.update(names.frame_key(row['frame']) for row in citation['navigation'] if 'frame' in row)
        keys.update(names.frame_key(frame) for row in citation['requests'] for frame in row['frames'])
    texts = [row for row in extension['requests'] if row['kind'] == 'name-text'
        and names.frame_key(row['frames'][0]) in keys]
    from desktop_name_assertion_runtime import _references
    return {'extension': {**{key: deepcopy(extension[key]) for key in IDENTITY_KEYS},
            **({'nameDiscovery': {str(record['targetEpisode']): deepcopy(discovery)}} if discovery is not None else {}),
            **({'attributionCompletion': {str(record['targetEpisode']): deepcopy(semantic)}} if semantic is not None else {}),
            **({'attributionVerification': {str(record['targetEpisode']): deepcopy(verification)}} if verification is not None else {}),
            **({'attributionLocalRepair': {str(record['targetEpisode']): deepcopy(local_repair)}} if local_repair is not None else {}),
            **({'citationRecovery': {str(record['targetEpisode']): deepcopy(citation)}} if citation is not None else {}),
            'requests': deepcopy([row for row in extension['requests']
                if row['kind'] == 'video' and row['targetEpisode'] == record['targetEpisode']
                or row in texts and row.get('targetEpisode') == record['targetEpisode']]),
            'externalTextReferences': deepcopy([row for row in texts
                if row.get('targetEpisode') != record['targetEpisode']])},
        'legacyTargetRequests': deepcopy([row for row in plan['requests'] if row['kind'] == 'video'
            and row['targetEpisode'] == record['targetEpisode']]),
        'legacyTextReferences': deepcopy(_references(plan, keys))}


def validate_capsule(flow, context, selected, before, record, material):
    extension = material['extension']
    attempts = [row for row in extension['requests'] if row['kind'] == 'video']
    if not attempts or attempts[-1] != record:
        raise proof.invalid('补证正文回执没有唯一最终语义响应')
    _attempts(flow, extension, attempts)
    references = material['legacyTextReferences']
    from desktop_name_assertion_runtime import _candidates
    plan = {**context, 'beforeBodies': {selected['targetEpisode']: before}, 'candidates': _candidates(flow),
        'requests': material['legacyTargetRequests'] + [row for row in references if row['kind'] == 'name-text'],
        'historicalTextReferences': [row for row in references if row['kind'] == 'historical-name-text']}
    _budget(extension)
    for old in plan['requests']:
        proof.source(flow, plan, old)
    for row in extension['requests']:
        proof.source(flow, extension, row)
    return outcome(flow, plan, extension, selected, record)
