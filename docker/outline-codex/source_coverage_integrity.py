"""Bounded source-video recovery for large unrepresented media windows.

Time coverage is a recovery hint, never proof that a story is accurate. No
expected plot, human corrected facts, reference workbook or body enters this
module. Existing typed source facts remain unchanged; a same-schema native
video reread owns all newly observed facts and any no-new-plot determination.
"""
from copy import deepcopy
import json
import math
import re
import unicodedata

import validation as v

PROFILE = 'same-video-bounded-source-coverage-v1'
NOTE_PREFIX = 'SOURCE_COVERAGE_V1:'
MAX_REREADS = 1
SCENE_BINDING_PROFILE = 'same-video-bounded-scene-binding-v1'
MIN_GAP_SECONDS = 18.0
MIN_GAP_FRACTION = 0.25
_SHA = re.compile(r'[a-f0-9]{64}')
DELIVERY_KEYS = frozenset({'profile', 'requestSha256', 'videoSha256', 'episode',
    'sourceRawSha256', 'rereadRawSha256', 'assessments', 'remainingLargeWindows',
    'rereadCount', 'coverageProtocolPassed', 'factualAccuracyVerified', 'classification',
    'originalRawNotRewritten', 'manualFactsInjected', 'request', 'rereadSourceCall',
    'rereadReused', 'binding', 'video', 'initialRaw', 'initialSourceCall',
    'initialSourceReuse', 'initialSourceSession', 'initialSourceCallSha256',
    'initialSourceReuseSha256', 'rereadRaw', 'rereadSourceReuse', 'rereadSourceSession',
    'rereadSourceCallSha256', 'rereadSourceReuseSha256', 'maxRereads'})


def program_validation_fields(packet, binding, validate_call):
    """Export both actual source reads only for a completed bounded reread.

    Healthy episodes preserve their existing public validation contract. The
    raw packets, call receipts and reuse records are immutable observations;
    this helper binds them without assigning a session to a provider receipt.
    """
    receipt = packet.get('sourceCoverageReceipt')
    if receipt is None:
        return {}
    _need(isinstance(receipt, dict) and type(receipt.get('rereadCount')) is int
          and receipt['rereadCount'] in (0, 1), '导出回执补读次数不合法')
    if receipt['rereadCount'] == 0:
        _need(not needs_reread(receipt['request']), '存在原读恢复候选却没有已完成补读')
        return {}
    expected_keys = DELIVERY_KEYS | ({'sceneBindingRecoveryReceipt'} if 'sceneBindingRecovery' in receipt['request'] else set())
    _need(set(receipt) == expected_keys, '补读完整交付回执字段不封闭')
    video, episode = packet['video'], packet['episode']
    _need(receipt['binding'] == binding and receipt['video'] == video
          and receipt['episode'] == episode == video['episode'], '交付回执本次输入或视频绑定不同')
    _need(receipt['maxRereads'] == MAX_REREADS and receipt['rereadReused']
          is (receipt['rereadSourceReuse'] is not None), '交付回执补读预算或复用标记不同')
    _need(receipt['initialSourceSession'] == 'onepass-read-video-' + str(episode)
          and receipt['rereadSourceSession'] == 'onepass-read-video-' + str(episode) + '-coverage-reread-1',
          '交付回执原读或补读stage不同')
    initial, reread = receipt['initialSourceCall'], receipt['rereadSourceCall']
    for call in (initial, reread):
        validate_call(call, video)
    _need(initial['callId'] != reread['callId'] and initial['requestSHA256'] != reread['requestSHA256']
          and initial['promptSHA256'] != reread['promptSHA256']
          and initial['schemaSHA256'] == reread['schemaSHA256'], '补读没有两个独立真实同schema请求')
    _need(receipt['sourceRawSha256'] == v.digest(receipt['initialRaw']) == initial['resultSHA256'],
          '原读raw与真实响应哈希不同')
    _need(receipt['rereadRawSha256'] == v.digest(receipt['rereadRaw']) == reread['resultSHA256']
          == v.digest(packet['primaryFacts']), '补读raw与真实响应或当前primary不同')
    _need(reread == packet['sourceVideoReadCall'], '实际primary来源不是已记录补读响应')
    _need(receipt['rereadSourceReuse'] == packet.get('sourceReuse', {}).get('videoRead'),
          '实际primary复用与补读复用不同')
    for prefix in ('initial', 'reread'):
        for suffix in ('SourceCall', 'SourceReuse'):
            name = prefix + suffix
            _need(receipt[name + 'Sha256'] == v.digest(receipt[name]), '原读/补读调用或复用回执哈希不同')
    request = inspect(receipt['initialRaw'], video)
    _need(receipt['request'] == request and needs_reread(request), '补读请求不是原读真实结构或覆盖候选')
    _checked, regenerated = validate_reread(receipt['rereadRaw'], video, request)
    _need(all(receipt[key] == value for key, value in regenerated.items()),
          '补读覆盖回执不能由实际raw重建')
    return {'sourceCoverageReceipt': deepcopy(receipt), 'sourceCoverageReceiptSha256': v.digest(receipt)}


