"""Mechanical cross-episode identity questions; never select the correct name."""
from copy import deepcopy
from itertools import combinations
import re

import validation as v

LEDGER_PROFILE = 'stable-source-identity-ledger-v1'
CLOSURE_PROFILE = 'source-identity-conflict-closure-v1'
RECEIPT_PROFILE = 'source-identity-reconciliation-v1'
CLASSIFICATION = 'source_identity_conflict'
PARTICIPANT_FIELDS = ('personIds', 'visiblePersonIds', 'mentionedPersonIds', 'speakerId')
CONSISTENCY_FIELDS = ('subjects', 'speakerId', 'speechMode', 'action', 'cause', 'result')


def _need(condition, message):
    if not condition:
        raise v.InvalidOutput(message)


def _material(row):
    return row['observation'] if row['kind'] == 'visual' else row['text']


def _same_spelling(left, right):
    # Preserve the exact full-name/short-name suffix boundary. No fuzzy voting.
    return left == right or left.endswith(right) or right.endswith(left)


def _direct_alias(facts, person, left, right):
    relation = person['referenceMatch'].get('nameRelation')
    if not relation or {relation['canonicalName'], relation['addressedName']} != {left, right}:
        return False
    rows = {row['id']: row for row in facts['evidence']}
    refs = relation['evidenceIds']
    if not refs or len(set(refs)) != len(refs) or not set(refs) <= set(rows):
        return False
    for eid in refs:
        row = rows[eid]
        material = _material(row)
        same_person = (person['id'] in row['mentionedPersonIds'] or row['speakerId'] == person['id']
            or row['kind'] == 'visual' and person['id'] in row['visiblePersonIds'])
        direct_original = (row['kind'] == 'subtitle' and person['nameStatus'] == 'visible_spelling'
            or row['kind'] == 'speech' and person['nameStatus'] == 'spoken_only'
            or row['kind'] == 'visual' and person['nameStatus'] == 'visible_spelling'
                and person['id'] in row['visiblePersonIds'] and any(marker in material.lower()
                    for marker in ('字卡', '姓名牌', '姓名字牌', '姓名字幕', 'name card', 'name tag')))
        if not (direct_original and person['nameEvidence'].strip()
                and person['nameEvidence'].strip() in material and person['name'] in material):
            return False
        if not (same_person and left in material and right in material and any(marker in material
                for marker in ('又名', '别名', '本名', '原名', '曾用名', '化名', '以前叫', '改名'))):
            return False
    return True


def _reference(packet, person):
    facts = packet['facts']
    match = person['referenceMatch']
    refs = set(match['visualEvidenceIds'])
    for row in facts['evidence']:
        if person['id'] in row['personIds'] and person['name'] and person['name'] in _material(row):
            refs.add(row['id'])
    rows = sorted((deepcopy(row) for row in facts['evidence'] if row['id'] in refs), key=lambda row: row['id'])
    return {'episode': facts['episode'], 'personId': person['id'], 'name': person['name'],
        'nameStatus': person['nameStatus'], 'anchorId': match['anchorId'],
        'personSha256': v.digest(person), 'referenceMatchSha256': v.digest(match),
        'evidenceRowsSha256': v.digest(rows)}


