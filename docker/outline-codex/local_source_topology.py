"""Model-authored local speaker grouping; risk selection never identifies people."""
from copy import deepcopy
import re
import validation as v

FIELD = 'localSpeakerIdentity'
PROFILE = 'same-source-local-speaker-topology-v1'
PARTICIPANTS = ('personIds', 'visiblePersonIds', 'mentionedPersonIds', 'speakerId')
NEW_ID = re.compile(r'local-[a-f0-9]{8,24}')


def need(value, message):
    if not value:
        raise v.InvalidOutput(message)


def risks(facts, video):
    """Return questions for ungrounded on-screen speakers, never split decisions."""
    result = []
    related = {r['personId'] for p in facts['persons'] for r in p['relations']}
    for person in facts['persons']:
        pid = person['id']
        if (person['nameStatus'] != 'unknown' or person['name'] or person['aliases']
                or person['relations'] or pid in related
                or person['referenceMatch']['status'] != 'unknown'
                or person['referenceMatch']['anchorId'] or person['referenceMatch']['visualEvidenceIds']):
            continue
        if any(r['kind'] == 'visual' and pid in r['visiblePersonIds'] for r in facts['evidence']):
            continue
        rows = [r for r in facts['evidence'] if r['kind'] in ('speech', 'subtitle')
                and r['speechMode'] == 'dialogue' and r['speakerId'] == pid
                and pid in r['visiblePersonIds']]
        rows.sort(key=lambda r: (r['start'], r['end'], r['id']))
        if (len({r['sceneId'] for r in rows}) != 1
                or any(pid in r['mentionedPersonIds']
                    or not set(r['visiblePersonIds'] + r['mentionedPersonIds'] + [pid]) <= set(r['personIds'])
                    for r in rows)):
            continue
        if not any(a['sceneId'] == b['sceneId'] and a['end'] <= b['start']
                   for i, a in enumerate(rows) for b in rows[i + 1:]):
            continue
        # The bounded repair can preserve all consumers only when this local
        # person has no other attributed narration/voice/evidence to rewrite.
        other = [r for r in facts['evidence'] if (r['speakerId'] == pid
            or any(pid in r[key] for key in PARTICIPANTS[:-1])) and r not in rows]
        if other or len(rows) > 8:
            continue
        ids = [r['id'] for r in rows]
        events = [e['id'] for e in facts['events'] if set(e['evidenceIds']) & set(ids)]
        if not events:
            continue
        if any((e['speakerId'] == pid or pid in e['subjects']) and e['id'] not in events
               for e in facts['events']):
            continue  # Do not leave a consumer outside this same-patch scope.
        start, end = min(r['start'] for r in rows), max(r['end'] for r in rows)
        scenes = {s['id']: s for s in facts['scenes']}
        if (not 0 <= start <= end <= video['durationSeconds']
                or any(not 0 <= r['start'] <= r['end'] <= video['durationSeconds']
                       or r['sceneId'] not in scenes
                       or not 0 <= scenes[r['sceneId']]['start'] <= r['start'] <= r['end']
                           <= scenes[r['sceneId']]['end'] <= video['durationSeconds'] for r in rows)):
            continue  # Time issues are repaired first by their existing scope.
        metadata = {'localTopologyProfile': PROFILE, 'personSha256': v.digest(person),
            'speechEvidenceIds': ids, 'speechRowsSha256': {r['id']: v.digest(r) for r in rows},
            'consumerEventIds': events, 'maxGroups': len(rows),
            'consumerEnding': bool(set(facts['endingEvidenceIds']) & set(ids)),
            'riskIsNotSplitDecision': True}
        identity = {'targetKind': 'person', 'targetId': pid, 'field': FIELD}
        result.append({'id': 'src-' + v.digest(identity)[:20], **identity,
            'reason': '未命名本地发话者没有独立画面身份绑定，同场景多句被归为同一人；同次核清是否同一人，不能仅按旧编号合并或程序拆人。',
            'start': start, 'end': end, 'blocking': True, 'metadata': metadata})
    return result


def schema():
    binding = v.obj({'speechEvidenceId': v.TEXT, 'appearanceEvidenceId': v.TEXT,
        'sourceQuote': v.TEXT, 'assignment': {'type': 'string', 'const': 'onscreen_speaker'}})
    group = v.obj({'personId': v.TEXT, 'nameStatus': {'type': 'string', 'const': 'unknown'},
        'role': v.TEXT, 'speechEvidenceIds': v.arr(v.TEXT),
        'appearanceEvidenceIds': v.arr(v.TEXT), 'speakerBindings': v.arr(binding)})
    return v.obj({'decision': {'type': 'string', 'enum': ['same_person', 'split']},
        'groups': v.arr(group), 'basis': v.TEXT})


