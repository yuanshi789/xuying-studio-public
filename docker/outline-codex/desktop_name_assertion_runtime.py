"""A separate, durable full-name source obligation before final aggregation.

Old identity calls and checkpoints remain immutable. This stage verifies source
name pixels once, and only unresolved names authorize new occurrence patches.
"""
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
import re
import threading

import desktop_identity_conflicts as identity
import desktop_identity_name_evidence as names
import desktop_identity_reservation as reservation
import desktop_name_assertion_proof as proof
from desktop_identity_correction_runtime import _history, _wire, _frames_valid
from native_gemini_video_transport import native_transport_failure
from run_store import RunnerError
import validation as v

PROTOCOL = proof.PROTOCOL
KEY = 'desktop-name-assertion-v1'
MAX_LOCATIONS_PER_NAME = 6
MAX_TEXT_REQUESTS_PER_PIXEL = 2
MAX_VIDEO_REQUESTS_PER_TARGET = 2
MAX_CITATION_PIXELS_PER_TARGET = 6
MAX_WITNESS_FRAMES = 16
MAX_UNCHECKED_WITNESS_NAMES = 6


def body_set(bodies):
    return [{key: bodies[ep][key] for key in ('episode', *v.TARGETS)} for ep in sorted(bodies)]


def _origin(flow, record):
    return record.get('originalRunId', record.get('reusedFromRunId', flow.ctx.run_id))


def _source_bindings(flow, *, reuse_ancestry=False):
    from desktop_source_binding_scope import SourceBindingAncestry
    result = {}
    with SourceBindingAncestry(flow, enabled=reuse_ancestry) as ancestry:
        for episode in sorted(flow.sources):
            name = flow.source_sessions[episode]
            read = flow.reads[name]
            origin = _origin(flow, read)
            ancestry.require(origin)
            flow._validate_flash_source_cache(read, flow.videos[episode], origin)
            if (read.get('observationSha256') != v.digest(flow.sources[episode])
                    or read.get('videoSha256') != flow.videos[episode]['sha256']):
                raise proof.invalid('姓名来源清单与真实原视频读取回执不一致')
            result[str(episode)] = {'observationSha256': v.digest(flow.sources[episode]),
                'videoSha256': flow.videos[episode]['sha256'],
                'sourceReceiptSha256': v.digest(proof.stable(read))}
    return result


def _candidates(flow):
    from desktop_name_assertions import source_person_candidates
    return source_person_candidates(flow.sources)


def _locations(flow, candidates):
    """Original observations locate images; no observation approves a name."""
    result = {}
    for name in sorted({row['person']['name'] for row in candidates}):
        rows = []
        for candidate in candidates:
            person, episode = candidate['person'], candidate['episode']
            evidence = person.get('nameEvidence', '')
            if person['name'] != name or not isinstance(evidence, str) or name not in evidence:
                continue
            for sample in flow.name_evidence_samples(evidence, flow.videos[episode]['durationSeconds']):
                # Two independent source locations, each with nearby pixels.
                rows.append((episode, sample['timeSeconds']))
        rows = list(dict.fromkeys(rows))[:2]
        values = []
        for offset in (0., .5, 1.):
            for episode, second in rows:
                second += offset
                if second < flow.videos[episode]['durationSeconds']:
                    values.append({'episode': episode, 'timeSeconds': second})
        result[name] = values[:MAX_LOCATIONS_PER_NAME]
    return result


def _legacy_texts(history):
    """Keep only real legacy image records, not source observations or notes."""
    found = {}
    def visit(value):
        if isinstance(value, dict):
            if (value.get('kind') == 'name-text' and value.get('status') == 'completed'
                    and value.get('recoveryProtocol') == 'identity-unresolved-video-v1'
                    and len(value.get('frames', [])) == 1):
                key = (value.get('runId'), value.get('session'))
                if key in found and found[key] != value:
                    raise proof.invalid('同一历史盲核字请求出现不一致记录')
                found[key] = deepcopy(value)
                return
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
    for _run_id, state in history:
        visit(state.get('receipt', {}))
    return [{'kind': 'historical-name-text', 'record': found[key]} for key in sorted(found)]


