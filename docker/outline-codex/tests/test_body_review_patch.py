"""Same-turn repair suggestions preserve findings, bindings and locked cells."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import validation as v
from body_review_patch import BodyReviewPatch, BodyReviewPatchError
from workbook_evidence import WorkbookEvidence, body_review_schema


class BodyReviewPatchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.current = {"episode": 9, "summary": "甲" * 50,
                        "synopsis": "乙" * 200, "content": "丙" * 500}
        self.source = self.document("source", "source.json", {
            "kind": "original", "title": "测试", "episodes": [deepcopy(self.current)],
            "events": [], "characters": [], "notes": ["不属于剧情"]})
        self.rules = self.document("rule", "rules.json", [
            {"sheetName": "规则", "rowNumber": 2, "cells": ["甲", "丁", "第9集"]}])
        self.required = [{"sheetName": "规则", "rowNumber": 2, "type": "rule",
                          "confidence": "clear", "episodes": [9], "reason": "明确对应本集"}]
        self.book = v.EvidenceBook([self.source, self.rules], [])
        self.registry = WorkbookEvidence(self.book, episode=9, source_file=self.source["file"],
                                         rule_file=self.rules["file"], required_rules=self.required)
        self.source_binding = v.digest({"documents": [self.source, self.rules], "mapping": self.required})
        self.adapter = BodyReviewPatch(self.current, source_binding=self.source_binding,
                                       contract=body_review_schema())

    def document(self, kind, name, data):
        file = self.root / name
        file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return {"kind": kind, "file": str(file), "sha256": v.sha256(file), "data": data}

    def ref(self, field=None):
        row = next(row for row in self.registry.index()
                   if (row.get("field") == field if field else row["kind"] == "rule"))
        return {"id": row["id"]}

    def wire(self, *, issue=True):
        value = {"kind": "body_review", "passed": not issue, "checks": [
            {"field": field, "status": "needs_revision" if issue and field == "summary" else "supported",
             "detail": "独立核对完整字段", "references": [self.ref(field)]} for field in v.TARGETS],
            "ruleChecks": [{"sheetName": "规则", "rowNumber": 2, "status": "supported",
                            "detail": "按原始规则核对", "references": [self.ref()]}], "issues": [],
            "episode": 9, "baseSha256": self.adapter.base_sha256,
            "sourceBindingSha256": self.source_binding, "suggestedPatches": []}
        value["checks"].append({"field": "mapping", "status": "supported", "detail": "范围明确",
                                "references": [self.ref()]})
        if issue:
            value["issues"] = [{"field": "summary", "code": "unsupported", "quote": "甲",
                                "detail": "此断言不符合本轮原始依据", "references": [self.ref("summary")]}]
            value["suggestedPatches"] = [{"field": "summary", "value": "丁" * 50}]
        return value

    def decode_review(self, value):
        self.registry.refresh(self.book)
        return v.normalize_body_issue_locations(self.registry.decode_review(value), self.current)

    def validate_review(self, value):
        return v.review(value, self.current, self.book, episode=9, kind="body_review",
                        required_rules=self.required, original=False)

    def decode(self, wire, **kwargs):
        return self.adapter.decode(wire, current=kwargs.get("current", self.current),
            source_binding=kwargs.get("source_binding", self.source_binding),
            decode_review=kwargs.get("decode_review", self.decode_review),
            validate_review=kwargs.get("validate_review", self.validate_review))

    def test_valid_suggestion_returns_failed_review_and_locks_other_cells(self):
        wire = self.wire()
        before_wire, before_body = deepcopy(wire), deepcopy(self.current)
        before_files = {doc["file"]: Path(doc["file"]).read_bytes() for doc in (self.source, self.rules)}
        result = self.decode(wire)
        expected = {**before_body, "summary": "丁" * 50}
        self.assertEqual(expected, result["candidate"])
        self.assertFalse(result["review"]["passed"])
        self.assertEqual(1, len(result["review"]["issues"]))
        self.assertEqual(["summary"], result["targets"])
        self.assertEqual(self.adapter.base_sha256, result["patch"]["baseSha256"])
        self.assertEqual(self.source_binding, result["patch"]["sourceBindingSha256"])
        self.assertEqual(before_wire, wire)
        self.assertEqual(before_body, self.current)
        for file, content in before_files.items():
            self.assertEqual(content, Path(file).read_bytes())
        self.assertEqual({"episode", *v.TARGETS}, set(result["candidate"]))
        self.assertNotIn("approved", result)

    def test_multiple_issues_authorize_the_same_field_only_once(self):
        value = self.wire()
        value["issues"].append({**deepcopy(value["issues"][0]), "code": "cause", "detail": "另一个因果问题"})
        result = self.decode(value)
        self.assertEqual(["summary"], result["targets"])
        self.assertEqual(2, len(result["review"]["issues"]))

    def test_two_fields_are_complete_and_preserve_third_field(self):
        value = self.wire()
        value["checks"][1]["status"] = "needs_revision"
        value["issues"].append({"field": "synopsis", "code": "missing", "quote": "",
                                "detail": "缺少有证据支持的关键结果", "references": [self.ref("synopsis")]})
        value["suggestedPatches"].append({"field": "synopsis", "value": "戊" * 200})
        result = self.decode(value)
        self.assertEqual(["summary", "synopsis"], result["targets"])
        self.assertEqual(self.current["content"], result["candidate"]["content"])
        self.assertEqual(["unsupported", "missing"], [row["code"] for row in result["review"]["issues"]])

    def test_episode_body_and_source_wire_bindings_are_required(self):
        for field, wrong in (("episode", 10), ("baseSha256", "0" * 64),
                             ("sourceBindingSha256", "1" * 64)):
            value = self.wire()
            value[field] = wrong
            with self.subTest(field=field), self.assertRaises(v.InvalidOutput):
                self.decode(value)

    def test_current_body_or_source_scope_change_rejects_old_suggestion(self):
        changed = {**self.current, "content": "己" * 500}
        with self.assertRaisesRegex(BodyReviewPatchError, "原稿已改变"):
            self.decode(self.wire(), current=changed)
        with self.assertRaisesRegex(BodyReviewPatchError, "来源或适用范围"):
            self.decode(self.wire(), source_binding="f" * 64)

    def test_no_problem_has_no_candidate_and_cannot_suggest_an_edit(self):
        value = self.wire(issue=False)
        result = self.decode(value)
        self.assertTrue(result["review"]["passed"])
        self.assertIsNone(result["candidate"])
        self.assertIsNone(result["patch"])
        self.assertEqual([], result["targets"])
        value["suggestedPatches"] = self.wire()["suggestedPatches"]
        with self.assertRaisesRegex(BodyReviewPatchError, "禁止"):
            self.decode(value)

    def test_mapping_range_conflict_is_preserved_and_cannot_be_hidden(self):
        value = self.wire()
        value["checks"][-1]["status"] = "needs_revision"
        value["issues"].append({"field": "mapping", "code": "mapping", "quote": "", "detail": "对应集号冲突",
                                "references": [self.ref()]})
        with self.assertRaisesRegex(BodyReviewPatchError, "适用范围冲突"):
            self.decode(value)
        value["suggestedPatches"] = []
        result = self.decode(value)
        self.assertIsNone(result["candidate"])
        self.assertEqual("mapping", result["review"]["issues"][-1]["field"])
        self.assertFalse(result["review"]["passed"])

    def test_rule_applied_wrongly_to_body_field_is_a_real_field_repair(self):
        value = self.wire()
        value["issues"][0].update(code="mapping", references=[self.ref()])
        result = self.decode(value)
        self.assertEqual(["summary"], result["targets"])
        self.assertFalse(result["review"]["passed"])
        value["issues"][0]["references"] = [self.ref("summary")]
        with self.assertRaisesRegex(v.InvalidOutput, "替换规则"):
            self.decode(value)

    def test_missing_extra_duplicate_empty_whitespace_and_noop_repairs_fail(self):
        changes = [lambda value: value.update(suggestedPatches=[]),
                   lambda value: value["suggestedPatches"].append({"field": "synopsis", "value": "丁" * 200}),
                   lambda value: value["suggestedPatches"].append(deepcopy(value["suggestedPatches"][0])),
                   lambda value: value["suggestedPatches"][0].update(value=""),
                   lambda value: value["suggestedPatches"][0].update(value=" \n "),
                   lambda value: value["suggestedPatches"][0].update(value=self.current["summary"])]
        for change in changes:
            value = self.wire()
            change(value)
            with self.subTest(change=change), self.assertRaises(v.InvalidOutput):
                self.decode(value)

    def test_entire_body_notes_approval_or_unauthorized_patch_field_are_rejected(self):
        changes = [lambda value: value.update(approved=True),
                   lambda value: value.update(body=deepcopy(self.current)),
                   lambda value: value["suggestedPatches"][0].update(episode=10),
                   lambda value: value["suggestedPatches"][0].update(passed=True),
                   lambda value: value["suggestedPatches"][0].update(field="notes")]
        for change in changes:
            value = self.wire()
            change(value)
            with self.subTest(change=change), self.assertRaises(v.InvalidOutput):
                self.decode(value)

    def test_candidate_must_satisfy_all_three_net_length_gates(self):
        for length in (44, 56):
            value = self.wire()
            value["suggestedPatches"][0]["value"] = "丁" * length
            with self.subTest(length=length), self.assertRaisesRegex(BodyReviewPatchError, "净字数不合格"):
                self.decode(value)
        for length in (45, 55):
            value = self.wire()
            value["suggestedPatches"][0]["value"] = "丁" * length
            self.assertEqual(length, v.count(self.decode(value)["candidate"]["summary"]))
        self.current["content"] = "丙" * 449
        self.adapter = BodyReviewPatch(self.current, source_binding=self.source_binding, contract=body_review_schema())
        with self.assertRaisesRegex(BodyReviewPatchError, "净字数不合格"):
            self.decode(self.wire())

    def test_punctuation_is_not_counted_as_extra_characters(self):
        value = self.wire()
        value["suggestedPatches"][0]["value"] = "（" + "丁" * 50 + "。）"
        self.assertEqual(50, v.count(self.decode(value)["candidate"]["summary"]))

    def test_decoder_cannot_drop_issue_flip_pass_or_rewrite_check(self):
        for change in (lambda value: value.update(issues=[]), lambda value: value.update(passed=True),
                       lambda value: value["checks"][0].update(detail="替换原结论")):
            def altered_decoder(wire):
                canonical = self.decode_review(wire)
                change(canonical)
                return canonical
            with self.subTest(change=change), self.assertRaisesRegex(BodyReviewPatchError, "不能改变"):
                self.decode(self.wire(), decode_review=altered_decoder)

    def test_validator_cannot_mutate_original_judgments(self):
        def altered_validator(value):
            self.validate_review(value)
            value["issues"].clear()
        with self.assertRaisesRegex(BodyReviewPatchError, "改变了"):
            self.decode(self.wire(), validate_review=altered_validator)

    def test_all_callbacks_are_mandatory_and_failure_prevents_merging(self):
        for kwargs in ({"decode_review": None}, {"validate_review": None}):
            with self.assertRaisesRegex(BodyReviewPatchError, "完整事实校验"):
                self.decode(self.wire(), **kwargs)
        def failing_validator(value):
            raise v.InvalidOutput("现有事实门禁失败")
        before = deepcopy(self.current)
        with self.assertRaisesRegex(v.InvalidOutput, "事实门禁失败"):
            self.decode(self.wire(), validate_review=failing_validator)
        self.assertEqual(before, self.current)

    def test_body_mutation_during_validation_is_detected(self):
        def altered_validator(value):
            self.validate_review(value)
            self.current["content"] = "己" * 500
        with self.assertRaisesRegex(BodyReviewPatchError, "原稿已改变"):
            self.decode(self.wire(), validate_review=altered_validator)

    def test_registered_source_and_rule_bytes_are_still_rechecked(self):
        value = self.wire()
        Path(self.source["file"]).write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "SHA已改变"):
            self.decode(value)

    def test_unknown_or_foreign_evidence_cannot_be_repaired_into_a_candidate(self):
        value = self.wire()
        value["issues"][0]["references"][0]["id"] = "source:foreign:9"
        with self.assertRaises(ValueError):
            self.decode(value)

    def test_existing_deterministic_locator_normalization_preserves_real_issue(self):
        value = self.wire()
        value["issues"][0]["quote"] = "不是逐字正文的改述"
        result = self.decode(value)
        self.assertEqual(self.current["summary"], result["review"]["issues"][0]["quote"])
        self.assertIn("程序定位说明", result["review"]["issues"][0]["detail"])
        self.assertFalse(result["review"]["passed"])
        self.assertEqual(["summary"], result["targets"])

    def test_canonical_review_contract_is_supported_without_workbook_adapter(self):
        short = self.wire()
        review = {key: deepcopy(value) for key, value in short.items()
                  if key not in {"episode", "baseSha256", "sourceBindingSha256", "suggestedPatches"}}
        canonical = self.registry.decode_review(review)
        self.adapter = BodyReviewPatch(self.current, source_binding=self.source_binding)
        wire = {**canonical, **{key: short[key] for key in
                               ("episode", "baseSha256", "sourceBindingSha256", "suggestedPatches")}}
        result = self.decode(wire, decode_review=deepcopy)
        self.assertFalse(result["review"]["passed"])
        self.assertEqual("丁" * 50, result["candidate"]["summary"])

    def test_additional_existing_review_gate_remains_owned_by_original_decoder(self):
        contract = body_review_schema()
        contract["properties"]["existingGate"] = v.obj({"done": v.BOOLEAN})
        contract["required"].append("existingGate")
        self.adapter = BodyReviewPatch(self.current, source_binding=self.source_binding, contract=contract)
        value = self.wire()
        value["existingGate"] = {"done": True}
        seen = []
        def decode_gate(wire):
            seen.append(wire.pop("existingGate"))
            return self.decode_review(wire)
        self.decode(value, decode_review=decode_gate)
        self.assertEqual([{"done": True}], seen)
        self.assertEqual({"done": True}, value["existingGate"])
        value["existingGate"]["done"] = "wrong type"
        with self.assertRaises(v.InvalidOutput):
            self.decode(value, decode_review=decode_gate)

    def test_schema_binding_and_constructor_inputs_are_detached(self):
        current = deepcopy(self.current)
        contract = body_review_schema()
        adapter = BodyReviewPatch(current, source_binding=self.source_binding, contract=contract)
        contract["properties"].clear()
        current["summary"] = "调用方另行更改"
        schema = adapter.schema()
        schema["properties"]["suggestedPatches"]["items"]["properties"]["field"]["enum"].clear()
        self.assertEqual(list(v.TARGETS), adapter.schema()["properties"]["suggestedPatches"]["items"]["properties"]["field"]["enum"])
        self.assertEqual(self.current["episode"], adapter.index()["episode"])
        self.assertEqual(v.digest(self.current), adapter.index()["bodySha256"])
        self.assertIn("另开独立会话完整复审", adapter.instructions())

    def test_invalid_constructor_inputs_are_not_reinterpreted(self):
        for bad in ("", "abc", "F" * 64, None):
            with self.subTest(binding=bad), self.assertRaises(BodyReviewPatchError):
                BodyReviewPatch(self.current, source_binding=bad)
        for bad in (True, -1, 100, "10"):
            with self.subTest(tolerance=bad), self.assertRaises(BodyReviewPatchError):
                BodyReviewPatch(self.current, source_binding=self.source_binding, tolerance=bad)
        for bad in ({**self.current, "episode": 0}, {**self.current, "summary": " "},
                    {**self.current, "notes": []}):
            with self.subTest(body=bad), self.assertRaises(v.InvalidOutput):
                BodyReviewPatch(bad, source_binding=self.source_binding)
        with self.assertRaises(BodyReviewPatchError):
            BodyReviewPatch(self.current, source_binding=self.source_binding, contract=self.adapter.schema())


if __name__ == "__main__":
    unittest.main()
