"""Navigate explicit cross-episode identity corrections back to original media.

Writer notes are untrusted suspicion signals, never identity evidence. This
module neither elects a name nor changes a body. The caller must verify each
target occurrence against the original target video and source name frames.
"""
from collections import defaultdict
from copy import deepcopy
import re

import desktop_identity_conflicts as identity

DISCOVERY_VERSION = 'explicit-identity-correction-v1'
EPISODE = re.compile(r'第\s*(\d+)\s*集')
ERROR = re.compile(r'误判|误认|误写|错认|认错|误将|误把|身份错误|人物误属')
IDENTITY = re.compile(r'姓名|人名|人物|身份|女主|男主|误(?:判|认|写)为|错认为|错认成')
CORRECTION = re.compile(r'更正|纠正|修正|应为|应是|实际为|实际是|确认为|确认.{0,8}为')
TIMESTAMP = re.compile(r'(?<!\d)(?:\d{1,2}:)?\d{1,2}:\d{2}(?:\.\d+)?')
NAME_CARD = re.compile(r'字卡|姓名标注|字幕(?:标注|标明|显示|写着|写有)')
RELATIVE_SUFFIX = re.compile(r'(?:的)?(?:大姑|小姑|姑姑|姑父|姑妈|小叔|叔叔|叔父|小婶|婶婶|伯父|伯母|'
    r'堂妹|堂姐|堂弟|堂哥|表妹|表姐|表弟|表哥|二妹|小妹|妹妹|姐姐|弟弟|哥哥|'
    r'父亲|母亲|爸爸|妈妈|丈夫|妻子|女儿|儿子|家人|爷爷|奶奶|外公|外婆)')


def _people(sources):
    rows, by_name = [], defaultdict(list)
    for episode, source in sorted(sources.items()):
        for index, person in enumerate(source.get('persons', [])):
            if not isinstance(person, dict):
                continue
            name = person.get('name')
            if isinstance(name, str) and identity.HAN_NAME.fullmatch(name):
                row = {'episode': int(episode), 'person': deepcopy(person),
                    'sourcePersonIndex': index, 'sourceObservationSha256': identity._digest(source)}
                rows.append(row)
                by_name[name].append(person)
    names = {name for name, people in by_name.items() if not identity._reference_only(name, people)}
    return [row for row in rows if row['person']['name'] in names], names


def _referenced_targets(note):
    """Require a nearby explicit episode; a casual 'previously' is insufficient."""
    references, targets = list(EPISODE.finditer(note)), set()
    for error in ERROR.finditer(note):
        previous = [match for match in references if match.end() <= error.start()]
        if previous and error.start() - previous[-1].end() <= 60:
            targets.add(int(previous[-1][1]))
            continue
        following = [match for match in references if match.start() >= error.end()]
        if following and following[0].start() - error.end() <= 12:
            targets.add(int(following[0][1]))
    return targets


def discover_correction_hints(sources, bodies):
    """Return bounded explicit notes that nominate existing bodies for checking.

    Names must already occur in source observations, and one must occur in the
    target body. Two observed names are necessary to express an attribution
    disagreement. Generic labels and names invented only in notes are excluded.
    """
    _rows, names = _people(sources)
    hints = []
    for trigger_episode, body in sorted(bodies.items()):
        for index, note in enumerate(body.get('notes', [])):
            if (not isinstance(note, str) or not ERROR.search(note)
                    or not IDENTITY.search(note) or not CORRECTION.search(note)):
                continue
            candidates = sorted({row[2] for row in identity._literal_spans(note, names)})
            if len(candidates) < 2:
                continue
            for target in sorted(_referenced_targets(note)):
                if target == int(trigger_episode) or target not in sources or target not in bodies:
                    continue
                target_body = bodies[target]
                if not any(identity._literal_spans(target_body.get(field, ''), set(candidates))
                        for field in identity.BODY_FIELDS):
                    continue
                material = {'discoveryVersion': DISCOVERY_VERSION, 'targetEpisode': target,
                    'triggerEpisode': int(trigger_episode), 'noteIndex': index, 'note': note,
                    'noteSha256': identity._digest(note), 'candidateNames': candidates,
                    'targetBodySha256': identity._digest(target_body),
                    'triggerBodySha256': identity._digest(body),
                    'sourceSetSha256': identity._digest(sources)}
                hints.append({'id': 'identity-correction-hint-' + identity._digest(material)[:24], **material})
    return hints


