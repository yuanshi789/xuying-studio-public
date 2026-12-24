"""Model-authored claim-metadata repair, with no narrative edit surface.

This narrow protocol is for extra, incorrectly classified criticalClaims only.
It never decides which claims to delete and never asserts factual accuracy.
The model's wire response is preserved separately from the adapter expansion.
"""
from collections import Counter
from copy import deepcopy
import json

import source_quality_guard as q


PROFILE = 'model-critical-claim-metadata-only-local-repair-v1'
WIRE_KIND = 'episode_body_claim_patch'


def _issue_multiset(issues):
    return Counter(q.v.digest(issue) for issue in issues)


def eligible(initial, issues, facts, tolerance, consistency=None):
    """Require a complete, currently valid body with only extra metadata issues.

    Recompute against the immutable current facts instead of trusting the
    caller's issue list. Duplicate issues remain significant. A claim quote
    containing any actual critical assertion must use the normal body repair.
    """
    if not isinstance(issues, list) or not issues:
        return False
    try:
        q.v.conform(initial, q.body_schema(q.v.schema('body'), consistency))
        body = q.v.body({key: deepcopy(initial[key])
            for key in q.v.schema('body')['properties']}, facts['episode'])
        if q.v.length_issues(body, tolerance):
            return False
        actual = q.body_issues(initial, facts, consistency)
        if not actual or _issue_multiset(actual) != _issue_multiset(issues):
            return False
        names = q._source_person_names(facts['persons'])
        return all(issue['code'] == 'unsupported_critical_claim'
            and not any(q._positive(issue['quote'], category, names)
                for category in q.CRITICAL) for issue in actual)
    except (q.v.InvalidOutput, KeyError, TypeError, ValueError):
        return False


def repair_schema(fields):
    selected = sorted(set(fields))
    if not selected or not set(selected) <= set(q.v.TARGETS):
        raise q.v.InvalidOutput('引用元数据修订必须指定现有失败档')
    claims = deepcopy(q.body_schema(q.v.schema('body'))['properties']['criticalClaims'])
    claims['items']['properties']['field']['enum'] = selected
    return q.v.obj({'kind': {'const': WIRE_KIND}, 'episode': q.v.INTEGER,
        'criticalClaims': claims, 'notes': q.v.arr(q.v.TEXT)})


def repair_prompt(initial, issues, facts, tolerance, consistency=None):
    if not eligible(initial, issues, facts, tolerance, consistency):
        raise q.v.InvalidOutput('当前问题不满足仅修引用元数据的契约')
    fields = sorted({issue['field'] for issue in issues})
    material = {'episode': facts['episode'], 'authorizedFields': fields,
        'currentNarrative': {field: initial[field] for field in fields},
        'currentCriticalClaims': [deepcopy(claim) for claim in initial['criticalClaims']
            if claim['field'] in fields], 'issues': deepcopy(issues), 'facts': deepcopy(facts)}
    return ('只修正文强后果引用元数据，不改写正文，不做全文复核。'
        '程序已确认当前三档字数、姓名约束和修订来源引用没有待修问题；这不代表程序完成事实准确性核验。'
        '本次失败引用的quote不含程序识别的任何吐血、出血、死亡或中毒断言，不能因它被错列criticalClaims而删掉原片支持的普通画面。'
        '由你根据本集facts和当前正文判断哪些引用被多余分类，撤下这些错误引用；不能新编事实、补写后果、改人物归属或扩大证据。'
        '只按schema返回kind、episode、criticalClaims、notes，不返回正文、patches或sourceConsistencyClaims。'
        'criticalClaims是所有authorizedFields的完整新清单，不是增量删除清单；其它字段禁止列入。'
        '保留正文实际断言且有同一事件、同一受影响人物、直接证据的正确强后果引用。'
        '若授权字段没有实际的强后果断言，criticalClaims返回[]；倒地、静态血迹、口部白沫等普通画面不能仅凭推断归类为吐血、出血、死亡或中毒。'
        'quote必须是原正文连续短句，subjectId、eventId、evidenceIds只用本集直接证据，禁止仅换ID保留无证强后果。'
        '程序会逐字保留原正文和sourceConsistencyClaims，再将你的完整引用清单送原质量检查；未通过就拒绝，不绕过检查。'
        '\n引用元数据修订材料：' + json.dumps(material, ensure_ascii=False,
            sort_keys=True, separators=(',', ':'), allow_nan=False))


def merge(initial, patch, fields, facts, tolerance, consistency=None):
    selected = sorted(set(fields))
    actual = q.body_issues(initial, facts, consistency)
    if not eligible(initial, actual, facts, tolerance, consistency):
        raise q.v.InvalidOutput('当前问题不满足仅修引用元数据的契约')
    if selected != sorted({issue['field'] for issue in actual}):
        raise q.v.InvalidOutput('引用元数据修订必须覆盖且仅覆盖真实失败档')
    q.v.conform(patch, repair_schema(selected))
    if patch['episode'] != facts['episode']:
        raise q.v.InvalidOutput('引用元数据修订集号不符')
    canonical = {'kind': 'episode_body_local_patch', 'episode': patch['episode'],
        'patches': [{'field': field, 'value': initial[field]} for field in selected],
        'criticalClaims': deepcopy(patch['criticalClaims']), 'notes': deepcopy(patch['notes'])}
    if consistency is not None:
        canonical['sourceConsistencyClaims'] = [deepcopy(claim)
            for claim in initial['sourceConsistencyClaims'] if claim['field'] in selected]
    merged, body = q.merge_body_patch(initial, canonical, selected, facts, tolerance, consistency)
    if consistency is not None:
        # The ordinary field-patch merge groups citations by patched fields.
        # Restore the original array order as well as each original value;
        # no source citation came from the metadata-only wire response.
        merged['sourceConsistencyClaims'] = deepcopy(initial['sourceConsistencyClaims'])
        body = q.validate_body(merged, facts, consistency)
    narrative_same = all(merged[field] == initial[field] for field in q.v.TARGETS)
    source_same = (merged.get('sourceConsistencyClaims') == initial.get('sourceConsistencyClaims'))
    if not narrative_same or not source_same:
        raise q.v.InvalidOutput('引用元数据修订不得修改原正文或来源引用')
    receipt = {'profile': PROFILE, 'wireKind': WIRE_KIND,
        'wireRawSha256': q.v.digest(patch), 'canonicalPatchSha256': q.v.digest(canonical),
        'initialRawSha256': q.v.digest(initial), 'mergedRawSha256': q.v.digest(merged),
        'authorizedFields': selected, 'authorizedIssuesSha256': q.v.digest(actual),
        'narrativeUnchanged': True, 'sourceConsistencyClaimsUnchanged': True,
        'programInferredFacts': False, 'programRemovedClaims': False,
        'modelAuthoredCriticalClaims': True, 'factualAccuracyVerified': False}
    return merged, body, receipt
