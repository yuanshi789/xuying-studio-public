"""Compact, occurrence-bound identity decisions without exhaustive re-review.

This module supplies a model with suspicions, never elects a name by frequency,
and only applies explicitly selected, cited name spans. ``retain`` means the
model elected not to change the draft; it is not factual certification.
Historical video decisions are attributable model opinions, not approval flags.
All inputs remain immutable. Network calls and paid-call ledgers belong to the
runtime, outside this pure contract.
"""
from collections import defaultdict
from copy import deepcopy
import re

import desktop_identity_conflicts as identity
from desktop_identity_corrections import discover_correction_hints

PROTOCOL = 'practical-identity-v1'
BODY_FIELDS = identity.BODY_FIELDS
_GENERIC = frozenset(('女主人', '男主人', '女主角', '男主角', '女主管', '男主管',
    '小三', '第三者', '男士', '女士', '工作人员', '医护人员', '服务人员', '负责人'))
_GENERIC_DRESS = re.compile(r'.*(?:西装|便装|正装|休闲装|制服|白衣|黑衣|红衣|蓝衣|'
    r'长发|短发|眼镜|年轻|中年|老年)(?:男士|女士|男子|女子|男|女|青年)\Z')
_NARRATIVE_ROLE = re.compile(r'(?:男女|男|女)主(?:人|角|管)\Z')


class InvalidDecision(ValueError):
    pass


def _need(condition, message):
    if not condition:
        raise InvalidDecision(message)


def _digest(value):
    return identity._digest(value)


def _name(value, people=()):
    return (isinstance(value, str) and identity.HAN_NAME.fullmatch(value) is not None
        and value not in _GENERIC and not _GENERIC_DRESS.fullmatch(value)
        and not _NARRATIVE_ROLE.fullmatch(value)
        and not identity._reference_only(value, people))


def _inputs(sources, bodies):
    _need(isinstance(sources, dict) and isinstance(bodies, dict), '原读和正文须为分集映射')
    _need(all(type(ep) is int and ep > 0 for ep in sources), '原读集号无效')
    _need(all(type(ep) is int and ep > 0 and ep in sources for ep in bodies), '正文缺少原读集号')
    for body in bodies.values():
        _need(isinstance(body, dict) and all(isinstance(body.get(f), str) for f in BODY_FIELDS),
            '正文三个档位须为原始文本')


def _people(sources):
    result = []
    for episode, source in sorted(sources.items()):
        for index, person in enumerate(source.get('persons', [])):
            if not isinstance(person, dict) or not _name(person.get('name'), [person]):
                continue
            row = {'episode': episode, 'personIndex': index, 'name': person['name'],
                'nameEvidence': str(person.get('nameEvidence', ''))[:700],
                'description': str(person.get('description', person.get('appearance', person.get('role', ''))))[:500],
                'sourceSha256': _digest(source), 'personSha256': _digest(person)}
            row['id'] = 'source-' + _digest(row)[:24]
            result.append(row)
    return result


def _occurrence(episode, field, start, end, variant, bodies):
    text = bodies[episode][field]
    _need(text[start:end] == variant, '姓名位置与原文不一致')
    row = {'episode': episode, 'field': field, 'start': start, 'end': end,
        'variant': variant, 'context': identity._context(text, start, end)}
    return {'id': 'mention-' + _digest(row)[:24], **row}


