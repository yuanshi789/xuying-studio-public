"""A bounded upgrade for an authenticated legacy witness-image collision.

Keeps all original calls and successful proofs. Only new pixels for the still
unresolved groups can use the two persisted upgrade slots; no name is elected
by this compatibility layer and no source or completed body is overwritten.
"""
from copy import deepcopy
import hashlib
import json
import re

import desktop_identity_conflicts as identity
import desktop_identity_reservation as reservation
from desktop_identity_correction_runtime import _history, _frames_valid, _wire
from desktop_agent_workflow import validate_body
from run_store import RunnerError
import validation as v

PROTOCOL = 'identity-witness-collision-recovery-v1'
KEY = 'desktop-identity-witness-collision'
SCOPE = 'identity-witness-recovery'
MARKER = 'identityWitnessRecovery'
MAX_REQUESTS = 2


def _invalid(message):
    return RunnerError('DESKTOP_IDENTITY_COLLISION_INVALID', message, 422)


def _load(flow, key, history):
    saved, origin = flow.desktop_checkpoint(key)
    if saved:
        return deepcopy(saved), origin or flow.ctx.run_id
    for run_id, _run in history[1:]:
        saved = flow.ctx.store.load_checkpoint(run_id, key)
        if saved:
            return deepcopy(saved), run_id
    return None, None


def _shape(group):
    return {'id': group['id'], 'variants': group['variants'], 'sourcePersons': group['sourcePersons'],
        'occurrences': [{key: row.get(key) for key in ('episode','field','variant','start','end','before')}
            for row in group['occurrences']]}


def _preserved_groups(groups, old_groups):
    current = {g['id']: g for g in groups}
    previous = {g['id']: g for g in old_groups}
    if len(current) != len(groups) or len(previous) != len(old_groups) or set(current) - set(previous):
        raise _invalid('碰撞恢复不能添加或重组人物组')
    for ident, group in current.items():
        if _shape(group) != _shape(previous[ident]):
            raise _invalid('碰撞恢复的人物候选或原文位置变化')
    removed = [g for g in old_groups if g['id'] not in current]
    if any(not g['sourcePersons'] or any(not identity.DESCRIPTIVE_REFERENCE.fullmatch(row['person'].get('name',''))
            for row in g['sourcePersons']) for g in removed):
        raise _invalid('碰撞恢复只允许排除通用衣着描述假姓名')
    return [g['id'] for g in removed]


def _original_proofs(flow, original, groups):
    current = {g['id']: g for g in groups}
    accepted, proofs, seen = [], [], set()
    for proof in original['proofs']:
        group_id = proof['group']['id']
        if (group_id in seen or group_id not in current or not flow.identity_proof_valid(proof)
                or _shape(proof['group']) != _shape(current[group_id])):
            raise _invalid('碰撞恢复缺少不变的原成功人物凭证')
        result = identity.validate_scoped_group(proof['decision'], proof['group'], flow.bodies, proof['frames'])
        if result['unresolvedGroupIds']:
            raise _invalid('原未解决组不能作为成功凭证保留')
        accepted.append(result); proofs.append(deepcopy(proof)); seen.add(group_id)
        flow.sessions[proof['session']] = deepcopy(proof['sessionSummary'])
        if proof['sessionSummary'].get('executionId') != flow.ctx.execution_id:
            flow.sessions[proof['session']]['originalRunId'] = proof['runId']
    return accepted, proofs


def _observed(history):
    return {(run_id, name) for run_id, run in history for name in run.get('sessions', {})
        if re.fullmatch('gemini-' + SCOPE + '-[a-f0-9]{12}', name)}


def _stable_frames(frames):
    rows, seen = [], set()
    for frame in frames:
        row = deepcopy(frame)
        row['frameId'] = 'identity-pixel-' + v.digest({key: row[key]
            for key in ('episode','timeSeconds','videoSha256','sha256')})[:32]
        if row['frameId'] not in seen:
            rows.append(row); seen.add(row['frameId'])
    return rows


