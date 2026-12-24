"""One owned native Gemini original-MP4 request; no frame extraction or retry."""
from __future__ import annotations

import base64
from copy import deepcopy
import hashlib
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import math
import os
from pathlib import Path
import queue
import re
import stat
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

import validation as v
import native_video_evidence as native
import source_pixel_evidence as source_pixels
import desktop_source_clock as source_clocks
from shared_native_admission import owned_native_slot
from direct_review_transport import DirectReviewClient, _OwnedHTTPHandler, _NoRedirect, _ResponseDiagnostics, transport_failure
from run_store import MAX_STAGE_TIMEOUT_SECONDS, RunCancelled, RunnerError, digest, now
from effective_execution_config import ConfigurationMismatch, observe_gateway_configuration
from safe_provider_error import (read_http_error, http_error_message, public_provider_http_error,
    provider_has_no_available_accounts)
from compact_native_patch_schema import (generation_config, source_patch_wire_prompt, _owned_contract,
    shared_contract, adapt_shared_result, decode_shared_final_text, validate_shared_session)

MODEL = 'gemini-3.1-pro-low'
PROFILE = 'native-gemini-original-video-v1'
TEXT_PROFILE = 'native-gemini-text-json-v1'
PROVIDER = 'https://sub2.xlbby.com'
MAX_REQUEST_BYTES = 256 * 1024**2
MAX_RESPONSE_BYTES = 16 * 1024**2
_NATIVE_TYPES = {'object': 'OBJECT', 'array': 'ARRAY', 'string': 'STRING',
                 'integer': 'INTEGER', 'number': 'NUMBER', 'boolean': 'BOOLEAN'}
_FINISH_REASONS = {'STOP', 'MAX_TOKENS', 'SAFETY', 'RECITATION', 'OTHER',
                   'BLOCKLIST', 'PROHIBITED_CONTENT', 'SPII', 'MALFORMED_FUNCTION_CALL'}
_BLOCK_REASONS = {'BLOCK_REASON_UNSPECIFIED', 'SAFETY', 'OTHER', 'BLOCKLIST',
                  'PROHIBITED_CONTENT', 'IMAGE_SAFETY'}


def native_response_status(response):
    """Keep only bounded protocol labels, never candidate text or thoughts.

    Missing and unknown labels remain distinct from a proven MAX_TOKENS stop.
    This is diagnostic metadata, not permission to accept partial content.
    """
    def label(value, allowed):
        return None if value is None else value if isinstance(value, str) and value in allowed else 'UNKNOWN'

    response = response if isinstance(response, dict) else {}
    candidates = response.get('candidates')
    candidate = candidates[0] if isinstance(candidates, list) and len(candidates) == 1 else None
    feedback = response.get('promptFeedback')
    return {'nativeCandidateCount': len(candidates) if isinstance(candidates, list) else None,
        'nativeFinishReason': label(candidate.get('finishReason'), _FINISH_REASONS) if isinstance(candidate, dict) else None,
        'nativeBlockReason': label(feedback.get('blockReason'), _BLOCK_REASONS) if isinstance(feedback, dict) else None,
        'nativeResponseErrorPresent': bool(response.get('error'))}


def native_truncated_output(error, session):
    """Only a proven, closed MAX_TOKENS response permits bounded regeneration."""
    state = session if isinstance(session, dict) else {}
    diagnostic = state.get('responseDiagnostics', {})
    return bool(isinstance(error, RunnerError) and error.code == 'MODEL_ERROR'
        and state.get('status') == 'failed' and state.get('errorCode') == error.code
        and state.get('quiescent') is True and state.get('httpRequests') == 1
        and state.get('result') is None and diagnostic.get('nativeProtocol') == 'gemini-native'
        and diagnostic.get('httpStatus') == 200
        and diagnostic.get('failureClassification') == 'invalid_native_protocol'
        and diagnostic.get('nativeSTOPObserved') is False
        and diagnostic.get('completedResponseParsed') is False
        and diagnostic.get('nativeCandidateCount') == 1
        and diagnostic.get('nativeFinishReason') == 'MAX_TOKENS'
        and diagnostic.get('nativeBlockReason') in (None, 'BLOCK_REASON_UNSPECIFIED')
        and diagnostic.get('nativeResponseErrorPresent') is False)


class NativeProviderHttpError(RunnerError):
    """Only a bounded, sanitized provider HTTP reason may reach homepage text."""
    def __init__(self, status, capture):
        super().__init__('MODEL_ERROR', http_error_message(status, capture), 502)
        self.provider_http_status = status
        self.safe_provider_error = public_provider_http_error({**(capture or {}), "httpStatus": status})
        self.provider_unavailable = provider_has_no_available_accounts(self.safe_provider_error)


class NativeFinalTextJSONError(RunnerError):
    """A complete STOP final text remains failed, never a result or cache entry."""
    def __init__(self, text, error, meta, *, retain_unparsed=False):
        super().__init__('INVALID_RESULT', '原生视频最终结果不是完整JSON', 502)
        try:
            encoded = text.encode('utf-8')
        except UnicodeError:
            encoded = None
        self.parse_diagnostics = {'profile': 'native-final-text-json-failure-v1',
            'category': 'json_syntax_error' if isinstance(error, json.JSONDecodeError) else 'nonfinite_json_constant',
            'line': error.lineno if isinstance(error, json.JSONDecodeError) else None,
            'column': error.colno if isinstance(error, json.JSONDecodeError) else None,
            'position': error.pos if isinstance(error, json.JSONDecodeError) else None,
            'characterCount': len(text), 'utf8ByteCount': len(encoded) if encoded is not None else None,
            'utf8EncodingValid': encoded is not None,
            'finalTextSHA256': hashlib.sha256(encoded).hexdigest() if encoded is not None else None}
        self.final_text_meta = {**meta, 'candidateCount': 1, 'finishReason': 'STOP',
            'responseSHA256': self.parse_diagnostics['finalTextSHA256']}
        self.unparsed_final_text = text if retain_unparsed and encoded is not None else None


def retry_after_seconds(value):
    """Read only a bounded, count/date header; never retain its raw contents."""
    if not isinstance(value, str) or len(value) > 128:
        return None
    try:
        if re.fullmatch(r'\d+(?:\.\d+)?', value.strip()):
            seconds = float(value)
        else:
            instant = parsedate_to_datetime(value)
            if instant.tzinfo is None:
                return None
            seconds = max(0., (instant - datetime.now(timezone.utc)).total_seconds())
        return seconds if math.isfinite(seconds) and seconds >= 0 else None
    except (ValueError, TypeError, OverflowError):
        return None


