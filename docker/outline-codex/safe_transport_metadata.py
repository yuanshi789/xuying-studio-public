"""Closed metadata labels only; raw provider errors never leave this module."""
from __future__ import annotations

import errno
import ssl
import urllib.error

_ERROR_CODES = {
    'rate_limit_exceeded': 'rate_limit', 'too_many_requests': 'rate_limit',
    'insufficient_quota': 'quota_or_balance', 'billing_hard_limit_reached': 'quota_or_balance',
    'invalid_api_key': 'authentication', 'unauthorized': 'authentication',
    'permission_denied': 'permission', 'forbidden': 'permission',
    'model_not_found': 'unsupported_model', 'unsupported_model': 'unsupported_model',
    'invalid_request_error': 'invalid_request', 'invalid_argument': 'invalid_request',
    'invalid_json_schema': 'invalid_request', 'context_length_exceeded': 'invalid_request',
    'no_available_channel': 'no_available_channel', 'channel_not_found': 'no_available_channel',
    'overloaded_error': 'overloaded', 'resource_exhausted': 'overloaded',
    'server_error': 'provider_internal', 'internal_server_error': 'provider_internal',
    'timeout': 'provider_timeout', 'deadline_exceeded': 'provider_timeout',
}
_MESSAGE_LABELS = (
    ('no_available_channel', ('no available channel', 'no available upstream', '无可用渠道', '没有可用渠道', '无可用通道')),
    ('quota_or_balance', ('insufficient quota', 'insufficient balance', 'quota exceeded', 'balance is insufficient', '余额不足', '配额不足', '额度不足', '额度用尽')),
    ('rate_limit', ('rate limit', 'too many requests', '限流', '频率限制', '请求过于频繁')),
    ('unsupported_model', ('model not found', 'unsupported model', 'unknown model', '模型不存在', '不支持的模型')),
    ('authentication', ('invalid api key', 'invalid_api_key', 'authentication failed', 'unauthorized', '密钥无效', '鉴权失败')),
    ('permission', ('permission denied', 'forbidden', '权限不足', '无权访问')),
    ('overloaded', ('overloaded', 'capacity exceeded', 'resource exhausted', '服务过载', '容量不足')),
    ('provider_timeout', ('deadline exceeded', 'request timed out', 'upstream timeout', '上游超时')),
    ('invalid_request', ('invalid request', 'invalid argument', 'invalid json schema', 'context length exceeded', '参数无效', '请求参数错误')),
    ('provider_internal', ('internal server error', 'internal error', '服务器内部错误')),
)
_EXCEPTION_TYPES = frozenset({'URLError', 'HTTPError', 'SSLError', 'SSLEOFError', 'SSLZeroReturnError',
    'SSLCertVerificationError', 'TimeoutError', 'ConnectionResetError', 'ConnectionAbortedError',
    'ConnectionRefusedError', 'BrokenPipeError', 'OSError', 'gaierror', 'IncompleteRead', 'RemoteDisconnected'})
_SSL_REASONS = {
    'UNEXPECTED_EOF_WHILE_READING': 'unexpected_eof',
    'EOF_OCCURRED_IN_VIOLATION_OF_PROTOCOL': 'unexpected_eof',
    'CERTIFICATE_VERIFY_FAILED': 'certificate_verification',
    'WRONG_VERSION_NUMBER': 'protocol_version',
    'UNSUPPORTED_PROTOCOL': 'protocol_version',
    'SSLV3_ALERT_HANDSHAKE_FAILURE': 'handshake',
    'TLSV1_ALERT_PROTOCOL_VERSION': 'protocol_version',
    'TLSV1_ALERT_INTERNAL_ERROR': 'peer_internal',
    'DECRYPTION_FAILED_OR_BAD_RECORD_MAC': 'record_integrity',
    'SSLV3_ALERT_BAD_RECORD_MAC': 'record_integrity',
}


def provider_error_metadata(error):
    """Classify in memory; emit no provider-controlled strings or raw hashes."""
    source = error if isinstance(error, dict) else {}
    code = source.get('code')
    code = code.casefold() if isinstance(code, str) and len(code) <= 80 else None
    code = code if code in _ERROR_CODES else 'other'
    category = _ERROR_CODES.get(code, 'unknown')
    if category == 'unknown':
        parts = [source.get('message'), source.get('type'), error if isinstance(error, str) else None]
        text = ' '.join(value[:4096].casefold() for value in parts if isinstance(value, str))
        for label, phrases in _MESSAGE_LABELS:
            if any(phrase in text for phrase in phrases):
                category = label
                break
    return {'providerErrorCategory': category, 'providerErrorCode': code}


def transport_error_metadata(error):
    """Use types/numeric errno/known SSL labels, never str(error) or its URL."""
    cause = error.reason if isinstance(error, urllib.error.URLError) else error
    result = {'transportErrorType': type(error).__name__ if type(error).__name__ in _EXCEPTION_TYPES else 'other',
        'transportRootCauseType': type(cause).__name__ if type(cause).__name__ in _EXCEPTION_TYPES else 'other',
        'transportErrno': None, 'sslErrorCategory': None}
    number = getattr(cause, 'errno', None)
    if type(number) is int and number in errno.errorcode:
        result['transportErrno'] = number
    if isinstance(cause, ssl.SSLError):
        result['sslErrorCategory'] = _SSL_REASONS.get(getattr(cause, 'reason', None),
            'unexpected_eof' if isinstance(cause, ssl.SSLEOFError) else
            'certificate_verification' if isinstance(cause, ssl.SSLCertVerificationError) else 'other_tls')
    return result
