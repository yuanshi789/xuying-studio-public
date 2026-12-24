"""Optional, bounded text-only continuity overlay for completed safe bodies."""
from copy import deepcopy
import hashlib
import json

import desktop_identity_safe_continuity as continuity
from desktop_identity_correction_runtime import _delivery_provenance, _history, _wire
from native_gemini_video_transport import (TEXT_PROFILE, PROVIDER, native_transport_failure,
    wait_native_retry)
from run_store import RunnerError, atomic_json
import validation as v
from native_video_evidence import provider_matches_bound_session
import desktop_identity_reservation as reservation

PROTOCOL = continuity.PROTOCOL
MAX_REQUESTS = 3  # One complete semantic response; only proven transport failures retry.
SCHEMA_COMPATIBILITY = 'safe-continuity-empty-enum-recovery-v1'
LEGACY_OUTCOME = '已终止的模型请求未形成可用补名结果'
LEGACY_SCHEMA_ERROR = ('* GenerateContentRequest.generation_config.response_schema.properties[decisions]'
    '.items.properties[sourcePersonId].enum[0]: cannot be empty')


def _invalid(message):
    return RunnerError('DESKTOP_SAFE_CONTINUITY_INVALID', message, 422)


def _origin(flow, record, fallback=None):
    return record.get('originalRunId', record.get('reusedFromRunId', fallback or flow.ctx.run_id))


def _inputs(flow, target):
    checkpoint, origin = flow.desktop_checkpoint(f'desktop-body-{target}')
    if (not checkpoint or checkpoint.get('receipt', {}).get('sourceRecovery', {}).get('kind')
            != 'safe-source-summary'):
        return None
    checkpoint = deepcopy(checkpoint)
    if checkpoint.get('contentKey') != flow.content_key or target not in flow.expected:
        raise _invalid('安全正文不属于当前已完成输入范围')
    body, receipt, session = checkpoint['body'], checkpoint['receipt'], checkpoint['session']
    source_run = _origin(flow, session, origin)
    flow._content_block_ancestor(source_run)
    source = flow.completed_native_source(session, receipt['session'], source_run)
    if (source is None or not flow.restore_session_valid(session, receipt, body, source_run)
            or source.get('inputImages') != 0 or source.get('inputVideos') != 0
            or source.get('nativeTextReceipt', {}).get('originalImageAttachments', []) != []
            or source.get('nativeTextReceipt', {}).get('videoIncluded') is not False):
        raise _invalid('安全正文缺少真实无媒体完成回执')
    if target - 1 not in flow.sources:
        return None
    receipts = {}
    for episode in (target - 1, target):
        name = flow.source_sessions[episode]
        read = flow.reads[name]
        origin = _origin(flow, read)
        flow._content_block_ancestor(origin)
        flow._validate_flash_source_cache(read, flow.videos[episode], origin)
        if (read.get('observationSha256') != v.digest(flow.sources[episode])
                or read.get('videoSha256') != flow.videos[episode]['sha256']):
            raise _invalid('连续性原读与已验证原生来源不一致')
        receipts[episode] = {'episode': episode, 'session': name,
            'observationSha256': read['observationSha256'], 'videoSha256': read['videoSha256'],
            'nativeMediaReceiptSHA256': v.digest(read['nativeMediaReceipt'])}
    flow.safe_summary_fallbacks[target] = deepcopy(receipt['sourceRecovery'])
    return {'body_checkpoint': checkpoint, 'previous_source': deepcopy(flow.sources[target - 1]),
        'target_source': deepcopy(flow.sources[target]), 'previous_receipt': receipts[target - 1],
        'target_receipt': receipts[target], 'tolerance': flow.tolerance}


def _tag(flow, target, candidate):
    return {'protocol': PROTOCOL, 'targetEpisode': target, 'contentKey': flow.content_key,
        'model': flow.request['model'], 'candidateSha256': v.digest(candidate)}


def _legacy_request(candidate):
    """Reconstruct the sole shipped schema defect; never send this request."""
    request = deepcopy(continuity.request(candidate))
    request['schema']['properties']['decisions']['items']['properties']['sourcePersonId'] = {
        'enum': ['', *[row['sourcePersonId'] for row in candidate['candidatePersons']]]}
    return request


