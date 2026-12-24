"""One source-quality correction for a complete, bound, conflicting first patch.

Only represented source defects in the first authorized patch qualify. Other
episodes are never treated as identity truth. Literal quote bindings and reply
timestamps are checked without choosing replacement facts. The second response
still passes the unchanged source merger and final ledger.
"""
from copy import deepcopy
import json
import re

import native_video_evidence as native
import source_field_repair as repair
import source_identity_reconciliation as identity
import source_quality_guard as quality
import timed_native_evidence as timed
import validation as v

PROFILE = 'owned-source-quality-correction-v1'
CATEGORY = 'source_quality_correction'
CODE = 'source_quality_correction_required'
PROMPT_PROFILE = 'owned-source-quality-correction-prompt-v1'
MARKER = '\n来源事实纠正输入：'
SPEC_KEYS = {'profile', 'code', 'recoveryCategory', 'episode', 'originalSourceRaw',
    'sourceRawSha256', 'originalContract', 'originalContractSha256', 'video',
    'firstPatch', 'firstPatchSha256', 'firstSourceCall', 'firstSourceCallSha256',
    'firstOutputContract', 'firstOutputContractSha256', 'currentBinding',
    'currentBindingSha256', 'firstSourceReuse', 'firstSourceReuseSha256',
    'failures', 'failuresSha256', 'authorizedScope', 'authorizedScopeSha256',
    'firstAttempt', 'nextAttempt', 'maxAttempts'}
CAPSULE_KEYS = {'profile', 'episode', 'videoSHA256', 'sourceRawSha256', 'issueSetSha256',
    'originalContractSha256', 'firstPatchSha256', 'sourcePatchSchemaSha256',
    'specSha256', 'originalContractMetadata', 'previousAnswers', 'failures'}


def _need(condition, message):
    if not condition:
        raise repair.RepairError(message)


class SourceQualityCorrectionRequired(repair.ProtocolError):
    def __init__(self, spec):
        super().__init__('完整首补证的已授权来源声明存在确定性缺陷；只允许同一原MP4的唯一第二次授权纠正', CODE)
        self.recovery_category = CATEGORY
        self.source_quality_correction_spec = deepcopy(spec)


def _typed_first(contract, patch, video):
    identity.validate_contract(contract)
    v.conform(patch, repair.patch_schema(contract, video))
    _need(patch['protocol'] == repair.PROTOCOL and patch['kind'] == repair.PATCH_KIND
        and type(patch['episode']) is int and patch['episode'] == contract['episode'] == video['episode']
        and patch['sourceRawSha256'] == contract['sourceRawSha256']
        and patch['issueSetSha256'] == contract['issueSetSha256'] == v.digest(contract['issues'])
        and contract['videoSha256'] == video['sha256']
        and v.digest(contract['durationSeconds']) == v.digest(video['durationSeconds'])
        and contract['projectedSha256'] == v.digest(contract['projected']), '来源质量纠正首包封套或合同不同')
    issue_ids = {row['id'] for row in contract['issues']}
    original_ids = {row['id'] for row in contract['projected']['evidence']}
    _need(len(issue_ids) == len(contract['issues']) and set(patch['answers']) == issue_ids,
        '来源质量纠正须完整回答原问题集合')
    for issue in contract['issues']:
        answer = patch['answers'][issue['id']]
        refs = answer['existingEvidenceIds']
        _need(len(refs) == len(set(refs)) and set(refs) <= original_ids,
            '来源质量纠正首包原证据ID未知或重复')
        if answer['resolved'] is False:
            _need('value' not in answer and not refs and not answer['newEvidence']
                and 'graphicNameProof' not in answer, '来源质量纠正不能借机清理未解决事实')
        else:
            _need('value' in answer, '来源质量纠正不能补首包缺失事实值')
            if not refs and not answer['newEvidence']:
                _need(issue['field'] == 'mediaTime' and issue['targetKind'] in ('scene', 'event', 'evidence'),
                    '来源质量纠正首包缺来源不是媒体时间问题')
            if issue['field'] == 'mediaTime':
                timed._time(answer['value'], video['durationSeconds'])
                _need(issue['start'] <= answer['value']['start'] <= answer['value']['end'] <= issue['end'],
                    '来源质量纠正首包时间值超出原授权')


def _observations(contract, patch):
    people = {row['id']: deepcopy(row) for row in contract['projected']['persons']}
    declarations = {}
    for issue in contract['issues']:
        answer = patch['answers'][issue['id']]
        if issue['targetKind'] != 'person' or answer['resolved'] is not True:
            continue
        pid, field = issue['targetId'], issue['field']
        if field in ('name', 'identity'):
            for key, value in answer['value'].items():
                signature = (pid, key)
                _need(signature not in declarations or declarations[signature] == v.digest(value),
                    '首包同人物姓名声明不一致')
                declarations[signature] = v.digest(value)
                people[pid][key] = deepcopy(value)
        elif field == 'referenceMatch':
            people[pid]['referenceMatch'] = deepcopy(answer['value'])
    return people


