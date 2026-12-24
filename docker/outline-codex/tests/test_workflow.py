import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import media_tools as media
import validation as v
import workflow as w


class Context:
    def __init__(self, root):
        root = root.resolve()
        self.run_dir = root / 'work'
        self.source_root = root / 'source'
        self.run_dir.mkdir(); self.source_root.mkdir()
        template = self.source_root / 'template.xlsx'
        template.write_bytes(b'fake template, workbook parser is injected')
        self.request = {'kind': 'original', 'jobId': 'fixture-job', 'revision': 0, 'title': 'test',
                        'inputFingerprint': 'a' * 64, 'model': 'gpt-6-astra', 'effort': 'ultra',
                        'maxRepairRounds': 2, 'input': {'template': {'path': str(template), 'sha256': media.sha256(template)},
                                                       'expectedEpisodes': [1], 'videos': []}}
        self.checkpoints = {}; self.updates = []
        self.runtime_identity = {'runtimeFingerprint': 'c'*64, 'runtimeVersion': v.VERSION}

    def require_active(self): pass
    def load_checkpoint(self, key): return copy.deepcopy(self.checkpoints.get(key))
    def checkpoint(self, key, value): self.checkpoints[key] = copy.deepcopy(value)
    def update(self, progress, **values): self.updates.append((progress, copy.deepcopy(values)))


def frame_record(context):
    file = context.run_dir / 'evidence' / 'ep-1' / 'frame-0-test.jpg'
    file.parent.mkdir(parents=True, exist_ok=True); file.write_bytes(b'fixture-image')
    record = {'kind': 'frame', 'file': str(file), 'sha256': media.sha256(file), 'episode': 1,
              'timeSeconds': 0, 'videoSha256': 'b' * 64}
    media.write_json(file.with_suffix('.json'), record)
    return record


def ref(record, pointer='', quote=''):
    return {'kind': record['kind'], 'file': record['file'], 'sha256': record['sha256'], 'episode': 1,
            'timeSeconds': record.get('timeSeconds', 0), 'pointer': pointer, 'quote': quote}


