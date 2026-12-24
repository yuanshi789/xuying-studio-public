"""One durable clock-protocol recovery window after proven legacy time failure.

Old calls and candidates remain immutable. A new run cannot refresh either the
two-call clock allowance or the recorded historical model time.
"""
from copy import deepcopy
import math
import re
import uuid

import validation as v
from native_video_evidence import provider_matches_bound_session
from run_store import RunnerError, RunCancelled
from native_gemini_video_transport import PROFILE as VIDEO_PROFILE, PROVIDER

PROFILE = 'desktop-source-clock-recovery-v1'
MAX_CALLS = 2


def _invalid(message):
    return RunnerError('DESKTOP_SOURCE_CLOCK_RECOVERY_INVALID', message, 422)


def _terminal(message):
    return RunnerError('DESKTOP_SOURCE_CLOCK_RECOVERY_EXHAUSTED', message, 422)


def _chain(flow):
    rows, run_id, request, seen = [], flow.ctx.run_id, flow.request, set()
    for _ in range(128):
        if run_id in seen:
            raise _invalid('来源时钟恢复前驱循环，未重置预算')
        seen.add(run_id)
        state = flow._content_block_run(run_id)
        if not isinstance(state, dict):
            raise _invalid('来源时钟恢复不属于同任务、素材或模型')
        rows.append((run_id, request, state))
        previous = request.get('input', {}).get('resumeFromRunId')
        if not previous:
            return rows
        if not isinstance(previous, str) or not re.fullmatch('[a-f0-9]{32}', previous):
            raise _invalid('来源时钟恢复前驱编号无效')
        prior_request = flow.ctx.store.request(previous)
        if request['input'].get('previousInputFingerprint') != prior_request.get('inputFingerprint'):
            raise _invalid('来源时钟恢复前驱输入不一致')
        run_id, request = previous, prior_request
    raise _invalid('来源时钟恢复前驱链过长')


def _checkpoint(flow, run_id, key):
    return (flow.ctx.load_checkpoint(key) if run_id == flow.ctx.run_id
        else flow.ctx.store.load_checkpoint(run_id, key))


def _persist(flow, key, ledger):
    flow.active()
    ledger['totals'] = {'historicalHttpRequests': ledger['history']['httpRequests'],
        'newRequestsReserved': ledger['requestsUsed'],
        'newHttpRequests': sum(row.get('httpRequests', 0) for row in ledger['requests']),
        'unknownRequestCount': sum(row.get('status') == 'reserved' for row in ledger['requests']),
        'historicalDurationSeconds': ledger['history']['durationSeconds'],
        'newDurationSeconds': round(sum(row.get('durationSeconds') or 0 for row in ledger['requests']), 3)}
    ledger.pop('sha256', None)
    ledger['sha256'] = v.digest(ledger)
    flow.ctx.checkpoint(key, ledger)


def _call(flow, run_id, name, video, *, successful=False):
    run = flow._content_block_ancestor(run_id)
    call = run.get('sessions', {}).get(name, {}) if isinstance(run, dict) else {}
    receipt = call.get('nativeVideoReceipt', {})
    expected_status = 'completed' if successful else 'failed'
    duration = call.get('durationSeconds')
    if (call.get('status') != expected_status or call.get('quiescent') is not True
            or call.get('transport') != 'gemini-native-video' or call.get('profile') != VIDEO_PROFILE
            or call.get('executionId') != run.get('executionId')
            or call.get('httpRequests') != 1 or call.get('httpRequestBodySent') is not True
            or call.get('inputVideos') != 1 or call.get('inputImages') != 0
            or call.get('localFramesExtracted') != 0
            or type(duration) not in (int, float) or not math.isfinite(duration) or duration < 0
            or receipt.get('status') != expected_status or not provider_matches_bound_session(flow, run_id, name, receipt, run=run)
            or receipt.get('model') != flow.request.get('nativeSourceModel')
            or receipt.get('effort') != 'provider_default' or receipt.get('videoIncluded') is not True
            or receipt.get('callId') != call.get('attemptId')
            or receipt.get('finishReason') != 'STOP' or receipt.get('candidateCount') != 1
            or any(receipt.get(left) != video[right] for left, right in
                (('episode', 'episode'), ('videoSHA256', 'sha256'), ('videoBytes', 'sizeBytes'),
                 ('durationSeconds', 'durationSeconds')))
            or any(not re.fullmatch('[a-f0-9]{64}', str(receipt.get(field, '')))
                for field in ('requestSHA256', 'responseSHA256', 'resultSHA256'))
            or call.get('requestHash') != v.digest({'profile': VIDEO_PROFILE,
                'executionId': call.get('executionId'), 'requestSHA256': receipt.get('requestSHA256')})):
        raise _invalid('来源时钟恢复缺少一致的已结束完整原视频请求')
    return call


