import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import validation as v
from workflow import Workflow, WorkflowBlocked
import test_workflow as fixtures


def next_revision(context):
    previous = copy.deepcopy(context.checkpoints)
    context.checkpoints.clear()
    context.load_previous_checkpoint = lambda key: copy.deepcopy(previous.get(key))
    context.request['revision'] += 1
    context.request['input']['resumeFromRunId'] = 'b' * 32
    context.request['input']['previousInputFingerprint'] = context.request['inputFingerprint']
    context.request['inputFingerprint'] = 'd' * 64


class PendingReviewTests(unittest.TestCase):
    setUp = fixtures.WorkflowTests.setUp
    tearDown = fixtures.WorkflowTests.tearDown

    def test_new_revision_repairs_latest_draft_with_saved_feedback_then_independently_reviews(self):
        self.ctx.request['maxRepairRounds'] = 1
        ask = self.client.ask

        def response(prompt, images, output_schema, session, timeout_seconds):
            result = ask(prompt, images, output_schema, session, timeout_seconds)
            if result['kind'] == 'body_patch' and self.ctx.request['revision']:
                result['patches'][0]['value'] = '戊' * 500
            if result['kind'] == 'body_review' and not self.ctx.request['revision']:
                draft = json.JSONDecoder().raw_decode(prompt.split('\n当前待审稿：')[1])[0]
                result['passed'] = False
                result['issues'] = [{'field': 'content', 'code': 'attribution', 'quote': draft['content'],
                    'detail': '二狗反驳汐汐，当前正文反向归属', 'references': [fixtures.ref(self.frame)]}]
                next(row for row in result['checks'] if row['field'] == 'content')['status'] = 'needs_revision'
            return result

        with patch.object(self.client, 'ask', side_effect=response):
            first = Workflow(self.ctx, self.client).run()
            self.assertEqual('needs_review', first['status'], first['issues'])
            self.assertEqual('丁' * 500, first['preview']['episodes'][0]['content'])
            next_revision(self.ctx)
            self.client.calls.clear()
            output = Workflow(self.ctx, self.client).run()
        self.assertEqual('completed', output['status'], output['issues'])
        self.assertEqual('戊' * 500, output['result']['episodes'][0]['content'])
        sessions = [name for name, _ in self.client.calls]
        self.assertNotIn('body-1', sessions)
        self.assertLess(sessions.index('resume-repair-1-1'), sessions.index('review-1-0-0'))
        prompt = dict(self.client.calls)['resume-repair-1-1']
        self.assertIn('丁' * 500, prompt)
        self.assertIn('二狗反驳汐汐，当前正文反向归属', prompt)
        self.assertTrue(output['receipt']['passed'])

    def test_core_feedback_invalidates_old_body_pass_before_budget_stop(self):
        self.ctx.request['maxRepairRounds'] = 0
        self.client.core_body_error = True
        first = Workflow(self.ctx, self.client).run()
        self.assertEqual('needs_review', first['status'])
        self.assertTrue(any(key.startswith('approved-body-') for key in self.ctx.checkpoints))
        next_revision(self.ctx)
        self.client.calls.clear()
        output = Workflow(self.ctx, self.client).run()
        self.assertEqual('completed', output['status'], output['issues'])
        self.assertEqual('丁' * 500, output['result']['episodes'][0]['content'])
        sessions = [name for name, _ in self.client.calls]
        self.assertNotIn('body-1', sessions)
        self.assertIn('resume-repair-1-1', sessions)
        self.assertIn('review-1-0-0', sessions)

    def test_pending_checkpoint_cannot_cross_runtime_or_be_tampered(self):
        workflow = Workflow(self.ctx, self.client)
        draft = {'episode': 1, 'summary': '甲' * 50, 'synopsis': '乙' * 200, 'content': '丙' * 500}
        workflow.save_pending_body(draft, writer_session='body-1')
        original_key = workflow.pending_body_key(1)
        self.ctx.runtime_identity['runtimeFingerprint'] = 'e' * 64
        self.assertIsNone(Workflow(self.ctx, self.client).load_pending_body(1))
        self.ctx.runtime_identity['runtimeFingerprint'] = 'c' * 64
        self.ctx.checkpoints[original_key]['body']['content'] = '篡改内容'
        with self.assertRaisesRegex(WorkflowBlocked, '检查点不匹配'):
            Workflow(self.ctx, self.client).load_pending_body(1)

    def test_approved_bodies_survive_more_than_one_automatic_revision(self):
        self.ctx.request['maxRepairRounds'] = 0
        self.assertEqual('completed', Workflow(self.ctx, self.client).run()['status'])
        next_revision(self.ctx)
        self.client.fail_core = True
        self.assertEqual('needs_review', Workflow(self.ctx, self.client).run()['status'])
        next_revision(self.ctx)
        self.client.fail_core = False
        self.client.calls.clear()
        output = Workflow(self.ctx, self.client).run()
        self.assertEqual('completed', output['status'], output['issues'])
        self.assertFalse(any(name.startswith(('body-', 'review-', 'identity-')) for name, _ in self.client.calls))

    def test_mapping_feedback_is_never_resolved_by_rewriting_a_guess(self):
        workflow = Workflow(self.ctx, self.client)
        draft = {'episode': 1, 'summary': '甲' * 50, 'synopsis': '乙' * 200, 'content': '丙' * 500}
        workflow.save_pending_body(draft, writer_session='body-1', issues=[
            {'field': 'mapping', 'code': 'mapping', 'quote': '', 'detail': '替换范围冲突', 'references': []}])
        with self.assertRaisesRegex(WorkflowBlocked, '不能通过猜测'):
            workflow.resume_pending_body(workflow.load_pending_body(1))
        self.assertEqual([], self.client.calls)


