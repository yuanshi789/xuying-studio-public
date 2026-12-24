"""Program-detected commentary repairs cannot rewrite tables or skip factual review."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

import validation as v
from workflow import Workflow, WorkflowBlocked
from test_workflow import Client, Context, frame_record


class CoreContentPatchWorkflowTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.ctx = Context(Path(temporary.name))
        self.client = Client(self.ctx, frame_record(self.ctx))
        self.workflow = Workflow(self.ctx, self.client)
        self.workflow.manifest['videos'] = [{'episode': 1, 'durationSeconds': 12,
                                             'path': 'fixture.mp4', 'sha256': 'b' * 64}]
        self.workflow.approved = [{'episode': 1, 'summary': '甲' * 50,
                                   'synopsis': '乙' * 200, 'content': '丙' * 500}]
        self.workflow.passes = [{'episode': 1, 'passed': True, 'sequence': 1}]
        self.workflow.usage['sequence'] = 1
        self.body_before = copy.deepcopy(self.workflow.approved)
        self.turns = []
        self.reviewed = []
        self.patch_hook = lambda wire: None
        self.reject_review = False
        self.raw = None
        ask = self.client.ask

        def respond(prompt, images, output_schema, session, timeout_seconds, **options):
            kind = output_schema['properties']['kind']['const']
            self.turns.append((session, kind))
            if kind == 'core_content_patch':
                self.assertEqual('core-author-0', session)
                self.assertEqual(0, options['frame_limit'])
                self.assertNotIn('完整已审分集（程序原样提供，不是摘要）', prompt)
                result = {'kind': kind, 'baseSha256': v.digest(self.raw), 'patches': [
                    {'table': 'characters', 'rowId': 1, 'column': 'outcome',
                     'value': self.known_outcome, 'note': '本集正文未交代后续去向。'}]}
                self.patch_hook(result)
                return result
            result = ask(prompt, images, output_schema, session, timeout_seconds)
            if kind == 'core_tables':
                self.known_outcome = result['characters'][0]['outcome']
                result['characters'][0]['outcome'] += '。本集正文未交代后续去向。'
                self.raw = copy.deepcopy(result)
            if kind == 'core_review':
                current, _ = json.JSONDecoder().raw_decode(prompt.split('待审核心表：', 1)[1])
                self.reviewed.append(copy.deepcopy(current))
                if self.reject_review:
                    raise WorkflowBlocked('独立事实审查失败')
            return result

        self.client.ask = respond

    def test_same_session_small_patch_preserves_other_cells_and_requires_full_independent_review(self):
        core, receipt = self.workflow.make_core([1])
        self.assertEqual([('core-author-0', 'core_tables'), ('core-author-0', 'core_content_patch'),
                          ('core-review-0-0', 'core_review')], self.turns)
        expected = copy.deepcopy(self.raw)
        expected['characters'][0]['outcome'] = self.known_outcome
        expected['notes'].append('本集正文未交代后续去向。')
        self.assertEqual([expected], self.reviewed)
        self.assertEqual({k: expected[k] for k in ('events', 'characters', 'notes')}, core)
        self.assertEqual(self.body_before, self.workflow.approved)
        self.assertTrue(receipt['reviewPassed'])
        self.assertNotEqual(receipt['authorSession'], receipt['reviewSession'])

    def test_patch_cannot_bypass_final_full_core_validation(self):
        self.patch_hook = lambda wire: wire['patches'][0].update(value='')
        with self.assertRaisesRegex(WorkflowBlocked, '定点补丁未通过完整校验'):
            self.workflow.make_core([1])
        self.assertEqual(2, len(self.turns))
        self.assertEqual([], self.reviewed)

    def test_patch_cannot_authorize_other_cells_or_fall_back_to_whole_table(self):
        self.patch_hook = lambda wire: wire['patches'][0].update(column='identity')
        with self.assertRaisesRegex(WorkflowBlocked, '定点补丁未通过完整校验'):
            self.workflow.make_core([1])
        self.assertEqual(2, len(self.turns))
        self.assertFalse((self.ctx.run_dir / 'result.json').exists())

    def test_correct_contract_is_not_factual_approval(self):
        self.reject_review = True
        with self.assertRaisesRegex(WorkflowBlocked, '独立事实审查失败'):
            self.workflow.make_core([1])
        self.assertEqual(3, len(self.turns))
        self.assertEqual(self.body_before, self.workflow.approved)
        self.assertFalse((self.ctx.run_dir / 'result.json').exists())


if __name__ == '__main__':
    unittest.main()
