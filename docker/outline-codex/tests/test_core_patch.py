"""Review authorization, immutable cells and atomic whole-core validation."""
import copy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import validation as v
from core_patch import CorePatchError, CorePatchPlan, review_target_schema


def draft():
    return {"kind": "core_tables", "events": [
        {"id": 20, "event": "追查证人", "episodes": "9-10", "characters": "守卫",
         "description": "守卫寻找失踪者。", "result": "证人仍被关押。"},
        {"id": 3, "event": "询问商人", "episodes": "10", "characters": "商人",
         "description": "商人交代线索。", "result": "守卫继续追查。"}],
        "characters": [
            {"id": 7, "name": "守卫", "identity": "城门守卫", "traits": "谨慎",
             "arc": "追查失踪者。", "outcome": "寻找证人。"},
            {"id": 2, "name": "商人", "identity": "布商", "traits": "机警",
             "arc": "提供线索。", "outcome": "回到店铺。"}],
        "notes": ["第一条原有备注。", "第二条原有备注。", "第三条原有备注。"]}


def target(op="set_cell", table="characters", row_id=7, column="outcome"):
    return {"op": op, "table": table, "rowId": row_id, "column": column}


def issue(*targets, field="characters", code="unsupported", quote="寻找证人。"):
    return {"field": field, "code": code, "quote": quote, "detail": "独审明确定位的问题",
            "references": [], "targets": list(targets or [target()])}


def response(plan, *patches):
    return {"kind": "core_patch", "baseSha256": plan.base_sha256, "patches": list(patches)}


