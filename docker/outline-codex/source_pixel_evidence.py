"""Bounded original pixels in an existing owned source supplement.

Selection uses only the owned contract and its current immutable evidence.
Pixels are observations, never an answer or permission to weaken a facts guard.
"""
from __future__ import annotations

import base64
from copy import deepcopy
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
import uuid

PROFILE = 'owned-source-pixel-evidence-v1'
POLICY = 'owned-source-pixel-evidence-policy-v1'
BINDING_PROFILE = 'source-pixel-evidence-binding-v1'
NATIVE_PROFILE = 'native-gemini-original-video-pixel-evidence-v1'
LABEL = '原MP4辅助像素（非姓名或剧情答案）：'
INSTRUCTION = '这是同一原MP4的原分辨率像素；时间/ID仅定位原授权问题，不能据此认定姓名、动作或剧情。按原合同自行读取原字、动作及主体。'
MAX_IMAGES = 8
MAX_IMAGE_BYTES = 4 * 1024**2
MAX_TOTAL_BYTES = 24 * 1024**2
MAX_PIXELS = 16 * 1024**2
_SHA = re.compile(r'[0-9a-f]{64}')
BINDING_KEYS = {'profile', 'policy', 'logicalPlanSHA256', 'imageBundleSHA256',
    'imageSetSHA256', 'sourceVideoSHA256', 'sourceRawSHA256', 'ownedContractSHA256',
    'inputImages', 'localFramesExtracted', 'helperSources'}
IMAGE_KEYS = {'imageId', 'issueIds', 'sourceEvidenceIds', 'authorizedStart',
    'authorizedEnd', 'requestedTimeSeconds', 'decodedPTSSeconds', 'originalFrameSHA256',
    'originalFrameWidth', 'originalFrameHeight', 'cropRectPixels', 'imageSHA256',
    'imageBytes', 'mimeType'}
RECEIPT_KEYS = {'profile', 'binding', 'logicalPlan', 'images', 'extractionSeconds',
    'programInferredFacts', 'factualAccuracyVerified'}


class PixelEvidenceError(ValueError):
    pass


def _need(ok, message):
    if not ok:
        raise PixelEvidenceError(message)


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def sha(value):
    return hashlib.sha256(value).hexdigest()


def digest(value):
    return sha(_json(value).encode('utf-8'))


def _number(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def helper_sources():
    return {'source_pixel_evidence.py': sha(Path(__file__).read_bytes())}


def owned_request(prompt):
    """Rebuild either existing owned full patch or locked sparse completion."""
    import source_field_repair as repair
    from compact_native_patch_schema import _owned_contract
    if isinstance(prompt, str) and prompt.startswith(repair._SPARSE_PROOF_PROMPT_PREFIX):
        decoder = json.JSONDecoder(object_pairs_hook=repair._sparse_unique_pairs,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError('nonfinite owned value')))
        payload, _ = decoder.raw_decode(prompt[len(repair._SPARSE_PROOF_PROMPT_PREFIX):])
        _need(isinstance(payload, dict) and set(payload) == {
            'videoBinding', 'protocolCorrectionSpec', 'previousPatch', 'updateSlots'},
            '辅助像素稀疏补证包未闭合')
        video, spec, previous = payload['videoBinding'], payload['protocolCorrectionSpec'], payload['previousPatch']
        projected = deepcopy(spec['sourceProjection'])
        contract = {'episode': video['episode'], 'videoSha256': video['sha256'],
            'durationSeconds': video['durationSeconds'], 'sourceRawSha256': spec['sourceRawSha256'],
            'issueSetSha256': spec['issueSetSha256'], 'issues': deepcopy(spec['sourceIssues']),
            'projected': projected, 'projectedSha256': digest(projected), 'projectionLog': []}
        schema = repair.citation_sparse_schema(contract, video, spec, previous)
        checked, _, _ = repair.citation_sparse_owned_request(prompt, schema, video)
        return checked, video, schema
    return _owned_contract(prompt)