def _discover(sources, bodies, people):
    groups, known_names = [], {row['name'] for row in people}
    for original in identity.discover_conflicts(sources, bodies):
        # A generic source label cannot seed arbitrary body substrings, e.g.
        # 西装男士 -> 西装男并. A real personal name in the same group survives.
        anchors = {row['person']['name'] for row in original['sourcePersons']
            if row['person']['name'] in known_names}
        variants = {name for name in original['variants'] if _name(name)
            and (name in anchors or any(identity._near(name, anchor, known_names) for anchor in anchors))}
        if len(variants) < 2:
            continue
        occurrences = [_occurrence(row['episode'], row['field'], row['start'], row['end'], row['variant'], bodies)
            for row in original['occurrences'] if row['field'] in BODY_FIELDS and row['variant'] in variants]
        if len({row['variant'] for row in occurrences}) < 2:
            continue
        groups.append({'kind': 'spelling-suspicion', 'parentGroupIds': [original['id']],
            'variants': sorted(variants), 'occurrences': occurrences, 'hints': []})
    for hint in discover_correction_hints(sources, bodies):
        names = {name for name in hint['candidateNames'] if name in known_names}
        if len(names) < 2:
            continue
        episode = hint['targetEpisode']
        occurrences = [_occurrence(episode, field, start, end, name, bodies)
            for field in BODY_FIELDS for start, end, name in identity._literal_spans(bodies[episode][field], names)]
        if occurrences:
            groups.append({'kind': 'explicit-attribution-hint', 'parentGroupIds': [hint['id']],
                'variants': sorted(names), 'occurrences': occurrences,
                'hints': [{'episode': episode, 'triggerEpisode': hint['triggerEpisode'], 'text': hint['note']} ]})
    # Merge overlapping authorization scopes so two decisions cannot govern the
    # same span. This only combines material, never decides whether names match.
    merged = []
    for group in groups:
        ids = {row['id'] for row in group['occurrences']}
        overlap = [old for old in merged if ids.intersection(row['id'] for row in old['occurrences'])]
        for old in overlap:
            merged.remove(old)
            group['variants'] = sorted(set(group['variants']) | set(old['variants']))
            group['parentGroupIds'] = sorted(set(group['parentGroupIds']) | set(old['parentGroupIds']))
            group['occurrences'] = list({row['id']: row for row in group['occurrences'] + old['occurrences']}.values())
            group['hints'] += old['hints']
            if old['kind'] == 'explicit-attribution-hint':
                group['kind'] = old['kind']
        group['occurrences'].sort(key=lambda row: (row['episode'], row['field'], row['start']))
        merged.append(group)
    for group in merged:
        group['id'] = 'practical-group-' + _digest(group)[:24]
    return sorted(merged, key=lambda group: group['id'])


def _history(opinions, bodies):
    result, seen = [], set()
    for opinion in opinions:
        _need(isinstance(opinion, dict), '历史模型意见结构无效')
        episode, decision = opinion.get('episode'), opinion.get('decision')
        _need(type(episode) is int and episode in bodies and isinstance(decision, dict), '历史模型意见缺少目标集或裁决')
        _need(isinstance(opinion.get('id'), str) and opinion['id'], '历史模型意见缺少可追溯编号')
        names = {decision.get('canonicalName')}
        names.update(row.get('canonicalName') for row in decision.get('occurrences', []) if isinstance(row, dict))
        names = sorted(name for name in names if _name(name))
        row = {'sourceId': opinion['id'], 'episode': episode,
            'status': opinion.get('status', 'uncommitted'), 'names': names,
            'resolution': decision.get('resolution', ''), 'reason': str(decision.get('reason', ''))[:900],
            'decisionSha256': _digest(decision), 'isModelOpinion': True}
        row['id'] = 'decision-' + _digest(row)[:24]
        _need(row['id'] not in seen, '历史模型意见重复')
        seen.add(row['id'])
        result.append(row)
    return sorted(result, key=lambda row: (row['episode'], row['id']))


def _scene_context(source, names):
    scenes = source.get('scenes', [])
    if not isinstance(scenes, list):
        return []
    useful = [scene for scene in scenes if any(name in str(scene) for name in names)]
    selected = (useful or scenes)[:3]
    # Original observations are model-produced navigation, not independent
    # factual verification. Keep their field structure while bounding prompt.
    return [{key: deepcopy(value) if not isinstance(value, str) else value[:700]
        for key, value in scene.items() if key not in ('frames', 'images', 'path')}
        for scene in selected if isinstance(scene, dict)]


def build_material(sources, bodies, history_opinions=(), max_video_targets=3):
    """Build immutable model input from original observations and exact spans.

    history_opinions: [{id, episode, decision, status?}], where decision is an
    already-paid full-video response. The runtime must authenticate its origin.
    """
    _inputs(sources, bodies)
    _need(type(max_video_targets) is int and 0 <= max_video_targets <= 6, '补读集数上限无效')
    people = _people(sources)
    groups = _discover(sources, bodies, people)
    history = _history(history_opinions, bodies)
    used_sources, used_decisions, episode_names = {}, {}, defaultdict(set)
    for group in groups:
        episodes = {row['episode'] for row in group['occurrences']}
        refs = []
        for name in group['variants']:
            candidates = [row for row in people if row['name'] == name]
            candidates.sort(key=lambda row: (
                not bool(identity.NAMING_MARKER.search(row['nameEvidence'])),
                row['episode'] not in episodes, row['episode'], row['personIndex']))
            # Up to three original observations per spelling; no frequency vote.
            for row in candidates[:3]:
                used_sources[row['id']] = deepcopy(row)
                refs.append(row['id'])
        opinions = [row for row in history if row['episode'] in episodes]
        for row in opinions:
            used_decisions[row['id']] = row
        group['sourceRefs'] = refs
        group['decisionRefs'] = [row['id'] for row in opinions]
        for episode in episodes:
            episode_names[episode].update(group['variants'])
    value = {'protocol': PROTOCOL, 'sourceSetSha256': _digest(sources),
        'bodySetSha256': _digest(bodies), 'maxVideoTargets': max_video_targets,
        'groups': groups, 'sourceReferences': list(used_sources.values()),
        'decisionReferences': list(used_decisions.values()),
        'episodeContexts': [{'episode': episode, 'scenes': _scene_context(sources[episode], names)}
            for episode, names in sorted(episode_names.items())],
        'policy': {'similarNamesAreNotErrors': True, 'retainMinorOrUncertain': True,
            'doNotShortenExistingFullNames': True, 'doNotChooseByFrequency': True,
            'onlyExplicitLocalNamePatches': True, 'referencesAreModelObservations': True,
            'programCertifiedFactualAccuracy': False}}
    value['materialSha256'] = _digest(value)
    return value


