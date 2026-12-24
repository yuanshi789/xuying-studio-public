"""One bounded, same-video source patch before final timed-fact validation.

Primary raw is immutable. Only exact sentinels and unique subtitle pointer
projections are deterministic. Every substantive correction comes from one
Gemini source call with exact JSON target, media window and immutable hashes.
No model review of generated prose, no old workflow and no content retry loop.
"""
from __future__ import annotations
from copy import deepcopy
import json
import hashlib
import math
import re

import timed_native_evidence as timed
import validation as v
import source_identity_reconciliation as identity_reconciliation
import native_cast_index as cast_index
import source_quality_guard as quality
import local_source_topology as topology

PROFILE = 'timed-source-field-repair-addressed-bounded-v8'
PATCH_KIND = 'timed_source_field_patch'
PERSON_VALUE_KEYS = {'name', 'nameStatus', 'nameEvidence', 'aliases', 'role'}
PARTICIPANT_FIELDS = ('personIds', 'visiblePersonIds', 'mentionedPersonIds', 'speakerId')
UNKNOWN_SENTINELS = {'未知', 'unknown', 'Unknown', 'UNKNOWN', 'N/A', 'n/a', '未命名'}
POINTER_RE = re.compile(r'^(?:(subtitle|speech|visual)\s*(?:at\s*)?)?(\d{1,3}):(\d{2}(?:\.\d+)?)(?:\s*(subtitle|speech|visual))?$', re.I)
DOC_MARKERS = ('路引', '文书', '证件', '身份证', '护照', '伪造', '假身份', 'travel permit', 'passport', 'document name')
GRAPHIC_MARKERS = ('字牌', '字幕', '字卡', '文字', '姓名', 'written', 'caption', 'graphic', 'label')
SELF_NAME_MARKERS = ('我叫', '我是', '我的名字', '在下', '名字是')


class RepairError(v.InvalidOutput):
    pass


def _need(condition, message):
    if not condition:
        raise RepairError(message)


def _index(rows, label):
    result = {}
    for row in rows:
        _need(row['id'].strip() and row['id'] not in result, label + '编号为空或重复，不能补丁重建拓扑')
        result[row['id']] = row
    return result


def _seconds(text):
    match = POINTER_RE.fullmatch(text.strip())
    if match is None:
        return None
    return 60 * int(match.group(2)) + float(match.group(3))


def _window(rows, duration):
    return (min(row['start'] for row in rows), max(row['end'] for row in rows)) if rows else (0, duration)


def _typed_structure(raw, video):
    """Check only source binding, closed typed fields and unique addresses."""
    _need(type(video['durationSeconds']) in (int, float) and math.isfinite(video['durationSeconds'])
          and video['durationSeconds'] > 0 and re.fullmatch(r'[a-f0-9]{64}', video['sha256']) is not None,
          '源补证缺少实际原MP4时长或SHA绑定')
    v.conform(raw, timed.schema(video))
    _need(raw['episode'] == video['episode'], '源观察集号与原视频不同')
    people, scenes, events, evidence = (_index(raw[key], key) for key in ('persons', 'scenes', 'events', 'evidence'))
    return people, scenes, events, evidence


def _structure(raw, video):
    """Check addressable source topology; finite media time defects are scoped."""
    people, scenes, events, evidence = _typed_structure(raw, video)
    _need(bool(scenes) and bool(events) and raw['ending'].strip(), '缺少场景、剧情或结尾，不能用字段补丁重做全集')
    for row in list(events.values()) + list(evidence.values()):
        scene = scenes.get(row['sceneId'])
        _need(scene is not None, '源字段补丁不能改变场景编号拓扑')
    for event in events.values():
        _need(event['action'].strip() and len(set(event['subjects'])) == len(event['subjects']) and set(event['subjects']) <= set(people), '源事件行动或人物拓扑无效')
    for proof in evidence.values():
        _need(len(set(proof['personIds'])) == len(proof['personIds']) and
              all(isinstance(pid, str) and pid.strip() for pid in proof['personIds']), '源证据人物编号格式无效')
        _need(proof['observation'].strip() and not proof['text'] if proof['kind'] == 'visual' else proof['text'].strip(), '源证据缺少原话/画面或混淆证据类型')
    for person in people.values():
        _need(person['role'].strip() and all(alias.strip() for alias in person['aliases']), '源人物身份为空或别名有空项')
        _need(len({r['personId'] for r in person['relations']}) == len(person['relations']), '同人物关系目标重复，无法确定字段补丁地址')
        _need(all(r['personId'] in people and r['relationship'].strip() for r in person['relations']), '源关系人物拓扑无效')
    _need(all(note.strip() for note in raw['notes']), '源备注有空项')
    return people, scenes, events, evidence


def _valid_time(row, duration):
    return 0 <= row['start'] <= row['end'] <= duration


def _legal_window(start, end, duration):
    # This chooses an authorization window, never edits or rescales source time.
    return (start, end) if 0 <= start <= end <= duration else (0, duration)


def _time_issues(raw, video, scenes):
    issues = []
    duration = video['durationSeconds']
    for kind, rows in (('scene', raw['scenes']), ('event', raw['events']),
                       ('evidence', raw['evidence']), ('request', raw['evidenceRequests'])):
        for row in rows:
            reasons = []
            if not _valid_time(row, duration):
                reasons.append('原时间不在真实MP4的0起媒体范围内，或起止次序倒置')
            scene = scenes.get(row.get('sceneId'))
            if scene is not None and not scene['start'] <= row['start'] <= row['end'] <= scene['end']:
                reasons.append('原时间未落在所绑定场景时段内')
            if not reasons:
                continue
            start, end = ((scene['start'], scene['end']) if scene is not None
                          and _valid_time(scene, duration) else (0, duration))
            issues.append(_issue(kind, row['id'], 'mediaTime', '；'.join(reasons)
                + '；必须由同一原MP4回看确定，不能钳制、缩放或删除原记录', start, end,
                metadata={'originalStart': row['start'], 'originalEnd': row['end'],
                    'originalRowSha256': v.digest(row), 'videoSha256': video['sha256'],
                    'durationSeconds': duration, 'correctableFields': ['start', 'end']}))
    return issues


def _scene_time_dependency_issues(raw, issues, video):
    """Ask the source model for a complete same-video time dependency packet.

    A legal child timestamp may become invalid after its parent scene moves.
    Select those dependent questions before the one source call; never move,
    clamp, rescale or derive a row's time from the parent or another row.
    """
    roots = {issue['targetId']: issue for issue in issues
             if issue['targetKind'] == 'scene' and issue['field'] == 'mediaTime'}
    if not roots:
        return
    duration = video['durationSeconds']
    events = _index(raw['events'], '事件')
    bound_rows = {}
    for kind, rows in (('event', raw['events']), ('evidence', raw['evidence'])):
        for row in rows:
            if row['sceneId'] in roots:
                bound_rows[(kind, row['id'])] = (row['sceneId'], row)
    # Requests have no sceneId. Only an explicit scene/event target supplies
    # an unambiguous parent; do not guess from time overlap or a person's ID.
    for row in raw['evidenceRequests']:
        scene_id = (row['targetId'] if row['targetKind'] == 'scene' else
                    events[row['targetId']]['sceneId']
                    if row['targetKind'] == 'event' and row['targetId'] in events else None)
        if scene_id in roots:
            bound_rows[('request', row['id'])] = (scene_id, row)
    for (kind, target), (scene_id, row) in bound_rows.items():
        identity = (kind, target, 'mediaTime')
        if not any(tuple(issue[key] for key in ('targetKind', 'targetId', 'field')) == identity
                   for issue in issues):
            issues.append(_issue(*identity,
                '父场景媒体时间正在同片补证；本从属记录时段也须模型逐项明确保持或修正，不能沿用旧场景范围或由程序搬动时间。',
                0, duration, metadata={'originalStart': row['start'], 'originalEnd': row['end'],
                    'originalRowSha256': v.digest(row), 'videoSha256': video['sha256'],
                    'durationSeconds': duration, 'correctableFields': ['start', 'end']}))
    # Already-authorized facts may use corrected child evidence outside their
    # old span. Expand only those same-scene questions to the bound MP4, keeping
    # field/target permissions and the original suggested window intact.
    for issue in issues:
        pair = (issue['targetKind'], issue['targetId'])
        scene_id = (issue['targetId'] if issue['targetKind'] == 'scene'
                    and issue['targetId'] in roots else bound_rows.get(pair, (None,))[0])
        if scene_id is None:
            continue
        metadata = issue['metadata']
        metadata['sceneTimeDependency'] = True
        metadata['parentSceneId'] = scene_id
        metadata['parentSceneIssueId'] = roots[scene_id]['id']
        metadata['sameVideoTimeReviewRequired'] = True
        metadata.setdefault('primarySuggestedWindow', {'start': issue['start'], 'end': issue['end']})
        issue['start'], issue['end'] = 0, duration


def _supports_name(person, proof, *, status=None):
    name, status = person['name'], status or person['nameStatus']
    if not name or person['id'] not in proof['personIds']:
        return False
    spoken_binding = (person['id'] in proof['mentionedPersonIds'] or
        (proof['speakerId'] == person['id'] and any(marker + name in proof['text']
         for marker in SELF_NAME_MARKERS)))
    if status == 'spoken_only':
        return proof['kind'] == 'speech' and name in proof['text'] and spoken_binding
    if status == 'visible_spelling':
        return ((proof['kind'] == 'subtitle' and name in proof['text'] and spoken_binding) or
                (proof['kind'] == 'visual' and name in proof['observation'] and
                 person['id'] in proof['visiblePersonIds'] and
                 any(word in proof['observation'].lower() for word in GRAPHIC_MARKERS)))
    return False


def _bound_name(person, evidence):
    if person['nameStatus'] == 'unknown':
        return not person['name']
    proof_text = person['nameEvidence']
    # A bare evidence ID or time pointer is not a quote. A quote must contain
    # exact original spelling AND be a substring of same-person source material.
    if not proof_text.strip() or person['name'] not in proof_text or proof_text.strip() in evidence or _seconds(proof_text) is not None:
        return False
    return any(_supports_name(person, proof) and proof_text.strip() in
               (proof['text'] if proof['kind'] != 'visual' else proof['observation'])
               for proof in evidence.values())


def _issue(kind, target, field, reason, start, end, *, blocking=True, metadata=None):
    identity = {'targetKind': kind, 'targetId': target, 'field': field}
    metadata = deepcopy(metadata or {})
    if kind == 'evidence' and field in PARTICIPANT_FIELDS:
        metadata['correctableFields'] = list(PARTICIPANT_FIELDS)
    return {'id': 'src-' + v.digest(identity)[:20], **identity, 'reason': reason,
            'start': start, 'end': end, 'blocking': blocking, 'metadata': metadata}


CONSISTENCY_FIELDS = ('subjects', 'speakerId', 'speechMode', 'action', 'cause', 'result')
CONSISTENCY_PROFILE = 'same-source-explicit-dependent-facts-v1'
QUOTE_BINDING = 'same-speaker-full-action-restatement-v1'
GRAPHIC_BINDING = 'character_name_card'


def _consistency_schema(people, *, allow_annotations=False, allow_local_declarations=False):
    person = {'type': 'string', 'enum': list(people)} if people and not allow_local_declarations else v.TEXT
    result = v.obj({'subjects': v.arr(person), 'speakerId': v.TEXT,
        'speechMode': {'type': 'string', 'enum': list(timed.SPEECH_MODES)},
        'action': v.TEXT, 'cause': v.TEXT, 'result': v.TEXT,
        'subjectEvidence': v.arr(v.obj({'personId': person,
            'role': {'type': 'string', 'enum': ['speaker', 'visible_actor', 'mentioned_actor', 'affected']},
            'sourceQuote': v.TEXT, 'factQuote': v.TEXT, 'evidenceIds': v.arr(v.TEXT)}))})
    if allow_annotations:
        result['properties']['subjectEvidence']['items']['properties']['quoteBinding'] = {'type': 'string', 'const': QUOTE_BINDING}
    return result


def _graphic_schema():
    return v.obj({'kind': {'type': 'string', 'const': GRAPHIC_BINDING},
        'personId': v.TEXT, 'evidenceId': v.TEXT, 'quote': v.TEXT})


def _graphic_candidates(person, proofs):
    """Eligible spans only; the program never decides that a card names a person."""
    if person['nameStatus'] != 'visible_spelling' or not person['name'] or not person['nameEvidence'].strip():
        return []
    result = []
    for proof in proofs:
        if (proof['kind'] not in ('subtitle', 'visual') or proof['speechMode'] != 'none'
                or proof['speakerId'] or person['id'] not in proof['personIds']
                or person['id'] not in proof['visiblePersonIds']):
            continue
        material = proof['text'] if proof['kind'] == 'subtitle' else proof['observation']
        if (person['name'] in material and person['nameEvidence'].strip() in material
                and not any(marker in material.lower() for marker in DOC_MARKERS)):
            result.append({'kind': GRAPHIC_BINDING, 'personId': person['id'],
                'evidenceId': proof['id'], 'quote': material})
    return result


def _graphic_bound_name(person, proofs, annotation):
    if annotation is None:
        return False
    v.conform(annotation, _graphic_schema())
    _need(annotation in _graphic_candidates(person, proofs),
        '姓名字牌标注须绑定目标本人可见、无发话的本次完整原字证据，不能由普通对白或背景人物推名')
    return True


def _speaker_restatement(claim, value, proofs):
    """A narrow exact-span envelope, not programmatic semantic inference."""
    pid = claim['personId']
    return (claim['role'] == 'speaker' and pid == value['speakerId']
        and value['speechMode'] != 'none' and bool(value['action'].strip())
        and claim['factQuote'] == value['action']
        and any(proof['id'] in claim['evidenceIds']
            and proof['kind'] in ('subtitle', 'speech')
            and proof['speakerId'] == pid and proof['speechMode'] == value['speechMode']
            and len(proof['text'].strip()) >= 2 and claim['sourceQuote'] == proof['text']
            for proof in proofs))


def _register_dependency_issue(issues, dependency):
    identity = tuple(dependency[key] for key in ('targetKind', 'targetId', 'field'))
    previous = next((row for row in issues if tuple(row[key] for key in ('targetKind', 'targetId', 'field')) == identity), None)
    if previous is None:
        issues.append(dependency)
        return
    for key in ('dependentEventIds', 'dependentSourceEvidenceIds', 'originalAttributionPersonIds'):
        if key in dependency['metadata']:
            previous['metadata'][key] = sorted(set(previous['metadata'].get(key, [])) | set(dependency['metadata'][key]))
    for key in ('consistencyProfile', 'causalDependency'):
        if key in dependency['metadata']:
            previous['metadata'][key] = dependency['metadata'][key]
    previous['start'] = min(previous['start'], dependency['start'])
    previous['end'] = max(previous['end'], dependency['end'])


def _dependent_fact_issues(projected, issues, video):
    """Authorize dependency checks, never choose a person or rewrite a fact.

    Only source rows with an attribution defect and their exact consumers are
    considered. Extra causal/ending consumers are selected by the old speaker's
    literal name in the same scene; this selects questions, not factual answers.
    """
    events = _index(projected['events'], '事件')
    evidence = _index(projected['evidence'], '证据')
    people = _index(projected['persons'], '人物')
    direct = {}
    for issue in list(issues):
        if issue['targetKind'] == 'evidence' and issue['field'] in PARTICIPANT_FIELDS:
            proof = evidence[issue['targetId']]
            for event in events.values():
                if proof['id'] in event['evidenceIds']:
                    direct.setdefault(event['id'], set()).add(proof['id'])
        elif issue['targetKind'] == 'event' and issue['field'] in ('speakerId', 'mode'):
            event = events[issue['targetId']]
            direct.setdefault(event['id'], set()).update(event['evidenceIds'])
    for event_id, root_ids in direct.items():
        event = events[event_id]
        metadata = {'consistencyProfile': CONSISTENCY_PROFILE,
            'dependentSourceEvidenceIds': sorted(root_ids),
            'originalAttributionPersonIds': sorted({event['speakerId'], *(evidence[eid]['speakerId'] for eid in root_ids if eid in evidence)} - {''}),
            'originalEventSha256': v.digest(event),
            'correctableFields': list(CONSISTENCY_FIELDS),
            'explicitDependentFactAnswerRequired': True}
        identity = ('event', event_id, 'sourceConsistency')
        if not any((row['targetKind'], row['targetId'], row['field']) == identity for row in issues):
            issues.append(_issue(*identity,
                '所引来源的人物/发话归属有缺陷；同次补证明确核清本事件subjects、speakerId、speechMode、action、cause、result。每个已知subjects给直接行动/受影响证据，只有背景可见不能证明其行动；未知主体保留空subjects/空speaker并用不编身份的措辞。不可只改speaker而让旧主体、行动或因果继续承载错误归属。',
                *_legal_window(event['start'], event['end'], video['durationSeconds']), metadata=metadata))
        names = {people[pid]['name'] for pid in
            {event['speakerId'], *(evidence[eid]['speakerId'] for eid in root_ids if eid in evidence)}
            if pid in people and people[pid]['name']}
        for consumer in events.values():
            identity = ('event', consumer['id'], 'cause')
            if (consumer['id'] in direct or consumer['sceneId'] != event['sceneId']
                    or consumer['end'] < event['start'] or not consumer['cause'].strip()
                    or not any(name in consumer['cause'] for name in names)):
                continue
            _register_dependency_issue(issues, _issue(*identity,
                '本原因文字使用了正在补证的前置事件人物；同次回看来源、保持或修正因果，未知就撤回未证实原因，不按旧姓名推归属。',
                *_legal_window(min(event['start'], consumer['start']), consumer['end'], video['durationSeconds']),
                metadata={'consistencyProfile': CONSISTENCY_PROFILE, 'dependentEventIds': [event_id],
                    'dependentSourceEvidenceIds': sorted(root_ids),
                    'originalAttributionPersonIds': metadata['originalAttributionPersonIds'], 'causalDependency': True,
                    'originalValueSha256': v.digest(consumer['cause'])}))
        tail = max(0, video['durationSeconds'] - 15)
        identity = ('ending', 'ending', 'ending')
        if event['end'] >= tail and any(name in projected['ending'] for name in names):
            _register_dependency_issue(issues, _issue(*identity,
                '结尾仍引用正在补证的片尾人物归属；同次回看片尾，保持或修正结尾及其直接来源，不能继续采用已失去依据的旧主体。',
                tail, video['durationSeconds'], metadata={'consistencyProfile': CONSISTENCY_PROFILE,
                    'dependentEventIds': [event_id], 'dependentSourceEvidenceIds': sorted(root_ids),
                    'originalAttributionPersonIds': metadata['originalAttributionPersonIds'],
                    'originalValueSha256': v.digest(projected['ending'])}))


def _check_dependent_named_claim(text, issue, proofs, people):
    """Reject old named attributions without explicit typed source support.

    A known person merely visible in the corrected participant packet cannot
    prove that this person spoke, acted or caused a result. No replacement name
    is chosen here; the source model can supply direct proof or remain unknown.
    """
    for pid in issue.get('metadata', {}).get('originalAttributionPersonIds', []):
        person = people.get(pid)
        if person is None or not person['name'] or person['name'] not in text:
            continue
        _need(any((proof['speakerId'] == pid and proof['kind'] in ('subtitle', 'speech'))
            or (person['name'] in (proof['observation'] if proof['kind'] == 'visual' else proof['text'])
                and (pid in proof['mentionedPersonIds'] or
                     proof['kind'] == 'visual' and pid in proof['visiblePersonIds']))
            for proof in proofs),
            '修订来源中的旧姓名归属缺直接行动/原话依据，不能让背景可见者继续承担事件、因果或结尾')


def _validate_subject_claim(claim, value, proofs):
    """Validate one original direct subject proof without selecting or changing it."""
    indexed = {row['id']: row for row in proofs}
    pid, refs = claim['personId'], claim['evidenceIds']
    _need(refs and len(refs) == len(set(refs)) and set(refs) <= set(indexed), '同步主体证明未绑定本次同源证据')
    _need(len(claim['sourceQuote'].strip()) >= 2 and len(claim['factQuote'].strip()) >= 2
        and any(claim['factQuote'] in value[key] for key in ('action', 'cause', 'result')),
        '主体事实摘句须来自本事件修订后的行动、因果或结果')
    restatement = claim.get('quoteBinding') == QUOTE_BINDING
    if restatement:
        _need(_speaker_restatement(claim, value, proofs),
            '转述格式桥仅允许同发话者同模式的完整原话与完整原行动，不能改变人物或使用背景证据')
    supported = False
    for eid in refs:
        proof = indexed[eid]
        material = proof['observation'] if proof['kind'] == 'visual' else proof['text']
        if claim['sourceQuote'] not in material or (not restatement and claim['factQuote'] not in claim['sourceQuote']):
            continue
        if claim['role'] == 'speaker':
            supported |= proof['kind'] in ('subtitle', 'speech') and proof['speakerId'] == pid
        elif claim['role'] == 'visible_actor':
            supported |= proof['kind'] == 'visual' and pid in proof['visiblePersonIds']
        elif claim['role'] in ('mentioned_actor', 'affected'):
            supported |= pid in proof['mentionedPersonIds'] or (proof['kind'] == 'visual' and pid in proof['visiblePersonIds'])
    _need(supported, '同步主体只能由直接行动/受影响原话或观察证明，不能把背景可见者当发话者或行动者')


def _apply_consistency(event, value, proofs, people, explicit_speaker=None, original_event=None):
    v.conform(value, _consistency_schema(people, allow_annotations=True))
    ids = value['subjects']
    _need(len(ids) == len(set(ids)) and set(ids) <= set(people), '同步事实主体含重复或未知编号')
    _need(value['action'].strip() and (not value['speakerId'] or value['speakerId'] in people), '同步事实行动或发话者无效')
    if explicit_speaker is not None:
        _need(value['speakerId'] == explicit_speaker, '同步事实包与同次显式发话者回答冲突')
    speech = [row for row in proofs if row['kind'] in ('subtitle', 'speech')]
    if value['speechMode'] != 'none':
        _need(any(row['speakerId'] == value['speakerId'] and row['speechMode'] == value['speechMode'] for row in speech),
            '同步发话/旁白模式缺少同主体同模式的原声/字幕')
    else:
        _need(not value['speakerId'], '无发话模式不能携带发话者')
    claims = value['subjectEvidence']
    _need(len(claims) == len(ids) and {row['personId'] for row in claims} == set(ids),
        '同步事实每个已知主体必须独立给行动/受影响证明，未知不能由程序补人')
    for claim in claims:
        _validate_subject_claim(claim, value, proofs)
    before = {key: deepcopy((original_event or event)[key]) for key in CONSISTENCY_FIELDS}
    event.update({key: deepcopy(value[key]) for key in CONSISTENCY_FIELDS})
    return {'profile': CONSISTENCY_PROFILE, 'targetKind': 'event', 'targetId': event['id'],
        'fields': list(CONSISTENCY_FIELDS), 'before': before,
        'after': {key: deepcopy(event[key]) for key in CONSISTENCY_FIELDS},
        'subjectEvidence': deepcopy(claims), 'evidenceIds': [row['id'] for row in proofs],
        'beforeSha256': v.digest(before), 'afterSha256': v.digest({key: event[key] for key in CONSISTENCY_FIELDS}),
        'performedBy': 'source_model_patch', 'programInferredFacts': False}