def story_notes(notes):
    """Only stage-owned control metadata is excluded from narrative inputs."""
    return [note for note in notes if not note.startswith(NOTE_PREFIX)]


def filter_repair_prompt(prompt):
    """Remove controls only from the known typed facts JSON material.

    Validation uses the complete immutable source. Filtering happens after
    existing repair eligibility/contract building, not by editing source facts
    or changing their hash. Prompts without our reserved metadata stay exact.
    """
    if NOTE_PREFIX not in prompt:
        return prompt
    markers = ('\n本集原片来源：', '\n引用元数据修订材料：')
    for marker in markers:
        if marker not in prompt:
            continue
        _need(prompt.count(marker) == 1, '局部修订材料定位不唯一')
        start = prompt.index(marker) + len(marker)
        material, length = json.JSONDecoder().raw_decode(prompt[start:])
        source = material if marker == markers[0] else material['facts']
        notes = story_notes(source['notes'])
        if notes == source['notes']:
            return prompt
        source['notes'] = notes
        compact = json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
        return prompt[:start] + compact + prompt[start + length:]
    return prompt


def _need(condition, message):
    if not condition:
        raise v.InvalidOutput('原片覆盖恢复：' + message)


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _span(row, duration):
    return (isinstance(row, dict) and _number(row.get('start')) and _number(row.get('end'))
            and 0 <= row['start'] < row['end'] <= duration)


def _letters(text):
    return ''.join(ch for ch in text if unicodedata.category(ch)[0] in ('L', 'N'))


def _caption_names(facts):
    # Only exact source-person names/aliases qualify as standalone name cards.
    # Do not guess role labels, use semantic NLP, or remove a name in dialogue.
    return {_letters(name) for row in facts['persons']
            for name in [row['name'], *row['aliases']] if _letters(name)}


def _substantive(proof, names):
    if proof['kind'] == 'visual':
        return bool(proof['observation'].strip())
    text = _letters(proof['text'])
    return bool(text) and text not in names


def _merged(intervals):
    result = []
    for start, end in sorted(intervals):
        if result and start <= result[-1][1]:
            result[-1][1] = max(result[-1][1], end)
        else:
            result.append([start, end])
    return result


def _gaps(intervals, duration):
    result, cursor = [], 0.0
    for start, end in _merged(intervals):
        if start > cursor:
            result.append([cursor, start])
        cursor = max(cursor, end)
    if cursor < duration:
        result.append([cursor, duration])
    return result