def _frame(flow, episode, second):
    original = flow.preloaded_frame(episode, second)
    return {**original, 'frameId': 'name-assertion-pixel-' + names.frame_key(original)[:24]}


def _references(plan, keys=None):
    refs = deepcopy(plan['historicalTextReferences'])
    refs += [row for row in plan['requests'] if row['kind'] == 'name-text' and row['status'] == 'completed']
    if keys is None:
        return refs
    return [row for row in refs if names.frame_key((row.get('record', row))['frames'][0]) in keys]


def _supported(flow, plan, references):
    from desktop_name_assertions import name_supported
    known = sorted({row['person']['name'] for row in plan['candidates']})
    result = {}
    for reference in references:
        frame, text = proof.text_result(flow, plan, reference)
        allowed = {row['person']['name'] for row in plan['candidates'] if row['episode'] == frame['episode']}
        for name in sorted(allowed):
            if name_supported(name, text['visibleTexts'], known):
                result.setdefault(name, []).append({'frame': frame, 'reference': reference})
    return result


def _observed(history):
    return {(run_id, name) for run_id, state in history for name, source in state.get('sessions', {}).items()
        if name.startswith('gemini-name-assertion-') or source.get(proof.MARKER, {}).get('protocol') == PROTOCOL}


def _load(flow, history):
    from desktop_name_assertions import discover_name_obligations
    saved = next((value for run_id, _ in history
        if (value := flow.ctx.store.load_checkpoint(run_id, KEY))), None)
    before = deepcopy(flow.bodies)
    if saved:
        saved = deepcopy(saved)
        saved['beforeBodies'] = {int(ep): value for ep, value in saved['beforeBodies'].items()}
        saved['basis'] = {int(ep): value for ep, value in saved['basis'].items()}
        if saved.get('afterBodies'):
            saved['afterBodies'] = {int(ep): value for ep, value in saved['afterBodies'].items()}
        if before not in (saved['beforeBodies'], saved.get('afterBodies')):
            raise proof.invalid('姓名来源账本不能应用于不同正文')
        before = deepcopy(saved['beforeBodies'])
    groups = discover_name_obligations(flow.sources, before)
    candidates = _candidates(flow)
    locations = _locations(flow, candidates)
    bindings = _source_bindings(flow, reuse_ancestry=True)
    identity_material = {'protocol': PROTOCOL, 'contentKey': flow.content_key,
        'model': flow.request['model'], 'effort': flow.request['effort'],
        'beforeBodySetSha256': v.digest(body_set(before)), 'beforeBodiesSha256': v.digest(before),
        'sourceBindings': bindings, 'groupsSha256': v.digest(groups),
        'candidatesSha256': v.digest(candidates), 'nameLocationsSha256': v.digest(locations),
        'limits': {'sourcePixelsPerName': MAX_LOCATIONS_PER_NAME,
            'initialSourceNameSelection': 'body-variants',
            'witnessFramesPerTarget': MAX_WITNESS_FRAMES,
            'uncheckedWitnessNamesPerTarget': MAX_UNCHECKED_WITNESS_NAMES,
            'textRequestsPerPixel': MAX_TEXT_REQUESTS_PER_PIXEL,
            'videoRequestsPerTarget': MAX_VIDEO_REQUESTS_PER_TARGET,
            'maximumTargets': len(groups),
            'citationPixelsPerTarget': MAX_CITATION_PIXELS_PER_TARGET}}
    identity_material['id'] = v.digest(identity_material)
    observed = _observed(history)
    if not saved:
        if observed:
            raise proof.invalid('姓名来源真实请求已存在但账本丢失，禁止重置预算')
        basis = {}
        for episode, body in before.items():
            receipt = flow.body_records[episode]
            session = flow.sessions[receipt['session']]
            origin = _origin(flow, receipt)
            if not flow.restore_session_valid(session, receipt, body, origin):
                raise proof.invalid('姓名来源核验的原正文缺少真实完成来源')
            basis[episode] = {'receipt': deepcopy(receipt), 'session': deepcopy(session), 'origin': origin}
        saved = {**identity_material, 'groups': groups, 'candidates': candidates, 'nameLocations': locations,
            'status': 'pending', 'beforeBodies': before, 'basis': basis,
            'requests': [], 'historicalTextReferences': _legacy_texts(history)}
        flow.ctx.checkpoint(KEY, saved)
    if any(proof.plain(saved.get(key)) != proof.plain(value) for key, value in identity_material.items()):
        raise proof.invalid('姓名来源账本原输入、范围或请求预算已变化')
    if (proof.plain(saved.get('groups')) != proof.plain(groups)
            or proof.plain(saved.get('candidates')) != proof.plain(candidates)
            or proof.plain(saved.get('nameLocations')) != proof.plain(locations)):
        raise proof.invalid('姓名来源账本完整清单与绑定摘要不一致')
    if saved.get('status') not in ('pending', 'sources-checked', 'committed') or not isinstance(saved.get('requests'), list):
        raise proof.invalid('姓名来源账本状态无效')
    for index, record in enumerate(saved['requests']):
        if record.get('status') == 'reserved':
            video = flow.videos[record['targetEpisode']] if record['kind'] == 'video' else None
            saved['requests'][index] = reservation.recover_completed(flow, record, proof.scope(record),
                marker=proof.MARKER, binding=proof.tag(flow, saved), video=video, frames=record['frames'])
    if observed != {(row.get('runId'), row.get('session')) for row in saved['requests']}:
        raise proof.invalid('姓名来源真实请求与持久账本不一致')
    _validate_budget(saved)
    for record in saved['requests']:
        proof.source(flow, saved, record)
    flow.ctx.checkpoint(KEY, saved)
    return saved