def prepare(raw, video, cast=None, prior_sources=None):
    people, scenes, events, evidence = _structure(raw, video)
    duration = video['durationSeconds']
    projected, projections = deepcopy(raw), []
    issues = _time_issues(raw, video, scenes)
    projected_people = _index(projected['persons'], '人物')
    for person in projected['persons']:
        if person['nameStatus'] == 'unknown' and person['name'] in UNKNOWN_SENTINELS:
            projections.append({'targetKind': 'person', 'targetId': person['id'], 'field': 'name',
                                'before': person['name'], 'after': '', 'reason': 'exact unknown sentinel'})
            person['name'] = ''
        if person['nameStatus'] == 'visible_spelling' and not _bound_name(person, evidence):
            pointer, point = person['nameEvidence'].strip(), _seconds(person['nameEvidence'])
            # Only a recognized bare ID/time pointer can be expanded. No
            # free-text claim is automatically upgraded into source evidence.
            candidates = [proof for proof in evidence.values() if proof['kind'] == 'subtitle' and _supports_name(person, proof)
                          and (proof['id'] == pointer or point is not None and proof['start'] <= point <= proof['end'])]
            if len(candidates) == 1:
                proof = candidates[0]
                projections.append({'targetKind': 'person', 'targetId': person['id'], 'field': 'nameEvidence',
                                    'before': person['nameEvidence'], 'after': proof['text'],
                                    'evidenceId': proof['id'], 'reason': 'unique same-person subtitle pointer'})
                person['nameEvidence'] = proof['text']
    # Explicit none/no-speech has no person attribution and can be normalized.
    for kind, rows in (('evidence', projected['evidence']), ('event', projected['events'])):
        for row in rows:
            if row['speakerId'] == 'none' and row['speechMode'] == 'none' and (kind != 'evidence' or row['kind'] == 'visual'):
                projections.append({'targetKind': kind, 'targetId': row['id'], 'field': 'speakerId',
                                    'before': 'none', 'after': '', 'reason': 'explicit no-speech sentinel'})
                row['speakerId'] = ''
    for person in projected['persons']:
        candidates = [proof for proof in evidence.values() if person['id'] in proof['personIds'] and
                      (person['name'] and (person['name'] in proof['text'] or person['name'] in proof['observation']))]
        start, end = _legal_window(*_window(candidates, duration), duration)
        doc_sources = [proof for proof in candidates if proof['kind'] == 'visual' and
                       any(word in proof['observation'].lower() for word in DOC_MARKERS)]
        doc_name = any(word in person['nameEvidence'].lower() for word in DOC_MARKERS)
        if person['name'] and (doc_sources or doc_name):
            issues.append(_issue('person', person['id'], 'identity', '文书标注姓名/假身份与真人姓名、别名归属需原片确定，不能自动合并',
                                 *_legal_window(*_window(doc_sources or candidates, duration), duration)))
        elif not _bound_name(person, evidence):
            issues.append(_issue('person', person['id'], 'name', '姓名来源未绑定同人物原句，或可见姓名与speech证据错配', start, end))
        for relation in person['relations']:
            refs = relation['evidenceIds']
            if not refs or len(set(refs)) != len(refs) or not set(refs) <= set(evidence) or not any(
                    {person['id'], relation['personId']} <= set(evidence[eid]['personIds']) for eid in refs if eid in evidence):
                issues.append(_issue('relation', person['id'] + '->' + relation['personId'], 'relationship',
                                     '关系缺少同时绑定双方的本集证据，不能由称谓/身份推断', 0, duration))
    if cast is not None:
        for pid, reason in cast_index.identity_issues(projected, cast):
            proofs = [row for row in projected['evidence'] if pid in row['visiblePersonIds']]
            issues.append(_issue('person', pid, 'referenceMatch', reason, *_legal_window(*_window(proofs, duration), duration)))
    for row in projected['evidence']:
        for field in ('visiblePersonIds', 'mentionedPersonIds'):
            if len(set(row[field])) != len(row[field]) or not set(row[field]) <= set(row['personIds']):
                issues.append(_issue('evidence', row['id'], field, '画面可见/话中被提及归属与参与者矛盾，须同片回看', *_legal_window(row['start'], row['end'], duration)))
        invalid_people = [pid for pid in row['personIds'] if pid not in people]
        if invalid_people:
            issues.append(_issue('evidence', row['id'], 'personIds',
                                 '证据人物归属含不存在编号，需同片回看纠正', *_legal_window(row['start'], row['end'], duration),
                                 metadata={'invalidPersonIds': invalid_people}))
        if row['speakerId'] and row['speakerId'] not in people:
            issues.append(_issue('evidence', row['id'], 'speakerId', '证据发话者编号不属于本集人物', *_legal_window(row['start'], row['end'], duration)))
        elif row['speakerId'] and row['kind'] in ('speech', 'subtitle') and row['speakerId'] not in row['personIds']:
            issues.append(_issue('evidence', row['id'], 'speakerId', '原声/字幕发话者不在总参与者集合，须回看；旁白发话者不要求画面可见', *_legal_window(row['start'], row['end'], duration)))
    for event in projected['events']:
        refs = event['evidenceIds']
        if not refs or len(set(refs)) != len(refs) or not set(refs) <= set(evidence) or any(
                evidence[eid]['sceneId'] != event['sceneId'] or evidence[eid]['end'] < event['start'] or evidence[eid]['start'] > event['end'] for eid in refs if eid in evidence):
            issues.append(_issue('event', event['id'], 'evidenceIds', '事件缺少同场景且时间相交的来源证据', *_legal_window(event['start'], event['end'], duration)))
        if event['mode'] != scenes[event['sceneId']]['mode']:
            issues.append(_issue('event', event['id'], 'mode', '事件与场景回忆/当前归属矛盾', *_legal_window(event['start'], event['end'], duration)))
        speech_refs = [evidence[eid] for eid in refs if eid in evidence and evidence[eid]['kind'] in ('speech', 'subtitle')]
        if event['speakerId'] and (event['speakerId'] not in people or not speech_refs or not any(
                proof['speakerId'] == event['speakerId'] for proof in speech_refs)):
            issues.append(_issue('event', event['id'], 'speakerId', '事件发话者与来源原声/字幕绑定不一致', *_legal_window(event['start'], event['end'], duration)))
    if not projected['endingEvidenceIds'] or not set(projected['endingEvidenceIds']) <= set(evidence):
        issues.append(_issue('ending', 'ending', 'ending', '结尾没有有效片尾证据', max(0, duration - 15), duration))
    seen_requests = set()
    for request in projected['evidenceRequests']:
        _need(request['id'].strip() and request['id'] not in seen_requests and request['reason'].strip(), '补证请求编号或理由无效')
        seen_requests.add(request['id'])
        original_request = deepcopy(request)
        try:
            normalized, normalization_reason = timed.normalize_unknown_person_request(request, projected)
        except v.InvalidOutput as error:
            raise RepairError(str(error)) from error
        if normalization_reason:
            request.update(normalized)
            projections.append({'targetKind': 'request', 'targetId': request['id'], 'field': 'field',
                'before': original_request, 'after': deepcopy(request), 'reason': normalization_reason})
        _need(timed.REQUEST_FIELDS[request['field']] == request['targetKind'],
              '补证请求targetKind与field不一致：' + request['id'] + '/' + request['targetKind'] + '/' + request['field'])
        targets = {'person': people, 'event': events, 'scene': scenes, 'ending': {'ending': True}}
        _need(request['targetId'] in targets[request['targetKind']], '补证请求目标不在本集')
        field = {'name_spelling': 'name', 'speaker': 'speakerId', 'scene_mode': 'mode'}.get(request['field'], request['field'])
        identity = (request['targetKind'], request['targetId'], field)
        if not any((issue['targetKind'], issue['targetId'], issue['field']) == identity for issue in issues):
            metadata = {'originalRequestId': request['id']}
            if normalization_reason:
                metadata.update(originalRequest=original_request, normalizationReason=normalization_reason)
            issues.append(_issue(*identity, request['reason'], *_legal_window(request['start'], request['end'], duration),
                                 blocking=request['field'] != 'name_spelling', metadata=metadata))
        if request['field'] == 'speaker':
            # A primary attribution doubt covers the event AND its cited
            # source attribution. Requesting only the event would leave the
            # old source rows contradicting the corrected writer view.
            event = events[request['targetId']]
            for eid in event['evidenceIds']:
                proof = evidence.get(eid)
                if proof is None or proof['kind'] not in ('speech', 'subtitle'):
                    continue
                start, end = max(request['start'], proof['start']), min(request['end'], proof['end'])
                if start > end or not _valid_time(request, duration) or not _valid_time(proof, duration):
                    start, end = 0, duration
                proof_identity = ('evidence', eid, 'speakerId')
                if not any((issue['targetKind'], issue['targetId'], issue['field']) == proof_identity for issue in issues):
                    issues.append(_issue(*proof_identity, request['reason'], start, end,
                        metadata={'originalRequestId': request['id'], 'sourceEventId': event['id']}))
    # The primary name evidence may have a bad or narrowly drawn timestamp.
    # Search the same bound MP4 for this person's spelling, never another
    # episode. The typed same-person proof requirements remain unchanged.
    for issue in issues:
        if issue['targetKind'] == 'person' and issue['field'] in ('name', 'identity'):
            issue['metadata']['primarySuggestedWindow'] = {'start': issue['start'], 'end': issue['end']}
            issue['metadata']['sameVideoNameSearch'] = True
            issue['start'], issue['end'] = 0, duration
        if (issue['targetKind'] == 'event' and issue['field'] == 'cause'
                and not events[issue['targetId']]['cause'].strip()):
            # A blank cause asserts no current causal fact. An unanswered
            # future motivation must remain an unknown request, not block
            # accurate observations or induce the model to invent an answer.
            issue['blocking'] = False
            issue['metadata']['unknownCauseRetained'] = True
    # A participant correction may change a source speaker. Authorize the
    # dependent event answer before the same bounded model call, rather than
    # deriving or silently copying a speaker into the event afterward.
    for issue in list(issues):
        if issue['targetKind'] != 'evidence' or issue['field'] not in PARTICIPANT_FIELDS:
            continue
        proof = evidence[issue['targetId']]
        if proof['kind'] not in ('speech', 'subtitle'):
            continue
        for event in projected['events']:
            identity = ('event', event['id'], 'speakerId')
            if proof['id'] not in event['evidenceIds'] or any(
                    (row['targetKind'], row['targetId'], row['field']) == identity for row in issues):
                continue
            issues.append(_issue(*identity,
                '所引原声/字幕参与者正在补证；同片明确保持或修正本事件实际发话者，不得程序派生；无法识别时明确返回空字符串。',
                *_legal_window(event['start'], event['end'], duration),
                metadata={'dependentParticipantEvidenceId': proof['id'],
                          'explicitSpeakerAnswerRequired': True}))
    for issue in quality.source_issues(projected, video, prior_sources or {}):
        identity = (issue['targetKind'], issue['targetId'], issue['field'])
        if not any((row['targetKind'], row['targetId'], row['field']) == identity for row in issues):
            issues.append(deepcopy(issue))
    # A cross-scene/cross-mode overlap cannot be repaired by changing only the
    # event's interpreted fields: the final event.evidenceIds must explicitly
    # select the source rows that survive the same-source validator. Register a
    # paired blocking evidenceIds answer while retaining sourceConsistency for
    # the model's action/cause/result attribution decision. The model must
    # return complete immutable evidence rows; the existing evidenceIds merge
    # branch then replaces the event reference set atomically.
    overlap_classification = 'cross_scene_cross_mode_evidence_time_overlap'
    for consistency in list(issues):
        if (consistency['targetKind'], consistency['field']) != ('event', 'sourceConsistency'):
            continue
        metadata = consistency.get('metadata', {})
        if metadata.get('classification') != overlap_classification:
            continue
        identity = ('event', consistency['targetId'], 'evidenceIds')
        if any((row['targetKind'], row['targetId'], row['field']) == identity for row in issues):
            continue
        event = events[consistency['targetId']]
        paired_metadata = {
            'classification': overlap_classification,
            'consistencyProfile': metadata.get('consistencyProfile'),
            'conflictingEvidence': deepcopy(metadata.get('conflictingEvidence', [])),
            'conflictingEvidenceIds': deepcopy(metadata.get('conflictingEvidenceIds', [])),
            'conflictingSceneIds': deepcopy(metadata.get('conflictingSceneIds', [])),
            'conflictingSceneModes': deepcopy(metadata.get('conflictingSceneModes', [])),
            'overlapWindows': deepcopy(metadata.get('overlapWindows', [])),
            'allowedOriginalEvidenceIds': sorted(set(event['evidenceIds'])),
            'explicitEvidenceSelectionRequired': True,
            'noProgrammaticEvidenceSelection': True,
            'originalEventSHA256': v.digest(event),
            'correctableFields': ['evidenceIds'],
        }
        issues.append(_issue(*identity,
            '跨场景跨模式时间重叠必须由模型从同场景原证据中显式选择最终evidenceIds；程序不替换、删选或推断证据。',
            *_legal_window(event['start'], event['end'], duration), metadata=paired_metadata))
    for local_issue in topology.risks(projected, video):
        issues.append(deepcopy(local_issue))
        for eid in local_issue['metadata']['speechEvidenceIds']:
            proof = evidence[eid]
            identity = ('evidence', eid, 'speakerId')
            if not any((i['targetKind'], i['targetId'], i['field']) == identity for i in issues):
                issues.append(_issue(*identity, '同次核清本句实际本地发话者，完整参与者包必须与localSpeakerIdentity分组一致，不能改原字或将可识别发话者置空。',
                    *_legal_window(proof['start'], proof['end'], duration),
                    metadata={'localTopologyIssueId': local_issue['id']}))
        for event_id in local_issue['metadata']['consumerEventIds']:
            event = events[event_id]
            identity = ('event', event_id, 'speakerId')
            if not any((i['targetKind'], i['targetId'], i['field']) == identity for i in issues):
                issues.append(_issue(*identity, '本事件消费正在核清的本地对白；同次明确事件主要发话者，与localSpeakerIdentity分组和sourceConsistency一致，不能由程序派生。',
                    *_legal_window(event['start'], event['end'], duration),
                    metadata={'localTopologyIssueId': local_issue['id'], 'explicitSpeakerAnswerRequired': True}))
        if local_issue['metadata']['consumerEnding']:
            refs = [evidence[eid] for eid in projected['endingEvidenceIds']]
            _register_dependency_issue(issues, _issue('ending', 'ending', 'ending',
                '片尾引用正在核清的本地人物对白；模型同次明确保持或修正结尾，不保留旧的人物聚合，也不按人物数量编新剧情。',
                min(r['start'] for r in refs), max(r['end'] for r in refs),
                metadata={'consistencyProfile': CONSISTENCY_PROFILE,
                    'localTopologyIssueId': local_issue['id'],
                    'dependentSourceEvidenceIds': local_issue['metadata']['speechEvidenceIds'],
                    'originalValueSha256': v.digest(projected['ending'])}))
    _dependent_fact_issues(projected, issues, video)
    _scene_time_dependency_issues(raw, issues, video)
    issues.sort(key=lambda issue: issue['id'])
    return {'profile': PROFILE, 'episode': raw['episode'], 'videoSha256': video.get('sha256'),
            'durationSeconds': duration,
            'sourceRawSha256': v.digest(raw), 'projectedSha256': v.digest(projected), 'projected': projected,
            'projectionLog': projections, 'issues': issues, 'issueSetSha256': v.digest(issues)}


def structure_only(raw, video):
    """Validate only closed typed JSON, source identity and unique addresses.

    This is intentionally weaker than ``validate_final``: it permits source
    field defects so the one bounded Gemini patch can see them instead of the
    old validator terminating before the supplement stage.
    """
    _typed_structure(raw, video)
    return deepcopy(raw)


def patch_schema(contract, video):
    people = [person['id'] for person in contract['projected']['persons']]
    local_declarations = bool(topology.topology_issues(contract))
    person_id = {'type': 'string', 'enum': people} if people and not local_declarations else v.TEXT
    answers = {}
    for issue in contract['issues']:
        kind, field = issue['targetKind'], issue['field']
        if field == topology.FIELD:
            value = topology.schema()
        elif field == 'mediaTime':
            position = {'type': 'number', 'minimum': issue['start'], 'maximum': issue['end']}
            value = v.obj({'start': position, 'end': position})
        elif kind == 'person' and field == 'referenceMatch':
            value = cast_index.reference_schema()
        elif kind == 'person':
            value = v.obj({'name': v.TEXT, 'nameStatus': {'type': 'string', 'enum': ['visible_spelling', 'spoken_only', 'unknown']},
                'nameEvidence': v.TEXT, 'aliases': v.arr(v.TEXT), 'role': v.TEXT})
        elif kind == 'relation':
            value = v.obj({'action': {'type': 'string', 'enum': ['replace', 'withdraw']},
                'relationship': v.TEXT, 'reason': v.TEXT})
        elif kind == 'evidence' and field in PARTICIPANT_FIELDS:
            value = v.obj({key: person_id if key == 'speakerId' else v.arr(person_id) for key in PARTICIPANT_FIELDS})
            # A provider probe rejects this variant's empty-string enum.
            # Avoid that wire constraint without weakening the typed
            # result: _apply_participants still requires an empty
            # no-speaker value or a known person in the closed participant set.
            value['properties']['speakerId'] = {**v.TEXT,
                'description': '实际发话者的本集人物ID；无发话者用空字符串。非空ID须属于personIds及本集人物，不能用none或未知编号。'}
        elif kind == 'event' and field == 'sourceConsistency':
            value = _consistency_schema(people, allow_local_declarations=local_declarations)
        elif field == 'speakerId':
            value = {**v.TEXT, 'description': '本集实际发话者人物ID；原片无法识别发话者时用空字符串，并引用明确speakerId为空的同源原声/字幕证据。'}
        elif field == 'evidenceIds': value = v.arr(v.TEXT)
        elif field == 'mode': value = {'type': 'string', 'enum': list(timed.MODES)}
        else: value = v.TEXT
        answer = v.obj({'resolved': v.BOOLEAN, 'value': value,
            'evidence': v.arr(timed.evidence_schema(video, start=issue['start'], end=issue['end'])),
            'notes': v.arr(v.TEXT)})
        # Unresolved answers omit a typed value instead of filling a fake one.
        answer['required'] = ['resolved', 'evidence', 'notes']
        answers[issue['id']] = answer
    return v.obj({'kind': {'type': 'string', 'enum': [PATCH_KIND]}, 'episode': v.INTEGER,
                  'sourceRawSha256': v.TEXT, 'issueSetSha256': v.TEXT,
                  'answers': v.obj(answers)})


def _participant_packet_key(value, people):
    """Compare only the three typed ID sets; never rewrite a model packet.

    Attribution lists are unordered, but unknown IDs, duplicates, the speaker
    and every other source field remain factual constraints. Closure is checked
    by its existing owned validator, so this comparison does not union people
    or suppress the bounded redundant-total correction.
    """
    if not isinstance(value, dict) or set(value) != set(PARTICIPANT_FIELDS):
        _fail('证据参与者比较须为完整四项typed包', 'participant_fact_invalid')
    known = set(people)
    lists = []
    for field in PARTICIPANT_FIELDS[:-1]:
        ids = value[field]
        if (not _string_list(ids) or len(ids) != len(set(ids)) or not set(ids) <= known):
            _fail('证据参与者比较含未知、重复或非法人物ID', 'participant_fact_invalid')
        lists.append(tuple(sorted(ids)))
    speaker = value['speakerId']
    if not isinstance(speaker, str) or (speaker and speaker not in known):
        _fail('证据参与者比较的发话者不是合法人物ID', 'participant_fact_invalid')
    return (*lists, speaker)


def _same_participant_packet(left, right, people):
    return _participant_packet_key(left, people) == _participant_packet_key(right, people)


def _same_authorized_evidence(left, right, people):
    """Retain exact JSON types outside the explicitly unordered ID lists."""
    left_packet = {key: left[key] for key in PARTICIPANT_FIELDS}
    right_packet = {key: right[key] for key in PARTICIPANT_FIELDS}
    return (_same_participant_packet(left_packet, right_packet, people)
        and v.digest({key: value for key, value in left.items() if key not in PARTICIPANT_FIELDS})
            == v.digest({key: value for key, value in right.items() if key not in PARTICIPANT_FIELDS}))


def _proof_window_authorization(contract, issue, proof, immutable_rows,
                                final_rows, events, *, error_message):
    """Retain a linked existing row's complete, source-bound media span.

    New observations still require complete containment in the issue window.
    Only an exact existing row, already linked by this immutable contract to
    the addressed event, can straddle its boundary. No time, text, participant,
    event or model answer is changed; all later source validators still run.
    """
    if issue['start'] <= proof['start'] <= proof['end'] <= issue['end']:
        return None
    _need(contract['projectedSha256'] == v.digest(contract['projected'])
          and contract['issueSetSha256'] == v.digest(contract['issues'])
          and any(row == issue for row in contract['issues']), error_message)
    original_event = next((row for row in contract['projected']['events']
        if issue['targetKind'] == 'event' and row['id'] == issue['targetId']), None)
    event = events.get(issue['targetId']) if original_event is not None else None
    proof_id = proof['id']
    original = immutable_rows.get(proof_id)
    authorized = final_rows.get(proof_id)
    linked = set((original_event or {}).get('evidenceIds', []))
    linked.update(issue.get('metadata', {}).get('dependentSourceEvidenceIds', []))
    duration = contract['durationSeconds']
    _need(original is not None and authorized is not None
          and proof_id in linked and event is not None
          and proof['sceneId'] == original['sceneId'] == event['sceneId']
              == original_event['sceneId']
          and v.digest(original) == v.digest(next((row
              for row in contract['projected']['evidence'] if row['id'] == proof_id), None))
          and v.digest(proof) == v.digest(authorized)
          and type(proof['start']) in (int, float) and math.isfinite(proof['start'])
          and type(proof['end']) in (int, float) and math.isfinite(proof['end'])
          and 0 <= proof['start'] <= proof['end'] <= duration
          and 0 <= event['start'] <= event['end'] <= duration
          and not (proof['end'] < event['start'] or proof['start'] > event['end']),
          error_message)
    return {'profile': 'contract-linked-existing-evidence-span-v1',
        'issueId': issue['id'], 'targetId': event['id'], 'evidenceId': proof_id,
        'issueSetSha256': contract['issueSetSha256'],
        'projectedSha256': contract['projectedSha256'],
        'originalRowSha256': v.digest(original), 'authorizedRowSha256': v.digest(proof),
        'issueWindow': {'start': issue['start'], 'end': issue['end']},
        'existingEvidenceSpan': {'start': proof['start'], 'end': proof['end']},
        'videoSha256': contract['videoSha256'], 'durationSeconds': duration,
        'programInferredFacts': False, 'sourceRowsChanged': False}


def _apply_participants(target, value, proofs, people):
    """Copy an explicit same-source model bundle; never union inferred people."""
    _need(isinstance(value, dict) and set(value) == set(PARTICIPANT_FIELDS), '证据参与者补丁必须完整返回四项typed包')
    for field in PARTICIPANT_FIELDS[:-1]:
        ids = value[field]
        _need(isinstance(ids, list) and len(ids) == len(set(ids)) and set(ids) <= set(people), '证据参与者包含未知或重复人物')
    _need(set(value['visiblePersonIds']) <= set(value['personIds']) and
        set(value['mentionedPersonIds']) <= set(value['personIds']) and
        (not value['speakerId'] or value['speakerId'] in value['personIds']), '证据typed参与者包不闭合，不能程序补人')
    same_source_fields = ('sceneId', 'start', 'end', 'kind', 'speechMode', 'text', 'observation')
    matched = [proof for proof in proofs
        if v.digest({key: proof[key] for key in same_source_fields})
            == v.digest({key: target[key] for key in same_source_fields})
        and _same_participant_packet({key: proof[key] for key in PARTICIPANT_FIELDS}, value, people)]
    _need(matched, '参与者typed包须有同场景/原时段/原话/观察的新证据完整支持，不能拼接或猜测')
    before = {key: deepcopy(target[key]) for key in PARTICIPANT_FIELDS}
    target.update(deepcopy(value))
    return {'targetEvidenceId': target['id'], 'before': before, 'after': deepcopy(value),
        'sourceEvidenceIds': [proof['id'] for proof in matched], 'performedBy': 'source_model_patch'}