def _scene_binding_candidates(facts, duration):
    """Detect an unrecoverable *window contract*, not choose a correct scene.

    Keep all observations immutable. Partial boundary crossings, invalid media
    times, missing/duplicate scene IDs and rows without another covering original
    scene remain owned by existing typed repairs. Strict separation excludes a
    boundary merely touching the bound scene.
    """
    scenes = {}
    for scene in facts['scenes']:
        scenes.setdefault(scene['id'], []).append(scene)
    candidates = []
    for group in ('events', 'evidence'):
        for row in facts[group]:
            bound = scenes.get(row['sceneId'], [])
            if not _span(row, duration) or len(bound) != 1 or not _span(bound[0], duration):
                continue
            scene = bound[0]
            if not (row['start'] > scene['end'] or row['end'] < scene['start']):
                continue
            if not any(len(rows) == 1 and other_id != scene['id'] and _span(rows[0], duration)
                       and rows[0]['start'] <= row['start'] < row['end'] <= rows[0]['end']
                       for other_id, rows in scenes.items()):
                continue
            candidates.append({'kind': group, 'id': row['id'], 'sceneId': row['sceneId'],
                               'start': row['start'], 'end': row['end'],
                               'sceneStart': scene['start'], 'sceneEnd': scene['end']})
    return candidates


def needs_reread(request):
    return bool(request['windows'] or request.get('sceneBindingRecovery', {}).get('candidates'))


def _scene_binding_request(candidates):
    return {'profile': SCENE_BINDING_PROFILE, 'candidates': deepcopy(candidates),
            'classification': 'structural_scene_binding_candidates_not_factual_approval',
            'factualAccuracyVerified': False}


def inspect(facts, video):
    duration = video['durationSeconds']
    _need(_number(duration) and duration > 0
          and isinstance(video['sha256'], str) and _SHA.fullmatch(video['sha256']) is not None,
          '缺少本集原视频时长或哈希')
    _need(facts['episode'] == video['episode'], '事实集号与原片不同')
    names, intervals, invalid = _caption_names(facts), [], []
    for group in ('events', 'evidence'):
        for row in facts[group]:
            if not _span(row, duration):
                # Keep invalid rows untouched. Existing timed source repair
                # owns them; never clamp/rescale them or count them as coverage.
                invalid.append({'kind': group, 'id': row['id'], 'start': row['start'], 'end': row['end']})
                continue
            if group == 'events' and row['action'].strip() or group == 'evidence' and _substantive(row, names):
                intervals.append([row['start'], row['end']])
    threshold = max(MIN_GAP_SECONDS, duration * MIN_GAP_FRACTION)
    windows = [{'start': start, 'end': end} for start, end in _gaps(intervals, duration)
               if end - start >= threshold]
    result = {'profile': PROFILE, 'episode': video['episode'], 'videoSha256': video['sha256'],
            'durationSeconds': duration, 'sourceRawSha256': v.digest(facts),
            'gapThresholdSeconds': threshold, 'representedIntervals': _merged(intervals),
            'windows': windows, 'invalidTimedRows': invalid,
            'classification': 'temporal_recovery_candidates_not_factual_approval',
            'factualAccuracyVerified': False, 'maxRereads': MAX_REREADS}
    scene_candidates = _scene_binding_candidates(facts, duration)
    if scene_candidates:
        result['sceneBindingRecovery'] = _scene_binding_request(scene_candidates)
    return result


