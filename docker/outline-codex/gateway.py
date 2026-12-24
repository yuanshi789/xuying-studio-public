"""Internal Responses gateway; provider credentials never enter agent containers."""
from __future__ import annotations

import hmac
import http.client
import ipaddress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import select
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from gateway_admission import AccountAdmission, AdmissionError, DEFAULT_REQUEST_BYTES, MAX_REQUEST_BYTES, MAX_PENDING_BYTES
from effective_execution_config import HEADER, ConfigurationMismatch, configured_transport_route, gateway_configuration, gateway_configuration_header
from safe_transport_metadata import transport_error_metadata
from safe_provider_error import read_http_error
from compact_native_patch_schema import (valid_shared_config, is_shared_wire_prompt,
    requires_shared_wire)
import source_pixel_evidence as source_pixels


_LOG_LOCK = threading.Lock()
BODY_READ_TIMEOUT_SECONDS = 30
# The runner owns its unchanged stage deadline and socket cancellation. Do
# not let the upload's short timeout govern response writes on the same socket.
RESPONSE_WRITE_TIMEOUT_SECONDS = 900
NATIVE_JSON_RESPONSE_MAX_BYTES = 16 * 1024**2


class NativeJSONResponseTooLarge(Exception):
    """A fixed response budget is a non-retryable HTTP 413, not JSON repair."""


def read_complete_native_json(upstream, metrics):
    """Buffer bounded HTTP bytes before success; never parse or salvage JSON."""
    limit = NATIVE_JSON_RESPONSE_MAX_BYTES
    metrics.values.update(nativeJSONBufferLimitBytes=limit, nativeJSONBufferedBytes=0,
        nativeJSONHTTPBodyComplete=False)
    remaining = getattr(upstream, 'length', None)
    if type(remaining) is int and remaining > limit:
        raise NativeJSONResponseTooLarge()
    chunks, size = [], 0
    while True:
        # The extra byte proves over-budget bodies without unbounded buffering.
        chunk = upstream.read1(min(65536, limit - size + 1))
        if not chunk:
            remaining = getattr(upstream, 'length', None)
            if remaining not in (None, 0):
                raise http.client.IncompleteRead(b'', remaining)
            break
        size += len(chunk)
        metrics.body(len(chunk))
        metrics.values['nativeJSONBufferedBytes'] = size
        if size > limit:
            raise NativeJSONResponseTooLarge()
        chunks.append(chunk)
    metrics.values['nativeJSONHTTPBodyComplete'] = True
    return b''.join(chunks)


def log_record(event, values):
    # A single locked line keeps concurrent requests distinguishable. Values
    # must contain only the explicit metadata below, never request/response
    # content, headers, URLs or exception messages.
    with _LOG_LOCK:
        print(event + " " + json.dumps(values, ensure_ascii=False), flush=True)


class RequestMetrics:
    """Transport timing only: first body byte is NOT first model token.

    Header/first-byte delays start at the upstream send attempt. inputBytes
    counts the incoming body actually read; upstreamRequestBytes is the
    prepared outgoing body size, not proof of delivery. Other byte counts
    describe returned reads and completed downstream writes; a failed send
    may have transmitted an unknown partial chunk. A clean transport EOF does
    not assert a successful model result, and SSE content is never parsed.
    """

    def __init__(self, mode, endpoint):
        self.started = time.monotonic()
        self.upstream_started = None
        self.values = {"requestId": uuid.uuid4().hex, "startedAt": datetime.now(timezone.utc).isoformat(),
                       "mode": mode, "endpoint": endpoint, "inputBytes": 0, "upstreamRequestBytes": 0,
                       "upstreamBodyBytes": 0, "outputBytes": 0, "status": None, "upstreamStatus": None,
                       "responseHeadersSent": False, "upstreamStartMs": None, "upstreamHeadersMs": None,
                       "firstBodyByteMs": None, "outcome": None, "errorType": None, "failurePhase": None,
                       "quotaGroup": "shared", "capacity": None, "queueWaitMs": None,
                       "queueDepthAtEnqueue": None, "queueDepthAtAdmission": None,
                       "inFlightAtAdmission": None, "admissionOutcome": None,
                       "upstreamActiveMs": None, "declaredInputBytes": None,
                       "requestByteLimit": None, "pendingByteLimit": None, "rejectionReason": None}
        self.log("start")

    def log(self, event):
        log_record("request_metric", {**self.values, "event": event,
                   "elapsedMs": round((time.monotonic() - self.started) * 1000, 3)})

    def upstream_start(self, size):
        self.upstream_started = time.monotonic()
        self.values.update(upstreamRequestBytes=size,
                           upstreamStartMs=round((self.upstream_started - self.started) * 1000, 3))

    def headers(self, status):
        self.values.update(upstreamStatus=status,
                           upstreamHeadersMs=round((time.monotonic() - self.upstream_started) * 1000, 3))
        self.log("upstream_headers")

    def body(self, size):
        self.values["upstreamBodyBytes"] += size
        if self.values["firstBodyByteMs"] is None:
            self.values["firstBodyByteMs"] = round((time.monotonic() - self.upstream_started) * 1000, 3)
            self.log("upstream_first_byte")


