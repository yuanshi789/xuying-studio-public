"""Strict JSON wire schemas with reversible, schema-bound optional nulls.

All wire object properties are required. A null added solely to represent an
absent local optional field is removed on decode; a local schema's real null
is preserved. No facts, identifiers, citations, values or local rules change.
"""
from __future__ import annotations

from copy import deepcopy
import math
import re

import validation as v

PROFILE = 'strict-optional-null-wire-v1'


class SchemaContractError(v.InvalidOutput):
    pass


class SchemaOutputError(v.InvalidOutput):
    pass


class _BoundWireSchema(dict):
    """A JSON-serializable internal compile result, bound to both schemas."""
    def __init__(self, wire, local):
        super().__init__(wire)
        self.local_sha256 = v.digest(local)
        self.wire_sha256 = v.digest(wire)


def _fail(where, reason):
    raise SchemaOutputError(f'{where}：{reason}')


def _ref(schema, root):
    pointer = schema.get('$ref')
    if not isinstance(pointer, str) or not pointer.startswith('#/'):
        raise SchemaContractError('只支持本地JSON schema引用')
    value = root
    try:
        for part in pointer[2:].split('/'):
            value = value[part.replace('~1', '/').replace('~0', '~')]
    except (KeyError, TypeError):
        raise SchemaContractError('JSON schema引用目标不存在') from None
    if not isinstance(value, dict):
        raise SchemaContractError('JSON schema引用目标须为对象')
    return value


def _type(value, kind):
    if kind == 'null':
        return value is None
    if kind == 'boolean':
        return type(value) is bool
    if kind == 'integer':
        return type(value) is int
    if kind == 'number':
        return type(value) in (int, float) and math.isfinite(value)
    return isinstance(value, {'object': dict, 'array': list, 'string': str}.get(kind, ()))


def _equal(left, right):
    # JSON numbers compare by value; booleans cannot masquerade as 0/1.
    if type(left) is bool or type(right) is bool:
        return type(left) is type(right) and left == right
    return left == right


def _matches(value, schema, root, depth=0):
    try:
        _validate(value, schema, root, 'result', depth)
        return True
    except SchemaOutputError:
        return False


def _validate(value, schema, root, where, depth=0):
    if depth > 100:
        _fail(where, 'schema引用或输出层级过深')
    if not isinstance(schema, dict):
        raise SchemaContractError('JSON schema须为对象')
    if '$ref' in schema:
        _validate(value, _ref(schema, root), root, where, depth + 1)
    if 'anyOf' in schema and not any(_matches(value, child, root, depth + 1) for child in schema['anyOf']):
        _fail(where, '不符合任何授权分支')
    if 'oneOf' in schema and sum(_matches(value, child, root, depth + 1) for child in schema['oneOf']) != 1:
        _fail(where, '不符合唯一授权分支')
    if 'allOf' in schema:
        for child in schema['allOf']:
            _validate(value, child, root, where, depth + 1)
    if 'const' in schema and not _equal(value, schema['const']):
        _fail(where, '常量不符合契约')
    if 'enum' in schema and not any(_equal(value, item) for item in schema['enum']):
        _fail(where, '枚举值不符合契约')
    kind = schema.get('type')
    if kind is not None:
        types = kind if isinstance(kind, list) else [kind]
        if not any(_type(value, item) for item in types):
            _fail(where, '类型不符合契约')
    if isinstance(value, dict) and ('properties' in schema or kind == 'object'):
        properties = schema.get('properties', {})
        if not set(schema.get('required', [])) <= set(value):
            _fail(where, '缺少必填字段')
        if schema.get('additionalProperties') is False and not set(value) <= set(properties):
            _fail(where, '包含未授权字段')
        for key, child in properties.items():
            if key in value:
                _validate(value[key], child, root, where + '.' + key, depth + 1)
    if isinstance(value, list) and ('items' in schema or kind == 'array'):
        if len(value) < schema.get('minItems', 0) or len(value) > schema.get('maxItems', math.inf):
            _fail(where, '数组数量不符合契约')
        for index, item in enumerate(value):
            _validate(item, schema['items'], root, f'{where}[{index}]', depth + 1)
    if type(value) in (int, float):
        if not math.isfinite(value):
            _fail(where, '数值必须有限')
        if value < schema.get('minimum', -math.inf) or value > schema.get('maximum', math.inf):
            _fail(where, '数值超出授权范围')
        if 'exclusiveMinimum' in schema and value <= schema['exclusiveMinimum']:
            _fail(where, '数值未超过下界')
        if 'exclusiveMaximum' in schema and value >= schema['exclusiveMaximum']:
            _fail(where, '数值未小于上界')
    if isinstance(value, str):
        if len(value) < schema.get('minLength', 0) or len(value) > schema.get('maxLength', math.inf):
            _fail(where, '文字长度不符合契约')
        if 'pattern' in schema and re.search(schema['pattern'], value) is None:
            _fail(where, '文字格式不符合契约')


