"""Contract tests use synthetic prose, never a user's expected plot or labels."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import semantic_review as semantic
import validation as v
import workbook_evidence as workbook


class SemanticReviewTests(unittest.TestCase):
    def setUp(self):
        self.draft = {"episode": 4, "summary": "甲来到大厅。",
                      "synopsis": "甲来到大厅，乙还没有离开。",
                      "content": "甲来到大厅。乙还没有离开，只有丙回答了问题。"}
        self.evidence = [
            {"id": "source-current", "kind": "source", "episode": 4, "field": "content",
             "text": "甲来到大厅。乙还没有离开，只有丙回答了问题。"},
            {"id": "rule-current", "kind": "rule", "episode": 4, "sheetName": "规则", "rowNumber": 17,
             "cellIndex": 2, "text": "甲来到大厅。乙还没有离开，只有丙回答了问题。"},
        ]
        self.adapter = semantic.ReplacementSemanticReview(self.draft, self.evidence)
        self.base = workbook.body_review_schema()
        self.contract = self.adapter.schema(self.base)
        self.wire = {"kind": "body_review", "passed": True, "issues": [], "ruleChecks": [],
                     "checks": [{"field": f, "status": "supported", "detail": "已核对该字段",
                                 "references": [{"id": "source-current"}]} for f in semantic.FIELDS],
                     "semanticComparisons": {f: [self.comparison(field=f)] for f in semantic.FIELDS}}

    def comparison(self, field=None, **values):
        quote = self.draft[field] if field else "甲来到大厅"
        return {"draftQuote": quote, "dimensions": ["statement"],
                "sourceSpans": [{"id": "rule-current", "quote": "甲来到大厅"}],
                "verdict": "supported", "detail": "行动主体与原句一致", "issueIndexes": [], **values}

    def problem(self, verdict="unsupported"):
        value = deepcopy(self.wire)
        value["passed"] = False
        value["checks"][2]["status"] = "needs_revision"
        value["issues"] = [{"field": "content", "code": "unsupported", "quote": "只有丙回答了问题",
                            "detail": "需要核对发言范围", "references": [{"id": "rule-current"}]}]
        value["semanticComparisons"]["content"] = [self.comparison(
            draftQuote=self.draft["content"], dimensions=["scope", "group_reaction"], verdict=verdict,
            sourceSpans=[{"id": "rule-current", "quote": self.evidence[1]["text"]}],
            detail="模型报告范围疑点，适配器仅校验报告与证据及问题关联", issueIndexes=[0])]
        return value

    def test_schema_adds_only_extension_and_does_not_mutate_base(self):
        before = deepcopy(self.base)
        actual = deepcopy(self.contract)
        actual["properties"].pop(semantic.EXTENSION)
        actual["required"].remove(semantic.EXTENSION)
        self.assertEqual(before, actual)
        self.assertEqual(workbook.body_review_schema(), self.base)
        for field in semantic.FIELDS:
            identifier = self.contract["properties"][semantic.EXTENSION]["properties"][field]["items"]["properties"]["sourceSpans"]["items"]["properties"]["id"]
            self.assertEqual([row["id"] for row in self.evidence], identifier["enum"])

    def test_decode_preserves_every_base_field_and_does_not_mutate_wire(self):
        before = deepcopy(self.wire)
        decoded = self.adapter.decode(self.wire)
        expected = deepcopy(before); expected.pop(semantic.EXTENSION)
        self.assertEqual(expected, decoded)
        self.assertEqual(before, self.wire)
        decoded["checks"][0]["detail"] = "changed"
        self.assertEqual(before, self.wire)

    def test_default_contract_allows_decode_without_prior_schema_call(self):
        adapter = semantic.ReplacementSemanticReview(self.draft, self.evidence)
        self.assertNotIn(semantic.EXTENSION, adapter.decode(self.wire))

    def test_constructor_and_index_snapshots_are_not_rebound_by_caller(self):
        before = self.adapter.index()
        self.draft["content"] = "外部修改"
        self.evidence[0]["text"] = "外部修改"
        index = self.adapter.index(); index["evidenceIds"].clear()
        self.assertEqual(before, self.adapter.index())
        self.adapter.decode(self.wire)

    def test_missing_extra_or_empty_body_field_is_rejected(self):
        for mode in ("missing", "extra", "empty"):
            wire = deepcopy(self.wire)
            comparisons = wire[semantic.EXTENSION]
            if mode == "missing": comparisons.pop("summary")
            elif mode == "extra": comparisons["mapping"] = [self.comparison()]
            else: comparisons["summary"] = []
            with self.subTest(mode=mode), self.assertRaises(v.InvalidOutput):
                self.adapter.decode(wire)

    def test_draft_locator_cannot_be_paraphrase_other_field_or_blank(self):
        for quote in ("甲走入大厅", "只有丙回答了问题", " "):
            wire = deepcopy(self.wire)
            wire[semantic.EXTENSION]["summary"][0]["draftQuote"] = quote
            with self.subTest(quote=quote), self.assertRaises(v.InvalidOutput):
                self.adapter.decode(wire)

    def test_source_span_requires_registered_id_and_exact_text(self):
        for span in ({"id": "other-episode", "quote": "甲来到大厅"},
                     {"id": "rule-current", "quote": "甲走入大厅"},
                     {"id": "rule-current", "quote": " "}):
            wire = deepcopy(self.wire)
            wire[semantic.EXTENSION]["content"][0]["sourceSpans"] = [span]
            with self.subTest(span=span), self.assertRaises(v.InvalidOutput):
                self.adapter.decode(wire)

    def test_all_invalid_quotes_are_reported_together_without_rewriting(self):
        wire = deepcopy(self.wire)
        wire[semantic.EXTENSION]["summary"][0]["draftQuote"] = "甲走入大厅"
        wire[semantic.EXTENSION]["content"][0]["sourceSpans"] = [
            {"id": "rule-current", "quote": "甲来到大厅……只有丙回答了问题"},
            {"id": "rule-current", "quote": "甲来到大厅，"},
        ]
        before = deepcopy(wire)
        with self.assertRaises(semantic.SemanticQuoteError) as raised:
            self.adapter.decode(wire)
        error = raised.exception
        self.assertEqual(before, wire)
        self.assertEqual([
            "/semanticComparisons/summary/0/draftQuote",
            "/semanticComparisons/content/0/sourceSpans/0/quote",
            "/semanticComparisons/content/0/sourceSpans/1/quote",
        ], [row["path"] for row in error.failures])
        self.assertEqual({"draft:summary": self.draft["summary"],
                          "source:rule-current": self.evidence[1]["text"]}, error.text_sources)
        self.assertIn("不能删除问题或缩减审查", error.correction())
        self.assertIn("不相邻原句拆成多条sourceSpans", error.correction())

    def test_draft_text_cannot_be_cited_as_source_even_if_it_is_in_other_registered_text(self):
        evidence = deepcopy(self.evidence)
        evidence[0]["text"] = "甲到场，只有丙作答。"
        adapter = semantic.ReplacementSemanticReview(self.draft, evidence)
        wire = deepcopy(self.wire)
        wire[semantic.EXTENSION]["content"][0]["sourceSpans"] = [
            {"id": "source-current", "quote": "甲来到大厅"}]
        with self.assertRaises(semantic.SemanticQuoteError) as raised:
            adapter.decode(wire)
        self.assertEqual({"source:source-current": evidence[0]["text"]}, raised.exception.text_sources)
        self.assertEqual("source-current", raised.exception.failures[0]["id"])

    def test_actual_source_punctuation_is_preserved_not_normalized(self):
        evidence = deepcopy(self.evidence)
        evidence[1]["text"] = "甲说：等……\n乙没有离开。"
        adapter = semantic.ReplacementSemanticReview(self.draft, evidence)
        wire = deepcopy(self.wire)
        for field in semantic.FIELDS:
            wire[semantic.EXTENSION][field][0]["sourceSpans"] = [
                {"id": "rule-current", "quote": "等……\n乙没有离开。"}]
        self.assertTrue(adapter.decode(wire)["passed"])
        wire[semantic.EXTENSION]["content"][0]["sourceSpans"][0]["quote"] = "等……乙没有离开。"
        with self.assertRaises(semantic.SemanticQuoteError):
            adapter.decode(wire)

    def test_draft_coverage_rejects_an_unquoted_substantive_gap(self):
        wire = deepcopy(self.wire)
        wire[semantic.EXTENSION]["content"][0]["draftQuote"] = "甲来到大厅"
        with self.assertRaises(semantic.SemanticCoverageError) as raised:
            self.adapter.decode(wire)
        self.assertTrue(raised.exception.gaps)
        self.assertTrue(all(item["field"] == "content" for item in raised.exception.gaps))
        self.assertTrue(any("只有丙回答了问题" in item["quote"]
                            for item in raised.exception.gaps))
        self.assertEqual(self.draft["content"], raised.exception.draft_sources["content"])
        self.assertIn("全部实质净字", raised.exception.correction())

    def test_full_field_quote_covers_punctuation_and_whitespace_but_not_missing_letters(self):
        wire = deepcopy(self.wire)
        self.assertTrue(self.adapter.decode(wire)["passed"])
        wire[semantic.EXTENSION]["synopsis"][0]["draftQuote"] = "甲来到大厅，乙还没有离开"
        self.assertTrue(self.adapter.decode(wire)["passed"])
        wire[semantic.EXTENSION]["synopsis"][0]["draftQuote"] = "甲来到大厅，乙还没有离"
        with self.assertRaises(semantic.SemanticCoverageError):
            self.adapter.decode(wire)

    def test_repeated_literal_quote_marks_all_exact_occurrences_for_coverage_only(self):
        draft = {"episode": 4, "summary": "甲甲乙。", "synopsis": "甲甲乙。", "content": "甲甲乙。"}
        evidence = [{"id": "rule-current", "kind": "rule", "episode": 4,
                     "sheetName": "规则", "rowNumber": 17, "cellIndex": 2,
                     "text": "甲甲乙。"}]
        adapter = semantic.ReplacementSemanticReview(draft, evidence)
        wire = deepcopy(self.wire)
        wire[semantic.EXTENSION] = {field: [self.comparison(field=field)] for field in semantic.FIELDS}
        for field in semantic.FIELDS:
            wire[semantic.EXTENSION][field][0]["draftQuote"] = "甲"
            wire[semantic.EXTENSION][field][0]["sourceSpans"] = [{"id": "rule-current", "quote": "甲"}]
            wire[semantic.EXTENSION][field].append(self.comparison(
                field=field, draftQuote="乙",
                sourceSpans=[{"id": "rule-current", "quote": "乙"}]))
        self.assertTrue(adapter.decode(wire)["passed"])

    def test_index_rejects_foreign_episode_duplicate_id_and_non_workbook_evidence(self):
        for mutation in ("episode", "id", "kind", "text"):
            evidence = deepcopy(self.evidence)
            evidence[1][mutation] = {"episode": 5, "id": "source-current", "kind": "approved", "text": ""}[mutation]
            with self.subTest(mutation=mutation), self.assertRaises(v.InvalidOutput):
                semantic.ReplacementSemanticReview(self.draft, evidence)

    def test_unsupported_and_uncertain_preserve_original_report_for_existing_repair(self):
        for verdict in ("unsupported", "uncertain"):
            wire = self.problem(verdict)
            decoded = self.adapter.decode(wire)
            self.assertFalse(decoded["passed"])
            self.assertEqual(wire["issues"], decoded["issues"])
            self.assertEqual(wire["checks"], decoded["checks"])

    def test_unresolved_comparison_cannot_pass_or_omit_issue(self):
        for mutation in ("passed", "empty", "missing", "negative", "boolean", "duplicate"):
            wire = self.problem("uncertain")
            comparison = wire[semantic.EXTENSION]["content"][0]
            if mutation == "passed": wire["passed"] = True
            else: comparison["issueIndexes"] = {
                "empty": [], "missing": [1], "negative": [-1], "boolean": [False], "duplicate": [0, 0]
            }[mutation]
            with self.subTest(mutation=mutation), self.assertRaises(v.InvalidOutput):
                self.adapter.decode(wire)

    def test_link_cannot_borrow_other_field_length_unrelated_quote_or_other_evidence(self):
        for mutation in ("field", "code", "quote", "references", "empty-detail"):
            wire = self.problem()
            issue = wire["issues"][0]
            if mutation == "field": issue["field"] = "synopsis"
            elif mutation == "code": issue["code"] = "length"
            elif mutation == "quote": issue["quote"] = "甲走出大厅"
            elif mutation == "references": issue["references"] = [{"id": "source-current"}]
            else: issue["detail"] = " "
            with self.subTest(mutation=mutation), self.assertRaises(v.InvalidOutput):
                self.adapter.decode(wire)

    def test_supported_comparison_cannot_link_to_pending_issue(self):
        wire = self.problem()
        wire[semantic.EXTENSION]["content"][0]["verdict"] = "supported"
        with self.assertRaises(v.InvalidOutput): self.adapter.decode(wire)

    def test_empty_or_duplicate_dimensions_and_reference_capacity_are_enforced(self):
        for mutation in ("empty-dimensions", "duplicate-dimensions", "empty-spans", "too-many-spans"):
            wire = deepcopy(self.wire); item = wire[semantic.EXTENSION]["content"][0]
            if mutation == "empty-dimensions": item["dimensions"] = []
            elif mutation == "duplicate-dimensions": item["dimensions"] = ["scope", "scope"]
            elif mutation == "empty-spans": item["sourceSpans"] = []
            else: item["sourceSpans"] *= 13
            with self.subTest(mutation=mutation), self.assertRaises(v.InvalidOutput):
                self.adapter.decode(wire)

    def test_normal_statement_does_not_require_inventing_a_high_risk_problem(self):
        self.assertTrue(self.adapter.decode(self.wire)["passed"])
        self.assertEqual(["statement"], self.wire[semantic.EXTENSION]["summary"][0]["dimensions"])

    def test_motive_semantics_are_not_falsely_claimed_as_program_validation(self):
        wire = deepcopy(self.wire)
        wire[semantic.EXTENSION]["content"][0]["dimensions"] = ["motive"]
        # This declaration is not sufficient proof of a motive. The adapter
        # must not pretend it can resolve that question through keywords.
        self.assertTrue(self.adapter.decode(wire)["passed"])
        self.assertIn("动机须有原始依据直接支持", self.adapter.instructions())
        self.assertIn("程序只验证结构", self.adapter.instructions())
        self.assertIn("不由程序证明语义支持", self.adapter.index()["capability"])

    def test_base_review_contract_is_still_required(self):
        for key in ("checks", "issues", "ruleChecks"):
            wire = deepcopy(self.wire); wire.pop(key)
            with self.subTest(key=key), self.assertRaises(v.InvalidOutput):
                self.adapter.decode(wire)


if __name__ == "__main__":
    unittest.main()
