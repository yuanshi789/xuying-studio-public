"""Pure suspicion selection and evidence-bound name-only patch validation.

No name is elected by frequency or by this module. Source persons remain
unreviewed observations; the caller must supply actual original-video frames.
"""
from collections import defaultdict
from copy import deepcopy
import hashlib
import json
import re

BODY_FIELDS = ("summary", "synopsis", "content")
HAN_NAME = re.compile(r"[\u3400-\u9fff]{2,5}\Z")
NOTE_FIELD = re.compile(r"notes\.(0|[1-9][0-9]*)\Z")
# These are reference kinds, not decisions about who a person is. In
# particular, a relationship/title difference must not be treated as a
# one-character misspelling of a legal name.
ROLE_REFERENCES = frozenset((
    "皇上", "皇帝", "父皇", "母后", "太医", "太监", "王爷", "王妃", "皇后", "贵妃",
    "员外", "员外爷", "侍从", "随从", "侍女", "侍卫", "仆人", "丫鬟", "嬷嬷", "奶娘",
    "男子", "女子", "男人", "女人", "男主", "女主", "老人", "老仆", "婴儿", "孩子",
    "主持人", "司仪", "保安", "保镖", "老爷", "少爷",
    # Descriptive labels used by the screenplay when a minor character has
    # no revealed name.  They are source observations, not name candidates;
    # scanning their three-character prefixes through body prose produces
    # false conflicts such as 相亲对/相亲遇/相亲遭/相亲黄.
    "相亲男", "相亲女", "相亲对象", "相亲人",
))
# Kinship labels, office titles, and visual labels are references used by the
# outline writer. They are not personal-name spellings. Keeping them out of
# the conflict graph prevents a season-wide identity review from treating
# unrelated people such as “大姑/大姐夫” or “短发女子/长发女子” as one typo
# group. A real named character remains eligible when its source observation
# uses a personal name rather than one of these labels.
ROLE_LABEL_PATTERNS = (
    re.compile(r"(?:大|二|三|四|小|亲|堂|表)?(?:姑|姨|叔|婶|伯|舅|姐|哥|嫂|弟|妹)(?:夫|父|母)?\Z"),
    re.compile(r"[\u3400-\u9fff]{0,2}(?:家长|部长|局长|院长|主任|经理|总裁|总|先生|小姐|律师|医生|护士|助理|秘书)\Z"),
    re.compile(r"(?:卷发|短发|长发|白发|白须|白衣|黑衣|年轻|中年|老年|眼镜|西装|斗篷)(?:男子|女子|男人|女人|男孩|女孩|妇人|老人|老者)\Z"),
)
DESCRIPTIVE_REFERENCE = re.compile(
    r"(?:.*(?:衣|衫|袍|裙|外套|夹克|马甲|背心|制服|礼服|西装|军装|唐装|白发|白须)(?:男子|女子|男人|女人|男|女|青年|老人|老者|妇人|侍从|随从|侍女|侍卫|嬷嬷|官员|表妹)"
    r"|(?:年轻|中年|老年|白发|白须)(?:男子|女子|男人|女人|老人|老者)"
    r"|[\u3400-\u9fff]{1,3}家(?:男子|女子|男女|父子|父女|母子|母女|兄弟|姐妹|姐弟|子弟|弟弟|哥哥|青年)"
    r"|.*(?:的|之)(?:母|父|妻|夫|子|女|丈夫|妻子|夫人|婆婆|母亲|父亲|儿子|女儿)"
    r"|.*(?:母亲|父亲|丈夫|妻子|夫人|婆婆)"
    r"|(?:.*府)?(?:侍从|随从|侍女|侍卫|仆人|丫鬟)[甲乙丙丁一二三四]?"
    r"|(?:大|小)?皇[子孙]|.*(?:皇帝|皇室|皇族)|.*王府.*)\Z")
CONTEXTUAL_TITLE = re.compile(r"[\u3400-\u9fff]{1,2}(?:姑娘|娘娘|奶娘|先生|公子|小姐|大哥|大姐|大娘|老爷)\Z")
SHORT_ROLE_TITLE = re.compile(r"[\u3400-\u9fff]{1,2}(?:少|总|父|母|弟|爷|家主)\Z")
NON_PERSON_REFERENCE = re.compile(r"(?:管家|管事)\Z|之事\Z")
NAMING_MARKER = re.compile(r"字卡|姓名标注|字幕标注|取名|小名|名叫|叫做|名字(?:叫|是)")
QUOTED_REFERENCE = re.compile(r"[“‘「『\"']([\u3400-\u9fff]{2,5})[”’」』\"']")
QUANTIFIED_PHRASE = re.compile(r"[一二三四五六七八九十百千万]+(?:省|市|州|县|郡|国|城|名|位|家|人|次|天|年|月|日)")