def topology_issues(contract):
    return [i for i in contract['issues'] if i['targetKind'] == 'person' and i['field'] == FIELD]


def bound_issue(contract, issue):
    """Recompute authorization from this immutable projected source, not a label."""
    selected = [i for i in risks(contract['projected'],
        {'durationSeconds': contract['durationSeconds']}) if i['id'] == issue['id']]
    need(len(selected) == 1 and selected[0] == issue,
         '本地拓扑授权范围、人物、原行或消费依赖不同于同份来源的风险选择')
    return issue['metadata']


def declarations(contract, answers):
    """Only model-declared unknown IDs enter the provisional validation index."""
    people = {p['id']: deepcopy(p) for p in contract['projected']['persons']}
    original_ids = set(people)
    for issue in topology_issues(contract):
        metadata = bound_issue(contract, issue)
        answer = answers.get(issue['id'], {})
        if answer.get('resolved') is not True:
            continue
        value = answer.get('value'); v.conform(value, schema())
        pid = issue['targetId']
        need(not any(i['targetKind'] == 'person' and i['targetId'] == pid
                     and i['field'] != FIELD and answers.get(i['id'], {}).get('resolved') is True
                     for i in contract['issues']),
             '本地未知人物拓扑不能同次被姓名、身份或跨集匹配答案覆盖')
        original = people[pid]
        need(v.digest(original) == metadata['personSha256']
             and original['nameStatus'] == 'unknown' and not original['name']
             and not original['aliases'] and not original['relations']
             and original['referenceMatch']['status'] == 'unknown', '本地拓扑不能修改具名、别名、关系或跨集身份')
        groups = value['groups']; ids = [g['personId'] for g in groups]
        need(value['basis'].strip() and len(ids) == len(set(ids)) and ids.count(pid) == 1,
             '本地拓扑须明确来源理由并保留原编号且各组不重复')
        need((value['decision'] == 'same_person' and ids == [pid])
             or (value['decision'] == 'split' and 2 <= len(ids) <= metadata['maxGroups']),
             '本地拓扑决定与分组数量矛盾')
        assigned = [eid for g in groups for eid in g['speechEvidenceIds']]
        need(len(assigned) == len(set(assigned)) and set(assigned) == set(metadata['speechEvidenceIds']),
             '本地拓扑必须完整且唯一分配授权原对白，不能漏句或引入无关对白')
        for group in groups:
            gid = group['personId']
            need(group['role'].strip() and group['speechEvidenceIds'], '本地人物须有模型角色说明及本人原对白')
            if gid == pid:
                people[gid]['role'] = group['role']
                continue
            need(gid not in people and gid not in original_ids and NEW_ID.fullmatch(gid) is not None,
                 '新增本地人物仅用新opaque编号，不能覆盖既有人物或硬配姓名')
            # These fields explicitly assert unknown, not an inferred identity.
            people[gid] = {'id': gid, 'name': '', 'nameStatus': 'unknown', 'nameEvidence': '',
                'aliases': [], 'role': group['role'], 'relations': [],
                'referenceMatch': {'status': 'unknown', 'anchorId': '', 'visualEvidenceIds': [], 'basis': ''}}
    return people


