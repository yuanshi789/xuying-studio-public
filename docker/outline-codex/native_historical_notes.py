"""Read-only, note-only continuation; never import a prior body or approval."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re

from native_observation_import import _read_regular
import native_video_evidence as native
import validation as v

FIELD = 'nativeHistoricalNoteImports'
PROFILE = 'native-video-historical-notes-capture-v1'
DECLARATION_FIELDS = {'episode', 'path', 'sha256', 'fromRunId', 'fromExecutionId',
    'fromInputFingerprint', 'fromRuntimeFingerprint', 'fromContentBinding', 'fromCheckpointKey'}
BINDING_FIELDS = {'runId', 'executionId', 'jobId', 'inputFingerprint', 'runtimeFingerprint', 'contentBinding'}


def require(value, message):
    if not value:
        raise ValueError(message)


def normalize_declarations(request, source_root):
    data = request.get('input', {})
    if FIELD not in data:
        return
    require(request.get('originalNativeAllGemini') is True and native.enabled(request),
        '历史备注仅允许显式全Gemini原文模式')
    rows, expected = data[FIELD], data.get('expectedEpisodes')
    require(isinstance(rows, list) and rows and isinstance(expected, list), '历史备注需明确非空来源')
    from run_store import source_path
    seen = set()
    for row in rows:
        require(isinstance(row, dict) and set(row) == DECLARATION_FIELDS, '历史备注声明缺字段或包含未知字段')
        ep = row['episode']
        require(type(ep) is int and ep in expected, '历史备注集号不属于本次原片')
        require(re.fullmatch(r'[a-f0-9]{32}', str(row['fromRunId'])) is not None
            and isinstance(row['fromExecutionId'], str) and row['fromExecutionId'].strip(), '历史备注原运行身份无效')
        for key in ('sha256', 'fromInputFingerprint', 'fromRuntimeFingerprint', 'fromContentBinding'):
            require(re.fullmatch(r'[a-f0-9]{64}', str(row[key])) is not None, '历史备注SHA声明无效')
        from native_body_import import R26_RUN, R26_RUNTIME
        if row['fromRuntimeFingerprint'] == R26_RUNTIME:
            require(row['fromRunId'] == R26_RUN
                and re.fullmatch(r'native-stage-[a-f0-9]{64}', str(row['fromCheckpointKey'])),
                'R26历史备注只能取明确完成作者的真实stage检查点')
        else:
            require(row['fromCheckpointKey'] == f'native-pending-{ep}', '历史备注只能取同集真实pending检查点')
        row['path'] = source_path(row['path'], Path(source_root))
        identity = (ep, row['fromRunId'], row['fromExecutionId'], row['fromCheckpointKey'])
        require(identity not in seen, '历史备注来源重复')
        seen.add(identity)


def load_notes(context, video, new_binding):
    data = context.request['input']
    if FIELD not in data:
        return [], []
    checked = deepcopy(context.request)
    normalize_declarations(checked, context.source_root)
    root, notes, receipts = Path(context.source_root).resolve(), [], []
    for row in data[FIELD]:
        if row['episode'] != video['episode']:
            continue
        require(row in checked['input'][FIELD], '历史备注路径未经准入标准化')
        context.require_active()
        path = root / row['path']
        require(path.resolve().is_relative_to(root) and not any(p.is_symlink()
            for p in (path, *path.parents) if p.is_relative_to(root)), '历史备注来源越界或符号链接')
        raw = _read_regular(path)
        require(hashlib.sha256(raw).hexdigest() == row['sha256'], '历史备注捕获原字节已改变')
        capture = json.loads(raw)
        from native_body_import import R26_RUNTIME, read_r26_capture
        if row['fromRuntimeFingerprint'] == R26_RUNTIME:
            require(capture.get('profile') == 'native-video-unreviewed-gemini-body-capture-v1',
                'R26历史备注必须保原作者stage/session/全部来源原值')
            declaration = {**row, 'fromSession': capture['authorSession']['name']}
            unused_body, original_notes, body_evidence = read_r26_capture(context, declaration, video,
                new_binding, require_lengths=False)
            receipt = {'profile': PROFILE, 'classification': 'historical_notes_only_not_facts',
                'episode': video['episode'], 'sourceRef': row['path'], 'captureFileSHA256': row['sha256'],
                'originalBinding': body_evidence['originalBinding'], 'currentBinding': deepcopy(new_binding),
                'video': native.video_binding(video), 'sourceCheckpointSHA256': v.digest(capture['authorCheckpoint']),
                'sourceWriterSessionSHA256': body_evidence['sourceWriterSessionSHA256'],
                'sourceHistoricalNotesCheckpointSHA256': v.digest(capture['historicalNotesCheckpoint']),
                'notesSHA256': v.digest(original_notes), 'noteCount': len(original_notes),
                'bodyImported': False, 'approvalImported': False, 'modelCallAdded': False}
            receipt['sha256'] = v.digest(receipt)
            notes.extend(original_notes); receipts.append(receipt)
            continue
        require(isinstance(capture, dict) and set(capture) == {'profile', 'origin', 'video', 'pendingCheckpoint'}
            and capture['profile'] == PROFILE, '历史备注捕获包字段无效')
        origin = capture['origin']
        binding = {'runId': row['fromRunId'], 'executionId': row['fromExecutionId'],
            'jobId': context.request['jobId'], 'inputFingerprint': row['fromInputFingerprint'],
            'runtimeFingerprint': row['fromRuntimeFingerprint'], 'contentBinding': row['fromContentBinding']}
        require(isinstance(origin, dict) and set(origin) == BINDING_FIELDS | {'status', 'quiescent'}
            and all(origin[key] == value for key, value in binding.items())
            and origin['status'] in {'stopped', 'needs_review', 'failed', 'completed'}
            and origin['quiescent'] is True, '历史备注不是同job已静止真实运行')
        require(capture['video'] == native.video_binding(video), '历史备注原MP4绑定不同')
        checkpoint = capture['pendingCheckpoint']
        require(isinstance(checkpoint, dict) and set(checkpoint) == {'key', 'value'}
            and checkpoint['key'] == row['fromCheckpointKey'], '历史备注检查点身份不同')
        pending = checkpoint['value']
        require(isinstance(pending, dict) and pending.get('binding') == binding['contentBinding']
            and pending.get('episode') == video['episode']
            and pending.get('profile') in {'native-gemini-video-gpt-body-v1', 'native-gemini-original-video-body-v1'}
            and pending.get('bodySha256') == v.digest(pending.get('body')),
            '历史备注缺原始正文摘要绑定；正文不会作为本轮剧情输入')
        original_notes = pending.get('authorNotes')
        require(isinstance(original_notes, list) and all(isinstance(note, str) for note in original_notes),
            '历史备注须保留原authorNotes全部字符串')
        notes.extend(original_notes)
        receipt = {'profile': PROFILE, 'classification': 'historical_notes_only_not_facts',
            'episode': video['episode'], 'sourceRef': row['path'], 'captureFileSHA256': row['sha256'],
            'originalBinding': binding, 'currentBinding': deepcopy(new_binding), 'video': native.video_binding(video),
            'sourceCheckpointSHA256': v.digest(checkpoint), 'notesSHA256': v.digest(original_notes),
            'noteCount': len(original_notes), 'bodyImported': False, 'approvalImported': False,
            'modelCallAdded': False}
        receipt['sha256'] = v.digest(receipt)
        receipts.append(receipt)
    return list(dict.fromkeys(notes)), receipts