class CorePatchTests(unittest.TestCase):
    def setUp(self):
        self.current = draft()
        self.episodes = [9, 10]

    def plan(self, *issues):
        return CorePatchPlan(self.current, list(issues or [issue()]), self.episodes)

    def test_exact_cell_uses_stable_row_id_and_keeps_all_other_cells(self):
        before = copy.deepcopy(self.current)
        plan = self.plan()
        patch_value = response(plan, {**target(), "value": "守在城门。"})
        original_patch = copy.deepcopy(patch_value)
        result = plan.apply(patch_value, current=self.current)
        expected = copy.deepcopy(before)
        expected["characters"][0]["outcome"] = "守在城门。"
        self.assertEqual(expected, result)
        self.assertEqual(before, self.current)
        self.assertEqual(original_patch, patch_value)
        self.assertEqual(v.digest(before), plan.base_sha256)
        self.assertEqual("core_tables", result["kind"])
        self.assertEqual([{**target(), "current": "寻找证人。", "issueIndexes": [0]}], plan.index())

    def test_unknown_duplicate_missing_and_extra_patch_targets_are_rejected(self):
        plan = self.plan()
        good = {**target(), "value": "守在城门。"}
        bad_targets = [[], [good, good], [{**good, "rowId": 999}], [{**good, "column": "identity"}],
                       [{**good, "table": "events"}], [{**good, "op": "delete_row", "column": "*"}],
                       [{**good, "ignored": "extra"}], [{**good, "rowId": True}]]
        before = copy.deepcopy(self.current)
        for targets in bad_targets:
            with self.subTest(targets=targets), self.assertRaises(v.InvalidOutput):
                plan.apply(response(plan, *targets), current=self.current)
        self.assertEqual(before, self.current)

    def test_any_change_to_whole_current_core_or_wire_sha_rejects_stale_patch(self):
        plan = self.plan()
        answer = response(plan, {**target(), "value": "守在城门。"})
        changes = [lambda value: value['events'].reverse(),
                   lambda value: value['notes'].append('新增备注。'),
                   lambda value: value['characters'][1].update(traits='和善'),
                   lambda value: value.update(kind='other')]
        for change in changes:
            current = copy.deepcopy(self.current)
            change(current)
            with self.subTest(current=current), self.assertRaisesRegex(CorePatchError, '过期'):
                plan.apply(answer, current=current)
        answer['baseSha256'] = '0' * 64
        with self.assertRaises(v.InvalidOutput):
            plan.apply(answer, current=self.current)

    def test_authorization_cannot_use_another_person_or_cell_quote(self):
        for change in (dict(rowId=2), dict(column='traits'), dict(table='events', rowId=20, column='result')):
            wrong = {**target(), **change}
            with self.subTest(target=wrong), self.assertRaises(v.InvalidOutput):
                self.plan(issue(wrong))

    def test_missing_quote_cannot_guess_existing_cell_note_or_row(self):
        for current_target, field in [(target(), 'characters'),
                (target('set_note', 'notes', 1, 'text'), 'notes'),
                (target('delete_note', 'notes', 1, 'text'), 'notes'),
                (target('delete_row', 'characters', 7, '*'), 'characters')]:
            with self.subTest(target=current_target), self.assertRaises(CorePatchError):
                self.plan(issue(current_target, field=field, code='missing', quote=''))

    def test_same_quote_may_authorize_multiple_cells_only_when_each_contains_it(self):
        self.current['characters'][1]['outcome'] = '寻找证人。'
        second = target(row_id=2)
        plan = self.plan(issue(target(), second))
        result = plan.apply(response(plan, {**target(), 'value': '守在城门。'},
                                    {**second, 'value': '回到店铺。'}), current=self.current)
        self.assertEqual(['守在城门。', '回到店铺。'], [row['outcome'] for row in result['characters']])
        with self.assertRaisesRegex(CorePatchError, '引文'):
            self.plan(issue(target(), target(row_id=2, column='traits')))

    def test_issues_must_explicitly_authorize_targets_without_prose_fallback(self):
        no_targets = issue()
        del no_targets['targets']
        for value in (no_targets, {**issue(), 'targets': []}, issue(field='mapping', code='mapping'),
                      issue(field='content'), {**issue(), 'unknown': 1}):
            with self.subTest(value=value), self.assertRaises(CorePatchError):
                self.plan(value)

    def test_note_in_content_requires_explicit_append_and_preserves_old_notes(self):
        text = '原片未展示后续结果。'
        self.current['characters'][0]['outcome'] = text
        append = target('append_note', 'notes', 4, 'text')
        plan = self.plan(issue(target(), append, code='note_in_content', quote=text))
        result = plan.apply(response(plan, {**target(), 'value': '仍在寻找证人。'},
                                    {**append, 'value': text}), current=self.current)
        self.assertEqual(self.current['notes'] + [text], result['notes'])
        self.assertEqual('仍在寻找证人。', result['characters'][0]['outcome'])
        no_append = self.plan(issue(code='note_in_content', quote=text))
        with self.assertRaises(v.InvalidOutput):
            no_append.apply(response(no_append, {**target(), 'value': '仍在寻找证人。'},
                                     {**append, 'value': text}), current=self.current)
        with self.assertRaisesRegex(CorePatchError, '原内容位置'):
            self.plan(issue(append, code='note_in_content', quote=text))

    def test_non_note_issue_cannot_authorize_notes_append_or_other_table(self):
        append = target('append_note', 'notes', 4, 'text')
        with self.assertRaisesRegex(CorePatchError, '所属表'):
            self.plan(issue(target(), append))
        with self.assertRaisesRegex(CorePatchError, '遗漏或移出'):
            self.plan(issue(append, field='notes', quote='原有备注'))

    def test_note_set_delete_and_append_apply_to_original_positions_without_drift(self):
        first = target('delete_note', 'notes', 1, 'text')
        second = target('delete_note', 'notes', 2, 'text')
        third = target('set_note', 'notes', 3, 'text')
        fourth = target('append_note', 'notes', 4, 'text')
        plan = self.plan(issue(first, field='notes', quote='第一条原有备注。'),
                         issue(second, field='notes', quote='第二条原有备注。'),
                         issue(third, field='notes', quote='第三条原有备注。'),
                         issue(fourth, field='notes', code='missing', quote=''))
        result = plan.apply(response(plan, {**third, 'value': '第三条新备注。'}, first,
                                    {**fourth, 'value': '第四条新增备注。'}, second), current=self.current)
        self.assertEqual(['第三条新备注。', '第四条新增备注。'], result['notes'])

    def test_note_append_positions_cannot_overwrite_or_skip_original_positions(self):
        for row_id in (1, 3, 5, 0):
            with self.subTest(row_id=row_id), self.assertRaises(v.InvalidOutput):
                self.plan(issue(target('append_note', 'notes', row_id, 'text'),
                                field='notes', code='missing', quote=''))

    def test_whole_row_add_delete_need_explicit_authorization_and_preserve_survivor_ids(self):
        remove = target('delete_row', 'events', 20, '*')
        add = target('add_row', 'events', 21, '*')
        plan = self.plan(issue(remove, field='events', quote='守卫寻找失踪者。'),
                         issue(add, field='events', code='missing', quote=''))
        new_row = {**self.current['events'][0], 'id': 21, 'event': '守住城门'}
        result = plan.apply(response(plan, {**add, 'value': new_row}, remove), current=self.current)
        self.assertEqual([3, 21], [row['id'] for row in result['events']])
        self.assertEqual(self.current['events'][1], result['events'][0])
        self.assertEqual(self.current['characters'], result['characters'])
        self.assertEqual(self.current['notes'], result['notes'])
        for bad in ({**new_row, 'id': 22}, {**new_row, 'unexpected': 'x'}, {**new_row, 'episodes': '11'}):
            with self.subTest(row=bad), self.assertRaises(v.InvalidOutput):
                plan.apply(response(plan, {**add, 'value': bad}, remove), current=self.current)

    def test_whole_row_delete_must_quote_that_row(self):
        with self.assertRaisesRegex(CorePatchError, '引文'):
            self.plan(issue(target('delete_row', 'events', 3, '*'), field='events', quote='守卫寻找失踪者。'))

    def test_duplicate_ids_and_new_id_collisions_are_rejected(self):
        for row_id in (20, 0):
            with self.subTest(row_id=row_id), self.assertRaises(CorePatchError):
                self.plan(issue(target('add_row', 'events', row_id, '*'), field='events', code='missing', quote=''))
        self.current['events'][1]['id'] = 20
        with self.assertRaisesRegex(CorePatchError, '行号重复'):
            self.plan()

    def test_conflicting_operations_and_duplicate_authorization_are_rejected(self):
        delete = target('delete_row', 'characters', 7, '*')
        cases = [(issue(target(), target()),), (issue(), issue(delete)),
                 (issue(target('set_note', 'notes', 1, 'text'), field='notes', quote='第一条'),
                  issue(target('delete_note', 'notes', 1, 'text'), field='notes', quote='第一条'))]
        for issues in cases:
            with self.subTest(issues=issues), self.assertRaises(CorePatchError):
                self.plan(*issues)

    def test_multiple_independent_issues_may_share_one_cell_but_patch_is_unique(self):
        plan = self.plan(issue(), issue(code='cause'))
        self.assertEqual([0, 1], plan.index()[0]['issueIndexes'])
        result = plan.apply(response(plan, {**target(), 'value': '守在城门。'}), current=self.current)
        self.assertEqual('守在城门。', result['characters'][0]['outcome'])

    def test_full_core_validation_still_rejects_empty_tables_bad_episode_and_notes_leak(self):
        cases = [(target(), 'characters', '寻找证人。', ''),
                 (target(), 'characters', '寻找证人。', '原片未展示结局。'),
                 (target(table='events', row_id=20, column='episodes'), 'events', '9-10', '11')]
        before = copy.deepcopy(self.current)
        for address, field, quote, value in cases:
            plan = self.plan(issue(address, field=field, quote=quote))
            with self.subTest(value=value), self.assertRaises(v.InvalidOutput):
                plan.apply(response(plan, {**address, 'value': value}), current=self.current)
        self.assertEqual(before, self.current)
        remove_a, remove_b = target('delete_row', 'events', 20, '*'), target('delete_row', 'events', 3, '*')
        plan = self.plan(issue(remove_a, field='events', quote='追查证人'),
                         issue(remove_b, field='events', quote='询问商人'))
        with self.assertRaisesRegex(v.InvalidOutput, '不能为空'):
            plan.apply(response(plan, remove_a, remove_b), current=self.current)

    def test_empty_traits_remain_valid_and_noop_is_rejected(self):
        address = target(column='traits')
        plan = self.plan(issue(address, quote='谨慎'))
        result = plan.apply(response(plan, {**address, 'value': ''}), current=self.current)
        self.assertEqual('', result['characters'][0]['traits'])
        with self.assertRaisesRegex(CorePatchError, '实质修订'):
            plan.apply(response(plan, {**address, 'value': '谨慎'}), current=self.current)

    def test_plan_schema_and_index_are_detached_and_merge_calls_whole_core_validator(self):
        issues = [issue()]
        plan = CorePatchPlan(self.current, issues, self.episodes)
        issues[0]['targets'][0]['column'] = 'identity'
        index = plan.index()
        index[0]['column'] = 'name'
        schema = plan.schema()
        schema['properties']['patches']['items']['anyOf'][0]['properties']['value']['type'] = 'integer'
        schema['properties']['patches']['items']['anyOf'].clear()
        answer = response(plan, {**target(), 'value': '守在城门。'})
        with patch.object(v, 'core', wraps=v.core) as validate:
            result = plan.apply(answer, current=self.current)
        validate.assert_called_once_with(result, self.episodes)
        self.assertEqual('outcome', plan.index()[0]['column'])
        self.assertEqual({'type': 'string'}, v.TEXT)

    def test_review_target_schema_rejects_id_cells_unknown_tables_and_raw_paths(self):
        for address in (target(column='id'), target(column='characters[0].outcome'),
                        target(table='body'), target('replace_table'), target(row_id=True)):
            with self.subTest(address=address), self.assertRaises(v.InvalidOutput):
                v.conform(address, review_target_schema())


if __name__ == '__main__':
    unittest.main()