def _owned(prompt, schema, video):
    owned, expected_video, expected_schema = owned_request(prompt)
    _need(expected_schema == schema, '辅助像素不属于原补证完整输出合同')
    _need(expected_video == {key: video[key] for key in ('episode', 'sha256', 'durationSeconds')},
        '辅助像素原MP4与补证合同不同')
    return owned


def logical_plan(prompt, schema, video):
    """An unchanged owned prompt is authoritative; no free-form image hints."""
    owned = _owned(prompt, schema, video)
    facts = owned['projected']
    evidence = {row['id']: row for row in facts['evidence']}
    events = {row['id']: row for row in facts['events']}
    people = {row['id']: row for row in facts['persons']}
    import source_field_repair as repair
    sparse_issue_ids = None
    if schema.get('properties', {}).get('protocol', {}).get('const') == repair.SPARSE_PROOF_PROTOCOL:
        _, spec, previous = repair.citation_sparse_owned_request(prompt, schema, video)
        sparse_issue_ids = {row['issueId'] for row in repair.citation_sparse_slots(owned, video, spec, previous)}
    candidates, eligible = [], False
    for issue in sorted(owned['issues'], key=lambda item: item['id']):
        if sparse_issue_ids is not None and issue['id'] not in sparse_issue_ids:
            continue
        kind, field, target = issue['targetKind'], issue['field'], issue['targetId']
        if kind == 'person' and field in ('name', 'identity'):
            rows = [row for row in evidence.values() if any(target in row[key]
                for key in ('personIds', 'mentionedPersonIds', 'visiblePersonIds'))
                and row['kind'] in ('subtitle', 'visual')]
            rank = 0 if field == 'name' else 1
            preferred = issue.get('metadata', {}).get('primarySuggestedWindow')
            def name_order(row):
                suggested = (isinstance(preferred, dict) and set(preferred) == {'start', 'end'}
                    and _number(preferred['start']) and _number(preferred['end'])
                    and issue['start'] <= preferred['start'] <= preferred['end'] <= issue['end']
                    and max(row['start'], preferred['start']) <= min(row['end'], preferred['end']))
                material = row['text'] if row['kind'] == 'subtitle' else row['observation']
                # A literal in the immutable observation locates a candidate
                # caption; the image model still decides its true spelling.
                caption_candidate = any(len(people[target][key].strip()) >= 2
                    and people[target][key] in material for key in ('name', 'nameEvidence'))
                return (not suggested, not caption_candidate, row['kind'] != 'subtitle',
                    target not in row['mentionedPersonIds'], target not in row['personIds'],
                    row['end'] - row['start'], row['start'], row['id'])
        elif kind == 'event' and field in ('action', 'sourceConsistency'):
            rows = [evidence[key] for key in events[target]['evidenceIds'] if key in evidence
                and evidence[key]['kind'] in ('visual', 'subtitle', 'speech')]
            rank = 2 if field == 'action' else 3
        else:
            continue
        eligible = True
        # Rank only references within this issue's authorized window. A narrow
        # name conflict must not be buried behind non-overlapping identity rows.
        rows = [row for row in rows if max(issue['start'], row['start']) <= min(issue['end'], row['end'])]
        rows.sort(key=name_order if rank < 2 else lambda row:
            (row['kind'] != 'visual', row['kind'] != 'subtitle', row['start'], row['id']))
        for row_index, row in enumerate(rows):
            start, end = max(issue['start'], row['start']), min(issue['end'], row['end'])
            if start >= end:
                continue
            # Name questions get two interior observations; actions get one.
            fractions = (.05, .75) if rank < 2 else (.5,)
            for fraction_index, fraction in enumerate(fractions):
                requested = round(start + (end - start) * fraction, 6)
                if not start < requested < end:
                    continue
                candidates.append((row_index + fraction_index, rank, requested, issue['id'], row['id'], start, end))
    if not candidates:
        _need(not eligible, '已授权姓名/动作问题缺可安全定位的原证据span，禁止无像素降级')
        return None
    slots, priorities = {}, {}
    weights = {issue['id']: (4 if issue['field'] in ('name', 'action') else
        3 if issue['field'] == 'identity' else 2) for issue in owned['issues']}
    for candidate in sorted(candidates):
        priority, rank, requested, _, _, _, _ = candidate
        if requested in slots:
            continue
        # One existing requested instant can serve multiple already-owned
        # direct references, only when every reference authorizes this instant.
        refs = [row for row in candidates if row[5] < requested < row[6]]
        slots[requested] = {'issueIds': sorted({row[3] for row in refs}),
            'sourceEvidenceIds': sorted({row[4] for row in refs}),
            'authorizedStart': max(row[5] for row in refs),
            'authorizedEnd': min(row[6] for row in refs), 'requestedTimeSeconds': requested}
        priorities[requested] = (priority, rank, requested)
    selected, covered = {}, set()
    # Prefer coverage of distinct authorized name/action questions before
    # spending the finite eight-image budget on another view of one question.
    while len(selected) < MAX_IMAGES:
        remaining = [t for t, slot in slots.items() if t not in selected
            and set(slot['issueIds']) - covered]
        if not remaining:
            break
        requested = min(remaining, key=lambda t: (
            -sum(weights[i] for i in set(slots[t]['issueIds']) - covered),
            -len(set(slots[t]['issueIds']) - covered), *priorities[t]))
        selected[requested] = slots[requested]
        covered.update(slots[requested]['issueIds'])
    for requested in sorted(slots, key=lambda t: priorities[t]):
        if len(selected) >= MAX_IMAGES:
            break
        if requested not in selected:
            selected[requested] = slots[requested]
    frames = [dict(slot, imageId='pixel-' + str(index))
        for index, slot in enumerate(sorted(selected.values(), key=lambda slot: slot['requestedTimeSeconds']), 1)]
    return {'profile': PROFILE, 'policy': POLICY,
        'video': {key: video[key] for key in ('episode', 'sha256', 'durationSeconds')},
        'sourceRawSHA256': owned['sourceRawSha256'], 'ownedContractSHA256': digest(owned),
        'frames': frames, 'limits': {'maxImages': MAX_IMAGES, 'maxImageBytes': MAX_IMAGE_BYTES,
            'maxTotalBytes': MAX_TOTAL_BYTES}, 'selectionUsesOnlyOwnedEvidence': True,
        'fullOriginalMP4Required': True, 'pixelTransform': 'decoded-rgb-full-frame-no-resampling'}


