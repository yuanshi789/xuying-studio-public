"""One owned HTTP request per ask, no CLI history, tools, SDK, or retries.

Only the internal gateway token enters this client. Cancellation closes the
actual request socket even before response headers arrive, then joins its
worker; a live worker is never reported as quiescent.
"""
from __future__ import annotations

import base64
from copy import deepcopy
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import queue
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from codex_rpc import cli_reasoning_effort
from chat_stream_transport import parse_chat_stream
from effective_execution_config import ConfigurationMismatch, observe_gateway_configuration
from safe_transport_metadata import transport_error_metadata
from provider_overload_guard import SHARED_PROVIDER_GUARD
from model_owned_budget import ModelOwnedBudget
from effective_execution_config import PROVIDER_ORIGIN
from run_store import MAX_STAGE_TIMEOUT_SECONDS, RunCancelled, RunnerError, digest, now, safe_diagnostic

PROFILE = 'original-direct-review-transport-v3-explicit-message-phase'
# Candidate-owned resource ceiling: three full requests fit below the actual
# private gateway's 512MiB shared pending budget. That gateway accepts 256MiB
# per request; this is not a model token limit and never permits truncation.
MAX_REQUEST_BYTES = 128 * 1024 * 1024
MAX_RESPONSE_BYTES = 16 * 1024 * 1024


def chat_text_payload(request, prompt, output_schema):
    """Exact shared wire payload for text calls and immutable raw matching."""
    return {'model': request['model'], 'reasoning_effort': cli_reasoning_effort(request['model'], request['effort']),
        'messages': [{'role': 'user', 'content': prompt}], 'n': 1,
        'response_format': {'type': 'json_schema', 'json_schema': {
            'name': 'independent_original_review', 'strict': True, 'schema': output_schema}},
        'stream': True, 'stream_options': {'include_usage': True}, 'store': False}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _OwnedConnection(http.client.HTTPConnection):
    def __init__(self, host, *, owner, **kwargs):
        super().__init__(host, **kwargs)
        self.owner = owner

    def connect(self):
        self.owner._require_active()
        super().connect()
        self.owner._own_socket(self.sock)
        self.owner._require_active()

    def endheaders(self, message_body=None, *, encode_chunked=False):
        self.owner._require_active()
        super().endheaders(message_body, encode_chunked=encode_chunked)
        self.owner._record_body_sent()


class _OwnedHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner

    def http_open(self, req):
        return self.do_open(lambda host, **kw: _OwnedConnection(host, owner=self.owner, **kw), req)


def _completed_response(response):
    if (not isinstance(response, dict) or response.get('status') != 'completed' or response.get('error')
            or response.get('incomplete_details') is not None):
        raise RunnerError('MODEL_ERROR', '直接独审未明确完成，不能采用部分结果', 502)
    output = response.get('output')
    if not isinstance(output, list):
        raise RunnerError('INVALID_RESULT', '直接独审输出列表无效', 502)
    messages, unphased, phased = [], 0, 0
    for item in output:
        if not isinstance(item, dict):
            raise RunnerError('INVALID_RESULT', '直接独审输出条目无效', 502)
        if item.get('type') == 'reasoning':
            continue  # Never persist hidden reasoning or its contents.
        if item.get('type') != 'message' or item.get('role') != 'assistant':
            raise RunnerError('INVALID_RESULT', '直接独审禁止工具调用或非最终消息', 502)
        if item.get('status') not in {None, 'completed'}:
            raise RunnerError('INVALID_RESULT', '直接独审最终消息未完成', 502)
        # Responses explicitly labels intermediate assistant commentary and
        # the final answer. Never guess from JSON-shaped prose or position.
        phase = item.get('phase')
        if phase is None:
            unphased += 1
        elif phase in ('commentary', 'final_answer'):
            phased += 1
        else:
            raise RunnerError('INVALID_RESULT', '直接独审消息阶段无效', 502)
        content = item.get('content')
        if not isinstance(content, list):
            raise RunnerError('INVALID_RESULT', '直接独审消息内容无效', 502)
        texts = []
        for part in content:
            if not isinstance(part, dict) or part.get('type') != 'output_text' or not isinstance(part.get('text'), str):
                raise RunnerError('INVALID_RESULT', '直接独审拒绝非结构化或拒答结果', 502)
            if phase != 'commentary':
                texts.append(part['text'])
        if phase != 'commentary':
            messages.append(''.join(texts))
    # Legacy suppliers may omit phase on their sole message. A mixed or
    # multi-message unphased response is ambiguous and remains a hard error.
    if len(messages) != 1 or (unphased and (unphased != 1 or phased)):
        raise RunnerError('INVALID_RESULT', '直接独审必须返回唯一完整结构化消息', 502)
    try:
        result = json.loads(messages[0])
    except (ValueError, TypeError):
        raise RunnerError('INVALID_RESULT', '直接独审最终结果不是完整JSON', 502) from None
    if not isinstance(result, dict):
        raise RunnerError('INVALID_RESULT', '直接独审最终结果必须是对象', 502)
    usage = response.get('usage')
    # Count-only operational metadata, never opaque provider response fields.
    usage = {key: usage[key] for key in ('input_tokens', 'output_tokens', 'total_tokens')
             if type(usage.get(key)) is int and usage[key] >= 0} if isinstance(usage, dict) else {}
    return result, usage