def native_transport_failure(error, session):
    """Narrow the proven classifier to native HTTP status / actual read errors."""
    outcome = transport_failure(error, session)
    diagnostics = session.get('responseDiagnostics', {}) if isinstance(session, dict) else {}
    classification = diagnostics.get('failureClassification')
    is_http = (classification == 'http_transport_error'
        and diagnostics.get('transportExceptionType') == 'HTTPError'
        and diagnostics.get('httpStatus') in {408, 429, 500, 502, 503, 504})
    is_read = classification == 'transport_read_error'
    if (diagnostics.get('nativeProtocol') != 'gemini-native'
            or diagnostics.get('nativeSTOPObserved') is True or not (is_http or is_read)):
        outcome.update(retryableTransport=False, reason='native_complete_reply_or_non_transient_failure')
    outcome.update(httpStatus=diagnostics.get('httpStatus'),
        retryAfterSeconds=diagnostics.get('retryAfterSeconds'),
        nativeSTOPObserved=diagnostics.get('nativeSTOPObserved') is True)
    return outcome


def native_empty_writer_transport_failure(error, session, execution_id):
    """Recognize a closed, sent writer call with explicit zero-response I/O failure.

    The caller must bind this state to its current saved writer session and
    retain its existing request/deadline limits. Timeout alone is not evidence;
    the stopped worker must also have recorded a concrete socket exception.
    """
    state = session if isinstance(session, dict) else {}
    diagnostics = state.get('responseDiagnostics')
    video = state.get('transport') == 'gemini-native-video'
    receipt = state.get('nativeVideoReceipt' if video else 'nativeTextReceipt')
    if not isinstance(diagnostics, dict) or not isinstance(receipt, dict):
        return False
    socket_errors = {'RemoteDisconnected', 'ConnectionResetError', 'ConnectionAbortedError',
        'ConnectionRefusedError', 'BrokenPipeError', 'TimeoutError'}
    return bool(isinstance(error, RunnerError) and error.code in {'MODEL_ERROR', 'TURN_TIMEOUT'}
        and re.fullmatch('[a-f0-9]{32}', str(execution_id))
        and state.get('executionId') == execution_id
        and state.get('transport') in {'gemini-native-video', 'gemini-native-text'}
        and state.get('profile') == (PROFILE if video else TEXT_PROFILE)
        and state.get('status') == 'failed' and state.get('errorCode') == error.code
        and state.get('quiescent') is True
        and type(state.get('httpRequests')) is int and state['httpRequests'] == 1
        and state.get('httpRequestBodySent') is True
        and 'result' in state and state['result'] is None
        and diagnostics.get('profile') == 'direct-response-metadata-v1'
        and diagnostics.get('nativeProtocol') == 'gemini-native'
        and diagnostics.get('failureClassification') == 'native_non_http_failure'
        and diagnostics.get('transportExceptionType') in socket_errors
        and 'httpStatus' in diagnostics and diagnostics['httpStatus'] is None
        and 'contentType' in diagnostics and diagnostics['contentType'] is None
        and type(diagnostics.get('bytesRead')) is int and diagnostics['bytesRead'] == 0
        and type(diagnostics.get('completedEvents')) is int and diagnostics['completedEvents'] == 0
        and diagnostics.get('completedResponseParsed') is False
        and diagnostics.get('nativeSTOPObserved') is False
        and ('nativeCandidateCount' not in diagnostics
            or type(diagnostics['nativeCandidateCount']) is int and diagnostics['nativeCandidateCount'] == 0)
        and diagnostics.get('nativeFinishReason') is None
        and diagnostics.get('nativeBlockReason') in (None, 'BLOCK_REASON_UNSPECIFIED')
        and ('nativeResponseErrorPresent' not in diagnostics
            or diagnostics['nativeResponseErrorPresent'] is False)
        and receipt.get('status') == 'failed'
        and type(receipt.get('candidateCount')) is int and receipt['candidateCount'] == 0
        and receipt.get('finishReason') is None
        and receipt.get('blockReason') in (None, 'BLOCK_REASON_UNSPECIFIED')
        and receipt.get('resultSHA256') is None and receipt.get('responseSHA256') is None)


def wait_native_retry(context, deadline, attempt, disposition, check):
    """Cancellable finite backoff inside the original, unextended stage budget."""
    check()
    header = disposition.get('retryAfterSeconds')
    delay = header if type(header) in (int, float) and math.isfinite(header) and header >= 0 else min(2., .5 * 2**attempt)
    begun = time.monotonic()
    target = min(deadline, begun + delay)
    cancellation = getattr(context, 'cancel_event', None)
    while time.monotonic() < target:
        check()
        step = min(.05, target - time.monotonic())
        if step <= 0:
            break
        if cancellation is not None:
            if cancellation.wait(step):
                raise RunCancelled()
        else:
            time.sleep(step)
    check()
    if time.monotonic() >= deadline:
        raise RunnerError('TURN_TIMEOUT', '原生模型恢复等待已达到原阶段时间预算', 504)
    return {'requestedBackoffSeconds': delay, 'backoffSeconds': round(time.monotonic() - begun, 3)}


def native_schema(contract):
    """Explicit native Schema adaptation; the original strict schema stays enforced."""
    if not isinstance(contract, dict):
        raise RunnerError('INVALID_NATIVE_SCHEMA', '原生视频输出契约无效', 422)
    allowed = {'type', 'properties', 'required', 'additionalProperties', 'items', 'enum', 'const',
               'description', 'minimum', 'maximum', 'minItems', 'maxItems', 'minLength', 'maxLength'}
    if set(contract) - allowed:
        raise RunnerError('INVALID_NATIVE_SCHEMA', '原生视频输出契约含未支持约束', 422)
    kind = contract.get('type')
    if kind is None and ('const' in contract or contract.get('enum')):
        sample = contract['const'] if 'const' in contract else contract['enum'][0]
        kind = 'boolean' if type(sample) is bool else 'integer' if type(sample) is int else 'number' if type(sample) is float else 'string' if type(sample) is str else None
    if kind not in _NATIVE_TYPES:
        raise RunnerError('INVALID_NATIVE_SCHEMA', '原生视频输出契约缺明确类型', 422)
    result = {'type': _NATIVE_TYPES[kind]}
    for name in ('description', 'minimum', 'maximum', 'minItems', 'maxItems', 'minLength', 'maxLength'):
        if name in contract:
            result[name] = deepcopy(contract[name])
    if kind == 'object':
        props = contract.get('properties')
        if not isinstance(props, dict) or contract.get('additionalProperties') is not False:
            raise RunnerError('INVALID_NATIVE_SCHEMA', '原生视频对象须保持封闭字段契约', 422)
        result['properties'] = {name: native_schema(child) for name, child in props.items()}
        result['required'] = deepcopy(contract.get('required', list(props)))
    if kind == 'array':
        result['items'] = native_schema(contract.get('items'))
    if 'const' in contract:
        result['enum'] = [deepcopy(contract['const'])]
    elif 'enum' in contract:
        result['enum'] = deepcopy(contract['enum'])
    return result


