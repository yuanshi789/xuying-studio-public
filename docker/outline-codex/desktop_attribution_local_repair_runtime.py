"""Explicit edit coverage, with one authenticated upgrade slot for historical v1."""
from copy import deepcopy

import desktop_attribution_local_repair as pure
import desktop_attribution_verification_runtime as legacy
import desktop_attribution_verification as legacy_pure
import desktop_semantic_recovery as semantic
import desktop_semantic_recovery_runtime as completion
import desktop_name_assertion_proof as proof
import desktop_identity_reservation as reservation
import desktop_identity_name_evidence as names
from desktop_identity_correction_runtime import _frames_valid
from native_gemini_video_transport import native_transport_failure
from run_store import RunnerError
import validation as v


def adaptive():
    return completion.adaptive()


def check_budget(parent, verification, old_verification=None):
    if old_verification is None:
        raise proof.invalid('局部修正只允许已完成历史v1提案的一次升级')
    legacy.check_budget(parent, old_verification)
    rows = verification.get('requests')
    if (not isinstance(rows, list) or len(rows) > 1
            or not old_verification['requests'] or old_verification['requests'][-1]['status'] != 'completed'
            or parent.get('limits', {}).get('semanticRequests') != 3):
        raise proof.invalid('历史v1局部修正仅允许一个独立持久槽，不能重发或扩大预算')


def legacy_binding(flow, plan, extension, group):
    target = str(group['targetEpisode'])
    if target not in extension.get(legacy_pure.KEY, {}):
        return None
    ledger = legacy.check(flow, plan, extension, group)
    outcome = legacy.replay(flow, plan, extension, group)
    if outcome is None or outcome['unresolvedOccurrenceIds']:
        raise proof.invalid('局部修正升级必须认证历史v1已完成响应')
    record = ledger['requests'][-1]
    actual = proof.source(flow, ledger, record)
    effective = legacy_pure.effective_response(actual['result'], record)
    return record, effective, outcome, {**{key: record[key] for key in ('runId', 'session', 'sessionSha256')},
        'ledgerSha256': v.digest(ledger), 'responseSha256': v.digest(actual['result']),
        'effectiveResponseSha256': v.digest(effective), 'proposalBodySha256': v.digest(outcome['afterBody'])}


def identity(extension, parent, raw, outcome, old=None):
    value = {'protocol': pure.PROTOCOL, 'parentExtensionId': extension['id'],
        **{key: deepcopy(extension[key]) for key in ('contentKey', 'model', 'beforeBodySetSha256', 'sourceBindings')},
        'targetEpisode': parent['targetEpisode'],
        'proposalSource': {key: parent[key] for key in ('runId', 'session', 'sessionSha256')},
        'proposalResponseSha256': v.digest(raw), 'proposalBodySha256': v.digest(outcome['afterBody']),
        'limits': {'sharedAttributionSlots': 3, 'completedVerificationResponses': 1,
            'historicalV1UpgradeSlots': 1 if old is not None else 0},
        'legacyVerificationSource': deepcopy(old)}
    return {**value, 'id': v.digest(value)}


def parent_result(flow, plan, extension, group):
    value = completion.proposal(flow, plan, extension, group)
    if value is None:
        raise proof.invalid('原片修订核验必须绑定已完成且已核字的归属提案')
    parent, raw, outcome = value
    if not raw.get('edits') or outcome['unresolvedOccurrenceIds']:
        raise proof.invalid('只核验已完成姓名裁决且实际改写了剧情的归属提案')
    old = legacy_binding(flow, plan, extension, group)
    if old is not None:
        _record, raw, outcome, binding = old
    else:
        binding = None
    return parent, raw, outcome, binding


def intent(parent, raw, outcome, old=None):
    value = completion._intent(parent)
    value.update(requestProtocol=pure.PROTOCOL,
        proposalSource={key: parent[key] for key in ('runId', 'session', 'sessionSha256')},
        proposalResponse=deepcopy(raw), proposalBody=deepcopy(outcome['afterBody']),
        legacyVerificationSource=deepcopy(old))
    return value