def _request_candidate(record, candidate):
    """Recover JSON key order from the paid wire, without trusting its values."""
    prompt = record.get('requestPrompt')
    marker = '\n<continuity_material>\n'
    if not isinstance(prompt, str) or prompt.count(marker) != 1:
        raise _invalid('连续性请求缺少唯一原候选材料')
    try:
        material, end = json.JSONDecoder().raw_decode(prompt.split(marker, 1)[1])
    except (TypeError, ValueError) as error:
        raise _invalid('连续性请求原候选材料不能重放') from error
    if (material != candidate
            or not prompt.split(marker, 1)[1][end:].startswith('\n</continuity_material>')):
        raise _invalid('连续性请求原候选材料与绑定来源不一致')
    return material


def _legacy_schema_rejected(source):
    diagnostic = source.get('responseDiagnostics', {})
    error = diagnostic.get('providerHttpError', {}).get('error', {})
    receipt = source.get('nativeTextReceipt', {})
    return bool(source.get('status') == 'failed' and source.get('result') is None
        and source.get('quiescent') is True and source.get('errorCode') == 'MODEL_ERROR'
        and diagnostic.get('nativeProtocol') == 'gemini-native'
        and diagnostic.get('failureClassification') == 'http_transport_error'
        and diagnostic.get('transportExceptionType') == 'HTTPError'
        and diagnostic.get('httpStatus') == 400 and diagnostic.get('nativeSTOPObserved') is False
        and diagnostic.get('completedResponseParsed') is False
        and error.get('code') == 400 and error.get('type') == 'INVALID_ARGUMENT'
        and error.get('message', '').strip() == LEGACY_SCHEMA_ERROR
        and receipt.get('status') == 'failed' and type(receipt.get('candidateCount')) is int
        and receipt['candidateCount'] == 0
        and all(receipt.get(key) is None for key in
            ('finishReason', 'blockReason', 'resultSHA256', 'responseSHA256')))


def _request_source(flow, record, candidate):
    wire_candidate = _request_candidate(record, candidate)
    request = continuity.request(wire_candidate)
    legacy = record.get('schemaSha256') == v.digest(_legacy_request(wire_candidate)['schema'])
    if legacy:
        request = _legacy_request(wire_candidate)
    expected_prompt = _wire(request['prompt'], request['schema'], None, [])
    state = flow._content_block_ancestor(record['runId'])
    source = state.get('sessions', {}).get(record.get('session'), {})
    receipt = source.get('nativeTextReceipt', {})
    recovered = reservation.validate_recovery(flow, record,
        f'identity-safe-continuity-{candidate["targetEpisode"]}', marker='identityContinuity',
        binding=_tag(flow, candidate['targetEpisode'], candidate))
    if (record.get('requestPrompt') != expected_prompt
            or record.get('schemaSha256') != v.digest(request['schema'])
            or record.get('sessionSha256') != v.digest(source)
            or not recovered and source.get('identityContinuity') != _tag(flow, candidate['targetEpisode'], candidate)
            or source.get('executionId') != state.get('executionId')
            or source.get('profile') != TEXT_PROFILE or source.get('transport') != 'gemini-native-text'
            or source.get('inputImages') != 0 or source.get('inputVideos') != 0
            or source.get('httpRequests') != 1 or source.get('httpRequestBodySent') is not True
            or source.get('quiescent') is not True
            or receipt.get('originalImageAttachments', []) != [] or receipt.get('videoIncluded') is not False
            or not provider_matches_bound_session(flow, record['runId'], record.get('session'), receipt, run=state) or receipt.get('model') != flow.request['model']
            or receipt.get('effort') != 'provider_default'
            or receipt.get('promptSHA256') != hashlib.sha256(expected_prompt.encode()).hexdigest()
            or receipt.get('schemaSHA256') != v.digest(request['schema'])
            or receipt.get('callId') != source.get('attemptId')
            or source.get('requestHash') != v.digest({'profile': TEXT_PROFILE,
                'executionId': source.get('executionId'), 'requestSHA256': receipt.get('requestSHA256')})):
        raise _invalid('连续性请求缺少精确纯文本原生HTTP凭证')
    if record.get('status') == 'completed':
        if flow.completed_native_source(record.get('sessionSummary', {}), record['session'], record['runId']) != source:
            raise _invalid('连续性语义响应没有真实完成凭证')
    elif record.get('status') == 'failed':
        if source.get('status') != 'failed' or source.get('result') is not None:
            raise _invalid('连续性失败请求未终止或含未知结果')
    else:
        raise _invalid('连续性预留请求结果未知，不得重复发送')
    if legacy and (record.get('status') != 'failed' or not _legacy_schema_rejected(source)):
        raise _invalid('旧连续性schema仅允许精确无候选400拒绝凭证')
    return source