class Client:
    def __init__(self, context, frame):
        self.context, self.frame = context, frame
        self.calls = []
        self.bad_review = False
        self.fail_core = False
        self.core_body_error = False
        self.always_invalid = False
        self.timeout_calls = []
        self.image_calls = []

    def ask(self, prompt, images, output_schema, session, timeout_seconds):
        self.calls.append((session, prompt))
        self.timeout_calls.append((session, timeout_seconds))
        self.image_calls.append((session, list(images)))
        kind = output_schema['properties']['kind']['const']
        if self.always_invalid: return {'invalid': True}
        if kind == 'identity_ledger':
            return {'kind': kind, 'episode': 1, 'names': [], 'scenes': [
                {'start': 0, 'end': 12, 'mode': 'present', 'speakers': [], 'references': [ref(self.frame)]}], 'unresolved': []}
        if kind == 'episode_body':
            return {'kind': kind, 'episode': 1, 'summary': '甲' * 50, 'synopsis': '乙' * 200,
                    'content': '丙' * 500, 'notes': ['author note not independently verified']}
        if kind == 'body_patch':
            return {'kind': kind, 'patches': [{'field': 'content', 'value': '丁' * 500}]}
        if kind == 'body_review':
            evidence = ref(self.frame)
            if self.bad_review:
                self.bad_review = False
                file = self.context.run_dir / 'inputs' / 'template-structure.json'
                evidence = {'kind': 'source', 'file': str(file), 'sha256': media.sha256(file), 'episode': 1,
                            'timeSeconds': 0, 'pointer': '/0/sheetName', 'quote': '原文大纲'}
            return {'kind': kind, 'passed': True, 'checks': [
                {'field': field, 'status': 'supported', 'detail': 'fixture check', 'references': [evidence]} for field in v.TARGETS],
                    'ruleChecks': [], 'issues': []}
        if kind == 'core_tables':
            return {'kind': kind, 'events': [{'id': 1, 'event': '起因与结果', 'episodes': '第1集', 'characters': '角色',
                                            'description': '按已审内容归并', 'result': '本集结果'}],
                    'characters': [{'id': 1, 'name': '角色', 'identity': '身份', 'traits': '', 'arc': '变化', 'outcome': '结局'}],
                    'notes': ['reviewed note']}
        if kind == 'core_review':
            file = self.context.run_dir / 'inputs' / 'approved-episodes.json'
            content = json.loads(file.read_text())['episodes'][0]['content']
            evidence = {'kind': 'approved', 'file': str(file), 'sha256': media.sha256(file), 'episode': 1,
                        'timeSeconds': 0, 'pointer': '/episodes/0/content', 'quote': content}
            reference_fields = output_schema['properties']['checks']['properties']['events']['properties']['references']['items']['properties']
            short_core = set(reference_fields) == {'id'}
            if short_core:
                index, _ = json.JSONDecoder().raw_decode(prompt.split('本轮核心引用编号索引：', 1)[1])
                evidence = {'id': next(row['id'] for row in index if row['kind'] == 'approved' and row['field'] == 'content')}
            checks = {field: {'status': 'supported', 'detail': 'fixture check', 'references': [evidence]}
                      for field in ('events', 'characters', 'notes')}
            issues, body_issues = [], []
            if self.fail_core:
                checks['events']['status'] = 'needs_revision'
                issues = [{'field': 'events', 'code': 'cause', 'quote': '起因与结果', 'detail': '核心事件尚未核对', 'references': [evidence], 'targets': [{'op': 'set_cell', 'table': 'events', 'rowId': 1, 'column': 'event'}]}]
            if self.core_body_error and content.startswith('丙'):
                body_ref = ref(self.frame)
                if short_core:
                    from compact_evidence import evidence_id
                    prefix = prompt.split('正文补证编号前缀：', 1)[1].split('；', 1)[0]
                    body_ref = {'id': prefix + evidence_id(self.frame)}
                body_issues = [{'episode': 1, 'field': 'content', 'code': 'attribution', 'quote': content,
                                'detail': '需重新核对发话归属', 'references': [body_ref]}]
            return {'kind': kind, 'passed': not issues and not body_issues, 'checks': checks, 'ruleChecks': [],
                    'issues': issues, 'bodyIssues': body_issues}
        raise AssertionError(kind)


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.ctx = Context(Path(self.temp.name))
        self.frame = frame_record(self.ctx)
        self.client = Client(self.ctx, self.frame)
        self.patches = [patch.object(media, 'workbook_rows', return_value=[
            {'sheetName': name, 'rowNumber': 1, 'cells': ['example']} for name in ('原文大纲', '核心事件', '核心人物')]),
            patch.object(media, 'prepare_videos', return_value={
                'sourceRoot': str(self.ctx.source_root), 'runDir': str(self.ctx.run_dir),
                'videos': [{'episode': 1, 'durationSeconds': 12, 'path': 'fixture.mp4', 'sha256': 'b' * 64}]}),
            patch.object(media, 'initial_overview', return_value={'overview': self.frame['file'], 'frames': [self.frame]})]
        for item in self.patches: item.start()

    def tearDown(self):
        for item in self.patches: item.stop()
        self.temp.cleanup()

    def test_all_body_gates_precede_core_and_notes_are_reviewed(self):
        output = w.Workflow(self.ctx, self.client).run()
        self.assertEqual('completed', output['status'])
        receipt = output['receipt']; core = receipt['coreTables']
        self.assertGreater(core['startSequence'], max(p['sequence'] for p in receipt['bodyPasses']))
        self.assertEqual(['reviewed note'], output['result']['notes'])
        self.assertNotEqual(core['authorSession'], core['reviewSession'])
        self.assertEqual(v.digest({key: output['result'][key] for key in ('events', 'characters', 'notes')}), core['resultSha256'])
        self.assertEqual([session for session, _ in self.client.calls],
                         ['identity-1', 'body-1', 'review-1-0-0', 'core-author-0', 'core-review-0-0'])

    def test_episode_descriptors_exclude_other_working_documents_but_keep_global_inputs(self):
        workflow = w.Workflow(self.ctx, self.client)
        for name in ('template-structure', 'source', 'mapping', 'replacement-rows'):
            workflow.document(name, 'rule' if name == 'replacement-rows' else 'source', {})
        for episode in (1, 2):
            workflow.document(f'identity-{episode}', 'source', {'episode': episode})
            workflow.document(f'review-body-{episode}', 'source', {'episode': episode})
        with patch.object(media, 'collect_frames', return_value=[]):
            names = {Path(item['file']).name for item in workflow.descriptors(episode=2)}
        self.assertEqual({'template-structure.json', 'source.json', 'mapping.json', 'replacement-rows.json',
                          'identity-2.json', 'review-body-2.json'}, names)
        self.assertTrue((self.ctx.run_dir / 'inputs' / 'identity-1.json').is_file())

    def test_one_frame_limit_returns_middle_frame_per_episode(self):
        workflow = w.Workflow(self.ctx, self.client)
        frames = [{'kind': 'frame', 'episode': episode, 'timeSeconds': stamp, 'file': f'{episode}-{stamp}.jpg'}
                  for episode in (1, 2) for stamp in (0, 5, 10)]
        with patch.object(media, 'collect_frames', return_value=list(reversed(frames))):
            self.assertEqual([(1, 5), (2, 5)], sorted((item['episode'], item['timeSeconds'])
                             for item in workflow.descriptors(frame_limit=1)))
            self.assertEqual([frames[4]], workflow.descriptors(episode=2, frame_limit=1))

    def test_identity_history_preserves_all_confirmed_names_and_full_ledger(self):
        workflow = w.Workflow(self.ctx, self.client)
        ledger = {}
        for episode in range(1, 5):
            ledger[str(episode)] = {'episode': episode, 'names': [
                {'name': f'人物全名{episode}', 'aliases': [f'别名{episode}'], 'status': 'confirmed',
                 'description': f'身份{episode}', 'references': [{'file': f'actual-{episode}'}]},
                {'name': '云绮', 'aliases': ['绮儿', f'称呼{episode}'], 'status': 'confirmed',
                 'description': f'已核身份{episode}', 'references': []},
                {'name': f'未知角色{episode}', 'aliases': [], 'status': 'unresolved',
                 'description': '尚未核实', 'references': []}],
                'scenes': [{'start': 0, 'end': 10, 'mode': 'flashback', 'speakers': [f'人物全名{episode}'],
                            'references': [{'file': f'scene-{episode}'}]}], 'unresolved': [f'归属疑点{episode}']}
        # A shared alias is not proof of a shared identity.
        ledger['4']['names'][0]['aliases'].append('绮儿')
        original = copy.deepcopy(ledger)
        index = workflow.identity_history(ledger, 5)
        names = {row['name']: row for row in index['names']}
        self.assertEqual({'云绮', '人物全名1', '人物全名2', '人物全名3', '人物全名4'}, set(names))
        self.assertEqual(['绮儿', '称呼1', '称呼2', '称呼3', '称呼4'], names['云绮']['aliases'])
        self.assertEqual('已核身份4', names['云绮']['description'])
        self.assertEqual([3, 4], [row['episode'] for row in index['recentEpisodes']])
        self.assertEqual(['归属疑点4'], index['recentEpisodes'][-1]['unresolved'])
        self.assertNotIn('references', index['recentEpisodes'][0]['scenes'][0])
        self.assertEqual(original, ledger)
        self.assertEqual(original, json.loads(Path(index['ledgerFile']).read_text()))
        self.assertEqual(media.sha256(Path(index['ledgerFile'])), index['ledgerSha256'])

    def test_body_and_independent_review_receive_exact_subtitle_index_and_review_overview(self):
        subtitle_path = self.ctx.run_dir / 'evidence' / 'ep-1' / 'subtitle-fixture.json'
        text = '二狗反驳汐汐，这句话保留原始字幕索引。'
        media.write_json(subtitle_path, {'episode': 1, 'videoSha256': 'b' * 64, 'segments': [
            {'start': 0, 'end': 1, 'text': ''}, {'start': 1, 'end': 2, 'text': text}]})
        overview = subtitle_path.parent / 'overview.jpg'
        overview.write_bytes(b'fixture-overview')
        output = w.Workflow(self.ctx, self.client).run()
        self.assertEqual('completed', output['status'], output['issues'])
        for session, prompt in self.client.calls:
            if session == 'body-1' or session.startswith('review-1-'):
                marker = '\n本集带来源的字幕索引'
                self.assertIn(marker, prompt)
                indexed = json.JSONDecoder().raw_decode(prompt.split(marker, 1)[1].split('：', 1)[1])[0]
                self.assertEqual([{'index': 1, 'start': 1, 'end': 2, 'text': text}], indexed[0]['segments'])
                self.assertEqual(media.sha256(subtitle_path), indexed[0]['sha256'])
                self.assertTrue(indexed[0]['complete'])
        review_images = dict(self.client.image_calls)['review-1-0-0']
        self.assertEqual([str(overview), self.frame['file']], review_images)

    def test_truncated_subtitle_index_is_explicit_and_retains_real_segment_indices(self):
        workflow = w.Workflow(self.ctx, self.client)
        rows = [{'start': number, 'end': number + 1, 'text': f'台词{number}'} for number in range(300)]
        workflow.docs = [{'kind': 'subtitle', 'episode': 1, 'file': 'validated-subtitles.json',
                          'sha256': 'f' * 64, 'data': {'segments': rows}}]
        indexed = workflow.subtitle_index(1)
        self.assertFalse(indexed[0]['complete'])
        self.assertEqual(list(range(120)) + list(range(180, 300)),
                         [row['index'] for row in indexed[0]['segments']])

    def test_identity_prefetch_timeout_is_bounded(self):
        manifest = {
            'sourceRoot': str(self.ctx.source_root), 'runDir': str(self.ctx.run_dir),
            'videos': [{'episode': 1, 'durationSeconds': 12, 'hasAudio': True,
                        'path': 'fixture.mp4', 'sha256': 'b' * 64}]
        }
        with patch.object(media, 'prepare_videos', return_value=manifest), \
             patch.object(media, 'transcribe_segment', side_effect=TimeoutError('slow')) as transcribe:
            output = w.Workflow(self.ctx, self.client).run()
        self.assertEqual('completed', output['status'], output['issues'])
        self.assertEqual(90, transcribe.call_args.kwargs['asr_timeout'])

    def test_source_only_original_review_gets_one_program_correction(self):
        self.client.bad_review = True
        output = w.Workflow(self.ctx, self.client).run()
        self.assertEqual('completed', output['status'])
        reviews = [prompt for session, prompt in self.client.calls if session.startswith('review-')]
        self.assertEqual(2, len(reviews))
        self.assertIn('程序校验未通过', reviews[-1])

    def test_author_uncertainty_survives_body_normalization_and_is_reviewed_after_repair(self):
        note = '关键动作的发起者尚未确认；前阶段记录补帧额度耗尽。'
        original_ask = self.client.ask
        received_notes = []

        def response(prompt, images, output_schema, session, timeout_seconds):
            result = original_ask(prompt, images, output_schema, session, timeout_seconds)
            if result['kind'] == 'episode_body':
                result['notes'] = [note]
            elif result['kind'] == 'body_review':
                marker = '\n作者待核问题（未经核实，只是检索线索；不属于事实、可引用证据或当前工具预算凭证）：'
                received_notes.append(json.JSONDecoder().raw_decode(prompt.split(marker)[1])[0])
                draft = json.JSONDecoder().raw_decode(prompt.split('\n当前待审稿：')[1])[0]
                content_check = next(check for check in result['checks'] if check['field'] == 'content')
                if draft['content'].startswith('丙'):
                    result['passed'] = False
                    result['issues'] = [{'field': 'content', 'code': 'missing', 'quote': '',
                                         'detail': '原画面显示关键动作的发起者，正文遗漏该因果',
                                         'references': [ref(self.frame)]}]
                    content_check.update(status='needs_revision', detail='已回查原画面，需补关键动作')
                else:
                    content_check['detail'] = '作者疑点已由原画面澄清，当前正文正确，关闭旧备注'
            return result

        with patch.object(self.client, 'ask', side_effect=response):
            output = w.Workflow(self.ctx, self.client).run()
        self.assertEqual('completed', output['status'], output['issues'])
        self.assertEqual([[note], [note]], received_notes)
        self.assertEqual('丁' * 500, output['result']['episodes'][0]['content'])
        self.assertNotIn('notes', output['result']['episodes'][0])
        sessions = [session for session, _ in self.client.calls]
        self.assertEqual(['repair-1-0-1'], [session for session in sessions if session.startswith('repair-')])
        self.assertTrue(any(progress.startswith('自动修订第1集') for progress, _ in self.ctx.updates))
        prompts = dict(self.client.calls)
        self.assertIn('当前阶段明确获得新增4帧额度', prompts['review-1-0-0'])
        self.assertIn('不写已用多少次工具', prompts['identity-1'])

    def test_author_note_cannot_be_cited_as_original_video_evidence(self):
        workflow = w.Workflow(self.ctx, self.client)
        note = '作者认为该动作已经发生，但尚未核实。'
        document = workflow.document('author-notes', 'source', {'notes': [note]})
        original_ask = self.client.ask

        def response(prompt, images, output_schema, session, timeout_seconds):
            result = original_ask(prompt, images, output_schema, session, timeout_seconds)
            if result['kind'] == 'episode_body':
                result['notes'] = [note]
            if result['kind'] == 'body_review':
                for check in result['checks']:
                    check['references'] = [{'kind': 'source', 'file': document['file'], 'sha256': document['sha256'],
                                            'episode': 1, 'timeSeconds': 0, 'pointer': '/notes/0', 'quote': note}]
            return result

        with patch.object(self.client, 'ask', side_effect=response):
            output = workflow.run()
        self.assertEqual('needs_review', output['status'])
        self.assertFalse(output['receipt']['passed'])
        self.assertEqual(2, sum(session.startswith('review-') for session, _ in self.client.calls))
        self.assertTrue(any('不属于当前阶段的材料' in issue for issue in output['issues']))
        self.assertFalse(any(session.startswith('core-') for session, _ in self.client.calls))

    def test_resolved_author_note_does_not_force_rewrite_when_counts_are_in_range(self):
        original_ask = self.client.ask

        def response(prompt, images, output_schema, session, timeout_seconds):
            result = original_ask(prompt, images, output_schema, session, timeout_seconds)
            if result['kind'] == 'episode_body':
                result.update(summary='甲' * 45, synopsis='乙' * 180, content='丙' * 450,
                              notes=['人物称呼需核对；未核查时暂不认定其真实姓名。'])
            elif result['kind'] == 'body_review':
                self.assertIn('人物称呼需核对', prompt)
                self.assertIn('已在允许区间内，不为凑目标整数字数反复改写', prompt)
                for check in result['checks']:
                    check['detail'] = '已用原画面核实称呼，当前稿正确且字数在允许区间，关闭作者疑点'
            return result

        with patch.object(self.client, 'ask', side_effect=response):
            output = w.Workflow(self.ctx, self.client).run()
        self.assertEqual('completed', output['status'], output['issues'])
        self.assertEqual({'summary': 45, 'synopsis': 180, 'content': 450}, output['receipt']['bodyPasses'][0]['counts'])
        self.assertFalse(any(session.startswith('repair-') for session, _ in self.client.calls))

    def test_preview_replaces_same_episode_during_core_repair_and_sorts_rows(self):
        workflow = w.Workflow(self.ctx, self.client)
        workflow.approved = [{'episode': 3, 'content': '第三集'}, {'episode': 1, 'content': '第一集旧稿'}]
        updated = {'episode': 1, 'content': '第一集修订稿'}
        self.assertEqual([updated, workflow.approved[0]], workflow.preview(updated)['episodes'])
        self.assertEqual('第一集旧稿', workflow.approved[1]['content'])
        added = {'episode': 2, 'content': '第二集待审稿'}
        self.assertEqual([1, 2, 3], [row['episode'] for row in workflow.preview(added)['episodes']])

    def test_unresolved_cause_is_carried_into_each_review_and_requires_second_repair(self):
        original_ask = self.client.ask
        prior_issues = []
        reported_issues = []
        repairs = []
        detail = '前因动作尚未交代，只补入人物状态不能解释后续反应。'
        marker = '\n前轮待核销问题（历史审查定位，不能代替本轮原始证据）：'

        def response(prompt, images, output_schema, session, timeout_seconds):
            result = original_ask(prompt, images, output_schema, session, timeout_seconds)
            if result['kind'] == 'body_patch':
                repairs.append(session)
                # Both attempts change the text; only the second resolves the
                # original causal problem according to independent evidence.
                result['patches'][0]['value'] = ('丁' if len(repairs) == 1 else '戊') * 500
            elif result['kind'] == 'body_review':
                prior_issues.append(json.JSONDecoder().raw_decode(prompt.split(marker)[1])[0] if marker in prompt else [])
                draft = json.JSONDecoder().raw_decode(prompt.split('\n当前待审稿：')[1])[0]
                content_check = next(check for check in result['checks'] if check['field'] == 'content')
                if not draft['content'].startswith('戊'):
                    issue = {'field': 'content', 'code': 'cause', 'quote': draft['content'][0],
                             'detail': detail, 'references': [ref(self.frame)]}
                    reported_issues.append(copy.deepcopy(issue))
                    result.update(passed=False, issues=[issue])
                    content_check.update(status='needs_revision', detail='原始画面中的前因动作仍被遗漏')
                else:
                    content_check['detail'] = '已回查原始画面，前因动作和反应均已交代，旧问题已解决'
            return result

        with patch.object(self.client, 'ask', side_effect=response):
            output = w.Workflow(self.ctx, self.client).run()
        self.assertEqual('completed', output['status'], output['issues'])
        self.assertEqual([[], [reported_issues[0]], [reported_issues[1]]], prior_issues)
        self.assertEqual(['repair-1-0-1', 'repair-1-0-2'], repairs)
        self.assertEqual('戊' * 500, output['result']['episodes'][0]['content'])
        prompts = dict(self.client.calls)
        self.assertNotIn(marker, prompts['review-1-0-0'])
        self.assertIn('不能仅因正文改字、补入人物状态', prompts['review-1-0-1'])
        self.assertIn(detail, prompts['review-1-0-2'])

    def test_core_discovery_repairs_one_body_and_invalidates_core_dependency(self):
        self.client.core_body_error = True
        output = w.Workflow(self.ctx, self.client).run()
        self.assertEqual('completed', output['status'])
        self.assertEqual('丁' * 500, output['result']['episodes'][0]['content'])
        sessions = [session for session, _ in self.client.calls]
        self.assertEqual(1, sessions.count('identity-1'))
        self.assertEqual(1, sessions.count('body-1'))
        self.assertIn('corebody-1-1', sessions)
        self.assertIn('core-author-1', sessions)
        core_repair_review = dict(self.client.calls)['review-1-1-0']
        self.assertIn('前轮待核销问题', core_repair_review)
        self.assertIn('需重新核对发话归属', core_repair_review)
        self.assertGreater(output['receipt']['coreTables']['startSequence'], output['receipt']['bodyPasses'][0]['sequence'])

    def test_core_retry_reuses_approved_bodies_without_identifying_video(self):
        self.ctx.request['maxRepairRounds'] = 0
        self.client.fail_core = True
        self.assertEqual('needs_review', w.Workflow(self.ctx, self.client).run()['status'])
        self.ctx.request['revision'] = 1
        self.client.fail_core = False; self.client.calls.clear()
        output = w.Workflow(self.ctx, self.client).run()
        self.assertEqual('completed', output['status'])
        self.assertEqual(['core-author-0', 'core-review-0-0'], [session for session, _ in self.client.calls])

    def test_invalid_schema_is_bounded_and_never_released(self):
        self.client.always_invalid = True
        output = w.Workflow(self.ctx, self.client).run()
        self.assertEqual('needs_review', output['status'])
        self.assertFalse(output['receipt']['passed'])
        self.assertEqual(2, len(self.client.calls))
        self.assertFalse((self.ctx.run_dir / 'result.json').exists())

    def test_model_budget_is_enforced(self):
        self.ctx.request['maxModelCalls'] = 2
        output = w.Workflow(self.ctx, self.client).run()
        self.assertEqual('needs_review', output['status'])
        self.assertEqual(2, len(self.client.calls))

    def test_each_model_stage_has_its_own_timeout_inside_total_budget(self):
        self.ctx.request['stageTimeoutSeconds'] = 120
        self.ctx.request['budgetSeconds'] = 600
        output = w.Workflow(self.ctx, self.client).run()
        self.assertEqual('completed', output['status'])
        self.assertTrue(self.client.timeout_calls)
        self.assertTrue(all(0 < timeout <= 120 for _, timeout in self.client.timeout_calls))

    def test_stage_timeout_cannot_bypass_runner_upper_bound(self):
        self.ctx.request['stageTimeoutSeconds'] = 901
        with self.assertRaises(ValueError):
            w.Workflow(self.ctx, self.client)

    def test_template_hash_changes_block_execution(self):
        Path(self.ctx.request['input']['template']['path']).write_bytes(b'changed')
        self.assertEqual('needs_review', w.Workflow(self.ctx, self.client).run()['status'])
        self.assertFalse(self.client.calls)