def scan_sources(sources, expected_episodes):
    """Pure stable scan; unknown is valid, and references are observations only."""
    expected = sorted(expected_episodes)
    _need(len(expected) == len(set(expected)) and all(type(n) is int and n > 0 for n in expected),
        '身份扫描预期集号不合法')
    indexed = {int(key): value for key, value in sources.items()}
    _need(set(indexed) <= set(expected), '身份扫描含预期外来源')
    bindings, visible = [], []
    for episode in sorted(indexed):
        packet = indexed[episode]
        facts = packet['facts']
        primary = packet.get('primaryFacts', facts)
        _need(facts['episode'] == episode == primary['episode'] == packet['video']['episode'], '身份来源集号不一致')
        bindings.append({'episode': episode, 'videoSha256': packet['video']['sha256'],
            'sourceRawSha256': v.digest(primary), 'factsSha256': v.digest(facts)})
        for person in sorted(facts['persons'], key=lambda row: row['id']):
            match = person['referenceMatch']
            if person['nameStatus'] == 'visible_spelling' and person['name'] and match['status'] == 'matched' and match['anchorId']:
                visible.append((packet, person, _reference(packet, person)))
    conflicts = []
    for left, right in combinations(visible, 2):
        lp, lperson, lref = left
        rp, rperson, rref = right
        if lref['episode'] == rref['episode']:
            continue  # Existing same-episode match guard remains authoritative.
        kind = None
        if lref['anchorId'] == rref['anchorId'] and not _same_spelling(lref['name'], rref['name']):
            if _direct_alias(lp['facts'], lperson, lref['name'], rref['name']) or _direct_alias(rp['facts'], rperson, lref['name'], rref['name']):
                continue
            kind = 'same_anchor_different_visible_names'
        elif lref['name'] == rref['name'] and lref['anchorId'] != rref['anchorId']:
            kind = 'same_visible_name_different_anchors'
        if kind is None:
            continue
        owner = max(lref['episode'], rref['episode'])
        local, remote = (right, left) if rref['episode'] == owner else (left, right)
        owner_ids = {local[1]['id']}
        # Include the local counterpart, including an unnamed person. This is
        # question selection, never an assertion that the remote name is true.
        owner_ids.update(person['id'] for person in local[0]['facts']['persons']
            if person['referenceMatch']['status'] == 'matched'
            and person['referenceMatch']['anchorId'] == remote[2]['anchorId'])
        record = {'kind': kind, 'left': lref, 'right': rref, 'ownerEpisode': owner,
            'ownerPersonIds': sorted(owner_ids)}
        conflicts.append({'conflictId': 'identity-' + v.digest(record)[:24], **record})
    conflicts.sort(key=lambda row: row['conflictId'])
    return {'profile': LEDGER_PROFILE, 'expectedEpisodes': expected, 'sourceBindings': bindings,
        'conflicts': conflicts, 'conflictsSha256': v.digest(conflicts), 'unresolvedCount': len(conflicts),
        'complete': set(indexed) == set(expected), 'programInferredIdentity': False}


def _closure_targets(projected, person_ids):
    ids = set(person_ids)
    names = {person['name'] for person in projected['persons'] if person['id'] in ids and person['name']}
    evidence = [row for row in projected['evidence'] if any(ids & set(row[field])
        for field in PARTICIPANT_FIELDS[:-1]) or row['speakerId'] in ids or any(name in _material(row) for name in names)]
    eids = {row['id'] for row in evidence}
    targets = {( 'person', pid, field) for pid in ids for field in ('identity', 'referenceMatch')}
    targets.update(('evidence', row['id'], 'personIds') for row in evidence)
    for person in projected['persons']:
        for relation in person['relations']:
            if person['id'] in ids or relation['personId'] in ids:
                targets.add(('relation', person['id'] + '->' + relation['personId'], 'relationship'))
    for event in projected['events']:
        if (ids & set(event['subjects']) or event['speakerId'] in ids or eids & set(event['evidenceIds'])
                or any(name in event[field] for name in names for field in ('action', 'cause', 'result'))):
            targets.update(('event', event['id'], field) for field in ('sourceConsistency', 'mode'))
    if eids & set(projected['endingEvidenceIds']) or any(name in projected['ending'] for name in names):
        targets.add(('ending', 'ending', 'ending'))
    return [{'targetKind': kind, 'targetId': target, 'field': field}
        for kind, target, field in sorted(targets)]


