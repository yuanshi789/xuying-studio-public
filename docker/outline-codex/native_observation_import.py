"""Reuse explicitly declared original-MP4 observations as unreviewed material.

Never rebind the old packet/call, convert timestamps, import body approvals,
or dispatch a model request. Fresh current-body audits still include the MP4.
"""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile

import native_video_evidence as native
import validation as v

FIELD = 'nativeObservationImports'
PROFILE = 'native-video-unreviewed-import-v1'
DECLARATION_FIELDS = {'episode', 'path', 'sha256', 'fromRunId', 'fromInputFingerprint',
                      'fromRuntimeFingerprint', 'fromContentBinding', 'fromNativeCallId', 'sourceCodeSHA256'}


def _require(valid, message):
    if not valid:
        raise v.InvalidOutput(message)


def normalize_declarations(request, source_root):
    data = request.get('input')
    if not isinstance(data, dict) or FIELD not in data:
        return
    _require(native.enabled(request) is True and request.get('kind') == 'original',
             '原视频观察复用只允许显式原文视频模式')
    rows = data[FIELD]
    expected = data.get('expectedEpisodes')
    _require(isinstance(rows, list) and rows and isinstance(expected, list), '原视频观察复用声明须是完整非空清单')
    from run_store import source_path
    for row in rows:
        _require(isinstance(row, dict) and set(row) == DECLARATION_FIELDS, '原视频观察复用声明字段不完整或含额外审批字段')
        _require(type(row['episode']) is int and row['episode'] > 0, '原视频复用集号无效')
        _require(re.fullmatch(r'[a-f0-9]{32}', str(row['fromRunId'])) is not None, '原视频观察来源runId无效')
        _require(isinstance(row['fromNativeCallId'], str) and re.fullmatch(r'[A-Za-z0-9_-]{1,128}', row['fromNativeCallId']), '原视频观察来源callId无效')
        for field in ('sha256', 'fromInputFingerprint', 'fromRuntimeFingerprint', 'fromContentBinding', 'sourceCodeSHA256'):
            _require(isinstance(row[field], str) and re.fullmatch(r'[a-f0-9]{64}', row[field]), '原视频观察来源SHA绑定无效')
        row['path'] = source_path(row['path'], Path(source_root))
    _require(sorted(row['episode'] for row in rows) == expected
             and len({row['episode'] for row in rows}) == len(rows), '原视频复用声明必须且仅覆盖本次全部剧集')
    _require(len({tuple(row[field] for field in ('fromRunId', 'fromInputFingerprint', 'fromRuntimeFingerprint', 'fromContentBinding', 'sourceCodeSHA256'))
                  for row in rows}) == 1, '原视频观察复用来源运行须一致')