def _validate_participant_speaker_consistency(result, target_id, speaker_overrides=None):
    """A participant patch cannot silently rewrite an event's speaker.

    The event attribution and its speech/subtitle evidence are separate typed
    facts.  If a participant bundle changes the evidence speaker, the same
    source repair must also contain an explicit event speaker answer; otherwise
    reject the candidate instead of letting ``programValidationPassed`` hide a
    contradiction.
    """
    people = _index(result['persons'], '人物')
    evidence = _index(result['evidence'], '证据')
    events = _index(result['events'], '事件')
    speaker_overrides = speaker_overrides or {}
    for event in events.values():
        if target_id not in event['evidenceIds']:
            continue
        refs = [evidence[eid] for eid in event['evidenceIds'] if eid in evidence]
        speech_refs = [row for row in refs if row['kind'] in ('speech', 'subtitle')]
        speaker = speaker_overrides.get(event['id'], event['speakerId'])
        # One event can cite a narrator and another person's dialogue. The
        # event's attributed speaker needs its own matching source, not sole
        # ownership of every cited line. Check only events affected by this
        # participant correction; never rewrite their speaker automatically.
        # Empty event speakers represent physical actions or an explicitly
        # unknown speech subject. Supporting narration/dialogue does not turn
        # either into an attributed speaker; retain the source's empty value.
        if speaker and not any(row['speakerId'] == speaker for row in speech_refs):
            raise v.InvalidOutput('参与者补证后事件发话者与原声/字幕证据不一致：' + event['id'])
        if speaker and speaker not in people:
            raise v.InvalidOutput('参与者补证后事件发话者不属于本集人物：' + event['id'])


def validate_final(facts, video, cast=None, graphic_name_bindings=None):
    timed.validate(facts, video)
    _structure(facts, video)
    people, evidence = _index(facts['persons'], '人物'), _index(facts['evidence'], '证据')
    for person in people.values():
        _need(_bound_name(person, evidence) or _graphic_bound_name(person, list(evidence.values()),
            (graphic_name_bindings or {}).get(person['id'])), '姓名原字/原声没有同人物及正确来源类型的绑定')
    if cast is not None:
        cast_index.validate_matches(facts, cast)
    quality.validate_source_consequences(facts, video)
    return deepcopy(facts)


def _merge(raw, contract, patch, video, cast=None):
    identity_reconciliation.validate_contract(contract)
    v.conform(patch, _validation_patch_schema(contract, video))
    _need(contract['sourceRawSha256'] == v.digest(raw) and contract['projectedSha256'] == v.digest(contract['projected']), '源补丁上下文或原raw哈希被修改')
    _need(patch['kind'] == PATCH_KIND and patch['episode'] == raw['episode'] == video['episode'], '源补丁类型或集号不同')
    _need(patch['sourceRawSha256'] == contract['sourceRawSha256'] and patch['issueSetSha256'] == contract['issueSetSha256'] == v.digest(contract['issues']), '源补丁未绑定本次raw与缺陷集合')
    _need(contract['videoSha256'] == video['sha256'] and contract['durationSeconds'] == video['durationSeconds'], '源补丁原MP4或真实媒体范围被修改')
    issues = {row['id']: row for row in contract['issues']}
    answers = [{'issueId': issue['id'], **patch['answers'][issue['id']]} for issue in contract['issues']]
    submitted = [answer['issueId'] for answer in answers]
    _need(len(submitted) == len(set(submitted)) == len(issues) and set(submitted) == set(issues), '一次补证必须回答每项且不得增删缺陷')
    participant_values = {}
    for answer in answers:
        issue = issues[answer['issueId']]
        if issue['targetKind'] != 'evidence' or issue['field'] not in PARTICIPANT_FIELDS or not answer['resolved']:
            continue
        value_hash = _participant_packet_key(answer.get('value'), topology.declarations(contract, patch['answers']))
        previous = participant_values.setdefault(issue['targetId'], value_hash)
        _need(previous == value_hash, '同一证据的多个参与者问题必须返回相同typed包，不能按回答顺序覆盖矛盾')
    # A bundle and an independently requested scalar are two explicit
    # answers to the same fact. They must agree before any mutation; answer
    # order never chooses the winning actor, action, cause or result.
    for answer in answers:
        issue = issues[answer['issueId']]
        if not answer['resolved'] or issue['field'] != 'sourceConsistency':
            continue
        for other in answers:
            other_issue = issues[other['issueId']]
            if (other['resolved'] and other_issue['targetKind'] == 'event'
                    and other_issue['targetId'] == issue['targetId']
                    and other_issue['field'] in CONSISTENCY_FIELDS):
                _need(answer['value'][other_issue['field']] == other['value'],
                    '同步事实包与同次单字段事实回答冲突，不能按回答次序选值')
    result = deepcopy(contract['projected'])
    declared_people = topology.declarations(contract, patch['answers'])
    result['persons'] = list(declared_people.values())
    people, scenes, events, evidence = (_index(result[key], key) for key in ('persons', 'scenes', 'events', 'evidence'))
    # Preserve the projected rows. A same-patch citation can use an explicitly
    # authorized final row, but never a stale or partially corrected version.
    # Compute that row independently of answer order; raw stays immutable and
    # every correction must still pass its own evidence checks below.
    immutable_evidence = {row['id']: deepcopy(row) for row in contract['projected']['evidence']}
    unresolved, applied, withdrawals, name_corrections, time_corrections, participant_corrections = [], [], [], [], [], []
    reference_canonicalizations, consistency_corrections = [], []
    graphic_name_bindings, graphic_name_receipts = {}, []
    local_topology_receipts = []
    speaker_overrides = {issues[answer['issueId']]['targetId']: answer['value']
        for answer in answers if answer.get('resolved') is True
        and issues[answer['issueId']]['targetKind'] == 'event'
        and issues[answer['issueId']]['field'] == 'speakerId'}
    # Isolated candidate: resolved full bundles explicitly answer speakerId.
    # Existing scalar/bundle agreement and all later proof guards are retained.
    speaker_overrides.update({issues[answer['issueId']]['targetId']: answer['value']['speakerId']
        for answer in answers if answer.get('resolved') is True
        and issues[answer['issueId']]['targetKind'] == 'event'
        and issues[answer['issueId']]['field'] == 'sourceConsistency'})
    # Apply only model-returned scalar time edits first so proofs are checked
    # against all corrected scene spans, independent of answer ordering.
    targets = {'scene': scenes, 'event': events, 'evidence': evidence,
               'request': _index(result['evidenceRequests'], '补证请求')}
    for answer in answers:
        issue = issues[answer['issueId']]
        if issue['field'] != 'mediaTime' or answer['resolved'] is not True:
            continue
        update = answer.get('value')
        v.conform(update, v.obj({'start': v.NUMBER, 'end': v.NUMBER}))
        timed._time(update, video['durationSeconds'])
        _need(issue['start'] <= update['start'] <= update['end'] <= issue['end'], '媒体时间修正超出实际合法授权范围')
        target = targets[issue['targetKind']][issue['targetId']]
        raw_key = {'scene': 'scenes', 'event': 'events', 'evidence': 'evidence', 'request': 'evidenceRequests'}[issue['targetKind']]
        original_target = next(row for row in raw[raw_key] if row['id'] == issue['targetId'])
        _need(v.digest(original_target) == issue['metadata']['originalRowSha256'], '媒体时间目标与原row绑定不同')
        before = {'start': target['start'], 'end': target['end']}
        target.update(update)
        # Evidence indexes share the original result rows; no factual text or
        # identifier is replaced, and the immutable raw is never edited.
        time_corrections.append({'issueId': issue['id'], 'targetKind': issue['targetKind'],
            'targetId': issue['targetId'], 'before': before, 'after': deepcopy(update),
            'videoSha256': video['sha256'], 'durationSeconds': video['durationSeconds'],
            'sourceWindow': {'start': issue['start'], 'end': issue['end']},
            'sourceEvidenceIds': [proof['id'] for proof in answer['evidence']],
            'performedBy': 'source_model_patch', 'factualDeletion': False})
    mutated_evidence_ids = {
        issues[answer['issueId']]['targetId']
        for answer in answers
        if answer['resolved'] is True
        and issues[answer['issueId']]['targetKind'] == 'evidence'
        and issues[answer['issueId']]['field'] in ('mediaTime', *PARTICIPANT_FIELDS)
    }
    authorized_evidence = deepcopy(immutable_evidence)
    authorized_issue_ids = {}
    for answer in answers:
        issue = issues[answer['issueId']]
        if answer['resolved'] is not True or issue['targetKind'] != 'evidence':
            continue
        if issue['field'] not in ('mediaTime', *PARTICIPANT_FIELDS):
            continue
        _need('value' in answer, '已解决补证必须提供typed字段值和新来源证据')
        target_id = issue['targetId']
        authorized_evidence[target_id].update(deepcopy(answer['value']))
        authorized_issue_ids.setdefault(target_id, []).append(issue['id'])
    authorized_references = []
    existing_span_authorizations = []
    for answer in answers:
        issue = issues[answer['issueId']]
        _need(all(note.strip() for note in answer['notes']), '源补丁备注不能为空')
        result['notes'].extend(answer['notes'])
        if answer['resolved'] is not True:
            _need('value' not in answer and not answer['evidence'], '未解决补证不能携带猜测值或证据')
            unresolved.append(issue['id'])
            result['notes'].append('一次源补证仍未确定：' + issue['reason'])
            continue
        _need('value' in answer and answer['evidence'], '已解决补证必须提供typed字段值和新来源证据')
        if isinstance(answer['value'], str):
            explicit_unknown_speaker = (issue['targetKind'] == 'event' and issue['field'] == 'speakerId'
                                        and answer['value'] == '')
            explicit_unknown_cause = (issue['targetKind'] == 'event' and issue['field'] == 'cause'
                and answer['value'] == '' and (issue.get('metadata', {}).get('causalDependency')
                    or (issue.get('metadata', {}).get('classification')
                        == 'critical_consequence_missing_same_event_evidence'
                        and bool(answer['notes']))))
            _need(answer['value'].strip() or explicit_unknown_speaker or explicit_unknown_cause, '已解决补证字符串值不能为空')
        proofs = answer['evidence']
        answer_evidence_ids = set()
        for proof in proofs:
            # A source answer may cite an existing evidence row when the
            # row is already the exact media/text/participant fact needed by
            # the correction (for example a nameRelation, event evidenceIds
            # or referenceMatch visualEvidenceIds).  The model must send the
            # complete row because the patch schema remains typed; accepting
            # the ID alone would make it impossible to prove that the cited
            # row was not silently changed.  Existing rows are immutable and
            # are never appended a second time to the candidate evidence.
            _need(proof['id'].strip(), '补证证据编号不能为空')
            _need(proof['id'] not in answer_evidence_ids, '同一补证回答不能重复引用同一证据编号')
            span_authorization = _proof_window_authorization(contract, issue, proof,
                immutable_evidence, authorized_evidence, events,
                error_message='补证超出授权媒体时段')
            if span_authorization is not None:
                existing_span_authorizations.append(span_authorization)
            existing = evidence.get(proof['id'])
            if existing is not None:
                if proof['id'] in immutable_evidence:
                    if proof['id'] in mutated_evidence_ids:
                        _need(_same_authorized_evidence(proof, authorized_evidence[proof['id']], people),
                              '本次补丁修改的原证据只能引用全部显式授权修正后的同一完整行，不能引用陈旧行、部分修正或未授权事实')
                        # Validation uses the model's explicit final row even
                        # before its own answer is processed. The entire merge
                        # remains atomic: a later unsupported correction fails
                        # the transaction and no candidate is returned.
                        timed.validate_evidence(proof, video, people, scenes)
                        authorized_references.append({'issueId': issue['id'],
                            'evidenceId': proof['id'],
                            'authorizedIssueIds': sorted(authorized_issue_ids[proof['id']]),
                            'originalRowSha256': v.digest(immutable_evidence[proof['id']]),
                            'correctedRowSha256': v.digest(proof),
                            'performedBy': 'source_model_patch'})
                    else:
                        _need(proof == immutable_evidence[proof['id']],
                              '已有evidence只能逐字段原样引用，不能修改时间、原话、观察或人物参与者')
                        _need(existing == immutable_evidence[proof['id']],
                              '已有evidence已被本次补丁修改，不能以原编号继续引用')
                        timed.validate_evidence(existing, video, people, scenes)
                else:
                    _need(proof == existing,
                          '已有evidence只能逐字段原样引用，不能修改时间、原话、观察或人物参与者')
                    timed.validate_evidence(existing, video, people, scenes)
            else:
                timed.validate_evidence(proof, video, people, scenes)
                evidence[proof['id']] = deepcopy(proof)
                result['evidence'].append(deepcopy(proof))
            answer_evidence_ids.add(proof['id'])
        target, field, value = issue['targetId'], issue['field'], answer['value']
        if field == topology.FIELD:
            local_topology_receipts.append(topology.validate_answer(issue, value, proofs,
                contract['projected'], authorized_evidence, people, patch['answers'], contract))
        elif field == 'mediaTime':
            target_row = targets[issue['targetKind']][target]
            _need(all(not (proof['end'] < target_row['start'] or proof['start'] > target_row['end']) for proof in proofs), '媒体时间补证与纠正目标时段不相交')
            if issue['targetKind'] == 'event':
                _need(all(proof['sceneId'] == target_row['sceneId'] for proof in proofs), '事件时间补证不是同一场景来源')
            elif issue['targetKind'] == 'scene':
                _need(all(proof['sceneId'] == target for proof in proofs), '场景时间补证不是该场景来源')
        elif issue['targetKind'] == 'person' and field == 'referenceMatch':
            update = value
            v.conform(update, cast_index.reference_schema())
            if update['status'] == 'matched':
                _need(set(update['visualEvidenceIds']) <= {proof['id'] for proof in proofs}, '跨集匹配补证必须引用本次新画面证明')
            people[target]['referenceMatch'] = deepcopy(update)
        elif issue['targetKind'] == 'person':
            update = value
            _need(isinstance(update, dict) and set(update) == PERSON_VALUE_KEYS, '人物补丁字段不在授权范围')
            v.conform(update, v.obj({'name': v.TEXT, 'nameStatus': {'type': 'string', 'enum': ['visible_spelling', 'spoken_only', 'unknown']},
                                    'nameEvidence': v.TEXT, 'aliases': v.arr(v.TEXT), 'role': v.TEXT}))
            person = people[target]
            if field != 'identity':
                _need(update['aliases'] == person['aliases'] and update['role'] == person['role'], '普通姓名补证不能改身份或别名')
            candidate = {**person, **update}
            graphic = answer.get('graphicNameProof')
            graphic_bound = _graphic_bound_name(candidate, proofs, graphic) if graphic is not None else False
            identity_withdrawal = identity_reconciliation.validate_identity_withdrawal(
                issue, update, proofs, person, answer['notes'])
            _need(identity_withdrawal or update['name'] and update['nameStatus'] != 'unknown' and
                (_bound_name(candidate, {p['id']: p for p in proofs}) or graphic_bound), '人物补证缺少姓名与同人物原文支持，不能清空为通过')
            _need(update['role'].strip() and all(alias.strip() for alias in update['aliases']), '人物身份/别名无效')
            if update['name'] != person['name'] and not identity_withdrawal:
                _need(update['nameStatus'] == 'visible_spelling' and (graphic_bound or any(
                    _supports_name(candidate, proof, status='visible_spelling') for proof in proofs)),
                    '纠正姓名原字必须有同personId字幕或明确姓名字牌，不能仅原声猜字或跨人物重命名')
                name_corrections.append({'targetPersonId': target, 'oldName': person['name'],
                    'newName': update['name'], 'newNameStatus': update['nameStatus'],
                    'evidenceIds': [proof['id'] for proof in proofs], 'issueId': issue['id']})
            person.update(deepcopy(update))
            if graphic_bound:
                graphic_name_bindings[target] = deepcopy(graphic)
                graphic_name_receipts.append({'issueId': issue['id'], 'annotation': deepcopy(graphic),
                    'annotationSha256': v.digest(graphic), 'personSha256': v.digest(person),
                    'evidenceRowSha256': v.digest(next(p for p in proofs if p['id'] == graphic['evidenceId'])),
                    'performedBy': 'source_model_annotation', 'programInferredName': False})
        elif issue['targetKind'] == 'relation':
            owner, other = target.split('->', 1)
            relation = next(row for row in people[owner]['relations'] if row['personId'] == other)
            decision = value
            v.conform(decision, v.obj({'action': {'type': 'string', 'enum': ['replace', 'withdraw']},
                                      'relationship': v.TEXT, 'reason': v.TEXT}))
            _need(decision['reason'].strip(), '关系纠错必须说明原片依据和理由')
            if decision['action'] == 'withdraw':
                _need(not decision['relationship'], '撤回错误关系不能携带新关系主张')
                _need(any({owner, other} & set(proof['personIds']) for proof in proofs),
                      '关系撤回必须有相关人物的同片时段证据，不能只给无关证据')
                withdrawals.append({'issueId': issue['id'], 'ownerPersonId': owner, 'targetPersonId': other,
                    'oldRelationship': relation['relationship'], 'oldEvidenceIds': deepcopy(relation['evidenceIds']),
                    'reason': decision['reason'], 'sourceWindow': {'start': issue['start'], 'end': issue['end']},
                    'sourceEvidenceIds': [proof['id'] for proof in proofs], 'action': 'withdraw_unsupported_relation_claim',
                    'factualDeletion': False, 'performedBy': 'source_model_patch'})
                # The primary raw and its old evidence stay immutable. Only
                # the exact model-authorized relationship claim is withdrawn
                # from the writer's interpreted-source view.
                people[owner]['relations'].remove(relation)
            else:
                _need(decision['relationship'].strip() and any({owner, other} <= set(proof['personIds']) for proof in proofs),
                      '关系替换必须有非空新关系及双方同片证据')
                relation.update(relationship=decision['relationship'], evidenceIds=[proof['id'] for proof in proofs])
        elif issue['targetKind'] == 'event':
            event = events[target]
            causal_dependency = field == 'cause' and issue.get('metadata', {}).get('causalDependency')
            _need(all(proof['sceneId'] == event['sceneId'] and (causal_dependency or not (proof['end'] < event['start'] or proof['start'] > event['end'])) for proof in proofs), '事件补证未绑定同场景行动')
            if field == 'sourceConsistency':
                for text_field in ('action', 'cause', 'result'):
                    _check_dependent_named_claim(value[text_field], issue, proofs, people)
                correction = _apply_consistency(event, value, proofs, people, speaker_overrides.get(target),
                    next(row for row in contract['projected']['events'] if row['id'] == target))
                correction['issueId'] = issue['id']
                consistency_corrections.append(correction)
            elif field == 'speakerId':
                _need((not value or value in people) and any(proof['speakerId'] == value and proof['kind'] in ('speech', 'subtitle') for proof in proofs), '发话者缺少对应原声/字幕')
                event['speakerId'] = value
            elif field in ('cause', 'action', 'result'):
                if issue.get('metadata', {}).get('consistencyProfile'):
                    _check_dependent_named_claim(value, issue, proofs, people)
                    consistency_corrections.append({'profile': CONSISTENCY_PROFILE,
                        'targetKind': 'event', 'targetId': target, 'fields': [field],
                        'before': {field: event[field]}, 'after': {field: value}, 'issueId': issue['id'],
                        'evidenceIds': [proof['id'] for proof in proofs],
                        'beforeSha256': v.digest({field: event[field]}), 'afterSha256': v.digest({field: value}),
                        'performedBy': 'source_model_patch', 'programInferredFacts': False})
                event[field] = value
            elif field == 'mode':
                _need(value == scenes[event['sceneId']]['mode'], '事件归属补证与场景矛盾')
                event['mode'] = value
            elif field == 'evidenceIds':
                expected = [proof['id'] for proof in proofs]
                _need(_string_list(value) and len(value) == len(set(value))
                    and len(expected) == len(set(expected)) and set(value) == set(expected),
                    '事件证据typed值须无重复且与本次证明编号集合完全一致')
                # Evidence reference order is not plot chronology. Preserve
                # the raw model value hash and normalize only this ID list.
                if value != expected:
                    reference_canonicalizations.append({'targetKind': 'event', 'targetId': target,
                        'field': 'evidenceIds', 'before': deepcopy(value), 'after': deepcopy(expected),
                        'reason': 'same evidence ID set canonical reference order',
                        'rawValueSha256': v.digest(value), 'canonicalValueSha256': v.digest(expected)})
                event['evidenceIds'] = expected
            else: raise RepairError('事件补丁字段未授权')
            in_event_proofs = [proof['id'] for proof in proofs if not (proof['end'] < event['start'] or proof['start'] > event['end'])]
            event['evidenceIds'] = list(dict.fromkeys(([] if field == 'evidenceIds' else event['evidenceIds']) + in_event_proofs))
        elif issue['targetKind'] == 'evidence':
            if field in PARTICIPANT_FIELDS:
                correction = _apply_participants(evidence[target], value, proofs, people)
                # Validate the complete interpreted source after every bundle
                # before accepting it.  This deliberately does not infer or
                # rewrite event.speakerId from the patched evidence.
                _validate_participant_speaker_consistency(result, target, speaker_overrides)
                correction['issueId'] = issue['id']
                participant_corrections.append(correction)
                next(row for row in result['evidence'] if row['id'] == target).update(deepcopy(value))
            else: raise RepairError('证据补丁字段未授权')
        elif issue['targetKind'] == 'scene':
            _need(field == 'mode' and value in timed.MODES and value != 'uncertain', '场景归属补证无效')
            scenes[target]['mode'] = value
            for event in events.values():
                if event['sceneId'] == target: event['mode'] = value
        elif issue['targetKind'] == 'ending':
            if issue.get('metadata', {}).get('consistencyProfile'):
                _check_dependent_named_claim(value, issue, proofs, people)
                consistency_corrections.append({'profile': CONSISTENCY_PROFILE,
                    'targetKind': 'ending', 'targetId': 'ending', 'fields': ['ending'],
                    'before': {'ending': result['ending']}, 'after': {'ending': value}, 'issueId': issue['id'],
                    'evidenceIds': [proof['id'] for proof in proofs],
                    'beforeSha256': v.digest({'ending': result['ending']}), 'afterSha256': v.digest({'ending': value}),
                    'performedBy': 'source_model_patch', 'programInferredFacts': False})
            result['ending'], result['endingEvidenceIds'] = value, [proof['id'] for proof in proofs]
        else: raise RepairError('源补丁目标类型未授权')
        applied.append(issue['id'])
    for answer in answers:
        issue = issues[answer['issueId']]
        if answer['resolved'] is True and issue['field'] == 'mediaTime' and issue['targetKind'] == 'evidence':
            target_row = evidence[issue['targetId']]
            # Match the final row after any separately authorized attribution
            # patch, so answer ordering cannot authorize or reject changes.
            _need(any(_same_authorized_evidence(
                      {key: value for key, value in proof.items() if key != 'id'},
                      {key: value for key, value in target_row.items() if key != 'id'}, people)
                      for proof in answer['evidence']),
                  '证据时间修正必须由新同人物/来源/原话/观察证据支持，不能偷改原事实')
    retained_requests = [deepcopy(request) for request in result['evidenceRequests'] if any(
        issue_id in unresolved and not issue['blocking']
        and issue.get('metadata', {}).get('originalRequestId') == request['id']
        for issue_id, issue in issues.items())]
    result['evidenceRequests'] = retained_requests
    result['notes'] = list(dict.fromkeys(result['notes']))
    receipt = {'profile': PROFILE, 'sourceRawSha256': contract['sourceRawSha256'], 'projectedSha256': contract['projectedSha256'],
               'issueSetSha256': contract['issueSetSha256'], 'patchSha256': v.digest(patch), 'candidateSha256': v.digest(result),
               'projectionLog': deepcopy(contract['projectionLog']) + reference_canonicalizations,
               'referenceCanonicalizations': reference_canonicalizations,
               'retainedUnknownRequests': deepcopy(retained_requests),
               'appliedIssueIds': sorted(applied), 'unresolvedIssueIds': sorted(unresolved),
               'relationshipWithdrawals': withdrawals, 'nameCorrections': name_corrections,
               'participantCorrections': participant_corrections,
               'localSpeakerIdentityCorrections': local_topology_receipts,
               'localSpeakerIdentityCorrectionsSha256': v.digest(local_topology_receipts),
               'graphicNameBindings': graphic_name_receipts,
               'graphicNameBindingsSha256': v.digest(graphic_name_receipts),
               'sourceConsistencyCorrections': consistency_corrections,
               'sourceConsistencyCorrectionsSha256': v.digest(consistency_corrections),
               'authorizedEvidenceReferences': authorized_references,
               'existingEvidenceSpanAuthorizations': existing_span_authorizations,
               'existingEvidenceSpanAuthorizationsSha256': v.digest(existing_span_authorizations),
               'timeCorrections': time_corrections, 'durationSeconds': video['durationSeconds'],
               'videoSha256': video.get('sha256'),
               'sourceSupplementCount': 1, 'modelReviewPerformed': False, 'factualAccuracyVerified': False}
    blocking = [key for key in unresolved if issues[key]['blocking']]
    if blocking:
        error = RepairError('一次源补证后仍有明确来源缺陷，禁止正文：' + ','.join(blocking))
        error.repair_receipt = {**receipt, 'programValidationPassed': False}
        raise error
    try:
        identity_receipt = identity_reconciliation.validate_closure_result(contract, patch, result)
        if identity_receipt is not None:
            receipt['sourceIdentityClosure'] = identity_receipt
        validated = validate_final(result, video, cast, graphic_name_bindings)
    except v.InvalidOutput as failure:
        error = RepairError(str(failure))
        error.repair_receipt = {**receipt, 'programValidationPassed': False}
        raise error from failure
    return validated, {**receipt, 'programValidationPassed': True}


