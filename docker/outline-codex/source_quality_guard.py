"""Narrow source and prose constraints; mechanical support is not factual QA.

No names or story facts are authored here. Inconsistent observations are sent
back to the source model, and prose claims must cite the same event and person.
"""
from copy import deepcopy
import re

import validation as v

PROFILE = 'same-event-critical-consequence-local-spelling-v1'
CROSS_MODE_OVERLAP_PROFILE = 'cross-scene-cross-mode-evidence-time-overlap-v1'
CRITICAL = {
    'blood': r'吐(?:出)?(?:了)?(?:鲜血|血)|口吐(?:鲜血|血)|咳(?:出)?(?:鲜血|血)|喷(?:出)?(?:鲜血|血)|呕血',
    'bleeding': r'流(?:出)?(?:鲜血|血)|流下鲜血|出血|淌(?:出)?(?:鲜血|血)|渗(?:出)?(?:鲜血|血)|滴(?:下|落)?(?:鲜血|血)|血流|鲜血(?:流|淌)',
    'death': r'死亡|死去|身亡|丧命|毙命|殒命|死了|死在|(?:杀|毒|烫|烧|打|勒|掐|刺|砍|逼|处|致|而|射)死|断气|射杀|自尽|自杀',
    'poison': r'中毒|毒发|服毒|被下毒|遭下毒',
}
PATTERNS = {key: re.compile(value) for key, value in CRITICAL.items()}
NONASSERTIVE = re.compile(r'(?:没有|并未|没死在|未死在|未曾|不曾|未见|未出现|尚未|不会|没能|没有证据|看不出|不能确定|疑似|可能|或许|怀疑|扬言|威胁|打算|想要|计划|若|如果|一旦)')
CLAUSE = re.compile(r'[。！？；;\n，,]')
DOWNFLOW_NONASSERTIVE = re.compile(
    r'(?:没(?:再|见|让)?|要让)'
    r'(?:(?:他|她|其|自己|本人|对方|某人|[\u3400-\u9fff]人)'
    r'|(?:(?:这|那)(?:个|名|位)?)?(?:女子|男子|姑娘|男人|女人|贵妃|夫人|小姐))?'
    r'(?:的)?(?:嘴角|口角|嘴边|伤口)?$')


def _source_person_names(people):
    return tuple({value for person in people for value in [person['name'], *person['aliases']] if value})


def _english_active_bleeding(text):
    """Recognize explicit English blood flow, never static marks or vomiting.

    The caller still requires the same original event, subject and direct proof.
    This parser only adds language coverage; it does not assign an actor.
    """
    pattern = re.compile(r'\bblood\s+(?:(?:appears|appeared)\s+and\s+)?'
        r'(?:drips|dripped|flows|flowed)\b', re.I)
    nonassertive = re.compile(r"\b(?:no|not|never|without|may|might|could|would|should|will|"
        r"can|cannot|if|unless|whether|perhaps|possibly|hypothetically|hypothetical|"
        r"suppose|assuming|imagine|intends?|intended|intention|plans?|planned|"
        r"wants?|wanted|wishes?|hopes?|expects?|expected|anticipates?|anticipated|"
        r"later|tomorrow|future|soon|unlikely|uncertain|predicted|prediction|"
        r"imagination|imaginary|imagined|dream|hypothesized|hypothesised|"
        r"dried|dry|stains?|marks?|residue|words?|phrase|caption|sign|printed|"
        r"prop|simulated|fake|apparently|suspected|unconfirmed|unclear)\b|"
        r"\bnext\s+(?:time|day|week|month|year)\b|n['’]t\b", re.I)
    result = []
    for match in pattern.finditer(text):
        left = re.split(r'[.!?;。！？；\n]', text[:match.start()])[-1]
        right = re.split(r'[.!?;。！？；\n]', text[match.end():], maxsplit=1)
        clause = left + match.group() + right[0]
        boundary = text[match.end() + len(right[0]):match.end() + len(right[0]) + 1]
        if (boundary in ('?', '？') or nonassertive.search(clause)
                or NONASSERTIVE.search(clause)
                or re.match(r'\s+(?:are|were|is|was)\b', right[0], re.I)):
            continue
        result.append(match)
    return result


def _chinese_active_bleeding(text):
    """Cover explicit blood-first flow without turning a static mark into flow.

    This only recognizes a written assertion. Event, affected person and direct
    proof still have to pass the existing same-source citation guard.
    """
    pattern = re.compile(r'(?:鲜血|血)(?:从(?:嘴边|嘴角|口角|伤口))?'
        r'(?:正在|仍在)?(?:滴落|滴下|流下|流出|渗出)')
    nonassertive = re.compile(r'(?:没有|并未|未曾|不曾|未见|未出现|尚未|不会|'
        r'没能|没有证据|看不出|不能确定|疑似|可能|或许|怀疑|扬言|威胁|'
        r'打算|想要|计划|若|如果|一旦|假血|模拟|示意|字样|文字|字幕|'
        r'印着|写着|写有|描述为|描述成|这句话|这个词)')
    pending_prefix = re.compile(r'(?:问|询问|担心|担忧|要让|会|将|将会|将要|即将)'
        r'(?:是否|会不会|有没有)?(?:有)?$')
    result = []
    for match in pattern.finditer(text):
        left = re.split(r'[。！？；;\n，,]', text[:match.start()])[-1]
        tail = text[match.end():]
        boundary = re.search(r'[。！？；;?？\n，,]', tail)
        right = tail[:boundary.start()] if boundary else tail
        if ((boundary and tail[boundary.start()] in ('?', '？'))
                or nonassertive.search(left + match.group() + right)
                or pending_prefix.search(left)
                or re.match(r'(?:的)?(?:血迹|痕迹|字|词|说法|画面)', right)):
            continue
        result.append(match)
    return result


