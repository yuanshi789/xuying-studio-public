"""Copy only the authorized, fixed source hash; keep all model choices intact.

The original wire response remains the model result. Canonical expansion is a
separately hashed program artifact and always enters the original quality guard.
No actor, evidence, category, event mode or narrative text is inferred here.
"""
from copy import deepcopy
import json

import source_quality_guard as quality
import validation as v

PROFILE = 'fixed-authorized-source-hash-writer-wire-v1'
LEGACY_PROFILE = 'legacy-complete-writer-raw-current-validation-v1'


def wire_schema(base, consistency=None):
    result = quality.body_schema(base, consistency)
    if consistency is not None:
        claims = result['properties']['sourceConsistencyClaims']['items']
        del claims['properties']['sourceFactSha256']
        claims['required'].remove('sourceFactSha256')
    return result


def writer_prompt(consistency=None):
    original = quality.writer_prompt(consistency)
    if consistency is None:
        return original
    marker = '\n最终修订来源：'
    contract = 'field/quote/sourceKey/sourceFactSha256/subjectIds/evidenceIds'
    if original.count(marker) != 1 or original.count(contract) != 1:
        raise v.InvalidOutput('固定来源哈希首写提示契约变化，禁止静默修改')
    prefix, _ = original.split(marker, 1)
    prefix = prefix.replace(contract, 'field/quote/sourceKey/subjectIds/evidenceIds')
    bindings = [{key: deepcopy(row[key]) for key in ('sourceKey', 'after', 'subjectIds', 'evidenceIds')}
                for row in consistency['bindings']]
    return (prefix + 'sourceFactSha256由程序按本次sourceKey复制，不返回。' + marker
            + json.dumps(bindings, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False))


def _authorized_table(facts, consistency):
    if consistency is None:
        return {}
    try:
        if (consistency['profile'] != quality.CONSISTENCY_PROFILE
                or consistency['sourceEvidenceSha256'] != v.digest(facts)
                or consistency['bindingsSha256'] != v.digest(consistency['bindings'])
                or consistency['programInferredFacts'] is not False
                or consistency['modelReviewPerformed'] is not False):
            raise v.InvalidOutput('固定来源哈希表与本次最终事实绑定不同')
        events = {row['id']: row for row in facts['events']}
        evidence = {row['id'] for row in facts['evidence']}
        table = {}
        for binding in consistency['bindings']:
            key, kind, target = binding['sourceKey'], binding['targetKind'], binding['targetId']
            if not isinstance(key, str) or not key or key in table or key != kind + ':' + target:
                raise v.InvalidOutput('固定来源哈希表存在重复或未授权来源键')
            if kind == 'event' and target in events:
                row, subjects = events[target], events[target]['subjects']
            elif kind == 'ending' and target == 'ending':
                row, subjects = facts, []
            else:
                raise v.InvalidOutput('固定来源哈希表目标不属于本集已授权来源')
            after = binding['after']
            if (not isinstance(after, dict) or not after or not set(after) <= set(row)
                    or after != {field: row[field] for field in after}
                    or binding['sourceFactSha256'] != v.digest(after)
                    or binding['subjectIds'] != subjects
                    or not binding['evidenceIds']
                    or len(binding['evidenceIds']) != len(set(binding['evidenceIds']))
                    or not set(binding['evidenceIds']) <= evidence):
                raise v.InvalidOutput('固定来源哈希表不是本次最终事实的原样字段')
            table[key] = binding['sourceFactSha256']
        return table
    except (KeyError, TypeError, ValueError) as error:
        if isinstance(error, v.InvalidOutput):
            raise
        raise v.InvalidOutput('固定来源哈希表结构不完整') from error


def _identity(raw, call):
    if not isinstance(call, dict) or call.get('resultSha256') != v.digest(raw):
        raise v.InvalidOutput('模型wire原输出与真实模型结果哈希不同')


def expand_wire(raw, facts, consistency, base):
    v.conform(raw, wire_schema(base, consistency))
    if raw['episode'] != facts['episode']:
        raise v.InvalidOutput('固定来源哈希首写集号不符')
    if consistency is None:
        return deepcopy(raw), None
    table = _authorized_table(facts, consistency)
    canonical = deepcopy(raw)
    copied = []
    for index, claim in enumerate(canonical['sourceConsistencyClaims']):
        key = claim['sourceKey']
        if key not in table:
            raise v.InvalidOutput('正文引用不存在于本次已授权修订来源')
        claim['sourceFactSha256'] = table[key]
        copied.append({'claimIndex': index, 'sourceKey': key, 'sourceFactSha256': table[key]})
    v.conform(canonical, quality.body_schema(base, consistency))
    return canonical, {
        'profile': PROFILE, 'classification': 'model_wire_with_fixed_source_hash_expansion',
        'wireRawSha256': v.digest(raw), 'canonicalRawSha256': v.digest(canonical),
        'wireSchemaSha256': v.digest(wire_schema(base, consistency)),
        'canonicalSchemaSha256': v.digest(quality.body_schema(base, consistency)),
        'sourceEvidenceSha256': v.digest(facts), 'sourceConsistencyContextSha256': v.digest(consistency),
        'authorizedSourceTableSha256': v.digest(table), 'copiedSourceHashes': copied,
        'narrativeUnchanged': True, 'modelSelectedReferencesUnchanged': True,
        'programInferredFacts': False, 'factualAccuracyVerified': False,
    }


def check_wire(raw, facts, tolerance, call, consistency, base):
    _identity(raw, call)
    canonical, receipt = expand_wire(raw, facts, consistency, base)
    try:
        body = quality.check_written(canonical, facts, tolerance, call, consistency)
    except quality.BodyConstraintError as error:
        error.wire_raw = deepcopy(raw)
        error.writer_wire_adapter_receipt = deepcopy(receipt)
        raise
    return body, canonical, receipt


def check_legacy(raw, facts, tolerance, call, consistency, base):
    """Explicit old-schema revalidation. Never relabel old raw as compact wire."""
    _identity(raw, call)
    v.conform(raw, quality.body_schema(base, consistency))
    _authorized_table(facts, consistency)
    receipt = {
        'profile': LEGACY_PROFILE, 'classification': 'legacy_original_request_current_revalidation',
        'wireRawSha256': v.digest(raw), 'canonicalRawSha256': v.digest(raw),
        'wireSchemaSha256': v.digest(quality.body_schema(base, consistency)),
        'canonicalSchemaSha256': v.digest(quality.body_schema(base, consistency)),
        'sourceEvidenceSha256': v.digest(facts), 'sourceConsistencyContextSha256': v.digest(consistency),
        'narrativeUnchanged': True, 'modelSelectedReferencesUnchanged': True,
        'programInferredFacts': False, 'factualAccuracyVerified': False,
    }
    try:
        body = quality.check_written(raw, facts, tolerance, call, consistency)
    except quality.BodyConstraintError as error:
        error.wire_raw = deepcopy(raw)
        error.writer_wire_adapter_receipt = deepcopy(receipt)
        raise
    return body, deepcopy(raw), receipt
