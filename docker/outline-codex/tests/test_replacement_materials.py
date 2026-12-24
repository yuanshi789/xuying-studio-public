"""Workbook delivery preserves exact evidence, scope and the existing review gate."""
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
from workflow import Workflow, WorkflowBlocked
from test_workflow import Context, Client, frame_record


class ReplacementMaterialsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.ctx = Context(Path(self.temporary.name))
        self.ctx.request.update(kind='replacement', effort='high')
        self.source = {'kind': 'original', 'title': '测试剧', 'episodes': [
            {'episode': ep, 'summary': f'第{ep}集原始摘要', 'synopsis': f'第{ep}集原文\n完整梗概',
             'content': f'第{ep}集原文正文，保留空白。  \n结尾', 'extra': '原始字段不丢失'} for ep in [9, 10]],
            'characters': [], 'events': [], 'notes': ['原文备注']}
        self.ctx.request['input']['source'] = {'document': self.source, 'documentSha256': v.digest(self.source)}
        self.rows = [
            {'sheetName': '甲表', 'rowNumber': 1, 'cells': ['分类', '原文', '替换', '']},
            {'sheetName': '甲表', 'rowNumber': 3, 'cells': ['全局姓名', '旧名', '新名', '']},
            {'sheetName': '甲表', 'rowNumber': 9, 'cells': ['第9集', '旧动作', ' 完整新动作\n以及结果 ', '附加条件']},
            {'sheetName': '甲表', 'rowNumber': 10, 'cells': ['第10集', '不可提前搬入的后集原文', '后集新动作']},
            {'sheetName': '附页', 'rowNumber': 40, 'cells': ['填写说明', '这不是剧情']}]
        self.mapping = {'kind': 'mapping', 'rows': [
            {**{k: row[k] for k in ('sheetName', 'rowNumber')}, 'type': typ, 'confidence': 'clear',
             'episodes': eps, 'reason': '原样解释'}
            for row, typ, eps in zip(self.rows, ['header', 'rule', 'rule', 'rule', 'note'],
                                     [[], [9, 10], [9], [10], []])], 'notes': ['解析备注']}
        replacement = self.ctx.source_root / 'rules.xlsx'
        replacement.write_bytes(b'fixture workbook parsed without changing source')
        self.ctx.request['input']['replacement'] = {'path': str(replacement), 'sha256': media.sha256(replacement)}
        self.client = Client(self.ctx, frame_record(self.ctx))
        self.workflow = Workflow(self.ctx, self.client)
        self.workflow.rows = copy.deepcopy(self.rows)
        self.workflow.mapping = copy.deepcopy(self.mapping)
        self.workflow.document('source', 'source', self.source)
        self.workflow.document('replacement-rows', 'rule', self.rows)

    def test_current_episode_and_every_applicable_cell_are_exact_with_notes_separate(self):
        material = self.workflow.replacement_materials(9)
        self.assertEqual(self.source['episodes'][0], material['sourceEpisode'])
        self.assertEqual(self.rows[1:3], material['ruleCells'])
        self.assertEqual([self.rows[0], self.rows[4]], material['nonStoryContextRows'])
        self.assertEqual(self.mapping['rows'][1:3], material['applicableRules'])
        self.assertNotIn('不可提前搬入的后集原文', json.dumps(material, ensure_ascii=False))
        material['ruleCells'][0]['cells'][1] = '篡改输出副本'
        self.assertEqual(self.rows, self.workflow.rows)

    def test_mapping_receives_all_raw_rows_and_source_index_without_generation_or_classification(self):
        material = self.workflow.replacement_materials()
        self.assertEqual(self.rows, material['replacementRows'])
        self.assertEqual([{'episode': row['episode'], 'summary': row['summary']} for row in self.source['episodes']],
                         material['sourceEpisodeIndex'])
        self.assertEqual({'source', 'rule'}, {row['kind'] for row in material['files']})
        self.assertNotIn('mapping', material)

    def test_changed_file_or_input_digest_is_rejected_before_model_call(self):
        file = self.ctx.run_dir / 'inputs/replacement-rows.json'
        file.write_bytes(file.read_bytes() + b'\n')
        with self.assertRaisesRegex(WorkflowBlocked, '文件或内容已改变'):
            self.workflow.replacement_materials(9)
        self.workflow.document('replacement-rows', 'rule', self.rows)
        self.workflow.input['source']['documentSha256'] = '0' * 64
        with self.assertRaisesRegex(WorkflowBlocked, '绑定当前原文与原表'):
            self.workflow.replacement_materials(9)
        self.assertEqual([], self.client.calls)

    def test_missing_extra_or_ambiguous_mapping_row_does_not_deliver_partial_rules(self):
        for mutation in ('missing', 'duplicate', 'ambiguous'):
            self.workflow.mapping = copy.deepcopy(self.mapping)
            if mutation == 'missing': self.workflow.mapping['rows'].pop(1)
            if mutation == 'duplicate': self.workflow.mapping['rows'].append(copy.deepcopy(self.mapping['rows'][1]))
            if mutation == 'ambiguous': self.workflow.mapping['rows'][1]['confidence'] = 'ambiguous'
            with self.subTest(mutation=mutation), self.assertRaises(v.InvalidOutput):
                self.workflow.replacement_materials(9)

    def test_author_gets_raw_cells_and_still_enters_same_independent_review(self):
        body = {'episode': 9, 'summary': '甲' * 50, 'synopsis': '乙' * 200, 'content': '丙' * 500}
        supplied = []
        def author(stage, prompt, contract, validator, **kwargs):
            supplied.append(prompt)
            result = {'kind': 'episode_body', **body, 'notes': ['保留原始待核线索']}
            validator(result)
            return result
        with patch.object(self.workflow, 'ask', side_effect=author), \
             patch.object(self.workflow, 'approve_body', return_value=body) as approve:
            self.assertEqual(body, self.workflow.make_body(9, {}))
        self.assertEqual(1, approve.call_count)
        self.assertEqual(['保留原始待核线索'], approve.call_args.kwargs['author_notes'])
        material = json.loads(supplied[0].split('本集完整原文和适用原单元格（备注单列，不是剧情）：')[1])
        self.assertEqual(self.rows[1:3], material['ruleCells'])
        for unrelated in ('media-context.json', 'tools.view_image', '完整mapping', '后集新动作'):
            self.assertNotIn(unrelated, supplied[0])

    def test_repair_delivers_same_rules_and_cannot_change_unauthorized_fields(self):
        current = {'episode': 9, 'summary': '甲' * 50, 'synopsis': '乙' * 200, 'content': '丙' * 500}
        issues = [{'field': 'content', 'code': 'mapping', 'detail': '按原规则核实动作', 'quote': '丙',
                   'references': [{'kind': 'source', 'file': 'source.json', 'sha256': '0' * 64,
                                  'episode': 9, 'timeSeconds': 0, 'pointer': '', 'quote': '丙'}]}]
        def repair(stage, prompt, contract, validator, **kwargs):
            material = json.loads(prompt.split('本集完整原文和适用原单元格（备注单列，不是剧情）：')[1])
            self.assertEqual(self.rows[1:3], material['ruleCells'])
            self.assertNotIn('media-context.json', prompt)
            with self.assertRaises(v.InvalidOutput):
                validator({'patches': [{'field': 'summary', 'value': '越权'}]})
            value = {'kind': 'body_patch', 'patches': [{'field': 'content', 'value': '丁' * 500}]}
            validator(value)
            return value
        with patch.object(self.workflow, 'ask', side_effect=repair):
            result = self.workflow.repair_body(current, issues, 'repair-9')
        self.assertEqual(current['summary'], result['summary'])
        self.assertEqual(current['synopsis'], result['synopsis'])
        self.assertEqual('丁' * 500, result['content'])


if __name__ == '__main__':
    unittest.main()