def _schema_compatibility(candidate, requests):
    """Bind a one-time schema migration to an immutable already-paid request."""
    legacy = [(index, record) for index, record in enumerate(requests)
        if record.get('schemaSha256') == v.digest(_legacy_request(
            _request_candidate(record, candidate))['schema'])]
    if len(legacy) != 1:
        raise _invalid('schema兼容必须恰好绑定一次已知旧请求')
    index, record = legacy[0]
    return {'kind': SCHEMA_COMPATIBILITY, 'failedRequestIndex': index,
        'failedRequestSha256': v.digest(record), 'fromSchemaSha256': record['schemaSha256'],
        'toSchemaSha256': v.digest(continuity.request(_request_candidate(record, candidate))['schema']),
        'previousStatus': 'unresolved', 'previousOutcome': LEGACY_OUTCOME}


def _load(flow, target, candidate, history):
    key = f'desktop-identity-continuity-{target}'
    ledger = None
    for run_id, _ in history:
        saved = flow.ctx.store.load_checkpoint(run_id, key)
        if saved:
            ledger = deepcopy(saved)
            break
    observed = set()
    for run_id, state in history:
        for name, source in state.get('sessions', {}).items():
            tag = source.get('identityContinuity', {})
            if (tag.get('protocol') == PROTOCOL and tag.get('targetEpisode') == target
                    or name.startswith(f'gemini-identity-safe-continuity-{target}-')):
                observed.add((run_id, name))
    binding = _tag(flow, target, candidate)
    if not ledger:
        if observed:
            raise _invalid('连续性真实请求已存在但账本缺失，禁止重置预算')
        return key, {**binding, 'status': 'pending', 'candidate': deepcopy(candidate), 'requests': []}
    # A completed HTTP result may have reached durable session storage before
    # the ledger write. Reconcile it in place without spending another slot.
    recovered = False
    for index, record in enumerate(ledger.get('requests', [])):
        if record.get('status') == 'reserved':
            ledger['requests'][index] = reservation.recover_completed(flow, record,
                f'identity-safe-continuity-{target}', marker='identityContinuity', binding=binding)
            recovered = True
    if (any(ledger.get(key) != value for key, value in binding.items())
            or ledger.get('candidate') != candidate or ledger.get('status') not in {'pending', 'committed', 'unresolved'}
            or not isinstance(ledger.get('requests'), list) or len(ledger['requests']) > MAX_REQUESTS
            or observed != {(row.get('runId'), row.get('session')) for row in ledger['requests']}
            or sum(row.get('status') == 'completed' for row in ledger['requests']) > 1):
        raise _invalid('连续性来源、预算或请求历史不一致')
    for record in ledger['requests']:
        _request_source(flow, record, candidate)
    if recovered:
        flow.ctx.checkpoint(key, ledger)
    if 'schemaCompatibility' in ledger:
        compatibility = _schema_compatibility(candidate, ledger['requests'])
        if ledger['schemaCompatibility'] != compatibility:
            raise _invalid('连续性schema兼容历史被改变')
        old_index = compatibility['failedRequestIndex']
        for record in ledger['requests'][:old_index]:
            source = _request_source(flow, record, candidate)
            if not native_transport_failure(RunnerError(record.get('errorCode', 'MODEL_ERROR'), ''),
                    source).get('retryableTransport'):
                raise _invalid('schema兼容之前已有不可重试结果')
    return key, ledger


def _receipt(inputs, candidate, record, overlay):
    body = overlay['body']
    return {'episode': body['episode'], 'session': record['session'],
        'bodySha256': v.digest({key: body[key] for key in ('episode', *v.TARGETS)}),
        'counts': {key: v.count(body[key]) for key in v.TARGETS},
        'completedAt': record['sessionSummary']['completedAt'], 'factualAccuracyVerified': False,
        'sourceRecovery': deepcopy(inputs['body_checkpoint']['receipt']['sourceRecovery']),
        'derivation': {'kind': PROTOCOL, 'candidate': deepcopy(candidate), 'request': deepcopy(record),
            'beforeBodySha256': overlay['beforeBodySha256'], 'afterBodySha256': overlay['afterBodySha256'],
            'resolvedPatches': deepcopy(overlay['patches'])}}