def _positive(text, category, known_names=()):
    result = []
    death_preposition_denial = re.compile(r'(?:没|未)死在$') if category == 'death' else None
    death_predictive_prefix = re.compile(
        r'(?:会|将|将会|可能|可能会|或许|或许会|也许|也许会|恐怕|恐怕会|'
        r'迟早|迟早会|注定|注定会)$') if category == 'death' else None
    named_tail = (re.compile(r'(?:没(?:再|见|让)?|要让)(?:'
        + '|'.join(re.escape(name) for name in known_names)
        + r')(?:的)?(?:嘴角|口角|嘴边|伤口)?$')
        if category == 'bleeding' and known_names else None)
    for match in PATTERNS[category].finditer(text):
        # The denial marker is part of the matched phrase (``没死在`` /
        # ``未死在``), so it is outside the usual pre-match prefix.
        if death_preposition_denial and death_preposition_denial.search(
                text[max(0, match.start() - 3):match.end()]):
            continue
        # A forecast such as ``会死在`` or ``将死在`` does not establish
        # that the death was observed.  Keep the bare, witnessed ``死在``
        # form positive while suppressing only a directly attached forecast.
        if death_predictive_prefix and death_predictive_prefix.search(
                text[max(0, match.start() - 8):match.start()]):
            continue
        clause = CLAUSE.split(text[:match.start()])[-1]
        prefix = clause[-18:]
        # Only a closed denial/intent tail directly modifying this new flow
        # variant may suppress it. Unrelated preceding actions cannot do so.
        if category == 'bleeding' and match.group() == '流下鲜血' and (
                DOWNFLOW_NONASSERTIVE.search(clause) or (named_tail and named_tail.search(clause))):
            continue
        if category == 'death':
            # A sentence-final question (``死在雪地里吗？``) asks whether the
            # event occurred; it is not an affirmative source observation.
            sentence_tail = text[match.end():]
            boundary = re.search(r'[。！？；;?？\n]', sentence_tail)
            if boundary and sentence_tail[boundary.start()] in ('?', '？'):
                continue
        if not NONASSERTIVE.search(prefix):
            result.append(match)
    if category == 'bleeding':
        result.extend(_english_active_bleeding(text))
        result.extend(_chinese_active_bleeding(text))
    return result


def _issue(kind, target, field, reason, start, end, metadata):
    identity = {'targetKind': kind, 'targetId': target, 'field': field}
    return {'id': 'src-' + v.digest(identity)[:20], **identity, 'reason': reason,
        'start': start, 'end': end, 'blocking': True,
        'metadata': {'qualityProfile': PROFILE, **metadata}}


def _event_proofs(facts, event):
    evidence = {row['id']: row for row in facts['evidence']}
    return [evidence[key] for key in event['evidenceIds'] if key in evidence
        and evidence[key]['sceneId'] == event['sceneId']
        and not (evidence[key]['end'] < event['start'] or evidence[key]['start'] > event['end'])]


def _material(proof):
    return proof['observation'] if proof['kind'] == 'visual' else proof['text']


def _explicit_affected_ids(text, category, people):
    """A nearby explicit name can constrain a result; titles never pick people."""
    targets = set()
    for occurrence in _positive(text, category, _source_person_names(people)):
        clause = CLAUSE.split(text[:occurrence.start()])[-1]
        found = []
        for person in people:
            # Names are source observations; pronouns and generic role labels
            # cannot choose the victim of a multi-person event mechanically.
            name = person['name']
            if name and name in clause:
                found.append((clause.rfind(name), person['id']))
        if found:
            targets.add(max(found)[1])
    return targets


def _consequence_issues(facts, video):
    issues = []
    names = _source_person_names(facts['persons'])
    for event in facts['events']:
        proofs = _event_proofs(facts, event)
        for field in ('action', 'cause', 'result'):
            categories = []
            for category in CRITICAL:
                if not _positive(event[field], category, names):
                    continue
                explicit = _explicit_affected_ids(event[field], category, facts['persons'])
                relevant = explicit or set(event['subjects'])
                if not any(_positive(_material(proof), category, names)
                    and relevant & (set(proof['visiblePersonIds']) | set(proof['mentionedPersonIds']))
                    and (not explicit or explicit <= (set(proof['visiblePersonIds']) | set(proof['mentionedPersonIds'])))
                    for proof in proofs):
                    categories.append(category)
            if categories:
                start, end = event['start'], event['end']
                if not 0 <= start <= end <= video['durationSeconds']:
                    start, end = 0, video['durationSeconds']
                issues.append(_issue('event', event['id'], field,
                    '本事件强后果未由所引同场景同时间原话/画面明示；回看原片，只修这个字段。不得把被打倒等同吐血、威胁等同死亡或借邻集邻事件结果。',
                    start, end, {'classification': 'critical_consequence_missing_same_event_evidence',
                        'criticalCategories': categories, 'originalValueSHA256': v.digest(event[field]),
                        'originalEventSHA256': v.digest(event)}))
    # Ending is a source assertion too. It must not amplify a visible state
    # (e.g. blood at the mouth) into a different action (vomiting blood), or
    # borrow an earlier scene's outcome as the ending's present result.
    duration = video['durationSeconds']
    tail_start = max(0, duration - 15)
    evidence = {row['id']: row for row in facts['evidence']}
    tail_scenes = {row['id'] for row in facts['scenes'] if row['end'] >= tail_start}
    proofs = [evidence[key] for key in facts['endingEvidenceIds'] if key in evidence
        and evidence[key]['sceneId'] in tail_scenes
        and tail_start <= evidence[key]['end'] <= duration]
    categories = []
    for category in CRITICAL:
        if not _positive(facts['ending'], category, names):
            continue
        explicit = _explicit_affected_ids(facts['ending'], category, facts['persons'])
        if not any(_positive(_material(proof), category, names)
            and (set(proof['visiblePersonIds']) | set(proof['mentionedPersonIds']))
            and (not explicit or explicit <= (set(proof['visiblePersonIds']) | set(proof['mentionedPersonIds'])))
            for proof in proofs):
            categories.append(category)
    if categories:
        issues.append(_issue('ending', 'ending', 'ending',
            '结尾强后果未由所引同人物片尾原话/画面直接明示；回看片尾，仅修结尾。口部血迹或嘴角流血不能自动升格为吐血动作，早先或其他人物的后果不能作为本结尾结果。',
            tail_start, duration, {'classification': 'critical_consequence_missing_ending_evidence',
                'criticalCategories': categories, 'originalValueSHA256': v.digest(facts['ending']),
                'endingEvidenceIdsSHA256': v.digest(facts['endingEvidenceIds'])}))
    return issues