def portable(record):
    value = {key: deepcopy(record[key]) for key in (
        'kind', 'targetEpisode', 'mode', 'group', 'frames', 'sourceFrames', 'nameTexts',
        'parentSource', 'parentDecision', 'priorDecision', 'requestProtocol', 'beforeBody',
        'tolerance', 'nameCatalog', 'proposalSource', 'proposalResponse', 'proposalBody', 'legacyVerificationSource')}
    value['frames'] = [{key: item for key, item in row.items() if key != 'path'} for row in value['frames']]
    return value


def check(flow, plan, extension, group, *, recover=False):
    target = str(group['targetEpisode'])
    parent, raw, outcome, old = parent_result(flow, plan, extension, group)
    ledger = extension[pure.KEY][target]
    expected = identity(extension, parent, raw, outcome, old)
    if any(ledger.get(key) != value for key, value in expected.items()):
        raise proof.invalid('修订核验父响应、原文、身份或预算被改变')
    check_budget(extension[semantic.KEY][target], ledger, extension.get(legacy_pure.KEY, {}).get(target))
    expected_intent = portable(intent(parent, raw, outcome, old))
    for index, record in enumerate(ledger['requests']):
        if portable(record) != expected_intent:
            raise proof.invalid('修订核验没有精确绑定原提案与原图材料')
        _frames_valid(flow, record['frames'])
        if record['status'] == 'reserved':
            if not recover:
                raise proof.invalid('修订核验请求状态未知，禁止重发')
            ledger['requests'][index] = record = reservation.recover_completed(flow, record, proof.scope(record),
                marker=proof.MARKER, binding=proof.tag(flow, ledger),
                video=proof.request_video(flow, record), frames=record['frames'])
            adaptive()._save(flow, plan)
        actual = proof.source(flow, ledger, record)
        if index:
            previous = ledger['requests'][index - 1]
            previous_actual = proof.source(flow, ledger, previous)
            if (previous['status'] != 'failed' or not native_transport_failure(
                    RunnerError(previous.get('errorCode', 'MODEL_ERROR'), ''), previous_actual).get('retryableTransport')
                    or portable(previous) != portable(record)):
                raise proof.invalid('修订核验只允许已证临时传输失败的同请求重试')
        if record['status'] == 'completed':
            effective = pure.effective_response(actual['result'], record)
            duration = flow.videos[group['targetEpisode']]['durationSeconds']
            original = completion.proposal(flow, plan, extension, group)[1]
            old_times = completion._shared_times(extension, parent, original, duration)
            old_times.update(semantic.new_times(raw, parent, duration))
            for old_record in extension.get(legacy_pure.KEY, {}).get(target, {}).get('requests', []):
                old_times.update(row['timeSeconds'] for row in old_record.get('evidenceFrames', []))
            target_attached = {row['timeSeconds'] for row in parent['frames'] if row['episode'] == group['targetEpisode']}
            all_times = old_times | (set(semantic.new_times(effective, record, duration)) - target_attached)
            if len(all_times) > 12:
                raise proof.invalid('修订核验与旧补证共享新增时点预算超限')
    return ledger


def validate_ledgers(flow, plan, extension, history, *, recover):
    ledgers = extension.get(pure.KEY, {})
    if not isinstance(ledgers, dict):
        raise proof.invalid('修订核验账本无效')
    observed = {(run_id, name) for run_id, state in history for name, row in state.get('sessions', {}).items()
        if name.startswith('gemini-attribution-completion-local-repair-')
        or row.get(proof.MARKER, {}).get('protocol') == pure.PROTOCOL}
    recorded = {(row['runId'], row['session']) for ledger in ledgers.values() for row in ledger['requests']}
    if observed != recorded:
        raise proof.invalid('局部修正真实请求与独立持久账本不一致，不能删除或重置预算')
    for run_id, _state in history:
        for key in ('desktop-name-assertion-v1', 'desktop-attribution-local-repair-upgrade-v1'):
            saved = flow.ctx.store.load_checkpoint(run_id, key)
            if key.endswith('upgrade-v1') and isinstance(saved, dict):
                saved = saved.get('workingPlan', {})
            previous = saved.get('adaptiveNameEvidence', {}).get(pure.KEY, {}) if isinstance(saved, dict) else {}
            for target, old_ledger in previous.items():
                current = ledgers.get(target, {})
                if current.get('id') != old_ledger.get('id'):
                    raise proof.invalid('已有局部修正核验账本被删除或更换')
                for row in old_ledger.get('requests', []):
                    matched = [item for item in current.get('requests', [])
                        if item.get('runId') == row.get('runId') and item.get('session') == row.get('session')]
                    if len(matched) != 1:
                        raise proof.invalid('已有局部修正核验槽被删除或重复')
                    # Reserved requests may acquire a verified terminal receipt;
                    # a terminal request can never be rewritten on another run.
                    if row.get('status') != 'reserved' and (
                            any(proof.plain(matched[0].get(key)) != proof.plain(value) for key, value in row.items())
                            or set(matched[0]) - set(row) - {'evidenceFrames', 'verificationKeys'}):
                        raise proof.invalid('已有局部修正完成或失败记录被改变')
    for target in ledgers:
        parent = extension[semantic.KEY][target]['requests'][-1]
        check(flow, plan, extension, parent['group'], recover=recover)


