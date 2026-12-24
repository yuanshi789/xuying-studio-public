"""Exact complete GPT raw reuse, never restore a body or import its old pass.

Only episode first-write and its one local repair qualify. Matching includes
the full original Chat payload bytes, explicit source facts and natural stop
session. A retained raw is always checked by the current caller's validator.
"""
from copy import deepcopy
import hashlib
import json
import re
from pathlib import Path

from direct_review_transport import chat_text_payload
import lean_native_outline_context as lean_context
import effective_execution_config as config
import native_video_evidence as native
import source_quality_guard as quality
import validation as v
from native_stage_cache import _number, _seconds, _sha

PROFILE = 'same-input-gpt-raw-cache-v1'
SEMANTIC_PROFILE = 'same-selected-input-gpt-raw-cache-v1'
CONTRACT_PROFILE = 'gpt-text-request-contract-v1'
SOURCE_PROFILE = 'gpt-current-source-binding-v1'
STAGE_RE = re.compile(r'onepass-write-outline-((?:claim-)?repair-)?([1-9][0-9]*)')
SESSION_FIELDS = ('executionId', 'profile', 'transport', 'status', 'quiescent', 'attemptId',
    'requestHash', 'startedAt', 'completedAt', 'durationSeconds', 'observedDurationSeconds',
    'cumulativeDurationSeconds', 'cumulativeDurationComplete', 'httpRequests', 'result',
    'requestedEffort', 'cliEffort', 'requestedStream', 'inputBytes', 'inputImages', 'tools',
    'attachedImages', 'httpRequestBodySent', 'responseDiagnostics', 'errorCode')
LEGACY_TRANSPORT_PROFILE = 'original-native-mp4-gemini-gpt-evidence-flow-v1-gpt-text'
CURRENT_TEXT_TRANSPORT_PROFILE = LEGACY_TRANSPORT_PROFILE
SEMANTIC_WITNESS_PROFILE = 'selected-context-prompt-payload-witness-v1'
CONTEXT_MARKERS = ('\n相关前文（本次fresh source，非本集新发生剧情）：', '\n首写同一相关前文：')
RAW_CONTEXT_KEYS = {'classification', 'contextProfile', 'recentRequested', 'recentUnavailable',
    'relatedOlderSelected', 'relatedOlderAvailable', 'personIndex', 'episodes', 'instruction'}


