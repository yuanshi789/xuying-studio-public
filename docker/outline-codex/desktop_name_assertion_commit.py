"""Replay and atomically install only the authenticated name-span overlay."""
from copy import deepcopy

import desktop_name_assertion_proof as proof
import desktop_identity_name_evidence as names
from desktop_identity_correction_runtime import _delivery_provenance
from run_store import atomic_json
import validation as v

IDENTITY_KEYS = ('protocol', 'contentKey', 'model', 'effort', 'beforeBodySetSha256',
    'beforeBodiesSha256', 'sourceBindings', 'groupsSha256', 'candidatesSha256', 'nameLocationsSha256', 'limits', 'id')


def _context(plan):
    return {key: deepcopy(plan[key]) for key in IDENTITY_KEYS}


def _context_valid(flow, context):
    from desktop_name_assertion_runtime import _source_bindings, _candidates, _locations
    if (set(context) != set(IDENTITY_KEYS) or context['protocol'] != proof.PROTOCOL
            or context['contentKey'] != flow.content_key or context['model'] != flow.request['model']
            or context['effort'] != flow.request['effort']
            or context['id'] != v.digest({key: value for key, value in context.items() if key != 'id'})
            or proof.plain(context['sourceBindings']) != proof.plain(_source_bindings(flow))
            or context['candidatesSha256'] != v.digest(_candidates(flow))
            or context['nameLocationsSha256'] != v.digest(_locations(flow, _candidates(flow)))):
        raise proof.invalid('姓名来源覆盖计划未绑定当前原读、模型和原图定位')


def _receipt(plan, target, record, outcome):
    from desktop_name_assertion_runtime import _references, _request_text_keys
    before, after = plan['beforeBodies'][target], outcome['body']
    adaptive = record.get('requestProtocol') == 'desktop-name-evidence-v1'
    keys = (set() if adaptive else _request_text_keys(plan, record)) | set(record.get('verificationKeys', []))
    attached = {names.frame_key(frame) for frame in record['frames']}
    references = _references(plan, keys & attached)
    result = {'episode': target, 'session': record['session'],
        'bodySha256': v.digest({key: after[key] for key in ('episode', *v.TARGETS)}),
        'counts': {key: v.count(after[key]) for key in v.TARGETS},
        'completedAt': record['sessionSummary']['completedAt'], 'factualAccuracyVerified': False,
        'derivation': {'kind': proof.PROTOCOL, 'beforeBody': deepcopy(before),
            'beforeBodySha256': v.digest(before), 'basis': deepcopy(plan['basis'][target]),
            'plan': _context(plan), 'record': deepcopy(record), 'textReferences': deepcopy(references),
            'afterBodySha256': v.digest(after), 'patches': deepcopy(outcome['patches']),
            'callResultSha256': record['sessionSummary']['callResultSha256']}}
    if adaptive:
        from desktop_name_evidence_runtime import capsule
        result['derivation']['adaptiveEvidence'] = capsule(None, plan, record)
    return result


def validate_receipt(flow, session, receipt, body, origin, *, _shared_context=None, _basis_validated=False):
    from desktop_name_proof_cache import validation_scope
    with validation_scope(flow, fresh=_shared_context is None):
        return _validate_receipt(flow, session, receipt, body, origin,
            _shared_context=_shared_context, _basis_validated=_basis_validated)