def completed_native_response(response, output_schema, *, defer_source_patch_validation=False,
                              retain_unparsed_source_patch=False, retain_parsed_final_text=False, final_text_observer=None):
    """STOP + sole model candidate + non-thought JSON object; no text salvage."""
    meta = {'candidateCount': 0, 'finishReason': None, 'thoughtPartsIgnored': 0,
            'nativeRequestedThinking': 'provider-default'}
    if not isinstance(response, dict) or response.get('error'):
        raise RunnerError('MODEL_ERROR', '原生视频响应未完成', 502)
    feedback = response.get('promptFeedback')
    if isinstance(feedback, dict) and feedback.get('blockReason') not in (None, '', 'BLOCK_REASON_UNSPECIFIED'):
        raise RunnerError('MODEL_ERROR', '原生视频请求未获得完整候选', 502)
    candidates = response.get('candidates')
    if not isinstance(candidates, list) or len(candidates) != 1:
        raise RunnerError('INVALID_RESULT', '原生视频须返回唯一候选', 502)
    candidate = candidates[0]
    if not isinstance(candidate, dict) or candidate.get('finishReason') != 'STOP':
        raise RunnerError('MODEL_ERROR', '原生视频候选未明确STOP，禁止采用部分内容', 502)
    content = candidate.get('content')
    if not isinstance(content, dict) or content.get('role') not in (None, 'model'):
        raise RunnerError('INVALID_RESULT', '原生视频最终内容角色无效', 502)
    parts = content.get('parts')
    if not isinstance(parts, list):
        raise RunnerError('INVALID_RESULT', '原生视频最终内容无效', 502)
    texts = []
    for part in parts:
        if not isinstance(part, dict) or part.get('thought') not in (None, False, True):
            raise RunnerError('INVALID_RESULT', '原生视频内容类型无效', 502)
        if part.get('thought') is True:
            meta['thoughtPartsIgnored'] += 1
            continue  # Never inspect, persist or return thought text/signatures.
        if not isinstance(part.get('text'), str) or set(part) - {'text', 'thought', 'thoughtSignature'}:
            raise RunnerError('INVALID_RESULT', '原生视频禁止工具或非文本最终结果', 502)
        texts.append(part['text'])
    if len(texts) != 1:
        raise RunnerError('INVALID_RESULT', '原生视频必须返回唯一完整JSON文本', 502)
    text = texts[0]
    if final_text_observer is not None:
        final_text_observer(text)
    try:
        result = json.loads(text, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (ValueError, TypeError) as error:
        raise NativeFinalTextJSONError(text, error, meta,
            retain_unparsed=retain_unparsed_source_patch) from None
    if not isinstance(result, dict):
        raise RunnerError('INVALID_RESULT', '原生视频最终结果必须是对象', 502)
    if not defer_source_patch_validation:
        try:
            v.conform(result, output_schema)
        except v.InvalidOutput:
            raise RunnerError('INVALID_RESULT', '原生视频最终对象不符合固定契约', 502) from None
    usage = response.get('usageMetadata')
    usage = {key: usage[key] for key in ('promptTokenCount', 'candidatesTokenCount', 'totalTokenCount', 'thoughtsTokenCount')
             if type(usage.get(key)) is int and usage[key] >= 0} if isinstance(usage, dict) else {}
    meta.update(candidateCount=1, finishReason='STOP', publicTextLength=len(text),
                responseSHA256=hashlib.sha256(text.encode('utf-8')).hexdigest(),
                sourcePatchSchemaValidationDeferred=defer_source_patch_validation)
    if retain_parsed_final_text:
        meta['wireFinalText'] = text
    return result, usage, meta


class NativeGeminiVideoClient(DirectReviewClient):
    """Reuse the frozen owned-socket cancellation primitive, never its image request."""
    def __init__(self, context, *, stage_deadline, check=None, max_calls=3, text_only=False, admission_phase="writer"):
        if context.request.get('kind') != 'original' and not text_only:
            raise RunnerError('INVALID_NATIVE_PROFILE', '原视频调用仅适用于原文', 422)
        try:
            if native.desktop_gemini_replacement_enabled(context.request):
                self.model = context.request['model']
            elif native.desktop_gemini_writer_enabled(context.request) or (
                    not text_only and native.desktop_flash_source_enabled(context.request)):
                # The request owns the active model.  Historical sessions keep
                # their model in the stored receipt and are validated there;
                # this value only chooses the next real HTTP endpoint.
                self.model = context.request['nativeSourceModel']
            else:
                self.model = MODEL
            self.native_media_profile = None if text_only else native.native_media_profile(context.request)
            self.native_media_parameters = None if text_only else native.native_media_requested_parameters(context.request)
        except ValueError as error:
            raise RunnerError('INVALID_NATIVE_PROFILE', str(error), 422) from error
        super().__init__(context, stage_deadline=stage_deadline, check=check,
            profile=TEXT_PROFILE if text_only else PROFILE,
            native_provider_default=(context.request.get('model') in {MODEL, *native.GEMINI_SOURCE_MODELS}
                and context.request.get('effort') == 'provider_default'))
        if type(max_calls) is not int or not 1 <= max_calls <= 3:
            raise RunnerError('INVALID_NATIVE_BUDGET', '原生视频阶段请求预算须为1至3', 422)
        if admission_phase not in {"source", "writer"}:
            raise RunnerError("INVALID_NATIVE_PHASE", "原生模型调度阶段无效", 422)
        self.admission_phase = admission_phase
        self.max_calls, self.calls_started = max_calls, 0
        self.last_call_receipt = None
        self.native_profile = PROFILE
        self.native_transport = 'gemini-native-video'
        self.receipt_key = 'nativeVideoReceipt'
        parsed = urllib.parse.urlsplit(self.url)
        self.url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc,
            '/native_video/v1beta/models/' + self.model + ':generateContent', '', ''))

    def _video_bytes(self, video):
        if (not isinstance(video, dict) or set(video) != {'path', 'sha256', 'sizeBytes', 'episode', 'durationSeconds'}
                or not isinstance(video['path'], str) or not Path(video['path']).is_absolute()
                or not isinstance(video['sha256'], str) or not re.fullmatch('[a-f0-9]{64}', video['sha256'])
                or type(video['sizeBytes']) is not int or video['sizeBytes'] <= 0
                or type(video['episode']) is not int or video['episode'] <= 0
                or type(video['durationSeconds']) not in (int, float)
                or not math.isfinite(video['durationSeconds']) or video['durationSeconds'] <= 0):
            raise RunnerError('INVALID_NATIVE_VIDEO', '原生视频来源描述无效', 422)
        path = Path(video['path'])
        if path.is_symlink() or path.resolve(strict=True) != path:
            raise RunnerError('INVALID_NATIVE_VIDEO', '原生视频须使用已绑定原文件路径', 422)
        if 4 * ((video['sizeBytes'] + 2) // 3) > MAX_REQUEST_BYTES:
            raise RunnerError('INPUT_BUDGET_EXCEEDED', '完整原视频超请求预算，禁止截断或降画质', 422)
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            before = os.fstat(descriptor)
            if not stat.S_ISREG(before.st_mode) or before.st_size != video['sizeBytes']:
                raise RunnerError('INVALID_NATIVE_VIDEO', '原视频大小或类型与绑定不符', 422)
            chunks, hasher = [], hashlib.sha256()
            while True:
                self._require_active()
                chunk = os.read(descriptor, 1024 * 1024)
                if not chunk:
                    break
                chunks.append(chunk);hasher.update(chunk)
            after = os.fstat(descriptor)
            if ((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
                    != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)
                    or hasher.hexdigest() != video['sha256']):
                raise RunnerError('INVALID_NATIVE_VIDEO', '原视频执行期间变化或SHA与绑定不符', 422)
            raw = b''.join(chunks)
            if len(raw) != video['sizeBytes'] or raw[4:8] != b'ftyp':
                raise RunnerError('INVALID_NATIVE_VIDEO', '原生视频只提交已验证完整MP4', 422)
            return raw
        finally:
            os.close(descriptor)

    @staticmethod
    def _original_image_limit(prompt, schema, session, video, images):
        """The attribution protocol alone owns its declared 48-image budget."""
        from desktop_semantic_recovery import RESPONSE_KIND
        from gemini_writer_contract import image_attachment_limit
        marked = schema.get('properties', {}).get('kind', {}).get('enum') == [RESPONSE_KIND]
        scoped = isinstance(session, str) and session.startswith('gemini-attribution-completion-')
        if not marked and not scoped:
            return 24
        try:
            if not marked or not scoped:
                raise ValueError('归属收尾协议与阶段不一致')
            limit = image_attachment_limit(prompt, schema, video, images)
            if re.fullmatch('gemini-attribution-completion-(?:local-repair-)?' + str(video['episode']) + '-[a-f0-9]{12}', session) is None:
                raise ValueError('归属收尾阶段与目标集不一致')
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise RunnerError('INVALID_NATIVE_IMAGES', '归属收尾原图必须绑定完整协议且最多48张', 422) from error
        return limit

    def _original_image_parts(self, images, *, limit=24):
        """Send unchanged, bound run-local PNGs only for the explicit Gemini writer."""
        if images is None or images == []:
            return [], []
        if not native.desktop_gemini_writer_enabled(self.request) or not isinstance(images, list) or len(images) > limit:
            raise RunnerError('INVALID_NATIVE_IMAGES', '原图附件只适用于显式Gemini写作流程且不得超过协议预算', 422)
        parts, receipts = [], []
        root = self.context.run_dir.resolve(strict=True)
        for image in images:
            if not isinstance(image, dict) or set(image) != {'path', 'sha256'}:
                raise RunnerError('INVALID_NATIVE_IMAGES', '原图附件必须绑定路径和SHA256', 422)
            path = Path(image['path'])
            if (not path.is_absolute() or path.is_symlink() or path.resolve(strict=True) != path
                    or not path.is_relative_to(root)):
                raise RunnerError('INVALID_NATIVE_IMAGES', '原图附件必须位于本任务目录', 422)
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                before = os.fstat(descriptor)
                if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= 32 * 1024**2:
                    raise RunnerError('INVALID_NATIVE_IMAGES', '原图附件类型或大小不符合预算', 422)
                self._require_active()
                raw = b''
                while True:
                    self._require_active()
                    chunk = os.read(descriptor, 1024 * 1024)
                    if not chunk:
                        break
                    raw += chunk
                after = os.fstat(descriptor)
                if ((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
                        != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)
                        or hashlib.sha256(raw).hexdigest() != image['sha256']
                        or not raw.startswith(b'\x89PNG\r\n\x1a\n')):
                    raise RunnerError('INVALID_NATIVE_IMAGES', '原图附件执行期间变化或不符合PNG绑定', 422)
            finally:
                os.close(descriptor)
            parts.append({'inlineData': {'mimeType': 'image/png', 'data': base64.b64encode(raw).decode('ascii')}})
            receipts.append({'path': str(path), 'sha256': image['sha256'], 'sizeBytes': len(raw), 'mimeType': 'image/png'})
        return parts, receipts

    def ask(self, prompt, *, video, output_schema, session='native-video', timeout_seconds=None, validate=None,
            source_pixel_bundle=None, original_images=None, source_clock=False):
        return self._ask_native(prompt, video=video, output_schema=output_schema, session=session,
            timeout_seconds=timeout_seconds, validate=validate, source_pixel_bundle=source_pixel_bundle,
            original_images=original_images, source_clock=source_clock)

    def _ask_native(self, prompt, *, video, output_schema, session, timeout_seconds, validate,
                    source_pixel_bundle=None, original_images=None, source_clock=False):
        with self._ask_lock, owned_native_slot(self, timeout_seconds) as admission:
            self._require_active()
            if self.calls_started >= self.max_calls:
                raise RunnerError('MODEL_BUDGET_EXCEEDED', '原生视频已达到本阶段请求预算', 429)
            if not isinstance(prompt, str) or not prompt.strip():
                raise RunnerError('INVALID_NATIVE_REQUEST', '原生视频指令不能为空', 422)
            from source_field_repair import SPARSE_PROOF_PROTOCOL, citation_sparse_owned_request
            sparse_proof = output_schema.get('properties', {}).get('protocol', {}).get('const') == SPARSE_PROOF_PROTOCOL
            if sparse_proof:
                if video is None:
                    raise RunnerError('INVALID_NATIVE_REQUEST', '稀疏来源补证必须绑定同一完整MP4', 422)
                citation_sparse_owned_request(prompt, output_schema, video)
            prompt = source_patch_wire_prompt(prompt, output_schema, video)
            clock_contract = (source_clocks.native_wire_request(prompt, output_schema, video, self.request)
                if source_clock else None)
            if source_clock and (source_pixel_bundle is not None or original_images is not None):
                raise RunnerError('INVALID_NATIVE_REQUEST', '完整原读时钟不可混入补证或写作原图', 422)
            pixel_receipt = None
            if source_pixel_bundle is not None:
                if video is None or not re.fullmatch(r'evidence-flow-source-supplement-[1-9][0-9]*(?:-protocol-correction)?-http-[0-2]', session):
                    raise RunnerError('INVALID_SOURCE_PIXEL_EVIDENCE', '原像素仅用于既有首/第二来源补证', 422)
                try:
                    pixel_receipt = source_pixels.validate_receipt(source_pixel_bundle['receipt'],
                        prompt=prompt, schema=output_schema, video=video)
                except (ValueError, KeyError, TypeError) as error:
                    raise RunnerError('INVALID_SOURCE_PIXEL_EVIDENCE', str(error), 422) from error
            try:
                image_limit = self._original_image_limit(prompt, output_schema, session, video, original_images)
                image_parts, image_receipts = self._original_image_parts(original_images, limit=image_limit)
            except RunnerError as error:
                if (error.code == 'INVALID_NATIVE_IMAGES' and isinstance(session, str)
                        and session.startswith('gemini-attribution-completion-')):
                    # This branch precedes save_session, reserve_model_call and
                    # the HTTP worker. It proves only this attempt was unsent;
                    # it is not permission to retry any prior/unknown attempt.
                    error.native_preflight_rejection = {
                        'profile': 'native-attribution-image-preflight-rejection-v1',
                        'runId': self.context.run_id, 'executionId': self.context.execution_id,
                        'runtimeIdentity': deepcopy(self.context.runtime_identity),
                        'session': session, 'errorCode': error.code,
                        'contractSHA256': digest({'prompt': prompt, 'schema': output_schema,
                            'video': video, 'images': original_images, 'session': session}),
                        'phase': 'original-image-preflight', 'currentAttemptHttpRequests': 0,
                        'nativeSessionCreatedForAttempt': False, 'modelCallReservedForAttempt': False,
                        'requestBodySentForAttempt': False}
                raise
            input_images = pixel_receipt['binding']['inputImages'] if pixel_receipt is not None else len(image_parts)
            local_frames = pixel_receipt['binding']['localFramesExtracted'] if pixel_receipt is not None else 0
            request_profile = source_pixels.NATIVE_PROFILE if pixel_receipt is not None else self.native_profile
            timeout_seconds = MAX_STAGE_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
            if (type(timeout_seconds) not in (int, float) or not math.isfinite(timeout_seconds) or timeout_seconds <= 0):
                raise RunnerError('INVALID_TIMEOUT', '原生视频时间预算无效', 422)
            begun = time.monotonic()
            task_started_at = now()
            deadline = min(self.stage_deadline, begun + timeout_seconds, begun + MAX_STAGE_TIMEOUT_SECONDS, admission.deadline)
            parts = []
            if video is not None:
                original = self._video_bytes(video)
                part = {'inlineData': {'mimeType': 'video/mp4', 'data': base64.b64encode(original).decode('ascii')}}
                if self.native_media_parameters is not None:
                    part.update(deepcopy(self.native_media_parameters))
                parts.append(part)
                del original
            if source_pixel_bundle is not None:
                try:
                    parts.extend(source_pixels.parts(source_pixel_bundle, prompt, output_schema, video))
                except (ValueError, KeyError, TypeError) as error:
                    raise RunnerError('INVALID_SOURCE_PIXEL_EVIDENCE', str(error), 422) from error
            parts.extend(image_parts)
            output_config, output_projection = generation_config(output_schema,
                native_schema(output_schema), prompt=prompt, video=video)
            if clock_contract is not None:
                if output_projection is not None:
                    raise RunnerError('INVALID_NATIVE_REQUEST', '原读时钟与补证投影不可混用', 422)
                prompt, clock_schema, output_config, output_projection = clock_contract
            if original_images is not None:
                if not (native.desktop_gemini_writer_enabled(self.request)
                        or native.desktop_gemini_replacement_enabled(self.request)) or output_projection is not None:
                    raise RunnerError('INVALID_NATIVE_IMAGES', 'Gemini写作原图没有绑定显式流程', 422)
                from gemini_writer_contract import bind_prompt
                prompt = bind_prompt(prompt, output_config['responseSchema'], video, image_receipts)
            parts.append({'text': prompt})
            payload = {'contents': [{'role': 'user', 'parts': parts}], 'generationConfig': output_config}
            raw = json.dumps(payload, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')
            del payload, parts
            if len(raw) > MAX_REQUEST_BYTES:
                raise RunnerError('INPUT_BUDGET_EXCEEDED', '完整原生视频请求超预算，禁止截断', 422)
            self._require_active()
            if time.monotonic() >= deadline:
                raise RunnerError('TURN_TIMEOUT', '原生视频输入准备已达到阶段预算', 504)
            request_sha = hashlib.sha256(raw).hexdigest()
            request_hash = digest({'profile': request_profile, 'executionId': self.context.execution_id, 'requestSHA256': request_sha})
            previous = self.context.session(session)
            if previous.get('requestHash') == request_hash and previous.get('executionId') == self.context.execution_id:
                if previous.get('status') == 'completed':
                    if clock_contract is not None:
                        source_clocks.validate_session(previous, output_schema, video)
                    elif output_projection is not None:
                        validate_shared_session(previous, prompt, output_schema, video)
                    self.last_call_receipt = deepcopy(previous[self.receipt_key])
                    return deepcopy(previous['result'])
                raise RunnerError('DIRECT_REPLAY_BLOCKED', '原生视频请求状态已存在，禁止重复付费', 409)
            attempt = uuid.uuid4().hex
            receipt = {'callId': attempt, 'requestSHA256': request_sha,
                'videoIncluded': video is not None, 'model': self.model,
                'effort': 'provider_default', 'nativeRequestedThinking': 'provider-default', 'provider': PROVIDER,
                'status': 'starting', 'candidateCount': 0, 'finishReason': None, 'responseSHA256': None,
                'resultSHA256': None, 'promptSHA256': hashlib.sha256(prompt.encode('utf-8')).hexdigest(),
                'schemaSHA256': digest(output_schema)}
            if image_receipts:
                receipt['originalImageAttachments'] = image_receipts
                receipt['inputImages'] = len(image_receipts)
            if pixel_receipt is not None:
                receipt.update(sourcePixelEvidence=deepcopy(pixel_receipt),
                    sourcePixelEvidenceBinding=deepcopy(pixel_receipt['binding']),
                    inputImages=input_images, localFramesExtracted=local_frames,
                    sourcePixelPreparationSeconds=pixel_receipt['extractionSeconds'])
            if output_projection is not None:
                receipt['nativeOutputSchemaProjection'] = deepcopy(output_projection)
            if video is not None:
                receipt.update(videoSHA256=video['sha256'], videoBytes=video['sizeBytes'],
                    episode=video['episode'], durationSeconds=video['durationSeconds'])
                if self.native_media_profile is not None:
                    receipt.update(nativeVideoMediaProfile=self.native_media_profile,
                        nativeVideoMediaRequestedParameters=deepcopy(self.native_media_parameters),
                        providerSamplingVerified=False)
            state = {'profile': request_profile, 'transport': self.native_transport, 'executionId': self.context.execution_id,
                'clientScope': self.scope, 'requestHash': request_hash, 'status': 'starting', 'attemptId': attempt,
                'startedAt': task_started_at, 'inputPreparationSeconds': round(time.monotonic()-begun, 3), 'inputBytes': len(raw), 'inputVideos': int(video is not None), 'inputImages': input_images, 'localFramesExtracted': local_frames,
                'httpRequests': 0, 'result': None, self.receipt_key: receipt, 'quiescent': False,
                'nativeAdmission': deepcopy(admission.receipt)}
            if pixel_receipt is not None:
                state.update(sourcePixelEvidenceBinding=deepcopy(pixel_receipt['binding']),
                    sourcePixelEvidence=deepcopy(pixel_receipt),
                    sourcePixelPreparationSeconds=pixel_receipt['extractionSeconds'])
            if video is not None and self.native_media_profile is not None:
                state.update(nativeVideoMediaProfile=self.native_media_profile,
                    nativeVideoMediaRequestedParameters=deepcopy(self.native_media_parameters),
                    providerSamplingVerified=False)
            self.context.save_session(session, state)
            try:
                self._require_active()
                if time.monotonic() >= deadline:
                    raise RunnerError('TURN_TIMEOUT', '原生视频POST前阶段已到期', 504)
                self.context.reserve_model_call()
            except BaseException as error:
                self.context.save_session(session, {'status': 'failed', 'errorCode': getattr(error, 'code', 'MODEL_ERROR'),
                    'lastError': '原生视频未获得调用预算或阶段已结束', 'quiescent': True})
                raise
            self.calls_started += 1
            self.context.save_session(session, {'status': 'running', 'httpRequests': 1})
            http_started = time.monotonic()
            values = queue.Queue(maxsize=1)
            diagnostics = _ResponseDiagnostics()
            clock_capture = {}
            diagnostics.update(nativeProtocol='gemini-native', nativeSTOPObserved=False, retryAfterSeconds=None)
            self._record_body_sent = lambda: self.context.save_session(session, {'httpRequestBodySent': True})

            def worker():
                try:
                    self._require_active()
                    if time.monotonic() >= deadline:
                        raise RunnerError('TURN_TIMEOUT', '原生视频POST前已达到阶段预算', 504)
                    request = urllib.request.Request(self.url, raw, headers={'Authorization': 'Bearer ' + self._token,
                        'Content-Type': 'application/json', 'Accept': 'application/json'}, method='POST')
                    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _OwnedHTTPHandler(self), _NoRedirect())
                    with opener.open(request, timeout=max(.05, deadline - time.monotonic())) as upstream:
                        diagnostics.update(httpStatus=upstream.status)
                        if (video is not None or native.desktop_gemini_writer_enabled(self.request)
                                or native.desktop_gemini_replacement_enabled(self.request)):
                            try:
                                observed = observe_gateway_configuration(upstream.headers, self.request, video=video is not None)
                            except ConfigurationMismatch:
                                diagnostics.failure('configuration_mismatch')
                                raise RunnerError('CONFIGURATION_MISMATCH', '原视频网关实际角色与任务冻结配置不一致', 409) from None
                            if observed is not None:
                                diagnostics.update(gatewayConfiguration=observed)
                            self.context.save_session(session, {'responseDiagnostics': diagnostics.snapshot()})
                        if upstream.status != 200:
                            raise urllib.error.HTTPError(self.url, upstream.status, 'Native upstream HTTP status', upstream.headers, None)
                        if upstream.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
                            diagnostics.failure('unsupported_content_type')
                            raise RunnerError('MODEL_ERROR', '原生视频响应状态或类型无效', 502)
                        diagnostics.update(contentType='json')
                        try:
                            body = upstream.read(MAX_RESPONSE_BYTES + 1)
                        except BaseException as error:
                            diagnostics.failure('transport_read_error', error)
                            raise
                        diagnostics.add('bytesRead', len(body))
                        if len(body) > MAX_RESPONSE_BYTES:
                            diagnostics.failure('response_budget_exceeded')
                            raise RunnerError('INVALID_RESULT', '原生视频响应超完整解析预算', 502)
                        try:
                            response = json.loads(body)
                        except (ValueError, UnicodeError):
                            diagnostics.failure('invalid_native_json')
                            raise RunnerError('INVALID_RESULT', '原生视频响应不是完整JSON', 502) from None
                        self._require_active()
                        candidates = response.get('candidates') if isinstance(response, dict) else None
                        stop = (isinstance(candidates, list) and len(candidates) == 1
                            and isinstance(candidates[0], dict) and candidates[0].get('finishReason') == 'STOP')
                        diagnostics.update(nativeSTOPObserved=stop, **native_response_status(response))
                        try:
                            defer_patch = (video is not None
                                and self.context.request.get('originalNativeOnePass') is True
                                and re.fullmatch(r'evidence-flow-source-supplement-[1-9]\d*(?:-protocol-correction)?-http-[0-2]', session) is not None
                                and output_schema.get('properties', {}).get('protocol', {}).get('const') in ('id-reference-source-patch-v1', SPARSE_PROOF_PROTOCOL))
                            parsing_schema = (clock_schema if clock_contract is not None else
                                shared_contract(output_schema)['wireLocalSchema']
                                if output_projection is not None else output_schema)
                            complete = completed_native_response(response, parsing_schema,
                                defer_source_patch_validation=defer_patch if output_projection is None else False,
                                retain_unparsed_source_patch=defer_patch,
                                retain_parsed_final_text=output_projection is not None or sparse_proof,
                                final_text_observer=(lambda text: clock_capture.update(wireFinalText=text))
                                    if clock_contract is not None else None)
                            if clock_contract is not None:
                                _, usage, parsed_meta = complete
                                text = parsed_meta.pop('wireFinalText')
                                result, adapter, evidence = source_clocks.adapt_final_text(text, output_schema, video)
                                parsed_meta.update(sharedOutputAdapter=adapter, sharedOutputAdapterEvidence=evidence)
                                complete = result, usage, parsed_meta
                            elif output_projection is not None:
                                wire_result, usage, parsed_meta = complete
                                text = parsed_meta.pop('wireFinalText')
                                wire_result = decode_shared_final_text(text)
                                result, adapter = adapt_shared_result(wire_result, output_schema,
                                    response_sha256=parsed_meta['responseSHA256'])
                                evidence = {'profile': 'native-source-shared-row-adapter-evidence-v1',
                                    'wireFinalText': text, 'canonicalResult': deepcopy(result),
                                    'localSchema': deepcopy(output_schema),
                                    'wireLocalSchema': deepcopy(parsing_schema),
                                    'wireSchema': deepcopy(output_config['responseSchema'])}
                                adapter['evidenceSHA256'] = digest(evidence)
                                parsed_meta.update(sharedOutputAdapter=adapter, sharedOutputAdapterEvidence=evidence,
                                    sourcePatchSchemaValidationDeferred=defer_patch)
                                complete = result, usage, parsed_meta
                        except NativeFinalTextJSONError as error:
                            diagnostics.update(finalTextJSONFailure=deepcopy(error.parse_diagnostics))
                            diagnostics.failure('invalid_native_protocol')
                            raise
                        except RunnerError:
                            diagnostics.failure('invalid_native_protocol')
                            raise
                        except (ValueError, v.InvalidOutput, KeyError, TypeError):
                            diagnostics.failure('invalid_desktop_source_clock' if clock_contract is not None
                                else 'invalid_shared_native_protocol')
                            message = ('原视频时钟未通过严格格式校验，保留原始响应且未转换剧情'
                                if clock_contract is not None else '原生共享补证未通过严格槽与问题集合校验')
                            raise RunnerError('INVALID_RESULT', message, 502) from None
                        diagnostics.update(completedEvents=1, completedResponseParsed=True, terminalBoundary='json_body')
                        values.put((True, complete))
                except BaseException as error:
                    if isinstance(error, urllib.error.HTTPError):
                        diagnostics.failure('http_transport_error', error)
                        diagnostics.update(retryAfterSeconds=retry_after_seconds(error.headers.get('Retry-After') if error.headers else None))
                        diagnostics.update(providerHttpError=read_http_error(error, (self._token,)))
                        error.close()  # The raw provider body is never persisted.
                    elif diagnostics.snapshot().get('failureClassification') is None:
                        diagnostics.failure('native_non_http_failure', error)
                    values.put((False, error))
                finally:
                    self._close_sockets()

            self._worker = threading.Thread(target=worker, daemon=True, name='native-video-' + attempt[:12])
            self._worker.start()
            try:
                while True:
                    self._require_active()
                    if time.monotonic() >= deadline:
                        raise RunnerError('TURN_TIMEOUT', '原生视频达到总阶段时间预算', 504)
                    try:
                        ok, value = values.get(timeout=.05);break
                    except queue.Empty:
                        continue
                if not ok:
                    if isinstance(value, (RunnerError, RunCancelled)):
                        raise value
                    if isinstance(value, urllib.error.HTTPError):
                        error = NativeProviderHttpError(value.code, diagnostics.snapshot().get('providerHttpError'))
                        self.context.trip_provider_breaker(error)
                        raise error from None
                    raise RunnerError('MODEL_ERROR', '原生视频HTTP未获得完整结果', 502) from None
                self._worker.join(timeout=5)
                if not self.is_quiescent():
                    raise RunnerError('RPC_NOT_QUIESCENT', '原生视频请求工作线程尚未停止', 503)
                self._require_active()
                result, usage, parsed_meta = value
                receipt.update(status='completed', resultSHA256=digest(result),
                    **{key: parsed_meta[key] for key in ('candidateCount', 'finishReason', 'responseSHA256')})
                if sparse_proof:
                    receipt['sourceProofSparseWireText'] = parsed_meta.pop('wireFinalText')
                if output_projection is not None:
                    receipt.update(nativeOutputAdapter=parsed_meta.pop('sharedOutputAdapter'),
                        nativeOutputAdapterEvidence=parsed_meta.pop('sharedOutputAdapterEvidence'))
                if validate is not None:
                    result = validate(result, deepcopy(receipt))
                    if not isinstance(result, dict):
                        raise RunnerError('INVALID_RESULT', '原生视频业务验证未返回对象', 502)
                self._require_active()
                if time.monotonic() >= deadline:
                    raise RunnerError('TURN_TIMEOUT', '原生视频业务验证达到阶段预算', 504)
                self.last_call_receipt = deepcopy(receipt)
                duration, finished = round(time.monotonic() - begun, 3), now()
                metric = {'attemptId': attempt, 'transport': self.native_transport, 'startedAt': state['startedAt'],
                    'completedAt': finished, 'durationSeconds': duration, 'inputPreparationSeconds': state['inputPreparationSeconds'],
                    'httpAndParseSeconds': round(time.monotonic()-http_started, 3), 'status': 'completed', 'errorCode': None,
                    'httpRequests': 1, 'inputBytes': len(raw), 'inputVideos': int(video is not None), 'inputImages': input_images, 'usage': usage,
                    self.receipt_key: receipt, 'nativeDiagnostics': parsed_meta}
                if pixel_receipt is not None:
                    metric.update(localFramesExtracted=local_frames,
                        sourcePixelEvidenceBinding=deepcopy(pixel_receipt['binding']))
                self.context.save_session(session, {'status': 'completed', 'result': result, self.receipt_key: receipt,
                    'completedAt': finished, 'durationSeconds': duration, 'quiescent': True, 'usage': usage,
                    'responseDiagnostics': diagnostics.snapshot(),
                    'turnMetrics': [metric], 'cumulativeDurationSeconds': duration, 'cumulativeDurationComplete': True})
                return result
            except BaseException as error:
                code = 'CANCELLED' if isinstance(error, RunCancelled) else getattr(error, 'code', 'INVALID_RESULT')
                quiet = self.cancel()
                receipt['status'] = 'cancelled' if code == 'CANCELLED' else 'failed'
                status = diagnostics.snapshot()
                receipt.update(candidateCount=status.get('nativeCandidateCount', 0),
                    finishReason=status.get('nativeFinishReason'), blockReason=status.get('nativeBlockReason'))
                duration, finished = round(time.monotonic() - begun, 3), now()
                self.last_call_receipt = None
                if clock_contract is not None and 'wireFinalText' in clock_capture:
                    text = clock_capture['wireFinalText']
                    receipt['responseSHA256'] = hashlib.sha256(text.encode('utf-8')).hexdigest()
                    if self._token not in text and 'nativeOutputAdapterEvidence' not in receipt:
                        receipt['nativeOutputRejectedEvidence'] = source_clocks.failure_evidence(text, output_schema, video)
                if quiet and isinstance(error, NativeFinalTextJSONError):
                    receipt.update(**{key: error.final_text_meta[key]
                        for key in ('candidateCount', 'finishReason', 'responseSHA256')})
                    # Only an exact owned source patch may retain the sole final
                    # text privately. The provider envelope, thoughts and
                    # signatures never enter a checkpoint or public ledger.
                    text = error.unparsed_final_text
                    if text is not None and self._token not in text:
                        try:
                            owned, source_video, expected = _owned_contract(prompt)
                            owned_bound = (expected == output_schema and video is not None
                                and source_video == {key: video[key] for key in ('episode', 'sha256', 'durationSeconds')})
                        except (ValueError, v.InvalidOutput, KeyError, TypeError):
                            owned_bound = False
                        if owned_bound:
                            candidate = {'profile': 'native-unparsed-source-final-text-v1',
                                'classification': 'unparsed_native_candidate',
                                'jobId': self.context.request['jobId'], 'runId': self.context.run_id,
                                'executionId': self.context.execution_id, 'clientScope': self.scope,
                                'runtimeIdentity': deepcopy(self.context.runtime_identity),
                                'session': session, 'requestHash': request_hash,
                                'sourceRawSha256': owned['sourceRawSha256'],
                                'issueSetSha256': owned['issueSetSha256'],
                                'video': deepcopy(video), 'nativeVideoReceipt': deepcopy(receipt),
                                'parseDiagnostics': deepcopy(error.parse_diagnostics),
                                'finalText': text, 'result': None,
                                'programValidationPassed': False, 'factualAccuracyVerified': False,
                                'protocolCorrectionsStarted': 0, 'extraModelCalls': 0}
                            key = 'unparsed-native-final-text-' + attempt
                            try:
                                self.context.checkpoint(key, candidate)
                            except RunCancelled:
                                pass  # A stopped task must not write a new candidate.
                            else:
                                receipt.update(unparsedCandidateCheckpointKey=key,
                                    unparsedCandidateSha256=digest(candidate))
                self.context.save_session(session, {'status': receipt['status'], 'errorCode': code,
                    'lastError': '原生视频请求未通过完整协议或业务验证', self.receipt_key: receipt,
                    'completedAt': finished if quiet else None, 'durationSeconds': duration if quiet else None,
                    'observedDurationSeconds': duration, 'quiescent': quiet,
                    'responseDiagnostics': diagnostics.snapshot(),
                    'turnMetrics': [{'attemptId': attempt, 'transport': self.native_transport, 'status': receipt['status'],
                        'errorCode': code, 'startedAt': state['startedAt'], 'completedAt': finished if quiet else None,
                        'durationSeconds': duration if quiet else None, 'httpRequests': 1, 'inputBytes': len(raw),
                        'inputVideos': int(video is not None), 'inputImages': input_images,
                        **({'localFramesExtracted': local_frames,
                            'sourcePixelEvidenceBinding': deepcopy(pixel_receipt['binding'])} if pixel_receipt is not None else {}),
                        self.receipt_key: receipt}],
                    'cumulativeDurationSeconds': duration, 'cumulativeDurationComplete': quiet})
                if not quiet:
                    raise RunnerError('RPC_NOT_QUIESCENT', '原生视频连接未静止，禁止继续模型调用', 503) from None
                if isinstance(error, (RunnerError, RunCancelled)):
                    raise
                raise RunnerError('INVALID_RESULT', '原生视频业务结果无效', 502) from None


class NativeGeminiTextClient(NativeGeminiVideoClient):
    """Owned Gemini JSON call with a single text part and no media or tools."""
    def __init__(self, context, *, stage_deadline, check=None, max_calls=3):
        super().__init__(context, stage_deadline=stage_deadline, check=check, max_calls=max_calls, text_only=True)
        if (context.request.get('kind') not in {'original', 'replacement'}
                or (context.request.get('model') != MODEL and not (
                    native.desktop_gemini_writer_enabled(context.request)
                    or native.desktop_gemini_replacement_enabled(context.request)))
                or context.request.get('effort') != 'provider_default'):
            raise RunnerError('INVALID_NATIVE_PROFILE', 'Gemini文本仅接受显式全Gemini原文流程', 422)
        self.native_profile = TEXT_PROFILE
        self.native_transport = 'gemini-native-text'
        self.receipt_key = 'nativeTextReceipt'
        parsed = urllib.parse.urlsplit(self.url)
        self.url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc,
            '/native_text/' + ('extract' if context.request['kind'] == 'original' else 'replace') + '/v1beta/models/' + self.model + ':generateContent', '', ''))

    def ask(self, prompt, *, output_schema, session='native-text', timeout_seconds=None, validate=None, original_images=None):
        return self._ask_native(prompt, video=None, output_schema=output_schema, session=session,
            timeout_seconds=timeout_seconds, validate=validate, original_images=original_images)
