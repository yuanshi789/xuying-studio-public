"""Reconcile an audited pre-network rejection without inventing a model call.

The compatibility case is one immutable published runtime whose image-count
check precedes save_session, reserve_model_call and the HTTP opener. A missing
session alone is never sufficient. Old runs and their budgets are not edited.
"""
from copy import deepcopy
import re

import desktop_name_assertion_proof as proof
import desktop_semantic_recovery as semantic
import validation as v

PROTOCOL = 'desktop-attribution-unsent-reconciliation-v1'
STATUS = 'not-sent'
PLAN_KEY = 'desktop-name-assertion-v1'
LEGACY_RUNTIME = '8cba95ba83fa773c8e37789175e080e8994be4d415c8729bdd1b7d5e01782b50'
LEGACY_MANIFEST = '8a748d4361b9eb15a63c9bec795eebfb4608d8d6df699d15e6970131f5b37998'
LEGACY_SOURCES = {
    'native_gemini_video_transport.py': '7ecb397a38e617481f58af3c4bb331b26ecdc8b33b75e8d8b068f01948b567f3',
    'gemini_desktop_workflow.py': '0865d394f034d4ba7017ba9931edda056163197cf7ad64b5e335b76f1ea9580e',
    'desktop_semantic_recovery_runtime.py': '73be39d9470e2129f875aa76aa75280e0418a228df0368b32abc6d6dd7695fb4',
}


def _invalid(message):
    return proof.invalid('归属收尾未发送证明无效：' + message)


def _original(row):
    for key in ('unsentRecovery', 'reservationRecovery'):
        if key in row:
            return row[key]['reservation']
    return row


def known_legacy(flow, record):
    """Only select the audited compatibility path; this is not its proof."""
    run = flow._content_block_ancestor(record.get('runId'))
    return run.get('runtimeFingerprint') == LEGACY_RUNTIME and not run.get('sessions', {}).get(record.get('session'))


def recover(flow, ledger, reserved):
    flow.active()
    if (not isinstance(reserved, dict) or reserved.get('status') != 'reserved'
            or any(key in reserved for key in ('unsentRecovery', 'reservationRecovery', 'sessionSummary', 'sessionSha256'))
            or reserved.get('requestProtocol') != semantic.PROTOCOL
            or reserved.get('kind') != 'video' or reserved.get('mode') != 'video'
            or type(reserved.get('targetEpisode')) is not int or reserved['targetEpisode'] <= 0
            or not isinstance(reserved.get('frames'), list) or not 24 < len(reserved['frames']) <= 48
            or not re.fullmatch('gemini-attribution-completion-' + str(reserved['targetEpisode']) + '-[a-f0-9]{12}',
                str(reserved.get('session', '')))):
        raise _invalid('不是已审计的25至48张原图预留')
    run_id = reserved.get('runId')
    run = flow._content_block_ancestor(run_id)
    sources = run.get('runtimeSources', {})
    if (run_id == flow.ctx.run_id or run.get('runId') != run_id
            or run.get('status') != 'failed' or run.get('quiescent') is not True
            or run.get('stopRequested') is not False or type(run.get('modelCalls')) is not int or run['modelCalls'] != 0
            or run.get('sessions') != {} or run.get('process') is not None or run.get('processes') != {}
            or run.get('runtimeFingerprint') != LEGACY_RUNTIME or v.digest(sources) != LEGACY_RUNTIME
            or run.get('sourceManifestSHA256') != LEGACY_MANIFEST
            or any(sources.get(key) != sha for key, sha in LEGACY_SOURCES.items())
            or run.get('issues') != [{'code': 'DESKTOP_NAME_ASSERTION_INVALID',
                'message': '归属收尾请求状态未知，保留预留且禁止重发'}]):
        raise _invalid('历史版本、终态、零HTTP或确定拒绝路径不匹配')
    old_request = flow.ctx.store.request(run_id)
    if old_request.get('expectedRuntimeFingerprint') != LEGACY_RUNTIME:
        raise _invalid('历史请求未绑定该发布版本')
    # The source checkpoint is read only. No absent slot is reconstructed from
    # current user data, no history is overwritten, and no budget is removed.
    old_plan = flow.ctx.store.load_checkpoint(run_id, PLAN_KEY)
    if not isinstance(old_plan, dict):
        raise _invalid('原始检查点缺失')
    old_extension = old_plan.get('adaptiveNameEvidence', {})
    old_ledger = old_extension.get(semantic.KEY, {}).get(str(reserved['targetEpisode']), {})
    old_rows = old_ledger.get('requests', [])
    rows = ledger.get('requests', [])
    if (old_plan.get('id') != old_extension.get('parentPlanId')
            or old_extension.get('id') != ledger.get('parentExtensionId')
            or {key: value for key, value in old_ledger.items() if key != 'requests'}
                != {key: value for key, value in ledger.items() if key != 'requests'}
            or not 0 < len(old_rows) <= len(rows) <= 3
            or sum(row == reserved for row in old_rows) != 1
            or any(old != _original(current) for old, current in zip(old_rows, rows))):
        raise _invalid('原始检查点预留、顺序或持久预算不匹配')
    # Rebuild the request material and schema independently of mutable ledger
    # diagnostics. The identical old checkpoint supplies the immutable wire.
    _prompt, schema = proof._wire_order(reserved)
    if reserved.get('schemaSha256') != v.digest(schema):
        raise _invalid('原始请求schema不一致')
    source_sha = v.digest(run)
    if v.digest(flow._content_block_ancestor(run_id)) != source_sha:
        raise _invalid('历史运行在核对期间发生变化')
    return {**deepcopy(reserved), 'status': STATUS,
        'unsentRecovery': {'protocol': PROTOCOL, 'reservation': deepcopy(reserved),
            'sourceRunId': run_id, 'sourceStateSha256': source_sha,
            'sourceCheckpointSha256': v.digest(old_plan), 'sourceRequestSha256': v.digest(old_request),
            'runtimeFingerprint': LEGACY_RUNTIME, 'sourceManifestSHA256': LEGACY_MANIFEST,
            'rejectionCode': 'INVALID_NATIVE_IMAGES', 'rejectionBoundary': 'before-save-session-and-reserve-model-call',
            'originalImageCount': len(reserved['frames']), 'legacyMaximumAttachments': 24,
            'httpRequests': 0, 'httpRequestBodySent': False, 'modelCallsReserved': 0}}


def validate(flow, ledger, record):
    evidence = record.get('unsentRecovery')
    if not isinstance(evidence, dict) or evidence.get('protocol') != PROTOCOL or record.get('status') != STATUS:
        raise _invalid('未发送投影没有有效来源证明')
    expected = recover(flow, ledger, evidence.get('reservation'))
    if record != expected:
        raise _invalid('未发送来源投影被修改')
    return True


def assert_retained_history(flow, ledgers, history):
    """Zero-HTTP slots still consume durable budget even without a session."""
    for run_id, state in history:
        if state.get('runtimeFingerprint') != LEGACY_RUNTIME:
            continue
        saved = flow.ctx.store.load_checkpoint(run_id, PLAN_KEY)
        old_ledgers = saved.get('adaptiveNameEvidence', {}).get(semantic.KEY, {}) if isinstance(saved, dict) else {}
        for target, old in old_ledgers.items():
            for record in old.get('requests', []):
                if record.get('runId') != run_id or record.get('status') != 'reserved':
                    continue
                current = ledgers.get(target, {}).get('requests', [])
                if sum(_original(row) == record for row in current) != 1:
                    raise _invalid('已存在的历史预留被删除或重复，不能重置预算')