def attach_contract(contract, video, ledger):
    """Add the whole local identity consumer closure to the one existing patch."""
    _need(ledger['profile'] == LEDGER_PROFILE and ledger['complete'], '未收齐原读来源不能授权跨集身份修订')
    episode = contract['episode']
    conflicts = [deepcopy(row) for row in ledger['conflicts'] if row['ownerEpisode'] == episode]
    if not conflicts:
        return deepcopy(contract)
    result = deepcopy(contract)
    projected = result['projected']
    pids = sorted({pid for row in conflicts for pid in row['ownerPersonIds']})
    targets = _closure_targets(projected, pids)
    people = {row['id']: row for row in projected['persons']}
    original_people = [deepcopy(people[pid]) for pid in pids]
    context = {'profile': CLOSURE_PROFILE, 'ledgerSha256': v.digest(ledger),
        'sourceBindings': deepcopy(ledger['sourceBindings']), 'conflicts': conflicts,
        'ownerEpisode': episode, 'ownerPersonIds': pids, 'closureTargets': targets,
        'closureSha256': v.digest(targets), 'originalIdentityPersons': original_people,
        'originalIdentityPersonsSha256': v.digest(original_people)}
    issues = {(row['targetKind'], row['targetId'], row['field']): row for row in result['issues']}
    for target in targets:
        key = tuple(target[field] for field in ('targetKind', 'targetId', 'field'))
        metadata = {'classification': CLASSIFICATION, 'identityClosureSha256': context['closureSha256'],
            'identityConflictIds': [row['conflictId'] for row in conflicts],
            'identityOwnerPersonIds': pids, 'originalIdentityPersonsSha256': context['originalIdentityPersonsSha256']}
        if key[0] == 'evidence':
            metadata['correctableFields'] = list(PARTICIPANT_FIELDS)
        if key[0] == 'event' and key[2] == 'sourceConsistency':
            metadata.update(consistencyProfile='same-source-explicit-dependent-facts-v1',
                correctableFields=list(CONSISTENCY_FIELDS), explicitDependentFactAnswerRequired=True)
        if key in issues:
            issues[key]['metadata'].update(metadata)
            issues[key]['blocking'] = True
            issues[key]['start'], issues[key]['end'] = 0, video['durationSeconds']
        else:
            identity = dict(target)
            issues[key] = {'id': 'src-' + v.digest(identity)[:20], **identity,
                'reason': '跨集原读姓名与外观归属冲突。只回看本集原片核清此身份及全部消费者；另一集仅是矛盾观察，不是正确答案。明确保持或修正，不投票、不程序改名；可按本合同限定证据撤回姓名归属为未知。',
                'start': 0, 'end': video['durationSeconds'], 'blocking': True, 'metadata': metadata}
    result['issues'] = sorted(issues.values(), key=lambda row: row['id'])
    result['issueSetSha256'] = v.digest(result['issues'])
    result['sourceIdentityConflictContext'] = context
    return result


def validate_contract(contract):
    context = contract.get('sourceIdentityConflictContext')
    if context is None:
        _need(not any(row.get('metadata', {}).get('classification') == CLASSIFICATION for row in contract['issues']),
            '身份冲突授权缺完整合同')
        return
    _need(context['profile'] == CLOSURE_PROFILE and context['ownerEpisode'] == contract['episode'], '身份闭包合同不一致')
    expected = _closure_targets(contract['projected'], context['ownerPersonIds'])
    _need(context['closureTargets'] == expected and context['closureSha256'] == v.digest(expected), '身份消费者授权闭包缺失或篡改')
    _need(context['ownerPersonIds'] == sorted({pid for row in context['conflicts'] for pid in row['ownerPersonIds']})
        and all(row['ownerEpisode'] == contract['episode'] for row in context['conflicts']), '身份owner不一致')
    original_people = [deepcopy(person) for pid in context['ownerPersonIds']
        for person in contract['projected']['persons'] if person['id'] == pid]
    _need(len(original_people) == len(context['ownerPersonIds']) and context['originalIdentityPersons'] == original_people
        and context['originalIdentityPersonsSha256'] == v.digest(original_people), '原身份观察绑定被篡改')
    conflict_ids = [row['conflictId'] for row in context['conflicts']]
    _need(len(conflict_ids) == len(set(conflict_ids)) and all(row['conflictId'] == 'identity-' + v.digest(
        {key: row[key] for key in ('kind', 'left', 'right', 'ownerEpisode', 'ownerPersonIds')})[:24]
        for row in context['conflicts']), '身份冲突观察hash或集合不同')
    indexed = {(row['targetKind'], row['targetId'], row['field']): row for row in contract['issues']}
    for target in expected:
        issue = indexed.get(tuple(target[field] for field in ('targetKind', 'targetId', 'field')))
        _need(issue is not None and issue['blocking'] and issue.get('metadata', {}).get('classification') == CLASSIFICATION
            and issue['metadata']['identityClosureSha256'] == context['closureSha256'], '身份闭包消费者未完整授权')
        _need(issue['metadata']['identityOwnerPersonIds'] == context['ownerPersonIds']
            and issue['metadata']['originalIdentityPersonsSha256'] == context['originalIdentityPersonsSha256'],
            '身份消费者原身份引用被篡改')
        _need(issue['metadata']['identityConflictIds'] == conflict_ids, '身份消费者矛盾引用被篡改')
    _need(contract['issueSetSha256'] == v.digest(contract['issues']), '身份合同问题hash不同')


