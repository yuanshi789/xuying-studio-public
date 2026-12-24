"""Short instructions, byte-preserved complete original review payloads.

Only the explicit auto/compact source workflow's full, seven-area review uses
this presentation. Schemas, source ownership, tool budgets and validators stay
with their existing owners. A changed producer must fail closed, never silently
drop a new JSON payload while shortening its instructions.
"""
import json
import re

PROFILE = 'original-full-seven-area-short-instructions-v1'
MAX_INSTRUCTION_CHARACTERS = 1500
_DATA_LINE = re.compile(r'(?m)^([^\n{}\[\]"]{1,180}：)[ \t]*(?=[{\[]|null(?:\s|$))')
_LABELS = {
    '当前待审稿：': 'draft',
    '本轮审查绑定：': 'reviewBinding',
    '作者待核问题（未经核实，只是检索线索；不属于事实、可引用证据或当前工具预算凭证）：': 'authorNotes',
    '前轮待核销问题（历史审查定位，不能代替本轮原始证据）：': 'previousIssues',
    '语音覆盖诊断（仅定位未覆盖片段，不可作为事实依据）：': 'audioCoverage',
    'requiredRules：': 'requiredRules',
    '程序实算字数问题：': 'lengthIssues',
    '姓名字幕核字图片索引：': 'nameImages',
    '字幕裁片导航索引：': 'subtitleNavigation',
    '本集引用编号索引：': 'evidenceIndex',
    '原图位置（相对于工作目录；编号与上方索引一致）：': 'frameLocations',
    '本次直接提供的图片顺序（导航图不能代替原帧引用）：': 'attachments',
    '完整denseOCRNavigation（仅未核实导航，不可引用为事实）：': 'denseOCRNavigation',
    '本集实际语音预取状态（覆盖诊断不是剧情证据）：': 'asrState',
    '作者关键判断仅作待核线索（失效即不提供）：': 'priorDecisions',
    'sourceAudit固定检查项：': 'auditAreas',
    '重新附上的真实核字原图索引：': 'spellingImages',
    '核字后待重新核实的结论：': 'spellingCandidate',
}
_REQUIRED = frozenset({'draft', 'reviewBinding', 'authorNotes', 'audioCoverage', 'requiredRules',
                      'lengthIssues', 'evidenceIndex', 'frameLocations', 'attachments',
                      'denseOCRNavigation', 'asrState', 'priorDecisions', 'auditAreas'})
_DISPLAY = dict(zip(_LABELS.values(), ('待审稿', '审查绑定', '作者备注', '前轮问题', '语音诊断', '适用规则',
    '字数问题', '核字图', '字幕导航', '引用索引', '原图位置', '附图顺序', '全OCR导航', '预取状态', '作者判断', '七域',
    '核字原图', '待复核结论')))


def enabled(workflow):
    return (workflow.kind == 'original'
            and workflow.request.get('originalFactDecisions') is True
            and workflow.request.get('originalDesktopDenseAuto') is True
            and workflow.request.get('originalDesktopPromptCompact') is True
            and not getattr(workflow, 'domain_review_enabled', False))


def payloads(prompt):
    """Return exact JSON slices; never search inside a decoded source block."""
    decoder = json.JSONDecoder()
    rows, cursor = [], 0
    while match := _DATA_LINE.search(prompt, cursor):
        label = match.group(1)
        if label not in _LABELS:
            raise ValueError('Short review encountered an unknown data label: ' + label)
        value, end = decoder.raw_decode(prompt, match.end())
        if not isinstance(value, (dict, list)) and value is not None:
            raise ValueError('Short review payload must be a container or null')
        rows.append((_LABELS[label], prompt[match.end():end]))
        cursor = end
    names = [name for name, _ in rows]
    if len(names) != len(set(names)) or not _REQUIRED <= set(names):
        raise ValueError('Short review requires every complete source/notes/binding payload exactly once')
    return rows


def compact(prompt, workflow, *, contract, frame_limit, episode):
    rows = payloads(prompt)
    note_binding = contract.get('properties', {}).get('noteBinding', {}).get('const')
    notes = json.loads(dict(rows)['authorNotes'])
    if bool(notes) != bool(note_binding):
        raise ValueError('Short review notes and strict noteBinding schema disagree')
    script = __import__('media_tools').__file__
    context = workflow.run_dir / 'media-context.json'
    if frame_limit == 0:
        if not {'spellingImages', 'spellingCandidate'} <= {name for name, _ in rows}:
            raise ValueError('Spelling completion requires its original pictures and untrusted candidate')
        completion = '核字后全七域重审；待复核结论仍待核，禁抽帧/转写。'
    else:
        completion = ''
    instructions = (
        f'第{episode}集独审。使用.agents/skills/video-outline-body-review/SKILL.md；只读本集，直接outputSchema。\n'
        '全源查summary/synopsis/content事实与遗漏；七域均须原证实查，不限作者decision范围。'
        '先姓名、发话/动作主体、旁白/回忆，再因果、交换条件、结果及片尾时序。区分设想/反问/已发生；查前后应答与状态变化前因，'
        '晚反应不否定早动作。短档可省次要细节，不能漏关键因果。\n'
        '完整ASR核对白并引subtitle，无须逐句补图；OCR仅导航，coverage/旧账本/待审稿非事实。姓名汉字/发话/动作主体/旁白回忆/画面事实据原片核证，禁凭ASR推断；疑点冲突查片。'
        '空识别/音轨/黑尾不证无剧情。复用全附图/真字幕，原图核字/归属；不重看/重转写覆盖段。'
        '疑点原图同批并行view_image逐图看，新缺口再补；禁无目标重扫，七域仍全查。\n'
        f'工具：python {script} <frame|sequence|transcribe> --context {context} --episode {episode}；'
        f'最多{frame_limit}新增帧、{0 if frame_limit == 0 else 1}次局部转写，按实际额度。{completion}frame加--time S；sequence加--start S --end E --count 4'
        '（最长4秒、E早于片尾）；transcribe加--start S --end E。\n'
        'references仅{id}，每项1至2本集frame/subtitle直接原证，姓名图不证别情；新帧用evidenceId，新字幕用'
        'subtitle:集号:SHA前16位:原segments索引。issues.quote逐字取当前正文，missing可空。'
        '全核销前轮问题/作者备注：noteIndex从0各一次；checkFields绑有原证三档checks，detail述依据；'
        'remaining留未解子句，全解决才空，不靠改字/旧passed。'
        + (f'noteBinding={note_binding}原样返回。' if note_binding else '') + '\n'
        'decisionLedger独核：names标proper_name/role；role不确认真名或跨集同人，已核实名须在content独立出现。'
        'aliases只收核实同实体称谓，未确认专名/别名子串不能当确定事实。subjects仅本集confirmed name原值，分动作主体/谈论对象/地点；'
        'bodyUses.quote逐字含独立主体名或核实别名，主体子集合并须全覆盖，unresolved不绑bodyUses。'
        '有效作者判断：supported保id/type/claim/subjects/bodyUses，confirmed保kind/name/aliases；'
        '冲突据原证报issues且passed=false，禁静默删改。'
        '事实问题/关键未知未解禁通过；净字依字数问题，合格不凑整；正文全过才核心表。\n'
    )
    labels = ''.join(_DISPLAY[name] + '：\n' for name, _ in rows)
    if len(instructions + labels) > MAX_INSTRUCTION_CHARACTERS:
        raise ValueError('Short review instruction budget exceeded')
    return instructions + ''.join(_DISPLAY[name] + '：' + raw + '\n' for name, raw in rows)