def _local_identity_proofs_bound(contract, patch, person_id, video):
    """A remote primary observation never overrides fully cited local answers.

    This only decides whether the old observation remains local correction
    feedback. The unchanged actual merger validates the original raw and cast;
    the final full-source ledger still rejects unresolved cross-episode pairs.
    """
    try:
        context = contract['sourceIdentityConflictContext']
        issues = {(row['targetKind'], row['targetId'], row['field']): row for row in contract['issues']}
        for target in context['closureTargets']:
            issue = issues[tuple(target[k] for k in ('targetKind', 'targetId', 'field'))]
            if patch['answers'][issue['id']]['resolved'] is not True:
                return False
        people = _observations(contract, patch)
        person = people[person_id]
        if person['nameStatus'] != 'visible_spelling' or not person['name']:
            return False
        proof_sets = _answer_proofs(contract, patch)
        scenes = {row['id']: deepcopy(row) for row in contract['projected']['scenes']}
        for issue in contract['issues']:
            answer = patch['answers'][issue['id']]
            if answer['resolved'] and issue['targetKind'] == 'scene' and issue['field'] == 'mediaTime':
                scenes[issue['targetId']].update(deepcopy(answer['value']))
        if (video['episode'] != contract['episode'] or video['sha256'] != contract['videoSha256']
                or v.digest(video['durationSeconds']) != v.digest(contract['durationSeconds'])):
            return False
        for field in ('name', 'identity'):
            issue = issues.get(('person', person_id, field))
            if issue is None:
                if field == 'identity':
                    return False
                continue
            answer, proofs = patch['answers'][issue['id']], proof_sets[issue['id']]
            if answer['resolved'] is not True:
                return False
            for row in proofs:
                timed.validate_evidence(row, video, people, scenes)
            graphic = answer.get('graphicNameProof')
            if not (repair._bound_name(person, {row['id']: row for row in proofs})
                    or graphic is not None and repair._graphic_bound_name(person, proofs, graphic)):
                return False
        if any(row['personId'] == person_id for row in _name_binding_failures(contract, patch)):
            return False
        issue = issues[('person', person_id, 'referenceMatch')]
        answer, proofs = patch['answers'][issue['id']], proof_sets[issue['id']]
        match = person['referenceMatch']
        refs = match['visualEvidenceIds']
        if (answer['resolved'] is not True or match['status'] != 'matched' or not match['anchorId']
                or not match['basis'].strip() or not refs or len(refs) != len(set(refs))):
            return False
        indexed = {row['id']: row for row in proofs}
        if not set(refs) <= set(indexed):
            return False
        for eid in refs:
            row = indexed[eid]
            if row['kind'] != 'visual' or person_id not in row['visiblePersonIds']:
                return False
            timed.validate_evidence(row, video, people, scenes)
        return True
    except (v.InvalidOutput, KeyError, TypeError, ValueError):
        return False


def _persistent_conflicts(contract, patch, video=None):
    context = contract.get('sourceIdentityConflictContext')
    if context is None:
        return []
    people = _observations(contract, patch)
    # Only an explicit local identity/ref answer is a candidate observation.
    issues = {(row['targetKind'], row['targetId'], row['field']): row for row in contract['issues']}
    failures = []
    for conflict in context['conflicts']:
        local, remote = ((conflict['left'], conflict['right'])
            if conflict['left']['episode'] == contract['episode'] else (conflict['right'], conflict['left']))
        pid = local['personId']
        _need(local['episode'] == contract['episode'] and remote['episode'] != contract['episode']
            and pid in context['ownerPersonIds'] and pid in people, '原身份矛盾观察不属于当前授权')
        for field in ('identity', 'referenceMatch'):
            issue = issues.get(('person', pid, field))
            _need(issue is not None and patch['answers'][issue['id']]['resolved'] is True,
                '来源质量纠正不能把未核清身份当作完成声明')
        person, match = people[pid], people[pid]['referenceMatch']
        if (person['nameStatus'] != 'visible_spelling' or not person['name']
                or match['status'] != 'matched' or not match['anchorId']):
            continue
        same_anchor = match['anchorId'] == remote['anchorId']
        same_name = person['name'] == remote['name']
        remains = ((same_anchor and not identity._same_spelling(person['name'], remote['name']))
            or (same_name and not same_anchor))
        if not remains:
            continue
        # Either kind compares against an untrusted remote primary observation,
        # not a command to rename/re-anchor a directly supported local person.
        # Missing local closure/proofs retain the original failure unchanged.
        if (conflict['kind'] in ('same_anchor_different_visible_names', 'same_visible_name_different_anchors')
                and video is not None and _local_identity_proofs_bound(contract, patch, pid, video)):
            continue
        # A newly supplied direct alias is not declared false here. Its old
        # proof validator remains authoritative; do not force a name change.
        relation = match.get('nameRelation')
        original_relation = next(row for row in contract['projected']['persons']
            if row['id'] == pid)['referenceMatch'].get('nameRelation')
        if relation is not None and relation != original_relation:
            continue
        observation = {'episode': contract['episode'], 'personId': pid, 'name': person['name'],
            'nameStatus': person['nameStatus'], 'referenceStatus': match['status'], 'anchorId': match['anchorId']}
        failures.append({'kind': 'original_identity_conflict_persists', 'conflictId': conflict['conflictId'],
            'conflictKind': conflict['kind'], 'ownerEpisode': contract['episode'],
            'ownerPersonIds': deepcopy(conflict['ownerPersonIds']), 'originalPairSha256': v.digest(conflict),
            'candidateLocalObservation': observation, 'candidateLocalObservationSha256': v.digest(observation),
            'sourceIdentityConflictContextSha256': v.digest(context)})
    return failures


def _literal_binding_failures(contract, patch):
    """Report exact failed claim bindings, never invent their replacement text.

    Inspect only existing sourceConsistency answers. The source merger remains
    authoritative for subject roles, identities, scene attribution and facts.
    """
    immutable, final_rows, authorized, new_rows = repair._prepare_rows(contract, patch['answers'])
    failures = []
    for issue in contract['issues']:
        if issue['targetKind'] != 'event' or issue['field'] != 'sourceConsistency':
            continue
        answer = patch['answers'][issue['id']]
        if answer['resolved'] is not True:
            continue
        value = answer['value']
        proofs = {eid: (final_rows[eid] if eid in authorized else immutable[eid])
            for eid in answer['existingEvidenceIds']}
        proofs.update({row['id']: new_rows[row['id']] for row in answer['newEvidence']})
        for index, claim in enumerate(value['subjectEvidence']):
            facts = any(claim['factQuote'] in value[key] for key in ('action', 'cause', 'result'))
            source = any(eid in proofs and claim['sourceQuote'] in
                (proofs[eid]['observation'] if proofs[eid]['kind'] == 'visual' else proofs[eid]['text'])
                for eid in claim['evidenceIds'])
            literal = claim['factQuote'] in claim['sourceQuote']
            restatement = (claim.get('quoteBinding') == repair.QUOTE_BINDING
                and repair._speaker_restatement(claim, value, list(proofs.values())))
            if facts and source and (literal or restatement):
                continue
            failures.append({'kind': 'subject_literal_source_binding_failed',
                'issueId': issue['id'], 'eventId': issue['targetId'], 'claimIndex': index,
                'personId': claim['personId'], 'answerSha256': v.digest(answer),
                'claimSha256': v.digest(claim), 'factQuoteInRevisedFact': facts,
                'sourceQuoteInBoundEvidence': source, 'factQuoteInSourceQuote': literal,
                'validSpeakerRestatement': restatement, 'programInferredSpeakerOrPlot': False})
    return failures