def _near_spelling(left, right):
    # A full name and its exact short form are not an OCR conflict. One glyph
    # difference in otherwise identical names is a reason to reread, never vote.
    if left == right or len(left) < 2 or len(right) < 2 or left.endswith(right) or right.endswith(left):
        return False
    if len(left) == len(right):
        return sum(a != b for a, b in zip(left, right)) == 1
    longer, shorter = (left, right) if len(left) > len(right) else (right, left)
    tail = longer[-len(shorter):]
    return sum(a != b for a, b in zip(tail, shorter)) == 1


def _name_proofs(facts, person):
    result = []
    for proof in facts['evidence']:
        material = _material(proof)
        if not person['name'] or person['name'] not in material:
            continue
        if proof['kind'] == 'subtitle' and person['id'] in proof['mentionedPersonIds']:
            result.append(proof)
        elif proof['kind'] == 'visual' and person['id'] in proof['visiblePersonIds'] and any(
                marker in material for marker in ('字卡', '姓名', '字牌', '姓名牌')):
            result.append(proof)
        elif proof['kind'] == 'subtitle' and proof['speakerId'] == person['id'] and any(
                marker in material for marker in ('我叫', '我是', '我的名字', '在下', '名字是')):
            result.append(proof)
    return result


def _name_issues(facts, video, prior_sources):
    issues = []
    for person in facts['persons']:
        match = person['referenceMatch']
        if person['nameStatus'] != 'visible_spelling' or not person['name'] or match['status'] != 'matched':
            continue
        conflicts = []
        for episode, packet in prior_sources.items():
            if int(episode) >= facts['episode']:
                continue
            prior = packet['facts']
            for other in prior['persons']:
                previous = other['referenceMatch']
                if (other['nameStatus'] == 'visible_spelling' and other['name']
                        and previous['status'] == 'matched' and previous['visualEvidenceIds']
                        and previous['anchorId'] == match['anchorId']
                        and _near_spelling(person['name'], other['name'])):
                    conflicts.append({'episode': prior['episode'], 'personId': other['id'],
                        'priorNameSHA256': v.digest(other['name']), 'priorFactsSHA256': v.digest(prior)})
        if conflicts:
            proofs = _name_proofs(facts, person)
            start, end = ((min(row['start'] for row in proofs), max(row['end'] for row in proofs))
                if proofs else (0, video['durationSeconds']))
            issues.append(_issue('person', person['id'], 'name',
                '同一外观锚点在本run前片与本集的独立可见姓名存在近似字形冲突。只逐字重读本集姓名字幕/字牌并核清被称呼者，不按前片或索引猜字，不投票、不造别名。',
                start, end, {'classification': 'same_anchor_visible_spelling_conflict',
                    'priorObservationRefs': conflicts, 'localNameSHA256': v.digest(person['name'])}))
    return issues


def _cross_mode_evidence_overlap_issues(facts, video):
    """Block source packets that consume mutually exclusive mode observations.

    Scene windows may overlap while the source model is still deciding a cut or
    transition.  A conflict is narrow: two distinct evidence rows must have
    intersecting media time, belong to different scenes, and bind scenes with
    different modes.  The guard reports the affected event consumers only; it
    never selects the correct row or rewrites a time, scene, person, or event.
    """
    scenes = {row['id']: row for row in facts['scenes']}
    evidence = {row['id']: row for row in facts['evidence']}
    events = {row['id']: row for row in facts['events']}
    evidence_consumers = {evidence_id: set() for evidence_id in evidence}
    for event in events.values():
        for evidence_id in event['evidenceIds']:
            if evidence_id in evidence_consumers:
                evidence_consumers[evidence_id].add(event['id'])
    rows = sorted(evidence.values(), key=lambda row: row['id'])
    conflicts = []
    for index, left in enumerate(rows):
        left_scene = scenes.get(left['sceneId'])
        if left_scene is None:
            continue
        for right in rows[index + 1:]:
            if left['sceneId'] == right['sceneId']:
                continue
            if not evidence_consumers[left['id']] or not evidence_consumers[right['id']]:
                continue
            right_scene = scenes.get(right['sceneId'])
            if right_scene is None or left_scene['mode'] == right_scene['mode']:
                continue
            start, end = max(left['start'], right['start']), min(left['end'], right['end'])
            # A shared cut boundary is not a time window occupied by both
            # observations.  Require a positive-width intersection so legacy
            # adjacent subtitle spans do not become false cross-mode defects.
            if start >= end:
                continue
            ordered = sorted((left, right), key=lambda row: row['id'])
            conflicts.append({
                'evidenceIds': [row['id'] for row in ordered],
                'sceneIds': [row['sceneId'] for row in ordered],
                'sceneModes': [scenes[row['sceneId']]['mode'] for row in ordered],
                'overlapWindow': {'start': start, 'end': end},
            })
    if not conflicts:
        return []
    consumers = {event_id: [] for event_id in events}
    for conflict in conflicts:
        conflict_ids = set(conflict['evidenceIds'])
        for event in events.values():
            if conflict_ids & set(event['evidenceIds']):
                consumers[event['id']].append(deepcopy(conflict))
    issues = []
    for event_id, event_conflicts in consumers.items():
        if not event_conflicts:
            continue
        event = events[event_id]
        windows = [row['overlapWindow'] for row in event_conflicts]
        issues.append(_issue('event', event_id, 'sourceConsistency',
            '本事件消费的来源证据在相交媒体时间绑定了不同场景和不同当前/回忆归属；只回看同一原片核清并保持或修正本事件及其证据引用，程序不选正确证据、不改时间、场景或人物。',
            event['start'], event['end'], {
                'classification': 'cross_scene_cross_mode_evidence_time_overlap',
                'consistencyProfile': CROSS_MODE_OVERLAP_PROFILE,
                'conflictingEvidence': event_conflicts,
                'conflictingEvidenceIds': sorted({eid for row in event_conflicts for eid in row['evidenceIds']}),
                'conflictingSceneIds': sorted({sid for row in event_conflicts for sid in row['sceneIds']}),
                'conflictingSceneModes': sorted({mode for row in event_conflicts for mode in row['sceneModes']}),
                'overlapWindows': windows,
                'correctableFields': ['subjects', 'speakerId', 'speechMode', 'action', 'cause', 'result'],
                'explicitDependentFactAnswerRequired': True,
                'noProgrammaticEvidenceSelection': True,
                'originalEventSHA256': v.digest(event),
            }))
    return issues