class DecoderOwner:
    """One scoped media client; normal manager cancellation owns its process."""
    def __init__(self, context):
        from copy import copy
        self.context = copy(context)
        self.context.client_scope = 'source-pixel-' + uuid.uuid4().hex[:20]
        self.process = None
        self._lock, self._stop = threading.RLock(), threading.Event()
        context.manager.register_client(context.run_id, self)

    def bind(self, process):
        from codex_rpc import process_identity
        with self._lock:
            self.process = process
            identity = process_identity(process.pid)
            _need(identity is not None, '原像素解码进程没有可恢复的Linux身份')
            self.context.persist(process={'scope': self.context.client_scope,
                'pid': process.pid, 'identity': identity, 'members': [identity]})
            if self._stop.is_set():
                self.cancel()
                from run_store import RunCancelled
                raise RunCancelled()

    def is_quiescent(self):
        with self._lock:
            return self.process is None or self.process.poll() is not None

    def cancel(self):
        self._stop.set()
        with self._lock:
            if self.process is not None:
                _terminate(self.process)
            return self.is_quiescent()

    close = cancel


def _terminate(process):
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=2)


def _run(argv, check, deadline, owner=None):
    """No shell, bounded output files, and every cancellation kills and joins."""
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=output,
            stderr=errors, start_new_session=True)
        try:
            if owner is not None:
                owner.bind(process)
            while process.poll() is None:
                check()
                if time.monotonic() >= deadline:
                    raise PixelEvidenceError('原像素提取达到同一补证阶段时限')
                time.sleep(.05)
            check()
            _need(process.returncode == 0, '原MP4像素解码失败（退出码%d）' % process.returncode)
            output.seek(0, os.SEEK_END); total = output.tell()
            _need(total <= MAX_IMAGE_BYTES, '原像素PNG超过单图字节预算')
            output.seek(0); raw = output.read()
            errors.seek(0, os.SEEK_END); count = errors.tell()
            _need(count <= 2 * 1024**2, '原像素解码诊断超过预算')
            errors.seek(0); diagnostic = errors.read().decode('utf-8', errors='strict')
            return raw, diagnostic
        finally:
            _terminate(process)


