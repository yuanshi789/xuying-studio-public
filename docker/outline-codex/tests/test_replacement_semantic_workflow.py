"""Same-turn semantic findings use the ordinary review/repair/review chain.

These synthetic responses exercise orchestration, not a model's ability to
recognize the prose's meaning. Real blind replay is a separate quality gate.
"""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_workflow as fixtures
import validation as v
from workflow import Workflow, WorkflowBlocked


def payload(prompt, marker):
    return json.JSONDecoder().raw_decode(prompt.split(marker, 1)[1])[0]


class SemanticWorkflowClient:
    def __init__(self, owner):
        self.owner = owner
        self.calls = []
        self.responses = []
        self.reused = []
        self.omit_comparison = None
        self.omit_check = None
        self.rule_only_checks = False
        self.discard_semantic_issue = False
        self.bad_source_quote_attempts = 0
        self.bad_mapping_check_attempts = 0
        self.incomplete_coverage_attempts = 0

    def reuse_review_thread(self, session, previous):
        self.reused.append((session, previous))

    def ask(self, prompt, images, output_schema, session, timeout_seconds):
        self.calls.append((session, prompt, deepcopy(output_schema)))
        self.owner.assertEqual([], images)
        kind = output_schema['properties']['kind']['const']
        if kind in {'body_patch', 'body_fact_patch'}:
            self.owner.assertEqual('unsupported', payload(prompt, '问题：')[0]['code'])
            if kind == 'body_patch':
                self.owner.assertEqual(['content'], payload(prompt, '授权字段：'))
                return {'kind': kind, 'patches': [{'field': 'content', 'value': self.owner.correct['content']}]}
            targets = payload(prompt, '句子补丁授权：')
            replacement = self.owner.correct['content'].split('。', 1)[0] + '。'
            return {'kind': kind, 'patches': [{'id': row['id'], 'value': replacement} for row in targets]}
        self.owner.assertEqual('body_review', kind)
        self.owner.assertIn('semanticComparisons', output_schema['properties'])
        current = payload(prompt, '当前待审稿：')
        index = payload(prompt, '本集完整原文与全部适用规则单元格：')
        source = {row['field']: row for row in index if row['kind'] == 'source'}
        rule = next(row for row in index if row['kind'] == 'rule')
        wrong = '大家都作答' in current['content']
        result = {'kind': kind, 'passed': not wrong, 'checks': [
            {'field': field, 'status': 'needs_revision' if wrong and field == 'content' else 'supported',
             'detail': '逐档核对合成原文及适用规则', 'references': [{'id': source[field]['id']}]} for field in v.TARGETS],
            'ruleChecks': [{'sheetName': '规则', 'rowNumber': 7, 'status': 'needs_revision' if wrong else 'supported',
                            'detail': '核对合成规则中的作答范围', 'references': [{'id': rule['id']}]}],
            'issues': [], 'semanticComparisons': {}}
        result['checks'].append({'field': 'mapping', 'status': 'supported', 'detail': '对应集号明确',
                                  'references': [{'id': rule['id']}]})
        if wrong:
            result['issues'] = [{'field': 'content', 'code': 'unsupported', 'quote': '大家都作答',
                                 'detail': '规则只记载单人作答，正文扩大成全部人的行为。',
                                 'references': [{'id': rule['id']}]}]
        for field in v.TARGETS:
            if field == 'content':
                # Coverage is lexical over the entire current field. Keep the
                # unsupported issue's short quote for linkage, while the
                # comparison itself quotes the complete draft field.
                draft_quote = current[field]
                span = {'id': rule['id'], 'quote': rule['text']}
            else:
                draft_quote = current[field]
                self.owner.assertIn(draft_quote, source[field]['text'])
                span = {'id': source[field]['id'], 'quote': draft_quote}
            result['semanticComparisons'][field] = [{
                'draftQuote': draft_quote, 'dimensions': ['scope', 'group_reaction'] if field == 'content' else ['statement'],
                'sourceSpans': [span], 'verdict': 'unsupported' if wrong and field == 'content' else 'supported',
                'detail': '群体范围扩大' if wrong and field == 'content' else '与该实际原句一致',
                'issueIndexes': [0] if wrong and field == 'content' else []}]
        if not wrong:
            if self.omit_comparison:
                result['semanticComparisons'].pop(self.omit_comparison)
            if self.omit_check:
                result['checks'] = [row for row in result['checks'] if row['field'] != self.omit_check]
        if self.rule_only_checks:
            for check in result['checks']:
                check['references'] = [{'id': rule['id']}]
        if wrong and self.discard_semantic_issue:
            result.update(passed=True, issues=[])
            for check in result['checks'] + result['ruleChecks']:
                check['status'] = 'supported'
            result['semanticComparisons']['content'][0]['issueIndexes'] = []
        if self.bad_source_quote_attempts:
            self.bad_source_quote_attempts -= 1
            result['semanticComparisons']['content'][0]['sourceSpans'][0]['quote'] = '只有戊回答'
        if self.bad_mapping_check_attempts:
            self.bad_mapping_check_attempts -= 1
            result['checks'][-1]['status'] = 'needs_revision'
        if self.incomplete_coverage_attempts:
            self.incomplete_coverage_attempts -= 1
            result['semanticComparisons']['content'][0]['draftQuote'] = current['content'].split('，', 1)[0]
        self.responses.append(deepcopy(result))
        return result


class ReplacementSemanticWorkflowTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.ctx = fixtures.Context(Path(temporary.name))
        prefix = '只有戊作答，甲到场。'
        self.correct = {'episode': 1, 'summary': '甲' * 50, 'synopsis': '乙' * 200,
                        'content': prefix + '丙' * (500 - v.count(prefix))}
        self.draft = {**self.correct, 'content': self.correct['content'].replace('只有戊作答', '大家都作答')}
        source = {'kind': 'original', 'episodes': [deepcopy(self.correct)]}
        self.ctx.request.update(kind='replacement')
        self.ctx.request['input']['source'] = {'document': source, 'documentSha256': v.digest(source)}
        self.client = SemanticWorkflowClient(self)
        self.workflow = Workflow(self.ctx, self.client)
        self.workflow.document('source', 'source', source)
        self.workflow.rows = [{'sheetName': '规则', 'rowNumber': 7,
                               'cells': ['第1集：只有戊作答，甲到场。']}]
        self.workflow.document('replacement-rows', 'rule', self.workflow.rows)
        self.workflow.mapping = {'kind': 'mapping', 'notes': [], 'rows': [
            {'sheetName': '规则', 'rowNumber': 7, 'type': 'rule', 'confidence': 'clear',
             'episodes': [1], 'reason': '合成规则明确对应第1集'}]}

    def approve(self):
        return self.workflow.approve_body(self.draft, writer_session='fixture-import')

    def test_unsupported_comparison_enters_normal_field_repair_and_all_field_recheck(self):
        initial = deepcopy(self.draft)
        result = self.approve()
        self.assertEqual(self.correct, result)
        self.assertEqual(initial, self.draft)
        self.assertEqual(['review-1-0-0', 'repair-1-0-1', 'review-1-0-1'],
                         [session for session, _, _ in self.client.calls])
        self.assertEqual([('review-1-0-1', 'review-1-0-0')], self.client.reused)
        self.assertEqual(['repair-1-0-1'], self.workflow.passes[0]['repairSessions'])
        self.assertEqual('review-1-0-1', self.workflow.passes[0]['reviewSession'])
        for response in self.client.responses:
            self.assertEqual(set(v.TARGETS), set(response['semanticComparisons']))
            self.assertEqual(set(v.TARGETS) | {'mapping'}, {check['field'] for check in response['checks']})
        self.assertFalse(self.client.responses[0]['passed'])
        self.assertTrue(self.client.responses[1]['passed'])
        recheck_prompt = self.client.calls[-1][1]
        old = payload(recheck_prompt, '前轮待核销问题（历史审查定位，不能代替本轮原始证据）：')
        self.assertEqual('大家都作答', old[0]['quote'])
        self.assertEqual('rule', old[0]['references'][0]['kind'])
        self.assertIn('summary、synopsis、content全部字段', recheck_prompt)
        saved = [row['response'] for key, row in self.ctx.checkpoints.items()
                 if key.startswith('model-') and row['response'].get('kind') == 'body_review']
        self.assertEqual(2, len(saved))
        self.assertTrue(all('semanticComparisons' in response for response in saved))
        self.assertEqual(1, len(self.workflow.passes))

    def test_recheck_cannot_omit_unchanged_summary_semantic_comparison(self):
        self.client.omit_comparison = 'summary'
        with self.assertRaises(WorkflowBlocked): self.approve()
        self.assertEqual([], self.workflow.passes)
        self.assertNotIn(self.workflow.body_key(1), self.ctx.checkpoints)

    def test_unresolved_semantics_cannot_be_hidden_behind_an_otherwise_passing_review(self):
        self.client.discard_semantic_issue = True
        with self.assertRaisesRegex(WorkflowBlocked, '语义必须关联问题且不得通过'):
            self.approve()
        self.assertEqual([], self.workflow.passes)
        self.assertTrue(all(session.startswith('review-') for session, _, _ in self.client.calls))
        self.assertNotIn(self.workflow.body_key(1), self.ctx.checkpoints)

    def test_semantic_coverage_does_not_replace_existing_three_field_checks(self):
        self.client.omit_check = 'synopsis'
        with self.assertRaisesRegex(WorkflowBlocked, '遗漏字段'): self.approve()
        self.assertEqual([], self.workflow.passes)

    def test_supported_comparisons_cannot_bypass_existing_source_reference_requirement(self):
        self.client.rule_only_checks = True
        with self.assertRaisesRegex(WorkflowBlocked, '缺少原视频/原文依据'):
            self.workflow.review_body(self.correct, '0-0')
        self.assertEqual([], self.workflow.passes)

    def test_supported_comparisons_leave_program_word_count_gate_intact(self):
        too_short = {**self.correct, 'summary': '甲' * 5}
        checked, issues, _ = self.workflow.review_body(too_short, '0-0')
        self.assertTrue(checked['passed'])
        self.assertEqual([('summary', 'length')], [(issue['field'], issue['code']) for issue in issues])
        self.assertEqual(too_short['summary'], issues[0]['quote'])
        self.assertEqual([], self.workflow.passes)

    def test_bad_source_quote_gets_precise_same_session_feedback_and_full_revalidation(self):
        self.client.bad_source_quote_attempts = 1
        checked, issues, _ = self.workflow.review_body(self.correct, '0-0')
        self.assertTrue(checked['passed'])
        self.assertEqual([], issues)
        self.assertEqual(['review-1-0-0'] * 2, [session for session, _, _ in self.client.calls])
        correction = self.client.calls[-1][1]
        self.assertIn('/semanticComparisons/content/0/sourceSpans/0/quote', correction)
        self.assertIn('错误定位绑定的完整原文字段：', correction)
        self.assertIn('第1集：只有戊作答，甲到场。', correction)
        self.assertIn('不能删除问题或缩减审查', correction)
        saved = [row['response'] for key, row in self.ctx.checkpoints.items() if key.startswith('model-')]
        self.assertEqual(1, len(saved))
        self.assertEqual('第1集：只有戊作答，甲到场。', saved[0]['semanticComparisons']['content'][0]['sourceSpans'][0]['quote'])

    def test_quote_failure_cannot_add_retries_or_silently_accept_after_budget(self):
        self.client.bad_source_quote_attempts = 3
        with self.assertRaisesRegex(WorkflowBlocked, '/semanticComparisons/content/0/sourceSpans/0/quote'):
            self.workflow.review_body(self.correct, '0-0')
        self.assertEqual(['review-1-0-0'] * 2, [session for session, _, _ in self.client.calls])
        self.assertFalse(any(key.startswith('model-') for key in self.ctx.checkpoints))
        self.assertEqual([], self.workflow.passes)

    def test_body_problem_does_not_make_mapping_check_fail_without_a_mapping_issue(self):
        self.client.bad_mapping_check_attempts = 1
        checked, issues, _ = self.workflow.review_body(self.draft, '0-0')
        self.assertFalse(checked['passed'])
        self.assertEqual(['content'], [issue['field'] for issue in issues])
        self.assertEqual(2, len(self.client.calls))
        self.assertIn('checks中mapping的status=needs_revision，但该字段issues数量=0', self.client.calls[-1][1])
        self.assertIn('不能删除真实问题来通过校验', self.client.calls[-1][1])

    def test_coverage_gap_gets_one_precise_same_session_correction_without_editing_body(self):
        self.client.incomplete_coverage_attempts = 1
        before = deepcopy(self.correct)
        checked, issues, _ = self.workflow.review_body(self.correct, '0-0')
        self.assertTrue(checked['passed'])
        self.assertEqual([], issues)
        self.assertEqual(before, self.correct)
        self.assertEqual(['review-1-0-0'] * 2, [session for session, _, _ in self.client.calls])
        prompt = self.client.calls[-1][1]
        gaps = payload(prompt, '检测到的覆盖缺口：')
        self.assertEqual('content', gaps[0]['field'])
        self.assertEqual(self.correct['content'], payload(prompt, '对应的完整当前正文：')['content'])
        self.assertIn('不能仅为补覆盖判supported', prompt)

    def test_coverage_failure_retains_existing_retry_limit_and_never_approves(self):
        self.client.incomplete_coverage_attempts = 3
        with self.assertRaisesRegex(WorkflowBlocked, '未覆盖当前正文全部净字'):
            self.workflow.review_body(self.correct, '0-0')
        self.assertEqual(['review-1-0-0'] * 2, [session for session, _, _ in self.client.calls])
        self.assertFalse(any(key.startswith('model-') for key in self.ctx.checkpoints))
        self.assertEqual([], self.workflow.passes)


if __name__ == '__main__':
    unittest.main()
