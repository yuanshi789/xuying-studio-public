"""Three independent domain turns; the complete review is explicitly derived.

Only the explicit auto/compact original profile uses this adapter. The existing
canonical seven-domain, body, evidence, notes and core-last validators still own
release. Group receipts prove ownership of raw responses and source access;
they are not standalone episode passes or factual truth certificates.
"""
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import shlex
import shutil
import sys
import threading
import uuid

from compact_evidence import CompactEvidence, CompactIdentityEvidence
from codex_rpc import CodexClient, cli_reasoning_effort
from original_decisions_protocol import AUDIT_AREAS, decode_row, review_schema
import note_reconciliation as notes
import media_tools as media
import validation as v
from workflow import WorkflowBlocked
from run_store import RunnerError

FLAG = 'originalDomainReviewParallel'
PROFILE = 'original-three-independent-domain-review-v1'
GROUPS = {
    'identity': ('names', 'attribution'),
    'narrative': ('narration_flashback', 'causality'),
    'coverage': ('ending_order', 'plot_completeness', 'unlisted_facts'),
}


def scope_review_instructions(prompt):
    """Scope generated instructions while preserving serialized inputs exactly."""
    replacements = (
        ('sourceAudit七类都须给实际核对说明和本集原始引用，包含unlisted_facts；',
         '七类由三个独立组完整覆盖；本组仅输出下方指定的sourceAudit域；'),
        ('sourceAudit固定检查项：', '全流程七域总范围（本组仅输出分配域）：'),
        ('首次调用看图工具前，先根据本轮三档正文、完整字幕索引、七类sourceAudit和全部作者待核备注，',
         '首次调用看图工具前，先根据本轮完整三档正文、完整原始来源、本组分配的sourceAudit域和全部作者待核备注，'),
        ('完整事实检查和备注核销仍须完成。',
         '本组分配域的完整事实检查和全部备注逐项核销仍须完成。'),
        ('仍须独立核对完整本集、全部三档正文及七域sourceAudit，不能因未附全部原图就缩小主动查漏。',
         '全流程由三个独立组对完整本集、全部三档正文完成七域并集；本组须用完整来源主动核对分配域，不因未附全部原图就缩小查漏。'),
        ('必须主动检查本集全部实际剧情、姓名、动作主体、旁白、回忆、因果、片尾顺序和遗漏；',
         '本组须基于完整本集原始来源主动检查全部三档正文中属于分配域的事实及遗漏；七域由三个独立组完整覆盖，发现任何跨域事实错误仍须据原证报告正文issues；'),
        ('三档正文及七域主动查漏仍全部核对。',
         '本组仍须完整核对三档正文在分配域的事实并主动查漏；全流程七域检查由三个独立组的完整并集保留。'),
        ('先用全片导航与字幕独立梳理冲突、反击、结果和结尾新信息，再与正文对照；不只替作者找支持引用。',
         '先用完整全片导航与真实字幕独立梳理本组分配域的事实线索，再与完整三档正文对照；不只替作者找支持引用。因果、结果与结尾新信息仍由对应独立组完整核对；发现跨域事实错误也须据原证报告。'),
        ('checks.detail 简述本档主因果、关键行动和结尾的完整性，或定位缺失；合作的交换条件与结局是否兑现不可略过。',
         'checks.detail 简述本档在本组分配域的核对结论或定位缺失。主因果、关键行动、结尾、合作交换条件与结局兑现仍须由对应独立组完整核对，不可从七域并集中略过。'),
    )
    # Drafts, source indexes, notes, prior facts and navigation are JSON
    # containers in the generated prompt. Never change a quoted source line
    # merely because it happens to contain one of these instruction strings.
    decoder = json.JSONDecoder()
    pieces, start, cursor = [], 0, 0
    while cursor < len(prompt):
        if prompt[cursor] not in '{[':
            cursor += 1
            continue
        try:
            value, length = decoder.raw_decode(prompt[cursor:])
        except ValueError:
            cursor += 1
            continue
        if not isinstance(value, (dict, list)):
            cursor += 1
            continue
        instruction = prompt[start:cursor]
        for old, new in replacements:
            instruction = instruction.replace(old, new)
        pieces.extend((instruction, prompt[cursor:cursor + length]))
        cursor += length
        start = cursor
    instruction = prompt[start:]
    for old, new in replacements:
        instruction = instruction.replace(old, new)
    pieces.append(instruction)
    return ''.join(pieces)