def _validate_budget(plan):
    pixels, targets = {}, {}
    for record in plan['requests']:
        if record['kind'] == 'name-text':
            key = names.frame_key(record['frames'][0])
            pixels[key] = pixels.get(key, 0) + 1
        elif record['kind'] == 'video':
            target = record['targetEpisode']
            if target not in [group['targetEpisode'] for group in _pending_groups(plan)]:
                raise proof.invalid('姓名原视频目标不属于原计划')
            targets[target] = targets.get(target, 0) + 1
        else:
            raise proof.invalid('姓名账本请求类型无效')
    initial_names = {name for group in plan['groups'] for name in group['variants']}
    maximum_pixels = sum(len(plan['nameLocations'].get(name, [])) for name in initial_names)
    maximum_pixels += len(plan['groups']) * MAX_CITATION_PIXELS_PER_TARGET
    if (any(count > MAX_TEXT_REQUESTS_PER_PIXEL for count in pixels.values())
            or len(pixels) > maximum_pixels
            or any(count > MAX_VIDEO_REQUESTS_PER_TARGET for count in targets.values())):
        raise proof.invalid('姓名来源持久请求预算超限')


def _call(flow, plan, record):
    record = {**deepcopy(record), 'status': 'reserved', 'runId': flow.ctx.run_id}
    scope = proof.scope(record)
    record['session'] = reservation.session_name(scope)
    prompt, schema = proof.request(record)
    video = flow.videos[record['targetEpisode']] if record['kind'] == 'video' else None
    record.update(requestPrompt=_wire(prompt, schema, video, record['frames']), schemaSha256=v.digest(schema))
    with flow._name_assertion_ledger_lock:
        plan['requests'].append(record)
        _validate_budget(plan)
        flow.active()
        flow.ctx.checkpoint(KEY, deepcopy(plan))
    try:
        _, session = flow._ask_native(scope, prompt, schema, video=video,
            images=[frame['path'] for frame in record['frames']], request_session=record['session'])
    except RunnerError as error:
        session = getattr(error, 'native_writer_session', None)
        state = getattr(error, 'native_writer_state', None)
        if not session or not state:
            raise proof.invalid('姓名核验请求状态未知，保留预算且禁止重新发送') from error
        flow.ctx.save_session(session, {proof.MARKER: proof.tag(flow, plan)})
        with flow._name_assertion_ledger_lock:
            record.update(status='failed', errorCode=error.code, sessionSha256=v.digest(flow.ctx.session(session)))
            flow.ctx.checkpoint(KEY, deepcopy(plan))
        raise
    flow.ctx.save_session(session, {proof.MARKER: proof.tag(flow, plan)})
    with flow._name_assertion_ledger_lock:
        record.update(status='completed', sessionSummary=deepcopy(flow.sessions[session]),
            sessionSha256=v.digest(flow.ctx.session(session)))
        flow.ctx.checkpoint(KEY, deepcopy(plan))
    proof.source(flow, plan, record)
    return record


