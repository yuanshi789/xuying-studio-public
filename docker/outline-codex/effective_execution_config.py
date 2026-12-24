"""One-pass execution configuration shared by request, gateway, state and UI.

Names describe actual transports. Gateway configuration observation is distinct
from provider execution/sampling verification. No key or free-form URL survives.
"""
from __future__ import annotations

from copy import deepcopy
import json
import os
import re
from urllib.parse import urlsplit

PROFILE = 'original-native-mp4-gemini-gpt-evidence-flow-v1'
PLAN_VERSION = 'typed-cast-evidence-v3'
HISTORICAL_READ_ONLY_PLAN_VERSION = 'lean-timed-evidence-v2'
PROVIDER_ORIGIN = 'https://sub2.xlbby.com'
LEGACY_PROVIDER_ORIGIN = 'https://sub2.jubaohuyuxlb.com'
HISTORICAL_PROVIDER_ORIGINS = frozenset((LEGACY_PROVIDER_ORIGIN, PROVIDER_ORIGIN))
HEADER = 'X-Outline-Execution-Configuration'
SCHEMA = 'outline-execution-config-v1'
MEDIA_PROFILE = 'native-video-fps2-high-v1'
_SHA = re.compile(r'[a-f0-9]{64}')


class ConfigurationMismatch(ValueError):
    pass


def configured_transport_route(environment=None):
    environment = os.environ if environment is None else environment
    route = environment.get('OUTLINE_GATEWAY_TRANSPORT_ROUTE')
    if route not in ('direct_https', 'http_proxy'):
        raise ConfigurationMismatch('模型网络路由须显式选择direct_https或http_proxy')
    return route


def _role(video, route, source_model='gemini-3.1-pro-low'):
    if route not in ('direct_https', 'http_proxy'):
        raise ConfigurationMismatch('模型网络路由无效')
    if source_model not in ('gemini-3.1-pro-low', 'gemini-3.8-flash-high', 'gemini-4-argon-high'):
        raise ConfigurationMismatch('视频读取模型不在明确支持的原生接口中')
    return {'model': source_model if video else 'gpt-6.1-sol',
        'requestedEffort': 'provider_default' if video else 'ultra',
        'effectiveEffort': 'provider_default' if video else 'max',
        'transport': 'gemini-generate-content' if video else 'chat-completions',
        'networkRoute': route,
        'providerOrigin': PROVIDER_ORIGIN,
        'endpoint': '/v1beta/models/' + source_model + ':generateContent' if video else '/v1/chat/completions'}