QUOTED_REPLY_PROFILE = 'same-event-literal-reply-time-order-v1'
_DIRECT_QUOTE = re.compile(r'“([^“”\n]+)”|"([^"\n]+)"')
_REPLY_MARKER = re.compile(r'反驳|回应|回击|反问|回怼|回答|答道|答说')
_REPLY_DENIAL = re.compile(r'(?:并非|并不是|不是|并不|未|没有|不曾|不能|不应|不要)[^，,。！？!?；;\n]*$')
_RETROSPECTIVE = re.compile(r'此前|先前|之前|先是|回忆|转述|曾经|先说过')


def quoted_reply_time_failures(event, proofs, video):
    """Detect one literal reply that source timestamps place before its premise.

    This never decides a speaker, reorders prose, or treats an unquoted summary
    as a temporal assertion. Ambiguous/overlapping/originally narrated spans
    do not qualify for the bounded same-video correction.
    """
    if (event['speechMode'] != 'dialogue' or event['mode'] != 'present'
            or not 0 <= event['start'] <= event['end'] <= video['durationSeconds']):
        return []
    quotes = list(_DIRECT_QUOTE.finditer(event['action']))
    result = []
    for previous, current in zip(quotes, quotes[1:]):
        between = event['action'][previous.end():current.start()]
        markers = list(_REPLY_MARKER.finditer(between))
        if not markers or _RETROSPECTIVE.search(between) or any(
                _REPLY_DENIAL.search(between[:marker.start()]) for marker in markers):
            continue
        spans = []
        for match in (previous, current):
            quote = match.group(1) if match.group(1) is not None else match.group(2)
            rows = [row for row in proofs if row['kind'] in ('subtitle', 'speech')
                and row['speechMode'] == 'dialogue' and row['speakerId']
                and row['sceneId'] == event['sceneId'] and row['text'].strip() == quote
                and event['start'] <= row['start'] <= row['end'] <= event['end']]
            if not rows or len({row['speakerId'] for row in rows}) != 1:
                break
            spans.append((match, rows))
        if len(spans) != 2 or spans[0][1][0]['speakerId'] == spans[1][1][0]['speakerId']:
            continue
        # All exact source matches must prove the inverse, not merely one of
        # several repetitions. Original source times are observations only.
        if not max(row['end'] for row in spans[1][1]) < min(row['start'] for row in spans[0][1]):
            continue
        result.append({'profile': QUOTED_REPLY_PROFILE, 'kind': 'quoted_reply_temporal_direction_reversed',
            'eventId': event['id'], 'eventActionSha256': v.digest(event['action']),
            'premiseQuoteOffset': previous.start(), 'replyQuoteOffset': current.start(),
            'replyMarkers': [marker.group() for marker in markers],
            'premiseSourceEvidence': [deepcopy(row) for row in spans[0][1]],
            'replySourceEvidence': [deepcopy(row) for row in spans[1][1]],
            'programInferredSpeakerOrPlot': False})
    return result


def quoted_reply_issues(facts, video):
    issues = []
    for event in facts['events']:
        failures = quoted_reply_time_failures(event, _event_proofs(facts, event), video)
        if failures:
            issues.append(_issue('event', event['id'], 'sourceConsistency',
                '明确回应/反驳的两段逐字原话先后与同场景原证据时间相反；只回看本事件原片，由模型保持或修正同次事实包，程序不选人、不重排、不提供正确剧情。',
                event['start'], event['end'], {'classification': 'quoted_reply_temporal_direction_reversed',
                    'consistencyProfile': 'same-source-explicit-dependent-facts-v1',
                    'correctableFields': ['subjects', 'speakerId', 'speechMode', 'action', 'cause', 'result'],
                    'explicitDependentFactAnswerRequired': True, 'quotedReplyFailures': failures}))
    return issues


def make_quote_order_failures(contract, patch, video):
    """Inspect only the model's existing authorized event packet, never merge it.

    The caller owns typed envelope validation and the unchanged two-attempt
    budget. Returned capsules contain observed wrong ordering and original
    quote spans; they contain no program-authored replacement action.
    """
    import source_field_repair as repair
    immutable, final_rows, authorized, new_rows = repair._prepare_rows(contract, patch['answers'])
    indexed = {event['id']: event for event in contract['projected']['events']}
    failures = []
    for issue in contract['issues']:
        if issue['targetKind'] != 'event' or issue['field'] != 'sourceConsistency':
            continue
        answer = patch['answers'][issue['id']]
        if answer['resolved'] is not True:
            continue
        event = deepcopy(indexed[issue['targetId']])
        event.update({field: deepcopy(answer['value'][field]) for field in repair.CONSISTENCY_FIELDS})
        proofs = [deepcopy(final_rows[eid] if eid in authorized else immutable[eid])
            for eid in answer['existingEvidenceIds']]
        proofs.extend(deepcopy(new_rows[row['id']]) for row in answer['newEvidence'])
        for failure in quoted_reply_time_failures(event, proofs, video):
            fields = ('id', 'sceneId', 'start', 'end', 'kind', 'speakerId', 'speechMode', 'text')
            failures.append({'kind': failure['kind'], 'profile': QUOTED_REPLY_PROFILE,
                'issueId': issue['id'], 'eventId': event['id'],
                'answerSha256': v.digest(answer), 'eventActionSha256': failure['eventActionSha256'],
                'replyMarkers': failure['replyMarkers'],
                'premiseSourceQuotes': [{key: row[key] for key in fields}
                    for row in failure['premiseSourceEvidence']],
                'replySourceQuotes': [{key: row[key] for key in fields}
                    for row in failure['replySourceEvidence']],
                'requestedReplyAppearsEarlierThanPremise': True,
                'programInferredSpeakerOrPlot': False})
    return failures


