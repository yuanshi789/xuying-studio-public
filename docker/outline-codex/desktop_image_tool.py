"""Task-bound MCP image tool: return unchanged PNG artifacts and source receipts."""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import math
import os
from pathlib import Path
import stat
import sys

from PIL import Image
from desktop_outline_tools import DesktopTools, _identity

MAX_IMAGE_BYTES = 6 * 1024 * 1024
MAX_REQUEST_BYTES = 65536
PROTOCOLS = ('2024-11-05', '2025-03-26', '2025-06-18')
TEXT_NUMBER = {'type': 'number', 'minimum': 0}
FRAME = {'type': 'object', 'additionalProperties': False,
    'properties': {'operation': {'type': 'string', 'enum': ['frame']},
        'episode': {'type': 'integer', 'minimum': 1}, 'seconds': TEXT_NUMBER},
    'required': ['operation', 'episode', 'seconds']}
STRIP = {'type': 'object', 'additionalProperties': False,
    'properties': {'operation': {'type': 'string', 'enum': ['strip']},
        'episode': {'type': 'integer', 'minimum': 1}, 'start': TEXT_NUMBER,
        'end': TEXT_NUMBER, 'step': {'type': 'number', 'exclusiveMinimum': 0},
        'view': {'type': 'string', 'enum': ['subtitle', 'full']}},
    'required': ['operation', 'episode', 'start', 'end', 'step', 'view']}
TOOL = {'name': 'inspect',
    'description': '查看任务中原视频的精确原帧或连续拼图。一次返回全部指定原图与来源，不必再调用view_image。只用于分辨人物、字幕、发话者与动作；拼图至多16帧，full看动作、subtitle辨字幕。',
    'inputSchema': {'type': 'object', 'additionalProperties': False,
        'properties': {'queries': {'type': 'array', 'minItems': 1, 'maxItems': 4,
            'items': {'oneOf': [FRAME, STRIP]}}}, 'required': ['queries']}}


def queries(value, tools):
    if not isinstance(value, dict) or set(value) != {'queries'}:
        raise ValueError('Only queries may be supplied')
    rows = value['queries']
    if not isinstance(rows, list) or not 1 <= len(rows) <= 4:
        raise ValueError('Provide 1 to 4 exact image queries')
    for row in rows:
        if not isinstance(row, dict) or row.get('operation') not in ('frame', 'strip'):
            raise ValueError('Each query must select frame or strip')
        fields = FRAME['required'] if row['operation'] == 'frame' else STRIP['required']
        if set(row) != set(fields) or type(row['episode']) is not int:
            raise ValueError('Image query fields or episode are invalid')
        video = tools.videos.get(row['episode'])
        if video is None:
            raise ValueError('Episode is not in this task')
        for field in ('seconds',) if row['operation'] == 'frame' else ('start', 'end', 'step'):
            number = row[field]
            try:
                finite = type(number) in (int, float) and math.isfinite(float(number))
            except OverflowError:
                finite = False
            if not finite or number < 0:
                raise ValueError('Image times must be finite nonnegative numbers')
        if row['operation'] == 'frame':
            if row['seconds'] >= video['durationSeconds']:
                raise ValueError('Frame time must be before original video endpoint')
        else:
            if (row['view'] not in ('subtitle', 'full') or row['step'] <= 0
                    or row['end'] < row['start'] or row['end'] >= video['durationSeconds']):
                raise ValueError('Strip requires a valid view and at most 16 exact original times before endpoint')
            span = (float(row['end']) - float(row['start'])) / float(row['step'])
            if not math.isfinite(span) or math.floor(span + 1e-9) + 1 > 16:
                raise ValueError('Strip requires at most 16 exact original times')
    return rows