def build_execution_manifest(request, runtime):
    if (request.get('desktopAgentWorkflow') == 'desktop-agent-v1'
            and request.get('nativeWorkflowProfile') not in {
                'replacement-gemini-3.8-writer-v1', 'replacement-gemini-4-writer-v1'}):
        from desktop_agent_workflow import enabled as desktop_enabled
        from native_video_evidence import desktop_gpt_source_enabled, desktop_flash_source_enabled, desktop_gemini_writer_enabled
        desktop_enabled(request)
        gpt_source = desktop_gpt_source_enabled(request)
        flash_source = desktop_flash_source_enabled(request)
        gemini_writer = desktop_gemini_writer_enabled(request)
        engine = 'gemini-native' if gemini_writer else 'codex-app-server'
        writer = {'providerOrigin': PROVIDER_ORIGIN, 'model': request['model'],
            'requestedEffort': 'max', 'effectiveEffort': 'max', 'endpoint': '/v1/responses',
            'engine': 'codex-app-server', 'networkRoute': request.get('nativeGatewayTransportRoute', 'direct_https')}
        reader = ({'providerOrigin': PROVIDER_ORIGIN, 'model': request['nativeSourceModel'],
            'requestedEffort': 'max', 'effectiveEffort': 'max', 'endpoint': '/v1/responses',
            'transport': 'responses', 'sourceMode': 'server-local-asr-png',
            'networkRoute': request.get('nativeGatewayTransportRoute', 'direct_https')}
            if gpt_source else _role(True, request.get('nativeGatewayTransportRoute', 'direct_https'),
                request['nativeSourceModel'] if flash_source else 'gemini-3.1-pro-low'))
        if gemini_writer:
            writer = {**_role(True, request['nativeGatewayTransportRoute'], request['model']),
                'engine': 'gemini-native'}
        manifest = {'schema': SCHEMA, 'engine': engine, 'profile': 'desktop-agent-v1',
            'planVersion': 'source-tools-parallel-drafts-local-repair-core-last',
            'runtimeFingerprint': runtime['runtimeFingerprint'],
            'sourceManifestSHA256': runtime.get('sourceManifestSHA256'),
            'roles': {'videoReader': reader,
                'outlineWriter': writer, 'coreWriter': deepcopy(writer)},
            'media': {'input': 'complete-original-mp4-with-audio' if request['kind'] == 'original' else 'original-and-rule-workbooks',
                'localFramesExtracted': None, 'providerSamplingVerified': False},
            'modelReviewPerformed': False, 'contentRevisionEnabled': True, 'programValidationOnly': True,
            'templateNetCharacters': [50, 200, 500], 'tolerancePercent': request.get('tolerancePercent'),
            'authorConcurrency': 6 if request['kind'] == 'original' else 3, 'readerConcurrency': 4}
        if gpt_source:
            manifest['sourceWorkflowProfile'] = request['nativeWorkflowProfile']
            manifest['media'].update(input='server-local-original-png-and-asr',
                mediaProfile=request['nativeVideoMediaProfile'], transcriptSource='server-asr',
                originalMP4Preserved=True, originalMP4Submitted=False,
                sampledVisualSource=True, completeVideoRead=False)
        if flash_source:
            manifest['sourceWorkflowProfile'] = request['nativeWorkflowProfile']
            manifest['media'].update(input='complete-original-mp4-with-audio',
                localFramesExtracted=0, mediaProfile=request['nativeVideoMediaProfile'],
                originalMP4Preserved=True, originalMP4Submitted=True,
                requestedFps=2, requestedResolution='MEDIA_RESOLUTION_HIGH',
                providerSamplingVerified=False, providerCompleteVideoReadVerified=False)
        if gemini_writer:
            manifest['gatewayObservations'] = []
            manifest['media'].update(localFramesExtracted=None, writerInput='complete-original-mp4-with-audio-and-original-identity-png',
                supplementalOriginalImages=True)
            from native_video_evidence import desktop_model_transition
            transition = desktop_model_transition(request)
            if transition:
                manifest['modelTransition'] = transition
        return manifest
    if request.get('replacementNativeCanonicalHybrid') is True:
        from replacement_native_route import prepare_request
        from replacement_native_canonical_hybrid import build_replacement_execution_manifest
        manifest = build_replacement_execution_manifest(prepare_request(request), runtime,
            network_route=request['nativeGatewayTransportRoute'])
        from native_video_evidence import desktop_gemini_replacement_enabled
        if desktop_gemini_replacement_enabled(request):
            role = {'model': request['model'], 'requestedEffort': 'provider_default',
                'effectiveEffort': 'provider_default', 'transport': 'gemini-generate-content',
                'networkRoute': request['nativeGatewayTransportRoute'],
                'providerOrigin': PROVIDER_ORIGIN,
                'endpoint': '/v1beta/models/' + request['model'] + ':generateContent'}
            for name in ('mapping', 'complexWriter', 'compactReviewer', 'coreWriter'):
                if name == 'mapping' and manifest['roles'][name]['model'] == 'program':
                    continue
                manifest['roles'][name] = deepcopy(role)
            manifest['engine'] = 'gemini-native'
            manifest['geminiReplacementProfile'] = request['nativeWorkflowProfile']
        return manifest
    if request.get('originalNativeOnePass') is not True:
        return None
    expected = {'kind': 'original', 'nativeWorkflowProfile': PROFILE,
        'model': 'gpt-6.1-sol', 'effort': 'ultra',
        'workflowPlanVersion': PLAN_VERSION, 'sourceSupplementLimit': 1, 'modelGlobalConcurrency': 4,
        'originalNativeVideoEvidence': True, 'nativeSourceModel': 'gemini-3.1-pro-low',
        'nativeSourceEffort': 'provider_default', 'nativeVideoMediaProfile': MEDIA_PROFILE}
    if any(request.get(key) != value for key, value in expected.items()):
        raise ConfigurationMismatch('一次生成实际模型、强度、媒体参数与冻结配置不一致')
    fingerprint = runtime.get('runtimeFingerprint')
    if not isinstance(fingerprint, str) or not _SHA.fullmatch(fingerprint):
        raise ConfigurationMismatch('实际执行配置缺少运行代码指纹')
    source_manifest = runtime.get('sourceManifestSHA256')
    if source_manifest is not None and (not isinstance(source_manifest, str) or not _SHA.fullmatch(source_manifest)):
        raise ConfigurationMismatch('实际执行配置来源清单指纹无效')
    route = request.get('nativeGatewayTransportRoute')
    result = {'schema': SCHEMA, 'engine': 'native-http-v1', 'profile': PROFILE, 'planVersion': PLAN_VERSION,
        'runtimeFingerprint': fingerprint, 'sourceManifestSHA256': source_manifest,
        'roles': {'videoReader': _role(True, route), 'outlineWriter': _role(False, route), 'coreWriter': _role(False, route)},
        'media': {'input': 'complete-original-mp4-with-audio', 'localFramesExtracted': 0,
            'requestedFps': 2, 'requestedResolution': 'MEDIA_RESOLUTION_HIGH', 'providerSamplingVerified': False},
        'modelReviewPerformed': False, 'contentRevisionEnabled': False, 'programValidationOnly': True,
        'sourceSupplementLimit': 1, 'modelGlobalConcurrency': 4,
        'sourceCastBootstrapLimit': 1, 'castIndexProfile': 'native-source-cast-index-v1',
        'sourceSlotReservedUntilAllSourcesTerminal': True,
        'maxEmptyOverloadedTransportRetries': 1,
        'templateNetCharacters': [50, 200, 500], 'tolerancePercent': request.get('tolerancePercent')}
    pixel_enabled = ('source_pixel_evidence.py' in runtime.get('runtimeSources', {})
        or runtime.get('media', {}).get('sourcePixelEvidencePolicy') == 'owned-source-pixel-evidence-policy-v1')
    if pixel_enabled:
        result['media'].update(localFramesExtracted=None, primaryLocalFramesExtracted=0,
            sourcePixelEvidenceProfile='owned-source-pixel-evidence-v1',
            sourcePixelEvidencePolicy='owned-source-pixel-evidence-policy-v1',
            supplementImagesOnly=True, completeOriginalMP4Preserved=True,
            maxSupplementImages=8, maxSupplementImageBytes=4 * 1024**2,
            maxSupplementTotalImageBytes=24 * 1024**2,
            actualCountsAvailableAfterCalls=True)
        helper_sha = runtime.get('runtimeSources', {}).get('source_pixel_evidence.py') or runtime.get('media', {}).get('sourcePixelEvidenceHelperSHA256')
        if not isinstance(helper_sha, str) or not _SHA.fullmatch(helper_sha):
            raise ConfigurationMismatch('辅助像素执行配置缺少实际helper代码指纹')
        result['media']['sourcePixelEvidenceHelperSHA256'] = helper_sha
    if result['tolerancePercent'] != 10:
        raise ConfigurationMismatch('实际字数浮动比例与一次生成配置不一致')
    return result


