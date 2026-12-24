"""Fenced, crash-safe state for one isolated outline runner (no credentials stored)."""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat as stat_module
import threading
from safe_provider_error import public_provider_http_error
from effective_execution_config import PROFILE, PLAN_VERSION, ConfigurationMismatch, build_execution_manifest, public_execution_manifest, configured_transport_route
from budget_policy import LEGACY_MAX_MODEL_CALLS, MAX_MODEL_CALLS, model_call_limit, validate_upgrade_proof

TERMINAL = {"completed", "needs_review", "failed", "stopped"}

# Result/receipt/evidence payloads can grow to tens of megabytes. Control
# callers only need this bounded projection; it is persisted beside state.json
# so polling and stop requests never deserialize the full result document.
CONTROL_FIELDS = (
    "desktopAgentWorkflow", "actualEngine",
    "runId", "jobId", "revision", "inputFingerprint", "kind", "status",
    "progress", "quiescent", "stopRequested", "executionId", "budgetSeconds",
    "maxModelCalls", "threadId", "turnId", "modelCalls", "createdAt", "updatedAt",
    "runtimeVersion", "runtimeFingerprint", "sourceManifestSHA256",
)
CONTROL_PIPELINE_FIELDS = (
    "startedAt", "stage", "videoReadCount", "generatedCount", "totalEpisodes",
    "elapsedSeconds", "transportRetryCount",
)
PROGRESS_IDENTITY_FIELDS = ("runId", "jobId", "revision", "inputFingerprint", "executionId")

# A model turn must not be able to consume the whole workflow budget.  Keep
# this limit in the runner (rather than relying on a caller to pass a small
# timeout) so resumed/directly-created jobs get the same protection.
DEFAULT_STAGE_TIMEOUT_SECONDS = 900
MAX_STAGE_TIMEOUT_SECONDS = 900

# Legacy callers did not send runner budgets. Keep their time ceilings while
# sizing model-call capacity for the existing bounded stages of the manifest.
LEGACY_BUDGET_EPISODE_LIMIT = 20
LEGACY_BUDGET_SECONDS = 3600
MAX_BUDGET_SECONDS = 86400


class RunnerError(Exception):
    def __init__(self, code: str, message: str, http_status: int = 409):
        super().__init__(message)
        self.code, self.message, self.http_status = code, message, http_status


class RunCancelled(Exception):
    pass


def safe_diagnostic(value, secrets=(), limit: int = 1600) -> str:
    """Keep useful bounded diagnostics without persisting provider credentials."""
    text = str(value)
    for secret in secrets:
        if secret:
            text = text.replace(str(secret), "[REDACTED]")
    text = re.sub(r"\bsk-[A-Za-z0-9_-]+", "[REDACTED]", text)
    text = re.sub(r"(?i)\bBearer\s+[^\s,;\"']+", "Bearer [REDACTED]", text)
    text = re.sub(r'''(?i)(["']?(?:api[_-]?key|access[_-]?token|authorization|password|secret)["']?\s*[:=]\s*)("[^"]*"|'[^']*'|[^\s,;}]+)''',
                  r"\1[REDACTED]", text)
    return text[:limit]


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


PUBLIC_SESSION_PROFILE = 'native-current-session-timing-v1'
PUBLIC_SESSION_FIELDS = ('executionId', 'profile', 'transport', 'status', 'quiescent',
    'attemptId', 'startedAt', 'completedAt', 'durationSeconds', 'observedDurationSeconds',
    'cumulativeDurationSeconds', 'cumulativeDurationComplete', 'httpRequests')
PUBLIC_PIXEL_SESSION_FIELDS = ('sourcePixelEvidenceBinding', 'sourcePixelEvidence',
    'inputImages', 'localFramesExtracted', 'sourcePixelPreparationSeconds')
PUBLIC_PIXEL_BINDING_KEYS = {'profile', 'policy', 'logicalPlanSHA256', 'imageBundleSHA256',
    'imageSetSHA256', 'sourceVideoSHA256', 'sourceRawSHA256', 'ownedContractSHA256',
    'inputImages', 'localFramesExtracted', 'helperSources'}
PUBLIC_PIXEL_PLAN_KEYS = {'profile', 'policy', 'video', 'sourceRawSHA256', 'ownedContractSHA256',
    'frames', 'limits', 'selectionUsesOnlyOwnedEvidence', 'fullOriginalMP4Required', 'pixelTransform'}
PUBLIC_PIXEL_SLOT_KEYS = {'imageId', 'issueIds', 'sourceEvidenceIds', 'authorizedStart',
    'authorizedEnd', 'requestedTimeSeconds'}
PUBLIC_PIXEL_IMAGE_KEYS = PUBLIC_PIXEL_SLOT_KEYS | {'decodedPTSSeconds', 'originalFrameSHA256',
    'originalFrameWidth', 'originalFrameHeight', 'cropRectPixels', 'imageSHA256', 'imageBytes', 'mimeType'}


def _public_pixel_binding(value):
    if (not isinstance(value, dict) or set(value) != PUBLIC_PIXEL_BINDING_KEYS
            or value.get('profile') != 'source-pixel-evidence-binding-v1'
            or value.get('policy') != 'owned-source-pixel-evidence-policy-v1'
            or any(not isinstance(value[key], str) or not re.fullmatch(r'[a-f0-9]{64}', value[key])
                for key in PUBLIC_PIXEL_BINDING_KEYS if key.endswith('SHA256'))
            or any(type(value[key]) is not int or not 1 <= value[key] <= 8 for key in ('inputImages', 'localFramesExtracted'))
            or not isinstance(value.get('helperSources'), dict)
            or set(value['helperSources']) != {'source_pixel_evidence.py'}
            or not isinstance(value['helperSources']['source_pixel_evidence.py'], str)
            or not re.fullmatch(r'[a-f0-9]{64}', value['helperSources']['source_pixel_evidence.py'])):
        return None
    return deepcopy(value) if len(json.dumps(value, ensure_ascii=True)) <= 4096 else None


def _public_pixel_receipt(value):
    if (not isinstance(value, dict) or set(value) != {'profile', 'binding', 'logicalPlan', 'images',
            'extractionSeconds', 'programInferredFacts', 'factualAccuracyVerified'}
            or _public_pixel_binding(value.get('binding')) is None):
        return None
    plan, images = value.get('logicalPlan'), value.get('images')
    if (not isinstance(plan, dict) or set(plan) != PUBLIC_PIXEL_PLAN_KEYS
            or not isinstance(plan.get('video'), dict) or set(plan['video']) != {'episode', 'sha256', 'durationSeconds'}
            or not isinstance(plan.get('limits'), dict) or set(plan['limits']) != {'maxImages', 'maxImageBytes', 'maxTotalBytes'}
            or not isinstance(plan.get('frames'), list) or not 1 <= len(plan['frames']) <= 8
            or any(not isinstance(row, dict) or set(row) != PUBLIC_PIXEL_SLOT_KEYS for row in plan['frames'])
            or not isinstance(images, list) or not 1 <= len(images) <= 8
            or any(not isinstance(row, dict) or set(row) != PUBLIC_PIXEL_IMAGE_KEYS for row in images)):
        return None
    # The fixed keys cannot carry nested provider output through an ID/number slot.
    for row in [*plan['frames'], *images]:
        if (not isinstance(row['imageId'], str) or len(row['imageId']) > 64
                or any(not isinstance(row[key], list) or not 1 <= len(row[key]) <= 256
                    or any(not isinstance(item, str) or len(item) > 256 for item in row[key])
                    for key in ('issueIds', 'sourceEvidenceIds'))
                or any(type(row[key]) not in (int, float) or not math.isfinite(row[key])
                    for key in ('authorizedStart', 'authorizedEnd', 'requestedTimeSeconds'))):
            return None
    for row in images:
        if (any(type(row[key]) is not int for key in ('originalFrameWidth', 'originalFrameHeight', 'imageBytes'))
                or type(row['decodedPTSSeconds']) not in (int, float) or not math.isfinite(row['decodedPTSSeconds'])
                or any(not isinstance(row[key], str) or not re.fullmatch(r'[a-f0-9]{64}', row[key])
                    for key in ('originalFrameSHA256', 'imageSHA256'))
                or row['mimeType'] != 'image/png' or not isinstance(row['cropRectPixels'], list)
                or len(row['cropRectPixels']) != 4 or any(type(item) is not int for item in row['cropRectPixels'])):
            return None
    if (value['profile'] != 'owned-source-pixel-evidence-v1'
            or type(value['extractionSeconds']) not in (int, float) or not math.isfinite(value['extractionSeconds'])
            or type(value['programInferredFacts']) is not bool or type(value['factualAccuracyVerified']) is not bool
            or plan['profile'] != 'owned-source-pixel-evidence-v1' or plan['policy'] != 'owned-source-pixel-evidence-policy-v1'
            or type(plan['video']['episode']) is not int or not isinstance(plan['video']['sha256'], str)
            or not re.fullmatch(r'[a-f0-9]{64}', plan['video']['sha256'])
            or type(plan['video']['durationSeconds']) not in (int, float) or not math.isfinite(plan['video']['durationSeconds'])
            or any(not isinstance(plan[key], str) or not re.fullmatch(r'[a-f0-9]{64}', plan[key])
                for key in ('sourceRawSHA256', 'ownedContractSHA256'))
            or any(type(item) is not int for item in plan['limits'].values())
            or type(plan['selectionUsesOnlyOwnedEvidence']) is not bool or type(plan['fullOriginalMP4Required']) is not bool
            or plan['pixelTransform'] != 'decoded-rgb-full-frame-no-resampling'):
        return None
    return deepcopy(value) if len(json.dumps(value, ensure_ascii=True)) <= 256 * 1024 else None