_EVENT_TYPES = frozenset({
    'chat.completion.chunk',
    'error', 'response.created', 'response.in_progress', 'response.completed',
    'response.failed', 'response.incomplete', 'response.output_item.added',
    'response.output_item.done', 'response.content_part.added',
    'response.content_part.done', 'response.output_text.delta',
    'response.output_text.done', 'response.reasoning_summary_part.added',
    'response.reasoning_summary_part.done', 'response.reasoning_summary_text.delta',
    'response.reasoning_summary_text.done', 'response.reasoning_text.delta',
    'response.reasoning_text.done',
})
_TRANSPORT_ERRORS = frozenset({
    'IncompleteRead', 'RemoteDisconnected', 'ConnectionResetError',
    'ConnectionAbortedError', 'ConnectionRefusedError', 'BrokenPipeError',
    'TimeoutError', 'OSError', 'gaierror', 'RunCancelled', 'RunnerError', 'URLError', 'HTTPError',
})
_RETRYABLE_SOCKET_ERRORS = _TRANSPORT_ERRORS - {'RunCancelled', 'RunnerError', 'URLError', 'HTTPError'}


class _ResponseDiagnostics:
    """Only fixed labels and counts cross this boundary, never provider data."""
    def __init__(self, *, started=None, clock=None):
        self._lock = threading.Lock()
        self._timing_started = started
        self._clock = clock or time.monotonic
        self._last_data_seconds = None
        self._data = {'profile': 'direct-response-metadata-v1', 'contentType': None,
            'bytesRead': 0, 'linesRead': 0, 'dataLinesRead': 0, 'eventsParsed': 0,
            'eventTypes': {}, 'doneMarkers': 0, 'completedEvents': 0,
            'completedResponseParsed': False, 'terminalBoundary': None,
            'streamEOFObserved': False, 'failureClassification': None,
            'transportExceptionType': None, 'transportCauseType': None, 'httpStatus': None,
            'responseOutputItemTypes': {}, 'responseMessagePhases': {},
            'responseMessageStatuses': {}, 'responseMessageContentTypes': {}}
        if started is not None:
            self._data.update(responseHeadersSeconds=None, firstResponseByteSeconds=None,
                firstDataSeconds=None, firstVisibleContentSeconds=None,
                naturalFinishSeconds=None, maxDataGapSeconds=0.0)

    def timing(self, milestone):
        """Count-only elapsed times; data gaps span consecutive SSE data lines.

        Only explicitly timed clients add these fields, so historical Responses
        and native Gemini receipt contracts retain their original metadata.
        Empty and reasoning-only data lines prove transport activity but never
        set the first visible content timestamp.
        """
        fields = {'headers': 'responseHeadersSeconds', 'bytes': 'firstResponseByteSeconds',
            'visible_content': 'firstVisibleContentSeconds', 'natural_finish': 'naturalFinishSeconds'}
        if milestone != 'data' and milestone not in fields:
            raise ValueError('invalid response timing milestone')
        if self._timing_started is None:
            return
        elapsed = round(max(0.0, self._clock() - self._timing_started), 6)
        with self._lock:
            if milestone == 'data':
                if self._data['firstDataSeconds'] is None:
                    self._data['firstDataSeconds'] = elapsed
                if self._last_data_seconds is not None:
                    self._data['maxDataGapSeconds'] = round(max(
                        self._data['maxDataGapSeconds'], elapsed - self._last_data_seconds), 6)
                self._last_data_seconds = elapsed
            elif self._data[fields[milestone]] is None:
                self._data[fields[milestone]] = elapsed

    def update(self, **values):
        with self._lock:
            self._data.update(values)

    def add(self, key, amount=1):
        with self._lock:
            self._data[key] += amount

    def event(self, kind):
        label = kind if isinstance(kind, str) and kind in _EVENT_TYPES else 'other'
        with self._lock:
            self._data['eventsParsed'] += 1
            counts = self._data['eventTypes']
            counts[label] = counts.get(label, 0) + 1

    def response_shape(self, response):
        """Count fixed protocol labels, never text, arbitrary phases or IDs."""
        output = response.get('output') if isinstance(response, dict) else None
        if not isinstance(output, list):
            return
        counts = {'responseOutputItemTypes': {}, 'responseMessagePhases': {},
                  'responseMessageStatuses': {}, 'responseMessageContentTypes': {}}

        def count(key, value, allowed, missing='other'):
            label = missing if value is None else value if isinstance(value, str) and value in allowed else 'other'
            bucket = counts[key]
            bucket[label] = bucket.get(label, 0) + 1

        for item in output:
            if not isinstance(item, dict):
                count('responseOutputItemTypes', None, ())
                continue
            count('responseOutputItemTypes', item.get('type'), ('message', 'reasoning', 'function_call'))
            if item.get('type') != 'message':
                continue
            count('responseMessagePhases', item.get('phase'), ('commentary', 'final_answer'), 'unphased')
            count('responseMessageStatuses', item.get('status'), ('completed', 'in_progress', 'incomplete'), 'unspecified')
            content = item.get('content')
            if isinstance(content, list):
                for part in content:
                    count('responseMessageContentTypes', part.get('type') if isinstance(part, dict) else None,
                          ('output_text', 'refusal'))
        with self._lock:
            for key, bucket in counts.items():
                saved = self._data[key]
                for label, amount in bucket.items():
                    saved[label] = saved.get(label, 0) + amount

    def failure(self, classification, error=None):
        with self._lock:
            if self._data['failureClassification'] is None:
                self._data['failureClassification'] = classification
                if error is not None:
                    self._data.update(transport_error_metadata(error))
                    name = type(error).__name__
                    self._data['transportExceptionType'] = name if name in _TRANSPORT_ERRORS else 'other'
                    if isinstance(error, urllib.error.HTTPError):
                        self._data['httpStatus'] = error.code if type(error.code) is int else None
                    elif isinstance(error, urllib.error.URLError):
                        cause = type(error.reason).__name__
                        self._data['transportCauseType'] = cause if cause in _TRANSPORT_ERRORS else 'other'

    def snapshot(self):
        with self._lock:
            return deepcopy(self._data)


