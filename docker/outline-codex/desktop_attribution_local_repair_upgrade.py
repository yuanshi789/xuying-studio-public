"""Derive 局部修正 from an immutable, authenticated v1 commit without resetting it."""
from contextlib import contextmanager
from copy import copy, deepcopy

import desktop_name_assertion_proof as proof
import validation as v

KEY = 'desktop-attribution-local-repair-upgrade-v1'
PLAN_BINDING = 'attributionLocalRepairUpgradeId'


def normalize(plan):
    result = deepcopy(plan)
    for key in ('beforeBodies', 'afterBodies', 'basis', 'receipts'):
        if key in result:
            result[key] = {int(ep): row for ep, row in result[key].items()}
    return result


@contextmanager
def legacy_authentication(flow):
    previous = getattr(flow, '_authenticating_legacy_attribution_commit', False)
    flow._authenticating_legacy_attribution_commit = True
    try:
        yield
    finally:
        flow._authenticating_legacy_attribution_commit = previous


def historical_commit(flow, plan):
    from desktop_name_assertion_commit import validate_commit
    with legacy_authentication(flow):
        return validate_commit(flow, plan)


def targets(flow, plan):
    from desktop_name_assertion_runtime import _pending_groups
    from desktop_semantic_recovery_runtime import proposal
    extension = plan.get('adaptiveNameEvidence', {})
    result = []
    if not extension.get('attributionVerification'):
        return result
    for group in _pending_groups(plan):
        target = str(group['targetEpisode'])
        if target not in extension.get('attributionVerification', {}):
            continue
        value = proposal(flow, plan, extension, group)
        if value is not None and value[1].get('edits') and not value[2]['unresolvedOccurrenceIds']:
            result.append(group)
    return result


def _identity(branch):
    return {key: deepcopy(branch[key]) for key in (
        'protocol', 'legacyRunId', 'legacyPlanSha256', 'sourceRunId',
        'sourceResultSha256', 'sourceReceiptSha256', 'beforeBodySetSha256', 'targetEpisodes')}


def _source_preimage(flow, branch):
    from desktop_name_assertion_runtime import body_set
    from desktop_core_recovery import _recover
    state = flow._content_block_ancestor(branch['sourceRunId'])
    if (not isinstance(state, dict) or state.get('status') != 'completed'
            or state.get('quiescent') is not True
            or v.digest(state.get('result')) != branch['sourceResultSha256']
            or v.digest(state.get('receipt')) != branch['sourceReceiptSha256']):
        raise proof.invalid('局部修正升级的旧完整交付及原回执改变')
    before = normalize({'beforeBodies': branch['beforeBodies']})['beforeBodies']
    if (body_set(before) != state['result']['episodes']
            or v.digest(body_set(before)) != branch['beforeBodySetSha256']):
        raise proof.invalid('局部修正升级前像不等于已认证旧完整交付')
    records = {row['episode']: deepcopy(row) for row in state['receipt']['bodyResults']}
    if set(records) != set(before):
        raise proof.invalid('局部修正升级前像正文回执不完整')
    shadow = copy(flow)
    shadow.bodies = deepcopy(before)
    shadow.body_records = records
    shadow.notes = {ep: deepcopy(body['notes']) for ep, body in before.items()}
    shadow.sessions = deepcopy(flow.sessions)
    shadow.repairs = deepcopy(flow.repairs)
    # Authenticate the entire prior core/delivery; no hash-only preimage.
    with legacy_authentication(shadow):
        _recover(shadow, body_set(before), branch['sourceRunId'], state)
    return before, records


def _frozen_parent(branch, working):
    original = normalize(branch['legacyPlan'])
    candidate = normalize(working)
    candidate.pop(PLAN_BINDING, None)
    candidate.get('adaptiveNameEvidence', {}).pop('attributionLocalRepair', None)
    for key in ('status', 'afterBodies', 'afterBodySetSha256', 'receipts', 'changedEpisodes'):
        if key in original:
            candidate[key] = deepcopy(original[key])
        else:
            candidate.pop(key, None)
    if proof.plain(candidate) != proof.plain(original):
        raise proof.invalid('局部修正升级改变了历史v1的已完成正文、请求或预算')


def validate(flow, branch):
    if (branch.get('protocol') != KEY or branch.get('id') != v.digest(_identity(branch))
            or branch.get('legacyPlanSha256') != v.digest(proof.plain(branch.get('legacyPlan')))):
        raise proof.invalid('局部修正升级独立检查点身份或原commit摘要无效')
    original = flow.ctx.store.load_checkpoint(branch['legacyRunId'], 'desktop-name-assertion-v1')
    if v.digest(proof.plain(original)) != branch['legacyPlanSha256']:
        raise proof.invalid('局部修正升级原始committed检查点已被改变或删除')
    historical_commit(flow, normalize(branch['legacyPlan']))
    expected = [row['targetEpisode'] for row in targets(flow, normalize(branch['legacyPlan']))]
    if branch['targetEpisodes'] != expected or not expected:
        raise proof.invalid('局部修正升级范围必须等于历史v1实际改写目标')
    working = normalize(branch['workingPlan'])
    if working.get(PLAN_BINDING) != branch['id'] or working.get('status') not in ('sources-checked', 'committed'):
        raise proof.invalid('局部修正升级工作分支未绑定旧commit')
    _frozen_parent(branch, working)
    if set(working.get('adaptiveNameEvidence', {}).get('attributionLocalRepair', {})) - set(map(str, expected)):
        raise proof.invalid('局部修正升级不能增加已通过且无剧情改写的目标')
    before, _records = _source_preimage(flow, branch)
    if before != normalize(branch['legacyPlan'])['afterBodies']:
        raise proof.invalid('局部修正升级旧完整交付与原姓名commit不一致')
    return working