def _public_pixel_session(row, projected):
    """Bounded pixel metadata; raw model output stays private in durable state."""
    if row.get('profile') != 'native-gemini-original-video-pixel-evidence-v1':
        return projected
    for key in PUBLIC_PIXEL_SESSION_FIELDS:
        if key not in row:
            continue
        value = row[key]
        if key == 'sourcePixelEvidenceBinding': value = _public_pixel_binding(value)
        elif key == 'sourcePixelEvidence': value = _public_pixel_receipt(value)
        elif key in ('inputImages', 'localFramesExtracted'):
            value = value if type(value) is int and 0 <= value <= 8 else None
        else: value = value if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None
        projected[key] = value
    original_receipt = row.get('nativeVideoReceipt')
    if isinstance(original_receipt, dict):
        projected['sourcePixelNativeVideoReceiptSHA256'] = digest(original_receipt)
    if 'turnMetrics' in row:
        metrics = row['turnMetrics']
        projected['turnMetrics'] = None
        if isinstance(metrics, list) and len(metrics) <= 3 and all(isinstance(item, dict) for item in metrics):
            values = []
            for metric in metrics:
                small = {key: _public_session_value(key, metric[key]) for key in
                    ('attemptId', 'transport', 'status', 'startedAt', 'completedAt', 'durationSeconds', 'httpRequests') if key in metric}
                for key in ('inputImages', 'localFramesExtracted'):
                    if key in metric: small[key] = metric[key] if type(metric[key]) is int and 0 <= metric[key] <= 8 else None
                if 'sourcePixelEvidenceBinding' in metric:
                    small['sourcePixelEvidenceBinding'] = _public_pixel_binding(metric['sourcePixelEvidenceBinding'])
                if isinstance(metric.get('nativeVideoReceipt'), dict):
                    small['sourcePixelNativeVideoReceiptSHA256'] = digest(metric['nativeVideoReceipt'])
                values.append(small)
            projected['turnMetrics'] = values
    return projected


def public_pixel_preparations(state):
    saved = state.get('sourcePixelPreparations')
    if not isinstance(saved, dict) or len(saved) > 1000:
        return None
    result = {}
    for label, row in saved.items():
        if (not isinstance(label, str) or not re.fullmatch(r'evidence-flow-source-supplement-[1-9][0-9]*(?:-protocol-correction)?', label)
                or not isinstance(row, dict) or set(row) != {'profile', 'executionId', 'binding', 'extractionSeconds'}
                or row['profile'] != 'source-pixel-preparation-record-v1'):
            return None
        result[label] = {'profile': row['profile'],
            'executionId': row['executionId'] if isinstance(row['executionId'], str) and len(row['executionId']) <= 256 else None,
            'binding': _public_pixel_binding(row['binding']),
            'extractionSeconds': row['extractionSeconds'] if type(row['extractionSeconds']) in (int, float)
                and math.isfinite(row['extractionSeconds']) and row['extractionSeconds'] >= 0 else None}
    return result


def _public_session_value(key, value):
    if value is None:
        return None
    if key in ('quiescent', 'cumulativeDurationComplete'):
        return value if type(value) is bool else None
    if key == 'httpRequests':
        return value if type(value) is int and value >= 0 else None
    if key in ('durationSeconds', 'observedDurationSeconds', 'cumulativeDurationSeconds'):
        return value if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None
    return value if isinstance(value, str) else None


def public_session_ledger(state: dict) -> tuple[dict | None, dict]:
    """Publish actual owned timing fields, never requests, raw or credentials.

    Missing/malformed persisted sessions remain unknown. An empty dictionary
    is published only when the durable state really has a known empty map.
    Preserve old execution identities; callers may not count them as new.
    """
    saved = state.get('sessions')
    known = isinstance(saved, dict) and all(isinstance(name, str) and isinstance(row, dict)
        for name, row in saved.items())
    sessions = ({name: _public_pixel_session(row, {key: _public_session_value(key, row[key]) for key in PUBLIC_SESSION_FIELDS if key in row})
        for name, row in saved.items()} if known else None)
    execution = state.get('executionId')
    current = ({name: row for name, row in sessions.items() if row.get('executionId') == execution}
        if sessions is not None and isinstance(execution, str) and execution else {})
    identities_known = known and all(isinstance(row.get('executionId'), str) and bool(row['executionId'])
        for row in sessions.values())
    counts_known = identities_known and (isinstance(execution, str) and bool(execution) or not sessions) and all(type(row.get('httpRequests')) is int and row['httpRequests'] >= 0
        for row in current.values())
    all_counts_known = known and all(type(row.get('httpRequests')) is int and row['httpRequests'] >= 0
        for row in sessions.values())
    durations_complete = counts_known and all(row.get('cumulativeDurationComplete') is True
        and type(row.get('cumulativeDurationSeconds')) in (int, float)
        and math.isfinite(row['cumulativeDurationSeconds'])
        and row['cumulativeDurationSeconds'] >= 0 for row in current.values() if row['httpRequests'])
    ledger = {'profile': PUBLIC_SESSION_PROFILE, 'executionId': execution, 'known': known, 'identitiesKnown': identities_known,
        'sessionsSha256': digest(sessions) if known else None,
        'currentModelCalls': sum(row['httpRequests'] for row in current.values()) if counts_known else None,
        'currentModelSeconds': round(sum(row['cumulativeDurationSeconds'] for row in current.values()
            if row.get('httpRequests')), 6) if durations_complete else None,
        'runModelCalls': sum(row['httpRequests'] for row in sessions.values()) if all_counts_known else None,
        'allCurrentDurationsComplete': durations_complete,
        'currentSessionCount': len(current) if identities_known else None,
        'retainedSessionCount': len(sessions) - len(current) if identities_known else None}
    return sessions, ledger


