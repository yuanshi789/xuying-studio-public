"""Source-bound sparse attribution protocol; structural validity is not truth."""
from copy import deepcopy
import math

from compact_evidence import CompactIdentityEvidence
import validation as v

PROTOCOL_VERSION = 'original-entity-subject-decisions-v2-r2'
WIRE_KIND = 'original_decisions_body_batch'
ROW_KIND = 'fact_decisions'
BATCH_KIND = 'fact_decisions_batch'
AUDIT_AREAS = ('names', 'attribution', 'narration_flashback', 'causality', 'ending_order', 'plot_completeness', 'unlisted_facts')
ENTITY_SUBJECT_INSTRUCTIONS = (
    'names每项必须标kind=proper_name或role：proper_name是原片已核实原字的专名（含队伍名），'
    'role是本集原片可辨认的职能/关系称谓；role的confirmed只确认角色，不代表知道真名，不跨集确认同一人。'
    '已有原证确认实名时保留proper_name且在content独立写出实名，不能改role或仅靠亲属称谓中的姓名子串代替；'
    '未确认专名及其别名不得以任何字面子串进入正文、role标签或role别名，aliases只列原证核实属于同一实体的称谓。'
    'subjects只取本集confirmed实体的name原值，区分动作主体与谈论对象/地点，不凭邻句或反打确认。'
    'bodyUses每项含field、逐字quote、subjects：subjects是该quote实际承载的decision主体子集，'
    '每个绑定主体须在quote独立出现其标签或已核实别名；各项合并必须覆盖decision全部subjects。'
    '不要求每条quote包含全部主体或强挂三档；不能用别人的长称谓里包含的子串冒充该主体。'
    'unresolved不得绑定bodyUses或当确定事实。三档正文及七域主动查漏仍全部核对。'
)


def row_schema(short=True):
    reference = v.obj({'id': v.TEXT}) if short else v.REFERENCE
    refs = {'type': 'array', 'items': reference, 'minItems': 1, 'maxItems': 12}
    return v.obj({'kind': {'const': ROW_KIND}, 'episode': v.INTEGER,
        'names': v.arr(v.obj({'name': v.TEXT, 'kind': {'enum': ['proper_name', 'role']}, 'aliases': v.arr(v.TEXT),
            'status': {'enum': ['confirmed', 'unresolved']}, 'description': v.TEXT, 'references': deepcopy(refs)})),
        'decisions': v.arr(v.obj({'id': v.TEXT, 'type': {'enum': ['name', 'attribution', 'narration', 'flashback', 'dispute']},
            'claim': v.TEXT, 'status': {'enum': ['supported', 'unresolved']}, 'subjects': v.arr(v.TEXT),
            'start': v.NUMBER, 'end': v.NUMBER,
            'bodyUses': v.arr(v.obj({'field': {'enum': list(v.TARGETS)}, 'quote': v.TEXT, 'subjects': v.arr(v.TEXT)})),
            'references': deepcopy(refs)})), 'unresolved': v.arr(v.TEXT)})


def decisions_author_schema():
    return v.obj({'kind': {'const': WIRE_KIND},
        'identityBatch': v.obj({'kind': {'const': BATCH_KIND}, 'episodes': v.arr(row_schema())}),
        'bodyBatch': v.schema('body_batch')})


def entity_mentioned(quote, subject, names):
    """Exact registered mention, excluding a different entity's longer label.

    This lexical binding is necessary, not a semantic attribution certificate.
    All aliases and role identities still need independent raw-source review.
    """
    labels = [names[subject]['name'], *names[subject]['aliases']]
    foreign = [label for name, item in names.items() if name != subject
               for label in [item['name'], *item['aliases']]]
    for label in labels:
        position = quote.find(label)
        while position >= 0:
            end = position + len(label)
            contained = False
            for other in foreign:
                if len(other) <= len(label):
                    continue
                start = quote.find(other)
                while start >= 0:
                    if start <= position and end <= start + len(other):
                        contained = True
                        break
                    start = quote.find(other, start + 1)
                if contained:
                    break
            if not contained:
                return True
            position = quote.find(label, position + 1)
    return False


