"""Explicit R23 completed-author reuse; never import an approval or HTTP bytes.

Captured final JSON and count-only completed-session metadata are preserved.
The current workflow must independently reread the complete original MP4.
"""
from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
import re

import native_video_evidence as native
from native_observation_import import _read_regular
import validation as v

FIELD = 'nativeBodyImports'
PROFILE = 'native-video-unreviewed-body-import-v1'
CAPTURE_PROFILE = 'native-video-unreviewed-body-capture-v1'
R23_RUNTIME = '13686383754a0f995f48dc65aa43a0960dbb1a2e440e1b4785e66fd2b3d800eb'
DECLARATION_FIELDS = {'episode', 'path', 'sha256', 'fromRunId', 'fromExecutionId',
    'fromInputFingerprint', 'fromRuntimeFingerprint', 'fromContentBinding',
    'fromSession', 'fromCheckpointKey'}
BINDING_FIELDS = {'runId', 'executionId', 'jobId', 'inputFingerprint', 'runtimeFingerprint', 'contentBinding'}
SESSION_FIELDS = {'profile', 'transport', 'executionId', 'clientScope', 'requestHash',
    'status', 'attemptId', 'threadId', 'turnId', 'startedAt', 'completedAt',
    'durationSeconds', 'errorCode', 'lastError', 'requestedEffort', 'cliEffort',
    'inputBytes', 'inputImages', 'tools', 'httpRequests', 'result', 'attachedImages',
    'responseDiagnostics', 'httpRequestBodySent', 'turnMetrics',
    'cumulativeDurationSeconds', 'cumulativeDurationComplete', 'usage', 'quiescent'}
DIAGNOSTIC_FIELDS = {'profile', 'contentType', 'bytesRead', 'linesRead', 'dataLinesRead',
    'eventsParsed', 'eventTypes', 'completedEvents', 'doneMarkers', 'streamEOFObserved',
    'terminalBoundary', 'completedResponseParsed', 'responseMessagePhases',
    'responseMessageContentTypes', 'responseMessageStatuses', 'responseOutputItemTypes',
    'failureClassification', 'transportExceptionType', 'transportCauseType', 'httpStatus', 'requestOutcome'}
METRIC_FIELDS = {'attemptId', 'threadId', 'turnId', 'transport', 'startedAt', 'completedAt',
    'durationSeconds', 'status', 'errorCode', 'inputBytes', 'httpRequests', 'inputImages',
    'usage', 'responseDiagnostics'}


def _require(valid, message):
    if not valid:
        raise v.InvalidOutput(message)


def _sha(value):
    return isinstance(value, str) and re.fullmatch(r'[a-f0-9]{64}', value) is not None


def normalize_declarations(request, source_root):
    data = request.get('input')
    if not isinstance(data, dict) or FIELD not in data:
        return
    _require(native.enabled(request) is True and request.get('kind') == 'original',
             '未审正文复用仅允许显式原视频原文模式')
    rows, expected = data[FIELD], data.get('expectedEpisodes')
    _require(isinstance(rows, list) and rows and isinstance(expected, list), '未审正文复用须显式声明非空集数子集')
    source_rows = data.get('nativeObservationImports')
    _require(isinstance(source_rows, list) and source_rows, '未审正文复用须同时明确复用原视频观察，不能隐式付费取证')
    from run_store import source_path
    for row in rows:
        _require(isinstance(row, dict) and set(row) == DECLARATION_FIELDS, '未审正文声明缺字段或含审批字段')
        if row['fromRuntimeFingerprint'] == R26_RUNTIME:
            _normalize_r26_row(request, row, source_root)
            _require(sum(x.get('episode') == row['episode'] for x in source_rows if isinstance(x, dict)) == 1,
                'R26待审body缺同集明确source import')
            continue
        ep = row['episode']
        _require(type(ep) is int and ep in expected, '未审正文声明集数不属于本次视频')
        _require(sum(x.get('episode') == ep for x in source_rows if isinstance(x, dict)) == 1,
                 '未审正文声明缺同集明确原视频观察来源')
        _require(re.fullmatch(r'[a-f0-9]{32}', str(row['fromRunId'])) is not None,
                 '未审正文来源runId无效')
        _require(isinstance(row['fromExecutionId'], str) and row['fromExecutionId'].strip(),
                 '未审正文缺原executionId')
        for key in ('sha256', 'fromInputFingerprint', 'fromRuntimeFingerprint', 'fromContentBinding'):
            _require(_sha(row[key]), '未审正文SHA声明无效')
        _require(row['fromRuntimeFingerprint'] == R23_RUNTIME
                 and row['fromSession'] == f'native-gpt-author-{ep}-http-0'
                 and re.fullmatch(r'native-stage-[a-f0-9]{64}', str(row['fromCheckpointKey'])),
                 '未审正文仅接受明确R23完成初稿，不兼容历史修订')
        row['path'] = source_path(row['path'], Path(source_root))
    _require(len({row['episode'] for row in rows}) == len(rows), '未审正文复用集数重复')
    _require(len({tuple(row[k] for k in ('fromRunId', 'fromExecutionId', 'fromInputFingerprint',
                'fromRuntimeFingerprint', 'fromContentBinding')) for row in rows}) == 1,
             '未审正文来源运行必须一致')


