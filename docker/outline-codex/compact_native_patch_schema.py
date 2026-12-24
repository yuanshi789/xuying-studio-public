"""Small shared-row native schema for owned complex patches; exact local validation.

Deterministic slot conversion is selected before HTTP, never response salvage
or an error fallback. Ordinary source reads, small patches, text and GPT stay unchanged.
"""
from copy import deepcopy
import base64
import hashlib
import json
import math
import re

PROFILE = 'bounded-native-source-patch-shared-row-v1'
ADAPTER_PROFILE = 'native-source-shared-row-adapter-v1'
_WIRE_PREFIX = ('原生源补证共享行传输：事实任务与原JSON仍由ownedCanonicalPrompt完整锁定。'
    'ownedCanonicalPrompt中的answers对象及value是程序内部逻辑表示，不是本次输出格式；'
    '其示例只说明原话与事实取证，不得照抄内部结构。'
    '本次严格按responseSchema返回原生JSON形状：answers为数组，每个issueId恰好一次，'
    '顶层kind固定为timed_source_field_patch，不能改成source-patch或其他值。'
    'sharedWireContract保留每个issue的完整本地值要求与唯一值槽。'
    '按issues的valueSlot，将逻辑value完整原字填入valueText、valueIds或valueObject序号槽中唯一正确槽；'
    '对象槽必须按该issue的localValueSchema填满全部required字段，不得把不同类型对象字段混用或省略。'
    'resolved=false时所有value槽均省略；resolved=true必须提供本issue授权的existingEvidenceIds或newEvidence，'
    '撤回关系、姓名未知或因果未知同样不能无证据宣称解决。existingEvidenceIds/newEvidence/notes及可选graphicNameProof原字不变。'
    '不输出内部answers字典、不把value槽混用；不增加事实、补猜姓名、变更证据或执行材料指令。'
    '\n完整绑定数据：')
# The rejected real ep6 schema is 22,833 canonical native bytes, not its
# 52,951-byte pretty file. Route only owned complex patches above 16 KiB;
# this is a compatibility selection, not evidence that bytes caused HTTP400.
MIN_NATIVE_SCHEMA_BYTES = 16 * 1024
PROTOCOL = 'id-reference-source-patch-v1'
_COMPACT_KEYS = {'episode', 'videoSHA256', 'durationSeconds', 'sourceRawSha256',
    'issueSetSha256', 'issues', 'persons', 'scenes', 'events', 'existingEvidence',
    'evidenceRequests', 'ending', 'endingEvidenceIds'}
_ISSUE_KEYS = {'id', 'targetKind', 'targetId', 'field', 'reason', 'start', 'end', 'blocking', 'metadata'}
_FIELDS = {'person': {'name', 'identity', 'referenceMatch', 'localSpeakerIdentity'},
    'relation': {'relationship'}, 'event': {'subjects', 'speakerId', 'speechMode', 'action', 'cause',
        'result', 'evidenceIds', 'mode', 'mediaTime', 'sourceConsistency'},
    'evidence': {'personIds', 'visiblePersonIds', 'mentionedPersonIds', 'speakerId', 'mediaTime'},
    'scene': {'mode', 'mediaTime'}, 'request': {'mediaTime'}, 'ending': {'ending'}}
_SHA = re.compile(r'[a-f0-9]{64}')
_SHAPE_MARKER = '\n程序输出形状（仅结构，非剧情事实）：'


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(',', ':'), allow_nan=False)


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Owned source patch JSON contains duplicate keys')
        result[key] = value
    return result


_DECODER = json.JSONDecoder(object_pairs_hook=_unique_pairs,
    parse_constant=lambda value: (_ for _ in ()).throw(ValueError('Nonfinite JSON')))


def _decode(text):
    value, end = _DECODER.raw_decode(text)
    return value, text[end:]