def reread_prompt(base_prompt, request):
    if 'sceneBindingRecovery' in request:
        return _scene_reread_prompt(base_prompt, request)
    _need(request['profile'] == PROFILE and request['windows'], '补读缺少真实时段候选')
    binding = {key: deepcopy(request[key]) for key in
               ('profile', 'episode', 'videoSha256', 'durationSeconds', 'sourceRawSha256', 'windows')}
    note_example = {'profile': PROFILE, 'episode': request['episode'],
        'videoSha256': request['videoSha256'], 'sourceRawSha256': request['sourceRawSha256'],
        'assessments': [{'start': row['start'], 'end': row['end'],
            'status': 'new_plot或no_new_plot', 'evidenceIds': ['本次完整结果中的直接证据ID'],
            'reason': '本次独立原片回看的简短依据'} for row in request['windows']]}
    return (base_prompt + '\n源覆盖恢复（最多本次一次，非正文复核）：前次记录在下列媒体时段没有实质事件或证据，'
        '这只是缺口候选，不证明其中有剧情。独立读取同一原MP4和音轨，重点完整回看这些区间，'
        '仍按同一outputSchema返回本集完整persons/scenes/events/evidence/ending/notes/evidenceRequests，'
        '不是局部字段补丁，不返回旧正文。原片确有的动机、行为、对话转折、交易或因果应记录为有时段和证据的新事件；'
        '人物、发话者、旁白和回忆保持原typed归属规则。不得用套话、延长旧事件时间或虚构剧情填空。'
        '该段如果是静态/过场/静音或没有新增剧情，明确说明no_new_plot并提供覆盖整个候选区间的原片画面或原声依据；'
        'no_new_plot是模型观察，不是程序事实认证。每个候选时段在notes中唯一一条结构化控制备注说明，'
        '使用下述JSON前缀与对象，所有assessment均放同一备注；status只能为new_plot或no_new_plot，'
        'evidenceIds必须引用本次结果中完全在该候选时段内的直接证据，reason不能为空。'
        'new_plot须有同区间的事件及直接证据；若还剩大片无事件时段不能假称已补齐。'
        '该控制备注只记录回看依据，不是本集剧情或人物台词。'
        f"\n本集硬时间契约：本MP4实际总时长为{request['durationSeconds']}秒。"
        '所有scenes/events/evidence/evidenceRequests的start/end只能写本集文件从0开始的实际媒体播放秒，'
        f"必须为有限数值且0<=start<=end<={request['durationSeconds']}；片尾及其证据也不得超过该时长。"
        '使用十进制秒数，不得把时:分:秒拼成整数，不得使用帧号、画面时钟、台词所述时间或累计其他集时长。'
        'assessments的start/end原样复制下面windows的数值，不能扩大、平移、四舍五入或另造区间。'
        '每条assessment引用的直接evidence必须有正时长，且start/end完整落在该assessment的候选区间内。'
        '若原事件或原证据跨越候选边界，保留其实际时间，另取本次回看中完整落在候选区间内的直接画面或原声证据；'
        '不得延长旧事件、改旧证据时间、按比例重算、截断或程序钳制来凑覆盖。'
        '时间或剧情不确定不等于no_new_plot。只有确实完整回看该候选区间，且原片直接观察支持没有新增剧情时，'
        '才可返回no_new_plot，并提供合起来覆盖整个区间的直接证据。'
        '若无法定位实际媒体秒或无法完整回看，notes明确未解决；不得猜时间、虚构证据或宣称覆盖已完成，现有校验应拒绝未解决结果。'
        '\n本次同原片恢复绑定：' + json.dumps(binding, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        + '\n控制备注格式：' + NOTE_PREFIX + json.dumps(note_example, ensure_ascii=False, sort_keys=True, separators=(',', ':')))



def _scene_reread_prompt(base_prompt, request):
    inspect_binding(request, {'episode': request['episode'], 'sha256': request['videoSha256'],
                             'durationSeconds': request['durationSeconds']})
    recovery = request['sceneBindingRecovery']
    control = {'profile': PROFILE, 'episode': request['episode'],
               'videoSha256': request['videoSha256'], 'sourceRawSha256': request['sourceRawSha256'],
               'assessments': [{'start': row['start'], 'end': row['end'],
                   'status': 'new_plot或no_new_plot', 'evidenceIds': ['本次直接证据ID'],
                   'reason': '原片回看依据'} for row in request['windows']],
               'sceneBindingAssessments': [{'kind': row['kind'], 'id': row['id'],
                   'start': row['start'], 'end': row['end'], 'status': 'reobserved',
                   'evidenceIds': ['本次直接证据ID'], 'reason': '独立回看场景与实际播放时间的依据'}
                   for row in recovery['candidates']]}
    # Preserve the original coverage protocol only when real coverage windows
    # coexist. For scene-only recovery never claim there was unrepresented plot.
    coverage_part = ''
    if request['windows']:
        coverage_request = {key: deepcopy(value) for key, value in request.items() if key != 'sceneBindingRecovery'}
        coverage_part = reread_prompt('', coverage_request)
        coverage_part = coverage_part[:coverage_part.index('\n控制备注格式：')]
    return (base_prompt + coverage_part + '\n场景时间归属恢复（与覆盖补读共用最多一次，不增加调用额度）：'
        '前次原读有下列结构冲突：合法媒体时段与其绑定场景完全分离，而原读另有场景覆盖该媒体时段。'
        '这不是未覆盖剧情，也不证明哪个场景或哪句剧情正确；程序没有为你选择目标场景。'
        '独立读取同一个原MP4和音轨，完整回看候选媒体时段及相邻场景交界，'
        '按同一outputSchema返回完整本集persons/scenes/events/evidence/ending/notes/evidenceRequests。'
        '根据原片重新记录实际播放秒、场景、人物发话、旁白和回忆归属，不返回局部字段补丁。'
        '不得为了迁就旧sceneId平移证据时间、扩张场景或编造剧情；不能借回看删除无法解释的内容。'
        '每个结构候选在唯一控制备注的sceneBindingAssessments中按原kind/id/start/end声明reobserved，'
        'evidenceIds引用本次完整结果中落在原候选媒体时段内、且实际所属场景完整包含它的直接画面、字幕或原声证据，'
        'reason记录简短原片观察依据。reobserved只表明模型重新观察，不是程序事实认证。'
        '不得把单纯场景归属纠正声明为new_plot或no_new_plot。'
        f"\n本MP4实际总时长为{request['durationSeconds']}秒，所有时间均为从0开始的实际媒体播放秒；"
        f"必须0<=start<=end<={request['durationSeconds']}，不得用帧号、剧情时间或累计其他集时长。"
        '若无法定位或仍有完全错位，在notes说明未解决；现有校验应拒绝，不猜测已解决。'
        '有真实覆盖windows时同时按上述覆盖协议填写assessments；没有时assessments必须为空数组。'
        '所有恢复结论只放同一条控制备注，不混入剧情或台词。'
        '\n本次同原片结构恢复绑定：' + json.dumps(request, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        + '\n控制备注格式：' + NOTE_PREFIX + json.dumps(control, ensure_ascii=False, sort_keys=True, separators=(',', ':')))


def _unique_pairs(pairs):
    value = {}
    for key, item in pairs:
        _need(key not in value, '控制备注JSON存在重复键')
        value[key] = item
    return value


def validate_reread(facts, video, request):
    inspect_binding(request, video)
    notes = [note[len(NOTE_PREFIX):] for note in facts['notes'] if note.startswith(NOTE_PREFIX)]
    _need(len(notes) == 1, '完整补读缺少唯一有界覆盖控制备注')
    try:
        note = json.loads(notes[0], object_pairs_hook=_unique_pairs,
                          parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))
    except (ValueError, TypeError) as error:
        raise v.InvalidOutput('原片覆盖恢复：控制备注不是完整合法JSON') from error
    note_keys = {'profile', 'episode', 'videoSha256', 'sourceRawSha256', 'assessments'}
    if 'sceneBindingRecovery' in request:
        note_keys.add('sceneBindingAssessments')
    _need(isinstance(note, dict) and set(note) == note_keys,
          '控制备注字段不完整或包含未知字段')
    _need(all(note[key] == request[key] for key in ('profile', 'episode', 'videoSha256', 'sourceRawSha256')),
          '控制备注原片/原读哈希或集号不同')
    _need(isinstance(note['assessments'], list) and len(note['assessments']) == len(request['windows']),
          '补读未逐一处理全部候选时段')
    proofs = {row['id']: row for row in facts['evidence']}
    final = inspect(facts, video)
    assessment_rows, no_plot_windows = [], []
    seen = set()
    for row in note['assessments']:
        _need(isinstance(row, dict) and set(row) == {'start', 'end', 'status', 'evidenceIds', 'reason'},
              '时段结论不是封闭有界对象')
        _need(_number(row['start']) and _number(row['end']), '时段结论含非有限时间')
        span = (row['start'], row['end'])
        _need(span not in seen and {'start': span[0], 'end': span[1]} in request['windows'],
              '时段结论重复或越过授权范围')
        seen.add(span)
        refs = row['evidenceIds']
        _need(row['status'] in ('new_plot', 'no_new_plot') and isinstance(row['reason'], str) and row['reason'].strip(),
              '时段结论状态或依据为空')
        _need(isinstance(refs, list) and refs and all(isinstance(key, str) for key in refs)
              and len(set(refs)) == len(refs) and set(refs) <= set(proofs), '回看结论缺少本次直接证据')
        selected = [proofs[key] for key in refs]
        _need(all(_span(proof, video['durationSeconds']) and span[0] <= proof['start'] <= proof['end'] <= span[1]
                  and _substantive(proof, _caption_names(facts)) for proof in selected),
              '回看依据越过候选时段或只有姓名字卡')
        if row['status'] == 'no_new_plot':
            _need(_merged([[proof['start'], proof['end']] for proof in selected]) == [[span[0], span[1]]],
                  '无新增剧情结论没有整个候选时段的直接观察依据')
            no_plot_windows.append(list(span))
        else:
            _need(any(_span(event, video['durationSeconds']) and event['action'].strip()
                      and event['start'] < span[1] and event['end'] > span[0]
                      and set(event['evidenceIds']) & set(refs) for event in facts['events']),
                  '新增剧情没有同区间事件和直接证据')
        assessment_rows.append(deepcopy(row))
    _need(all(any(start <= row['start'] and row['end'] <= end for start, end in no_plot_windows)
              for row in final['windows']), '一次补读后仍有未说明的大片媒体空洞')
    receipt = {'profile': PROFILE, 'requestSha256': v.digest(request),
        'videoSha256': video['sha256'], 'episode': video['episode'], 'sourceRawSha256': request['sourceRawSha256'],
        'rereadRawSha256': v.digest(facts), 'assessments': assessment_rows,
        'remainingLargeWindows': deepcopy(final['windows']), 'rereadCount': 1,
        'coverageProtocolPassed': True, 'factualAccuracyVerified': False,
        'classification': 'model_observed_source_coverage_not_fact_qa',
        'originalRawNotRewritten': True, 'manualFactsInjected': False}
    if 'sceneBindingRecovery' in request:
        receipt['sceneBindingRecoveryReceipt'] = _validate_scene_assessments(facts, video, request, final, note)
    return deepcopy(facts), receipt


def inspect_binding(request, video):
    _need(isinstance(request, dict) and request.get('profile') == PROFILE
          and set(request) == {'profile', 'episode', 'videoSha256', 'durationSeconds', 'sourceRawSha256',
              'gapThresholdSeconds', 'representedIntervals', 'windows', 'invalidTimedRows',
              'classification', 'factualAccuracyVerified', 'maxRereads'} |
              ({'sceneBindingRecovery'} if 'sceneBindingRecovery' in request else set())
          and request.get('maxRereads') == MAX_REREADS
          and request.get('episode') == video['episode']
          and request.get('videoSha256') == video['sha256']
          and request.get('durationSeconds') == video['durationSeconds']
          and isinstance(request.get('sourceRawSha256'), str)
          and _SHA.fullmatch(request['sourceRawSha256']) is not None,
          '请求原视频、集号、原读哈希或有限预算无效')
    _need(isinstance(request.get('windows'), list) and needs_reread(request)
          and all(isinstance(row, dict) and set(row) == {'start', 'end'}
                  and _span(row, video['durationSeconds']) for row in request['windows'])
          and len({(row['start'], row['end']) for row in request['windows']}) == len(request['windows']),
          '补读时段无效')
    if 'sceneBindingRecovery' in request:
        _validate_scene_request(request['sceneBindingRecovery'], video['durationSeconds'])
    return request


def _validate_scene_request(recovery, duration):
    _need(isinstance(recovery, dict) and set(recovery) ==
          {'profile', 'candidates', 'classification', 'factualAccuracyVerified'}
          and recovery['profile'] == SCENE_BINDING_PROFILE
          and recovery['classification'] == 'structural_scene_binding_candidates_not_factual_approval'
          and recovery['factualAccuracyVerified'] is False,
          '场景恢复候选协议不同')
    rows = recovery['candidates']
    _need(isinstance(rows, list) and rows, '场景恢复候选为空')
    seen = set()
    for row in rows:
        _need(isinstance(row, dict) and set(row) ==
              {'kind', 'id', 'sceneId', 'start', 'end', 'sceneStart', 'sceneEnd'}
              and row['kind'] in ('events', 'evidence')
              and all(isinstance(row[key], str) and row[key].strip() for key in ('id', 'sceneId'))
              and _span(row, duration)
              and _number(row['sceneStart']) and _number(row['sceneEnd'])
              and 0 <= row['sceneStart'] < row['sceneEnd'] <= duration
              and (row['start'] > row['sceneEnd'] or row['end'] < row['sceneStart']),
              '场景恢复候选并非合法完全错位行')
        key = (row['kind'], row['id'])
        _need(key not in seen, '场景恢复候选重复')
        seen.add(key)


def _validate_scene_assessments(facts, video, request, final, note):
    _need('sceneBindingRecovery' not in final, '一次补读后仍有完全错位的场景归属')
    candidates = request['sceneBindingRecovery']['candidates']
    assessments = note['sceneBindingAssessments']
    _need(isinstance(assessments, list) and len(assessments) == len(candidates),
          '补读未逐一回看全部场景归属候选')
    proofs = {row['id']: row for row in facts['evidence']}
    _need(len(proofs) == len(facts['evidence']), '场景回看证据编号重复')
    scenes = {row['id']: row for row in facts['scenes']}
    _need(len(scenes) == len(facts['scenes']), '场景回看场景编号重复')
    names, seen, result = _caption_names(facts), set(), []
    for row in assessments:
        _need(isinstance(row, dict) and set(row) ==
              {'kind', 'id', 'start', 'end', 'status', 'evidenceIds', 'reason'}
              and row['status'] == 'reobserved' and isinstance(row['reason'], str) and row['reason'].strip()
              and _span(row, video['durationSeconds']), '场景回看结论结构、状态或依据不同')
        key = (row['kind'], row['id'])
        targets = [item for item in candidates if (item['kind'], item['id']) == key
                   and item['start'] == row['start'] and item['end'] == row['end']]
        _need(len(targets) == 1 and key not in seen, '场景回看结论越权或重复')
        seen.add(key)
        refs = row['evidenceIds']
        _need(isinstance(refs, list) and refs and all(isinstance(ref, str) for ref in refs)
              and len(set(refs)) == len(refs) and set(refs) <= set(proofs), '场景回看缺本次直接证据')
        anchor_found, proof_scenes = False, set()
        for ref in refs:
            proof = proofs[ref]
            scene = scenes.get(proof['sceneId'])
            _need(_span(proof, video['durationSeconds']) and _substantive(proof, names)
                  and proof['start'] < row['end'] and proof['end'] > row['start']
                  and scene is not None and _span(scene, video['durationSeconds'])
                  and scene['start'] <= proof['start'] < proof['end'] <= scene['end'],
                  '场景回看直接证据越过原候选或实际所属场景')
            # A contained direct anchor owns the bounded reobservation. Extra
            # same-scene observations retain their actual media spans; their
            # strict overlap is corroboration, never a replacement for an anchor.
            anchor_found |= row['start'] <= proof['start'] < proof['end'] <= row['end']
            proof_scenes.add(proof['sceneId'])
        _need(anchor_found and len(proof_scenes) == 1,
              '场景回看缺原候选内直接锚点或附加证据跨实际场景')
        if row['kind'] == 'events':
            _need(any(_span(event, video['durationSeconds']) and event['action'].strip()
                      and event['start'] < row['end'] and event['end'] > row['start']
                      and set(event['evidenceIds']) & set(refs) for event in facts['events']),
                  '场景事件回看没有同区间事件和直接证据')
        result.append(deepcopy(row))
    return {'profile': SCENE_BINDING_PROFILE, 'assessments': result, 'remainingCandidates': [],
            'structuralProtocolPassed': True, 'factualAccuracyVerified': False,
            'classification': 'model_observed_scene_binding_not_fact_qa'}
