"""Bounded JSON error diagnostics; never retain raw bodies or credentials."""
from __future__ import annotations

import http.client
import io
import json
import re
import time

MAX_ERROR_BYTES = 16 * 1024
MAX_ERROR_MESSAGE = 320
ERROR_READ_TIMEOUT_SECONDS = 1.0
_LABEL = re.compile(r'[A-Za-z][A-Za-z0-9_.-]{0,63}|[1-5][0-9]{2}')
_PRIVATE_FIELDS = re.compile(r'(?i)\b(?:api[_-]?key|access[_-]?token|authorization|password|secret|cookie|'
    r'inlineData|request[_-]?body|response[_-]?body|headers|base64|contents|messages)\b')


def sanitized_error_message(value, secrets=()):
    """Retain a short reason; redact credentials, addresses and opaque payloads."""
    if not isinstance(value, str):
        return None
    text = value[:2048]
    for secret in secrets:
        if isinstance(secret, str) and secret:
            text = text.replace(secret, '[REDACTED]')
    # A message which embeds a request/header body is not an error reason.
    # Discard that entire message instead of attempting to parse nested data.
    if _PRIVATE_FIELDS.search(text):
        return '[REDACTED sensitive error detail]'
    text = re.sub(r'(?i)\b(?:Bearer|Basic)\s+[^\s,;"\']+', '[REDACTED]', text)
    text = re.sub(r'(?i)\bsk-[A-Za-z0-9_-]+', '[REDACTED]', text)
    text = re.sub(r'(?i)(?:https?://|www\.)[^\s<>"\']+', '[REDACTED URL]', text)
    text = re.sub(r'(?i)data:[^\s<>"\']+', '[REDACTED data]', text)
    text = re.sub(r'\b[A-Za-z0-9+/=_-]{24,}\b', '[REDACTED opaque]', text)
    text = re.sub(r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b', '[REDACTED address]', text)
    text = ' '.join(''.join(character if character.isprintable() else ' ' for character in text).split())
    return text[:MAX_ERROR_MESSAGE] or None


def _safe_label(value, secrets):
    if type(value) is int and 100 <= value <= 599:
        return value
    if (not isinstance(value, str) or not _LABEL.fullmatch(value)
            or any(secret and secret in value for secret in secrets if isinstance(secret, str))
            or re.search(r'(?i)sk-|bearer|secret|password', value)
            or re.fullmatch(r'[A-Za-z0-9]{24,}', value)):
        return None
    return value


def project_json_error(value, secrets=()):
    """Only error code/type/message cross the boundary; all other data drops."""
    error = value.get('error') if isinstance(value, dict) else None
    if not isinstance(error, dict):
        return None
    result = {}
    code = _safe_label(error.get('code'), secrets)
    kind = _safe_label(error.get('type', error.get('status')), secrets)
    message = sanitized_error_message(error.get('message'), secrets)
    if code is not None:
        result['code'] = code
    if kind is not None:
        result['type'] = kind
    if message is not None:
        result['message'] = message
    return result or None


def read_http_error(error, secrets=()):
    """Read at most 16KiB+one byte, with a one second owned-socket timeout.

    No generic provider exception text or raw bytes are returned. Unknown
    streams without a cancellable HTTP socket are not read.
    """
    capture = {'profile': 'bounded-json-provider-error-v1', 'capture': 'unavailable'}
    response = getattr(error, 'fp', None)
    content_type = error.headers.get('Content-Type', '') if error.headers else ''
    if not isinstance(content_type, str) or content_type.split(';', 1)[0].strip().lower() != 'application/json':
        capture['capture'] = 'non_json'
        return capture
    if not isinstance(response, (io.BytesIO, http.client.HTTPResponse)):
        return capture
    try:
        if isinstance(response, http.client.HTTPResponse):
            buffered = getattr(response, 'fp', None)
            raw = getattr(buffered, 'raw', None)
            socket = getattr(raw, '_sock', None)
            if socket is None:
                return capture
            prior = socket.gettimeout()
            deadline = time.monotonic() + ERROR_READ_TIMEOUT_SECONDS
            chunks, size = [], 0
            while True:
                if response.isclosed():
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    capture['capture'] = 'read_timeout'
                    return capture
                socket.settimeout(min(prior, remaining) if prior is not None else remaining)
                chunk = response.read1(min(4096, MAX_ERROR_BYTES - size + 1))
                if not chunk:
                    break
                chunks.append(chunk); size += len(chunk)
                if size > MAX_ERROR_BYTES:
                    capture['capture'] = 'over_budget'
                    return capture
            body = b''.join(chunks)
        else:
            body = error.read(MAX_ERROR_BYTES + 1)
        if len(body) > MAX_ERROR_BYTES:
            capture['capture'] = 'over_budget'
            return capture
        value = json.loads(body)
    except TimeoutError:
        capture['capture'] = 'read_timeout'
        return capture
    except (OSError, ValueError, UnicodeError, RecursionError, http.client.HTTPException):
        capture['capture'] = 'unreadable_json'
        return capture
    projected = project_json_error(value, secrets)
    capture['capture'] = 'projected' if projected else 'no_error_fields'
    if projected:
        capture['error'] = projected
    return capture


def http_error_message(status, capture):
    """User-facing error only from the safe JSON projection, never raw errors."""
    status = status if type(status) is int and 100 <= status <= 599 else 502
    message = f'原生模型接口返回 HTTP {status}，本次失败已保留'
    projected = project_json_error({'error': capture.get('error')}) if isinstance(capture, dict) else None
    projected = projected or {}
    reason = projected.get('message') or projected.get('type') or projected.get('code')
    if reason is not None:
        message += '：' + str(reason)
    return message


def public_provider_http_error(value):
    """Re-project only this owned diagnostic when crossing the public boundary."""
    if (not isinstance(value, dict) or value.get('profile') != 'bounded-json-provider-error-v1'
            or type(value.get('httpStatus')) is not int or not 100 <= value['httpStatus'] <= 599
            or value.get('capture') not in {'unavailable', 'non_json', 'read_timeout', 'over_budget',
                'unreadable_json', 'projected', 'no_error_fields'}):
        return None
    result = {key: value[key] for key in ('profile', 'httpStatus', 'capture')}
    projected = project_json_error({'error': value.get('error')})
    if projected:
        result['error'] = projected
    return result


def provider_has_no_available_accounts(value):
    """Return true only for the provider's explicit account-exhaustion signal.

    A generic 5xx, timeout, or overloaded response must keep the existing
    per-call retry policy.  The native media runner may trip its run-scoped
    breaker only when the bounded provider diagnostic says that no Gemini
    account is available.  This predicate intentionally consumes the public,
    redacted projection rather than a raw response body.
    """
    if (not isinstance(value, dict) or value.get('profile') != 'bounded-json-provider-error-v1'
            or value.get('httpStatus') != 503):
        return False
    error = value.get('error')
    if not isinstance(error, dict):
        return False
    message = error.get('message')
    if not isinstance(message, str):
        return False
    return bool(re.search(r'\bno\s+available\s+(?:gemini\s+)?accounts?\b', message, re.I))