def _completed_session(session, raw, declaration):
    _require(isinstance(session, dict) and set(session) <= SESSION_FIELDS, '作者HTTP收据含未知或非白名单字段')
    required = {'profile', 'transport', 'executionId', 'requestHash', 'status', 'attemptId',
        'startedAt', 'completedAt', 'durationSeconds', 'errorCode', 'requestedEffort', 'cliEffort',
        'inputBytes', 'inputImages', 'tools', 'httpRequests', 'result', 'attachedImages',
        'responseDiagnostics', 'httpRequestBodySent', 'turnMetrics', 'cumulativeDurationComplete'}
    _require(required <= set(session), '缺完整原作者HTTP完成收据，禁止从fast-watch补造')
    _require(session['profile'] == 'native-gemini-video-gpt-body-v1-gpt-text'
        and session['transport'] == 'responses-direct' and session['status'] == 'completed'
        and session['executionId'] == declaration['fromExecutionId'] and _sha(session['requestHash'])
        and isinstance(session['attemptId'], str) and session['attemptId']
        and all(isinstance(session[k], str) and session[k] for k in ('startedAt', 'completedAt'))
        and type(session['durationSeconds']) in (int, float) and math.isfinite(session['durationSeconds'])
        and session['durationSeconds'] >= 0 and session['errorCode'] is None
        and session.get('lastError') is None and session.get('quiescent', True) is True
        and session['requestedEffort'] == 'ultra' and session['cliEffort'] == 'max'
        and type(session['inputBytes']) is int and session['inputBytes'] > 0
        and type(session['httpRequests']) is int and session['httpRequests'] == 1
        and session['httpRequestBodySent'] is True
        and type(session['inputImages']) is int and session['inputImages'] == 0
        and type(session['tools']) is int and session['tools'] == 0 and session['attachedImages'] == []
        and session['result'] == raw and session['cumulativeDurationComplete'] is True,
        '原作者HTTP未完整完成、内容不符或不属于原调用')
    diag = session['responseDiagnostics']
    _require(isinstance(diag, dict) and set(diag) <= DIAGNOSTIC_FIELDS
        and diag.get('profile') == 'direct-response-metadata-v1'
        and diag.get('requestOutcome') == 'completed'
        and type(diag.get('completedEvents')) is int and diag['completedEvents'] == 1
        and diag.get('completedResponseParsed') is True and diag.get('failureClassification') is None
        and ((diag.get('contentType') == 'sse' and diag.get('terminalBoundary') in {'sse_delimiter', 'eof'}
              and diag.get('eventTypes', {}).get('response.completed') == 1)
             or (diag.get('contentType') == 'json' and diag.get('terminalBoundary') == 'json_body')),
        '原作者HTTP缺完整终态，禁止SSE补拼或采用中途结果')
    metrics = session['turnMetrics']
    _require(isinstance(metrics, list) and len(metrics) == 1 and isinstance(metrics[0], dict)
        and set(metrics[0]) <= METRIC_FIELDS, '原作者HTTP阶段收据不完整')
    metric = metrics[0]
    _require(all(metric.get(k) == session[k] for k in ('attemptId', 'transport', 'startedAt',
        'completedAt', 'durationSeconds', 'status', 'errorCode', 'inputBytes', 'httpRequests',
        'inputImages', 'responseDiagnostics')), '原作者HTTP阶段与完成收据不一致')