def transport_failure(error, session):
    """Classify one owned, already stopped failure; never starts a retry.

    The workflow owns its total HTTP budget and original stage deadline. A
    caller must use a fresh client/session and the entire unchanged source
    payload for any allowed retry. Completed model replies and caller schema,
    fact, source, cancellation or quiescence errors never qualify.
    """
    saved = session if isinstance(session, dict) else {}
    diag = saved.get('responseDiagnostics')
    diag = diag if isinstance(diag, dict) else {}
    outcome = {'retryableTransport': False, 'reason': 'not_owned_transport_failure',
        'completedResponseParsed': diag.get('completedResponseParsed') is True,
        'quiescent': saved.get('quiescent') is True}
    if (not isinstance(error, RunnerError) or error.code not in {'MODEL_ERROR', 'INVALID_RESULT'}
            or saved.get('status') != 'failed' or saved.get('errorCode') != error.code
            or type(saved.get('httpRequests')) is not int or saved['httpRequests'] != 1 or saved.get('result') is not None
            or diag.get('profile') != 'direct-response-metadata-v1'):
        return outcome
    if not outcome['quiescent']:
        outcome['reason'] = 'request_not_quiescent'
        return outcome
    if (outcome['completedResponseParsed'] or type(diag.get('completedEvents')) is not int
            or diag['completedEvents'] != 0):
        outcome['reason'] = 'completed_event_or_reply_not_transport_retry'
        return outcome
    classification = diag.get('failureClassification')
    if not isinstance(classification, str):
        outcome['reason'] = 'non_transport_or_unclassified_failure'
        return outcome
    allowed = classification in {'truncated_transport', 'missing_completed_event',
                                 'malformed_sse_json', 'malformed_json'}
    if classification in {'transport_read_error', 'http_transport_error'}:
        name = diag.get('transportExceptionType')
        allowed = (name in _RETRYABLE_SOCKET_ERRORS
            or name == 'URLError' and diag.get('transportCauseType') in _RETRYABLE_SOCKET_ERRORS
            or name == 'HTTPError' and diag.get('httpStatus') in {408, 429, 500, 502, 503, 504})
    outcome['retryableTransport'] = allowed
    outcome['reason'] = classification if allowed else 'non_transport_or_unclassified_failure'
    return outcome


def overloaded_transport_failure(error, session):
    """Only a closed Chat/SSE overload with explicitly zero content qualifies.

    This does not alter the shared transport classifier or schedule a retry.
    The caller owns one bounded retry, the identical payload and stage deadline.
    Missing historical counters, partial deltas, timeout, cancellation, finished
    output, refusal and ambiguous provider failures never qualify.
    """
    saved = session if isinstance(session, dict) else {}
    diag = saved.get('responseDiagnostics')
    diag = diag if isinstance(diag, dict) else {}
    outcome = {'retryableTransport': False, 'reason': 'not_proven_empty_overload',
        'completedResponseParsed': diag.get('completedResponseParsed') is True,
        'quiescent': saved.get('quiescent') is True, 'maxStageRetries': 1}
    if (not isinstance(error, RunnerError) or error.code != 'MODEL_ERROR'
            or saved.get('status') != 'failed' or saved.get('errorCode') != 'MODEL_ERROR'
            or saved.get('transport') != 'chat-completions-direct'
            or type(saved.get('httpRequests')) is not int or saved['httpRequests'] != 1
            or saved.get('httpRequestBodySent') is not True or saved.get('result') is not None
            or saved.get('quiescent') is not True or saved.get('cumulativeDurationComplete') is not True
            or type(saved.get('durationSeconds')) not in (int, float)
            or not math.isfinite(saved['durationSeconds']) or saved['durationSeconds'] < 0
            or not isinstance(saved.get('requestHash'), str) or len(saved['requestHash']) != 64
            or any(char not in '0123456789abcdef' for char in saved['requestHash'])
            or diag.get('profile') != 'direct-response-metadata-v1'
            or diag.get('contentType') != 'sse' or type(diag.get('httpStatus')) is not int or diag['httpStatus'] != 200
            or diag.get('failureClassification') != 'upstream_error'
            or diag.get('providerErrorCategory') != 'overloaded'
            or diag.get('completedResponseParsed') is not False
            or type(diag.get('completedEvents')) is not int or diag['completedEvents'] != 0
            or diag.get('chatFinishReason') is not None
            or type(diag.get('chatContentDeltaCount')) is not int or diag['chatContentDeltaCount'] != 0
            or type(diag.get('chatContentBytes')) is not int or diag['chatContentBytes'] != 0):
        return outcome
    outcome.update(retryableTransport=True, reason='proven_empty_overloaded_sse',
        sameRequestHash=saved['requestHash'])
    return outcome


def _read_response(upstream, diagnostics, *, line=False):
    try:
        raw = (upstream.readline if line else upstream.read)(MAX_RESPONSE_BYTES + 1)
    except http.client.IncompleteRead as error:
        # Count the partial bytes, but neither parse nor persist their content.
        partial = error.partial
        if isinstance(partial, bytes):
            diagnostics.add('bytesRead', len(partial))
        diagnostics.failure('truncated_transport', error)
        raise RunnerError('MODEL_ERROR', '直接独审响应流截断，未收到完整结果', 502) from None
    except BaseException as error:
        diagnostics.failure('transport_read_error', error)
        raise
    diagnostics.add('bytesRead', len(raw))
    if raw:
        diagnostics.timing('bytes')
    if line and raw:
        diagnostics.add('linesRead')
    return raw


