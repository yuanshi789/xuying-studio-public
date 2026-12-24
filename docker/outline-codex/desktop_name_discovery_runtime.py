"""One durable discovery response for unresolved names, with nearby navigation."""
from copy import deepcopy
import json

import desktop_name_assertion_proof as proof
import desktop_name_evidence as evidence
import desktop_identity_name_evidence as names
import desktop_identity_reservation as reservation
from desktop_identity_correction_runtime import _frames_valid, _wire
from native_gemini_video_transport import native_transport_failure
from run_store import RunnerError
import validation as v

PROTOCOL = 'desktop-name-discovery-v1'
KEY = 'nameDiscovery'


def adaptive():
    import desktop_name_evidence_runtime
    return desktop_name_evidence_runtime


def masked_material(material, parent):
    """Mask obsolete navigation spellings, never actual blind pixel text."""
    supported = {row['canonicalName'] for row in parent['decisions'] if row['resolution'] == 'supported'}
    unresolved = {row['occurrenceId'] for row in parent['decisions'] if row['resolution'] == 'unresolved'}
    obsolete = sorted({row['variant'] for row in material['group']['occurrences']
        if row['occurrenceId'] in unresolved} - supported, key=lambda name: (-len(name), name))
    labels = {name: f'[原称谓{index + 1}]' for index, name in enumerate(obsolete)}
    def project(value):
        if isinstance(value, str):
            for name, label in labels.items():
                value = value.replace(name, label)
            return value
        if isinstance(value, list):
            return [project(row) for row in value]
        if isinstance(value, dict):
            return {key: project(row) for key, row in value.items()}
        return value
    material['group'] = project(material['group'])
    material['knownNames'] = [name for name in material['knownNames'] if name not in labels]
    material['priorUnresolvedDecision'] = deepcopy(parent)
    for row in material['priorUnresolvedDecision']['decisions']:
        if row['resolution'] == 'unresolved':
            row['reason'] = '原位置尚缺有效姓名证据，请独立发现实际称呼'
    material['observationProjection'] = 'obsolete-navigation-spellings-masked-v1'
    return material


def request(record):
    # Keep the established evidence schema/gates, while making discovery the
    # first task instead of checking whether an obsolete spelling occurs.
    prompt, schema = evidence.request(record)
    opening = ('这是一次有界的角色姓名发现。先独立观看目标完整原片，发现画面实际出现的本名或明确别称，'
        '再按人物外貌、动作和连续场景逐一对应原occurrenceId。原文variant可能完全错误；'
        '未出现旧名字不能作为停止查找的理由，答案不受旧词表限制。'
        '附近集原图与sourcePersons只用于连续场景、人物外貌和字幕导航，绝不作为已证实姓名。'
        '即使目标只出现别称，也可保留有原字形的screen_alias；不得猜全名。'
        '跨集姓名图只可用于目标视频确认同人的on_screen；mention仍须目标集字形。'
        'priorUnresolvedDecision中supported位置的所有字段必须原样保留，仅unresolved位置允许新裁决。')
    marker = '\n<name_assertion_material>\n'
    material = json.JSONDecoder().raw_decode(prompt.split(marker, 1)[1])[0]
    material = masked_material(material, record['parentDecision'])
    material['navigation'] = deepcopy(record['navigation'])
    return opening + prompt.split(marker, 1)[0] + marker + json.dumps(material,
        ensure_ascii=False, separators=(',', ':')) + '\n</name_assertion_material>', schema


def binding(record):
    return {key: record[key] for key in ('runId', 'session', 'sessionSha256')}


def parent_record(extension, target):
    rows = [row for row in extension['requests'] if row['kind'] == 'video' and row['targetEpisode'] == target]
    if not rows or rows[-1]['status'] != 'completed':
        raise proof.invalid('姓名发现必须绑定已完成原补证请求')
    return rows[-1]


def parent_result(flow, plan, extension, group):
    parent = parent_record(extension, group['targetEpisode'])
    adaptive()._context(flow, plan, extension, group, parent)
    actual = proof.source(flow, extension, parent)
    frames = adaptive()._evidence_frames(flow, parent, actual)
    try:
        evidence.validate(actual['result'], parent['group'], plan['beforeBodies'][group['targetEpisode']],
            frames, adaptive().verified_texts(flow, plan, extension, frames), prior=parent.get('priorDecision'))
    except evidence.MissingNameText:
        # This typed failure occurs only after every non-text validation.
        # Keep supported positions frozen and repair their text after discovery.
        pass
    if not any(row['resolution'] == 'unresolved' for row in actual['result']['decisions']):
        raise proof.invalid('姓名发现不能重做已完成且受支持的目标')
    return parent, actual['result']