def _approved_origin(base_url):
    if not isinstance(base_url, str) or len(base_url) > 160:
        raise ConfigurationMismatch('模型网址不是已冻结的无凭据接口')
    parsed = urlsplit(base_url)
    if (parsed.scheme != 'https' or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.netloc != 'sub2.xlbby.com' or parsed.path not in ('', '/', '/v1', '/v1/')):
        raise ConfigurationMismatch('模型网址不是已冻结的无凭据接口')
    return PROVIDER_ORIGIN


def gateway_configuration(*, base_url, endpoint, payload, route):
    """Gateway records the actual outgoing role; no user strings are echoed."""
    video = (isinstance(endpoint, str) and endpoint.startswith('v1beta/models/')
        and endpoint.endswith(':generateContent'))
    chat = endpoint == 'chat/completions'
    if not (video or chat):
        return None
    source_model = endpoint[len('v1beta/models/'):].split(':',1)[0] if video else 'gemini-3.1-pro-low'
    role = _role(video, route, source_model)
    role.pop('requestedEffort')  # The gateway sees only the outgoing effort.
    role['providerOrigin'] = _approved_origin(base_url)
    if chat and (payload.get('model') != role['model'] or payload.get('reasoning_effort') != 'max'):
        raise ConfigurationMismatch('GPT实际请求模型或强度与冻结配置不一致')
    if video:
        parts = [part for content in payload.get('contents', []) if isinstance(content, dict)
            for part in content.get('parts', []) if isinstance(part, dict)
            and isinstance(part.get('inlineData'), dict) and part['inlineData'].get('mimeType') == 'video/mp4']
        # Text-only native calls are other profiles and do not assert video sampling.
        if not parts:
            # Flash text is the explicit native writer role; it asserts no video sampling.
            return {'schema': SCHEMA, **role} if source_model in ('gemini-3.8-flash-high', 'gemini-4-argon-high') else None
        role['requestedFps'] = 2 if all(part.get('videoMetadata') == {'fps': 2} for part in parts) else None
        role['requestedResolution'] = ('MEDIA_RESOLUTION_HIGH' if all(part.get('mediaResolution') ==
            {'level': 'MEDIA_RESOLUTION_HIGH'} for part in parts) else None)
    return {'schema': SCHEMA, **role}


