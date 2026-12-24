"""Partition contracts preserve model findings before full canonical review."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core_review_shards import CoreReviewShardPlan, CoreReviewShardError, PARTS
import validation as v
import test_core_evidence as fixtures


class CoreReviewShardTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.CoreEvidenceTests("runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.plan = self.make_plan()
        self.reports = {part: self.wire(part) for part in PARTS}

    def make_plan(self, **values):
        args = dict(current=self.fixture.draft, approved=self.fixture.approved, required_rules=self.fixture.required,
                    binding={"run": "synthetic-test", "round": 0}, evidence_index=self.fixture.registry.index())
        args.update(values)
        return CoreReviewShardPlan(**args)

    def wire(self, part):
        wire = self.fixture.wire()
        owned = ("events", "mapping") if part == "events" else ("characters", "notes")
        wire.update(kind="core_review_shard", part=part, binding=self.plan.binding, crossChecks=[])
        wire["checks"] = {field: check for field, check in wire["checks"].items() if field in owned}
        if part != "events": wire["ruleChecks"] = []
        return wire

    def check(self, field):
        return {"field": field, "status": "needs_revision", "detail": "合成模型报告该字段确有问题",
                "references": [{"id": self.fixture.identifier("rule" if field == "mapping" else "approved")}]}

    def issue(self, field):
        column, quote = ("description", "因果") if field == "events" else ("identity", "身份")
        return {"field": field, "code": "unsupported", "quote": quote, "detail": "合成模型事实问题",
                "references": [{"id": self.fixture.identifier("approved")}],
                "targets": [{"op": "set_cell", "table": field, "rowId": 1, "column": column}]}

    def add_problem(self, wire, field):
        wire["passed"] = False
        wire["issues"].append(self.issue(field))
        check = self.check(field)
        if field in wire["checks"]:
            wire["checks"][field] = {key: value for key, value in check.items() if key != "field"}
        else:
            wire["crossChecks"].append(check)

    def canonical(self, reports):
        merged = self.plan.merge(reports)
        decoded = self.fixture.registry.decode_review(merged, repair_targets=True)
        v.review(decoded, self.fixture.draft, self.fixture.book, episode=None, kind="core_review",
                 required_rules=self.fixture.required, original=False, approved=self.fixture.approved)
        return merged, decoded

    def test_complete_reports_merge_and_still_pass_original_decoder_validator(self):
        before = deepcopy(self.reports)
        merged, decoded = self.canonical(self.reports)
        self.assertTrue(decoded["passed"])
        self.assertEqual({"events", "characters", "notes", "mapping"}, set(merged["checks"]))
        self.assertEqual(before, self.reports)
        self.assertEqual(before["events"]["ruleChecks"], merged["ruleChecks"])

    def test_immutable_binding_and_schema_are_not_rebound_by_callers(self):
        old = self.plan.binding
        changed = self.plan.binding; changed["coreSha256"] = "other"
        self.fixture.approved[0]["content"] += "修改"
        self.fixture.draft["events"][0]["description"] += "修改"
        self.assertEqual(old, self.plan.binding)
        self.plan.validate_shard("events", self.reports["events"])

    def test_missing_extra_wrong_duplicate_or_incomplete_partition_cannot_approve(self):
        for mode in ("missing", "extra", "wrong-part", "duplicate", "missing-check", "extra-check"):
            reports = deepcopy(self.reports)
            if mode == "missing": reports.pop("events")
            elif mode == "extra": reports["other"] = reports["events"]
            elif mode == "wrong-part": reports["events"]["part"] = "characters-notes"
            elif mode == "duplicate": reports["characters-notes"] = reports["events"]
            elif mode == "missing-check": reports["characters-notes"]["checks"].pop("notes")
            else: reports["events"]["checks"]["characters"] = deepcopy(reports["events"]["checks"]["events"])
            with self.subTest(mode=mode), self.assertRaises(v.InvalidOutput): self.plan.merge(reports)

    def test_each_frozen_binding_component_rejects_stale_report(self):
        for key in self.plan.binding:
            reports = deepcopy(self.reports)
            reports["events"]["binding"][key] += "changed"
            with self.subTest(key=key), self.assertRaises(v.InvalidOutput): self.plan.merge(reports)

    def test_rule_checks_only_owned_by_events_and_every_row_required(self):
        for mode in ("missing", "duplicate", "foreign", "wrong-owner", "wrong-reference"):
            reports = deepcopy(self.reports)
            rules = reports["events"]["ruleChecks"]
            if mode == "missing": rules.pop()
            elif mode == "duplicate": rules.append(deepcopy(rules[0]))
            elif mode == "foreign": rules[0]["rowNumber"] = 200
            elif mode == "wrong-owner": reports["characters-notes"]["ruleChecks"] = deepcopy(rules)
            else: rules[0]["references"] = [{"id": self.fixture.identifier("approved")}]
            with self.subTest(mode=mode), self.assertRaises(v.InvalidOutput): self.plan.merge(reports)

    def test_cross_negative_selects_real_model_check_and_preserves_positive_owner_raw(self):
        reports = deepcopy(self.reports)
        self.add_problem(reports["events"], "characters")
        old = deepcopy(reports)
        merged, decoded = self.canonical(reports)
        expected = {key: value for key, value in reports["events"]["crossChecks"][0].items() if key != "field"}
        self.assertEqual(expected, merged["checks"]["characters"])
        self.assertEqual("supported", reports["characters-notes"]["checks"]["characters"]["status"])
        self.assertFalse(decoded["passed"])
        self.assertEqual(old, reports)
        self.assertEqual(reports["events"]["issues"], merged["issues"])

    def test_both_parts_issues_are_retained_including_duplicate_findings(self):
        reports = deepcopy(self.reports)
        self.add_problem(reports["events"], "characters")
        self.add_problem(reports["characters-notes"], "characters")
        merged, _ = self.canonical(reports)
        self.assertEqual(2, len(merged["issues"]))
        self.assertEqual(reports["characters-notes"]["checks"]["characters"], merged["checks"]["characters"])

    def test_fabricated_missing_supported_duplicate_or_owned_cross_check_fails(self):
        for mode in ("fake", "missing", "supported", "duplicate", "owned", "wrong-field"):
            reports = deepcopy(self.reports)
            wire = reports["events"]
            self.add_problem(wire, "characters")
            if mode == "fake": wire["issues"] = []; wire["passed"] = True
            elif mode == "missing": wire["crossChecks"] = []
            elif mode == "supported": wire["crossChecks"][0]["status"] = "supported"
            elif mode == "duplicate": wire["crossChecks"].append(deepcopy(wire["crossChecks"][0]))
            elif mode == "owned": wire["crossChecks"][0]["field"] = "events"
            else: wire["crossChecks"][0]["field"] = "notes"
            with self.subTest(mode=mode), self.assertRaises(v.InvalidOutput): self.plan.merge(reports)

    def test_own_negative_must_be_model_supplied_and_consistent_with_issue(self):
        reports = deepcopy(self.reports)
        self.add_problem(reports["events"], "events")
        reports["events"]["checks"]["events"]["status"] = "supported"
        with self.assertRaises(v.InvalidOutput): self.plan.merge(reports)

    def test_mapping_cross_issue_keeps_rule_only_evidence_and_no_patch_authorization(self):
        reports = deepcopy(self.reports); wire = reports["characters-notes"]
        issue = {"field": "mapping", "code": "mapping", "quote": "", "detail": "合成范围冲突",
                 "references": [{"id": self.fixture.identifier("rule")}], "targets": []}
        wire.update(passed=False, issues=[issue], crossChecks=[self.check("mapping")])
        self.assertFalse(self.canonical(reports)[1]["passed"])
        for mode in ("source", "approved", "target"):
            broken = deepcopy(reports)
            if mode == "target": broken["characters-notes"]["issues"][0]["targets"] = self.issue("events")["targets"]
            else: broken["characters-notes"]["crossChecks"][0]["references"] = [{"id": self.fixture.identifier(mode)}]
            with self.subTest(mode=mode), self.assertRaises(v.InvalidOutput): self.plan.merge(broken)

    def test_body_issues_from_both_parts_are_kept_and_block_combined_pass(self):
        reports = deepcopy(self.reports)
        for part in PARTS:
            self.fixture.body_issue(reports[part], self.fixture.identifier("source"))
        merged, decoded = self.canonical(reports)
        self.assertFalse(decoded["passed"])
        self.assertEqual(2, len(merged["bodyIssues"]))

    def test_body_issue_rejects_approved_foreign_episode_rule_or_wrong_quote(self):
        for mode in ("approved", "foreign-source", "foreign-rule", "wrong-quote", "unselected-episode"):
            reports = deepcopy(self.reports)
            self.fixture.body_issue(reports["events"], self.fixture.identifier("source"))
            issue = reports["events"]["bodyIssues"][0]
            if mode == "approved": issue["references"] = [{"id": self.fixture.identifier("approved")}]
            elif mode == "foreign-source": issue["references"] = [{"id": self.fixture.identifier("source", 10)}]
            elif mode == "foreign-rule": issue["references"] = [{"id": self.fixture.identifier("rule", 10)}]
            elif mode == "wrong-quote": issue["quote"] = "不是当前稿"
            else: issue["episode"] = 7
            with self.subTest(mode=mode), self.assertRaises(v.InvalidOutput): self.plan.merge(reports)

    def test_unknown_ids_wrong_issue_quotes_and_unauthorized_targets_fail(self):
        for mode in ("unknown-id", "wrong-quote", "other-cell", "other-row", "other-table", "no-target", "empty-detail"):
            reports = deepcopy(self.reports); self.add_problem(reports["events"], "events")
            issue = reports["events"]["issues"][0]
            if mode == "unknown-id": issue["references"][0]["id"] = "unknown"
            elif mode == "wrong-quote": issue["quote"] = "其他内容"
            elif mode == "other-cell": issue["targets"][0]["column"] = "event"
            elif mode == "other-row": issue["targets"][0]["rowId"] = 2
            elif mode == "other-table": issue["targets"][0]["table"] = "characters"
            elif mode == "no-target": issue["targets"] = []
            else: issue["detail"] = " "
            with self.subTest(mode=mode), self.assertRaises(v.InvalidOutput): self.plan.merge(reports)

    def test_empty_or_excessive_reference_lists_fail(self):
        for count in (0, 13):
            reports = deepcopy(self.reports)
            reports["events"]["checks"]["events"]["references"] *= count
            with self.subTest(count=count), self.assertRaises(v.InvalidOutput): self.plan.merge(reports)

    def test_constructor_rejects_media_or_missing_mismatched_approved_scope(self):
        for mode in ("media", "missing-approved", "changed-approved-text", "duplicate-approved", "wrong-rule-scope"):
            index = self.fixture.registry.index()
            if mode == "media": index[0]["kind"] = "frame"
            elif mode == "missing-approved": index.pop(0)
            elif mode == "changed-approved-text": index[0]["text"] = "别的稿"
            elif mode == "duplicate-approved": index.append({**index[0], "id": "second"})
            else: next(row for row in index if row["kind"] == "rule")["episodes"] = [10]
            with self.subTest(mode=mode), self.assertRaises(v.InvalidOutput): self.make_plan(evidence_index=index)

    def test_plan_with_no_rules_has_no_mapping_and_empty_rule_checks(self):
        registry = self.fixture.make_registry(required_rules=[])
        plan = self.make_plan(required_rules=[], evidence_index=registry.index())
        reports = deepcopy(self.reports)
        for wire in reports.values():
            wire["binding"] = plan.binding; wire["checks"].pop("mapping", None); wire["ruleChecks"] = []
            for check in wire["checks"].values():
                check["references"] = [{"id": next(row["id"] for row in registry.index() if row["kind"] == "approved")}]
        merged = plan.merge(reports)
        self.assertEqual({"events", "characters", "notes"}, set(merged["checks"]))
        self.assertTrue(merged["passed"])


if __name__ == "__main__":
    unittest.main()