def identity(extension, parent, raw):
    value = {'protocol': PROTOCOL, 'parentExtensionId': extension['id'],
        **{key: deepcopy(extension[key]) for key in ('contentKey', 'model', 'beforeBodySetSha256', 'sourceBindings')},
        'targetEpisode': parent['targetEpisode'], 'parentSource': binding(parent),
        'parentResultSHA256': v.digest(raw), 'limits': {'semanticRequests': 3,
            'completedSemanticResponses': 1, 'neighborNavigationPixels': 12,
            'newTargetPixelsShared': 12, 'namePixelsShared': 12, 'maximumAttachments': 24}}
    return {**value, 'id': v.digest(value)}


def navigation(flow, plan, target):
    """Source observations locate originals only; no spelling match is required."""
    by_episode = {}
    for episode in (target - 1, target + 1):
        if episode not in flow.sources or episode not in flow.videos:
            continue
        duration = flow.videos[episode]['durationSeconds']
        scenes = [row for row in flow.sources[episode].get('scenes', [])
            if evidence._time(row.get('start')) and evidence._time(row.get('end'))
            and row['start'] <= row['end'] <= duration and row['start'] < duration]
        # Scene continuity has its own places, independent of name matching.
        selected = scenes if len(scenes) <= 3 else [scenes[round(i * (len(scenes) - 1) / 2)] for i in range(3)]
        scene_points = [{'episode': episode, 'timeSeconds': (row['start'] + row['end']) / 2,
            'origin': 'neighbor-scene-midpoint'} for row in selected]
        person_points = []
        for candidate in plan['candidates']:
            if candidate['episode'] != episode:
                continue
            text = candidate['person'].get('nameEvidence', '')
            if isinstance(text, str):
                for sample in flow.name_evidence_samples(text, duration):
                    person_points.append({'episode': episode, 'timeSeconds': sample['timeSeconds'],
                        'origin': 'neighbor-source-navigation'})
        points, seen = [], set()
        for row in scene_points + person_points:
            if row['timeSeconds'] not in seen and evidence._time(row['timeSeconds']) and row['timeSeconds'] < duration:
                points.append(row)
                seen.add(row['timeSeconds'])
        by_episode[episode] = points[:6]
    return [points[index] for index in range(6) for points in by_episode.values() if index < len(points)]


def frozen_supported(record, raw):
    before = {row['occurrenceId']: row for row in record['parentDecision']['decisions'] if row['resolution'] == 'supported'}
    after = {row['occurrenceId']: row for row in raw.get('decisions', [])}
    if any(after.get(key) != value for key, value in before.items()):
        raise ValueError('姓名发现不能改变原先已支持位置的语义或证据')


def shared_times(extension, record, raw, duration):
    target = record['targetEpisode']
    original = parent_record(extension, target) if record.get('requestProtocol') == PROTOCOL else record
    attached = {row['timeSeconds'] for row in original['frames'] if row['episode'] == target}
    values = {row['timeSeconds'] for row in original.get('evidenceFrames', [])}
    values.update(evidence.new_times(raw, record, duration))
    return values - attached


def context(flow, plan, extension, group, record):
    from desktop_name_assertion_runtime import _target_group
    parent, raw = parent_result(flow, plan, extension, group)
    ledger = extension[KEY][str(group['targetEpisode'])]
    if any(ledger.get(key) != value for key, value in identity(extension, parent, raw).items()):
        raise proof.invalid('姓名发现父来源、预算或身份被改变')
    if (record.get('requestProtocol') != PROTOCOL or record.get('kind') != 'video' or record.get('mode') != 'video'
            or record.get('targetEpisode') != group['targetEpisode'] or record.get('parentSource') != binding(parent)
            or record.get('parentDecision') != raw or record.get('priorDecision') is not None
            or record.get('navigation') != navigation(flow, plan, group['targetEpisode'])
            or proof.plain(record.get('group')) != proof.plain(_target_group(plan, group, record['frames']))):
        raise proof.invalid('姓名发现请求改变原位置、导航或原响应')
    sources, frames = record.get('sourceFrames'), record['frames']
    if (not isinstance(sources, list) or not 0 < len(sources) == len(frames) <= 24
            or any({k: value for k, value in old.items() if k != 'path'} != {k: value for k, value in new.items() if k != 'path'}
                for old, new in zip(sources, frames))):
        raise proof.invalid('姓名发现原图物化改变原像素身份')
    _frames_valid(flow, sources)
    allowed = {(row['episode'], row['timeSeconds']) for row in record['navigation']}
    allowed.update((row['episode'], row['timeSeconds']) for row in parent['frames'] + parent.get('evidenceFrames', []))
    allowed.update((frame['episode'], frame['timeSeconds']) for frame, _text, _ref, _new in adaptive().references(flow, plan, extension))
    if any((frame['episode'], frame['timeSeconds']) not in allowed for frame in frames):
        raise proof.invalid('姓名发现附件超出父原图、已付费字形或有界邻集导航')
    authenticated = adaptive().verified_texts(flow, plan, extension, frames)
    if any(authenticated.get(key) != value for key, value in record['nameTexts'].items()):
        raise proof.invalid('姓名发现预载文字不属于真实盲核')