class ReplacementResumeTests(unittest.TestCase):
    setUp = fixtures.ReplacementTests.setUp
    tearDown = fixtures.ReplacementTests.tearDown

    def test_generated_mapping_and_identical_supplied_mapping_share_checkpoints(self):
        first = Workflow(self.ctx, self.client).run()
        self.assertEqual('completed', first['status'], first['issues'])
        self.ctx.request['input']['mapping'] = copy.deepcopy(first['mapping'])
        next_revision(self.ctx)
        self.client.calls.clear()
        output = Workflow(self.ctx, self.client).run()
        self.assertEqual('completed', output['status'], output['issues'])
        self.assertFalse(any(name.startswith(('body-', 'review-', 'mapping')) for name, _ in self.client.calls))

    def test_changed_mapping_cannot_reuse_previous_body_approval(self):
        workflow = Workflow(self.ctx, self.client)
        workflow.prepare()
        original_key = workflow.body_key(1)
        self.ctx.request['input']['mapping'] = copy.deepcopy(workflow.mapping)
        self.ctx.request['input']['mapping']['rows'][0]['reason'] = '重新核实后的替换对应关系'
        changed = Workflow(self.ctx, self.client)
        changed.prepare()
        self.assertNotEqual(original_key, changed.body_key(1))

    def reject_mapping_once(self, stage):
        ask = self.client.ask

        def response(prompt, images, output_schema, session, timeout_seconds):
            result = ask(prompt, images, output_schema, session, timeout_seconds)
            if result['kind'] == stage and not self.ctx.request['revision']:
                checked = (result['checks']['mapping'] if stage == 'core_review'
                           else next(row for row in result['checks'] if row['field'] == 'mapping'))
                checked['status'] = 'needs_revision'
                result['passed'] = False
                result['issues'] = [{'field': 'mapping', 'code': 'mapping', 'quote': '',
                    'detail': '规则第7行疑似误把事件编号当集号，须重查原文对应事件',
                    'references': checked['references']}]
                if stage == 'core_review':
                    result['issues'][0]['targets'] = []
            return result

        return patch.object(self.client, 'ask', side_effect=response)

    def assert_mapping_reanalyzed_after(self, stage):
        with self.reject_mapping_once(stage):
            first = Workflow(self.ctx, self.client).run()
            self.assertEqual('needs_review', first['status'], first['issues'])
            self.assertEqual('clear', first['mapping']['rows'][0]['confidence'])
            self.assertTrue(first['result']['episodes'])
            self.ctx.request['input']['mapping'] = copy.deepcopy(first['mapping'])
            next_revision(self.ctx)
            request = copy.deepcopy(self.ctx.request)
            self.client.calls.clear()
            output = Workflow(self.ctx, self.client).run()
        self.assertEqual('completed', output['status'], output['issues'])
        calls = dict(self.client.calls)
        self.assertIn('mapping', calls)
        self.assertIn('误把事件编号当集号', calls['mapping'])
        self.assertIn('绝非用户确认', calls['mapping'])
        self.assertIn('body-1', calls)
        self.assertIn('review-1-0-0', calls)
        self.assertFalse(any(name.startswith('resume-repair-') for name in calls))
        self.assertEqual(request, self.ctx.request)
        self.assertEqual(request['inputFingerprint'], output['receipt']['inputFingerprint'])

    def test_body_mapping_feedback_reanalyzes_clear_mapping_and_reviews_new_body(self):
        self.assert_mapping_reanalyzed_after('body_review')

    def test_core_mapping_feedback_reanalyzes_clear_mapping_and_invalidates_body_pass(self):
        self.assert_mapping_reanalyzed_after('core_review')

    def test_reanalyzed_ambiguous_mapping_never_reaches_body_and_keeps_feedback(self):
        with self.reject_mapping_once('body_review'):
            first = Workflow(self.ctx, self.client).run()
        self.assertEqual('needs_review', first['status'])
        self.ctx.request['input']['mapping'] = copy.deepcopy(first['mapping'])
        self.client.ambiguous = True
        for _ in range(2):
            next_revision(self.ctx)
            self.client.calls.clear()
            output = Workflow(self.ctx, self.client).run()
            self.assertEqual('needs_review', output['status'])
            self.assertFalse(output['receipt']['passed'])
            self.assertEqual('ambiguous', output['mapping']['rows'][0]['confidence'])
            self.assertEqual(['mapping'], [name for name, _ in self.client.calls])
            self.assertIn('误把事件编号当集号', self.client.calls[0][1])


if __name__ == '__main__':
    unittest.main()