def _answer_proofs(contract, patch):
    """Use the existing atomic source view; never infer or repair a source row."""
    immutable, final_rows, authorized, new_rows = repair._prepare_rows(contract, patch['answers'])
    return {issue['id']: [deepcopy(final_rows[eid] if eid in authorized else immutable[eid])
        for eid in patch['answers'][issue['id']]['existingEvidenceIds']]
        + [deepcopy(new_rows[row['id']]) for row in patch['answers'][issue['id']]['newEvidence']]
        for issue in contract['issues']}




def _subject_role_binding_failures(contract, patch):
    """Report unchanged merger rejections before the one owned correction.

    Evidence, subject, role and quotes stay exactly model-selected. The program
    only reports the original direct-source validator's result for every claim.
    """
    proofs_by_issue = _answer_proofs(contract, patch)
    failures = []
    for issue in contract['issues']:
        answer = patch['answers'][issue['id']]
        if (issue['targetKind'] != 'event' or issue['field'] != 'sourceConsistency'
                or answer['resolved'] is not True):
            continue
        value = answer['value']
        proofs = proofs_by_issue[issue['id']]
        for index, claim in enumerate(value['subjectEvidence']):
            try:
                repair._validate_subject_claim(claim, value, proofs)
            except v.InvalidOutput as error:
                failures.append({'kind': 'subject_direct_source_role_binding_failed',
                    'issueId': issue['id'], 'eventId': issue['targetId'], 'claimIndex': index,
                    'personId': claim['personId'], 'declaredRole': claim['role'],
                    'evidenceIds': deepcopy(claim['evidenceIds']),
                    'answerSha256': v.digest(answer), 'claimSha256': v.digest(claim),
                    'sourceEvidenceRowsSha256': v.digest(proofs),
                    'mergerValidationError': str(error),
                    'programInferredSpeakerOrPlot': False})
    return failures


def _person_name_scope_failures(contract, patch):
    """Report the unchanged annotation guard's name-only scope locks.

    The same provisional person declarations as the original guard supply
    roles and aliases. Reporting every drift neither changes the answers nor
    lends another person's identity authorization to a name-only answer.
    """
    people = repair.topology.declarations(contract, patch['answers'])
    failures = []
    for issue in contract['issues']:
        answer = patch['answers'][issue['id']]
        if (issue['targetKind'] != 'person' or issue['field'] != 'name'
                or answer['resolved'] is not True):
            continue
        original, proposed = people[issue['targetId']], answer['value']
        changed = [key for key in ('role', 'aliases') if proposed[key] != original[key]]
        if not changed:
            continue
        locked = {key: deepcopy(original[key]) for key in changed}
        submitted = {key: deepcopy(proposed[key]) for key in changed}
        failures.append({'kind': 'person_name_only_scope_failed',
            'issueId': issue['id'], 'personId': issue['targetId'], 'field': issue['field'],
            'changedLockedFields': changed, 'originalLockedValues': locked,
            'proposedLockedValues': submitted, 'originalLockedValuesSha256': v.digest(locked),
            'proposedLockedValuesSha256': v.digest(submitted), 'answerSha256': v.digest(answer),
            'mergerValidationError': '格式标注不得授权改原角色或别名',
            'programInferredIdentity': False, 'programChangedPatch': False,
            'originalAuthorizationOnly': True})
    return failures


def _name_consumed_original_proofs(contract, patch, name_issue):
    """Read only explicit final name/event/ending citations of original rows."""
    immutable, final_rows, authorized, new_rows = repair._prepare_rows(contract, patch['answers'])
    proofs = {**final_rows, **new_rows}
    events = {row['id']: deepcopy(row) for row in contract['projected']['events']}
    ending_refs = deepcopy(contract['projected']['endingEvidenceIds'])
    for issue in contract['issues']:
        answer = patch['answers'][issue['id']]
        if answer['resolved'] and issue['targetKind'] == 'event' and issue['field'] == 'mediaTime':
            events[issue['targetId']].update(deepcopy(answer['value']))
    for issue in contract['issues']:
        answer = patch['answers'][issue['id']]
        if not answer['resolved']:
            continue
        kind, field, target = issue['targetKind'], issue['field'], issue['targetId']
        refs = answer['existingEvidenceIds'] + [row['id'] for row in answer['newEvidence']]
        if kind == 'ending' and field == 'ending':
            ending_refs = refs
        elif kind == 'event' and field in ('sourceConsistency', 'evidenceIds', 'mediaTime', 'mode', 'speakerId', 'cause', 'action', 'result'):
            event = events[target]
            if field == 'evidenceIds':
                event['evidenceIds'] = deepcopy(answer['value'])
            in_event = [eid for eid in refs if eid in proofs and not
                (proofs[eid]['end'] < event['start'] or proofs[eid]['start'] > event['end'])]
            event['evidenceIds'] = list(dict.fromkeys(event['evidenceIds'] + in_event))
    refs = set(patch['answers'][name_issue['id']]['existingEvidenceIds'])
    refs.update(ending_refs)
    for event in events.values():
        refs.update(event['evidenceIds'])
    return [deepcopy(final_rows[eid]) for eid in sorted(refs & set(immutable))]