def validate_receipt(flow, session, receipt, body, origin):
    derivation = receipt.get('derivation', {})
    if derivation.get('kind') != PROTOCOL:
        raise _invalid('连续性正文衍生类型不一致')
    candidate, record = derivation['candidate'], derivation['request']
    inputs = _inputs(flow, body['episode'])
    if (inputs is None or continuity._stable_receipt(session)
            != continuity._stable_receipt(record.get('sessionSummary', {}))):
        raise _invalid('连续性衍生正文没有原安全正文或原生会话')
    for public in (session, receipt):
        if 'originalRunId' in public or 'reusedFromRunId' in public:
            if public.get('originalRunId') != record['runId'] or not public.get('reusedFromRunId'):
                raise _invalid('连续性公共回执复用来源不一致')
            flow._content_block_ancestor(public['reusedFromRunId'])
    source = _request_source(flow, record, candidate)
    overlay = continuity.validate_response(source['result'], candidate, **inputs)
    expected = _receipt(inputs, candidate, record, overlay)
    if (not overlay['patches'] or overlay['body'] != body
            or continuity._stable_receipt(receipt) != expected):
        raise _invalid('连续性正文不能由实际逐位置响应重放')
    return overlay


def _finish_unresolved(flow, key, ledger, reason):
    ledger.update(status='unresolved', outcome=reason)
    flow.ctx.checkpoint(key, ledger)
    if not any(row.get('type') == PROTOCOL and row.get('targetEpisode') == ledger['targetEpisode']
            for row in flow.repairs):
        flow.repairs.append({'type': PROTOCOL, 'targetEpisode': ledger['targetEpisode'],
            'status': 'unresolved', 'reason': reason, 'httpRequests': len(ledger['requests']),
            'factualAccuracyVerified': False, 'videoSent': False, 'imagesSent': False})


def _install(flow, ledger):
    record = next(row for row in ledger['requests'] if row['status'] == 'completed')
    body, receipt = ledger['afterBody'], ledger['receipt']
    validate_receipt(flow, record['sessionSummary'], receipt, body, record['runId'])
    target = ledger['targetEpisode']
    before = ledger['candidate']['originalBody']
    if flow.bodies[target] not in (before, body):
        raise _invalid('连续性安装会覆盖不属于该裁决的正文')
    provenance = _delivery_provenance(flow, record['runId'])
    flow.active()
    with flow.lock:
        flow.sessions[record['session']] = {**deepcopy(record['sessionSummary']), **provenance}
        flow.bodies[target], flow.body_records[target] = deepcopy(body), {**deepcopy(receipt), **provenance}
        flow.notes[target] = deepcopy(body['notes'])
        if not any(row.get('type') == PROTOCOL and row.get('targetEpisode') == target for row in flow.repairs):
            flow.repairs.append({'type': PROTOCOL, 'targetEpisode': target, 'status': 'committed',
                'session': record['session'], 'changedSpanCount': ledger['changedSpanCount'],
                'unresolvedSpanCount': ledger['unresolvedSpanCount'], 'httpRequests': len(ledger['requests']),
                'factualAccuracyVerified': False, 'videoSent': False, 'imagesSent': False})
    atomic_json(flow.root / 'episodes' / f'{target}.json', body)