def _object(properties):
    return {'type': 'object', 'properties': properties, 'required': list(properties), 'additionalProperties': False}


def subset_material(material, group_ids):
    """Project one or more groups for a bounded request, keeping body binding."""
    _need(material.get('materialSha256') == _digest({k: val for k, val in material.items() if k != 'materialSha256'}),
        '人物归并输入材料变化')
    _need(isinstance(group_ids, (list, tuple)) and all(isinstance(value, str) for value in group_ids)
        and len(group_ids) == len(set(group_ids)), '人物分组请求编号无效')
    requested = set(group_ids)
    groups = [deepcopy(group) for group in material['groups'] if group['id'] in requested]
    _need({group['id'] for group in groups} == requested, '人物分组请求包含未知组')
    source_ids = {ref for group in groups for ref in group['sourceRefs']}
    decision_ids = {ref for group in groups for ref in group['decisionRefs']}
    episodes = {row['episode'] for group in groups for row in group['occurrences']}
    value = {key: deepcopy(val) for key, val in material.items() if key not in
        ('materialSha256', 'groups', 'sourceReferences', 'decisionReferences', 'episodeContexts')}
    value.update(groups=groups,
        sourceReferences=[deepcopy(row) for row in material['sourceReferences'] if row['id'] in source_ids],
        decisionReferences=[deepcopy(row) for row in material['decisionReferences'] if row['id'] in decision_ids],
        episodeContexts=[deepcopy(row) for row in material['episodeContexts'] if row['episode'] in episodes])
    value['materialSha256'] = _digest(value)
    return value


def response_schema(material, video_episode=None):
    """One compact explicit disposition for every supplied suspicion group.

    Once the runtime has attached the concrete episode video, asking for a
    second ``needs_video`` decision is a protocol dead end: the model already
    has the only media it is allowed to inspect for this group.  The bound
    video request therefore narrows the action enum to the two terminal
    decisions (``retain`` or ``patch``) and requires an empty episode list.
    The default schema remains unchanged for the initial, text-only review.
    """
    text = {'type': 'string'}
    group_id = {'type': 'string'}
    if material['groups']:
        group_id['enum'] = [group['id'] for group in material['groups']]
    patch = _object({'occurrenceId': text, 'name': text,
        'referenceIds': {'type': 'array', 'items': text, 'minItems': 1, 'maxItems': 4}})
    bound_to_video = video_episode is not None
    actions = ['retain', 'patch'] if bound_to_video else ['retain', 'patch', 'needs_video']
    episodes = {'type': 'array', 'items': {'type': 'integer', 'minimum': 1},
        'maxItems': 0 if bound_to_video else material['maxVideoTargets']}
    decision = _object({'groupId': group_id, 'action': {'type': 'string', 'enum': actions},
        'reason': {'type': 'string', 'minLength': 1, 'maxLength': 900},
        'patches': {'type': 'array', 'items': patch},
        'episodes': episodes})
    return _object({'decisions': {'type': 'array', 'items': decision,
        'minItems': len(material['groups']), 'maxItems': len(material['groups'])}})