def _name_source_conflict(original, proposed, proofs):
    """Find mutually inconsistent cited spellings, never choose the true name.

    Only a changed visible spelling and its explicitly retained same-person
    source references are compared. Raw observations stay immutable. A model
    may correct old OCR by explicitly using non-conflicting final citations;
    the program does not select or remove a reference or invent an identity.
    """
    if (original['nameStatus'] != 'visible_spelling'
            or proposed['nameStatus'] != 'visible_spelling'
            or not original['name'] or not proposed['name']
            or identity._same_spelling(original['name'], proposed['name'])):
        return []
    if identity._direct_alias({'evidence': proofs}, proposed, original['name'], proposed['name']):
        return []
    return sorted((deepcopy(row) for row in proofs
        if row['kind'] == 'subtitle' and repair._supports_name(original, row)
        and not repair._supports_name(proposed, row)), key=lambda row: row['id'])


def _name_binding_failures(contract, patch):
    """Collect actual resolved name proofs rejected by the unchanged merger.

    Unknown retention is not a missing name. Identity withdrawal remains owned
    by its existing validator; this list does not invent a replacement name.
    """
    people = {row['id']: row for row in contract['projected']['persons']}
    proofs_by_issue = _answer_proofs(contract, patch)
    observed = _observations(contract, patch)
    failures = []
    for issue in contract['issues']:
        answer = patch['answers'][issue['id']]
        if (issue['targetKind'] != 'person' or issue['field'] not in ('name', 'identity')
                or answer['resolved'] is not True):
            continue
        value = answer['value']
        if value['nameStatus'] == 'unknown' and not value['name']:
            proofs = proofs_by_issue[issue['id']]
            withdrawal_error = ''
            try:
                authorized = identity.validate_identity_withdrawal(
                    issue, value, proofs, people[issue['targetId']], answer['notes'])
            except v.InvalidOutput as exc:
                authorized, withdrawal_error = False, str(exc)
            if not authorized:
                failures.append({'kind': 'person_unknown_identity_binding_failed',
                    'issueId': issue['id'], 'personId': issue['targetId'], 'field': issue['field'],
                    'answerSha256': v.digest(answer), 'valueSha256': v.digest(value),
                    'sourceEvidenceRowsSha256': v.digest(proofs),
                    'identityWithdrawalValid': False, 'identityWithdrawalError': withdrawal_error,
                    'programInferredName': False})
            continue
        person = {**people[issue['targetId']], **value}
        proofs = proofs_by_issue[issue['id']]
        consumed = _name_consumed_original_proofs(contract, patch, issue)
        # Alias relationships are explicit model declarations. Only their cited
        # direct original proof can exempt two names; aliases=[] or a label alone
        # cannot. The existing reference/alias validator remains authoritative.
        relation = observed[issue['targetId']]['referenceMatch'].get('nameRelation')
        alias_proofs = []
        if relation is not None:
            _old, final_rows, _authorized, new_rows = repair._prepare_rows(contract, patch['answers'])
            available = {**final_rows, **new_rows}
            alias_proofs = [deepcopy(available[eid]) for eid in relation['evidenceIds'] if eid in available]
        if identity._direct_alias({'evidence': alias_proofs}, observed[issue['targetId']],
                people[issue['targetId']]['name'], value['name']):
            conflicts = []
        else:
            conflicts = _name_source_conflict(people[issue['targetId']], observed[issue['targetId']], consumed)
        if conflicts:
            failures.append({'kind': 'person_name_source_conflict', 'issueId': issue['id'],
                'personId': issue['targetId'], 'field': issue['field'],
                'answerSha256': v.digest(answer), 'valueSha256': v.digest(value),
                'originalName': people[issue['targetId']]['name'], 'proposedName': value['name'],
                'conflictingEvidenceIds': [row['id'] for row in conflicts],
                'conflictingEvidenceRowsSha256': v.digest(conflicts),
                'programInferredName': False, 'originalNameAssumedCorrect': False})
        bound = repair._bound_name(person, {row['id']: row for row in proofs})
        graphic_bound, graphic_error = False, ''
        if answer.get('graphicNameProof') is not None:
            try:
                graphic_bound = repair._graphic_bound_name(person, proofs, answer['graphicNameProof'])
            except v.InvalidOutput as exc:
                graphic_error = str(exc)
        if (bound or graphic_bound) and not graphic_error:
            continue
        quote = person['nameEvidence'].strip()
        failures.append({'kind': 'person_name_source_binding_failed', 'issueId': issue['id'],
            'personId': issue['targetId'], 'field': issue['field'], 'answerSha256': v.digest(answer),
            'valueSha256': v.digest(value), 'sourceEvidenceRowsSha256': v.digest(proofs),
            'nameEvidenceContainsName': bool(person['name'] and person['name'] in quote),
            'nameEvidenceInBoundSource': bool(quote) and any(quote in
                (row['observation'] if row['kind'] == 'visual' else row['text']) for row in proofs),
            'samePersonNameSourceSupported': any(repair._supports_name(person, row) for row in proofs),
            'boundNameValid': bool(bound), 'graphicNameProofValid': bool(graphic_bound),
            'graphicNameProofError': graphic_error, 'programInferredName': False})
    return failures