def decode_row(wire, *, episode, duration, evidence, body=None, short=True):
    v.conform(wire, row_schema(short))
    if wire['episode'] != episode or not math.isfinite(duration) or duration <= 0:
        raise v.InvalidOutput('关键归属判断集号或原视频时长无效')
    row = deepcopy(wire)
    registry = CompactIdentityEvidence(evidence, episodes=[episode]).registries[episode]
    names = {}
    for person in row['names']:
        if not person['name'].strip() or person['name'] in names:
            raise v.InvalidOutput('姓名为空或重复')
        if (person['name'] != person['name'].strip() or not person['description'].strip()
                or len(set(person['aliases'])) != len(person['aliases'])
                or any(not alias.strip() or alias != alias.strip() or alias == person['name']
                       for alias in person['aliases'])):
            raise v.InvalidOutput('实体称谓/别名或原片身份说明无效')
        names[person['name']] = person
        if short:
            person['references'] = registry.decode_references(person['references'])
        evidence.references(person['references'], episode=episode, allowed={'frame', 'subtitle'})
    owners = {}
    for person in row['names']:
        for label in [person['name'], *person['aliases']]:
            if label in owners and owners[label] != person['name']:
                raise v.InvalidOutput('不同实体不得共用称谓或别名，不能洗白未确认姓名')
            owners[label] = person['name']
    unknown_names = [label for person in row['names']
                     if person['kind'] == 'proper_name' and person['status'] == 'unresolved'
                     for label in [person['name'], *person['aliases']]]
    for person in row['names']:
        if (person['kind'] == 'role' and any(unknown in label for unknown in unknown_names
                for label in [person['name'], *person['aliases']])):
            raise v.InvalidOutput('未确认专名及别名不得藏入角色称谓或角色别名')
    if body is not None:
        for person in row['names']:
            # Unknown names are forbidden even inside a longer relationship
            # label. Independent-mention exclusion only applies to confirmed
            # names and subject binding, never to laundering unknown text.
            present = any(label in body[field] for field in v.TARGETS
                          for label in [person['name'], *person['aliases']])
            if person['status'] == 'unresolved' and present:
                raise v.InvalidOutput('未确认专名/角色不能当事实进入正文')
            # The real proper name itself must be used, not merely a role alias.
            exact_name = {name: {**item, 'aliases': []} if name == person['name'] else item
                          for name, item in names.items()}
            if (person['kind'] == 'proper_name' and person['status'] == 'confirmed'
                    and not entity_mentioned(body['content'], person['name'], exact_name)):
                raise v.InvalidOutput('已确认姓名未用于正文content，不能以男子/女孩泛称替代')
    identifiers = set()
    for decision in row['decisions']:
        if not decision['id'].strip() or decision['id'] in identifiers or not decision['claim'].strip():
            raise v.InvalidOutput('关键判断编号/陈述为空或重复')
        identifiers.add(decision['id'])
        if (not all(math.isfinite(decision[field]) for field in ('start', 'end'))
                or not 0 <= decision['start'] <= decision['end'] <= duration + .1):
            raise v.InvalidOutput('关键判断时间超出本集')
        if short:
            decision['references'] = registry.decode_references(decision['references'])
        evidence.references(decision['references'], episode=episode, allowed={'frame', 'subtitle'})
        if not any(decision['start'] - .5 <= ref['timeSeconds'] <= decision['end'] + .5
                   for ref in decision['references']):
            raise v.InvalidOutput('关键归属引用未落在其实际时间范围')
        if decision['status'] == 'supported':
            subjects = decision['subjects']
            if (len(set(subjects)) != len(subjects) or not decision['bodyUses']
                    or any(subject not in names or names[subject]['status'] != 'confirmed' for subject in subjects)):
                raise v.InvalidOutput('确定判断缺正文关联或主体实体尚未确认')
            if decision['type'] in {'name', 'attribution'} and not decision['subjects']:
                raise v.InvalidOutput('姓名或主体归属判断必须指定已确认主体')
            covered = set()
            for use in decision['bodyUses']:
                bound = use['subjects']
                if (len(set(bound)) != len(bound) or not set(bound) <= set(subjects)
                        or (subjects and not bound) or not use['quote'].strip()):
                    raise v.InvalidOutput('正文关联主体子集无效，不能混入或省略实际主体')
                if any(not entity_mentioned(use['quote'], subject, names) for subject in bound):
                    raise v.InvalidOutput('正文关联未逐字使用其绑定主体标签或已核实别名')
                if body is not None and use['quote'] not in body[use['field']]:
                    raise v.InvalidOutput('decision的bodyUses已不属于当前正文')
                covered.update(bound)
            if covered != set(subjects):
                raise v.InvalidOutput('正文关联未整体覆盖decision全部主体')
        elif decision['bodyUses']:
            raise v.InvalidOutput('unresolved判断不得关联确定正文')
        elif body is not None and any(decision['claim'] in body[field] for field in v.TARGETS):
            raise v.InvalidOutput('unresolved判断不得升级为正文事实')
    return row