class InvalidResolution(ValueError):
    pass


def _need(condition, message):
    if not condition:
        raise InvalidResolution(message)


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _fields(body):
    for field in BODY_FIELDS:
        text = body.get(field)
        if isinstance(text, str):
            yield field, text
    notes = body.get("notes", [])
    for index, text in enumerate(notes if isinstance(notes, list) else []):
        if isinstance(text, str):
            yield f"notes.{index}", text


def _text(body, field):
    if field in BODY_FIELDS:
        text = body.get(field)
    else:
        match = NOTE_FIELD.fullmatch(field)
        _need(match is not None, "仅允许正文三个字段或notes.<index>")
        notes = body.get("notes")
        index = int(match[1])
        _need(isinstance(notes, list) and index < len(notes), "备注索引不存在")
        text = notes[index]
    _need(isinstance(text, str), "待修字段不是文本")
    return text


def _assign(body, field, text):
    if field in BODY_FIELDS:
        body[field] = text
    else:
        body["notes"][int(NOTE_FIELD.fullmatch(field)[1])] = text


def _near(left, right, source_names):
    if left == right:
        return False
    if len(left) != len(right):
        short, long = sorted((left, right), key=len)
        # Only actually observed source forms create a short/full-name
        # suspicion. This is neither a same-person verdict nor an edit.
        return (len(long) == len(short) + 1 and len(short) >= 2
                and long.startswith(short) and left in source_names and right in source_names)
    shared = [a for a, b in zip(left, right) if a == b]
    common = len(shared)
    differences = len(left) - common
    if differences > 1:
        return False
    if len(left) == 2:
        return left[0] == right[0] and left in source_names and right in source_names
    return common >= 2 and len(set(shared)) >= 2


def _count_exact(text, needle):
    """Count overlapping matches too; every model patch needs one location."""
    count, start = 0, text.find(needle)
    while start >= 0:
        count += 1
        start = text.find(needle, start + 1)
    return count


def _context(text, start, end):
    # Keep prompt contexts bounded. The model can select another unique slice
    # from the saved body when a repeated context cannot identify one location.
    for width in (12, 24, 48):
        before = text[max(0, start - width):min(len(text), end + width)]
        if _count_exact(text, before) == 1:
            return before
    return before


def _reference_only(name, people=()):
    if name in ROLE_REFERENCES or DESCRIPTIVE_REFERENCE.fullmatch(name):
        return True
    if any(pattern.fullmatch(name) for pattern in ROLE_LABEL_PATTERNS):
        # A role-shaped string can still be an explicitly named character
        # (for example a name card reading “郑总”).  Keep that narrow source
        # evidence exception consistent with contextual titles below.
        return not any(_explicitly_named_reference(name, _evidence_text(person))
                       for person in people)
    # Phrases such as “顾家管事” and “顾家之事” are role/event references,
    # not names. Keep an explicitly named character when the source evidence
    # contains a naming marker; the marker exception is deliberately narrow.
    if NON_PERSON_REFERENCE.search(name):
        return not any(name in _evidence_text(person) and NAMING_MARKER.search(_evidence_text(person))
            for person in people)
    if not (CONTEXTUAL_TITLE.fullmatch(name) or SHORT_ROLE_TITLE.fullmatch(name)):
        return False
    # A surname/title can itself be the explicit on-screen identifying name.
    # Do not use a suffix blacklist that discards named nicknames/characters.
    return not any(name in QUOTED_REFERENCE.findall(_evidence_text(person))
                   and NAMING_MARKER.search(_evidence_text(person))
                   for person in people)


def _evidence_text(person):
    value = person.get("nameEvidence", "")
    return value if isinstance(value, str) else ""