def _consequence_binding_failures(contract, patch, video):
    """Diagnose only model-declared, already-authorized consequence fields.

    This is a validation-only view. Every fact, time and citation is copied
    from an explicit model answer; no event, subject or evidence is inferred.
    The original merger still validates every source row and final fact.
    """
    immutable, final_rows, authorized, new_rows = repair._prepare_rows(contract, patch['answers'])
    view = deepcopy(contract['projected'])
    view['evidence'] = list(final_rows.values()) + list(new_rows.values())
    targets = {kind: {row['id']: row for row in view[key]}
        for kind, key in (('event', 'events'), ('scene', 'scenes'), ('person', 'persons'))}
    owned = {}
    proofs = {row['id']: row for row in view['evidence']}
    # Explicit times precede reference filtering, independent of answer order.
    for issue in contract['issues']:
        answer = patch['answers'][issue['id']]
        if answer['resolved'] and issue['field'] == 'mediaTime' and issue['targetKind'] in targets:
            targets[issue['targetKind']][issue['targetId']].update(deepcopy(answer['value']))
    for issue in contract['issues']:
        answer = patch['answers'][issue['id']]
        if not answer['resolved']:
            continue
        kind, field, target = issue['targetKind'], issue['field'], issue['targetId']
        refs = answer['existingEvidenceIds'] + [row['id'] for row in answer['newEvidence']]
        if kind == 'person' and field in ('identity', 'name'):
            targets[kind][target].update(deepcopy(answer['value']))
        elif kind == 'ending' and field == 'ending':
            view['ending'] = answer['value']
            view['endingEvidenceIds'] = refs
            owned[('ending', 'ending', 'ending')] = issue['id']
        elif kind == 'event':
            event = targets[kind][target]
            if field == 'sourceConsistency':
                for key in repair.CONSISTENCY_FIELDS:
                    event[key] = deepcopy(answer['value'][key])
                for key in ('action', 'cause', 'result'):
                    owned[(kind, target, key)] = issue['id']
            elif field in ('action', 'cause', 'result'):
                event[field] = answer['value']
                owned[(kind, target, field)] = issue['id']
            elif field == 'evidenceIds':
                event[field] = deepcopy(answer['value'])
            if field in ('sourceConsistency', 'action', 'cause', 'result', 'speakerId', 'mode', 'mediaTime', 'evidenceIds'):
                in_event = [eid for eid in refs if eid in proofs and not
                    (proofs[eid]['end'] < event['start'] or proofs[eid]['start'] > event['end'])]
                event['evidenceIds'] = list(dict.fromkeys(event['evidenceIds'] + in_event))
    failures = []
    for guard_issue in quality._consequence_issues(view, video):
        key = tuple(guard_issue[k] for k in ('targetKind', 'targetId', 'field'))
        if key not in owned:
            continue  # An unowned fact cannot gain correction authorization.
        failures.append({'kind': 'source_consequence_binding_failed', 'issueId': owned[key],
            'consequenceGuardIssue': guard_issue, 'consequenceGuardIssueSha256': v.digest(guard_issue),
            'programInferredFacts': False, 'originalAuthorizationOnly': True})
    return failures


def _failures(contract, patch, video):
    _typed_first(contract, patch, video)
    missing = [{'kind': 'media_time_source_missing', 'issueId': issue['id'],
        'targetKind': issue['targetKind'], 'targetId': issue['targetId'], 'field': 'mediaTime',
        'answerSha256': v.digest(patch['answers'][issue['id']])}
        for issue in contract['issues'] if issue['field'] == 'mediaTime'
        and patch['answers'][issue['id']]['resolved'] is True
        and not patch['answers'][issue['id']]['existingEvidenceIds']
        and not patch['answers'][issue['id']]['newEvidence']]
    conflicts = _persistent_conflicts(contract, patch, video)
    # Identity conflicts are independently actionable. Do not hide them until
    # the final validator merely because all media-time source IDs are present.
    # Missing time-source handling remains owned by its existing citation path.
    inherited = (missing if conflicts else []) + conflicts
    return (inherited + _literal_binding_failures(contract, patch)
        + _subject_role_binding_failures(contract, patch)
        + _person_name_scope_failures(contract, patch)
        + _name_binding_failures(contract, patch)
        + _consequence_binding_failures(contract, patch, video)
        + quality.make_quote_order_failures(contract, patch, video)
        + [{'kind': 'source_cross_mode_reference_overlap', 'issueId': row['id'],
            'eventId': row['targetId'], 'referenceGuardIssue': row,
            'referenceGuardIssueSha256': v.digest(row), 'programSelectedReferences': False}
           for row in repair.patch_reference_overlap_issues(contract, patch, video)]
        + repair.source_answer_binding_failures(contract, patch, video))


def _scope(contract):
    context = contract.get('sourceIdentityConflictContext')
    return {'issueSetSha256': contract['issueSetSha256'],
        'issueIds': sorted(row['id'] for row in contract['issues']),
        'projectedSha256': contract['projectedSha256'],
        'sourceIdentityConflictContextSha256': v.digest(context),
        'identityClosureSha256': context['closureSha256'] if context is not None else None}