def _direct_name_positions(name, evidence):
    # “张小雨小叔” identifies the uncle, not 张小雨. Keep original evidence
    # untouched; exclude only these positions from name-card navigation.
    return [match.start() for match in re.finditer(re.escape(name), evidence)
        if not RELATIVE_SUFFIX.match(evidence[match.end():])]


def _witness_eligible(row):
    name = row['person']['name']
    evidence = row['person'].get('nameEvidence', '')
    # A row mentioning the full name only as another person's relative label
    # cannot provide a direct full-name witness, even if it later uses a nickname.
    return name not in evidence or bool(_direct_name_positions(name, evidence))


def _witness_rank(row, trigger_episodes):
    person = row['person']
    evidence = person.get('nameEvidence', '')
    positions = _direct_name_positions(person['name'], evidence)
    direct = bool(positions)
    card = any(0 <= position - marker.end() <= 30
        and not re.search(r'[。；;\n]', evidence[marker.end():position])
        for position in positions for marker in NAME_CARD.finditer(evidence))
    timed = bool(TIMESTAMP.search(evidence))
    return (not card, not (direct and timed), not timed,
        row['episode'] not in trigger_episodes, row['episode'], row['sourcePersonIndex'])


def correction_groups(hints, sources, bodies):
    """Build contextual_people-compatible target spans without choosing identity.

    Recompute and compare hints so stale bodies/notes cannot authorize a patch.
    Only existing raw source people can become candidates. Witness selection
    is navigation; original frames must still independently establish a name.
    """
    fresh = {hint['id']: hint for hint in discover_correction_hints(sources, bodies)}
    by_target = defaultdict(list)
    for hint in hints:
        if not isinstance(hint, dict) or fresh.get(hint.get('id')) != hint:
            raise identity.InvalidResolution('人物纠正线索已变化，须重新从当前正文和原读定位')
        by_target[hint['targetEpisode']].append(deepcopy(hint))
    rows, _names = _people(sources)
    groups = []
    for episode, target_hints in sorted(by_target.items()):
        target_hints = list({hint['id']: hint for hint in target_hints}.values())
        names = set().union(*(set(hint['candidateNames']) for hint in target_hints))
        occurrences = []
        for field in identity.BODY_FIELDS:
            text = bodies[episode].get(field, '')
            for start, end, name in identity._literal_spans(text, names):
                occurrences.append({'episode': episode, 'field': field, 'variant': name,
                    'start': start, 'end': end, 'before': identity._context(text, start, end)})
        people = [deepcopy(row) for row in rows
            if row['episode'] == episode and row['person']['name'] in names]
        witnesses, trigger_episodes = [], {hint['triggerEpisode'] for hint in target_hints}
        # At most two source-located witnesses per candidate, not the whole
        # season cast. These raw observations never become a canonical answer.
        for name in sorted(names):
            candidates = [row for row in rows if row['episode'] != episode
                and row['person']['name'] == name and _witness_eligible(row)]
            for row in sorted(candidates, key=lambda item: _witness_rank(item, trigger_episodes))[:2]:
                witnesses.append({**deepcopy(row), 'witness': True,
                    'selectionReason': '明确人物纠正备注提及的既有原读候选，尚待目标原片与姓名原图核证'})
        material = {'discoveryVersion': DISCOVERY_VERSION, 'targetEpisode': episode,
            'variants': sorted(names), 'occurrences': occurrences, 'sourcePersons': people,
            'witnessSourcePersons': witnesses, 'correctionHints': target_hints,
            'sourceObservation': deepcopy(sources[episode]),
            'requiredResolution': 'contextual_people',
            'requiresTargetVideo': True, 'programCertifiedFactualAccuracy': False}
        groups.append({'id': 'identity-correction-' + identity._digest(material)[:24], **material})
    return groups


