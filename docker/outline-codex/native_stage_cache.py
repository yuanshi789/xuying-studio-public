"""Reuse immutable native raw only; always rerun the current source validators.

A retained source/cast result is never a new HTTP request, a fact approval, or
an imported repaired packet. Exact input/media/role/prompt/schema ties the raw
to the original complete natural-response session. Historical calls stay old.
"""
from copy import deepcopy
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import re
import threading

import native_video_evidence as native
import validation as v
from compact_native_patch_schema import validate_shared_session
from run_store import RunnerError

PROFILE = 'same-input-native-raw-cache-v1'
CONTRACT_PROFILE = 'native-read-contract-v1'
NATIVE_TRANSPORT_PROFILE = 'native-gemini-original-video-v1'
NATIVE_PIXEL_TRANSPORT_PROFILE = 'native-gemini-original-video-pixel-evidence-v1'
SESSION_FIELDS = ('executionId', 'profile', 'transport', 'status', 'quiescent',
    'attemptId', 'requestHash', 'startedAt', 'completedAt', 'durationSeconds',
    'observedDurationSeconds', 'cumulativeDurationSeconds', 'cumulativeDurationComplete',
    'httpRequests', 'result', 'nativeVideoReceipt', 'turnMetrics', 'responseDiagnostics')
PIXEL_SESSION_FIELDS = ('sourcePixelEvidenceBinding', 'sourcePixelEvidence', 'inputImages', 'localFramesExtracted')
_SHA = re.compile(r'[a-f0-9]{64}')


def safe_session(session, *, include_result=True):
    fields = SESSION_FIELDS + (PIXEL_SESSION_FIELDS if session.get('profile') == NATIVE_PIXEL_TRANSPORT_PROFILE else ())
    keys = fields if include_result else tuple(k for k in fields if k not in ('result',))
    return {key: deepcopy(session[key]) for key in keys if key in session}