def load(flow, history):
    rows = [(run_id, value) for run_id, _ in history
        if (value := flow.ctx.store.load_checkpoint(run_id, KEY))]
    if not rows:
        return None
    branch = deepcopy(rows[0][1])
    for _run, old in rows[1:]:
        if _identity(old) != _identity(branch) or old.get('id') != branch.get('id'):
            raise proof.invalid('局部修正历史升级分支身份发生变化')
        if old.get('workingPlan', {}).get('status') == 'committed' and proof.plain(old) != proof.plain(branch):
            raise proof.invalid('局部修正已完成升级分支不能被覆盖或重复升级')
    working = validate(flow, branch)
    allowed = (normalize({'beforeBodies': branch['beforeBodies']})['beforeBodies'], working.get('afterBodies'))
    if flow.bodies not in allowed:
        raise proof.invalid('局部修正升级不能应用于不同正文')
    flow.attribution_local_repair_upgrade = branch
    return working


def prepare(flow, plan, history):
    selected = targets(flow, plan)
    if plan.get('status') != 'committed' or not selected:
        return plan
    original, _outcomes = historical_commit(flow, plan)
    matches = [(run_id, saved) for run_id, _ in history
        if (saved := flow.ctx.store.load_checkpoint(run_id, 'desktop-name-assertion-v1'))
        and proof.plain(saved) == proof.plain(original)]
    if not matches:
        raise proof.invalid('局部修正升级缺少原始committed检查点')
    prior = flow.inputs.get('resumeFromRunId')
    state = flow._content_block_ancestor(prior) if prior else None
    if not state or state.get('status') != 'completed' or state.get('quiescent') is not True:
        raise proof.invalid('committed v1升级须绑定直前驱已完成完整交付')
    from desktop_name_assertion_runtime import body_set
    identity = {'protocol': KEY, 'legacyRunId': matches[0][0], 'legacyPlanSha256': v.digest(proof.plain(original)),
        'sourceRunId': prior, 'sourceResultSha256': v.digest(state.get('result')),
        'sourceReceiptSha256': v.digest(state.get('receipt')),
        'beforeBodySetSha256': v.digest(body_set(original['afterBodies'])),
        'targetEpisodes': [row['targetEpisode'] for row in selected]}
    branch = {**identity, 'id': v.digest(identity), 'legacyPlan': deepcopy(original),
        'beforeBodies': deepcopy(original['afterBodies'])}
    working = deepcopy(original)
    for key in ('afterBodies', 'afterBodySetSha256', 'receipts', 'changedEpisodes'):
        working.pop(key, None)
    working.update(status='sources-checked', **{PLAN_BINDING: branch['id']})
    branch['workingPlan'] = working
    validate(flow, branch)
    flow.attribution_local_repair_upgrade = branch
    flow.ctx.checkpoint(KEY, branch)
    return working


def save_working(flow, plan):
    binding = plan.get(PLAN_BINDING)
    if binding is None:
        return False
    branch = getattr(flow, 'attribution_local_repair_upgrade', None)
    if not isinstance(branch, dict) or binding != branch.get('id'):
        raise proof.invalid('局部修正升级工作分支没有有效持久父检查点')
    _frozen_parent(branch, plan)
    branch['workingPlan'] = deepcopy(plan)
    flow.ctx.checkpoint(KEY, deepcopy(branch))
    return True


def ensure(flow, plan):
    from desktop_attribution_local_repair_runtime import recover
    extension = plan.get('adaptiveNameEvidence', {})
    for group in targets(flow, plan):
        recover(flow, plan, extension, group)


def core_preimage(flow, bodies):
    from desktop_name_assertion_runtime import body_set
    from desktop_name_assertion_commit import validate_commit
    branch = getattr(flow, 'attribution_local_repair_upgrade', None)
    if branch is None:
        return None
    plan = validate(flow, branch)
    plan, _outcomes = validate_commit(flow, plan)
    if flow.bodies != plan['afterBodies'] or bodies != body_set(plan['afterBodies']):
        raise proof.invalid('局部修正核心重建正文不等于新核验产物')
    prior = flow.inputs.get('resumeFromRunId')
    if prior != branch['sourceRunId']:
        # A later run may already have the new completed delivery. Normal
        # core reuse handles that case; it cannot invalidate an unrelated core.
        state = flow._content_block_ancestor(prior) if prior else None
        if state and state.get('result', {}).get('episodes') == bodies:
            return None
        raise proof.invalid('局部修正核心失效必须绑定真实旧完整交付前驱')
    before, records = _source_preimage(flow, branch)
    return {'proofProtocol': KEY, 'bodies': before, 'bodyRecords': records,
        'notes': {ep: deepcopy(body['notes']) for ep, body in before.items()},
        'proofSHA256': v.digest(branch), 'beforeBodySetSHA256': branch['beforeBodySetSha256'],
        'afterBodySetSHA256': plan['afterBodySetSha256'], 'sourceRunId': prior}