def _compile(schema, root):
    if not isinstance(schema, dict):
        raise SchemaContractError('JSON schema须为对象')
    result = deepcopy(schema)
    for name in ('anyOf', 'oneOf', 'allOf'):
        if name in schema:
            result[name] = [_compile(child, root) for child in schema[name]]
    for name in ('$defs', 'definitions'):
        if name in schema:
            result[name] = {key: _compile(child, root) for key, child in schema[name].items()}
    if 'items' in schema:
        result['items'] = _compile(schema['items'], root)
    if schema.get('type') == 'object' or 'properties' in schema:
        properties, required = schema.get('properties', {}), schema.get('required', [])
        if (not isinstance(properties, dict) or not isinstance(required, list)
                or any(not isinstance(key, str) for key in required)
                or len(set(required)) != len(required) or not set(required) <= set(properties)
                or schema.get('additionalProperties', False) is not False):
            raise SchemaContractError('对象契约须闭合且required属于已声明字段')
        result.update(type=schema.get('type', 'object'), additionalProperties=False, required=list(properties))
        result['properties'] = {}
        for key, child in properties.items():
            compiled = _compile(child, root)
            if key not in required and not _matches(None, child, root):
                compiled = {'anyOf': [compiled, {'type': 'null'}]}
            result['properties'][key] = compiled
    elif 'type' not in result and ('enum' in result or 'const' in result):
        values = result.get('enum', [result.get('const')])
        types = []
        for item in values:
            kind = ('null' if item is None else 'boolean' if type(item) is bool
                else 'integer' if type(item) is int else 'number' if type(item) is float
                else 'string' if isinstance(item, str) else None)
            if kind is None:
                raise SchemaContractError('枚举/常量仅接受JSON标量')
            if kind not in types:
                types.append(kind)
        if not types:
            raise SchemaContractError('枚举集合不能为空')
        result['type'] = types[0] if len(types) == 1 else types
    return result


def compile_schema(local_schema):
    """Build provider-compatible required objects without editing local rules."""
    return _BoundWireSchema(_compile(local_schema, local_schema), local_schema)


def _decode(value, schema, root):
    if '$ref' in schema:
        return _decode(value, _ref(schema, root), root)
    for name in ('anyOf', 'oneOf'):
        if name in schema:
            for child in schema[name]:
                candidate = _decode(value, child, root)
                if _matches(candidate, child, root):
                    return candidate
    if isinstance(value, dict) and ('properties' in schema or schema.get('type') == 'object'):
        result = deepcopy(value)
        required = set(schema.get('required', []))
        for key, child in schema.get('properties', {}).items():
            if key not in result:
                continue
            if result[key] is None and key not in required and not _matches(None, child, root):
                del result[key]
            else:
                result[key] = _decode(result[key], child, root)
        return result
    if isinstance(value, list) and 'items' in schema:
        return [_decode(item, schema['items'], root) for item in value]
    return deepcopy(value)


def decode_output(value, local_schema, *, wire_schema=None):
    """Reject malformed wire output before decoding only added null sentinels."""
    if wire_schema is None:
        wire_schema = compile_schema(local_schema)
    elif (not isinstance(wire_schema, _BoundWireSchema)
            or wire_schema.local_sha256 != v.digest(local_schema)
            or wire_schema.wire_sha256 != v.digest(wire_schema)):
        raise SchemaContractError('已编译wire schema与本地契约绑定不匹配')
    _validate(value, wire_schema, wire_schema, 'wire')
    decoded = _decode(value, local_schema, local_schema)
    _validate(decoded, local_schema, local_schema, 'local')
    try:
        v.conform(decoded, local_schema)
    except v.InvalidOutput:
        raise SchemaOutputError('解码结果不符合本地授权契约') from None
    return decoded