def _number(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _sha(value):
    return isinstance(value, str) and _SHA.fullmatch(value) is not None


def _seconds(session):
    value = session.get('cumulativeDurationSeconds')
    return float(value) if _number(value) else 0.


def _elapsed(state):
    try:
        return max(0., (datetime.fromisoformat(state['updatedAt']) - datetime.fromisoformat(state['createdAt'])).total_seconds())
    except (KeyError, ValueError, TypeError):
        return None


def contract(request, video, prompt, schema, *, source_pixel_binding=None):
    result = {'profile': CONTRACT_PROFILE, 'jobId': request['jobId'],
        'inputFingerprint': request['inputFingerprint'], 'inputSha256': v.digest(request['input']),
        'video': native.video_binding(video), 'model': native.SOURCE_MODEL,
        'effort': native.SOURCE_EFFORT, 'provider': native.PROVIDER,
        'nativeVideoMediaProfile': native.native_media_profile(request),
        'nativeVideoMediaRequestedParameters': native.native_media_requested_parameters(request),
        'networkRoute': request.get('nativeGatewayTransportRoute'),
        'promptSHA256': hashlib.sha256(prompt.encode('utf-8')).hexdigest(),
        'schemaSHA256': v.digest(schema)}
    if source_pixel_binding is not None:
        import source_pixel_evidence as pixel
        binding = pixel.validate_binding(source_pixel_binding)
        if (binding['sourceVideoSHA256'] != video['sha256']
                or binding['helperSources'] != pixel.helper_sources()):
            raise ValueError('pixel cache current video/helper binding differs')
        result['sourcePixelEvidenceBinding'] = binding
    return result


def _valid_pixel_session(session, call, binding, prompt, schema, video):
    import source_pixel_evidence as pixel
    if (session.get('sourcePixelEvidenceBinding') != binding
            or call.get('sourcePixelEvidenceBinding') != binding):
        raise ValueError('pixel cache call/session binding differs')
    for row in (session, call):
        if (type(row.get('inputImages')) is not int or type(row.get('localFramesExtracted')) is not int
                or row.get('inputImages') != binding['inputImages']
                or row.get('localFramesExtracted') != binding['localFramesExtracted']):
            raise ValueError('pixel cache actual counts differ')
        receipt = pixel.validate_receipt(row['sourcePixelEvidence'], prompt=prompt, schema=schema, video=video)
        if receipt['binding'] != binding:
            raise ValueError('pixel cache receipt binding differs')
    if session['sourcePixelEvidence'] != call['sourcePixelEvidence']:
        raise ValueError('pixel cache original receipts differ')
    metrics = session.get('turnMetrics')
    if not isinstance(metrics, list) or len(metrics) != 1:
        raise ValueError('pixel cache single HTTP timing missing')
    if (not isinstance(metrics[0], dict) or type(metrics[0].get('inputImages')) is not int
            or type(metrics[0].get('localFramesExtracted')) is not int
            or type(metrics[0].get('httpRequests')) is not int
            or metrics[0].get('inputImages') != binding['inputImages']
            or metrics[0].get('localFramesExtracted') != binding['localFramesExtracted']
            or metrics[0].get('httpRequests') != 1
            or metrics[0].get('sourcePixelEvidenceBinding') != binding
            or metrics[0].get('nativeVideoReceipt') != session.get('nativeVideoReceipt')):
        raise ValueError('pixel cache HTTP timing counts differ')


def _same_input(previous, current):
    return (previous.get('jobId') == current['jobId']
        and previous.get('kind') == current['kind'] == 'original'
        and previous.get('originalNativeOnePass') is True
        and previous.get('inputFingerprint') == current['inputFingerprint']
        and v.digest(previous.get('input')) == v.digest(current['input'])
        and all(previous.get(key) == current.get(key) for key in
            ('nativeSourceModel', 'nativeSourceEffort', 'nativeVideoMediaProfile', 'nativeGatewayTransportRoute')))


def _historical_control(store, directory):
    """Read an existing atomic sidecar only; never migrate historical state.

    RunStore.get_control() may lazily decode and rewrite state when the sidecar
    is missing or stale. A history cache must instead fail closed so neither
    full decoding nor repair writes can occur while holding the global lock.
    """
    path, state_path = directory / 'control.json', directory / 'state.json'
    if path.is_symlink() or state_path.is_symlink():
        raise ValueError('historical state/control symlink')
    value = json.loads(path.read_bytes())
    if (not isinstance(value, dict) or value.get('_projectionVersion') != 1 or
            value.get('_stateSignature') != store._state_signature(state_path)):
        raise ValueError('historical control missing or stale')
    if (not isinstance(value.get('runId'), str) or not re.fullmatch(r'[a-f0-9]{32}', value['runId']) or
            value['runId'] != directory.name or not isinstance(value.get('jobId'), str) or
            not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', value['jobId']) or
            type(value.get('revision')) is not int or value['revision'] < 0 or
            not _sha(value.get('inputFingerprint')) or not _sha(value.get('runtimeFingerprint')) or
            not _sha(value.get('sourceManifestSHA256')) or
            not isinstance(value.get('executionId'), str) or
            not re.fullmatch(r'[a-f0-9]{32}', value['executionId']) or
            value.get('runtimeVersion') != 'codex-outline-v1' or value.get('kind') != 'original' or
            type(value.get('modelCalls')) is not int or value['modelCalls'] < 0 or
            value.get('quiescent') is not True or
            value.get('status') not in ('completed', 'needs_review', 'failed', 'stopped') or
            type(value.get('ownedProcessCount')) is not int or value['ownedProcessCount'] != 0):
        raise ValueError('historical control identity incomplete')
    for key in ('createdAt', 'updatedAt'):
        if not isinstance(value.get(key), str):
            raise ValueError('historical control time incomplete')
        datetime.fromisoformat(value[key])
    return value


def _state_control_lease_receipt(decoded, control):
    """Accept only the old control-only lease timestamp, never changed source state.

    The caller has already witnessed the original atomic state signature and
    terminal control before/after reading. Every other persisted identity or
    optional control field must agree. Natural sessions and exact source/text
    contracts are still validated by their unchanged downstream checks.
    """
    identity = ('runId', 'jobId', 'revision', 'inputFingerprint', 'kind',
        'status', 'quiescent', 'executionId', 'modelCalls', 'createdAt',
        'runtimeFingerprint', 'runtimeVersion', 'sourceManifestSHA256')
    optional = ('progress', 'stopRequested', 'budgetSeconds', 'maxModelCalls',
        'threadId', 'turnId')
    for key in identity:
        if key not in decoded or key not in control or decoded[key] != control[key]:
            raise ValueError('state-control identity changed')
    for key in optional:
        if (key in decoded or key in control) and (
                key not in decoded or key not in control or decoded[key] != control[key]):
            raise ValueError('optional state-control identity changed')
    if 'updatedAt' not in decoded or 'updatedAt' not in control:
        raise ValueError('state-control timestamp missing')
    if decoded['updatedAt'] == control['updatedAt']:
        return None
    if (control.get('_ownerOverride') is not True
            or not _sha(control.get('_ownerTokenHash'))
            or decoded.get('quiescent') is not True
            or control.get('ownedProcessCount') != 0
            or control.get('status') not in ('completed', 'needs_review', 'failed', 'stopped')
            or control.get('_projectionVersion') != 1):
        raise ValueError('changed timestamp is not a closed historical lease projection')
    signature = control.get('_stateSignature')
    if (not isinstance(signature, list) or len(signature) != 5
            or any(type(item) is not int or item < 0 for item in signature)):
        raise ValueError('historical lease state signature missing')
    try:
        original_time = datetime.fromisoformat(decoded['updatedAt'])
        lease_time = datetime.fromisoformat(control['updatedAt'])
        created_time = datetime.fromisoformat(decoded['createdAt'])
        if any(value.tzinfo is None or value.utcoffset() is None
                for value in (original_time, lease_time, created_time)):
            raise ValueError('historical lease timestamp is not timezone-aware')
        if not created_time <= original_time <= lease_time:
            raise ValueError('historical lease timestamp moved before source state')
        if '_leaseUpdatedAt' in control:
            latest_lease = datetime.fromisoformat(control['_leaseUpdatedAt'])
            if (latest_lease.tzinfo is None or latest_lease.utcoffset() is None
                    or latest_lease < lease_time):
                raise ValueError('new lease timestamp is before the legacy lease')
    except (ValueError, TypeError):
        raise ValueError('historical lease timestamp is invalid') from None
    projection = {key: deepcopy(decoded[key]) for key in identity + optional + ('updatedAt',)
        if key in decoded}
    return {'profile': 'historical-state-control-lease-compatibility-v1',
        'runId': decoded['runId'], 'executionId': decoded['executionId'],
        'sourceStateUpdatedAt': decoded['updatedAt'],
        'controlLeaseUpdatedAt': control['updatedAt'],
        'sourceStateSignature': deepcopy(signature),
        'sourceStateMetadataSha256': v.digest(projection),
        'controlProjectionSha256': v.digest(control),
        'validatedDifference': 'control-only-lease-updatedAt',
        'sourceStateChanged': False, 'programInferredFacts': False}



class NativeRawCache:
    def __init__(self, context, current_binding):
        self.ctx, self.current_binding = context, current_binding
        self.origins, self.loaded = [], False
        self.reuses = []
        self._candidates = []
        self._lock = threading.RLock()

    @staticmethod
    def _checkpoint_key(path):
        """Index only the bounded canonical atomic_json key prefix.

        This prefix is a search hint, never evidence or provenance. Unknown
        serialization is a cache miss. Every selected document is still fully
        parsed and bound to its original bytes before use.
        """
        if path.is_symlink():
            return None
        with path.open('rb') as stream:
            prefix = stream.read(512)
        match = re.match(rb'\{"key": ("(?:[^"\\]|\\.)*"), "value": ', prefix)
        if match is None:
            return None
        key = json.loads(match[1])
        return key if isinstance(key, str) and len(key) <= 256 else None

    @staticmethod
    def _directory_signature(directory):
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError('historical checkpoint directory symlink or missing')
        info = directory.stat()
        return [info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns]

    def _load(self):
        with self._lock:
            if self.loaded:
                return
            store = getattr(self.ctx, 'store', None)
            if store is None or not hasattr(store, 'root'):
                self.loaded = True
                return
            candidates = []
            for directory in sorted(Path(store.root).iterdir(), reverse=True):
                if not directory.is_dir() or directory.is_symlink() or not re.fullmatch(r'[a-f0-9]{32}', directory.name):
                    continue
                try:
                    control = _historical_control(store, directory)
                    request_path = directory / 'request.json'
                    checkpoint_directory = directory / 'checkpoints'
                    if request_path.is_symlink():
                        continue
                    request_signature = store._state_signature(request_path)
                    checkpoint_signature = self._directory_signature(checkpoint_directory)
                    previous = store.request(directory.name)
                    if (request_path.is_symlink() or store._state_signature(request_path) != request_signature
                            or self._directory_signature(checkpoint_directory) != checkpoint_signature):
                        continue
                    if not _same_input(previous, self.ctx.request):
                        continue
                    signature = control.get('_stateSignature')
                    if not isinstance(signature, list) or len(signature) != 5:
                        continue
                    index, unindexed = {}, []
                    for path in (directory / 'checkpoints').glob('*.json'):
                        key = self._checkpoint_key(path)
                        if key is not None:
                            index.setdefault(key, []).append(path)
                        elif not path.is_symlink():
                            unindexed.append(path)
                    if (_historical_control(store, directory) != control
                            or request_path.is_symlink() or store._state_signature(request_path) != request_signature
                            or self._directory_signature(checkpoint_directory) != checkpoint_signature):
                        continue
                    candidates.append({'directory': directory, 'control': control,
                        'request': previous, 'index': index, 'documents': {},
                        'records': None, 'saved': None, 'invalid': False,
                        'unindexed': unindexed, 'cacheEligible': not unindexed,
                        'requestSignature': request_signature, 'checkpointDirectorySignature': checkpoint_signature})
                except (OSError, ValueError, TypeError, KeyError, RunnerError):
                    continue
            candidates.sort(key=lambda item: (item['control']['createdAt'], item['control']['revision']), reverse=True)
            self._candidates = candidates
            self.loaded = True

    def _stable(self, item):
        store = self.ctx.store
        directory, request_path = item['directory'], item['directory'] / 'request.json'
        if (directory.is_symlink() or request_path.is_symlink()
                or store._state_signature(request_path) != item['requestSignature']
                or self._directory_signature(directory / 'checkpoints') != item['checkpointDirectorySignature']):
            raise ValueError('historical request/checkpoint directory changed')
        if item['invalid'] or _historical_control(store, directory) != item['control']:
            raise ValueError('historical control changed')
        for path, (_, _, signature) in item['documents'].items():
            if path.is_symlink() or store._state_signature(path) != signature:
                raise ValueError('historical checkpoint changed')

    def _documents(self, item, key):
        store = self.ctx.store
        result = []
        for path in item['index'].get(key, []):
            if path not in item['documents']:
                if path.is_symlink():
                    raise ValueError('historical checkpoint symlink')
                signature = store._state_signature(path)
                original_bytes = path.read_bytes()
                if store._state_signature(path) != signature:
                    raise ValueError('historical checkpoint changed while reading')
                doc = json.loads(original_bytes)
                if not isinstance(doc, dict) or set(doc) != {'key', 'value'} or doc['key'] != key:
                    raise ValueError('historical checkpoint index mismatch')
                item['documents'][path] = (doc, hashlib.sha256(original_bytes).hexdigest(), signature)
            doc, checkpoint_sha, _ = item['documents'][path]
            result.append((doc, checkpoint_sha))
        return result

    def _records(self, item):
        if item['records'] is None:
            records = []
            for key in item['index']:
                if key.startswith('onepass-output-'):
                    for doc, checkpoint_sha in self._documents(item, key):
                        record = doc['value']
                        if (isinstance(record, dict) and record.get('sourceReuse') is None
                                and record.get('textReuse') is None):
                            records.append((record, checkpoint_sha))
            item['records'] = records
            if item['saved'] is not None:
                item['saved']['records'] = records
        return item['records']

    def _hydrate(self, item):
        self._stable(item)
        if item['saved'] is not None:
            return item['saved']
        store, directory = self.ctx.store, item['directory']
        control, previous = item['control'], item['request']
        state_path = directory / 'state.json'
        expected_signature = control['_stateSignature']
        if store._state_signature(state_path) != expected_signature:
            raise ValueError('state signature changed')
        state_bytes = state_path.read_bytes()
        if store._state_signature(state_path) != expected_signature:
            raise ValueError('state signature changed')
        decoded = json.loads(state_bytes)
        if not isinstance(decoded, dict):
            raise ValueError('historical state incomplete')
        after_control = _historical_control(store, directory)
        if after_control != control:
            raise ValueError('control identity changed')
        lease_compatibility = _state_control_lease_receipt(decoded, after_control)
        if (not isinstance(decoded.get('sessions'), dict) or
                any(not isinstance(value, dict) for value in decoded['sessions'].values())):
            raise ValueError('historical sessions incomplete')
        if after_control.get('_stateSignature') != expected_signature:
            raise ValueError('state signature changed')
        state = {key: decoded[key] for key in (
            'runId', 'jobId', 'revision', 'inputFingerprint', 'kind', 'executionId',
            'status', 'quiescent', 'createdAt', 'updatedAt', 'runtimeFingerprint',
            'modelCalls', 'runtimeVersion', 'sourceManifestSHA256', 'sessions',
            'pipelineProgress') if key in decoded}
        del decoded, state_bytes
        metrics, failures, source_packets = [], [], {}
        for key in item['index']:
            if key == 'evidence-flow-phase-metrics':
                docs = self._documents(item, key)
                if len(docs) != 1:
                    raise ValueError('ambiguous historical metrics')
                if not isinstance(docs[0][0]['value'], dict):
                    raise ValueError('historical metrics incomplete')
                metrics = docs[0][0]['value'].get('metrics', [])
            elif key == 'onepass-episode-errors' or key.startswith((
                    'source-field-repair-failure-', 'source-field-repair-attempt-failure-',
                    'source-auto-recovery-', 'onepass-body-repair-input-', 'onepass-body-repair-')):
                for doc, checkpoint_sha in self._documents(item, key):
                    failures.append({'key': key, 'value': deepcopy(doc['value']),
                        'valueSha256': v.digest(doc['value']), 'checkpointSha256': checkpoint_sha})
            elif re.fullmatch(r'onepass-source-[1-9][0-9]*', key):
                docs = self._documents(item, key)
                if len(docs) != 1:
                    raise ValueError('ambiguous historical source packet')
                doc, checkpoint_sha = docs[0]
                source_packets[int(key.rsplit('-', 1)[1])] = {
                    'packet': deepcopy(doc['value']), 'checkpointSha256': checkpoint_sha}
        self._stable(item)
        saved = {'state': state, 'request': previous, 'records': item['records'] or [],
            'metrics': metrics, 'programFailures': failures, 'sourcePackets': source_packets,
            'controlLeaseCompatibility': lease_compatibility}
        self._stable(item)
        item['saved'] = saved
        self.origins.append(saved)
        self.origins.sort(key=lambda saved: (saved['state']['createdAt'], saved['state']['revision']), reverse=True)
        return saved

    def stage_origins(self, stage, record_filter=None):
        """Load state only after a natural raw for this exact stage can match."""
        self._load()
        for item in self._candidates:
            saved = None
            with self._lock:
                try:
                    self._stable(item)
                    if not item['cacheEligible'] or item['control']['modelCalls'] == 0:
                        continue
                    rows = [(record, sha) for record, sha in self._records(item)
                        if isinstance(record.get('session'), str)
                        and re.fullmatch(re.escape(stage) + r'-http-([0-2])', record['session'])]
                    if rows and (record_filter is None or any(record_filter(record, item['control']) for record, _ in rows)):
                        saved = self._hydrate(item)
                except (OSError, ValueError, TypeError, KeyError, RunnerError):
                    item['invalid'] = True
            if saved is not None:
                yield saved

    def checkpoint_documents(self, saved, key):
        # Semantic text reuse needs one exact body checkpoint, not a second
        # full traversal/decoding of unrelated historical checkpoint payloads.
        with self._lock:
            for item in self._candidates:
                if item['saved'] is saved and item['cacheEligible']:
                    self._stable(item)
                    docs = self._documents(item, key)
                    self._stable(item)
                    return docs
        raise ValueError('historical origin not indexed')

    def _index_history_only(self, item):
        # Unknown serialization cannot authorize raw reuse. Complete history
        # still decodes its original documents so failure/call accounting is
        # never shortened merely because the optimization cannot index it.
        store = self.ctx.store
        for path in item['unindexed']:
            if path.is_symlink():
                raise ValueError('historical checkpoint symlink')
            signature = store._state_signature(path)
            original_bytes = path.read_bytes()
            if store._state_signature(path) != signature:
                raise ValueError('historical checkpoint changed')
            doc = json.loads(original_bytes)
            if not isinstance(doc, dict) or set(doc) != {'key', 'value'} or not isinstance(doc['key'], str):
                raise ValueError('historical checkpoint incomplete')
            item['index'].setdefault(doc['key'], []).append(path)
            item['documents'][path] = (doc, hashlib.sha256(original_bytes).hexdigest(), signature)
        item['unindexed'] = []
        self._stable(item)

    def _load_history(self):
        self._load()
        with self._lock:
            for item in self._candidates:
                try:
                    self._index_history_only(item)
                    self._hydrate(item)
                except (OSError, ValueError, TypeError, KeyError, RunnerError):
                    item['invalid'] = True
            self.origins = [item['saved'] for item in self._candidates
                if not item['invalid'] and item['saved'] is not None]

    def find(self, stage, video, prompt, schema, *, source_pixel_binding=None):
        expected = contract(self.ctx.request, video, prompt, schema, source_pixel_binding=source_pixel_binding)
        pixel_binding = expected.get('sourcePixelEvidenceBinding')
        transport_profile = NATIVE_PIXEL_TRANSPORT_PROFILE if pixel_binding is not None else NATIVE_TRANSPORT_PROFILE
        def possible(record, control):
            call = record.get('call')
            return (isinstance(call, dict)
                and call.get('promptSHA256') == expected['promptSHA256']
                and call.get('schemaSHA256') == expected['schemaSHA256']
                and call.get('nativeVideoMediaProfile') == expected['nativeVideoMediaProfile']
                and call.get('nativeVideoMediaRequestedParameters') == expected['nativeVideoMediaRequestedParameters']
                and call.get('videoSHA256') == expected['video']['sha256']
                and (pixel_binding is None or call.get('sourcePixelEvidenceBinding') == pixel_binding))
        for saved in self.stage_origins(stage, possible):
            state = saved['state']
            for record, checkpoint_sha in saved['records']:
                session_name = record.get('session', '')
                match = re.fullmatch(re.escape(stage) + r'-http-([0-2])', session_name)
                if match is None:
                    continue
                try:
                    raw, call = record['raw'], record['call']
                    native.validate_call(call, video)
                    session = state.get('sessions', {}).get(session_name, {})
                    diag = session.get('responseDiagnostics', {})
                    observed = diag.get('gatewayConfiguration', {})
                    base_call = {key: value for key, value in call.items() if key != 'stageModelCalls'}
                    validate_shared_session(session, prompt, schema, video)
                    if pixel_binding is not None:
                        _valid_pixel_session(session, call, pixel_binding, prompt, schema, video)
                    if (record.get('rawSha256') != v.digest(raw) or call['resultSHA256'] != v.digest(raw)
                            or not _sha(record.get('binding')) or not _sha(checkpoint_sha)
                            or session.get('profile') != transport_profile
                            or session.get('transport') != 'gemini-native-video'
                            or session.get('status') != 'completed' or session.get('quiescent') is not True
                            or session.get('cumulativeDurationComplete') is not True
                            or session.get('executionId') != state.get('executionId')
                            or session.get('httpRequests') != 1 or session.get('attemptId') != call['callId']
                            or session.get('result') != raw or session.get('nativeVideoReceipt') != base_call
                            or session.get('requestHash') != v.digest({'profile': transport_profile,
                                'executionId': session['executionId'], 'requestSHA256': call['requestSHA256']})
                            or diag.get('completedResponseParsed') is not True or diag.get('nativeSTOPObserved') is not True
                            or call.get('promptSHA256') != expected['promptSHA256']
                            or call.get('schemaSHA256') != expected['schemaSHA256']
                            or call.get('nativeVideoMediaProfile') != expected['nativeVideoMediaProfile']
                            or call.get('nativeVideoMediaRequestedParameters') != expected['nativeVideoMediaRequestedParameters']
                            or observed.get('gatewayConfigurationObserved') is not True
                            or observed.get('networkRoute') != expected['networkRoute']
                            or observed.get('providerOrigin') != expected['provider']
                            or observed.get('model') != expected['model']
                            or observed.get('effectiveEffort') != expected['effort']
                            or observed.get('transport') != 'gemini-generate-content'
                            or observed.get('requestedFps') != 2
                            or observed.get('requestedResolution') != 'MEDIA_RESOLUTION_HIGH'):
                        continue
                    original_metrics = [row for row in saved['metrics'] if row.get('session') == stage]
                    if len(original_metrics) != 1:
                        continue
                    metric = original_metrics[0]
                    if metric.get('phase') != 'source' or not _number(metric.get('ownedStageSeconds')):
                        continue
                    stage_sessions = []
                    for attempt in range(int(match.group(1)) + 1):
                        name = stage + '-http-' + str(attempt)
                        old = state.get('sessions', {}).get(name, {})
                        if (old.get('executionId') != session['executionId'] or old.get('quiescent') is not True
                                or old.get('cumulativeDurationComplete') is not True or old.get('httpRequests') != 1
                                or not _number(old.get('cumulativeDurationSeconds'))):
                            raise ValueError('incomplete-stage-history')
                        projection = safe_session(old)
                        stage_sessions.append({'session': name, 'state': projection, 'stateSha256': v.digest(projection)})
                    if call.get('stageModelCalls') != len(stage_sessions):
                        continue
                    original_session = safe_session(session)
                    origin = {'runId': state['runId'], 'executionId': session['executionId'],
                        'jobId': state['jobId'], 'inputFingerprint': state['inputFingerprint'],
                        'runtimeFingerprint': state['runtimeFingerprint'], 'contentBinding': record['binding'],
                        'session': session_name, 'callId': call['callId'],
                        'outputCheckpointSha256': checkpoint_sha, 'sessionSha256': v.digest(original_session)}
                    reuse = {'profile': PROFILE, 'stage': stage, 'origin': origin,
                        'contract': expected, 'contractSha256': v.digest(expected), 'rawSha256': v.digest(raw),
                        'originalCallSha256': v.digest(call), 'originalSession': original_session,
                        'originalStageSessions': stage_sessions, 'originalPhaseMetric': deepcopy(metric),
                        'originalPhaseMetricSha256': v.digest(metric),
                        'current': {'runId': self.ctx.run_id, 'executionId': self.ctx.execution_id,
                            'runtimeFingerprint': self.ctx.runtime_identity['runtimeFingerprint'],
                            'contentBinding': self.current_binding},
                        'noNewModelCall': True, 'revalidatedCurrentRuntime': False,
                        'retainedRaw': True, 'sourceFactsNotManuallyCorrected': True}
                    self.reuses.append(reuse)
                    return deepcopy(raw), deepcopy(call), reuse
                except (v.InvalidOutput, ValueError, TypeError, KeyError):
                    continue
        return None

    def history(self):
        self._load_history()
        result = []
        for item in self.origins:
            state = item['state']
            sessions = []
            for name, value in sorted(state.get('sessions', {}).items()):
                if value.get('executionId') != state.get('executionId'):
                    continue
                if value.get('transport') == 'chat-completions-direct':
                    # Lazy import avoids a module cycle; this is the same
                    # closed projection used in the text reuse provenance.
                    from text_stage_cache import safe_session as text_safe_session
                    projection = text_safe_session(value, include_result=False)
                else:
                    projection = safe_session(value, include_result=False)
                sessions.append({'session': name, 'state': projection, 'stateSha256': v.digest(projection)})
            result.append({'runId': state['runId'], 'executionId': state.get('executionId'),
                'runtimeFingerprint': state['runtimeFingerprint'], 'inputFingerprint': state['inputFingerprint'],
                'jobId': state['jobId'], 'status': state['status'], 'quiescent': True,
                'createdAt': state.get('createdAt'), 'updatedAt': state.get('updatedAt'),
                'elapsedWallSeconds': _elapsed(state), 'modelCalls': state.get('modelCalls'),
                'modelSessions': sessions, 'phaseMetrics': deepcopy(item['metrics']),
                'pipelineProgress': deepcopy(state.get('pipelineProgress')),
                'pipelineProgressSha256': v.digest(state.get('pipelineProgress')),
                'programFailures': deepcopy(item['programFailures']),
                'modelSeconds': round(sum(_seconds(row['state']) for row in sessions), 6),
                'allSessionDurationsComplete': all(row['state'].get('cumulativeDurationComplete') is True
                    for row in sessions if row['state'].get('httpRequests', 0))})
            if item.get('controlLeaseCompatibility') is not None:
                result[-1]['controlLeaseCompatibility'] = deepcopy(item['controlLeaseCompatibility'])
        return result

    def ledger(self):
        rows, seen = [], set()
        for reuse in self.reuses:
            key = (reuse['origin']['runId'], reuse['origin']['executionId'], reuse['stage'])
            if key in seen:
                continue
            seen.add(key)
            rows.append({'origin': deepcopy(reuse['origin']), 'metric': deepcopy(reuse['originalPhaseMetric']),
                'metricSha256': reuse['originalPhaseMetricSha256'], 'sourceReuseSha256': v.digest(reuse)})
        return rows

    def statistics(self):
        unique = {(item['origin']['runId'], item['origin']['executionId'], item['origin']['callId']): item
            for item in self.reuses}
        return {'cacheHitCount': len(unique), 'reusedReadCount': sum(item['stage'].startswith('onepass-read-video-')
                for item in unique.values()),
            'reusedModelCalls': sum(len(item['originalStageSessions']) for item in unique.values()),
            'reusedSourceSeconds': round(sum(_seconds(row['state']) for item in unique.values()
                for row in item['originalStageSessions']), 6),
            'revalidatedCount': sum(item['revalidatedCurrentRuntime'] is True for item in unique.values())}