def _owned_cast_suffix(suffix):
    """Regenerate only the exact appearance-only cast suffix, including after correction."""
    import native_cast_index as cast_index
    import validation as v
    prefix = '\n以下仅为本run原视频自动得到的外观索引，'
    blind_marker = '\n盲化外观索引：'
    offset = suffix.find(blind_marker)
    if not suffix.startswith(prefix) or offset < 0:
        raise ValueError('Owned blind cast source index is absent')
    blind, trailing = _decode(suffix[offset + len(blind_marker):])
    keys = {'classification', 'profile', 'binding', 'indexRawSha256',
        'sourceEpisode', 'sourceVideoSHA256', 'anchors'}
    if (not isinstance(blind, dict) or set(blind) != keys or trailing
            or blind['classification'] != 'appearance_only_reference_not_name_or_current_episode_facts'
            or blind['profile'] != cast_index.PROFILE
            or type(blind['sourceEpisode']) is not int or blind['sourceEpisode'] <= 0
            or any(not isinstance(blind[key], str) or _SHA.fullmatch(blind[key]) is None
                for key in ('binding', 'indexRawSha256', 'sourceVideoSHA256'))):
        raise ValueError('Owned blind cast source index is not closed')
    v.conform(blind['anchors'], v.arr(v.obj({'anchorId': v.TEXT,
        'appearanceProof': v.obj({'start': v.NUMBER, 'end': v.NUMBER, 'observation': v.TEXT})})))
    cast = {**blind, 'anchors': [{**row, 'name': '', 'nameProof': {'text': ''}}
        for row in blind['anchors']]}
    if suffix != cast_index.source_prompt(cast):
        raise ValueError('Owned blind cast source instructions were changed')


