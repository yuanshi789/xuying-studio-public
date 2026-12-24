"""Reuse a completed native core only after replaying its immutable provenance.

This projects an old completion into the new delivery. It never edits an old
run, manufactures a native call, or treats source/body notes as core notes.
"""
from copy import copy, deepcopy
from datetime import datetime
import json
import re

import validation as v
from native_video_evidence import provider_matches_bound_session
from native_gemini_video_transport import TEXT_PROFILE, PROVIDER
from run_store import RunnerError

PROVENANCE = frozenset({'reusedFromRunId', 'originalRunId'})
ERROR = 'DESKTOP_CORE_REUSE_INVALID'


def _need(ok, message):
    if not ok:
        raise RunnerError(ERROR, '已完成核心表复用校验失败：' + message, 422)


def _plain(value):
    # Runtime derivations may use integer episode keys; persisted JSON uses
    # strings. Compare their JSON values without discarding ambiguous keys.
    def unique_object(pairs):
        _need(len({key for key, _ in pairs}) == len(pairs), '回执 JSON 对象键重复')
        return dict(pairs)
    return json.loads(json.dumps({key: item for key, item in value.items()
        if key not in PROVENANCE}, ensure_ascii=False, allow_nan=False),
        object_pairs_hook=unique_object)


def _time(value):
    _need(isinstance(value, str), '完成时间缺失')
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    _need(parsed.tzinfo is not None, '完成时间没有时区')
    return parsed


def _owner(flow, prior, state, summary, record):
    original = summary.get('originalRunId', summary.get('reusedFromRunId', prior))
    _need(isinstance(original, str) and re.fullmatch('[a-f0-9]{32}', original), '实际运行身份无效')
    owner = flow._content_block_ancestor(original)
    _need(owner is not None and owner.get('status') == 'completed'
        and owner.get('quiescent') is True and owner.get('executionId') == summary.get('executionId'),
        '实际核心请求不属于已完成的同内容祖先')
    if original == prior:
        _need(summary.get('executionId') == state.get('executionId')
            and all(summary.get(key, prior) == prior and record.get(key, prior) == prior
                for key in PROVENANCE), '核心请求所属运行冲突')
    else:
        inherited_from = flow.ctx.store.request(prior)['input'].get('resumeFromRunId')
        _need(summary.get('originalRunId') == original and record.get('originalRunId') == original
            and summary.get('reusedFromRunId') == inherited_from
            and record.get('reusedFromRunId') == inherited_from,
            '继承核心缺少真实 owner 与直前驱绑定')
    owner_summary = owner.get('desktopAgentSessions', {}).get(record['session'])
    owner_record = owner.get('receipt', {}).get('core')
    _need(isinstance(owner_summary, dict) and isinstance(owner_record, dict)
        and _plain(owner_summary) == _plain(summary) and _plain(owner_record) == _plain(record),
        '核心公开会话或回执与真实 owner 不一致')
    return original, owner


def _source(flow, summary, session, owner):
    # Retained body sessions may accept an explicitly transitioned old model.
    # A core delivery has no such exemption in the normal acceptance contract.
    _need(summary.get('model') == flow.request.get('model')
        and summary.get('effort') == flow.request.get('effort'), '核心模型或 effort 与当前请求不一致')
    source = flow.completed_native_source(summary, session, owner)
    _need(isinstance(source, dict), '实际原生完成凭证无效')
    receipt = source.get('nativeTextReceipt', {})
    _need(source.get('transport') == 'gemini-native-text'
        and source.get('profile') == TEXT_PROFILE and provider_matches_bound_session(flow, owner, session, receipt,
            run=flow._content_block_ancestor(owner))
        and receipt.get('status') == 'completed'
        and source.get('requestHash') == v.digest({'profile': TEXT_PROFILE,
            'executionId': summary['executionId'], 'requestSHA256': summary['requestSHA256']})
        and receipt.get('videoIncluded') is False and not receipt.get('originalImageAttachments')
        and source.get('startedAt') == summary.get('startedAt')
        and source.get('completedAt') == summary.get('completedAt'), '核心请求媒体或时间与公开会话不一致')
    _need(_time(source['startedAt']) <= _time(source['completedAt']), '核心请求完成早于开始')
    return source