def make_spec(raw, contract, previous, video, first_call, first_output_contract, current_binding, first_reuse=None):
    try:
        _need(v.digest(raw) == contract['sourceRawSha256'], '来源质量纠正原raw不同')
        _need(isinstance(current_binding, str) and re.fullmatch(r'[0-9a-f]{64}', current_binding),
            '来源质量纠正缺本次运行完整内容绑定')
        native.validate_call(first_call, video)
        _need(first_call['resultSHA256'] == v.digest(previous), '来源质量纠正首包不是实际模型原结果')
        schema = repair.patch_schema(contract, video)
        from compact_native_patch_schema import _requires_shared_schema, PROFILE as shared_profile
        _need(first_call.get('schemaSHA256') == v.digest(schema), '来源质量纠正首包调用不是原typed输出schema')
        _need(isinstance(first_output_contract, dict) and set(first_output_contract) == {
                'profile', 'outputSchema', 'outputSchemaSha256', 'selectedWireProfile',
                'episode', 'sourceRawSha256', 'issueSetSha256'}
            and first_output_contract.get('profile') == 'owned-source-supplement-output-contract-v1'
            and first_output_contract.get('outputSchema') == schema
            and first_output_contract.get('outputSchemaSha256') == v.digest(schema)
            and first_output_contract.get('selectedWireProfile') ==
                (shared_profile if _requires_shared_schema(schema) else 'canonical-native-schema-v1')
            and first_output_contract.get('sourceRawSha256') == contract['sourceRawSha256']
            and first_output_contract.get('issueSetSha256') == contract['issueSetSha256']
            and first_output_contract.get('episode') == video['episode'], '首补证owned输出合同不同')
        prepared = repair.prepare(raw, video)
        expected = deepcopy(prepared['projected']); expected['notes'] = []
        projected = deepcopy(contract['projected']); projected['notes'] = []
        _need(v.digest(expected) == v.digest(projected), '来源质量纠正原机械投影被更换')
        _need(v.digest([i for i in prepared['issues'] if i['field'] == 'mediaTime'])
            == v.digest([i for i in contract['issues'] if i['field'] == 'mediaTime']),
            '来源质量纠正媒体时间授权不是原raw完整闭包')
        failures = _failures(contract, previous, video)
        if not failures:
            return None
        scope = _scope(contract)
        _derived, reference_extension = repair.extend_reference_contract(contract, previous, video)
        if reference_extension is not None:
            scope['sourceReferenceExtension'] = reference_extension
        return {'profile': PROFILE, 'code': CODE, 'recoveryCategory': CATEGORY, 'episode': video['episode'],
            'originalSourceRaw': deepcopy(raw), 'sourceRawSha256': v.digest(raw),
            'originalContract': deepcopy(contract), 'originalContractSha256': v.digest(contract),
            'video': native.video_binding(video), 'firstPatch': deepcopy(previous), 'firstPatchSha256': v.digest(previous),
            'firstSourceCall': deepcopy(first_call), 'firstSourceCallSha256': v.digest(first_call),
            'firstOutputContract': deepcopy(first_output_contract), 'firstOutputContractSha256': v.digest(first_output_contract),
            'currentBinding': deepcopy(current_binding), 'currentBindingSha256': v.digest(current_binding),
            'firstSourceReuse': deepcopy(first_reuse), 'firstSourceReuseSha256': v.digest(first_reuse),
            'failures': failures, 'failuresSha256': v.digest(failures), 'authorizedScope': scope,
            'authorizedScopeSha256': v.digest(scope), 'firstAttempt': 1, 'nextAttempt': 2, 'maxAttempts': 2}
    except (v.InvalidOutput, KeyError, TypeError, ValueError):
        return None


def check_first(*args, **kwargs):
    spec = make_spec(*args, **kwargs)
    if spec is not None:
        raise SourceQualityCorrectionRequired(spec)


def _validated_spec(contract, video, spec):
    _need(isinstance(spec, dict) and set(spec) == SPEC_KEYS, '来源质量纠正规格不完整')
    expected = make_spec(spec['originalSourceRaw'], contract, spec['firstPatch'], video,
        spec['firstSourceCall'], spec['firstOutputContract'], spec['currentBinding'], spec['firstSourceReuse'])
    _need(expected is not None and v.digest(expected) == v.digest(spec), '来源质量纠正规格不是完整首包与原授权的确定性再生')
    return spec


def prompt_capsule(spec):
    capsule = {'profile': PROMPT_PROFILE, 'episode': spec['episode'], 'videoSHA256': spec['video']['sha256'],
        'sourceRawSha256': spec['sourceRawSha256'], 'issueSetSha256':
            spec['authorizedScope'].get('sourceReferenceExtension', {}).get(
                'derivedIssueSetSha256', spec['authorizedScope']['issueSetSha256']),
        'originalContractSha256': spec['originalContractSha256'], 'firstPatchSha256': spec['firstPatchSha256'],
        'sourcePatchSchemaSha256': spec['firstOutputContract']['outputSchemaSha256'],
        'originalContractMetadata': {'profile': spec['originalContract']['profile'],
            'projectionLog': deepcopy(spec['originalContract']['projectionLog']),
            'projectedNotes': deepcopy(spec['originalContract']['projected']['notes'])},
        'specSha256': v.digest(spec), 'previousAnswers': deepcopy(spec['firstPatch']['answers']),
        'failures': deepcopy(spec['failures'])}
    if 'sourceReferenceExtension' in spec['authorizedScope']:
        capsule['originalContractMetadata']['sourceReferenceExtension'] = deepcopy(
            spec['authorizedScope']['sourceReferenceExtension'])
    return capsule


def correction_contract(contract, video, spec):
    _validated_spec(contract, video, spec)
    derived, witness = repair.extend_reference_contract(contract, spec['firstPatch'], video)
    _need(witness == spec['authorizedScope'].get('sourceReferenceExtension'), '引用追加授权不能确定性再生')
    return derived