def _intent(record, portable=False):
    result = {key: deepcopy(record[key]) for key in ('kind', 'targetEpisode', 'mode', 'group', 'frames',
        'sourceFrames', 'nameTexts', 'parentSource', 'parentDecision', 'priorDecision', 'navigation', 'requestProtocol')}
    if portable:
        result['frames'] = [{k: value for k, value in row.items() if k != 'path'} for row in result['frames']]
    return result


def check(flow, plan, extension, group, *, recover=False):
    ledger = extension[KEY][str(group['targetEpisode'])]
    parent, raw = parent_result(flow, plan, extension, group)
    if any(ledger.get(key) != value for key, value in identity(extension, parent, raw).items()):
        raise proof.invalid('姓名发现持久账本身份被改变')
    rows = ledger['requests']
    if len(rows) > 3 or any(row['status'] == 'completed' for row in rows[:-1]):
        raise proof.invalid('姓名发现有界语义响应预算超限')
    for index, record in enumerate(rows):
        context(flow, plan, extension, group, record)
        if record['status'] == 'reserved':
            if not recover:
                raise proof.invalid('姓名发现提交仍有未知请求')
            rows[index] = record = reservation.recover_completed(flow, record, proof.scope(record),
                marker=proof.MARKER, binding=proof.tag(flow, ledger),
                video=proof.request_video(flow, record), frames=record['frames'])
            adaptive()._save(flow, plan)
        actual = proof.source(flow, ledger, record)
        if index:
            previous = rows[index - 1]
            old = proof.source(flow, ledger, previous)
            if previous['status'] != 'failed' or not native_transport_failure(
                    RunnerError(previous.get('errorCode', 'MODEL_ERROR'), ''), old).get('retryableTransport') or _intent(previous, True) != _intent(record, True):
                raise proof.invalid('姓名发现仅允许临时传输失败的同请求重试')
        if record['status'] == 'completed' and len(shared_times(extension, record, actual['result'],
                flow.videos[group['targetEpisode']]['durationSeconds'])) > 12:
            raise proof.invalid('姓名发现与原补证共享新时点预算超限')
    return ledger


def validate_ledgers(flow, plan, extension, history, *, recover):
    ledgers = extension.get(KEY, {})
    if not isinstance(ledgers, dict):
        raise proof.invalid('姓名发现账本结构无效')
    observed = {(run, name) for run, state in history for name, row in state.get('sessions', {}).items()
        if name.startswith('gemini-name-discovery-') or row.get(proof.MARKER, {}).get('protocol') == PROTOCOL}
    recorded = {(row['runId'], row['session']) for ledger in ledgers.values() for row in ledger['requests']}
    if observed != recorded:
        raise proof.invalid('姓名发现真实请求与账本不同，不能重置预算')
    for target in ledgers:
        parent = parent_record(extension, int(target))
        check(flow, plan, extension, parent['group'], recover=recover)