def _selected_prompt(prompt):
    """Drop exactly the unselected availability diagnostic, nowhere else.

    Use the original byte prefix/suffix unchanged. A JSON object embedded at a
    known context marker must pass the closed context contract; unknown keys,
    duplicate keys or an ambiguous marker cannot qualify for semantic reuse.
    """
    found = [(marker, prompt.count(marker)) for marker in CONTEXT_MARKERS if marker in prompt]
    if len(found) != 1 or found[0][1] != 1:
        raise ValueError('single-selected-context-marker-required')
    marker = found[0][0]
    start = prompt.index(marker) + len(marker)
    def unique_pairs(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError('duplicate-context-json-key')
            value[key] = item
        return value
    value, consumed = json.JSONDecoder(object_pairs_hook=unique_pairs).raw_decode(prompt[start:])
    expected = RAW_CONTEXT_KEYS
    semantic = 'semanticContextProfile' in value
    if set(value) != (expected - {'relatedOlderAvailable'} | {'semanticContextProfile'} if semantic else expected):
        raise ValueError('closed-selected-context-shape-required')
    if semantic and value['semanticContextProfile'] != lean_context.SEMANTIC_CONTEXT_PROFILE:
        raise ValueError('selected-context-profile-mismatch')
    selected = lean_context.semantic_context(value)
    return prompt[:start] + lean_context.compact(selected) + prompt[start + consumed:], value


def selected_prompt_contract(request, stage, prompt, schema, source, profile):
    normalized, context = _selected_prompt(prompt)
    # Keep the transport profile byte-compatible with the existing direct text
    # route. Semantic compatibility is recorded separately in the reuse receipt;
    # changing this value would make an otherwise identical request ineligible.
    value = contract(request, stage, normalized, schema, source, profile)
    return value, normalized, context


def semantic_witness(request, legacy_prompt, current_prompt, schema, legacy_prior, current_prior):
    """Actual UTF-8 prompt/payload bytes, plus both raw admission contexts.

    The Java delivery gate independently parses these closed witnesses and
    proves the same selected context and unchanged prompt prefix/suffix. It
    binds the original call to legacyContract and the new requested payload to
    contract; no current model session is invented for a retained raw.
    """
    def payload(prompt):
        return json.dumps(chat_text_payload(request, prompt, schema), ensure_ascii=False,
            separators=(',', ':'), allow_nan=False)
    return {'profile': SEMANTIC_WITNESS_PROFILE,
        'legacyPromptUTF8': legacy_prompt, 'currentPromptUTF8': current_prompt,
        'legacyPayloadUTF8': payload(legacy_prompt), 'currentPayloadUTF8': payload(current_prompt),
        'legacyRelatedContext': deepcopy(legacy_prior), 'currentRelatedContext': deepcopy(current_prior)}


def safe_session(saved, *, include_result=True):
    keys = SESSION_FIELDS if include_result else tuple(key for key in SESSION_FIELDS if key != 'result')
    return {key: deepcopy(saved[key]) for key in keys if key in saved}


def source_binding(packet):
    """Derive bindings from the actual current source, never set an approval."""
    receipt = packet['sourceRepairReceipt']
    if receipt.get('programValidationPassed') is not True:
        raise v.InvalidOutput('正文缓存只能在当前来源校验完成后读取')
    facts, raw = packet['facts'], packet['primaryFacts']
    video = native.video_binding(packet['video'])
    if (type(packet['episode']) is not int or packet['episode'] != video['episode']
            or facts.get('episode') != packet['episode'] or raw.get('episode') != packet['episode']
            or receipt.get('sourceRawSha256') != v.digest(raw)
            or ('candidateSha256' in receipt and receipt['candidateSha256'] != v.digest(facts))
            or not _sha(packet.get('castIndexRawSha256')) or not _sha(packet.get('castReferenceSha256'))):
        raise v.InvalidOutput('正文缓存的当前原片、来源raw、最终事实或人物绑定不同')
    consistency = quality.source_consistency_context(raw, facts, receipt)
    return {'profile': SOURCE_PROFILE, 'episode': packet['episode'],
        'video': video, 'sourceObservationSha256': v.digest(raw),
        'sourceEvidenceSha256': v.digest(facts), 'sourceConsistencyContextSha256': v.digest(consistency),
        'castIndexRawSha256': packet['castIndexRawSha256'], 'castReferenceSha256': packet['castReferenceSha256']}


def contract(request, stage, prompt, schema, source, profile):
    if (STAGE_RE.fullmatch(stage) is None or source.get('profile') != SOURCE_PROFILE
            or type(source.get('episode')) is not int):
        raise v.InvalidOutput('正文缓存只允许已绑定的分集首输出或局部修订')
    if int(STAGE_RE.fullmatch(stage)[2]) != source['episode']:
        raise v.InvalidOutput('正文缓存阶段与当前来源集号不同')
    payload = json.dumps(chat_text_payload(request, prompt, schema), ensure_ascii=False,
        separators=(',', ':'), allow_nan=False).encode('utf-8')
    return {'profile': CONTRACT_PROFILE, 'jobId': request['jobId'],
        'inputFingerprint': request['inputFingerprint'], 'inputSha256': v.digest(request['input']),
        'stage': stage, 'transportProfile': profile, 'transport': 'chat-completions-direct',
        'provider': config.PROVIDER_ORIGIN, 'networkRoute': request['nativeGatewayTransportRoute'],
        'model': request['model'], 'requestedEffort': request['effort'],
        'effectiveEffort': chat_text_payload(request, prompt, schema)['reasoning_effort'],
        'payloadSHA256': hashlib.sha256(payload).hexdigest(), 'payloadBytes': len(payload),
        'promptSHA256': hashlib.sha256(prompt.encode('utf-8')).hexdigest(),
        'schemaSHA256': v.digest(schema), 'sourceBinding': deepcopy(source), 'sourceBindingSha256': v.digest(source)}


class TextRawCache:
    def __init__(self, native_cache, context, current_binding, profile):
        self.native_cache, self.ctx = native_cache, context
        self.current_binding, self.profile = current_binding, profile
        self.reuses = []

    def find(self, stage, prompt, schema, source, *, register=True):
        if STAGE_RE.fullmatch(stage) is None:
            return None
        expected = contract(self.ctx.request, stage, prompt, schema, source, self.profile)
        def possible(record, control):
            call = record.get('call')
            return (isinstance(call, dict) and call.get('requestHash') == v.digest({
                'profile': self.profile, 'executionId': control['executionId'],
                'payloadSha256': expected['payloadSHA256']}))
        for saved in self.native_cache.stage_origins(stage, possible):
            state, request = saved['state'], saved['request']
            if (state.get('jobId') != request.get('jobId')
                    or state.get('inputFingerprint') != request.get('inputFingerprint')
                    or not _sha(state.get('runtimeFingerprint'))):
                continue
            if any(request.get(key) != self.ctx.request.get(key) for key in
                ('model', 'effort', 'nativeGatewayTransportRoute', 'tolerancePercent')):
                continue
            original_source = saved.get('sourcePackets', {}).get(source['episode'])
            try:
                if original_source is None or source_binding(original_source['packet']) != source:
                    continue
            except (KeyError, TypeError, ValueError):
                continue
            for record, checkpoint_sha in saved['records']:
                label = record.get('session', '')
                match = re.fullmatch(re.escape(stage) + r'-http-([0-2])', label)
                if match is None:
                    continue
                try:
                    raw, call = record['raw'], record['call']
                    session = state.get('sessions', {}).get(label, {})
                    diag = session.get('responseDiagnostics', {})
                    observed = diag.get('gatewayConfiguration', {})
                    original_request_hash = v.digest({'profile': self.profile,
                        'executionId': state['executionId'], 'payloadSha256': expected['payloadSHA256']})
                    if (not isinstance(raw, dict) or record.get('rawSha256') != v.digest(raw)
                            or not _sha(record.get('binding')) or not _sha(checkpoint_sha)
                            or call.get('session') != label or call.get('callId') != session.get('attemptId')
                            or call.get('executionId') != state['executionId']
                            or call.get('requestHash') != original_request_hash
                            or call.get('resultSha256') != v.digest(raw)
                            or call.get('transport') != expected['transport'] or call.get('model') != expected['model']
                            or call.get('requestedEffort') != expected['requestedEffort']
                            or call.get('effectiveEffort') != expected['effectiveEffort']
                            or call.get('finishReason') != 'stop' or call.get('completedResponseParsed') is not True
                            or call.get('quiescent') is not True or call.get('modelReviewPerformed') is not False
                            or session.get('profile') != self.profile or session.get('transport') != expected['transport']
                            or session.get('executionId') != state['executionId'] or session.get('status') != 'completed'
                            or session.get('quiescent') is not True or session.get('cumulativeDurationComplete') is not True
                            or not _number(session.get('cumulativeDurationSeconds'))
                            or session.get('httpRequests') != 1 or session.get('result') != raw
                            or session.get('requestHash') != original_request_hash
                            or session.get('requestedEffort') != expected['requestedEffort']
                            or session.get('cliEffort') != expected['effectiveEffort']
                            or session.get('requestedStream') is not True
                            or session.get('inputBytes') != expected['payloadBytes']
                            or session.get('inputImages') != 0 or session.get('tools') != 0
                            or session.get('attachedImages') != []
                            or session.get('httpRequestBodySent') is not True
                            or not isinstance(session.get('startedAt'), str)
                            or not isinstance(session.get('completedAt'), str)
                            or diag.get('completedResponseParsed') is not True or diag.get('chatFinishReason') != 'stop'
                            or observed.get('gatewayConfigurationObserved') is not True
                            or observed.get('providerOrigin') != expected['provider']
                            or observed.get('networkRoute') != expected['networkRoute']
                            or observed.get('model') != expected['model']
                            or observed.get('effectiveEffort') != expected['effectiveEffort']
                            or observed.get('transport') != 'chat-completions'):
                        continue
                    metrics = [row for row in saved['metrics'] if row.get('session') == stage]
                    if (len(metrics) != 1 or metrics[0].get('phase') != 'writer'
                            or not _number(metrics[0].get('ownedStageSeconds'))
                            or type(metrics[0].get('modelCalls')) is not int
                            or metrics[0]['modelCalls'] != int(match[1]) + 1
                            or ('stageModelCalls' in call and call['stageModelCalls'] != int(match[1]) + 1)):
                        continue
                    stage_sessions = []
                    for attempt in range(int(match[1]) + 1):
                        name = stage + '-http-' + str(attempt)
                        old = state.get('sessions', {}).get(name, {})
                        if (old.get('executionId') != state['executionId'] or old.get('quiescent') is not True
                                or old.get('cumulativeDurationComplete') is not True or old.get('httpRequests') != 1
                                or not _number(old.get('cumulativeDurationSeconds'))
                                or old.get('profile') != self.profile or old.get('transport') != expected['transport']
                                or old.get('requestHash') != original_request_hash
                                or old.get('status') != ('completed' if attempt == int(match[1]) else 'failed')
                                or old.get('httpRequestBodySent') is not True
                                or (attempt < int(match[1]) and old.get('result') is not None)):
                            raise ValueError('incomplete-text-stage-history')
                        projection = safe_session(old)
                        stage_sessions.append({'session': name, 'state': projection, 'stateSha256': v.digest(projection)})
                    projection = safe_session(session)
                    origin = {'runId': state['runId'], 'executionId': state['executionId'],
                        'jobId': state['jobId'], 'inputFingerprint': state['inputFingerprint'],
                        'runtimeFingerprint': state['runtimeFingerprint'], 'contentBinding': record['binding'],
                        'session': label, 'callId': call['callId'], 'outputCheckpointSha256': checkpoint_sha,
                        'sessionSha256': v.digest(projection), 'sourcePacketCheckpointSha256': original_source['checkpointSha256'],
                        'sourcePacketSha256': v.digest(original_source['packet'])}
                    reuse = {'profile': PROFILE, 'stage': stage, 'origin': origin, 'contract': expected,
                        'contractSha256': v.digest(expected), 'rawSha256': v.digest(raw),
                        'originalCallSha256': v.digest(call), 'originalSession': projection,
                        'originalStageSessions': stage_sessions, 'originalPhaseMetric': deepcopy(metrics[0]),
                        'originalPhaseMetricSha256': v.digest(metrics[0]),
                        'current': {'runId': self.ctx.run_id, 'executionId': self.ctx.execution_id,
                            'runtimeFingerprint': self.ctx.runtime_identity['runtimeFingerprint'], 'contentBinding': self.current_binding},
                        'noNewModelCall': True, 'retainedRaw': True, 'revalidatedCurrentRuntime': False,
                        'priorPassImported': False, 'bodyNotRestored': True, 'sourceFactsNotManuallyCorrected': True}
                    if register:
                        self.reuses.append(reuse)
                    return deepcopy(raw), deepcopy(call), reuse
                except (AttributeError, KeyError, TypeError, ValueError):
                    continue
        return None

    def find_selected_context(self, stage, prompt, schema, source, *, current_prior=None, register=True):
        """Legacy admission diagnostic may differ; every selected input must not.

        A legacy prompt is reconstructed only from a finalized body checkpoint's
        bound context hash and the origin's immutable source packets. This code
        cannot import an old pass: the normal workflow still validates the raw.
        """
        # The workflow continues to use PROFILE + '-gpt-text'. The semantic
        # projection is a cache admission path, not a new transport route.
        if self.profile != CURRENT_TEXT_TRANSPORT_PROFILE or STAGE_RE.fullmatch(stage) is None:
            return None
        # Repairs include an initial raw/body and authorization issues whose
        # provenance is not reconstructed here. Keep them exact byte-only.
        if '-repair-' in stage:
            return None
        try:
            expected, normalized, current_context = selected_prompt_contract(
                self.ctx.request, stage, prompt, schema, source, self.profile)
            # The caller passes its raw prior from this exact writer admission.
            # Never reconstruct it from finalized sources: their availability
            # may differ from the sources used when the prompt was created.
            if (not isinstance(current_prior, dict) or set(current_prior) != RAW_CONTEXT_KEYS
                    or prompt != normalized
                    or lean_context.semantic_context(current_prior) != current_context):
                return None
        except (KeyError, TypeError, ValueError):
            return None
        for saved in self.native_cache.stage_origins(stage):
            state, request = saved['state'], saved['request']
            try:
                same_input = v.digest(request.get('input')) == v.digest(self.ctx.request.get('input'))
            except (TypeError, ValueError):
                same_input = False
            if (state.get('jobId') != request.get('jobId')
                    or state.get('inputFingerprint') != request.get('inputFingerprint')
                    or not _sha(state.get('runtimeFingerprint'))
                    or not re.fullmatch(r'[a-f0-9]{32}', str(state.get('runId', '')))
                    or state.get('status') not in ('completed', 'needs_review', 'failed', 'stopped')
                    or state.get('quiescent') is not True
                    or request.get('jobId') != self.ctx.request.get('jobId')
                    or request.get('inputFingerprint') != self.ctx.request.get('inputFingerprint')
                    or not same_input
                    or any(request.get(key) != self.ctx.request.get(key) for key in
                        ('kind', 'originalNativeOnePass', 'originalNativeVideoEvidence',
                         'nativeSourceModel', 'nativeSourceEffort', 'nativeVideoMediaProfile'))
                    or any(request.get(key) != self.ctx.request.get(key) for key in
                        ('model', 'effort', 'nativeGatewayTransportRoute', 'tolerancePercent'))):
                continue
            original_source = saved.get('sourcePackets', {}).get(source['episode'])
            try:
                if original_source is None or source_binding(original_source['packet']) != source:
                    continue
                bodies = [(doc['value'], sha) for doc, sha in
                    self.native_cache.checkpoint_documents(saved, 'onepass-body-' + str(source['episode']))]
                if len(bodies) != 1:
                    continue
                body_checkpoint, body_checkpoint_sha = bodies[0]
                validation = body_checkpoint['validation']
                context_sha = validation['relatedContextSha256']
                if (validation.get('textSourceBindingSha256') != v.digest(source)
                        or validation.get('textSourceBinding') != source):
                    continue
                packets = {ep: row['packet'] for ep, row in saved.get('sourcePackets', {}).items()}
                # The legacy admission may have excluded a still-pending older
                # source. Only availability diagnostics can vary: enumerate
                # subsets of *unselected* older packets, keep selected sources
                # and all recent packets fixed, and demand the stored hash.
                chosen = {row['episode'] for row in current_context['episodes']}
                selected = {ep: row for ep, row in packets.items() if ep in chosen or ep >= source['episode']}
                recent = set(current_context['recentRequested'])
                if any((ep in packets) != (ep in chosen) for ep in recent):
                    continue
                optional = sorted(ep for ep in packets if ep < source['episode'] - 2 and ep not in chosen)
                if len(optional) > 12:
                    continue
                contexts = {}
                for bits in range(1 << len(optional)):
                    fresh = dict(selected)
                    fresh.update({ep: packets[ep] for i, ep in enumerate(optional) if bits & (1 << i)})
                    legacy = lean_context.related_context(source['episode'], original_source['packet']['facts'],
                        fresh, set(request['input']['expectedEpisodes']), request['input']['expectedEpisodes'])
                    if v.digest(legacy) == context_sha and lean_context.semantic_context(legacy) == lean_context.semantic_context(current_context):
                        contexts[v.digest(legacy)] = legacy
                if len(contexts) != 1:
                    continue
                legacy_context = next(iter(contexts.values()))
                marker = next(marker for marker in CONTEXT_MARKERS if marker in prompt)
                start = prompt.index(marker) + len(marker)
                _, consumed = json.JSONDecoder().raw_decode(prompt[start:])
                legacy_prompt = prompt[:start] + lean_context.compact(legacy_context) + prompt[start + consumed:]
                legacy_expected = contract(self.ctx.request, stage, legacy_prompt, schema, source, LEGACY_TRANSPORT_PROFILE)
                if _selected_prompt(legacy_prompt)[0] != normalized:
                    continue
            except (OSError, AttributeError, KeyError, TypeError, ValueError):
                continue
            # Reuse the complete existing exact-contract verifier rather than
            # duplicating or weakening its session, history, output and route
            # checks. Probe only this immutable legacy origin in memory.
            class OriginView:
                origins = [saved]
                @staticmethod
                def stage_origins(stage, record_filter=None):
                    yield saved
            exact = TextRawCache(OriginView(), self.ctx, self.current_binding, LEGACY_TRANSPORT_PROFILE)
            retained = exact.find(stage, legacy_prompt, schema, source, register=False)
            if retained is None:
                continue
            raw, call, reuse = retained
            witness = semantic_witness(self.ctx.request, legacy_prompt, prompt, schema,
                legacy_context, current_prior)
            reuse.update(profile=SEMANTIC_PROFILE, contract=expected, contractSha256=v.digest(expected),
                legacyContract=legacy_expected, legacyContractSha256=v.digest(legacy_expected),
                semanticContextSha256=v.digest(lean_context.semantic_context(current_context)),
                legacyRelatedContextSha256=context_sha, currentRelatedContextSha256=v.digest(current_prior),
                originalBodyCheckpointSha256=body_checkpoint_sha,
                semanticDifferenceOnly=['relatedOlderAvailable'], priorPassImported=False,
                semanticWitness=witness, semanticWitnessSha256=v.digest(witness), revalidatedCurrentRuntime=False)
            if register:
                self.reuses.append(reuse)
            return deepcopy(raw), deepcopy(call), reuse
        return None

    def statistics(self):
        unique = {(r['origin']['runId'], r['origin']['executionId'], r['origin']['callId']): r for r in self.reuses}
        return {'textCacheHitCount': len(unique),
            'reusedWriterCount': sum('-repair-' not in r['stage'] for r in unique.values()),
            'reusedBodyRepairCount': sum('-repair-' in r['stage'] for r in unique.values()),
            'reusedTextModelCalls': sum(len(r['originalStageSessions']) for r in unique.values()),
            'reusedTextSeconds': round(sum(_seconds(s['state']) for r in unique.values() for s in r['originalStageSessions']), 6),
            'revalidatedTextCount': sum(r['revalidatedCurrentRuntime'] is True for r in unique.values())}

    def ledger(self):
        rows, seen = [], set()
        for reuse in self.reuses:
            key = (reuse['origin']['runId'], reuse['origin']['executionId'], reuse['stage'])
            if key in seen: continue
            seen.add(key)
            rows.append({'origin': deepcopy(reuse['origin']), 'metric': deepcopy(reuse['originalPhaseMetric']),
                'metricSha256': reuse['originalPhaseMetricSha256'], 'textReuseSha256': v.digest(reuse)})
        return rows