def _read_regular(path):
    path = Path(path)
    before = path.lstat()
    _require(stat.S_ISREG(before.st_mode), '原视频观察来源须是普通文件')
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        opened = os.fstat(descriptor)
        _require((opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns)
                 == (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns), '原视频观察文件读取前已改变')
        with os.fdopen(descriptor, 'rb', closefd=False) as handle:
            data = handle.read()
        after = path.lstat()
        _require((after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
                 == (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns), '原视频观察文件读取时已改变')
        return data
    finally:
        os.close(descriptor)


def import_source_registry(context, video, new_binding):
    """Return a preserved old registry, or None only when no imports declared."""
    data = context.request['input']
    if FIELD not in data:
        return None
    checked_request = deepcopy(context.request)
    normalize_declarations(checked_request, context.source_root)
    context.require_active()
    rows = [row for row in data[FIELD] if row['episode'] == video['episode']]
    _require(len(rows) == 1, '本集声明缺失，禁止付费重新取证回退')
    declaration = rows[0]
    _require(declaration == next(row for row in checked_request['input'][FIELD]
                               if row['episode'] == video['episode']), '原视频复用路径须在准入时标准化')
    source_root = Path(context.source_root).resolve()
    source = source_root / declaration['path']
    _require(source.resolve().is_relative_to(source_root), '原视频复用文件脱离只读source根')
    _require(not any(parent.is_symlink() for parent in (source, *source.parents)
                     if parent.is_relative_to(source_root)), '原视频复用路径不能经过符号链接')
    raw_bytes = _read_regular(source)
    file_sha = hashlib.sha256(raw_bytes).hexdigest()
    _require(file_sha == declaration['sha256'], '原视频观察来源原字节SHA已改变')
    packet = json.loads(raw_bytes)
    old_binding = packet.get('binding', {})
    expected = {'runId': declaration['fromRunId'], 'jobId': context.request['jobId'],
                'inputFingerprint': declaration['fromInputFingerprint'],
                'runtimeFingerprint': declaration['fromRuntimeFingerprint'],
                'contentBinding': declaration['fromContentBinding']}
    _require(set(old_binding) == {'runId', 'executionId', 'jobId', 'inputFingerprint', 'runtimeFingerprint', 'contentBinding'}
             and all(old_binding.get(key) == value for key, value in expected.items())
             and isinstance(old_binding['executionId'], str) and old_binding['executionId'], '原视频观察旧运行绑定不匹配')
    _require(packet.get('sourceCodeSHA256') == declaration['sourceCodeSHA256']
             and packet.get('nativeCall', {}).get('callId') == declaration['fromNativeCallId'], '原视频观察程序或真实callId绑定不匹配')
    _require(packet.get('video') == native.video_binding(video), '原视频观察与本集实际MP4 SHA/字节/时长不一致')
    _require(isinstance(new_binding, dict) and new_binding.get('runId') == context.run_id
             and new_binding.get('executionId') == context.execution_id
             and new_binding.get('jobId') == context.request['jobId']
             and new_binding.get('runtimeFingerprint') == context.runtime_identity['runtimeFingerprint']
             and new_binding.get('inputFingerprint') == context.request['inputFingerprint']
             and re.fullmatch(r'[a-f0-9]{64}', str(new_binding.get('contentBinding', ''))), '原视频观察导入缺当前独立运行绑定')
    receipt = {'profile': PROFILE, 'classification': 'unreviewed_original_video_observations',
               'episode': video['episode'], 'sourcePacketFileSHA256': file_sha,
               'sourcePacketSHA256': packet['sha256'], 'sourceRef': declaration['path'],
               'originalBinding': deepcopy(old_binding), 'currentBinding': deepcopy(new_binding),
               'originalNativeCallId': packet['nativeCall']['callId'],
               'sourceCodeSHA256': packet['sourceCodeSHA256'],
               'importerCodeSHA256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
               'video': native.video_binding(video), 'factPass': False,
               'approvalImported': False, 'modelCallAdded': False}
    receipt['sha256'] = v.digest(receipt)
    # Old packet remains unchanged. A separately validated import receipt binds
    # only the fresh current-body audit; it never confers source approval.
    native.NativeVideoRegistry(packet, source, Path(video['path']),
        current_import_binding=new_binding, import_receipt=receipt)
    target = Path(context.run_dir) / 'native-video' / ('source-' + str(video['episode']) + '.json')
    target.parent.mkdir(exist_ok=True)
    _require(not target.is_symlink(), '原视频观察目标不能是符号链接')
    context.require_active()
    if target.exists():
        _require(_read_regular(target) == raw_bytes, '现有原视频观察不能被覆盖')
    else:
        descriptor, temporary = tempfile.mkstemp(prefix='.source-import-', dir=target.parent)
        try:
            with os.fdopen(descriptor, 'wb') as handle:
                handle.write(raw_bytes)
                handle.flush()
                os.fsync(handle.fileno())
            context.require_active()
            try:
                os.link(temporary, target)
            except FileExistsError:
                _require(_read_regular(target) == raw_bytes, '并发原视频观察不能被覆盖')
        finally:
            Path(temporary).unlink()
    registry = native.NativeVideoRegistry(packet, target, Path(video['path']),
        current_import_binding=new_binding, import_receipt=receipt)
    key = 'native-source-import-' + str(video['episode']) + '-' + v.digest(new_binding)
    existing = context.load_checkpoint(key)
    _require(existing is None or existing == receipt, '原视频观察导入检查点已改变')
    context.checkpoint(key, receipt)
    return registry