def import_unreviewed_body(context, video, registry, new_binding):
    """Return (body, original notes, receipt), or None for undeclared episodes.

    No model client, old approval, pending patch, or raw HTTP bytes are consumed.
    The preserved capture remains a read-only source; receipt alone is current.
    """
    data = context.request['input']
    if FIELD not in data:
        return None
    normalized = deepcopy(context.request)
    normalize_declarations(normalized, context.source_root)
    rows = [row for row in data[FIELD] if row['episode'] == video['episode']]
    if not rows:
        return None  # Explicit subset: only undeclared episodes need an author.
    declaration = rows[0]
    if declaration['fromRuntimeFingerprint'] == R26_RUNTIME:
        return _import_r26_body(context, video, registry, new_binding, declaration)
    _require(declaration in normalized['input'][FIELD], '未审正文复用路径未在准入标准化')
    context.require_active()
    root = Path(context.source_root).resolve()
    path = root / declaration['path']
    _require(path.resolve().is_relative_to(root) and not any(p.is_symlink()
        for p in (path, *path.parents) if p.is_relative_to(root)), '未审正文来源脱离只读目录或经过符号链接')
    capture_bytes = _read_regular(path)
    _require(hashlib.sha256(capture_bytes).hexdigest() == declaration['sha256'], '未审正文来源原字节已改变')
    capture = json.loads(capture_bytes)
    fields = {'profile', 'origin', 'request', 'authorCheckpoint', 'authorSession', 'pending',
              'sourcePacket', 'sourceImportReceipt'}
    _require(isinstance(capture, dict) and set(capture) == fields
             and capture['profile'] == CAPTURE_PROFILE, '未审正文捕获包不完整或含审批内容')
    origin = capture['origin']
    old_binding = {'runId': declaration['fromRunId'], 'executionId': declaration['fromExecutionId'],
        'jobId': context.request['jobId'], 'inputFingerprint': declaration['fromInputFingerprint'],
        'runtimeFingerprint': declaration['fromRuntimeFingerprint'], 'contentBinding': declaration['fromContentBinding']}
    _require(isinstance(origin, dict) and set(origin) == (BINDING_FIELDS - {'contentBinding'}) | {'status', 'quiescent'}
        and all(origin[k] == val for k, val in old_binding.items() if k != 'contentBinding')
        and origin['status'] in {'completed', 'needs_review', 'failed', 'stopped'} and origin['quiescent'] is True,
        '未审正文来源不是同任务已停止的明确旧运行')
    request = capture['request']
    _require(isinstance(request, dict) and set(request) == {'model', 'effort', 'nativeSourceModel',
        'nativeSourceEffort', 'tolerancePercent', 'template'}
        and all(request[k] == context.request.get(k, 10 if k == 'tolerancePercent' else None)
                for k in ('model', 'effort', 'nativeSourceModel', 'nativeSourceEffort', 'tolerancePercent'))
        and request['model'] == 'gpt-6.1-sol' and request['effort'] == 'ultra'
        and request['template'] == data['template']
        and v.sha256(root / data['template']['path']) == data['template']['sha256'],
        '未审正文原模型、强度或模板绑定不同')
    _require(isinstance(new_binding, dict) and set(new_binding) == BINDING_FIELDS
        and new_binding['runId'] == context.run_id and new_binding['executionId'] == context.execution_id
        and new_binding['jobId'] == context.request['jobId']
        and new_binding['inputFingerprint'] == context.request['inputFingerprint']
        and new_binding['runtimeFingerprint'] == context.runtime_identity['runtimeFingerprint']
        and _sha(new_binding['contentBinding']) and new_binding != old_binding,
        '未审正文缺当前独立运行身份')
    _require(capture['sourcePacket'] == registry.packet and native.video_binding(video) == registry.video
        and registry.audit_content_binding() == new_binding['contentBinding'], '未审正文来源与当前完整MP4观察不同')
    old_receipt = capture['sourceImportReceipt']
    native.NativeVideoRegistry(capture['sourcePacket'], registry.file, registry.video_path,
        current_import_binding=old_binding, import_receipt=old_receipt)
    stage, author = capture['authorCheckpoint'], capture['authorSession']
    _require(isinstance(stage, dict) and set(stage) == {'key', 'value'}
        and stage['key'] == declaration['fromCheckpointKey'], '未审正文原作者检查点身份不符')
    value = stage['value']
    _require(isinstance(value, dict) and set(value) == {'binding', 'response', 'responseSha256', 'session', 'classification'}
        and value['classification'] == 'validated_model_output' and value['binding'] == old_binding['contentBinding']
        and value['session'] == declaration['fromSession'] and value['responseSha256'] == v.digest(value['response']),
        '未审正文不是完整原作者输出')
    raw = value['response']
    body = v.body(raw, video['episode'])
    _require(isinstance(author, dict) and set(author) == {'name', 'value'}
        and author['name'] == value['session'], '未审正文缺原作者HTTP session')
    _completed_session(author['value'], raw, declaration)
    source_notes = [f"{r['domain']}，{r['start']}至{r['end']}秒：{r['detail']}"
                    for r in registry.packet['data']['uncertainties']]
    notes = list(dict.fromkeys(source_notes + raw['notes']))
    pending = capture['pending']
    _require(isinstance(pending, dict) and set(pending) == {'profile', 'binding', 'episode', 'body',
        'bodySha256', 'authorNotes', 'repairSessions', 'round', 'passed'}
        and pending['profile'] == 'native-gemini-video-gpt-body-v1'
        and pending['binding'] == old_binding['contentBinding'] and pending['episode'] == video['episode']
        and pending['body'] == body and pending['bodySha256'] == v.digest(body)
        and pending['authorNotes'] == notes and pending['repairSessions'] == []
        and type(pending['round']) is int and pending['round'] == 0 and pending['passed'] is False,
        '未审正文或全部原备注不一致，禁止审批导入或人工补notes')
    receipt = {'profile': PROFILE, 'classification': 'unreviewed_original_video_body',
        'episode': video['episode'], 'sourceRef': declaration['path'], 'captureFileSHA256': declaration['sha256'],
        'originalBinding': old_binding, 'currentBinding': deepcopy(new_binding), 'video': registry.video,
        'sourcePacketSHA256': registry.packet['sha256'], 'sourceImportReceiptSHA256': old_receipt['sha256'],
        'currentSourceImportReceiptSHA256': registry.import_receipt['sha256'],
        'sourceAuthorCheckpointSHA256': v.digest(stage), 'sourceWriterSession': author['name'],
        'sourceWriterRequestHash': author['value']['requestHash'], 'sourceWriterSessionSHA256': v.digest(author),
        'rawResponseSHA256': v.digest(raw), 'bodySHA256': v.digest(body), 'notesSHA256': v.digest(notes),
        'importerCodeSHA256': v.sha256(Path(__file__)),
        'factPass': False, 'approvalImported': False, 'modelCallAdded': False,
        'rawHTTPBytesAvailable': False}
    receipt['sha256'] = v.digest(receipt)
    key = 'native-body-import-' + str(video['episode']) + '-' + v.digest(new_binding)
    existing = context.load_checkpoint(key)
    _require(existing is None or existing == receipt, '未审正文导入收据已改变')
    context.require_active()
    context.checkpoint(key, receipt)
    return body, notes, receipt


