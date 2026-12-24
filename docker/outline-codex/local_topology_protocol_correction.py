"""One model-only correction of redundant arrays after a closed split decision.

This module never supplies repaired source facts. A temporary complete old-Gate
validation copy is discarded; the sole correction call must return the required
arrays itself. Original model raw, all other values and source quotes stay locked.
"""
from copy import deepcopy
import json

import local_source_topology as topology
import source_field_repair as repair
import validation as v

PROFILE = 'same-source-model-topology-participant-sync-v1'
CODE = 'local_topology_participant_sync'
ARRAYS = ('personIds', 'visiblePersonIds')
ORIGINAL_FAILURE = '拓扑分组与同次参与者修正不一致，或偷改其他人物、原话类型/时间'
LOCK_KEYS = frozenset({'protocolCorrectionSpecSha256', 'factsLocked', 'referencesLocked',
    'factDecisionSha256', 'originalPatchSha256', 'correctedPatchSha256',
    'originalPatchRaw', 'correctedPatchRaw', 'performedBy'})


def _need(condition, message):
    if not condition:
        raise repair.RepairError(message)


def _exact(left, right):
    """Canonical JSON equality also locks array order and numeric representation."""
    return v.digest(left) == v.digest(right)


def _projection(patch, edits):
    masked = deepcopy(patch)
    for edit in edits:
        _need(edit['field'] in ('value.personIds', 'value.visiblePersonIds'),
            '拓扑结构纠正掩码字段越界')
        del masked['answers'][edit['issueId']]['value'][edit['field'].split('.')[1]]
    return masked


