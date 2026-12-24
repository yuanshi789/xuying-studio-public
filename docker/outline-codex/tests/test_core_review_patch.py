"""A review's proposed fix remains unapproved and cannot escape its cells."""
from copy import deepcopy
import unittest
from unittest.mock import patch

import validation as v
from core_patch import CorePatchPlan
from core_review_patch import CoreReviewPatch, CoreReviewPatchError
import test_core_evidence as evidence_fixtures


class CoreReviewPatchTests(unittest.TestCase):
    def setUp(self):
        self.f = evidence_fixtures.CoreEvidenceTests()
        self.f.setUp()
        self.addCleanup(self.f.tearDown)
        self.current = self.f.draft
        self.adapter = CoreReviewPatch(self.current, [9, 10], required_fields=self.f.registry.required_fields)
        self.target = {"op": "set_cell", "table": "characters", "rowId": 1, "column": "outcome"}

    def wire(self, *, issue=True):
        value = self.f.wire()
        value.update(baseSha256=self.adapter.base_sha256, suggestedPatches=[])
        if issue:
            value["passed"] = False
            value["checks"]["characters"]["status"] = "needs_revision"
            value["issues"] = [{"field": "characters", "code": "unsupported", "quote": "结局",
                "detail": "此单元格的当前状态缺乏正文支持", "references": [{"id": self.f.identifier('approved')}],
                "targets": [deepcopy(self.target)]}]
            value["suggestedPatches"] = [{**self.target, "value": "等候证人。"}]
        return value

    def decode_review(self, value):
        return self.f.registry.decode_review(value, repair_targets=True)

    def validate_review(self, canonical):
        return v.review(canonical, self.current, self.f.book, episode=None, kind='core_review',
                        required_rules=self.f.required, approved=self.f.approved)

    def decode(self, value, **callbacks):
        return self.adapter.decode(value, decode_review=callbacks.get('decode_review', self.decode_review),
                                   validate_review=callbacks.get('validate_review', self.validate_review))

    def test_valid_suggestion_preserves_failed_review_and_every_unrelated_cell(self):
        wire = self.wire()
        before_wire, before_core = deepcopy(wire), deepcopy(self.current)
        before_approved = deepcopy(self.f.approved)
        before_files = {doc['file']: self.f.root.joinpath(doc['file']).read_bytes() for doc in self.f.docs}
        result = self.decode(wire)
        expected = deepcopy(before_core)
        expected['characters'][0]['outcome'] = '等候证人。'
        self.assertEqual(expected, result['candidate'])
        self.assertFalse(result['review']['passed'])
        self.assertEqual(1, len(result['review']['issues']))
        self.assertEqual('needs_revision', result['review']['checks'][1]['status'])
        self.assertEqual(before_wire, wire)
        self.assertEqual(before_core, self.current)
        self.assertEqual(before_approved, self.f.approved)
        for file, original in before_files.items():
            self.assertEqual(original, self.f.root.joinpath(file).read_bytes())
        self.assertEqual([self.target], [{key: item[key] for key in self.target} for item in result['targets']])

    def test_existing_factual_validator_runs_before_patch_authorization(self):
        with patch.object(CorePatchPlan, '__init__', side_effect=AssertionError('must not authorize')):
            with self.assertRaisesRegex(v.InvalidOutput, '事实未通过'):
                self.decode(self.wire(), validate_review=lambda value: (_ for _ in ()).throw(v.InvalidOutput('事实未通过')))

    def test_full_review_still_rejects_missing_rule_and_inconsistent_pass(self):
        for change in (lambda value: value.update(ruleChecks=[]), lambda value: value.update(passed=True),
                       lambda value: value['checks']['characters'].update(status='supported')):
            value = self.wire()
            change(value)
            with self.subTest(value=value), self.assertRaises(v.InvalidOutput):
                self.decode(value)

    def test_wrong_sha_extra_body_fields_and_unrecognized_patch_structure_are_rejected(self):
        changes = [lambda value: value.update(baseSha256='0' * 64),
                   lambda value: value.update(approved=[]),
                   lambda value: value['suggestedPatches'][0].update(table='body'),
                   lambda value: value['suggestedPatches'][0].update(passed=True),
                   lambda value: value['suggestedPatches'][0].update(op='replace_table')]
        for change in changes:
            value = self.wire()
            change(value)
            with self.subTest(value=value), self.assertRaises(v.InvalidOutput):
                self.decode(value)

    def test_unauthorized_missing_duplicate_and_noop_patches_are_rejected(self):
        changes = [lambda value: value['suggestedPatches'][0].update(column='identity'),
                   lambda value: value['suggestedPatches'][0].update(rowId=2),
                   lambda value: value.update(suggestedPatches=[]),
                   lambda value: value['suggestedPatches'].append(deepcopy(value['suggestedPatches'][0])),
                   lambda value: value['suggestedPatches'][0].update(value='结局')]
        for change in changes:
            value = self.wire()
            change(value)
            with self.subTest(value=value), self.assertRaises(v.InvalidOutput):
                self.decode(value)

    def test_wrong_authorization_quote_cannot_select_other_cell(self):
        value = self.wire()
        value['issues'][0]['targets'][0]['column'] = 'identity'
        value['suggestedPatches'][0]['column'] = 'identity'
        with self.assertRaisesRegex(v.InvalidOutput, '引文'):
            self.decode(value)

    def test_no_issue_returns_original_pass_but_rejects_a_suggestion(self):
        value = self.wire(issue=False)
        result = self.decode(value)
        self.assertTrue(result['review']['passed'])
        self.assertIsNone(result['candidate'])
        self.assertIsNone(result['patch'])
        self.assertEqual([], result['targets'])
        value['suggestedPatches'] = self.wire()['suggestedPatches']
        with self.assertRaisesRegex(CoreReviewPatchError, '禁止'):
            self.decode(value)

    def test_body_issue_cannot_be_hidden_by_core_patch(self):
        value = self.f.body_issue(self.wire(), self.f.identifier('source'))
        with self.assertRaisesRegex(CoreReviewPatchError, '正文/范围'):
            self.decode(value)
        value['suggestedPatches'] = []
        result = self.decode(value)
        self.assertIsNone(result['candidate'])
        self.assertFalse(result['review']['passed'])
        self.assertEqual(1, len(result['review']['bodyIssues']))
        self.assertEqual(1, len(result['review']['issues']))

    def test_mapping_conflict_cannot_be_hidden_by_core_patch(self):
        value = self.wire()
        value['checks']['mapping']['status'] = 'needs_revision'
        value['issues'].append({'field': 'mapping', 'code': 'mapping', 'quote': '', 'detail': '适用集号有冲突',
            'references': [{'id': self.f.identifier('rule')}], 'targets': []})
        with self.assertRaisesRegex(CoreReviewPatchError, '正文/范围'):
            self.decode(value)
        value['suggestedPatches'] = []
        result = self.decode(value)
        self.assertIsNone(result['candidate'])
        self.assertEqual('mapping', result['review']['issues'][1]['field'])

    def test_decoder_cannot_drop_issue_or_flip_judgment(self):
        for change in (lambda value: value.update(issues=[]), lambda value: value.update(passed=True),
                       lambda value: value['checks'][1].update(detail='改写结论')):
            def changed_decoder(wire):
                canonical = self.decode_review(wire)
                change(canonical)
                return canonical
            with self.subTest(change=change), self.assertRaisesRegex(CoreReviewPatchError, '不能改变'):
                self.decode(self.wire(), decode_review=changed_decoder)

    def test_validator_cannot_mutate_findings_after_validation(self):
        def changed_validator(value):
            self.validate_review(value)
            value['issues'] = []
        with self.assertRaisesRegex(CoreReviewPatchError, '改变了'):
            self.decode(self.wire(), validate_review=changed_validator)

    def test_schema_snapshot_and_constructor_inputs_are_detached(self):
        current = deepcopy(self.current)
        adapter = CoreReviewPatch(current, [9, 10], required_fields=self.f.registry.required_fields)
        current['characters'][0]['outcome'] = '调用方的其他改动'
        one = adapter.schema()
        one['properties']['suggestedPatches']['items']['anyOf'].clear()
        self.assertTrue(adapter.schema()['properties']['suggestedPatches']['items']['anyOf'])
        result = adapter.decode(self.wire(), decode_review=self.decode_review, validate_review=self.validate_review)
        self.assertEqual('等候证人。', result['candidate']['characters'][0]['outcome'])
        self.assertEqual('调用方的其他改动', current['characters'][0]['outcome'])

    def test_targeted_note_relocation_preserves_original_notes(self):
        self.current['notes'] = ['已有说明']
        self.adapter = CoreReviewPatch(self.current, [9, 10], required_fields=self.f.registry.required_fields)
        value = self.wire()
        value['issues'][0]['code'] = 'note_in_content'
        added = {'op': 'append_note', 'table': 'notes', 'rowId': 2, 'column': 'text'}
        value['issues'][0]['targets'].append(added)
        value['suggestedPatches'].append({**added, 'value': '移出的说明'})
        result = self.decode(value)
        self.assertEqual(['已有说明', '移出的说明'], result['candidate']['notes'])
        self.assertEqual(['已有说明'], self.current['notes'])

    def test_add_row_requires_explicit_missing_issue_and_preserves_existing_row(self):
        value = self.wire()
        target = {'op': 'add_row', 'table': 'characters', 'rowId': 2, 'column': '*'}
        value['issues'][0].update(code='missing', quote='', targets=[target])
        row = {**deepcopy(self.current['characters'][0]), 'id': 2, 'name': '守卫'}
        value['suggestedPatches'] = [{**target, 'value': row}]
        result = self.decode(value)
        self.assertEqual(self.current['characters'] + [row], result['candidate']['characters'])
        value['suggestedPatches'][0]['value']['id'] = 3
        with self.assertRaises(v.InvalidOutput):
            self.decode(value)

    def test_delete_note_has_no_value_and_only_deletes_authorized_original_position(self):
        self.current['notes'] = ['错误说明', '保留说明']
        self.adapter = CoreReviewPatch(self.current, [9, 10], required_fields=self.f.registry.required_fields)
        value = self.wire()
        value['checks']['characters']['status'] = 'supported'
        value['checks']['notes']['status'] = 'needs_revision'
        target = {'op': 'delete_note', 'table': 'notes', 'rowId': 1, 'column': 'text'}
        value['issues'][0].update(field='notes', quote='错误说明', targets=[target])
        value['suggestedPatches'] = [target]
        self.assertEqual(['保留说明'], self.decode(value)['candidate']['notes'])
        value['suggestedPatches'][0]['value'] = ''
        with self.assertRaises(v.InvalidOutput):
            self.decode(value)

    def test_callbacks_are_required_and_invalid_episode_scope_is_rejected(self):
        with self.assertRaises(CoreReviewPatchError):
            self.adapter.decode(self.wire(), decode_review=None, validate_review=self.validate_review)
        for episodes in ([], [9, 9], [True], [0]):
            with self.subTest(episodes=episodes), self.assertRaises(CoreReviewPatchError):
                CoreReviewPatch(self.current, episodes)


if __name__ == '__main__':
    unittest.main()