def _time_rejection(flow, run_id, key, video, session=None):
    from desktop_agent_workflow import validate_observation, DesktopSourceValidationError
    item = _checkpoint(flow, run_id, key)
    if (not isinstance(item, dict) or item.get('profile') != 'desktop-rejected-observation-v1'
            or item.get('runId') != run_id or item.get('jobId') != flow.request['jobId']
            or item.get('episode') != video['episode'] or item.get('videoSha256') != video['sha256']
            or item.get('durationSeconds') != video['durationSeconds']
            or item.get('candidateSha256') != v.digest(item.get('observation'))
            or (session is not None and item.get('session') != session)):
        raise _invalid('来源时间拒绝候选与原视频或实际请求不一致')
    call = _call(flow, run_id, item['session'], video)
    before_failure = deepcopy(call['nativeVideoReceipt'])
    # Native transport adds a null provider-block diagnostic only after the
    # business validator rejects. All request/result/schema bindings must stay
    # byte-for-byte identical to the validator's completed receipt.
    if before_failure.get('blockReason') is not None:
        raise _invalid('来源时间候选包含供应方拦截，禁止时钟恢复')
    before_failure.pop('blockReason', None)
    before_failure['status'] = 'completed'
    if (call.get('errorCode') != 'DESKTOP_SOURCE_VALIDATION'
            or call['nativeVideoReceipt'].get('resultSHA256') != item['candidateSha256']
            or before_failure != item.get('nativeVideoReceipt')):
        raise _invalid('来源时间拒绝候选缺少原始回执')
    try:
        validate_observation(item['observation'], video)
    except DesktopSourceValidationError as error:
        if (error.issues != item.get('validationIssues') or not error.issues
                or any(row.get('code') not in {'time_out_of_range', 'time_reversed'} for row in error.issues)):
            raise _invalid('来源失败不只是时间范围或顺序错误，禁止时钟恢复') from None
    else:
        raise _invalid('来源候选没有可证实的时间错误')
    return item, call


def _historical(flow, episode, source_key, chain):
    """Return immutable legacy evidence, never reinterpret old numeric times."""
    video = flow.videos[episode]
    time_key = 'desktop-source-time-' + v.digest({'sourceKey': source_key, 'contentKey': flow.content_key})
    trigger = None
    for run_id, request, state in chain:
        saved = _checkpoint(flow, run_id, time_key)
        if not saved:
            continue
        if saved.get('phase') != 'failed':
            return None
        final_name = saved.get('rebuildSession') if saved.get('rebuildUsed') else saved.get('session')
        final_state = state.get('sessions', {}).get(final_name, {})
        if (final_state.get('errorCode') != 'DESKTOP_SOURCE_VALIDATION'
                or 'nativeOutputSchemaProjection' in final_state.get('nativeVideoReceipt', {})):
            return None  # Preserve the existing terminal gate for nonlegacy failures.
        expected = {'profile': 'desktop-source-time-recovery-v1', 'runId': run_id,
            'jobId': flow.request['jobId'], 'inputFingerprint': request.get('inputFingerprint'),
            'runtimeFingerprint': state.get('runtimeFingerprint'), 'contentKey': flow.content_key,
            'sourceKey': source_key, 'episode': episode, 'videoSha256': video['sha256']}
        if (any(saved.get(k) != value for k, value in expected.items())
                or saved.get('sha256') != v.digest({k: value for k, value in saved.items() if k != 'sha256'})
                or saved.get('candidateSha256') != v.digest(saved.get('candidate'))
                or type(saved.get('correctionsUsed')) is not int or not 1 <= saved['correctionsUsed'] <= 2):
            raise _invalid('旧时间恢复记录输入或计数不一致')
        rejected, _ = _time_rejection(flow, run_id, saved['rejectedCheckpoint'], video)
        if rejected['observation'] != saved['candidate']:
            raise _invalid('旧时间恢复候选已变化')
        final = _call(flow, run_id, final_name, video)
        if (final.get('errorCode') != 'DESKTOP_SOURCE_VALIDATION'
                or 'nativeOutputSchemaProjection' in final['nativeVideoReceipt']):
            return None  # Never revive safety/provider/schema/scope-only or already-clock failures.
        final_key = 'desktop-source-rejection-' + v.digest({'runId': run_id,
            'executionId': final['executionId'], 'session': final_name,
            'videoSha256': video['sha256'], 'candidateSha256': final['nativeVideoReceipt']['resultSHA256']})
        _time_rejection(flow, run_id, final_key, video, final_name)
        trigger = {'sourceRunId': run_id, 'timeCheckpointKey': time_key,
            'timeCheckpointSHA256': v.digest(saved), 'lastSession': final_name,
            'lastRejectionKey': final_key}
        break
    if trigger is None:
        return None
    calls = []
    pattern = re.compile(r'desktop-read-' + str(episode) + r'(?:-retry-\d+|-time-repair-[12]|-rebuild-1)?')
    for run_id, _request, state in chain:
        for name, call in state.get('sessions', {}).items():
            if not pattern.fullmatch(name):
                continue
            proof = _call(flow, run_id, name, video)
            if proof.get('errorCode') not in {'DESKTOP_SOURCE_VALIDATION', 'DESKTOP_SOURCE_TIME_SCOPE'}:
                raise _invalid('旧来源历史包含不适用时钟恢复的失败')
            calls.append({'runId': run_id, 'session': name, 'sessionSha256': v.digest(proof),
                'errorCode': proof['errorCode'], 'httpRequests': proof['httpRequests'],
                'durationSeconds': proof['durationSeconds']})
    if not calls:
        raise _invalid('旧来源时间失败没有实际付费请求')
    return {**trigger, 'calls': sorted(calls, key=lambda row: (row['runId'], row['session'])),
        'httpRequests': sum(row['httpRequests'] for row in calls),
        'durationSeconds': round(sum(row['durationSeconds'] for row in calls), 3)}