def _text(flow, plan, frame):
    key = names.frame_key(frame)
    with flow._name_assertion_ledger_lock:
        lock = flow._name_assertion_pixel_locks.setdefault(key, threading.RLock())
    with lock:
        return _locked_text(flow, plan, frame)


def _locked_text(flow, plan, frame):
    key = names.frame_key(frame)
    existing = _references(plan, {key})
    if existing:
        for row in existing:
            proof.text_result(flow, plan, row)
        return existing[0]
    records = [row for row in plan['requests'] if row['kind'] == 'name-text'
        and names.frame_key(row['frames'][0]) == key]
    while len(records) < MAX_TEXT_REQUESTS_PER_PIXEL:
        if records:
            old = records[-1]
            actual = proof.source(flow, plan, old)
            if not native_transport_failure(RunnerError(old.get('errorCode', 'MODEL_ERROR'), ''), actual).get('retryableTransport'):
                raise proof.invalid('姓名盲核前次请求不能自动重发')
        try:
            return _call(flow, plan, {'kind': 'name-text', 'frames': [frame]})
        except RunnerError as error:
            records = [row for row in plan['requests'] if row['kind'] == 'name-text'
                and names.frame_key(row['frames'][0]) == key]
            if not records or records[-1]['status'] != 'failed':
                raise
            actual = proof.source(flow, plan, records[-1])
            if not native_transport_failure(error, actual).get('retryableTransport'):
                raise
    raise proof.invalid('姓名盲核同一原图持久请求预算已耗尽')


def _check_sources(flow, plan):
    if 'initialTextKeys' in plan:
        supported = _supported(flow, plan, _references(plan, set(plan['initialTextKeys'])))
        if sorted(supported) != plan.get('supportedNames'):
            raise proof.invalid('姓名来源证明集合与原盲核结果不一致')
        return supported
    supported = _supported(flow, plan, _references(plan))
    initial_names = sorted({name for group in plan['groups'] for name in group['variants']})
    initial_locations = [(name, plan['nameLocations'].get(name, [])) for name in initial_names]
    total = len(initial_locations)
    done = 0
    flow.publish('正在核实人物姓名来源', stage='identity-correction')
    def check_name(item):
        nonlocal done
        name, locations = item
        if name not in supported:
            for location in locations:
                frame = _frame(flow, location['episode'], location['timeSeconds'])
                reference = _text(flow, plan, frame)
                if name in _supported(flow, plan, [reference]):
                    break
        with flow._name_assertion_ledger_lock:
            done += 1
            flow.publish(f'正在核实人物姓名来源（{done}/{total}）', stage='identity-correction')
    # Independent names share per-pixel locks; only ledger mutations serialize.
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix='name-source-text') as pool:
        list(pool.map(check_name, initial_locations))
    supported = _supported(flow, plan, _references(plan))
    refs = _references(plan)
    plan['initialTextKeys'] = sorted({names.frame_key(row.get('record', row)['frames'][0]) for row in refs})
    plan['supportedNames'] = sorted(supported)
    plan['status'] = 'sources-checked'
    flow.ctx.checkpoint(KEY, plan)
    return supported


