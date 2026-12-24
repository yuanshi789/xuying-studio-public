"""Opt-in review transports must not inherit approvals or approve their own edits."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

import validation as v
from run_store import RunnerError
from test_store import request
import test_core_patch_workflow as core_fixture
import test_workflow as fixtures
from workflow import Workflow, WorkflowBlocked


class CoreSuggestionIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = core_fixture.CorePatchWorkflowTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.ctx.request['coreReviewSuggestions'] = True
        manifest = copy.deepcopy(self.fixture.workflow.manifest)
        self.fixture.workflow = Workflow(self.fixture.ctx, self.fixture.client)
        self.fixture.workflow.manifest = manifest
        self.fixture.workflow.approved = copy.deepcopy(self.fixture.before_bodies)
        self.fixture.workflow.passes = [{'episode': 1, 'passed': True, 'sequence': 1}]
        self.fixture.workflow.usage['sequence'] = 1
        self.reviewed = []

        def review(result, session, prompt):
            current, _ = json.JSONDecoder().raw_decode(prompt.split('待审核心表：', 1)[1])
            self.reviewed.append(current)
            if session == 'core-review-0-0':
                result['baseSha256'] = v.digest(current)
                result['suggestedPatches'] = [{**core_fixture.TARGET, 'value': '有据可核的新事件'}]

        self.fixture.review_hook = review

    def test_same_turn_suggestion_removes_repair_call_but_requires_fresh_full_review(self):
        core, receipt = self.fixture.workflow.make_core([1])
        self.assertEqual(['core-author-0', 'core-review-0-0', 'core-review-0-1'], self.fixture.sessions())
        self.assertEqual('有据可核的新事件', core['events'][0]['event'])
        self.assertEqual(self.fixture.before_bodies, self.fixture.workflow.approved)
        self.assertEqual(2, len(self.reviewed))
        self.assertEqual('有据可核的新事件', self.reviewed[1]['events'][0]['event'])
        self.assertEqual('core-review-0-1', receipt['reviewSession'])
        self.assertEqual('core-review-0-0', receipt['repairPatches'][0]['repairSession'])
        self.assertNotEqual(receipt['reviewSession'], receipt['repairPatches'][0]['repairSession'])

    def test_reviewer_suggestion_is_not_its_own_approval(self):
        before = self.fixture.review_hook

        def reject(result, session, prompt):
            before(result, session, prompt)
            if session == 'core-review-0-1':
                self.fixture.add_issue(result, quote='有据可核的新事件')

        self.fixture.review_hook = reject
        with self.assertRaisesRegex(WorkflowBlocked, '仍未核对通过'):
            self.fixture.workflow.make_core([1])
        self.assertFalse((self.fixture.ctx.run_dir / 'result.json').exists())
        self.assertEqual(self.fixture.before_bodies, self.fixture.workflow.approved)

    def test_unauthorized_suggestion_cannot_reach_following_review(self):
        before = self.fixture.review_hook

        def mutate(result, session, prompt):
            before(result, session, prompt)
            if session == 'core-review-0-0':
                result['suggestedPatches'][0]['column'] = 'description'

        self.fixture.review_hook = mutate
        with self.assertRaises(WorkflowBlocked):
            self.fixture.workflow.make_core([1])
        self.assertNotIn('core-review-0-1', self.fixture.sessions())

    def test_protocol_changes_invalidate_previous_body_approval_binding(self):
        enabled = self.fixture.workflow
        self.fixture.ctx.request['coreReviewSuggestions'] = False
        disabled = Workflow(self.fixture.ctx, self.fixture.client)
        self.assertNotEqual(enabled.binding, disabled.binding)
        self.assertNotEqual(enabled.content_binding, disabled.content_binding)


class ReviewProtocolAdmissionTests(unittest.TestCase):
    def test_defaults_are_disabled_and_invalid_values_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            default = request(source)
            self.assertIs(False, default['coreReviewSuggestions'])
            self.assertIs(False, default['compactReplacementReview'])
            self.assertIs(True, request(source, coreReviewSuggestions=True)['coreReviewSuggestions'])
            for field in ('coreReviewSuggestions', 'compactReplacementReview'):
                for invalid in (None, 1, 'true', [], {}):
                    with self.subTest(field=field, value=invalid), self.assertRaises(RunnerError):
                        request(source, **{field: invalid})
            with self.assertRaisesRegex(RunnerError, '仅适用于替换'):
                request(source, compactReplacementReview=True)


class CompactReviewIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.ReplacementTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.fixture.ctx.request['compactReplacementReview'] = True
        self.responses = []
        self.rule_only = False
        ask = self.fixture.client.ask

        def respond(prompt, images, output_schema, session, timeout_seconds):
            result = ask(prompt, images, output_schema, session, timeout_seconds)
            if result['kind'] == 'body_review':
                self.assertIn('compactSemanticComparisons', output_schema['properties'])
                self.assertNotIn('semanticComparisons', output_schema['properties'])
                binding, _ = json.JSONDecoder().raw_decode(prompt.split('语义对照绑定：', 1)[1])
                result['semanticBinding'] = {key: binding[key] for key in
                                             ('version', 'bodySha256', 'evidenceSha256')}
                source = result['checks'][0]['references'][0]['id']
                result['compactSemanticComparisons'] = {
                    field: [{'sentenceId': row['id'], 'verdict': 'supported',
                             'sourceIds': [source], 'issueIndexes': []} for row in rows]
                    for field, rows in binding['sentences'].items()}
                result.pop('semanticComparisons')
                if self.rule_only:
                    for check in result['checks']:
                        if check['field'] != 'mapping':
                            check['references'] = [result['checks'][-1]['references'][0]]
                self.responses.append(copy.deepcopy(result))
            return result

        self.fixture.client.ask = respond

    def test_explicit_compact_transport_keeps_normal_receipt_and_core_order(self):
        output = Workflow(self.fixture.ctx, self.fixture.client).run()
        self.assertEqual('completed', output['status'], output['issues'])
        self.assertTrue(output['receipt']['passed'])
        self.assertTrue(output['receipt']['coreTables']['startedAfterBodiesPassed'])
        self.assertTrue(self.responses)

    def test_compact_sentences_cannot_bypass_existing_source_reference_gate(self):
        self.rule_only = True
        output = Workflow(self.fixture.ctx, self.fixture.client).run()
        self.assertEqual('needs_review', output['status'])
        self.assertFalse(any(session.startswith('core-author') for session, _ in self.fixture.client.calls))


if __name__ == '__main__':
    unittest.main()