def _resolve(flow, target, inputs, candidate, history):
    key, ledger = _load(flow, target, candidate, history)
    if flow.bodies[target] not in (candidate['originalBody'], ledger.get('afterBody')):
        raise _invalid('当前正文与安全恢复候选不一致，禁止覆盖其他纠正')
    if ledger['status'] == 'committed':
        _install(flow, ledger)
        flow.ctx.checkpoint(key, ledger)
        return
    if ledger['status'] == 'unresolved':
        last = ledger['requests'][-1] if ledger['requests'] else None
        legacy_schema = v.digest(_legacy_request(_request_candidate(last, candidate))['schema']) if last else None
        if (ledger.get('schemaCompatibility') is not None or ledger.get('outcome') != LEGACY_OUTCOME
                or not 0 < len(ledger['requests']) < MAX_REQUESTS
                or ledger['requests'][-1].get('schemaSha256') != legacy_schema
                or any(row.get('status') != 'failed' for row in ledger['requests'])):
            _finish_unresolved(flow, key, ledger, ledger['outcome'])
            return
        # _load already authenticated the old wire, exact 400 and zero output.
        compatibility = _schema_compatibility(candidate, ledger['requests'])
        for record in ledger['requests'][:-1]:
            source = _request_source(flow, record, candidate)
            if not native_transport_failure(RunnerError(record.get('errorCode', 'MODEL_ERROR'), ''),
                    source).get('retryableTransport'):
                raise _invalid('schema兼容之前已有不可重试结果')
        ledger.update(status='pending', schemaCompatibility=compatibility)
        ledger.pop('outcome')  # Preserved verbatim in schemaCompatibility.
        flow.ctx.checkpoint(key, ledger)
    compatibility = ledger.get('schemaCompatibility')
    request_candidate = (_request_candidate(ledger['requests'][compatibility['failedRequestIndex']], candidate)
        if compatibility else candidate)
    request = continuity.request(request_candidate)
    while not any(row['status'] == 'completed' for row in ledger['requests']):
        if ledger['requests']:
            last = ledger['requests'][-1]
            source = _request_source(flow, last, candidate)
            disposition = native_transport_failure(RunnerError(last.get('errorCode', 'MODEL_ERROR'), '连续性失败'), source)
            compatibility = ledger.get('schemaCompatibility', {})
            schema_retry = (compatibility.get('kind') == SCHEMA_COMPATIBILITY
                and compatibility.get('failedRequestIndex') == len(ledger['requests']) - 1
                and compatibility.get('failedRequestSha256') == v.digest(last))
            if not (schema_retry or disposition.get('retryableTransport')) or len(ledger['requests']) >= MAX_REQUESTS:
                _finish_unresolved(flow, key, ledger, LEGACY_OUTCOME)
                return
            if not schema_retry:
                wait_native_retry(flow.ctx, flow.ctx.deadline, len(ledger['requests']) - 1, disposition, flow.active)
        scope = f'identity-safe-continuity-{target}'
        record = {'status': 'reserved', 'runId': flow.ctx.run_id, 'session': reservation.session_name(scope),
            'requestPrompt': _wire(request['prompt'], request['schema'], None, []),
            'schemaSha256': v.digest(request['schema'])}
        ledger['requests'].append(record)
        flow.ctx.checkpoint(key, ledger)
        flow.publish(f'正在根据相邻原读核对第{target}集人物称呼', stage='build-core')
        try:
            _raw, session = flow._ask_native(scope,
                request['prompt'], request['schema'], video=None, images=[], request_session=record['session'])
        except RunnerError as error:
            session = getattr(error, 'native_writer_session', None)
            if not session:
                raise _invalid('连续性请求失败但实际会话状态未知') from error
            flow.ctx.save_session(session, {'identityContinuity': _tag(flow, target, candidate)})
            record.update(status='failed', session=session, errorCode=error.code,
                sessionSha256=v.digest(flow.ctx.session(session)))
            flow.ctx.checkpoint(key, ledger)
            _request_source(flow, record, candidate)
            continue
        flow.ctx.save_session(session, {'identityContinuity': _tag(flow, target, candidate)})
        record.update(status='completed', session=session, sessionSummary=deepcopy(flow.sessions[session]),
            sessionSha256=v.digest(flow.ctx.session(session)))
        flow.ctx.checkpoint(key, ledger)
    record = next(row for row in ledger['requests'] if row['status'] == 'completed')
    raw = _request_source(flow, record, candidate)['result']
    fresh_inputs = _inputs(flow, target)
    if fresh_inputs is None or continuity.build_candidate(**fresh_inputs) != candidate:
        raise _invalid('连续性请求后原读、正文或来源回执已变化')
    inputs = fresh_inputs
    # Source/completion invariants were checked above. A complete but unusable
    # optional semantic reply must not fail the already completed outline.
    try:
        overlay = continuity.validate_response(raw, candidate, **inputs)
    except ValueError as error:
        _finish_unresolved(flow, key, ledger, '完整响应未通过限域补名校验：' + str(error)[:200])
        return
    if not overlay['patches']:
        _finish_unresolved(flow, key, ledger, '模型未确认任何可补名位置')
        return
    ledger.update(status='committed', afterBody=overlay['body'], receipt=_receipt(inputs, candidate, record, overlay),
        changedSpanCount=len(overlay['patches']), unresolvedSpanCount=len(overlay['unresolvedOccurrenceIds']))
    flow.ctx.checkpoint(key, ledger)
    _install(flow, ledger)


def resolve_continuity(flow):
    if (flow.kind != 'original' or flow.request.get('actualEngine') != 'gemini-native'
            or not flow.request.get('originalNativeAllGemini')):
        return
    history = _history(flow)
    targets = {episode for episode, record in flow.body_records.items()
        if record.get('sourceRecovery', {}).get('kind') == 'safe-source-summary'}
    historical = {source['identityContinuity']['targetEpisode'] for _, state in history
        for source in state.get('sessions', {}).values()
        if source.get('identityContinuity', {}).get('protocol') == PROTOCOL}
    for target in sorted(targets | historical):
        inputs = _inputs(flow, target)
        candidate = continuity.build_candidate(**inputs) if inputs else None
        if candidate is None:
            if target in historical:
                raise _invalid('已有连续性请求的安全正文或来源证据缺失')
            continue
        _resolve(flow, target, inputs, candidate, history)