def _validate_receipt(flow, session, receipt, body, origin, *, _shared_context=None, _basis_validated=False):
    from desktop_name_assertions import (discover_name_obligations, select_name_obligations,
        validate_name_assertion)
    from desktop_name_assertion_runtime import _target_group, _candidates
    derivation = receipt.get('derivation', {})
    if derivation.get('kind') != proof.PROTOCOL:
        raise proof.invalid('姓名正文衍生协议无效')
    before, basis, context, record = (derivation[key] for key in ('beforeBody', 'basis', 'plan', 'record'))
    if (derivation.get('beforeBodySha256') != v.digest(before)
            or not _basis_validated and not flow.restore_session_valid(
                basis['session'], basis['receipt'], before, basis['origin'])):
        raise proof.invalid('姓名正文修补没有有效原正文来源')
    if _shared_context is None:
        _context_valid(flow, context)
    elif context != _shared_context:
        raise proof.invalid('姓名正文与本次已完整认证的共享上下文不一致')
    target = body['episode']
    discovered = discover_name_obligations(flow.sources, {target: before})
    if len(discovered) != 1:
        raise proof.invalid('姓名正文原位置不能从原始来源重建')
    original, = discovered
    selected = select_name_obligations(original, set(record['group']['variants']))
    expected_group = {**_target_group({**context, 'candidates': _candidates(flow)}, selected, record['frames']),
        'retryFeedback': record['group'].get('retryFeedback', [])}
    if record.get('requestProtocol') == 'desktop-name-evidence-v1':
        expected_group.pop('retryFeedback', None)
    if proof.plain(record['group']) != proof.plain(expected_group):
        raise proof.invalid('姓名正文修补的候选或位置被改变')
    if record.get('requestProtocol') == 'desktop-name-evidence-v1':
        from desktop_name_evidence_runtime import validate_capsule
        outcome = validate_capsule(flow, context, selected, before, record, derivation['adaptiveEvidence'])
    else:
        source = proof.source(flow, context, record)
        texts = proof.verified_texts(flow, context, record['frames'], derivation['textReferences'])
        # Every preloaded transcription must still be among authenticated pixels.
        if any(texts.get(key) != value for key, value in record['nameTexts'].items()):
            raise proof.invalid('姓名视频预载文字不是实际盲核结果')
        outcome = validate_name_assertion(source['result'], record['group'], before, record['frames'], texts)
    if (outcome['unresolvedOccurrenceIds'] or not outcome['patches'] or outcome['body'] != body
            or derivation.get('afterBodySha256') != v.digest(body)
            or derivation.get('patches') != outcome['patches']
            or derivation.get('callResultSha256') != record['sessionSummary']['callResultSha256']
            or receipt.get('bodySha256') != v.digest({key: body[key] for key in ('episode', *v.TARGETS)})
            or receipt.get('counts') != {key: v.count(body[key]) for key in v.TARGETS}
            or receipt.get('completedAt') != record['sessionSummary']['completedAt']
            or receipt.get('session') != record['session'] or origin != record['runId']
            or proof.stable(session) != proof.stable(record['sessionSummary'])):
        raise proof.invalid('姓名正文不能由真实视频响应逐位置重放')
    from desktop_agent_workflow import validate_body
    validate_body(body, target, flow.tolerance)
    for value in (receipt, session):
        if 'originalRunId' in value or 'reusedFromRunId' in value:
            if value.get('originalRunId') != record['runId'] or not value.get('reusedFromRunId'):
                raise proof.invalid('姓名正文继承的真实owner与直前驱缺失')
            flow._content_block_ancestor(value['reusedFromRunId'])
    return outcome


def _outcomes(flow, plan):
    from desktop_name_assertion_runtime import _pending_groups, _replay_target_outcome
    from desktop_name_evidence_runtime import replay, KEY as evidence_key
    outcomes = {}
    for group in _pending_groups(plan):
        target = group['targetEpisode']
        records = [row for row in plan['requests'] if row['kind'] == 'video' and row['targetEpisode'] == target]
        # Prior paid attempts remain authenticated even when semantically bad.
        for old in records[:-1]:
            proof.source(flow, plan, old)
        selected = _replay_target_outcome(flow, plan, group, records)
        if selected is not None and any(row['kind'] == 'video' and row['targetEpisode'] == target
                for row in plan.get(evidence_key, {}).get('requests', [])):
            raise proof.invalid('已成功旧目标之后不能存在任何补证消费')
        adaptive = replay(flow, plan, group)
        if selected is not None and adaptive is not None:
            raise proof.invalid('同一姓名目标同时存在旧成功裁决与新补证')
        selected = selected or adaptive
        if selected is None:
            raise proof.invalid('姓名来源提交仍有未决原文位置')
        outcomes[target] = selected
    requested = {row['targetEpisode'] for row in plan['requests'] if row['kind'] == 'video'}
    requested.update(row['targetEpisode'] for row in plan.get(evidence_key, {}).get('requests', [])
        if row['kind'] == 'video')
    if requested != set(outcomes):
        raise proof.invalid('姓名视频请求超出未证姓名目标或提交遗漏已付费目标')
    return outcomes