def _prompt(contract, video, capsule):
    extension = capsule['originalContractMetadata'].get('sourceReferenceExtension')
    references = ('首补证实际typed时间暴露了完整final引用guard；本次派生合同仅追加编号'
        + json.dumps(extension['addedIssueIds'], ensure_ascii=False, separators=(',', ':'))
        + '的配对evidenceIds授权。显式选择每个事件最终同场景来源集合，程序不替你删选；'
        '所有未授权的原人物、原话、时间、场景与事实仍逐字段锁定。新派生问题与原问题一并回答，'
        '只有这一次第二轮，不新增第三轮或预算。' if extension else '')
    consequence_instruction = ('强后果来源缺陷必须按consequenceGuardIssue的同事件、同人物、同时间原片核清；'
        '引用写口吐血不自动证明持续流血，静态血迹不自动证明吐血动作。'
        '在原授权字段由模型补给直接来源，或撤回/准确改写无来源断言；'
        '若同一行动/结果在已授权action、cause、result或ending重复出现，同次同步核清，不能保留旧错误。'
        if any(row['kind'] == 'source_consequence_binding_failed' for row in capsule['failures']) else '')
    name_proof_instruction = ('更正姓名或OCR拼写时，notes不是证据；不能只修改name/nameEvidence并声称已核清，却仍只引用不含新姓名的旧quote。'
        '必须回看同一原MP4，在同时间、同被称呼者提供完整新subtitle证据或原合同支持的姓名字牌/graphicNameProof，并明确引用；'
        '锁定旧来源行与原raw不改写。若最终name/event/ending仍明确消费矛盾旧quote，须在已有授权内由模型核清和选择来源；'
        '没有对应授权或直接原片证据就真实失败，不新增字段、第三次补证或让程序代选删除ID。'
        if any(row['kind'] in ('person_name_source_conflict', 'person_name_source_binding_failed')
            for row in capsule['failures']) else '')
    name_conflict_instruction = ('person_name_source_conflict表示本次改名仍引用了同人物直接支持另一拼写的来源，并不认定旧名正确。'
        '逐项对照originalName、proposedName及conflictingEvidenceIds，回看同一原MP4对应字幕/姓名字牌和被称呼者；'
        '远端primary是待核矛盾观察，不是姓名答案；逐字重读本片姓名所在画面的字形，并同时对照同片所有本人自称及被称呼原句，不能按远端候选重写本片可见字。'
        '姓名与最终所引用原字必须一致，不可只增加一条相反新quote却继续引用矛盾旧quote。'
        '若原OCR误读，由模型显式选择准确姓名与有效来源ID；原raw保留，程序不替你选名或删ID。'
        '若确为同人别名/改名，按已有nameRelation提供同人两姓名和别名关系的直接原文，不能编别名；'
        '仅在本集无法确定且原合同已有identity撤回授权时按原条件保持未知，不能借未知绕过已有姓名证据。'
        if any(row['kind'] == 'person_name_source_conflict' for row in capsule['failures']) else '')
    subject_role_instruction = ('subject_direct_source_role_binding_failed表示主体摘句虽可能逐字存在，但所声明role没有对应同人物直接来源。'
        'speaker只适用于原字幕或语音明确speakerId为该人物，旁白提到的行动者不能借旁白者声音标为speaker；'
        'visible_actor须有对应visual及visiblePersonIds，mentioned_actor或affected须有同人物的直接提及或可见行为依据。'
        '回看本集原片，在原授权sourceConsistency包由模型选择实际主体、role、摘句与引用，或撤回无来源事实；'
        '不能只修改role标签骗过程序，不扩大既有授权或增加第三次补证。'
        if (any(row['kind'] == 'subject_direct_source_role_binding_failed' for row in capsule['failures'])
            or any(row['targetKind'] == 'event' and row['field'] == 'sourceConsistency'
                for row in contract['issues'])) else '')
    name_scope_instruction = ('person_name_only_scope_failed表示name补证越过原角色/别名锁；'
        '该name回答的role及aliases（含列表顺序）必须逐字保持originalLockedValues，不能以姓名补证缩写角色或删改别名。'
        '只有对应人物自己的identity问题能按其原授权核清身份，其他人物或其他字段的identity授权不能借用；'
        'notes不构成授权。由模型完整更正已有回答，不由程序恢复值，不扩权或增加第三次补证。'
        if any(row['kind'] == 'person_name_only_scope_failed' for row in capsule['failures']) else '')
    return (repair.patch_prompt(contract, video)
        + '\n这是同一原MP4唯一第二次来源纠正，非正文复核。failures仅列出本首包已授权回答的实际来源或逐字绑定缺陷。'
        '另一集仅是矛盾观察，不是正确姓名或外观答案；只回看本集原片确定原授权事实和全部身份消费者。'
        '只重做原合同已有问题，不新增授权字段；完整返回原typed patch，媒体时间必须附同源ID或完整新证据。'
        '保留未授权原话/事实；可以依据本集原片显式撤回错误姓名并保持未知，按原合同同步所有消费者；'
        '不能仅为通过程序清空姓名或编造身份、删除事件或把合法自称引语改成已确认姓名；引用不得冒充身份确认。'
        'previousAnswers是上一实际失败包，仅供定位，错误事实不锁为正确答案。此后不再增加来源语义回合。'
        '逐项解决failures：主体factQuote必须逐字存在于修订action/cause/result及其直接来源，不能以近义转述替代原字；'
        '明确反驳/回应须依据同场景原句先后，不能倒转威胁与回击，也不能靠删除有源原话回避错误。'
        '每项保留的行动、原因、结果分别给实际支持来源，不用一条对白掩盖其他事实缺源；原片未交代的原因保持未知或空。'
        + references + consequence_instruction + name_proof_instruction + name_conflict_instruction + subject_role_instruction + name_scope_instruction
        + repair.quality_correction_ownership_prompt(contract)
        + MARKER + json.dumps(capsule, ensure_ascii=False, separators=(',', ':')))


def correction_prompt(contract, video, spec):
    _validated_spec(contract, video, spec)
    return _prompt(correction_contract(contract, video, spec), video, prompt_capsule(spec))


def correction_schema(contract, video, spec):
    _validated_spec(contract, video, spec)
    return repair.quality_correction_patch_schema(correction_contract(contract, video, spec), video)