def replay(flow, plan, extension, group):
    if str(group['targetEpisode']) not in extension.get(pure.KEY, {}):
        return None
    ledger = check(flow, plan, extension, group)
    if not ledger['requests'] or ledger['requests'][-1]['status'] != 'completed':
        return None
    record = ledger['requests'][-1]
    if 'evidenceFrames' not in record or 'verificationKeys' not in record:
        return None
    actual = proof.source(flow, ledger, record)
    effective = pure.effective_response(actual['result'], record)
    frames = completion.evidence_frames(flow, record, effective)
    keys = {names.frame_key(completion.evidence.locate(item, record['group'], frames, name=True))
        for row in effective['decisions'] for item in row.get('nameEvidence', [])}
    if record['verificationKeys'] != sorted(keys) or len(keys) > 12:
        raise proof.invalid('修订核验原图盲核清单与真实响应不一致')
    return pure.validate(actual['result'], record, frames, adaptive().verified_texts(flow, plan, extension, frames))


def recover(flow, plan, extension, group):
    flow.active()
    target = str(group['targetEpisode'])
    parent, raw, outcome, old = parent_result(flow, plan, extension, group)
    ledgers = extension.setdefault(pure.KEY, {})
    if target not in ledgers:
        ledgers[target] = {**identity(extension, parent, raw, outcome, old), 'requests': []}
        adaptive()._save(flow, plan)
    ledger = check(flow, plan, extension, group, recover=True)
    while not ledger['requests'] or ledger['requests'][-1]['status'] == 'failed':
        # Reserve no paid call if the shared budget is exhausted.
        check_budget(extension[semantic.KEY][target], {**ledger, 'requests': ledger['requests'] + [{}]},
            extension.get(legacy_pure.KEY, {}).get(target))
        if ledger['requests']:
            previous = ledger['requests'][-1]
            actual = proof.source(flow, ledger, previous)
            if not native_transport_failure(RunnerError(previous.get('errorCode', 'MODEL_ERROR'), ''), actual).get('retryableTransport'):
                raise proof.invalid('原片修订核验并非可重试的临时传输失败，保留全部请求')
        try:
            completion._call(flow, plan, extension, ledger, intent(parent, raw, outcome, old))
        except RunnerError:
            if not ledger['requests'] or ledger['requests'][-1]['status'] != 'failed':
                raise
    record = ledger['requests'][-1]
    if record['status'] != 'completed':
        raise proof.invalid('原片修订核验未成功，已保留唯一请求，不能重发或重置预算')
    check(flow, plan, extension, group)
    actual = proof.source(flow, ledger, record)
    effective = pure.effective_response(actual['result'], record)
    frames = completion.evidence_frames(flow, record, effective, acquire=True)
    adaptive()._save(flow, plan)
    keys, by_key = set(), {names.frame_key(row): row for row in frames}
    for row in effective['decisions']:
        for item in row['nameEvidence']:
            keys.add(names.frame_key(completion.evidence.locate(item, record['group'], frames, name=True)))
    if len(keys) > 12:
        raise proof.invalid('修订核验姓名原图数量超限')
    for key in sorted(keys):
        adaptive()._text(flow, plan, extension, by_key[key], group['targetEpisode'])
    record['verificationKeys'] = sorted(keys)
    adaptive()._save(flow, plan)
    return replay(flow, plan, extension, group)
