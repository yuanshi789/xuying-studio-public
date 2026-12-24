"""Fact checklists preserve source scope without certifying model story claims."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fact_checklist as facts
import validation as v


class FactChecklistTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source = self.doc("source", "source.json", {"kind": "original", "episodes": [
            {"episode": ep, "summary": "甲拒绝交付钥匙，乙未进入仓库。", "synopsis": "甲拒绝乙的请求，未交付钥匙，乙未进入仓库。",
             "content": "甲拒绝乙索取钥匙，乙最终未进入仓库。", "notes": "填写说明不能入剧情"} for ep in (10, 9)]})
        self.rules = self.doc("rule", "replacement-rows.json", [
            {"sheetName": "规则", "rowNumber": 7, "cells": ["第9集", "甲", "丙提前通知乙，乙凭新门卡进入仓库。"]},
            {"sheetName": "规则", "rowNumber": 12, "cells": ["第10集", "甲", "丁"]}])
        self.book = v.EvidenceBook([self.source, self.rules], [])
        self.mapping = {"kind": "mapping", "rows": [
            {"sheetName": "规则", "rowNumber": number, "type": "rule", "confidence": "clear", "episodes": [ep],
             "reason": "实际行明确限定对应集号"} for number, ep in ((7, 9), (12, 10))], "notes": []}
        self.registry = self.make()

    def tearDown(self):
        self.temp.cleanup()

    def doc(self, kind, name, data):
        file = self.root / name
        file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return {"kind": kind, "file": str(file), "sha256": v.sha256(file), "data": data}

    def make(self, *, episode=9, required=None, binding="a" * 64):
        required = required if required is not None else [row for row in self.mapping["rows"] if episode in row["episodes"]]
        return facts.ReplacementFacts(self.book, episode=episode, source_file=self.source["file"],
                                      rule_file=self.rules["file"], required_rules=required, input_binding=binding)

    def index_row(self, *, field="content", registry=None):
        return next(row for row in (registry or self.registry).index() if row.get("field") == field)

    def ref(self, *, episode=9, field="content", quote=None):
        index = 1 if episode == 9 else 0
        return {"kind": "source", "file": self.source["file"], "sha256": self.source["sha256"], "episode": episode,
                "timeSeconds": 0, "pointer": f"/episodes/{index}/{field}",
                "quote": self.source["data"]["episodes"][index][field] if quote is None else quote}

    def checklist(self, *, registry=None, short=False):
        registry = registry or self.registry
        reference = {"id": self.index_row(registry=registry)["id"]} if short else self.ref(episode=registry.episode)
        return {"kind": "fact_checklist", "episode": registry.episode, "sourceBindingSha256": registry.binding_sha256,
                "facts": [{"id": "f1", "basis": "preserved_source", "actor": "甲", "action": "拒绝交付", "object": "乙索取的钥匙",
                           "result": "乙未进入仓库", "negation": "钥匙未交付、乙未进入", "temporal": "本集当下，先拒绝后无法进入",
                           "attribution": "甲采取拒绝行动，乙未能进入，不是旁白人物执行",
                           "status": "confirmed", "requiredFields": ["summary", "synopsis", "content"], "references": [reference]}],
                "unresolved": []}

    def snapshot(self):
        return self.registry.freeze(self.checklist())

    def replacement_fact(self, *, short=False):
        value = self.checklist(short=short)
        index = next(row for row in self.registry.index() if row["kind"] == "rule" and row["cellIndex"] == 2)
        reference = {"id": index["id"]} if short else copy.deepcopy(self.registry._references[index["id"]])
        value["facts"][0].update(basis="replacement_rule", actor="丙", action="提前通知乙并提供新门卡",
                                  object="乙", result="乙凭新门卡进入仓库", negation="并非用原钥匙进入",
                                  temporal="通知后乙进入", attribution="丙通知，乙进入均为规则明确行动",
                                  references=[reference])
        return value

    def review_wire(self):
        source = {"id": self.index_row()["id"]}
        rule = {"id": next(row["id"] for row in self.registry.index() if row["kind"] == "rule")}
        return {"kind": "body_review", "passed": True, "checks": [
            {"field": field, "status": "supported", "detail": "原文及规则支持主体和否定结果", "references": [source]}
            for field in v.TARGETS] + [{"field": "mapping", "status": "supported", "detail": "仅对应第9集", "references": [rule]}],
            "ruleChecks": [{"sheetName": "规则", "rowNumber": 7, "status": "supported", "detail": "姓名规则已核对", "references": [rule]}],
            "issues": [], "factChecks": [{"factId": "f1", "field": field, "status": "supported",
                                           "detail": "动作主体、钥匙未交付及未进入结果保持一致", "references": [source, rule]}
                                          for field in v.TARGETS]}

    def test_exact_original_pointer_is_array_position_not_episode_number(self):
        value = self.registry.decode(self.checklist())
        self.assertEqual("/episodes/1/content", value["facts"][0]["references"][0]["pointer"])
        self.assertEqual("乙未进入仓库", value["facts"][0]["result"])

    def test_partial_actual_quote_restores_complete_source_cell_without_changing_claim(self):
        value = self.checklist()
        value["facts"][0]["references"][0]["quote"] = "乙最终未进入仓库"
        decoded = self.registry.decode(value)
        self.assertEqual(self.ref()["quote"], decoded["facts"][0]["references"][0]["quote"])
        self.assertEqual(value["facts"][0]["actor"], decoded["facts"][0]["actor"])

    def test_short_reference_restores_the_same_exact_binding(self):
        self.assertEqual(self.registry.decode(self.checklist()), self.registry.decode(self.checklist(short=True), short_references=True))

    def test_source_notes_cannot_be_registered_as_story_evidence(self):
        self.assertNotIn("notes", {row.get("field") for row in self.registry.index()})
        value = self.checklist()
        value["facts"][0]["references"] = [self.ref(field="notes")]
        with self.assertRaises(facts.FactChecklistError): self.registry.decode(value)

    def test_foreign_episode_wrong_pointer_and_wrong_hash_are_rejected(self):
        for changes in ({"episode": 10}, {"pointer": "/episodes/0/content"}, {"sha256": "f" * 64}, {"quote": "乙已进入仓库"}):
            value = self.checklist(); value["facts"][0]["references"][0].update(changes)
            with self.subTest(changes=changes), self.assertRaises(facts.FactChecklistError): self.registry.decode(value)

    def test_preserved_source_fact_cannot_use_rule_only_reference(self):
        value = self.checklist(short=True)
        value["facts"][0]["references"] = [{"id": next(row["id"] for row in self.registry.index() if row["kind"] == "rule")}]
        with self.assertRaises(facts.FactChecklistError): self.registry.decode(value, short_references=True)

    def test_explicit_replacement_rule_accepts_actual_rule_only_new_event(self):
        for short in (False, True):
            value = self.replacement_fact(short=short)
            decoded = self.registry.decode(value, short_references=short)
            self.assertEqual("replacement_rule", decoded["facts"][0]["basis"])
            self.assertEqual({"rule"}, {ref["kind"] for ref in decoded["facts"][0]["references"]})
            self.assertEqual("乙凭新门卡进入仓库", decoded["facts"][0]["result"])

    def test_replacement_rule_fact_requires_an_actual_rule_not_source_only(self):
        value = self.replacement_fact()
        value["facts"][0]["references"] = [self.ref()]
        with self.assertRaisesRegex(facts.FactChecklistError, "实际适用规则"):
            self.registry.decode(value)

    def test_replacement_rule_fact_can_include_a_real_source_reference_without_requiring_one(self):
        value = self.replacement_fact()
        value["facts"][0]["references"].append(self.ref())
        decoded = self.registry.decode(value)
        self.assertEqual({"source", "rule"}, {ref["kind"] for ref in decoded["facts"][0]["references"]})

    def test_replacement_basis_cannot_authorize_another_episodes_rule(self):
        value = self.replacement_fact(short=True)
        other = self.make(episode=10)
        value["facts"][0]["references"] = [{"id": next(row["id"] for row in other.index() if row["kind"] == "rule") }]
        with self.assertRaises(facts.FactChecklistError): self.registry.decode(value, short_references=True)

    def test_basis_is_required_and_unknown_values_are_rejected(self):
        for basis in (None, "source", "replacement", ""):
            value = self.checklist()
            if basis is None: value["facts"][0].pop("basis")
            else: value["facts"][0]["basis"] = basis
            with self.subTest(basis=basis), self.assertRaises(v.InvalidOutput): self.registry.decode(value)

    def test_wrong_or_inapplicable_short_rule_id_is_rejected(self):
        other = self.make(episode=10)
        value = self.checklist(short=True)
        value["facts"][0]["references"].append({"id": next(row["id"] for row in other.index() if row["kind"] == "rule")})
        with self.assertRaises(facts.FactChecklistError): self.registry.decode(value, short_references=True)

    def test_all_semantic_slots_include_result_negation_temporal_and_attribution(self):
        for slot in facts.SLOTS:
            value = self.checklist(); value["facts"][0][slot] = " "
            with self.subTest(slot=slot), self.assertRaises(facts.FactChecklistError): self.registry.decode(value)

    def test_compression_can_only_omit_explicitly_nonmandatory_summary_details(self):
        value = self.checklist(); value["facts"][0]["requiredFields"] = ["content"]
        snapshot = self.registry.freeze(value)
        self.assertEqual({("f1", "content")}, self.registry.required_pairs(snapshot))
        for required in ([], ["summary", "content"], ["synopsis"], ["content", "content"]):
            value["facts"][0]["requiredFields"] = required
            with self.subTest(required=required), self.assertRaises(facts.FactChecklistError): self.registry.decode(value)

    def test_unresolved_claim_cannot_become_a_mandatory_body_fact(self):
        value = self.checklist(); value["facts"][0]["status"] = "unresolved"
        with self.assertRaises(facts.FactChecklistError): self.registry.decode(value)
        value["facts"][0]["requiredFields"] = []
        self.assertEqual("unresolved", self.registry.decode(value)["facts"][0]["status"])

    def test_empty_duplicate_or_oversized_fact_set_is_rejected(self):
        for count in (0, 2, 33):
            value = self.checklist(); value["facts"] *= count
            with self.subTest(count=count), self.assertRaises(facts.FactChecklistError): self.registry.decode(value)

    def test_tampering_or_input_binding_changes_invalidate_frozen_checklist(self):
        snapshot = self.snapshot()
        changed = copy.deepcopy(snapshot); changed["checklist"]["facts"][0]["result"] = "乙进入仓库"
        with self.assertRaises(facts.FactChecklistError): self.registry.verify(changed)
        with self.assertRaises(facts.FactChecklistError): self.make(binding="b" * 64).verify(snapshot)
        rule = copy.deepcopy(self.mapping["rows"][0]); rule["reason"] = "新一轮明确适用映射"
        with self.assertRaises(facts.FactChecklistError): self.make(required=[rule]).verify(snapshot)

    def test_old_version_snapshot_cannot_be_restamped_into_current_approval(self):
        snapshot = self.snapshot(); snapshot["version"] = "source-fact-checklist-v1"
        snapshot["sha256"] = v.digest({key: value for key, value in snapshot.items() if key != "sha256"})
        with self.assertRaises(facts.FactChecklistError): self.registry.verify(snapshot)

    def test_file_mutation_invalidates_snapshot_even_when_metadata_still_matches(self):
        snapshot = self.snapshot(); path = Path(self.source["file"]); old = path.read_bytes()
        path.write_bytes(old + b" ")
        with self.assertRaises(ValueError): self.registry.verify(snapshot)

    def test_coverage_is_exact_complete_and_does_not_modify_locked_facts(self):
        snapshot = self.snapshot(); before = copy.deepcopy(snapshot)
        draft = {"episode": 9, **{field: "丙未交付钥匙，乙未进入仓库。" for field in v.TARGETS}}
        coverage = [{"factId": "f1", "field": field, "quote": "乙未进入仓库"} for field in v.TARGETS]
        self.assertEqual(coverage, self.registry.validate_coverage(snapshot, draft, coverage))
        self.assertEqual(before, snapshot)
        for altered in (coverage[:-1], coverage + coverage[:1], [{**coverage[0], "quote": "乙已进入仓库"}] + coverage[1:],
                        [{**coverage[0], "factId": "f2"}] + coverage[1:]):
            with self.subTest(altered=altered), self.assertRaises(facts.FactChecklistError): self.registry.validate_coverage(snapshot, draft, altered)

    def test_quote_coverage_is_not_a_semantic_pass(self):
        # Even a bad claim can have a bound source and an exact body quote.
        # The module must preserve that model output for independent review,
        # never certify it or force source text by deterministic replacement.
        value = self.checklist(); value["facts"][0]["result"] = "乙进入仓库"
        snapshot = self.registry.freeze(value)
        self.assertNotIn("passed", snapshot)
        draft = {"episode": 9, **{field: "乙进入仓库。" for field in v.TARGETS}}
        coverage = [{"factId": "f1", "field": field, "quote": "乙进入仓库"} for field in v.TARGETS]
        self.registry.validate_coverage(snapshot, draft, coverage)
        wire = self.review_wire(); wire["passed"] = False
        wire["checks"][2]["status"] = "needs_revision"
        wire["issues"] = [{"field": "content", "code": "cause", "quote": "乙进入仓库", "detail": "原文为未进入，否定结果被颠倒",
                           "references": [{"id": self.index_row()["id"]}]}]
        wire["factChecks"][2]["status"] = "needs_revision"
        normal, checks = self.registry.decode_review(snapshot, wire)
        self.assertFalse(normal["passed"])
        self.assertEqual("needs_revision", checks[2]["status"])

    def test_complete_fact_review_preserves_normal_review_and_all_source_references(self):
        normal, checks = self.registry.decode_review(self.snapshot(), self.review_wire())
        draft = {"episode": 9, "summary": "甲" * 50, "synopsis": "乙" * 200, "content": "丙" * 500}
        self.assertEqual([], v.review(normal, draft, self.book, episode=9, kind="body_review",
                                      required_rules=[self.mapping["rows"][0]], original=False))
        self.assertEqual(3, len(checks))
        self.assertEqual({"source", "rule"}, {ref["kind"] for ref in checks[0]["references"]})

    def test_fact_review_cannot_omit_checks_or_synthesize_supported_placeholders(self):
        for mutate in (lambda w: w["factChecks"].pop(), lambda w: w["factChecks"].append(w["factChecks"][0]),
                       lambda w: w["factChecks"][0].update(factId="f2"),
                       lambda w: w["factChecks"][0].update(detail=""),
                       lambda w: w["factChecks"][0].update(status="needs_revision")):
            wire = self.review_wire(); mutate(wire)
            with self.assertRaises(facts.FactChecklistError): self.registry.decode_review(self.snapshot(), wire)

    def test_fact_review_cannot_use_rule_only_reference_for_a_source_fact(self):
        wire = self.review_wire(); wire["factChecks"][0]["references"] = wire["checks"][-1]["references"]
        with self.assertRaises(facts.FactChecklistError): self.registry.decode_review(self.snapshot(), wire)

    def test_replacement_fact_checks_accept_actual_rule_only_and_standard_review_stays_complete(self):
        snapshot = self.registry.freeze(self.replacement_fact())
        wire = self.review_wire()
        reference = {"id": next(row["id"] for row in self.registry.index() if row["kind"] == "rule" and row["cellIndex"] == 2)}
        for check in wire["factChecks"]: check["references"] = [reference]
        normal, checks = self.registry.decode_review(snapshot, wire)
        self.assertEqual(3, len(normal["checks"]) - 1)
        self.assertEqual(1, len(normal["ruleChecks"]))
        self.assertTrue(all({ref["kind"] for ref in check["references"]} == {"rule"} for check in checks))
        draft = {"episode": 9, "summary": "甲" * 50, "synopsis": "乙" * 200, "content": "丙" * 500}
        self.assertEqual([], v.review(normal, draft, self.book, episode=9, kind="body_review",
                                      required_rules=[self.mapping["rows"][0]], original=False))

    def test_replacement_fact_checks_cannot_use_source_only_or_inapplicable_rule(self):
        snapshot = self.registry.freeze(self.replacement_fact())
        for reference in ({"id": self.index_row()["id"]},
                          {"id": next(row["id"] for row in self.make(episode=10).index() if row["kind"] == "rule")}):
            wire = self.review_wire(); wire["factChecks"][0]["references"] = [reference]
            with self.subTest(reference=reference), self.assertRaises(facts.FactChecklistError):
                self.registry.decode_review(snapshot, wire)

    def test_canonical_rule_only_fact_review_preserves_the_same_actual_rule_cell(self):
        snapshot = self.registry.freeze(self.replacement_fact())
        wire = self.review_wire()
        normal = self.registry.registry.decode_review({key: wire[key] for key in v.schema("body_review")["properties"]})
        reference = snapshot["checklist"]["facts"][0]["references"][0]
        normal["factChecks"] = [{**check, "references": [copy.deepcopy(reference)]} for check in wire["factChecks"]]
        decoded, checks = self.registry.decode_review(snapshot, normal, short_references=False)
        self.assertEqual(reference, checks[0]["references"][0])
        self.assertEqual("body_review", decoded["kind"])

    def test_rule_basis_does_not_bypass_missing_fact_checks_or_normal_source_checks(self):
        snapshot = self.registry.freeze(self.replacement_fact()); wire = self.review_wire()
        reference = {"id": next(row["id"] for row in self.registry.index() if row["kind"] == "rule" and row["cellIndex"] == 2)}
        for check in wire["factChecks"]: check["references"] = [reference]
        missing = copy.deepcopy(wire); missing["factChecks"].pop()
        with self.assertRaises(facts.FactChecklistError): self.registry.decode_review(snapshot, missing)
        wire["checks"][0]["references"] = [reference]
        normal, _ = self.registry.decode_review(snapshot, wire)
        draft = {"episode": 9, "summary": "甲" * 50, "synopsis": "乙" * 200, "content": "丙" * 500}
        with self.assertRaises(v.InvalidOutput):
            v.review(normal, draft, self.book, episode=9, kind="body_review", required_rules=[self.mapping["rows"][0]], original=False)

    def test_generic_prompt_does_not_require_fabricated_source_for_new_rule_events(self):
        prompt = facts.mapping_prompt("a" * 64)
        self.assertIn("preserved_source", prompt)
        self.assertIn("replacement_rule", prompt)
        self.assertIn("不必虚添source", prompt)
        self.assertNotIn("改变的主体/动作同时引用原文与适用规则", prompt)

    def test_extended_mapping_validates_actual_mapped_episodes_without_extra_model_calls(self):
        values = [self.checklist(), self.checklist(registry=self.make(episode=10))]
        wire = {**copy.deepcopy(self.mapping), "factChecklists": values}
        mapping, checklists = facts.split_mapping(wire)
        kwargs = {"rows": self.rules["data"], "available": [9, 10], "book": self.book,
                  "source_file": self.source["file"], "rule_file": self.rules["file"], "input_binding": "a" * 64}
        self.assertEqual({9, 10}, set(facts.validate_mapping_checklists(mapping, checklists, **kwargs)))
        for missing in (values[:1], values + values[:1], [values[0], {**values[1], "episode": 11}]):
            with self.subTest(missing=missing), self.assertRaises(facts.FactChecklistError):
                facts.validate_mapping_checklists(mapping, missing, **kwargs)

    def test_missing_mapping_rules_are_still_rejected_by_original_mapping_validator(self):
        altered = copy.deepcopy(self.mapping); altered["rows"].pop()
        with self.assertRaises(v.InvalidOutput):
            facts.validate_mapping_checklists(altered, [self.checklist()], rows=self.rules["data"], available=[9, 10],
                                              book=self.book, source_file=self.source["file"], rule_file=self.rules["file"], input_binding="a" * 64)

    def test_schema_extensions_retain_every_existing_production_contract(self):
        for augmented, base, added in ((facts.mapping_schema(), v.schema("mapping"), "factChecklists"),
                                      (facts.identity_schema(), v.schema("identity"), "factChecklist"),
                                      (facts.body_schema(), v.schema("body"), "factCoverage")):
            augmented["properties"].pop(added); augmented["required"].remove(added)
            self.assertEqual(base, augmented)

    def test_invalid_input_binding_never_defaults_to_an_unbound_checklist(self):
        for binding in ("", None, 1, "A" * 64, "a" * 63):
            with self.subTest(binding=binding), self.assertRaises(facts.FactChecklistError): self.make(binding=binding)


if __name__ == "__main__":
    unittest.main()
