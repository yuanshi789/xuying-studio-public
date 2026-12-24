"""Read-only proof of rejected resume chains; never restore their content."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import hashlib
import hmac
import math
import re

from run_store import RunnerError, TERMINAL, digest, normalize_request, source_path

VERSION = 'preflight-recovery-v1'
MAX_REJECTED_CHAIN = 16
RESUME_KEYS = {'resumeFromRunId', 'previousInputFingerprint'}
CONFIG_IGNORED = {'workerToken', 'previousWorkerToken', 'revision', 'input', 'inputFingerprint'}


def _require(condition, message):
    if not condition:
        raise RunnerError('INVALID_PREFLIGHT_RECOVERY', message, 409)


def _identity(state):
    _require(isinstance(state, dict) and isinstance(state.get('jobId'), str)
        and type(state.get('revision')) is int and state['revision'] >= 0
        and isinstance(state.get('inputFingerprint'), str)
        and re.fullmatch(r'[a-f0-9]{64}', state['inputFingerprint'])
        and state.get('runId') == digest([state['jobId'], state['revision'], state['inputFingerprint']])[:32],
        '历史运行身份或输入指纹无效')


def _base(data):
    return {key: deepcopy(value) for key, value in data.items() if key not in RESUME_KEYS}


def _configuration(request):
    return {key: deepcopy(value) for key, value in request.items() if key not in CONFIG_IGNORED}


def _instant(value):
    try:
        result = datetime.fromisoformat(value.replace('Z', '+00:00'))
        _require(result.tzinfo is not None, '历史时间必须包含时区')
        return result
    except (AttributeError, TypeError, ValueError):
        raise RunnerError('INVALID_PREFLIGHT_RECOVERY', '历史运行时间无效', 409) from None


def _stored_source(store, state, current, source_root=None):
    _identity(state)
    _require(state.get('jobId') == current['jobId'] and state.get('status') in TERMINAL
        and state.get('quiescent') is True and not state.get('tombstone')
        and state['revision'] < current['revision'], '恢复来源必须是同一任务已退出的真实历史运行')
    try:
        previous = store.request(state['runId'])
    except (OSError, ValueError):
        raise RunnerError('INVALID_PREFLIGHT_RECOVERY', '真实历史运行缺少可验证请求', 409) from None
    _require(isinstance(previous, dict) and isinstance(previous.get('input'), dict)
        and previous.get('jobId') == state['jobId'] and previous.get('revision') == state['revision']
        and previous.get('inputFingerprint') == state['inputFingerprint'] == digest(previous['input'])
        and state.get('requestHash') == digest({key: value for key, value in previous.items() if key != 'workerToken'})
        and _base(previous['input']) == _base(current['input']),
        '真实历史请求、原文件输入或存储请求哈希不匹配')
    from original_native_one_pass_workflow import enabled
    try:
        _require(enabled(previous) is True and enabled(current) is True, '只支持当前原视频证据流程')
    except ValueError:
        raise RunnerError('INVALID_PREFLIGHT_RECOVERY', '历史原视频请求配置不符合当前协议', 409) from None
    _require(isinstance(state.get('runtimeFingerprint'), str)
        and re.fullmatch(r'[a-f0-9]{64}', state['runtimeFingerprint'])
        and previous.get('expectedRuntimeFingerprint') == state['runtimeFingerprint']
        and state.get('kind') == 'original', '真实历史运行缺少绑定的执行器版本')
    _require(store.public(state).get('ownedProcessCount') == 0, '真实历史来源进程尚未退出')
    if source_root is not None:
        normalized_previous = normalize_request(previous, source_root)
        normalized_current = normalize_request(current, source_root)
        _require(_configuration(normalized_previous) == _configuration(normalized_current),
            '拒绝链与真实历史来源的冻结配置不一致')
    else:
        # The new runtime may differ, but semantic input rules cannot drift.
        fields = ('kind', 'title', 'model', 'effort', 'tolerancePercent', 'configVersion',
            'nativeSourceModel', 'nativeSourceEffort', 'nativeWorkflowProfile', 'workflowPlanVersion',
            'nativeVideoMediaProfile', 'sourceSupplementLimit', 'modelGlobalConcurrency')
        _require(all(previous.get(key) == current.get(key) for key in fields),
            '恢复来源与当前原视频输入规则不一致')
    return previous


def validate_resume_source(store, request):
    """Only a real, bound prior run can be named by a new native request."""
    data = request['input']
    _require(request.get('inputFingerprint') == digest(data), '当前恢复请求输入指纹不匹配')
    state = store.get(data['resumeFromRunId'])
    _require(data['previousInputFingerprint'] == state.get('inputFingerprint'), '恢复来源输入绑定不匹配')
    _stored_source(store, state, request)
    return state


def _tombstone(store, state):
    _identity(state)
    _require(state.get('tombstone') is True and state.get('status') == 'stopped'
        and state.get('quiescent') is True and state.get('stopRequested') is True
        and 'executionId' in state and state['executionId'] is None
        and 'process' in state and state['process'] is None
        and state.get('processes', {}) == {} and state.get('sessions') == {}
        and (state.get('modelCalls') is None or type(state['modelCalls']) is int and state['modelCalls'] == 0)
        and all(state.get(key) is None for key in ('runtimeFingerprint', 'requestHash',
            'executionManifest', 'pipelineProgress', 'result', 'receipt', 'preview', 'mapping', 'threadId', 'turnId'))
        and state.get('issues') == []
        and {path.name for path in store.directory(state['runId']).iterdir()} == {'state.json'},
        '拒绝链包含请求、执行、检查点、进程或成果，不能当作纯准入失败恢复')
    _require(_instant(state.get('createdAt')) <= _instant(state.get('updatedAt')), '拒绝运行时间顺序无效')


def _media_bindings(data, source_root):
    bindings = []
    declarations = [('template', None, data['template'])]
    declarations += [('video', row['episode'], row) for row in data['videos']]
    for kind, episode, row in declarations:
        relative = source_path(row['path'], source_root)
        file = source_root / relative
        with file.open('rb') as stream:
            actual = hashlib.file_digest(stream, 'sha256').hexdigest()
        _require(actual == row['sha256'], '恢复证明原文件内容与提交指纹不一致')
        binding = {'kind': kind, 'path': relative, 'sha256': actual, 'verified': True}
        if episode is not None:
            binding['episode'] = episode
        bindings.append(binding)
    return bindings


def prove(store, run_id, body, source_root):
    """No mutation or model/tool execution: reconstruct each rejected hash."""
    _require(isinstance(body, dict) and set(body) == {'request'} and isinstance(body['request'], dict),
        '恢复证明必须携带完整已保存请求')
    current = deepcopy(body['request'])
    normalized = normalize_request(current, source_root)
    _require(current.get('inputFingerprint') == digest(current['input'])
        and normalized['input'] == current['input']
        and normalized.get('originalNativeOnePass') is True
        and set(RESUME_KEYS) <= set(current['input']), '恢复证明输入或恢复字段无效')
    state = store.get(run_id)
    _identity(state)
    _require(run_id == digest([current['jobId'], current['revision'], current['inputFingerprint']])[:32]
        and state['jobId'] == current['jobId'] and state['revision'] == current['revision']
        and state['inputFingerprint'] == current['inputFingerprint']
        and hmac.compare_digest(str(state.get('workerToken', '')), current['workerToken']),
        '恢复证明与当前拒绝请求身份或租约不一致')
    base = _base(current['input'])
    working_input = current['input']
    chain = []
    seen = set()
    while state.get('tombstone'):
        _require(len(chain) < MAX_REJECTED_CHAIN and state['runId'] not in seen, '拒绝恢复链过长或存在循环')
        _tombstone(store, state)
        seen.add(state['runId'])
        _require(digest(working_input) == state['inputFingerprint'], '拒绝运行输入哈希无法重建')
        prior_id = working_input.get('resumeFromRunId')
        prior_fingerprint = working_input.get('previousInputFingerprint')
        _require(isinstance(prior_id, str) and isinstance(prior_fingerprint, str), '拒绝链缺少完整恢复绑定')
        previous = store.get(prior_id)
        _identity(previous)
        _require(previous['jobId'] == current['jobId'] and previous['revision'] == state['revision'] - 1
            and previous['inputFingerprint'] == prior_fingerprint,
            '拒绝链必须绑定同一任务连续上一修订')
        chain.append({'runId': state['runId'], 'jobId': state['jobId'], 'revision': state['revision'],
            'inputFingerprint': state['inputFingerprint'], 'status': state['status'],
            'inputResumeFromRunId': prior_id, 'previousInputFingerprint': prior_fingerprint,
            'preflightOnly': True, 'tombstone': True, 'hasRequestFile': False,
            'executionIdPresent': False, 'sessionCount': 0, 'ownedProcessCount': 0,
            'hasResult': False, 'modelCalls': 0, 'quiescent': True,
            'createdAt': state['createdAt'], 'updatedAt': state['updatedAt']})
        state = previous
        if state.get('tombstone'):
            candidates = []
            for candidate in store.all():
                if candidate.get('jobId') != current['jobId'] or candidate.get('revision') != state['revision'] - 1:
                    continue
                rebuilt = {**deepcopy(base), 'resumeFromRunId': candidate.get('runId'),
                    'previousInputFingerprint': candidate.get('inputFingerprint')}
                if digest(rebuilt) == state['inputFingerprint']:
                    candidates.append(rebuilt)
            _require(len(candidates) == 1, '拒绝链前驱输入不能唯一核实')
            working_input = candidates[0]
    _require(chain, '真实执行运行不能按纯准入失败恢复')
    previous = _stored_source(store, state, current, source_root)
    progress = state.get('pipelineProgress')
    _require(isinstance(progress, dict) and isinstance(progress.get('startedAt'), str)
        and type(progress.get('elapsedSeconds')) in (int, float)
        and math.isfinite(progress['elapsedSeconds']) and progress['elapsedSeconds'] >= 0
        and isinstance(state.get('executionId'), str) and bool(state['executionId']),
        '真实来源缺少可验证的执行开始时间或耗时')
    try:
        started = _instant(progress['startedAt'])
        ended = _instant(state['updatedAt'])
        created = _instant(state['createdAt'])
        _require(created <= started <= ended, '真实执行时间顺序无效')
        elapsed = max(progress['elapsedSeconds'], (ended - started).total_seconds())
    except (TypeError, ValueError):
        raise RunnerError('INVALID_PREFLIGHT_RECOVERY', '真实执行时间无效', 409) from None
    public = store.public(state)
    safe_state = {key: deepcopy(public.get(key)) for key in ('runId', 'jobId', 'revision', 'inputFingerprint',
        'kind', 'status', 'quiescent', 'ownedProcessCount', 'runtimeVersion', 'runtimeFingerprint',
        'sourceManifestSHA256', 'executionManifest', 'pipelineProgress', 'createdAt', 'updatedAt', 'modelCalls')}
    return {'version': VERSION, 'readOnly': True, 'jobId': current['jobId'],
        'rejectedRunId': run_id, 'rejectedRevision': current['revision'],
        'rejectedInputFingerprint': current['inputFingerprint'], 'inputContentFingerprint': digest(base),
        'configurationFingerprint': digest(_configuration(current)),
        'normalizedConfigurationFingerprint': digest(_configuration(normalized)),
        'rejectedChain': chain, 'sourceRunId': state['runId'], 'sourceRevision': state['revision'],
        'sourceInputFingerprint': state['inputFingerprint'], 'sourceRuntimeFingerprint': state['runtimeFingerprint'],
        'sourceRequestHash': state['requestHash'], 'sourceState': safe_state,
        'sourceWasExecuted': True,
        'sourceFirstStartedAt': progress['startedAt'], 'sourceElapsedSeconds': elapsed,
        'sourceMediaBindings': _media_bindings(base, source_root),
        'modelCallsStarted': False, 'resultsReused': False}