def preflight_body_imports(context, new_binding):
    """Validate all declared bodies before any parallel paid stage can start.

    Call after normal prepare/ffprobe. Explicit source imports supply metadata;
    source/MP4 bytes are revalidated here without making a media/model call.
    """
    if FIELD not in context.request['input']:
        return {}
    checked = deepcopy(context.request)
    normalize_declarations(checked, context.source_root)
    from native_observation_import import import_source_registry
    data, root, receipts = context.request['input'], Path(context.source_root).resolve(), {}
    for row in data[FIELD]:
        source = next(item for item in data['nativeObservationImports'] if item['episode'] == row['episode'])
        packet = json.loads(_read_regular(root / source['path']))
        ref = next(item for item in data['videos'] if item['episode'] == row['episode'])
        path = root / ref['path']
        video = {**packet['video'], 'path': str(path)}
        _require(video['sha256'] == ref['sha256'] and path.stat().st_size == video['sizeBytes'],
                 '未审正文预检原MP4输入不符')
        registry = import_source_registry(context, video, new_binding)
        result = import_unreviewed_body(context, video, registry, new_binding)
        _require(result is not None, '明确未审正文声明未完成预检')
        receipts[row['episode']] = result[2]
    return receipts

# Explicit completed original-native-video author reuse from stopped R26.
R26_RUN = 'f0947037c06de63298e62ff05c999586'
R26_RUNTIME = '5209b1a81aa4af9f624777bed63058a20fa25a7e5da485d066be0d3da1c9d6f6'
R26_CAPTURE_PROFILE = 'native-video-unreviewed-gemini-body-capture-v1'
R26_SESSION_FIELDS = {'profile', 'transport', 'executionId', 'clientScope', 'requestHash',
    'status', 'attemptId', 'startedAt', 'inputPreparationSeconds', 'inputBytes',
    'inputVideos', 'inputImages', 'localFramesExtracted', 'httpRequests', 'result',
    'nativeVideoReceipt', 'quiescent', 'httpRequestBodySent', 'completedAt',
    'durationSeconds', 'usage', 'turnMetrics', 'cumulativeDurationSeconds',
    'cumulativeDurationComplete', 'errorCode', 'lastError'}