def source_issues(facts, video, prior_sources=None):
    return (_consequence_issues(facts, video) + _name_issues(facts, video, prior_sources or {})
        + _cross_mode_evidence_overlap_issues(facts, video) + quoted_reply_issues(facts, video))


def validate_source_consequences(facts, video):
    issues = _consequence_issues(facts, video)
    if issues:
        raise v.InvalidOutput('强后果仍缺同事件原片证据：' + ','.join(row['id'] for row in issues))
    replies = quoted_reply_issues(facts, video)
    if replies:
        raise v.InvalidOutput('对话回应的逐字原句时间方向仍相反：' + ','.join(row['id'] for row in replies))
    overlaps = _cross_mode_evidence_overlap_issues(facts, video)
    if overlaps:
        raise v.InvalidOutput('来源证据跨场景跨模式时间重叠仍未核清：' + ','.join(row['id'] for row in overlaps))
    return deepcopy(facts)


def reader_prompt():
    return ('\n吐血、出血、死亡、中毒等结果只记原话/画面明确发生的事实，并给同人物同事件直接证据。'
        '倒地、挨打、咳嗽不等于出血；威胁砍头、设想死亡不等于已死亡。'
        '姓名字幕逐字读取并明确被称呼者，低清异字不猜。事件文本用对应person.name当前原字，不能同ID换字。')


CONSISTENCY_PROFILE = 'same-source-explicit-dependent-facts-v1'


def source_consistency_context(primary, facts, receipt):
    """Project only explicit source-model corrections into writer provenance.

    This does not edit source rows or identify actors. Primary raw remains the
    immutable before-view; each after-view is checked against actual final facts.
    """
    corrections = (receipt or {}).get('sourceConsistencyCorrections', [])
    if not corrections:
        return None
    if (v.digest(primary) != receipt['sourceRawSha256']
            or v.digest(facts) != receipt['candidateSha256']
            or v.digest(corrections) != receipt['sourceConsistencyCorrectionsSha256']):
        raise v.InvalidOutput('同步事实来源上下文与原raw/最终facts/修订回执绑定不同')
    people = {row['id']: row for row in facts['persons']}
    events = {row['id']: row for row in facts['events']}
    evidence = {row['id']: row for row in facts['evidence']}
    merged = {}
    for correction in corrections:
        kind, target = correction['targetKind'], correction['targetId']
        row = events[target] if kind == 'event' else facts
        if correction['performedBy'] != 'source_model_patch' or correction['programInferredFacts']:
            raise v.InvalidOutput('同步事实必须来自同次来源模型的显式决定')
        after = {field: deepcopy(row[field]) for field in correction['fields']}
        if after != correction['after'] or v.digest(after) != correction['afterSha256']:
            raise v.InvalidOutput('修订事实与最终事件/结尾不同，不能让正文沿用旧归属')
        if correction['before'] == after:
            continue
        key = kind + ':' + target
        entry = merged.setdefault(key, {'sourceKey': key, 'targetKind': kind, 'targetId': target,
            'before': {}, 'after': {}, 'evidenceIds': [], 'oldAttributionNames': []})
        entry['before'].update(deepcopy(correction['before']))
        entry['after'].update(after)
        refs = correction['evidenceIds']
        if not refs or not set(refs) <= set(evidence):
            raise v.InvalidOutput('修订事实没有本集最终来源引用')
        entry['evidenceIds'] = list(dict.fromkeys(entry['evidenceIds'] + refs))
        before_ids = set(correction['before'].get('subjects', []))
        if correction['before'].get('speakerId'):
            before_ids.add(correction['before']['speakerId'])
        after_ids = set(after.get('subjects', []))
        if after.get('speakerId'):
            after_ids.add(after['speakerId'])
        removed = {people[pid]['name'] for pid in before_ids - after_ids if pid in people and people[pid]['name']}
        old_text = '\n'.join(value for value in correction['before'].values() if isinstance(value, str))
        new_text = '\n'.join(value for value in after.values() if isinstance(value, str))
        removed.update(person['name'] for person in people.values()
            if person['name'] and person['name'] in old_text and person['name'] not in new_text)
        entry['oldAttributionNames'] = sorted(set(entry['oldAttributionNames']) | removed)
    if not merged:
        return None
    bindings = list(merged.values())
    for entry in bindings:
        row = events[entry['targetId']] if entry['targetKind'] == 'event' else facts
        entry['subjectIds'] = list(row.get('subjects', [])) if entry['targetKind'] == 'event' else []
        entry['sourceFactSha256'] = v.digest(entry['after'])
    return {'profile': CONSISTENCY_PROFILE, 'sourceEvidenceSha256': v.digest(facts),
        'sourceRawSha256': v.digest(primary), 'bindings': bindings, 'bindingsSha256': v.digest(bindings),
        'programInferredFacts': False, 'modelReviewPerformed': False}


def _consistency_claim_schema():
    return v.arr(v.obj({'field': {'type': 'string', 'enum': list(v.TARGETS)},
        'quote': v.TEXT, 'sourceKey': v.TEXT, 'sourceFactSha256': v.TEXT,
        'subjectIds': v.arr(v.TEXT), 'evidenceIds': v.arr(v.TEXT)}))