def _explicitly_named_reference(name, evidence):
    """A naming clause must name this label, with or without quotation marks.

    This only keeps a suspicion eligible for model evidence review. It neither
    confirms a name nor turns a role mentioned beside somebody else's name
    card into a personal name.
    """
    named = re.compile(r"(?:" + NAMING_MARKER.pattern + r")"
        + r"\s*(?:上|中)?\s*(?:显示|写着|标注|标明|姓名|名为|是|为|叫)?\s*[:：]?\s*[“‘「『\"']?\s*"
        + re.escape(name) + r"(?=$|[”’」』\"'\s，,。；;：:、（(\[【])")
    for clause in re.split(r"[，,。；;\n]", evidence):
        for match in named.finditer(clause):
            prefix = clause[:match.start()]
            if not re.search(r"(?:未|无|没有|不曾|并非)[^，,。；;]{0,8}$", prefix):
                return True
    return False


def _literal_spans(text, names):
    found = []
    for name in names:
        start = text.find(name)
        while start >= 0:
            found.append((start, start + len(name), name))
            start = text.find(name, start + 1)
    return _widest_spans(found)


def _widest_spans(found):
    # Protect an observed full reference before its internal short forms.
    selected = []
    for span in sorted(found, key=lambda row: (-(row[1] - row[0]), row[0], row[2])):
        if not any(span[0] < old[1] and old[0] < span[1] for old in selected):
            selected.append(span)
    return sorted(selected)


def discover_conflicts(sources, bodies):
    """Return connected suspicion groups; neither source nor body spelling wins."""
    source_people, named_people, references = [], defaultdict(list), set()
    for episode, source in sorted(sources.items()):
        for person in source.get("persons", []):
            name = person.get("name")
            if isinstance(name, str):
                source_people.append({"episode": int(episode), "person": deepcopy(person)})
                if re.fullmatch(r"[\u3400-\u9fff]{2,12}", name):
                    references.add(name)
                if HAN_NAME.fullmatch(name):
                    named_people[name].append(person)
    anchors = {name for name, people in named_people.items() if not _reference_only(name, people)}
    # A short form actually quoted in source observations protects its span
    # too. Do not manufacture prefixes from a name or the surrounding prose.
    quoted_names = set()
    for row in source_people:
        for short in QUOTED_REFERENCE.findall(_evidence_text(row["person"])):
            if (not _reference_only(short) and any(len(name) == len(short) + 1
                    and name.startswith(short) for name in anchors)):
                references.add(short)
                quoted_names.add(short)
    anchors.update(quoted_names)
    variants = set(anchors)
    texts = [(int(episode), field, text) for episode, body in sorted(bodies.items())
        for field, text in _fields(body)]
    by_length = defaultdict(set)
    for name in anchors:
        by_length[len(name)].add(name)
    # Historical notes are not facts and must not introduce new suspects.
    # Notes still travel with a group detected in the body/source anchors.
    mentions = {}
    for episode, field, text in texts:
        known = _literal_spans(text, references)
        spans = [row for row in known if row[2] in anchors]
        mentions[(episode, field)] = spans
        if field not in BODY_FIELDS:
            continue
        for length, names in by_length.items():
            for start in range(max(0, len(text) - length + 1)):
                candidate = text[start:start + length]
                end = start + length
                if any(start < row[1] and row[0] < end for row in known):
                    continue
                # An unobserved name fragment must not swallow the start of
                # a quantity, e.g. a region followed by "four provinces".
                # Actual source-observed numeric names are already protected
                # by known spans above and remain eligible for comparison.
                if candidate not in anchors and QUANTIFIED_PHRASE.match(text[end - 1:]):
                    continue
                if (HAN_NAME.fullmatch(candidate) and not _reference_only(candidate)
                        and any(candidate[0] == name[0]
                        and _near(name, candidate, anchors) for name in names)):
                    variants.add(candidate)
                    spans.append((start, end, candidate))
        mentions[(episode, field)] = _widest_spans(spans)
    graph = {name: set() for name in variants}
    ordered = sorted(variants)
    for index, left in enumerate(ordered):
        for right in ordered[index + 1:]:
            if _near(left, right, anchors):
                graph[left].add(right)
                graph[right].add(left)
    seen, groups = set(), []
    for seed in ordered:
        if seed in seen:
            continue
        pending, component = [seed], set()
        while pending:
            name = pending.pop()
            if name in component:
                continue
            component.add(name)
            pending.extend(graph[name] - component)
        seen.update(component)
        if len(component) < 2:
            continue
        occurrences = []
        for episode, field, text in texts:
            spans = mentions[(episode, field)]
            if field not in BODY_FIELDS:
                # Notes may cite a misspelling already detected in the body,
                # but cannot introduce a new suspect by themselves.
                spans = _literal_spans(text, references | component)
            for start, end, name in spans:
                if name in component:
                    occurrences.append({"episode": episode, "field": field, "variant": name,
                        "start": start, "end": end, "before": _context(text, start, end)})
        if not occurrences:
            continue
        people = [deepcopy(row) for row in source_people if any(
            name in row["person"]["name"] or (name in quoted_names
                and name in QUOTED_REFERENCE.findall(_evidence_text(row["person"])))
            for name in component)]
        material = {"variants": sorted(component), "occurrences": sorted(occurrences,
            key=lambda row: (row["episode"], row["field"], row["start"], row["variant"])), "sourcePersons": people}
        groups.append({"id": "name-conflict-" + _digest(material)[:24], **material})
    return sorted(groups, key=lambda group: group["id"])


