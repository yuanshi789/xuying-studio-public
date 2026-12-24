"""Actual completed author image events as source pointers, never judgments."""
from copy import deepcopy
import hashlib
from itertools import zip_longest
from pathlib import Path
import re

from compact_evidence import evidence_id
import validation as v

PROFILE = 'native-png-bounded32-source-provenance-v3'
AUTHOR_MODE = 'same_run_author_snapshot'
CURRENT_SOURCE_MODE = 'current_source_unverified_images'
PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'
MAX_INITIAL_NATIVE_BYTES = 32 * 1024 * 1024
NOTE_LOCATION_PROFILE = 'current-source-unverified-note-location-priority-v1'
_NOTE_FRAME_ID = re.compile(
    r'(?<![A-Za-z0-9_:])frame:[1-9][0-9]*:[a-f0-9]{16}:'
    r'(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?![A-Za-z0-9_.:])')


def _native_file(context, value):
    if not isinstance(value, str) or not value:
        raise ValueError('Native event path missing')
    path = Path(value)
    if not path.is_absolute():
        path = Path(context.run_dir) / path
    if path.is_symlink():
        raise ValueError('Native event symlink rejected')
    path = path.resolve(strict=True)
    if (path.suffix.lower() != '.png' or not path.is_file()
            or not any(path.is_relative_to(Path(root).resolve())
                       for root in (context.run_dir, context.source_root))):
        raise ValueError('Native event outside task PNG roots')
    with path.open('rb') as handle:
        if handle.read(8) != PNG_SIGNATURE:
            raise ValueError('Native event is not PNG bytes')
    return path