def secret(name: str) -> str:
    value = Path(os.environ[name]).read_text().strip()
    if not value or "\n" in value or "\r" in value:
        raise ValueError("Invalid gateway secret file")
    return value


def infer_schema_type(value):
    """Return a JSON Schema type when a provider requires explicit types."""
    if not isinstance(value, dict) or value.get("type") is not None:
        return None
    if isinstance(value.get("properties"), dict):
        return "object"
    if "items" in value:
        return "array"
    if isinstance(value.get("enum"), list) and value["enum"]:
        first = value["enum"][0]
        if isinstance(first, bool):
            return "boolean"
        if isinstance(first, int) and not isinstance(first, bool):
            return "integer"
        if isinstance(first, float):
            return "number"
        if isinstance(first, str):
            return "string"
    if "const" in value:
        constant = value["const"]
        if isinstance(constant, bool):
            return "boolean"
        if isinstance(constant, int) and not isinstance(constant, bool):
            return "integer"
        if isinstance(constant, float):
            return "number"
        if isinstance(constant, str):
            return "string"
    return None


def adapt_json_schema(value):
    """Make generated Codex schemas acceptable to strict OpenAI-compatible APIs."""
    if isinstance(value, list):
        return [adapt_json_schema(item) for item in value]
    if not isinstance(value, dict):
        return value
    adapted = {key: adapt_json_schema(item) for key, item in value.items()}
    inferred = infer_schema_type(adapted)
    if inferred:
        adapted["type"] = inferred
    return adapted


def adapt_provider_payload(payload):
    adapted = deepcopy(payload)
    text = adapted.get("text")
    if isinstance(text, dict):
        format_value = text.get("format")
        if isinstance(format_value, dict) and isinstance(format_value.get("schema"), dict):
            text["format"]["schema"] = adapt_json_schema(format_value["schema"])
    reasoning = adapted.get("reasoning")
    if isinstance(reasoning, dict) and reasoning.get("effort") == "ultra":
        reasoning["effort"] = "max"
    return adapted


