"""Admission for citation-only repair of immutable paid video responses.

These pure checks never approve an identity, create a delivery proof, or patch
text. The caller must validate native provenance, obtain blind transcriptions
and a real revision, and pass every default strict validator afterwards.
"""
from copy import deepcopy

PROTOCOL = 'identity-citation-recovery-v1'


def evidence_plan(decision, group, frames):
    """Plan blind checks using only same-source images attached to this reply."""
    import desktop_identity_conflicts as identity
    import desktop_identity_name_evidence as names

    plans, _candidate = identity._scoped_plan(decision, group, frames, citation_recovery=True)
    renamed = {row['canonicalName'] for row in plans if row['canonicalName'] != row['variant']}
    identity._need(bool(renamed), '姓名引用恢复必须包含原裁决已选择的改名位置')
    by_id = {frame['frameId']: frame for frame in frames}
    allowed = set(group['allowedFrameIds'])
    episodes = {row['episode'] for row in group['occurrences'] + group['sourcePersons']
        + group.get('witnessSourcePersons', [])}
    sources = {}
    for row in group['candidateSourcePersons']:
        if row['episode'] in episodes:
            sources.setdefault(row['person']['name'], set()).add(row['episode'])
    selected, claims, seen = set(), [], set()

    def add_claim(name, original, candidates):
        key = (name, original['frameId'])
        if key in seen:
            return
        identity._need(bool(candidates), '姓名引用恢复缺少既有同来源原图')
        for frame in candidates:
            names.frame_key(frame)
        ids = [frame['frameId'] for frame in candidates]
        identity._need(original['frameId'] in ids, '姓名核字锚点不是候选原图')
        claims.append({'name': name, 'originalFrameId': original['frameId'], 'candidateFrameIds': ids})
        selected.update(ids)
        seen.add(key)

    # A missing or wrong-source quote has no valid old anchor. Choose from the
    # already attached same-source frames, never from a new source or new pixel.
    for name in sorted(renamed):
        candidates = [frame for frame in frames if frame['frameId'] in allowed
            and frame['episode'] in sources.get(name, set())]
        identity._need(bool(candidates), '姓名引用恢复缺少已附同来源候选原图')
        cited = [by_id[item['frameId']] for item in names._evidence(decision)
            if name in item['quote'] and by_id[item['frameId']] in candidates]
        anchor = cited[0] if cited else candidates[0]
        add_claim(name, anchor, candidates)

    # Validate each use before deduplication. Retained target subtitles remain
    # tied to their own pixels; they cannot excuse another occurrence's rename.
    for item, context, occurrence in names._evidence_contexts(decision):
        original = by_id[item['frameId']]
        for name in sorted(names._names(decision, group)):
            if name not in item['quote']:
                continue
            source_name = original['episode'] in sources.get(name, set())
            subtitle = (context == 'occurrence' and names._unchanged_target_subtitle(
                item, name, occurrence, group, by_id) or context == 'group' and any(
                names._unchanged_target_subtitle(item, name, row, group, by_id)
                for row in decision['occurrences']))
            repairable = name in renamed and (context == 'group' or context == 'occurrence'
                and occurrence['canonicalName'] == name
                and next(row for row in plans if row['occurrenceId'] == occurrence['occurrenceId'])['variant'] != name)
            identity._need(source_name or subtitle or repairable,
                '姓名引用恢复不能放宽非改名位置的来源授权')
            if name in renamed and not subtitle:
                continue  # The renamed name already has a same-source plan.
            candidates = [original] if not source_name else [frame for frame in frames
                if frame['frameId'] in allowed and frame['episode'] == original['episode']
                and frame['videoSha256'] == original['videoSha256']
                and abs(frame['timeSeconds'] - original['timeSeconds']) <= 1.000001]
            add_claim(name, original, candidates)
    return {'protocol': names.PROTOCOL, 'decisionSha256': names._digest(decision),
        'groupSha256': names._digest(group), 'framesSha256': names._digest(frames), 'claims': claims,
        'frames': [deepcopy(frame) for frame in frames if frame['frameId'] in selected]}


def validate_candidate(decision, group, frames, before):
    """Validate original spans and candidate citations; deliberately return None."""
    import desktop_identity_conflicts as identity

    evidence_plan(decision, group, frames)
    identity._need(isinstance(before, dict) and before.get('episode') == group['targetEpisode'],
        '姓名引用恢复没有绑定目标原文')
    positions = {}
    for row in group['occurrences']:
        text = identity._text(before, row['field'])
        start, end = row['start'], row['end']
        identity._need(type(start) is int and type(end) is int and 0 <= start < end <= len(text)
            and text[start:end] == row['variant']
            and row.get('before') == identity._context(text, start, end), '姓名引用恢复原文位置已变化')
        old = positions.setdefault(row['field'], [])
        identity._need(not any(start < b and a < end for a, b in old), '姓名引用恢复位置重复或重叠')
        old.append((start, end))


def semantic_projection(decision):
    """Compare paid identity choices while ignoring scene wording and reasons."""
    import desktop_identity_conflicts as identity

    required = {'groupId', 'resolution', 'canonicalName', 'evidence', 'reason', 'occurrences'}
    identity._need(isinstance(decision, dict) and set(decision) in (required, required | {'nameClaims'}),
        '历史身份裁决字段无效')
    identity._need(all(isinstance(decision[key], str) for key in ('groupId', 'resolution', 'canonicalName'))
        and isinstance(decision['occurrences'], list), '历史身份裁决结构无效')
    occurrences, seen = [], set()
    for row in decision['occurrences']:
        identity._need(isinstance(row, dict) and set(row) == {'occurrenceId', 'canonicalName', 'evidence'}
            and isinstance(row['occurrenceId'], str) and isinstance(row['canonicalName'], str)
            and row['occurrenceId'] not in seen, '历史身份裁决位置无效或重复')
        seen.add(row['occurrenceId'])
        occurrences.append({key: row[key] for key in ('occurrenceId', 'canonicalName')})
    return {key: decision[key] for key in ('groupId', 'resolution', 'canonicalName')} | {
        'occurrences': sorted(occurrences, key=lambda row: row['occurrenceId'])}


def validate_target_scene_preservation(original, revised, group, frames):
    """Keep every original target-scene quote at its original decision scope."""
    import desktop_identity_conflicts as identity

    by_id = {frame['frameId']: frame for frame in frames}
    identity._need(semantic_projection(original) == semantic_projection(revised),
        '姓名引用修订改变原身份选择')
    old_rows = {row['occurrenceId']: row for row in original['occurrences']}
    new_rows = {row['occurrenceId']: row for row in revised['occurrences']}
    scopes = [(original, revised), *[(row, new_rows[key]) for key, row in old_rows.items()]]
    for old, new in scopes:
        identity._need(isinstance(new.get('evidence'), list), '姓名引用修订证据结构无效')
        for item in old['evidence']:
            identity._need(item['frameId'] in by_id, '原目标场景引用不属于已附原图')
            if by_id[item['frameId']]['episode'] == group['targetEpisode']:
                identity._need(new['evidence'].count(item) >= old['evidence'].count(item),
                    '姓名引用修订不得更改或删除原目标集场景引文')