def decode_decisions_author(value, *, episodes, durations, evidence, tolerance=10):
    if (not isinstance(episodes, list) or not 1 <= len(episodes) <= 4
            or any(type(ep) is not int or ep < 1 for ep in episodes) or len(set(episodes)) != len(episodes)):
        raise v.InvalidOutput('关键判断作者批次集号无效')
    v.conform(value, decisions_author_schema())
    identities, bodies = value['identityBatch']['episodes'], value['bodyBatch']['episodes']
    if [r['episode'] for r in identities] != episodes or [r['episode'] for r in bodies] != episodes:
        raise v.InvalidOutput('联合关键判断和正文必须完整且按本批集号排序')
    rows = []
    for ledger, raw in zip(identities, bodies):
        body = v.body(raw, raw['episode'])
        rows.append(decode_row(ledger, episode=body['episode'], duration=durations[body['episode']], evidence=evidence, body=body))
    repairs = v.body_length_repairs(value['bodyBatch'], tolerance)
    return {'protocolVersion': PROTOCOL_VERSION, 'classification': 'unreviewed_body_batch',
            'identityBatch': {'kind': BATCH_KIND, 'episodes': rows}, 'bodyBatch': deepcopy(value['bodyBatch']),
            'lengthStatus': 'requires_length_repair' if repairs else 'lengths_in_range', 'lengthRepairs': repairs}


def review_schema(base):
    result = deepcopy(base)
    result['properties']['decisionLedger'] = row_schema()
    result['properties']['sourceAudit'] = source_audit_schema()
    result['required'] += ['decisionLedger', 'sourceAudit']
    return result


def source_audit_schema(short=True):
    reference = v.obj({'id': v.TEXT}) if short else v.REFERENCE
    return v.arr(v.obj({'area': {'enum': list(AUDIT_AREAS)},
        'status': {'enum': ['supported', 'needs_revision']}, 'detail': v.TEXT,
        'references': {'type': 'array', 'items': reference, 'minItems': 1, 'maxItems': 12}}))


def validate_extended_review(value, *, base_schema, draft, duration, evidence):
    v.conform(value, review_schema(base_schema))
    base = {key: deepcopy(item) for key, item in value.items() if key not in {'decisionLedger', 'sourceAudit'}}
    areas = value['sourceAudit']
    if sorted(item['area'] for item in areas) != sorted(AUDIT_AREAS):
        raise v.InvalidOutput('独审必须主动查完整剧情及作者未列事实，不限decision清单')
    registry = CompactIdentityEvidence(evidence, episodes=[draft['episode']]).registries[draft['episode']]
    audit = deepcopy(areas)
    for item in audit:
        if not item['detail'].strip():
            raise v.InvalidOutput('独审主动查漏缺少实际核对说明')
        item['references'] = registry.decode_references(item['references'])
        evidence.references(item['references'], episode=draft['episode'], allowed={'frame', 'subtitle'})
        if item['status'] == 'needs_revision' and (base['passed'] or not base['issues']):
            raise v.InvalidOutput('主动查漏仍有问题必须定位当前正文，不能标通过')
    row = decode_row(value['decisionLedger'], episode=draft['episode'], duration=duration, evidence=evidence,
                     body=draft if base['passed'] else None)
    if base['passed'] and any(item['status'] != 'supported' for item in audit):
        raise v.InvalidOutput('独审完整事实核对未通过')
    return base, row, audit
