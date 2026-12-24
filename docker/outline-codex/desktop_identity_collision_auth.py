"""Read-only authentication of the legacy ordinal-frame collision.

This verifier reproduces paid requests; it does not create model calls,
extract frames, mutate checkpoints, or allocate a recovery allowance.
"""
from copy import deepcopy
import hashlib
import json
import math
import re

import desktop_identity_conflicts as identity
import validation as v
from native_video_evidence import provider_matches_bound_session
from compact_native_patch_schema import generation_config, source_patch_wire_prompt
from gemini_writer_contract import bind_prompt
from native_gemini_video_transport import native_schema, TEXT_PROFILE, PROVIDER
from run_store import RunnerError

PROTOCOL = 'identity-frame-collision-proof-v1'
LEGACY_SELECTOR_SOURCE_SHA256 = '65ef2d2930ba87bb84defaf0de9a9f0449dc873f899d5535921f616697b72efd'
OPENING = '\n<identity_material>\n'
CLOSING = '\n</identity_material>'


class _LegacySelection:
    # Frozen navigation only. New selector behavior must not reinterpret old
    # prompts; every replay is still checked against all three native hashes.
    def __init__(self, flow, known):
        self.sources = flow.sources
        self.bodies = flow.bodies
        self.videos = flow.videos
        self.known = known

    def active(self):
        pass

    def preloaded_frame(self, episode, seconds):
        known = self.known.get((episode, seconds))
        if known is not None:
            return deepcopy(known)
        # This location was never attached. Never read/extract invented pixels.
        # If it reaches a wire attachment, exact receipt comparison rejects it.
        return {'episode': episode, 'timeSeconds': seconds,
            'path': '<unattached-legacy-location>', 'sha256': '<unattached>',
            'videoSha256': self.videos[episode]['sha256']}

    @staticmethod
    def name_evidence_times(text):
        """Extract only explicitly written clock/second locations, never infer names."""
        if not isinstance(text, str):
            return []
        seconds = []
        minute_pattern = re.compile(r'(?<![\d.])(\d+)\s*分\s*(\d+(?:\.\d+)?)\s*秒')
        for match in minute_pattern.finditer(text):
            if float(match[2]) < 60:
                seconds.append(int(match[1]) * 60 + float(match[2]))
        text = minute_pattern.sub(' ', text)
        clock_pattern = re.compile(r'(?<![\d:])((?:\d{1,2}:)?\d{1,2}:\d{2}(?:\.\d+)?)(?![\d:])')
        for match in clock_pattern.finditer(text):
            parts = [float(item) for item in match[1].split(':')]
            if all(part < 60 for part in parts[1:]):
                seconds.append(sum(part * 60 ** index for index, part in enumerate(reversed(parts))))
        text = clock_pattern.sub(' ', text)
        seconds.extend(float(match[1]) for match in re.finditer(r'(?<![\d.])(\d+(?:\.\d+)?)\s*(?:秒|s\b)', text))
        return sorted(set(value for value in seconds if math.isfinite(value) and value >= 0))


    @staticmethod
    def generic_person_reference(name):
        """Classify a navigation label, never a person's actual identity."""
        name = re.sub(r'\s+', '', name or '')
        name = re.sub(r'^(?:可能是|可能的|可能|疑似)', '', name)
        name = re.sub(r'^(?:(?:其中)?(?:[一二三四五六七八九十两\d]+|某)(?:位|个|名|人)'
            r'|[这那该某](?:位|个|名)?)+', '', name)
        roles = {'小姨', '小姨夫', '姨夫', '姨妈', '阿姨', '大姨', '大姨夫', '舅舅',
            '舅妈', '舅父', '舅母', '叔叔', '叔父', '婶婶', '婶娘', '大伯', '伯伯',
            '伯父', '伯母', '姑姑', '姑妈', '姑父', '妈妈', '爸爸', '母亲', '父亲',
            '奶奶', '爷爷', '外婆', '外公', '姥姥', '姥爷', '儿子', '女儿', '孙子',
            '孙女', '哥哥', '姐姐', '弟弟', '妹妹', '表哥', '表姐', '表弟', '表妹',
            '堂哥', '堂姐', '堂弟', '堂妹', '丈夫', '妻子', '老公', '老婆', '男友',
            '女友', '未婚夫', '未婚妻', '岳父', '岳母', '公公', '婆婆', '嫂子',
            '姐夫', '妹夫', '弟媳', '侄子', '侄女', '外甥', '外甥女',
            '老板', '司机', '秘书', '同事', '老师', '医生', '护士', '警察',
            '侍卫', '丫鬟', '宫女', '太监', '王爷', '贵妃', '皇帝', '皇后', '太后',
            '老人', '老者', '青年', '少年', '少女', '孩子', '小孩', '婴儿', '未知',
            '未确认', '不明人物', '众人', '多人', '旁白', '广播'}
        numbered_relation = re.fullmatch(r'[大二三四五六七八九十小](?:姨|姨夫|舅|舅舅|舅妈|姑|姑父|叔|叔叔|伯|伯父|婶|婶婶)', name)
        return (not name or name in roles or bool(numbered_relation)
            or bool(re.fullmatch(r'姓[\u3400-\u9fff]{1,2}的', name))
            or bool(re.search(r'(?:男子|女子|男人|女人|男青年|女青年|男孩|女孩|男童|女童|孩童|父|母)$', name)))


    @classmethod
    def name_evidence_samples(cls, text, duration):
        """Prefer a stated interval's midpoint; never invent an unlocated time."""
        if not isinstance(text, str):
            return []
        token = (r'(?:(?:\d{1,2}:)?\d{1,2}:\d{2}(?:\.\d+)?'
            r'|\d+\s*分\s*\d+(?:\.\d+)?\s*秒'
            r'|\d+(?:\.\d+)?\s*(?:秒|s\b))')
        pattern = re.compile(r'(?P<left>' + token + r')\s*(?:至|到|[-–—~～])\s*(?P<right>' + token + r')')
        rows, remaining = [], list(text)
        for match in pattern.finditer(text):
            left, right = cls.name_evidence_times(match['left']), cls.name_evidence_times(match['right'])
            # Do not salvage an invalid interval by clipping one endpoint.
            remaining[match.start():match.end()] = ' ' * (match.end() - match.start())
            if len(left) != 1 or len(right) != 1 or not 0 <= left[0] <= right[0] <= duration:
                continue
            midpoint = (left[0] + right[0]) / 2
            if midpoint < duration:
                rows.append({'timeSeconds': midpoint, 'locationKind': 'evidence-interval-midpoint',
                    'originalTimeRange': [left[0], right[0]]})
        rows.extend({'timeSeconds': value, 'locationKind': 'evidence-time',
            'originalTimeRange': None} for value in cls.name_evidence_times(''.join(remaining))
            if value < duration)
        seen, selected = set(), []
        for row in rows:
            if row['timeSeconds'] not in seen:
                seen.add(row['timeSeconds'])
                selected.append(row)
        return selected


    @staticmethod
    def appearance_navigation_tags(description):
        """Use non-clothing appearance only to choose original comparison pixels.

        These tags are not sent as identity evidence or an approval verdict.
        The first gender description avoids borrowing a later relationship's
        gender from a sentence such as '女子，自称为男子的小姨'.
        """
        text = description or ''
        tags = set()
        gender = re.search(r'男子|男人|男青年|男孩|男童|男性|女子|女人|女青年|女孩|女童|女性', text)
        if gender:
            tags.add('male' if gender[0].startswith('男') else 'female')
        for tag, pattern in (('young', r'年轻|男青年|女青年|少年|少女'),
                ('middle-aged', r'中年'), ('elderly', r'老年|老人|老者'),
                ('long-hair', r'长(?:卷|直|黑|白)?发'), ('short-hair', r'短(?:卷|直|黑|白)?发'),
                ('curly-hair', r'卷发'), ('beard', r'胡须|胡子|络腮胡'), ('glasses', r'眼镜')):
            if re.search(pattern, text) and not re.search(r'(?:无|没有|不戴|未戴)\s*(?:' + pattern + ')', text):
                tags.add(tag)
        return tags


    def identity_evidence_frames(self, groups, *, offsets=(0., .5), existing=(), prefix='identity-frame-'):
        """Round-robin source-located pixels; no group can consume the first page.

        Exact nameEvidence locations precede adjacent frames. A shared frame
        can cover several groups without being charged or attached twice.
        The bounded selection report never implies an uncovered name is known.
        """
        queues, source_episodes = [], set()
        existing_locations = {(row['episode'], row['timeSeconds']) for row in existing}
        for group in groups:
            located = []
            located_people = []
            for row in group['sourcePersons']:
                evidence = row['person'].get('nameEvidence', '')
                references = set(int(ep) for ep in re.findall(r'第\s*(\d+)\s*集', evidence))
                if len(references) > 1:
                    continue
                episode = next(iter(references)) if references else row['episode']
                if episode not in self.videos:
                    continue
                source_episodes.add(episode)
                duration = self.videos[episode]['durationSeconds']
                person_locations = [(episode, seconds) for seconds in self.name_evidence_times(evidence)
                    if 0 <= seconds < duration]
                located.extend(person_locations)
                located_people.append(person_locations)
            if group.get('candidateBalancedFrames'):
                # A mistaken spelling can identify a parent in one scene and
                # a child in another. Give each source candidate its first
                # located original frame before spending the budget on the
                # first person's several timestamps.
                located = [rows[index] for index in range(max((len(rows) for rows in located_people), default=0))
                    for rows in located_people if index < len(rows)]
            candidates = []
            for offset in offsets:
                for episode, seconds in dict.fromkeys(located):
                    sample = seconds + offset
                    key = (episode, sample)
                    if (0 <= sample < self.videos[episode]['durationSeconds']
                            and key not in existing_locations and key not in candidates):
                        candidates.append(key)
            queues.append((group['id'], candidates[:4]))
        eligible = [group_id for group_id, candidates in queues if candidates]
        limit = min(24, max(12, 2 * len(eligible)))
        selected, by_location = [], {}
        for index in range(4):
            for group_id, candidates in queues:
                if index >= len(candidates):
                    continue
                episode, seconds = key = candidates[index]
                if key in by_location:
                    by_location[key]['conflictGroupIds'].append(group_id)
                elif len(selected) < limit:
                    self.active()
                    row = {'frameId': prefix + str(len(selected) + 1),
                        **self.preloaded_frame(episode, seconds), 'conflictGroupIds': [group_id]}
                    selected.append(row)
                    by_location[key] = row
        covered = {group_id for row in selected for group_id in row['conflictGroupIds']}
        report = {'frameLimit': limit, 'selectedFrameCount': len(selected), 'sourceEpisodes': sorted(source_episodes),
            'coveredGroupIds': sorted(covered),
            'groupsWithoutNewLocatedFrames': [group_id for group_id, candidates in queues if not candidates],
            'groupsNotCoveredWithinBudget': [group_id for group_id in eligible if group_id not in covered]}
        return selected, report


    @staticmethod
    def scoped_identity_frame_groups(groups):
        """Prioritize distinct observed names, including source-linked relatives.

        Candidate observations remain untrusted; this only locates original
        pixels for the model, never elects an identity from a description.
        """
        result = []
        for group in groups:
            reference_text = json.dumps(group['sourcePersons'], ensure_ascii=False)
            candidates = group.get('candidateSourcePersons', group['sourcePersons'])
            related = [row for row in candidates if row['person'].get('name') in reference_text]
            witnesses = group.get('witnessSourcePersons', [])
            direct = [row for row in group['sourcePersons']
                if row['person'].get('name') in group['variants']]
            remaining = [row for row in candidates if row not in related]
            ordered, seen = [], set()
            # In the bounded witness stage, its fresh source locations must be
            # presented before the conflict episode's original four frames.
            # Other people from the same episode are not witnesses. Preserve
            # the actual variants' locations before relatives and bystanders.
            for row in witnesses + direct + group['sourcePersons'] + related + remaining:
                name = row['person'].get('name')
                if name not in seen:
                    ordered.append(row)
                    seen.add(name)
            # Keep additional locations after each distinct candidate has had
            # its first opportunity at the bounded frame budget.
            ordered.extend(row for row in related if row not in ordered)
            result.append({**group, 'sourcePersons': ordered, 'candidateBalancedFrames': True})
        return result


    def identity_witness_candidates(self, groups):
        """Select untrusted whole-season name-card witnesses for failed groups.

        This is navigation only: the selected names never become a decision.
        Every candidate must come from an already-read source observation with
        a real, in-range name-evidence location; generic titles are excluded.
        """
        result = []
        for group in groups:
            conflict_episodes = {row['episode'] for row in group['sourcePersons']}
            variants = set(group['variants'])
            rows = []
            for episode, source in sorted(self.sources.items()):
                if episode in conflict_episodes:
                    continue
                duration = self.videos.get(episode, {}).get('durationSeconds')
                if duration is None:
                    continue
                for index, person in enumerate(source.get('persons', [])):
                    name, evidence = person.get('name'), person.get('nameEvidence', '')
                    if (not isinstance(name, str) or not name.strip()
                            or self.generic_person_reference(name)
                            # A source observation can contain a role-like
                            # label such as “顾家管事”. It is navigation data,
                            # never a season name witness, unless the same
                            # source explicitly marks that exact label as a
                            # person's name.
                            or (re.fullmatch(r'[\u3400-\u9fff]{2,12}', name)
                                and re.search(r'(?:管事|管家|保安|门卫|助理|仆人|佣人|侍从|随从|侍女|侍卫|丫鬟|嬷嬷|秘书|司机|医生|护士)$', name)
                                and not re.search(r'(?:字卡|姓名|名字|名叫|叫做|姓名标注)', evidence))
                            or not self.name_evidence_samples(evidence, duration)):
                        continue
                    references = set(int(value) for value in re.findall(r'第\s*(\d+)\s*集', evidence))
                    if references and references != {episode}:
                        continue
                    shared = len(set(name) & set().union(*(set(value) for value in variants)))
                    surname = int(any(name.startswith(value[:1]) for value in variants if value))
                    tags = self.appearance_navigation_tags(person.get('description', ''))
                    source_tags = set().union(*(self.appearance_navigation_tags(row['person'].get('description', ''))
                        for row in group['sourcePersons']))
                    tag_score = len(tags & source_tags)
                    sample = self.name_evidence_samples(evidence, duration)[0]
                    rows.append((-(surname * 4 + shared * 2 + tag_score), episode, index, sample,
                        person, v.digest(source)))
            selected, seen = [], set()
            for _, episode, index, sample, person, source_sha in sorted(rows):
                key = (episode, index)
                if key in seen:
                    continue
                seen.add(key)
                selected.append({'episode': episode, 'person': deepcopy(person),
                    'witness': True, 'sourcePersonIndex': index,
                    'sourceObservationSha256': source_sha,
                    'videoSha256': self.videos[episode].get('sha256'),
                    'selectionReason': '全季已读原片姓名证据的未审见证候选',
                    'witnessTimeSeconds': sample['timeSeconds']})
                if len(selected) >= 4:
                    break
            result.append({**deepcopy(group), 'witnessSourcePersons': selected,
                'witnessEpisodes': sorted({row['episode'] for row in selected})})
        return result


    @staticmethod
    def identity_attached_frames(groups, frames, limit=24):
        """Bound one identity request's PNG attachments without starving a group."""
        by_group = {group['id']: [frame for frame in frames
            if frame.get('frameId') in set(group.get('allowedFrameIds', []))] for group in groups}
        selected, seen = [], set()
        # Give every pending group its first actual frame before adding detail.
        for index in range(max((len(rows) for rows in by_group.values()), default=0)):
            for group in groups:
                rows = by_group[group['id']]
                if index >= len(rows):
                    continue
                frame = rows[index]
                if frame['frameId'] not in seen and len(selected) < limit:
                    selected.append(frame)
                    seen.add(frame['frameId'])
        return selected



