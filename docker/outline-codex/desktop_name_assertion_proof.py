"""Authenticate the new name-assertion requests without relaxing old proofs.

All accepted text is bound to an actual single-image native request. Historical
image receipts retain their original validation and never acquire a new call.
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

import desktop_identity_name_evidence as names
import desktop_identity_reservation as reservation
from desktop_identity_correction_runtime import _frames_valid, _wire, _video
from native_gemini_video_transport import PROFILE, TEXT_PROFILE, PROVIDER
from run_store import RunnerError
import validation as v
from native_video_evidence import provider_matches_bound_session

PROTOCOL = 'desktop-name-assertion-v1'
MARKER = 'nameAssertion'


def invalid(message):
    return RunnerError('DESKTOP_NAME_ASSERTION_INVALID', message, 422)


def stable(value):
    return {key: deepcopy(item) for key, item in value.items()
        if key not in ('reusedFromRunId', 'originalRunId', 'reused')}


def plain(value):
    return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))


def tag(flow, plan):
    return {'protocol': plan.get('protocol', PROTOCOL), 'contentKey': flow.content_key,
        'planId': plan['id'], 'model': flow.request['model'],
        'beforeBodySetSha256': plan['beforeBodySetSha256'],
        'sourceBindingsSha256': v.digest(plan['sourceBindings'])}


def scope(record):
    if record.get('requestProtocol') == 'desktop-attribution-local-repair-v1':
        if record.get('kind') != 'video' or record.get('mode') != 'video':
            raise invalid('局部归属修正请求类型无效')
        return 'attribution-completion-local-repair-' + str(record['targetEpisode'])
    if record.get('requestProtocol') == 'desktop-attribution-edit-verification-v1':
        if record.get('kind') != 'video' or record.get('mode') != 'video':
            raise invalid('原片修订核验请求类型无效')
        # The image contract uses this transport family. The immutable record
        # and marker bind the distinct verification protocol and ledger.
        return 'attribution-completion-' + str(record['targetEpisode'])
    if record.get('requestProtocol') == 'desktop-attribution-completion-v1':
        if record.get('kind') != 'video' or record.get('mode') != 'video':
            raise invalid('归属收尾请求类型无效')
        return 'attribution-completion-' + str(record['targetEpisode'])
    if record.get('requestProtocol') == 'desktop-name-discovery-v1':
        if record.get('kind') != 'video' or record.get('mode') != 'video':
            raise invalid('姓名发现请求类型无效')
        return 'name-discovery-' + str(record['targetEpisode'])
    if record.get('requestProtocol') == 'desktop-name-citation-recovery-v1':
        if record.get('kind') != 'citation-repair':
            raise invalid('仅引文恢复请求类型无效')
        return 'name-citation-repair-' + str(record['targetEpisode'])
    if record.get('requestProtocol') == 'desktop-name-evidence-v1':
        if record['kind'] == 'name-text':
            return 'name-evidence-text-' + str(record['targetEpisode']) + '-' + names.frame_key(record['frames'][0])[:24]
        if record['kind'] == 'video' and record.get('mode') in {'video', 'citation-only'}:
            return 'name-evidence-' + record['mode'] + '-' + str(record['targetEpisode'])
        raise invalid('姓名补证请求类型无效')
    if record['kind'] == 'name-text':
        return 'name-assertion-text-' + names.frame_key(record['frames'][0])[:24]
    if record['kind'] == 'video':
        return 'name-assertion-video-' + str(record['targetEpisode'])
    raise invalid('姓名来源请求类型无效')


def request(record):
    if record.get('requestProtocol') == 'desktop-attribution-local-repair-v1':
        from desktop_attribution_local_repair import request as repair_request
        return repair_request(record)
    if record.get('requestProtocol') == 'desktop-attribution-edit-verification-v1':
        from desktop_attribution_verification import request as verification_request
        return verification_request(record)
    if record.get('requestProtocol') == 'desktop-attribution-completion-v1':
        from desktop_semantic_recovery import request as semantic_request
        return semantic_request(record)
    if record.get('requestProtocol') == 'desktop-name-discovery-v1':
        from desktop_name_discovery_runtime import request as discovery_request
        return discovery_request(record)
    if record.get('requestProtocol') == 'desktop-name-citation-recovery-v1':
        from desktop_name_citation_recovery import request as citation_request
        return citation_request(record)
    if record['kind'] == 'name-text':
        if len(record['frames']) != 1:
            raise invalid('姓名盲核必须恰好一张原图')
        prompt, schema = names.single_frame_request(record['frames'][0])
        if record.get('requestProtocol') == 'desktop-name-evidence-v1':
            if type(record.get('targetEpisode')) is not int or record['targetEpisode'] <= 0:
                raise invalid('补证盲核请求缺少预算归属目标')
            prompt += '\n<name_evidence_owner>\n' + str(record['targetEpisode']) + '\n</name_evidence_owner>'
        return prompt, schema
    if record['kind'] != 'video':
        raise invalid('姓名来源请求类型无效')
    if record.get('requestProtocol') == 'desktop-name-evidence-v1':
        from desktop_name_evidence import request as evidence_request
        return evidence_request(record)
    from desktop_name_assertions import name_assertion_request
    return name_assertion_request(record['group'], record['frames'], record['nameTexts'])


def request_video(flow, record):
    if (record['kind'] == 'video' and not (record.get('requestProtocol') == 'desktop-name-evidence-v1'
            and record.get('mode') == 'citation-only')):
        return flow.videos[record['targetEpisode']]
    return None


def _wire_order(record):
    """Recover key order only after comparing the exact semantic material."""
    if record['kind'] == 'name-text' or record.get('requestProtocol') == 'desktop-name-citation-recovery-v1':
        return request(record)
    marker = '\n<name_assertion_material>\n'
    prompt = record.get('requestPrompt', '')
    if prompt.count(marker) != 1:
        raise invalid('姓名原视频请求缺少唯一绑定材料')
    from desktop_name_assertions import name_assertion_request
    expected_prompt, expected_schema = request(record)
    try:
        material, end = json.JSONDecoder().raw_decode(prompt.split(marker, 1)[1])
        expected, _ = json.JSONDecoder().raw_decode(expected_prompt.split(marker, 1)[1])
        if (v.digest(material) != v.digest(expected)
                or not prompt.split(marker, 1)[1][end:].startswith('\n</name_assertion_material>')):
            raise ValueError('material')
    except (KeyError, TypeError, ValueError) as error:
        raise invalid('姓名原视频请求材料不能按原输入重放') from error
    # Reuse the wire's authenticated JSON serialization, not its instructions.
    opening, rest = expected_prompt.split(marker, 1)
    _, offset = json.JSONDecoder().raw_decode(rest)
    rebuilt = opening + marker + json.dumps(material, ensure_ascii=False,
        separators=(',', ':')) + rest[offset:]
    return rebuilt, expected_schema


def source(flow, plan, record):
    from desktop_name_proof_cache import authenticated
    return authenticated(flow, 'source', lambda: tag(flow, plan), record,
        lambda: _source_uncached(flow, plan, record))


def _source_uncached(flow, plan, record):
    prompt, schema = _wire_order(record)
    video = request_video(flow, record)
    if video is not None:
        _video(flow, record['targetEpisode'])
    frames = record['frames']
    _frames_valid(flow, frames)
    wire = _wire(prompt, schema, video, frames)
    run = flow._content_block_ancestor(record['runId'])
    actual = run.get('sessions', {}).get(record.get('session'), {})
    receipt = actual.get('nativeVideoReceipt' if video else 'nativeTextReceipt', {})
    profile = PROFILE if video else TEXT_PROFILE
    # The reservation owns the immutable HTTP request. Citation checks and
    # semantic diagnostics are derived later and replayed by the new stage.
    reserved_projection = {key: value for key, value in record.items()
        if key not in ('verificationKeys', 'validationError', 'evidenceFrames')}
    recovered = reservation.validate_recovery(flow, reserved_projection, scope(record),
        marker=MARKER, binding=tag(flow, plan), video=video, frames=frames)
    expected_images = [(str(Path(frame['path']).resolve(strict=True)), frame['sha256']) for frame in frames]
    actual_images = [(frame.get('path'), frame.get('sha256'))
        for frame in receipt.get('originalImageAttachments', [])]
    if (record.get('requestPrompt') != wire or record.get('schemaSha256') != v.digest(schema)
            or record.get('sessionSha256') != v.digest(actual)
            or not recovered and actual.get(MARKER) != tag(flow, plan)
            or actual.get('executionId') != run.get('executionId')
            or actual.get('profile') != profile
            or actual.get('transport') != ('gemini-native-video' if video else 'gemini-native-text')
            or actual.get('inputImages') != len(frames) or actual.get('inputVideos') != int(video is not None)
            or actual.get('httpRequests') != 1 or actual.get('httpRequestBodySent') is not True
            or actual.get('quiescent') is not True or receipt.get('videoIncluded') is not (video is not None)
            or actual_images != expected_images or not provider_matches_bound_session(flow, record['runId'], record.get('session'), receipt, run=run)
            or receipt.get('model') != flow.request['model'] or receipt.get('effort') != 'provider_default'
            or receipt.get('promptSHA256') != hashlib.sha256(wire.encode()).hexdigest()
            or receipt.get('schemaSHA256') != v.digest(schema)
            or receipt.get('callId') != actual.get('attemptId')
            or actual.get('requestHash') != v.digest({'profile': profile,
                'executionId': actual.get('executionId'), 'requestSHA256': receipt.get('requestSHA256')})):
        raise invalid('姓名来源核验缺少精确原生HTTP、原图和请求绑定')
    if video is not None and any(receipt.get(left) != video.get(right) for left, right in
            (('episode', 'episode'), ('videoSHA256', 'sha256'), ('videoBytes', 'sizeBytes'),
             ('durationSeconds', 'durationSeconds'))):
        raise invalid('姓名核验视频与原始目标素材不一致')
    if record['status'] == 'completed':
        if flow.completed_native_source(record.get('sessionSummary', {}), record['session'], record['runId']) != actual:
            raise invalid('姓名核验响应不是实际完成的原生调用')
    elif record['status'] == 'failed':
        if actual.get('status') != 'failed' or actual.get('result') is not None:
            raise invalid('姓名核验失败请求仍有未知结果')
    else:
        raise invalid('姓名核验请求状态未知，禁止重新发送')
    return actual


def text_result(flow, plan, reference):
    from desktop_name_proof_cache import authenticated
    record = reference.get('record', reference)
    binding = lambda: {'kind': reference.get('kind'),
        'plan': None if reference.get('kind') == 'historical-name-text' else tag(flow, plan)}
    return authenticated(flow, 'text', binding, record,
        lambda: _text_result_uncached(flow, plan, reference))


def _text_result_uncached(flow, plan, reference):
    if reference.get('kind') == 'historical-name-text':
        from desktop_identity_evidence_runtime import _blind_text_source
        original = reference['record']
        result = _blind_text_source(flow, original)
        frame, = original['frames']
    else:
        original = reference
        if original.get('kind') != 'name-text' or original.get('status') != 'completed':
            raise invalid('姓名文字证明不是完成的盲核原图请求')
        frame, = original['frames']
        result = names.validate_name_text(source(flow, plan, original)['result'], frame)
    return frame, result


def verified_texts(flow, plan, frames, references):
    """Map original pixels to current attachments without altering old receipts."""
    by_key = {}
    for record in references:
        frame, result = text_result(flow, plan, record)
        key = names.frame_key(frame)
        if key in by_key and by_key[key] != result:
            raise invalid('同一姓名原图存在互相矛盾的盲核字结果')
        by_key[key] = result
    result = {}
    for frame in frames:
        key = names.frame_key(frame)
        if key in by_key:
            result[frame['frameId']] = names.validate_name_text(by_key[key], frame)
    return result