def _png(raw):
    _need(type(raw) is bytes and len(raw) <= MAX_IMAGE_BYTES and raw[:8] == b'\x89PNG\r\n\x1a\n',
        '辅助原像素必须是预算内完整PNG')
    from PIL import Image
    with Image.open(io.BytesIO(raw)) as image:
        width, height = image.size
        _need(width > 0 and height > 0 and width * height <= MAX_PIXELS,
            '原像素PNG尺寸超预算')
        _need(image.format == 'PNG' and image.mode == 'RGB', '原像素PNG必须保持decoded RGB')
        image.load()
    return width, height


def prepare(prompt, schema, video, run_dir, check, deadline, *, context=None):
    plan = logical_plan(prompt, schema, video)
    if plan is None:
        return None
    path = Path(video['path'])
    _need(path.is_absolute() and path.is_file() and not path.is_symlink()
        and path.resolve(strict=True) == path, '辅助像素原MP4必须为已绑定真实路径')
    # Use exactly the original byte verifier, including no-follow and stat ties.
    from native_gemini_video_transport import NativeGeminiVideoClient
    verifier = SimpleNamespace(_require_active=check)
    original = NativeGeminiVideoClient._video_bytes(verifier, video)
    del original
    begun = time.monotonic()
    directory = Path(run_dir).resolve() / 'source-pixel-evidence' / digest(plan)
    directory.mkdir(parents=True, exist_ok=True)
    images, files, total = [], [], 0
    owner = DecoderOwner(context) if context is not None else None
    for slot in plan['frames']:
        check()
        t = slot['requestedTimeSeconds']
        raw, diagnostic = _run(['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'info',
            '-threads', '1', '-ss', format(t, '.6f'), '-copyts', '-start_at_zero',
            '-noautorotate', '-i', str(path), '-an',
            '-vf', 'select=gte(t\\,%s),showinfo' % format(t, '.6f'),
            '-frames:v', '1', '-fps_mode', 'vfr', '-pix_fmt', 'rgb24',
            '-f', 'image2pipe', '-vcodec', 'png', 'pipe:1'], check, deadline, owner)
        pts = re.findall(r'\bpts_time:([0-9.+-eE]+)', diagnostic)
        _need(bool(pts), '原像素解码没有实际PTS')
        decoded = float(pts[0])
        _need(_number(decoded) and slot['authorizedStart'] <= decoded <= slot['authorizedEnd']
            and decoded >= t - .000001, '实际decoded PTS超出原授权证据窗口')
        width, height = _png(raw)
        total += len(raw); _need(total <= MAX_TOTAL_BYTES, '原像素PNG总字节超预算')
        item = dict(slot, decodedPTSSeconds=decoded, originalFrameSHA256=sha(raw),
            originalFrameWidth=width, originalFrameHeight=height, cropRectPixels=[0, 0, width, height],
            imageSHA256=sha(raw), imageBytes=len(raw), mimeType='image/png')
        file = directory / (slot['imageId'] + '.png')
        if file.exists():
            _need(not file.is_symlink() and file.read_bytes() == raw, '已保存原像素文件与同源解码不同')
        else:
            file.write_bytes(raw)
        images.append(item); files.append(str(file))
    # Reject changed source bytes; do not keep a partial old-source attachment.
    NativeGeminiVideoClient._video_bytes(verifier, video)
    immutable = {'profile': PROFILE, 'logicalPlan': plan, 'images': images,
        'helperSources': helper_sources()}
    binding = {'profile': BINDING_PROFILE, 'policy': POLICY,
        'logicalPlanSHA256': digest(plan), 'imageBundleSHA256': digest(immutable),
        'imageSetSHA256': digest(images), 'sourceVideoSHA256': video['sha256'],
        'sourceRawSHA256': plan['sourceRawSHA256'], 'ownedContractSHA256': plan['ownedContractSHA256'],
        'inputImages': len(images), 'localFramesExtracted': len(images), 'helperSources': helper_sources()}
    receipt = {'profile': PROFILE, 'binding': binding, 'logicalPlan': plan, 'images': images,
        'extractionSeconds': round(time.monotonic() - begun, 6),
        'programInferredFacts': False, 'factualAccuracyVerified': False}
    validate_receipt(receipt, prompt=prompt, schema=schema, video=video)
    return {'receipt': receipt, 'files': files}