def owned_capsule(contract, video, capsule):
    _need(isinstance(capsule, dict) and set(capsule) == CAPSULE_KEYS
        and capsule['profile'] == PROMPT_PROFILE, '来源质量纠正模型输入胶囊字段不同')
    for key in ('videoSHA256', 'sourceRawSha256', 'issueSetSha256', 'originalContractSha256',
                'firstPatchSha256', 'sourcePatchSchemaSha256', 'specSha256'):
        _need(isinstance(capsule[key], str) and re.fullmatch(r'[0-9a-f]{64}', capsule[key]), '来源质量纠正胶囊哈希无效')
    _need(type(capsule['episode']) is int and capsule['episode'] == contract['episode'] == video['episode']
        and capsule['videoSHA256'] == video['sha256'] and capsule['sourceRawSha256'] == contract['sourceRawSha256']
        and capsule['issueSetSha256'] == contract['issueSetSha256'], '来源质量纠正胶囊媒体或合同不同')
    metadata = capsule['originalContractMetadata']
    _need(isinstance(metadata, dict) and set(metadata) in (
            {'profile', 'projectionLog', 'projectedNotes'},
            {'profile', 'projectionLog', 'projectedNotes', 'sourceReferenceExtension'})
        and metadata['profile'] == repair.PROFILE and isinstance(metadata['projectionLog'], list)
        and isinstance(metadata['projectedNotes'], list)
        and all(isinstance(note, str) for note in metadata['projectedNotes']),
        '来源质量纠正原合同元数据字段不同')
    original = deepcopy(contract)
    original['profile'] = metadata['profile']
    original['projectionLog'] = deepcopy(metadata['projectionLog'])
    original['projected']['notes'] = deepcopy(metadata['projectedNotes'])
    original['projectedSha256'] = v.digest(original['projected'])
    extension = metadata.get('sourceReferenceExtension')
    if extension is not None:
        _need(isinstance(extension, dict) and extension.get('profile') == repair.REFERENCE_EXTENSION_PROFILE
            and extension.get('maxAttempts') == 2 and extension.get('programSelectedReferences') is False,
            '引用追加授权协议或调用上限不同')
        added = extension.get('addedIssueIds')
        _need(isinstance(added, list) and added and len(added) == len(set(added))
            and set(added) <= {i['id'] for i in original['issues']}, '引用追加授权消费者不完整')
        original['issues'] = [i for i in original['issues'] if i['id'] not in added]
        original['issueSetSha256'] = v.digest(original['issues'])
        _need(original['issueSetSha256'] == extension.get('originalIssueSetSha256'), '引用追加原问题集合不同')
    _need(v.digest(original) == capsule['originalContractSha256']
        and (extension is not None or not {'profile', 'projectionLog'} <= set(contract)
            or v.digest(contract) == capsule['originalContractSha256']),
        '来源质量纠正胶囊不是同一完整原合同')
    contract = original
    previous = {'protocol': repair.PROTOCOL, 'kind': repair.PATCH_KIND, 'episode': capsule['episode'],
        'sourceRawSha256': capsule['sourceRawSha256'], 'issueSetSha256': contract['issueSetSha256'],
        'answers': deepcopy(capsule['previousAnswers'])}
    failures = _failures(contract, previous, video)
    schema = repair.patch_schema(contract, video)
    effective, expected_extension = repair.extend_reference_contract(contract, previous, video)
    _need(expected_extension == extension, '引用追加授权不是同一首包与完整guard的确定性再生')
    if extension is not None:
        _need(effective['issueSetSha256'] == capsule['issueSetSha256'], '引用追加最终问题集合不同')
    _need(failures and v.digest(failures) == v.digest(capsule['failures'])
        and v.digest(previous) == capsule['firstPatchSha256']
        and v.digest(schema) == capsule['sourcePatchSchemaSha256'], '来源质量纠正胶囊不是完整首包实际失败再生')
    return _prompt(effective, video, capsule), repair.quality_correction_patch_schema(effective, video)


def validate_correction(previous, corrected, contract, spec, video, call):
    _validated_spec(contract, video, spec)
    effective = correction_contract(contract, video, spec)
    _need(v.digest(previous) == spec['firstPatchSha256'], '来源质量纠正首包被更换')
    native.validate_call(call, video)
    _need(call['resultSHA256'] == v.digest(corrected)
        and call.get('schemaSHA256') == v.digest(repair.quality_correction_patch_schema(effective, video))
        and call['callId'] != spec['firstSourceCall']['callId']
        and call['requestSHA256'] != spec['firstSourceCall']['requestSHA256'], '来源质量纠正没有独立第二次同片实际响应')
    _typed_first(effective, corrected, video)
    _need(not _persistent_conflicts(effective, corrected, video), '唯一第二次纠正后原身份观察矛盾仍存在')
    _need(not _literal_binding_failures(effective, corrected), '唯一第二次纠正后主体逐字来源绑定仍不成立')
    _need(not _subject_role_binding_failures(effective, corrected), '唯一第二次纠正后主体与直接来源角色绑定仍不成立')
    _need(not _name_binding_failures(effective, corrected), '唯一第二次纠正后姓名与同人物原字来源绑定仍不成立')
    _need(not quality.make_quote_order_failures(effective, corrected, video),
        '唯一第二次纠正后逐字原话回应时间方向仍相反')
    _need(not repair.patch_reference_overlap_issues(effective, corrected, video),
        '唯一第二次纠正后最终来源引用跨场景跨模式时间仍重叠')
    capsule = prompt_capsule(spec)
    return {'profile': PROFILE, 'recoveryCategory': CATEGORY, 'sourceQualityCorrectionSpecSha256': v.digest(spec),
        'promptCapsuleSha256': v.digest(capsule), 'firstPatchSha256': spec['firstPatchSha256'],
        'correctedPatchRaw': deepcopy(corrected), 'correctedPatchSha256': v.digest(corrected),
        'firstSourceCallSha256': spec['firstSourceCallSha256'],
        'correctedSourceCallSha256': v.digest(call), 'sourceRawSha256': spec['sourceRawSha256'],
        'originalContractSha256': spec['originalContractSha256'], 'authorizedScopeSha256': spec['authorizedScopeSha256'],
        'failureListSha256': spec['failuresSha256'], 'sameVideo': True,
        'sameContract': effective == contract, 'sameRaw': True,
        'factsLocked': False, 'originalAuthorizationOnly': effective == contract, 'maxAttempts': 2,
        'modelReviewPerformed': False, 'factualAccuracyVerified': False, 'performedBy': 'source_model_quality_correction'}
