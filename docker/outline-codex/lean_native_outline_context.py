"""Keep current facts intact; index prior identity and causal context once."""
from copy import deepcopy
from pathlib import Path
import json
import native_cast_index as cast_index
import source_coverage_integrity as source_coverage


CONTEXT_PROFILE = 'native-onepass-blind-cast-local-spelling-context-v4'
SEMANTIC_CONTEXT_PROFILE = 'native-onepass-selected-context-semantic-v1'
PERSON_FIELDS = ('id', 'name', 'nameStatus', 'nameEvidence', 'role', 'aliases', 'relations', 'referenceMatch')
EVENT_FIELDS = ('id', 'sceneId', 'start', 'end', 'mode', 'subjects', 'speakerId',
                'speechMode', 'action', 'cause', 'result', 'evidenceIds')
SCENE_FIELDS = ('id', 'start', 'end', 'mode')
EVIDENCE_FIELDS = ('id', 'sceneId', 'start', 'end', 'kind', 'personIds', 'visiblePersonIds', 'mentionedPersonIds', 'speakerId',
                   'speechMode', 'text', 'observation')
FACT_FIELDS = {'episode', 'persons', 'scenes', 'events', 'evidence', 'ending', 'endingEvidenceIds', 'notes', 'evidenceRequests'}


class ContextProjectionError(ValueError):
    pass


def _require(condition, message):
    if not condition:
        raise ContextProjectionError(message)


def compact(value):
    # RunStore persists JSON with sorted object keys. Use the same stable
    # object representation at first write, while preserving every value and
    # array order, so an unchanged source can recreate the exact request.
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def body_template(rows):
    """Only the body worksheet is relevant to this stage; retain its exact cells."""
    _require(isinstance(rows, list), '模板正文材料必须为原工作簿行')
    selected = []
    for row in rows:
        _require(isinstance(row, dict), '模板材料行格式不正确')
        if row.get('sheetName') != '原文大纲':
            continue
        _require(type(row.get('rowNumber')) is int and isinstance(row.get('cells'), list)
                 and all(isinstance(value, str) for value in row['cells']), '原文大纲行号或单元格不正确')
        selected.append([row['rowNumber'], deepcopy(row['cells'])])
    _require(bool(selected), '未找到模板原文大纲正文列')
    return {'sheet': '原文大纲', 'rows': selected}


def facts_sequence(facts):
    """Column names appear once; every original fact value remains present."""
    _require(isinstance(facts, dict) and set(facts) == FACT_FIELDS, '原片事实字段变化，禁止静默裁剪')
    _require(isinstance(facts['persons'], list) and isinstance(facts['events'], list), '人物或事件不是数组')
    value = {key: deepcopy(facts[key]) for key in ('episode', 'ending', 'endingEvidenceIds', 'notes', 'evidenceRequests')}
    for key, fields in (('persons', PERSON_FIELDS), ('scenes', SCENE_FIELDS),
                        ('events', EVENT_FIELDS), ('evidence', EVIDENCE_FIELDS)):
        value[key + 'Fields'] = list(fields)
        value[key] = []
        for row in facts[key]:
            _require(isinstance(row, dict) and set(row) == set(fields), '原片人物或事件字段变化，禁止静默裁剪')
            value[key].append([deepcopy(row[field]) for field in fields])
    _require(restore_facts(value) == facts, '事实投射不可逆，禁止发送给模型')
    return value


def restore_facts(value):
    """Used by the mechanical preservation contract, never by a model call."""
    result = {key: deepcopy(value[key]) for key in ('episode', 'ending', 'endingEvidenceIds', 'notes', 'evidenceRequests')}
    for key, fields in (('persons', PERSON_FIELDS), ('scenes', SCENE_FIELDS),
                        ('events', EVENT_FIELDS), ('evidence', EVIDENCE_FIELDS)):
        _require(value.get(key + 'Fields') == list(fields), '事实列序发生变化')
        result[key] = []
        for row in value[key]:
            _require(isinstance(row, list) and len(row) == len(fields), '事实行列数不一致')
            result[key].append({field: deepcopy(item) for field, item in zip(fields, row)})
    return result