def merge(raw, contract, patch, video, cast=None):
    try:
        return _merge(raw, contract, patch, video, cast)
    except v.InvalidOutput as failure:
        if isinstance(failure, RepairError) and getattr(failure, 'repair_receipt', None) is not None:
            raise
        error = RepairError(str(failure))
        error.repair_receipt = {'profile': PROFILE, 'sourceRawSha256': v.digest(raw),
            'issueSetSha256': contract['issueSetSha256'], 'patchSha256': v.digest(patch),
            'videoSha256': video['sha256'], 'durationSeconds': video['durationSeconds'],
            'sourceSupplementCount': 1, 'programValidationPassed': False,
            'modelReviewPerformed': False, 'factualAccuracyVerified': False}
        raise error from failure


def read_prompt(video):
    return (timed.read_prompt(video) + '\n精确例子：nameEvidence应直接摘录姓名原句，例如“我叫张三”，不要写e1或00:18。'
            'subtitle表示画面可见原字；speech仅原声，不能写visible_spelling；name未知用空串，不能写“未知”。'
            'visual无发话者speakerId=""，不能写none。文书上的姓名可能是伪造身份，不当真人姓名或别名。'
            '关系只有确证且evidenceIds有效时才记录；身份称谓不等于夫妻关系。'
            '一人对另一人说话时speakerId是说话人，personIds包含全部参与者，visiblePersonIds和mentionedPersonIds分开；'
            '旁白/内心发话者不要求画面可见，不按镜头中的人归属。'
            '回忆中受害者、加害者和当前被押者分别核清，不把衣服相似或同一镜头当同一人；身份自述是主张，文书是假名时记录文书事实。'
            '人物/旁白/内心或回忆画面归属仍不确定时，给evidenceRequests的speaker或scene_mode明确事件/场景和原片时段，'
            '即使已有暂定发话者也必须记录疑点；后续只有一次源补证，不做全文复核。'
            f"本MP4所有start/end只允许0至{video['durationSeconds']}媒体秒；不能累计剧集时长或超出片尾。"
            + quality.reader_prompt()
            + '\n本片取证先完整读字幕与原声，再按人物、动作和因果组织事件。'
            '姓名逐字核对原画面的字形及同片所有本人自称/被称呼原句，不按常见姓名、另一集观察或预期剧情改字；不同拼写先记录真实原字及疑点。'
            '涉及交易、债务或价格的比较句和紧接的回应要保留完整数额与发话者，不用省略号跳过关键条件。'
            '人物姿态、伤情或处境发生变化时，连同此前直接动作及随后反应分别记录可见主体、时段和证据；原片没显示原因就保持未知。'
            '静止血迹与血滴不写成持续流血或吐血；每个行动与后果按画面实际发生程度写，不重复概括来代替遗漏事件。')


def patch_prompt(contract, video):
    return ('只回看同一完整原MP4，一次回答全部源字段问题，不审校正文、不增模型回合。'
            'answers是以issueId为键的固定对象，每项按各自schema返回typed value，不把JSON包成字符串。'
            'resolved=true提供value与授权窗口内的证据（已有证据只能原样复用，新事实才新增证据）；resolved=false省略value、evidence=[]，原因放notes。'
            '每项evidence.start/end均受该issue的start/end限定，选择完全落在范围内的片段；证据不足则未解决，不能裁剪或编造时段。'
            'evidence数组可以完整复用合同existingEvidence中的原证据：必须逐字段原样复制整条对象（尤其id、start/end、原话/观察、personIds、visiblePersonIds、mentionedPersonIds、speakerId），不能只改id或任何参与者字段；同一回答内同一id只能出现一次。复用证据不会再次追加，也不视为新证据。唯一例外：本次answers已明确授权修改某原证据的时间或完整参与者包时，所有回答可引用该同id的全部授权修正后的同一完整行；各处必须完全一致，不能引用旧行、部分修正或改原话、观察、类型和场景等未授权事实。修正回答本身也必须提供此同源完整证据，整体失败则任何引用都不生效。'
            'value中的referenceMatch.visualEvidenceIds、nameRelation.evidenceIds、event.evidenceIds等可引用这些已有id；只要引用已有id，evidence中仍须带对应原样对象。需要新证明时使用新id和完整typed证据，不能用已有id伪造新事实。'
            'mediaTime只改start/end，保持原记录编号、原话、观察和人物归属；新同源证明必须完整支持更正，不缩放、不钳制、不删事实。'
            'referenceMatch按schema返回，可附nameRelation。visualEvidenceIds每项只引用kind="visual"且目标人物在visiblePersonIds中的本集画面证据；subtitle/speech即使列有可见人物，也不能放入该数组。原证据只有subtitle/speech时，回看片段另建新id的visual证据，不能改原证据kind。nameRelation.evidenceIds另引用姓名原句，不与外观引用混用。'
            'nameRelation.evidenceIds可引用本集已有或新增原文证据，不能把索引字卡当本集姓名。'
            '证据参与者修复value完整返回personIds/visiblePersonIds/mentionedPersonIds/speakerId，须由同场景、原时段、原话/观察的新证据完整支持；不能只改子集而遗漏总参与者，也不能拼接或补猜人物。'
            '人物姓名保留原字和本片依据；仅可见字幕或明确姓名字牌能纠正姓名原字，不能仅原声猜字。普通姓名问题不改角色/别名。'
            '证据分支：visual必须text=""、speakerId=""、speechMode="none"，姓名字牌原字放observation；subtitle/speech的原句放text，visible_spelling不能引用speech。'
            '关系value为action/relationship/reason：原片确证用replace；原无依据主张可withdraw并说明证据，不能删真实剧情。'
            '发话者与旁白/内心主体分清，未知身份只保留未知，不借后集或通过稿猜测。原raw不变，不改未授权字段。'
            '\n合同：' + json.dumps({'episode': contract['episode'], 'videoSHA256': video['sha256'], 'durationSeconds': video['durationSeconds'],
                'sourceRawSha256': contract['sourceRawSha256'], 'issueSetSha256': contract['issueSetSha256'],
                'issues': contract['issues'], 'persons': contract['projected']['persons'], 'scenes': contract['projected']['scenes'],
                'events': contract['projected']['events'], 'existingEvidence': contract['projected']['evidence'],
                'evidenceRequests': contract['projected']['evidenceRequests']}, ensure_ascii=False, separators=(',', ':')))


collect_repairs = prepare


# Isolated ID-reference adapter appended to the frozen r7 validator. The
# baseline functions are saved before the public entry points are overridden.
_legacy_merge = merge
_legacy_patch_schema = patch_schema
PROFILE = PROFILE + "+id-reference-source-patch-v1"
PROTOCOL = "id-reference-source-patch-v1"
ANSWER_KEYS = {"resolved", "value", "existingEvidenceIds", "newEvidence", "notes", "graphicNameProof"}
REQUIRED_ANSWER_KEYS = {"resolved", "existingEvidenceIds", "newEvidence", "notes"}
CORRECTION_PROFILE = 'explicit-participant-total-closure-correction-v1'
ANNOTATION_CORRECTION_PROFILE = 'source-proof-format-annotation-correction-v1'
UNRESOLVED_CORRECTION_PROFILE = 'unresolved-source-reference-clearing-correction-v1'
SUBJECT_SELECTION_PROFILE = 'same-source-duplicate-subject-proof-selection-v1'
CITATION_COMPLETION_PROFILE = 'owned-source-proof-completion-v1'
CITATION_COMPLETION_CATEGORY = 'source_proof_completion'
SPARSE_PROOF_PROTOCOL = 'owned-source-proof-sparse-patch-v1'
SPARSE_PROOF_KIND = 'source_proof_sparse_patch'
SPARSE_PROOF_WIRE_PROFILE = 'owned-source-proof-sparse-wire-v1'
SPARSE_PROOF_ADAPTER_PROFILE = 'source-proof-sparse-adapter-v1'
SPARSE_PROOF_EVIDENCE_PROFILE = 'source-proof-sparse-adapter-evidence-v1'

class ProtocolError(RepairError):
    """Machine-readable rejection of a patch envelope or reference shape."""

    def __init__(self, message: str, code: str = "protocol_invalid"):
        super().__init__(message)
        self.code = code
        self.recovery_category = ("source_fact_conflict" if code in {
            "conflicting_authorized_value", "conflicting_new_evidence",
            "reference_target_missing", "correction_changed_fact",
            "participant_fact_invalid",
        } else "protocol_structure")


def _fail(message: str, code: str = "protocol_invalid"):
    raise ProtocolError(message, code)


def _string_list(value, *, allow_empty=True):
    return isinstance(value, list) and (allow_empty or bool(value)) and all(
        isinstance(item, str) and item.strip() for item in value
    )


def _decision_projection(patch, edits):
    """Lock facts; only listed redundant totals and format annotations differ."""
    decision = deepcopy(patch)
    for answer in decision.get('answers', {}).values():
        # Explanatory notes may describe a representation fix. They cannot
        # change the facts, references or typed evidence locked below.
        answer.pop('notes', None)
    for edit in edits:
        answer = decision['answers'][edit['issueId']]
        if edit['field'] == 'value.personIds':
            answer['value'].pop('personIds', None)
        elif edit['field'] == 'graphicNameProof':
            answer.pop('graphicNameProof', None)
        elif edit['field'] == 'value.subjectEvidence.quoteBinding':
            answer['value']['subjectEvidence'][edit['claimIndex']].pop('quoteBinding', None)
        elif edit['field'] == 'existingEvidenceIds':
            answer.pop('existingEvidenceIds', None)
        elif edit['field'] == 'value.subjectEvidence':
            answer['value'].pop('subjectEvidence', None)
        else:
            _fail('未授权格式纠正字段', 'correction_changed_fact')
    return decision


def _participant_closure_spec(contract, patch):
    """Recognize only omissions from an explicitly typed participant total.

    No person, speaker, visible or mentioned attribution is inferred. The
    model may add to personIds only IDs it already explicitly asserted in
    its unchanged sublists/speaker. An unknown ID or conflicting packet is
    factual rejection, not a reason to spend a correction call.
    """
    people = set(topology.declarations(contract, patch['answers']))
    edits = []
    for issue in contract['issues']:
        if issue['targetKind'] != 'evidence' or issue['field'] not in PARTICIPANT_FIELDS:
            continue
        answer = patch['answers'][issue['id']]
        if answer.get('resolved') is not True:
            continue
        value = answer.get('value')
        if not isinstance(value, dict) or set(value) != set(PARTICIPANT_FIELDS):
            continue  # The existing shape validator handles this separately.
        ids_valid = all(_string_list(value[key]) and len(value[key]) == len(set(value[key]))
            and set(value[key]) <= people for key in PARTICIPANT_FIELDS[:-1])
        speaker = value['speakerId']
        if not ids_valid or not isinstance(speaker, str) or (speaker and speaker not in people):
            _fail('参与者typed值含重复或未知人物，不能作为总集合格式纠正', 'participant_fact_invalid')
        expected = list(dict.fromkeys(value['personIds'] + value['visiblePersonIds']
            + value['mentionedPersonIds'] + ([speaker] if speaker else [])))
        if set(value['personIds']) != set(expected):
            edits.append({'issueId': issue['id'], 'field': 'value.personIds',
                'originalValue': deepcopy(value['personIds']), 'requiredValue': expected,
                'lockedVisiblePersonIds': deepcopy(value['visiblePersonIds']),
                'lockedMentionedPersonIds': deepcopy(value['mentionedPersonIds']),
                'lockedSpeakerId': speaker})
    if not edits:
        return None
    return {'profile': CORRECTION_PROFILE, 'originalPatchSha256': v.digest(patch),
        'sourceRawSha256': contract['sourceRawSha256'], 'issueSetSha256': contract['issueSetSha256'],
        'correctableEdits': edits, 'factDecisionSha256': v.digest(_decision_projection(patch, edits)),
        'factsLocked': True, 'noProgramParticipantInference': True}


def _validation_patch_schema(contract, video):
    """Internal optional annotations; the initial wire schema stays frozen."""
    base = deepcopy(_legacy_patch_schema(contract, video))
    for issue in contract['issues']:
        props = base['properties']['answers']['properties'][issue['id']]['properties']
        if issue['targetKind'] == 'person' and issue['field'] in ('name', 'identity'):
            props['graphicNameProof'] = _graphic_schema()
        elif issue['targetKind'] == 'event' and issue['field'] == 'sourceConsistency':
            props['value'] = _consistency_schema(
                [p['id'] for p in contract['projected']['persons']], allow_annotations=True,
                allow_local_declarations=bool(topology.topology_issues(contract)))
    return base


def _model_final_time_views(contract, patch):
    """Read-only scene/event views of explicit model-authorized time edits.

    Validate every returned media time before any format precheck consumes it.
    This does not derive child times, mutate source rows or merge a candidate;
    the original source-bound merge and final factual validators still run.
    """
    _need(contract['projectedSha256'] == v.digest(contract['projected'])
          and contract['issueSetSha256'] == v.digest(contract['issues']),
          '只读时间验证视图须绑定原投影及授权问题集合')
    video = {'episode': contract['episode'], 'sha256': contract['videoSha256'],
        'durationSeconds': contract['durationSeconds']}
    targets = {kind: _index(deepcopy(contract['projected'][key]), key)
               for kind, key in (('scene', 'scenes'), ('event', 'events'),
                                 ('evidence', 'evidence'), ('request', 'evidenceRequests'))}
    applied = {}
    for issue in contract['issues']:
        answer = patch['answers'][issue['id']]
        if issue['field'] != 'mediaTime' or answer.get('resolved') is not True:
            continue
        value = answer.get('value')
        v.conform(value, v.obj({'start': v.NUMBER, 'end': v.NUMBER}))
        timed._time(value, video['durationSeconds'])
        _need(issue['start'] <= value['start'] <= value['end'] <= issue['end'],
              '只读时间验证视图不得超出原授权媒体范围')
        metadata = issue['metadata']
        _need(metadata['videoSha256'] == video['sha256']
              and metadata['durationSeconds'] == video['durationSeconds'],
              '只读时间验证视图不得更换原MP4或真实时长')
        identity = (issue['targetKind'], issue['targetId'])
        _need(identity[0] in targets and identity[1] in targets[identity[0]],
              '只读时间验证视图不得引入未授权来源记录')
        original = next(row for row in contract['projected'][
            {'scene': 'scenes', 'event': 'events', 'evidence': 'evidence', 'request': 'evidenceRequests'}[identity[0]]]
            if row['id'] == identity[1])
        _need(original['start'] == metadata['originalStart']
              and original['end'] == metadata['originalEnd'],
              '只读时间验证视图原时段绑定不同')
        _need(identity not in applied or applied[identity] == value,
              '只读时间验证视图同一来源记录的显式时间值矛盾')
        applied[identity] = deepcopy(value)
        targets[identity[0]][identity[1]].update(deepcopy(value))
    return targets['scene'], targets['event']


def source_answer_binding_failures(contract, patch, video):
    """Collect original authorized source failures before choosing format repair.

    This diagnostic never returns facts, changes an answer, selects a subject
    proof, or chooses between unequal model strings. A strict legal missing
    quoteBinding or redundant participant total may be tested on a temporary
    witness solely to avoid classifying a pure format issue as a fact defect.
    Final merge still requires the model's complete, unchanged valid packet.
    """
    identity_reconciliation.validate_contract(contract)
    v.conform(patch, patch_schema(contract, video))
    _need(contract['projectedSha256'] == v.digest(contract['projected'])
          and contract['issueSetSha256'] == v.digest(contract['issues'])
          and patch['sourceRawSha256'] == contract['sourceRawSha256']
          and patch['issueSetSha256'] == contract['issueSetSha256']
          and patch['episode'] == contract['episode'] == video['episode']
          and contract['videoSha256'] == video['sha256']
          and v.digest(contract['durationSeconds']) == v.digest(video['durationSeconds']),
          '来源预检须绑定原合同、原回答及同一实际MP4')
    failures = []
    def record(issue, code, detail, **extra):
        failures.append({'kind': 'source_answer_binding_failed', 'issueId': issue['id'],
            'targetKind': issue['targetKind'], 'targetId': issue['targetId'],
            'field': issue['field'], 'guardCode': code, 'detail': detail,
            'answerSha256': v.digest(patch['answers'][issue['id']]),
            'issueSha256': v.digest(issue), 'programInferredFacts': False,
            'originalAuthorizationOnly': True, **extra})
    # Report every duplicated field conflict, without treating punctuation or
    # paraphrases as interchangeable factual answers.
    for issue in contract['issues']:
        answer = patch['answers'][issue['id']]
        if issue['targetKind'] != 'event' or issue['field'] != 'sourceConsistency' or not answer['resolved']:
            continue
        for scalar in contract['issues']:
            other = patch['answers'][scalar['id']]
            if (scalar['targetKind'] == 'event' and scalar['targetId'] == issue['targetId']
                    and scalar['field'] in CONSISTENCY_FIELDS and other['resolved']
                    and v.digest(answer['value'][scalar['field']]) != v.digest(other['value'])):
                record(issue, 'duplicate_authorized_field_conflict',
                    '同一事实的同步包与单字段原答案不同，不能按次序或语义挑选',
                    conflictingIssueId=scalar['id'], conflictingField=scalar['field'],
                    bundleValueSha256=v.digest(answer['value'][scalar['field']]),
                    scalarValueSha256=v.digest(other['value']))
    immutable, final_rows, _fields, all_new = _prepare_rows(contract, patch['answers'])
    people = topology.declarations(contract, patch['answers'])
    scenes, events = _model_final_time_views(contract, patch)
    closure = _participant_closure_spec(contract, patch)
    for issue in contract['issues']:
        answer = patch['answers'][issue['id']]
        if not answer['resolved']:
            continue
        proofs = [final_rows[eid] for eid in answer['existingEvidenceIds']]
        proofs += [all_new[row['id']] for row in answer['newEvidence']]
        for proof in proofs:
            shape = deepcopy(proof)
            for edit in (closure or {}).get('correctableEdits', []):
                target = next(i['targetId'] for i in contract['issues'] if i['id'] == edit['issueId'])
                if proof['id'] == target:
                    shape['personIds'] = deepcopy(edit['requiredValue'])
            try:
                timed.validate_evidence(shape, video, people, scenes)
                _proof_window_authorization(contract, issue, proof, immutable,
                    final_rows, events, error_message='来源不在原授权媒体时段')
            except v.InvalidOutput as error:
                record(issue, 'authorized_proof_binding_failed', str(error),
                    evidenceId=proof['id'], evidenceSha256=v.digest(proof))
        # Diagnose the unchanged scalar/ending predicates too: a corrected
        # bundle does not authorize an unsupported named causal consumer.
        if ((issue['targetKind'] == 'event' and issue['field'] in ('action', 'cause', 'result'))
                or (issue['targetKind'] == 'ending' and issue['field'] == 'ending')):
            try:
                _check_dependent_named_claim(answer['value'], issue, proofs, people)
            except v.InvalidOutput as error:
                record(issue, 'dependent_named_claim_binding_failed', str(error),
                    checkedField=issue['field'], selectedEvidenceIds=[row['id'] for row in proofs])
        if issue['targetKind'] == 'person' and issue['field'] == topology.FIELD:
            try:
                topology.validate_answer(issue, answer['value'], proofs,
                    contract['projected'], final_rows, people, patch['answers'], contract)
            except v.InvalidOutput as error:
                record(issue, 'local_speaker_consumer_binding_failed', str(error),
                    consumerEventIds=deepcopy(issue['metadata']['consumerEventIds']),
                    speechEvidenceIds=deepcopy(issue['metadata']['speechEvidenceIds']))
        if issue['targetKind'] != 'event' or issue['field'] != 'sourceConsistency':
            continue
        value = answer['value']
        v.conform(value, _consistency_schema(people, allow_annotations=True))
        event = events[issue['targetId']]
        if any(proof['sceneId'] != event['sceneId'] or
                proof['end'] < event['start'] or proof['start'] > event['end'] for proof in proofs):
            record(issue, 'event_scene_time_source_mismatch', '同步事实来源不属于目标同场景相交时段')
        speech = [proof for proof in proofs if proof['kind'] in ('subtitle', 'speech')]
        if value['speechMode'] != 'none':
            if not any(proof['speakerId'] == value['speakerId']
                    and proof['speechMode'] == value['speechMode'] for proof in speech):
                record(issue, 'same_speaker_speech_mode_source_missing',
                    '同步发话/旁白模式缺少同主体同模式的原声/字幕',
                    proposedSpeakerId=value['speakerId'], proposedSpeechMode=value['speechMode'],
                    selectedEvidenceIds=[proof['id'] for proof in proofs])
        elif value['speakerId']:
            record(issue, 'no_speech_with_speaker', '无发话模式不能携带发话者')
        ids, claims = value['subjects'], value['subjectEvidence']
        if (len(ids) != len(set(ids)) or not set(ids) <= set(people)
                or len(claims) < len(ids) or {claim['personId'] for claim in claims} != set(ids)):
            record(issue, 'subject_topology_binding_failed', '同步事实主体或每主体证明缺失/未知')
        for text_field in ('action', 'cause', 'result'):
            try:
                _check_dependent_named_claim(value[text_field], issue, proofs, people)
            except v.InvalidOutput as error:
                record(issue, 'dependent_named_claim_binding_failed', str(error), checkedField=text_field)
        for index, claim in enumerate(claims):
            witness = deepcopy(claim)
            # A legal bridge is solely an already permitted format witness.
            # It does not change the original claim, source or fact text.
            if 'quoteBinding' not in witness and _speaker_restatement(witness, value, proofs):
                witness['quoteBinding'] = QUOTE_BINDING
            try:
                _validate_subject_claim(witness, value, proofs)
            except v.InvalidOutput as error:
                record(issue, 'subject_direct_source_binding_failed', str(error),
                    claimIndex=index, claimSha256=v.digest(claim))
    return failures