def gateway_configuration_header(configuration):
    return json.dumps(configuration, ensure_ascii=True, separators=(',', ':'))


def observe_gateway_configuration(headers, request, *, video):
    """Only the current provider can attest newly issued model requests."""
    return _observe_gateway_configuration(headers, request, video=video,
        provider_origin=PROVIDER_ORIGIN)


def _observe_gateway_configuration(headers, request, *, video, provider_origin):
    """New one-pass requests fail visibly on routing drift before using content."""
    from native_video_evidence import (desktop_flash_source_enabled,
        desktop_gemini_writer_enabled, desktop_gemini_replacement_enabled)
    flash_source = desktop_flash_source_enabled(request)
    gemini_writer = desktop_gemini_writer_enabled(request)
    gemini_replacement = desktop_gemini_replacement_enabled(request)
    if request.get('originalNativeOnePass') is not True and request.get('replacementNativeCanonicalHybrid') is not True and not flash_source:
        return None
    if video and request.get('replacementNativeCanonicalHybrid') is True:
        raise ConfigurationMismatch('替换工作流禁止配置视频读取角色')
    raw = headers.get(HEADER)
    try:
        received = json.loads(raw) if isinstance(raw, str) and len(raw) <= 1024 else None
    except ValueError:
        received = None
    expected = _role(video or gemini_writer or gemini_replacement,
        request.get('nativeGatewayTransportRoute'),
        request['model'] if (gemini_writer or gemini_replacement) and not video
        else request['nativeSourceModel'] if video and flash_source else 'gemini-3.1-pro-low')
    expected.pop('requestedEffort')
    expected['providerOrigin'] = provider_origin
    expected = {'schema': SCHEMA, **expected}
    if video:
        expected.update(requestedFps=2, requestedResolution='MEDIA_RESOLUTION_HIGH')
    if received != expected:
        # Never include untrusted header data in exception text or stored state.
        raise ConfigurationMismatch('模型网关实际角色与任务冻结配置不一致，已停止采用本次输出')
    return {**deepcopy(expected), 'gatewayConfigurationObserved': True,
        'providerExecutionVerified': False, **({'providerSamplingVerified': False} if video else {})}



def _historical_origin(origin):
    if not isinstance(origin, str) or origin not in HISTORICAL_PROVIDER_ORIGINS:
        raise ConfigurationMismatch('历史模型网址不是已封存的接口')
    return origin


def _preserve_historical_provider_roles(expected, stored):
    """Recreate display roles using their sealed origin; never mutate stored data."""
    roles = stored.get('roles')
    if not isinstance(roles, dict):
        raise ConfigurationMismatch('历史实际执行角色配置无效')
    origins = set()
    for name, role in expected['roles'].items():
        if role.get('providerOrigin') == 'local':
            continue
        saved = roles.get(name)
        if not isinstance(saved, dict):
            raise ConfigurationMismatch('历史实际执行角色配置无效')
        origin = _historical_origin(saved.get('providerOrigin'))
        origins.add(origin)
        role['providerOrigin'] = origin
    if len(origins) != 1:
        raise ConfigurationMismatch('历史实际执行角色网址不一致')
    return expected


def _observe_historical_gateway_configuration(headers, request, *, video, provider_origin):
    """Read sealed observations only; this function never admits a request URL."""
    return _observe_gateway_configuration(headers, request, video=video,
        provider_origin=_historical_origin(provider_origin))


def _historical_original_manifest(manifest, route):
    """Validate the closed v2 display contract; never admit a v2 request/run."""
    fingerprint = manifest.get('runtimeFingerprint')
    source_manifest = manifest.get('sourceManifestSHA256')
    if (not isinstance(fingerprint, str) or not _SHA.fullmatch(fingerprint)
            or (source_manifest is not None and (not isinstance(source_manifest, str)
                or not _SHA.fullmatch(source_manifest)))):
        raise ConfigurationMismatch('历史实际执行配置指纹无效')
    return {'schema': SCHEMA, 'engine': 'native-http-v1', 'profile': PROFILE,
        'planVersion': HISTORICAL_READ_ONLY_PLAN_VERSION,
        'runtimeFingerprint': fingerprint, 'sourceManifestSHA256': source_manifest,
        'roles': {'videoReader': _role(True, route), 'outlineWriter': _role(False, route), 'coreWriter': _role(False, route)},
        'media': {'input': 'complete-original-mp4-with-audio', 'localFramesExtracted': 0,
            'requestedFps': 2, 'requestedResolution': 'MEDIA_RESOLUTION_HIGH', 'providerSamplingVerified': False},
        'modelReviewPerformed': False, 'contentRevisionEnabled': False, 'programValidationOnly': True,
        'sourceSupplementLimit': 1, 'modelGlobalConcurrency': 4,
        'templateNetCharacters': [50, 200, 500], 'tolerancePercent': 10}


