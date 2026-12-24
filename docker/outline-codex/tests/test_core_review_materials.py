"""Core review receives scoped workbook material and retains original-media rechecks."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import media_tools as media
from compact_evidence import evidence_id
from test_workflow import Context, Client, frame_record
from workflow import BodyRevisionRequired, Workflow


class CoreReviewMaterialsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.ctx = Context(Path(self.temp.name))
        self.frame = frame_record(self.ctx)
        self.source = {'kind': 'original', 'episodes': [
            {'episode': episode, 'summary': f'原文简介{episode}完整保留',
             'synopsis': f'原文梗概{episode}真实导航', 'content': f'原文正文{episode}独立事实依据'}
            for episode in (1, 2, 3)], 'events': ['未替换旧核心事件不能进入索引'],
            'characters': ['旧人物表不能进入索引']}
        self.rows = [
            {'sheetName': '规则', 'rowNumber': 7, 'cells': [' 共同适用的完整规则甲\n第二行 ', '', '规则甲另一原单元格']},
            {'sheetName': '规则', 'rowNumber': 8, 'cells': ['', '仅第二集的完整规则乙', '规则乙另一原单元格']},
            {'sheetName': '规则', 'rowNumber': 9, 'cells': ['本轮未选第三集的规则不得注入']}]
        self.mapping_rows = [
            {'sheetName': '规则', 'rowNumber': number, 'type': 'rule', 'episodes': episodes,
             'confidence': 'clear', 'reason': '按真实原文定位'}
            for number, episodes in ((7, [1, 2]), (8, [2]), (9, [3]))]
        self.report_source_issue = False
        self.report_media_issue = None

    def make_workflow(self, *, replacement):
        self.ctx.request['kind'] = 'replacement' if replacement else 'original'
        self.client = Client(self.ctx, self.frame)
        self.workflow = Workflow(self.ctx, self.client)
        self.workflow.manifest['videos'] = [
            {'episode': number, 'durationSeconds': 12, 'path': f'fixture-{number}.mp4', 'sha256': 'b' * 64}
            for number in (1, 2)]
        self.workflow.approved = [
            {'episode': number, 'summary': f'第{number}集简介原值\n' + '甲' * 50,
             'synopsis': f'第{number}集梗概原值\n' + '乙' * 200,
             'content': f'第{number}集正文原值\n' + '丙' * 500}
            for number in (1, 2)]
        self.workflow.passes = [{'episode': number, 'passed': True, 'sequence': number} for number in (1, 2)]
        self.workflow.usage['sequence'] = 2
        if replacement:
            self.source_doc = self.workflow.document('source', 'source', copy.deepcopy(self.source))
            self.rule_doc = self.workflow.document('replacement-rows', 'rule', copy.deepcopy(self.rows))
            self.workflow.mapping = {'rows': copy.deepcopy(self.mapping_rows)}

        # These are valid registered resources which the replacement prompt
        # must exclude, rather than resources absent from the evidence book.
        self.workflow.document('review-body-1', 'source', {'episode': 1, 'content': '旧工作稿不得注入'})
        self.workflow.document('mapping', 'source', {'rows': self.mapping_rows})
        self.workflow.document('other-task', 'source', {'content': '无关任务文字不得注入'})
        self.workflow.document('template-structure', 'source', [{'cells': ['填写样例不得注入']}])
        subtitle_file = self.ctx.run_dir / 'evidence/ep-1/subtitle-core-materials.json'
        media.write_json(subtitle_file, {'episode': 1, 'videoSha256': 'b' * 64,
                                        'segments': [{'start': 1, 'end': 2, 'text': '真实字幕补证逐字保留'}]})
        self.subtitle = media.collect_subtitles(self.ctx.run_dir, self.workflow.manifest)[0]
        media.write_json(self.ctx.run_dir / 'media-context.json', self.workflow.manifest)
        ask = self.client.ask

        def respond(prompt, images, output_schema, session, timeout_seconds):
            result = ask(prompt, images, output_schema, session, timeout_seconds)
            if result['kind'] != 'core_review':
                return result
            index = self.payload(prompt, '本轮核心引用编号索引：')
            if replacement:
                applicable = [row for row in index if row['kind'] == 'rule']
                result['checks']['mapping'] = {'status': 'supported', 'detail': '实际规则范围已核对',
                                               'references': [{'id': applicable[0]['id']}]}
                result['ruleChecks'] = [
                    {'sheetName': '规则', 'rowNumber': number, 'status': 'supported', 'detail': '逐行核对',
                     'references': [{'id': next(row['id'] for row in applicable if row['rowNumber'] == number)}]}
                    for number in (7, 8)]
            if self.report_source_issue:
                identifier = next(row['id'] for row in index if row['kind'] == 'source'
                                  and row['episode'] == 2 and row['field'] == 'content')
                episode = 2
            elif self.report_media_issue:
                prefix = prompt.split('正文补证编号前缀：', 1)[1].split('；', 1)[0]
                identifier = prefix + (evidence_id(self.frame) if self.report_media_issue == 'frame'
                                       else evidence_id(self.subtitle, 0))
                episode = 1
            else:
                return result
            result['passed'] = False
            result['bodyIssues'] = [{'episode': episode, 'field': 'content', 'code': 'attribution',
                                    'quote': self.workflow.approved[episode - 1]['content'],
                                    'detail': '原始依据证明正文主体需要回修', 'references': [{'id': identifier}]}]
            return result

        self.client.ask = respond
        return self.workflow

    @staticmethod
    def payload(prompt, label):
        return json.JSONDecoder().raw_decode(prompt.split(label, 1)[1].lstrip())[0]

    def review_prompt(self):
        return next(prompt for session, prompt in reversed(self.client.calls) if session.startswith('core-review-'))

    def test_replacement_review_only_exposes_current_three_files_and_lossless_selected_index(self):
        workflow = self.make_workflow(replacement=True)
        before = copy.deepcopy(workflow.approved)
        _, receipt = workflow.make_core([1, 2])
        prompt = self.review_prompt()
        resources = self.payload(prompt, '原始依据：')
        expected_files = {
            str(self.ctx.run_dir / 'inputs/approved-episodes.json'),
            self.source_doc['file'], self.rule_doc['file']}
        self.assertEqual(expected_files, {row['file'] for row in resources})
        self.assertEqual(3, len(resources))
        for row in resources:
            self.assertEqual({'kind', 'file', 'sha256'}, set(row))
            self.assertEqual(media.sha256(Path(row['file'])), row['sha256'])
        self.assertEqual({'approved', 'source', 'rule'}, {row['kind'] for row in resources})
        self.assertEqual(self.mapping_rows[:2], self.payload(prompt, 'requiredRules：'))

        index = self.payload(prompt, '本轮核心引用编号索引：')
        approved = [row for row in index if row['kind'] == 'approved']
        self.assertEqual([(body['episode'], field, body[field]) for body in before
                          for field in ('summary', 'synopsis', 'content')],
                         [(row['episode'], row['field'], row['text']) for row in approved])
        rules = [row for row in index if row['kind'] == 'rule']
        self.assertEqual([(row['sheetName'], row['rowNumber'], column, text) for row in self.rows[:2]
                          for column, text in enumerate(row['cells']) if text.strip()],
                         [(row['sheetName'], row['rowNumber'], row['cellIndex'], row['text']) for row in rules])
        self.assertEqual([[1, 2], [1, 2], [2], [2]], [row['episodes'] for row in rules])
        source = [row for row in index if row['kind'] == 'source']
        self.assertEqual([(episode, field, f'/episodes/{episode - 1}/{field}') for episode in (1, 2)
                          for field in ('summary', 'synopsis', 'content')],
                         [(row['episode'], row['field'], row['pointer']) for row in source])
        self.assertTrue(all(row['file'] == self.source_doc['file'] and row['textOmitted'] is True
                            and 'text' not in row for row in source))
        self.assertEqual(16, len(index))
        self.assertEqual(len(index), len({row['id'] for row in index}))
        # The shared review skill retains generic <media-context.json> guidance;
        # this branch must omit actual media paths and the common tool entry.
        for text in (str(self.ctx.run_dir / 'media-context.json'), '媒体上下文=', '媒体工具命令已知：',
                     'other-task', 'review-body-1.json', 'mapping.json',
                     'template-structure.json', self.frame['file'], self.subtitle['file'],
                     '旧工作稿不得注入', '无关任务文字不得注入', '填写样例不得注入',
                     '未替换旧核心事件不能进入索引', '旧人物表不能进入索引',
                     '本轮未选第三集的规则不得注入', '正文补证编号前缀：'):
            self.assertFalse(text in prompt, f'替换复审不应暴露：{text}')
        for source_body in self.source['episodes']:
            for field in ('summary', 'synopsis', 'content'):
                self.assertNotIn(source_body[field], prompt)
        self.assertEqual(before, workflow.approved)
        self.assertTrue(receipt['reviewPassed'])

    def test_replacement_source_navigation_can_still_raise_exact_body_revision(self):
        workflow = self.make_workflow(replacement=True)
        self.report_source_issue = True
        with self.assertRaises(BodyRevisionRequired) as caught:
            workflow.make_core([1, 2])
        issue = caught.exception.issues[0]
        self.assertEqual(2, issue['episode'])
        self.assertEqual(workflow.approved[1]['content'], issue['quote'])
        self.assertEqual({'kind': 'source', 'file': self.source_doc['file'], 'sha256': self.source_doc['sha256'],
                          'episode': 2, 'timeSeconds': 0, 'pointer': '/episodes/1/content',
                          'quote': self.source['episodes'][1]['content']}, issue['references'][0])
        self.assertEqual(['core-author-0', 'core-review-0-0'], [session for session, _ in self.client.calls])

    def test_original_review_retains_common_media_tools_approved_descriptor_and_supplement_prefix(self):
        workflow = self.make_workflow(replacement=False)
        _, receipt = workflow.make_core([1, 2])
        prompt = self.review_prompt()
        for text in ('媒体上下文=' + str(self.ctx.run_dir / 'media-context.json'), 'tools.view_image',
                     'frame --context', 'transcribe --context', '正文补证编号前缀：',
                     '真实字幕或原帧，新增补证同样可用'):
            self.assertIn(text, prompt)
        resources = self.payload(prompt, '原始依据：')
        self.assertEqual(1, len(resources))
        self.assertEqual('approved', resources[0]['kind'])
        self.assertEqual(str(self.ctx.run_dir / 'inputs/approved-episodes.json'), resources[0]['file'])
        self.assertEqual(media.sha256(Path(resources[0]['file'])), resources[0]['sha256'])
        descriptors = workflow.descriptors()
        self.assertIn(self.frame['file'], {row['file'] for row in descriptors if row['kind'] == 'frame'})
        self.assertIn(self.subtitle['file'], {row['file'] for row in descriptors if row['kind'] == 'subtitle'})
        self.assertTrue(receipt['reviewPassed'])

    def test_original_frame_and_subtitle_short_ids_reach_body_revision_gate(self):
        workflow = self.make_workflow(replacement=False)
        for cycle, kind in enumerate(('frame', 'subtitle')):
            with self.subTest(kind=kind):
                self.report_media_issue = kind
                with self.assertRaises(BodyRevisionRequired) as caught:
                    workflow.make_core([1, 2], cycle=cycle)
                issue = caught.exception.issues[0]
                source = self.frame if kind == 'frame' else self.subtitle
                self.assertEqual(workflow.approved[0]['content'], issue['quote'])
                self.assertEqual({'kind': kind, 'file': source['file'], 'sha256': source['sha256'],
                                  'episode': 1, 'timeSeconds': 0 if kind == 'frame' else 1,
                                  'pointer': '' if kind == 'frame' else '/segments/0/text',
                                  'quote': '' if kind == 'frame' else '真实字幕补证逐字保留'}, issue['references'][0])


if __name__ == '__main__':
    unittest.main()