def _annotation_spec(contract, patch, *, participant_spec=None, selected_issue_ids=()):
    """Recognize exact locked proof spans needing an explicit model label.

    This selects format questions, never supplies name/actor/action answers.
    All typed facts, quoted text and evidence selections remain immutable.
    A label cannot repair an invalid role, time, source or factual answer.
    """
    _immutable, final_rows, _fields, all_new = _prepare_rows(contract, patch['answers'])
    people = topology.declarations(contract, patch['answers'])
    scenes, events = _model_final_time_views(contract, patch)
    video = {'episode': contract['episode'], 'sha256': contract['videoSha256'],
        'durationSeconds': contract['durationSeconds']}
    edits = []
    for issue in contract['issues']:
        if issue['id'] in selected_issue_ids:
            continue
        answer = patch['answers'][issue['id']]
        if answer.get('resolved') is not True:
            continue
        proofs = [final_rows[eid] for eid in answer['existingEvidenceIds']]
        proofs += [all_new[row['id']] for row in answer['newEvidence']]
        if issue['targetKind'] == 'person' and issue['field'] in ('name', 'identity'):
            value = answer.get('value')
            if not isinstance(value, dict) or set(value) != PERSON_VALUE_KEYS:
                continue
            v.conform(value, v.obj({'name': v.TEXT, 'nameStatus': {'type': 'string',
                'enum': ['visible_spelling', 'spoken_only', 'unknown']}, 'nameEvidence': v.TEXT,
                'aliases': v.arr(v.TEXT), 'role': v.TEXT}))
            candidate = {**people[issue['targetId']], **value}
            if issue['field'] != 'identity':
                _need(value['aliases'] == people[issue['targetId']]['aliases']
                    and value['role'] == people[issue['targetId']]['role'], '格式标注不得授权改原角色或别名')
            if 'graphicNameProof' in answer:
                _graphic_bound_name(candidate, proofs, answer['graphicNameProof'])
                continue
            if _bound_name(candidate, {p['id']: p for p in proofs}):
                continue
            allowed = _graphic_candidates(candidate, proofs)
            if allowed:
                edits.append({'issueId': issue['id'], 'field': 'graphicNameProof',
                    'allowedValues': allowed})
        elif issue['targetKind'] == 'event' and issue['field'] == 'sourceConsistency':
            value = answer.get('value')
            v.conform(value, _consistency_schema(people, allow_annotations=True))
            ids = value['subjects']
            _need(len(ids) == len(set(ids)) and set(ids) <= set(people)
                and len(value['subjectEvidence']) == len(ids)
                and {c['personId'] for c in value['subjectEvidence']} == set(ids), '格式标注前主体拓扑无效')
            for other in contract['issues']:
                if (other['targetKind'] == 'event' and other['targetId'] == issue['targetId']
                        and other['field'] in CONSISTENCY_FIELDS):
                    sibling = patch['answers'][other['id']]
                    if sibling.get('resolved') is True:
                        _need(value[other['field']] == sibling['value'], '格式标注前同步事实与单字段回答冲突')
            for index, claim in enumerate(value['subjectEvidence']):
                _need(_string_list(claim['evidenceIds'], allow_empty=False)
                    and len(claim['evidenceIds']) == len(set(claim['evidenceIds']))
                    and set(claim['evidenceIds']) <= {p['id'] for p in proofs}, '格式标注前主体证据选择无效')
                if 'quoteBinding' in claim:
                    _need(_speaker_restatement(claim, value, proofs), '现有转述标注未绑定同发话者完整原话/原行动')
                    continue
                # Ordinary direct exact-span proof needs no new annotation.
                if claim['factQuote'] in claim['sourceQuote']:
                    continue
                if _speaker_restatement(claim, value, proofs):
                    edits.append({'issueId': issue['id'], 'field': 'value.subjectEvidence.quoteBinding',
                        'claimIndex': index, 'requiredValue': QUOTE_BINDING})
        else:
            continue
        # Reject malformed media/source rows before spending a format call.
        for proof in proofs:
            # Validate the authorized closure specification without mutating
            # the actual model row. The second model must still return it.
            shape = deepcopy(proof)
            for edit in (participant_spec or {}).get('correctableEdits', []):
                target = next(i['targetId'] for i in contract['issues'] if i['id'] == edit['issueId'])
                if proof['id'] == target:
                    shape['personIds'] = deepcopy(edit['requiredValue'])
            timed.validate_evidence(shape, video, people, scenes)
            _proof_window_authorization(contract, issue, proof, _immutable,
                final_rows, events, error_message='格式标注证据超出原授权时段')
    if not edits:
        return None
    return {'profile': ANNOTATION_CORRECTION_PROFILE, 'originalPatchSha256': v.digest(patch),
        'sourceRawSha256': contract['sourceRawSha256'], 'issueSetSha256': contract['issueSetSha256'],
        'correctableEdits': edits, 'factDecisionSha256': v.digest(_decision_projection(patch, edits)),
        'factsLocked': True, 'sourceQuotesLocked': True, 'evidenceSelectionLocked': True,
        'noProgramNameOrActorInference': True, 'maxProtocolCorrections': 1}


def _unresolved_reference_spec(contract, patch):
    """An unresolved answer makes no fact claim; stale references only clear."""
    available = {row['id'] for row in contract['projected']['evidence']}
    edits = []
    for issue in contract['issues']:
        answer = patch['answers'][issue['id']]
        if (answer.get('resolved') is False and 'value' not in answer
                and answer.get('newEvidence') == [] and 'graphicNameProof' not in answer
                and _string_list(answer.get('existingEvidenceIds'), allow_empty=False)
                and len(answer['existingEvidenceIds']) == len(set(answer['existingEvidenceIds']))
                and set(answer['existingEvidenceIds']) <= available):
            edits.append({'issueId': issue['id'], 'field': 'existingEvidenceIds',
                'originalValue': deepcopy(answer['existingEvidenceIds']), 'requiredValue': [],
                'lockedResolved': False})
    if not edits:
        return None
    return {'profile': UNRESOLVED_CORRECTION_PROFILE, 'originalPatchSha256': v.digest(patch),
        'sourceRawSha256': contract['sourceRawSha256'], 'issueSetSha256': contract['issueSetSha256'],
        'correctableEdits': edits, 'factDecisionSha256': v.digest(_decision_projection(patch, edits)),
        'factsLocked': True, 'evidenceSelectionLocked': True, 'unresolvedStillUnresolved': True,
        'noProgramFactInference': True, 'maxProtocolCorrections': 1}


def _subject_proof_selection_spec(contract, patch, *, participant_spec=None):
    """Offer a model selection only after every original proof passes unchanged.

    Temporary singleton proof packets below are validation witnesses only.
    No choice is merged, returned as source facts, or written into the raw.
    """
    _immutable, final_rows, _fields, all_new = _prepare_rows(contract, patch['answers'])
    people = topology.declarations(contract, patch['answers'])
    scenes, events = _model_final_time_views(contract, patch)
    video = {'episode': contract['episode'], 'sha256': contract['videoSha256'],
        'durationSeconds': contract['durationSeconds']}
    edits = []
    for issue in contract['issues']:
        if issue['targetKind'] != 'event' or issue['field'] != 'sourceConsistency':
            continue
        answer = patch['answers'][issue['id']]
        if answer.get('resolved') is not True:
            continue
        value = answer.get('value')
        v.conform(value, _consistency_schema(people, allow_annotations=True))
        ids, claims = value['subjects'], value['subjectEvidence']
        if len(claims) <= len(ids):
            continue
        _need(len(ids) == len(set(ids)) and set(ids) <= set(people)
            and {claim['personId'] for claim in claims} == set(ids),
            '重复主体证明选择不能修补未知、缺失或多余主体')
        proofs = [final_rows[eid] for eid in answer['existingEvidenceIds']]
        proofs += [all_new[row['id']] for row in answer['newEvidence']]
        event = events[issue['targetId']]
        for proof in proofs:
            shape = deepcopy(proof)
            for edit in (participant_spec or {}).get('correctableEdits', []):
                target = next(i['targetId'] for i in contract['issues'] if i['id'] == edit['issueId'])
                if proof['id'] == target:
                    shape['personIds'] = deepcopy(edit['requiredValue'])
            timed.validate_evidence(shape, video, people, scenes)
            _proof_window_authorization(contract, issue, proof, _immutable,
                final_rows, events, error_message='重复主体证明选择前来源不在原授权场景时段')
            _need(proof['sceneId'] == event['sceneId']
                and not (proof['end'] < event['start'] or proof['start'] > event['end']),
                '重复主体证明选择前来源不在原授权场景时段')
        explicit_speaker = None
        for other in contract['issues']:
            if (other['targetKind'] == 'event' and other['targetId'] == issue['targetId']
                    and other['field'] in CONSISTENCY_FIELDS):
                sibling = patch['answers'][other['id']]
                if sibling.get('resolved') is True:
                    _need(value[other['field']] == sibling['value'], '重复主体证明选择前同步事实与单字段回答冲突')
                    if other['field'] == 'speakerId':
                        explicit_speaker = sibling['value']
        for text_field in ('action', 'cause', 'result'):
            _check_dependent_named_claim(value[text_field], issue, proofs, people)
        # Rotate each original claim through the exact original final checker.
        # The witnesses never authorize the model's eventual selected indices.
        witnesses = {pid: next(claim for claim in claims if claim['personId'] == pid) for pid in ids}
        for claim in claims:
            witness = deepcopy(value)
            witness['subjectEvidence'] = [deepcopy(claim if pid == claim['personId'] else witnesses[pid]) for pid in ids]
            _apply_consistency(deepcopy(event), witness, proofs, people, explicit_speaker, event)
        edits.append({'issueId': issue['id'], 'field': 'value.subjectEvidence',
            'originalClaims': deepcopy(claims), 'originalClaimsSha256': v.digest(claims),
            'requiredSubjects': deepcopy(ids), 'selectionMode': 'original-ordered-subsequence-one-per-subject'})
    if not edits:
        return None
    return {'profile': SUBJECT_SELECTION_PROFILE, 'originalPatchSha256': v.digest(patch),
        'sourceRawSha256': contract['sourceRawSha256'], 'issueSetSha256': contract['issueSetSha256'],
        'correctableEdits': edits, 'factDecisionSha256': v.digest(_decision_projection(patch, edits)),
        'factsLocked': True, 'sourceQuotesLocked': True, 'evidenceSelectionLocked': True,
        'noProgramNameOrActorInference': True, 'maxProtocolCorrections': 1,
        'subjectClaimSelectionAuthorized': True}


def _citation_decision_projection(patch, edits, metadata_edits=(), proof_edits=()):
    """Mask only owned empty references; retain notes and exact JSON values."""
    decision = deepcopy(patch)
    for edit in edits:
        decision['answers'][edit['issueId']].pop('existingEvidenceIds')
    for edit in metadata_edits:
        decision['answers'][edit['issueId']]['value'].pop(edit['field'][len('value.'):])
    for edit in proof_edits:
        answer = decision['answers'][edit['issueId']]
        if edit['field'] == 'value.nameEvidence':
            answer['value'].pop('nameEvidence')
        else:
            row = answer['newEvidence'][edit['evidenceIndex']]
            row.pop('start'); row.pop('end')
    return decision


def _citation_completion_spec(raw, contract, patch, video):
    """List original legal candidates, never select a source on the model's behalf."""
    _need(v.digest(raw) == contract['sourceRawSha256']
        and contract['issueSetSha256'] == v.digest(contract['issues'])
        and contract['projectedSha256'] == v.digest(contract['projected'])
        and type(contract['episode']) is int and contract['episode'] == video['episode']
        and contract['videoSha256'] == video['sha256']
        and v.digest(contract['durationSeconds']) == v.digest(video['durationSeconds']),
        '来源引用补证必须绑定完整原raw、原MP4及原授权问题')
    prepared = prepare(raw, video)
    expected_time = [issue for issue in prepared['issues'] if issue['field'] == 'mediaTime']
    actual_time = [issue for issue in contract['issues'] if issue['field'] == 'mediaTime']
    _need(v.digest(expected_time) == v.digest(actual_time),
        '来源引用补证媒体时间授权必须是原raw确定性生成的完整时间及父依赖闭包')
    expected = prepared['projected']
    expected['notes'] = []  # The owned compact prompt excludes only primary notes.
    projected = deepcopy(contract['projected']); projected['notes'] = []
    _need(v.digest(expected) == v.digest(projected), '来源引用补证原投影不同')
    v.conform(patch, patch_schema(contract, video))
    _need(patch['sourceRawSha256'] == contract['sourceRawSha256']
        and patch['issueSetSha256'] == contract['issueSetSha256']
        and patch['episode'] == contract['episode'] and patch['kind'] == PATCH_KIND,
        '来源引用补证不能改封套、集数或原问题集合')
    issue_ids = {issue['id'] for issue in contract['issues']}
    _need(len(issue_ids) == len(contract['issues']) and set(patch['answers']) == issue_ids,
        '来源引用补证必须保留完整唯一问题集合')
    immutable, final_rows, _fields, _new = _prepare_rows(contract, patch['answers'])
    # Canonical digests also reject numeric-type drift in repeated atomic values.
    atomic = {}
    for issue in contract['issues']:
        answer = patch['answers'][issue['id']]
        _need(type(answer['resolved']) is bool and _string_list(answer['existingEvidenceIds'])
            and len(answer['existingEvidenceIds']) == len(set(answer['existingEvidenceIds']))
            and set(answer['existingEvidenceIds']) <= set(immutable), '来源引用补证原引用无效')
        if answer['resolved'] is False:
            _need('value' not in answer and not answer['newEvidence']
                and not answer['existingEvidenceIds'] and 'graphicNameProof' not in answer,
                '来源引用补证不能同时清理未解决事实或引用')
            continue
        _need('value' in answer, '来源引用补证不能补缺失事实值')
        if not answer['existingEvidenceIds'] and not answer['newEvidence']:
            _need(issue['targetKind'] in ('scene', 'event') and issue['field'] == 'mediaTime',
                '其他缺来源事实不在媒体时间引用补证范围')
        if issue['targetKind'] == 'evidence' and issue['field'] in ('mediaTime', *PARTICIPANT_FIELDS):
            key = (issue['targetId'], 'mediaTime' if issue['field'] == 'mediaTime' else 'participants')
            value_hash = (v.digest(answer['value']) if issue['field'] == 'mediaTime' else
                _participant_packet_key(answer['value'], topology.declarations(contract, patch['answers'])))
            _need(key not in atomic or atomic[key] == value_hash, '来源引用补证同次完整原行数值类型或字段不同')
            atomic[key] = value_hash
    scenes, _events = _model_final_time_views(contract, patch)
    people = topology.declarations(contract, patch['answers'])
    events = {row['id']: row for row in projected['events']}
    original_people = {row['id']: row for row in projected['persons']}
    original_name_issues = {issue['id']: issue for issue in prepared['issues']
        if issue['targetKind'] == 'person' and issue['field'] == 'name'}
    metadata_edits = []
    proof_edits = []
    for issue in contract['issues']:
        answer = patch['answers'][issue['id']]
        if issue['targetKind'] != 'person' or issue['field'] != 'name' or answer['resolved'] is not True:
            continue
        original_person = original_people[issue['targetId']]
        value = answer['value']
        _need(set(value) == PERSON_VALUE_KEYS, '只读姓名metadata恢复不得扩展原name-only值字段')
        _need(issue['id'] in original_name_issues
            and v.digest(issue) == v.digest(original_name_issues[issue['id']]),
            '姓名证明补证仅适用原raw确定性生成的name-only问题，不能自签或扩展身份授权')
        for field in ('aliases', 'role'):
            if v.digest(value[field]) != v.digest(original_person[field]):
                metadata_edits.append({'issueId': issue['id'], 'targetKind': 'person', 'targetId': issue['targetId'],
                    'field': 'value.' + field, 'originalValue': deepcopy(value[field]),
                    'requiredValue': deepcopy(original_person[field]), 'sourcePersonRowSha256': v.digest(original_person)})
        proofs = [final_rows[eid] for eid in answer['existingEvidenceIds']] + deepcopy(answer['newEvidence'])
        for index, row in enumerate(answer['newEvidence']):
            v.conform(row, timed.evidence_schema(video, start=issue['start'], end=issue['end']))
            timed._time(row, video['durationSeconds'])
            scene = scenes.get(row['sceneId'])
            _need(scene is not None, '姓名证明新行必须绑定原同片场景')
            valid_people = (len(set(row['personIds'])) == len(row['personIds']) and set(row['personIds']) <= set(people)
                and (not row['speakerId'] or row['speakerId'] in row['personIds'])
                and all(len(set(row[field])) == len(row[field]) and set(row[field]) <= set(row['personIds'])
                    for field in ('visiblePersonIds', 'mentionedPersonIds')))
            valid_kind = ((not row['speakerId'] and row['speechMode'] == 'none' and not row['text']
                    and bool(row['observation'].strip())) if row['kind'] == 'visual' else bool(row['text'].strip()))
            _need(valid_people and valid_kind and row['id'] not in immutable
                and sum(p['id'] == row['id'] for p in answer['newEvidence']) == 1,
                '姓名证明新行存在其他人物、类型、原话或编号失败，不能只改时间通过')
            if scene['start'] <= row['start'] <= row['end'] <= scene['end']:
                continue
            window = {'start': max(0, issue['start'], scene['start']),
                'end': min(video['durationSeconds'], issue['end'], scene['end'])}
            _need(window['start'] <= window['end'], '姓名证明新行缺合法同scene媒体窗口')
            proof_edits.append({'issueId': issue['id'], 'targetKind': 'person', 'targetId': issue['targetId'],
                'field': 'newEvidence.mediaTime', 'evidenceIndex': index, 'evidenceId': row['id'],
                'originalValue': {key: deepcopy(row[key]) for key in ('start', 'end')},
                'allowedMediaWindow': window, 'originalEvidenceRowSha256': v.digest(row),
                'sourceIssueSha256': v.digest(issue)})
        candidate = {**original_person, **value}
        graphic_bound = (_graphic_bound_name(candidate, proofs, answer['graphicNameProof'])
            if 'graphicNameProof' in answer else False)
        if not _bound_name(candidate, {row['id']: row for row in proofs}) and not graphic_bound:
            _need(any(_supports_name(candidate, row) for row in proofs),
                '姓名证明缺目标本人已选择的原字来源，不能借此新增姓名事实或任意取证')
            proof_edits.append({'issueId': issue['id'], 'targetKind': 'person', 'targetId': issue['targetId'],
                'field': 'value.nameEvidence', 'originalValue': deepcopy(value['nameEvidence']),
                'sourceEvidenceIds': [row['id'] for row in proofs], 'sourceEvidenceRowsSha256': v.digest(proofs)})
    edits = []
    for issue in contract['issues']:
        answer = patch['answers'][issue['id']]
        if (answer['resolved'] is not True or answer['existingEvidenceIds'] or answer['newEvidence']):
            continue
        _need(issue['targetKind'] in ('scene', 'event') and issue['field'] == 'mediaTime',
            '来源引用补证只能授权原scene/event.mediaTime')
        value = answer['value']
        kind, target = issue['targetKind'], issue['targetId']
        rows = projected['scenes' if kind == 'scene' else 'events']
        original = next(row for row in rows if row['id'] == target)
        raw_original = next(row for row in raw['scenes' if kind == 'scene' else 'events'] if row['id'] == target)
        _need(issue['id'] == 'src-' + v.digest({'targetKind': kind, 'targetId': target, 'field': 'mediaTime'})[:20]
            and issue.get('blocking') is True
            and issue['metadata']['originalRowSha256'] == v.digest(raw_original),
            '来源引用补证只能使用原raw授权的完整目标行')
        scene_id = target if kind == 'scene' else original['sceneId']
        direct_ids = set(immutable) if kind == 'scene' else set(events[target]['evidenceIds'])
        if kind == 'event':
            for sibling in contract['issues']:
                if sibling['targetKind'] != 'event' or sibling['targetId'] != target or sibling['field'] != 'evidenceIds':
                    continue
                reply = patch['answers'][sibling['id']]
                if reply['resolved'] is True:
                    _need(_string_list(reply['value'], allow_empty=False)
                        and len(reply['value']) == len(set(reply['value']))
                        and not reply['newEvidence'] and set(reply['value']) == set(reply['existingEvidenceIds'])
                        and set(reply['value']) <= set(immutable), '来源引用补证同目标证据依赖不合法')
                    direct_ids.update(reply['value'])
        allowed = []
        for row in projected['evidence']:
            if row['id'] not in direct_ids or row['sceneId'] != scene_id:
                continue
            final = final_rows[row['id']]
            timed.validate_evidence(final, video, people, scenes)
            if final['end'] < value['start'] or final['start'] > value['end']:
                continue
            allowed.append(deepcopy(final))
        _need(bool(allowed), '来源引用补证缺合法同目标完整原证据候选')
        edits.append({'issueId': issue['id'], 'targetKind': kind, 'targetId': target,
            'field': 'existingEvidenceIds', 'originalValue': [], 'lockedMediaTime': deepcopy(value),
            'allowedEvidenceIds': [row['id'] for row in allowed], 'allowedFinalEvidenceRows': allowed,
            'allowedFinalEvidenceRowsSha256': v.digest(allowed)})
    if not edits:
        return None
    return {'profile': CITATION_COMPLETION_PROFILE, 'originalPatchSha256': v.digest(patch),
        'sourceRawSha256': contract['sourceRawSha256'], 'issueSetSha256': contract['issueSetSha256'],
        'videoSha256': video['sha256'], 'durationSeconds': video['durationSeconds'], 'episode': video['episode'],
        'originalSourceRaw': deepcopy(raw), 'sourceProjection': projected, 'sourceProjectionSha256': v.digest(projected),
        'sourceIssues': deepcopy(contract['issues']), 'correctableEdits': edits,
        'lockedMetadataRestoration': metadata_edits,
        'nameProofCompletion': proof_edits,
        'factDecisionSha256': v.digest(_citation_decision_projection(patch, edits, metadata_edits, proof_edits)),
        'factsLocked': True, 'sourceTimeValuesLocked': True, 'newEvidenceExceptAuthorizedProofFieldsLocked': True,
        'otherReferencesLocked': True, 'noProgramEvidenceSelection': True, 'maxProtocolCorrections': 1}


def citation_completion_spec(raw, contract, patch, video):
    """A non-applicable missing-source answer never spends a format-only round."""
    try:
        return _citation_completion_spec(raw, contract, patch, video)
    except (v.InvalidOutput, KeyError, TypeError, ValueError, StopIteration):
        return None


def _sparse_proof_spec(contract, video, spec, previous):
    expected = citation_completion_spec((spec or {}).get('originalSourceRaw'), contract, previous, video)
    if expected is None or v.digest(expected) != v.digest(spec):
        _fail('稀疏来源补证未绑定原21字段规格与完整首补丁', 'correction_changed_fact')
    return expected


def citation_sparse_slots(contract, video, spec, previous):
    """Closed deterministic slots; none chooses evidence or supplies a fact."""
    spec = _sparse_proof_spec(contract, video, spec, previous)
    slots = []
    for edit in spec['correctableEdits'] + spec['lockedMetadataRestoration'] + spec['nameProofCompletion']:
        identity = {'issueId': edit['issueId'], 'field': edit['field'],
            'evidenceIndex': edit.get('evidenceIndex')}
        slot = 'upd-' + v.digest(identity)[:20]
        if edit['field'] == 'existingEvidenceIds':
            schema = {'type': 'array', 'items': {'type': 'string', 'enum': deepcopy(edit['allowedEvidenceIds'])},
                'minItems': 1, 'maxItems': len(edit['allowedEvidenceIds'])}
        elif edit['field'] == 'value.role':
            schema = {'type': 'string', 'const': deepcopy(edit['requiredValue'])}
        elif edit['field'] == 'value.aliases':
            item = {'type': 'string'}
            if edit['requiredValue']:
                item['enum'] = list(dict.fromkeys(edit['requiredValue']))
            schema = {'type': 'array', 'items': item,
                'minItems': len(edit['requiredValue']), 'maxItems': len(edit['requiredValue'])}
        elif edit['field'] == 'value.nameEvidence':
            schema = {'type': 'string', 'minLength': 1}
        elif edit['field'] == 'newEvidence.mediaTime':
            window = edit['allowedMediaWindow']
            schema = v.obj({key: {'type': 'number', 'minimum': window['start'], 'maximum': window['end']}
                for key in ('start', 'end')})
        else:
            _fail('稀疏来源补证未知授权叶', 'correction_changed_fact')
        slots.append({'slotId': slot, **identity, 'outputSchema': schema})
    if len({slot['slotId'] for slot in slots}) != len(slots):
        _fail('稀疏来源补证槽不唯一', 'correction_changed_fact')
    return slots