def _same_closed_manifest(clean, stored):
    # JSON equality also rejects bool-for-int, floats-for-int and extra fields.
    try:
        return json.dumps(clean, sort_keys=True, separators=(',', ':'), allow_nan=False) == json.dumps(
            stored, sort_keys=True, separators=(',', ':'), allow_nan=False)
    except (TypeError, ValueError):
        return False


def public_execution_manifest(manifest, sessions, pixel_preparations=None, current_execution_id=None):
    if isinstance(manifest, dict) and manifest.get('profile') == 'desktop-agent-v1':
        if manifest.get('engine') not in ('codex-app-server', 'gemini-native') or not _SHA.fullmatch(str(manifest.get('runtimeFingerprint', ''))):
            raise ConfigurationMismatch('桌面代理实际运行配置无效')
        if manifest.get('engine') == 'gemini-native':
            from native_video_evidence import (GEMINI_WRITER_PROFILE, GEMINI4_WRITER_PROFILE,
                GEMINI4_SOURCE_MODEL, GEMINI_SOURCE_MODELS)
            writer_model = manifest.get('roles', {}).get('outlineWriter', {}).get('model')
            if writer_model not in GEMINI_SOURCE_MODELS:
                raise ConfigurationMismatch('Gemini写作持久配置缺少受支持的实际模型')
            route = manifest.get('roles', {}).get('outlineWriter', {}).get('networkRoute')
            request = {'kind': 'original', 'desktopAgentWorkflow': 'desktop-agent-v1',
                'nativeWorkflowProfile': GEMINI4_WRITER_PROFILE if writer_model == GEMINI4_SOURCE_MODEL else GEMINI_WRITER_PROFILE,
                'model': writer_model,
                'effort': 'provider_default', 'originalNativeVideoEvidence': True,
                'originalNativeAllGemini': True, 'originalNativeOnePass': False,
                'nativeSourceModel': writer_model, 'nativeSourceEffort': 'provider_default',
                'nativeVideoMediaProfile': MEDIA_PROFILE, 'actualEngine': 'gemini-native',
                'nativeGatewayTransportRoute': route, 'tolerancePercent': manifest.get('tolerancePercent')}
            if 'modelTransition' in manifest:
                request['modelTransition'] = deepcopy(manifest['modelTransition'])
            expected = _preserve_historical_provider_roles(
                build_execution_manifest(request, manifest), manifest)
            frozen = deepcopy(manifest)
            if not isinstance(frozen.get('gatewayObservations'), list):
                raise ConfigurationMismatch('Gemini写作缺少网关观察列表')
            frozen['gatewayObservations'] = []
            if not _same_closed_manifest(expected, frozen):
                raise ConfigurationMismatch('Gemini写作持久实际执行配置已经变化')
            observations = []
            for label, saved in sessions.items() if isinstance(sessions, dict) else []:
                if not isinstance(saved, dict) or not isinstance(label, str):
                    continue
                if current_execution_id is not None and saved.get('executionId') != current_execution_id:
                    continue
                if re.fullmatch(r'desktop-read-[1-9]\d*(?:-retry-\d+)?', label) or label.startswith('desktop-tool-'):
                    role = 'videoReader'
                elif re.fullmatch(r'gemini-(?:write-[1-9]\d*|identity)-[a-f0-9]{12}', label):
                    role = 'outlineWriter'
                elif re.fullmatch(r'gemini-core-[a-f0-9]{12}', label):
                    role = 'coreWriter'
                else:
                    continue
                observed = saved.get('responseDiagnostics', {}).get('gatewayConfiguration')
                if not isinstance(observed, dict):
                    continue
                video = saved.get('transport') == 'gemini-native-video'
                if not video and saved.get('transport') != 'gemini-native-text':
                    raise ConfigurationMismatch('Gemini网关观察包含不同传输协议')
                if role == 'videoReader' and not video:
                    raise ConfigurationMismatch('Gemini读取角色缺少完整视频请求')
                checked = _observe_historical_gateway_configuration({HEADER: gateway_configuration_header({key: value
                    for key, value in observed.items() if key not in
                    ('gatewayConfigurationObserved', 'providerExecutionVerified', 'providerSamplingVerified')})}, request, video=video,
                    provider_origin=expected['roles'][role]['providerOrigin'])
                observations.append({'role': role,
                    'status': saved['status'] if saved.get('status') in ('starting', 'running', 'completed', 'failed', 'cancelled') else 'unknown',
                    'httpStatus': saved.get('responseDiagnostics', {}).get('httpStatus'), **checked})
            expected['gatewayObservations'] = observations
            return expected
        return deepcopy(manifest)
    if isinstance(manifest, dict) and manifest.get('profile') == 'replacement-native-canonical-hybrid-v1':
        from replacement_native_canonical_hybrid import build_replacement_execution_manifest
        source = manifest.get('source', {})
        mapping = manifest.get('directMapping', {})
        if (not isinstance(source, dict) or set(source) != {'kind', 'sourceSha256', 'rulesSha256', 'targetEpisodes'}
                or source['kind'] not in ('canonical-xlsx', 'generated-outline')
                or not all(isinstance(source[key], str) and _SHA.fullmatch(source[key]) for key in ('sourceSha256', 'rulesSha256'))
                or not isinstance(source['targetEpisodes'], list) or not source['targetEpisodes']
                or any(type(item) is not int or item < 1 for item in source['targetEpisodes'])
                or source['targetEpisodes'] != sorted(set(source['targetEpisodes']))
                or type(mapping.get('mappingRequiresModel')) is not bool):
            raise ConfigurationMismatch('替换持久来源或范围配置不匹配')
        needs_model = mapping['mappingRequiresModel']
        prepared = {'profile': 'replacement-native-canonical-hybrid-v1',
            'planVersion': 'canonical-map-then-narrative-v1',
            'source': {'kind': source['kind'], 'sha256': source['sourceSha256']},
            'rules': {'sha256': source['rulesSha256']}, 'targetEpisodes': source['targetEpisodes'],
            'rulesParsed': [{'kind': 'mixed' if needs_model else 'name',
                'confidence': 'ambiguous' if needs_model else 'clear'}]}
        route = manifest.get('roles', {}).get('complexWriter', {}).get('networkRoute')
        try:
            clean = build_replacement_execution_manifest(prepared, manifest, network_route=route)
        except ValueError:
            raise ConfigurationMismatch('替换持久实际执行配置不匹配') from None
        if manifest.get('engine') == 'gemini-native':
            model = manifest.get('roles', {}).get('complexWriter', {}).get('model')
            profile = manifest.get('geminiReplacementProfile')
            from native_video_evidence import (GEMINI38_REPLACEMENT_PROFILE,
                GEMINI4_REPLACEMENT_PROFILE)
            supported = {GEMINI38_REPLACEMENT_PROFILE: 'gemini-3.8-flash-high',
                GEMINI4_REPLACEMENT_PROFILE: 'gemini-4-argon-high'}
            if profile not in supported or model != supported[profile]:
                raise ConfigurationMismatch('Gemini替换持久模型或profile无效')
            role = {'model': model, 'requestedEffort': 'provider_default',
                'effectiveEffort': 'provider_default', 'transport': 'gemini-generate-content',
                'networkRoute': route, 'providerOrigin': PROVIDER_ORIGIN,
                'endpoint': '/v1beta/models/' + model + ':generateContent'}
            for name in ('mapping', 'complexWriter', 'compactReviewer', 'coreWriter'):
                if name == 'mapping' and clean['roles'][name]['model'] == 'program':
                    continue
                clean['roles'][name] = deepcopy(role)
            clean['engine'] = 'gemini-native'
            clean['geminiReplacementProfile'] = profile
        clean = _preserve_historical_provider_roles(clean, manifest)
        if clean != manifest:
            raise ConfigurationMismatch('替换持久实际执行配置已经变化')
        observations = []
        role_labels = {'mapping': 'mapping', 'complex-write': 'complexWriter',
            'complex-repair': 'complexWriter', 'compact-review': 'compactReviewer', 'build-core': 'coreWriter'}
        request = {'replacementNativeCanonicalHybrid': True,
            'nativeGatewayTransportRoute': route,
            'nativeWorkflowProfile': manifest.get('geminiReplacementProfile'),
            'model': clean['roles']['complexWriter'].get('model'),
            'effort': 'provider_default', 'kind': 'replacement',
            'originalNativeVideoEvidence': False, 'originalNativeAllGemini': False,
            'actualEngine': 'gemini-native'}
        for label, saved in sessions.items() if isinstance(sessions, dict) else []:
            matched = re.fullmatch(r'replacement-(mapping|complex-write|complex-repair|compact-review|build-core)-[a-f0-9]{10}-http-[0-2]', label)
            if not matched or not isinstance(saved, dict): continue
            observed = saved.get('responseDiagnostics', {}).get('gatewayConfiguration')
            if not isinstance(observed, dict): continue
            role = role_labels[matched[1]]
            if clean['roles'][role]['model'] == 'program':
                raise ConfigurationMismatch('程序映射配置不能包含模型映射调用')
            checked = _observe_historical_gateway_configuration({HEADER: gateway_configuration_header({key: value for key, value in observed.items()
                if key not in ('gatewayConfigurationObserved', 'providerExecutionVerified')})}, request, video=False,
                provider_origin=clean['roles'][role]['providerOrigin'])
            observations.append({'role': role,
                'status': saved['status'] if saved.get('status') in ('starting', 'running', 'completed', 'failed', 'cancelled') else 'unknown',
                'httpStatus': saved.get('responseDiagnostics', {}).get('httpStatus'), **checked})
        if manifest.get('engine') == 'gemini-native':
            for label, saved in sessions.items() if isinstance(sessions, dict) else []:
                if not isinstance(saved, dict) or not isinstance(label, str):
                    continue
                if re.fullmatch(r'gemini-mapping-[a-f0-9]{12}', label):
                    role = 'mapping'
                elif re.fullmatch(r'gemini-write-[1-9]\d*(?:-[1-9]\d*)?-[a-f0-9]{12}', label):
                    role = 'complexWriter'
                elif re.fullmatch(r'gemini-core-[a-f0-9]{12}', label):
                    role = 'coreWriter'
                else:
                    continue
                observed = saved.get('responseDiagnostics', {}).get('gatewayConfiguration')
                if not isinstance(observed, dict):
                    continue
                checked = observe_gateway_configuration({HEADER: gateway_configuration_header({key: value for key, value in observed.items()
                    if key not in ('gatewayConfigurationObserved', 'providerExecutionVerified')})}, request, video=False)
                observations.append({'role': role,
                    'status': saved['status'] if saved.get('status') in ('starting', 'running', 'completed', 'failed', 'cancelled') else 'unknown',
                    'httpStatus': saved.get('responseDiagnostics', {}).get('httpStatus'), **checked})
        clean['gatewayObservations'] = observations
        performed = any(row['role'] == 'compactReviewer' and row['status'] == 'completed' for row in observations)
        clean['modelReviewPerformed'] = performed
        clean['review']['performed'] = performed
        return clean
    if not isinstance(manifest, dict) or manifest.get('schema') != SCHEMA or manifest.get('profile') != PROFILE:
        return None
    # Stored manifests are generated locally; recreate public fields through a
    # strict contract rather than passing arbitrary nested dictionaries to UI.
    roles = manifest.get('roles')
    if not isinstance(roles, dict) or not isinstance(roles.get('videoReader'), dict):
        raise ConfigurationMismatch('持久实际执行角色配置无效')
    route = roles['videoReader'].get('networkRoute')
    request = {'originalNativeOnePass': True, 'kind': 'original', 'nativeWorkflowProfile': PROFILE,
        'model': 'gpt-6.1-sol', 'effort': 'ultra', 'originalNativeVideoEvidence': True,
        'workflowPlanVersion': PLAN_VERSION, 'sourceSupplementLimit': 1, 'modelGlobalConcurrency': 4,
        'nativeSourceModel': 'gemini-3.1-pro-low', 'nativeSourceEffort': 'provider_default',
        'nativeVideoMediaProfile': MEDIA_PROFILE, 'tolerancePercent': 10,
        'nativeGatewayTransportRoute': route}
    if manifest.get('planVersion') == PLAN_VERSION:
        clean = build_execution_manifest(request, manifest)
    elif manifest.get('planVersion') == HISTORICAL_READ_ONLY_PLAN_VERSION:
        clean = _historical_original_manifest(manifest, route)
    else:
        raise ConfigurationMismatch('持久实际执行计划版本不受支持')
    clean = _preserve_historical_provider_roles(clean, manifest)
    if not _same_closed_manifest(clean, manifest):
        raise ConfigurationMismatch('持久实际执行配置已经变化')
    observations = []
    for label, saved in sessions.items() if isinstance(sessions, dict) else []:
        if not isinstance(saved, dict):
            continue
        observed = saved.get('responseDiagnostics', {}).get('gatewayConfiguration')
        if not isinstance(observed, dict):
            continue
        video = (label.startswith('onepass-read-video-') or
                 label.startswith('evidence-flow-source-supplement-') or
                 re.fullmatch(r'onepass-cast-index-[1-9][0-9]*-http-[0-2]', label) is not None)
        writer = label.startswith('onepass-write-outline-')
        core = label.startswith('onepass-build-core-')
        if not (video or writer or core):
            continue
        checked = _observe_historical_gateway_configuration({HEADER: gateway_configuration_header({key: value for key, value in observed.items()
            if key not in ('gatewayConfigurationObserved', 'providerExecutionVerified', 'providerSamplingVerified')})}, request, video=video,
            provider_origin=clean['roles']['videoReader' if video else 'outlineWriter' if writer else 'coreWriter']['providerOrigin'])
        observations.append({'role': 'videoReader' if video else 'outlineWriter' if writer else 'coreWriter',
            'status': saved['status'] if saved.get('status') in ('starting', 'running', 'completed', 'failed', 'cancelled') else 'unknown',
            'httpStatus': saved.get('responseDiagnostics', {}).get('httpStatus'), **checked})
    clean['gatewayObservations'] = observations
    if clean['media'].get('sourcePixelEvidenceProfile') == 'owned-source-pixel-evidence-v1':
        if current_execution_id is not None and (not isinstance(current_execution_id, str) or not current_execution_id):
            raise ConfigurationMismatch('辅助像素实际计数缺本次执行身份')
        rows = []
        for label, saved in sessions.items() if isinstance(sessions, dict) else []:
            if not isinstance(saved, dict) or not label.startswith('evidence-flow-source-supplement-'):
                continue
            if current_execution_id is not None and saved.get('executionId') != current_execution_id:
                continue
            binding = saved.get('sourcePixelEvidenceBinding')
            if binding is None:
                continue
            count = saved.get('localFramesExtracted')
            images = saved.get('inputImages')
            if (not isinstance(binding, dict) or type(count) is not int or not 1 <= count <= 8
                    or type(images) is not int or images != count
                    or type(binding.get('localFramesExtracted')) is not int or type(binding.get('inputImages')) is not int
                    or binding.get('localFramesExtracted') != count or binding.get('inputImages') != images):
                raise ConfigurationMismatch('持久辅助像素实际计数或会话绑定不同')
            http_count = saved.get('httpRequests')
            if type(http_count) is not int or http_count not in (0, 1):
                raise ConfigurationMismatch('持久辅助像素HTTP计数无效')
            rows.append({'session': label, 'inputImages': images,
                'httpRequests': http_count, 'submittedInputImages': images * http_count,
                'imageBundleSHA256': binding.get('imageBundleSHA256')})
        preparations = []
        if pixel_preparations is not None and not isinstance(pixel_preparations, dict):
            raise ConfigurationMismatch('持久辅助像素准备记录无效')
        for stage, saved in (pixel_preparations or {}).items():
            if isinstance(saved, dict) and current_execution_id is not None and saved.get('executionId') != current_execution_id:
                continue
            binding = saved.get('binding') if isinstance(saved, dict) else None
            count = binding.get('localFramesExtracted') if isinstance(binding, dict) else None
            if (not isinstance(stage, str) or re.fullmatch(r'evidence-flow-source-supplement-[1-9][0-9]*(?:-protocol-correction)?', stage) is None
                    or saved.get('profile') != 'source-pixel-preparation-record-v1'
                    or not isinstance(saved.get('executionId'), str) or not saved['executionId']
                    or type(count) is not int or not 1 <= count <= 8
                    or type(binding.get('inputImages')) is not int or binding['inputImages'] != count
                    or binding.get('profile') != 'source-pixel-evidence-binding-v1'
                    or binding.get('policy') != clean['media']['sourcePixelEvidencePolicy']
                    or not isinstance(binding.get('imageBundleSHA256'), str)
                    or not _SHA.fullmatch(binding['imageBundleSHA256'])
                    or binding.get('helperSources') != {'source_pixel_evidence.py': clean['media']['sourcePixelEvidenceHelperSHA256']}):
                raise ConfigurationMismatch('持久辅助像素准备记录与固定执行配置不同')
            preparations.append({'stage': stage, 'executionId': saved['executionId'],
                'localFramesExtracted': count, 'imageBundleSHA256': binding['imageBundleSHA256']})
        clean['media']['actualLocalFramesExtracted'] = sum(row['localFramesExtracted'] for row in preparations)
        clean['media']['actualPreparedImages'] = clean['media']['actualLocalFramesExtracted']
        clean['media']['submittedInputImages'] = sum(row['submittedInputImages'] for row in rows)
        clean['media']['actualPreparationRecords'] = preparations
        clean['media']['actualCountsFromSessions'] = rows
    return clean