def _pending_groups(plan):
    from desktop_name_assertions import select_name_obligations
    supported = set(plan['supportedNames'])
    result = []
    for group in plan['groups']:
        selected = select_name_obligations(group, set(group['variants']) - supported)
        if selected and selected.get('occurrences'):
            result.append(selected)
    return result


def _target_frames(flow, plan, group, supported):
    target = group['targetEpisode']
    # Observations navigate to bounded witnesses. Unchecked source-only names
    # stay available; any name-bearing image the model cites is blindly read
    # before a response can become a proof.
    local = ' '.join(row['person'].get('description', '') for row in plan['candidates']
        if row['episode'] == target)
    tags = flow.appearance_navigation_tags(local)
    by_name = {}
    for person in plan['candidates']:
        by_name.setdefault(person['person']['name'], []).append(person)
    def rank(name):
        people = by_name[name]
        return (-max((len(tags & flow.appearance_navigation_tags(row['person'].get('description', '')))
                for row in people), default=0),
            min(abs(row['episode'] - target) for row in people), name)
    candidates = []
    for name, rows in supported.items():
        row = min(rows, key=lambda row: (abs(row['frame']['episode'] - target), row['frame']['episode']))
        candidates.append((rank(name), row['frame']))
    candidates.sort(key=lambda row: row[0])
    unchecked = []
    for name in sorted(set(by_name) - set(supported), key=rank):
        people = sorted(by_name[name], key=lambda row: (abs(row['episode'] - target), row['episode']))
        locations = _locations(flow, people)[name]
        if locations:
            unchecked.append(locations[0])
        if len(unchecked) == MAX_UNCHECKED_WITNESS_NAMES:
            break
    frames = [_frame(flow, row[1]['episode'], row[1]['timeSeconds'])
        for row in candidates[:MAX_WITNESS_FRAMES - len(unchecked)]]
    frames += [_frame(flow, row['episode'], row['timeSeconds']) for row in unchecked]
    scenes = flow.sources[target].get('scenes', [])
    valid = [row for row in scenes if type(row.get('start')) in (int, float)
        and type(row.get('end')) in (int, float) and 0 <= row['start'] <= row['end'] < flow.videos[target]['durationSeconds']]
    selected = valid if len(valid) <= 8 else [valid[round(i * (len(valid) - 1) / 7)] for i in range(8)]
    frames += [_frame(flow, target, (row['start'] + row['end']) / 2) for row in selected]
    unique = {names.frame_key(frame): frame for frame in frames}
    frames = list(unique.values())
    if not any(frame['episode'] == target for frame in frames):
        raise proof.invalid('姓名局部核验缺少原目标集场景原图')
    _frames_valid(flow, frames)
    return frames


def _target_group(plan, group, frames):
    from desktop_name_assertions import _bind_group
    episodes = {frame['episode'] for frame in frames}
    return _bind_group({**deepcopy(group), 'sourcePersons': [deepcopy(row) for row in plan['candidates']
        if row['episode'] in episodes], 'allowedFrameIds': [frame['frameId'] for frame in frames]})


def _request_text_keys(plan, record=None, *, target=None):
    keys = set(plan['initialTextKeys'])
    if record is not None and record.get('requestTextPolicy') != 'prior-citations-v1':
        return keys
    target = record['targetEpisode'] if record is not None else target
    for previous in plan['requests']:
        if record is not None and previous.get('session') == record.get('session'):
            break
        if previous['kind'] == 'video' and previous['targetEpisode'] == target:
            keys.update(previous.get('verificationKeys', []))
    return keys