R26_METRIC_FIELDS = {'attemptId', 'transport', 'startedAt', 'completedAt', 'durationSeconds',
    'inputPreparationSeconds', 'httpAndParseSeconds', 'status', 'errorCode', 'httpRequests',
    'inputBytes', 'inputVideos', 'inputImages', 'usage', 'nativeVideoReceipt', 'nativeDiagnostics'}


def _normalize_r26_row(request, row, source_root):
    _require(native.enabled(request) and request.get('originalNativeAllGemini') is True
        and request.get('model') == native.SOURCE_MODEL
        and request.get('effort') == native.SOURCE_EFFORT, 'R26待审作者复用仅接受精确全Gemini原文角色')
    _require(isinstance(row, dict) and set(row) == DECLARATION_FIELDS
        and row['fromRunId'] == R26_RUN and row['fromRuntimeFingerprint'] == R26_RUNTIME
        and type(row['episode']) is int and row['episode'] in request['input']['expectedEpisodes']
        and re.fullmatch(r'native-gemini-author-' + str(row['episode']) + r'-http-[0-2]', str(row['fromSession']))
        and re.fullmatch(r'native-stage-[a-f0-9]{64}', str(row['fromCheckpointKey'])),
        'R26复用只接受本轮确切完成的Gemini原片作者检查点')
    for key in ('sha256', 'fromInputFingerprint', 'fromRuntimeFingerprint', 'fromContentBinding'):
        _require(_sha(row[key]), 'R26捕获缺SHA声明')
    _require(isinstance(row['fromExecutionId'], str) and row['fromExecutionId'].strip(), 'R26缺原执行身份')
    from run_store import source_path
    row['path'] = source_path(row['path'], Path(source_root))


