"""Retry one explicitly failed, empty, stopped Chat request in its old budget.

No completed/partial content, uncertain timeout, policy/configuration failure
or active connection qualifies. This classifies metadata; the workflow owns
the identical request, shared deadline, one-retry limit and real call count.
"""
import math
import re

PROFILE = 'closed-empty-chat-error-retry-v1'
CATEGORIES = frozenset({'provider_internal', 'provider_timeout',
    'no_available_channel', 'rate_limit', 'unknown'})


def classify(error, session):
    from run_store import RunnerError
    saved = session if isinstance(session, dict) else {}
    diag = saved.get('responseDiagnostics')
    diag = diag if isinstance(diag, dict) else {}
    result = {'profile': PROFILE, 'retryableTransport': False,
        'reason': 'not_proven_closed_empty_chat_error', 'maxStageRetries': 1,
        'quiescent': saved.get('quiescent') is True,
        'completedResponseParsed': diag.get('completedResponseParsed') is True}
    if (not isinstance(error, RunnerError) or error.code != 'MODEL_ERROR'
            or saved.get('status') != 'failed' or saved.get('errorCode') != 'MODEL_ERROR'
            or saved.get('transport') != 'chat-completions-direct'
            or type(saved.get('httpRequests')) is not int or saved['httpRequests'] != 1
            or saved.get('httpRequestBodySent') is not True
            or saved.get('result') is not None or saved.get('quiescent') is not True
            or saved.get('cumulativeDurationComplete') is not True
            or type(saved.get('durationSeconds')) not in (int, float)
            or not math.isfinite(saved['durationSeconds']) or saved['durationSeconds'] < 0
            or not isinstance(saved.get('requestHash'), str)
            or re.fullmatch(r'[0-9a-f]{64}', saved['requestHash']) is None
            or diag.get('profile') != 'direct-response-metadata-v1'
            or diag.get('contentType') != 'sse'
            or type(diag.get('httpStatus')) is not int or diag['httpStatus'] != 200
            or diag.get('failureClassification') != 'upstream_error'
            or diag.get('providerErrorCategory') not in CATEGORIES
            or diag.get('completedResponseParsed') is not False
            or type(diag.get('completedEvents')) is not int or diag['completedEvents'] != 0
            or type(diag.get('chatErrorEventCount')) is not int or diag['chatErrorEventCount'] != 1
            or diag.get('chatFinishReason') is not None
            or type(diag.get('chatContentDeltaCount')) is not int or diag['chatContentDeltaCount'] != 0
            or type(diag.get('chatContentBytes')) is not int or diag['chatContentBytes'] != 0):
        return result
    result.update(retryableTransport=True, reason='proven_closed_empty_chat_error',
        providerErrorCategory=diag['providerErrorCategory'],
        sameRequestHash=saved['requestHash'])
    return result