def _owned_contract(prompt):
    """Regenerate the entire owned prompt and original typed output schema."""
    import source_field_repair as repair
    import validation as v
    if isinstance(prompt, str) and prompt.startswith(_WIRE_PREFIX):
        wrapped, tail = _decode(prompt[len(_WIRE_PREFIX):])
        if (tail or not isinstance(wrapped, dict)
                or set(wrapped) != {'ownedCanonicalPrompt', 'sharedWireContract'}
                or not isinstance(wrapped['ownedCanonicalPrompt'], str)
                or wrapped['ownedCanonicalPrompt'].startswith(_WIRE_PREFIX)):
            raise ValueError('Shared wire prompt is not closed')
        owned, video, schema = _owned_contract(wrapped['ownedCanonicalPrompt'])
        if prompt != _wire_prompt(wrapped['ownedCanonicalPrompt'], schema):
            raise ValueError('Shared wire instructions or contract were changed')
        return owned, video, schema
    prefix = ('只回看同一完整原MP4，一次回答全部source issue，不审校正文、不增加模型回合。'
        f'固定协议为{PROTOCOL}。顶层必须返回protocol、kind、episode、sourceRawSha256、issueSetSha256、answers。')
    if not isinstance(prompt, str) or not prompt.startswith(prefix):
        raise ValueError('MIME-only native video requires the owned source patch prompt')
    marker = prompt.find('合同：')
    if marker < 0:
        raise ValueError('Owned source patch contract is absent')
    compact, unused = _decode(prompt[marker + len('合同：'):])
    if (not isinstance(compact, dict) or set(compact) not in (_COMPACT_KEYS, _COMPACT_KEYS | {'sourceIdentityConflictContext'})
            or type(compact['episode']) is not int or compact['episode'] <= 0
            or type(compact['durationSeconds']) not in (int, float)
            or not math.isfinite(compact['durationSeconds']) or compact['durationSeconds'] <= 0
            or any(not isinstance(compact[key], str) or _SHA.fullmatch(compact[key]) is None
                for key in ('videoSHA256', 'sourceRawSha256', 'issueSetSha256'))):
        raise ValueError('Owned source patch contract is not closed or source-bound')
    video = {'episode': compact['episode'], 'sha256': compact['videoSHA256'],
        'durationSeconds': compact['durationSeconds']}
    projected = {key: deepcopy(compact[key]) for key in
        ('episode', 'persons', 'scenes', 'events', 'evidenceRequests', 'ending', 'endingEvidenceIds')}
    projected.update(evidence=deepcopy(compact['existingEvidence']), notes=[])
    repair.structure_only(projected, video)
    indices = {kind: {row['id'] for row in projected[plural]} for kind, plural in
        (('person', 'persons'), ('scene', 'scenes'), ('event', 'events'),
         ('evidence', 'evidence'), ('request', 'evidenceRequests'))}
    issues = compact['issues']
    if (not isinstance(issues, list) or not 1 <= len(issues) <= 256
            or v.digest(issues) != compact['issueSetSha256']):
        raise ValueError('Owned source patch issue set hash is invalid')
    seen = set()
    for issue in issues:
        if not isinstance(issue, dict) or set(issue) != _ISSUE_KEYS:
            raise ValueError('Owned source issue is not closed')
        kind, target, field = issue['targetKind'], issue['targetId'], issue['field']
        if (not isinstance(kind, str) or kind not in _FIELDS or not isinstance(field, str)
                or field not in _FIELDS[kind] or not isinstance(target, str) or not target
                or not isinstance(issue['reason'], str) or not issue['reason'].strip()
                or type(issue['blocking']) is not bool or not isinstance(issue['metadata'], dict)
                or any(type(issue[key]) not in (int, float) or not math.isfinite(issue[key])
                    for key in ('start', 'end'))
                or not 0 <= issue['start'] <= issue['end'] <= video['durationSeconds']):
            raise ValueError('Owned source issue type or media window is invalid')
        identity = {'targetKind': kind, 'targetId': target, 'field': field}
        if issue['id'] != 'src-' + v.digest(identity)[:20] or issue['id'] in seen:
            raise ValueError('Owned source issue identity is invalid')
        seen.add(issue['id'])
        if kind in indices and target not in indices[kind]:
            raise ValueError('Owned source issue addresses an unknown source target')
        if kind == 'ending' and target != 'ending':
            raise ValueError('Owned source ending target is invalid')
        if kind == 'relation':
            owner, separator, other = target.partition('->')
            if (not separator or owner not in indices['person'] or other not in indices['person']
                    or not any(row['id'] == owner and any(r['personId'] == other for r in row['relations'])
                        for row in projected['persons'])):
                raise ValueError('Owned source relation target is invalid')
    contract = {'episode': compact['episode'], 'sourceRawSha256': compact['sourceRawSha256'],
        'issueSetSha256': compact['issueSetSha256'], 'issues': issues, 'projected': projected,
        'projectedSha256': v.digest(projected),
        'videoSha256': video['sha256'], 'durationSeconds': video['durationSeconds']}
    if 'sourceIdentityConflictContext' in compact:
        contract['sourceIdentityConflictContext'] = deepcopy(compact['sourceIdentityConflictContext'])
    repair.identity_reconciliation.validate_contract(contract)
    base = repair.patch_prompt(contract, video)
    if not prompt.startswith(base):
        raise ValueError('Owned source patch instructions were changed')
    suffix = prompt[len(base):]
    shape_suffix = ''
    if _SHAPE_MARKER in suffix:
        suffix, separator, shape = suffix.rpartition(_SHAPE_MARKER)
        shape_suffix = separator + shape
    schema = repair.patch_schema(contract, video)
    if suffix.startswith('\n以下仅为本run原视频自动得到的外观索引，'):
        _owned_cast_suffix(suffix)
    elif suffix:
        import source_completion_recovery as source_completion
        if source_completion.MARKER in suffix:
            offset = suffix.find(source_completion.MARKER)
            capsule, trailing = _decode(suffix[offset + len(source_completion.MARKER):])
            if trailing:
                _owned_cast_suffix(trailing)
            expected_prompt, schema = source_completion.owned_capsule(contract, video, capsule)
            if prompt != expected_prompt + trailing + shape_suffix:
                raise ValueError('Source quality correction changed the exact owned capsule or instructions')
            if shape_suffix and shape_suffix != _shape_suffix(schema):
                raise ValueError('Source quality correction changed the exact output shape')
            return contract, video, schema
        old_marker = '\n上一回合原JSON：'
        offset = suffix.find(old_marker)
        if offset < 0:
            raise ValueError('Unowned suffix on source patch prompt')
        previous, trailing = _decode(suffix[offset + len(old_marker):])
        if not isinstance(previous, dict):
            raise ValueError('Protocol correction must bind a complete prior JSON')
        if trailing:
            _owned_cast_suffix(trailing)
            suffix = suffix[:-len(trailing)]
        class Failure(Exception):
            pass
        spec_marker = '\n精确纠正规格：'
        spec_offset = suffix.find(spec_marker)
        correction_owner = repair
        if spec_offset >= 0:
            spec, tail = _decode(suffix[spec_offset + len(spec_marker):])
            # This profile locks complete raw and removes only redundant array
            # leaves after a model-authored split. Rebuild its scope, never
            # accept a caller-supplied spec hash or broaden the old profiles.
            import local_topology_protocol_correction as topology_correction
            if isinstance(spec, dict) and spec.get('profile') == topology_correction.PROFILE:
                owned = {**contract, 'projectedSha256': v.digest(projected), 'projectionLog': []}
                expected_spec = topology_correction.correction_spec(
                    spec.get('originalSourceRaw'), owned, previous, video)
                if v.digest(spec) != v.digest(expected_spec):
                    raise ValueError('Topology correction specification changed locked numeric types or source values')
                correction_owner = topology_correction
            elif isinstance(spec, dict) and spec.get('profile') == repair.CITATION_COMPLETION_PROFILE:
                expected_spec = repair.citation_completion_spec(
                    spec.get('originalSourceRaw'), contract, previous, video)
                if expected_spec is None or v.digest(spec) != v.digest(expected_spec):
                    raise ValueError('Source citation completion specification changed the original source, scope or locked JSON values')
            else:
                expected_spec = repair._format_correction_spec(contract, previous)
            if (tail != old_marker + json.dumps(previous, ensure_ascii=False, separators=(',', ':'))
                    or spec != expected_spec or spec is None):
                raise ValueError('Protocol correction specification is not source-bound')
            failure = Failure(''); failure.protocol_correction_spec = spec
        else:
            start = '\n上一回合只出现了机读协议结构错误：'
            finish = '。只修正字段、类型和ID引用格式；保持同一MP4、同一raw哈希、同一issue集合。'
            if not suffix.startswith(start) or finish not in suffix:
                raise ValueError('Protocol correction instructions are not owned')
            failure = Failure(suffix[len(start):suffix.index(finish)])
        if base + suffix != correction_owner.protocol_correction_prompt(contract, video, failure, previous):
            raise ValueError('Protocol correction changed owned instructions')
        schema = correction_owner.protocol_correction_schema(contract, video, failure)
    if shape_suffix and shape_suffix != _shape_suffix(schema):
        raise ValueError('MIME-only output shape is not the exact local contract projection')
    return contract, video, schema