def _evidence(flow, pending, previous, index):
    # Only the new request projection uses current-run paths. Frozen old proof
    # metadata and bytes remain untouched, including the old attachment order.
    local = []
    for frame in previous:
        current = flow.preloaded_frame(frame['episode'], frame['timeSeconds'])
        if any(current.get(key) != frame.get(key) for key in ('episode','timeSeconds','videoSha256','sha256')):
            raise _invalid('历史附图与当前原片字节不一致')
        local.append({**deepcopy(frame), **current})
    previous = local
    witnesses = flow.identity_witness_candidates(pending)
    navigation = flow.scoped_identity_frame_groups(identity.scoped_groups(witnesses, flow.sources, previous))
    fresh, coverage = flow.identity_evidence_frames(navigation,
        offsets=(0., -.5, 1., -1., 1.5) if index == 0 else (0., .5, 1., -.5, -1., 1.5, 2.),
        existing=previous)
    if not fresh:
        raise RunnerError('DESKTOP_IDENTITY_UNRESOLVED', '未决人物没有尚未发送的来源定位图片，已停止重复请求', 422)
    all_frames = previous + fresh
    scoped = identity.scoped_groups(witnesses, flow.sources, all_frames)
    attached = flow.identity_attached_frames(scoped, all_frames, preferred=fresh)
    scoped = identity.scoped_groups(witnesses, flow.sources, attached)
    _frames_valid(flow, attached)
    fresh_sha = {r['sha256'] for r in fresh} - {r['sha256'] for r in previous}
    if not fresh_sha.intersection(r['sha256'] for r in attached):
        raise _invalid('人物恢复未实际附带新像素，禁止消耗新请求')
    return scoped, attached, coverage


def _prompt(flow, groups, frames, coverage, errors):
    episodes = {row['episode'] for group in groups for row in group['occurrences']}
    material = {'suspectedConflicts': groups, 'originalFrames': frames, 'frameCoverage': coverage,
        'originalBodySha256': {str(ep): v.digest(flow.bodies[ep]) for ep in sorted(episodes)},
        'retryFeedback': errors[-len(groups):], 'witnessStage': PROTOCOL}
    return (f'剧名：{flow.title}。只核对以下尚未解决的人物姓名组；已完成组不在本次范围内。'
        'occurrences的before是该原文位置的上下文，start/end及occurrenceId绑定原始正文，不重新输出全文。'
        '原读、候选名与before都可能有错，不能照抄作为核准；请直接辨认附带原视频字卡/字幕的字形。'
        '只引用本组allowedFrameIds，evidence逐字抄出可见姓名或字幕并说明依据，不能跨组或猜字。'
        'same_person只可选candidateSourcePersons中有原图姓名证据的canonicalName，程序只改本组原始姓名span。'
        'contextual_people用于不同位置指代不同人物，必须逐项覆盖summary/synopsis/content正文的全部occurrenceId，逐位置选择来源候选并给原图evidence；'
        'notes位置仅是历史备注上下文，不得放入返回的occurrences，也不得修改。'
        '除same_person外组级canonicalName为""，除contextual_people外occurrences为空数组。'
        'accepted_aliases或distinct_people不修改正文，但必须返回nameClaims逐项覆盖每个variants，'
        '每项quote都须在允许原图中逐字包含对应变体。证据不足返回unresolved。'
        '不能改写剧情、标点、顺序或notes，不输出before/after自由修订。decisions恰好覆盖本次组，按schema只返回JSON。'
        '\n<identity_material>\n' + json.dumps(material, ensure_ascii=False, separators=(',', ':'))
        + '\n</identity_material>')