def _final_core(flow, prior, state, summary, record, original, owner, source):
    raw = source.get('result')
    _need(isinstance(raw, dict), '实际核心响应缺失')
    if raw.get('kind') != 'core_cell_patch':
        _need(source['nativeTextReceipt'].get('schemaSHA256') == v.digest(v.schema('core')),
            '核心响应未使用标准核心 schema')
        core = v.core(deepcopy(raw), flow.expected)
        _need(summary.get('resultSha256') == v.digest(raw), '核心结果摘要不一致')
        return core, False

    # A historical cell patch is a supported old workflow, but is deliberately
    # not reusable here. First replay it so corruption cannot masquerade as an
    # unsupported format and silently trigger a fresh model call.
    rows = [row for row in owner.get('receipt', {}).get('repairs', [])
        if isinstance(row, dict) and row.get('type') == 'core'
        and row.get('mode') == 'native-cell-patch']
    _need(len(rows) == 1, '历史核心局修缺少唯一授权')
    repair = rows[0]
    before_summary = owner.get('desktopAgentSessions', {}).get(repair.get('session'))
    _need(isinstance(before_summary, dict), '历史核心局修缺少原响应会话')
    before_source = _source(flow, before_summary, repair['session'], original)
    before = before_source.get('result')
    _need(v.digest(before) == repair.get('rejectedResultSha256')
        and before_source['nativeTextReceipt'].get('schemaSHA256') == v.digest(v.schema('core')),
        '历史核心局修原响应已变化')
    try:
        v.core(deepcopy(before), flow.expected)
    except v.InvalidOutput as error:
        targets = flow.core_commentary_targets(before, error)
    else:
        targets = []
    _need(targets and [row['key'] for row in targets] == repair.get('authorizedCells'),
        '历史核心局修授权与真实拒绝不一致')
    _need(source['nativeTextReceipt'].get('schemaSHA256') == v.digest(flow.core_cell_patch_schema(targets)),
        '历史核心局修未绑定授权 schema')
    merged, core = flow.merge_core_cell_patch(before, raw, targets, flow.expected)
    _need(v.digest(merged) == summary.get('resultSha256')
        and _time(record['startedAt']) <= _time(before_source['startedAt'])
        and _time(before_source['completedAt']) <= _time(source['startedAt']),
        '历史核心局修结果或顺序不一致')
    return core, True


def _delivery(flow, bodies, prior, state):
    request = flow.ctx.store.request(prior)
    receipt, result = state.get('receipt'), state.get('result')
    _need(isinstance(receipt, dict) and isinstance(result, dict), '直前驱缺少完整交付回执')
    _need(all(receipt.get(key) == request.get(key) for key in (
        'jobId', 'revision', 'inputFingerprint', 'model', 'effort', 'kind'))
        and receipt.get('profile') == request.get('desktopAgentWorkflow')
        and receipt.get('actualEngine') == 'gemini-native'
        and receipt.get('templateSha256') == flow.inputs['template']['sha256']
        and receipt.get('expectedEpisodes') == flow.expected
        and receipt.get('targetEpisodes') == flow.expected
        and receipt.get('programValidationPassed') is True
        and receipt.get('resultSha256') == v.digest(result), '直前驱交付结果或请求绑定不一致')
    _need(result.get('kind') == flow.kind and result.get('title') == flow.title
        and result.get('episodes') == bodies
        and bodies == [{key: flow.bodies[ep][key] for key in ('episode', 'summary', 'synopsis', 'content')}
            for ep in flow.expected] and receipt.get('bodySetSha256') == v.digest(bodies),
        '最终正文集合与前驱产物不一致')
    records = receipt.get('bodyResults')
    _need(isinstance(records, list) and [row.get('episode') for row in records] == flow.expected,
        '最终正文回执集合不完整')
    completed = []
    for episode, delivered, saved_record in zip(flow.expected, bodies, records):
        path = flow.ctx.store.directory(prior) / 'work' / 'episodes' / f'{episode}.json'
        saved_body = json.loads(path.read_text(encoding='utf-8'))
        current = flow.bodies[episode]
        current_record = flow.body_records[episode]
        _need(saved_body == current and current.get('notes') == flow.notes.get(episode)
            and saved_record.get('bodySha256') == v.digest(delivered)
            and _plain(saved_record) == _plain(current_record),
            f'第{episode}集完整正文、备注或最终回执不一致')
        completed.append(_time(saved_record['completedAt']))
        completed.append(_time(current_record['completedAt']))
    return receipt, result, completed