def runtime_identity(root: Path | None = None) -> dict:
    root = root or Path(__file__).resolve().parent
    names = {"workflow.py", "autonomous_workflow.py", "compact_evidence.py", "workbook_evidence.py", "core_evidence.py", "draft_importer.py", "media_tools.py", "validation.py",
             "name_evidence.py", "proper_name_review.py", "frame_text_hints.py", "prebuilt_evidence.py",
             "tail_evidence.py", "original_joint_author.py", "original_joint_runtime.py",
             "original_decisions_protocol.py", "original_decisions_runtime.py", "original_decisions_workflow.py",
             "subtitle_strip_navigation.py", "note_reconciliation.py", "native_frame_presentation.py",
             "codex_rpc.py", "gateway.py", "server.py", "run_store.py", "requirements.txt", "original_lean_author.py",
             "desktop_ocr_source.py", "original_desktop_ocr.py", "dense_video_ocr.py",
             "desktop_compact_prompt.py", "original_desktop_compact.py",
             "desktop_dense_auto.py", "desktop_dense_generated.py", "original_desktop_dense_auto.py",
             "original_desktop_dense_auto_compact.py", "focused_length_resume.py", "draft_ahead_queue.py", "author_png_preload.py", "domain_review.py", "full_review_prompt.py",
             "direct_review_transport.py", "original_direct_review.py", "original_direct_author.py", "original_parallel_author.py", "review_transport_isolation.py",
             "native_video_evidence.py", "native_gemini_video_transport.py", "original_native_video_workflow.py", "original_native_one_pass_workflow.py", "native_observation_import.py", "native_body_import.py", "native_historical_notes.py", "chat_stream_transport.py", "gateway_admission.py", "effective_execution_config.py", "safe_transport_metadata.py", "canonical_xlsx.py"}
    names |= {"lean_native_outline_context.py", "timed_native_evidence.py", "native_phase_admission.py"}
    names |= {"source_field_repair.py", "native_cast_index.py", "source_quality_guard.py"}
    names |= {"compact_native_patch_schema.py", "local_source_topology.py", "local_topology_protocol_correction.py"}
    names |= {"native_stage_cache.py", "text_stage_cache.py", "safe_provider_error.py"}
    names |= {"body_claim_protocol_repair.py", "body_consistency_wire.py", "content_first_writer.py", "source_identity_reconciliation.py", "source_completion_recovery.py"}
    names |= {"source_coverage_integrity.py", "provider_overload_guard.py", "model_owned_budget.py"}
    names |= {"replacement_native_route.py", "replacement_native_canonical_hybrid.py", "replacement_native_workflow.py"}
    names |= {"empty_failed_chat_retry.py", "source_pixel_evidence.py"}
    names |= {"desktop_agent_workflow.py", "desktop_outline_tools.py", "desktop_source_clock.py", "desktop_source_clock_recovery.py"}
    names |= {"native_gpt_media_transport.py"}
    names |= {"desktop_identity_conflicts.py"}
    names |= {"desktop_identity_corrections.py", "desktop_identity_correction_runtime.py"}
    names |= {"desktop_identity_name_evidence.py", "desktop_identity_evidence_runtime.py"}
    names |= {"desktop_identity_safe_continuity.py", "desktop_identity_safe_continuity_runtime.py"}
    names |= {"desktop_identity_reservation.py"}
    names |= {"desktop_identity_collision_runtime.py", "desktop_identity_collision_auth.py"}
    names |= {"desktop_identity_video_runtime.py", "desktop_identity_citation_recovery.py"}
    names |= {"desktop_name_assertions.py", "desktop_name_assertion_runtime.py",
              "desktop_name_assertion_proof.py", "desktop_name_assertion_commit.py"}
    names |= {"desktop_name_evidence.py", "desktop_name_evidence_runtime.py"}
    names |= {"desktop_name_citation_recovery.py", "desktop_name_citation_recovery_runtime.py"}
    names |= {"desktop_name_discovery_runtime.py"}
    names |= {"desktop_source_binding_scope.py", "desktop_name_proof_cache.py", "desktop_media_validation_cache.py"}
    names |= {"desktop_semantic_recovery.py", "desktop_semantic_recovery_runtime.py", "desktop_semantic_unsent_recovery.py"}
    names |= {"attribution_attachment_contract.py"}
    names |= {"desktop_attribution_verification.py", "desktop_attribution_verification_runtime.py",
        "desktop_attribution_local_repair.py", "desktop_attribution_local_repair_runtime.py",
        "desktop_attribution_local_repair_upgrade.py"}
    names |= {"desktop_entity_conflicts.py", "desktop_entity_conflict_runtime.py"}
    names |= {"desktop_practical_identity.py", "desktop_practical_identity_runtime.py"}
    names |= {"desktop_image_tool.py", "gemini_desktop_workflow.py", "gemini_writer_contract.py",
        "gemini_replacement_desktop_workflow.py"}
    names |= {"desktop_core_recovery.py"}
    names |= {"gemini_length_repair.py", "shared_native_admission.py"}
    names |= {"desktop_media_prefetch.py"}
    names |= {"budget_policy.py"}
    paths = [root / name for name in names]
    paths += [path for path in (root / "skills").rglob("*") if path.is_file() and "__pycache__" not in path.parts]
    sources = {str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(paths)}
    result = {"runtimeVersion": "codex-outline-v1", "runtimeFingerprint": digest(sources), "runtimeSources": sources}
    manifest = os.environ.get("OUTLINE_CODEX_SOURCE_MANIFEST_SHA256")
    if manifest:
        if not re.fullmatch(r"[a-f0-9]{64}", manifest):
            raise ValueError("OUTLINE_CODEX_SOURCE_MANIFEST_SHA256 must be a SHA256")
        result["sourceManifestSHA256"] = manifest
    return result


def atomic_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with open(temporary, "w", encoding="utf-8") as stream:
        os.chmod(temporary, 0o600)
        stream.write(json.dumps(value, ensure_ascii=False, sort_keys=True))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    descriptor = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def source_path(value: str, root: Path) -> str:
    root = root.resolve(strict=True)
    if not isinstance(value, str) or not value or Path(value).is_absolute() or ".." in Path(value).parts:
        raise RunnerError("INVALID_PATH", "输入文件必须使用来源目录内的相对路径", 422)
    try:
        path = (root / value).resolve(strict=True)
        path.relative_to(root)
    except (ValueError, OSError):
        raise RunnerError("INVALID_PATH", "输入文件不在只读来源目录中", 422) from None
    if not path.is_file():
        raise RunnerError("INVALID_PATH", "输入路径必须是已有文件", 422)
    return str(path.relative_to(root))


def scaled_budgets(episode_count: int | None) -> tuple[int, int]:
    """Return safe defaults for a request that omitted its runner budgets."""
    if episode_count is None:
        return LEGACY_BUDGET_SECONDS, LEGACY_MAX_MODEL_CALLS
    budget_seconds = (LEGACY_BUDGET_SECONDS if episode_count <= LEGACY_BUDGET_EPISODE_LIMIT
        else min(MAX_BUDGET_SECONDS, episode_count * 900))
    return budget_seconds, model_call_limit(episode_count)


def request_episode_count(request: dict, data: dict) -> int | None:
    """Find the declared episode count without inferring missing mappings."""
    expected = data.get("expectedEpisodes")
    if isinstance(expected, list) and expected:
        return len(expected)
    source = data.get("source")
    document = source.get("document") if isinstance(source, dict) else None
    episodes = document.get("episodes") if isinstance(document, dict) else None
    if isinstance(episodes, list) and episodes:
        return len(episodes)
    videos = data.get("videos")
    return len(videos) if isinstance(videos, list) and videos else None


def require_current_original(request: dict) -> None:
    """Fence retired original routes while keeping their stored records readable."""
    if request.get('kind') == 'original' and request.get('nativeWorkflowProfile') in ('original-gemini-flash-writer-v1', 'original-gemini-4-writer-v1'):
        from native_video_evidence import desktop_gemini_writer_enabled
        try:
            desktop_gemini_writer_enabled(request)
        except ValueError as error:
            raise RunnerError('INVALID_REQUEST', str(error), 422) from error
        if request.get('workflowPlanVersion') != PLAN_VERSION:
            raise RunnerError('LEGACY_ORIGINAL_DISABLED', 'Gemini写作须使用当前证据流程版本', 409)
        return
    if request.get('kind') == 'original' and request.get('nativeWorkflowProfile') == 'original-gemini-flash-desktop-v1':
        from native_video_evidence import desktop_flash_source_enabled
        try:
            desktop_flash_source_enabled(request)
        except ValueError as error:
            raise RunnerError('INVALID_REQUEST', str(error), 422) from error
        if request.get('workflowPlanVersion') != PLAN_VERSION:
            raise RunnerError('LEGACY_ORIGINAL_DISABLED', 'Flash原文任务须使用当前证据流程版本', 409)
        return
    if request.get('kind') == 'original' and request.get('nativeWorkflowProfile') == 'original-gpt-media-desktop-v1':
        from native_video_evidence import desktop_gpt_source_enabled
        try:
            desktop_gpt_source_enabled(request)
        except ValueError as error:
            raise RunnerError('INVALID_REQUEST', str(error), 422) from error
        if request.get('workflowPlanVersion') != PLAN_VERSION:
            raise RunnerError('LEGACY_ORIGINAL_DISABLED', 'GPT原文任务须使用当前证据流程版本', 409)
        return
    if (request.get('kind') == 'original' and
            (request.get('originalNativeOnePass') is not True
             or request.get('nativeWorkflowProfile') != PROFILE
             or request.get('workflowPlanVersion') != PLAN_VERSION)):
        raise RunnerError('LEGACY_ORIGINAL_DISABLED', '新原文任务仅接受当前原视频证据流程；旧任务记录保留供查看', 409)