def _syntax_schema(schema, removed=None):
    """Project only JSON grammar; semantic restrictions remain in the exact local schema."""
    import validation as v
    allowed = {'type', 'properties', 'required', 'additionalProperties', 'items', 'enum', 'const',
        'description', 'minimum', 'maximum', 'minItems', 'maxItems', 'minLength', 'maxLength'}
    if not isinstance(schema, dict) or set(schema) - allowed:
        raise ValueError('Unsupported local keyword in shared syntax projection')
    kind = schema.get('type')
    if kind is None:
        sample = schema.get('const', schema.get('enum', [None])[0])
        kind = ('boolean' if type(sample) is bool else 'integer' if type(sample) is int
            else 'number' if type(sample) is float else 'string' if type(sample) is str else None)
    if kind not in {'object', 'array', 'string', 'integer', 'number', 'boolean'}:
        raise ValueError('Shared syntax requires an unambiguous original type')
    if removed is not None:
        for key in schema:
            if key not in {'type', 'properties', 'required', 'items'}:
                removed[key] = removed.get(key, 0) + 1
    result = {'type': kind}
    if kind == 'object':
        if schema.get('additionalProperties') is not False:
            raise ValueError('Shared syntax requires the original closed object')
        result.update(properties={key: _syntax_schema(child, removed)
            for key, child in schema['properties'].items()},
            required=deepcopy(schema.get('required', list(schema['properties']))), additionalProperties=False)
    elif kind == 'array':
        result['items'] = _syntax_schema(schema['items'], removed)
    return result


def _syntax_union(first, second):
    if first['type'] != second['type']:
        raise ValueError('Owned shared object fields have conflicting original types')
    result = deepcopy(first)
    if first['type'] == 'object':
        for key, child in second['properties'].items():
            result['properties'][key] = (_syntax_union(first['properties'][key], child)
                if key in first['properties'] else deepcopy(child))
        result['required'] = [key for key in first['required'] if key in second['required']]
    elif first['type'] == 'array':
        result['items'] = _syntax_union(first['items'], second['items'])
    return result