def image_bytes(tools, result, remaining):
    path = tools._run_path(result['path'])
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, 'rb') as source:
        before = os.fstat(source.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > remaining:
            raise ValueError('Image response exceeds budget; request fewer original images')
        raw = source.read(remaining + 1)
        after = os.fstat(source.fileno())
    if (_identity(before) != _identity(after) or len(raw) != before.st_size
            or hashlib.sha256(raw).hexdigest() != result['sha256']
            or path.is_symlink() or _identity(path.stat()) != _identity(after)):
        raise ValueError('Original image artifact changed before delivery')
    with Image.open(io.BytesIO(raw)) as image:
        if image.format != 'PNG':
            raise ValueError('Original image artifact must be PNG')
        image.verify()
    return raw


def inspect(tools, value):
    requested = queries(value, tools)
    content, size = [], 0
    for index, row in enumerate(requested):
        episode = row['episode']
        result = (tools.frame(episode, row['seconds']) if row['operation'] == 'frame' else
            tools.strip(episode, row['start'], row['end'], row['step'], row['view']))
        raw = image_bytes(tools, result, MAX_IMAGE_BYTES - size)
        size += len(raw)
        receipt = {'imageIndex': index + 1, 'query': row, 'source': result,
            'returnedPNGBytesUnchanged': True, 'imageBytes': len(raw),
            'factualAccuracyVerified': False,
            'meaning': 'The next image is this exact PNG artifact without further transformation. Frame is full-resolution; strip retains its source receipt crop and existing thumbnail layout. This is not factual approval.'}
        content.append({'type': 'text', 'text': json.dumps(receipt, ensure_ascii=False, allow_nan=False)})
        content.append({'type': 'image', 'mimeType': 'image/png', 'data': base64.b64encode(raw).decode('ascii')})
    return {'content': content, 'isError': False}


class ProtocolError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def dispatch(tools, message):
    method, params = message.get('method'), message.get('params', {})
    if not isinstance(params, dict):
        raise ProtocolError(-32602, 'MCP parameters must be an object')
    if method == 'initialize':
        version = params.get('protocolVersion')
        if (not isinstance(version, str) or not isinstance(params.get('capabilities'), dict)
                or not isinstance(params.get('clientInfo'), dict)):
            raise ProtocolError(-32602, 'Initialize requires protocolVersion, capabilities and clientInfo')
        return {'protocolVersion': version if version in PROTOCOLS else PROTOCOLS[-1],
            'capabilities': {'tools': {'listChanged': False}},
            'serverInfo': {'name': 'outline-original-images', 'version': '1'}}
    if method == 'ping':
        return {}
    if method == 'tools/list':
        return {'tools': [TOOL]}
    if method == 'tools/call':
        if params.get('name') != 'inspect' or set(params) - {'name', 'arguments', '_meta'}:
            raise ProtocolError(-32602, 'Unsupported original-image tool')
        try:
            return inspect(tools, params.get('arguments'))
        except Exception as error:
            return {'content': [{'type': 'text', 'text': 'Original image request failed: ' + str(error)[:500]}], 'isError': True}
    raise ProtocolError(-32601, 'Unsupported MCP method')


def error_response(identifier, code, message):
    return {'jsonrpc': '2.0', 'id': identifier, 'error': {'code': code, 'message': message[:500]}}


def responses(tools, stream):
    while True:
        line = stream.readline(MAX_REQUEST_BYTES + 1)
        if not line:
            return
        if len(line) > MAX_REQUEST_BYTES:
            while not line.endswith(b'\n'):
                line = stream.readline(MAX_REQUEST_BYTES + 1)
                if not line:
                    break
            yield error_response(None, -32600, 'MCP request exceeds allowed size')
            continue
        try:
            message = json.loads(line, parse_constant=lambda _: (_ for _ in ()).throw(ValueError('Invalid JSON number')))
        except (ValueError, UnicodeError, RecursionError):
            yield error_response(None, -32700, 'MCP request is invalid JSON')
            continue
        if (not isinstance(message, dict) or message.get('jsonrpc') != '2.0'
                or not isinstance(message.get('method'), str)):
            yield error_response(None, -32600, 'MCP request must use JSON-RPC 2.0 and a method')
            continue
        identifier = message.get('id')
        if (identifier is not None and (type(identifier) not in (int, float, str)
                or type(identifier) is float and not math.isfinite(identifier))):
            yield error_response(None, -32600, 'MCP request id is invalid')
            continue
        if 'id' not in message:
            continue
        try:
            yield {'jsonrpc': '2.0', 'id': identifier, 'result': dispatch(tools, message)}
        except ProtocolError as error:
            yield error_response(identifier, error.code, str(error))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--context', required=True)
    args = parser.parse_args()
    tools = DesktopTools(Path(args.context))
    for response in responses(tools, sys.stdin.buffer):
        print(json.dumps(response, ensure_ascii=False, allow_nan=False), flush=True)


if __name__ == '__main__':
    main()