def _old_phrase_covered_by_current_claims(before, after, text, field, source_key, claims):
    """Permit an old substring only inside its explicitly cited current value.

    Each occurrence is checked independently: a valid current description at
    one position cannot hide an old description elsewhere in the same column.
    No actor or meaning is inferred from the surrounding prose.
    """
    if before not in after:
        return False
    covered = []
    for claim in claims:
        if claim['field'] != field or claim['sourceKey'] != source_key or after not in claim['quote']:
            continue
        for quote_match in re.finditer('(?=' + re.escape(claim['quote']) + ')', text):
            for after_match in re.finditer('(?=' + re.escape(after) + ')', claim['quote']):
                start = quote_match.start() + after_match.start()
                covered.append((start, start + len(after)))
    return all(any(start <= occurrence.start() and occurrence.start() + len(before) <= end
                   for start, end in covered)
               for occurrence in re.finditer('(?=' + re.escape(before) + ')', text))


def _consistency_body_issues(raw, facts, context):
    if context is None:
        return []
    if context['sourceEvidenceSha256'] != v.digest(facts) or context['bindingsSha256'] != v.digest(context['bindings']):
        raise v.InvalidOutput('正文修订来源绑定已变化')
    bindings = {row['sourceKey']: row for row in context['bindings']}
    issues, valid_claims = [], []
    for claim in raw['sourceConsistencyClaims']:
        field = claim['field']
        binding = bindings.get(claim['sourceKey'])
        valid = (binding is not None and claim['quote'].strip() and claim['quote'] in raw[field]
            and claim['sourceFactSha256'] == binding['sourceFactSha256']
            and len(claim['subjectIds']) == len(set(claim['subjectIds']))
            and set(claim['subjectIds']) <= set(binding['subjectIds'])
            and claim['evidenceIds'] and len(claim['evidenceIds']) == len(set(claim['evidenceIds']))
            and set(claim['evidenceIds']) <= set(binding['evidenceIds']))
        if valid:
            final_text = '\n'.join(value for value in binding['after'].values() if isinstance(value, str))
            valid = not any(name in claim['quote'] and name not in final_text
                for name in binding['oldAttributionNames'])
        if valid:
            valid_claims.append(claim)
        else:
            issues.append({'field': field, 'code': 'source_consistency', 'quote': claim['quote'],
                'detail': '正文修订事实未绑定最终来源，或仍把已撤回的旧人物归属写入事件'})
    for binding in bindings.values():
        for key in ('action', 'cause', 'result', 'ending'):
            before, after = binding['before'].get(key), binding['after'].get(key)
            if not isinstance(before, str) or not isinstance(after, str):
                continue
            for field in v.TARGETS:
                if (before != after and len(before.strip()) >= 4 and before in raw[field]
                        and not _old_phrase_covered_by_current_claims(before, after, raw[field],
                            field, binding['sourceKey'], valid_claims)):
                    issues.append({'field': field, 'code': 'source_consistency', 'quote': before,
                        'detail': '正文继续采用本次来源模型已修正的旧事实字段'})
                if len(after.strip()) >= 4 and after in raw[field] and not any(
                        claim['field'] == field and claim['sourceKey'] == binding['sourceKey']
                        and after in claim['quote'] for claim in valid_claims):
                    issues.append({'field': field, 'code': 'source_consistency', 'quote': after,
                        'detail': '正文使用修订事实却未引用该字段的最终来源绑定'})
    unique = {(row['field'], row['quote'], row['detail']): row for row in issues}
    return list(unique.values())