def observe_completed_image(context, item, activity):
    """A domain owns any actual source image it viewed, including tool JPEGs."""
    if item.get('error') or item.get('status') in {'failed', 'error'}:
        return
    value = item.get('path') or item.get('imagePath')
    if not isinstance(value, str) or not value:
        return
    path = Path(value)
    if not path.is_absolute():
        path = Path(context.run_dir) / path
    try:
        if path.is_symlink():
            return
        path = path.resolve(strict=True)
        if (not path.is_file() or path.suffix.lower() not in {'.png', '.jpg', '.jpeg', '.webp'}
                or not any(path.is_relative_to(Path(root).resolve())
                           for root in (context.run_dir, context.source_root))):
            return
        activity['domainSourceImageObservation'] = {'profile': PROFILE, 'path': str(path),
            'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
    except (OSError, ValueError):
        return


def aggregate_base_schema(base):
    result = deepcopy(base)
    # A model shard still chooses <=2 direct references for each field. The
    # derived check retains the real union of three shards, never drops four
    # references to squeeze a synthetic object into one model-turn schema.
    result['properties']['checks']['items']['properties']['references']['maxItems'] = 6
    return result


def shard_schema(base, group):
    result = review_schema(base)
    result['properties']['checks']['items']['properties']['references']['maxItems'] = 2
    result['properties']['sourceAudit']['items']['properties']['area'] = {'enum': list(GROUPS[group])}
    result['properties']['sourceAudit']['items']['properties']['references']['maxItems'] = 2
    result['properties']['sourceAudit']['minItems'] = len(GROUPS[group])
    result['properties']['sourceAudit']['maxItems'] = len(GROUPS[group])
    for section in ('names', 'decisions'):
        result['properties']['decisionLedger']['properties'][section]['items']['properties']['references']['maxItems'] = 2
    return result


def _union(values):
    result, seen = [], set()
    for value in values:
        key = v.digest(value)
        if key not in seen:
            result.append(deepcopy(value))
            seen.add(key)
    return result


def _all_short_refs(value):
    for section in ('checks', 'issues', 'sourceAudit'):
        for row in value[section]:
            yield from row['references']
    for section in ('names', 'decisions'):
        for row in value['decisionLedger'][section]:
            yield from row['references']


def source_index(prompt):
    marker = '\n本集引用编号索引：'
    if marker not in prompt:
        raise WorkflowBlocked('分域独审缺本轮完整原始引用索引')
    rows, _ = json.JSONDecoder().raw_decode(prompt.split(marker, 1)[1])
    if not isinstance(rows, list) or any(not isinstance(row, dict) or 'id' not in row for row in rows):
        raise WorkflowBlocked('分域独审原始引用索引无效')
    return rows


def validate_shard(value, *, base, group, draft, duration, book, content_binding, author_notes):
    v.conform(value, shard_schema(base, group))
    if any(not 1 <= len(row['references']) <= 2 for section in ('checks', 'issues', 'sourceAudit')
           for row in value[section]) or any(not 1 <= len(row['references']) <= 2
           for section in ('names', 'decisions') for row in value['decisionLedger'][section]):
        raise v.InvalidOutput('各分片每项只允许1至2直接原证，派生并集不能放宽模型wire')
    areas = value['sourceAudit']
    if sorted(row['area'] for row in areas) != sorted(GROUPS[group]):
        raise v.InvalidOutput('分域审查漏域、重复或越过指定域')
    body_wire = {k: deepcopy(x) for k, x in value.items() if k not in {'sourceAudit', 'decisionLedger'}}
    short_base, note_checks = notes.split(body_wire, base, content_binding, draft, author_notes)
    registry = CompactEvidence(book, episode=draft['episode'])
    canonical = v.normalize_body_issue_locations(registry.decode_review(short_base), draft)
    v.review(canonical, draft, book, episode=draft['episode'], kind='body_review', original=True)
    notes.receipt(content_binding, draft, author_notes, note_checks, canonical, 'unreleased-domain-shard')
    for row in areas:
        if not row['detail'].strip():
            raise v.InvalidOutput('分域事实检查缺实际核对说明')
        refs = registry.decode_references(row['references'])
        book.references(refs, episode=draft['episode'], allowed={'frame', 'subtitle'})
        if row['status'] == 'needs_revision' and (value['passed'] or not value['issues']):
            raise v.InvalidOutput('分域查漏问题必须报告正文issues，不能通过')
    decode_row(value['decisionLedger'], episode=draft['episode'], duration=duration,
               evidence=book, body=draft if value['passed'] else None)
    if value['passed'] and (any(row['status'] != 'supported' for row in areas)
            or value['decisionLedger']['unresolved']
            or any(row['status'] == 'unresolved' for section in ('names', 'decisions')
                   for row in value['decisionLedger'][section])
            or any(row['remaining'] for row in note_checks)):
        raise v.InvalidOutput('分域仍有未解事实或作者备注，必须据原证报告issues，不得标通过')
    return value


def _completed_access(state, *, scope, run_dir):
    if (state.get('status') != 'completed' or state.get('clientScope') != scope
            or not state.get('threadId') or not state.get('turnId') or not state.get('requestHash')):
        raise v.InvalidOutput('分域独审缺真实已完成物理会话')
    turns = {(state['threadId'], state['turnId'])}
    turns.update((row.get('threadId'), row.get('turnId')) for row in state.get('turnMetrics', [])
                 if row.get('status') == 'completed' and row.get('threadId') == state['threadId'])
    frames, commands = {}, []
    for event in state.get('toolActivity', []):
        if (event.get('status') != 'completed'
                or (event.get('threadId'), event.get('turnId')) not in turns):
            continue
        if event.get('type') in {'inputImage', 'imageView'}:
            observed = event.get('domainSourceImageObservation') if event['type'] == 'imageView' else event
            if not isinstance(observed, dict) or not observed.get('path') or not observed.get('sha256'):
                continue
            path = Path(observed['path'])
            if not path.is_absolute():
                path = Path(run_dir) / path
            path = path.resolve(strict=True)
            if hashlib.sha256(path.read_bytes()).hexdigest() != observed['sha256']:
                raise v.InvalidOutput('分域原图在实际读取后字节发生变化')
            frames[str(path)] = {'file': str(path), 'sha256': observed['sha256'],
                'threadId': event['threadId'], 'turnId': event['turnId'], 'type': event['type'],
                'itemId': event.get('itemId')}
        elif event.get('type') == 'commandExecution' and event.get('exitCode') == 0:
            commands.append({key: deepcopy(event.get(key)) for key in
                             ('command', 'threadId', 'turnId', 'itemId', 'exitCode')})
    return {'physicalSession': {key: deepcopy(state.get(key)) for key in
        ('clientScope', 'threadId', 'turnId', 'requestHash', 'attemptId', 'requestedEffort', 'cliEffort')},
        'completedTurns': sorted([list(turn) for turn in turns]),
        'frames': sorted(frames.values(), key=lambda row: row['file']), 'commands': commands}


def _transcribe_access(commands, reference, episode, run_dir, *, scope, session):
    interpreters = {str(Path(path).resolve()) for path in
                    (sys.executable, shutil.which('python'), shutil.which('python3')) if path}
    for event in commands:
        try:
            parts = shlex.split(event.get('command') or '')
            if (len(parts) != 11 or parts[2] != 'transcribe'
                    or str(Path(shutil.which(parts[0]) or parts[0]).resolve()) not in interpreters
                    or Path(parts[1]).resolve() != Path(media.__file__).resolve()):
                continue
            args = parts[3:]
            if args[::2] != ['--context', '--episode', '--start', '--end']:
                continue
            values = {key: args[args.index(key) + 1] for key in ('--context', '--episode', '--start', '--end')}
            if (Path(values['--context']).resolve() == (Path(run_dir) / 'media-context.json').resolve()
                    and int(values['--episode']) == episode
                    and float(values['--start']) <= reference['timeSeconds'] <= float(values['--end'])):
                for path in (Path(run_dir) / 'tools' / 'requests').glob('*.json'):
                    request = json.loads(path.read_text())
                    result_path = Path(run_dir) / 'tools' / 'results' / path.name
                    if not result_path.is_file():
                        continue
                    result = json.loads(result_path.read_text())
                    receipt = result.get('domainSourceAccess')
                    if (request.get('domainSourceOwner') != {'scope': scope, 'session': session}
                            or request.get('episode') != episode
                            or request.get('start') != float(values['--start'])
                            or request.get('end') != float(values['--end'])
                            or result.get('status') != 'completed' or not isinstance(receipt, dict)
                            or receipt.get('requestId') != path.stem or request.get('id') != path.stem
                            or receipt.get('requestSha256') != hashlib.sha256(path.read_bytes()).hexdigest()
                            or any(receipt.get(key) != request.get(key) for key in
                                   ('episode', 'start', 'end', 'videoSha256'))
                            or receipt.get('scope') != scope or receipt.get('session') != session
                            or receipt.get('evidenceFile') != reference['file']
                            or receipt.get('evidenceSha256') != reference['sha256']
                            or result.get('evidence', {}).get('file') != reference['file']
                            or result.get('evidence', {}).get('sha256') != reference['sha256']):
                        continue
                    return {'event': event, 'brokerReceipt': receipt,
                        'requestFile': str(path), 'requestSha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                        'resultFile': str(result_path), 'resultSha256': hashlib.sha256(result_path.read_bytes()).hexdigest()}
        except (ValueError, IndexError, TypeError, OSError):
            continue
    return None


def validate_owner(value, *, book, draft, access, provided_ids, run_dir, session):
    registry = CompactIdentityEvidence(book, episodes=[draft['episode']]).registries[draft['episode']]
    frames = {row['file']: row for row in access['frames']}
    selected = _union(list(_all_short_refs(value)))
    references = registry.decode_references(selected)
    result = []
    for selected_id, reference in zip(selected, references):
        if reference['kind'] == 'frame':
            observed = frames.get(str(Path(reference['file']).resolve()))
            if observed is None or observed['sha256'] != reference['sha256']:
                raise v.InvalidOutput('分域引用原图未由该独立会话实际完成读取，不能借用其他组工具记录')
            owner = deepcopy(observed)
        elif selected_id['id'] in provided_ids:
            owner = {'type': 'provided_subtitle_segment', 'id': selected_id['id']}
        else:
            event = _transcribe_access(access['commands'], reference, draft['episode'], run_dir,
                                      scope=access['physicalSession']['clientScope'], session=session)
            if event is None:
                raise v.InvalidOutput('分域引用字幕既未直接提供，也无本会话实际定点转写记录')
            owner = {'type': 'owned_transcription', 'event': deepcopy(event)}
        result.append({'id': selected_id['id'], 'reference': reference, 'owner': owner})
    return result


def combine(wires, *, base, draft, content_binding, author_notes, preserved_ids=()):
    if list(wires) != list(GROUPS):
        raise v.InvalidOutput('必须保留三个指定独审组，不能用部分结果通过')
    for group, value in wires.items():
        if sorted(row['area'] for row in value['sourceAudit']) != sorted(GROUPS[group]):
            raise v.InvalidOutput('三分片七域并集不完整或重复')
    first = next(iter(wires.values()))
    result = {key: deepcopy(value) for key, value in first.items()
              if key not in {'checks', 'issues', 'decisionLedger', 'sourceAudit', 'noteChecks'}}
    result['issues'] = _union([row for value in wires.values() for row in value['issues']])
    result['passed'] = all(value['passed'] for value in wires.values())
    result['checks'] = []
    for field in v.TARGETS:
        selected = [(group, next(row for row in value['checks'] if row['field'] == field))
                    for group, value in wires.items()]
        result['checks'].append({'field': field,
            'status': 'supported' if all(row['status'] == 'supported' for _, row in selected) else 'needs_revision',
            'detail': '\n'.join(f'[{group}] {row["detail"]}' for group, row in selected),
            'references': _union([ref for _, row in selected for ref in row['references']])})
    result['sourceAudit'] = [deepcopy(row) for value in wires.values() for row in value['sourceAudit']]
    if sorted(row['area'] for row in result['sourceAudit']) != sorted(AUDIT_AREAS):
        raise v.InvalidOutput('派生独审不能漏掉原七域中的任何一项')
    names, decisions, anchors = {}, {}, {}
    for group, value in wires.items():
        for person in value['decisionLedger']['names']:
            name = person['name']
            old = names.get(name)
            if old is not None:
                if any(old[key] != person[key] for key in ('kind', 'status')):
                    raise v.InvalidOutput('独审实体kind/确认状态/别名归属冲突，不能投票或择优通过')
                old['aliases'] = list(dict.fromkeys(old['aliases'] + person['aliases']))
                old['references'] = _union(old['references'] + person['references'])
                if person['description'] != old['description']:
                    old['description'] += '\n[' + group + '] ' + person['description']
            else:
                names[name] = deepcopy(person)
        for decision in value['decisionLedger']['decisions']:
            ident = decision['id'] if decision['id'] in preserved_ids else group + ':' + decision['id']
            old = decisions.get(ident)
            if old is not None:
                if any(old[key] != decision[key] for key in
                       ('type', 'claim', 'status', 'subjects', 'start', 'end', 'bodyUses')):
                    raise v.InvalidOutput('同一关键归属判断存在冲突，不能静默覆盖或多数投票')
                old['references'] = _union(old['references'] + decision['references'])
                continue
            for use in decision['bodyUses']:
                # Only actual sparse decisions have anchors. No per-sentence
                # fact inventory is requested or inferred from the prose.
                key = (use['field'], use['quote'], decision['type'])
                signature = (tuple(use['subjects']), decision['status'], decision['start'], decision['end'], decision['claim'])
                if key in anchors and anchors[key] != signature:
                    raise v.InvalidOutput('同稿逐字归属/回忆时间锚点冲突，须重新核证，不能投票')
                anchors[key] = signature
            decisions[ident] = {**deepcopy(decision), 'id': ident}
    owners = {}
    for name, person in names.items():
        for label in [name, *person['aliases']]:
            if label in owners and owners[label] != name:
                raise v.InvalidOutput('合并原证别名不得属于两个不同实体，不能投票覆盖')
            owners[label] = name
    result['decisionLedger'] = {'kind': 'fact_decisions', 'episode': draft['episode'],
        'names': list(names.values()), 'decisions': list(decisions.values()),
        'unresolved': list(dict.fromkeys(item for value in wires.values()
                                        for item in value['decisionLedger']['unresolved']))}
    if author_notes:
        if any(value.get('noteBinding') != notes.binding(content_binding, draft, author_notes)
               for value in wires.values()):
            raise v.InvalidOutput('备注绑定不一致，不能汇总')
        result['noteChecks'] = []
        for index in range(len(author_notes)):
            rows = [(group, value['noteChecks'][index]) for group, value in wires.items()]
            if any(row['noteIndex'] != index for _, row in rows):
                raise v.InvalidOutput('各组须完整核销全部原备注')
            result['noteChecks'].append({'noteIndex': index,
                'remaining': '\n'.join(f'[{group}] {row["remaining"]}' for group, row in rows if row['remaining']),
                'checkFields': list(dict.fromkeys(field for _, row in rows for field in row['checkFields']))})
        if result['passed'] and any(row['remaining'] for row in result['noteChecks']):
            raise v.InvalidOutput('有任一组保留事实备注时不得通过')
    v.conform(result, review_schema(base))
    return result


class DomainReviewMixin:
    def configure_domain_review(self):
        self.domain_review_enabled = self.request.get(FLAG, False)
        self._domain_lineages = {}
        self._domain_lock = threading.Lock()
        if not self.domain_review_enabled:
            return
        if not callable(getattr(self.ctx, 'create_client', None)):
            raise WorkflowBlocked('三域独审必须有真实隔离客户端，不可共享一个RPC或串行冒充并发')
        self.review_concurrency = 1
        self.content_binding = v.digest({'base': self.content_binding, 'independentReview': PROFILE})

    def _parallel_review_available(self):
        if getattr(self, 'domain_review_enabled', False):
            return callable(getattr(self.ctx, 'create_client', None))
        return super()._parallel_review_available()

    def _domain_base_schema(self, base):
        return aggregate_base_schema(base) if self.domain_review_enabled else base

    def _domain_decode_review(self, registry, wire):
        if not self.domain_review_enabled:
            return registry.decode_review(wire)
        result = deepcopy(wire)
        for section in ('checks', 'issues', 'ruleChecks'):
            for row in result[section]:
                limit = 6 if section == 'checks' else 2
                if not 1 <= len(row['references']) <= limit:
                    raise v.InvalidOutput('派生三域checks引用须完整并集1至6项，各模型issue仍为1至2项')
                row['references'] = registry.decode_references(row['references'])
        v.conform(result, v.schema('body_review'))
        return result

    def _review_task(self, draft, author_notes, feedback, cycle, saved=None):
        if not self.domain_review_enabled:
            return super()._review_task(draft, author_notes, feedback, cycle, saved)
        # One episode coordinator occupies its own executor slot but owns no
        # fourth reviewer RPC. Its three domain workers use a different pool.
        if saved is not None:
            return self.resume_pending_body(saved)
        return self.approve_body(draft, writer_session=self.AUTHOR_SESSION,
            author_notes=author_notes, feedback=feedback, cycle=cycle)

    def _repair_for_review(self, current, issues, label, *, client=None):
        if not self.domain_review_enabled:
            return super()._repair_for_review(current, issues, label, client=client)
        with self._scoped_client('domain-repair-' + uuid.uuid4().hex) as repair_client:
            try:
                return self.repair_body(current, issues, label, client=repair_client)
            finally:
                self._domain_close(repair_client)

    @staticmethod
    def _domain_close(client):
        quiet = client.close()
        if quiet is not True or isinstance(client, CodexClient) and not client.rpc.is_quiescent():
            raise RunnerError('RPC_NOT_QUIESCENT', '分域客户端尚未完全停止，不能进入修订或复审', 503)

    def _domain_spelling(self, operation):
        with self._scoped_client('domain-spelling-' + uuid.uuid4().hex) as client:
            try:
                return operation(client)
            finally:
                self._domain_close(client)

    def _domain_binding(self, draft, session, prompt, images):
        return {'profile': PROFILE, 'contentBinding': self.content_binding, 'runBinding': self.binding,
            'runId': getattr(self.ctx, 'run_id', None), 'executionId': getattr(self.ctx, 'execution_id', None),
            'runtimeFingerprint': self.runtime_identity['runtimeFingerprint'],
            'inputFingerprint': self.request['inputFingerprint'], 'jobId': self.request['jobId'],
            'model': self.request['model'], 'effort': self.request['effort'],
            'episode': draft['episode'], 'bodySha256': v.digest(draft), 'reviewSession': session,
            'promptSha256': v.digest(prompt), 'sourceIndexSha256': v.digest(source_index(prompt)),
            'authorNotesSha256': v.digest(self._note_sources.get(draft['episode'], [])),
            'providedSourceIndex': source_index(prompt),
            'images': [{'file': str(Path(path).resolve()),
                        'sha256': hashlib.sha256(Path(path).read_bytes()).hexdigest()} for path in images]}

    def _domain_transport(self, draft, round_number, prompt, base, *, session, images, spelling_completion=False, prior=None):
        # All source/body/notes remain byte-exact. Align the inherited full
        # review instructions with the three groups before adding assignment.
        prompt = scope_review_instructions(prompt)
        binding = self._domain_binding(draft, session, prompt, images)
        binding['preservedDecisionIds'] = sorted(row['id'] for row in (prior or {}).get('decisions', [])
                                                if row['status'] == 'supported')
        index = source_index(prompt)
        provided = {row['id'] for row in index if row.get('kind') == 'subtitle' and isinstance(row.get('text'), str)}
        author_notes = list(self._note_sources.get(draft['episode'], []))
        binding_sha = v.digest(binding)
        receipts, clients = {}, {}
        clients_lock = threading.Lock()
        failed = threading.Event()

        def run_group(group):
            if failed.is_set():
                raise WorkflowBlocked('同轮其他分域已失败，禁止迟发模型调用')
            group_session = session + '-domain-' + group + '-' + binding_sha[:12]
            key = 'domain-review-shard-' + v.digest({'binding': binding, 'group': group})
            cached = self.ctx.load_checkpoint(key)
            if cached is not None:
                self._domain_validate_receipt(cached, binding, group, base, draft, provided)
                return cached
            scope = 'domain-' + group + '-' + uuid.uuid4().hex
            assigned = list(GROUPS[group])
            group_prompt = ('本组指定sourceAudit域：' + json.dumps(assigned) + '\n'
                '完整三档正文、完整本集原始来源和全部作者备注均须独立核对；'
                '本组按指定域核对每字段与逐项核销全部备注，其他域由对应独立组核对，完整七域由并集合成。'
                '发现跨域事实错误仍须据原证写正文issues，不能因分工忽略错误。\n'
                + prompt + '\n当前为三个独立组之一，不能读取其他组或作者会话。'
                '完整核对summary/synopsis/content，只按本组分配域判定每字段；其他域由独立组核对。'
                '全部作者备注仍逐项核销，未解事实必须据原证报告正文issues且passed=false。'
                'sourceAudit恰好输出本组指定域，不输出其他域。检查说明简短具体；'
                'decisionLedger只记录实际需要确认的姓名和关键归属、旁白/回忆疑点或已发现冲突；'
                '不列逐句事实清单、不重述完整本集剧情、不为数量补判断。'
                '没有这类关键判断可返回空decisions；names只收判断需要的本集原证实体。'
                '已有作者supported判断仍是待核线索，若成立保留原id/claim/主体/逐字quote；'
                '发现不成立写对应issues，不以删掉判断让正文通过。'
                '每项references选择1至2直接原证。不要输出阶段报告，直接按outputSchema提交。'
                '\n本组指定sourceAudit域：' + json.dumps(assigned))
            contract = shard_schema(base, group)

            def validate(value):
                book = self.evidence()
                validate_shard(value, base=base, group=group, draft=draft, duration=self.duration(draft['episode']),
                    book=book, content_binding=self.content_binding, author_notes=author_notes)
                state = self.ctx.session(group_session)
                access = _completed_access(state, scope=scope, run_dir=self.run_dir)
                if v.digest(state.get('result')) != v.digest(value):
                    raise v.InvalidOutput('分域raw响应须来自本会话真实完成turn')
                validate_owner(value, book=book, draft=draft, access=access,
                               provided_ids=provided, run_dir=self.run_dir, session=group_session)

            with self._scoped_client(scope) as client:
                with clients_lock:
                    if failed.is_set():
                        self._domain_close(client)
                        raise WorkflowBlocked('同轮其他分域已失败，禁止迟发模型调用')
                    clients[scope] = client
                try:
                    wire = self.ask(f'第{draft["episode"]}集{group}域独审{round_number}',
                        group_prompt, contract, validate, session=group_session, images=images, client=client,
                        frame_limit=0 if spelling_completion else 4, single_attempt=spelling_completion)
                    state = self.ctx.session(group_session)
                    access = _completed_access(state, scope=scope, run_dir=self.run_dir)
                    owned = validate_owner(wire, book=self.evidence(), draft=draft, access=access,
                        provided_ids=provided, run_dir=self.run_dir, session=group_session)
                    receipt = {'classification': 'domain_review_shard', 'binding': binding,
                        'group': group, 'session': group_session, 'scope': scope,
                        'raw': deepcopy(wire), 'rawSha256': v.digest(wire), 'schemaSha256': v.digest(contract),
                        'initialPromptSha256': v.digest(group_prompt), 'access': access,
                        'ownedReferences': owned, 'quiescent': False}
                    receipt['sha256'] = v.digest(receipt)
                    self.ctx.checkpoint(key, receipt)
                finally:
                    try:
                        self._domain_close(client)
                    finally:
                        with clients_lock:
                            clients.pop(scope, None)
            receipt['quiescent'] = True
            receipt['sha256'] = v.digest({k: x for k, x in receipt.items() if k != 'sha256'})
            self.ctx.checkpoint(key, receipt)
            return receipt

        with self._domain_lock:
            with ThreadPoolExecutor(max_workers=3, thread_name_prefix='outline-domain') as executor:
                futures = {executor.submit(run_group, group): group for group in GROUPS}
                try:
                    for future in as_completed(futures):
                        receipts[futures[future]] = future.result()
                except BaseException:
                    failed.set()
                    for future in futures:
                        future.cancel()
                    # Stop only currently owned shard clients. A local timeout
                    # does not silently create a replacement while old tools
                    # survive; full run failure/stop remains the parent's gate.
                    with clients_lock:
                        active_clients = list(clients.values())
                    for client in active_clients:
                        client.cancel()
                    raise
        receipts = {group: receipts[group] for group in GROUPS}
        wire = combine({group: receipt['raw'] for group, receipt in receipts.items()},
            base=base, draft=draft, content_binding=self.content_binding, author_notes=author_notes,
            preserved_ids=binding['preservedDecisionIds'])
        lineage = {'classification': 'derived_parallel_full_review', 'binding': binding,
            'baseSchema': deepcopy(base), 'derived': deepcopy(wire), 'derivedSha256': v.digest(wire),
            'shards': list(receipts.values()), 'allClientsQuiescent': True}
        lineage['sha256'] = v.digest(lineage)
        key = 'derived-domain-review-' + v.digest({'binding': binding})
        self.ctx.checkpoint(key, lineage)
        self._domain_lineages[session] = (key, lineage)
        return wire

    def _domain_provenance(self, session, wire):
        key, lineage = self._domain_lineages[session]
        if lineage['derivedSha256'] != v.digest(wire):
            raise WorkflowBlocked('派生审查与真实三分片汇总不一致')
        return {'classification': 'derived_parallel_full_review', 'domainProfile': PROFILE,
            'derivedExtendedSha256': lineage['derivedSha256'], 'domainLineageKey': key,
            'domainLineageSha256': lineage['sha256'],
            'shardRawSha256': [row['rawSha256'] for row in lineage['shards']]}

    def _domain_validate_receipt(self, saved, binding, group, base, draft, provided):
        if (not isinstance(saved, dict) or saved.get('classification') != 'domain_review_shard'
                or saved.get('binding') != binding or saved.get('group') != group
                or saved.get('quiescent') is not True or saved.get('rawSha256') != v.digest(saved.get('raw'))
                or saved.get('sha256') != v.digest({k: x for k, x in saved.items() if k != 'sha256'})
                or saved.get('schemaSha256') != v.digest(shard_schema(base, group))):
            raise WorkflowBlocked('分域检查点与同稿/同源/协议/原始响应不一致，不能复用')
        physical = saved['access']['physicalSession']
        if (physical.get('clientScope') != saved['scope'] or not saved['scope'].startswith('domain-' + group + '-')
                or physical.get('requestedEffort') != self.request['effort']
                or physical.get('cliEffort') != cli_reasoning_effort(self.request['model'], self.request['effort'])):
            raise WorkflowBlocked('分域独立物理会话或模型强度不匹配')
        state = self.ctx.session(saved['session'])
        access = _completed_access(state, scope=saved['scope'], run_dir=self.run_dir)
        if access != saved['access'] or v.digest(state.get('result')) != saved['rawSha256']:
            raise WorkflowBlocked('分域收据缺真实会话raw/tool lineage，不能独立恢复通过')
        validate_shard(saved['raw'], base=base, group=group, draft=draft,
            duration=self.duration(draft['episode']), book=self.evidence(),
            content_binding=self.content_binding, author_notes=self._note_sources.get(draft['episode'], []))
        actual = validate_owner(saved['raw'], book=self.evidence(), draft=draft, access=access,
            provided_ids=provided, run_dir=self.run_dir, session=saved['session'])
        if actual != saved['ownedReferences']:
            raise WorkflowBlocked('原证owner/字节/id已改变，不能恢复分域结果')

    def validate_saved_audit(self, saved, body, *, session, review_sha):
        result = super().validate_saved_audit(saved, body, session=session, review_sha=review_sha)
        if not self.domain_review_enabled:
            return result
        if (saved.get('classification') != 'derived_parallel_full_review' or saved.get('domainProfile') != PROFILE
                or 'rawExtendedSha256' in saved):
            raise WorkflowBlocked('三分片派生独审不能伪装为一次模型原始返回')
        lineage = self.joint_runtime.checkpoint(saved.get('domainLineageKey'))
        if (not isinstance(lineage, dict) or lineage.get('classification') != 'derived_parallel_full_review'
                or lineage.get('sha256') != saved.get('domainLineageSha256')
                or lineage.get('sha256') != v.digest({k: x for k, x in lineage.items() if k != 'sha256'})
                or lineage.get('derivedSha256') != saved.get('derivedExtendedSha256')
                or lineage.get('derivedSha256') != v.digest(lineage.get('derived'))
                or lineage.get('allClientsQuiescent') is not True):
            raise WorkflowBlocked('派生独审缺三个真实raw响应与停止收据')
        binding = lineage['binding']
        if (binding.get('contentBinding') != self.content_binding or binding.get('runBinding') != self.binding
                or binding.get('bodySha256') != v.digest(body) or binding.get('episode') != body['episode']
                or binding.get('model') != self.request['model'] or binding.get('effort') != self.request['effort']
                or binding.get('runtimeFingerprint') != self.runtime_identity['runtimeFingerprint']
                or binding.get('inputFingerprint') != self.request['inputFingerprint']
                or binding.get('jobId') != self.request['jobId']
                or binding.get('runId') != getattr(self.ctx, 'run_id', None)
                or binding.get('authorNotesSha256') != v.digest(self._note_sources.get(body['episode'], []))):
            raise WorkflowBlocked('派生独审不得跨正文/来源/模型/强度或备注恢复')
        shards = lineage['shards']
        if [row.get('group') for row in shards] != list(GROUPS):
            raise WorkflowBlocked('派生独审必须有三组独立raw，不可部分通过')
        # Provided subtitle owners are a subset of the frozen complete index;
        # raw wire plus current evidence still validates every exact segment.
        if v.digest(binding.get('providedSourceIndex')) != binding.get('sourceIndexSha256'):
            raise WorkflowBlocked('完整提供来源索引与当轮绑定不一致')
        provided = {row['id'] for row in binding['providedSourceIndex']
                    if row.get('kind') == 'subtitle' and isinstance(row.get('text'), str)}
        for group, shard in zip(GROUPS, shards):
            self._domain_validate_receipt(shard, binding, group, lineage['baseSchema'], body, provided)
        if len({row['access']['physicalSession']['threadId'] for row in shards}) != 3:
            raise WorkflowBlocked('三组须独立物理thread，不能共享同一模型上下文')
        expected = combine({row['group']: row['raw'] for row in shards}, base=lineage['baseSchema'],
            draft=body, content_binding=self.content_binding, author_notes=self._note_sources.get(body['episode'], []),
            preserved_ids=binding['preservedDecisionIds'])
        if (v.digest(expected) != lineage['derivedSha256']
                or [row['rawSha256'] for row in shards] != saved.get('shardRawSha256')):
            raise WorkflowBlocked('派生对象不能改写三组issues、notes或核查并集')
        return result