def correction_spec(raw, contract, patch, video, cast=None):
    """Recognize only an all-groups expansion at the original opaque-id slot.

    A split and every per-sentence direct visual binding must already have been
    authored in the same immutable model packet. This is not actor inference.
    """
    _need(isinstance(raw, dict) and isinstance(contract, dict), '缺少不可变原观察或合同')
    _need(contract['sourceRawSha256'] == v.digest(raw)
        and contract['projectedSha256'] == v.digest(contract['projected'])
        and contract['issueSetSha256'] == v.digest(contract['issues'])
        and patch.get('kind') == repair.PATCH_KIND
        and patch.get('protocol') == repair.PROTOCOL
        and type(patch.get('episode')) is int and patch['episode'] == contract['episode'] == video['episode']
        and patch.get('sourceRawSha256') == contract['sourceRawSha256']
        and patch.get('issueSetSha256') == contract['issueSetSha256']
        and video['sha256'] == contract['videoSha256']
        and _exact(video['durationSeconds'], contract['durationSeconds']),
        '拓扑纠正原包、原片、投影或问题集合绑定不同')
    v.conform(patch, repair.patch_schema(contract, video))
    raw_rows = {key: {r['id']: r for r in raw[key]} for key in ('persons', 'scenes', 'evidence')}
    projected_rows = {key: {r['id']: r for r in contract['projected'][key]}
        for key in ('persons', 'scenes', 'evidence')}
    people = topology.declarations(contract, patch['answers'])
    witness = deepcopy(patch)
    edits, bindings = [], []
    for issue in topology.topology_issues(contract):
        answer = patch['answers'][issue['id']]
        if answer.get('resolved') is not True or answer['value']['decision'] != 'split':
            continue
        meta = topology.bound_issue(contract, issue)
        value, pid = answer['value'], issue['targetId']
        # The wire receipt carries originalSourceRaw. Keep all topology rows
        # identical to those original rows so Java can independently bind them.
        _need(_exact(raw_rows['persons'][pid], projected_rows['persons'][pid]),
            '本窄拓扑纠正不授权人物投影差异')
        gids = [g['personId'] for g in value['groups']]
        assignments = {eid: g['personId'] for g in value['groups'] for eid in g['speechEvidenceIds']}
        affected_issues, affected_edits = [], []
        for eid in meta['speechEvidenceIds']:
            row = raw_rows['evidence'][eid]
            _need(_exact(row, projected_rows['evidence'][eid])
                and _exact(raw_rows['scenes'][row['sceneId']], projected_rows['scenes'][row['sceneId']]),
                '本窄拓扑纠正不授权对白或场景投影差异')
            candidates = [i for i in contract['issues'] if i['targetKind'] == 'evidence'
                and i['targetId'] == eid and i['field'] == 'speakerId'
                and i.get('metadata', {}).get('localTopologyIssueId') == issue['id']]
            _need(len(candidates) == 1, '同句缺少唯一同次拓扑参与者授权')
            participant_issue = candidates[0]
            current = patch['answers'][participant_issue['id']]
            _need(current.get('resolved') is True and current.get('newEvidence') == []
                and current.get('existingEvidenceIds') == [eid], '拓扑参与者须引用唯一原对白且无新事实')
            participant = current['value']
            _need(set(participant) == set(repair.PARTICIPANT_FIELDS)
                and participant['speakerId'] == assignments[eid]
                and _exact(participant['mentionedPersonIds'],
                    [assignments[eid] if x == pid else x for x in row['mentionedPersonIds']]),
                '拓扑发话者或被提及者尚未由模型闭合，不能当格式纠正')
            for field in ARRAYS:
                required = [assignments[eid] if x == pid else x for x in row[field]]
                if _exact(participant[field], required):
                    continue
                union = [item for old in row[field] for item in (gids if old == pid else [old])]
                _need(pid in row[field] and _exact(participant[field], union)
                    and len(union) == len(set(union)),
                    '只允许原编号槽误展开全组编号，不能删改其他人、顺序或新增未知人物')
                edit = {'issueId': participant_issue['id'], 'field': 'value.' + field,
                    'topologyIssueId': issue['id'], 'speechEvidenceId': eid,
                    'originalValue': deepcopy(participant[field]), 'requiredValue': required}
                affected_edits.append(edit)
                witness['answers'][participant_issue['id']]['value'][field] = deepcopy(required)
            affected_issues.append(deepcopy(participant_issue))
        if affected_edits:
            edits.extend(affected_edits)
            bindings.append({'topologyIssue': deepcopy(issue),
                'participantIssues': affected_issues, 'modelTopologyValueSha256': v.digest(value)})
    if not edits:
        return None
    # First explicitly verify every group, sentence, same-time single-subject
    # visual binding and consumer in the affected topology. Whole old-Gate
    # acceptance below is an additional witness, not a substitute for these.
    _, final_rows, _, _ = repair._prepare_rows(contract, witness['answers'])
    for binding in bindings:
        issue = binding['topologyIssue']; answer = witness['answers'][issue['id']]
        _need(answer['existingEvidenceIds'] == [], '本地分组不能借用旧visual身份')
        topology.validate_answer(issue, answer['value'], answer['newEvidence'],
            contract['projected'], final_rows, people, witness['answers'], contract)
    repair.merge(raw, contract, witness, video, cast)
    # Discarded witness is never returned or serialized as successful facts.
    return {'profile': PROFILE, 'originalPatchSha256': v.digest(patch),
        'sourceRawSha256': contract['sourceRawSha256'], 'issueSetSha256': contract['issueSetSha256'],
        'correctableEdits': edits, 'factDecisionSha256': v.digest(_projection(patch, edits)),
        'factsLocked': True, 'sourceQuotesLocked': True, 'evidenceSelectionLocked': True,
        'noProgramNameOrActorInference': True, 'maxProtocolCorrections': 1,
        'originalSourceRaw': deepcopy(raw), 'topologyBindings': bindings}