def citation_sparse_schema(contract, video, spec, previous):
    slots = citation_sparse_slots(contract, video, spec, previous)
    return v.obj({'protocol': {'type': 'string', 'const': SPARSE_PROOF_PROTOCOL},
        'kind': {'type': 'string', 'const': SPARSE_PROOF_KIND},
        'episode': {'type': 'integer', 'const': video['episode']},
        'sourceRawSha256': {'type': 'string', 'const': contract['sourceRawSha256']},
        'issueSetSha256': {'type': 'string', 'const': contract['issueSetSha256']},
        'originalPatchSha256': {'type': 'string', 'const': v.digest(previous)},
        'protocolCorrectionSpecSha256': {'type': 'string', 'const': v.digest(spec)},
        'updates': v.obj({slot['slotId']: deepcopy(slot['outputSchema']) for slot in slots})})


_SPARSE_PROOF_PROMPT_PREFIX = ('同片来源证明稀疏补证：仍读取同一完整原MP4，只处理updateSlots的授权叶。'
    '严格按responseSchema返回protocol、kind、episode、三个来源哈希和规格哈希、updates；不返回answers或完整首补丁。'
    'previousPatch是只读历史结果，不是本回合要重写的任务。程序会逐字段继承其全部未授权事实、值、引用、notes和原newEvidence。'
    '每个updateSlots槽必须由你显式返回，不能省略；不得返回任何未授权槽或其他字段。'
    'existingEvidenceIds只从对应correctableEdits.allowedEvidenceIds选非空无重复集合，逐项据原片确认同目标来源。'
    'value.role/value.aliases只逐字返回lockedMetadataRestoration.requiredValue，恢复原字段，不重新判断人物或身份。'
    'value.nameEvidence只从该回答原已选择的同人物来源摘原句；newEvidence.mediaTime按槽的issueId/evidenceIndex定位nameProofCompletion项及previousPatch同一原行，'
    '逐项核对该项evidenceId与allowedMediaWindow，只返回同一完整MP4确认的实际时段，必须满足allowedMediaWindow.start <= start <= end <= allowedMediaWindow.end。'
    '该项originalValue与previousPatch旧时段是本次已验证失败的值，不是合法答案；不可照抄越界旧时段，不可机械裁剪、补边或把窗口端点当答案，不能借用其他行或场景的时间。'
    '无法确认合法实际时段时不猜、不改变其他事实，保留原值交给完整校验真实拒绝。'
    '原newEvidence会被完整继承，不要求重回、添加或删除；所有姓名、resolved、关系、行动、原因、结果、原话、人物归属和其他时间都锁定。'
    '如果无法完成某获准叶，不编造、不改变其他事实；该响应由完整原校验真实拒绝。'
    '本次共用既有唯一一次纠正额度，不全文复核、不写正文、不增加回合。'
    '\n完整绑定数据：')


def citation_sparse_prompt(contract, video, spec, previous):
    slots = citation_sparse_slots(contract, video, spec, previous)
    payload = {'videoBinding': {key: deepcopy(video[key]) for key in ('episode', 'sha256', 'durationSeconds')},
        'protocolCorrectionSpec': deepcopy(spec), 'previousPatch': deepcopy(previous), 'updateSlots': slots}
    return _SPARSE_PROOF_PROMPT_PREFIX + json.dumps(payload, ensure_ascii=False, sort_keys=True,
        separators=(',', ':'), allow_nan=False)


def _sparse_unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('稀疏来源补证JSON含重复键')
        result[key] = value
    return result


def citation_sparse_owned_request(prompt, schema, video):
    """Regenerate only the dedicated sparse instructions and source-bound slots."""
    try:
        if not isinstance(prompt, str) or not prompt.startswith(_SPARSE_PROOF_PROMPT_PREFIX):
            raise ValueError('稀疏来源补证提示未归属')
        decoder = json.JSONDecoder(object_pairs_hook=_sparse_unique_pairs,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError('非有限JSON数值')))
        payload, offset = decoder.raw_decode(prompt[len(_SPARSE_PROOF_PROMPT_PREFIX):])
        suffix = prompt[len(_SPARSE_PROOF_PROMPT_PREFIX) + offset:]
        if not isinstance(payload, dict) or set(payload) != {
                'videoBinding', 'protocolCorrectionSpec', 'previousPatch', 'updateSlots'}:
            raise ValueError('稀疏来源补证绑定包未闭合')
        binding = {key: video[key] for key in ('episode', 'sha256', 'durationSeconds')}
        if v.digest(payload['videoBinding']) != v.digest(binding):
            raise ValueError('稀疏来源补证原片绑定不同')
        spec, previous = payload['protocolCorrectionSpec'], payload['previousPatch']
        projected = deepcopy(spec['sourceProjection'])
        contract = {'episode': binding['episode'], 'videoSha256': binding['sha256'],
            'durationSeconds': binding['durationSeconds'], 'sourceRawSha256': spec['sourceRawSha256'],
            'issueSetSha256': spec['issueSetSha256'], 'issues': deepcopy(spec['sourceIssues']),
            'projected': projected, 'projectedSha256': v.digest(projected), 'projectionLog': []}
        expected_prompt = citation_sparse_prompt(contract, binding, spec, previous)
        if expected_prompt + suffix != prompt or v.digest(schema) != v.digest(citation_sparse_schema(contract, binding, spec, previous)):
            raise ValueError('稀疏来源补证指令、槽或完整schema已改动')
        if suffix:
            from compact_native_patch_schema import _owned_cast_suffix
            _owned_cast_suffix(suffix)
        return contract, spec, previous
    except (v.InvalidOutput, KeyError, TypeError, ValueError, StopIteration) as error:
        raise ProtocolError(str(error), 'correction_changed_fact') from error


def citation_sparse_expand(previous, wire, contract, spec, video, call):
    """Copy locked original model values and overwrite only explicit owned leaves."""
    try:
        schema = citation_sparse_schema(contract, video, spec, previous)
        v.conform(wire, schema)
        text = call.get('sourceProofSparseWireText')
        if not isinstance(text, str) or not text:
            raise ValueError('稀疏来源补证缺完整原wire文本')
        decoded = json.loads(text, object_pairs_hook=_sparse_unique_pairs,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError('非有限JSON数值')))
        if (v.digest(decoded) != v.digest(wire)
                or hashlib.sha256(text.encode('utf-8')).hexdigest() != call['responseSHA256']
                or v.digest(wire) != call['resultSHA256'] or v.digest(schema) != call['schemaSHA256']):
            raise ValueError('稀疏来源补证wire/raw/schema与实际模型调用不同')
        slots = citation_sparse_slots(contract, video, spec, previous)
        canonical = deepcopy(previous)
        for slot in slots:
            answer = canonical['answers'][slot['issueId']]
            value = deepcopy(wire['updates'][slot['slotId']])
            field = slot['field']
            if field == 'existingEvidenceIds':
                answer[field] = value
            elif field in ('value.role', 'value.aliases', 'value.nameEvidence'):
                answer['value'][field[len('value.'):]] = value
            elif field == 'newEvidence.mediaTime':
                answer['newEvidence'][slot['evidenceIndex']].update(value)
            else:
                raise ValueError('稀疏来源补证adapter未知叶')
        # This is the original complete source lock, not a replacement validator.
        lock = validate_protocol_correction(previous, canonical, contract, spec)
        from native_gemini_video_transport import native_schema
        native = native_schema(schema)
        evidence = {'profile': SPARSE_PROOF_EVIDENCE_PROFILE, 'wireFinalText': text,
            'wireResult': deepcopy(wire), 'wireSchema': schema, 'nativeWireSchema': native,
            'previousPatchRaw': deepcopy(previous), 'protocolCorrectionSpec': deepcopy(spec),
            'canonicalResult': deepcopy(canonical), 'updateSlots': deepcopy(slots),
            'episode': video['episode'], 'sourceRawSha256': contract['sourceRawSha256'],
            'issueSetSha256': contract['issueSetSha256'], 'videoSha256': video['sha256'],
            'durationSeconds': video['durationSeconds']}
        adapter = {'profile': SPARSE_PROOF_ADAPTER_PROFILE,
            'wireFinalTextSHA256': hashlib.sha256(text.encode('utf-8')).hexdigest(),
            'wireResultSHA256': v.digest(wire), 'wireSchemaSHA256': v.digest(schema),
            'nativeWireSchemaSHA256': v.digest(native), 'originalPatchSha256': v.digest(previous),
            'protocolCorrectionSpecSha256': v.digest(spec), 'canonicalResultSHA256': v.digest(canonical),
            'updateSlotsSha256': v.digest(slots), 'evidenceSHA256': v.digest(evidence),
            'authorizedLeafCount': len(slots), 'lockedValuesCopied': True,
            'authorizedLeavesOnly': True, 'programInferredFacts': False}
        return canonical, lock, adapter, evidence
    except (v.InvalidOutput, KeyError, TypeError, ValueError, StopIteration) as error:
        raise ProtocolError(str(error), 'correction_changed_fact') from error


def _format_correction_spec(contract, patch):
    closure = _participant_closure_spec(contract, patch)
    selection = _subject_proof_selection_spec(contract, patch, participant_spec=closure)
    annotation = _annotation_spec(contract, patch, participant_spec=closure,
        selected_issue_ids={edit['issueId'] for edit in (selection or {}).get('correctableEdits', [])})
    clearing = _unresolved_reference_spec(contract, patch)
    chosen = selection or annotation or clearing or closure
    if chosen is None:
        return None
    chosen = deepcopy(chosen)
    edits = []
    for spec in (closure, annotation, clearing, selection):
        if spec is not None:
            edits.extend(deepcopy(spec['correctableEdits']))
    chosen['correctableEdits'] = edits
    chosen['factDecisionSha256'] = v.digest(_decision_projection(patch, edits))
    return chosen


def _prepare_rows(contract, answers):
    """Build one deterministic final source view from authorized field edits.

    A media-time correction and a participant correction can target the same
    original row; they are merged by disjoint authorized fields. Two values for
    the same media time must be byte-for-byte equal. Only the three valid typed
    participant ID arrays compare as sets; contract issue order preserves the
    last model-explicit equivalent packet's original representation.
    """
    immutable = {row["id"]: deepcopy(row) for row in contract["projected"]["evidence"]}
    final_rows = deepcopy(immutable)
    authorized_fields = {}
    all_new = {}
    people = topology.declarations(contract, answers)
    for issue in contract['issues']:
        issue_id = issue['id']
        answer = answers.get(issue_id, {})
        if answer.get("resolved") is not True:
            continue
        if issue["targetKind"] != "evidence" or issue["field"] not in ("mediaTime", *PARTICIPANT_FIELDS):
            continue
        target_id = issue["targetId"]
        if target_id not in immutable:
            _fail("授权修正目标不是已有evidence：" + target_id, "reference_target_missing")
        update = answer.get("value")
        if issue["field"] == "mediaTime":
            if not isinstance(update, dict) or set(update) != {"start", "end"}:
                _fail("媒体时间修正必须是start/end完整值", "authorized_value_shape")
            fields = update
        else:
            if not isinstance(update, dict) or set(update) != set(PARTICIPANT_FIELDS):
                _fail("参与者修正必须是完整typed包", "authorized_value_shape")
            fields = update
        target_fields = authorized_fields.setdefault(target_id, {})
        # A participant packet is one atomic value; avoid accepting two packets
        # that happen to share only some IDs.
        packet_key = "mediaTime" if issue["field"] == "mediaTime" else "participants"
        if packet_key == 'participants':
            packet_value = _participant_packet_key(fields, people)
            previous_value = (_participant_packet_key(target_fields[packet_key], people)
                if packet_key in target_fields else None)
        else:
            packet_value = v.digest(fields)
            previous_value = v.digest(target_fields[packet_key]) if packet_key in target_fields else None
        if packet_key in target_fields and previous_value != packet_value:
            _fail("同一evidence的授权字段值不一致：" + target_id, "conflicting_authorized_value")
        target_fields[packet_key] = deepcopy(fields)
        final_rows[target_id].update(deepcopy(fields))

    for issue_id, answer in answers.items():
        if answer.get("resolved") is not True:
            continue
        for row in answer["newEvidence"]:
            row_id = row.get("id")
            if not isinstance(row_id, str) or not row_id.strip():
                _fail("newEvidence缺少新编号：" + issue_id, "new_evidence_id_missing")
            if row_id in immutable:
                _fail("newEvidence不能复用已有evidence编号：" + row_id, "new_evidence_id_reused")
            previous = all_new.get(row_id)
            if previous is not None and previous != row:
                _fail("同一newEvidence编号的完整行不一致：" + row_id, "conflicting_new_evidence")
            all_new[row_id] = deepcopy(row)
    return immutable, final_rows, authorized_fields, all_new


def _normalize(raw, contract, patch, video):
    if not isinstance(patch, dict) or set(patch) != {
        "protocol", "kind", "episode", "sourceRawSha256", "issueSetSha256", "answers"
    }:
        _fail("新协议字段不完整或包含旧字段", "envelope_shape")
    if patch["protocol"] != PROTOCOL:
        _fail("必须使用新的id-reference source patch协议", "protocol_version")
    if not isinstance(patch["answers"], dict):
        _fail("answers必须是以issueId为键的对象", "answers_shape")
    issue_ids = {issue["id"] for issue in contract["issues"]}
    if set(patch["answers"]) != issue_ids:
        _fail("answers必须逐项回答且不得包含未知issue", "issue_set_mismatch")
    immutable = {row["id"]: row for row in contract["projected"]["evidence"]}
    legacy_answers = {}
    for issue in contract["issues"]:
        issue_id = issue["id"]
        answer = patch["answers"][issue_id]
        if not isinstance(answer, dict) or not REQUIRED_ANSWER_KEYS <= set(answer) or not set(answer) <= ANSWER_KEYS:
            _fail("answer必须使用新协议字段：" + issue_id, "answer_shape")
        if not isinstance(answer["resolved"], bool):
            _fail("resolved必须是布尔值：" + issue_id, "resolved_type")
        if not _string_list(answer["existingEvidenceIds"]):
            _fail("existingEvidenceIds必须是字符串数组：" + issue_id, "existing_ids_type")
        if len(answer["existingEvidenceIds"]) != len(set(answer["existingEvidenceIds"])):
            _fail("existingEvidenceIds不能重复：" + issue_id, "duplicate_existing_id")
        if not isinstance(answer["newEvidence"], list) or not all(isinstance(row, dict) for row in answer["newEvidence"]):
            _fail("newEvidence必须是完整typed对象数组：" + issue_id, "new_evidence_shape")
        if not isinstance(answer["notes"], list) or not all(isinstance(note, str) for note in answer["notes"]):
            _fail("notes格式无效：" + issue_id, "notes_shape")
        if answer["resolved"] is False:
            if "value" in answer or answer["newEvidence"] or 'graphicNameProof' in answer:
                _fail("未解决补证不能携带value或证据：" + issue_id, "unresolved_has_claim")
        elif "value" not in answer or (not answer["existingEvidenceIds"] and not answer["newEvidence"]):
            citation = citation_completion_spec(raw, contract, patch, video)
            error = ProtocolError("已解决补证必须提供value及ID引用或新证据：" + issue_id,
                "resolved_without_source")
            error.recovery_category = CITATION_COMPLETION_CATEGORY if citation is not None else 'source_validation'
            error.protocol_correction_spec = citation
            raise error
        for row_id in answer["existingEvidenceIds"]:
            if row_id not in immutable:
                _fail("existingEvidenceIds引用不存在的原证据：" + row_id, "existing_id_missing")
        for row in answer["newEvidence"]:
            if not isinstance(row.get("id"), str) or not row["id"].strip():
                _fail("newEvidence缺少新编号：" + issue_id, "new_evidence_id_missing")

    _immutable, final_rows, _authorized_fields, all_new = _prepare_rows(contract, patch["answers"])
    correction_spec = _format_correction_spec(contract, patch)
    if correction_spec is not None and correction_spec['profile'] == SUBJECT_SELECTION_PROFILE:
        error = ProtocolError('原主体闭包及全部原主体证明有效；只允许模型在唯一格式纠正中从原证明选择每人一条，不改事实或来源',
            'duplicate_subject_proof_selection')
        error.protocol_correction_spec = correction_spec
        raise error
    if correction_spec is not None and correction_spec['profile'] == ANNOTATION_CORRECTION_PROFILE:
        error = ProtocolError('原模型事实及完整原字证据已锁定，缺少显式姓名字牌/同发话者转述引用格式标注；只允许一次格式纠正',
            'source_proof_annotation_missing')
        error.protocol_correction_spec = correction_spec
        raise error
    if correction_spec is not None and correction_spec['profile'] == UNRESOLVED_CORRECTION_PROFILE:
        error = ProtocolError('原未解决回答不得带来源引用；只允许一次清空原未解决引用，不改变未解决决定或任何事实',
            'unresolved_reference_clearing')
        error.protocol_correction_spec = correction_spec
        raise error
    if correction_spec is not None:
        error = ProtocolError('总参与者遗漏了该模型包已显式声明的可见/被提及/发话者，允许一次只补冗余personIds集合的模型结构纠正',
            'participant_total_closure')
        error.protocol_correction_spec = correction_spec
        raise error
    for issue in contract["issues"]:
        issue_id = issue["id"]
        answer = patch["answers"][issue_id]
        rows = []
        for row_id in answer["existingEvidenceIds"]:
            rows.append(deepcopy(final_rows[row_id] if row_id in _authorized_fields else immutable[row_id]))
        rows.extend(deepcopy(all_new[row["id"]]) for row in answer["newEvidence"])
        legacy = {"resolved": answer["resolved"], "evidence": rows, "notes": answer["notes"]}
        if "value" in answer:
            legacy["value"] = answer["value"]
        if 'graphicNameProof' in answer:
            legacy['graphicNameProof'] = answer['graphicNameProof']
        legacy_answers[issue_id] = legacy
    return {
        "kind": patch["kind"], "episode": patch["episode"],
        "sourceRawSha256": patch["sourceRawSha256"],
        "issueSetSha256": patch["issueSetSha256"], "answers": legacy_answers,
    }


def _known_kind_protocol_mismatch(contract, patch, video, raw=None):
    """Classify this fixed-label typo only after every other typed field binds."""
    if (not isinstance(patch, dict) or patch.get('kind') != 'source-patch'
            or patch.get('protocol') != PROTOCOL
            or type(patch.get('episode')) is not int
            or patch['episode'] != contract['episode'] or patch['episode'] != video['episode']
            or patch.get('sourceRawSha256') != contract['sourceRawSha256']
            or patch.get('issueSetSha256') != contract['issueSetSha256']
            or contract['videoSha256'] != video['sha256']
            or contract['durationSeconds'] != video['durationSeconds']
            or contract['issueSetSha256'] != v.digest(contract['issues'])
            or contract['projectedSha256'] != v.digest(contract['projected'])
            or raw is not None and contract['sourceRawSha256'] != v.digest(raw)):
        return False
    probe = deepcopy(patch)
    probe['kind'] = PATCH_KIND  # Validation-only copy, never a result or merge input.
    try:
        v.conform(probe, patch_schema(contract, video))
        # The typed schema intentionally makes value optional for unresolved
        # answers. Keep all existing protocol checks, including that conditional
        # rule and immutable IDs, before calling this a kind-only mismatch.
        _normalize(raw if raw is not None else contract['projected'], contract, probe, video)
    except v.InvalidOutput:
        return False
    return True


def merge(raw, contract, patch, video, cast=None):
    """Accept only the ID protocol, then run the unchanged final validator."""
    try:
        if _known_kind_protocol_mismatch(contract, patch, video, raw):
            _fail('kind必须为timed_source_field_patch；其余完整typed原包已锁定，只能由模型更正固定kind值',
                  'protocol_invalid')
        legacy_patch = _normalize(raw, contract, patch, video)
        result, receipt = _legacy_merge(raw, contract, legacy_patch, video, cast)
    except ProtocolError:
        raise
    except Exception as error:
        # Preserve baseline factual/source failures as non-retryable errors.
        # Callers can distinguish these from one-shot protocol correction.
        if isinstance(error, v.InvalidOutput) and not isinstance(error, RepairError):
            wrapped = RepairError(str(error))
            wrapped.repair_code = 'source_validation_failed'
            raise wrapped from error
        if isinstance(error, RepairError):
            error.repair_code = "source_validation_failed"
        raise
    receipt = {
        **receipt,
        "profile": PROFILE,
        "sourcePatchProtocol": PROTOCOL,
        "patchSha256": v.digest(patch),
        "normalizedPatchSha256": receipt["patchSha256"],
        "evidenceRowsReferencedById": True,
        "legacyEvidenceArrayAccepted": False,
        "newEvidenceRowsOnly": True,
        "modelReviewPerformed": False,
    }
    return result, receipt


def patch_schema(contract, video):
    """Generate the model schema for the ID-only protocol."""
    base = deepcopy(_legacy_patch_schema(contract, video))
    base["properties"]["protocol"] = {"type": "string", "const": PROTOCOL}
    base["required"] = ["protocol", "kind", "episode", "sourceRawSha256", "issueSetSha256", "answers"]
    for issue in contract["issues"]:
        answer = base["properties"]["answers"]["properties"][issue["id"]]
        props = answer["properties"]
        props.pop("evidence", None)
        props["existingEvidenceIds"] = {"type": "array", "items": {"type": "string"},
                                          "description": "只能引用合同existingEvidence中已有ID；程序读取不可变原行。"}
        props["newEvidence"] = {"type": "array", "items": timed.evidence_schema(
            video, start=issue["start"], end=issue["end"]),
            "description": "仅填写本轮新观察，ID必须是合同中不存在的新ID。"}
        answer["required"] = ["resolved", "existingEvidenceIds", "newEvidence", "notes"]
        if issue['targetKind'] == 'evidence' and issue['field'] in PARTICIPANT_FIELDS:
            props['value']['properties']['personIds']['description'] = (
                '总集合，必须包含visiblePersonIds每项、mentionedPersonIds每项及非空speakerId；被提及但未出镜者也在总集合中。')
    return base


QUALITY_OWNERSHIP_PROFILE = 'second-source-quality-single-field-owner-v1'
QUALITY_OWNERSHIP_SCHEMA_KEY = 'description'
QUALITY_OWNERSHIP_SCHEMA_MARKER = 'owned-second-source-quality-fields:'


def quality_correction_ownership_metadata(schema):
    """Read the exact closed marker using an already supported schema keyword."""
    description = schema.get(QUALITY_OWNERSHIP_SCHEMA_KEY)
    if not isinstance(description, str) or not description.startswith(QUALITY_OWNERSHIP_SCHEMA_MARKER):
        return None
    text = description[len(QUALITY_OWNERSHIP_SCHEMA_MARKER):]
    plan = json.loads(text, parse_constant=lambda _value: (_ for _ in ()).throw(ValueError('Nonfinite ownership metadata')))
    _need(isinstance(plan, dict) and text == json.dumps(plan, ensure_ascii=False, separators=(',', ':')),
          '第二次来源字段归属元数据不是唯一封闭canonical JSON')
    return plan