def _legacy_navigation_veto(outcome, record):
    """Recompute the former source-navigation veto from authenticated inputs."""
    by_frame = {row['frameId']: row for row in record['frames']}
    for patch in outcome['patches']:
        if patch['referenceKind'] != 'on_screen':
            continue
        episodes = {row['episode'] for row in record['group']['sourcePersons']
            if row['person'].get('name') == patch['canonicalName']}
        if not any(by_frame[key]['episode'] in episodes for key in patch['fullNameFrameIds']):
            return True
    return False


def _feedback(flow, plan, group, before_record=None):
    from desktop_name_assertions import validate_name_assertion
    errors = []
    for old in plan['requests']:
        if before_record is not None and old.get('session') == before_record.get('session'):
            break
        if old['kind'] != 'video' or old['targetEpisode'] != group['targetEpisode']:
            continue
        actual = proof.source(flow, plan, old)
        if old['status'] == 'failed':
            error = '原生传输失败：' + old.get('errorCode', 'MODEL_ERROR')
        else:
            keys = _request_text_keys(plan, old) | set(old.get('verificationKeys', []))
            texts = proof.verified_texts(flow, plan, old['frames'], _references(plan, keys))
            try:
                result = validate_name_assertion(actual['result'], old['group'],
                    plan['beforeBodies'][group['targetEpisode']], old['frames'], texts)
                error = '前次语义响应仍有未决姓名位置' if result['unresolvedOccurrenceIds'] else ''
                # Only a historical wire may contain the former veto.  New
                # calls use current results and cannot repeat a valid target.
                if (not error and before_record is not None
                        and old.get('requestTextPolicy') is None
                        and _legacy_navigation_veto(result, old)):
                    error = '画面姓名原图不属于该原读姓名候选的来源集'
            except ValueError as failure:
                error = str(failure)[:400]
            if not error:
                raise proof.invalid('已满足姓名义务的原视频目标不得重复请求')
        errors.append({'attempt': len(errors) + 1, 'session': old['session'],
            'callResultSha256': v.digest(actual.get('result')), 'programError': error})
    return errors


def _citation_keys(record, actual):
    by_id = {frame['frameId']: frame for frame in record['frames']}
    cited = set()
    for decision in actual['result'].get('decisions', []):
        name = decision.get('canonicalName')
        for item in decision.get('evidence', []):
            if (name and name in item.get('quote', '') and item.get('frameId') in by_id
                    and item['frameId'] not in record['nameTexts']):
                cited.add(names.frame_key(by_id[item['frameId']]))
    return cited


def _target_outcome(flow, plan, group, record):
    from desktop_name_assertions import validate_name_assertion
    expected = {**_target_group(plan, group, record['frames']),
        'retryFeedback': _feedback(flow, plan, group, record)}
    if proof.plain(record['group']) != proof.plain(expected):
        raise proof.invalid('姓名原视频请求组与待核原文位置不一致')
    if record.get('requestTextPolicy') not in (None, 'prior-citations-v1'):
        raise proof.invalid('姓名原视频预载核字策略无效')
    attached = {names.frame_key(frame) for frame in record['frames']}
    preload = _request_text_keys(plan, record) & attached
    if record['nameTexts'] != proof.verified_texts(flow, plan, record['frames'], _references(plan, preload)):
        raise proof.invalid('原视频请求预载姓名字形与真实盲核结果不一致')
    source = proof.source(flow, plan, record)
    if record['status'] != 'completed':
        return None
    verification = record.get('verificationKeys')
    if not isinstance(verification, list) or verification != sorted(_citation_keys(record, source)):
        raise proof.invalid('姓名附加核字清单与真实视频响应不一致')
    keys = preload | set(verification)
    texts = proof.verified_texts(flow, plan, record['frames'], _references(plan, keys))
    return validate_name_assertion(source['result'], expected,
        plan['beforeBodies'][group['targetEpisode']], record['frames'], texts)