def _attempt_valid(flow, attempt, binding):
    if attempt.get('status') != 'completed':
        raise _invalid('人物恢复上次请求状态未知或失败，禁止重发或恢复预算')
    _frames_valid(flow, attempt['frames'])
    schema = identity.scoped_decision_schema(attempt['groups'])
    if attempt.get('schemaSha256') != v.digest(schema):
        raise _invalid('人物恢复请求结构绑定变化')
    if not reservation.validate_recovery(flow, attempt, SCOPE, marker=MARKER, binding=binding,
            frames=attempt['frames']):
        raise _invalid('人物恢复完成请求缺少实际传输对账凭证')
    run = flow._content_block_ancestor(attempt['runId'])
    source = run['sessions'][attempt['session']]
    material = json.loads(attempt['requestPrompt'].split('\n<identity_material>\n', 1)[1].split('\n</identity_material>',1)[0])
    if (material.get('suspectedConflicts') != attempt['groups']
            or material.get('originalFrames') != attempt['frames']
            or any(material.get('originalBodySha256',{}).get(str(row['episode'])) != v.digest(flow.bodies[row['episode']])
                for group in attempt['groups'] for row in group['occurrences'])):
        raise _invalid('人物恢复真实请求的人物、原图或原文绑定变化')
    flow.sessions[attempt['session']] = deepcopy(attempt['sessionSummary'])
    if attempt['runId'] != flow.ctx.run_id:
        flow.sessions[attempt['session']]['originalRunId'] = attempt['runId']
    return source['result']


def _apply_result(flow, raw, attempt, pending, accepted, proofs):
    groups = attempt['groups']
    if {g['id'] for g in groups} != {g['id'] for g in pending}:
        raise _invalid('人物恢复请求遗漏待核组或重复已冻结组')
    for group in groups:
        original = next(g for g in pending if g['id'] == group['id'])
        if _shape(group) != _shape(original):
            raise _invalid('人物恢复请求篡改原始姓名span或候选')
    errors = []
    try:
        v.conform(raw, identity.scoped_decision_schema(groups))
        returned = {r['groupId']:r for r in raw['decisions']}
        if len(returned) != len(raw['decisions']) or set(returned) != {g['id'] for g in groups}:
            raise v.InvalidOutput('人物恢复响应未恰好覆盖未决组')
    except (KeyError, ValueError) as exc:
        return pending, [{'type':'identity-validation','session':attempt['session'],'error':str(exc)[:1000]}]
    remaining=[]
    for group in groups:
        try:
            decision = returned[group['id']]
            result = identity.validate_scoped_group(decision, group, flow.bodies, attempt['frames'])
            if result['unresolvedGroupIds']:
                raise v.InvalidOutput('人物证据仍不足：'+group['id'])
            merged = identity.merge_scoped_resolutions(flow.bodies, accepted+[result])
            for ep in merged['changedEpisodes']:
                validate_body(merged['bodies'][ep], ep, flow.tolerance)
            proof = {'group':deepcopy(group),'decision':deepcopy(decision),'frames':deepcopy(attempt['frames']),
                'session':attempt['session'],'sessionSummary':deepcopy(attempt['sessionSummary']),
                'runId':attempt['runId'],'callResultSha256':v.digest(raw),'requestPrompt':attempt['requestPrompt']}
            if not flow.identity_proof_valid(proof):
                raise _invalid('人物恢复新裁决缺少真实请求来源凭证')
        except (KeyError, ValueError) as exc:
            remaining.append(group)
            errors.append({'type':'identity-validation','session':attempt['session'],'groupId':group['id'],
                'error':str(exc)[:1000]})
        else:
            accepted.append(result); proofs.append(proof)
    return remaining, errors