def _object(properties):
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def decision_schema():
    text = {"type": "string"}
    array = lambda item: {"type": "array", "items": item}
    return _object({"decisions": array(_object({"variants": array(text),
        "resolution": {"type": "string", "enum": ["same_person", "accepted_aliases", "distinct_people", "unresolved"]},
        "canonicalName": text, "evidence": array(_object({"frameId": text, "quote": text})), "reason": text})),
        "patches": array(_object({"episode": {"type": "integer", "minimum": 1}, "field": text,
            "before": text, "after": text}))})


def scoped_decision_schema(groups=None):
    """Schema for evidence-scoped, occurrence-level identity repair.

    The model never supplies free-form before/after text.  It chooses a
    canonical candidate for a group or for exact occurrence IDs; the program
    constructs all patches from the immutable body spans.
    """
    text = {"type": "string"}
    frame_id = {"type": "string"}
    allowed_frames = sorted({key for group in groups or [] for key in group.get("allowedFrameIds", [])})
    if allowed_frames:
        frame_id["enum"] = allowed_frames
    evidence = {"type": "array", "items": _object({"frameId": frame_id, "quote": text})}
    occurrence = _object({"occurrenceId": text, "canonicalName": text, "evidence": evidence})
    group_id = {"type": "string"}
    if groups:
        group_id["enum"] = [group["id"] for group in groups]
    claim = _object({"variant": text, "evidence": evidence})
    decision = _object({"groupId": group_id,
        "resolution": {"type": "string", "enum": ["same_person", "accepted_aliases",
            "distinct_people", "contextual_people", "unresolved"]},
        "canonicalName": text, "evidence": evidence, "reason": text,
        "occurrences": {"type": "array", "items": occurrence},
        "nameClaims": {"type": "array", "items": claim}})
    decision['required'] = [key for key in decision['required'] if key != 'nameClaims']
    return _object({"decisions": {"type": "array", "items": decision}})


def scoped_groups(groups, sources, frames):
    """Add stable occurrence IDs, source-only candidates and frame boundaries."""
    result = []
    for group in groups:
        row = deepcopy(group)
        witness = deepcopy(group.get('witnessSourcePersons', []))
        base_people = deepcopy(group["sourcePersons"]) + witness
        episodes = {item["episode"] for item in group["occurrences"] + base_people}
        candidates = base_people
        known = {(item["episode"], _digest(item["person"])) for item in candidates}
        # Existing source persons from conflict episodes remain available as
        # candidates. Witness episodes contribute only the deterministic
        # witness selected by the program above; never expose their whole cast.
        conflict_episodes = {item['episode'] for item in group['occurrences'] + group['sourcePersons']}
        for episode in sorted(conflict_episodes):
            for person in sources.get(episode, {}).get("persons", []):
                name = person.get("name")
                key = (episode, _digest(person))
                if isinstance(name, str) and HAN_NAME.fullmatch(name) and key not in known:
                    candidates.append({"episode": episode, "person": deepcopy(person)})
                    known.add(key)
        row["candidateSourcePersons"] = candidates
        row["allowedFrameIds"] = sorted(frame["frameId"] for frame in frames
            if frame.get("episode") in episodes
            and (not frame.get("conflictGroupIds") or group["id"] in frame.get("conflictGroupIds", [])))
        row["occurrences"] = [{**deepcopy(item), "occurrenceId": "o" + str(index + 1)}
            for index, item in enumerate(group["occurrences"])]
        result.append(row)
    return result