def validate_commit(flow, plan):
    from desktop_name_proof_cache import validation_scope
    with validation_scope(flow):
        return _validate_commit(flow, plan)


def _validate_commit(flow, plan):
    from desktop_name_assertions import discover_name_obligations
    from desktop_name_assertion_runtime import (_source_bindings, _check_sources, _validate_budget,
        body_set, _supported, _references)
    context = _context(plan)
    _context_valid(flow, context)
    before = {int(ep): value for ep, value in plan['beforeBodies'].items()}
    after = {int(ep): value for ep, value in plan.get('afterBodies', {}).items()}
    basis = {int(ep): value for ep, value in plan['basis'].items()}
    receipts = {int(ep): value for ep, value in plan.get('receipts', {}).items()}
    if (plan.get('status') != 'committed' or set(before) != set(flow.expected)
            or plan['beforeBodiesSha256'] != v.digest(before)
            or plan['beforeBodySetSha256'] != v.digest(body_set(before))
            or context['groupsSha256'] != v.digest(plan['groups'])
            or context['candidatesSha256'] != v.digest(plan['candidates'])
            or context['nameLocationsSha256'] != v.digest(plan['nameLocations'])
            or proof.plain(discover_name_obligations(flow.sources, before)) != proof.plain(plan['groups'])
            or set(basis) != set(before)):
        raise proof.invalid('姓名来源提交原文或覆盖清单不完整')
    _validate_budget(plan)
    for episode, body in before.items():
        item = basis[episode]
        if not flow.restore_session_valid(item['session'], item['receipt'], body, item['origin']):
            raise proof.invalid('姓名来源提交的原正文回执已失效')
    for record in plan['requests']:
        proof.source(flow, plan, record)
    from desktop_name_evidence_runtime import load as load_evidence
    from desktop_identity_correction_runtime import _history
    load_evidence(flow, plan, _history(flow), recover=False)
    supported = _supported(flow, plan, _references(plan, set(plan['initialTextKeys'])))
    if sorted(supported) != plan['supportedNames']:
        raise proof.invalid('姓名来源提交的核字覆盖被改变')
    normalized = {**plan, 'beforeBodies': before, 'basis': basis}
    outcomes = _outcomes(flow, normalized)
    expected = deepcopy(before)
    expected_receipts = {}
    for target, (record, outcome) in outcomes.items():
        expected[target] = outcome['body']
        if expected[target] != before[target]:
            expected_receipts[target] = _receipt(normalized, target, record, outcome)
            validate_receipt(flow, record['sessionSummary'], expected_receipts[target], expected[target], record['runId'],
                _shared_context=context, _basis_validated=True)
    if (after != expected or proof.plain(receipts) != proof.plain(expected_receipts)
            or plan.get('afterBodySetSha256') != v.digest(body_set(after))
            or plan.get('changedEpisodes') != sorted(expected_receipts)):
        raise proof.invalid('姓名来源提交与真实逐位置响应重放不一致')
    return {**normalized, 'afterBodies': after, 'receipts': receipts}, outcomes