def recover_collision(flow, groups, saved, origin):
    """Return True after a strict commit, False when no legacy collision applies."""
    if (flow.kind != 'original' or flow.request.get('actualEngine') != 'gemini-native'
            or not flow.request.get('originalNativeAllGemini')):
        return False
    # Account for paid recovery work before any cheap eligibility return. A
    # changed or missing legacy checkpoint may never fall through to the old
    # discovery-reset branch once a recovery slot or request exists.
    if not hasattr(flow, '_content_block_run') or not hasattr(flow.ctx, 'store'):
        return False
    history = _history(flow)
    prior_ledger, _ = _load(flow, KEY, history)
    observed = _observed(history)
    if prior_ledger:
        if saved is not None and saved != prior_ledger.get('legacyPending'):
            raise _invalid('已有图片恢复账本，但原人物检查点变化，禁止重置预算')
        saved = deepcopy(prior_ledger.get('legacyPending'))
        origin = prior_ledger.get('legacyOriginRunId')
    elif observed:
        raise _invalid('人物恢复请求已存在但账本缺失，禁止重发')
    # Cheap predicate leaves ordinary initial work and other workflows intact.
    if saved is None or not (saved.get('protocol') == 'identity_scoped_v2'
            and saved.get('requestsUsed') == 2 and saved.get('witnessDone') is True
            and isinstance(saved.get('sessions'),list) and len(saved['sessions']) == 3):
        if prior_ledger:
            raise _invalid('已有图片恢复账本的旧请求结构无效')
        return False
    from desktop_identity_collision_auth import authenticate_collision
    certificate = authenticate_collision(flow, saved, origin or flow.ctx.run_id)
    if certificate is None:
        if prior_ledger:
            raise _invalid('已有图片恢复账本的旧碰撞无法重新认证')
        return False
    if saved.get('terminalFailure'):
        raise _invalid('前次安全或预算终止不能通过图片恢复重新发送')
    removed = _preserved_groups(groups, certificate['oldGroups'])
    accepted, proofs = _original_proofs(flow, saved, groups)
    seen={p['group']['id'] for p in proofs}
    pending=[g for g in groups if g['id'] not in seen]
    if not pending:
        raise _invalid('图片碰撞恢复没有待核人物组')
    initial_pending=deepcopy(pending)
    binding={'protocol':PROTOCOL,'contentKey':flow.content_key,'bodySetSha256':v.digest(flow.bodies),
        'sourcesSha256':v.digest(flow.sources),'groupsSha256':v.digest(groups),
        'legacyPendingSha256':v.digest(saved),'certificateSha256':v.digest(certificate),
        'originalProofsSha256':v.digest(saved['proofs']),'removedDescriptionGroupIds':removed,
        'legacySessionCount':len(certificate['priorSessions']),'maxNewRequests':MAX_REQUESTS}
    ledger=prior_ledger
    if ledger:
        if (any(ledger.get(k)!=value for k,value in binding.items()) or ledger.get('status')!='pending'
                or ledger.get('legacyPending') != saved or ledger.get('legacyOriginRunId') != certificate['originRunId']
                or type(ledger.get('requestsUsed')) is not int or not 0<=ledger['requestsUsed']<=MAX_REQUESTS
                or not isinstance(ledger.get('attempts'),list) or len(ledger['attempts'])!=ledger['requestsUsed']):
            raise _invalid('人物恢复账本的来源或累计预算发生变化')
        recorded={(a.get('runId'),a.get('session')) for a in ledger['attempts']}
        # A pre-I/O reservation may have no session yet; any other actual call
        # must be represented, including a completed-but-not-tagged request.
        if observed-recorded:
            raise _invalid('发现未记入账本的真实人物恢复请求，禁止刷新预算')
        if ledger.get('terminalFailure'):
            raise _invalid('人物恢复前次请求已终止，禁止自动刷新预算')
    else:
        if observed:
            raise _invalid('人物恢复请求已存在但账本缺失，禁止重发')
        ledger={**binding,'status':'pending','requestsUsed':0,'attempts':[],'errors':[],
            'legacyPending':deepcopy(saved),'legacyOriginRunId':certificate['originRunId']}
    previous=_stable_frames(certificate['allSentFrames'])
    errors=deepcopy(saved['errors'])
    sessions=list(saved['sessions'])
    last_raw,last_session=None,None
    for index,attempt in enumerate(ledger['attempts']):
        if attempt.get('number')!=index+1:
            raise _invalid('人物恢复请求序号不连续')
        if attempt.get('status')=='reserved':
            attempt=reservation.recover_completed(flow,attempt,SCOPE,marker=MARKER,binding=binding,frames=attempt['frames'])
            ledger['attempts'][index]=attempt
            flow.active();flow.ctx.checkpoint(KEY,ledger)
        raw=_attempt_valid(flow,attempt,binding)
        pending,round_errors=_apply_result(flow,raw,attempt,pending,accepted,proofs)
        errors.extend(round_errors);sessions.append(attempt['session'])
        previous=_stable_frames(previous+attempt['frames'])
        last_raw,last_session=raw,attempt['session']
    while pending and ledger['requestsUsed']<MAX_REQUESTS:
        flow.active()
        scoped,frames,coverage=_evidence(flow,pending,previous,ledger['requestsUsed'])
        prompt=_prompt(flow,scoped,frames,coverage,errors)
        schema=identity.scoped_decision_schema(scoped)
        attempt={'number':ledger['requestsUsed']+1,'status':'reserved','runId':flow.ctx.run_id,
            'session':reservation.session_name(SCOPE),'requestPrompt':_wire(prompt,schema,None,frames),
            'schemaSha256':v.digest(schema),'frames':deepcopy(frames),'groups':deepcopy(scoped)}
        ledger['requestsUsed']+=1;ledger['attempts'].append(attempt)
        flow.active();flow.ctx.checkpoint(KEY,ledger)
        flow.publish(f'正在补充未决人物原图（{attempt["number"]}/{MAX_REQUESTS}），已核准人物保持不变',stage='build-core')
        try:
            raw,session=flow._ask_native(SCOPE,prompt,schema,images=[r['path'] for r in frames],request_session=attempt['session'])
        except RunnerError as exc:
            # Preserve the slot even for a failed/unknown request. Never turn a
            # provider refusal or uncertain network completion into a retry.
            ledger['terminalFailure']=exc.code
            ledger['errors'].append({'attempt':attempt['number'],'code':exc.code})
            flow.ctx.checkpoint(KEY,ledger)
            raise
        flow.ctx.save_session(session,{MARKER:deepcopy(binding)})
        attempt=reservation.recover_completed(flow,attempt,SCOPE,marker=MARKER,binding=binding,frames=frames)
        ledger['attempts'][-1]=attempt
        flow.ctx.checkpoint(KEY,ledger)  # Actual completion before semantic work.
        checked_raw=_attempt_valid(flow,attempt,binding)
        if checked_raw!=raw:
            raise _invalid('人物恢复实际原始响应发生变化')
        pending,round_errors=_apply_result(flow,raw,attempt,pending,accepted,proofs)
        errors.extend(round_errors);ledger['errors'].extend(round_errors)
        sessions.append(session);last_raw,last_session=raw,session
        previous=_stable_frames(previous+frames)
        flow.ctx.checkpoint(KEY,ledger)
    if pending:
        from desktop_identity_video_runtime import resolve_remaining
        if resolve_remaining(flow, pending, accepted, proofs, errors, sessions,
                {'collisionCertificate': certificate, 'initialPendingGroups': initial_pending}):
            return True
        flow.repairs.extend(errors)
        raise RunnerError('DESKTOP_IDENTITY_UNRESOLVED','未决人物新原图核证仍不足，已保留旧3次及新增'+str(ledger['requestsUsed'])+'次真实请求，禁止无限重试',422)
    record={'type':'identity-witness-collision-recovery','protocol':PROTOCOL,
        'certificateSha256':v.digest(certificate),'legacyRequests':len(certificate['priorSessions']),
        'newRequests':ledger['requestsUsed'],'preservedProofCount':len(saved['proofs']),
        'recoveredGroupIds':[g['id'] for g in initial_pending],'removedDescriptionGroupIds':removed}
    errors.append(record)
    material={'collisionCertificate':certificate,'initialPendingGroups':initial_pending}
    flow.commit_identity_resolutions(material,accepted,proofs,errors,sessions,last_raw,last_session)
    return True