def quality_correction_ownership_plan(contract):
    """Assign only an existing event bundle/scalar overlap, before generation."""
    _need(contract['issueSetSha256'] == v.digest(contract['issues']),
          '第二次来源字段归属须绑定完整原授权问题集合')
    bundles = {}
    for issue in contract['issues']:
        if issue['targetKind'] == 'event' and issue['field'] == 'sourceConsistency':
            _need(issue['targetId'] not in bundles, '同事件不能存在两个事实同步包owner')
            bundles[issue['targetId']] = issue['id']
    aliases = []
    for issue in contract['issues']:
        if (issue['targetKind'] == 'event' and issue['field'] in CONSISTENCY_FIELDS
                and issue['targetId'] in bundles):
            aliases.append({'targetKind': 'event', 'targetId': issue['targetId'],
                'field': issue['field'], 'ownerIssueId': bundles[issue['targetId']],
                'consumerIssueId': issue['id']})
    if not aliases:
        return None
    return {'profile': QUALITY_OWNERSHIP_PROFILE,
        'sourceRawSha256': contract['sourceRawSha256'],
        'issueSetSha256': contract['issueSetSha256'], 'aliases': aliases}


def quality_correction_patch_schema(contract, video):
    """Enable unique ownership only for the already-authorized second quality call."""
    result = patch_schema(contract, video)
    plan = quality_correction_ownership_plan(contract)
    if plan is not None:
        result[QUALITY_OWNERSHIP_SCHEMA_KEY] = (QUALITY_OWNERSHIP_SCHEMA_MARKER
            + json.dumps(plan, ensure_ascii=False, separators=(',', ':')))
    return result


def quality_correction_ownership_prompt(contract):
    plan = quality_correction_ownership_plan(contract)
    if plan is None:
        return ''
    return ('\n本唯一第二次来源质量纠正启用原授权字段唯一归属。'
        '同事件sourceConsistency与单字段重复时，仅sourceConsistency owner返回该事实值一次；'
        '单字段consumer仍独立返回resolved、existingEvidenceIds、newEvidence、notes，'
        '按sharedWireContract.issues中的valueSource不返回任何value槽。'
        '程序只将owner该字段原JSON值复制到consumer内部typed回答，所有问题各自来源/窗口/模式验证仍执行。'
        'consumer声明已解决时owner也必须已解决；不能借该引用省略consumer的证据。'
        '这只是相同已授权字段的结构归属，不会挑选上一包不同答案或推断新事实。'
        '第二次字段归属：' + json.dumps(plan, ensure_ascii=False, separators=(',', ':')))


REFERENCE_EXTENSION_PROFILE = 'owned-time-patch-reference-consumer-extension-v1'


def patch_reference_overlap_issues(contract, patch, video):
    """Inspect only model-declared times/modes/references, never accept facts.

    This uses the final guard itself on a diagnostic source view. Unsupported
    first-patch proofs still fail their independent validators; their declared
    typed times may expose which existing consumers also need reference repair.
    """
    _immutable, final_rows, _authorized, new_rows = _prepare_rows(contract, patch['answers'])
    view = deepcopy(contract['projected'])
    view['evidence'] = list(final_rows.values()) + list(new_rows.values())
    scenes, events = (_index(view[key], key) for key in ('scenes', 'events'))
    for issue in contract['issues']:
        answer = patch['answers'][issue['id']]
        if not answer['resolved'] or issue['field'] != 'mediaTime' or issue['targetKind'] == 'evidence':
            continue
        timed._time(answer['value'], video['durationSeconds'])
        _need(issue['start'] <= answer['value']['start'] <= answer['value']['end'] <= issue['end'],
            '引用时间诊断超出原授权')
        {'scene': scenes, 'event': events}[issue['targetKind']][issue['targetId']].update(deepcopy(answer['value']))
    proofs = {row['id']: row for row in view['evidence']}
    for issue in contract['issues']:
        answer = patch['answers'][issue['id']]
        if not answer['resolved']:
            continue
        kind, field, target = issue['targetKind'], issue['field'], issue['targetId']
        if kind == 'scene' and field == 'mode':
            scenes[target]['mode'] = answer['value']
        if kind != 'event':
            continue
        event = events[target]
        if field == 'evidenceIds':
            event['evidenceIds'] = deepcopy(answer['value'])
        if field not in ('sourceConsistency', 'evidenceIds', 'mediaTime', 'mode', 'speakerId', 'cause', 'action', 'result'):
            continue
        refs = answer['existingEvidenceIds'] + [row['id'] for row in answer['newEvidence']]
        in_event = [eid for eid in refs if eid in proofs and not
            (proofs[eid]['end'] < event['start'] or proofs[eid]['start'] > event['end'])]
        event['evidenceIds'] = list(dict.fromkeys(event['evidenceIds'] + in_event))
    return quality._cross_mode_evidence_overlap_issues(view, video)


def extend_reference_contract(contract, patch, video):
    """Authorize only missing paired references witnessed by this first patch."""
    overlaps = patch_reference_overlap_issues(contract, patch, video)
    result = deepcopy(contract)
    indexed = {(i['targetKind'], i['targetId'], i['field']): i for i in result['issues']}
    events = _index(contract['projected']['events'], '事件')
    added = []
    for overlap in overlaps:
        target = overlap['targetId']
        _need(('event', target, 'sourceConsistency') in indexed,
            '新引用诊断消费者没有原事实授权，不能扩展剧情')
        key = ('event', target, 'evidenceIds')
        if key in indexed:
            continue
        metadata = {**deepcopy(overlap['metadata']),
            'referenceExtensionProfile': REFERENCE_EXTENSION_PROFILE,
            'originalContractSha256': v.digest(contract), 'firstPatchSha256': v.digest(patch),
            'referenceGuardIssuesSha256': v.digest(overlaps),
            'allowedOriginalEvidenceIds': sorted(set(events[target]['evidenceIds'])),
            'explicitEvidenceSelectionRequired': True, 'correctableFields': ['evidenceIds']}
        added.append(_issue('event', target, 'evidenceIds',
            '首补证实际时间值暴露跨场景跨模式重叠；第二次显式选择本事件最终来源集合，'
            '程序不删选引用、不改原话/时间/场景/人物或未授权事实。',
            0, video['durationSeconds'], metadata=metadata))
    if not added:
        return result, None
    result['issues'] = sorted(result['issues'] + added, key=lambda row: row['id'])
    result['issueSetSha256'] = v.digest(result['issues'])
    witness = {'profile': REFERENCE_EXTENSION_PROFILE,
        'originalContractSha256': v.digest(contract), 'originalIssueSetSha256': contract['issueSetSha256'],
        'firstPatchSha256': v.digest(patch), 'referenceGuardIssues': overlaps,
        'referenceGuardIssuesSha256': v.digest(overlaps), 'addedIssueIds': [i['id'] for i in added],
        'derivedContractSha256': v.digest(result), 'derivedIssueSetSha256': result['issueSetSha256'],
        'maxAttempts': 2, 'programSelectedReferences': False, 'programInferredFacts': False}
    return result, witness


def _scoped_source_role_instructions(contract):
    """Ask the reader to resolve represented ambiguities, without choosing facts."""
    events = {row['id']: row for row in contract['projected']['events']}
    evidence = {row['id']: row for row in contract['projected']['evidence']}
    scopes = []
    for issue in contract['issues']:
        if issue['targetKind'] != 'event' or issue['field'] != 'sourceConsistency':
            continue
        event = events[issue['targetId']]
        proofs = [evidence[eid] for eid in event['evidenceIds'] if eid in evidence]
        speakers = {proof['speakerId'] for proof in proofs
                    if proof['kind'] in ('subtitle', 'speech') and proof['speakerId']}
        if len(speakers) > 1:
            scopes.append('事件' + event['id'] + '关联多个暂定发话者。逐句按原声、口型和语境核清，'
                '反打或画外说话时不能将镜头中人物当发话者，被叫姓名不等于说话者姓名。'
                '按合同授权同步纠正相关证据完整参与者包及事件。聚合对话的speakerId绑定修订action中的主要发话行为，'
                'subjectEvidence分别绑定其他发话或受影响主体；多个人说话不是置空speakerId的依据。'
                '仅在原片确实无法辨认且同源原声/字幕也明确未知时保留未知；不能将旧证据改成未知来通过。')
        if any('a' <= char.lower() <= 'z' for char in event['action']):
            scopes.append('事件' + event['id'] + '的原行动为外语摘要。修订事实用中文准确表达，'
                '原字幕/原声text仍保持原字，不能翻译或改写已有证据。主体proof须与所声明role一致：'
                'visible_actor使用新观察的直接行动visual行，观察含行动且目标在visiblePersonIds；'
                '旁白提及者、被影响者与旁白发话者分别绑定，subtitle列为visible不等于行动画面证明。'
                'sourceQuote从本次引用原话或观察逐字摘取；factQuote须为修订事实与直接来源共同支持的具体摘句，'
                '不要用泛化短词或背景可见证明行动。新visual行使用新ID与授权时间，不能改变旧行kind。')
    return ''.join(scopes)


def _source_patch_reference_instructions(contract):
    """Describe existing proof predicates only for the affected issue types."""
    relation_issues = [issue['id'] for issue in contract['issues']
        if issue['targetKind'] == 'relation' and issue['field'] == 'relationship']
    if not relation_issues:
        return ''
    return ('关系问题' + json.dumps(relation_issues, ensure_ascii=False, separators=(',', ':'))
        + '：确证用action=replace、relationship写有据关系，并引用同时绑定双方的同片证据；'
        '撤回原无据主张用action=withdraw、relationship必须为空字符串、reason写同片依据，'
        '仍须引用授权时段内至少关联关系任一方的实际同片证据，不能保留旧关系或空来源。'
        '无法作有源决定就按未解决回答，不凭称谓或共同出镜推关系。')


def _local_topology_instructions(contract):
    if not topology.topology_issues(contract):
        return ''
    return ('localSpeakerIdentity只是在询问同一人或不同人，不是已认定多人。回看授权原片，'
        '明确decision=same_person或split，不能按旧人物编号、泛称角色合并，也不能为通过验证任意拆分。'
        'same_person仅原personId一组；split保留原personId一次，新增personId用local-加8到24位小写十六进制opaque编号。'
        '每组nameStatus=unknown、role只写同片可观察角色，禁止新增姓名、别名、关系或跨集身份；'
        '若同一人物的其他姓名/身份/跨集问题不能按此未知条件解决，保留那些问题未解决，不覆盖拓扑声明。'
        '授权speechEvidenceIds每句完整且唯一分组。每句另给本次新id的单主体visual，时间完全在该原对白内，'
        'observation记录本人的直接口型/开口或同步发话画面，不能只说背景有人。'
        'appearanceEvidenceIds与speakerBindings逐句绑定该新visual，sourceQuote为该句完整原text，assignment=onscreen_speaker。'
        '拓扑答案newEvidence仅这些实际使用的新visual，existingEvidenceIds=[]。'
        '对应原对白参与者完整包逐句按唯一分组，原personIds/visiblePersonIds/mentionedPersonIds中的旧编号换为该组编号，'
        '原数组无旧编号就不新增；speakerId填该句组编号。不能把旧编号和所有新增组编号共同塞进每句参与者包，'
        '总集合闭合不授权跨组并入人物；其他原人物顺序保留。'
        '其他人物与原话、时间、kind、scene、speechMode、observation均保留。'
        '每个消费事件同次明确主要speakerId与sourceConsistency，各分组原对白主体都列入subjects，'
        'subjectEvidence每个subjects编号恰好一条，同一人多句只选一条直接发话原ID证明该主体；'
        '各句原ID仍完整保留在该回答的existingEvidenceIds/newEvidence中，action保留每句实际发话行为。'
        '已有对白可引用existingEvidenceIds，程序只读取同次显式授权的最终完整行；原raw仍不变。'
        '若消费片尾也有ending问题同次回答。无法确定同人/多人或任一句发话者则resolved=false，'
        '不能删句、置空已识别人、按相似服饰猜名或让程序决定拆人。')


def _source_fact_quote_instructions(contract):
    issues = [i for i in contract['issues']
        if i['targetKind'] == 'event' and i['field'] == 'sourceConsistency']
    if not issues:
        return ''
    events = {row['id']: row for row in contract['projected']['events']}
    physical_example = ''
    if any(events[i['targetId']]['speechMode'] in ('none', 'narration', 'inner_voice')
           or any('a' <= char.lower() <= 'z' for char in events[i['targetId']]['action'])
           for i in issues):
        physical_example = ('以下纯格式合成例禁止复制进本剧：sourceQuote“示例主体甲用手摆放样例盒”、'
            'action“示例主体甲摆放样例盒”，factQuote“摆放样例盒”在两者中连续同字；'
            '“示例主体甲用手摆放”不在action中，不能用。真实答案仍按对应主体的直接行动/受影响来源选原字。')
    return ('修订action可保留关键行为原话引语来避免转述失去字面来源：sourceQuote逐字摘自所引用的同源原话或观察；'
        'subjects不得重复；subjectEvidence的personId必须与subjects逐项一一对应，每人恰好一条，数量等于subjects数量。'
        '同一主体有多句原话或多项行为时，全部已证实内容仍保留在action/cause/result和该回答的原证据ID引用中，'
        'subjectEvidence只选其中一条直接行动/发话/受影响原证据证明此人，不能为每句话重复添加同一personId，'
        '不能拼接sourceQuote，也不能删原事实或来源来满足数量。'
        '首轮factQuote须是sourceQuote与对应action/cause/result中各自连续、逐字相同的具体行为子串；'
        '不能只选人名、泛化动词或背景描述，语义相近但多字、少字、改写或翻译不算原字交集，程序不补词或改证据。'
        + physical_example
        + '被提及的行动主体、受影响者与主发话者各自按正确role绑定，不能借转述格式桥更换角色。')


def _source_quote_scopes(contract):
    """Scope examples to existing dialogue ambiguity, without choosing facts."""
    events = {row['id']: row for row in contract['projected']['events']}
    evidence = {row['id']: row for row in contract['projected']['evidence']}
    scopes = []
    for issue in contract['issues']:
        if issue['targetKind'] != 'event' or issue['field'] != 'sourceConsistency':
            continue
        event = events[issue['targetId']]
        references = list(dict.fromkeys(event['evidenceIds']
            + issue.get('metadata', {}).get('dependentSourceEvidenceIds', [])))
        speech = [evidence[eid] for eid in references if eid in evidence
            and evidence[eid]['kind'] in ('subtitle', 'speech')
            and evidence[eid]['sceneId'] == event['sceneId']
            and evidence[eid]['speakerId'] and evidence[eid]['speechMode'] == 'dialogue'
            and len(evidence[eid]['text'].strip()) >= 2]
        speakers = {row['speakerId'] for row in speech}
        profile = None
        if len(speakers) > 1:
            profile = 'multiple-dialogue-speakers'
        elif (len(speech) == 1 and event['speechMode'] == 'dialogue'
                and event['speakerId'] == speech[0]['speakerId']
                and event['speakerId'] in event['subjects']
                and speech[0]['text'] not in event['action']
                and event['action'] not in speech[0]['text']):
            profile = 'single-dialogue-action-restatement'
        if profile:
            scopes.append({'issueId': issue['id'], 'eventId': event['id'],
                'profile': profile, 'existingDialogueIds': [row['id'] for row in speech]})
    return scopes


def _scoped_source_quote_examples(contract):
    scopes = _source_quote_scopes(contract)
    if not scopes:
        return ''
    prefix = ('仅对以下sourceConsistency回答补充引用格式：'
        + json.dumps(scopes, ensure_ascii=False, separators=(',', ':'))
        + '这是原合同中的待核问题范围，不是人物、发话者或剧情结论；仍由你回看原片回答。'
        '每个subjectEvidence的sourceQuote只取自其evidenceIds中单一ID的完整原证据。'
        'role=speaker时取这条原字幕/原声text完整原字；visible_actor/mentioned_actor/affected仍按既有角色规则，'
        '从这条直接行动或受影响的原观察/原话取连续原字，不得改用背景字幕证明视觉行动。'
        '不能把两条text或观察拼接成一个sourceQuote，也不能改字、删空格、翻译或归一化原字。'
        'factQuote可取这一条原话/原观察中有具体行为的连续短句；它必须逐字出现在你修订的action/cause/result之一，'
        '因此修订事实可保留该主体自己的具体行为引语。不能只摘人名、泛化动词，不能删去其他已证实内容来凑交集。'
        '多个发话者每人分别引用自己一句的同ID完整原话，分别在修订事实中保留其引语；'
        '不能把主发话者的原话给其他主体，也不能让非主speaker借full-action转述桥通过。'
        '首轮优先按具体行为原话交集回答；只有role=speaker且personId等于本事件speakerId、同speechMode时，才满足现有完整转述桥：'
        'factQuote严格等于value.action整段（包括称谓、前缀及全部行动），sourceQuote严格等于单条同speaker原text整段，'
        '有一项不满足就不能用该桥。首轮schema不含quoteBinding时不得自行加该额外字段；'
        '只有已有格式纠正规格明确授权时才按规格添加quoteBinding，不能改事实、原字或证据来制造桥。'
        '以下均为无剧情的合成字段示例，只展示引用格式，禁止复制其ID、原句、人物或任何事实进本剧答案。')
    examples = []
    if any(scope['profile'] == 'multiple-dialogue-speakers' for scope in scopes):
        examples.append({'profile': 'multiple-dialogue-speakers',
            'syntheticExistingSpeech': [
                {'id': 'demo_speech_a', 'speakerId': 'demo_person_a', 'speechMode': 'dialogue', 'text': '我已提交样例甲。'},
                {'id': 'demo_speech_b', 'speakerId': 'demo_person_b', 'speechMode': 'dialogue', 'text': '我已确认样例乙。'},
                {'id': 'demo_speech_a_second', 'speakerId': 'demo_person_a', 'speechMode': 'dialogue', 'text': '我已封存样例丙。'}],
            'syntheticAnswer': {'resolved': True, 'existingEvidenceIds': ['demo_speech_a', 'demo_speech_b', 'demo_speech_a_second'],
                'newEvidence': [], 'notes': [], 'value': {
                    'subjects': ['demo_person_a', 'demo_person_b'], 'speakerId': 'demo_person_a',
                    'speechMode': 'dialogue', 'action': '示例主体甲说：“我已提交样例甲。”和“我已封存样例丙。”；示例主体乙说：“我已确认样例乙。”',
                    'cause': '', 'result': '', 'subjectEvidence': [
                        {'personId': 'demo_person_a', 'role': 'speaker', 'sourceQuote': '我已提交样例甲。',
                            'factQuote': '已提交样例甲。', 'evidenceIds': ['demo_speech_a']},
                        {'personId': 'demo_person_b', 'role': 'speaker', 'sourceQuote': '我已确认样例乙。',
                            'factQuote': '已确认样例乙。', 'evidenceIds': ['demo_speech_b']}]}}})
    if any(scope['profile'] == 'single-dialogue-action-restatement' for scope in scopes):
        examples.append({'profile': 'single-dialogue-action-restatement',
            'syntheticExistingSpeech': [
                {'id': 'demo_speech_a', 'speakerId': 'demo_person_a', 'speechMode': 'dialogue', 'text': '我已提交样例甲。'}],
            'syntheticAnswer': {'resolved': True, 'existingEvidenceIds': ['demo_speech_a'], 'newEvidence': [], 'notes': [],
                'value': {'subjects': ['demo_person_a'], 'speakerId': 'demo_person_a', 'speechMode': 'dialogue',
                    'action': '示例主体说：“我已提交样例甲。”', 'cause': '', 'result': '',
                    'subjectEvidence': [{'personId': 'demo_person_a', 'role': 'speaker',
                        'sourceQuote': '我已提交样例甲。', 'factQuote': '已提交样例甲。',
                        'evidenceIds': ['demo_speech_a']}]}}})
    return prefix + '合成示例：' + json.dumps(examples, ensure_ascii=False, separators=(',', ':'))


