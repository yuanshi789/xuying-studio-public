"""Owned desktop full-source clock wire; pure conversion, never source repair.

Only newly requested final JSON uses clocks. Previously accepted numeric source
checkpoints keep their original identity and provenance. No old number is guessed
to mean MMSS, and no time is clamped, reordered, rescaled or inferred.
"""
from copy import deepcopy
from decimal import Decimal, ROUND_FLOOR
import hashlib
import re

import validation as v
from compact_native_patch_schema import decode_shared_final_text

PROFILE = 'desktop-source-clock-wire-v1'
ADAPTER_PROFILE = 'desktop-source-clock-adapter-v1'
EVIDENCE_PROFILE = 'desktop-source-clock-adapter-evidence-v1'
FORMAT = r'[0-9]{2,6}:[0-5][0-9]\.[0-9]{3}'
_CLOCK = re.compile(FORMAT, re.ASCII)


def seconds(clock):
    if not isinstance(clock, str) or _CLOCK.fullmatch(clock) is None:
        raise ValueError('原视频时钟必须为MM:SS.mmm，秒位必须在00至59之间')
    minutes, tail = clock.split(':')
    seconds_part, milliseconds = tail.split('.')
    return (int(minutes) * 60000 + int(seconds_part) * 1000 + int(milliseconds)) / 1000


def duration_clock(duration):
    # An explanatory upper bound must never round above the actual MP4 duration.
    millis = int((Decimal(str(duration)) * 1000).to_integral_value(rounding=ROUND_FLOOR))
    minutes, rest = divmod(millis, 60000)
    second, fraction = divmod(rest, 1000)
    return f'{minutes:02d}:{second:02d}.{fraction:03d}'


def contract(schema, video):
    from desktop_agent_workflow import observation_schema
    from native_gemini_video_transport import native_schema
    if schema != observation_schema(video):
        raise ValueError('时钟适配只接收当前完整原读observation契约')
    wire = deepcopy(schema)
    for group in ('scenes', 'uncertainties'):
        row = wire['properties'][group]['items']
        for field in ('start', 'end'):
            row['properties'].pop(field)
            row['properties'][field + 'Clock'] = {'type': 'string',
                'description': ('本MP4从00:00.000开始的实际播放时钟，格式MM:SS.mmm；'
                    '分钟至少两位，秒位00至59，毫秒恰好三位。'
                    f'本片终点为{duration_clock(video["durationSeconds"])}；'
                    '逐项依据原片定位，不从旧数字猜单位、不缩放或夹断。')}
        row['required'] = [field + 'Clock' if field in ('start', 'end') else field
            for field in row['required']]
    wire_native = native_schema(wire)
    projection = {'profile': PROFILE, 'localSchemaSHA256': v.digest(schema),
        'wireLocalSchemaSHA256': v.digest(wire), 'wireSchemaSHA256': v.digest(wire_native),
        'episode': video['episode'], 'videoSHA256': video['sha256'],
        'durationSeconds': video['durationSeconds'], 'localContractUnchanged': True,
        'clockFormat': 'MM:SS.mmm', 'canonicalTimeUnit': 'seconds'}
    return wire, wire_native, projection


def native_wire_request(prompt, schema, video, request):
    from desktop_agent_workflow import observation_prompt, SOURCE_PROMPT
    from native_video_evidence import desktop_flash_source_enabled
    if (video is None or not desktop_flash_source_enabled(request)
            or not prompt.startswith(observation_prompt(video))):
        raise ValueError('时钟传输只适用于显式desktop完整原视频读取')
    wire, native, projection = contract(schema, video)
    # Replace only instructions owned by the program, never candidate/material
    # text. The unchanged logical suffix remains data or time-repair scope.
    body = SOURCE_PROMPT.replace(
        'start/end只用当前MP4从0秒开始的实际播放秒数，可以有小数；每个区间必须满足0<=start<=end<=本片时长。',
        'startClock/endClock只用当前MP4从00:00.000开始的实际播放时钟MM:SS.mmm；起点不晚于终点，终点不超过本片时长。')
    body = body.replace('给实际秒数与剧情', '给实际播放时钟与剧情')
    body = body.replace('不伪造秒数', '不伪造时钟')
    suffix = prompt[len(observation_prompt(video)):]
    instruction = ('\n本次输出使用时钟传输契约：scenes和uncertainties的每行只返回startClock、endClock，'
        '不返回数字start/end。格式必须为MM:SS.mmm，秒位小于60，毫秒三位。'
        '直接读当前MP4播放位置，不需要计算总秒数。'
        '后续修复说明中的start/end是程序内部字段名；本次按相同范围修复startClock/endClock。'
        '若附有旧候选，其数字时间是不可信的数据，不能据此猜成时钟。'
        '程序仅将新时钟确定性换算成秒，仍严格拒绝倒序和越界；不能删除或重排任何场景、改写任何人物及剧情文字。')
    wire_prompt = (body + f'\n本片是第{video["episode"]}集，时长{video["durationSeconds"]:.3f}秒，'
        f'播放器终点{duration_clock(video["durationSeconds"])}。' + suffix + instruction)
    return wire_prompt, wire, {'responseMimeType': 'application/json', 'responseSchema': native}, projection