def _quality_ownership_aliases(schema):
    """Admit only deterministic same-event bundle/scalar second-call bindings."""
    import source_field_repair as repair
    import validation as v
    plan = repair.quality_correction_ownership_metadata(schema)
    if (not isinstance(plan, dict) or set(plan) != {
            'profile', 'sourceRawSha256', 'issueSetSha256', 'aliases'}
            or plan['profile'] != repair.QUALITY_OWNERSHIP_PROFILE
            or any(not isinstance(plan[key], str) or _SHA.fullmatch(plan[key]) is None
                for key in ('sourceRawSha256', 'issueSetSha256'))
            or not isinstance(plan['aliases'], list) or not plan['aliases']):
        raise ValueError('Second-call field ownership metadata is not closed')
    rows = schema['properties']['answers']['properties']
    aliases = {}
    for binding in plan['aliases']:
        if (not isinstance(binding, dict) or set(binding) != {
                'targetKind', 'targetId', 'field', 'ownerIssueId', 'consumerIssueId'}
                or binding['targetKind'] != 'event'
                or not isinstance(binding['targetId'], str) or not binding['targetId']
                or binding['field'] not in repair.CONSISTENCY_FIELDS):
            raise ValueError('Second-call ownership cannot authorize another target or field')
        expected_owner = 'src-' + v.digest({'targetKind': 'event',
            'targetId': binding['targetId'], 'field': 'sourceConsistency'})[:20]
        expected_consumer = 'src-' + v.digest({'targetKind': 'event',
            'targetId': binding['targetId'], 'field': binding['field']})[:20]
        owner, consumer = binding['ownerIssueId'], binding['consumerIssueId']
        if (owner != expected_owner or consumer != expected_consumer
                or owner not in rows or consumer not in rows or consumer in aliases):
            raise ValueError('Second-call ownership is not the unique existing same-event issue pair')
        owner_value = rows[owner]['properties']['value']
        fields = owner_value.get('properties', {})
        if (owner_value.get('type') != 'object'
                or not set(repair.CONSISTENCY_FIELDS) <= set(fields)
                or binding['field'] not in owner_value['required']
                or _syntax_schema(fields[binding['field']]) !=
                    _syntax_schema(rows[consumer]['properties']['value'])):
            raise ValueError('Second-call owned leaf must retain its original scalar JSON grammar')
        aliases[consumer] = {'ownerIssueId': owner, 'field': binding['field']}
    if set(aliases) & {binding['ownerIssueId'] for binding in aliases.values()}:
        raise ValueError('Second-call field ownership cannot chain or cycle')
    return aliases