def validate_identity_withdrawal(issue, update, proofs, original, notes):
    """Only a model-explicit evidence-bound conflict withdrawal permits unknown."""
    if issue.get('metadata', {}).get('classification') != CLASSIFICATION or issue['field'] != 'identity':
        return False
    # A model may preserve an already-unknown identity while refining the
    # observed role from the same bound source.  Name fields and aliases stay
    # byte-for-byte locked; only role may change.  This never clears a known
    # name, invents a name, or silently drops an existing unknown alias label.
    retained_unknown = (original['nameStatus'] == 'unknown' and not original['name']
        and not original['nameEvidence'] and all(update[field] == original[field]
            for field in ('name', 'nameStatus', 'nameEvidence', 'aliases')))
    # These phrases detect contradictory notes only.  Positive retention is
    # authorized by the typed unchanged identity and same-person source below,
    # not by requiring the model to repeat a particular Chinese phrase.
    absence = re.compile(
        r'(?:无|没有)(?:具体|真实|明确)?(?:真名|姓名|名字|名)'
        r'|(?:未|没有|没)(?:明确)?(?:提供|出现|提及|透露|交代|说明|给出|显示|标明)'
        r'(?:具体|真实|明确)?(?:真名|姓名|名字|名)'
        r'|未明确(?:真名|姓名|名字)')
    denied = re.compile(r'(?:并非|并不是|不是|不再|不能|不可|不应|不许|不要|不必|无需|无须|否认|反驳|驳斥)[^，,。！？!?；;\n]*$')
    contradictory_absence = any(denied.search(note[:match.start()])
        for note in notes for match in absence.finditer(note))
    contradictory_absence |= any(re.search(
        r'(?:并非|并不是|不是|并不为|不为|不再是|不再|已非|非)'
        r'(?:是|处于|为|保持|维持|属于|仍|仍然)?未知'
        r'|(?:不要|不得|不能|不应|不可|不许|勿|不必|无需|无须|不用)'
        r'(?:将|把)?(?:真名|姓名|名字)?(?:再|继续)?(?:保持|维持|保留)[^。！？!?；;]*未知'
        r'|(?:已有|有了|给出了)(?:真名|姓名|名字)'
        r'|(?:已明确|已经明确|已确认|已经确认|已证实|已经证实)(?:真名|姓名|名字)'
        r'|(?:真名|姓名|名字)[^，,。！？!?；;]*(?:已明确|已经明确|已确认|已经确认|已证实|已经证实)'
        r'|(?:已|已经)(?:给出|交代|说明|提供|透露|标明)(?:具体|真实)?(?:真名|姓名|名字)'
        r'|(?:真名|姓名|名字)[^，,。！？!?；;]*(?:已|已经)(?:给出|交代|说明|提供|透露|标明)',
        ''.join(note.split())) for note in notes)
    if retained_unknown:
        _need(not contradictory_absence, '姓名保持未知与模型备注中的姓名确认或否定冲突')
    if retained_unknown:
        _need(notes and all(note.strip() for note in notes), '姓名保持未知缺非空模型备注')
        _need(update['role'].strip(), '身份未知缺人物角色观察')
        pid = original['id']
        _need(any(pid in row['visiblePersonIds'] for row in proofs if row['kind'] == 'visual')
            and any(pid in row['personIds'] or row['speakerId'] == pid for row in proofs),
            '姓名保持未知缺同片目标人物画面绑定')
        return True
    if not (update['nameStatus'] == 'unknown' and update['name'] == '' and update['nameEvidence'] == '' and update['aliases'] == []):
        return False
    explicit = any('撤回' in note and any(term in note for term in ('姓名', '名字', '归属', '身份')) for note in notes)
    if not original['name'] and original['nameStatus'] == 'unknown':
        explicit |= any('保持未知' in note and any(term in note for term in ('姓名', '名字', '归属', '身份')) for note in notes)
        unchanged_unknown = all(original[field] == update[field]
            for field in ('name', 'nameStatus', 'nameEvidence', 'aliases'))
        explicit |= unchanged_unknown and any(
            '未知' in note and any(term in note for term in ('姓名', '名字'))
            for note in notes)
        retention_denied = any(any(term in note for term in ('姓名', '名字')) and re.search(
            r'(?:并非|并不是|不是|并不为|不为|不再是|不再|已非|非)'
            r'(?:是|处于|为|保持|维持|属于|仍|仍然)?未知'
            r'|(?:不要|不得|不能|不应|不可|不许|勿|不必|无需|无须|不用)'
            r'(?:将|把)?(?:姓名|名字)?(?:再|继续)?(?:保持|维持|保留)[^。！？!?；;]*未知',
            ''.join(note.split())) for note in notes)
        explicit &= not retention_denied
    _need(update['role'].strip() and explicit,
        '身份未知必须由模型明确撤回原姓名归属，不能程序清空')
    pid = original['id']
    _need(any(pid in row['visiblePersonIds'] for row in proofs if row['kind'] == 'visual')
        and any(pid in row['personIds'] or row['speakerId'] == pid for row in proofs), '姓名撤回缺同片目标人物画面绑定')
    if original['name']:
        _need(any(original['name'] in _material(row) and (pid in row['mentionedPersonIds'] or row['speakerId'] == pid
            or pid in row['visiblePersonIds']) for row in proofs) or any(original['name'] in note for note in notes),
            '姓名撤回未明确绑定原姓名观察')
    return True