def _prior_episode(facts, selected_events, context_role):
    # All recent actions/causes/results are present. Older episodes include
    # only actions involving an explicitly matched named person. Prior raw
    # transcripts and scene tables stay in immutable source packets; they are
    # not repeated in a prompt for a different episode.
    return {'episode': facts['episode'], 'contextRole': context_role,
        'sourceFactsSha256': _digest(facts), 'eventFields': list(EVENT_FIELDS),
        'events': [[deepcopy(row[field]) for field in EVENT_FIELDS] for row in selected_events],
        'ending': facts['ending'], 'notes': deepcopy(facts['notes']),
        'selectedEventIds': [row['id'] for row in selected_events],
        'totalSourceEvents': len(facts['events'])}


def _digest(value):
    import hashlib
    return hashlib.sha256(compact(value).encode()).hexdigest()


def semantic_context(prior):
    """Return only context that can change the body prompt's meaning.

    ``relatedOlderAvailable`` describes candidate older episodes that were
    inspected but not selected. It is diagnostic admission metadata: it does
    not add a person, event, source fact, ending, note, or instruction to the
    prompt. Keep selected episodes and their sourceFactsSha256 intact so any
    actual source or attribution change still invalidates a text cache.
    """
    _require(isinstance(prior, dict)
             and prior.get('classification') == 'fresh_prior_source_context_not_current_episode_events'
             and prior.get('contextProfile') == CONTEXT_PROFILE,
             '正文缓存缺少当前语义前文上下文')
    result = deepcopy(prior)
    result.pop('relatedOlderAvailable', None)
    for episode in result['episodes']:
        episode['notes'] = source_coverage.story_notes(episode['notes'])
    result['semanticContextProfile'] = SEMANTIC_CONTEXT_PROFILE
    return result


def related_context(episode, facts, fresh_sources, terminal_sources, expected_episodes=None):
    """Only this run's prior fresh observations; no summaries, passed drafts or external text."""
    selected_episodes = set(expected_episodes) if expected_episodes is not None else set(range(1, episode))
    recent = [number for number in (episode - 2, episode - 1) if number in selected_episodes]
    _require(set(recent) <= set(terminal_sources), '相邻集来源未结束，不能假称前文完整')
    # Role labels such as 本宫/贵妃 are not enough to join two identities.
    # A match must contain at least one explicit source name on both sides.
    current_names = {person['name'] for person in facts['persons'] if person['name']}
    current_aliases = {alias for person in facts['persons'] if person['name'] for alias in person['aliases']}
    current_anchors = {person['referenceMatch']['anchorId'] for person in facts['persons']
        if person['referenceMatch']['status'] == 'matched' and person['referenceMatch']['visualEvidenceIds']}
    matched = set()
    for number, packet in fresh_sources.items():
        if number >= episode - 2:
            continue
        prior_names = {person['name'] for person in packet['facts']['persons'] if person['name']}
        prior_aliases = {alias for person in packet['facts']['persons'] if person['name'] for alias in person['aliases']}
        named_anchors = {person['referenceMatch']['anchorId'] for person in packet['facts']['persons']
            if person['name'] and person['nameStatus'] == 'visible_spelling'
            and person['referenceMatch']['status'] == 'matched' and person['referenceMatch']['visualEvidenceIds']}
        if current_names & (prior_names | prior_aliases) or current_aliases & prior_names or current_anchors & named_anchors:
            matched.add(number)
    # Older relevant context is explicit and bounded. The complete source packets
    # remain on disk, and this projection declares which ones were included.
    selected_older = sorted(matched)[-2:]
    selected = sorted({*recent, *selected_older} & set(fresh_sources))
    index_by_person, episodes = {}, []
    for number in selected:
        source = fresh_sources[number]['facts']
        # Validate the complete source contract before any purposeful selection.
        facts_sequence(source)
        matched_ids = {person['id'] for person in source['persons'] if person['name'] and
            (person['name'] in current_names | current_aliases or set(person['aliases']) & current_names
                or person['nameStatus'] == 'visible_spelling'
                and person['referenceMatch']['status'] == 'matched'
                and person['referenceMatch']['visualEvidenceIds']
                and person['referenceMatch']['anchorId'] in current_anchors)}
        chosen_events = source['events'] if number in recent else [row for row in source['events']
            if set(row['subjects']) & matched_ids or row['speakerId'] in matched_ids]
        needed_people = {pid for row in chosen_events for pid in (*row['subjects'], row['speakerId']) if pid}
        # Relations can introduce another endpoint; include each endpoint once.
        needed_people |= {relation['personId'] for person in source['persons'] if person['id'] in needed_people
            for relation in person['relations']}
        for person in source['persons']:
            if person['id'] not in needed_people and number not in recent:
                continue
            key = compact(person)
            if key not in index_by_person:
                index_by_person[key] = {'sourceRefs': [], 'person': deepcopy(person)}
            index_by_person[key]['sourceRefs'].append({'episode': number, 'personId': person['id']})
        episodes.append(_prior_episode(source, chosen_events, 'recent-complete-actions' if number in recent else 'related-person-actions'))
    return {'classification': 'fresh_prior_source_context_not_current_episode_events',
        'contextProfile': CONTEXT_PROFILE,
        'recentRequested': recent, 'recentUnavailable': [number for number in recent if number not in fresh_sources],
        'relatedOlderSelected': selected_older, 'relatedOlderAvailable': sorted(matched),
        'personIndex': list(index_by_person.values()),
        'episodes': episodes,
        'instruction': 'personIndex每项sourceRefs标明集号和本集人物编号，编号只在各自集内有效。最近两集保留全部行动、因果、结尾和备注；更早只选明确姓名相关行动，未重复旧字幕/镜头表。仅用于关系、同名消歧和本集明确引用的前因，不把旧行动当本集剧情，不凭相同身份称谓合并人物；缺少来源保留notes。'}