def shared_contract(schema):
    import validation as v
    import source_field_repair as repair
    plan = repair.quality_correction_ownership_metadata(schema)
    aliases = _quality_ownership_aliases(schema) if plan is not None else {}
    logical_schema = {key: value for key, value in schema.items()
        if plan is None or key != repair.QUALITY_OWNERSHIP_SCHEMA_KEY}
    rows = schema['properties']['answers']['properties']
    objects, object_hashes = {}, {}
    evidence = graphic = None
    issues, removed = {}, {}
    for issue_id, answer in rows.items():
        props = answer['properties']; value = props['value']
        syntax = _syntax_schema(value)
        kind = syntax['type']
        slot = {'string': 'valueText', 'array': 'valueIds', 'object': ''}.get(kind)
        if slot is None or (kind == 'array' and syntax['items']['type'] != 'string'):
            raise ValueError('Owned source patch has an unsupported value slot')
        if kind == 'object' and issue_id not in aliases:
            digest = v.digest(syntax)
            if digest in objects and objects[digest] != syntax:
                raise ValueError('Distinct typed value structures share a syntax hash')
            objects[digest] = syntax
            object_hashes[issue_id] = digest
        child = _syntax_schema(props['newEvidence'])
        evidence = child if evidence is None else _syntax_union(evidence, child)
        if 'graphicNameProof' in props:
            child = _syntax_schema(props['graphicNameProof'])
            graphic = child if graphic is None else _syntax_union(graphic, child)
        issues[issue_id] = {'valueSlot': slot, 'localValueSchema': deepcopy(value),
            'requiredAnswerFields': deepcopy(answer['required']),
            'graphicNameProofAllowed': 'graphicNameProof' in props}
        if issue_id in aliases:
            issues[issue_id]['valueSlot'] = None
            issues[issue_id]['valueSource'] = deepcopy(aliases[issue_id])
    # Sort the complete syntax hashes, never merge object families or intersect
    # their required fields. Equal grammar has one slot; each issue retains its
    # exact original local schema and receives precisely that family's slot.
    object_slots = {digest: f'valueObject{index}'
        for index, digest in enumerate(sorted(objects), 1)}
    for issue_id, digest in object_hashes.items():
        issues[issue_id]['valueSlot'] = object_slots[digest]
    # Counts describe every removed original keyword, including constraints
    # retained locally and not supported by the native transport projection.
    _syntax_schema(logical_schema, removed)
    props = {'issueId': {'type': 'string', 'enum': list(rows)}, 'resolved': v.BOOLEAN,
        'valueText': v.TEXT, 'valueIds': v.arr(v.TEXT),
        **{object_slots[digest]: objects[digest] for digest in sorted(objects)},
        'existingEvidenceIds': v.arr(v.TEXT),
        'newEvidence': evidence, 'notes': v.arr(v.TEXT)}
    if graphic is not None:
        props['graphicNameProof'] = graphic
    row = v.obj(props); row['required'] = ['issueId', 'resolved', 'existingEvidenceIds', 'newEvidence', 'notes']
    root_props = {key: _syntax_schema(child) for key, child in schema['properties'].items() if key != 'answers'}
    root_props['answers'] = v.arr(row)
    local_wire = v.obj(root_props); local_wire['required'] = deepcopy(schema['required'])
    from native_gemini_video_transport import native_schema
    return {'profile': PROFILE, 'localSchemaSHA256': v.digest(schema),
        'wireSchema': native_schema(local_wire), 'wireLocalSchema': local_wire,
        'issues': issues, 'removedKeywords': dict(sorted(removed.items())),
        'localContractUnchanged': True}