def _literal_unknown_selfclaim(text, name, pid, answer, event):
    """Accept an attributed literal utterance, never confirm its claimed name."""
    value = answer.get('value')
    if (not isinstance(value, dict) or value.get('action') != text or event['action'] != text
            or value.get('speakerId') != pid or event['speakerId'] != pid
            or pid not in value.get('subjects', []) or pid not in event['subjects']
            or value.get('speechMode') != event['speechMode'] or event['speechMode'] != 'dialogue'):
        return False
    proofs = {row['id']: row for row in answer['evidence']}
    claims = [row for row in value.get('subjectEvidence', [])
        if row.get('personId') == pid and row.get('role') == 'speaker']
    covered, quote_ranges, bindings = [], [], []
    pattern = r'(?P<reporter>声称|自称|宣称|说道|说|表示)[：:\s]*(?:“(?P<zh>[^“”\n]+)”|"(?P<ascii>[^"\n]+)")'
    for match in re.finditer(pattern, text):
        group = 'zh' if match.group('zh') is not None else 'ascii'
        quote = match.group(group)
        if name not in quote:
            continue
        if re.search(r'(?:否认|否定|反驳|驳斥|拒绝|并非|不是|未|不|没|无)[^，,。！？!?；;\n]*$', text[:match.start()]):
            return False
        supported = [(claim, proofs[eid]) for claim in claims for eid in claim.get('evidenceIds', [])
            if claim.get('sourceQuote') == quote == claim.get('factQuote')
                and eid in proofs and proofs[eid]['kind'] in ('subtitle', 'speech')
                and proofs[eid]['text'] == quote and proofs[eid]['speakerId'] == pid
                and pid in proofs[eid]['personIds']
                and proofs[eid]['speechMode'] == event['speechMode']
                and proofs[eid]['sceneId'] == event['sceneId']
                and event['start'] <= proofs[eid]['start'] <= proofs[eid]['end'] <= event['end']]
        # A neutral reporting verb does not establish a person's name. Only a
        # verbatim first-person self-identification in this same event's bound
        # dialogue may survive as an utterance while the identity stays unknown.
        # No speaker, spelling, quotation, time or reference is inferred here.
        direct_report = match.group('reporter') in ('说道', '说', '表示')
        name_occurrences = list(re.finditer(re.escape(name), quote))
        self_identification = direct_report and name_occurrences and all(re.search(
            r'(?:^|[，,。！？!?；;\s])(?:我(?:就是|是|叫|的名字(?:是|叫))|在下(?:是|叫)?)\s*$',
            quote[:item.start()]) for item in name_occurrences)
        direct_rows = [row for row in proofs.values() if self_identification
            and row['id'] in event['evidenceIds'] and row['kind'] in ('subtitle', 'speech')
            and row['text'] == quote and row['speakerId'] == pid and pid in row['personIds']
            and row['speechMode'] == event['speechMode'] and row['sceneId'] == event['sceneId']
            and event['start'] <= row['start'] <= row['end'] <= event['end']]
        if (direct_report and not direct_rows) or (not direct_report and not supported):
            return False
        covered.append(match.span(group))
        quote_ranges.append(match.span(group))
        bindings.extend({'evidenceId': row['id'], 'evidenceRowSha256': v.digest(row),
            'subjectEvidenceSha256': v.digest(claim), 'literalQuoteSha256': v.digest(quote),
            'startOffset': match.start(group), 'endOffset': match.end(group)} for claim, row in supported)
        bindings.extend({'evidenceId': row['id'], 'evidenceRowSha256': v.digest(row),
            'sourceBinding': 'same-event-exact-first-person-self-identification',
            'literalQuoteSha256': v.digest(quote), 'startOffset': match.start(group),
            'endOffset': match.end(group)} for row in direct_rows)
    occurrences = list(re.finditer(re.escape(name), text))
    if not occurrences or not all(any(start <= item.start() and item.end() <= end
            for start, end in covered) for item in occurrences):
        return False
    outside = text
    for start, end in reversed(quote_ranges):
        outside = outside[:start] + ' ' * (end - start) + outside[end:]
    if re.search(
        r'(?:转述|转告|听说|听闻|据说|传闻|他人|另一人|别人|回忆|旁白|内心)'
        r'|(?:身份|姓名|名字)[^，,。！？!?；;\n]*(?:确认|证实|坐实|确定)'
        r'|(?:确认|证实|坐实|确定|披露|揭露)[^，,。！？!?；;\n]*(?:身份|姓名|名字)'
        r'|(?:确实是|的确是|确为|实为|正是|就是|真的是)', outside) is not None:
        return False
    return {'profile': 'same-speaker-literal-unknown-selfclaim-v1', 'eventId': event['id'],
        'field': 'action', 'personId': pid, 'originalName': name, 'actionSha256': v.digest(text),
        'sourceBindings': bindings, 'nameConfirmationPerformed': False, 'programInferredIdentity': False}