def normalize_request(body: dict, source_root: Path) -> dict:
    if not isinstance(body, dict):
        raise RunnerError("INVALID_REQUEST", "请求必须是 JSON 对象", 422)
    request = deepcopy(body)
    if 'desktopAgentWorkflow' in request:
        from desktop_agent_workflow import enabled as desktop_enabled
        desktop_enabled(request)
    for field, pattern in {"jobId": r"[A-Za-z0-9_-]{1,64}", "workerToken": r"[A-Za-z0-9_-]{1,128}",
                           "inputFingerprint": r"[a-f0-9]{64}"}.items():
        if not isinstance(request.get(field), str) or not re.fullmatch(pattern, request[field]):
            raise RunnerError("INVALID_REQUEST", f"{field} 格式不正确", 422)
    if request.get("kind") not in {"original", "replacement"}:
        raise RunnerError("INVALID_REQUEST", "kind 必须是 original 或 replacement", 422)
    require_current_original(request)
    if request.get('kind') == 'replacement' and request.get('replacementNativeCanonicalHybrid') is not True:
        raise RunnerError('LEGACY_REPLACEMENT_DISABLED', '新执行器禁止旧替换路由，原停止任务保持停止', 409)
    if request.get('replacementNativeCanonicalHybrid') is True:
        from replacement_native_route import enabled as replacement_enabled
        try:
            replacement_enabled(request)
        except ValueError:
            raise RunnerError('INVALID_REQUEST', '新替换流程或来源配置无效', 422) from None
    if request["kind"] == "original" and "originalJointAuthor" not in request:
        configured_joint_author = os.environ.get("OUTLINE_CODEX_ORIGINAL_JOINT_AUTHOR", "false")
        if configured_joint_author not in {"true", "false"}:
            raise RunnerError("INVALID_CONFIG", "OUTLINE_CODEX_ORIGINAL_JOINT_AUTHOR 必须为true或false", 422)
        # Freeze only new admission defaults. Stored requests are read without
        # normalization; explicit saved booleans always outrank later env edits.
        request["originalJointAuthor"] = configured_joint_author == "true"
    if "originalJointAuthor" in request:
        if type(request["originalJointAuthor"]) is not bool or (request["originalJointAuthor"] and request["kind"] != "original"):
            raise RunnerError("INVALID_REQUEST", "originalJointAuthor必须为布尔值且只能用于原文提取", 422)
    if "originalFactDecisions" in request:
        if type(request["originalFactDecisions"]) is not bool or (request["originalFactDecisions"] and request["kind"] != "original"):
            raise RunnerError("INVALID_REQUEST", "originalFactDecisions必须为布尔值且只能用于原文提取", 422)
        if request["originalFactDecisions"] and request.get("originalJointAuthor", False):
            raise RunnerError("INVALID_REQUEST", "原文两种联合协议只能显式选择一种", 422)
    if "originalSubtitleStripNavigation" in request:
        enabled = request["originalSubtitleStripNavigation"]
        if (type(enabled) is not bool or enabled and
                (request["kind"] != "original" or not (request.get("originalJointAuthor") is True
                                                      or request.get("originalFactDecisions") is True))):
            raise RunnerError("INVALID_REQUEST", "originalSubtitleStripNavigation须为布尔值且依赖一种原文联合作者", 422)
    if request["kind"] == "original":
        request.setdefault("originalLeanAuthorBody", False)
    if "originalLeanAuthorBody" in request:
        lean = request["originalLeanAuthorBody"]
        if (type(lean) is not bool or lean and
                (request["kind"] != "original" or request.get("originalFactDecisions") is not True
                 or request.get("originalJointAuthor") is True)):
            raise RunnerError("INVALID_REQUEST", "原文简版作者须为布尔值且显式依赖FactDecisions原文", 422)
    if request["kind"] == "original":
        request.setdefault("originalDesktopOCR", False)
        request.setdefault('originalDesktopPromptCompact',False)
        request.setdefault('originalDesktopDenseAuto',False)
    request.setdefault('originalDomainReviewParallel', False)
    parallel_domains = request['originalDomainReviewParallel']
    if (type(parallel_domains) is not bool or parallel_domains and
            (request['kind'] != 'original' or request.get('originalDesktopDenseAuto') is not True
             or request.get('originalDesktopPromptCompact') is not True
             or request.get('originalLeanAuthorBody') is not True
             or request.get('originalFactDecisions') is not True
             or request.get('reviewConcurrency', 1) != 3)):
        raise RunnerError('INVALID_REQUEST', '三域独审须显式自动原文compact、简版作者和三个隔离审组', 422)
    if request.get('originalDesktopDenseAuto') is True:
        for flag in ('originalJointAuthor','originalDesktopOCR','originalNativeFramePresentation',
                     'originalSubtitleStripNavigation'):
            request.setdefault(flag,False)
    from desktop_dense_auto import enabled as auto_enabled
    from desktop_compact_prompt import enabled as compact_enabled
    if request['kind'] == 'original':
        request.setdefault('originalBoundedDirectReview', False)
        request.setdefault('originalBoundedDirectAuthor', False)
    from original_direct_review import enabled as direct_review_enabled
    from original_direct_author import enabled as direct_author_enabled
    try:
        auto_enabled(request)
        compact_enabled(request)
        direct_review_enabled(request)
        direct_author_enabled(request)
    except ValueError as error:
        raise RunnerError('INVALID_REQUEST',str(error),422) from error
    if "originalNativeFramePresentation" in request:
        from native_frame_presentation import enabled
        try:
            enabled(request)
        except ValueError as error:
            raise RunnerError("INVALID_REQUEST", str(error), 422) from error
    omitted_budget_seconds = "budgetSeconds" not in request
    omitted_model_calls = "maxModelCalls" not in request
    if "reviewConcurrency" not in request:
        configured_concurrency = os.environ.get("OUTLINE_CODEX_REVIEW_CONCURRENCY", "1")
        if configured_concurrency not in {"1", "2", "3", "4"}:
            raise RunnerError("INVALID_CONFIG", "OUTLINE_CODEX_REVIEW_CONCURRENCY 必须为1至4", 422)
        # Freeze the deployment default on admission. Resumed requests keep
        # their stored value even if the operator later changes this setting.
        request["reviewConcurrency"] = int(configured_concurrency)
    defaults = {"revision": 0, "tolerancePercent": 10, "budgetSeconds": LEGACY_BUDGET_SECONDS,
                "stageTimeoutSeconds": DEFAULT_STAGE_TIMEOUT_SECONDS,
                "maxModelCalls": LEGACY_MAX_MODEL_CALLS, "maxRepairRounds": 2,
                "model": "gpt-6.1-sol", "effort": "ultra"}
    for key, value in defaults.items():
        request.setdefault(key, value)
    if 'originalNativeAllGemini' in request:
        if type(request['originalNativeAllGemini']) is not bool:
            raise RunnerError('INVALID_REQUEST', 'originalNativeAllGemini必须为布尔值', 422)
        from native_video_evidence import desktop_gemini_writer_enabled
        gemini_writer = desktop_gemini_writer_enabled(request)
        if request['originalNativeAllGemini'] and not gemini_writer and (request.get('originalNativeVideoEvidence') is not True
                or request.get('kind') != 'original'
                or request.get('model') != 'gemini-3.1-pro-low'
                or request.get('effort') != 'provider_default'):
            raise RunnerError('INVALID_REQUEST', '全Gemini原文须显式原视频模式和精确Gemini/provider_default', 422)
    if 'originalNativeVideoEvidence' in request:
        if type(request['originalNativeVideoEvidence']) is not bool:
            raise RunnerError('INVALID_REQUEST', 'originalNativeVideoEvidence必须为布尔值', 422)
        if request['originalNativeVideoEvidence']:
            request.setdefault('nativeSourceModel', 'gemini-3.1-pro-low')
            request.setdefault('nativeSourceEffort', 'provider_default')
        elif 'nativeSourceModel' in request or 'nativeSourceEffort' in request:
            raise RunnerError('INVALID_REQUEST', '未开启原视频模式不能设置原视频模型角色', 422)
        from native_video_evidence import enabled as native_video_enabled
        try:
            native_video_enabled(request)
        except ValueError as error:
            raise RunnerError('INVALID_REQUEST', str(error), 422) from error
    elif 'nativeSourceModel' in request or 'nativeSourceEffort' in request:
        raise RunnerError('INVALID_REQUEST', '原视频模型角色只能由显式原文视频模式设置', 422)
    if 'originalNativeOnePass' in request and request.get('desktopAgentWorkflow') != 'desktop-agent-v1':
        from original_native_one_pass_workflow import enabled as one_pass_enabled
        try:
            one_pass_enabled(request)
        except ValueError as error:
            raise RunnerError('INVALID_REQUEST', str(error), 422) from error
        if request['originalNativeOnePass'] is True:
            try:
                if (request.get('nativeWorkflowProfile') != PROFILE or request.get('workflowPlanVersion') != PLAN_VERSION
                        or type(request.get('sourceSupplementLimit')) is not int or request['sourceSupplementLimit'] != 1
                        or type(request.get('modelGlobalConcurrency')) is not int or request['modelGlobalConcurrency'] != 4):
                    raise ConfigurationMismatch('新任务缺少显式证据流程标记')
                if 'nativeGatewayTransportRoute' not in request:
                    request['nativeGatewayTransportRoute'] = configured_transport_route()
                elif request['nativeGatewayTransportRoute'] not in ('direct_https', 'http_proxy'):
                    raise ConfigurationMismatch('网络路由无效')
            except ConfigurationMismatch:
                raise RunnerError('CONFIGURATION_MISMATCH', '证据流程和模型网络路由须显式冻结', 409) from None
    if 'nativeVideoMediaProfile' in request:
        from native_video_evidence import native_media_profile
        try:
            native_media_profile(request)
        except ValueError as error:
            raise RunnerError('INVALID_REQUEST', str(error), 422) from error
    if request["kind"] == "original":
        request.setdefault("originalDraftAhead", False)
        request.setdefault("originalBoundedParallelAuthor", False)
    from draft_ahead_queue import enabled as draft_ahead_enabled
    from original_parallel_author import enabled as parallel_author_enabled
    try:
        draft_ahead_enabled(request)
        parallel_author_enabled(request)
    except ValueError as error:
        raise RunnerError("INVALID_REQUEST", str(error), 422) from error
    for key, low, high in [("revision", 0, 1_000_000), ("tolerancePercent", 0, 99),
                           ("budgetSeconds", 1, 86400),
                           ("stageTimeoutSeconds", 1, MAX_STAGE_TIMEOUT_SECONDS),
                           ("maxModelCalls", 1, MAX_MODEL_CALLS), ("maxRepairRounds", 0, 2),
                           ("reviewConcurrency", 1, 4)]:
        value = request[key]
        if type(value) is not int or not low <= value <= high:
            raise RunnerError("INVALID_REQUEST", f"{key} 超出允许范围", 422)
    supported_gpt = (request["model"] in ("gpt-6-astra", "gpt-6.1-sol")
                     and request["effort"] in ("low", "medium", "high", "xhigh", "max", "ultra"))
    supported_gemini = request["model"] == "gemini-3.1-pro-low" and (request["effort"] == "high"
        or request["effort"] == "provider_default" and request.get('originalNativeAllGemini') is True)
    from native_video_evidence import (desktop_gemini_writer_enabled,
        desktop_gemini_replacement_enabled)
    supported_gemini = (supported_gemini or desktop_gemini_writer_enabled(request)
        or desktop_gemini_replacement_enabled(request))
    if not (supported_gpt or supported_gemini):
        raise RunnerError("INVALID_MODEL", "模型或推理强度不受支持", 422)
    if not isinstance(request.get("title"), str) or len(request["title"]) > 300:
        raise RunnerError("INVALID_REQUEST", "title 格式不正确", 422)
    data = request.get("input")
    if not isinstance(data, dict):
        raise RunnerError("INVALID_REQUEST", "缺少 input", 422)
    def file_reference(reference):
        if not isinstance(reference, dict) or not re.fullmatch(r"[a-f0-9]{64}", str(reference.get("sha256", ""))):
            raise RunnerError("INVALID_REQUEST", "文件缺少 SHA256 绑定", 422)
        reference["path"] = source_path(reference.get("path"), source_root)
        if 'workbookCanonical' in reference:
            from canonical_xlsx import validate_snapshot
            try:
                reference['workbookCanonical'] = validate_snapshot(reference['workbookCanonical'], reference['sha256'])
            except ValueError:
                raise RunnerError('INVALID_REQUEST', '工作簿统一快照结构或源SHA不一致', 422) from None
    file_reference(data.get("template"))
    if request["kind"] == "original":
        videos = data.get("videos")
        if not isinstance(videos, list) or not 1 <= len(videos) <= 500:
            raise RunnerError("INVALID_REQUEST", "缺少视频清单", 422)
        episodes = set()
        for video in videos:
            if not isinstance(video, dict) or type(video.get("episode")) is not int or video["episode"] < 1:
                raise RunnerError("INVALID_REQUEST", "视频集数无效", 422)
            if video["episode"] in episodes:
                raise RunnerError("INVALID_REQUEST", "视频集数重复", 422)
            episodes.add(video["episode"])
            video["path"] = source_path(video.get("path"), source_root)
            if not re.fullmatch(r"[a-f0-9]{64}", str(video.get("sha256", ""))):
                raise RunnerError("INVALID_REQUEST", "视频缺少 SHA256", 422)
        if data.get("expectedEpisodes") != sorted(episodes):
            raise RunnerError("INVALID_REQUEST", "expectedEpisodes 与视频集数不一致", 422)
        evidence_rows = data.get("subtitleEvidence", [])
        if not isinstance(evidence_rows, list):
            raise RunnerError("INVALID_REQUEST", "subtitleEvidence 必须是数组", 422)
        for evidence in evidence_rows:
            if not isinstance(evidence, dict) or evidence.get("episode") not in episodes:
                raise RunnerError("INVALID_REQUEST", "字幕集数无效", 422)
            evidence["path"] = source_path(evidence.get("path"), source_root)
            if not re.fullmatch(r"[a-f0-9]{64}", str(evidence.get("videoSha256", ""))):
                raise RunnerError("INVALID_REQUEST", "字幕缺少视频绑定", 422)
    else:
        if request.get('replacementNativeCanonicalHybrid') is True:
            if data['source'].get('kind') == 'canonical-xlsx':
                file_reference(data['source'])
        else:
            if not isinstance(data.get("source"), dict) or not isinstance(data["source"].get("document"), dict):
                raise RunnerError("INVALID_REQUEST", "替换任务缺少原文大纲", 422)
            if not re.fullmatch(r"[a-f0-9]{64}", str(data["source"].get("documentSha256", ""))):
                raise RunnerError("INVALID_REQUEST", "原文大纲缺少 SHA256 绑定", 422)
        file_reference(data.get("replacement"))
    from desktop_ocr_source import declarations
    try:
        declarations(request)
    except ValueError as error:
        raise RunnerError("INVALID_REQUEST", str(error), 422) from error
    if request.get("originalDesktopOCR") is True:
        for row in data["denseOCR"]:
            row["path"] = source_path(row["path"], source_root)
    if request.get('originalDesktopDenseAuto') is True:
        for video in data['videos']:
            if not Path(video['path']).is_relative_to('input'):
                raise RunnerError('INVALID_PATH','自动dense来源视频必须位于source/input',422)
    if "resumeFromRunId" in data and not re.fullmatch(r"[a-f0-9]{32}", str(data["resumeFromRunId"])):
        raise RunnerError("INVALID_REQUEST", "恢复来源运行无效", 422)
    from native_observation_import import normalize_declarations as normalize_native_imports
    try:
        normalize_native_imports(request, source_root)
    except ValueError as error:
        raise RunnerError("INVALID_REQUEST", str(error), 422) from error
    from native_body_import import normalize_declarations as normalize_native_body_imports
    try:
        normalize_native_body_imports(request, source_root)
    except ValueError as error:
        raise RunnerError("INVALID_REQUEST", str(error), 422) from error
    from native_historical_notes import normalize_declarations as historical_notes_normalize
    try:
        historical_notes_normalize(request, source_root)
    except ValueError as error:
        raise RunnerError('INVALID_REQUEST', str(error), 422) from error
    if omitted_budget_seconds or omitted_model_calls:
        budget_seconds, model_calls = scaled_budgets(request_episode_count(request, data))
        if omitted_budget_seconds:
            request["budgetSeconds"] = budget_seconds
        if omitted_model_calls:
            request["maxModelCalls"] = model_calls
    try:
        validate_upgrade_proof(request)
    except ValueError as error:
        raise RunnerError('INVALID_REQUEST', str(error), 422) from error
    return request


