"""Synthetic contract tests; neither examples nor assertions certify facts."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import compact_semantic_review as compact
import semantic_review as semantic
import validation as v
import workbook_evidence as workbook
import test_workbook_evidence as fixtures


def extend(adapter, base):
    wire = deepcopy(base)
    index = adapter.index()
    wire[compact.BINDING] = {key: index[key] for key in ("version", "bodySha256", "evidenceSha256")}
    wire[compact.EXTENSION] = {
        field: [{"sentenceId": row["id"], "verdict": "supported",
                 "sourceIds": [index["evidenceIds"][0]], "issueIndexes": []} for row in rows]
        for field, rows in index["sentences"].items()}
    return wire


class CompactSemanticReviewTests(unittest.TestCase):
    def setUp(self):
        self.draft = {"episode": 4, "summary": "甲来到大厅。甲来到大厅。",
                      "synopsis": "甲来到大厅，乙没有离开。",
                      "content": "甲来到大厅。乙没有离开，只有丙回答了问题。"}
        self.evidence = [
            {"id": "source-current", "kind": "source", "episode": 4,
             "field": "content", "text": self.draft["content"]},
            {"id": "rule-current", "kind": "rule", "episode": 4,
             "sheetName": "规则", "rowNumber": 17, "cellIndex": 2,
             "text": "甲来到大厅。乙没有离开，只有丙回答了问题。"}]
        self.adapter = compact.ReplacementCompactSemanticReview(self.draft, self.evidence)
        self.base = {"kind": "body_review", "passed": True, "issues": [], "ruleChecks": [],
                     "checks": [{"field": f, "status": "supported", "detail": "合成模型声明完整核查",
                                 "references": [{"id": "source-current"}]} for f in semantic.FIELDS]}
        self.wire = extend(self.adapter, self.base)

    def problem(self, verdict="unsupported"):
        wire = deepcopy(self.wire)
        wire["passed"] = False
        wire["checks"][2]["status"] = "needs_revision"
        wire["issues"] = [{"field": "content", "code": "unsupported", "quote": "只有丙回答了问题",
                           "detail": "合成模型报告此处范围未获支持",
                           "references": [{"id": "rule-current"}]}]
        item = wire[compact.EXTENSION]["content"][1]
        item.update(verdict=verdict, sourceIds=["rule-current"], issueIndexes=[0])
        return wire

    def test_base_contract_and_model_output_preserved_without_generated_judgments(self):
        schema = workbook.body_review_schema()
        before = deepcopy(schema)
        contract = self.adapter.schema(schema)
        contract["properties"].pop(compact.BINDING)
        contract["properties"].pop(compact.EXTENSION)
        contract["required"].remove(compact.BINDING)
        contract["required"].remove(compact.EXTENSION)
        self.assertEqual(before, contract)
        self.assertEqual(before, schema)
        before = deepcopy(self.wire)
        self.assertEqual(self.base, self.adapter.decode(self.wire))
        self.assertEqual(before, self.wire)

    def test_same_offset_sentence_ids_as_existing_candidate_and_full_net_coverage(self):
        old = semantic.ReplacementSentenceSemanticReview(self.draft, self.evidence)
        self.assertEqual(old.index()["sentences"], self.adapter.index()["sentences"])
        rows = self.adapter.index()["sentences"]["summary"]
        self.assertEqual(rows[0]["text"], rows[1]["text"])
        self.assertNotEqual(rows[0]["id"], rows[1]["id"])
        for field, rows in self.adapter.index()["sentences"].items():
            self.assertEqual(v.count(self.draft[field]), sum(v.count(row["text"]) for row in rows))

    def test_blank_substantive_field_cannot_be_declared_fully_checked(self):
        for text in (" ", "？！。"):
            with self.subTest(text=text), self.assertRaises(v.InvalidOutput):
                compact.ReplacementCompactSemanticReview({**self.draft, "summary": text}, self.evidence)

    def test_caller_mutation_cannot_rebind_input_or_index(self):
        before = self.adapter.index()
        self.draft["content"] += "外部修改"
        self.evidence[0]["text"] += "外部修改"
        index = self.adapter.index()
        index["sentences"]["content"].clear()
        self.assertEqual(before, self.adapter.index())
        self.adapter.decode(self.wire)

    def test_explicit_protocol_does_not_accept_or_fallback_to_legacy(self):
        for mode in ("base-only", "legacy", "sentence", "extra-prose"):
            wire = deepcopy(self.wire)
            if mode == "base-only": wire = deepcopy(self.base)
            elif mode == "legacy": wire[semantic.EXTENSION] = wire.pop(compact.EXTENSION)
            elif mode == "sentence": wire[semantic.SENTENCE_EXTENSION] = wire.pop(compact.EXTENSION)
            else: wire[compact.EXTENSION]["content"][0]["detail"] = "重复说明"
            with self.subTest(mode=mode), self.assertRaises(v.InvalidOutput):
                self.adapter.decode(wire)

    def test_cannot_double_extend_or_use_other_review_kind(self):
        for schema in (self.adapter.schema(workbook.body_review_schema()), v.schema("core_review"),
                       semantic.ReplacementSemanticReview(self.draft, self.evidence).schema(workbook.body_review_schema())):
            with self.subTest(schema=schema["properties"]["kind"]), self.assertRaises(v.InvalidOutput):
                self.adapter.schema(schema)

    def test_missing_duplicate_cross_field_and_foreign_sentences_rejected(self):
        for mode in ("missing", "duplicate", "cross-field", "foreign"):
            wire = deepcopy(self.wire)
            rows = wire[compact.EXTENSION]["summary"]
            if mode == "missing": rows.pop()
            elif mode == "duplicate": rows[1]["sentenceId"] = rows[0]["sentenceId"]
            elif mode == "cross-field": rows[0]["sentenceId"] = wire[compact.EXTENSION]["content"][0]["sentenceId"]
            else: rows[0]["sentenceId"] = "foreign"
            with self.subTest(mode=mode), self.assertRaises(v.InvalidOutput):
                self.adapter.decode(wire)

    def test_order_is_not_a_fact_or_coverage_requirement(self):
        wire = deepcopy(self.wire)
        wire[compact.EXTENSION]["summary"].reverse()
        self.assertEqual(self.base, self.adapter.decode(wire))

    def test_stale_draft_episode_and_same_id_changed_source_bindings_rejected(self):
        for mode in ("draft", "episode", "source-text", "source-id"):
            draft, evidence = deepcopy(self.draft), deepcopy(self.evidence)
            if mode == "draft": draft["summary"] += "乙离开。"
            elif mode == "episode":
                draft["episode"] += 1
                for row in evidence: row["episode"] = draft["episode"]
            elif mode == "source-text": evidence[0]["text"] += "乙离开。"
            else: evidence[0]["id"] += "-new"
            other = compact.ReplacementCompactSemanticReview(draft, evidence)
            with self.subTest(mode=mode), self.assertRaises(v.InvalidOutput):
                other.decode(self.wire)

    def test_source_capacity_unknown_foreign_and_duplicate_ids_fail_closed(self):
        for sources in ([], ["foreign"], ["source-current"] * 2, ["rule-current"] * 13):
            wire = deepcopy(self.wire)
            wire[compact.EXTENSION]["content"][0]["sourceIds"] = sources
            with self.subTest(sources=sources), self.assertRaises(v.InvalidOutput):
                self.adapter.decode(wire)

    def test_uncertain_or_unsupported_is_preserved_and_requires_same_sentence_issue(self):
        for verdict in ("unsupported", "uncertain"):
            wire = self.problem(verdict)
            before = deepcopy(wire)
            decoded = self.adapter.decode(wire)
            self.assertFalse(decoded["passed"])
            self.assertEqual(wire["issues"], decoded["issues"])
            self.assertEqual(before, wire)
            for mode in ("empty", "wrong-field", "other-sentence", "length", "wrong-reference", "foreign-index", "duplicate-index", "empty-detail"):
                broken = deepcopy(wire)
                item, issue = broken[compact.EXTENSION]["content"][1], broken["issues"][0]
                if mode == "empty": item["issueIndexes"] = []
                elif mode == "wrong-field": issue["field"] = "summary"
                elif mode == "other-sentence": issue["quote"] = "甲来到大厅"
                elif mode == "length": issue["code"] = "length"
                elif mode == "wrong-reference": issue["references"] = [{"id": "source-current"}]
                elif mode == "foreign-index": item["issueIndexes"] = [1]
                elif mode == "duplicate-index": item["issueIndexes"] = [0, 0]
                else: issue["detail"] = " "
                with self.subTest(verdict=verdict, mode=mode), self.assertRaises(v.InvalidOutput):
                    self.adapter.decode(broken)

    def test_supported_cannot_close_reported_content_issue(self):
        for mode in ("linked", "unlinked"):
            wire = self.problem()
            item = wire[compact.EXTENSION]["content"][1]
            item["verdict"] = "supported"
            if mode == "unlinked": item["issueIndexes"] = []
            with self.subTest(mode=mode), self.assertRaises(v.InvalidOutput):
                self.adapter.decode(wire)

    def test_empty_missing_issue_does_not_need_invented_sentence_but_still_blocks_pass(self):
        wire = self.problem()
        wire["issues"][0].update(code="missing", quote="")
        wire[compact.EXTENSION]["content"][1].update(verdict="supported", issueIndexes=[])
        self.assertFalse(self.adapter.decode(wire)["passed"])
        wire["passed"] = True
        with self.assertRaises(v.InvalidOutput): self.adapter.decode(wire)

    def test_field_and_pass_status_cannot_conflict_with_real_issues(self):
        for mode in ("passed", "unsupported-check", "blank-detail", "missing-field", "duplicate-field"):
            wire = self.problem()
            if mode == "passed": wire["passed"] = True
            elif mode == "unsupported-check": wire["checks"][2]["status"] = "supported"
            elif mode == "blank-detail": wire["checks"][0]["detail"] = " "
            elif mode == "missing-field": wire["checks"].pop()
            else: wire["checks"].append(deepcopy(wire["checks"][0]))
            with self.subTest(mode=mode), self.assertRaises(v.InvalidOutput):
                self.adapter.decode(wire)


class CompactCanonicalIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.WorkbookEvidenceTests("runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.adapter = compact.ReplacementCompactSemanticReview(self.fixture.draft, self.fixture.registry.index())
        self.wire = extend(self.adapter, self.fixture.wire())

    def decode(self, wire):
        result = self.fixture.registry.decode_review(self.adapter.decode(wire))
        self.fixture.validate(result)
        return result

    def test_real_registry_and_canonical_validator_remain_required(self):
        result = self.decode(self.wire)
        self.assertTrue(result["passed"])
        self.assertEqual(self.fixture.source["sha256"], result["checks"][0]["references"][0]["sha256"])
        self.assertEqual([], v.length_issues(self.fixture.draft, 10))

    def test_all_required_rule_checks_and_original_source_citations_still_required(self):
        for mode in ("rule-missing", "check-with-rule-only", "wrong-citation"):
            wire = deepcopy(self.wire)
            if mode == "rule-missing": wire["ruleChecks"].pop()
            elif mode == "check-with-rule-only": wire["checks"][0]["references"] = deepcopy(wire["checks"][-1]["references"])
            else: wire["checks"][0]["references"] = [{"id": "foreign-source"}]
            with self.subTest(mode=mode), self.assertRaises((v.InvalidOutput, workbook.WorkbookEvidenceError)):
                self.decode(wire)

    def test_changed_evidence_file_fails_in_existing_registry(self):
        Path(self.fixture.source["file"]).write_text("{}", encoding="utf-8")
        with self.assertRaises(workbook.WorkbookEvidenceError): self.decode(self.wire)

    def test_length_gate_is_not_replaced_or_relaxed(self):
        draft = {**self.fixture.draft, "content": "丙" * 449}
        adapter = compact.ReplacementCompactSemanticReview(draft, self.fixture.registry.index())
        self.assertTrue(adapter.decode(extend(adapter, self.fixture.wire()))["passed"])
        self.assertEqual(["content"], [row["field"] for row in v.length_issues(draft, 10)])
        # The review transport cannot declare mechanical length approval.
        self.assertEqual((450, 550), v.length_bounds(500, 10))


if __name__ == "__main__":
    unittest.main()