def validate_closure_result(contract, patch, result):
    validate_contract(contract)
    context = contract.get('sourceIdentityConflictContext')
    if context is None:
        return None
    answers = patch['answers'] if isinstance(patch['answers'], dict) else {row['issueId']: row for row in patch['answers']}
    issues = {(row['targetKind'], row['targetId'], row['field']): row for row in contract['issues']}
    final_people = {row['id']: row for row in result['persons']}
    literal_selfclaims = []
    for target in context['closureTargets']:
        issue = issues[tuple(target[field] for field in ('targetKind', 'targetId', 'field'))]
        answer = answers[issue['id']]
        _need(answer.get('resolved') is True, '身份消费者未同次明确核清，禁止正文')
        if target['targetKind'] == 'event' and target['field'] == 'sourceConsistency':
            text = ' '.join(answer['value'][field] for field in ('action', 'cause', 'result'))
        elif target['targetKind'] == 'ending':
            text = answer['value']
        else:
            continue
        for original in context['originalIdentityPersons']:
            name = original['name']
            if not name or name not in text or final_people[original['id']]['name'] == name:
                continue
            # The original name is an untrusted observation, retained for this
            # check even when this patch explicitly makes its owner unnamed.
            for field_name, field_text in ([(field, answer['value'][field]) for field in ('action', 'cause', 'result')]
                    if target['targetKind'] == 'event' else [('ending', text)]):
                if name not in field_text:
                    continue
                literal_selfclaim = (target['targetKind'] == 'event' and target['field'] == 'sourceConsistency'
                    and field_name == 'action'
                    and final_people[original['id']]['nameStatus'] == 'unknown'
                    and not final_people[original['id']]['name']
                    and _literal_unknown_selfclaim(field_text, name, original['id'], answer,
                        next(row for row in result['events'] if row['id'] == target['targetId'])))
                if literal_selfclaim:
                    literal_selfclaims.append(literal_selfclaim)
                _need(literal_selfclaim or any(name in _material(row) and any(person['name'] == name and person['id'] != original['id']
                    and (person['id'] in row['mentionedPersonIds'] or row['speakerId'] == person['id']
                        or row['kind'] == 'visual' and person['id'] in row['visiblePersonIds'])
                    for person in final_people.values()) for row in answer['evidence']),
                    '撤回/修正身份后正文来源仍沿用未绑定的原姓名消费者')
    return {'profile': CLOSURE_PROFILE, 'contextSha256': v.digest(context),
        'closureSha256': context['closureSha256'], 'candidateSha256': v.digest(result),
        'resolvedIssueIds': sorted(issues[tuple(target[field] for field in ('targetKind','targetId','field'))]['id']
            for target in context['closureTargets']), 'literalSelfclaimBindings': literal_selfclaims,
        'literalSelfclaimBindingsSha256': v.digest(literal_selfclaims), 'programInferredIdentity': False}