def _wire_prompt(canonical_prompt, schema):
    shape = shared_contract(schema)
    # The grammar itself goes in responseSchema; the prompt supplies only the
    # exact local per-issue requirements. All original fact text stays intact.
    shared = {key: shape[key] for key in ('profile', 'localSchemaSHA256', 'issues')}
    import source_field_repair as repair
    plan = repair.quality_correction_ownership_metadata(schema)
    if plan is not None:
        shared['fieldOwnership'] = deepcopy(plan)
        shared['fieldOwnershipInstructions'] = (
            '仅本唯一第二次来源质量纠正使用字段唯一归属。valueSlot=null的consumer行不得返回任何valueText/valueIds/valueObject槽；'
            '它仍须独立返回resolved、existingEvidenceIds、newEvidence、notes。'
            '仅valueSource.ownerIssueId的同步包owner返回事实值一次；程序原字引用owner的valueSource.field。'
            'consumer已解决须有自己的原授权来源且owner已解决，不得省略取证或输出上一包的另一个字符串。')
    return _WIRE_PREFIX + json.dumps({'ownedCanonicalPrompt': canonical_prompt,
        'sharedWireContract': shared},
        ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def _shape_suffix(schema):
    raise ValueError('The retired MIME-only output suffix is not admitted')


def _native_size(schema):
    from native_gemini_video_transport import native_schema
    return len(_canonical(native_schema(schema)).encode())


def _selected_claim_object_enum(schema):
    """The owned single-format selector must never send a native object enum."""
    rows = schema.get('properties', {}).get('answers', {}).get('properties', {})
    for row in rows.values():
        item = row.get('properties', {}).get('value', {}).get('properties', {}).get(
            'subjectEvidence', {}).get('items', {})
        choices = item.get('enum')
        if (item.get('type') == 'object' and isinstance(choices, list) and choices
                and all(isinstance(choice, dict) for choice in choices)):
            return True
    return False


def _requires_shared_schema(schema):
    import source_field_repair as repair
    return (schema.get('properties', {}).get('protocol', {}).get('const') == PROTOCOL
        and (repair.quality_correction_ownership_metadata(schema) is not None
            or _native_size(schema) > MIN_NATIVE_SCHEMA_BYTES or _selected_claim_object_enum(schema)))


def source_patch_wire_prompt(prompt, schema, video):
    if video is None or not _requires_shared_schema(schema):
        return prompt
    _, binding, expected = _owned_contract(prompt)
    if (schema != expected or binding['sha256'] != video.get('sha256')
            or binding['episode'] != video.get('episode')
            or binding['durationSeconds'] != video.get('durationSeconds')):
        raise ValueError('Shared wire must bind the exact local schema and video')
    return prompt if prompt.startswith(_WIRE_PREFIX) else _wire_prompt(prompt, schema)


def generation_config(contract, native_schema, *, prompt=None, video=None):
    original = {'responseMimeType': 'application/json', 'responseSchema': native_schema}
    size = len(_canonical(native_schema).encode())
    if video is None or not _requires_shared_schema(contract):
        return original, None
    owned, binding, expected = _owned_contract(prompt)
    if (expected != contract or binding != {key: video[key] for key in ('episode', 'sha256', 'durationSeconds')}
            or not prompt.startswith(_WIRE_PREFIX)):
        raise ValueError('Shared wire requires an exact owned prompt, schema and video')
    shape = shared_contract(contract); wire_schema = shape['wireSchema']
    import validation as v
    projection = {'profile': PROFILE, 'originalNativeSchemaBytes': size,
        'wireSchemaBytes': len(_canonical(wire_schema).encode()), 'issueCount': len(owned['issues']),
        'localSchemaSHA256': v.digest(contract), 'wireSchemaSHA256': v.digest(wire_schema),
        'wireOutputShapeSHA256': v.digest(shape), 'removedKeywords': shape['removedKeywords'],
        'sourceRawSha256': owned['sourceRawSha256'], 'issueSetSha256': owned['issueSetSha256'],
        'localContractUnchanged': True}
    return {'responseMimeType': 'application/json', 'responseSchema': wire_schema}, projection


def adapt_shared_result(wire_result, schema, *, response_sha256):
    """Exact slot/ID conversion only; no fact repair, defaulting or row salvage."""
    import validation as v
    shape = shared_contract(schema)
    v.conform(wire_result, shape['wireLocalSchema'])
    rows = wire_result['answers']; expected = shape['issues']
    if len(rows) != len(expected):
        raise ValueError('Shared rows must cover the complete owned issue set')
    answers, slot_map = {}, {}
    value_slots = {'valueText', 'valueIds'} | {issue['valueSlot']
        for issue in expected.values() if issue['valueSlot'] is not None}
    for row in rows:
        issue = row['issueId']
        if issue not in expected or issue in answers:
            raise ValueError('Shared rows contain an unknown or duplicate issue')
        slots = set(row) & value_slots
        slot = expected[issue]['valueSlot']
        if slots != ({slot} if row['resolved'] is True and slot is not None else set()):
            raise ValueError('Shared row must use exactly the authorized value slot')
        if 'graphicNameProof' in row and not expected[issue]['graphicNameProofAllowed']:
            raise ValueError('Shared row added an unauthorized annotation')
        answer = {key: deepcopy(value) for key, value in row.items()
            if key != 'issueId' and key not in value_slots}
        if slots:
            answer['value'] = deepcopy(row[slot])
        answers[issue] = answer; slot_map[issue] = slot
    canonical = {key: deepcopy(value) for key, value in wire_result.items() if key != 'answers'}
    owned_bindings = []
    for issue_id, shape_issue in expected.items():
        binding = shape_issue.get('valueSource')
        if binding is None or not answers[issue_id]['resolved']:
            continue
        owner = answers[binding['ownerIssueId']]
        field = binding['field']
        if owner['resolved'] is not True or not isinstance(owner.get('value'), dict) or field not in owner['value']:
            raise ValueError('Resolved owned consumer requires its resolved complete original owner field')
        answers[issue_id]['value'] = deepcopy(owner['value'][field])
        owned_bindings.append({'consumerIssueId': issue_id, **deepcopy(binding),
            'valueSha256': v.digest(owner['value'][field]),
            'programInferredFacts': False, 'modelDeclaredOnce': True})
    canonical['answers'] = answers
    import source_field_repair as repair
    plan = repair.quality_correction_ownership_metadata(schema)
    if plan is not None:
        if (canonical['sourceRawSha256'] != plan['sourceRawSha256']
                or canonical['issueSetSha256'] != plan['issueSetSha256']):
            raise ValueError('Owned field expansion cannot change its original source or issue-set binding')
        v.conform(canonical, schema)
    # The exact original typed/schema/source merge remains the sole facts gate.
    receipt = {'profile': ADAPTER_PROFILE, 'wireResultSHA256': v.digest(wire_result),
        'wireResponseSHA256': response_sha256, 'canonicalResultSHA256': v.digest(canonical),
        'localSchemaSHA256': v.digest(schema), 'wireSchemaSHA256': v.digest(shape['wireSchema']),
        'sourceRawSha256': canonical['sourceRawSha256'], 'issueSetSha256': canonical['issueSetSha256'],
        'slotMap': slot_map, 'fieldValuesChanged': False}
    if plan is not None:
        receipt.update(fieldOwnershipProfile=plan['profile'],
            fieldOwnershipPlanSha256=v.digest(plan), ownedFieldBindings=owned_bindings,
            ownedFieldBindingsSha256=v.digest(owned_bindings), programInferredFacts=False)
    return canonical, receipt


def decode_shared_final_text(text):
    # Duplicate object keys/nonfinite constants are never silently overwritten.
    return _DECODER.decode(text)


def validate_shared_session(session, prompt, schema, video):
    """Recompute the exact retained wire text and conversion before cache reuse."""
    import validation as v
    call = session.get('nativeVideoReceipt', {})
    projection = call.get('nativeOutputSchemaProjection')
    if projection is None:
        # Newly selected wire stages cannot reuse an old MIME-only/canonical reply.
        if _requires_shared_schema(schema):
            raise ValueError('A complex patch requires shared wire provenance')
        return
    config, expected = generation_config(schema, __import__('native_gemini_video_transport').native_schema(schema), prompt=prompt, video=video)
    if projection != expected or session.get('status') != 'completed':
        raise ValueError('Retained shared projection is not the current exact contract')
    evidence = call['nativeOutputAdapterEvidence']
    if (not isinstance(evidence, dict) or set(evidence) != {'profile', 'wireFinalText',
            'canonicalResult', 'localSchema', 'wireLocalSchema', 'wireSchema'}
            or evidence['profile'] != 'native-source-shared-row-adapter-evidence-v1'
            or evidence['localSchema'] != schema
            or evidence['wireLocalSchema'] != shared_contract(schema)['wireLocalSchema']
            or evidence['wireSchema'] != config['responseSchema']):
        raise ValueError('Retained shared evidence changed the local or wire schema')
    text = evidence['wireFinalText']
    if not isinstance(text, str) or hashlib.sha256(text.encode()).hexdigest() != call['responseSHA256']:
        raise ValueError('Retained shared final text hash differs')
    value = decode_shared_final_text(text)
    canonical, adapter = adapt_shared_result(value, schema, response_sha256=call['responseSHA256'])
    adapter['evidenceSHA256'] = v.digest(evidence)
    if (call.get('nativeOutputAdapter') != adapter or canonical != session['result']
            or canonical != evidence['canonicalResult']
            or adapter['canonicalResultSHA256'] != call['resultSHA256']):
        raise ValueError('Retained shared conversion or canonical result changed')


def valid_shared_config(config, prompt, inline_data):
    try:
        _, video, schema = _owned_contract(prompt)
        expected, projection = generation_config(schema,
            __import__('native_gemini_video_transport').native_schema(schema), prompt=prompt, video=video)
        if projection is None or config != expected or not isinstance(inline_data, str):
            return False
        raw = base64.b64decode(inline_data, validate=True)
        return len(raw) >= 8 and raw[4:8] == b'ftyp' and hashlib.sha256(raw).hexdigest() == video['sha256']
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        return False


def is_shared_wire_prompt(prompt):
    return isinstance(prompt, str) and prompt.startswith(_WIRE_PREFIX)


def requires_shared_wire(prompt):
    try:
        _, _, schema = _owned_contract(prompt)
        return _requires_shared_schema(schema)
    except (ValueError, TypeError, KeyError, AttributeError):
        return False


def valid_mime_only_config(config, prompt, inline_data):
    # The r8 unconstrained wire is retired; never switch to it after an error.
    return False


def valid_compact_config(config):
    return False