def validate_correction_resolution(decision, group, bodies, frames):
    """Do not let a note-triggered attribution check become a global rename."""
    if decision.get('resolution') not in {'contextual_people', 'unresolved'}:
        raise identity.InvalidResolution('人物归属纠正必须逐位置核对，不能整组改名或仅按异名结案')
    by_frame = {frame.get('frameId'): frame for frame in frames}
    if decision.get('resolution') == 'contextual_people':
        for occurrence in decision.get('occurrences', []):
            evidence = occurrence.get('evidence', [])
            if not any(by_frame.get(item.get('frameId'), {}).get('episode') == group['targetEpisode']
                    for item in evidence):
                raise identity.InvalidResolution('人物归属位置必须包含目标集原图，只有姓名字卡不能证明该场景人物')
    return identity.validate_scoped_group(decision, group, bodies, frames)


def unresolved_target_groups(groups, sources, bodies):
    """Project genuine unresolved body spans onto their complete target video.

    Source-only names and historical notes remain context, never required
    claims. No model reason is read, no replacement name is chosen here.
    """
    rows, _names = _people(sources)
    by_target = defaultdict(dict)
    parents = defaultdict(dict)
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get('id'), str):
            raise identity.InvalidResolution('未决人物组结构无效')
        for occurrence in group.get('occurrences', []):
            if occurrence.get('field') not in identity.BODY_FIELDS:
                continue
            episode, field = occurrence.get('episode'), occurrence['field']
            if episode not in sources or episode not in bodies:
                raise identity.InvalidResolution('未决人物正文目标缺少原片来源')
            start, end, variant = occurrence.get('start'), occurrence.get('end'), occurrence.get('variant')
            text = bodies[episode].get(field, '')
            if (type(start) is not int or type(end) is not int or not 0 <= start < end <= len(text)
                    or text[start:end] != variant or variant not in group.get('variants', [])
                    or occurrence.get('before') != identity._context(text, start, end)):
                raise identity.InvalidResolution('未决人物正文位置已经变化')
            key = (field, start, end)
            value = {key: deepcopy(occurrence[key]) for key in
                ('episode', 'field', 'variant', 'start', 'end', 'before')}
            if key in by_target[episode] and by_target[episode][key] != value:
                raise identity.InvalidResolution('未决人物位置授权互相冲突')
            by_target[episode][key] = value
            parents[episode][group['id']] = identity._digest(group)
    result = []
    for episode, keyed in sorted(by_target.items()):
        occurrences = [keyed[key] for key in sorted(keyed)]
        previous = {}
        for row in occurrences:
            if row['start'] < previous.get(row['field'], -1):
                raise identity.InvalidResolution('未决人物正文位置重叠')
            previous[row['field']] = row['end']
        hints = [{'kind': 'unresolved-body-occurrences', 'parentGroupId': group_id,
            'parentGroupSha256': digest} for group_id, digest in sorted(parents[episode].items())]
        material = {'discoveryVersion': 'unresolved-occurrence-target-v1',
            'recoveryProtocol': 'identity-unresolved-video-v1', 'targetEpisode': episode,
            'variants': sorted({row['variant'] for row in occurrences}), 'occurrences': occurrences,
            'sourcePersons': [deepcopy(row) for row in rows if row['episode'] == episode],
            'witnessSourcePersons': [], 'correctionHints': hints,
            'sourceObservation': deepcopy(sources[episode]),
            'requiredResolution': 'contextual_people', 'requiresTargetVideo': True,
            'programCertifiedFactualAccuracy': False}
        result.append({'id': 'identity-video-target-' + identity._digest(material)[:24], **material})
    return result