def repair_attribution_context(prior, cast):
    """Keep the same source identity context in a local revision, without drafts."""
    _require(isinstance(prior, dict)
             and prior.get('classification') == 'fresh_prior_source_context_not_current_episode_events'
             and prior.get('contextProfile') == CONTEXT_PROFILE,
             '局部修订缺少首写时同一原片前文上下文，禁止自行重建人物来源')
    return ('\n局部修订沿用首写已绑定的来源人物与前文，不能仅因本集persons.name为空就将已有同锚点、前文可见原字确证的姓名退成泛称。'
        '本集有姓名原字时以本集为准；本集未知且同opaque锚点在fresh前文有可见原字依据时才采用前文姓名；'
        'unknown匹配、字面冲突、只有角色称谓或衣服相似仍保留未知。前文是关系和已明确前因的来源，不是本集新发生剧情。'
        '\n首写同一盲化外观索引：' + compact(cast_index.blind_context(cast))
        + '\n首写同一相关前文：' + compact(semantic_context(prior)))


def body_prompt(template_rows, facts, prior=None, cast=None):
    template, sequence = body_template(template_rows), facts_sequence(facts)
    sequence['notes'] = source_coverage.story_notes(sequence['notes'])
    skill_path = Path(__file__).resolve().parent / 'skills/video-outline-extract/SKILL.md'
    skill = skill_path.read_text(encoding='utf-8')
    marker = '\n## 分集正文\n'
    _require(skill.count(marker) == 1, '本次新流程缺少唯一分集正文技能')
    body_skill = skill.split(marker, 1)[1].strip()
    return ('依据模板正文列和本集原片事实一次生成，正文阶段技能：\n' + body_skill
        + '\n净字数（Unicode字母数字各计1；标点空白不计）依次45-55、180-220、450-550。'
        '姓名以本集独立字幕/姓名字卡原字为准，禁止以人物索引候选名、canonicalName或notes覆盖本集姓名。'
        '本集姓名未知时，仅在本集visual已匹配的opaque锚点与当前fresh前文同一锚点且前文姓名有可见原字证据时，才可采用该前文来源姓名；'
        '前文同一锚点出现字面冲突不能投票择一，保留未知与notes，不自定别名；索引本身不是姓名证据。'
        'unknown匹配不补名，不凭角色称谓推出身份。visiblePersonIds是画面人物，mentionedPersonIds是被说到者，'
        'speakerId是实际对白/旁白主体，不能按画面人物转移第一人称旁白。'
        'personsFields/eventsFields/scenesFields/evidenceFields是后续数组列名，全部事实按列顺序保持关联。'
        '\n模板正文原单元格：' + compact(template)
        + '\n本集完整事实（按列顺序，无裁剪）：' + compact(sequence)
        + ('\n跨集盲化外观索引（只有opaque ID和外观，不是姓名或本集新发生剧情）：' + compact(cast_index.blind_context(cast)) if cast else '')
        + ('\n相关前文（本次fresh source，非本集新发生剧情）：' + compact(semantic_context(prior)) if prior else ''))
