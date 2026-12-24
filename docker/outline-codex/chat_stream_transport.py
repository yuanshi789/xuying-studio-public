"""Strict Chat Completions content deltas; no partial-result recovery.

Only a delimited, natural stop for one completion/choice and a complete JSON
object releases a result. Hidden reasoning values contribute only fixed type
and byte counts; their contents are never persisted or treated as progress.
The owner supplies the bounded reader, deadline and cancellation checks.
"""
from __future__ import annotations

import json

from run_store import RunnerError
from safe_transport_metadata import provider_error_metadata

_SHAPE_LABELS = (
    'chat_chunk', 'choices_bearing', 'index_zero', 'delta_object', 'empty_delta',
    'content_missing', 'content_null', 'content_empty_string',
    'content_nonempty_string', 'content_other_type', 'reasoning_field_present',
    'responses_event', 'no_choices', 'other', 'json_parse_error',
)
_REASONING_COUNT_LABELS = ('fields_present', 'null', 'empty_string',
    'nonempty_string', 'other_type', 'utf8_bytes', 'unencodable_string')
_FINISH_COUNT_LABELS = ('missing', 'null', 'stop', 'length', 'content_filter',
    'tool_calls', 'function_call', 'other_string', 'other_type')
_RESPONSE_EVENT_TYPES = frozenset({
    'response.created', 'response.in_progress', 'response.completed',
    'response.failed', 'response.incomplete', 'response.output_item.added',
    'response.output_item.done', 'response.content_part.added',
    'response.content_part.done', 'response.output_text.delta',
    'response.output_text.done', 'response.reasoning_summary_part.added',
    'response.reasoning_summary_part.done', 'response.reasoning_summary_text.delta',
    'response.reasoning_summary_text.done', 'response.reasoning_text.delta',
    'response.reasoning_text.done',
})