def _need(condition, message):
    if not condition:
        raise ValueError(message)


def _sha(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def _native_session(flow, run, name):
    row = run['sessions'][name]
    receipt = row['nativeTextReceipt']
    diagnostics = row.get('responseDiagnostics', {})
    _need(row.get('profile') == TEXT_PROFILE and row.get('transport') == 'gemini-native-text'
        and row.get('status') == 'completed' and row.get('quiescent') is True
        and row.get('executionId') == run['executionId'] and row.get('httpRequests') == 1
        and row.get('httpRequestBodySent') is True and row.get('inputVideos') == 0
        and receipt.get('videoIncluded') is False and receipt.get('status') == 'completed'
        and provider_matches_bound_session(flow, run.get('runId'), name, receipt, run=run) and receipt.get('candidateCount') == 1
        and receipt.get('finishReason') == 'STOP' and receipt.get('effort') == 'provider_default'
        and receipt.get('model') == flow.request.get('model')
        and receipt.get('callId') == row.get('attemptId')
        and diagnostics.get('httpStatus') == 200 and diagnostics.get('nativeSTOPObserved') is True
        and diagnostics.get('completedResponseParsed') is True
        and diagnostics.get('nativeResponseErrorPresent') is False
        and diagnostics.get('nativeFinishReason') == 'STOP'
        and diagnostics.get('nativeBlockReason') in (None, 'BLOCK_REASON_UNSPECIFIED'),
        '历史姓名会话没有完整的原生完成回执')
    _need(all(re.fullmatch(r'[a-f0-9]{64}', str(receipt.get(key, '')))
        for key in ('requestSHA256', 'responseSHA256', 'promptSHA256', 'schemaSHA256', 'resultSHA256')),
        '历史姓名回执摘要不完整')
    _need(re.fullmatch(r'[a-f0-9]{32}', str(row.get('attemptId', ''))) is not None
        and row.get('requestHash') == v.digest({'profile': TEXT_PROFILE,
            'executionId': row['executionId'], 'requestSHA256': receipt['requestSHA256']})
        and receipt['resultSHA256'] == v.digest(row.get('result')),
        '历史姓名会话请求或结果摘要不一致')
    images = receipt['originalImageAttachments']
    _need(isinstance(images, list) and images and row.get('inputImages') == receipt.get('inputImages') == len(images)
        and len({image['path'] for image in images}) == len(images)
        and all(image.get('mimeType') == 'image/png' and type(image.get('sizeBytes')) is int
            and image['sizeBytes'] > 0 and isinstance(image.get('path'), str)
            and re.fullmatch(r'[a-f0-9]{64}', str(image.get('sha256', ''))) for image in images),
        '历史姓名附件清单无效')
    summary = {'status': 'completed', 'transport': row['transport'], 'profile': 'desktop-gemini-writer-v1',
        'model': receipt['model'], 'effort': receipt['effort'], 'executionId': row['executionId'],
        'resultSha256': receipt['resultSHA256'], 'callResultSha256': receipt['resultSHA256'],
        'startedAt': row['startedAt'], 'completedAt': row['completedAt'],
        **{key: receipt[key] for key in ('requestSHA256', 'responseSHA256', 'callId', 'finishReason', 'candidateCount')},
        'quiescent': True, 'httpRequests': 1, 'requestHash': row['requestHash'],
        'nativeReceiptSHA256': v.digest(receipt), 'toolCount': 0}
    return row, receipt, summary


def _material(prompt):
    _need(isinstance(prompt, str) and prompt.count(OPENING) == prompt.count(CLOSING) == 1,
        '历史姓名请求材料边界无效')
    prefix, tail = prompt.split(OPENING)
    material, suffix = tail.split(CLOSING)
    _need(suffix.startswith('\n<gemini_writer_request>\n'), '历史姓名请求缺少原生附件合同')
    return prefix, json.loads(material)


def _groups_from_material(material, flow):
    groups = []
    for row in material['suspectedConflicts']:
        group = {'id': row['id'], 'variants': deepcopy(row['variants']),
            'occurrences': [{key: value for key, value in item.items() if key != 'occurrenceId'}
                for item in row['occurrences']], 'sourcePersons': deepcopy(row['sourcePersons'])}
        _need(group['id'] == 'name-conflict-' + v.digest({key: group[key]
            for key in ('variants', 'occurrences', 'sourcePersons')})[:24], '历史冲突组内容与编号不一致')
        for occurrence in group['occurrences']:
            ep, field = occurrence['episode'], occurrence['field']
            body = flow.bodies[ep]
            value = body['notes'][int(field.split('.')[1])] if field.startswith('notes.') else body[field]
            _need(value[occurrence['start']:occurrence['end']] == occurrence['variant']
                and occurrence['before'] in value, '历史姓名出现位置与不可变正文不一致')
        for person in group['sourcePersons']:
            _need(person['person'] in flow.sources[person['episode']]['persons'], '历史姓名候选不属于原来源')
        groups.append(group)
    return groups


def _fields(flow, groups):
    fields = {}
    for group in groups:
        for occurrence in group['occurrences']:
            ep, field = occurrence['episode'], occurrence['field']
            body = flow.bodies[ep]
            fields[(ep, field)] = {'episode': ep, 'field': field,
                'text': body['notes'][int(field.split('.')[1])] if field.startswith('notes.') else body[field]}
    return fields


def _wire(prefix, material, schema, images):
    prompt = prefix + OPENING + json.dumps(material, ensure_ascii=False, separators=(',', ':')) + CLOSING
    prompt = source_patch_wire_prompt(prompt, schema, None)
    config, projection = generation_config(schema, native_schema(schema), prompt=prompt, video=None)
    _need(projection is None, '历史姓名请求不得使用来源投影')
    return bind_prompt(prompt, config['responseSchema'], None, images)


def _authenticate(flow, saved, origin):
    proofs = saved.get('proofs', []) if isinstance(saved, dict) else []
    # Current stable IDs never enter legacy compatibility or gain an allowance.
    if not proofs or not any(re.fullmatch(r'identity-(?:retry-)?frame-\d+', str(frame.get('frameId', '')))
            for proof in proofs for frame in proof.get('frames', [])):
        return None
    _need(saved.get('protocol') == 'identity_scoped_v2' and saved.get('requestsUsed') == 2
        and saved.get('limit') == 2 and saved.get('witnessDone') is True
        and saved.get('witnessStage') == 'season-source-v1' and not saved.get('terminalFailure'),
        '旧姓名预算不是已耗尽且完成见证的普通失败')
    _need(saved.get('contentKey') == flow.content_key and saved.get('bodySetSha256') == v.digest(flow.bodies)
        and saved.get('sourcesSha256') == v.digest(flow.sources), '旧姓名预算的来源或正文绑定不一致')
    names = saved['sessions']
    _need(isinstance(names, list) and len(names) == len(set(names)) == 3
        and all(re.fullmatch(r'gemini-identity-[a-f0-9]{12}', name) for name in names)
        and saved.get('lastSession') == names[-1], '旧姓名预算缺少完整三轮历史')
    origin = origin or flow.ctx.run_id
    run = flow._content_block_ancestor(origin)
    _need(isinstance(run, dict) and run.get('runId') == origin and run.get('quiescent') is True
        and run.get('status') == 'failed', '旧姓名预算不属于静止失败的绑定前驱')
    _need({name for name in run.get('sessions', {}) if re.fullmatch(r'gemini-identity-[a-f0-9]{12}', name)}
        == set(names), '历史姓名调用不止账本记录的三轮')
    calls = {name: _native_session(flow, run, name) for name in names}
    _need(names == sorted(names, key=lambda name: calls[name][0]['startedAt'])
        and all(calls[names[index]][0]['completedAt'] <= calls[names[index + 1]][0]['startedAt']
            for index in range(2)), '历史姓名请求顺序或终止边界不一致')
    _need(v.digest(saved['lastResult']) == v.digest(calls[names[-1]][0]['result']), '第三轮原响应不一致')
    _need(len(proofs) == 2 and [proof.get('session') for proof in proofs] == names[:2]
        and len({proof.get('group', {}).get('id') for proof in proofs}) == 2,
        '旧三轮兼容需要前两轮各一份独立已接受凭证')
    materials, prefixes, known = {}, [], {}
    for proof in proofs:
        name = proof['session']; row, receipt, summary = calls[name]
        _need(proof.get('runId') == origin and proof.get('sessionSummary') == summary
            and proof.get('callResultSha256') == receipt['resultSHA256']
            and _sha(proof['requestPrompt']) == receipt['promptSHA256'], '已接受姓名凭证与原请求不一致')
        prefix, material = _material(proof['requestPrompt'])
        prefixes.append(prefix); materials[name] = material
        group_id = proof['group']['id']
        _need([group for group in material['suspectedConflicts'] if group['id'] == group_id] == [proof['group']]
            and material['originalFrames'] == proof['frames']
            and [decision for decision in row['result']['decisions'] if decision.get('groupId') == group_id]
                == [proof['decision']], '已接受姓名组或决定未绑定原请求')
        resolved = identity.validate_scoped_group(proof['decision'], proof['group'], flow.bodies, proof['frames'])
        _need(not resolved['unresolvedGroupIds'], '未解决姓名组不能作为冻结凭证')
        for frame in material['originalFrames']:
            key = (frame['episode'], frame['timeSeconds'])
            value = {key: value for key, value in frame.items() if key not in ('frameId', 'conflictGroupIds')}
            _need(frame.get('videoSha256') == flow.videos[frame['episode']]['sha256']
                and 0 <= frame['timeSeconds'] < flow.videos[frame['episode']]['durationSeconds']
                and (key not in known or known[key] == value), '历史原帧位置或视频绑定不一致')
            known[key] = value
    _need(prefixes[0] == prefixes[1], '历史姓名两轮指令前缀发生变化')
    old_groups = _groups_from_material(materials[names[0]], flow)
    _need(v.digest(old_groups) == saved.get('groupsSha256') == saved.get('baseGroupsSha256'),
        '历史完整冲突组不能从原请求精确恢复')
    legacy = _LegacySelection(flow, known)
    frames, coverage = legacy.identity_evidence_frames(legacy.scoped_identity_frame_groups(
        identity.scoped_groups(old_groups, flow.sources, [])))
    pending = deepcopy(old_groups)
    witness = legacy.identity_witness_candidates(pending)
    proof_ids = {proof['session']: proof['group']['id'] for proof in proofs}
    prior, history, dropped, third_wire, third_frames, third_groups = [], [], [], None, None, None
    all_sent, sent_locations = [], set()
    for index, name in enumerate(names):
        if index == 2:
            pending_ids = {group['id'] for group in pending}
            pending = [group for group in witness if group['id'] in pending_ids]
        extra = []
        previous_frames = deepcopy(frames)
        if index:
            extra, coverage = legacy.identity_evidence_frames(legacy.scoped_identity_frame_groups(
                identity.scoped_groups(pending, flow.sources, frames)),
                offsets=(0., -.5, 1., -1., 1.5), existing=frames, prefix='identity-retry-frame-')
            frames.extend(extra)
        attached = legacy.identity_attached_frames(identity.scoped_groups(pending, flow.sources, frames), frames)
        groups = identity.scoped_groups(pending, flow.sources, attached)
        fields = _fields(flow, pending)
        # Capture JSON sorts dictionary keys. Restore the original constructor
        # order, since the real prompt hash includes serialized insertion order.
        errors = [{key: error[key] for key in ('type', 'session', 'groupId', 'error')}
            for error in saved['errors'] if error.get('session') in prior]
        material = {'suspectedConflicts': groups, 'originalFrames': attached, 'frameCoverage': coverage,
            'originalTextFields': [fields[key] for key in sorted(fields)],
            'originalBodySha256': {str(ep): v.digest(flow.bodies[ep]) for ep, _ in fields},
            'retryFeedback': errors, 'witnessStage': 'season-source-v1' if index == 2 else None}
        row, receipt, summary = calls[name]
        schema = identity.scoped_decision_schema(groups)
        wire = _wire(prefixes[0], material, schema, receipt['originalImageAttachments'])
        _need([(frame['path'], frame['sha256']) for frame in attached]
            == [(image['path'], image['sha256']) for image in receipt['originalImageAttachments']],
            '历史姓名原图附件顺序无法精确恢复')
        _need(v.digest(schema) == receipt['schemaSHA256'] and _sha(wire) == receipt['promptSHA256'],
            '历史姓名实际prompt或schema无法精确重建')
        for frame in attached:
            location = (frame['episode'], frame['timeSeconds'], frame['videoSha256'], frame['path'], frame['sha256'])
            if location not in sent_locations:
                sent_locations.add(location)
                all_sent.append(deepcopy(frame))
        if index < 2:
            _need(material == materials[name] and wire == proofs[index]['requestPrompt'],
                '历史已接受请求的完整材料不能精确重建')
        v.conform(row['result'], schema)
        _need(set(row['result']) == {'decisions'}
            and len(row['result']['decisions']) == len(groups)
            and {decision['groupId'] for decision in row['result']['decisions']} == {group['id'] for group in groups},
            '历史姓名响应未覆盖本轮完整冲突组')
        history.append({'session': name, 'runId': origin, 'sessionSha256': v.digest(row),
            'nativeReceiptSHA256': v.digest(receipt), 'requestSHA256': receipt['requestSHA256'],
            'responseSHA256': receipt['responseSHA256'], 'promptSHA256': receipt['promptSHA256'],
            'schemaSHA256': receipt['schemaSHA256'], 'resultSHA256': receipt['resultSHA256'],
            'originalImageAttachmentsSHA256': v.digest(receipt['originalImageAttachments']),
            'originalImageAttachments': deepcopy(receipt['originalImageAttachments']),
            'attachedImageCount': len(attached), 'sessionSummary': summary})
        if index == 2:
            _need(all(decision.get('resolution') == 'unresolved' for decision in row['result']['decisions']),
                '第三轮并非全部仍待证据的见证失败')
            by_id = {frame['frameId']: frame for frame in previous_frames}
            attached_locations = {(frame['episode'], frame['timeSeconds']) for frame in attached}
            for frame in extra:
                shadow = by_id.get(frame['frameId'])
                if shadow and (frame['episode'], frame['timeSeconds']) not in attached_locations:
                    dropped.append({'frameId': frame['frameId'], 'episode': frame['episode'],
                        'timeSeconds': frame['timeSeconds'], 'videoSha256': frame['videoSha256'],
                        'conflictGroupIds': deepcopy(frame['conflictGroupIds']),
                        'shadowedBy': deepcopy(shadow), 'pixelsWereAttached': False})
            if not dropped:
                return None
            _need(extra and len(dropped) == len(extra), '旧见证丢图不能完整归因于重复frameId')
            third_wire, third_frames, third_groups = wire, attached, groups
        pending = [group for group in pending if group['id'] != proof_ids.get(name)]
        prior.append(name)
    result = {'protocol': PROTOCOL, 'savedSha256': v.digest(saved), 'originRunId': origin,
        'originExecutionId': run['executionId'], 'priorSessions': history,
        'binding': {key: saved[key] for key in ('contentKey', 'bodySetSha256', 'sourcesSha256',
            'groupsSha256', 'baseGroupsSha256', 'witnessStage')},
        'oldGroups': old_groups, 'thirdRequestPrompt': third_wire, 'thirdFrames': third_frames,
        'thirdGroups': third_groups, 'droppedFrames': dropped, 'allSentFrames': all_sent,
        'acceptedGroupIds': [proof['group']['id'] for proof in proofs],
        'legacySelectorSourceSHA256': LEGACY_SELECTOR_SOURCE_SHA256,
        'modelCallsInitiated': 0, 'checkpointWrites': 0, 'frameExtractions': 0}
    return {**result, 'certificateSha256': v.digest(result)}


def authenticate_collision(flow, saved, origin):
    """Return an exact legacy certificate, None for stable IDs, or fail closed."""
    try:
        return _authenticate(flow, saved, origin)
    except (KeyError, ValueError, TypeError, IndexError, AttributeError) as error:
        raise RunnerError('DESKTOP_IDENTITY_COLLISION_INVALID', str(error)[:900], 422) from error