def _scoped_plan(decision, group, frames, *, citation_recovery=False):
    """Validate evidence/authorization without touching any text."""
    base_fields = {"groupId", "resolution", "canonicalName", "evidence", "reason", "occurrences"}
    _need(isinstance(decision, dict) and set(decision) in (base_fields, base_fields | {'nameClaims'}), "裁决字段无效")
    _need(decision["groupId"] == group["id"], "裁决没有绑定当前冲突组")
    mode, canonical = decision["resolution"], decision["canonicalName"]
    if citation_recovery:
        _need(group.get('recoveryProtocol') == 'identity-unresolved-video-v1'
            and mode == 'contextual_people' and group.get('requiresTargetVideo') is True
            and type(group.get('targetEpisode')) is int and group['targetEpisode'] > 0,
            '姓名引用恢复仅接纳原视频逐位置候选')
        _need(bool(group.get('occurrences')) and all(row.get('episode') == group['targetEpisode']
            and row.get('field') in BODY_FIELDS for row in group['occurrences']),
            '姓名引用恢复只能覆盖原目标集的全部正文位置')
    _need(mode in {"same_person", "accepted_aliases", "distinct_people", "contextual_people", "unresolved"}, "未知裁决类型")
    candidate_names = {item.get('person', {}).get('name') for item in
        group.get('candidateSourcePersons', group.get('sourcePersons', []))}
    _need(isinstance(canonical, str) and (canonical in candidate_names if mode == "same_person"
        else canonical == ""), "规范姓名无效或不在本组候选")
    _need(isinstance(decision["reason"], str) and decision["reason"].strip(), "裁决缺少原片判断理由")
    by_frame = {frame.get("frameId"): frame for frame in frames}
    _need(len(by_frame) == len(frames) and all(by_frame), "原图编号无效或重复")
    allowed_frames = set(group["allowedFrameIds"])
    allowed_episodes = {item["episode"] for item in group["occurrences"] + group["sourcePersons"]
        + group.get('witnessSourcePersons', [])}
    candidates = defaultdict(set)
    for item in group.get("candidateSourcePersons", group["sourcePersons"]):
        name = item["person"].get("name")
        if isinstance(name, str) and HAN_NAME.fullmatch(name) and item["episode"] in allowed_episodes:
            candidates[name].add(item["episode"])
    def evidence(items, name=None):
        _need(isinstance(items, list) and (items or mode == "unresolved"), "裁决不能用空证据消除冲突")
        original = []
        for proof in items:
            _need(isinstance(proof, dict) and set(proof) == {"frameId", "quote"}, "原图证据结构无效")
            frame_id, quote = proof["frameId"], proof["quote"]
            _need(isinstance(frame_id, str) and frame_id in by_frame and frame_id in allowed_frames,
                "原图不属于本冲突组的允许范围")
            _need(isinstance(quote, str) and quote.strip(), "原图证据缺少逐字文字或可见观察")
            _need(by_frame[frame_id].get("episode") in allowed_episodes, "原图不属于本冲突组的来源或正文剧集")
            original.append(by_frame[frame_id])
        if name is not None:
            _need(name in candidates, "上下文规范姓名必须来自同来源剧集的原读人物候选")
            if citation_recovery:
                _need(any(frame_id in allowed_frames and frame.get('episode') in candidates[name]
                    for frame_id, frame in by_frame.items()), '姓名引用恢复缺少已附同来源候选原图')
            else:
                _need(any(name in proof["quote"] and by_frame[proof["frameId"]]["episode"] in candidates[name]
                    for proof in items), "改名必须有同来源候选姓名的实际原图逐字证据")
        return original
    original_frames = evidence(decision["evidence"], canonical if mode == "same_person" else None)
    claims = decision.get('nameClaims', [])
    if mode in {'accepted_aliases', 'distinct_people'}:
        _need(isinstance(claims, list), '姓名证据必须为数组')
        by_variant = {}
        for claim in claims:
            _need(isinstance(claim, dict) and set(claim) == {'variant', 'evidence'}, '姓名证据字段无效')
            variant = claim['variant']
            _need(variant in group['variants'] and variant not in by_variant, '姓名证据候选无效或重复')
            claim_frames = evidence(claim['evidence'])
            _need(any(variant in item.get('quote', '') for item in claim['evidence']), '姓名变体缺少原片逐字证据')
            by_variant[variant] = claim
        _need(set(by_variant) == set(group['variants']), '姓名证据必须覆盖每个实际变体')
        original_frames.extend(frame for claim in claims for frame in evidence(claim['evidence'], claim['variant']))
    else:
        _need(not claims, '该裁决类型不得提交姓名证据声明')
    targets = decision["occurrences"]
    _need(isinstance(targets, list), "出现位置必须为数组")
    occurrences = {item["occurrenceId"]: item for item in group["occurrences"]}
    _need(len(occurrences) == len(group["occurrences"]), "出现位置编号重复")
    plan = []
    if mode == "contextual_people":
        seen = set()
        for target in targets:
            _need(isinstance(target, dict) and set(target) == {"occurrenceId", "canonicalName", "evidence"}, "出现位置字段无效")
            occurrence_id, name = target["occurrenceId"], target["canonicalName"]
            _need(isinstance(occurrence_id, str) and occurrence_id in occurrences and occurrence_id not in seen,
                "出现位置不属于当前组或重复")
            _need(isinstance(name, str) and HAN_NAME.fullmatch(name), "出现位置规范姓名无效")
            seen.add(occurrence_id)
            occurrence = occurrences[occurrence_id]
            _need(occurrence["field"] in BODY_FIELDS, "上下文修订只允许正文，历史备注不改写")
            # Keeping an existing mention (including a telephone reference or
            # a negated name) does not assert that the visible person has that
            # name. Only an actual replacement needs a source name-card quote.
            # Every position still needs nonempty, in-scope original evidence.
            original_frames.extend(evidence(target["evidence"],
                name if name != occurrence["variant"] else None))
            if citation_recovery:
                _need(any(by_frame[item['frameId']]['episode'] == group['targetEpisode']
                    for item in target['evidence']), '姓名引用恢复每处必须保留原目标集场景证据')
            plan.append({**deepcopy(occurrence), "canonicalName": name, "groupId": group["id"]})
        required = {key for key, occurrence in occurrences.items() if occurrence["field"] in BODY_FIELDS}
        _need(required.issubset(seen), "上下文裁决必须覆盖本组全部正文姓名位置，不能遗漏不确定身份")
    else:
        _need(not targets, "非上下文裁决不得提交位置修订")
        if mode == "same_person":
            # Historical notes are never rewritten by a global name decision.
            plan = [{**deepcopy(occurrence), "canonicalName": canonical, "groupId": group["id"]}
                for occurrence in occurrences.values() if occurrence["field"] in BODY_FIELDS]
    unique_frames = {frame["frameId"]: deepcopy(frame) for frame in original_frames}
    if citation_recovery:
        return plan, {'id': group['id'], 'citationRecoveryCandidate': True,
            'programCertifiedFactualAccuracy': False}
    return plan, {"id": group["id"], **deepcopy(decision), "evidenceFrames": list(unique_frames.values()),
        "programCertifiedFactualAccuracy": False}