def _parse_response(upstream, *, diagnostics=None, check=None, capture_hash=False):
    diagnostics = diagnostics or _ResponseDiagnostics()
    check = check or (lambda: None)
    check()
    content_type = upstream.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
    if content_type == 'application/json':
        diagnostics.update(contentType='json')
        raw = _read_response(upstream, diagnostics)
        check()
        if len(raw) > MAX_RESPONSE_BYTES:
            diagnostics.failure('response_budget_exceeded')
            raise RunnerError('INVALID_RESULT', '直接独审响应超过完整解析预算', 502)
        try:
            response = json.loads(raw)
        except (ValueError, UnicodeError):
            diagnostics.failure('malformed_json')
            raise RunnerError('INVALID_RESULT', '直接独审网关响应不是JSON', 502) from None
        diagnostics.response_shape(response)
        try:
            completed = _completed_response(response)
        except RunnerError:
            diagnostics.failure('invalid_completed_response')
            raise
        diagnostics.update(completedEvents=1, completedResponseParsed=True, terminalBoundary='json_body')
        if capture_hash:
            diagnostics.update(responseSHA256=hashlib.sha256(raw).hexdigest(), responseSHA256Scope='json-body')
        return completed
    if content_type != 'text/event-stream':
        diagnostics.update(contentType='unsupported')
        diagnostics.failure('unsupported_content_type')
        raise RunnerError('INVALID_RESULT', '直接独审响应类型无效', 502)
    diagnostics.update(contentType='sse')
    total, data, completed = 0, [], None
    response_digest = hashlib.sha256() if capture_hash else None

    def event(lines, boundary):
        nonlocal completed
        if not lines:
            return
        check()
        raw = b'\n'.join(lines)
        if raw == b'[DONE]':
            diagnostics.add('doneMarkers')
            return  # [DONE] alone is never a completed response.
        try:
            value = json.loads(raw)
        except (ValueError, UnicodeError):
            diagnostics.failure('malformed_sse_json')
            raise RunnerError('INVALID_RESULT', '直接独审SSE条目不是JSON', 502) from None
        if not isinstance(value, dict):
            diagnostics.failure('invalid_sse_event')
            raise RunnerError('INVALID_RESULT', '直接独审SSE条目无效', 502)
        kind = value.get('type')
        diagnostics.event(kind)
        if not isinstance(kind, str):
            diagnostics.failure('invalid_sse_event')
            raise RunnerError('INVALID_RESULT', '直接独审SSE事件类型无效', 502)
        if kind in {'error', 'response.failed', 'response.incomplete'}:
            diagnostics.failure({'error': 'upstream_error', 'response.failed': 'upstream_failed',
                                 'response.incomplete': 'upstream_incomplete'}[kind])
            raise RunnerError('MODEL_ERROR', '直接独审上游失败或结果未完成', 502)
        if kind == 'response.completed':
            diagnostics.add('completedEvents')
            diagnostics.response_shape(value.get('response'))
            if completed is not None:
                diagnostics.failure('duplicate_completed_event')
                raise RunnerError('INVALID_RESULT', '直接独审返回重复完成事件', 502)
            try:
                completed = _completed_response(value.get('response'))
            except RunnerError:
                diagnostics.failure('invalid_completed_response')
                raise
            diagnostics.update(completedResponseParsed=True, terminalBoundary=boundary)

    while True:
        check()
        line = _read_response(upstream, diagnostics, line=True)
        if not line:
            diagnostics.update(streamEOFObserved=True)
            break
        total += len(line)
        if response_digest is not None:
            response_digest.update(line)
        if total > MAX_RESPONSE_BYTES:
            diagnostics.failure('response_budget_exceeded')
            raise RunnerError('INVALID_RESULT', '直接独审SSE响应超过完整解析预算', 502)
        line = line.rstrip(b'\r\n')
        if not line:
            event(data, 'sse_delimiter'); data = []
            if completed is not None:
                # A fully validated terminal event is sufficient. Do not wait
                # for [DONE], socket EOF or a possibly broken stream tail.
                # No delta, partial JSON or incomplete/refused result qualifies.
                check()
                if response_digest is not None:
                    diagnostics.update(responseSHA256=response_digest.hexdigest(),
                        responseSHA256Scope='sse-through-completed-event')
                return completed
        elif line.startswith(b'data:'):
            diagnostics.add('dataLinesRead')
            data.append(line[5:].lstrip(b' '))
    event(data, 'eof')
    if completed is None:
        diagnostics.failure('missing_completed_event')
        raise RunnerError('INVALID_RESULT', '直接独审缺完成事件，禁止采用流中间结果', 502)
    if response_digest is not None:
        diagnostics.update(responseSHA256=response_digest.hexdigest(),
            responseSHA256Scope='sse-through-completed-event')
    return completed