def read_r26_capture(context, declaration, video, new_binding, *, require_lengths):
    """Read exact captured model output; notes can survive a rejected body length."""
    _require(declaration['fromRunId'] == R26_RUN
        and declaration['fromRuntimeFingerprint'] == R26_RUNTIME, '仅兼容明确R26捕获，不接受推测来源')
    root = Path(context.source_root).resolve()
    path = root / declaration['path']
    _require(path.resolve().is_relative_to(root) and not any(p.is_symlink()
        for p in (path, *path.parents) if p.is_relative_to(root)), 'R26捕获越界或符号链接')
    raw_bytes = _read_regular(path)
    _require(hashlib.sha256(raw_bytes).hexdigest() == declaration['sha256'], 'R26捕获原字节SHA变化')
    capture = json.loads(raw_bytes)
    fields = {'profile', 'origin', 'request', 'authorCheckpoint', 'authorSession',
        'historicalNotesCheckpoint', 'pending', 'sourcePacket', 'sourceImportReceipt'}
    _require(isinstance(capture, dict) and set(capture) == fields
        and capture['profile'] == R26_CAPTURE_PROFILE, 'R26捕获包缺完整原阶段或含额外审批输入')
    old_binding = {'runId': declaration['fromRunId'], 'executionId': declaration['fromExecutionId'],
        'jobId': context.request['jobId'], 'inputFingerprint': declaration['fromInputFingerprint'],
        'runtimeFingerprint': declaration['fromRuntimeFingerprint'], 'contentBinding': declaration['fromContentBinding']}
    origin = capture['origin']
    _require(isinstance(origin, dict) and set(origin) == BINDING_FIELDS | {'status', 'quiescent'}
        and all(origin[key] == value for key, value in old_binding.items())
        and origin['status'] == 'needs_review' and origin['quiescent'] is True,
        'R26原运行必须同job真实needs_review并已静止')
    request = capture['request']
    _require(isinstance(request, dict) and set(request) == {'model', 'effort', 'nativeSourceModel', 'nativeSourceEffort', 'tolerancePercent', 'template'}
        and all(request[key] == context.request.get(key, 10 if key == 'tolerancePercent' else None)
            for key in ('model', 'effort', 'nativeSourceModel', 'nativeSourceEffort', 'tolerancePercent'))
        and request['model'] == native.SOURCE_MODEL and request['effort'] == native.SOURCE_EFFORT
        and request['template'] == context.request['input']['template']
        and v.sha256(root / request['template']['path']) == request['template']['sha256'],
        'R26原Gemini模型、强度、模板或净字数契约不符')
    source_rows = [row for row in context.request['input']['nativeObservationImports']
        if row['episode'] == video['episode']]
    _require(len(source_rows) == 1, 'R26捕获缺同集明确未审原视频来源')
    source_row = source_rows[0]; source_path = root / source_row['path']
    _require(source_path.resolve().is_relative_to(root) and not any(p.is_symlink()
        for p in (source_path, *source_path.parents) if p.is_relative_to(root))
        and v.sha256(source_path) == source_row['sha256']
        and json.loads(_read_regular(source_path)) == capture['sourcePacket']
        and capture['sourceImportReceipt']['sourceRef'] == source_row['path'],
        'R26捕获来源须对应本轮声明的实际只读source packet原字节')
    registry = native.NativeVideoRegistry(capture['sourcePacket'], source_path,
        Path(video['path']), current_import_binding=old_binding, import_receipt=capture['sourceImportReceipt'])
    _require(registry.video == native.video_binding(video) and registry.audit_content_binding() == old_binding['contentBinding'],
        'R26来源观察与完整原MP4绑定不同')
    stage = capture['authorCheckpoint']
    _require(set(stage) == {'key', 'value'} and stage['key'] == declaration['fromCheckpointKey'], 'R26作者检查点身份不同')
    value = stage['value']
    _require(set(value) == {'binding', 'response', 'responseSha256', 'nativeVideoReceipt', 'session', 'classification'}
        and value['binding'] == old_binding['contentBinding'] and value['session'] == declaration['fromSession']
        and value['classification'] == 'validated_model_output' and value['responseSha256'] == v.digest(value['response']),
        'R26作者不是原生视频完成待审JSON')
    raw = value['response']; body = v.body(raw, video['episode'])
    receipt = native.validate_call(value['nativeVideoReceipt'], video)
    _require(receipt['resultSHA256'] == v.digest(raw), 'R26作者原片调用结果绑定不同')
    session_row = capture['authorSession']
    _require(set(session_row) == {'name', 'value'} and session_row['name'] == value['session'], 'R26缺完整原作者session')
    session = session_row['value']
    _require(isinstance(session, dict) and set(session) <= R26_SESSION_FIELDS
        and session['profile'] == 'native-gemini-original-video-v1' and session['transport'] == 'gemini-native-video'
        and session['status'] == 'completed' and session['executionId'] == old_binding['executionId']
        and session['quiescent'] is True and session['httpRequests'] == 1 and session['httpRequestBodySent'] is True
        and session.get('errorCode') is None and session.get('lastError') is None
        and session['inputVideos'] == 1 and session['inputImages'] == session['localFramesExtracted'] == 0
        and session['result'] == raw and session['nativeVideoReceipt'] == receipt
        and session['attemptId'] == receipt['callId'] and session['requestHash'] == v.digest({
            'profile': 'native-gemini-original-video-v1', 'executionId': old_binding['executionId'],
            'requestSHA256': receipt['requestSHA256']})
        and all(isinstance(session.get(key), str) and session[key] for key in ('startedAt', 'completedAt'))
        and type(session['inputBytes']) is int and session['inputBytes'] > 0
        and session['cumulativeDurationComplete'] is True and type(session['durationSeconds']) in (int, float)
        and math.isfinite(session['durationSeconds']) and session['durationSeconds'] >= 0
        and session['cumulativeDurationSeconds'] == session['durationSeconds'],
        'R26作者原片HTTP未完整完成或收据不符；禁止复用取消结果')
    metrics = session['turnMetrics']
    _require(isinstance(metrics, list) and len(metrics) == 1 and isinstance(metrics[0], dict)
        and set(metrics[0]) <= R26_METRIC_FIELDS
        and all(metrics[0].get(key) == session[key] for key in ('attemptId', 'transport', 'startedAt',
            'completedAt', 'durationSeconds', 'status', 'httpRequests', 'inputBytes', 'inputVideos', 'inputImages', 'nativeVideoReceipt'))
        and metrics[0].get('errorCode') is None, 'R26完成原作者阶段计时/收据不同')
    historical = capture['historicalNotesCheckpoint']
    _require(set(historical) == {'key', 'value'} and historical['key'] == f"native-historical-notes-{video['episode']}",
        'R26历史备注检查点不是原记录')
    historical_value = historical['value']
    _require(set(historical_value) == {'binding', 'notes', 'notesSha256', 'receipts', 'bodyImported', 'approvalImported'}
        and historical_value['binding'] == old_binding and historical_value['bodyImported'] is False
        and historical_value['approvalImported'] is False and historical_value['notesSha256'] == v.digest(historical_value['notes'])
        and isinstance(historical_value['notes'], list) and all(isinstance(x, str) for x in historical_value['notes']),
        'R26全部历史备注原字符串/来源摘要不同')
    _validate_r26_history(context, historical_value, video, old_binding)
    source_notes = [f"{row['domain']}，{row['start']}至{row['end']}秒：{row['detail']}"
        for row in registry.packet['data']['uncertainties']]
    notes = list(dict.fromkeys(source_notes + historical_value['notes'] + raw['notes']))
    pending = capture['pending']
    if pending is not None:
        _require(isinstance(pending, dict) and set(pending) == {'profile', 'binding', 'episode', 'body',
            'bodySha256', 'authorNotes', 'repairSessions', 'round', 'passed'}
            and pending.get('profile') == 'native-gemini-original-video-body-v1'
            and pending.get('episode') == video['episode']
            and pending.get('binding') == old_binding['contentBinding'] and pending.get('body') == body
            and pending.get('bodySha256') == v.digest(body) and pending.get('authorNotes') == notes
            and pending.get('passed') is False and pending.get('repairSessions') == [] and pending.get('round') == 0,
            'R26原pending改变或含事实通过/修订，禁止导入')
    if require_lengths:
        _require(pending is not None and not v.length_issues(body, context.request.get('tolerancePercent', 10)),
            'R26未审body复用必须三档净字数全部合法且存在真实pending')
    _require(isinstance(new_binding, dict) and set(new_binding) == BINDING_FIELDS
        and new_binding['runId'] == context.run_id and new_binding['executionId'] == context.execution_id
        and new_binding['jobId'] == context.request['jobId']
        and new_binding['inputFingerprint'] == context.request['inputFingerprint']
        and new_binding['runtimeFingerprint'] == context.runtime_identity['runtimeFingerprint']
        and _sha(new_binding['contentBinding']) and new_binding != old_binding,
        'R26复用缺当前同job独立新执行身份')
    evidence_receipt = {'profile': PROFILE, 'classification': 'unreviewed_original_video_body',
        'episode': video['episode'], 'sourceRef': declaration['path'], 'captureFileSHA256': declaration['sha256'],
        'originalBinding': old_binding, 'currentBinding': deepcopy(new_binding), 'video': registry.video,
        'sourcePacketSHA256': registry.packet['sha256'], 'sourceImportReceiptSHA256': capture['sourceImportReceipt']['sha256'],
        'sourceAuthorCheckpointSHA256': v.digest(stage), 'sourceWriterSession': session_row['name'],
        'sourceWriterRequestHash': session['requestHash'], 'sourceWriterSessionSHA256': v.digest(session_row),
        'rawResponseSHA256': v.digest(raw), 'bodySHA256': v.digest(body), 'notesSHA256': v.digest(notes),
        'importerCodeSHA256': v.sha256(Path(__file__)), 'factPass': False, 'approvalImported': False,
        'modelCallAdded': False, 'rawHTTPBytesAvailable': False}
    evidence_receipt['sha256'] = v.digest(evidence_receipt)
    return body, notes, evidence_receipt


