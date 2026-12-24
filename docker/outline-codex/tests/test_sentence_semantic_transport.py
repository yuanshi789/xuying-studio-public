"""Sentence-ID transport tests; canonical quote validation remains in semantic_review."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import semantic_review as semantic
import validation as v
import workbook_evidence as workbook


class SentenceSemanticTransportTests(unittest.TestCase):
    def setUp(self):
        self.draft = {
            "episode": 4,
            "summary": "甲来到大厅。甲来到大厅。",
            "synopsis": "甲来到大厅，乙没有离开。",
            "content": "甲来到大厅。乙没有离开，只有丙回答了问题。",
        }
        self.evidence = [
            {"id": "source-summary", "kind": "source", "episode": 4,
             "field": "summary", "text": self.draft["summary"]},
            {"id": "source-synopsis", "kind": "source", "episode": 4,
             "field": "synopsis", "text": self.draft["synopsis"]},
            {"id": "source-content", "kind": "source", "episode": 4,
             "field": "content", "text": self.draft["content"]},
            {"id": "rule-current", "kind": "rule", "episode": 4,
             "sheetName": "规则", "rowNumber": 17, "cellIndex": 2,
             "text": "甲来到大厅。乙没有离开，只有丙回答了问题。"},
        ]
        self.adapter = semantic.ReplacementSentenceSemanticReview(self.draft, self.evidence)
        self.base = workbook.body_review_schema()
        self.wire = self.make_wire()

    def make_wire(self):
        result = {
            "kind": "body_review", "passed": True, "issues": [], "ruleChecks": [],
            "checks": [{"field": field, "status": "supported", "detail": "逐句核对",
                         "references": [{"id": "source-" + field}]} for field in v.TARGETS],
            "sentenceSemanticComparisons": {},
        }
        for field, rows in self.adapter.index()["sentences"].items():
            result["sentenceSemanticComparisons"][field] = []
            source_id = "source-" + field
            for row in rows:
                result["sentenceSemanticComparisons"][field].append({
                    "sentenceId": row["id"], "dimensions": ["subject", "scope"],
                    "sourceSentenceIds": [self.source_sentence_id(source_id, row["text"])],
                    "verdict": "supported", "detail": "主体、范围和句内断言逐句核对",
                    "issueIndexes": [],
                })
        return result

    def source_sentence_id(self, evidence_id, sentence):
        matches = [row for row in self.adapter.index()["sourceSentences"]
                   if row["evidenceId"] == evidence_id and sentence in row["text"]]
        self.assertTrue(matches)
        return matches[0]["id"]

    def test_schema_is_explicit_sentence_transport_and_keeps_canonical_contract(self):
        before = deepcopy(self.base)
        schema = self.adapter.schema(self.base)
        self.assertIn("sentenceSemanticComparisons", schema["properties"])
        self.assertNotIn("semanticComparisons", schema["properties"])
        item = schema["properties"]["sentenceSemanticComparisons"]["properties"]["summary"]["items"]
        self.assertIn("sentenceId", item["properties"])
        self.assertNotIn("draftQuote", item["properties"])
        self.assertEqual(set(row["id"] for row in self.adapter.index()["sourceSentences"]),
                         set(item["properties"]["sourceSentenceIds"]["items"]["enum"]))
        self.assertNotIn("sourceSpans", item["properties"])
        self.assertEqual(before, self.base)

    def test_repeated_sentence_text_gets_distinct_offset_ids(self):
        rows = self.adapter.index()["sentences"]["summary"]
        self.assertEqual(["甲来到大厅。", "甲来到大厅。"], [row["text"] for row in rows])
        self.assertNotEqual(rows[0]["id"], rows[1]["id"])
        self.assertNotEqual((rows[0]["start"], rows[0]["end"]),
                            (rows[1]["start"], rows[1]["end"]))

    def test_decode_restores_quotes_and_runs_canonical_validation(self):
        before = deepcopy(self.wire)
        with patch.object(self.adapter._canonical, "decode", wraps=self.adapter._canonical.decode) as decode:
            decoded = self.adapter.decode(self.wire)
        restored = decode.call_args.args[0]
        for field, rows in self.adapter.index()["sentences"].items():
            self.assertEqual([row["text"] for row in rows],
                             [row["draftQuote"] for row in restored[semantic.EXTENSION][field]])
        self.assertEqual(before, self.wire)
        self.assertNotIn("sentenceSemanticComparisons", decoded)
        self.assertNotIn("semanticComparisons", decoded)
        self.assertTrue(decoded["passed"])
        self.assertEqual(self.wire["sentenceSemanticComparisons"]["summary"][0]["sentenceId"],
                         self.adapter.index()["sentences"]["summary"][0]["id"])

    def test_missing_duplicate_cross_field_and_full_field_rows_fail_closed(self):
        for mutation in ("missing", "duplicate", "cross-field", "full-field"):
            wire = deepcopy(self.wire)
            rows = wire["sentenceSemanticComparisons"]["summary"]
            if mutation == "missing":
                rows.pop()
            elif mutation == "duplicate":
                rows[1]["sentenceId"] = rows[0]["sentenceId"]
            elif mutation == "cross-field":
                rows[0]["sentenceId"] = self.adapter.index()["sentences"]["synopsis"][0]["id"]
            else:
                rows[0].pop("sentenceId")
                rows[0]["draftQuote"] = self.draft["summary"]
            with self.subTest(mutation=mutation), self.assertRaises(v.InvalidOutput):
                self.adapter.decode(wire)

    def test_stale_id_from_another_draft_fails(self):
        for changed in ({**self.draft, "content": self.draft["content"] + "丙离开。"},
                        {**self.draft, "episode": 5}):
            evidence = [{**row, "episode": changed["episode"]} for row in self.evidence]
            other = semantic.ReplacementSentenceSemanticReview(changed, evidence)
            wire = deepcopy(self.wire)
            wire["sentenceSemanticComparisons"]["content"][0]["sentenceId"] = (
                other.index()["sentences"]["content"][0]["id"])
            with self.subTest(changed=changed), self.assertRaises(v.InvalidOutput):
                self.adapter.decode(wire)

    def test_each_sentence_must_explicitly_cover_subject_and_scope(self):
        wire = deepcopy(self.wire)
        wire["sentenceSemanticComparisons"]["content"][0]["dimensions"] = ["statement"]
        with self.assertRaisesRegex(semantic.SemanticReviewError, "subject与scope"):
            self.adapter.decode(wire)

    def test_source_quote_and_issue_linkage_still_use_canonical_checks(self):
        wire = deepcopy(self.wire)
        item = wire["sentenceSemanticComparisons"]["content"][1]
        item["sourceSentenceIds"][0] = "foreign-episode"
        with self.assertRaises(v.InvalidOutput) as raised:
            self.adapter.decode(wire)
        wire = deepcopy(self.wire)
        wire[semantic.SENTENCE_EXTENSION]["content"][0]["sourceSentenceIds"] = [
            self.wire[semantic.SENTENCE_EXTENSION]["content"][0]["sourceSentenceIds"][0]] * 2
        with self.assertRaises(semantic.SemanticReviewError):
            self.adapter.decode(wire)

    def problem(self):
        wire = deepcopy(self.wire)
        wire["passed"] = False
        wire["checks"][2]["status"] = "needs_revision"
        wire["issues"] = [{"field": "content", "code": "unsupported", "quote": "只有丙回答了问题",
                           "detail": "合成疑点，由审查模型报告而非程序推断",
                           "references": [{"id": "source-content"}]}]
        item = wire["sentenceSemanticComparisons"]["content"][1]
        item.update(verdict="unsupported", issueIndexes=[0], detail="需核对作答范围")
        return wire

    def test_unresolved_sentence_preserves_issue_and_cannot_borrow_other_sentence(self):
        wire = self.problem()
        decoded = self.adapter.decode(wire)
        self.assertFalse(decoded["passed"])
        self.assertEqual(wire["issues"], decoded["issues"])
        for mutation in ("passed", "omit-issue", "other-field", "other-sentence", "other-source", "length"):
            wire = self.problem()
            if mutation == "passed": wire["passed"] = True
            elif mutation == "omit-issue": wire["issues"] = []
            elif mutation == "other-field": wire["issues"][0]["field"] = "summary"
            elif mutation == "other-sentence": wire["issues"][0]["quote"] = "甲来到大厅"
            elif mutation == "other-source": wire["issues"][0]["references"] = [{"id": "rule-current"}]
            else: wire["issues"][0]["code"] = "length"
            with self.subTest(mutation=mutation), self.assertRaises(v.InvalidOutput):
                self.adapter.decode(wire)

    def test_all_substantive_unicode_characters_are_covered_at_exact_offsets(self):
        text = ' \r\n甲说：“金额是1.25美元？！”\r\n乙答：是。\n甲又说。甲又说。 \n末段𠮷A9\u0301😀'
        spans = semantic._semantic_sentence_spans(text)
        net = semantic.ReplacementSemanticReview._net_positions(text)
        self.assertEqual(net, [index for start, end in spans for index in range(start, end)
                               if index in net])
        self.assertEqual('甲说：“金额是1.25美元？！”', text[spans[0][0]:spans[0][1]])
        self.assertIn("𠮷A9\u0301😀", text[spans[-1][0]:spans[-1][1]])
        self.assertEqual(len(spans), len(set(spans)))

    def test_blank_substantive_body_and_legacy_transport_are_not_accepted(self):
        draft = {**self.draft, "summary": "。！？"}
        with self.assertRaisesRegex(semantic.SemanticReviewError, "全部净字"):
            semantic.ReplacementSentenceSemanticReview(draft, self.evidence)
        wire = deepcopy(self.wire)
        wire[semantic.EXTENSION] = wire.pop(semantic.SENTENCE_EXTENSION)
        with self.assertRaises(v.InvalidOutput):
            self.adapter.decode(wire)

    def test_index_and_schema_are_snapshots_and_no_rule_keywords_decide_truth(self):
        before = self.adapter.index()
        self.draft["content"] = "改变草稿"
        self.evidence[0]["text"] = "改变材料"
        index = self.adapter.index()
        index["sentences"]["content"][0]["text"] = "篡改索引"
        self.assertEqual(before, self.adapter.index())
        self.assertTrue(self.adapter.decode(self.wire)["passed"])
        self.assertIn("不由程序证明语义正确", self.adapter.index()["capability"])
        self.assertIn("被转述命题的主体", self.adapter.instructions())
        self.assertIn("排他性", self.adapter.instructions())
        self.assertNotIn("独自", self.adapter.instructions())

    def test_double_extension_missing_base_fields_and_empty_comparisons_are_rejected(self):
        contract = self.adapter.schema(self.base)
        with self.assertRaises(semantic.SemanticReviewError):
            self.adapter.schema(contract)
        for mutation in ("checks", "ruleChecks", "issues", "empty", "extra"):
            wire = deepcopy(self.wire)
            if mutation == "empty": wire[semantic.SENTENCE_EXTENSION]["summary"] = []
            elif mutation == "extra": wire[semantic.SENTENCE_EXTENSION]["mapping"] = []
            else: wire.pop(mutation)
            with self.subTest(mutation=mutation), self.assertRaises(v.InvalidOutput):
                self.adapter.decode(wire)

    def test_source_sentence_registry_preserves_every_character_and_duplicate_location(self):
        evidence = deepcopy(self.evidence)
        text = '  \n甲说：“值1.25美元。”\r\n甲说：“值1.25美元。”\n。！？ \n'
        evidence[3]["text"] = text
        adapter = semantic.ReplacementSentenceSemanticReview(self.draft, evidence)
        rows = [row for row in adapter.index()["sourceSentences"] if row["evidenceId"] == "rule-current"]
        self.assertEqual(text, "".join(row["text"] for row in rows))
        self.assertEqual(0, rows[0]["start"])
        self.assertEqual(len(text), rows[-1]["end"])
        self.assertEqual([row["end"] for row in rows[:-1]], [row["start"] for row in rows[1:]])
        self.assertEqual(len(rows), len({row["id"] for row in rows}))
        self.assertTrue(all(row["text"] == text[row["start"]:row["end"]] for row in rows))

    def test_same_source_id_multiple_sentences_restore_exact_spans_and_old_issue_ids(self):
        wire = self.problem()
        sources = [row for row in self.adapter.index()["sourceSentences"]
                   if row["evidenceId"] == "source-content"]
        item = wire[semantic.SENTENCE_EXTENSION]["content"][1]
        item["sourceSentenceIds"] = [row["id"] for row in sources]
        with patch.object(self.adapter._canonical, "decode", wraps=self.adapter._canonical.decode) as decode:
            result = self.adapter.decode(wire)
        restored = decode.call_args.args[0][semantic.EXTENSION]["content"][1]
        self.assertEqual([{"id": "source-content", "quote": row["text"]} for row in sources],
                         restored["sourceSpans"])
        self.assertEqual(wire["issues"], result["issues"])
        wire["issues"][0]["references"] = [{"id": sources[0]["id"]}]
        with self.assertRaisesRegex(semantic.SemanticReviewError, "原始依据编号"):
            self.adapter.decode(wire)

    def test_source_ids_bind_complete_evidence_and_current_episode(self):
        for mode in ("text", "evidence-id", "episode", "draft"):
            draft, evidence = deepcopy(self.draft), deepcopy(self.evidence)
            if mode == "text": evidence[0]["text"] += "乙离开。"
            elif mode == "evidence-id": evidence[0]["id"] += "-new"
            elif mode == "episode":
                draft["episode"] = 5
                for row in evidence: row["episode"] = 5
            else: draft["synopsis"] += "乙离开。"
            other = semantic.ReplacementSentenceSemanticReview(draft, evidence)
            wire = deepcopy(self.wire)
            wire[semantic.SENTENCE_EXTENSION]["content"][0]["sourceSentenceIds"] = [
                other.index()["sourceSentences"][0]["id"]]
            with self.subTest(mode=mode), self.assertRaises(v.InvalidOutput):
                self.adapter.decode(wire)

    def test_reference_limit_applies_per_comparison_without_truncating_registry(self):
        evidence = deepcopy(self.evidence)
        evidence[3]["text"] = "".join(f"第{number}次行动。" for number in range(20))
        adapter = semantic.ReplacementSentenceSemanticReview(self.draft, evidence)
        sources = [row for row in adapter.index()["sourceSentences"] if row["evidenceId"] == "rule-current"]
        self.assertEqual(20, len(sources))
        wire = deepcopy(self.wire)
        # IDs bind the entire registry, so rebuild all source selections.
        index = adapter.index()
        for field, items in wire[semantic.SENTENCE_EXTENSION].items():
            source = next(row for row in index["sourceSentences"] if row["evidenceId"] == "source-" + field)
            for item in items: item["sourceSentenceIds"] = [source["id"]]
        for number in (0, 13):
            broken = deepcopy(wire)
            broken[semantic.SENTENCE_EXTENSION]["content"][0]["sourceSentenceIds"] = [
                row["id"] for row in sources[:number]]
            with self.subTest(number=number), self.assertRaisesRegex(semantic.SemanticReviewError, "1至12"):
                adapter.decode(broken)
        wire[semantic.SENTENCE_EXTENSION]["content"][0]["sourceSentenceIds"] = [row["id"] for row in sources[:12]]
        self.assertTrue(adapter.decode(wire)["passed"])


if __name__ == "__main__":
    unittest.main()
