"""Core patches remain behind factual review and ahead of a complete re-review."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import validation as v
from workflow import BodyRevisionRequired, Workflow, WorkflowBlocked
import test_workflow as fixtures
from test_workflow import Client, Context, frame_record


TARGET = {'op': 'set_cell', 'table': 'events', 'rowId': 1, 'column': 'event'}


class CorePatchWorkflowTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.ctx = Context(Path(temporary.name))
        self.ctx.request['maxRepairRounds'] = 1
        self.client = Client(self.ctx, frame_record(self.ctx))
        self.workflow = Workflow(self.ctx, self.client)
        self.workflow.manifest['videos'] = [{'episode': 1, 'durationSeconds': 12,
                                             'path': 'fixture.mp4', 'sha256': 'b' * 64}]
        self.workflow.approved = [{'episode': 1, 'summary': '甲' * 50, 'synopsis': '乙' * 200, 'content': '丙' * 500}]
        self.workflow.passes = [{'episode': 1, 'passed': True, 'sequence': 1}]
        self.workflow.usage['sequence'] = 1
        self.before_bodies = copy.deepcopy(self.workflow.approved)
        self.review_hook = lambda result, session, prompt: None
        self.patch_hook = lambda result, prompt: None
        self.authored = None
        ask = self.client.ask

        def respond(prompt, images, output_schema, session, timeout_seconds):
            kind = output_schema['properties']['kind']['const']
            if kind == 'core_patch':
                self.client.calls.append((session, prompt))
                result = {'kind': kind, 'baseSha256': output_schema['properties']['baseSha256']['const'],
                          'patches': [{**TARGET, 'value': '有据可核的新事件'}]}
                self.patch_hook(result, prompt)
                return result
            result = ask(prompt, images, output_schema, session, timeout_seconds)
            if kind == 'core_tables':
                self.authored = copy.deepcopy(result)
            if kind == 'core_review':
                if session.endswith('-0'):
                    self.add_issue(result)
                self.review_hook(result, session, prompt)
            return result

        self.client.ask = respond

    def add_issue(self, result, *, quote='起因与结果', target=None):
        result['passed'] = False
        result['checks']['events']['status'] = 'needs_revision'
        result['issues'] = [{'field': 'events', 'code': 'unsupported', 'quote': quote,
                             'detail': '事件名称超出了已审正文依据',
                             'references': copy.deepcopy(result['checks']['events']['references']),
                             'targets': [copy.deepcopy(target or TARGET)]}]

    def sessions(self):
        return [session for session, _ in self.client.calls]

    def test_valid_patch_preserves_other_cells_and_runs_complete_review_before_success(self):
        reviewed = []

        def review(result, session, prompt):
            current, _ = json.JSONDecoder().raw_decode(prompt.split('待审核心表：', 1)[1])
            reviewed.append(current)

        self.review_hook = review
        core, receipt = self.workflow.make_core([1])
        self.assertEqual(['core-author-0', 'core-review-0-0', 'core-repair-0-1', 'core-review-0-1'], self.sessions())
        expected = copy.deepcopy(self.authored)
        expected['events'][0]['event'] = '有据可核的新事件'
        self.assertEqual([self.authored, expected], reviewed)
        self.assertEqual(v.core(expected, [1]), core)
        self.assertEqual(self.before_bodies, self.workflow.approved)
        self.assertEqual('core-review-0-1', receipt['reviewSession'])
        self.assertEqual(v.digest(expected), receipt['repairPatches'][0]['resultSha256'])
        self.assertEqual(v.digest(self.authored), receipt['repairPatches'][0]['baseSha256'])

    def test_factual_verdict_gate_precedes_any_patch_authorization(self):
        def review(result, session, prompt):
            result['checks']['events']['status'] = 'supported'

        self.review_hook = review
        with patch('core_patch.CorePatchPlan', side_effect=AssertionError('patch plan ran before factual validation')) as plan:
            with self.assertRaisesRegex(WorkflowBlocked, '仍未通过字段/证据检查'):
                self.workflow.make_core([1])
        plan.assert_not_called()
        self.assertNotIn('core-repair-0-1', self.sessions())

    def test_wrong_target_cannot_borrow_a_quote_from_another_column(self):
        def review(result, session, prompt):
            result['issues'][0]['targets'][0]['column'] = 'description'

        self.review_hook = review
        with self.assertRaises(WorkflowBlocked):
            self.workflow.make_core([1])
        self.assertEqual(['core-author-0', 'core-review-0-0', 'core-review-0-0'], self.sessions())
        self.assertEqual(self.before_bodies, self.workflow.approved)

    def test_unapproved_patch_never_returns_whole_table_or_reaches_next_review(self):
        self.patch_hook = lambda result, prompt: result['patches'][0].update(column='description')
        with self.assertRaises(WorkflowBlocked):
            self.workflow.make_core([1])
        self.assertEqual(['core-author-0', 'core-review-0-0', 'core-repair-0-1', 'core-repair-0-1'], self.sessions())
        self.assertEqual(self.before_bodies, self.workflow.approved)
        self.assertEqual('按已审内容归并', self.authored['events'][0]['description'])

    def test_merged_patch_requires_successful_next_full_review(self):
        def review(result, session, prompt):
            if session == 'core-review-0-1':
                self.add_issue(result, quote='有据可核的新事件')

        self.review_hook = review
        with self.assertRaisesRegex(WorkflowBlocked, '仍未核对通过'):
            self.workflow.make_core([1])
        self.assertEqual(['core-author-0', 'core-review-0-0', 'core-repair-0-1', 'core-review-0-1'], self.sessions())
        self.assertFalse((self.ctx.run_dir / 'result.json').exists())

    def test_body_issue_routes_to_body_repair_without_interpreting_core_targets(self):
        self.client.core_body_error = True

        def review(result, session, prompt):
            result['issues'][0]['targets'][0]['rowId'] = 999

        self.review_hook = review
        with patch('core_patch.CorePatchPlan', side_effect=AssertionError('body failure entered core patch')) as plan:
            with self.assertRaises(BodyRevisionRequired) as caught:
                self.workflow.make_core([1])
        plan.assert_not_called()
        self.assertEqual(1, caught.exception.issues[0]['episode'])
        self.assertEqual('content', caught.exception.issues[0]['field'])
        self.assertEqual(['core-author-0', 'core-review-0-0'], self.sessions())

    def test_frozen_approved_file_change_after_patch_blocks_next_stage(self):
        def mutate(result, prompt):
            (self.ctx.run_dir / 'inputs' / 'approved-episodes.json').write_text('{}')

        self.patch_hook = mutate
        with self.assertRaisesRegex(WorkflowBlocked, '已审文件'):
            self.workflow.make_core([1])
        self.assertNotIn('core-review-0-1', self.sessions())
        self.assertEqual(self.before_bodies, self.workflow.approved)

    def test_mapping_scope_failure_bypasses_patch_and_is_saved_for_reanalysis(self):
        fixture = fixtures.ReplacementTests()
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        workflow = Workflow(fixture.ctx, fixture.client)
        workflow.prepare()
        workflow.approved = copy.deepcopy(self.before_bodies)
        workflow.passes = [{'episode': 1, 'passed': True, 'sequence': 1}]
        workflow.usage['sequence'] = 1
        ask = fixture.client.ask

        def respond(prompt, images, output_schema, session, timeout_seconds):
            result = ask(prompt, images, output_schema, session, timeout_seconds)
            if output_schema['properties']['kind']['const'] == 'core_review':
                result['passed'] = False
                result['checks']['mapping']['status'] = 'needs_revision'
                result['issues'] = [{'field': 'mapping', 'code': 'mapping', 'quote': '',
                    'detail': '实际规则适用集号发生冲突', 'targets': [],
                    'references': copy.deepcopy(result['checks']['mapping']['references'])}]
            return result

        fixture.client.ask = respond
        with patch('core_patch.CorePatchPlan', side_effect=AssertionError('mapping failure entered core patch')) as plan:
            with self.assertRaisesRegex(WorkflowBlocked, '对应关系问题'):
                workflow.make_core([1])
        plan.assert_not_called()
        records = [value for key, value in fixture.ctx.checkpoints.items() if key.startswith('mapping-review-')]
        self.assertTrue(any(value['pending'] for value in records))
        self.assertFalse(any(session.startswith('core-repair') for session, _ in fixture.client.calls))


if __name__ == '__main__':
    unittest.main()