def _accepted(flow, slot, video):
    from desktop_agent_workflow import observation_schema, validate_observation
    import desktop_source_clock as clock
    call = _call(flow, slot['runId'], slot['session'], video, successful=True)
    if call.get('nativeVideoReceipt', {}).get('nativeOutputAdapter', {}).get('profile') != clock.ADAPTER_PROFILE:
        raise _invalid('时钟恢复成功结果不是已绑定的新时钟协议')
    clock.validate_session(call, observation_schema(video), video)
    value = validate_observation(call['result'], video)
    receipt = {'status': 'completed', 'videoSha256': video['sha256'], 'observationSha256': v.digest(value),
        'session': slot['session'], 'completedAt': call['completedAt'], 'executionId': call['executionId'],
        'nativeMediaReceipt': deepcopy(call['nativeVideoReceipt'])}
    origin = None
    if slot['runId'] != flow.ctx.run_id:
        origin = flow.request['input']['resumeFromRunId']
        receipt.update(originalRunId=slot['runId'], reusedFromRunId=origin)
    flow._validate_flash_source_cache(receipt, video, origin)
    return value, receipt, call


def recover(flow, episode, source_key, ask):
    """ask(session, repair_base, issues) performs one owned clock-video call."""
    flow.active()
    chain = _chain(flow)
    key = f'desktop-source-clock-recovery-{episode}'
    saved = None
    observed = set()
    for run_id, _request, state in chain:
        item = _checkpoint(flow, run_id, key)
        if saved is None and item:
            saved = deepcopy(item)
        observed.update((run_id, name) for name in state.get('sessions', {})
            if re.fullmatch(r'desktop-read-clock-' + str(episode) + r'-[a-f0-9]{12}', name))
    if saved is None and observed:
        raise _invalid('已有时钟恢复请求但账本缺失，禁止重新发送')
    history = _historical(flow, episode, source_key, chain)
    if history is None:
        if saved is not None:
            raise _invalid('时钟恢复失去其原始时间失败证据')
        return None
    video = flow.videos[episode]
    binding = {'profile': PROFILE, 'jobId': flow.request['jobId'], 'contentKey': flow.content_key,
        'episode': episode, 'sourceKey': source_key, 'videoSha256': video['sha256'],
        'model': flow.request['nativeSourceModel'], 'effort': flow.request['nativeSourceEffort'], 'history': history}
    if saved is None:
        saved = {**binding, 'phase': 'ready', 'requestsUsed': 0, 'requests': [], 'candidate': None, 'issues': []}
    elif (any(saved.get(k) != value for k, value in binding.items())
            or saved.get('sha256') != v.digest({k: value for k, value in saved.items() if k != 'sha256'})
            or type(saved.get('requestsUsed')) is not int or not 0 <= saved['requestsUsed'] <= MAX_CALLS
            or not isinstance(saved.get('requests'), list) or len(saved['requests']) != saved['requestsUsed']
            or saved.get('phase') not in {'ready', 'inflight', 'completed', 'terminal'}):
        raise _invalid('时钟恢复账本、历史请求或预算已变化')
    slots = {(slot.get('runId'), slot.get('session')) for slot in saved['requests']}
    if len(slots) != len(saved['requests']):
        raise _invalid('时钟恢复预留会话重复')
    if observed - slots:
        raise _invalid('时钟恢复账本遗漏实际调用，禁止重置预算')
    for number, slot in enumerate(saved['requests'], 1):
        if (slot.get('number') != number or slot.get('status') not in {'reserved', 'failed', 'completed'}
                or not re.fullmatch(r'desktop-read-clock-' + str(episode) + r'-[a-f0-9]{12}', str(slot.get('session', '')))):
            raise _invalid('时钟恢复预留记录无效')
        source = flow._content_block_ancestor(slot['runId'])
        call = source.get('sessions', {}).get(slot['session'], {})
        if slot['status'] != 'reserved' and slot.get('sessionSha256') != v.digest(call):
            raise _invalid('时钟恢复已记账调用被改变')
        if slot['status'] == 'reserved':
            if call.get('status') == 'completed':
                _accepted(flow, slot, video)
                slot.update(status='completed', sessionSha256=v.digest(call), durationSeconds=call['durationSeconds'], httpRequests=1)
                saved['phase'] = 'completed'
            else:
                # A cancelled, missing or unknown reserved session is never
                # sent again, even after a fresh run. Preserve its allowance.
                saved['phase'] = 'terminal'
            _persist(flow, key, saved)
    if saved['requestsUsed'] > 1 or (saved['requestsUsed'] == 1 and saved['phase'] == 'ready'):
        from desktop_agent_workflow import observation_schema
        import desktop_source_clock as clock
        repair = saved.get('repairSource', {})
        first = saved['requests'][0]
        if (first.get('status') != 'failed' or first.get('errorCode') != 'DESKTOP_SOURCE_VALIDATION'
                or repair.get('runId') != first['runId']):
            raise _invalid('时钟第二次请求缺少唯一首轮时间失败')
        rejected, actual = _time_rejection(flow, first['runId'], repair.get('rejectedCheckpoint'), video, first['session'])
        clock.validate_session({**actual, 'status': 'completed', 'result': rejected['observation'],
            'nativeVideoReceipt': rejected['nativeVideoReceipt']},
            observation_schema(video), video)
        if saved.get('candidate') != rejected['observation'] or saved.get('issues') != rejected['validationIssues']:
            raise _invalid('时钟修复对象或错误范围与首轮真实回执不一致')
    if saved['phase'] == 'completed':
        if not saved['requests'] or saved['requests'][-1]['status'] != 'completed':
            raise _invalid('时钟恢复完成标记缺少真实完成调用')
        value, receipt, _ = _accepted(flow, saved['requests'][-1], video)
        return value, receipt
    if saved['phase'] == 'terminal':
        raise _terminal('来源时钟恢复已终止或请求状态不明，已保留调用历史，未重复发送')
    if saved['phase'] != 'ready' or (not saved['requests'] and saved.get('candidate') is not None):
        raise _invalid('时钟恢复阶段与预算不一致')
    while saved['requestsUsed'] < MAX_CALLS:
        number = saved['requestsUsed'] + 1
        slot = {'number': number, 'runId': flow.ctx.run_id,
            'session': f'desktop-read-clock-{episode}-{uuid.uuid4().hex[:12]}', 'status': 'reserved'}
        saved['requests'].append(slot)
        saved.update(requestsUsed=number, phase='inflight')
        _persist(flow, key, saved)
        flow.publish(f'正在按播放时钟恢复第{episode}集（{number}/{MAX_CALLS}）', episode, 'read-video')
        try:
            ask(slot['session'], deepcopy(saved['candidate']), deepcopy(saved['issues']))
            value, receipt, call = _accepted(flow, slot, video)
        except RunCancelled:
            raise
        except (RunnerError, ValueError) as error:
            source = flow._content_block_ancestor(slot['runId'])
            call = source.get('sessions', {}).get(slot['session'], {})
            slot.update(status='failed', sessionSha256=v.digest(call), errorCode=getattr(error, 'code', 'INVALID_RESULT'),
                durationSeconds=call.get('durationSeconds'), httpRequests=call.get('httpRequests', 0))
            saved['phase'] = 'terminal'
            from desktop_agent_workflow import source_time_only_error, observation_schema
            if number < MAX_CALLS and source_time_only_error(error):
                candidate, actual = _time_rejection(flow, slot['runId'], error.checkpoint_key, video, slot['session'])
                import desktop_source_clock as clock
                clock.validate_session({**actual, 'status': 'completed', 'result': candidate['observation'],
                    'nativeVideoReceipt': candidate['nativeVideoReceipt']},
                    observation_schema(video), video)
                saved.update(phase='ready', candidate=deepcopy(candidate['observation']), issues=deepcopy(error.issues),
                    repairSource={'runId': slot['runId'], 'rejectedCheckpoint': error.checkpoint_key})
            _persist(flow, key, saved)
            if saved['phase'] == 'terminal':
                raise
            continue
        slot.update(status='completed', sessionSha256=v.digest(call), durationSeconds=call['durationSeconds'], httpRequests=1)
        saved['phase'] = 'completed'
        _persist(flow, key, saved)
        return value, receipt
    raise _terminal('来源时钟恢复已达到两次请求上限，原失败和新失败均已保存')
