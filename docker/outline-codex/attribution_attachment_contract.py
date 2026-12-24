"""Pure attribution attachment contract shared by runner and the isolated gateway.

Only stdlib imports: the gateway must not import workflow, state or media code.
The JSON schema remains identical to the existing attribution protocol.
"""
from copy import deepcopy
import json

RESPONSE_KIND = 'attribution_completion_v1'
BODY_FIELDS = ('summary', 'synopsis', 'content')
_NATIVE_TYPES = {'object': 'OBJECT', 'array': 'ARRAY', 'string': 'STRING',
                 'integer': 'INTEGER', 'number': 'NUMBER', 'boolean': 'BOOLEAN'}

RELATIONS = {'mother': '母亲', 'father': '父亲', 'daughter': '女儿', 'son': '儿子',
    'wife': '妻子', 'husband': '丈夫', 'sister': '姐妹', 'brother': '兄弟'}

def _obj(properties):
    return {'type': 'object', 'properties': properties, 'required': list(properties), 'additionalProperties': False}

def _decision_schema(group):
    obj, text = _obj, {'type': 'string'}
    scene = {'frameId': text, 'timeSeconds': {'type': 'number', 'minimum': 0}, 'quote': text}
    claim = {**scene, 'nameStart': {'type': 'integer', 'minimum': 0},
        'nameEnd': {'type': 'integer', 'minimum': 1}}
    return obj({'kind': {'type': 'string', 'enum': [RESPONSE_KIND]},
        'targetEpisode': {'type': 'integer', 'enum': [group['targetEpisode']]},
        'decisions': {'type': 'array', 'minItems': len(group['occurrences']),
            'maxItems': len(group['occurrences']), 'items': obj({
                'occurrenceId': {'type': 'string', 'enum': [row['occurrenceId'] for row in group['occurrences']]},
                'resolution': {'type': 'string', 'enum': ['supported', 'unresolved']},
                'canonicalName': text,
                'referenceKind': {'type': 'string', 'enum': ['on_screen', 'mention', 'unresolved']},
                'nameKind': {'type': 'string', 'enum': ['full_name', 'screen_alias', 'unresolved']},
                'nameEvidence': {'type': 'array', 'maxItems': 3, 'items': obj(claim)},
                'sceneEvidence': {'type': 'array', 'maxItems': 16, 'items': obj(scene)},
                'reason': {'type': 'string', 'minLength': 1, 'maxLength': 400}})}})

def attribution_schema(record):
    group = record['group']
    unresolved_ids = {row['occurrenceId'] for row in record['parentDecision']['decisions'] if row['resolution'] == 'unresolved'}
    response_group = {**group, 'occurrences': [row for row in group['occurrences'] if row['occurrenceId'] in unresolved_ids]}
    obj, text = _obj, {'type': 'string'}
    scene = {'frameId': text, 'timeSeconds': {'type': 'number', 'minimum': 0}, 'quote': text}
    unresolved = [row['occurrenceId'] for row in group['occurrences']]
    return obj({'kind': {'type': 'string', 'enum': [RESPONSE_KIND]},
        'targetEpisode': {'type': 'integer', 'enum': [group['targetEpisode']]},
        'decisions': _decision_schema(response_group)['properties']['decisions'],
        'attributionCorrections': {'type': 'array', 'maxItems': len(unresolved), 'items': obj({
            'occurrenceId': {'type': 'string', 'enum': unresolved},
            'relatedName': text, 'relation': {'type': 'string', 'enum': list(RELATIONS)},
            'relationshipQuote': {'type': 'string', 'minLength': 1, 'maxLength': 300},
            'reason': {'type': 'string', 'minLength': 1, 'maxLength': 400},
            'sceneEvidence': {'type': 'array', 'minItems': 1, 'maxItems': 3, 'items': obj(scene)}})},
        'edits': {'type': 'array', 'maxItems': 12, 'items': obj({
            'field': {'type': 'string', 'enum': list(BODY_FIELDS)},
            'before': {'type': 'string', 'minLength': 1},
            'after': {'type': 'string', 'minLength': 1},
            'dependencyOccurrenceIds': {'type': 'array', 'minItems': 1, 'items': {'type': 'string', 'enum': unresolved}},
            'reason': {'type': 'string', 'minLength': 1, 'maxLength': 400},
            'sceneEvidence': {'type': 'array', 'minItems': 1, 'maxItems': 3, 'items': obj(scene)}})}})

def native_schema(contract):
    """Explicit native Schema adaptation; the original strict schema stays enforced."""
    if not isinstance(contract, dict):
        raise ValueError('原生视频输出契约无效')
    allowed = {'type', 'properties', 'required', 'additionalProperties', 'items', 'enum', 'const', 'description', 'minimum', 'maximum', 'minItems', 'maxItems', 'minLength', 'maxLength'}
    if set(contract) - allowed:
        raise ValueError('原生视频输出契约含未支持约束')
    kind = contract.get('type')
    if kind is None and ('const' in contract or contract.get('enum')):
        sample = contract['const'] if 'const' in contract else contract['enum'][0]
        kind = 'boolean' if type(sample) is bool else 'integer' if type(sample) is int else 'number' if type(sample) is float else 'string' if type(sample) is str else None
    if kind not in _NATIVE_TYPES:
        raise ValueError('原生视频输出契约缺明确类型')
    result = {'type': _NATIVE_TYPES[kind]}
    for name in ('description', 'minimum', 'maximum', 'minItems', 'maxItems', 'minLength', 'maxLength'):
        if name in contract:
            result[name] = deepcopy(contract[name])
    if kind == 'object':
        props = contract.get('properties')
        if not isinstance(props, dict) or contract.get('additionalProperties') is not False:
            raise ValueError('原生视频对象须保持封闭字段契约')
        result['properties'] = {name: native_schema(child) for name, child in props.items()}
        result['required'] = deepcopy(contract.get('required', list(props)))
    if kind == 'array':
        result['items'] = native_schema(contract.get('items'))
    if 'const' in contract:
        result['enum'] = [deepcopy(contract['const'])]
    elif 'enum' in contract:
        result['enum'] = deepcopy(contract['enum'])
    return result

def image_attachment_limit(prompt, schema, video, images, *, native_schema_format=False):
    """One shared budget for the owned attribution request and gateway payload."""
    if schema.get('properties', {}).get('kind', {}).get('enum') != ['attribution_completion_v1']:
        return 24
    start, end = '\n<name_assertion_material>\n', '\n</name_assertion_material>'
    if not isinstance(prompt, str) or prompt.count(start) != 1 or prompt.count(end) != 1:
        raise ValueError('归属收尾材料未唯一绑定')
    material = json.loads(prompt.split(start, 1)[1].split(end, 1)[0])
    episode, frames = material['group']['targetEpisode'], material['frames']
    expected = attribution_schema(material)
    if native_schema_format:
        expected = native_schema(expected)
    if (type(episode) is not int or episode <= 0 or not isinstance(video, dict)
            or video.get('episode') != episode or material['beforeBody']['episode'] != episode
            or schema != expected or material['limits']['maximumAttachments'] != 48
            or not isinstance(images, list) or not isinstance(frames, list)
            or not 0 < len(images) == len(frames) <= 48
            or len({row['frameId'] for row in frames}) != len(frames)):
        raise ValueError('归属收尾视频、结构或附件预算未绑定')
    return 48