def _replay_target_outcome(flow, plan, group, records):
    """Authenticate every consumed request and select one unambiguous result."""
    outcomes = []
    for record in records:
        # Structural/receipt failures must escape; only semantic rejection is
        # a consumed unsuccessful attempt.
        try:
            result = _target_outcome(flow, plan, group, record)
        except ValueError:
            result = None
        outcomes.append((record, result))
    successful = [(i, record, result) for i, (record, result) in enumerate(outcomes)
        if result is not None and not result['unresolvedOccurrenceIds']]
    if not successful:
        return None
    index, record, result = successful[0]
    if index == len(records) - 1:
        return record, result
    # The sole legacy exception is a genuinely reproduced old gate failure
    # followed only by fully unresolved responses to the exact same media.
    if (len(successful) != 1 or record.get('requestTextPolicy') is not None
            or not _legacy_navigation_veto(result, record)):
        raise proof.invalid('已完成姓名目标之后发生了重复原视频调用')
    for later, outcome in outcomes[index + 1:]:
        actual = proof.source(flow, plan, later)
        if (later['status'] != 'completed' or outcome is None
                or later['frames'] != record['frames'] or later['nameTexts'] != record['nameTexts']
                or any(row['resolution'] != 'unresolved' for row in actual['result']['decisions'])):
            raise proof.invalid('历史姓名旧门禁后存在冲突或无效裁决，禁止选择较早结果')
    return record, result


def _legacy_resolve_target(flow, plan, group, supported):
    target = group['targetEpisode']
    previous = [row for row in plan['requests'] if row['kind'] == 'video' and row['targetEpisode'] == target]
    for record in previous:
        if record['status'] == 'completed' and 'verificationKeys' not in record:
            _verify_citations(flow, plan, record)
    replayed = _replay_target_outcome(flow, plan, group, previous)
    if replayed is not None:
        return replayed
    while len(previous) < MAX_VIDEO_REQUESTS_PER_TARGET:
        if previous and previous[-1]['status'] == 'failed':
            old = previous[-1]
            actual = proof.source(flow, plan, old)
            if not native_transport_failure(RunnerError(old.get('errorCode', 'MODEL_ERROR'), ''), actual).get('retryableTransport'):
                raise proof.invalid('姓名视频前次请求不可自动重发')
        frames = _target_frames(flow, plan, group, supported)
        scoped = {**_target_group(plan, group, frames), 'retryFeedback': _feedback(flow, plan, group)}
        texts = proof.verified_texts(flow, plan, frames, _references(plan, _request_text_keys(plan, target=target)))
        flow.publish(f'正在按原片核验第{target}集姓名来源', stage='identity-correction')
        try:
            record = _call(flow, plan, {'kind': 'video', 'targetEpisode': target,
                'group': scoped, 'frames': frames, 'nameTexts': texts,
                'requestTextPolicy': 'prior-citations-v1'})
        except RunnerError as error:
            previous = [row for row in plan['requests'] if row['kind'] == 'video' and row['targetEpisode'] == target]
            if not previous or previous[-1]['status'] != 'failed':
                raise
            actual = proof.source(flow, plan, previous[-1])
            if not native_transport_failure(error, actual).get('retryableTransport'):
                raise
            continue
        _verify_citations(flow, plan, record)
        try:
            result = _target_outcome(flow, plan, group, record)
        except ValueError as error:
            record['validationError'] = str(error)[:500]
        else:
            if result is not None and not result['unresolvedOccurrenceIds']:
                return record, result
            record['validationError'] = '姓名来源仍有未决位置'
        flow.ctx.checkpoint(KEY, plan)
        previous.append(record)
    raise RunnerError('DESKTOP_NAME_ASSERTION_UNRESOLVED',
        f'第{target}集姓名来源仍未解决，已保留正文与真实请求预算，未生成最终核心表', 422)