def _apply_scoped_plans(bodies, plans):
    revised, positions, patches = deepcopy(bodies), defaultdict(list), []
    for plan in plans:
        episode, field, start, end = (plan[key] for key in ("episode", "field", "start", "end"))
        if episode not in bodies:
            continue  # Replay of a single receipt projects only its own episode.
        text = _text(bodies[episode], field)
        _need(type(start) is int and type(end) is int and 0 <= start < end <= len(text)
            and text[start:end] == plan["variant"], "出现位置与原文姓名不一致")
        _need(not any(start < old["end"] and old["start"] < end for old in positions[(episode, field)]),
            "出现位置重复或重叠")
        positions[(episode, field)].append(plan)
    for (episode, field), replacements in positions.items():
        text = _text(bodies[episode], field)
        for plan in sorted(replacements, key=lambda item: item["start"], reverse=True):
            start, end, name = plan["start"], plan["end"], plan["canonicalName"]
            if name == plan["variant"]:
                continue
            text = text[:start] + name + text[end:]
            patches.append({"episode": episode, "field": field, "start": start, "end": end,
                "before": plan["variant"], "after": name, "groupId": plan["groupId"],
                "occurrenceId": plan["occurrenceId"]})
        _assign(revised[episode], field, text)
    return revised, sorted(patches, key=lambda item: (item["episode"], item["field"], item["start"]))