def observe_completed_png(context, item, activity):
    """Hash only at the actual completed tool notification, not later replay."""
    if item.get('error') or item.get('status') in {'failed', 'error'}:
        return
    try:
        path = _native_file(context, item.get('path') or item.get('imagePath'))
        activity['nativePNGObservation'] = {
            'profile': PROFILE, 'path': str(path),
            'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
    except (ValueError, OSError):
        # Absence of a pointer merely retains normal reviewer source access.
        # It never becomes a factual failure or a completed image receipt.
        return


def _key(workflow, record):
    return 'author-png-preload-' + v.digest({
        'profile': PROFILE, 'contentBinding': workflow.content_binding,
        'runId': getattr(workflow.ctx, 'run_id', None),
        'executionId': getattr(workflow.ctx, 'execution_id', None),
        'authorRecordSha256': record['sha256']})


def _same_run(workflow):
    return (getattr(workflow.ctx, 'previous_run_dir', None) is None
            and not workflow.input.get('resumeFromRunId')
            and not getattr(workflow.ctx, 'draft_source_run_id', None))


def snapshot(workflow, record, *, replay=False):
    """Called after normal author materialization, before any next batch."""
    from codex_rpc import CodexClient
    if (replay or not _same_run(workflow) or not callable(getattr(workflow.ctx, 'session', None))
            or not isinstance(workflow.client, CodexClient)
            or getattr(workflow.client, 'scope', None) != 'primary'
            or getattr(workflow.client, 'context', None) is not workflow.ctx
            or record.get('state') != 'validated_unreviewed_batch'
            or record.get('binding') != workflow.content_binding
            or record.get('jobId') != workflow.request['jobId']
            or record.get('inputFingerprint') != workflow.request['inputFingerprint']
            or record.get('runtimeFingerprint') != workflow.runtime_identity['runtimeFingerprint']
            or record.get('model') != workflow.request['model'] or record.get('effort') != workflow.request['effort']
            or record.get('sha256') != v.digest({k:x for k,x in record.items() if k != 'sha256'})
            or record.get('rawSha256') != v.digest(record.get('response'))):
        return
    state = workflow.ctx.session(workflow.AUTHOR_SESSION)
    if (state.get('status') != 'completed' or state.get('clientScope') != 'primary'
            or not state.get('threadId') or not state.get('turnId')
            or record['rawSha256'] != v.digest(state.get('result'))
            or state.get('sourceBatchBinding') != v.digest({'contentBinding': workflow.content_binding,
                'protocolVersion': record['protocolVersion'], 'episodes': record['episodes']})):
        return
    workflow.active()
    book = workflow.evidence()
    frames = {str(Path(path).resolve()): row for path, row in book.frames.items()
              if row['episode'] in record['episodes']}
    selected = {}
    for event in state.get('toolActivity', []):
        if (event.get('status') != 'completed' or event.get('type') not in {'imageView', 'inputImage'}
                or event.get('threadId') != state['threadId'] or event.get('turnId') != state['turnId']):
            continue
        observed = event.get('nativePNGObservation') if event['type'] == 'imageView' else {
            'path': event.get('path'), 'sha256': event.get('sha256'), 'profile': PROFILE}
        if not isinstance(observed, dict) or observed.get('profile') != PROFILE:
            continue
        try:
            path = _native_file(workflow.ctx, observed.get('path'))
            frame = frames.get(str(path))
            if (frame is None or frame['sha256'] != observed.get('sha256')
                    or frame['sha256'] != hashlib.sha256(path.read_bytes()).hexdigest()):
                continue
            source_id = evidence_id(frame)
            pointer = selected.setdefault(source_id, {'frameId': source_id, 'path': str(path),
                'sha256': frame['sha256'], 'episode': frame['episode'], 'timeSeconds': frame['timeSeconds'],
                'events': []})
            pointer['events'].append({k: deepcopy(event.get(k)) for k in
                ('type', 'itemId', 'status', 'threadId', 'turnId')})
        except (ValueError, OSError):
            continue
    saved = {'profile': PROFILE, 'classification': 'unverified_source_locations', 'mode': AUTHOR_MODE,
        'binding': workflow.content_binding, 'runId': getattr(workflow.ctx, 'run_id', None),
        'executionId': getattr(workflow.ctx, 'execution_id', None),
        'authorSession': workflow.AUTHOR_SESSION, 'authorRecordSha256': record['sha256'],
        'authorRawSha256': record['rawSha256'], 'episodes': list(record['episodes']),
        'physicalTurn': {k: deepcopy(state.get(k)) for k in
            ('clientScope', 'threadId', 'turnId', 'requestHash', 'attemptId', 'sourceBatchBinding')},
        'frames': sorted(selected.values(), key=lambda row: (row['episode'], row['timeSeconds'], row['frameId']))}
    saved['sha256'] = v.digest(saved)
    workflow.active()
    workflow.ctx.checkpoint(_key(workflow, record), saved)


def _bounded_initial(images, candidates, frame_times, *, priority_ids=()):
    """Keep the old inputs, then fill the widest source-time gaps that fit.

    Validated current source-location hints may be selected first; remaining
    slots use only source times and file sizes. This never filters the complete
    source snapshot/index or makes a judgment about story content.
    The pre-existing initial inputs are an immutable floor; if that floor is
    already above the allowance, no extra source image is appended.
    """
    output = list(images)
    try:
        used_bytes = sum(Path(path).stat().st_size for path in output)
        pending = [(path, seconds, frame_id, Path(path).stat().st_size)
                   for path, seconds, frame_id in candidates if path not in output]
    except OSError:
        return output
    if used_bytes >= MAX_INITIAL_NATIVE_BYTES:
        return output
    if used_bytes + sum(row[3] for row in pending) <= MAX_INITIAL_NATIVE_BYTES:
        return output + [row[0] for row in pending]
    anchors = [frame_times[str(Path(path).resolve())] for path in output
               if str(Path(path).resolve()) in frame_times]
    chosen = []
    by_id = {row[2]: row for row in pending}
    for identifier in priority_ids:
        selected = by_id.pop(identifier, None)
        if selected is None or used_bytes + selected[3] > MAX_INITIAL_NATIVE_BYTES:
            continue
        pending.remove(selected)
        chosen.append(selected)
        used_bytes += selected[3]
        anchors.append(selected[1])
    while pending:
        fitting = [row for row in pending if used_bytes + row[3] <= MAX_INITIAL_NATIVE_BYTES]
        if not fitting:
            break
        if anchors:
            selected = max(fitting, key=lambda row:
                (min(abs(row[1] - point) for point in anchors), -row[1], row[2]))
        else:
            selected = min(fitting, key=lambda row: (row[1], row[2]))
        pending.remove(selected)
        chosen.append(selected)
        used_bytes += selected[3]
        anchors.append(selected[1])
    # Retain original initial order and append the chosen originals in source
    # time order. A later tool read can still access every unchosen source.
    return output + [row[0] for row in sorted(chosen, key=lambda row: (row[1], row[2]))]


def _note_location_priority(workflow, episode, index):
    """Only current source IDs are eligible; note wording grants no authority.

    Round-robin locations across notes before considering another location
    from the same note. Unknown IDs remain ordinary unresolved note text.
    """
    sources = getattr(workflow, '_note_sources', {})
    notes = sources.get(episode, []) if isinstance(sources, dict) else []
    if not isinstance(notes, list) or any(not isinstance(note, str) for note in notes):
        return [], None
    eligible = {row['frameId'] for row in index}
    groups = [_NOTE_FRAME_ID.findall(note) for note in notes]
    identifiers, seen = [], set()
    for group in zip_longest(*groups):
        for identifier in group:
            if identifier in eligible and identifier not in seen:
                identifiers.append(identifier)
                seen.add(identifier)
    return identifiers, v.digest(notes)


def _selection_receipt(workflow, episode, mode, index, images, *, author_snapshot=None, source_index_sha=None,
                       note_priority=None):
    """Source attachment metadata only; never a reviewer pass or author claim."""
    value = {'profile': PROFILE, 'classification': 'unverified_source_image_selection', 'mode': mode,
        'binding': workflow.content_binding, 'runId': getattr(workflow.ctx, 'run_id', None),
        'executionId': getattr(workflow.ctx, 'execution_id', None), 'jobId': workflow.request['jobId'],
        'inputFingerprint': workflow.request['inputFingerprint'],
        'runtimeFingerprint': workflow.runtime_identity['runtimeFingerprint'], 'episode': episode,
        'completeSourceIndex': index, 'completeSourceIndexSHA256': v.digest(index),
        'originalSourceIndexFileSHA256': source_index_sha, 'limitBytes': MAX_INITIAL_NATIVE_BYTES,
        'selectedImages': [{'file': path, 'sha256': hashlib.sha256(Path(path).read_bytes()).hexdigest(),
                            'sizeBytes': Path(path).stat().st_size} for path in images]}
    value['selectedFileBytes'] = sum(row['sizeBytes'] for row in value['selectedImages'])
    if mode == AUTHOR_MODE:
        value['authorSnapshotSHA256'] = author_snapshot['sha256']
        value['authorPhysicalTurn'] = deepcopy(author_snapshot['physicalTurn'])
    if note_priority is not None:
        value['noteLocationPriority'] = note_priority
    value['sha256'] = v.digest(value)
    workflow.ctx.checkpoint('native-preload-selection-' + v.digest({
        'profile': PROFILE, 'runId': value['runId'], 'executionId': value['executionId'],
        'episode': episode, 'mode': mode, 'binding': value['binding'],
        'completeSourceIndexSHA256': value['completeSourceIndexSHA256']}), value)


def append_current_source(workflow, episode, images):
    """Preload freshly verified current originals, without any author history.

    Imported pending prose grants no source authority. The current automatic
    projection, current raw video and current EvidenceBook must agree first;
    old-run paths/snapshots/author conclusions cannot enter this mode.
    """
    output = list(images)
    if (workflow.request.get('originalDesktopDenseAuto') is not True
            or workflow.request.get('originalDesktopPromptCompact') is not True):
        return output
    projected = getattr(workflow, 'desktop_sources', {}).get(episode)
    if (not isinstance(projected, dict) or projected.get('episode') != episode
            or projected.get('profile') != 'original-desktop-dense-auto-v1'
            or not isinstance(projected.get('frames'), list) or not projected['frames']
            or not isinstance(projected.get('sourceGeneration'), dict)
            or projected['sourceGeneration'].get('automatic') is not True
            or not isinstance(projected.get('authorizedSource'), dict)):
        return output
    video = next((row for row in workflow.manifest.get('videos', []) if row.get('episode') == episode), None)
    if video is None:
        return output
    try:
        actual_source = projected['authorizedSource']
        video_path = Path(video['path']).resolve(strict=True)
        if (Path(actual_source['path']).resolve(strict=True) != video_path
                or actual_source['sha256'] != video['sha256']
                or video_path.stat().st_size != actual_source['sizeBytes']
                or video_path.stat().st_mtime_ns != actual_source['mtimeNS']
                or hashlib.sha256(video_path.read_bytes()).hexdigest() != video['sha256']):
            return output
        book = workflow.evidence()
        index, candidates, frame_times, seen = [], [], {}, set()
        for row in projected['frames']:
            workflow.active()
            if not isinstance(row, dict) or row.get('kind') != 'frame' or row.get('episode') != episode:
                return output
            path = _native_file(workflow.ctx, row.get('file'))
            # Native projection copies are under this execution's run tree.
            # source_root access alone never admits an old-run image pointer.
            if not path.is_relative_to(Path(workflow.run_dir).resolve()):
                return output
            frame = book.frames.get(str(path))
            if (frame is None or frame.get('videoSha256') != video['sha256']
                    or row.get('videoSha256') != video['sha256']
                    or any(frame.get(key) != row.get(key) for key in ('file', 'sha256', 'episode', 'timeSeconds'))
                    or row.get('evidenceId') != evidence_id(frame)
                    or row['sha256'] != hashlib.sha256(path.read_bytes()).hexdigest()
                    or row['evidenceId'] in seen):
                return output
            seen.add(row['evidenceId'])
            pointer = {'frameId': row['evidenceId'], 'path': str(path), 'sha256': row['sha256'],
                       'episode': episode, 'timeSeconds': row['timeSeconds']}
            index.append(pointer)
            candidates.append((str(path), row['timeSeconds'], row['evidenceId']))
            frame_times[str(path)] = row['timeSeconds']
        priority_ids, notes_sha = _note_location_priority(workflow, episode, index)
        selected = _bounded_initial(output, candidates, frame_times, priority_ids=priority_ids)
        selected_paths = set(selected)
        note_priority = {'profile': NOTE_LOCATION_PROFILE,
            'classification': 'unverified_source_location_hints', 'notesSHA256': notes_sha,
            'matchedFrameIds': priority_ids,
            'selectedFrameIds': [row['frameId'] for row in index
                if row['frameId'] in priority_ids and row['path'] in selected_paths]}
        _selection_receipt(workflow, episode, CURRENT_SOURCE_MODE, index, selected,
                           source_index_sha=projected['indexFileSHA256'], note_priority=note_priority)
        return selected
    except (KeyError, TypeError, ValueError, OSError):
        return output


def append_initial(workflow, episode, images):
    """Append validated source bytes; original initial images always survive."""
    output = list(images)
    if not _same_run(workflow):
        return append_current_source(workflow, episode, output)
    records = workflow.joint_runtime.journal_state()['records']
    record = next((row for row in reversed(records)
        if row.get('state') == 'validated_unreviewed_batch' and episode in row['episodes']
        and episode not in row['invalidatedEpisodes']), None)
    if record is None:
        return append_current_source(workflow, episode, output)
    saved = workflow.ctx.load_checkpoint(_key(workflow, record))
    if saved is None:
        return append_current_source(workflow, episode, output)
    if (not isinstance(saved, dict) or saved.get('profile') != PROFILE
            or saved.get('classification') != 'unverified_source_locations'
            or saved.get('mode') != AUTHOR_MODE
            or saved.get('binding') != workflow.content_binding
            or saved.get('runId') != getattr(workflow.ctx, 'run_id', None)
            or saved.get('executionId') != getattr(workflow.ctx, 'execution_id', None)
            or saved.get('authorSession') != workflow.AUTHOR_SESSION
            or saved.get('authorRecordSha256') != record['sha256']
            or saved.get('authorRawSha256') != record['rawSha256']
            or saved.get('episodes') != record['episodes']
            or not isinstance(saved.get('frames'), list)
            or not isinstance(saved.get('physicalTurn'), dict)
            or saved['physicalTurn'].get('clientScope') != 'primary'
            or not saved['physicalTurn'].get('threadId') or not saved['physicalTurn'].get('turnId')
            or saved['physicalTurn'].get('sourceBatchBinding') != v.digest({
                'contentBinding': workflow.content_binding,
                'protocolVersion': record['protocolVersion'], 'episodes': record['episodes']})
            or saved.get('sha256') != v.digest({k:x for k,x in saved.items() if k != 'sha256'})):
        return output
    frames = {evidence_id(row): row for row in workflow.evidence().frames.values() if row['episode'] == episode}
    candidates = []
    valid_index = []
    selected_paths = set(output)
    for pointer in saved['frames']:
        if (not isinstance(pointer, dict) or pointer.get('episode') != episode
                or not isinstance(pointer.get('frameId'), str)):
            continue
        if (not isinstance(pointer.get('events'), list) or not pointer['events']
                or any(not isinstance(event, dict) or event.get('status') != 'completed'
                or event.get('type') not in {'imageView', 'inputImage'}
                or event.get('threadId') != saved['physicalTurn']['threadId']
                or event.get('turnId') != saved['physicalTurn']['turnId'] for event in pointer['events'])):
            continue
        frame = frames.get(pointer.get('frameId'))
        try:
            path = _native_file(workflow.ctx, pointer.get('path'))
            if (frame is None or str(Path(frame['file']).resolve()) != str(path)
                    or any(pointer.get(k) != frame[k] for k in ('sha256', 'episode', 'timeSeconds'))
                    or pointer.get('sha256') != hashlib.sha256(path.read_bytes()).hexdigest()):
                continue
        except (ValueError, OSError):
            continue
        valid_index.append({'frameId': pointer['frameId'], 'path': str(path), 'sha256': frame['sha256'],
                            'episode': episode, 'timeSeconds': frame['timeSeconds']})
        if str(path) not in selected_paths:
            candidates.append((str(path), frame['timeSeconds'], pointer['frameId']))
            selected_paths.add(str(path))
    frame_times = {str(Path(row['file']).resolve()): row['timeSeconds'] for row in frames.values()}
    selected = _bounded_initial(output, candidates, frame_times)
    _selection_receipt(workflow, episode, AUTHOR_MODE, valid_index, selected, author_snapshot=saved)
    return selected