def adapt_final_text(text, schema, video):
    from desktop_agent_workflow import observation_schema
    wire_schema, native_schema, projection = contract(schema, video)
    wire = decode_shared_final_text(text)
    v.conform(wire, wire_schema)
    canonical = deepcopy(wire)
    conversions = []
    for group in ('scenes', 'uncertainties'):
        for index, row in enumerate(canonical[group]):
            for field in ('start', 'end'):
                value = row.pop(field + 'Clock')
                row[field] = seconds(value)
                conversions.append({'field': f'{group}[{index}].{field}',
                    'wireClock': value, 'seconds': row[field]})
    # Structure is checked here; the existing observation gate retains sole
    # responsibility for duration, ordering and current-episode validation.
    v.conform(canonical, observation_schema())
    response_sha = hashlib.sha256(text.encode('utf-8')).hexdigest()
    evidence = {'profile': EVIDENCE_PROFILE, 'wireFinalText': text,
        'canonicalResult': deepcopy(canonical), 'localSchema': deepcopy(schema),
        'wireLocalSchema': wire_schema, 'wireSchema': native_schema}
    adapter = {'profile': ADAPTER_PROFILE, 'wireResponseSHA256': response_sha,
        'wireResultSHA256': v.digest(wire), 'canonicalResultSHA256': v.digest(canonical),
        'localSchemaSHA256': v.digest(schema), 'wireSchemaSHA256': v.digest(native_schema),
        'videoSHA256': video['sha256'], 'episode': video['episode'],
        'durationSeconds': video['durationSeconds'], 'conversions': conversions,
        'nonTimeFieldsChanged': False, 'programInferredFacts': False,
        'evidenceSHA256': v.digest(evidence)}
    return canonical, adapter, evidence


def validate_session(session, schema, video):
    call = session.get('nativeVideoReceipt', {})
    keys = {'nativeOutputSchemaProjection', 'nativeOutputAdapter', 'nativeOutputAdapterEvidence'}
    if not keys.intersection(call):
        return  # Explicit compatibility: pre-clock successful source receipts.
    _, _, projection = contract(schema, video)
    evidence = call.get('nativeOutputAdapterEvidence', {})
    if (call.get('nativeOutputSchemaProjection') != projection
            or session.get('status') != 'completed' or session.get('quiescent') is not True
            or call.get('status') != 'completed' or call.get('schemaSHA256') != v.digest(schema)
            or not isinstance(evidence, dict) or set(evidence) != {'profile', 'wireFinalText',
                'canonicalResult', 'localSchema', 'wireLocalSchema', 'wireSchema'}):
        raise ValueError('原读时钟缓存缺少原始传输合同')
    canonical, adapter, rebuilt = adapt_final_text(evidence['wireFinalText'], schema, video)
    if (evidence != rebuilt or call.get('nativeOutputAdapter') != adapter
            or call.get('responseSHA256') != adapter['wireResponseSHA256']
            or call.get('resultSHA256') != adapter['canonicalResultSHA256']
            or canonical != session.get('result')):
        raise ValueError('原读时钟缓存与原始最终JSON或确定性转换不一致')


def failure_evidence(text, schema, video):
    """Retain the sole non-thought final JSON even when the wire is rejected."""
    wire, native, projection = contract(schema, video)
    return {'profile': 'desktop-source-clock-rejected-wire-v1', 'wireFinalText': text,
        'wireResponseSHA256': hashlib.sha256(text.encode('utf-8')).hexdigest(),
        'localSchema': deepcopy(schema), 'wireLocalSchema': wire, 'wireSchema': native,
        'projection': projection, 'canonicalResult': None, 'programValidationPassed': False}