class RunStore:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self._mutex = threading.RLock()
        self._local = threading.local()
        self._active_status_cache = {}
        self.runtime_identity = runtime_identity()

    @contextmanager
    def locked(self):
        with self._mutex:
            if getattr(self._local, "locked", False):
                yield
                return
            with open(self.root / ".state.lock", "a+") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                self._local.locked = True
                try:
                    yield
                finally:
                    self._local.locked = False
                    fcntl.flock(lock, fcntl.LOCK_UN)

    def directory(self, run_id: str) -> Path:
        if not re.fullmatch(r"[a-f0-9]{32}", run_id):
            raise RunnerError("NOT_FOUND", "运行不存在", 404)
        return self.root / run_id

    @staticmethod
    def _owner_token_hash(token) -> str | None:
        if not isinstance(token, str) or not token:
            return None
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    @staticmethod
    def _owned_process_count(state: dict):
        process, processes = state.get("process"), state.get("processes")
        known = ('process' in state and 'processes' in state
            and (process is None or isinstance(process, dict) and bool(process))
            and isinstance(processes, dict)
            and all(isinstance(record, dict) and bool(record) for record in processes.values()))
        owned_count = (int(process is not None) + len(processes)) if known else None
        if owned_count == 0 and not (state.get('status') in TERMINAL and state.get('quiescent') is True):
            owned_count = None
        return owned_count

    @classmethod
    def _control_projection(cls, state: dict, *, owner_token=None) -> dict:
        """Build a bounded status view without copying result/evidence payloads."""
        result = {key: state.get(key) for key in CONTROL_FIELDS if key in state}
        result["ownedProcessCount"] = cls._owned_process_count(state)
        pipeline = state.get("pipelineProgress")
        if isinstance(pipeline, dict):
            result["pipelineProgress"] = {
                key: pipeline[key] for key in CONTROL_PIPELINE_FIELDS if key in pipeline
            }
            stages = pipeline.get("episodeStages")
            if isinstance(stages, list):
                compact = []
                for row in stages:
                    if not isinstance(row, dict):
                        continue
                    item = {key: row[key] for key in ("episode", "stage", "updatedAt") if key in row}
                    if isinstance(row.get("error"), dict):
                        item["error"] = {key: row["error"][key] for key in ("code", "message")
                                          if key in row["error"]}
                    diagnostic = row.get("sourceDiagnostic")
                    if isinstance(diagnostic, dict):
                        item["sourceDiagnostic"] = {
                            key: diagnostic[key] for key in (
                                "sourceFieldIssueCount", "blockingIssueCount", "mechanicalProjectionCount",
                                "sourceSupplementLimit", "sourceSupplementCount", "unresolvedIssueCount")
                            if type(diagnostic.get(key)) is int and diagnostic[key] >= 0
                        }
                    compact.append(item)
                result["pipelineProgress"]["episodeStages"] = compact
        issues = state.get("issues")
        if isinstance(issues, list) and issues:
            result["issues"] = []
            for issue in issues[:20]:
                if isinstance(issue, dict):
                    result["issues"].append({key: str(issue[key])[:1000] for key in ("code", "message", "field")
                                              if key in issue})
                elif isinstance(issue, str):
                    result["issues"].append(issue[:1000])
        token = owner_token if owner_token is not None else state.get("workerToken")
        owner_hash = cls._owner_token_hash(token)
        if owner_hash:
            result["_ownerTokenHash"] = owner_hash
        if "processes" in state:
            result["_processes"] = state.get("processes")
        if "process" in state:
            result["_process"] = state.get("process")
        result["_projectionVersion"] = 1
        return result

    @staticmethod
    def control_response(value: dict) -> dict:
        """Return only public control fields; never expose owner hash."""
        return {key: value[key] for key in value if not key.startswith("_")}

    def _control_path(self, run_id: str) -> Path:
        return self.directory(run_id) / "control.json"

    def _progress_path(self, run_id: str) -> Path:
        return self.directory(run_id) / "progress.json"

    @staticmethod
    def _progress_projection(state: dict, signature: list[int]) -> dict:
        result = {key: state.get(key) for key in PROGRESS_IDENTITY_FIELDS}
        preview = state.get("preview")
        if isinstance(preview, dict):
            projected = {key: deepcopy(preview[key]) for key in ("kind", "title") if key in preview}
            episodes = preview.get("episodes")
            if isinstance(episodes, list):
                projected["episodes"] = [
                    {key: deepcopy(row[key]) for key in ("episode", "summary", "synopsis", "content") if key in row}
                    if isinstance(row, dict) else deepcopy(row) for row in episodes]
            elif "episodes" in preview:
                projected["episodes"] = deepcopy(episodes)
            result["preview"] = projected
        else:
            # Preserve invalid primitives/missing rows so the Java contract
            # checker can reject them; never silently invent or truncate text.
            result["preview"] = deepcopy(preview)
        result.update(_projectionVersion=1, _stateSignature=signature)
        return result

    @staticmethod
    def _state_signature(path: Path) -> list[int]:
        info = path.stat()
        if not stat_module.S_ISREG(info.st_mode):
            raise RunnerError("NOT_FOUND", "运行不存在", 404)
        return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]

    def _write_state_unlocked(self, directory: Path, state: dict) -> None:
        # A control-only stop is a durable fence. A worker already in a
        # progress callback must not erase that stop with a stale full write.
        control_path = directory / "control.json"
        existing_control = None
        if control_path.is_file():
            try:
                candidate = json.loads(control_path.read_text())
                if isinstance(candidate, dict) and candidate.get("_projectionVersion") == 1:
                    existing_control = candidate
            except (OSError, ValueError, TypeError):
                existing_control = None
        if existing_control and existing_control.get("stopRequested"):
            state["stopRequested"] = True
            if state.get("status") != "stopped":
                state["status"] = "stopping"
                state["progress"] = "正在停止"
        atomic_json(directory / "state.json", state)
        projection = self._control_projection(state)
        signature = self._state_signature(directory / "state.json")
        projection["_stateSignature"] = signature
        if existing_control and existing_control.get("_ownerOverride"):
            projection["_ownerTokenHash"] = existing_control.get("_ownerTokenHash")
            projection["_ownerOverride"] = True
        atomic_json(control_path, projection)
        atomic_json(directory / "progress.json", self._progress_projection(state, signature))

    def _read_control_unlocked(self, run_id: str) -> dict:
        path = self._control_path(run_id)
        state_path = self.directory(run_id) / "state.json"
        try:
            signature = self._state_signature(state_path)
        except FileNotFoundError:
            raise RunnerError("NOT_FOUND", "运行不存在", 404) from None
        existing = None
        if path.is_file():
            try:
                value = json.loads(path.read_text())
                if isinstance(value, dict) and value.get("_projectionVersion") == 1:
                    if value.get("_stateSignature") == signature:
                        return value
                    existing = value
            except (OSError, ValueError, TypeError):
                pass
        # Migrate pre-sidecar runs lazily. This is the only control request
        # that pays the full state read; subsequent polls are bounded.
        if not state_path.is_file():
            raise RunnerError("NOT_FOUND", "运行不存在", 404)
        state = json.loads(state_path.read_text())
        if self._state_signature(state_path) != signature:
            raise RunnerError("STATE_CHANGED", "运行状态读取期间变化，禁止采用旧归属", 409)
        value = self._control_projection(state)
        value["_stateSignature"] = signature
        # Recover a crash between the two atomic writes without erasing an
        # already committed stop fence or lease transfer.
        if existing and existing.get("stopRequested") and value.get("status") != "stopped":
            value.update(status="stopping", stopRequested=True, progress="正在停止")
        if existing and existing.get("_ownerOverride"):
            value.update(_ownerTokenHash=existing.get("_ownerTokenHash"), _ownerOverride=True)
        atomic_json(path, value)
        atomic_json(self._progress_path(run_id), self._progress_projection(state, signature))
        return value

    def get(self, run_id: str, *, control: bool = False) -> dict:
        if control:
            with self.locked():
                return self._read_control_unlocked(run_id)
        with self.locked():
            path = self.directory(run_id) / "state.json"
            if not path.is_file():
                raise RunnerError("NOT_FOUND", "运行不存在", 404)
            state = json.loads(path.read_text())
            control_state = self._read_control_unlocked(run_id)
            for key in ("status", "progress", "quiescent", "stopRequested", "executionId"):
                if key in control_state:
                    state[key] = control_state[key]
            return state

    def get_control(self, run_id: str) -> dict:
        return self.get(run_id, control=True)

    def get_progress(self, run_id: str) -> dict:
        """Return bounded control metadata plus complete three-tier preview."""
        with self.locked():
            control = self._read_control_unlocked(run_id)
            path = self._progress_path(run_id)
            saved = None
            if path.is_file():
                try:
                    candidate = json.loads(path.read_text())
                    if (isinstance(candidate, dict) and candidate.get("_projectionVersion") == 1
                            and candidate.get("_stateSignature") == control.get("_stateSignature")):
                        saved = candidate
                except (OSError, ValueError, TypeError):
                    pass
            if saved is None:
                state_path = self.directory(run_id) / "state.json"
                state = json.loads(state_path.read_text())
                signature = self._state_signature(state_path)
                if signature != control.get("_stateSignature"):
                    raise RunnerError("STATE_CHANGED", "运行状态读取期间变化，禁止采用旧归属", 409)
                saved = self._progress_projection(state, signature)
                atomic_json(path, saved)
            if any(saved.get(key) != control.get(key) for key in PROGRESS_IDENTITY_FIELDS):
                raise RunnerError("PROGRESS_MISMATCH", "运行预览不属于当前执行身份", 409)
            return {**self.control_response(control), "preview": saved.get("preview")}

    def active_status(self, run_id: str) -> dict:
        """Authoritative ownership fields; reuse only an unchanged file signature.

        Every call holds the same process/flock lock as get and checks the
        actual file. No TTL or previous execution signal authorizes activity.
        State updates atomically replace the file; external replacements and
        in-place edits invalidate the full inode/size/nanosecond signature too.
        """
        with self.locked():
            path = self.directory(run_id) / "state.json"

            def signature():
                info = path.stat()
                if not stat_module.S_ISREG(info.st_mode):
                    raise RunnerError("NOT_FOUND", "运行不存在", 404)
                return (info.st_dev, info.st_ino, info.st_size,
                        info.st_mtime_ns, info.st_ctime_ns)

            try:
                for _ in range(3):
                    before = signature()
                    cached = self._active_status_cache.get(run_id)
                    if cached is not None and cached[0] == before:
                        return deepcopy(cached[1])
                    state = json.loads(path.read_text())
                    status = {key: deepcopy(state[key]) for key in
                              ("executionId", "status", "stopRequested")}
                    after = signature()
                    if before == after:
                        self._active_status_cache[run_id] = (after, status)
                        return deepcopy(status)
                raise RunnerError("STATE_CHANGED", "运行状态读取期间变化，禁止采用旧归属", 409)
            except FileNotFoundError:
                self._active_status_cache.pop(run_id, None)
                raise RunnerError("NOT_FOUND", "运行不存在", 404) from None
            except BaseException:
                self._active_status_cache.pop(run_id, None)
                raise

    def request(self, run_id: str) -> dict:
        return json.loads((self.directory(run_id) / "request.json").read_text())

    def all(self) -> list[dict]:
        with self.locked():
            result = []
            for path in self.root.glob("*/state.json"):
                if not re.fullmatch(r"[a-f0-9]{32}", path.parent.name):
                    continue
                state = json.loads(path.read_text())
                control = self._read_control_unlocked(path.parent.name)
                for key in ("status", "progress", "quiescent", "stopRequested", "executionId"):
                    if key in control:
                        state[key] = control[key]
                result.append(state)
            return result

    @staticmethod
    def validate_job_id(job_id: str) -> None:
        if not isinstance(job_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", job_id):
            raise RunnerError("INVALID_IDENTITY", "任务编号无效", 422)

    def require_job_not_deleted(self, job_id: str) -> None:
        self.validate_job_id(job_id)
        with self.locked():
            if (self.root / "deleted-jobs" / (job_id + ".json")).exists():
                raise RunnerError("JOB_DELETED", "任务已删除，不能重新创建或修改", 410)

    def create(self, request: dict) -> tuple[dict, bool]:
        identity = [request["jobId"], request["revision"], request["inputFingerprint"]]
        run_id = digest(identity)[:32]
        payload_hash = digest({key: value for key, value in request.items() if key != "workerToken"})
        with self.locked():
            self.require_job_not_deleted(request["jobId"])
            directory = self.directory(run_id)
            if (directory / "state.json").exists():
                state = self.get(run_id)
                if state.get("tombstone"):
                    return state, False
                self.require_runtime(state)
                if state["requestHash"] != payload_hash:
                    raise RunnerError("IDEMPOTENCY_CONFLICT", "幂等键对应的任务输入已变化")
                return state, False
            directory.mkdir(parents=True, exist_ok=True)
            state = {"runId": run_id, "jobId": request["jobId"], "revision": request["revision"],
                     "inputFingerprint": request["inputFingerprint"], "workerToken": request["workerToken"],
                     "requestHash": payload_hash, "kind": request["kind"], "status": "queued",
                     "progress": "等待执行", "result": None, "receipt": None, "issues": [], "preview": None,
                     "quiescent": False,
                     "budgetSeconds": request["budgetSeconds"], "maxModelCalls": request["maxModelCalls"],
                     "threadId": None, "turnId": None, "sessions": {}, "modelCalls": 0,
                     "stopRequested": False, "executionId": None, "process": None,
                     "createdAt": now(), "updatedAt": now()}
            state.update(deepcopy(self.runtime_identity))
            from native_video_evidence import desktop_gemini_replacement_enabled
            if desktop_gemini_replacement_enabled(request):
                state['actualEngine'] = 'gemini-native'
            if request.get('desktopAgentWorkflow') == 'desktop-agent-v1':
                from native_video_evidence import (desktop_gemini_writer_enabled,
                    desktop_gemini_replacement_enabled)
                state.update(desktopAgentWorkflow='desktop-agent-v1',
                    actualEngine='gemini-native' if (desktop_gemini_writer_enabled(request)
                        or desktop_gemini_replacement_enabled(request)) else 'codex-app-server',
                    desktopAgentSessions={}, desktopMediaReads={})
            try:
                manifest = build_execution_manifest(request, self.runtime_identity)
            except ConfigurationMismatch:
                raise RunnerError('CONFIGURATION_MISMATCH', '任务实际角色与冻结配置不一致', 409) from None
            if manifest is not None:
                state['executionManifest'] = manifest
            atomic_json(directory / "request.json", request)
            self._write_state_unlocked(directory, state)
            return state, True

    def require_runtime(self, state: dict) -> None:
        if state.get("runtimeFingerprint") != self.runtime_identity["runtimeFingerprint"]:
            raise RunnerError("RUNTIME_CHANGED", "执行器代码或技能已变化；旧检查点保留，请使用新修订运行", 409)

    def by_input(self, identity: dict, *, control: bool = False) -> dict:
        return self.get(digest([identity["jobId"], identity["revision"], identity["inputFingerprint"]])[:32],
                        control=control)

    def attach_control(self, run_id: str, body: dict) -> dict:
        """Renew/transfer a private lease without rewriting the full result."""
        with self.locked():
            state = self._read_control_unlocked(run_id)
            owner_hash = state.get("_ownerTokenHash")
            worker = body.get("workerToken")
            previous = body.get("previousWorkerToken")
            if owner_hash is None or not any(self._owner_token_hash(token) == owner_hash
                                             for token in (worker, previous)):
                raise RunnerError("STALE_OWNER", "接管所依据的旧执行身份已变化")
            if body.get("resume") is True:
                self.require_runtime(state)
                if state.get("status") != "recoverable" or not state.get("quiescent") or state.get("stopRequested"):
                    raise RunnerError("NOT_RECOVERABLE", "此运行不能恢复；已停止任务需要新修订号")
                state.update(status="queued", quiescent=False, progress="准备接续已保存会话", updatedAt=now())
            # Pure lease activity must not change the timestamp witnessing state.json.
            state.update(_leaseUpdatedAt=now(), _ownerTokenHash=self._owner_token_hash(worker), _ownerOverride=True)
            atomic_json(self._control_path(run_id), state)
            return state

    def stop_by_input(self, identity: dict, *, control: bool = False) -> dict:
        run_id = digest([identity["jobId"], identity["revision"], identity["inputFingerprint"]])[:32]
        with self.locked():
            self.require_job_not_deleted(identity["jobId"])
            directory = self.directory(run_id)
            if (directory / "state.json").exists():
                if control:
                    state = self._read_control_unlocked(run_id)
                    owner_hash = state.get("_ownerTokenHash")
                    candidates = (identity.get("workerToken"), identity.get("previousWorkerToken"))
                    if owner_hash is None or not any(self._owner_token_hash(token) == owner_hash for token in candidates):
                        raise RunnerError("STALE_OWNER", "运行已被新的执行器接管")
                    state.update(updatedAt=now(), _ownerTokenHash=self._owner_token_hash(identity.get("workerToken")),
                                 _ownerOverride=True)
                    if state.get("status") not in TERMINAL:
                        state.update(status="stopping", stopRequested=True, progress="正在停止")
                    atomic_json(self._control_path(run_id), state)
                    return state
                # A control attach may have transferred the owner without
                # rewriting state.json. Full APIs honor the same durable CAS.
                self.attach_control(run_id, identity)
                state = self.get(run_id)
                state["workerToken"] = identity["workerToken"]
                if state["status"] not in TERMINAL:
                    state.update(status="stopping", stopRequested=True, progress="正在停止")
            else:
                state = {"runId": run_id, "jobId": identity["jobId"], "revision": identity["revision"],
                         "inputFingerprint": identity["inputFingerprint"], "workerToken": identity["workerToken"],
                         "status": "stopped", "progress": "已停止", "quiescent": True, "stopRequested": True,
                         "tombstone": True, "process": None, "executionId": None, "sessions": {},
                         "createdAt": now(), "issues": [], "result": None, "receipt": None, "preview": None}
            state["updatedAt"] = now()
            self._write_state_unlocked(directory, state)
            return self.control_response(self._control_projection(state)) if control else state

    def update(self, run_id: str, mutate, *, token: str | None = None, execution_id: str | None = None) -> dict:
        with self.locked():
            state = self.get(run_id)
            self.require_job_not_deleted(state["jobId"])
            if token is not None:
                owner_hash = self._read_control_unlocked(run_id).get("_ownerTokenHash")
                if owner_hash is None or self._owner_token_hash(token) != owner_hash:
                    raise RunnerError("STALE_OWNER", "运行已被新的执行器接管")
            if execution_id is not None and state["executionId"] != execution_id:
                raise RunnerError("STALE_EXECUTION", "运行执行身份已变化")
            mutate(state)
            state["updatedAt"] = now()
            self._write_state_unlocked(self.directory(run_id), state)
            return state

    def delete(self, run_id: str) -> dict:
        with self.locked():
            state = self.get(run_id)
            if (state.get("status") not in TERMINAL or not state.get("quiescent")
                    or state.get("process") or state.get("processes")):
                raise RunnerError("RUN_NOT_QUIESCENT", "运行尚未完全停止，不能删除", 409)
            directory = self.directory(run_id)
            shutil.rmtree(directory)
            return {"runId": run_id, "deleted": True}

    def delete_job(self, job_id: str) -> dict:
        """Fence every revision before removing payloads; retries finish interrupted cleanup."""
        self.validate_job_id(job_id)
        with self.locked():
            marker = self.root / "deleted-jobs" / (job_id + ".json")
            saved = json.loads(marker.read_text()) if marker.exists() else None
            if saved is not None and saved.get("jobId") != job_id:
                raise RunnerError("INVALID_DELETION_MARKER", "任务删除记录不一致", 500)
            run_ids = set(saved.get("pendingRunIds", [])) if saved else set()
            # Only direct run directories belong to this store. A request-only
            # directory can remain after a crash between the two admission writes;
            # no execution can start before its state.json has been committed.
            for directory in self.root.iterdir():
                if not re.fullmatch(r"[a-f0-9]{32}", directory.name) or not directory.is_dir():
                    continue
                state_path = directory / "state.json"
                request_path = directory / "request.json"
                # Reuse only a signature-matched bounded control projection.
                # Missing/stale projections retain the existing strict state migration.
                state = self._read_control_unlocked(directory.name) if state_path.exists() else None
                identity = state if state is not None else (
                    json.loads(request_path.read_text()) if request_path.exists() else None)
                if identity is None or identity.get("jobId") != job_id:
                    if directory.name in run_ids and identity is not None:
                        raise RunnerError("INVALID_DELETION_MARKER", "待清理运行所属任务不一致", 500)
                    continue
                if state is not None and (state.get("status") not in TERMINAL
                        or state.get("quiescent") is not True or state.get("_process") or state.get("_processes")):
                    raise RunnerError("RUN_NOT_QUIESCENT", "任务仍有未完全停止的运行，不能删除", 409)
                run_ids.add(directory.name)
            # Validate persisted paths before writing the fence or deleting anything.
            directories = [self.directory(run_id) for run_id in sorted(run_ids)]
            tombstone = {"jobId": job_id, "deletedAt": saved["deletedAt"] if saved else now()}
            atomic_json(marker, {**tombstone, "pendingRunIds": sorted(run_ids)})
            descriptor = os.open(self.root, os.O_RDONLY)
            try:
                # atomic_json syncs deleted-jobs; also persist its entry in the
                # root before any payload removal on the very first deletion.
                os.fsync(descriptor)
                for directory in directories:
                    if directory.exists():
                        shutil.rmtree(directory)
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            # Keep the permanent admission fence small, without source paths,
            # request content, sessions, or an ever-growing list of revisions.
            atomic_json(marker, tombstone)
            return {"jobId": job_id, "deleted": True}

    def checkpoint(self, run_id: str, execution_id: str, key: str, value) -> None:
        with self.locked():
            state = self.get_control(run_id)
            if state["executionId"] != execution_id or state["status"] != "running" or state["stopRequested"]:
                raise RunCancelled()
            atomic_json(self.directory(run_id) / "checkpoints" / (digest(key) + ".json"), {"key": key, "value": value})

    def load_checkpoint(self, run_id: str, key: str):
        path = self.directory(run_id) / "checkpoints" / (digest(key) + ".json")
        if not path.is_file():
            return None
        data = json.loads(path.read_text())
        if data["key"] != key:
            raise RunnerError("CHECKPOINT_MISMATCH", "检查点身份不一致", 500)
        return data["value"]

    @staticmethod
    def public(state: dict, *, copy_content: bool = True) -> dict:
        """The full HTTP GET owns its decoded tree; other callers keep copies."""
        names = ("runId", "jobId", "revision", "inputFingerprint", "kind", "status", "progress",
                 "result", "receipt", "mapping", "issues", "preview", "quiescent", "budgetSeconds", "maxModelCalls", "threadId", "turnId", "modelCalls", "createdAt", "updatedAt",
                 "runtimeVersion", "runtimeFingerprint", "sourceManifestSHA256", "executionId")
        result = {key: deepcopy(state.get(key)) if copy_content else state.get(key) for key in names}
        if state.get('desktopAgentWorkflow') == 'desktop-agent-v1':
            for key in ('desktopAgentWorkflow', 'actualEngine', 'desktopAgentSessions', 'desktopMediaReads'):
                result[key] = deepcopy(state.get(key)) if copy_content else state.get(key)
        result['sessions'], result['currentSessionLedger'] = public_session_ledger(state)
        if 'sourcePixelPreparations' in state:
            result['sourcePixelPreparations'] = public_pixel_preparations(state)
        # Fail closed on missing or malformed persisted ownership records.
        # Zero proves known empty ownership only in a true quiet terminal state.
        process, processes = state.get('process'), state.get('processes')
        known = ('process' in state and 'processes' in state
            and (process is None or isinstance(process, dict) and bool(process))
            and isinstance(processes, dict)
            and all(isinstance(record, dict) and bool(record) for record in processes.values()))
        owned_count = (int(process is not None) + len(processes)) if known else None
        if owned_count == 0 and not (state.get('status') in TERMINAL and state.get('quiescent') is True):
            owned_count = None
        result['ownedProcessCount'] = owned_count
        try:
            manifest = public_execution_manifest(state.get('executionManifest'), state.get('sessions', {}),
                state.get('sourcePixelPreparations'), state.get('executionId'))
        except ConfigurationMismatch:
            raise RunnerError('CONFIGURATION_MISMATCH', '任务持久执行配置与当前观察不一致', 409) from None
        if manifest is not None:
            result['executionManifest'] = manifest
        pipeline = state.get('pipelineProgress')
        if isinstance(pipeline, dict):
            fields = ('startedAt', 'stage', 'videoReadCount', 'generatedCount',
                'totalEpisodes', 'elapsedSeconds', 'transportRetryCount', 'cacheHitCount', 'reusedReadCount',
                'reusedModelCalls', 'reusedSourceSeconds', 'revalidatedCount',
                'textCacheHitCount', 'reusedWriterCount', 'reusedBodyRepairCount',
                'reusedTextModelCalls', 'reusedTextSeconds', 'revalidatedTextCount')
            public_pipeline = {key: deepcopy(pipeline[key]) for key in fields if key in pipeline}
            if state.get('status') == 'running' and isinstance(pipeline.get('startedAt'), str):
                try:
                    begun = datetime.fromisoformat(pipeline['startedAt'].replace('Z', '+00:00'))
                    if begun.tzinfo is not None:
                        public_pipeline['elapsedSeconds'] = round(max(0., (datetime.now(timezone.utc) - begun).total_seconds()), 3)
                except (ValueError, OverflowError):
                    pass  # Preserve the real stored snapshot if no valid start exists.
            public_pipeline['episodeStages'] = []
            stages = pipeline.get('episodeStages')
            for row in stages if isinstance(stages, list) else []:
                if not isinstance(row, dict):
                    continue
                public_row = {key: deepcopy(row[key]) for key in ('episode', 'stage', 'updatedAt') if key in row}
                if isinstance(row.get('error'), dict):
                    public_row['error'] = {key: deepcopy(row['error'][key])
                        for key in ('code', 'message') if key in row['error']}
                    projected = public_provider_http_error(row['error'].get('safeProviderError'))
                    if projected is not None:
                        public_row['error']['safeProviderError'] = projected
                diagnostic = row.get('sourceDiagnostic')
                if isinstance(diagnostic, dict):
                    allowed_counts = ('sourceFieldIssueCount', 'blockingIssueCount', 'mechanicalProjectionCount',
                        'sourceSupplementLimit', 'sourceSupplementCount', 'unresolvedIssueCount')
                    safe = {key: diagnostic[key] for key in allowed_counts
                        if type(diagnostic.get(key)) is int and diagnostic[key] >= 0}
                    categories = diagnostic.get('issueCategories')
                    if isinstance(categories, list):
                        allowed_categories = {'person.name', 'person.identity', 'relation.relationship',
                            'event.speakerId', 'event.subjects', 'event.action', 'event.result', 'event.sourceConsistency',
                            'event.cause', 'event.mode', 'event.evidenceIds',
                            'evidence.speakerId', 'evidence.personIds', 'scene.mode', 'ending.ending',
                            'person.referenceMatch', 'evidence.visiblePersonIds', 'evidence.mentionedPersonIds',
                            'scene.mediaTime', 'event.mediaTime', 'evidence.mediaTime', 'request.mediaTime'}
                        safe['issueCategories'] = sorted({category for category in categories
                            if isinstance(category, str) and category in allowed_categories})
                    for key in ('sourceReadReused', 'sourceReadRevalidated'):
                        if type(diagnostic.get(key)) is bool:
                            safe[key] = diagnostic[key]
                    public_row['sourceDiagnostic'] = safe
                public_pipeline['episodeStages'].append(public_row)
            result['pipelineProgress'] = public_pipeline
        return result
