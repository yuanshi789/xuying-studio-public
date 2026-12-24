"""Explicit original-video model observations; source binding is not fact approval.

This module never reads frames, runs OCR/ASR, changes legacy evidence kinds,
or approves a draft from an extraction response. Native audits must bind a
different actual video call and the exact current body and author notes.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
import re

from original_decisions_protocol import AUDIT_AREAS, entity_mentioned, row_schema
import note_reconciliation as notes_protocol
import validation as v

FLAG = 'originalNativeVideoEvidence'
PROFILE = 'native-video-observations-v1'
SOURCE_MODEL = 'gemini-3.1-pro-low'
SOURCE_EFFORT = 'provider_default'
MEDIA_PROFILE = 'native-video-fps2-high-v1'
GPT_DESKTOP_PROFILE = 'original-gpt-media-desktop-v1'
GPT_MEDIA_PROFILE = 'gpt-local-frames-asr-v1'
FLASH_DESKTOP_PROFILE = 'original-gemini-flash-desktop-v1'
GEMINI_WRITER_PROFILE = 'original-gemini-flash-writer-v1'
GEMINI4_WRITER_PROFILE = 'original-gemini-4-writer-v1'
GEMINI_WRITER_PROFILES = frozenset((GEMINI_WRITER_PROFILE, GEMINI4_WRITER_PROFILE))
GEMINI38_REPLACEMENT_PROFILE = 'replacement-gemini-3.8-writer-v1'
# Kept for truthful replay of the undeployed/previous Gemini 4 replacement
# contract.  New replacement requests must use the 3.8 profile above.
GEMINI4_REPLACEMENT_PROFILE = 'replacement-gemini-4-writer-v1'
GEMINI_REPLACEMENT_PROFILES = frozenset((GEMINI38_REPLACEMENT_PROFILE,
    GEMINI4_REPLACEMENT_PROFILE))
FLASH_SOURCE_MODEL = 'gemini-3.8-flash-high'
# Current provider model for new Gemini video-read/write requests.  Keep the
# 3.8 value above as a historical model identifier: stored receipts must never
# be relabelled when the active provider model changes.
GEMINI4_SOURCE_MODEL = 'gemini-4-argon-high'
GEMINI_SOURCE_MODELS = frozenset((FLASH_SOURCE_MODEL, GEMINI4_SOURCE_MODEL))
MODEL_TRANSITION = {'fromModel': FLASH_SOURCE_MODEL, 'toModel': GEMINI4_SOURCE_MODEL,
    'reason': 'user_requested_model_probe_v1'}
IMPORT_COMPATIBLE_SOURCE_SHA256 = 'ca37261ab5ba338a11ca876a6a0eb616d7a5ff3687c3f2ad6dcea053cb3096e3'
# Existing receipts were stamped by the previous validator; this hash is read-only replay compatibility.
HISTORICAL_VALIDATOR_SOURCE_SHA256 = '451fe534eadc1760ac9522f8ac2c7145d3f580ad0381b83f282b0d3af66aaa3e'
PROVIDER = 'https://sub2.xlbby.com'
HISTORICAL_PROVIDERS = frozenset(('https://sub2.jubaohuyuxlb.com', PROVIDER))
LEGACY_PROVIDERS = HISTORICAL_PROVIDERS
SOURCE_NOTICE = ('本材料由Gemini直接读取本集原MP4生成，属于未审模型观察，'
    '不是原字幕文件、ASR、截图或事实审批。未知姓名、发话人、动作与因果须保留未知；'
    '最终独审另以本集原视频和当前稿重新核查全部七域及全部备注。')


def desktop_gpt_source_enabled(request):
    """Admit the new source role only through its explicit closed profile."""
    if request.get('nativeWorkflowProfile') != GPT_DESKTOP_PROFILE:
        return False
    expected = {'kind': 'original', 'desktopAgentWorkflow': 'desktop-agent-v1',
        'model': 'gpt-6.1-sol', 'effort': 'max',
        'originalNativeVideoEvidence': True, 'originalNativeAllGemini': False,
        'originalNativeOnePass': False, 'nativeSourceModel': 'gpt-6.1-sol',
        'nativeSourceEffort': 'max', 'nativeVideoMediaProfile': GPT_MEDIA_PROFILE}
    if any(type(request.get(key)) is not type(value) or request.get(key) != value
           for key, value in expected.items()):
        raise ValueError('GPT桌面原文来源须显式新工作流、gpt-6.1-sol/max及本地PNG/ASR媒体配置')
    return True


def desktop_gemini_writer_enabled(request):
    """Keep all-Gemini writing an explicit new contract, never a GPT fallback."""
    if request.get('nativeWorkflowProfile') not in GEMINI_WRITER_PROFILES:
        return False
    source_model = request.get('nativeSourceModel')
    expected = {'kind': 'original', 'desktopAgentWorkflow': 'desktop-agent-v1',
        'model': source_model, 'effort': SOURCE_EFFORT,
        'originalNativeVideoEvidence': True, 'originalNativeAllGemini': True,
        'originalNativeOnePass': False, 'nativeSourceModel': source_model,
        'nativeSourceEffort': SOURCE_EFFORT, 'nativeVideoMediaProfile': MEDIA_PROFILE,
        'actualEngine': 'gemini-native'}
    profile_model = (GEMINI4_SOURCE_MODEL if request['nativeWorkflowProfile'] == GEMINI4_WRITER_PROFILE
        else FLASH_SOURCE_MODEL)
    if source_model != profile_model:
        raise ValueError('Gemini写作视频模型不在已支持的原生接口中')
    if any(type(request.get(key)) is not type(value) or request.get(key) != value
           for key, value in expected.items()):
        raise ValueError('Gemini写作须显式匹配工作流、完整MP4及全部Gemini/provider_default角色')
    if request.get('nativeGatewayTransportRoute') not in ('direct_https', 'http_proxy'):
        raise ValueError('Gemini写作须显式冻结原生网关路由')
    desktop_model_transition(request)
    return True


def desktop_gemini_replacement_enabled(request):
    """Admit only the explicit Gemini text replacement profiles.

    Replacement is text-only: the canonical inputs and rule mapping remain
    owned by the replacement workflow, while every model call is sent through
    the native Gemini gateway.  The profile determines the model so a caller
    cannot silently relabel a historical Gemini 4 run as Gemini 3.8.
    """
    profile = request.get('nativeWorkflowProfile')
    if profile not in GEMINI_REPLACEMENT_PROFILES:
        return False
    profile_model = (GEMINI4_SOURCE_MODEL if profile == GEMINI4_REPLACEMENT_PROFILE
        else FLASH_SOURCE_MODEL)
    expected = {'kind': 'replacement',
        'model': profile_model, 'effort': SOURCE_EFFORT,
        'originalNativeVideoEvidence': False, 'originalNativeAllGemini': False,
        'actualEngine': 'gemini-native'}
    if request.get('nativeGatewayTransportRoute') not in ('direct_https', 'http_proxy'):
        raise ValueError('Gemini替换须显式冻结原生网关路由')
    if any(type(request.get(key)) is not type(value) or request.get(key) != value
           for key, value in expected.items()):
        raise ValueError('Gemini替换须显式匹配模型、provider_default和原生执行引擎')
    return True


def desktop_model_transition(request):
    """An explicit 3.8-to-4 continuation, never permission to relabel a receipt."""
    if 'modelTransition' not in request:
        return None
    transition = request['modelTransition']
    if (not isinstance(transition, dict) or transition != MODEL_TRANSITION
            or set(transition) != set(MODEL_TRANSITION)
            or request.get('nativeWorkflowProfile') != GEMINI4_WRITER_PROFILE
            or request.get('model') != GEMINI4_SOURCE_MODEL
            or request.get('nativeSourceModel') != GEMINI4_SOURCE_MODEL):
        raise ValueError('模型切换必须显式绑定3.8历史来源与Gemini4后续执行')
    return deepcopy(transition)


def desktop_content_request(request):
    """Use the historical content identity only for a declared continuation."""
    if desktop_model_transition(request) is None:
        return request
    historical = deepcopy(request)
    historical.update(model=FLASH_SOURCE_MODEL, nativeSourceModel=FLASH_SOURCE_MODEL,
        nativeWorkflowProfile=GEMINI_WRITER_PROFILE)
    historical.pop('modelTransition')
    return historical


def desktop_execution_compatible(previous, current):
    keys = ('nativeWorkflowProfile', 'nativeSourceModel', 'nativeSourceEffort',
        'nativeVideoMediaProfile', 'model', 'effort')
    if all(previous.get(key) == current.get(key) for key in keys):
        return True
    if desktop_model_transition(current) is None:
        return False
    historical = desktop_content_request(current)
    return all(previous.get(key) == historical.get(key) for key in keys)


def desktop_flash_source_enabled(request):
    """Only closed Flash profiles; never replace the Pro default."""
    if desktop_gemini_writer_enabled(request):
        return True
    if request.get('nativeWorkflowProfile') != FLASH_DESKTOP_PROFILE:
        return False
    source_model = request.get('nativeSourceModel')
    if source_model not in GEMINI_SOURCE_MODELS:
        raise ValueError('Gemini视频来源模型不在已支持的原生接口中')
    expected = {'kind': 'original', 'desktopAgentWorkflow': 'desktop-agent-v1',
        'model': 'gpt-6.1-sol', 'effort': 'max', 'originalNativeVideoEvidence': True,
        'originalNativeAllGemini': False, 'originalNativeOnePass': False,
        'nativeSourceModel': source_model, 'nativeSourceEffort': SOURCE_EFFORT,
        'nativeVideoMediaProfile': MEDIA_PROFILE}
    if any(type(request.get(key)) is not type(value) or request.get(key) != value
           for key, value in expected.items()):
        raise ValueError('Flash桌面原文来源须显式新工作流、完整MP4及Gemini Flash/provider_default、GPT/max写作配置')
    return True


def native_media_profile(request):
    """An explicit requested video profile, never proof of provider sampling."""
    if desktop_gpt_source_enabled(request):
        return GPT_MEDIA_PROFILE
    if desktop_flash_source_enabled(request):
        return MEDIA_PROFILE
    if 'nativeVideoMediaProfile' not in request:
        return None
    one_pass = False
    if request.get('desktopAgentWorkflow') == 'desktop-agent-v1':
        from desktop_agent_workflow import enabled as desktop_enabled
        one_pass = desktop_enabled(request)
    elif request.get('originalNativeOnePass') is True:
        from original_native_one_pass_workflow import enabled as one_pass_enabled
        one_pass = one_pass_enabled(request) is True
    all_gemini_roles = (request.get('originalNativeAllGemini') is True
        and request.get('model') == SOURCE_MODEL
        and request.get('effort') == SOURCE_EFFORT)
    if (type(request['nativeVideoMediaProfile']) is not str
            or request['nativeVideoMediaProfile'] != MEDIA_PROFILE
            or request.get('kind') != 'original'
            or request.get('originalNativeVideoEvidence') is not True
            or not (all_gemini_roles or one_pass)
            or request.get('nativeSourceModel') != SOURCE_MODEL
            or request.get('nativeSourceEffort') != SOURCE_EFFORT):
        raise ValueError('nativeVideoMediaProfile仅接受显式全Gemini原文的native-video-fps2-high-v1')
    return MEDIA_PROFILE


def native_media_requested_parameters(request):
    profile = native_media_profile(request)
    if profile is None or profile == GPT_MEDIA_PROFILE:
        return None
    return {'videoMetadata': {'fps': 2},
            'mediaResolution': {'level': 'MEDIA_RESOLUTION_HIGH'}}


def enabled(request):
    value = request.get(FLAG, False)
    all_gemini = request.get('originalNativeAllGemini', False)
    if type(value) is not bool or (value and request.get('kind') != 'original'):
        raise ValueError(FLAG + '须为布尔值且仅适用于原文')
    if type(all_gemini) is not bool or (all_gemini and not value):
        raise ValueError('originalNativeAllGemini须为布尔值且仅适用于显式原视频模式')
    if value:
        gpt_desktop = desktop_gpt_source_enabled(request)
        flash_desktop = desktop_flash_source_enabled(request)
        if all_gemini:
            if not desktop_gemini_writer_enabled(request) and (request.get('model') != SOURCE_MODEL or request.get('effort') != SOURCE_EFFORT):
                raise ValueError('全Gemini原视频模式正文须使用精确Gemini模型与provider_default')
        elif request.get('model') not in {'gpt-6.1-sol', 'gpt-6-astra'}:
            raise ValueError('原视频模式正文须由已支持的GPT模型生成')
        if not gpt_desktop and not flash_desktop and (request.get('nativeSourceModel') != SOURCE_MODEL
                or request.get('nativeSourceEffort') != SOURCE_EFFORT):
            raise ValueError('原视频来源角色须使用已验接口的精确Gemini模型与实际provider_default')
        old = ('originalDesktopOCR', 'originalDesktopPromptCompact', 'originalDesktopDenseAuto',
            'originalBoundedDirectAuthor', 'originalBoundedDirectReview', 'originalBoundedParallelAuthor',
            'originalDomainReviewParallel', 'originalNativeFramePresentation',
            'originalSubtitleStripNavigation', 'originalDraftAhead', 'originalJointAuthor')
        if any(request.get(name, False) is not False for name in old):
            raise ValueError('原视频模式不能混用抽帧、OCR、旧图片作者/独审或旧会话预取')
    native_media_profile(request)
    return value


def _duration(value):
    value = value['durationSeconds'] if isinstance(value, dict) else value
    _require(type(value) in (int, float) and math.isfinite(value) and value > 0,
        '原视频动态契约须有真实正数durationSeconds')
    return value


def _bounded_times(contract, duration):
    """Advertise existing media bounds to the model; never change its output."""
    result = deepcopy(contract)
    def visit(value):
        if isinstance(value, dict):
            for name, child in value.get('properties', {}).items():
                if name in {'start', 'end'} and child.get('type') == 'number':
                    child.update(minimum=0, maximum=duration,
                        description=f'本集原文件媒体播放位置，0起秒，必须在0至{duration}秒；不是画面时钟或剧情时间。')
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
    visit(result)
    return result


def source_schema(video=None):
    span = {'start': v.NUMBER, 'end': v.NUMBER}
    evidence = v.obj({**span, 'channel': {'type': 'string',
        'enum': ['visible_text', 'speech', 'visual_role', 'uncertain']}, 'text': v.TEXT})
    result = v.obj({'episode': v.INTEGER,
        'persons': v.arr(v.obj({'id': {**v.TEXT, 'description': '本集唯一人物编号；其他关联只使用登记的此id。'},
            'name': {**v.TEXT, 'description': 'nameStatus=unknown时必须为空字符串；不能写Unknown、unknown、未知或角色描述。'},
            'nameStatus': {'type': 'string', 'enum': ['visible_spelling', 'spoken_only', 'unknown'],
                'description': 'visible_spelling须可见原字引文含name；spoken_only须真实语音依据；未确认原字为unknown且name为空。'},
            'description': v.TEXT, 'nameEvidence': v.arr(evidence)})),
        'transcript': v.arr(v.obj({'id': v.TEXT, **span, 'speakerId': v.TEXT,
            'mode': {'type': 'string', 'enum': ['dialogue', 'narration', 'inner_voice', 'uncertain']},
            'text': v.TEXT})),
        'observations': v.arr(v.obj({'id': v.TEXT, **span,
            'mode': {'type': 'string', 'enum': ['present', 'flashback', 'imagined', 'uncertain']},
            'subjects': v.arr(v.TEXT), 'text': v.TEXT, 'speechIds': v.arr(v.TEXT)})),
        'uncertainties': v.arr(v.obj({**span,
            'domain': {'type': 'string', 'enum': list(AUDIT_AREAS)}, 'detail': v.TEXT}))})
    return result if video is None else _bounded_times(result, _duration(video))


def _require(value, message):
    if not value:
        raise v.InvalidOutput(message)


def _sha(value):
    return isinstance(value, str) and re.fullmatch('[a-f0-9]{64}', value) is not None


def _span(row, duration, where=''):
    _require(all(type(row[key]) in (int, float) and math.isfinite(row[key]) for key in ('start', 'end'))
        and 0 <= row['start'] <= row['end'] <= duration,
        f"原视频时段无效 {where}: start={row.get('start')}, end={row.get('end')}, durationSeconds={duration}; 规则0<=start<=end<=durationSeconds，须重读原片定位，不截断或换算剧情时间")


def source_contract_feedback(value, duration):
    """Locate actual rejected fields; metadata diagnostics cannot repair facts."""
    duration = _duration(duration)
    violations = []
    def visit(row, path):
        if isinstance(row, dict):
            if 'start' in row and 'end' in row:
                start, end = row['start'], row['end']
                if (type(start) not in (int, float) or type(end) not in (int, float)
                        or not math.isfinite(start) or not math.isfinite(end)
                        or not 0 <= start <= end <= duration):
                    violations.append({'path': path, 'rule': '0<=start<=end<=durationSeconds',
                        'start': start, 'end': end, 'durationSeconds': duration})
            if row.get('nameStatus') == 'unknown' and row.get('name'):
                violations.append({'path': path + '/name', 'rule': 'nameStatus=unknown => name必须为空字符串',
                    'actual': row['name']})
            for key, child in row.items():
                visit(child, path + '/' + key)
        elif isinstance(row, list):
            for index, child in enumerate(row):
                visit(child, path + '/' + str(index))
    visit(value, '')
    if isinstance(value, dict) and isinstance(value.get('persons'), list) and isinstance(value.get('transcript'), list):
        person_ids = [row['id'] for row in value['persons']]
        speech_ids = [row['id'] for row in value['transcript']]
        for index, row in enumerate(value['transcript']):
            if row['speakerId'] and row['speakerId'] not in person_ids:
                violations.append({'path': f'/transcript/{index}/speakerId',
                    'rule': 'speakerId只允许本集persons.id；不明发话者必须为空字符串，不能写unknown',
                    'actual': row['speakerId'], 'allowedPersonIds': person_ids})
        for index, row in enumerate(value.get('observations', [])):
            for field, allowed in (('subjects', person_ids), ('speechIds', speech_ids)):
                if len(set(row[field])) != len(row[field]) or not set(row[field]) <= set(allowed):
                    violations.append({'path': f'/observations/{index}/{field}',
                        'rule': '只能引用本集已登记编号且不得重复', 'actual': row[field], 'allowedIds': allowed})
    return violations


def video_binding(video):
    result = {name: video[name] for name in ('episode', 'sha256', 'sizeBytes', 'durationSeconds')}
    _require(type(result['episode']) is int and result['episode'] > 0 and _sha(result['sha256'])
        and type(result['sizeBytes']) is int and result['sizeBytes'] > 0
        and type(result['durationSeconds']) in (int, float)
        and math.isfinite(result['durationSeconds']) and result['durationSeconds'] > 0,
        '原视频SHA、大小、集号或时长绑定无效')
    return result


def validate_source(value, video):
    v.conform(value, source_schema())
    source = video_binding(video)
    _require(value['episode'] == source['episode'], 'Gemini观察集号与原视频不同')
    duration = source['durationSeconds']
    feedback = source_contract_feedback(value, duration)
    _require(not feedback, '原视频字段校验失败，须重新读取本集原片修正，不能clamp或推测：'
        + json.dumps(feedback, ensure_ascii=False, separators=(',', ':')))
    persons, speech = {}, set()
    for row in value['persons']:
        _require(row['id'].strip() and row['id'] not in persons and row['description'].strip(),
            '人物本集编号重复、为空或缺少画面身份描述')
        persons[row['id']] = row
        _require(row['name'] == row['name'].strip(), '人物姓名含无依据的前后空白')
        for item in row['nameEvidence']:
            _span(item, duration)
            _require(item['text'].strip(), '人物原证文字为空')
        if row['nameStatus'] == 'visible_spelling':
            _require(row['name'] and any(item['channel'] == 'visible_text'
                and row['name'] in item['text'] for item in row['nameEvidence']),
                '姓名原字已见结论必须定位可见原文字，而非只凭语音')
        if row['nameStatus'] == 'spoken_only':
            _require(row['name'] and any(item['channel'] == 'speech' for item in row['nameEvidence']),
                '仅听到称谓必须保留原语音观察来源')
        if row['nameStatus'] == 'unknown':
            _require(not row['name'], '未确认姓名不能用猜测原字填写姓名字段')
    for row in value['transcript']:
        _span(row, duration)
        _require(row['id'].strip() and row['id'] not in speech and row['text'].strip(),
            '语音观察编号重复、为空或正文为空')
        speech.add(row['id'])
        _require(not row['speakerId'] or row['speakerId'] in persons, '语音观察绑定未登记的人物')
    ids = set()
    for row in value['observations']:
        _span(row, duration)
        _require(row['id'].strip() and row['id'] not in ids and row['text'].strip(),
            '画面观察编号重复、为空或正文为空')
        ids.add(row['id'])
        _require(len(set(row['subjects'])) == len(row['subjects']) and all(x in persons for x in row['subjects']),
            '画面主体重复或不属于本集已登记人物')
        _require(len(set(row['speechIds'])) == len(row['speechIds']) and all(x in speech for x in row['speechIds']),
            '画面观察引用未登记或重复的语音观察')
    _require(value['observations'], '原视频来源缺画面剧情观察')
    for row in value['uncertainties']:
        _span(row, duration)
        _require(row['detail'].strip(), '原视频未知项不得为空')
    return deepcopy(value)


def provider_matches_bound_session(flow, run_id, session_name, receipt, *, run):
    """Check a receipt from an already authenticated run/session without rewriting it.

    Callers must resolve the run through their existing ancestor or source-input
    ownership checks. Old origins are readable only across both run and execution
    boundaries, never from a receipt-supplied claim of historical status.
    """
    current_run = flow.ctx.run_id
    current_execution = flow.ctx.execution_id
    if (not isinstance(run, dict) or not isinstance(receipt, dict)
            or not isinstance(session_name, str)
            or any(not isinstance(value, str) or re.fullmatch('[a-f0-9]{32}', value) is None
                for value in (current_run, current_execution, run_id, run.get('executionId')))
            or run.get('runId') != run_id):
        return False
    source = run.get('sessions', {}).get(session_name)
    if not isinstance(source, dict) or source.get('executionId') != run['executionId']:
        return False
    receipt_key = {'gemini-native-video': 'nativeVideoReceipt',
        'gemini-native-text': 'nativeTextReceipt'}.get(source.get('transport'))
    if receipt_key is None or source.get(receipt_key) != receipt:
        return False
    if run_id == current_run:
        return run['executionId'] == current_execution and receipt.get('provider') == PROVIDER
    return (run['executionId'] != current_execution and isinstance(receipt.get('provider'), str)
        and receipt['provider'] in HISTORICAL_PROVIDERS)


def validate_call(call, video, *, source_model=SOURCE_MODEL):
    """Validate a current call; historical providers cannot bind new output."""
    return _validate_call(call, video, source_model=source_model, providers=(PROVIDER,))


def validate_historical_call(call, video, *, source_model=SOURCE_MODEL):
    """Read an existing receipt without rewriting its provider, hashes or status."""
    return _validate_call(call, video, source_model=source_model, providers=HISTORICAL_PROVIDERS)


def _validate_call(call, video, *, source_model, providers):
    _require(source_model in (SOURCE_MODEL, *GEMINI_SOURCE_MODELS), '原视频回执来源模型不受支持')
    source = video_binding(video)
    required = ('callId', 'requestSHA256', 'responseSHA256', 'resultSHA256', 'videoSHA256', 'videoBytes',
        'model', 'effort', 'provider', 'finishReason', 'candidateCount', 'status')
    _require(isinstance(call, dict) and all(name in call for name in required), '缺真实原视频模型调用回执')
    _require(isinstance(call['callId'], str) and call['callId'].strip()
        and _sha(call['requestSHA256']) and _sha(call['responseSHA256']) and _sha(call['resultSHA256'])
        and call['videoSHA256'] == source['sha256'] and type(call['videoBytes']) is int
        and call['videoBytes'] == source['sizeBytes']
        and call.get('videoIncluded') is True and type(call.get('episode')) is int
        and call.get('episode') == source['episode']
        and type(call.get('durationSeconds')) in (int, float)
        and call.get('durationSeconds') == source['durationSeconds']
        and call['model'] == source_model and call['effort'] == SOURCE_EFFORT
        and isinstance(call['provider'], str) and call['provider'].rstrip('/') in providers
        and call['finishReason'] == 'STOP'
        and type(call['candidateCount']) is int and call['candidateCount'] == 1
        and call['status'] == 'completed', '原视频模型调用未完成或来源/角色绑定不同')
    if 'sourcePixelEvidenceBinding' in call or 'sourcePixelEvidence' in call:
        import source_pixel_evidence as source_pixels
        receipt = source_pixels.validate_receipt(call.get('sourcePixelEvidence'))
        _require(call.get('sourcePixelEvidenceBinding') == receipt['binding']
            and receipt['binding']['sourceVideoSHA256'] == source['sha256']
            and call.get('inputImages') == receipt['binding']['inputImages']
            and call.get('localFramesExtracted') == receipt['binding']['localFramesExtracted'],
            '原像素真实模型call与来源或实际计数不同')
    return deepcopy(call)


def bind_source(value, video, call_binding, run_binding):
    data = validate_source(value, video)
    call = validate_call(call_binding, video)
    _require(call['resultSHA256'] == v.digest(value), '原视频观察对象与实际模型调用结果不同')
    keys = ('runId', 'executionId', 'jobId', 'inputFingerprint', 'runtimeFingerprint', 'contentBinding')
    _require(isinstance(run_binding, dict) and set(run_binding) == set(keys)
        and all(isinstance(run_binding[k], str) and run_binding[k] for k in keys)
        and _sha(run_binding['inputFingerprint']) and _sha(run_binding['runtimeFingerprint'])
        and _sha(run_binding['contentBinding']),
        '原视频观察缺本次运行身份绑定')
    packet = {'profile': PROFILE, 'kind': 'video_observation',
        'classification': 'unreviewed_model_observations', 'factPass': False,
        'binding': deepcopy(run_binding), 'video': video_binding(video), 'nativeCall': call,
        'sourceCodeSHA256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), 'data': data}
    packet['sha256'] = v.digest(packet)
    return packet


class NativeVideoRegistry:
    """Canonical references to model observations, never fake PNG/ASR sources."""
    def __init__(self, packet, packet_file, original_video_path, *, current_import_binding=None, import_receipt=None):
        self.packet = deepcopy(packet)
        self.file = Path(packet_file).resolve()
        self.video_path = Path(original_video_path).resolve()
        _require(Path(packet_file).is_file() and not Path(packet_file).is_symlink()
            and Path(original_video_path).is_file() and not Path(original_video_path).is_symlink(),
            '原视频观察包与MP4须为实际只读来源文件')
        import json
        packet_fields = {'profile', 'kind', 'classification', 'factPass', 'binding', 'video',
            'nativeCall', 'sourceCodeSHA256', 'data', 'sha256'}
        self.current_import_binding = None
        self.import_receipt = deepcopy(import_receipt)
        _require(current_import_binding is not None or import_receipt is None, '普通来源不能带跨运行导入收据')
        if current_import_binding is not None:
            keys = {'runId', 'executionId', 'jobId', 'inputFingerprint', 'runtimeFingerprint', 'contentBinding'}
            _require(isinstance(current_import_binding, dict) and set(current_import_binding) == keys
                and all(isinstance(current_import_binding[k], str) and current_import_binding[k] for k in keys)
                and all(_sha(current_import_binding[k]) for k in ('inputFingerprint', 'runtimeFingerprint', 'contentBinding'))
                and current_import_binding['jobId'] == packet.get('binding', {}).get('jobId')
                and packet.get('sourceCodeSHA256') == IMPORT_COMPATIBLE_SOURCE_SHA256,
                '导入观察须保明确旧validator与同任务、另立当前独审身份')
            self.current_import_binding = deepcopy(current_import_binding)
        _require(set(packet) == packet_fields and json.loads(self.file.read_bytes()) == packet and packet.get('profile') == PROFILE
            and packet.get('kind') == 'video_observation'
            and packet.get('classification') == 'unreviewed_model_observations'
            and packet.get('factPass') is False
            and packet.get('sha256') == v.digest({k: x for k, x in packet.items() if k != 'sha256'})
            and (packet.get('sourceCodeSHA256') == hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
                 or self.current_import_binding is None
                 and packet.get('sourceCodeSHA256') == HISTORICAL_VALIDATOR_SOURCE_SHA256
                 or self.current_import_binding is not None
                 and packet.get('sourceCodeSHA256') == IMPORT_COMPATIBLE_SOURCE_SHA256),
            '来源包不是本程序盖入的完整未审观察')
        self.video = video_binding(packet['video'])
        _require(self.video_path.stat().st_size == self.video['sizeBytes']
            and v.sha256(self.video_path) == self.video['sha256'], '原MP4字节与来源包不一致')
        validate_source(packet['data'], self.video)
        validator = validate_historical_call if self.current_import_binding is not None else validate_call
        validator(packet['nativeCall'], self.video)
        _require(packet['nativeCall']['resultSHA256'] == v.digest(packet['data']),
            '来源观察包与实际原视频模型响应结果不同')
        self.file_sha = v.sha256(self.file)
        self.audit_content_binding()
        self._references, self._index = {}, []
        data = packet['data']
        self.data = deepcopy(data)
        for i, row in enumerate(data['persons']):
            for j, item in enumerate(row['nameEvidence']):
                self._register(f'person:{i}:{j}', f'/data/persons/{i}/nameEvidence/{j}/text', item, 'name_observation')
        for section in ('transcript', 'observations'):
            for i, row in enumerate(data[section]):
                self._register(f'{section}:{i}', f'/data/{section}/{i}/text', row, section)
        for i, row in enumerate(data['uncertainties']):
            self._register(f'uncertainty:{i}', f'/data/uncertainties/{i}/detail',
                {**row, 'text': row['detail']}, 'uncertainty')

    def _register(self, suffix, pointer, row, channel):
        identifier = f"video-observation:{self.video['episode']}:{self.packet['sha256'][:16]}:{suffix}"
        ref = {'kind': 'video_observation', 'file': str(self.file), 'sha256': self.file_sha,
            'episode': self.video['episode'], 'timeSeconds': row['start'], 'pointer': pointer,
            'quote': row['text'], 'sourceVideoSHA256': self.video['sha256'],
            'start': row['start'], 'end': row['end'], 'nativeCallId': self.packet['nativeCall']['callId']}
        self._references[identifier] = ref
        self._index.append({'id': identifier, 'episode': self.video['episode'],
            'start': row['start'], 'end': row['end'], 'channel': channel, 'text': row['text']})

    def index(self):
        return deepcopy(self._index)

    def audit_content_binding(self):
        if self.current_import_binding is None:
            _require(self.import_receipt is None, '普通观察不能混入导入收据')
            return self.packet['binding']['contentBinding']
        receipt = self.import_receipt
        fields = {'profile', 'classification', 'episode', 'sourcePacketFileSHA256', 'sourcePacketSHA256',
            'sourceRef', 'originalBinding', 'currentBinding', 'originalNativeCallId', 'sourceCodeSHA256',
            'importerCodeSHA256', 'video', 'factPass', 'approvalImported', 'modelCallAdded', 'sha256'}
        _require(isinstance(receipt, dict) and set(receipt) == fields
            and receipt['profile'] == 'native-video-unreviewed-import-v1'
            and receipt['classification'] == 'unreviewed_original_video_observations'
            and receipt['sha256'] == v.digest({k: x for k, x in receipt.items() if k != 'sha256'})
            and receipt['originalBinding'] == self.packet['binding']
            and receipt['currentBinding'] == self.current_import_binding
            and receipt['episode'] == self.video['episode'] and receipt['video'] == self.video
            and receipt['sourcePacketSHA256'] == self.packet['sha256']
            and receipt['sourcePacketFileSHA256'] == self.file_sha == v.sha256(self.file)
            and receipt['sourceCodeSHA256'] == self.packet['sourceCodeSHA256'] == IMPORT_COMPATIBLE_SOURCE_SHA256
            and receipt['originalNativeCallId'] == self.packet['nativeCall']['callId']
            and receipt['importerCodeSHA256'] == v.sha256(Path(__file__).with_name('native_observation_import.py'))
            and receipt['factPass'] is False and receipt['approvalImported'] is False and receipt['modelCallAdded'] is False,
            '跨运行原片独审缺真实完整未审导入收据')
        return receipt['currentBinding']['contentBinding']

    def decode_references(self, references):
        v.conform(references, v.arr(v.obj({'id': v.TEXT})))
        _require(1 <= len(references) <= 12, '原视频判断须有1至12项来源')
        _require(len({r['id'] for r in references}) == len(references), '原视频引用重复')
        _require(all(r['id'] in self._references for r in references), '原视频引用未登记或属于其他集')
        _require(v.sha256(self.file) == self.file_sha, '原视频观察来源包已改变')
        return [deepcopy(self._references[r['id']]) for r in references]


def video_reference_schema():
    return v.obj({'start': v.NUMBER, 'end': v.NUMBER, 'quote': v.TEXT,
        'modality': {'type': 'string', 'enum': ['visible_text', 'speech', 'visual', 'combined', 'uncertain']}})


def _native_references(contract):
    """Derive a native-only contract; never mutate legacy global schemas."""
    if isinstance(contract, dict):
        if contract.get('type') == 'object' and set(contract.get('properties', {})) == {'id'}:
            return video_reference_schema()
        return {key: _native_references(value) for key, value in contract.items()}
    if isinstance(contract, list):
        return [_native_references(value) for value in contract]
    return deepcopy(contract)


def review_schema(draft, notes, content_binding, duration=None):
    reference = v.arr(video_reference_schema())
    ledger = _native_references(row_schema())
    person = ledger['properties']['names']['items']['properties']
    person['kind']['description'] = ('proper_name是已核实原字的完整专名；姓氏加先生/小姐/总、'
        '职位和亲属关系等称谓须如实标role，确认称谓不代表确认完整姓名。')
    person['status']['description'] = ('proper_name的confirmed须有本次完整原片中可见原字；'
        'role的confirmed只确认当前角色/称谓，不声称知道完整姓名。不能改引用modality冒充可见依据。')
    # This quote schema otherwise aliases v.TEXT used by unrelated fields.
    person['references']['items']['properties']['quote'] = deepcopy(
        person['references']['items']['properties']['quote'])
    person['references']['items']['properties']['quote']['description'] = (
        '本次原片实际观察；proper_name且confirmed时，至少一项visible_text或combined引文须包含该专名原字。')
    use = ledger['properties']['decisions']['items']['properties']['bodyUses']['items']['properties']
    use['quote']['description'] = ('必须是当前field正文中连续、逐字不变的子串，保留换行、空格和标点；'
        '不能删除段间换行后拼接。该项subjects中每个主体须在quote独立出现其登记name或已核实alias，'
        '省略主体、他/她/两人等代词或另一实体长称谓里的姓名子串不满足绑定。'
        '可选择本field中包含实际主体标签的更完整连续引文，或拆多个bodyUses绑定各自实际出现的主体子集；'
        'decision有主体时，每项subjects必须是非空、无重复的decision.subjects子集。'
        '不要求三档都绑定，可省略没有对应主体标签的冗余bodyUse；field只取summary/synopsis/content。'
        '各项subjects并集仍须覆盖decision全部主体，不能编造引文、编造别名或删去实际主体来通过。')
    issue = v.obj({'field': {'type': 'string', 'enum': list(v.TARGETS)},
        'code': {'type': 'string', 'enum': ['identity', 'attribution', 'cause', 'missing',
            'unsupported', 'note_in_content', 'length']},
        'quote': v.TEXT, 'detail': v.TEXT, 'references': deepcopy(reference)})
    base = v.obj({'kind': {'type': 'string', 'const': 'body_review'},
        'bodySha256': {'type': 'string', 'const': v.digest(draft)}, 'passed': v.BOOLEAN,
        'checks': v.arr(v.obj({'field': {'type': 'string', 'enum': list(v.TARGETS)},
            'status': {'type': 'string', 'enum': ['supported', 'needs_revision']},
            'detail': v.TEXT, 'references': deepcopy(reference)})),
        'ruleChecks': v.arr(v.RULE_CHECK), 'issues': v.arr(issue),
        'decisionLedger': ledger,
        'sourceAudit': v.arr(v.obj({'area': {'type': 'string', 'enum': list(AUDIT_AREAS)},
            'status': {'type': 'string', 'enum': ['supported', 'needs_revision']},
            'detail': v.TEXT, 'references': deepcopy(reference)}))})
    result = notes_protocol.schema(base, content_binding, draft, notes)
    return result if duration is None else _bounded_times(result, _duration(duration))


def _audit_references(references, registry, receipt):
    v.conform(references, v.arr(video_reference_schema()))
    _require(1 <= len(references) <= 12, '独立原片判断须有1至12项原视频时段来源')
    seen, result = set(), []
    for row in references:
        _span(row, registry.video['durationSeconds'])
        signature = v.digest(row)
        _require(signature not in seen, '独立原片时段引用重复')
        seen.add(signature)
        result.append({'kind': 'video_observation', 'file': str(registry.video_path),
            'sha256': registry.video['sha256'], 'episode': registry.video['episode'],
            'timeSeconds': row['start'], 'pointer': '', 'quote': row['quote'],
            'sourceVideoSHA256': registry.video['sha256'], 'start': row['start'], 'end': row['end'],
            'modality': row['modality'], 'nativeCallId': receipt['callId'],
            'classification': 'independent_native_video_model_observation'})
    return result


def review_contract_feedback(raw, draft):
    """Locate existing strict checks together; never repair or normalize input."""
    violations = []
    ledger = raw['decisionLedger']
    names, owners = {}, {}

    def locate(path, rule, **details):
        violations.append({'path': path, 'rule': rule, **details})

    def reference_feedback(references, path):
        if not 1 <= len(references) <= 12:
            locate(path, 'native_audit_requires_one_to_twelve_references', actualCount=len(references))
        seen = set()
        for index, reference in enumerate(references):
            signature = v.digest(reference)
            if signature in seen:
                locate(f'{path}/{index}', 'native_audit_references_must_be_unique')
            seen.add(signature)

    if ledger['episode'] != draft['episode']:
        locate('/decisionLedger/episode', 'ledger_episode_must_equal_current_body',
            actualEpisode=ledger['episode'], expectedEpisode=draft['episode'])
    for index, person in enumerate(ledger['names']):
        path = f'/decisionLedger/names/{index}'
        name = person['name']
        if not name or name.strip() != name or name in names:
            locate(path + '/name', 'entity_name_must_be_nonempty_trimmed_unique', actualName=name)
        if not person['description'].strip():
            locate(path + '/description', 'entity_description_must_be_nonempty')
        if (len(set(person['aliases'])) != len(person['aliases'])
                or any(not alias or alias.strip() != alias or alias == name for alias in person['aliases'])):
            locate(path + '/aliases', 'entity_aliases_must_be_nonempty_trimmed_unique_and_distinct_from_name',
                actualAliases=person['aliases'])
        for label in [name, *person['aliases']]:
            if label in owners and owners[label] != name:
                locate(path + '/aliases' if label != name else path + '/name',
                    'different_entities_must_not_share_name_or_alias', label=label, otherOwner=owners[label])
            owners[label] = name
        names[name] = person
        reference_feedback(person['references'], path + '/references')
        if (person['kind'] == 'proper_name' and person['status'] == 'confirmed'
                and not any(ref['modality'] in {'visible_text', 'combined'}
                    and person['name'] in ref['quote'] for ref in person['references'])):
            violations.append({'path': f'/decisionLedger/names/{index}/references',
                'rule': 'confirmed_proper_name_requires_current_video_visible_spelling',
                'name': person['name'], 'kind': person['kind'], 'status': person['status'],
                'actualModalities': [ref['modality'] for ref in person['references']],
                'requirement': '回到本次原片核实专名原字或角色称谓类别；不能编造可见引文、改modality或凭语音确认完整姓名。'})
    unknown = [label for person in names.values() if person['status'] == 'unresolved'
        and person['kind'] == 'proper_name' for label in [person['name'], *person['aliases']]]
    for index, person in enumerate(ledger['names']):
        path = f'/decisionLedger/names/{index}'
        if person['kind'] == 'role':
            hidden = [label for label in [person['name'], *person['aliases']]
                if any(x in label for x in unknown if x != person['name'])]
            if hidden:
                locate(path, 'unknown_proper_name_must_not_be_hidden_in_role_labels', invalidLabels=hidden)
        if raw['passed'] and person['status'] == 'unresolved':
            fields = [field for field in v.TARGETS
                if any(label in draft[field] for label in [person['name'], *person['aliases']])]
            if fields:
                locate(path + '/status', 'unresolved_entity_must_not_be_approved_body_fact',
                    name=person['name'], affectedBodyFields=fields)
        if raw['passed'] and person['kind'] == 'proper_name' and person['status'] == 'confirmed':
            exact = {name: {**item, 'aliases': []} if name == person['name'] else item
                for name, item in names.items()}
            if not entity_mentioned(draft['content'], person['name'], exact):
                locate(path + '/name', 'confirmed_proper_name_must_appear_independently_in_content',
                    name=person['name'])
    identifiers = set()
    for decision_index, decision in enumerate(ledger['decisions']):
        path = f'/decisionLedger/decisions/{decision_index}'
        if not decision['id'].strip() or decision['id'] in identifiers:
            locate(path + '/id', 'decision_id_must_be_nonempty_unique', actualId=decision['id'])
        identifiers.add(decision['id'])
        if not decision['claim'].strip():
            locate(path + '/claim', 'decision_claim_must_be_nonempty')
        reference_feedback(decision['references'], path + '/references')
        if not any(ref['end'] >= decision['start'] and ref['start'] <= decision['end']
                for ref in decision['references']):
            locate(path + '/references', 'decision_reference_must_overlap_actual_decision_video_span',
                decisionStart=decision['start'], decisionEnd=decision['end'])
        subjects = decision['subjects']
        if len(set(subjects)) != len(subjects):
            locate(path + '/subjects', 'decision_subjects_must_be_unique', actualSubjects=subjects)
        if decision['status'] != 'supported':
            if decision['bodyUses']:
                locate(path + '/bodyUses', 'unresolved_decision_must_not_bind_determined_body')
            if raw['passed'] and any(decision['claim'] in draft[field] for field in v.TARGETS):
                locate(path + '/claim', 'unresolved_decision_claim_must_not_be_approved_body_fact')
            continue
        if not decision['bodyUses']:
            locate(path + '/bodyUses', 'supported_decision_requires_body_uses')
        unconfirmed = [subject for subject in subjects if subject not in names
            or names[subject]['status'] != 'confirmed']
        if unconfirmed:
            locate(path + '/subjects', 'supported_decision_requires_registered_confirmed_subjects',
                invalidSubjects=unconfirmed)
        if decision['type'] in {'name', 'attribution'} and not subjects:
            locate(path + '/subjects', 'name_or_attribution_decision_requires_subjects')
        covered = set()
        for use_index, use in enumerate(decision['bodyUses']):
            use_path = path + f'/bodyUses/{use_index}'
            if use['field'] not in v.TARGETS:
                locate(use_path + '/field', 'body_use_field_must_be_current_body_field',
                    actualField=use['field'], allowedFields=list(v.TARGETS))
            if (not use['quote'].strip() or use['field'] in v.TARGETS
                    and use['quote'] not in draft[use['field']]):
                violations.append({'path': f'/decisionLedger/decisions/{decision_index}/bodyUses/{use_index}/quote',
                    'rule': 'body_use_requires_exact_contiguous_current_field_quote',
                    'field': use['field'], 'actualQuote': use['quote'], 'bodySha256': v.digest(draft),
                    'requirement': '逐字引用当前字段，保留换行、空格和标点；需要时拆为多个bodyUses，仍保持主体覆盖。'})
            bound = use['subjects']
            duplicate_subjects = sorted({subject for subject in bound if bound.count(subject) > 1})
            outside = [subject for subject in bound if subject not in subjects]
            if duplicate_subjects or outside or subjects and not bound:
                locate(use_path + '/subjects', 'body_use_subjects_must_be_unique_nonempty_decision_subset',
                    actualSubjects=bound, decisionSubjects=subjects, duplicateSubjects=duplicate_subjects,
                    outsideDecisionSubjects=outside, emptyBoundWithDecisionSubjects=bool(subjects and not bound),
                    requirement='保留的bodyUse只绑定此引文实际独立出现且属于decision.subjects的非空主体子集；'
                        '无对应主体标签的冗余bodyUse可以省略，不强挂三档，但各项合并必须覆盖decision全部实际主体。')
            missing = [subject for subject in use['subjects'] if subject in names
                and not entity_mentioned(use['quote'], subject, names)]
            if missing:
                violations.append({'path': f'/decisionLedger/decisions/{decision_index}/bodyUses/{use_index}/subjects',
                    'rule': 'body_use_requires_independent_registered_subject_mention',
                    'decisionId': decision['id'], 'field': use['field'], 'actualQuote': use['quote'],
                    'missingSubjects': missing,
                    'registeredLabels': {subject: [names[subject]['name'], *names[subject]['aliases']]
                        for subject in missing},
                    'requirement': '本次原片重新核查后，选取当前字段包含实际主体标签的完整连续逐字引文，'
                        '或拆为各自含实际主体标签的bodyUses；代词、省略主语和其他实体长称谓中的子串不算出现。'
                        '不能通过改写当前正文、编造引文、编造别名或删掉实际主体来通过，各项仍须覆盖decision全部主体。'})
            covered.update(bound)
        if covered != set(subjects):
            locate(path + '/bodyUses', 'body_use_subject_union_must_equal_all_decision_subjects',
                decisionSubjects=subjects, missingSubjects=sorted(set(subjects) - covered),
                extraSubjects=sorted(covered - set(subjects)))
    return violations


def _decision_ledger(raw, draft, registry, receipt, passed):
    ledger = deepcopy(raw)
    _require(ledger['episode'] == draft['episode'], '独立原片人物决定集号不同')
    names, owners = {}, {}
    for person in ledger['names']:
        name = person['name']
        _require(name.strip() == name and name and name not in names and person['description'].strip(),
            '独立原片姓名或人物说明重复/为空')
        _require(len(set(person['aliases'])) == len(person['aliases'])
            and all(alias.strip() == alias and alias and alias != name for alias in person['aliases']),
            '独立原片实体别名无效')
        person['references'] = _audit_references(person['references'], registry, receipt)
        if person['kind'] == 'proper_name' and person['status'] == 'confirmed':
            _require(any(ref['modality'] in {'visible_text', 'combined'} and name in ref['quote']
                for ref in person['references']), '已确认姓名原字必须有本次独审可见原文字观察')
        names[name] = person
        for label in [name, *person['aliases']]:
            _require(label not in owners or owners[label] == name, '不同人物共用姓名/别名')
            owners[label] = name
    unknown = [label for person in names.values() if person['status'] == 'unresolved' and person['kind'] == 'proper_name'
        for label in [person['name'], *person['aliases']]]
    for person in names.values():
        if person['kind'] == 'role':
            _require(not any(x in label for x in unknown for label in [person['name'], *person['aliases']]
                if x != person['name']), '未知姓名不能藏入角色称谓或别名')
        if passed and person['status'] == 'unresolved':
            _require(not any(label in draft[field] for label in [person['name'], *person['aliases']]
                for field in v.TARGETS), '未确认人物不能作为确定正文事实通过')
        if passed and person['kind'] == 'proper_name' and person['status'] == 'confirmed':
            exact = {name: {**item, 'aliases': []} if name == person['name'] else item
                for name, item in names.items()}
            _require(entity_mentioned(draft['content'], person['name'], exact),
                '已确认原字姓名未用于content，不能改为男子/女孩')
    decisions = set()
    for decision in ledger['decisions']:
        _span(decision, registry.video['durationSeconds'])
        _require(decision['id'].strip() and decision['id'] not in decisions and decision['claim'].strip(),
            '独立原片关键判断为空或重复')
        decisions.add(decision['id'])
        decision['references'] = _audit_references(decision['references'], registry, receipt)
        _require(any(ref['end'] >= decision['start'] and ref['start'] <= decision['end']
            for ref in decision['references']), '关键判断引用时段不属于其原视频时段')
        subjects = decision['subjects']
        _require(len(set(subjects)) == len(subjects), '关键判断主体重复')
        if decision['status'] == 'supported':
            _require(decision['bodyUses'] and all(x in names and names[x]['status'] == 'confirmed' for x in subjects),
                '确定判断缺正文关联或人物尚未确认')
            _require(decision['type'] not in {'name', 'attribution'} or subjects,
                '姓名或动作归属须定位本集已确认主体')
            covered = set()
            for use in decision['bodyUses']:
                _require(use['quote'].strip() and use['quote'] in draft[use['field']]
                    and len(set(use['subjects'])) == len(use['subjects'])
                    and set(use['subjects']) <= set(subjects) and (not subjects or use['subjects']),
                    '关键判断正文关联不属于当前稿或主体子集无效')
                _require(all(entity_mentioned(use['quote'], x, names) for x in use['subjects']),
                    '关键判断正文关联没有逐字出现其主体')
                covered.update(use['subjects'])
            _require(covered == set(subjects), '关键判断未完整关联全部主体')
        else:
            _require(not decision['bodyUses'], '未确认判断不能绑定确定正文')
            if passed:
                _require(not any(decision['claim'] in draft[field] for field in v.TARGETS),
                    '未确认判断不能升级为已审正文事实')
    return ledger


def review_all_contract_feedback(raw, draft, notes, content_binding, duration, tolerance=10):
    """Collect existing computable checks together; never correct model output.

    Shape errors retain the original validator error. Media provenance and
    factual truth are still decided by the ordered validator and native audit.
    """
    try:
        v.conform(raw, review_schema(draft, notes, content_binding, duration))
    except v.InvalidOutput:
        return []  # Complete, safely addressable fields are required to collect.
    violations = source_contract_feedback(raw, duration) + review_contract_feedback(raw, draft)

    def locate(path, rule, **details):
        violations.append({'path': path, 'rule': rule, **details})

    def references(rows, path):
        if not 1 <= len(rows) <= 12:
            locate(path, 'native_audit_requires_one_to_twelve_references', actualCount=len(rows))
        seen = set()
        for index, row in enumerate(rows):
            signature = v.digest(row)
            if signature in seen:
                locate(path + '/' + str(index), 'native_audit_references_must_be_unique')
            seen.add(signature)

    if raw['ruleChecks']:
        locate('/ruleChecks', 'original_native_review_must_not_include_replacement_rules')
    problems = set()
    for index, row in enumerate(raw['issues']):
        path = '/issues/' + str(index)
        if not row['detail'].strip():
            locate(path + '/detail', 'issue_detail_must_be_nonempty')
        if not ((row['quote'] and row['quote'] in draft[row['field']])
                or not row['quote'] and row['code'] == 'missing'):
            locate(path + '/quote', 'issue_requires_exact_current_field_quote_or_missing',
                field=row['field'], actualQuote=row['quote'], code=row['code'])
        references(row['references'], path + '/references')
        problems.add(row['field'])
    fields = set()
    for index, row in enumerate(raw['checks']):
        path = '/checks/' + str(index)
        if row['field'] in fields:
            locate(path + '/field', 'body_review_fields_must_be_unique', field=row['field'])
        if not row['detail'].strip():
            locate(path + '/detail', 'body_review_detail_must_be_nonempty')
        fields.add(row['field'])
        references(row['references'], path + '/references')
        if (row['status'] == 'needs_revision') != (row['field'] in problems):
            locate(path + '/status', 'body_check_status_must_match_actual_issues',
                field=row['field'], actualStatus=row['status'], fieldHasIssue=row['field'] in problems)
    if fields != set(v.TARGETS):
        locate('/checks', 'body_review_must_cover_all_three_fields',
            missingFields=sorted(set(v.TARGETS) - fields), actualFields=sorted(fields))
    areas = [row['area'] for row in raw['sourceAudit']]
    if sorted(areas) != sorted(AUDIT_AREAS):
        locate('/sourceAudit', 'original_video_review_must_cover_all_seven_areas_once',
            missingAreas=sorted(set(AUDIT_AREAS) - set(areas)),
            duplicateAreas=sorted({area for area in areas if areas.count(area) > 1}), actualAreas=areas)
    for index, row in enumerate(raw['sourceAudit']):
        path = '/sourceAudit/' + str(index)
        if not row['detail'].strip():
            locate(path + '/detail', 'source_audit_detail_must_be_nonempty')
        references(row['references'], path + '/references')
        if row['status'] == 'needs_revision' and not (not raw['passed'] and raw['issues']):
            locate(path + '/status', 'source_audit_problem_requires_unpassed_body_and_actual_issues',
                actualStatus=row['status'], passed=raw['passed'])
    note_rows = raw.get('noteChecks', [])
    indices = [row['noteIndex'] for row in note_rows]
    if indices != list(range(len(notes))):
        locate('/noteChecks', 'note_checks_must_preserve_all_original_indices_in_order',
            actualIndices=indices, expectedIndices=list(range(len(notes))))
    for index, row in enumerate(note_rows):
        path = '/noteChecks/' + str(index)
        if not row['checkFields'] or len(set(row['checkFields'])) != len(row['checkFields']):
            locate(path + '/checkFields', 'note_check_fields_must_be_nonempty_and_unique',
                actualFields=row['checkFields'])
        if row['remaining'] != row['remaining'].strip():
            locate(path + '/remaining', 'remaining_note_must_be_trimmed_original_model_text')
    active = [row['remaining'] for row in note_rows if row['remaining']]
    if raw['passed'] != (not raw['issues']):
        locate('/passed', 'body_pass_must_equal_absence_of_actual_issues',
            actualPassed=raw['passed'], issueCount=len(raw['issues']))
    if raw['passed']:
        for issue in v.length_issues(draft, tolerance):
            locate('/body/' + issue['field'], 'passed_body_must_meet_original_template_net_length',
                **{key: value for key, value in issue.items() if key != 'field'})
        if active or any(row['status'] != 'supported' for row in raw['sourceAudit']):
            locate('/passed', 'passed_body_requires_all_notes_and_source_areas_resolved',
                activeNoteIndices=[row['noteIndex'] for row in note_rows if row['remaining']],
                unsupportedAreas=[row['area'] for row in raw['sourceAudit'] if row['status'] != 'supported'])
    return violations


def validate_review(raw, draft, notes, registry, audit_receipt, content_binding, tolerance=10):
    """Keep the original ordered checks and return complete diagnostic feedback."""
    try:
        return _validate_review_in_order(raw, draft, notes, registry, audit_receipt, content_binding, tolerance)
    except v.InvalidOutput as error:
        feedback = review_all_contract_feedback(raw, draft, notes, content_binding,
            registry.video['durationSeconds'], tolerance)
        if not feedback:
            raise
        raise v.InvalidOutput('原片独审全部可计算协议检查失败，须由模型重读当前原片修正全部定位项，'
            '不修改来源、正文、备注或自动归一化：'
            + json.dumps(feedback, ensure_ascii=False, separators=(',', ':'))) from error


def _validate_review_in_order(raw, draft, notes, registry, audit_receipt, content_binding, tolerance=10):
    """Validate an independent native audit, without inferring factual truth."""
    v.conform(raw, review_schema(draft, notes, content_binding, registry.video['durationSeconds']))
    feedback = source_contract_feedback(raw, registry.video['durationSeconds'])
    _require(not feedback, '原片独审时段须重新看当前原视频定位，不能clamp：'
        + json.dumps(feedback, ensure_ascii=False, separators=(',', ':')))
    _require(draft['episode'] == registry.video['episode']
        and registry.audit_content_binding() == content_binding,
        '原片独审不属于本稿或本次运行')
    receipt = validate_call(audit_receipt, registry.video)
    _require(receipt['resultSHA256'] == v.digest(raw), '原片独审对象与实际模型响应不同')
    prior = registry.packet['nativeCall']
    _require(receipt['callId'] != prior['callId'] and receipt['requestSHA256'] != prior['requestSHA256'],
        '原视频取证调用不能冒充独立原片审校')
    _require(v.sha256(registry.file) == registry.file_sha and v.sha256(registry.video_path) == registry.video['sha256'],
        '独立原片审校来源包或原MP4已改变')
    feedback = review_contract_feedback(raw, draft)
    _require(not feedback, '原片独审结构检查失败，须由模型重新看当前原片并按当前稿修正全部定位项，不修改来源或自动归一化：'
        + json.dumps(feedback, ensure_ascii=False, separators=(',', ':')))
    checked = deepcopy(raw)
    _require(not checked['ruleChecks'], '原片独审不能混入替换规则')
    problems = set()
    for issue in checked['issues']:
        _require(issue['detail'].strip() and ((issue['quote'] and issue['quote'] in draft[issue['field']])
            or not issue['quote'] and issue['code'] == 'missing'), '问题引文不属于当前稿的对应字段')
        issue['references'] = _audit_references(issue['references'], registry, receipt)
        problems.add(issue['field'])
    fields = set()
    for check in checked['checks']:
        _require(check['field'] not in fields and check['detail'].strip(), '独审三档字段重复或缺说明')
        fields.add(check['field'])
        check['references'] = _audit_references(check['references'], registry, receipt)
        _require((check['status'] == 'needs_revision') == (check['field'] in problems),
            '独审三档结论与实际问题定位不一致')
    _require(fields == set(v.TARGETS), '独审没有完整检查三档正文')
    audit = checked['sourceAudit']
    _require(sorted(x['area'] for x in audit) == sorted(AUDIT_AREAS), '原片独审未完整覆盖七域')
    for row in audit:
        _require(row['detail'].strip(), '七域独审缺原片实际观察说明')
        row['references'] = _audit_references(row['references'], registry, receipt)
        _require(row['status'] != 'needs_revision' or (not checked['passed'] and checked['issues']),
            '七域存在问题却没有定位自动修订字段')
    note_rows = checked.get('noteChecks', [])
    _require([x['noteIndex'] for x in note_rows] == list(range(len(notes))), '独审未逐项保留和核销全部作者notes')
    for row in note_rows:
        _require(row['checkFields'] and len(set(row['checkFields'])) == len(row['checkFields'])
            and row['remaining'] == row['remaining'].strip(), '作者notes核销缺当前三档检查或含重复')
    active = [row['remaining'] for row in note_rows if row['remaining']]
    _require(checked['passed'] == (not checked['issues']), '独审通过声明与问题不一致')
    if checked['passed']:
        _require(not v.length_issues(draft, tolerance), '独审通过稿净字数不符合真实模板范围')
        _require(not active and all(x['status'] == 'supported' for x in audit),
            '作者notes或七域问题尚未解决，不能通过正文')
    checked['decisionLedger'] = _decision_ledger(checked['decisionLedger'], draft, registry, receipt, checked['passed'])
    audit_binding = {'profile': 'native-video-independent-audit-v1',
        'bodySha256': v.digest(draft), 'notesSha256': v.digest(notes), 'contentBinding': content_binding,
        'sourcePacketSha256': registry.packet['sha256'], 'sourceVideoSha256': registry.video['sha256'],
        'nativeCall': receipt, 'reviewSha256': v.digest(raw), 'classification': 'model_factual_audit',
        'programValidationIsNotIndependentFactTruth': True}
    return {'checked': checked, 'issues': deepcopy(checked['issues']),
        'decisionLedger': deepcopy(checked['decisionLedger']), 'sourceAudit': deepcopy(audit),
        'noteChecks': deepcopy(note_rows), 'activeNotes': active, 'auditBinding': audit_binding}