def valid_native_chat_payload(payload):
    if (set(payload) != {'model', 'reasoning_effort', 'messages', 'n', 'response_format',
                        'stream', 'stream_options', 'store'}
            or payload['model'] != 'gpt-6.1-sol' or payload['stream'] is not True
            or payload['store'] is not False or type(payload['n']) is not int or payload['n'] != 1
            or payload['stream_options'] != {'include_usage': True}
            or payload['reasoning_effort'] not in ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra')):
        return False
    messages, fmt = payload['messages'], payload['response_format']
    if (not isinstance(messages, list) or len(messages) != 1 or not isinstance(messages[0], dict)
            or set(messages[0]) != {'role', 'content'} or messages[0]['role'] != 'user'
            or not isinstance(messages[0]['content'], str) or not messages[0]['content'].strip()
            or not isinstance(fmt, dict) or set(fmt) != {'type', 'json_schema'}
            or fmt['type'] != 'json_schema' or not isinstance(fmt['json_schema'], dict)):
        return False
    schema = fmt['json_schema']
    return (set(schema) == {'name', 'strict', 'schema'} and schema['strict'] is True
        and isinstance(schema['name'], str) and bool(schema['name']) and isinstance(schema['schema'], dict))


def adapt_native_chat_payload(payload):
    adapted = deepcopy(payload)
    fmt = adapted['response_format']['json_schema']
    fmt['schema'] = adapt_json_schema(fmt['schema'])
    if adapted['reasoning_effort'] == 'ultra':
        adapted['reasoning_effort'] = 'max'
    return adapted


def has_gemini_writer_marker(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get('contents'), list):
        return False
    for content in payload['contents']:
        if not isinstance(content, dict) or not isinstance(content.get('parts'), list):
            continue
        for part in content['parts']:
            if isinstance(part, dict) and isinstance(part.get('text'), str) and (
                    '<gemini_writer_request>' in part['text'] or '</gemini_writer_request>' in part['text']):
                return True
    return False


def valid_gemini_writer_payload(payload, *, video):
    from gemini_writer_contract import writer_payload_valid
    if not writer_payload_valid(payload):
        return False
    parts = payload['contents'][0]['parts']
    contains_video = any(part.get('inlineData', {}).get('mimeType') == 'video/mp4' for part in parts)
    return contains_video is video


def valid_native_video_payload(payload):
    """Original inline MP4; accept legacy or exactly fps2/high, never slicing."""
    if has_gemini_writer_marker(payload):
        return valid_gemini_writer_payload(payload, video=True)
    if set(payload) != {'contents', 'generationConfig'}:
        return False
    contents, config = payload['contents'], payload['generationConfig']
    if (not isinstance(contents, list) or len(contents) != 1 or not isinstance(contents[0], dict)
            or set(contents[0]) != {'role', 'parts'} or contents[0]['role'] != 'user'
            or not isinstance(config, dict)
            or not (set(config) == {'responseMimeType', 'responseSchema'}
                and config['responseMimeType'] == 'application/json'
                and isinstance(config['responseSchema'], dict))):
        return False
    parts = contents[0]['parts']
    if not isinstance(parts, list) or len(parts) < 2:
        return False
    inline, prompt = parts[0], parts[-1]
    if (not isinstance(inline, dict)
            or set(inline) not in ({'inlineData'}, {'inlineData', 'videoMetadata', 'mediaResolution'})
            or not isinstance(inline['inlineData'], dict)
            or set(inline['inlineData']) != {'mimeType', 'data'}
            or inline['inlineData']['mimeType'] != 'video/mp4'
            or not isinstance(inline['inlineData']['data'], str) or not inline['inlineData']['data']
            or not isinstance(prompt, dict) or set(prompt) != {'text'}
            or not isinstance(prompt['text'], str) or not prompt['text'].strip()):
        return False
    if 'videoMetadata' in inline:
        metadata, resolution = inline['videoMetadata'], inline['mediaResolution']
        if (not isinstance(metadata, dict) or set(metadata) != {'fps'}
                or type(metadata['fps']) not in (int, float) or metadata['fps'] != 2
                or not isinstance(resolution, dict) or set(resolution) != {'level'}
                or resolution['level'] != 'MEDIA_RESOLUTION_HIGH'):
            return False
    if len(parts) != 2:
        try:
            from compact_native_patch_schema import generation_config
            from native_gemini_video_transport import native_schema
            _, video, schema = source_pixels.owned_request(prompt['text'])
            import base64
            import hashlib
            original = base64.b64decode(inline['inlineData']['data'], validate=True)
            if hashlib.sha256(original).hexdigest() != video['sha256'] or original[4:8] != b'ftyp':
                return False
            expected_config, _ = generation_config(schema, native_schema(schema), prompt=prompt['text'], video=video)
            if config != expected_config or inline.get('videoMetadata') != {'fps': 2} or inline.get('mediaResolution') != {'level': 'MEDIA_RESOLUTION_HIGH'}:
                return False
            source_pixels.validate_payload_parts(parts[1:-1], prompt['text'], schema, video)
        except (ValueError, KeyError, TypeError, OSError):
            return False
    if is_shared_wire_prompt(prompt['text']):
        return valid_shared_config(config, prompt['text'], inline['inlineData']['data'])
    if requires_shared_wire(prompt['text']):
        return False
    return True


def valid_native_text_payload(payload):
    """One complete text prompt and JSON schema; provider/model remain fixed."""
    if has_gemini_writer_marker(payload):
        return valid_gemini_writer_payload(payload, video=False)
    if set(payload) != {'contents', 'generationConfig'}:
        return False
    contents, config = payload['contents'], payload['generationConfig']
    if (not isinstance(contents, list) or len(contents) != 1 or not isinstance(contents[0], dict)
            or set(contents[0]) != {'role', 'parts'} or contents[0]['role'] != 'user'
            or not isinstance(config, dict) or set(config) != {'responseMimeType', 'responseSchema'}
            or config['responseMimeType'] != 'application/json' or not isinstance(config['responseSchema'], dict)):
        return False
    parts = contents[0]['parts']
    return (isinstance(parts, list) and len(parts) == 1 and isinstance(parts[0], dict)
            and set(parts[0]) == {'text'} and isinstance(parts[0]['text'], str)
            and bool(parts[0]['text'].strip()))


class Gateway(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "OutlineModelGateway/1"

    def log_message(self, format, *args):
        # URLs, payloads, headers and credentials are deliberately absent from logs.
        pass

    def reply(self, code: int, message: str) -> None:
        raw = json.dumps({"error": {"message": message}}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        metrics = getattr(self, "request_metrics", None)
        if metrics is not None:
            metrics.values.update(status=code, responseHeadersSent=True)
        self.wfile.write(raw)
        if metrics is not None:
            metrics.values["outputBytes"] += len(raw)

    def reply_native_error(self, status, capture):
        # These are already projected fields; raw upstream bytes never relay.
        projected = capture.get('error') or {'message': 'Model provider rejected request'}
        raw = json.dumps({'error': projected}, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        metrics = getattr(self, 'request_metrics', None)
        if metrics is not None:
            metrics.values.update(status=status, responseHeadersSent=True)
        self.wfile.write(raw)
        if metrics is not None:
            metrics.values['outputBytes'] += len(raw)

    def do_GET(self):
        if self.path == "/health":
            self.reply(200, "ready")
        else:
            self.reply(404, "Not found")

    def do_POST(self):
        match = re.fullmatch(r"/(extract|replace)/v1/(responses(?:/compact)?)", self.path)
        if match is None:
            match = re.fullmatch(r"/(extract|replace)/v1/(chat/completions)", self.path)
        if match is None:
            match = re.fullmatch(r"/(native_video)/(v1beta/models/(?:gemini-3\.1-pro-low|gemini-3\.8-flash-high|gemini-4-argon-high):generateContent)", self.path)
        if match is None:
            match = re.fullmatch(r"/(native_text/extract)/(v1beta/models/(?:gemini-3\.1-pro-low|gemini-3\.8-flash-high|gemini-4-argon-high):generateContent)", self.path)
        if match is None:
            match = re.fullmatch(r"/(native_text/replace)/(v1beta/models/(?:gemini-3\.1-pro-low|gemini-3\.8-flash-high|gemini-4-argon-high):generateContent)", self.path)
        metrics = self.request_metrics = RequestMetrics(match[1] if match else None, match[2] if match else None)
        self.admission_ticket = None
        # Rejected unread bodies must never be interpreted as another request.
        self.close_connection = True
        try:
            self.forward_request(match, metrics)
        except AdmissionError as error:
            metrics.values.update(admissionOutcome=error.reason, outcome=error.reason,
                                  rejectionReason=error.rejection_reason)
            if error.reason.startswith("cancelled"):
                metrics.values["outcome"] = "client_cancelled"
            else:
                self.reply(503, "Model request queue is full" if error.reason == "queue_full"
                           else "Model request queue wait expired")
        except ConfigurationMismatch:
            metrics.values.update(outcome='configuration_mismatch', errorType='ConfigurationMismatch')
            self.reply(422, 'Model gateway configuration does not match the frozen role')
        except (BrokenPipeError, ConnectionResetError) as error:
            metrics.values.update(outcome="client_cancelled", errorType=type(error).__name__)
            self.close_connection = True
        except BaseException as error:
            metrics.values.update(outcome="handler_error", errorType=type(error).__name__)
            raise
        finally:
            ticket = self.admission_ticket
            if ticket is not None:
                if ticket.enqueued is not None and metrics.values["queueWaitMs"] is None:
                    metrics.values["queueWaitMs"] = round((time.monotonic() - ticket.enqueued) * 1000, 3)
                self.server.admission.release(ticket)
            if metrics.upstream_started is not None:
                metrics.values["upstreamActiveMs"] = round((time.monotonic() - metrics.upstream_started) * 1000, 3)
            metrics.log("end")
            self.request_metrics = None

    def forward_request(self, match, metrics):
        metrics.values.update(capacity=self.server.admission.capacity,
            requestByteLimit=self.server.admission.max_request_bytes,
            pendingByteLimit=self.server.admission.max_bytes)
        if not hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + self.server.token):
            metrics.values.update(outcome="rejected", rejectionReason='unauthorized')
            self.reply(401, "Unauthorized")
            return
        if not match:
            metrics.values.update(outcome="rejected", rejectionReason='unsupported_endpoint')
            self.reply(404, "Unsupported model endpoint")
            return
        def reject(reason, code=422):
            metrics.values.update(outcome='rejected', rejectionReason=reason)
            self.reply(code, 'Request body too large' if code == 413 else 'Invalid model request')
        lengths = self.headers.get_all('Content-Length', [])
        if len(lengths) != 1 or not re.fullmatch(r'[0-9]{1,20}', lengths[0]):
            reject('invalid_content_length')
            return
        length = int(lengths[0])
        metrics.values['declaredInputBytes'] = length
        if self.headers.get('Transfer-Encoding') is not None:
            reject('unsupported_transfer_encoding')
            return
        if length <= 0:
            reject('invalid_content_length')
            return
        if length > self.server.admission.max_request_bytes:
            reject('request_bytes_exceeded', 413)
            return
        # Retain both the single-request cap and shared count/byte reservation
        # before any body read. Raising one cap never raises aggregate quota.
        self.admission_ticket = self.server.admission.reserve(length)
        self.connection.settimeout(BODY_READ_TIMEOUT_SECONDS)
        try:
            body = self.rfile.read(length)
        except socket.timeout:
            metrics.values['failurePhase'] = 'body_read'
            reject('body_read_timeout')
            return
        metrics.values['inputBytes'] = len(body)
        if len(body) != length:
            reject('incomplete_body')
            return
        try:
            payload = json.loads(body)
        except (ValueError, UnicodeError):
            reject('invalid_json')
            return
        if not isinstance(payload, dict):
            reject('payload_not_object')
            return
        native_video = match[1] == 'native_video'
        native_text = match[1] in ('native_text/extract', 'native_text/replace')
        native_gemini = native_video or native_text
        native_chat = match[2] == 'chat/completions'
        if has_gemini_writer_marker(payload) and (not native_gemini or match[2] not in {
                'v1beta/models/gemini-3.8-flash-high:generateContent',
                'v1beta/models/gemini-4-argon-high:generateContent'}
                or (match[1] == 'native_text/replace'
                    and match[2] not in {
                        'v1beta/models/gemini-3.8-flash-high:generateContent',
                        'v1beta/models/gemini-4-argon-high:generateContent'})):
            reject('invalid_gemini_writer_route')
            return
        if native_video:
            if not valid_native_video_payload(payload):
                reject('invalid_native_video_request')
                return
        elif native_text:
            if not valid_native_text_payload(payload):
                reject('invalid_native_text_request')
                return
        elif native_chat and not valid_native_chat_payload(payload):
            reject('invalid_native_chat_request')
            return
        elif payload.get('model') not in ('gpt-6-astra', 'gpt-6.1-sol', 'gemini-3.1-pro-low'):
            reject('unsupported_model')
            return
        # Native Gemini keeps the original extract/replace count/byte quotas.
        # The model, provider origin and credential are a separate fixed role.
        mode = 'extract' if native_video else match[1].split('/')[1] if native_text else match[1]
        ticket = self.admission_ticket
        metrics.values["queueDepthAtEnqueue"] = self.server.admission.enqueue(ticket, mode)
        metrics.log("queue_entered")
        active, depth = self.server.admission.acquire(ticket, lambda: client_disconnected(self.connection))
        metrics.values.update(queueWaitMs=round((time.monotonic() - ticket.enqueued) * 1000, 3),
                              inFlightAtAdmission=active, queueDepthAtAdmission=depth,
                              admissionOutcome="admitted")
        metrics.log("admitted")
        if client_disconnected(self.connection):
            raise AdmissionError("cancelled_before_send")
        request_summary = {
            "requestId": metrics.values["requestId"],
            "mode": mode,
            "endpoint": match[2],
            "bytes": len(body),
            "stream": payload.get("stream") if isinstance(payload.get("stream"), bool) else None,
            "inputItems": len(payload.get("input", [])) if isinstance(payload.get("input"), list) else None,
            "imageItems": sum(1 for item in payload.get("input", []) if isinstance(item, dict)
                               and any(isinstance(content, dict) and content.get("type") == "input_image"
                                       for content in (item.get("content") or [])))
                           if isinstance(payload.get("input"), list) else 0,
            "tools": len(payload.get("tools", [])) if isinstance(payload.get("tools"), list) else 0,
            "reasoningEffort": payload["reasoning_effort"] if native_chat else payload["reasoning"].get("effort")
                               if (isinstance(payload.get("reasoning"), dict)
                                   and payload["reasoning"].get("effort") in
                                   ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")) else None,
        }
        log_record("request", request_summary)
        # Keep the runner contract stable while adapting two strictness
        # differences in the configured upstream: its effort enum ends at
        # `max`, and its JSON Schema validator requires explicit types.
        upstream_payload = (payload if native_gemini else adapt_native_chat_payload(payload)
                            if native_chat else adapt_provider_payload(payload))
        configuration = gateway_configuration(base_url=self.server.native_video_base_url if native_gemini else self.server.base_url,
            endpoint=match[2], payload=upstream_payload, route=self.server.transport_route)
        upstream_body = json.dumps(upstream_payload, ensure_ascii=False, separators=(",", ":")).encode()
        if native_gemini:
            headers = {"Authorization": "Bearer " + self.server.native_video_key,
                "x-goog-api-key": self.server.native_video_key,
                "Content-Type": "application/json", "Accept": "application/json"}
            url = self.server.native_video_base_url + "/" + match[2]
        else:
            headers = {"Authorization": "Bearer " + self.server.keys[mode],
                "Content-Type": "application/json", "Accept": "text/event-stream, application/json"}
            url = self.server.base_url + "/" + match[2]
        request = urllib.request.Request(url, upstream_body, headers=headers, method="POST")
        # Do not retain the incoming buffer/JSON containers throughout a long
        # response stream. The outgoing bytes remain owned by the request.
        del body, payload, upstream_payload
        response_started = False
        cancelled = threading.Event()
        transfer_phase = "upstream_open"
        metrics.upstream_start(len(upstream_body))
        try:
            # Long Astra reasoning turns may leave the response socket idle for
            # several minutes before the next SSE chunk. The runner owns the
            # stage deadline; the gateway must not impose a shorter idle read
            # timeout that turns a valid model turn into a stream disconnect.
            with self.server.opener.open(request, timeout=900) as upstream:
                metrics.headers(upstream.status)
                # A disconnected caller may have waited for upstream headers.
                # Keep its permit until this response actually becomes closable.
                if client_disconnected(self.connection):
                    metrics.values["outcome"] = "client_cancelled"
                    return
                content_type = upstream.headers.get("Content-Type", "application/json")
                if native_gemini and content_type.split(';', 1)[0].strip().lower() == 'application/json':
                    finished = threading.Event()
                    watcher = threading.Thread(target=disconnect_upstream,
                        args=(self.connection, upstream, finished, cancelled), daemon=True)
                    watcher.start()
                    try:
                        transfer_phase = "upstream_read"
                        complete_body = read_complete_native_json(upstream, metrics)
                    finally:
                        finished.set()
                        watcher.join(timeout=1)
                    if cancelled.is_set() or client_disconnected(self.connection):
                        metrics.values['outcome'] = 'client_cancelled'
                        return
                    self.connection.settimeout(RESPONSE_WRITE_TIMEOUT_SECONDS)
                    transfer_phase = "downstream_headers"
                    self.send_response(upstream.status)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(complete_body)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Connection", "close")
                    if configuration is not None:
                        self.send_header(HEADER, gateway_configuration_header(configuration))
                    self.end_headers()
                    response_started = True
                    metrics.values.update(status=upstream.status, responseHeadersSent=True)
                    transfer_phase = "downstream_write"
                    self.wfile.write(complete_body)
                    metrics.values['outputBytes'] += len(complete_body)
                    transfer_phase = "downstream_flush"
                    self.wfile.flush()
                    metrics.values['outcome'] = 'transport_complete'
                    return
                self.connection.settimeout(RESPONSE_WRITE_TIMEOUT_SECONDS)
                transfer_phase = "downstream_headers"
                self.send_response(upstream.status)
                self.send_header("Content-Type", upstream.headers.get("Content-Type", "application/json"))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                if configuration is not None:
                    self.send_header(HEADER, gateway_configuration_header(configuration))
                self.end_headers()
                response_started = True
                metrics.values.update(status=upstream.status, responseHeadersSent=True)
                self.close_connection = True
                finished = threading.Event()
                watcher = threading.Thread(target=disconnect_upstream,
                                           args=(self.connection, upstream, finished, cancelled), daemon=True)
                watcher.start()
                try:
                    while True:
                        transfer_phase = "upstream_read"
                        chunk = upstream.read1(65536)
                        if not chunk:
                            break
                        metrics.body(len(chunk))
                        transfer_phase = "downstream_write"
                        self.wfile.write(chunk)
                        metrics.values["outputBytes"] += len(chunk)
                        transfer_phase = "downstream_flush"
                        self.wfile.flush()
                    metrics.values["outcome"] = ("client_cancelled" if cancelled.is_set() else
                        "upstream_incomplete" if getattr(upstream, "length", None) not in (None, 0) else "transport_complete")
                finally:
                    finished.set()
                    watcher.join(timeout=1)
        except NativeJSONResponseTooLarge:
            metrics.values.update(outcome='upstream_response_budget_exceeded',
                errorType='NativeJSONResponseTooLarge', failurePhase=transfer_phase)
            if not response_started and not cancelled.is_set():
                self.reply(413, 'Model provider response exceeds fixed budget')
            self.close_connection = True
        except urllib.error.HTTPError as error:
            metrics.headers(error.code)
            metrics.values.update(outcome="upstream_http_error", errorType=type(error).__name__,
                                  failurePhase=transfer_phase)
            # Native JSON reads only bounded projected error labels/reasons.
            # Raw provider bodies, inputs and credentials never enter logs.
            log_record("upstream_error", {"status": error.code, **request_summary})
            try:
                status = error.code if 400 <= error.code < 600 else 502
                if native_gemini:
                    safe = read_http_error(error, (*self.server.keys.values(), self.server.native_video_key, self.server.token))
                    self.reply_native_error(status, safe)
                else:
                    self.reply(status, "Model provider rejected request")
            finally:
                error.close()
        except (BrokenPipeError, ConnectionResetError) as error:
            metrics.values.update(outcome="client_cancelled" if cancelled.is_set() or transfer_phase.startswith("downstream_")
                                  else "upstream_transport_error", errorType=type(error).__name__,
                                  failurePhase=transfer_phase)
            if not response_started and not cancelled.is_set() and not transfer_phase.startswith('downstream_'):
                self.reply(502, "Model provider unavailable")
            self.close_connection = True
        except (http.client.IncompleteRead, http.client.RemoteDisconnected,
                urllib.error.URLError, TimeoutError, OSError) as error:
            downstream = transfer_phase.startswith("downstream_")
            outcome = ("client_cancelled" if cancelled.is_set() else
                       "downstream_timeout" if downstream and isinstance(error, TimeoutError) else
                       "downstream_transport_error" if downstream else "upstream_transport_error")
            metrics.values.update(outcome=outcome, errorType=type(error).__name__, failurePhase=transfer_phase)
            metrics.values.update(transport_error_metadata(error))
            if not response_started and not cancelled.is_set():
                self.reply(502, "Model provider unavailable")
            self.close_connection = True


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def client_disconnected(client):
    try:
        return bool(select.select([client], [], [], 0)[0]) and not client.recv(1, socket.MSG_PEEK)
    except (OSError, ValueError):
        return True


def disconnect_upstream(client, upstream, finished, cancelled=None):
    # Interrupt an idle provider stream when Codex cancels its HTTP connection.
    while not finished.wait(0.25):
        try:
            if not select.select([client], [], [], 0)[0]:
                continue
            if client.recv(1, socket.MSG_PEEK):
                continue
            if cancelled is not None:
                cancelled.set()
            upstream.fp.raw._sock.shutdown(socket.SHUT_RDWR)
            return
        except (AttributeError, OSError, ValueError):
            return


def main():
    bind_address = configured_bind_address()
    origin = os.environ["OUTLINE_PROVIDER_BASE_URL"].rstrip("/")
    parsed = urllib.parse.urlsplit(origin)
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Provider must be a fixed HTTPS origin")
    if not origin.endswith("/v1"):
        origin += "/v1"
    admission = configured_admission()
    server = ThreadingHTTPServer((bind_address, 8094), Gateway)
    server.daemon_threads = True
    server.token = secret("GATEWAY_AUTH_TOKEN_FILE")
    server.keys = {mode: secret("OUTLINE_" + mode.upper() + "_KEY_FILE") for mode in ("extract", "replace")}
    server.base_url = origin
    server.native_video_base_url = origin[:-3]  # origin above ends in /v1.
    server.native_video_key = secret("OUTLINE_NATIVE_VIDEO_KEY_FILE")
    server.transport_route = configured_transport_route()
    server.opener = configured_opener(server.transport_route)
    server.admission = admission
    server.serve_forever()


def configured_opener(route, environment=None):
    """Explicit route, no fallback, default verified TLS on both paths."""
    environment = os.environ if environment is None else environment
    if route == 'direct_https':
        proxies = {}
    elif route == 'http_proxy':
        proxy = environment.get('OUTLINE_GATEWAY_PROXY_URL')
        parsed = urllib.parse.urlsplit(proxy) if isinstance(proxy, str) and len(proxy) <= 256 else None
        if (parsed is None or parsed.scheme != 'http' or not parsed.hostname
                or parsed.username or parsed.password or parsed.query or parsed.fragment
                or parsed.path not in ('', '/')):
            raise ConfigurationMismatch('代理模式必须显式提供无凭据HTTP代理地址')
        proxies = {'http': proxy, 'https': proxy}
    else:
        raise ConfigurationMismatch('网络路由须显式选择')
    return urllib.request.build_opener(urllib.request.ProxyHandler(proxies), NoRedirect())


def configured_bind_address(environment=None):
    environment = os.environ if environment is None else environment
    name = "OUTLINE_GATEWAY_BIND_ADDRESS"
    if name not in environment:
        return "0.0.0.0"
    value = environment[name]
    if not isinstance(value, str):
        raise ValueError("Gateway bind address must be an explicit private IPv4")
    address = ipaddress.IPv4Address(value)
    # RFC1918 only: ipaddress.is_private also includes loopback/reserved ranges.
    if not any(address in ipaddress.IPv4Network(network) for network in
               ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise ValueError("Gateway bind address must be an explicit private IPv4")
    return str(address)


def configured_admission(environment=None):
    environment = os.environ if environment is None else environment
    request_bytes = int(environment.get('OUTLINE_GATEWAY_MAX_REQUEST_BYTES', str(DEFAULT_REQUEST_BYTES)))
    pending_bytes = int(environment.get('OUTLINE_GATEWAY_PENDING_BYTES', str(DEFAULT_REQUEST_BYTES)))
    if (not 0 < request_bytes <= MAX_REQUEST_BYTES or not request_bytes <= pending_bytes <= MAX_PENDING_BYTES):
        raise ValueError('Invalid gateway request byte limits')
    return AccountAdmission(
        capacity=int(environment.get("OUTLINE_GATEWAY_CONCURRENCY", "2")),
        max_queue=int(environment.get("OUTLINE_GATEWAY_MAX_QUEUE", "16")),
        max_bytes=pending_bytes, max_request_bytes=request_bytes,
        timeout=float(environment.get("OUTLINE_GATEWAY_QUEUE_TIMEOUT_SECONDS", "300")))


if __name__ == "__main__":
    main()