def validate_binding(binding):
    _need(isinstance(binding, dict) and set(binding) == BINDING_KEYS
        and binding['profile'] == BINDING_PROFILE and binding['policy'] == POLICY,
        '原像素binding字段或profile不同')
    _need(all(isinstance(binding[key], str) and _SHA.fullmatch(binding[key])
        for key in BINDING_KEYS if key.endswith('SHA256')), '原像素binding哈希无效')
    _need(type(binding['inputImages']) is int and 1 <= binding['inputImages'] <= MAX_IMAGES
        and type(binding['localFramesExtracted']) is int
        and binding['localFramesExtracted'] == binding['inputImages'], '原像素实际计数不同')
    _need(isinstance(binding['helperSources'], dict) and set(binding['helperSources']) == {'source_pixel_evidence.py'}
        and isinstance(binding['helperSources']['source_pixel_evidence.py'], str)
        and _SHA.fullmatch(binding['helperSources']['source_pixel_evidence.py']), '原像素helper manifest不完整')
    return deepcopy(binding)


def validate_receipt(receipt, *, prompt=None, schema=None, video=None):
    _need(isinstance(receipt, dict) and set(receipt) == RECEIPT_KEYS and receipt['profile'] == PROFILE
        and receipt['programInferredFacts'] is False and receipt['factualAccuracyVerified'] is False
        and _number(receipt['extractionSeconds']), '原像素receipt字段或声明不同')
    binding = validate_binding(receipt['binding']); plan = receipt['logicalPlan']; images = receipt['images']
    _need(isinstance(plan, dict) and digest(plan) == binding['logicalPlanSHA256']
        and isinstance(images, list) and len(images) == binding['inputImages']
        and digest(images) == binding['imageSetSHA256'], '原像素plan/图片集合绑定不同')
    _need(digest({'profile': PROFILE, 'logicalPlan': plan, 'images': images,
        'helperSources': binding['helperSources']}) == binding['imageBundleSHA256'], '原像素bundle哈希不同')
    _need(plan['sourceRawSHA256'] == binding['sourceRawSHA256']
        and plan['ownedContractSHA256'] == binding['ownedContractSHA256']
        and plan['video']['sha256'] == binding['sourceVideoSHA256'], '原像素原来源绑定不同')
    _need(len(plan['frames']) == len(images), '原像素帧plan数量不同')
    for item, slot in zip(images, plan['frames']):
        _need(isinstance(item, dict) and set(item) == IMAGE_KEYS
            and all(item[key] == value for key, value in slot.items()), '原像素帧与机械plan不同')
        _need(_number(item['decodedPTSSeconds'])
            and item['authorizedStart'] <= item['decodedPTSSeconds'] <= item['authorizedEnd']
            and item['decodedPTSSeconds'] >= item['requestedTimeSeconds'] - .000001,
            '原像素PTS没有落在授权scope')
        _need(type(item['imageBytes']) is int and 0 < item['imageBytes'] <= MAX_IMAGE_BYTES
            and item['mimeType'] == 'image/png' and item['originalFrameSHA256'] == item['imageSHA256']
            and isinstance(item['imageSHA256'], str) and _SHA.fullmatch(item['imageSHA256'])
            and type(item['originalFrameWidth']) is int and type(item['originalFrameHeight']) is int
            and 0 < item['originalFrameWidth'] * item['originalFrameHeight'] <= MAX_PIXELS
            and item['cropRectPixels'] == [0, 0, item['originalFrameWidth'], item['originalFrameHeight']],
            '原像素帧SHA/尺寸/完整像素矩形不同')
    _need(sum(item['imageBytes'] for item in images) <= MAX_TOTAL_BYTES, '原像素总字节超预算')
    if prompt is not None:
        _need(logical_plan(prompt, schema, video) == plan, '原像素plan不是当前同一owned补证')
    return deepcopy(receipt)