def final_receipt(sources, expected_episodes, primary_ledger):
    primary = {episode: {**packet, 'facts': packet['primaryFacts']} for episode, packet in sources.items()}
    _need(primary_ledger == scan_sources(primary, expected_episodes), '最终来源与当前原读身份ledger不一致')
    final = scan_sources(sources, expected_episodes)
    _need(final['complete'] and final['unresolvedCount'] == 0, '最终来源仍有身份冲突或缺集，禁止核心生成与导出')
    packets = [{key: deepcopy(sources[episode][key]) for key in
        ('episode', 'video', 'primaryFacts', 'facts', 'sourceRepairContract', 'sourceRepairReceipt',
         'sourceSupplementRaw', 'sourceSupplementAttempts')}
        for episode in sorted(sources)]
    return {'profile': RECEIPT_PROFILE, 'primaryLedger': deepcopy(primary_ledger),
        'primaryLedgerSha256': v.digest(primary_ledger), 'finalLedger': final,
        'finalLedgerSha256': v.digest(final), 'sourcePackets': packets, 'sourcePacketsSha256': v.digest(packets),
        'unresolvedCount': 0, 'complete': True, 'modelSemanticSupplementLimit': 1,
        'modelPrimarySourceSupplementLimit': 1, 'sourceQualityCorrectionLimit': 1, 'maxSourceCallAttempts': 2,
        'sourceQualityCorrectionCount': sum(any(attempt.get('recoveryCategory') == 'source_quality_correction'
            and attempt.get('attempt') == 2 and attempt.get('status') == 'completed'
            for attempt in packet['sourceSupplementAttempts']) for packet in packets),
        'programInferredIdentity': False}