def validate_scoped_group(decision, group, bodies, frames):
    plan, resolved = _scoped_plan(decision, group, frames)
    _need(all(item["episode"] in bodies for item in group["occurrences"]), "冲突组原文剧集缺失")
    revised, patches = _apply_scoped_plans(bodies, plan)
    return {"bodies": revised, "resolvedGroups": [resolved], "patches": patches,
        "plans": plan, "changedEpisodes": sorted({row["episode"] for row in patches}),
        "unresolvedGroupIds": [group["id"]] if decision["resolution"] == "unresolved" else []}


def merge_scoped_resolutions(bodies, resolutions):
    plans = [plan for resolution in resolutions for plan in resolution["plans"]]
    revised, patches = _apply_scoped_plans(bodies, plans)
    return {"bodies": revised, "patches": patches,
        "resolvedGroups": [row for resolution in resolutions for row in resolution["resolvedGroups"]],
        "changedEpisodes": sorted({row["episode"] for row in patches}),
        "unresolvedGroupIds": [key for resolution in resolutions for key in resolution["unresolvedGroupIds"]]}


def replay_scoped_body(before_body, group_proofs):
    """Deterministic receipt replay; caller verifies each native session binding."""
    _need(isinstance(before_body, dict) and type(before_body.get("episode")) is int, "回执原文无效")
    bodies = {before_body["episode"]: deepcopy(before_body)}
    plans = []
    for proof in group_proofs:
        plan, resolved = _scoped_plan(proof["decision"], proof["group"], proof["frames"])
        _need(resolved["resolution"] != "unresolved", "未解身份不得复用为完成稿")
        plans.extend(plan)
    revised, _ = _apply_scoped_plans(bodies, plans)
    return revised[before_body["episode"]]