def _recover(flow, bodies, prior, state):
    _need(state.get('quiescent') is True, '直前驱仍未静止')
    _need(flow.request.get('inputFingerprint') == v.digest(flow.inputs), '当前输入指纹无效')
    bound = flow._content_block_ancestor(prior)
    _need(bound is not None, '直前驱不属于相同任务和输入')
    receipt, result, completed = _delivery(flow, bodies, prior, state)
    record = receipt.get('core')
    _need(isinstance(record, dict) and re.fullmatch('gemini-core-[a-f0-9]{12}', str(record.get('session', '')))
        and record.get('bodySetSha256') == v.digest(bodies), '核心回执未绑定最终正文')
    summary = state.get('desktopAgentSessions', {}).get(record['session'])
    _need(isinstance(summary, dict) and flow.completed_session_valid(summary), '核心公开会话不完整')
    original, owner = _owner(flow, prior, state, summary, record)
    if original != prior:
        owner_receipt, owner_result, owner_completed = _delivery(flow, bodies, original, owner)
        _need(owner_result == result, '继承核心的最终交付与实际 owner 不一致')
        completed.extend(owner_completed)
    source = _source(flow, summary, record['session'], original)
    _need(max(completed) <= _time(record['startedAt']) <= _time(summary['startedAt'])
        <= _time(summary['completedAt']) <= _time(record['completedAt']) <= _time(receipt['completedAt']),
        '核心生成时间未在全部最终正文之后')
    core, unsupported = _final_core(flow, prior, state, summary, record, original, owner, source)
    aggregate = list(dict.fromkeys(core['notes'] + [f'第{ep}集：{note}'
        for ep in flow.expected for note in flow.bodies[ep]['notes']]))
    _need(result.get('events') == core['events'] and result.get('characters') == core['characters']
        and result.get('notes') == aggregate, '真实核心响应与交付核心或聚合备注不一致')
    if unsupported:
        flow.repairs.append({'type': 'core-reuse-unsupported', 'mode': 'native-cell-patch',
            'sourceRunId': prior, 'session': record['session']})
        return None
    projected_summary = deepcopy(summary)
    projected_record = deepcopy(record)
    projected_summary.update(reusedFromRunId=prior, originalRunId=original)
    projected_record.update(reusedFromRunId=prior, originalRunId=original)
    flow.active()
    with flow.lock:
        existing = flow.sessions.get(record['session'])
        _need(existing is None or existing == projected_summary, '当前核心会话名称已被不同请求占用')
        flow.sessions[record['session']] = projected_summary
    return deepcopy(core), projected_record


def _invalidate_after_name_assertion(flow, bodies, prior, state):
    # Validate the *old* completed delivery in an isolated view. A changed
    # body hash alone must never authorize bypassing its provenance checks.
    from desktop_name_assertion_runtime import core_preimage
    preimage = core_preimage(flow, bodies)
    _need(isinstance(preimage, dict) and preimage.get('sourceRunId') == prior,
        '正文改变缺少已认证姓名修正及直前驱绑定')
    before = preimage['bodies']
    delivered = [{key: before[ep][key] for key in ('episode', 'summary', 'synopsis', 'content')}
        for ep in flow.expected]
    current = [{key: flow.bodies[ep][key] for key in ('episode', 'summary', 'synopsis', 'content')}
        for ep in flow.expected]
    proof_changed = (preimage.get('proofProtocol') == 'desktop-attribution-local-repair-upgrade-v1'
        and any(_plain(preimage['bodyRecords'].get(ep, {})) != _plain(flow.body_records.get(ep, {}))
            for ep in flow.expected))
    _need(bodies == current and (delivered != bodies or proof_changed)
        and set(before) == set(flow.expected)
        and set(preimage['bodyRecords']) == set(flow.expected)
        and set(preimage['notes']) == set(flow.expected)
        and preimage.get('beforeBodySetSHA256') == v.digest(delivered)
        and preimage.get('afterBodySetSHA256') == v.digest(bodies)
        and re.fullmatch('[a-f0-9]{64}', str(preimage.get('proofSHA256', ''))),
        '姓名修正前后正文集合或证明摘要不一致')
    shadow = copy(flow)
    shadow.bodies = deepcopy(before)
    shadow.body_records = deepcopy(preimage['bodyRecords'])
    shadow.notes = deepcopy(preimage['notes'])
    shadow.sessions = deepcopy(flow.sessions)
    shadow.repairs = deepcopy(flow.repairs)
    _recover(shadow, delivered, prior, state)
    record = state['receipt']['core']
    flow.repairs.append({'type': 'core-invalidated-after-name-assertion',
        'sourceRunId': prior, 'session': record['session'],
        'beforeBodySetSHA256': preimage['beforeBodySetSHA256'],
        'afterBodySetSHA256': preimage['afterBodySetSHA256'],
        'proofSHA256': preimage['proofSHA256']})
    return None


def completed_core(flow, bodies):
    """Return a verified core, or None only when no reusable form is present."""
    prior = flow.inputs.get('resumeFromRunId')
    if not prior:
        return None
    try:
        _need(isinstance(prior, str) and re.fullmatch('[a-f0-9]{32}', prior), '直前驱身份无效')
        state = flow.ctx.store.get(prior)
        if state.get('status') != 'completed':
            return None
        upgrade = getattr(flow, 'attribution_local_repair_upgrade', None)
        if (isinstance(upgrade, dict) and upgrade.get('sourceRunId') == prior
                and upgrade.get('workingPlan', {}).get('status') == 'committed'):
            return _invalidate_after_name_assertion(flow, bodies, prior, state)
        if state.get('result', {}).get('episodes') != bodies:
            return _invalidate_after_name_assertion(flow, bodies, prior, state)
        return _recover(flow, bodies, prior, state)
    except RunnerError as error:
        if error.code == ERROR:
            raise
        raise RunnerError(ERROR, '已完成核心表复用校验失败，未重新请求模型', 422) from error
    except (OSError, KeyError, TypeError, ValueError, AttributeError) as error:
        raise RunnerError(ERROR, '已完成核心表复用材料损坏，未重新请求模型', 422) from error