def validate_answer(issue, value, proofs, original, final_rows, people, answers, contract):
    """Bind every grouping to new same-time direct model visual observations."""
    v.conform(value, schema())
    pid, meta = issue['targetId'], bound_issue(contract, issue)
    raw = {r['id']: r for r in original['evidence']}
    indexed = {r['id']: r for r in proofs}
    all_visual_ids = [eid for g in value['groups'] for eid in g['appearanceEvidenceIds']]
    need(len(all_visual_ids) == len(set(all_visual_ids)) and set(all_visual_ids) == set(indexed),
         '本地拓扑回答只能携带各组实际使用的新画面证明，不能夹带旧行或无关事实')
    receipts = []
    for eid in meta['speechEvidenceIds']:
        need(eid in raw and v.digest(raw[eid]) == meta['speechRowsSha256'][eid], '本地拓扑原对白行哈希不同')
    for group in value['groups']:
        gid = group['personId']; refs = group['appearanceEvidenceIds']
        need(refs and len(refs) == len(set(refs)) and set(refs) <= set(indexed)
             and not set(refs) & set(raw), '本地人物必须提供本轮新观察的独立画面证据')
        bindings = group['speakerBindings']
        need(len(bindings) == len(group['speechEvidenceIds'])
             and {b['speechEvidenceId'] for b in bindings} == set(group['speechEvidenceIds'])
             and {b['appearanceEvidenceId'] for b in bindings} == set(refs),
             '每句授权对白必须独立绑定发话者画面，不能只给一个背景人物')
        for binding in bindings:
            eid, vid = binding['speechEvidenceId'], binding['appearanceEvidenceId']
            row, visual = raw[eid], indexed.get(vid)
            need(vid in refs and visual is not None and visual['kind'] == 'visual'
                 and visual['sceneId'] == row['sceneId']
                 and row['start'] <= visual['start'] <= visual['end'] <= row['end']
                 and visual['personIds'] == [gid] and visual['visiblePersonIds'] == [gid]
                 and not visual['mentionedPersonIds'] and not visual['speakerId']
                 and visual['speechMode'] == 'none' and not visual['text'] and visual['observation'].strip(),
                 '发话者分组缺本句同时段单主体直接画面，不能借背景、别句或旧图证明')
            need(binding['sourceQuote'] == row['text'] and binding['assignment'] == 'onscreen_speaker',
                 '发话者分组必须保留完整原话及模型明确口型发话绑定')
            final = final_rows[eid]
            need(all(final[k] == row[k] for k in set(row) - set(PARTICIPANTS))
                 and final['speakerId'] == gid
                 and all(final[key] == [gid if item == pid else item for item in row[key]]
                         for key in PARTICIPANTS[:-1]),
                 '拓扑分组与同次参与者修正不一致，或偷改其他人物、原话类型/时间')
            receipts.append({'speechEvidenceId': eid, 'personId': gid,
                'originalRowSha256': v.digest(row), 'finalRowSha256': v.digest(final),
                'appearanceEvidenceId': vid, 'appearanceRowSha256': v.digest(visual),
                'speakerBinding': deepcopy(binding), 'personSha256': v.digest(people[gid])})
    consumer_receipts = []
    event_rows = {e['id']: e for e in original['events']}
    assignments = {eid: g['personId'] for g in value['groups'] for eid in g['speechEvidenceIds']}
    for event_id in meta['consumerEventIds']:
        entries = [i for i in contract['issues'] if i['targetKind'] == 'event'
                   and i['targetId'] == event_id and i['field'] == 'sourceConsistency']
        need(len(entries) == 1 and answers[entries[0]['id']]['resolved'] is True,
             '本地人物拓扑必须同次明确修正每个消费事件，不能程序派生主体或遗留旧因果')
        answer = answers[entries[0]['id']]
        event_value = answer.get('value', {})
        affected = [eid for eid in event_rows[event_id]['evidenceIds'] if eid in assignments]
        attributed = {assignments[eid] for eid in affected}
        need(attributed <= set(event_value.get('subjects', [])),
             '同步消费事件不能漏掉已明确分组的原对白主体或把已识别人设为未知')
        claims = event_value.get('subjectEvidence', [])
        need(all(any(c.get('personId') == assignments[eid] and c.get('role') == 'speaker'
                     and eid in c.get('evidenceIds', []) for c in claims) for eid in affected),
             '同步消费事件须逐句保留各分组发话者的直接原对白证明')
        if event_rows[event_id]['speakerId'] == pid:
            need(event_value.get('speakerId') in attributed and event_value.get('speechMode') == 'dialogue',
                 '已明确本地对白发话者不能被消费事件置空或改成旁白')
        consumer_receipts.append({'eventId': event_id, 'issueId': entries[0]['id'],
            'originalEventSha256': v.digest(event_rows[event_id]),
            'modelValueSha256': v.digest(event_value), 'speechEvidenceIds': affected,
            'subjectIds': sorted(attributed)})
    if meta['consumerEnding']:
        entries = [i for i in contract['issues'] if i['targetKind'] == 'ending'
                   and i['targetId'] == 'ending' and i['field'] == 'ending']
        need(len(entries) == 1 and answers[entries[0]['id']]['resolved'] is True,
             '片尾消费的本地人物来源须由模型同次核清，不能保留未确认的旧人物聚合')
    return {'profile': PROFILE, 'issueId': issue['id'], 'targetPersonId': pid,
        'originalPersonSha256': meta['personSha256'],
        'declaredPersonIds': [g['personId'] for g in value['groups']],
        'decision': value['decision'], 'groups': deepcopy(value['groups']),
        'basis': value['basis'], 'speechBindings': receipts,
        'consumerEvents': consumer_receipts, 'consumerEnding': meta['consumerEnding'],
        'sourceWindow': {'start': issue['start'], 'end': issue['end']},
        'performedBy': 'source_model_patch', 'programInferredFacts': False}
