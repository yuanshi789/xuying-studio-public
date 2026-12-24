"""Strict route selector for the independent replacement candidate."""
from __future__ import annotations

import re
from replacement_native_canonical_hybrid import PROFILE, PLAN_VERSION, ReplacementInputError, prepare_replacement, normalize_source_reference

FLAG = 'replacementNativeCanonicalHybrid'


def enabled(request: dict) -> bool:
    if request.get(FLAG) is not True:
        return False
    # New desktop requests share the source/canonical contract, but their
    # actual Codex effort is max. Stored non-desktop hybrid requests keep
    # their original ultra request contract and independent HTTP workflow.
    desktop = False
    if 'desktopAgentWorkflow' in request:
        from desktop_agent_workflow import enabled as desktop_enabled
        desktop = desktop_enabled(request)
    from native_video_evidence import desktop_gemini_replacement_enabled
    gemini = desktop_gemini_replacement_enabled(request)
    gemini_model = request.get('model') if gemini else None
    expected = {'kind': 'replacement', 'replacementWorkflowProfile': PROFILE,
        'replacementPlanVersion': PLAN_VERSION,
        'model': gemini_model if gemini else 'gpt-6.1-sol',
        'effort': 'provider_default' if gemini else 'max' if desktop else 'ultra',
        'tolerancePercent': 10, 'replacementTargetScope': 'explicit-rule-union', 'useModelForReplacementBody': True, 'maxContentRepairRounds': 1}
    for field, value in expected.items():
        if type(request.get(field)) is not type(value) or request.get(field) != value:
            raise ReplacementInputError(f'替换请求{field}未冻结为独立流程')
    if request.get('nativeGatewayTransportRoute') not in {'direct_https', 'http_proxy'}:
        raise ReplacementInputError('替换请求网络路由未显式冻结')
    target = request.get('targetEpisodes')
    if (not isinstance(target, list) or not target
            or any(type(item) is not int or item < 1 for item in target)
            or target != sorted(set(target))):
        raise ReplacementInputError('替换目标集数必须是递增去重整数')
    inputs = request.get('input')
    if not isinstance(inputs, dict):
        raise ReplacementInputError('替换请求input必须是来源引用对象')
    source = inputs.get('source')
    if not isinstance(source, dict):
        raise ReplacementInputError('替换原文来源缺失')
    normalize_source_reference(source)
    reference = inputs.get('replacement')
    if (not isinstance(reference, dict) or not re.fullmatch(r'[a-f0-9]{64}', str(reference.get('sha256', '')))
            or not isinstance(reference.get('workbookCanonical'), dict)):
        raise ReplacementInputError('替换新流程必须携带替换表canonical快照')
    from canonical_xlsx import validate_snapshot
    validate_snapshot(reference['workbookCanonical'], reference['sha256'])
    return True


def prepare_request(request: dict) -> dict:
    if enabled(request) is not True:
        raise ReplacementInputError('替换新流程必须显式启用，不允许回退旧路由')
    prepared = prepare_replacement(source_reference=request['input']['source'],
        replacement_reference=request['input']['replacement'], expected_episodes=request['targetEpisodes'])
    prepared['requestIdentity'] = {key: request.get(key) for key in
        ('jobId', 'revision', 'inputFingerprint', 'targetEpisodes')}
    prepared['networkRoute'] = request['nativeGatewayTransportRoute']
    return prepared


def stop_contract(request: dict) -> dict:
    if enabled(request) is not True:
        raise ReplacementInputError('停止合同必须绑定替换新流程')
    return {'accepted': True, 'publishPartial': False, 'allowNewModelCalls': False,
        'preserveCanonicalInputs': True, 'profile': PROFILE}