def merge(raw, contract, patch, video, cast=None):
    try:
        return repair.merge(raw, contract, patch, video, cast)
    except repair.RepairError as original:
        if isinstance(original, repair.ProtocolError) or str(original) != ORIGINAL_FAILURE:
            raise
        try:
            spec = correction_spec(raw, contract, patch, video, cast)
        except (v.InvalidOutput, KeyError, TypeError, ValueError):
            raise original
        if spec is None:
            raise
        failure = repair.ProtocolError(str(original) + '；同次split及逐句发话画面已闭合，'
            '仅允许模型在既有唯一纠正中同步精确冗余数组，其余完整原包不变', CODE)
        failure.protocol_correction_spec = spec
        failure.original_source_failure = str(original)
        raise failure from original


def validate_protocol_correction(previous, corrected, contract=None, correction_spec=None):
    if not isinstance(correction_spec, dict) or correction_spec.get('profile') != PROFILE:
        return repair.validate_protocol_correction(previous, corrected, contract, correction_spec)
    try:
        _need(contract is not None, '拓扑纠正缺少原合同')
        video = {'episode': contract['episode'], 'sha256': contract['videoSha256'],
            'durationSeconds': contract['durationSeconds']}
        expected = correction_spec_fn(correction_spec['originalSourceRaw'], contract, previous, video)
        _need(expected is not None and _exact(expected, correction_spec), '拓扑纠正规格未精确绑定原包和合同')
        v.conform(corrected, repair.patch_schema(contract, video))
        for edit in expected['correctableEdits']:
            field = edit['field'].split('.')[1]
            _need(_exact(corrected['answers'][edit['issueId']]['value'][field], edit['requiredValue']),
                '只能由模型返回精确唯一分组数组')
        _need(v.digest(_projection(corrected, expected['correctableEdits'])) == expected['factDecisionSha256'],
            '拓扑纠正修改了锁定的事实、原字、notes、引用顺序或数值类型')
    except (v.InvalidOutput, KeyError, TypeError, ValueError) as error:
        raise repair.ProtocolError(str(error), 'correction_changed_fact') from error
    return {'protocolCorrectionSpecSha256': v.digest(expected), 'factsLocked': True,
        'referencesLocked': True, 'factDecisionSha256': expected['factDecisionSha256'],
        'originalPatchSha256': v.digest(previous), 'correctedPatchSha256': v.digest(corrected),
        'originalPatchRaw': deepcopy(previous), 'correctedPatchRaw': deepcopy(corrected),
        'performedBy': 'source_model_protocol_correction'}


# Avoid shadowing the public function with validate's compatibility parameter.
correction_spec_fn = correction_spec


def protocol_correction_prompt(contract, video, failure, previous):
    spec = getattr(failure, 'protocol_correction_spec', None)
    if not isinstance(spec, dict) or spec.get('profile') != PROFILE:
        return repair.protocol_correction_prompt(contract, video, failure, previous)
    return (repair.patch_prompt(contract, video)
        + '\n上一完整原JSON已由你明确split、逐句speaker及同步发话visual。只将规格授权的value.personIds/'
          'value.visiblePersonIds误展开的跨组总集合改成requiredValue；requiredValue来自你本包唯一分组和原行，'
          '不是程序辨认人物。必须由你返回这些精确数组。不得再选择人、并组、换speaker或添加/删改其他人物。'
          '除授权数组外完整原JSON完全锁定，包括notes、全部resolved/value/newEvidence、原字、时间、kind、'
          '引用及数组顺序、数值类型；不加标注、不删备注、不重读改事实、不新增第三轮。无法仅修这些数组则保留失败。'
        + '\n精确纠正规格：' + json.dumps(spec, ensure_ascii=False, separators=(',', ':'), sort_keys=True)
        + '\n上一回合原JSON：' + json.dumps(previous, ensure_ascii=False, separators=(',', ':'), sort_keys=True))


def protocol_correction_schema(contract, video, failure):
    spec = getattr(failure, 'protocol_correction_spec', None)
    if not isinstance(spec, dict) or spec.get('profile') != PROFILE:
        return repair.protocol_correction_schema(contract, video, failure)
    return deepcopy(repair.patch_schema(contract, video))