class DirectReviewClient:
    def __init__(self, context, *, stage_deadline, check=None, profile=PROFILE, protocol='responses', native_provider_default=False):
        self.context, self.request = context, context.request
        self.scope = getattr(context, 'client_scope', 'direct-review')
        if native_provider_default:
            from native_video_evidence import (desktop_gemini_writer_enabled,
                desktop_gemini_replacement_enabled)
            gemini_writer = (desktop_gemini_writer_enabled(self.request)
                or desktop_gemini_replacement_enabled(self.request))
            if (profile not in {'native-gemini-original-video-v1', 'native-gemini-text-json-v1'}
                    or (self.request.get('model') != 'gemini-3.1-pro-low' and not gemini_writer)
                    or self.request.get('effort') != 'provider_default'
                    or self.request.get('kind') not in {'original', 'replacement'}):
                raise RunnerError('INVALID_DIRECT_STAGE', '原生Gemini构造参数不符合固定模型与强度', 422)
            self.cli_effort = None  # Native API uses provider-default, never a GPT CLI effort.
        else:
            replacement = self.request.get('replacementNativeCanonicalHybrid') is True
            if replacement:
                from replacement_native_route import enabled as replacement_enabled
                if replacement_enabled(self.request) is not True:
                    raise RunnerError('INVALID_DIRECT_STAGE', '替换HTTP角色未显式启用', 422)
            elif self.request.get('kind') != 'original':
                raise RunnerError('INVALID_DIRECT_STAGE', '直接视频独审仅适用于原文', 422)
            self.cli_effort = cli_reasoning_effort(self.request['model'], self.request['effort'])
        self.profile = profile
        if protocol not in ('responses', 'chat-completions'):
            raise RunnerError('INVALID_DIRECT_STAGE', '直接文本协议必须显式且受支持', 422)
        self.protocol = protocol
        self.transport = 'responses-direct' if protocol == 'responses' else 'chat-completions-direct'
        self.stage_deadline = stage_deadline
        self.owned_model_budget = None
        self.check = check or context.require_active
        self.last_frame_usage = 0
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self._ask_lock = threading.Lock()
        self._sockets = set()
        self._worker = None
        self.image_bindings = {}
        self.image_detail = 'original'  # All legacy callers retain their original detail.
        self._record_body_sent = lambda: None
        parsed = urllib.parse.urlsplit(os.environ.get('CODEX_GATEWAY_URL', ''))
        if (parsed.scheme != 'http' or not parsed.hostname or parsed.username or parsed.password
                or parsed.query or parsed.fragment or parsed.path not in {'', '/'}):
            raise RunnerError('MISSING_GATEWAY', '直接独审须使用已配置的内部HTTP网关', 503)
        endpoint = '/extract/v1/responses' if protocol == 'responses' else '/extract/v1/chat/completions'
        if self.request.get('replacementNativeCanonicalHybrid') is True and not native_provider_default:
            if protocol != 'chat-completions':
                raise RunnerError('INVALID_DIRECT_STAGE', '新替换只允许Chat完整文本', 422)
            endpoint = '/replace/v1/chat/completions'
        self.url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, endpoint, '', ''))
        token_file = os.environ.get('GATEWAY_AUTH_TOKEN_FILE')
        if not token_file:
            raise RunnerError('MISSING_GATEWAY', '直接独审缺内部网关授权文件', 503)
        self._token = Path(token_file).read_text().strip()
        if not self._token or '\n' in self._token or '\r' in self._token:
            raise RunnerError('INVALID_GATEWAY', '直接独审网关授权配置无效', 503)

    def _require_active(self):
        if self._stop.is_set():
            raise RunCancelled()
        self.check()
        if time.monotonic() >= self.stage_deadline:
            raise RunnerError('TURN_TIMEOUT', '直接独审总阶段达到时间预算', 504)

    def _own_socket(self, sock):
        with self._lock:
            self._sockets.add(sock)
            stopped = self._stop.is_set()
        if stopped:
            self._close_sockets()
            raise RunCancelled()

    def _close_sockets(self):
        with self._lock:
            sockets = tuple(self._sockets)
            self._sockets.clear()
        for sock in sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

    def is_quiescent(self):
        worker = self._worker
        return worker is None or not worker.is_alive()

    def cancel(self):
        self._stop.set()
        self._close_sockets()
        worker = self._worker
        if worker and worker is not threading.current_thread():
            worker.join(timeout=5)
        return self.is_quiescent()

    def close(self):
        return self.cancel()

    def get_tool_activity(self, session='default'):
        return self.context.session(session).get('toolActivity', [])

    def ask(self, prompt, images=None, output_schema=None, session='default', timeout_seconds=None, frame_limit=0, *, stream=True, before_model_call=None):
        """Admit before any reservation, retaining the original stage deadline.

        Native has only the internal gateway credential. The fixed provider,
        extraction route and that credential conservatively bind this lane to
        the frozen upstream extraction key; actual cross-upstream-key identity
        requires a trusted gateway lane interface and is not claimed here.
        """
        if before_model_call is not None and not callable(before_model_call):
            raise RunnerError('INVALID_DIRECT_STAGE', '模型预算回调必须可调用', 422)
        guarded = (self.protocol == 'chat-completions'
            and self.request.get('originalNativeOnePass') is True)
        if not guarded:
            return self._ask_without_provider_admission(prompt, images, output_schema, session,
                timeout_seconds, frame_limit, stream=stream, before_model_call=before_model_call)
        timeout_seconds = MAX_STAGE_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
        if (type(timeout_seconds) not in (int, float)
                or not math.isfinite(timeout_seconds) or timeout_seconds <= 0):
            raise RunnerError('INVALID_TIMEOUT', '直接独审时间预算无效', 422)
        self._require_active()
        deadline = min(self.stage_deadline, time.monotonic() + timeout_seconds,
                       time.monotonic() + MAX_STAGE_TIMEOUT_SECONDS)
        # Both identities stay only in process memory. Receipts expose a random
        # lane ID, never a credential or its stable hash.
        provider = (PROVIDER_ORIGIN, self.url)
        credential = self._token
        previous_session = self.context.session(session)
        previous_attempt = previous_session.get('attemptId')
        provider_admitted = False
        begun = time.monotonic()
        try:
            with SHARED_PROVIDER_GUARD.acquire(provider, credential, self.context.run_id,
                    deadline, self._require_active) as lease:
                provider_admitted = True
                # Only the one-pass caller supplies this explicit shared budget.
                # Queue waiting stays bounded by the original deadline; the first
                # acquired provider slot starts one HTTP + retry budget, capped
                # by the unchanged global run deadline. Subsequent admission
                # returns the same deadline and cannot grant another 900 seconds.
                budget = self.owned_model_budget
                if budget is not None:
                    if not isinstance(budget, ModelOwnedBudget):
                        raise RunnerError('INVALID_TIMEOUT', '模型独占预算类型无效', 422)
                    deadline = budget.admit()
                    self.stage_deadline = deadline
                    lease.receipt.update(budget.receipt())
                try:
                    result = self._ask_without_provider_admission(prompt, images, output_schema,
                        session, max(.001, deadline - time.monotonic()), frame_limit,
                        stream=stream, before_model_call=before_model_call,
                        provider_admission=lease.receipt)
                except BaseException as error:
                    failure = overloaded_transport_failure(error, self.context.session(session))
                    if failure['retryableTransport'] is True:
                        lease.overloaded()
                    else:
                        lease.failed()
                    self.context.save_session(session, {
                        'providerAdmission': deepcopy(lease.receipt)})
                    raise
                saved = self.context.session(session)
                if (saved.get('attemptId') != previous_attempt and saved.get('httpRequests') == 1
                        and saved.get('quiescent') is True):
                    lease.succeeded()
                else:
                    lease.retained()
                self.context.save_session(session, {
                    'providerAdmission': deepcopy(lease.receipt)})
                return result
        except (TimeoutError, RunnerError) as error:
            if isinstance(error, RunnerError) and error.code != 'TURN_TIMEOUT':
                raise
            # acquire() checks liveness before its own deadline, so the
            # client's stage check can report TURN_TIMEOUT first. Only an
            # unadmitted, pristine session proves no HTTP was started here.
            # Preserve any old/unknown request or an acquired request's state.
            saved = self.context.session(session)
            if (provider_admitted or previous_session or saved
                    or time.monotonic() < deadline):
                if isinstance(error, RunnerError):
                    raise
                raise RunnerError('TURN_TIMEOUT', '模型阶段达到原时间预算，保留真实请求状态', 504) from None
            receipt = {
                **SHARED_PROVIDER_GUARD.snapshot(provider, credential),
                'admission': 'original_deadline_without_http',
                'providerQueueSeconds': round(time.monotonic() - begun, 6),
                'modelCallReserved': False}
            code = 'TURN_TIMEOUT'
            message = '等待模型通道达到原阶段预算，未新增请求'
            self.context.save_session(session, {'profile': self.profile,
                'transport': self.transport, 'executionId': self.context.execution_id,
                'status': 'failed', 'errorCode': code, 'lastError': message,
                'httpRequests': 0, 'result': None, 'quiescent': True,
                'durationSeconds': 0.0, 'cumulativeDurationSeconds': 0.0,
                'cumulativeDurationComplete': True, 'providerAdmission': receipt,
                'requestedEffort': self.request['effort'], 'cliEffort': self.cli_effort})
            raise RunnerError(code, message, 504) from None

    def _ask_without_provider_admission(self, prompt, images=None, output_schema=None, session='default', timeout_seconds=None, frame_limit=0, *, stream=True, before_model_call=None, provider_admission=None):
        with self._ask_lock:
            self._require_active()
            if type(stream) is not bool:
                raise RunnerError('INVALID_DIRECT_STAGE', '直接文本响应模式须显式为布尔值', 422)
            if self.protocol == 'chat-completions' and (stream is not True or images):
                raise RunnerError('INVALID_DIRECT_STAGE', 'Chat协议仅允许显式流式完整文本', 422)
            if frame_limit != 0:
                raise RunnerError('INVALID_DIRECT_STAGE', '直接独审不执行模型媒体工具', 422)
            timeout_seconds = MAX_STAGE_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
            if (type(timeout_seconds) not in {int, float} or not math.isfinite(timeout_seconds) or timeout_seconds <= 0):
                raise RunnerError('INVALID_TIMEOUT', '直接独审时间预算无效', 422)
            deadline = min(self.stage_deadline, time.monotonic() + timeout_seconds,
                           time.monotonic() + MAX_STAGE_TIMEOUT_SECONDS)
            image_detail = self.image_detail
            if type(image_detail) is not str or image_detail not in {'high', 'original'}:
                raise RunnerError('INVALID_IMAGE_DETAIL', '直接独审图像档位须为high或original，禁止静默降档', 422)
            content = [{'type': 'input_text', 'text': prompt}]
            attached = []
            root = self.context.run_dir.resolve()
            estimated = len(prompt.encode('utf-8'))
            for image in images or []:
                self._require_active()
                path = Path(image)
                resolved = path.resolve(strict=True)
                if path.is_symlink() or not resolved.is_relative_to(root) or not resolved.is_file():
                    raise RunnerError('INVALID_IMAGE', '直接独审附图必须属于当前执行原图目录', 422)
                # Caller binds IDs, video, time, dimensions and full SHA. No
                # recompression: exactly these bytes become the data URL.
                raw = resolved.read_bytes()
                if not raw.startswith(b'\x89PNG\r\n\x1a\n'):
                    raise RunnerError('INVALID_IMAGE', '直接独审仅附已验证原PNG', 422)
                estimated += 4 * ((len(raw) + 2) // 3)
                if estimated > MAX_REQUEST_BYTES:
                    raise RunnerError('INPUT_BUDGET_EXCEEDED', '所需原图超请求预算，禁止截断或缩图', 422)
                sha = hashlib.sha256(raw).hexdigest()
                binding = self.image_bindings.get(str(resolved))
                if not isinstance(binding, dict) or binding.get('sha256') != sha:
                    raise RunnerError('INVALID_IMAGE', '直接独审原图与本轮已验证完整SHA不一致', 422)
                attached.append({'path': str(resolved), 'sha256': sha, 'sizeBytes': len(raw), 'detail': image_detail,
                    **{key: binding[key] for key in ('id', 'episode', 'timeSeconds', 'videoSha256') if key in binding}})
                content.append({'type': 'input_image', 'image_url': 'data:image/png;base64,' + base64.b64encode(raw).decode('ascii'),
                                'detail': image_detail})
            payload = {'model': self.request['model'], 'reasoning': {'effort': self.cli_effort},
                'input': [{'role': 'user', 'content': content}], 'tools': [], 'tool_choice': 'none',
                'text': {'format': {'type': 'json_schema', 'name': 'independent_original_review',
                                    'strict': True, 'schema': output_schema}},
                'stream': stream, 'store': False, 'truncation': 'disabled'}
            if self.protocol == 'chat-completions':
                payload = chat_text_payload(self.request, prompt, output_schema)
            raw = json.dumps(payload, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')
            if len(raw) > MAX_REQUEST_BYTES:
                raise RunnerError('INPUT_BUDGET_EXCEEDED', '完整独审请求超预算，禁止截断', 422)
            self._require_active()
            if time.monotonic() >= deadline:
                raise RunnerError('TURN_TIMEOUT', '独审输入准备达到时间预算，禁止新增POST', 504)
            request_hash = digest({'profile': self.profile, 'executionId': self.context.execution_id,
                'payloadSha256': hashlib.sha256(raw).hexdigest()})
            saved = self.context.session(session)
            if saved.get('requestHash') == request_hash and saved.get('executionId') == self.context.execution_id:
                if saved.get('status') == 'completed':
                    return deepcopy(saved['result'])
                if saved.get('status') in {'starting', 'running', 'failed', 'cancelled'}:
                    raise RunnerError('DIRECT_REPLAY_BLOCKED', '直接独审已请求过，禁止在未知完成状态下重复付费', 409)
            started, attempt = time.monotonic(), uuid.uuid4().hex
            diagnostics = _ResponseDiagnostics(started=started if self.protocol == 'chat-completions' else None)
            state = {'profile': self.profile, 'transport': self.transport, 'executionId': self.context.execution_id,
                'clientScope': self.scope, 'requestHash': request_hash, 'status': 'starting',
                'attemptId': attempt, 'threadId': None, 'turnId': None, 'startedAt': now(),
                'completedAt': None, 'durationSeconds': None, 'errorCode': None, 'lastError': None,
                'requestedEffort': self.request['effort'], 'cliEffort': self.cli_effort,
                'requestedStream': stream,
                'inputBytes': len(raw), 'inputImages': len(attached), 'tools': 0,
                'httpRequests': 0, 'result': None, 'attachedImages': attached,
                'responseDiagnostics': diagnostics.snapshot()}
            if self.profile == 'native-gpt-local-media-v1':
                state['requestBodySHA256'] = hashlib.sha256(raw).hexdigest()
            if self.protocol == 'chat-completions':
                # The exact sent envelope, not guessed provider defaults.
                # Only fixed labels, counts and hashes; never prompt/schema text.
                schema_raw = json.dumps(output_schema, ensure_ascii=False,
                    separators=(',', ':'), allow_nan=False).encode('utf-8')
                prompt_raw = prompt.encode('utf-8')
                state['requestDiagnostics'] = {'profile': 'chat-request-fixed-counts-v1',
                    'model': 'gpt-6.1-sol' if payload['model'] == 'gpt-6.1-sol' else 'other',
                    'reasoningEffort': payload['reasoning_effort'] if payload['reasoning_effort'] in
                        {'none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra'} else 'other',
                    'promptUTF8Bytes': len(prompt_raw), 'schemaSerializedUTF8Bytes': len(schema_raw),
                    'promptSHA256': hashlib.sha256(prompt_raw).hexdigest(),
                    'schemaSHA256': hashlib.sha256(schema_raw).hexdigest(),
                    'requestBodySHA256': hashlib.sha256(raw).hexdigest(),
                    'explicitTokenLimits': {key: key in payload for key in
                        ('max_tokens', 'max_completion_tokens', 'max_output_tokens')},
                    'reasoningObjectExplicit': 'reasoning' in payload,
                    'serviceTierExplicit': 'service_tier' in payload}
            if provider_admission is not None:
                state['providerAdmission'] = deepcopy(provider_admission)
            self.context.save_session(session, state)
            self._require_active()
            if time.monotonic() >= deadline:
                raise RunnerError('TURN_TIMEOUT', '独审阶段已到期，禁止新增POST', 504)
            if before_model_call is not None:
                before_model_call()
                self._require_active()
                if time.monotonic() >= deadline:
                    raise RunnerError('TURN_TIMEOUT', '模型预算准入后已到原阶段期限，禁止新增POST', 504)
            self.context.reserve_model_call()
            # There is exactly one POST, with no retry, redirect or previous
            # response ID; all future calls need a separate workflow budget.
            self.context.save_session(session, {'status': 'running', 'httpRequests': 1})
            result_queue = queue.Queue(maxsize=1)

            def body_sent():
                self.context.save_session(session, {'httpRequestBodySent': True})
                for image in attached:
                    self.context.tool_activity(session, {'type': 'directInputImage', **image,
                        'transport': self.transport, 'status': 'request_body_sent', 'attemptId': attempt, 'at': now()})
            self._record_body_sent = body_sent

            def worker():
                try:
                    self._require_active()
                    if time.monotonic() >= deadline:
                        raise RunnerError('TURN_TIMEOUT', '独审POST前达到时间预算', 504)
                    request = urllib.request.Request(self.url, raw, headers={
                        'Authorization': 'Bearer ' + self._token, 'Content-Type': 'application/json',
                        'Accept': 'text/event-stream, application/json'}, method='POST')
                    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                        _OwnedHTTPHandler(self), _NoRedirect())
                    with opener.open(request, timeout=max(.05, deadline - time.monotonic())) as upstream:
                        diagnostics.timing('headers')
                        diagnostics.update(httpStatus=upstream.status)
                        if self.protocol == 'chat-completions':
                            try:
                                observed = observe_gateway_configuration(upstream.headers, self.request, video=False)
                            except ConfigurationMismatch:
                                diagnostics.failure('configuration_mismatch')
                                raise RunnerError('CONFIGURATION_MISMATCH', '模型网关实际角色与任务冻结配置不一致', 409) from None
                            if observed is not None:
                                diagnostics.update(gatewayConfiguration=observed)
                            self.context.save_session(session, {'responseDiagnostics': diagnostics.snapshot()})
                        if self.protocol == 'chat-completions':
                            parsed = parse_chat_stream(upstream, diagnostics=diagnostics,
                                check=self._require_active, read_response=_read_response,
                                max_response_bytes=MAX_RESPONSE_BYTES)
                        else:
                            parsed = _parse_response(upstream, diagnostics=diagnostics, check=self._require_active,
                                capture_hash=self.profile == 'native-gpt-local-media-v1')
                        result_queue.put((True, parsed))
                except BaseException as error:
                    diagnostics.failure('http_transport_error', error)
                    result_queue.put((False, error))
                finally:
                    self._close_sockets()

            self._worker = threading.Thread(target=worker, daemon=True, name='direct-review-' + attempt[:12])
            self._worker.start()
            try:
                while True:
                    self._require_active()
                    if time.monotonic() >= deadline:
                        raise RunnerError('TURN_TIMEOUT', '直接独审总阶段达到时间预算', 504)
                    try:
                        ok, value = result_queue.get(timeout=.05)
                        break
                    except queue.Empty:
                        continue
                self._require_active()
                if not ok:
                    if isinstance(value, (RunnerError, RunCancelled)):
                        raise value
                    # No raw response/request, URL credentials or body echoed.
                    raise RunnerError('MODEL_ERROR', '直接独审HTTP未完成：' + safe_diagnostic(type(value).__name__), 502)
                result, usage = value
                duration = round(time.monotonic() - started, 3)
                finished = now()
                diagnostics.update(requestOutcome='completed')
                parsed_metadata = diagnostics.snapshot()
                metrics = [{'attemptId': attempt, 'threadId': None, 'turnId': None,
                    'transport': self.transport, 'startedAt': state['startedAt'], 'completedAt': finished,
                    'durationSeconds': duration, 'status': 'completed', 'errorCode': None,
                    'inputBytes': len(raw), 'httpRequests': 1, 'inputImages': len(attached), 'usage': usage,
                    'responseDiagnostics': parsed_metadata}]
                self.context.save_session(session, {'status': 'completed', 'result': result,
                    'completedAt': finished, 'durationSeconds': duration, 'turnMetrics': metrics,
                    'cumulativeDurationSeconds': duration, 'cumulativeDurationComplete': True, 'usage': usage,
                    'responseDiagnostics': parsed_metadata})
                return result
            except BaseException as error:
                code = 'CANCELLED' if isinstance(error, RunCancelled) else getattr(error, 'code', 'MODEL_ERROR')
                quiet = self.cancel()
                diagnostics.failure('request_cancelled' if code == 'CANCELLED' else 'request_failed', error)
                diagnostics.update(requestOutcome='cancelled' if code == 'CANCELLED' else 'failed')
                parsed_metadata = diagnostics.snapshot()
                duration, finished = round(time.monotonic() - started, 3), now()
                self.context.save_session(session, {'status': 'cancelled' if code == 'CANCELLED' else 'failed',
                    'errorCode': code, 'lastError': safe_diagnostic(error, (self._token,)),
                    'completedAt': finished if quiet else None, 'durationSeconds': duration if quiet else None,
                    'observedDurationSeconds': duration, 'reportedAt': finished, 'quiescent': quiet,
                    'responseDiagnostics': parsed_metadata,
                    'turnMetrics': [{'attemptId': attempt, 'threadId': None, 'turnId': None,
                        'transport': self.transport, 'startedAt': state['startedAt'],
                        'completedAt': finished if quiet else None,
                        'durationSeconds': duration if quiet else None, 'observedDurationSeconds': duration,
                        'status': 'failed', 'errorCode': code,
                        'httpRequests': 1, 'inputBytes': len(raw), 'inputImages': len(attached),
                        'responseDiagnostics': parsed_metadata}],
                    'cumulativeDurationSeconds': duration, 'cumulativeDurationComplete': quiet})
                if not quiet:
                    raise RunnerError('RPC_NOT_QUIESCENT', '直接独审连接尚未停止，不能继续模型调用', 503) from error
                raise
            finally:
                # Successful calls also join before the next request starts.
                worker_thread = self._worker
                if worker_thread is not threading.current_thread():
                    worker_thread.join(timeout=5)
                if worker_thread.is_alive():
                    self.cancel()
                    diagnostics.update(requestOutcome='not_quiescent')
                    self.context.save_session(session, {'status': 'failed', 'errorCode': 'RPC_NOT_QUIESCENT',
                        'quiescent': False, 'completedAt': None, 'durationSeconds': None,
                        'cumulativeDurationComplete': False, 'responseDiagnostics': diagnostics.snapshot()})
                    raise RunnerError('RPC_NOT_QUIESCENT', '直接独审工作线程未停止', 503)
                # Record the successful join too. A completed SSE response
                # alone is not proof that this owned HTTP worker has exited.
                self.context.save_session(session, {'quiescent': True})
