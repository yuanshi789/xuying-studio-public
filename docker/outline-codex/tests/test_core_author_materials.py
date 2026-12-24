import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import media_tools as media
import validation as v
from workflow import Workflow, WorkflowBlocked
from test_workflow import Context, Client, frame_record


class CoreAuthorMaterialsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.ctx = Context(Path(self.temp.name))
        self.ctx.request['effort'] = 'high'
        self.frame = frame_record(self.ctx)
        self.client = Client(self.ctx, self.frame)
        self.workflow = Workflow(self.ctx, self.client)
        self.workflow.manifest['videos'] = [{'episode': 1, 'durationSeconds': 12,
                                            'path': 'fixture.mp4', 'sha256': 'b' * 64}]
        self.workflow.approved = [{'episode': 1, 'summary': '甲' * 50,
                                   'synopsis': '乙' * 200, 'content': '丙' * 500}]
        self.workflow.passes = [{'episode': 1, 'passed': True, 'sequence': 1}]
        self.workflow.usage['sequence'] = 1

    def tearDown(self):
        self.temp.cleanup()

    def document(self):
        return self.workflow.document('approved-episodes', 'approved', {'episodes': self.workflow.approved})

    def test_complete_selected_body_text_is_delivered_losslessly_without_file_navigation(self):
        self.workflow.kind = 'replacement'
        self.workflow.approved = [{'episode': episode, 'summary': f'简介{episode}' + '甲' * 50,
                                   'synopsis': f'梗概{episode}' + '乙' * 200,
                                   'content': f'正文{episode}' + '丙' * 500}
                                  for episode in range(9, 46)]
        self.workflow.document('source', 'source', {'events': ['未替换原剧结局'], 'characters': ['不应出现的旧角色甲']})
        self.workflow.document('review-body-8', 'source', {'episode': 8, 'content': '旧工作稿'})
        self.workflow.notes = ['备注不能作为人物经历']
        original = copy.deepcopy(self.workflow.approved)
        document = self.document()
        rules = [{'sheetName': '替换表', 'rowNumber': 7, 'type': 'rule',
                  'episodes': list(range(9, 46)), 'confidence': 'clear'}]
        prompt = self.workflow.core_author_prompt(list(range(9, 46)), document, rules)
        supplied = json.loads(prompt.split('完整已审分集（程序原样提供，不是摘要）：\n', 1)[1])
        self.assertEqual({'episodes': original}, supplied)
        self.assertEqual(original, self.workflow.approved)
        self.assertEqual(document['sha256'], media.sha256(Path(document['file'])))
        self.assertIn(v.digest(rules), prompt)
        self.assertIn(v.digest(original), prompt)
        for unexpected in ('source.json', 'review-body-8.json', '未替换原剧结局', '不应出现的旧角色甲', '旧工作稿',
                           'media-context.json', 'tools.view_image', 'video-outline-replace/SKILL.md'):
            self.assertNotIn(unexpected, prompt)

    def test_author_materials_reject_missing_selected_episode(self):
        with self.assertRaisesRegex(WorkflowBlocked, '已审正文不一致'):
            self.workflow.core_author_prompt([1, 2], self.document(), [])

    def test_author_materials_reject_changed_approved_file(self):
        document = self.document()
        Path(document['file']).write_text('{"episodes": []}')
        with self.assertRaisesRegex(WorkflowBlocked, '已审正文不一致'):
            self.workflow.core_author_prompt([1], document, [])

    def test_independent_core_review_and_bindings_remain_required(self):
        result, receipt = self.workflow.make_core([1])
        self.assertEqual(['core-author-0', 'core-review-0-0'], [session for session, _ in self.client.calls])
        self.assertEqual(v.digest(self.workflow.approved), receipt['bodySetSha256'])
        self.assertEqual(v.digest([]), receipt['ruleScopeSha256'])
        self.assertEqual(media.sha256(self.ctx.run_dir / 'inputs/approved-episodes.json'), receipt['approvedFileSha256'])
        self.assertTrue(receipt['reviewPassed'])
        self.assertEqual(v.digest(result), receipt['resultSha256'])
        self.assertGreater(receipt['startSequence'], receipt['bodyPassSequence'])

    def test_core_author_cannot_modify_the_approved_file(self):
        original_ask = self.client.ask

        def tamper(*args, **kwargs):
            answer = original_ask(*args, **kwargs)
            if kwargs['session'] == 'core-author-0':
                file = self.ctx.run_dir / 'inputs/approved-episodes.json'
                file.write_bytes(file.read_bytes() + b'\n')
            return answer

        self.client.ask = tamper
        with self.assertRaisesRegex(WorkflowBlocked, '已审文件或替换规则范围'):
            self.workflow.make_core([1])
        self.assertEqual(['core-author-0'], [session for session, _ in self.client.calls])

    def test_core_author_cannot_change_rule_scope(self):
        self.workflow.mapping = {'rows': [{'sheetName': '规则', 'rowNumber': 2,
                                          'type': 'rule', 'episodes': [1], 'confidence': 'clear'}]}
        original_ask = self.client.ask

        def tamper(*args, **kwargs):
            answer = original_ask(*args, **kwargs)
            if kwargs['session'] == 'core-author-0':
                self.workflow.mapping['rows'][0]['episodes'] = [2]
            return answer

        self.client.ask = tamper
        with self.assertRaisesRegex(WorkflowBlocked, '已审文件或替换规则范围'):
            self.workflow.make_core([1])
        self.assertEqual(['core-author-0'], [session for session, _ in self.client.calls])

    def test_unpassed_bodies_still_prevent_core_generation(self):
        self.workflow.passes[0]['passed'] = False
        with self.assertRaisesRegex(WorkflowBlocked, '所有分集通过前'):
            self.workflow.make_core([1])
        self.assertEqual([], self.client.calls)


if __name__ == '__main__':
    unittest.main()