def writer_prompt(consistency=None):
    base = ('\ncriticalClaims只列正文实际断言的吐血、咳血、喷血、流血、出血、死亡、中毒等强后果；每处返回field、包含后果的短quote、category、subjectId、eventId、evidenceIds。'
        '同一后果在三档出现要分别列。只引用本集该事件中直接明示同一受影响人物后果的证据；未出现则[]。'
        'blood类别仅表示吐血、咳血、喷血等动作；嘴边带血、口部血迹是静态血迹，保留原片支持的正文事实，不列为blood且不得升格成吐血。'
        '正文明确写流血、出血、渗血、滴血等使用bleeding，嘴角流血也须列bleeding并有同事件同人物直接证据；单有静态血迹不能证明仍在流血。'
        '不把威胁或设想写成已发生，不从前文借后果。人物姓名优先用本集persons.name，事件旧文本异字不能覆盖它；'
        '本集姓名未知时，仅按正文来源上下文中已明确的同opaque锚点及前文可见原字依据采用姓名，不能仅凭角色、衣服或索引候选补名。')
    if consistency is None:
        return base
    import json
    writer_bindings = [{key: deepcopy(row[key]) for key in ('sourceKey', 'sourceFactSha256', 'after', 'subjectIds', 'evidenceIds')}
        for row in consistency['bindings']]
    result = (base + '\n只对以下来源模型已修订的事实，在正文实际使用处返回稀疏sourceConsistencyClaims；每处写field/quote/sourceKey/sourceFactSha256/subjectIds/evidenceIds，quote须为正文实际短句。'
        'subjectIds只能是最终事实中的已知主体，未知主体保持[]；不可沿用旧主体、旧原因或旧结尾，不作全文复核。没有使用该修订事实的档不列引用。')
    # The subject binding constraint is needed only for the sparse correction
    # rows whose source binding has no subject IDs. Keeping the r14 prompt
    # byte-for-byte for non-empty bindings preserves valid body-cache keys and
    # avoids re-running already accepted episodes.
    if any(row['subjectIds'] == [] for row in consistency['bindings']):
        result += ('每条引用先按sourceKey找到下方对应binding，subjectIds只能从该binding.subjectIds原样选取，不得从正文、persons、其它事件或证据可见人物补入。'
            '该binding.subjectIds为[]时必须返回[]；ending:ending也遵守自身binding，即使片尾正文提及已知人物也不能补人物ID。')
    return result + '\n最终修订来源：' + json.dumps(writer_bindings, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def body_schema(base, consistency=None):
    result = deepcopy(base)
    result['properties']['criticalClaims'] = v.arr(v.obj({
        'field': {'type': 'string', 'enum': list(v.TARGETS)}, 'quote': v.TEXT,
        'category': {'type': 'string', 'enum': list(CRITICAL)}, 'subjectId': v.TEXT,
        'eventId': v.TEXT, 'evidenceIds': v.arr(v.TEXT)}))
    result['required'].append('criticalClaims')
    if consistency is not None:
        result['properties']['sourceConsistencyClaims'] = _consistency_claim_schema()
        result['required'].append('sourceConsistencyClaims')
    return result


def _bound_event_name_spellings(facts, person):
    """Only complete clause-head spellings bound to this event person qualify.

    Chinese prose substrings do not establish a personal-name mention. Keep
    event facts untouched; an object or modifier is not guessed into a name.
    """
    result = set()
    for event in facts['events']:
        if person['id'] not in event['subjects'] and person['id'] != event['speakerId']:
            continue
        for value in (event['action'], event['cause'], event['result']):
            for clause in CLAUSE.split(value):
                head = clause.strip()
                # An explicitly typed flashback can prefix its named subject
                # with a memory verb. Do not strip arbitrary prose modifiers
                # or invent a flashback when the source did not identify one.
                if event['mode'] == 'flashback':
                    head = re.sub(r'^(?:回忆(?:起)?|回想(?:起)?|忆起|想起|记起)', '', head, count=1).lstrip()
                candidate = head[:len(person['name'])]
                if (len(candidate) == len(person['name'])
                        and re.fullmatch(r'[\u3400-\u9fff]+', candidate)
                        and _near_spelling(candidate, person['name'])):
                    result.add(candidate)
    return result


def _name_body_issues(body, facts):
    # Only detect close spellings of names which are already explicitly
    # source-confirmed. This does not invent a name for an unnamed person.
    issues = []
    known = {value for person in facts['persons'] for value in [person['name'], *person['aliases']] if value}
    for field in v.TARGETS:
        text = body[field]
        for person in facts['persons']:
            name = person['name']
            if not name or person['nameStatus'] != 'visible_spelling' or len(name) < 2:
                continue
            conflicts = _bound_event_name_spellings(facts, person)
            if not conflicts:
                continue
            title_suffixes = ('太后', '皇后', '贵妃', '王妃', '陛下', '妈妈', '公公', '嬷嬷', '将军', '夫人', '小姐', '公子', '殿下')
            # A role suffix is not a personal surname/name. Scanning every
            # prose bigram against e.g. 太后 incorrectly flags 出现后.
            sizes = {len(name)} if any(name.endswith(title) for title in title_suffixes) else {len(name), min(len(name), 2)}
            for size in sizes:
                for offset in range(max(0, len(text) - size + 1)):
                    candidate = text[offset:offset + size]
                    if candidate in known or not re.fullmatch(r'[\u3400-\u9fff]+', candidate) or not _near_spelling(candidate, name):
                        continue
                    # A full bound source name and its exact short tail may
                    # identify the same spelling conflict. A location/prose
                    # compound containing a similar bigram may not.
                    if any(spelling == candidate or spelling.endswith(candidate) for spelling in conflicts):
                        issues.append({'field': field, 'code': 'name_spelling', 'quote': candidate,
                            'personId': person['id'], 'detail': '正文采用事件文本异字，须用同人物当前原片姓名原字'})
    unique = {(row['field'], row['quote'], row['personId']): row for row in issues}
    return list(unique.values())


def body_issues(raw, facts, consistency=None):
    body = {key: deepcopy(raw[key]) for key in v.schema('body')['properties']}
    v.body(body, facts['episode'])
    people = {row['id']: row for row in facts['persons']}
    names = _source_person_names(facts['persons'])
    events = {row['id']: row for row in facts['events']}
    issues = _name_body_issues(body, facts) + _consistency_body_issues(raw, facts, consistency)
    valid_claims = []
    for claim in raw['criticalClaims']:
        event, person = events.get(claim['eventId']), people.get(claim['subjectId'])
        proofs = {row['id']: row for row in _event_proofs(facts, event)} if event else {}
        refs = claim['evidenceIds']
        valid = (event is not None and person is not None and claim['subjectId'] in event['subjects']
            and claim['quote'] in body[claim['field']] and bool(_positive(claim['quote'], claim['category'], names))
            and refs and len(refs) == len(set(refs)) and set(refs) <= set(proofs)
            and any(claim['subjectId'] in (set(proofs[key]['visiblePersonIds']) | set(proofs[key]['mentionedPersonIds']))
                and _positive(_material(proofs[key]), claim['category'], names) for key in refs))
        if valid:
            valid_claims.append(claim)
        else:
            issues.append({'field': claim['field'], 'code': 'unsupported_critical_claim',
                'quote': claim['quote'], 'detail': '强后果引用未绑定同一事件、同一受影响人物和直接证据'})
    for field in v.TARGETS:
        for category in CRITICAL:
            for match in _positive(body[field], category, names):
                if not any(claim['field'] == field and claim['category'] == category
                    and any(pos <= match.start() and match.end() <= pos + len(claim['quote'])
                        for pos in [found.start() for found in re.finditer(re.escape(claim['quote']), body[field])])
                    for claim in valid_claims):
                    issues.append({'field': field, 'code': 'uncited_critical_claim',
                        'quote': match.group(0), 'detail': '正文强后果没有同事件同人物直接证据引用'})
    return issues


def validate_body(raw, facts, consistency=None):
    v.conform(raw, body_schema(v.schema('body'), consistency))
    issues = body_issues(raw, facts, consistency)
    if issues:
        error = v.InvalidOutput('正文来源约束未通过：' + ','.join(row['code'] for row in issues))
        error.quality_issues = issues
        raise error
    # Citation metadata is explicitly checked and remains in the immutable raw
    # and quality receipt; only narrative columns enter the existing XLSX body.
    return v.body({key: deepcopy(raw[key]) for key in v.schema('body')['properties']}, facts['episode'])


class BodyConstraintError(v.InvalidOutput):
    """A complete candidate permits exactly one field-limited model repair."""
    def __init__(self, raw, call, issues):
        super().__init__('正文来源或字数约束未通过：' + ','.join(row['code'] for row in issues))
        self.raw, self.call, self.issues = deepcopy(raw), deepcopy(call), deepcopy(issues)


def check_written(raw, facts, tolerance, call, consistency=None):
    v.conform(raw, body_schema(v.schema('body'), consistency))
    body = v.body({key: deepcopy(raw[key]) for key in v.schema('body')['properties']}, facts['episode'])
    issues = body_issues(raw, facts, consistency) + v.length_issues(body, tolerance)
    if issues:
        raise BodyConstraintError(raw, call, issues)
    return body


def repair_prompt(initial, issues, facts, tolerance, consistency=None):
    import json
    fields = sorted({issue['field'] for issue in issues})
    # A bounded prompt-only safeguard for the one known repair shape where the
    # corrected binding extends its old action. It changes no schema or guard;
    # it asks the repair model to cite the full final field so actor/negation/
    # scene words cannot be hidden by a short quote.
    full_after_fields = set()
    for binding in (consistency or {}).get('bindings', []):
        for key in ('action', 'cause', 'result', 'ending'):
            before, after = binding.get('before', {}).get(key), binding.get('after', {}).get(key)
            if not (isinstance(before, str) and isinstance(after, str) and before != after and before in after):
                continue
            for field in fields:
                if not any(
                        claim.get('field') == field and claim.get('sourceKey') == binding.get('sourceKey')
                        and after in claim.get('quote', '')
                        for claim in initial.get('sourceConsistencyClaims', [])):
                    full_after_fields.add(field)
    full_after_instruction = ('若使用来源修订绑定，必须让sourceConsistencyClaims.quote逐字覆盖该binding.after对应的完整字段值；'
        '不得只引用后半句、添加引号、改词或删去主体、否定、时间/场景、因果语义，正文必须出现完整after/action连续原文。'
        if full_after_fields else '')
    return ('仅对程序指出的失败档各修订一次，不做全文复核，不修改其它档。按schema返回patches与失败档的criticalClaims，'
        '本集发生的事实只能来自本集原片；姓名沿用首写同一原片及已绑定人物来源上下文。删除无依据的强后果措辞但保留有证的真实行动、因果与结尾，'
        '不能为凑长度新编结果。姓名优先用本集persons.name原字，不能使用event中旧异字；本集未知时仍须遵守首写同锚点和前文可见原字的限制。'
        '\n强后果修订规则：局部修订返回的criticalClaims是每个授权字段的完整替换清单，不得复制初稿的未通过引用。'
        'issues中code=unsupported_critical_claim的每一项表示该quote、subjectId、eventId、evidenceIds组合没有同一事件同一人物的直接证据；'
        '必须从对应字段删除或改写该quote及其无证强后果，改写只能使用facts中直接支持的普通动作/画面事实，不能仅更换人物ID、事件ID或证据ID来保留原断言。'
        '若删除后该字段没有仍获直接证据支持的吐血、咳血、喷血、流血、出血、死亡或中毒断言，该字段的criticalClaims必须返回[]。'
        'issues中code=uncited_critical_claim时同样只能二选一：为正文中保留的强后果建立完整同源引用，或删除/改写对应强后果；未知原因、未知主体不能补写。'
        '不要为满足字数保留无证后果，也不要把静态血迹、挨打、倒地、威胁或设想改写成已发生的强后果。'
        + full_after_instruction
        + v.body_contract(tolerance, fields) + writer_prompt(consistency)
        + '\n本集原片来源：' + json.dumps(facts, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
        + '\n局部修订问题：' + json.dumps(issues, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
        + '\n仅失败字段当前值：' + json.dumps({key: initial[key] for key in fields}, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False))


def repair_schema(fields, consistency=None):
    result = v.obj({'kind': {'const': 'episode_body_local_patch'}, 'episode': v.INTEGER,
        'patches': v.arr(v.obj({'field': {'type': 'string', 'enum': sorted(fields)}, 'value': v.TEXT})),
        'criticalClaims': body_schema(v.schema('body'))['properties']['criticalClaims'], 'notes': v.arr(v.TEXT)})
    if consistency is not None:
        result['properties']['sourceConsistencyClaims'] = _consistency_claim_schema()
        result['required'].append('sourceConsistencyClaims')
    return result


def merge_body_patch(initial, patch, fields, facts, tolerance, consistency=None):
    v.conform(patch, repair_schema(fields, consistency))
    if patch['episode'] != facts['episode'] or len(patch['patches']) != len(fields) or {
            row['field'] for row in patch['patches']} != set(fields):
        raise v.InvalidOutput('局部正文修订必须每个失败字段一次，不能增删字段')
    result = deepcopy(initial)
    for row in patch['patches']:
        result[row['field']] = row['value']
    if any(claim['field'] not in fields for claim in patch['criticalClaims']):
        raise v.InvalidOutput('局部正文修订不能修改其它档证据引用')
    result['criticalClaims'] = [claim for claim in initial['criticalClaims'] if claim['field'] not in fields] + deepcopy(patch['criticalClaims'])
    if consistency is not None:
        if any(claim['field'] not in fields for claim in patch['sourceConsistencyClaims']):
            raise v.InvalidOutput('局部正文修订不能修改其它档修订来源引用')
        result['sourceConsistencyClaims'] = [claim for claim in initial['sourceConsistencyClaims'] if claim['field'] not in fields] + deepcopy(patch['sourceConsistencyClaims'])
    result['notes'] = list(dict.fromkeys(initial['notes'] + patch['notes']))
    body = validate_body(result, facts, consistency)
    if v.length_issues(body, tolerance):
        raise v.InvalidOutput('一次局部修订后三档字数仍未通过')
    return result, body