def _validate_r26_history(context, historical, video, binding):
    """Revalidate exact captured note imports, never trust a self-hashed note list."""
    from types import SimpleNamespace
    import native_historical_notes as note_import
    root, declarations = Path(context.source_root).resolve(), []
    _require(isinstance(historical['receipts'], list), 'R26历史备注缺真实来源收据')
    for receipt in historical['receipts']:
        _require(isinstance(receipt, dict) and receipt.get('currentBinding') == binding
            and receipt.get('originalBinding', {}).get('runtimeFingerprint') != R26_RUNTIME
            and receipt.get('bodyImported') is False and receipt.get('approvalImported') is False,
            'R26历史备注来源须为本轮之前的真实note-only导入')
        capture = json.loads(_read_regular(root / receipt['sourceRef']))
        original = receipt['originalBinding']
        declarations.append({'episode': video['episode'], 'path': receipt['sourceRef'],
            'sha256': receipt['captureFileSHA256'], 'fromRunId': original['runId'],
            'fromExecutionId': original['executionId'], 'fromInputFingerprint': original['inputFingerprint'],
            'fromRuntimeFingerprint': original['runtimeFingerprint'], 'fromContentBinding': original['contentBinding'],
            'fromCheckpointKey': capture['pendingCheckpoint']['key']})
    if not declarations:
        _require(historical['notes'] == [], 'R26无历史来源时不得补造notes')
        return
    request = {**context.request, 'input': {'expectedEpisodes': [video['episode']],
        note_import.FIELD: declarations}}
    proxy = SimpleNamespace(request=request, source_root=context.source_root,
        require_active=context.require_active)
    notes, receipts = note_import.load_notes(proxy, video, binding)
    _require(notes == historical['notes'] and receipts == historical['receipts'],
        'R26历史备注或导入收据与只读原来源字符串不同')


def _import_r26_body(context, video, registry, new_binding, declaration):
    body, notes, receipt = read_r26_capture(context, declaration, video, new_binding, require_lengths=True)
    _require(receipt['sourcePacketSHA256'] == registry.packet['sha256']
        and registry.audit_content_binding() == new_binding['contentBinding'], 'R26正文与本轮未审来源绑定不同')
    receipt['currentSourceImportReceiptSHA256'] = registry.import_receipt['sha256']
    receipt['sha256'] = v.digest({key: value for key, value in receipt.items() if key != 'sha256'})
    key = 'native-body-import-' + str(video['episode']) + '-' + v.digest(new_binding)
    previous = context.load_checkpoint(key)
    _require(previous is None or previous == receipt, 'R26待审body导入收据改变')
    context.require_active(); context.checkpoint(key, receipt)
    return body, notes, receipt