class ValidationTests(unittest.TestCase):
    def test_subtitle_segment_pointer_is_canonicalized_without_relaxing_quote_check(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'subtitle.json'
            data = {'segments': [{'start': 1.0, 'end': 2.0, 'text': '汐汐已经四岁了'}]}
            path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
            ref = {'kind': 'subtitle', 'file': str(path), 'sha256': media.sha256(path),
                   'episode': 1, 'timeSeconds': 1.5, 'pointer': '/segments/0', 'quote': '汐汐已经四岁了'}
            book = v.EvidenceBook([{'kind': 'subtitle', 'file': str(path), 'sha256': media.sha256(path),
                                    'episode': 1, 'data': data}], [])
            self.assertEqual({'subtitle'}, book.references([ref], episode=1, allowed={'subtitle'}))
            self.assertEqual('/segments/0/text', ref['pointer'])

    def test_identity_subtitle_compact_segment_pointer_is_canonicalized(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'subtitle.json'
            data = {'segments': [{'start': 1.0, 'end': 2.0, 'text': '我叫姜月初'}]}
            path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
            document = {'kind': 'subtitle', 'file': str(path), 'sha256': media.sha256(path),
                        'episode': 1, 'data': data}
            book = v.EvidenceBook([document], [])
            ref = {'kind': 'subtitle', 'file': str(path), 'sha256': document['sha256'],
                   'episode': 1, 'timeSeconds': 1.5, 'pointer': 'segment:0', 'quote': '我叫姜月初'}
            with self.assertRaises(v.InvalidOutput):
                book.references([copy.deepcopy(ref)], episode=1, allowed={'subtitle'})
            book.references([ref], episode=1, allowed={'subtitle'}, repair_subtitle_quote=True)
            self.assertEqual('/segments/0/text', ref['pointer'])

    def test_identity_compact_segment_pointer_rejects_unpaired_brackets(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'subtitle.json'
            data = {'segments': [{'start': 1.0, 'end': 2.0, 'text': '真实字幕'}]}
            path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
            document = {'kind': 'subtitle', 'file': str(path), 'sha256': media.sha256(path),
                        'episode': 1, 'data': data}
            book = v.EvidenceBook([document], [])
            for pointer in ('segment[0', 'segments[0', 'segment:0]', 'segments:0]', 'segment[0]/text'):
                reference = {'kind': 'subtitle', 'file': str(path), 'sha256': document['sha256'],
                             'episode': 1, 'timeSeconds': 1.5, 'pointer': pointer, 'quote': '真实字幕'}
                with self.subTest(pointer=pointer), self.assertRaises(v.InvalidOutput):
                    book.references([reference], episode=1, allowed={'subtitle'}, repair_subtitle_quote=True)

    def test_identity_subtitle_bracket_segment_pointer_is_canonicalized(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'subtitle.json'
            data = {'segments': [{'start': 1.0, 'end': 2.0, 'text': '我叫姜月初'}]}
            path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
            document = {'kind': 'subtitle', 'file': str(path), 'sha256': media.sha256(path),
                        'episode': 1, 'data': data}
            book = v.EvidenceBook([document], [])
            ref = {'kind': 'subtitle', 'file': str(path), 'sha256': document['sha256'],
                   'episode': 1, 'timeSeconds': 1.5, 'pointer': 'segment[0]', 'quote': '我叫姜月初'}
            with self.assertRaises(v.InvalidOutput):
                book.references([copy.deepcopy(ref)], episode=1, allowed={'subtitle'})
            book.references([ref], episode=1, allowed={'subtitle'}, repair_subtitle_quote=True)
            self.assertEqual('/segments/0/text', ref['pointer'])

    def test_identity_subtitle_empty_pointer_uses_unique_nonempty_quote(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'subtitle.json'
            data = {'segments': [
                {'start': 0.0, 'end': 1.0, 'text': ''},
                {'start': 1.0, 'end': 2.0, 'text': '唯一真实字幕'},
            ]}
            path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
            document = {'kind': 'subtitle', 'file': str(path), 'sha256': media.sha256(path),
                        'episode': 1, 'data': data}
            book = v.EvidenceBook([document], [])
            ref = {'kind': 'subtitle', 'file': str(path), 'sha256': document['sha256'],
                   'episode': 1, 'timeSeconds': 1.5, 'pointer': '/segments/0/text',
                   'quote': '唯一真实字幕'}
            book.references([ref], episode=1, allowed={'subtitle'}, repair_subtitle_quote=True)
            self.assertEqual('/segments/1/text', ref['pointer'])
            self.assertEqual('唯一真实字幕', ref['quote'])

    def test_identity_subtitle_empty_pointer_requires_unique_quote(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'subtitle.json'
            data = {'segments': [
                {'start': 0.0, 'end': 1.0, 'text': ''},
                {'start': 1.0, 'end': 2.0, 'text': '重复字幕'},
                {'start': 2.0, 'end': 3.0, 'text': '重复字幕'},
            ]}
            path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
            document = {'kind': 'subtitle', 'file': str(path), 'sha256': media.sha256(path),
                        'episode': 1, 'data': data}
            book = v.EvidenceBook([document], [])
            for quote in ('重复字幕', '不存在的字幕'):
                ref = {'kind': 'subtitle', 'file': str(path), 'sha256': document['sha256'],
                       'episode': 1, 'timeSeconds': 1.5, 'pointer': '/segments/0/text',
                       'quote': quote}
                with self.subTest(quote=quote), self.assertRaises(v.InvalidOutput):
                    book.references([ref], episode=1, allowed={'subtitle'}, repair_subtitle_quote=True)
            invalid_pointer = {'kind': 'subtitle', 'file': str(path), 'sha256': document['sha256'],
                               'episode': 1, 'timeSeconds': 1.5, 'pointer': 'segment:99',
                               'quote': '重复字幕'}
            with self.assertRaises(v.InvalidOutput):
                book.references([invalid_pointer], episode=1, allowed={'subtitle'}, repair_subtitle_quote=True)

    def test_identity_subtitle_quote_is_canonicalized_from_accurate_pointer(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'subtitle.json'
            data = {'segments': [{'start': 0.0, 'end': 1.0, 'text': '姜月初已经四岁了'}]}
            path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
            document = {'kind': 'subtitle', 'file': str(path), 'sha256': media.sha256(path),
                        'episode': 1, 'data': data}
            book = v.EvidenceBook([document], [])
            reference = {'kind': 'subtitle', 'file': str(path), 'sha256': document['sha256'],
                         'episode': 1, 'timeSeconds': 0.5, 'pointer': '/segments/0/text',
                         'quote': '江月初已经四岁了'}
            ledger = {'kind': 'identity_ledger', 'episode': 1, 'names': [
                          {'name': '姜月初', 'aliases': [], 'status': 'confirmed', 'description': '',
                           'references': [copy.deepcopy(reference)]}],
                      'scenes': [{'start': 0.0, 'end': 1.0, 'mode': 'present', 'speakers': ['姜月初'],
                                  'references': [copy.deepcopy(reference)]}],
                      'unresolved': []}
            checked = v.identity(ledger, 1, 1.0, book)
            self.assertEqual('姜月初已经四岁了', checked['names'][0]['references'][0]['quote'])
            self.assertEqual('姜月初已经四岁了', checked['scenes'][0]['references'][0]['quote'])
            batched = v.identity_batch({'kind': 'identity_ledger_batch', 'episodes': [ledger]},
                                       [1], {1: 1.0}, book)
            self.assertEqual('姜月初已经四岁了', batched['episodes'][0]['names'][0]['references'][0]['quote'])
            strict_reference = copy.deepcopy(reference)
            with self.assertRaises(v.InvalidOutput):
                book.references([strict_reference], episode=1, allowed={'subtitle'})

    def test_identity_subtitle_empty_quote_is_canonicalized_from_accurate_pointer(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'subtitle.json'
            data = {'segments': [{'start': 0.0, 'end': 1.0, 'text': '我叫姜月初'}]}
            path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
            document = {'kind': 'subtitle', 'file': str(path), 'sha256': media.sha256(path),
                        'episode': 1, 'data': data}
            book = v.EvidenceBook([document], [])
            reference = {'kind': 'subtitle', 'file': str(path), 'sha256': document['sha256'],
                         'episode': 1, 'timeSeconds': 0.5, 'pointer': '/segments/0/text',
                         'quote': ''}
            book.references([reference], episode=1, allowed={'subtitle'}, repair_subtitle_quote=True)
            self.assertEqual('我叫姜月初', reference['quote'])
            strict_reference = copy.deepcopy(reference)
            strict_reference['quote'] = ''
            with self.assertRaises(v.InvalidOutput):
                book.references([strict_reference], episode=1, allowed={'subtitle'})

    def test_identity_frame_metadata_is_canonicalized_but_unknown_frames_still_fail(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'frame.jpg'
            path.write_bytes(b'identity-frame')
            frame = {'kind': 'frame', 'file': str(path), 'sha256': media.sha256(path),
                     'episode': 1, 'timeSeconds': 12.5}
            book = v.EvidenceBook([], [frame])
            ref = {**frame, 'timeSeconds': 10.0, 'pointer': '/fake/text', 'quote': '伪造画面引文'}
            self.assertEqual({'frame'}, book.references([ref], episode=1, allowed={'frame'},
                                                         repair_frame_metadata=True))
            self.assertEqual(12.5, ref['timeSeconds'])
            self.assertEqual('', ref['pointer'])
            self.assertEqual('', ref['quote'])
            unknown = {**ref, 'file': str(Path(temp) / 'missing.jpg')}
            with self.assertRaises(v.InvalidOutput):
                book.references([unknown], episode=1, allowed={'frame'}, repair_frame_metadata=True)

    def test_identity_cross_episode_references_are_quarantined_as_unresolved(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            first = root / 'ep1.jpg'; first.write_bytes(b'ep1')
            second = root / 'ep2.jpg'; second.write_bytes(b'ep2')
            frame1 = {'kind': 'frame', 'file': str(first), 'sha256': media.sha256(first),
                      'episode': 1, 'timeSeconds': 0.5}
            frame2 = {'kind': 'frame', 'file': str(second), 'sha256': media.sha256(second),
                      'episode': 2, 'timeSeconds': 0.5}
            book = v.EvidenceBook([], [frame1, frame2])
            value = {'kind': 'identity_ledger', 'episode': 1,
                     'names': [{'name': '跨集误认', 'aliases': [], 'status': 'confirmed',
                                'description': '', 'references': [{**frame2, 'pointer': '', 'quote': ''}]}],
                     'scenes': [{'start': 0, 'end': 1, 'mode': 'present', 'speakers': ['跨集误认'],
                                 'references': [{**frame2, 'pointer': '', 'quote': ''}]}],
                     'unresolved': []}
            checked = v.identity(value, 1, 1, book)
            self.assertEqual('unresolved', checked['names'][0]['status'])
            self.assertEqual([], checked['scenes'][0]['speakers'])
            self.assertTrue(checked['unresolved'])
            self.assertEqual(1, checked['names'][0]['references'][0]['episode'])

    def test_replacement_source_and_rule_quotes_are_canonicalized_from_exact_strings(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source_path = root / 'source.json'
            source_data = {'episodes': [{'episode': 1, 'summary': '原文摘要正文'}]}
            source_path.write_text(json.dumps(source_data, ensure_ascii=False), encoding='utf-8')
            source = {'kind': 'source', 'file': str(source_path), 'sha256': media.sha256(source_path),
                      'episode': 1, 'timeSeconds': 0, 'pointer': '/episodes/0/summary', 'quote': '模型改述'}
            rule_path = root / 'replacement-rows.json'
            rule_data = [{'sheetName': '规则', 'rowNumber': 7, 'cells': ['替换行为正文']}]
            rule_path.write_text(json.dumps(rule_data, ensure_ascii=False), encoding='utf-8')
            rule = {'kind': 'rule', 'file': str(rule_path), 'sha256': media.sha256(rule_path),
                    'episode': 1, 'timeSeconds': 0, 'pointer': '/0/cells/0', 'quote': ''}
            book = v.EvidenceBook([{'kind': 'source', 'file': str(source_path),
                                    'sha256': source['sha256'], 'episode': 1, 'data': source_data},
                                   {'kind': 'rule', 'file': str(rule_path),
                                    'sha256': rule['sha256'], 'episode': 1, 'data': rule_data}], [])
            self.assertEqual({'source', 'rule'}, book.references([source, rule], episode=1,
                                                                   allowed={'source', 'rule'}))
            self.assertEqual('原文摘要正文', source['quote'])
            self.assertEqual('替换行为正文', rule['quote'])

    def test_replacement_text_reference_repairs_unique_pointer_from_exact_quote(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / 'source.json'
            data = {'episodes': [{'episode': 9, 'content': '唯一可核实的原文片段'}]}
            path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
            ref = {'kind': 'source', 'file': str(path), 'sha256': media.sha256(path),
                   'episode': 9, 'timeSeconds': 0, 'pointer': '/episodes/8/content',
                   'quote': '唯一可核实的原文片段'}
            book = v.EvidenceBook([{'kind': 'source', 'file': str(path),
                                    'sha256': ref['sha256'], 'episode': 9, 'data': data}], [])
            self.assertEqual({'source'}, book.references([ref], episode=9, allowed={'source'},
                                                          repair_text_metadata=True))
            self.assertEqual('/episodes/0/content', ref['pointer'])
            self.assertEqual('唯一可核实的原文片段', ref['quote'])

    def test_replacement_bad_pointer_and_cross_row_rule_reference_still_fail(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            rule_path = root / 'replacement-rows.json'
            rule_data = [{'sheetName': '规则', 'rowNumber': 7, 'cells': ['第一行']},
                         {'sheetName': '规则', 'rowNumber': 8, 'cells': ['第二行']}]
            rule_path.write_text(json.dumps(rule_data, ensure_ascii=False), encoding='utf-8')
            rule_doc = {'kind': 'rule', 'file': str(rule_path), 'sha256': media.sha256(rule_path),
                        'episode': 1, 'data': rule_data}
            book = v.EvidenceBook([rule_doc], [])
            bad_pointer = {'kind': 'rule', 'file': str(rule_path), 'sha256': rule_doc['sha256'],
                           'episode': 1, 'timeSeconds': 0, 'pointer': '/0/missing', 'quote': '错误'}
            with self.assertRaises(v.InvalidOutput):
                book.references([bad_pointer], episode=1, allowed={'rule'})

            source_path = root / 'source.json'
            source_data = {'episodes': [{'episode': 1, 'summary': '摘要'}]}
            source_path.write_text(json.dumps(source_data, ensure_ascii=False), encoding='utf-8')
            source_doc = {'kind': 'source', 'file': str(source_path), 'sha256': media.sha256(source_path),
                          'episode': 1, 'data': source_data}
            source_ref = {'kind': 'source', 'file': str(source_path), 'sha256': source_doc['sha256'],
                          'episode': 1, 'timeSeconds': 0, 'pointer': '/episodes/0/summary', 'quote': '摘要'}
            row_ref = {'kind': 'rule', 'file': str(rule_path), 'sha256': rule_doc['sha256'],
                       'episode': 1, 'timeSeconds': 0, 'pointer': '/1/cells/0', 'quote': '第二行'}
            checks = [{'field': field, 'status': 'supported', 'detail': '已核对',
                       'references': [source_ref]} for field in v.TARGETS]
            value = {'kind': 'body_review', 'passed': True, 'checks': checks,
                     'ruleChecks': [{'sheetName': '规则', 'rowNumber': 7, 'status': 'supported',
                                     'detail': '已核对', 'references': [row_ref]}], 'issues': []}
            draft = {'summary': '甲' * 50, 'synopsis': '乙' * 200, 'content': '丙' * 500}
            full_book = v.EvidenceBook([source_doc, rule_doc], [])
            with self.assertRaises(v.InvalidOutput):
                v.review(value, draft, full_book, episode=1, kind='body_review', original=False,
                         required_rules=[{'sheetName': '规则', 'rowNumber': 7}])

    def test_unicode_count_excludes_spacing_and_punctuation(self):
        self.assertEqual(6, v.count('甲乙， A2 ３四。🙂'))
        self.assertFalse(v.length_issues({'summary': '甲'*45, 'synopsis': '甲'*220, 'content': '甲'*450}, 10))

    def test_mapping_preserves_conflict_and_never_guesses_episode_numbers(self):
        rows = [{'sheetName': 'Sheet1', 'rowNumber': 7, 'cells': ['只需要7集内容']}]
        mapping = {'kind': 'mapping', 'rows': [{'sheetName': 'Sheet1', 'rowNumber': 7, 'type': 'rule',
                   'confidence': 'ambiguous', 'episodes': [9,10], 'reason': '要求七集，但情节在原九至十集'}], 'notes': []}
        with self.assertRaises(v.InvalidOutput): v.mapping(mapping, rows, list(range(1,11)))

    def test_core_disallows_unselected_episode_ranges(self):
        with self.assertRaises(v.InvalidOutput): v.event_episodes('1-7', [1,2,3,4,5,6])
        self.assertEqual([1,2,5], v.event_episodes('第1至2集、第5集', [1,2,5]))


class MediaTests(unittest.TestCase):
    def test_model_turn_frame_budget_reuses_existing_and_rejects_new_frames(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); source = root / 'source'; source.mkdir(); work = root / 'work'; work.mkdir()
            video = source / 'ep.mp4'; video.write_bytes(b'video'); stat = video.stat()
            manifest = {'sourceRoot': str(source), 'runDir': str(work), 'videos': [
                {'episode': 1, 'path': str(video), 'durationSeconds': 20, 'sha256': media.sha256(video),
                 'sourceStat': [stat.st_size, stat.st_mtime_ns]}]}
            media.begin_frame_budget(work, 'review-1', limit=2)

            def fake_ffmpeg(argv, check):
                Path(argv[-1]).write_bytes(b'fixture-image')
                return b''

            with patch.object(media, 'run_process', side_effect=fake_ffmpeg) as run:
                first = media.extract_frame(manifest, 1, 1, lambda: None)
                # The deterministic path is already present, so a repeated
                # citation does not consume another slot.
                media.extract_frame(manifest, 1, 1, lambda: None)
                media.extract_frame(manifest, 1, 2, lambda: None)
                with self.assertRaisesRegex(ValueError, '补帧已达到上限'):
                    media.extract_frame(manifest, 1, 3, lambda: None)
                self.assertEqual(2, run.call_count)
            media.end_frame_budget(work, 'review-1')
            self.assertFalse((work / media.FRAME_BUDGET_FILE).exists())
            self.assertTrue(Path(first['file']).is_file())

    def test_cancellation_terminates_owned_tool_process(self):
        class Cancelled(Exception): pass
        processes = []
        popen = media.subprocess.Popen
        def capture(*args, **kwargs):
            process = popen(*args, **kwargs); processes.append(process); return process
        def cancelled(): raise Cancelled()
        with patch.object(media.subprocess, 'Popen', side_effect=capture):
            with self.assertRaises(Cancelled):
                media.run_process([sys.executable, '-c', 'import time; time.sleep(30)'], cancelled)
        self.assertTrue(processes)
        self.assertIsNotNone(processes[0].poll())

    def test_broker_rejects_model_changed_video_path(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve(); source = root/'source'; source.mkdir(); work = root/'work'; work.mkdir()
            video = source/'ep.mp4'; video.write_bytes(b'video'); other = source/'unrelated.mp4'; other.write_bytes(b'other')
            stat = video.stat()
            item = {'episode': 1, 'path': str(video), 'sha256': media.sha256(video), 'sourceStat': [stat.st_size, stat.st_mtime_ns]}
            request = {'input': {'videos': [item]}}
            manifest = {'sourceRoot': '/', 'runDir': '/', 'videos': [item]}
            trusted = media.trusted_manifest(manifest, request, source, work)
            self.assertEqual(str(source), trusted['sourceRoot']); self.assertEqual(str(work), trusted['runDir'])
            manifest['videos'] = [{**item, 'path': str(other)}]
            with self.assertRaises(ValueError): media.trusted_manifest(manifest, request, source, work)

    def test_only_actual_video_suffixes_are_included(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); video = root / '01.mp4'; video.write_bytes(b'video')
            request = {'input': {'videos': [{'episode': 1, 'path': video.name, 'sha256': media.sha256(video)},
                                           {'episode': 2, 'path': 'notes.docx'}, {'episode': 3, 'path': 'cover.jpg'}]}}
            with patch.object(media, 'probe_video', return_value={'durationSeconds': 2}):
                manifest = media.prepare_videos(request, root, root/'work', lambda: None)
            self.assertEqual([1], [item['episode'] for item in manifest['videos']])

    def test_path_cannot_escape_source_root(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(ValueError): media.safe_path('../other.mp4', Path(temp), exists=False)

    def test_asr_uses_real_multipart_route(self):
        with tempfile.TemporaryDirectory() as temp:
            audio = Path(temp) / 'audio.wav'; audio.write_bytes(b'RIFF fixture')
            response = unittest.mock.MagicMock()
            response.__enter__.return_value.read.return_value = b'{"segments":[]}'
            with patch.object(media.urllib.request, 'urlopen', return_value=response) as opener:
                self.assertEqual({'segments': []}, media.asr_http(audio))
                request = opener.call_args.args[0]
                self.assertTrue(request.full_url.endswith('/transcribe'))
                self.assertIn(b'name="file"', request.data)
                self.assertIn(b'RIFF fixture', request.data)

    def test_transcription_output_is_sha_bound_and_absolute_timed(self):
        from asr_fixtures import profile, response as asr_response
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); source = root/'source'; source.mkdir(); work = root/'work'; work.mkdir()
            video = source/'ep.mp4'; video.write_bytes(b'video'); stat = video.stat()
            manifest = {'sourceRoot': str(source), 'runDir': str(work), 'videos': [
                {'episode': 1, 'path': str(video), 'durationSeconds': 50, 'hasAudio': True,
                 'sha256': media.sha256(video), 'sourceStat': [stat.st_size, stat.st_mtime_ns]}]}
            request = {'episode': 1, 'start': 10, 'end': 20, 'videoSha256': media.sha256(video)}
            with patch.object(media, 'current_asr_profile', return_value=profile()), \
                 patch.object(media, 'run_process', side_effect=[b'', json.dumps(asr_response([{'start': 1, 'end': 4, 'text': '音频实际内容'}], 10)).encode()]) as run:
                result = media.transcribe_segment(manifest, request, lambda: None)
                self.assertEqual(11, result['data']['segments'][0]['start'])
                self.assertEqual(14, result['data']['segments'][0]['end'])
                self.assertEqual(media.sha256(video), result['data']['videoSha256'])
                self.assertEqual(result['sha256'], media.sha256(Path(result['file'])))
                again = media.transcribe_segment(manifest, request, lambda: None)
                self.assertEqual(result, again); self.assertEqual(2, run.call_count)
                self.assertEqual([result], media.collect_subtitles(work, manifest))


    def test_transcription_timeout_is_forwarded_to_asr_process(self):
        from asr_fixtures import profile, response as asr_response
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); source = root/'source'; source.mkdir(); work = root/'work'; work.mkdir()
            video = source/'ep.mp4'; video.write_bytes(b'video'); stat = video.stat()
            manifest = {'sourceRoot': str(source), 'runDir': str(work), 'videos': [
                {'episode': 1, 'path': str(video), 'durationSeconds': 50, 'hasAudio': True,
                 'sha256': media.sha256(video), 'sourceStat': [stat.st_size, stat.st_mtime_ns]}]}
            request = {'episode': 1, 'start': 0, 'end': 10, 'videoSha256': media.sha256(video)}
            with patch.object(media, 'current_asr_profile', return_value=profile()), \
                 patch.object(media, 'run_process', side_effect=[b'', json.dumps(asr_response([], 10)).encode()]) as run:
                media.transcribe_segment(manifest, request, lambda: None, asr_timeout=7)
            self.assertGreater(run.call_args_list[1].kwargs['timeout'], 6)
            self.assertLessEqual(run.call_args_list[1].kwargs['timeout'], 7)


if __name__ == '__main__': unittest.main()


class ReplacementClient(Client):
    def __init__(self, context, frame):
        super().__init__(context, frame)
        self.ambiguous = False
        self.omit_row_once = False

    def ask(self, prompt, images, output_schema, session, timeout_seconds):
        kind = output_schema['properties']['kind']['const']
        if kind == 'mapping':
            self.calls.append((session, prompt))
            rows = [{'sheetName': '规则', 'rowNumber': 7, 'type': 'rule', 'episodes': [1],
                     'confidence': 'ambiguous' if self.ambiguous else 'clear', 'reason': '依据原文对应事件'}]
            if self.omit_row_once:
                self.omit_row_once = False
                rows = []
            return {'kind': kind, 'rows': rows, 'notes': []}
        result = super().ask(prompt, images, output_schema, session, timeout_seconds)
        if kind in {'body_review', 'core_review'}:
            source = self.context.run_dir/'inputs'/'source.json'
            source_data = json.loads(source.read_text())
            source_ref = {'kind': 'source', 'file': str(source), 'sha256': media.sha256(source), 'episode': 1,
                          'timeSeconds': 0, 'pointer': '/episodes/0/content', 'quote': source_data['episodes'][0]['content']}
            rules = self.context.run_dir/'inputs'/'replacement-rows.json'
            rules_ref = {'kind': 'rule', 'file': str(rules), 'sha256': media.sha256(rules), 'episode': 1,
                         'timeSeconds': 0, 'pointer': '/0/cells/0', 'quote': '替换第1集对应行为'}
            if kind == 'core_review':
                reference_fields = output_schema['properties']['checks']['properties']['events']['properties']['references']['items']['properties']
                if set(reference_fields) == {'id'}:
                    index, _ = json.JSONDecoder().raw_decode(prompt.split('本轮核心引用编号索引：', 1)[1])
                    rules_ref = {'id': next(row['id'] for row in index if row['kind'] == 'rule')}
            if kind == 'body_review':
                reference_fields = output_schema['properties']['checks']['items']['properties']['references']['items']['properties']
                if set(reference_fields) == {'id'}:
                    index, _ = json.JSONDecoder().raw_decode(prompt.split('本集完整原文与全部适用规则单元格：', 1)[1])
                    source_ref = {'id': next(row['id'] for row in index if row['kind'] == 'source')}
                    rules_ref = {'id': next(row['id'] for row in index if row['kind'] == 'rule')}
                for check in result['checks']: check['references'] = [source_ref, rules_ref]
                result['checks'].append({'field': 'mapping', 'status': 'supported', 'detail': '范围不变', 'references': [rules_ref]})
                current, _ = json.JSONDecoder().raw_decode(prompt.split('当前待审稿：', 1)[1])
                result['semanticComparisons'] = {}
                for field in v.TARGETS:
                    quote = current[field]
                    matching = [row for row in index if row['kind'] == 'source'
                                and row.get('field') == field and quote in row['text']]
                    if not matching:
                        raise AssertionError(f'no exact synthetic source for {field}')
                    result['semanticComparisons'][field] = [{
                        'draftQuote': quote, 'dimensions': ['statement'],
                        'sourceSpans': [{'id': matching[0]['id'], 'quote': quote}],
                        'verdict': 'supported', 'detail': '该合成字段逐字存在于登记原文', 'issueIndexes': []}]
            else:
                result['checks']['mapping'] = {'status': 'supported', 'detail': '范围不变', 'references': [rules_ref]}
            result['ruleChecks'] = [{'sheetName': '规则', 'rowNumber': 7, 'status': 'supported',
                                     'detail': '已对应替换', 'references': [rules_ref]}]
        return result


class ReplacementTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.ctx = Context(Path(self.temp.name))
        # Explicit source values cover both normal and focused-repair fixtures.
        # The responder must find a literal match; it cannot invent evidence.
        source = {'kind': 'original', 'episodes': [
            {'episode': episode, 'summary': '甲' * 200 + '。' + '丁' * 45,
             'synopsis': '乙' * 200 + '。' + '戊' * 180,
             'content': f'原文第{episode}集。' + '丙' * 500 + '。' + '丁' * 500}
            for episode in (1, 2)]}
        replacement = self.ctx.source_root/'replacement.xlsx'; replacement.write_bytes(b'fixture replacement')
        self.ctx.request['kind'] = 'replacement'
        self.ctx.request['input'] = {'template': self.ctx.request['input']['template'],
            'source': {'document': source, 'documentSha256': v.digest(source)},
            'replacement': {'path': str(replacement), 'sha256': media.sha256(replacement)}}
        def rows(path):
            return [{'sheetName': '规则', 'rowNumber': 7, 'cells': ['替换第1集对应行为']}] if path == replacement else [
                {'sheetName': name, 'rowNumber': 1, 'cells': ['header']} for name in ('原文大纲', '核心事件', '核心人物')]
        self.mock = patch.object(media, 'workbook_rows', side_effect=rows); self.mock.start()
        self.client = ReplacementClient(self.ctx, {'kind': 'frame', 'file': 'unused', 'sha256': 'unused'})

    def tearDown(self): self.mock.stop(); self.temp.cleanup()

    def test_replacement_review_prompt_excludes_media_and_other_task_paths(self):
        workflow = w.Workflow(self.ctx, self.client)
        workflow.kind = 'replacement'
        source = self.ctx.request['input']['source']['document']
        workflow.document('source', 'source', source)
        workflow.document('replacement-rows', 'rule', [{'sheetName': '规则', 'rowNumber': 7,
                                                        'cells': ['替换第1集对应行为']}])
        workflow.mapping = {'rows': [{'sheetName': '规则', 'rowNumber': 7, 'type': 'rule',
                                      'episodes': [1], 'confidence': 'clear', 'reason': '对应第1集'}]}
        draft = {'episode': 1, 'summary': '甲' * 50, 'synopsis': '乙' * 200,
                 'content': '丙' * 500, 'notes': []}
        workflow.review_body(
            draft, 0,
            author_notes=[{'field': 'content', 'code': 'attribution', 'detail': '另一个任务的帧线索',
                           'references': [{'kind': 'frame', 'file': '/other-task/frame.jpg'}]}],
            previous_issues=[{'field': 'summary', 'code': 'cause', 'quote': '甲', 'detail': '旧帧线索',
                              'references': [{'kind': 'frame', 'file': '/other-task/old-frame.jpg'}]}])
        prompt = self.client.calls[-1][1]
        for forbidden in ('media-context.json', '/evidence/', 'frame-', 'subtitle-',
                          'ffmpeg', 'transcribe --context', 'sourceRoot', 'run_dir',
                          'mapping.json', 'review-body-1.json'):
            self.assertNotIn(forbidden, prompt)
        self.assertIn('source.json', prompt)
        self.assertIn('replacement-rows.json', prompt)
        self.assertIn('checks中field=mapping只引用本轮requiredRules内实际适用的kind=rule单元格', prompt)
        self.assertIn('code=mapping的每条issue自身必须包含适用rule单元格引用', prompt)
        self.assertNotIn('checks/issues引用必须使用', prompt)
        self.assertIn('禁止读取或调用任何视频、图片、帧、字幕、ASR', prompt)
        self.assertNotIn('other-task', prompt)

    def test_only_mapped_original_episodes_are_delivered(self):
        output = w.run_workflow(self.ctx, self.client)
        self.assertEqual('completed', output['status'], output['issues'])
        self.assertEqual([1], [row['episode'] for row in output['result']['episodes']])
        self.assertEqual([1], output['receipt']['expectedEpisodes'])
        self.assertFalse(any(session.startswith('identity') for session, _ in self.client.calls))

    def test_replacement_author_and_patch_use_the_same_explicit_field_lengths(self):
        original_ask = self.client.ask
        patches = []

        def response(prompt, images, output_schema, session, timeout_seconds):
            result = original_ask(prompt, images, output_schema, session, timeout_seconds)
            if result['kind'] == 'episode_body':
                for field, target in v.TARGETS.items():
                    self.assertIn(f'{field}：{target}字档', prompt)
                    self.assertIn(f'{target}字档', output_schema['properties'][field]['description'])
                result.update(summary='甲' * 200, synopsis='乙' * 50)
            elif result['kind'] == 'body_patch':
                patches.append(session)
                self.assertIn('summary：50字档，净字数必须为45至55字', prompt)
                self.assertIn('synopsis：200字档，净字数必须为180至220字', prompt)
                field_description = output_schema['properties']['patches']['items']['properties']['field']['description']
                self.assertIn('summary=50字档', field_description)
                self.assertIn('synopsis=200字档', field_description)
                result['patches'] = [{'field': 'summary', 'value': '丁' * 45},
                                     {'field': 'synopsis', 'value': '戊' * 180}]
            return result

        with patch.object(self.client, 'ask', side_effect=response):
            output = w.run_workflow(self.ctx, self.client)
        self.assertEqual('completed', output['status'], output['issues'])
        self.assertEqual(['repair-1-0-1'], patches)
        self.assertEqual(2, sum(session.startswith('review-') for session, _ in self.client.calls))
        self.assertEqual({'summary': 45, 'synopsis': 180, 'content': 500},
                         output['receipt']['bodyPasses'][0]['counts'])

    def test_body_mapping_conflict_is_repaired_when_rule_scope_is_clear(self):
        """A person/action mismatch in content is a targeted body repair.

        The mapping field remains reserved for unresolved episode scope.  A
        reviewer may therefore use code=mapping on content when it cites the
        concrete source and replacement rule cells; the runner must invoke a
        body patch and continue the automatic workflow.
        """
        original_ask = self.client.ask
        review_count = 0
        patches = []

        def response(prompt, images, output_schema, session, timeout_seconds):
            nonlocal review_count
            result = original_ask(prompt, images, output_schema, session, timeout_seconds)
            if result['kind'] == 'body_review' and review_count == 0:
                review_count += 1
                content_check = next(check for check in result['checks'] if check['field'] == 'content')
                source = self.ctx.run_dir / 'inputs' / 'source.json'
                rules = self.ctx.run_dir / 'inputs' / 'replacement-rows.json'
                source_data = json.loads(source.read_text())
                source_ref = {'kind': 'source', 'file': str(source), 'sha256': media.sha256(source),
                              'episode': 1, 'timeSeconds': 0, 'pointer': '/episodes/0/content',
                              'quote': source_data['episodes'][0]['content']}
                rule_ref = {'kind': 'rule', 'file': str(rules), 'sha256': media.sha256(rules),
                            'episode': 1, 'timeSeconds': 0, 'pointer': '/0/cells/0',
                            'quote': '替换第1集对应行为'}
                if set(content_check['references'][0]) == {'id'}:
                    source_ref, rule_ref = copy.deepcopy(content_check['references'])
                content_check.update(status='needs_revision', detail='人物动作应按明确替换规则映射')
                result.update(passed=False, issues=[{
                    'field': 'content', 'code': 'mapping', 'quote': '丙',
                    'detail': '原文OriginalCharacter的动作应按替换规则映射为阿米莉娅',
                    'references': [source_ref, rule_ref]}])
            elif result['kind'] == 'body_patch':
                patches.append(session)
                result['patches'] = [{'field': 'content', 'value': '丁' * 500}]
            return result

        with patch.object(self.client, 'ask', side_effect=response):
            output = w.run_workflow(self.ctx, self.client)
        self.assertEqual('completed', output['status'], output['issues'])
        self.assertEqual('丁' * 500, output['result']['episodes'][0]['content'])
        self.assertEqual(['repair-1-0-1'], patches)
        mapping_reviews = [value for key, value in self.ctx.checkpoints.items()
                           if key.startswith('mapping-review-')]
        self.assertTrue(mapping_reviews)
        self.assertFalse(mapping_reviews[-1]['pending'])

    def test_ambiguous_mapping_is_preserved_without_rewriting_a_guess(self):
        self.client.ambiguous = True
        output = w.run_workflow(self.ctx, self.client)
        self.assertEqual('needs_review', output['status'])
        self.assertEqual(['mapping'], [session for session, _ in self.client.calls])
        self.assertEqual('ambiguous', output['mapping']['rows'][0]['confidence'])

    def test_missing_mapping_row_is_structurally_repaired(self):
        self.client.omit_row_once = True
        output = w.run_workflow(self.ctx, self.client)
        self.assertEqual('completed', output['status'], output['issues'])
        self.assertEqual(2, [session for session, _ in self.client.calls].count('mapping'))