def validate_resolution(result, groups, bodies, frames):
    """Validate only supplied model decisions; apply exact name spans to copies."""
    _need(isinstance(result, dict) and set(result) == {"decisions", "patches"}, "裁决结构无效")
    _need(isinstance(result["decisions"], list) and isinstance(result["patches"], list), "裁决和修订必须为数组")
    indexed, by_variant, by_frame = {}, {}, {}
    for group in groups:
        key = frozenset(group["variants"])
        _need(len(key) == len(group["variants"]) >= 2 and key not in indexed, "冲突组重复或无效")
        indexed[key] = group
        for variant in key:
            _need(variant not in by_variant, "人物名不能跨两个冲突组")
            by_variant[variant] = group
    for frame in frames:
        frame_id = frame.get("frameId")
        _need(isinstance(frame_id, str) and frame_id and frame_id not in by_frame, "实际原图编号无效或重复")
        by_frame[frame_id] = frame
    decisions, resolved = {}, []
    for decision in result["decisions"]:
        _need(isinstance(decision, dict) and set(decision) == {"variants", "resolution", "canonicalName", "evidence", "reason"}, "裁决字段无效")
        variants = decision["variants"]
        _need(isinstance(variants, list) and all(isinstance(name, str) for name in variants), "裁决人物名列表无效")
        key = frozenset(variants)
        _need(len(key) == len(variants) and key in indexed and key not in decisions, "裁决遗漏绑定、重复或跨组")
        group = indexed[key]
        resolution, canonical = decision["resolution"], decision["canonicalName"]
        _need(resolution in {"same_person", "accepted_aliases", "distinct_people", "unresolved"}, "未知裁决类型")
        _need(isinstance(canonical, str) and (canonical in key if resolution == "same_person" else canonical == ""), "规范姓名必须是同组原候选，异人或未解不得改名")
        _need(isinstance(decision["reason"], str) and decision["reason"].strip(), "裁决缺少原片判断理由")
        evidence = decision["evidence"]
        _need(isinstance(evidence, list) and evidence, "裁决不能用空证据消除冲突")
        allowed_episodes = {row["episode"] for row in group["sourcePersons"] + group["occurrences"]}
        evidence_frames, seen_frames, unique_evidence, seen_evidence = [], set(), [], set()
        for proof in evidence:
            _need(isinstance(proof, dict) and set(proof) == {"frameId", "quote"}, "原图证据结构无效")
            frame_id, quote = proof["frameId"], proof["quote"]
            _need(isinstance(frame_id, str) and frame_id in by_frame,
                "裁决引用的原图未实际提供")
            _need(isinstance(quote, str) and quote.strip(), "原图证据缺少逐字原句或可见观察")
            _need(by_frame[frame_id].get("episode") in allowed_episodes, "原图不属于本冲突组的来源或正文剧集")
            # One actual frame can show both a name and identity/context.
            # Normalize only copied projections; keep the raw model result
            # unchanged so its original result hash remains meaningful.
            if (frame_id, quote) not in seen_evidence:
                seen_evidence.add((frame_id, quote))
                unique_evidence.append(deepcopy(proof))
            if frame_id not in seen_frames:
                seen_frames.add(frame_id)
                evidence_frames.append(deepcopy(by_frame[frame_id]))
        if resolution == "same_person":
            _need(any(canonical in row["quote"] for row in evidence), "同人改名必须提供含规范姓名的实际原图逐字文字")
        decisions[key] = decision
        resolved.append({"id": group["id"], **deepcopy(decision), "evidence": unique_evidence, "evidenceFrames": evidence_frames,
            "programCertifiedFactualAccuracy": False})
    _need(set(decisions) == set(indexed), "裁决必须恰好覆盖所有冲突组")
    spans, changed, patches = defaultdict(list), set(), []
    for patch in result["patches"]:
        _need(isinstance(patch, dict) and set(patch) == {"episode", "field", "before", "after"}, "修订字段无效")
        episode, field, before, after = (patch[name] for name in ("episode", "field", "before", "after"))
        _need(type(episode) is int and episode in bodies and isinstance(field, str), "修订剧集或字段不存在")
        _need(isinstance(before, str) and isinstance(after, str) and before and after and before != after, "修订文本无效")
        text = _text(bodies[episode], field)
        _need(_count_exact(text, before) == 1, "before必须在原字段中精确出现一次")
        context_start, matched = text.index(before), []
        for key, decision in decisions.items():
            if decision["resolution"] != "same_person":
                continue
            canonical = decision["canonicalName"]
            for row in indexed[key]["occurrences"]:
                variant = row["variant"]
                if row["episode"] != episode or row["field"] != field or variant == canonical:
                    continue
                start, end = row["start"], row["end"]
                relative = start - context_start
                if (relative < 0 or end > context_start + len(before)
                        or text[start:end] != variant):
                    continue
                if before[:relative] + canonical + before[relative + len(variant):] == after:
                    matched.append((start, end, variant, canonical, indexed[key]["id"]))
        _need(matched, "修订只能改本冲突组已裁决的人名，禁止改剧情或跨组")
        # A full name and its anchored short name can share the same edit.
        # Every match already produces exactly `after`; retain the widest
        # span, while the complete-body check below verifies every decision.
        span = max(matched, key=lambda row: row[1] - row[0])
        _need(all(span[1] <= old[0] or span[0] >= old[1] for old in spans[(episode, field)]), "同一人物名位置不能重复修订")
        spans[(episode, field)].append(span)
        changed.add(episode)
        patches.append(deepcopy(patch))
    revised = deepcopy(bodies)
    for (episode, field), replacements in spans.items():
        text = _text(revised[episode], field)
        for start, end, variant, canonical, _ in sorted(replacements, reverse=True):
            _need(text[start:end] == variant, "原人物名位置发生变化")
            text = text[:start] + canonical + text[end:]
        _assign(revised[episode], field, text)
    for key, decision in decisions.items():
        for occurrence in indexed[key]["occurrences"]:
            if occurrence["field"] not in BODY_FIELDS:
                continue
            field_key = (occurrence["episode"], occurrence["field"])
            replacements = spans[field_key]
            start, end = occurrence["start"], occurrence["end"]
            if decision["resolution"] != "same_person":
                _need(not any(start < old[1] and old[0] < end for old in replacements),
                    "合法称呼、异人或未解组不能被改名")
                expected = occurrence["variant"]
            else:
                expected = decision["canonicalName"]
            # Earlier insertions/deletions shift all subsequent mentions,
            # including already-correct full names that receive no patch.
            offset = sum(len(new) - len(old) for a, b, old, new, _ in replacements if b <= start)
            text = _text(revised[field_key[0]], field_key[1])
            _need(text[start + offset:start + offset + len(expected)] == expected,
                "同人裁决后正文仍存在未修正的人名位置")
    return {"bodies": revised, "resolvedGroups": sorted(resolved, key=lambda row: row["id"]),
        "patches": patches, "changedEpisodes": sorted(changed),
        "unresolvedGroupIds": sorted(indexed[key]["id"] for key, decision in decisions.items()
            if decision["resolution"] == "unresolved")}