def validate_decisions(raw, material, bodies):
    """Validate and apply only cited exact-name patches; never rewrite notes.

    No-change and unresolved outcomes keep the original bytes. ``needsVideo``
    lists bounded target episodes; the runtime decides how to supply the media.
    Existing call budgets, proofs and ledgers must not be rewritten by callers.
    """
    _need(isinstance(material, dict) and material.get('protocol') == PROTOCOL, '人物归并合同版本无效')
    _need(material.get('materialSha256') == _digest({k: val for k, val in material.items() if k != 'materialSha256'}),
        '人物归并输入材料变化')
    _need(material['bodySetSha256'] == _digest(bodies), '人物归并正文已变化')
    _need(isinstance(raw, dict) and set(raw) == {'decisions'} and isinstance(raw['decisions'], list), '人物归并响应结构无效')
    groups = {group['id']: group for group in material['groups']}
    sources = {row['id']: row for row in material['sourceReferences']}
    opinions = {row['id']: row for row in material['decisionReferences']}
    seen, planned, retained, needs_video = set(), [], [], set()
    for decision in raw['decisions']:
        _need(isinstance(decision, dict) and set(decision) == {'groupId', 'action', 'reason', 'patches', 'episodes'}, '人物归并裁决字段无效')
        group_id = decision['groupId']
        _need(isinstance(group_id, str) and group_id in groups and group_id not in seen, '人物归并组遗漏、重复或越界')
        seen.add(group_id)
        group = groups[group_id]
        _need(isinstance(decision['reason'], str) and 0 < len(decision['reason'].strip()) <= 900, '人物归并缺少判断理由')
        action, patches, episodes = decision['action'], decision['patches'], decision['episodes']
        _need(action in ('retain', 'patch', 'needs_video') and isinstance(patches, list) and isinstance(episodes, list), '人物归并动作无效')
        if action == 'retain':
            _need(not patches and not episodes, '保留裁决不能同时修改或补读')
            retained.append({'groupId': group_id, 'reason': decision['reason'], 'factualVerification': False})
            continue
        occurrence_map = {row['id']: row for row in group['occurrences']}
        if action == 'needs_video':
            allowed = {row['episode'] for row in occurrence_map.values()}
            _need(not patches and episodes and all(type(ep) is int and ep in allowed for ep in episodes)
                and len(episodes) == len(set(episodes)), '补读只能指定当前疑点涉及的具体集')
            needs_video.update(episodes)
            continue
        _need(patches and not episodes, '改名须指定具体位置，不得同时请求补读')
        selected = set()
        for patch in patches:
            _need(isinstance(patch, dict) and set(patch) == {'occurrenceId', 'name', 'referenceIds'}, '改名字段无效')
            ident, name, refs = patch['occurrenceId'], patch['name'], patch['referenceIds']
            _need(isinstance(ident, str) and ident in occurrence_map and ident not in selected, '改名位置重复或越界')
            selected.add(ident)
            occurrence = occurrence_map[ident]
            old = occurrence['variant']
            _need(_name(name) and name != old, '只能修正为既有明确人名，不能替换成称谓或提交空改动')
            _need(not (len(name) < len(old) and (old.startswith(name) or old.endswith(name))),
                '不能仅因简称或全名证据不足而缩短已有姓名')
            _need(isinstance(refs, list) and 1 <= len(refs) <= 4 and all(isinstance(ref, str) for ref in refs)
                and len(set(refs)) == len(refs), '改名缺少唯一来源引用')
            supported = False
            for ref in refs:
                if ref in group['sourceRefs']:
                    _need(ref in sources, '人物原读引用丢失')
                    supported = supported or sources[ref]['name'] == name
                elif ref in group['decisionRefs']:
                    _need(ref in opinions and opinions[ref]['episode'] == occurrence['episode'], '视频裁决引用不属于当前目标集')
                    supported = supported or name in opinions[ref]['names']
                else:
                    raise InvalidDecision('改名引用不属于当前人物组')
            _need(supported, '改名未引用包含该姓名的既有原读或本集视频裁决')
            episode, field, start, end = (occurrence[key] for key in ('episode', 'field', 'start', 'end'))
            _need(field in BODY_FIELDS and type(start) is int and type(end) is int
                and 0 <= start < end <= len(bodies[episode][field])
                and bodies[episode][field][start:end] == old, '改名精确位置与原正文不一致')
            planned.append({'groupId': group_id, 'occurrenceId': ident, 'episode': episode,
                'field': field, 'start': start, 'end': end, 'before': old, 'after': name,
                'referenceIds': list(refs), 'reason': decision['reason']})
    _need(seen == set(groups), '人物归并裁决必须覆盖全部组')
    _need(len(needs_video) <= material['maxVideoTargets'], '补读集数超过本轮上限')
    revised = deepcopy(bodies)
    by_field = defaultdict(list)
    for patch in planned:
        by_field[(patch['episode'], patch['field'])].append(patch)
    for (episode, field), rows in by_field.items():
        previous = -1
        for row in sorted(rows, key=lambda item: item['start']):
            _need(row['start'] >= previous, '不同裁决的改名位置重叠')
            previous = row['end']
        for row in sorted(rows, key=lambda item: item['start'], reverse=True):
            text = revised[episode][field]
            revised[episode][field] = text[:row['start']] + row['after'] + text[row['end']:]
    return {'protocol': PROTOCOL, 'materialSha256': material['materialSha256'],
        'bodies': revised, 'patches': planned, 'retained': retained,
        'needsVideo': sorted(needs_video), 'decisions': deepcopy(raw['decisions']),
        'programCertifiedFactualAccuracy': False}