def _resolve_target(flow, plan, group, supported):
    from desktop_name_evidence_runtime import resolve_target
    return resolve_target(flow, plan, group, supported)


def _verify_citations(flow, plan, record):
    actual = proof.source(flow, plan, record)
    by_id = {frame['frameId']: frame for frame in record['frames']}
    cited = set()
    for decision in actual['result'].get('decisions', []):
        name = decision.get('canonicalName')
        for item in decision.get('evidence', []):
            if (name and name in item.get('quote', '') and item.get('frameId') in by_id
                    and item['frameId'] not in record['nameTexts']):
                cited.add(item['frameId'])
    keys = {names.frame_key(by_id[key]) for key in cited}
    previous_keys = {key for row in plan['requests'] if row['kind'] == 'video'
        and row['targetEpisode'] == record['targetEpisode'] for key in row.get('verificationKeys', [])}
    if len(keys | previous_keys) > MAX_CITATION_PIXELS_PER_TARGET:
        raise proof.invalid('姓名目标附加核字原图数量超限')
    for frame_id in sorted(cited):
        _text(flow, plan, by_id[frame_id])
    record['verificationKeys'] = sorted(keys)
    flow.ctx.checkpoint(KEY, plan)


def resolve_name_assertions(flow):
    from desktop_name_proof_cache import validation_scope
    with validation_scope(flow):
        return _resolve_name_assertions(flow)


def _resolve_name_assertions(flow):
    if (flow.kind != 'original' or flow.request.get('actualEngine') != 'gemini-native'
            or not flow.request.get('originalNativeAllGemini')):
        return
    flow.publish('正在恢复已核验的姓名来源记录', stage='identity-correction')
    from desktop_attribution_local_repair_upgrade import load as load_upgrade, prepare, ensure, historical_commit
    history = _history(flow)
    plan = load_upgrade(flow, history)
    if plan is None:
        plan = _load(flow, history)
    flow._name_assertion_ledger_lock = threading.RLock()
    flow._name_assertion_pixel_locks = {}
    from desktop_name_evidence_runtime import load as load_evidence
    flow.publish('正在恢复姓名补证记录与已完成结果', stage='identity-correction')
    if plan.get('status') == 'committed' and not plan.get('attributionLocalRepairUpgradeId'):
        historical_commit(flow, plan)
        plan = prepare(flow, plan, history)
    load_evidence(flow, plan, _history(flow))
    # A committed ledger is immutable. Revalidate its complete proof before
    # any target selection can schedule a fresh paid request; malformed
    # post-commit metadata must fail closed.
    if plan.get('status') == 'committed':
        from desktop_name_assertion_commit import validate_commit
        validate_commit(flow, plan)
    ensure(flow, plan)
    supported = _check_sources(flow, plan)
    outcomes = {}
    unresolved = []
    for group in _pending_groups(plan):
        try:
            outcomes[group['targetEpisode']] = _resolve_target(flow, plan, group, supported)
        except RunnerError as error:
            if error.code != 'DESKTOP_NAME_ASSERTION_UNRESOLVED':
                raise
            unresolved.append(group['targetEpisode'])
    if unresolved:
        raise RunnerError('DESKTOP_NAME_ASSERTION_UNRESOLVED',
            '第' + '、'.join(map(str, unresolved)) + '集姓名证据仍未解决；已保留全部已完成目标及真实请求预算，未导出最终核心表', 422)
    from desktop_name_assertion_commit import commit
    commit(flow, plan, outcomes)


def core_preimage(flow, bodies):
    from desktop_name_assertion_commit import core_preimage as verified_preimage
    return verified_preimage(flow, bodies)


def validate_receipt(flow, session, receipt, body, origin):
    from desktop_name_assertion_commit import validate_receipt as validate
    return validate(flow, session, receipt, body, origin)