def commit(flow, plan, outcomes):
    from desktop_name_assertion_runtime import body_set, KEY
    after = deepcopy(plan['beforeBodies'])
    receipts = {}
    for target, (record, outcome) in outcomes.items():
        after[target] = outcome['body']
        if after[target] != plan['beforeBodies'][target]:
            receipts[target] = _receipt(plan, target, record, outcome)
    committed = {**deepcopy(plan), 'status': 'committed', 'afterBodies': after,
        'afterBodySetSha256': v.digest(body_set(after)), 'receipts': receipts,
        'changedEpisodes': sorted(receipts)}
    if plan['status'] == 'committed' and proof.plain(plan) != proof.plain(committed):
        raise proof.invalid('姓名来源已提交检查点与重放结果不同')
    committed, _ = validate_commit(flow, committed)
    flow.active()
    from desktop_attribution_local_repair_upgrade import save_working
    if not save_working(flow, committed):
        flow.ctx.checkpoint(KEY, committed)
    extension = plan.get('adaptiveNameEvidence', {})
    citation_calls = sum(len(row['requests']) for row in extension.get('citationRecovery', {}).values())
    discovery_calls = sum(len(row['requests']) for row in extension.get('nameDiscovery', {}).values())
    semantic_rows = [record for row in extension.get('attributionCompletion', {}).values() for record in row['requests']]
    semantic_calls = sum(record['status'] != 'not-sent' for record in semantic_rows)
    verification_rows = [record for key in ('attributionVerification', 'attributionLocalRepair')
        for row in extension.get(key, {}).values() for record in row['requests']]
    with flow.lock:
        for target, (record, outcome) in outcomes.items():
            flow.sessions[record['session']] = {**deepcopy(record['sessionSummary']),
                **_delivery_provenance(flow, record['runId'])}
            if target in receipts:
                flow.bodies[target] = deepcopy(after[target])
                flow.body_records[target] = {**deepcopy(receipts[target]),
                    **_delivery_provenance(flow, record['runId'])}
                atomic_json(flow.root / 'episodes' / f'{target}.json', flow.bodies[target])
        flow.name_assertion_commit = deepcopy(committed)
        flow.repairs.append({'type': proof.PROTOCOL, 'status': 'committed',
            'planSha256': v.digest(committed), 'changedEpisodes': sorted(receipts),
            'verifiedSourceNames': len(plan['supportedNames']),
            'reviewedTargetEpisodes': sorted(outcomes),
            'httpRequests': len(plan['requests']) + len(extension.get('requests', [])) + citation_calls + discovery_calls + semantic_calls + len(verification_rows),
            'legacyHttpRequests': len(plan['requests']),
            'adaptiveHttpRequests': len(extension.get('requests', [])),
            'citationHttpRequests': citation_calls, 'discoveryHttpRequests': discovery_calls, 'attributionHttpRequests': semantic_calls,
            'attributionReservedSlots': len(semantic_rows),
            'attributionProvenUnsentSlots': len(semantic_rows) - semantic_calls,
            'attributionVerificationHttpRequests': len(verification_rows),
            'attributionTotalReservedSlots': len(semantic_rows) + len(verification_rows),
            'beforeBodySetSha256': plan['beforeBodySetSha256'],
            'afterBodySetSha256': committed['afterBodySetSha256'], 'factualAccuracyVerified': False})


def core_preimage(flow, bodies):
    if getattr(flow, 'attribution_local_repair_upgrade', None) is not None:
        from desktop_attribution_local_repair_upgrade import core_preimage as upgraded_preimage
        return upgraded_preimage(flow, bodies)
    from desktop_name_assertion_runtime import body_set
    saved = getattr(flow, 'name_assertion_commit', None)
    if saved is None:
        return None
    plan, _outcome = validate_commit(flow, saved)
    if not plan['changedEpisodes']:
        return None
    if flow.bodies != plan['afterBodies'] or bodies != body_set(plan['afterBodies']):
        raise proof.invalid('核心重建前的正文不等于已认证姓名修补产物')
    prior = flow.inputs.get('resumeFromRunId')
    if not prior:
        return None
    state = flow._content_block_ancestor(prior)
    if state.get('result', {}).get('episodes') != body_set(plan['beforeBodies']):
        raise proof.invalid('核心失效原正文不属于直前驱完整交付')
    return {'bodies': deepcopy(plan['beforeBodies']),
        'bodyRecords': {ep: deepcopy(item['receipt']) for ep, item in plan['basis'].items()},
        'notes': {ep: deepcopy(body['notes']) for ep, body in plan['beforeBodies'].items()},
        'proofSHA256': v.digest(plan), 'beforeBodySetSHA256': plan['beforeBodySetSha256'],
        'afterBodySetSHA256': plan['afterBodySetSha256'], 'sourceRunId': prior}