def parse_chat_stream(upstream, *, diagnostics, check, read_response, max_response_bytes):
    check()
    content_type = upstream.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
    if content_type != 'text/event-stream':
        diagnostics.update(contentType='unsupported')
        diagnostics.failure('unsupported_content_type')
        raise RunnerError('INVALID_RESULT', 'Chat流须返回SSE，禁止推断未声明的协议', 502)
    diagnostics.update(contentType='sse', chatChoiceIndex=None,
                       chatFinishReason=None, chatUsageObserved=False,
                       chatContentDeltaCount=0, chatContentBytes=0)
    total, data, pieces, completion_id = 0, [], [], None
    usage = {}
    shape_counts = dict.fromkeys(_SHAPE_LABELS, 0)
    reasoning_counts = dict.fromkeys(_REASONING_COUNT_LABELS, 0)
    finish_counts = dict.fromkeys(_FINISH_COUNT_LABELS, 0)
    diagnostics.update(chatSSEShapeProfile='chat-sse-fixed-shapes-v1',
                       chatSSEShapeCounts=dict(shape_counts),
                       chatReasoningCountsProfile='chat-reasoning-fixed-counts-v1',
                       chatReasoningValueCounts=dict(reasoning_counts),
                       chatFinishReasonCounts=dict(finish_counts), chatErrorEventCount=0)

    def count_shapes(labels):
        for label in labels:
            shape_counts[label] += 1
        diagnostics.update(chatSSEShapeCounts=dict(shape_counts))

    def observe_shape(value):
        """Count overlapping fixed frame classes, never provider keys or values."""
        labels = set()
        if not isinstance(value, dict):
            count_shapes(('other',))
            return
        kind = value.get('type')
        if value.get('object') == 'chat.completion.chunk':
            labels.add('chat_chunk')
            if set(value) - {'object', 'id', 'created', 'model', 'choices', 'usage',
                             'system_fingerprint', 'service_tier', 'type', 'error'}:
                labels.add('other')
        elif isinstance(kind, str) and kind in _RESPONSE_EVENT_TYPES:
            labels.add('responses_event')
        else:
            labels.add('other')
        choices = value.get('choices')
        if 'choices' not in value or choices == []:
            labels.add('no_choices')
        if isinstance(choices, list) and choices:
            labels.add('choices_bearing')
        if isinstance(choices, list) and len(choices) == 1 and isinstance(choices[0], dict):
            choice = choices[0]
            finish = choice.get('finish_reason')
            finish_label = ('missing' if 'finish_reason' not in choice else 'null' if finish is None
                else finish if isinstance(finish, str) and finish in
                    {'stop', 'length', 'content_filter', 'tool_calls', 'function_call'}
                else 'other_string' if isinstance(finish, str) else 'other_type')
            finish_counts[finish_label] += 1
            diagnostics.update(chatFinishReasonCounts=dict(finish_counts))
            if set(choice) - {'index', 'delta', 'finish_reason', 'logprobs'}:
                labels.add('other')
            if type(choice.get('index')) is int and choice['index'] == 0:
                labels.add('index_zero')
            delta = choice.get('delta')
            if isinstance(delta, dict):
                labels.add('delta_object')
                if not delta:
                    labels.add('empty_delta')
                if 'content' not in delta:
                    labels.add('content_missing')
                elif delta['content'] is None:
                    labels.add('content_null')
                elif isinstance(delta['content'], str):
                    labels.add('content_nonempty_string' if delta['content'] else 'content_empty_string')
                else:
                    labels.add('content_other_type')
                if 'reasoning_content' in delta or 'reasoning' in delta:
                    labels.add('reasoning_field_present')
                for field in ('reasoning_content', 'reasoning'):
                    if field not in delta:
                        continue
                    reasoning_counts['fields_present'] += 1
                    hidden = delta[field]
                    if hidden is None:
                        reasoning_counts['null'] += 1
                    elif isinstance(hidden, str):
                        reasoning_counts['nonempty_string' if hidden else 'empty_string'] += 1
                        try:
                            reasoning_counts['utf8_bytes'] += len(hidden.encode('utf-8'))
                        except UnicodeError:
                            # Observation must not change historical acceptance
                            # of a JSON-escaped unpaired surrogate in this field.
                            reasoning_counts['unencodable_string'] += 1
                    else:
                        reasoning_counts['other_type'] += 1
                diagnostics.update(chatReasoningValueCounts=dict(reasoning_counts))
                if set(delta) - {'role', 'content', 'refusal', 'tool_calls',
                                 'function_call', 'reasoning_content', 'reasoning'}:
                    labels.add('other')
        count_shapes(labels)

    def reject(reason, message, code='INVALID_RESULT'):
        diagnostics.failure(reason)
        raise RunnerError(code, message, 502)

    def event(lines):
        nonlocal completion_id, usage
        if not lines:
            return None
        check()
        raw = b'\n'.join(lines)
        if raw == b'[DONE]':
            diagnostics.add('doneMarkers')
            reject('missing_completed_event', 'Chat流只有DONE，没有完整自然完成结果')
        try:
            value = json.loads(raw)
        except (ValueError, UnicodeError):
            count_shapes(('json_parse_error',))
            reject('malformed_sse_json', 'Chat流条目不是完整JSON')
        observe_shape(value)
        if not isinstance(value, dict):
            reject('invalid_sse_event', 'Chat流条目必须是对象')
        if value.get('error') is not None:
            diagnostics.add('chatErrorEventCount')
            diagnostics.update(**provider_error_metadata(value['error']))
            reject('upstream_error', 'Chat上游返回失败', 'MODEL_ERROR')
        if value.get('object') != 'chat.completion.chunk':
            reject('invalid_sse_event', 'Chat流条目类型无效')
        diagnostics.event('chat.completion.chunk')
        identifier = value.get('id')
        if not isinstance(identifier, str) or not identifier:
            reject('invalid_chat_identity', 'Chat流缺少完成标识')
        if completion_id is None:
            completion_id = identifier
        elif identifier != completion_id:
            reject('invalid_chat_identity', 'Chat流混入不同完成结果')
        choices = value.get('choices')
        # Usage-only chunks are optional metadata, never a completion signal.
        if isinstance(value.get('usage'), dict):
            diagnostics.update(chatUsageObserved=True)
            usage = {destination: value['usage'][source]
                     for source, destination in (('prompt_tokens', 'input_tokens'),
                         ('completion_tokens', 'output_tokens'), ('total_tokens', 'total_tokens'))
                     if type(value['usage'].get(source)) is int and value['usage'][source] >= 0}
        if choices == []:
            if not isinstance(value.get('usage'), dict):
                reject('invalid_chat_choice', 'Chat空候选只允许真实usage条目')
            return None
        if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
            reject('invalid_chat_choice', 'Chat流必须始终只有一个候选')
        choice = choices[0]
        if type(choice.get('index')) is not int or choice['index'] != 0:
            reject('invalid_chat_choice', 'Chat流候选索引必须唯一为零')
        diagnostics.update(chatChoiceIndex=0)
        delta = choice.get('delta')
        if not isinstance(delta, dict) or 'message' in choice:
            reject('invalid_chat_delta', 'Chat流必须提供明确delta')
        if delta.get('role') not in (None, 'assistant'):
            reject('invalid_chat_delta', 'Chat流消息角色无效')
        if delta.get('refusal') not in (None, ''):
            reject('upstream_refusal', 'Chat流拒答不能作为结果', 'MODEL_ERROR')
        if delta.get('tool_calls') is not None or delta.get('function_call') is not None:
            reject('upstream_tool_call', 'Chat文本阶段禁止工具调用', 'MODEL_ERROR')
        content = delta.get('content')
        if content is not None and not isinstance(content, str):
            reject('invalid_chat_delta', 'Chat流正文增量必须是字符串')
        if content:
            diagnostics.timing('visible_content')
            diagnostics.add('chatContentDeltaCount')
            diagnostics.add('chatContentBytes', len(content.encode('utf-8')))
            pieces.append(content)
        finish = choice.get('finish_reason')
        if finish is None:
            return None
        if finish != 'stop':
            # Do not save arbitrary provider labels or echo any content.
            reject('upstream_incomplete', 'Chat流未自然完成，禁止采用部分结果', 'MODEL_ERROR')
        diagnostics.add('completedEvents')
        diagnostics.update(chatFinishReason='stop')
        diagnostics.timing('natural_finish')
        try:
            result = json.loads(''.join(pieces))
        except (ValueError, TypeError):
            reject('invalid_completed_response', 'Chat自然完成的正文不是完整JSON对象')
        if not isinstance(result, dict):
            reject('invalid_completed_response', 'Chat最终结果必须是JSON对象')
        diagnostics.update(completedResponseParsed=True, terminalBoundary='chat_stop_delimiter')
        return result, usage

    while True:
        check()
        line = read_response(upstream, diagnostics, line=True)
        check()
        if not line:
            diagnostics.update(streamEOFObserved=True)
            # Even a JSON-shaped unframed tail is not a complete SSE event.
            reject('missing_completed_event', 'Chat流缺少完整自然完成事件')
        total += len(line)
        if total > max_response_bytes:
            reject('response_budget_exceeded', 'Chat流超过完整解析预算')
        line = line.rstrip(b'\r\n')
        if not line:
            completed = event(data)
            data = []
            if completed is not None:
                # Stop is the natural boundary; do not wait for optional usage,
                # DONE or a broken tail. Missing usage stays {}, never invented.
                check()
                return completed
        elif line.startswith(b'data:'):
            diagnostics.timing('data')
            diagnostics.add('dataLinesRead')
            data.append(line[5:].lstrip(b' '))
