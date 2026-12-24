"""Core issue wire shapes match the unchanged factual-review gates."""
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import validation as v
from core_evidence import CoreEvidenceError, core_review_schema
import test_core_evidence as fixtures


class AnyOfConformTests(unittest.TestCase):
    def test_anyof_accepts_any_complete_branch_without_mutating_input(self):
        contract = {"anyOf": [
            v.obj({"field": {"enum": ["events"]}, "code": {"enum": ["rule"]}}),
            v.obj({"field": {"enum": ["mapping"]}, "code": {"enum": ["mapping"]}})]}
        for value in ({"field": "events", "code": "rule"}, {"field": "mapping", "code": "mapping"}):
            before = copy.deepcopy(value)
            v.conform(value, contract)
            self.assertEqual(before, value)
        for value in ({"field": "events", "code": "mapping"}, {"field": "mapping", "code": "rule"},
                      {"field": "events"}, {"field": "events", "code": "rule", "extra": True}, [], None):
            with self.subTest(value=value), self.assertRaises(v.InvalidOutput):
                v.conform(value, contract)

    def test_nested_anyof_and_sibling_constraints_all_remain_enforced(self):
        contract = v.obj({"values": v.arr({"type": "string", "anyOf": [
            {"enum": ["allowed", 7]}, {"const": "other"}]})})
        v.conform({"values": ["allowed", "other"]}, contract)
        for value in ({"values": [7]}, {"values": ["unknown"]}, {"values": "allowed"}):
            with self.subTest(value=value), self.assertRaises(v.InvalidOutput):
                v.conform(value, contract)
        with self.assertRaises(v.InvalidOutput):
            v.conform("anything", {"anyOf": []})
        # anyOf permits overlapping matches; it is not oneOf.
        v.conform("shared", {"anyOf": [v.TEXT, {"const": "shared"}]})


class CoreIssueContractTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.CoreEvidenceTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)

    def issue(self, field, code):
        return {"field": field, "code": code, "quote": "" if field == "mapping" else "核心事件",
                "detail": "独审的原始内容问题必须保留", "references": [
                    {"id": self.fixture.identifier("rule" if field == "mapping" else "approved")}]}

    def test_invalid_fields_and_code_pairs_fail_at_wire_schema_before_reference_decode(self):
        for field, code in (("characters[0].traits", "unsupported"), ("notes[2]", "mapping"),
                            ("notes", "mapping"), ("events", "mapping"), ("characters", "mapping"),
                            ("mapping", "rule"), ("summary", "unsupported"), ("unknown", "missing")):
            with self.subTest(field=field, code=code):
                wire = self.fixture.wire()
                wire["issues"] = [self.issue(field, code)]
                before = copy.deepcopy(wire)
                with self.assertRaises(v.InvalidOutput):
                    self.fixture.registry.decode_review(wire)
                self.assertEqual(before, wire)

    def test_schema_limits_body_issue_location_and_codes_to_existing_review_contract(self):
        for field, code in (("events", "unsupported"), ("content[0]", "attribution"),
                            ("content", "mapping"), ("content", "length")):
            with self.subTest(field=field, code=code):
                wire = self.fixture.body_issue(self.fixture.wire(), self.fixture.identifier("source"))
                wire["bodyIssues"][0].update(field=field, code=code)
                before = copy.deepcopy(wire)
                with self.assertRaises(v.InvalidOutput):
                    self.fixture.registry.decode_review(wire)
                self.assertEqual(before, wire)
        wire = self.fixture.body_issue(self.fixture.wire(), self.fixture.identifier("source"))
        wire["bodyIssues"][0]["code"] = "rule"
        canonical = self.fixture.validate(wire)
        self.assertFalse(canonical["passed"])
        self.assertEqual("rule", canonical["bodyIssues"][0]["code"])
        self.assertEqual("原始正文9", canonical["bodyIssues"][0]["references"][0]["quote"])

    def test_original_schema_has_no_mapping_issue_branch(self):
        self.fixture.registry = self.fixture.make_registry(original=True)
        wire = self.fixture.wire(original=True)
        wire["issues"] = [{"field": "mapping", "code": "mapping", "quote": "",
                           "detail": "不能无规则创建范围冲突", "references": [
                               {"id": self.fixture.identifier("approved")}]}]
        with self.assertRaises(v.InvalidOutput):
            self.fixture.registry.decode_review(wire)
        schema = core_review_schema()
        self.assertEqual(["events", "characters", "notes"],
                         schema["properties"]["issues"]["items"]["properties"]["field"]["enum"])

    def test_content_rule_issue_preserves_failure_and_does_not_change_mapping_verdict(self):
        wire = self.fixture.wire()
        wire["passed"] = False
        wire["checks"]["events"]["status"] = "needs_revision"
        wire["issues"] = [self.issue("events", "rule")]
        wire["issues"][0]["references"].append({"id": self.fixture.identifier("rule")})
        before = copy.deepcopy(wire)
        canonical = self.fixture.validate(wire)
        self.assertEqual(before, wire)
        self.assertFalse(canonical["passed"])
        self.assertEqual(("events", "rule", "核心事件", before["issues"][0]["detail"]),
                         tuple(canonical["issues"][0][key] for key in ("field", "code", "quote", "detail")))
        self.assertEqual(["approved", "rule"], [row["kind"] for row in canonical["issues"][0]["references"]])
        self.assertEqual("supported", next(row["status"] for row in canonical["checks"] if row["field"] == "mapping"))
        wire["checks"]["mapping"]["status"] = "needs_revision"
        with self.assertRaisesRegex(v.InvalidOutput, "字段结论与问题定位不一致"):
            self.fixture.validate(wire)

    def test_real_scope_conflict_remains_a_failed_mapping_issue(self):
        wire = self.fixture.wire()
        wire["passed"] = False
        wire["checks"]["mapping"]["status"] = "needs_revision"
        wire["issues"] = [self.issue("mapping", "mapping")]
        canonical = self.fixture.validate(wire)
        self.assertFalse(canonical["passed"])
        self.assertEqual(("mapping", "mapping", ""), tuple(canonical["issues"][0][key]
                                                         for key in ("field", "code", "quote")))
        self.assertEqual("rule", canonical["issues"][0]["references"][0]["kind"])

    def test_explicit_repair_protocol_decodes_facts_unchanged_and_keeps_issue_order(self):
        wire = self.fixture.wire()
        wire['passed'] = False
        wire['checks']['events']['status'] = 'needs_revision'
        wire['issues'] = [{**self.issue('events', 'unsupported'), 'detail': f'问题{index}',
                          'targets': [{'op': 'set_cell', 'table': 'events', 'rowId': 1, 'column': 'event'}]}
                         for index in range(2)]
        before = copy.deepcopy(wire)
        canonical = self.fixture.registry.decode_review(wire, repair_targets=True)
        self.assertEqual(before, wire)
        self.assertEqual(['问题0', '问题1'], [row['detail'] for row in canonical['issues']])
        self.assertTrue(all('targets' not in row for row in canonical['issues']))
        old_wire = copy.deepcopy(wire)
        for row in old_wire['issues']:
            del row['targets']
        self.assertEqual(self.fixture.registry.decode_review(old_wire), canonical)
        v.review(canonical, self.fixture.draft, self.fixture.book, episode=None, kind='core_review',
                 required_rules=self.fixture.required, original=False, approved=self.fixture.approved)

    def test_production_repair_targets_are_required_nonempty_and_strictly_typed(self):
        schema = core_review_schema(required_fields=('events', 'characters', 'notes', 'mapping'), repair_targets=True)
        content = schema['properties']['issues']['items']['anyOf'][0]
        self.assertIn('targets', content['required'])
        self.assertEqual(1, content['properties']['targets']['minItems'])
        failures = [None, [], [{'op': 'set_cell', 'table': 'events', 'rowId': 1, 'column': 'id'}],
                    [{'op': 'replace_table', 'table': 'events', 'rowId': 1, 'column': '*'}],
                    [{'op': 'set_cell', 'table': 'events', 'rowId': True, 'column': 'event'}]]
        for targets in failures:
            wire = self.fixture.wire()
            wire['issues'] = [self.issue('events', 'unsupported')]
            if targets is not None:
                wire['issues'][0]['targets'] = targets
            before = copy.deepcopy(wire)
            with self.subTest(targets=targets), self.assertRaises((v.InvalidOutput, CoreEvidenceError)):
                self.fixture.registry.decode_review(wire, repair_targets=True)
            self.assertEqual(before, wire)

    def test_repair_mapping_targets_must_be_empty_and_scope_failure_is_preserved(self):
        wire = self.fixture.wire()
        wire['passed'] = False
        wire['checks']['mapping']['status'] = 'needs_revision'
        wire['issues'] = [{**self.issue('mapping', 'mapping'), 'targets': []}]
        canonical = self.fixture.registry.decode_review(wire, repair_targets=True)
        self.assertFalse(canonical['passed'])
        self.assertNotIn('targets', canonical['issues'][0])
        v.review(canonical, self.fixture.draft, self.fixture.book, episode=None, kind='core_review',
                 required_rules=self.fixture.required, original=False, approved=self.fixture.approved)
        wire['issues'][0]['targets'] = [{'op': 'set_cell', 'table': 'events', 'rowId': 1, 'column': 'event'}]
        with self.assertRaisesRegex(CoreEvidenceError, 'targets必须为空'):
            self.fixture.registry.decode_review(wire, repair_targets=True)

    def test_repair_protocol_keeps_body_issues_on_the_existing_schema(self):
        wire = self.fixture.body_issue(self.fixture.wire(), self.fixture.identifier('source'))
        canonical = self.fixture.registry.decode_review(wire, repair_targets=True)
        self.assertEqual(self.fixture.registry.decode_review(wire), canonical)
        wire['bodyIssues'][0]['targets'] = []
        with self.assertRaises(v.InvalidOutput):
            self.fixture.registry.decode_review(wire, repair_targets=True)

    def test_protocol_modes_are_explicit_and_cannot_silently_accept_each_other(self):
        wire = self.fixture.wire()
        wire['issues'] = [{**self.issue('events', 'unsupported'), 'targets': [
            {'op': 'set_cell', 'table': 'events', 'rowId': 1, 'column': 'event'}]}]
        with self.assertRaises(v.InvalidOutput):
            self.fixture.registry.decode_review(wire)
        del wire['issues'][0]['targets']
        with self.assertRaises(v.InvalidOutput):
            self.fixture.registry.decode_review(wire, repair_targets=True)
        for value in (None, 1, 'true'):
            with self.subTest(value=value), self.assertRaises(CoreEvidenceError):
                core_review_schema(repair_targets=value)

    def test_targets_never_weaken_existing_evidence_and_field_verdict_gates(self):
        wire = self.fixture.wire()
        wire['passed'] = False
        wire['checks']['events']['status'] = 'needs_revision'
        wire['issues'] = [{**self.issue('events', 'unsupported'), 'targets': [
            {'op': 'set_cell', 'table': 'events', 'rowId': 1, 'column': 'event'}]}]
        wire['issues'][0]['references'] = [{'id': 'invented'}]
        with self.assertRaises(CoreEvidenceError):
            self.fixture.registry.decode_review(wire, repair_targets=True)
        wire['issues'][0]['references'] = [{'id': self.fixture.identifier('approved')}]
        wire['checks']['events']['status'] = 'supported'
        canonical = self.fixture.registry.decode_review(wire, repair_targets=True)
        with self.assertRaisesRegex(v.InvalidOutput, '字段结论与问题定位不一致'):
            v.review(canonical, self.fixture.draft, self.fixture.book, episode=None, kind='core_review',
                     required_rules=self.fixture.required, original=False, approved=self.fixture.approved)


if __name__ == "__main__":
    unittest.main()