def parts(bundle, prompt, schema, video):
    receipt = validate_receipt(bundle['receipt'], prompt=prompt, schema=schema, video=video)
    _need(receipt['binding']['helperSources'] == helper_sources(), '原像素当前helper版本不同')
    _need(len(bundle['files']) == len(receipt['images']), '原像素文件数不同')
    result = []
    for path, image in zip(bundle['files'], receipt['images']):
        file = Path(path)
        _need(file.is_absolute() and file.is_file() and not file.is_symlink(), '原像素文件不是真实只读来源')
        raw = file.read_bytes()
        _need(sha(raw) == image['imageSHA256'] and len(raw) == image['imageBytes']
            and list(_png(raw)) == [image['originalFrameWidth'], image['originalFrameHeight']],
            '原像素PNG字节与提取receipt不同')
        label = {'profile': PROFILE, 'binding': receipt['binding'], 'logicalPlan': receipt['logicalPlan'],
            'image': image, 'instruction': INSTRUCTION}
        result.extend([{'text': LABEL + _json(label)},
            {'inlineData': {'mimeType': 'image/png', 'data': base64.b64encode(raw).decode('ascii')}}])
    return result


def validate_payload_parts(parts_value, prompt, schema, video):
    _need(isinstance(parts_value, list) and 1 <= len(parts_value) // 2 <= MAX_IMAGES
        and len(parts_value) % 2 == 0, '原像素payload parts数量不同')
    images, bindings, plans = [], [], []
    for offset in range(0, len(parts_value), 2):
        label, inline = parts_value[offset:offset + 2]
        _need(isinstance(label, dict) and set(label) == {'text'}
            and isinstance(label['text'], str) and label['text'].startswith(LABEL), '原像素标签不是闭合程序标签')
        meta = json.loads(label['text'][len(LABEL):])
        _need(set(meta) == {'profile', 'binding', 'logicalPlan', 'image', 'instruction'} and meta['profile'] == PROFILE
            and meta['instruction'] == INSTRUCTION
            and label['text'] == LABEL + _json(meta), '原像素标签字段或canonical形式不同')
        _need(isinstance(inline, dict) and set(inline) == {'inlineData'}
            and isinstance(inline['inlineData'], dict) and set(inline['inlineData']) == {'mimeType', 'data'}
            and inline['inlineData']['mimeType'] == 'image/png', '原像素图片part MIME不同')
        _need(isinstance(inline['inlineData']['data'], str)
            and len(inline['inlineData']['data']) <= 4 * ((MAX_IMAGE_BYTES + 2) // 3), '原像素base64字节超预算')
        raw = base64.b64decode(inline['inlineData']['data'], validate=True); image = meta['image']
        _need(len(raw) == image['imageBytes'] and sha(raw) == image['imageSHA256']
            and list(_png(raw)) == [image['originalFrameWidth'], image['originalFrameHeight']], '原像素payload PNG与SHA不一致')
        images.append(image); bindings.append(meta['binding']); plans.append(meta['logicalPlan'])
    _need(all(item == bindings[0] for item in bindings) and all(item == plans[0] for item in plans),
        '原像素multipart绑定并非同一bundle')
    receipt = {'profile': PROFILE, 'binding': bindings[0], 'logicalPlan': plans[0], 'images': images,
        'extractionSeconds': 0, 'programInferredFacts': False, 'factualAccuracyVerified': False}
    validate_receipt(receipt, prompt=prompt, schema=schema, video=video)
    _need(bindings[0]['helperSources'] == helper_sources(), '原像素gateway helper版本不匹配')
    return bindings[0]