def _call(flow, plan, extension, ledger, intent):
    record = {**deepcopy(intent), 'frames': adaptive()._materialize(flow, intent['frames']),
        'status': 'reserved', 'runId': flow.ctx.run_id}
    scope = proof.scope(record)
    record['session'] = reservation.session_name(scope)
    prompt, schema = request(record)
    video = proof.request_video(flow, record)
    record.update(requestPrompt=_wire(prompt, schema, video, record['frames']), schemaSha256=v.digest(schema))
    ledger['requests'].append(record)
    adaptive()._save(flow, plan)
    try:
        _, session = flow._ask_native(scope, prompt, schema, video=video,
            images=[row['path'] for row in record['frames']], request_session=record['session'])
    except RunnerError as error:
        session, state = getattr(error, 'native_writer_session', None), getattr(error, 'native_writer_state', None)
        if not session or not state:
            raise proof.invalid('姓名发现请求状态未知，保留预留且禁止重发') from error
        flow.ctx.save_session(session, {proof.MARKER: proof.tag(flow, ledger)})
        record.update(status='failed', errorCode=error.code, sessionSha256=v.digest(flow.ctx.session(session)))
        adaptive()._save(flow, plan)
        raise
    flow.ctx.save_session(session, {proof.MARKER: proof.tag(flow, ledger)})
    record.update(status='completed', sessionSummary=deepcopy(flow.sessions[session]), sessionSha256=v.digest(flow.ctx.session(session)))
    adaptive()._save(flow, plan)
    return record


def replay(flow, plan, extension, group):
    ledger = check(flow, plan, extension, group)
    if not ledger['requests'] or ledger['requests'][-1]['status'] != 'completed':
        return None
    record = ledger['requests'][-1]
    if 'evidenceFrames' not in record or 'verificationKeys' not in record:
        return None
    return adaptive().outcome(flow, plan, extension, group, record)


def recover(flow, plan, extension, group):
    from desktop_name_assertion_runtime import _frame, _target_group
    target = group['targetEpisode']
    parent, raw = parent_result(flow, plan, extension, group)
    ledgers = extension.setdefault(KEY, {})
    if str(target) not in ledgers:
        ledgers[str(target)] = {**identity(extension, parent, raw), 'requests': []}
        adaptive()._save(flow, plan)
    ledger = check(flow, plan, extension, group, recover=True)
    if ledger['requests']:
        record = ledger['requests'][-1]
        intent = _intent(record)
    else:
        nav = navigation(flow, plan, target)
        base = parent['frames'] + parent.get('evidenceFrames', [])
        required_ids = {item['frameId'] for row in raw['decisions'] if row['resolution'] == 'supported'
            for key in ('nameEvidence', 'sceneEvidence') for item in row[key] if item['frameId']}
        required_times = {item['timeSeconds'] for row in raw['decisions'] if row['resolution'] == 'supported'
            for key in ('nameEvidence', 'sceneEvidence') for item in row[key] if not item['frameId']}
        required = [frame for frame in base if frame['frameId'] in required_ids or frame['episode'] == target and frame['timeSeconds'] in required_times]
        paid = [frame for frame, text, _ref, _new in adaptive().references(flow, plan, extension)
            if text['visibleTexts'] and abs(frame['episode'] - target) <= 2]
        paid.sort(key=lambda row: (abs(row['episode'] - target), row['episode'], row['timeSeconds']))
        neighbor = [_frame(flow, row['episode'], row['timeSeconds']) for row in nav]
        target_frames = [frame for frame in base if frame['episode'] == target]
        selected, seen = [], set()
        for frame in required + target_frames[:2] + paid[:6] + neighbor + target_frames[2:] + base:
            key = names.frame_key(frame)
            if key not in seen:
                selected.append(frame)
                seen.add(key)
                if len(selected) == 24:
                    break
        if any(names.frame_key(frame) not in seen for frame in required):
            raise proof.invalid('姓名发现附件上限不能容纳冻结位置原图')
        frames = adaptive()._materialize(flow, selected)
        intent = {'kind': 'video', 'requestProtocol': PROTOCOL, 'targetEpisode': target, 'mode': 'video',
            'group': _target_group(plan, group, frames), 'frames': frames, 'sourceFrames': deepcopy(selected),
            'nameTexts': adaptive().verified_texts(flow, plan, extension, frames), 'parentSource': binding(parent),
            'parentDecision': deepcopy(raw), 'priorDecision': None, 'navigation': nav}
        record = None
    while record is None or record['status'] == 'failed':
        if record is not None:
            actual = proof.source(flow, ledger, record)
            if len(ledger['requests']) >= 3 or not native_transport_failure(
                    RunnerError(record.get('errorCode', 'MODEL_ERROR'), ''), actual).get('retryableTransport'):
                raise ValueError('姓名发现传输预算耗尽或不可重试')
        try:
            record = _call(flow, plan, extension, ledger, intent)
        except RunnerError:
            if not ledger['requests'] or ledger['requests'][-1]['status'] != 'failed':
                raise
            record = ledger['requests'][-1]
    check(flow, plan, extension, group)
    return adaptive()._complete(flow, plan, extension, group, record)[1]