def patch_prompt(contract, video):
    """Return a non-conflicting prompt with no legacy row-copy instructions."""
    answer_instruction = 'answers以issueId为键，严格返回resolved、existingEvidenceIds、newEvidence、notes；已解决才返回value。'
    if any(issue['field'] in ('mediaTime', 'sourceConsistency')
           or issue['targetKind'] == 'relation'
           or issue['targetKind'] == 'evidence' and issue['field'] in PARTICIPANT_FIELDS
           for issue in contract['issues']):
        answer_instruction = ('answers以issueId为键，严格返回resolved、existingEvidenceIds、newEvidence、notes；'
            'resolved=true必须返回typed value且existingEvidenceIds/newEvidence至少一项非空，不能只返回修正值；resolved=false省略value。')
    unknown_cause_issues = [issue['id'] for issue in contract['issues']
        if issue['targetKind'] == 'event' and issue['field'] == 'cause'
        and issue.get('metadata', {}).get('unknownCauseRetained')]
    unsupported_cause_issues = [issue['id'] for issue in contract['issues']
        if issue['targetKind'] == 'event' and issue['field'] == 'cause'
        and issue.get('metadata', {}).get('classification')
            == 'critical_consequence_missing_same_event_evidence']
    dependent_cause_issues = [issue['id'] for issue in contract['issues']
        if issue['targetKind'] == 'event' and issue['field'] == 'cause'
        and issue.get('metadata', {}).get('causalDependency')]
    people = {person['id']: person for person in contract['projected']['persons']}
    requests = {request['id']: request for request in contract['projected']['evidenceRequests']}
    unknown_name_issues = [issue['id'] for issue in contract['issues']
        if issue['targetKind'] == 'person' and issue['field'] == 'name' and issue['blocking'] is False
        and requests.get(issue.get('metadata', {}).get('originalRequestId'), {}).get('field') == 'name_spelling'
        and people[issue['targetId']]['nameStatus'] == 'unknown' and not people[issue['targetId']]['name']]
    cause_instruction = '依赖cause或ending同次保持或修正，各自引用本次最终正确证据，不能在事件改了归属后继续用旧身份；未知原因可返回空cause并解释。'
    unknown_instruction = ''
    if unknown_cause_issues or dependent_cause_issues:
        cause_instruction = ('依赖cause或ending同次保持或修正，各自引用本次最终正确证据，不能在事件改了归属后继续用旧身份。'
            '只有metadata.causalDependency=true的cause问题允许以resolved=true、value=空字符串及同源引用撤回原来已填写但失去依据的原因，并在notes解释；这不表示揭示了新的动机。')
        if unknown_cause_issues:
            unknown_instruction += ('以下metadata.unknownCauseRetained=true的问题原原因已经为空，若原片仍未明确原因，只能resolved=false、'
                '省略value、existingEvidenceIds=[]、newEvidence=[]，疑点写notes；不能返回resolved=true与空value，也不能为了通过编动机；'
                '保留已经证实的行动和原未知请求。对应issueId：' + json.dumps(unknown_cause_issues, ensure_ascii=False, separators=(',', ':')) + '。')
    if unsupported_cause_issues:
        unknown_instruction += ('以下强后果原因已被同事件来源检查标为缺证，回看同片后若仍无明确原因，'
            '允许resolved=true、value为空字符串，保留已证实行动及同源证据引用，并在notes解释撤回未证原因；'
            '不能删行动、补新动机或跨事件借证。对应issueId：'
            + json.dumps(unsupported_cause_issues, ensure_ascii=False, separators=(',', ':')) + '。')
    if unknown_name_issues:
        unknown_instruction += ('以下可保留未知的姓名查询，若同一原片仍无目标人物的姓名原字及同人物证明，只能resolved=false、'
            '省略value、existingEvidenceIds=[]、newEvidence=[]，原因写notes；不得返回resolved=true与空name、空nameEvidence或nameStatus=unknown。'
            '这类查询不要求编出姓名；原片确有证明时仍按已有同人物姓名规则提供完整已解决回答。对应issueId：'
            + json.dumps(unknown_name_issues, ensure_ascii=False, separators=(',', ':')) + '。')
    overlap_evidence_issues = [issue['id'] for issue in contract['issues']
        if issue['targetKind'] == 'event' and issue['field'] == 'evidenceIds'
        and issue.get('metadata', {}).get('classification') ==
            'cross_scene_cross_mode_evidence_time_overlap']
    overlap_instruction = ''
    if overlap_evidence_issues:
        overlap_instruction = ('以下跨场景跨模式重叠问题必须显式回答最终事件证据集合：'
            + json.dumps(overlap_evidence_issues, ensure_ascii=False, separators=(',', ':'))
            + '。resolved=true时，value.evidenceIds必须与本回答existingEvidenceIds加newEvidence的ID集合完全一致；'
            '只能选择与目标事件同scene且时间相交的完整原证据，不能保留冲突pair，不能只改sourceConsistency六字段；'
            '程序不会替你删选或推断证据。无法核清时resolved=false并清空引用，问题保持blocking。')
    compact = {
        "episode": contract["episode"], "videoSHA256": video["sha256"],
        "durationSeconds": video["durationSeconds"],
        "sourceRawSha256": contract["sourceRawSha256"],
        "issueSetSha256": contract["issueSetSha256"],
        "issues": contract["issues"],
        "persons": contract["projected"]["persons"],
        "scenes": contract["projected"]["scenes"],
        "events": contract["projected"]["events"],
        "existingEvidence": contract["projected"]["evidence"],
        "evidenceRequests": contract["projected"]["evidenceRequests"],
        "ending": contract["projected"]["ending"],
        "endingEvidenceIds": contract["projected"]["endingEvidenceIds"],
    }
    identity_instruction = ''
    if contract.get('sourceIdentityConflictContext'):
        compact['sourceIdentityConflictContext'] = contract['sourceIdentityConflictContext']
        identity_instruction = ('本合同source_identity_conflict仅是原读矛盾，不证明前片姓名正确。'
            '同次核清identity/referenceMatch以及全部参与者、关系、事件和结尾消费者。'
            '该分类person.identity可由模型明确撤回无证姓名归属：name/nameEvidence为空、nameStatus=unknown、aliases=[]，'
            'role只写本片可证描述；notes必须明确写撤回原姓名归属及原名，并引用目标的本集visual证据。'
            'unknown匹配须anchorId=""、visualEvidenceIds=[]并说明；保留未知不编人。'
            '撤回姓名不允许旧姓名继续承载行动、因果或结尾；保留旧姓名时须给该姓名当前实际人物的直接同片证据。'
            '身份闭包所有问题仍必须明确回答，不能以姓名清空代替消费者核清。')
    return (
        "只回看同一完整原MP4，一次回答全部source issue，不审校正文、不增加模型回合。"
        f"固定协议为{PROTOCOL}。顶层必须返回protocol、kind、episode、sourceRawSha256、issueSetSha256、answers。"
        + answer_instruction
        + "existingEvidenceIds只能列合同existingEvidence中的ID，程序按ID读取不可变原行，不要复制或改写旧原话/观察/时间/人物字段。"
        "newEvidence只用于本轮确实新观察到的原片证据，必须使用合同中不存在的新ID，并完整填写typed行；禁止用旧ID伪造新事实。"
        "授权mediaTime只能返回start/end，授权参与者只能返回完整personIds、visiblePersonIds、mentionedPersonIds、speakerId；personIds必须包含每个visiblePersonIds、mentionedPersonIds及非空speakerId，被提及但未出镜的人也属于personIds；同一原证据的同一字段若答案冲突，整次补证失败。"
        "依赖event.speakerId问题与对应参与者问题一起明确回答，不能只改原声发话者而保留冲突事件发话者；未识别的事件发话者可返回空字符串并引用同源明确未知的原声/字幕。"
        "sourceConsistency完整返回subjects/speakerId/speechMode/action/cause/result/subjectEvidence；已知subjects每人给直接行动或受影响sourceQuote及同时出现在该摘句和修订事实的factQuote，不能把背景出镜当行动主体。已识别发话者在原声字幕中须同ID，未知发话者可subjects=[]/speakerId=空串并用未命名角色描述，保留已证实事件，不能猜人物。只检查合同授权依赖，不全文复核。"
        + cause_instruction
        + unknown_instruction
        + identity_instruction
        + overlap_instruction
        + "口部血迹或嘴角流血不等于吐血动作；ending同样只能使用endingEvidenceIds绑定的同人物片尾直接证据，不把早先后果写成片尾新发生。"
        "证据不足就resolved=false、value省略、existingEvidenceIds=[]、newEvidence=[]，原因写notes；禁止猜测姓名、发话者、回忆归属或因果。"
        "证据时间必须在issue授权窗口和真实MP4范围内，原raw和未授权事实保持不变。"
        + _scoped_source_role_instructions(contract)
        + _source_patch_reference_instructions(contract)
        + _source_fact_quote_instructions(contract)
        + _scoped_source_quote_examples(contract)
        + _local_topology_instructions(contract)
        + "合同：" + json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
    )


def _selected_subject_claim_indices(original, selected, required_subjects):
    if (not isinstance(selected, list) or len(selected) != len(required_subjects)
            or any(not isinstance(claim, dict) for claim in selected)
            or len({claim.get('personId') for claim in selected}) != len(required_subjects)
            or {claim.get('personId') for claim in selected} != set(required_subjects)):
        return None
    indices, start = [], 0
    for claim in selected:
        found = next((index for index in range(start, len(original)) if original[index] == claim), None)
        if found is None:
            return None
        indices.append(found)
        start = found + 1
    return indices


def validate_protocol_correction(previous, corrected, contract=None, correction_spec=None):
    """A correction can repair the envelope, never revise source judgments."""
    if not isinstance(previous, dict) or not isinstance(previous.get("answers"), dict):
        _fail("首个补丁没有可绑定的事实回答，不能重新猜测", "correction_changed_fact")
    if correction_spec is not None and correction_spec.get('profile') == CITATION_COMPLETION_PROFILE:
        _need(contract is not None, '来源引用补证必须绑定原合同')
        video = {'episode': contract['episode'], 'sha256': contract['videoSha256'],
            'durationSeconds': contract['durationSeconds']}
        expected = citation_completion_spec(correction_spec.get('originalSourceRaw'), contract, previous, video)
        if expected is None or v.digest(expected) != v.digest(correction_spec):
            _fail('来源引用补证规格未精确绑定完整原模型包及原合同', 'correction_changed_fact')
        if not isinstance(corrected, dict) or not isinstance(corrected.get('answers'), dict):
            _fail('来源引用补证丢失完整原回答', 'correction_changed_fact')
        try:
            v.conform(corrected, patch_schema(contract, video))
        except v.InvalidOutput as error:
            _fail('来源引用补证须保留完整typed封套和逐项回答：' + str(error), 'correction_changed_fact')
        owned_edits = (expected['correctableEdits'] + expected['lockedMetadataRestoration']
            + expected['nameProofCompletion'])
        for edit in owned_edits:
            answer = corrected['answers'][edit['issueId']]
            if answer['resolved'] is not True or 'value' not in answer:
                _fail('来源引用补证必须保留授权回答的完整已解决事实值', 'correction_changed_fact')
        for edit in expected['correctableEdits']:
            refs = corrected['answers'].get(edit['issueId'], {}).get('existingEvidenceIds')
            if (not _string_list(refs, allow_empty=False) or len(refs) != len(set(refs))
                    or not set(refs) <= set(edit['allowedEvidenceIds'])):
                _fail('来源引用补证只能由模型选择该目标的合法原证据ID', 'correction_changed_fact')
        for edit in expected['lockedMetadataRestoration']:
            value = corrected['answers'][edit['issueId']]['value'][edit['field'][len('value.'):]]
            if v.digest(value) != v.digest(edit['requiredValue']):
                _fail('只读姓名metadata只能由模型原样恢复原owned人物值', 'correction_changed_fact')
        for edit in expected['nameProofCompletion']:
            answer = corrected['answers'][edit['issueId']]
            if edit['field'] == 'value.nameEvidence':
                if not isinstance(answer['value']['nameEvidence'], str) or not answer['value']['nameEvidence'].strip():
                    _fail('姓名证明补证必须由模型返回非空原文摘录', 'correction_changed_fact')
            else:
                rows = answer['newEvidence']; index = edit['evidenceIndex']
                if not isinstance(rows, list) or index >= len(rows) or not isinstance(rows[index], dict):
                    _fail('姓名证明时间补证丢失原新证据行', 'correction_changed_fact')
                row = rows[index]; window = edit['allowedMediaWindow']
                if (row.get('id') != edit['evidenceId']
                        or any(type(row.get(key)) not in (int, float) or not math.isfinite(row[key]) for key in ('start', 'end'))
                        or not window['start'] <= row['start'] <= row['end'] <= window['end']):
                    _fail('姓名证明时间补证只能由模型明确返回该原行的合法同scene时段', 'correction_changed_fact')
        if v.digest(_citation_decision_projection(corrected, expected['correctableEdits'],
                expected['lockedMetadataRestoration'], expected['nameProofCompletion'])) != expected['factDecisionSha256']:
            _fail('来源引用补证改变了原时间值、事实、notes、新证据或未授权引用', 'correction_changed_fact')
        return {'protocolCorrectionSpecSha256': v.digest(expected), 'factsLocked': True,
            'sourceTimeValuesLocked': True, 'newEvidenceExceptAuthorizedProofFieldsLocked': True, 'otherReferencesLocked': True,
            'factDecisionSha256': expected['factDecisionSha256'], 'originalPatchSha256': v.digest(previous),
            'correctedPatchSha256': v.digest(corrected), 'originalPatchRaw': deepcopy(previous),
            'correctedPatchRaw': deepcopy(corrected), 'performedBy': 'source_model_proof_completion',
            'lockedMetadataRestorationSha256': v.digest(expected['lockedMetadataRestoration']),
            'nameProofCompletionSha256': v.digest(expected['nameProofCompletion']),
            'recoveryCategory': CITATION_COMPLETION_CATEGORY}
    if previous.get('kind') == 'source-patch':
        video = ({'episode': contract['episode'], 'sha256': contract['videoSha256'],
                  'durationSeconds': contract['durationSeconds']} if contract is not None else None)
        if (contract is None or correction_spec is not None
                or not _known_kind_protocol_mismatch(contract, previous, video)
                or not isinstance(corrected, dict) or corrected.get('kind') != PATCH_KIND
                or v.digest({key: value for key, value in previous.items() if key != 'kind'})
                    != v.digest({key: value for key, value in corrected.items() if key != 'kind'})):
            _fail('固定kind格式纠正只能改kind；其他完整原包、全部事实及来源必须原样保留',
                  'correction_changed_fact')
        return {'fixedEnvelopeField': 'kind', 'factsLocked': True, 'referencesLocked': True,
            'originalPatchSha256': v.digest(previous), 'correctedPatchSha256': v.digest(corrected),
            'preservedPayloadSha256': v.digest({key: value for key, value in previous.items() if key != 'kind'}),
            'originalPatchRaw': deepcopy(previous), 'correctedPatchRaw': deepcopy(corrected),
            'performedBy': 'source_model_protocol_correction'}
    if correction_spec is not None:
        _need(contract is not None, '格式纠正必须绑定原合同')
        expected = _format_correction_spec(contract, previous)
        if expected is None or expected != correction_spec:
            _fail('结构纠正规格未精确绑定原模型包和原问题集合', 'correction_changed_fact')
        selections = []
        for edit in correction_spec['correctableEdits']:
            answer = corrected.get('answers', {}).get(edit['issueId'], {})
            if edit['field'] == 'value.personIds':
                current = answer.get('value', {}).get('personIds')
                valid = (_string_list(current) and len(current) == len(set(current))
                    and set(current) == set(edit['requiredValue']))
            elif edit['field'] == 'graphicNameProof':
                current = answer.get('graphicNameProof')
                valid = current in edit['allowedValues']
            elif edit['field'] == 'value.subjectEvidence.quoteBinding':
                claims = answer.get('value', {}).get('subjectEvidence', [])
                valid = (isinstance(claims, list) and len(claims) > edit['claimIndex']
                    and isinstance(claims[edit['claimIndex']], dict)
                    and claims[edit['claimIndex']].get('quoteBinding') == edit['requiredValue'])
            elif edit['field'] == 'existingEvidenceIds':
                valid = (answer.get('existingEvidenceIds') == [] and answer.get('resolved') is False
                    and 'value' not in answer and answer.get('newEvidence') == [])
            elif edit['field'] == 'value.subjectEvidence':
                selected = answer.get('value', {}).get('subjectEvidence')
                indices = _selected_subject_claim_indices(edit['originalClaims'], selected, edit['requiredSubjects'])
                valid = (correction_spec['profile'] == SUBJECT_SELECTION_PROFILE
                    and correction_spec.get('subjectClaimSelectionAuthorized') is True
                    and edit['selectionMode'] == 'original-ordered-subsequence-one-per-subject'
                    and v.digest(edit['originalClaims']) == edit['originalClaimsSha256'] and indices is not None)
                if valid:
                    issue = next(i for i in contract['issues'] if i['id'] == edit['issueId'])
                    selections.append({'issueId': edit['issueId'], 'eventId': issue['targetId'],
                        'originalClaimsSha256': edit['originalClaimsSha256'],
                        'selectedClaimsSha256': v.digest(selected), 'selectedOriginalClaimIndices': indices,
                        'unselectedOriginalClaimIndices': [i for i in range(len(edit['originalClaims'])) if i not in indices],
                        'selectedPersonIds': [claim['personId'] for claim in selected],
                        'allOriginalClaimsRetainedInRaw': True, 'factsLocked': True,
                        'referencesLocked': True, 'performedBy': 'source_model_protocol_correction'})
            else:
                valid = False
            if not valid:
                _fail('格式纠正只允许精确授权标注或已显式参与者总集合，不能改事实或猜人', 'correction_changed_fact')
        if v.digest(_decision_projection(corrected, correction_spec['correctableEdits'])) != correction_spec['factDecisionSha256']:
            _fail('结构纠正改变了锁定的事实、子集、发话者、证据或决定', 'correction_changed_fact')
        receipt = {'protocolCorrectionSpecSha256': v.digest(correction_spec), 'factsLocked': True,
            'factDecisionSha256': correction_spec['factDecisionSha256']}
        if selections:
            receipt.update(subjectProofSelections=selections, subjectProofSelectionsSha256=v.digest(selections),
                originalPatchRaw=deepcopy(previous), correctedPatchRaw=deepcopy(corrected))
        return receipt
    for issue_id, old in previous["answers"].items():
        current = corrected.get("answers", {}).get(issue_id)
        if not isinstance(old, dict) or not isinstance(current, dict):
            _fail("结构纠正丢失原问题回答", "correction_changed_fact")
        for field in ("resolved", "value", "newEvidence"):
            if field in old and old[field] != current.get(field):
                _fail("结构纠正不得改变原事实回答：" + field, "correction_changed_fact")
        references = old.get("existingEvidenceIds")
        if _string_list(references) and set(references) != set(current.get("existingEvidenceIds", [])):
            _fail("结构纠正不得重新选择已有证据", "correction_changed_fact")


def protocol_correction_prompt(contract, video, failure, previous):
    """Supply the exact failed patch for one format-only correction."""
    spec = getattr(failure, 'protocol_correction_spec', None)
    if spec is not None:
        if spec.get('profile') == CITATION_COMPLETION_PROFILE:
            return (patch_prompt(contract, video)
                + '\n本次是一次受限的同片来源证明补证，不是纯格式纠正，也不是正文审校。仍读取同一完整原MP4。'
                  '上一完整JSON已明确给出合法scene/event.mediaTime时间值，但以下精确授权回答缺少来源ID。'
                  '只由你逐项确认原片并从该项allowedEvidenceIds选择非空、不重复的existingEvidenceIds。'
                  'allowedFinalEvidenceRows是同批已由模型明确修改并完整绑定的原行候选；候选不是程序选择或事实通过。'
                  '不能跨目标、跨场景、跨集借用证据，不能自造引用或增加newEvidence。'
                  '另外仅按lockedMetadataRestoration把name-only回答重复输出后漂移的aliases/role逐字恢复requiredValue原值；不能新增/改写别名、角色或身份。'
                  '仅按nameProofCompletion由你修正已验证失败的name-only证明：value.nameEvidence从本回答原选择来源中摘原文；newEvidence.mediaTime只由你核同一原行实际start/end且在allowedMediaWindow内。'
                  '不能自动裁句、剪时段、换人物/类型/场景/新证据ID，不能改证明原话或观察；每项必须由你据同一完整MP4选择明确来源。'
                  '除nameProofCompletion精确授权叶外，必须逐字保持原name/nameStatus/nameEvidence、resolved、所有source mediaTime value（包括数值类型）、notes、kind及全部其他回答和已有引用顺序；只改授权引用、只读metadata恢复和失败证明叶。'
                  '如候选不能证明原时间值，不能改值、猜事实或假装补证成功。保留完整原JSON，交给原完整校验真实拒绝。'
                  '本次共用既有唯一一次纠正额度，不增加第三回合；不生成正文、核心事件或人物。'
                + '\n精确纠正规格：' + json.dumps(spec, ensure_ascii=False, separators=(',', ':'))
                + '\n上一回合原JSON：' + json.dumps(previous, ensure_ascii=False, separators=(',', ':'), sort_keys=True))
        if spec.get('profile') == SUBJECT_SELECTION_PROFILE:
            return (patch_prompt(contract, video)
                + '\n上一完整原JSON仅重复列了同一主体的多条直接证明；所有原主体证明已经按原谓词逐条有效，事实与全部原字已锁定。'
                  '只在规格授权的value.subjectEvidence内由你从originalClaims选原有序子序列，每个requiredSubjects恰好一条。'
                  '不能重排、改写、拼接或新建任何claim，不能改personId/role/sourceQuote/factQuote/evidenceIds/既有quoteBinding。'
                  '全部原claim仍保留在上一原JSON；未入主体证明摘要的句子和原ID必须继续原样保留在action/cause/result和回答的证据引用。'
                  'subjects、speaker、mode、姓名、关系、全部事实、existingEvidenceIds和newEvidence原行及其他回答完全锁定；evidenceSelectionLocked锁这些引用和每条原claim内部ID，仅允许上述原claim数组选取。'
                  '若规格同时授权既有其他格式标注或冗余总集合，仅按各自规格改该字段；这共用既有唯一一次格式纠正，不增加回合或重读猜测。'
                + '\n精确纠正规格：' + json.dumps(spec, ensure_ascii=False, separators=(',', ':'))
                + '\n上一回合原JSON：' + json.dumps(previous, ensure_ascii=False, separators=(',', ':'), sort_keys=True))
        if spec.get('profile') == UNRESOLVED_CORRECTION_PROFILE:
            return (patch_prompt(contract, video)
                + '\n上一完整JSON仅未解决回答携带了不应有的引用；只清空精确规格中这些resolved=false回答的existingEvidenceIds为[]。'
                  '必须保持resolved=false、无value、newEvidence=[]；其他已解决回答的value、全部引用和证据原字、人物、时间、决定都不变。'
                  '若同次还需补冗余personIds总集合，只补原子集显式ID；仅此一次格式纠正，不追加来源判断。'
                + '\n精确纠正规格：' + json.dumps(spec, ensure_ascii=False, separators=(',', ':'))
                + '\n上一回合原JSON：' + json.dumps(previous, ensure_ascii=False, separators=(',', ':'), sort_keys=True))
        if spec.get('profile') == ANNOTATION_CORRECTION_PROFILE:
            return (patch_prompt(contract, video)
                + '\n上一完整原JSON的全部事实和完整原字已锁定；仅按下列精确规格添加协议证据类型标注，不改任何原字段。'
                  'graphicNameProof必须由你确认原证据确为目标人物角色姓名字牌，选allowedValues内完整原行；普通对白、文书假名、背景可见人物不能标成姓名字牌。'
                  'quoteBinding仅可标注同speaker/person/speechMode的完整原话对应完整原action转述；此标签不允许你改写action以制造逐字交集。'
                  '锁定subjects、speaker、mode、action、cause、result、name、aliases、role、sourceQuote、factQuote、证据选择和完整newEvidence、原话、时间、全部其他回答。'
                  '若本次同时有personIds冗余总集合纠正，只能补原子集已显式的ID；resolved=false的existingEvidenceIds仅按规格清[]，仍false、无value、newEvidence=[]。共用同一次格式纠正，不新增第三轮。'
                + '\n精确纠正规格：' + json.dumps(spec, ensure_ascii=False, separators=(',', ':'))
                + '\n上一回合原JSON：' + json.dumps(previous, ensure_ascii=False, separators=(',', ':'), sort_keys=True))
        return (patch_prompt(contract, video)
            + '\n上一完整原JSON仅遗漏冗余personIds总集合；只允许模型完成下列精确结构补全。'
              '必须保持resolved、value其他字段、visiblePersonIds、mentionedPersonIds、speakerId、'
              '全部existingEvidenceIds和newEvidence原行、姓名、原话、观察、时间及全部其他回答不变。'
              '不能删子集、删原personIds、换发话者或添加未在原子集/发话者中明确出现的人物。'
            + '\n精确纠正规格：' + json.dumps(spec, ensure_ascii=False, separators=(',', ':'))
            + '\n上一回合原JSON：' + json.dumps(previous, ensure_ascii=False, separators=(',', ':'), sort_keys=True))
    return (patch_prompt(contract, video)
        + "\n上一回合只出现了机读协议结构错误：" + str(failure)[:400]
        + "。只修正字段、类型和ID引用格式；保持同一MP4、同一raw哈希、同一issue集合。"
          "原回答的resolved、value和newEvidence不得修改，已有合法ID引用不得换选；事实不足不能通过重读补猜。"
        + "\n上一回合原JSON：" + json.dumps(previous, ensure_ascii=False, separators=(",", ":"), sort_keys=True))


def protocol_correction_schema(contract, video, failure):
    """Annotations exist only on the already-authorized single correction call."""
    result = deepcopy(patch_schema(contract, video))
    spec = getattr(failure, 'protocol_correction_spec', None) or {}
    if spec.get('profile') == CITATION_COMPLETION_PROFILE:
        for edit in spec['correctableEdits']:
            answer = result['properties']['answers']['properties'][edit['issueId']]
            props = answer['properties']
            props['resolved'] = {'type': 'boolean', 'const': True}
            props['value'] = {**props['value'], 'const': deepcopy(edit['lockedMediaTime'])}
            props['existingEvidenceIds'] = {'type': 'array', 'items': {'type': 'string',
                'enum': deepcopy(edit['allowedEvidenceIds'])}, 'minItems': 1, 'maxItems': len(edit['allowedEvidenceIds'])}
            props['newEvidence'] = {**props['newEvidence'], 'maxItems': 0}
            if 'value' not in answer['required']:
                answer['required'].append('value')
        for edit in spec['lockedMetadataRestoration']:
            props = result['properties']['answers']['properties'][edit['issueId']]['properties']['value']['properties']
            field = edit['field'][len('value.'):]
            props[field] = {**props[field], 'const': deepcopy(edit['requiredValue'])}
        return result
    for edit in spec.get('correctableEdits', []):
        props = result['properties']['answers']['properties'][edit['issueId']]['properties']
        if edit['field'] == 'graphicNameProof':
            props['graphicNameProof'] = _graphic_schema()
        elif edit['field'] == 'value.subjectEvidence.quoteBinding':
            props['value']['properties']['subjectEvidence']['items']['properties']['quoteBinding'] = {
                'type': 'string', 'const': QUOTE_BINDING}
        elif edit['field'] == 'value.subjectEvidence':
            typed = _validation_patch_schema(contract, video)['properties']['answers']['properties'][edit['issueId']]
            claim_item = deepcopy(typed['properties']['value']['properties']['subjectEvidence']['items'])
            claim_item['enum'] = deepcopy(edit['originalClaims'])
            props['value']['properties']['subjectEvidence'] = {'type': 'array',
                'items': claim_item,
                'minItems': len(edit['requiredSubjects']), 'maxItems': len(edit['requiredSubjects']),
                'description': '仅从完整原claim按原有序子序列选每个原subjects一条，原句/角色/人物/引用不得修改。'}
    return result
