"""Regressions for the real replacement run's revision 17–19 citation shapes.

Business text is synthetic; episode/field/rule-cell structure reproduces the
observed failures without preserving user workbook content in the tests.
"""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import validation as v


class ReplacementReviewContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source = self.document("source", "source.json", {"episodes": [
            {"episode": episode, "summary": f"第{episode}集摘要", "synopsis": f"第{episode}集梗概",
             "content": f"第{episode}集原文内容"} for episode in range(1, 13)]})
        self.rules = self.document("rule", "replacement-rows.json", [
            {"sheetName": "Sheet1", "rowNumber": row, "cells": [f"规则{row}", f"原文{row}", f"替换{row}"]}
            for row in range(1, 15)])
        self.required = [{"sheetName": "Sheet1", "rowNumber": row} for row in [*range(2, 11), 12]]
        self.book = v.EvidenceBook([self.source, self.rules], [])
        self.draft = {"episode": 10, "summary": "甲" * 50, "synopsis": "乙" * 200, "content": "丙" * 500}
        self.rule_ref = self.reference(self.rules, "/11/cells/2")
        # Revision 18: three body checks cite source; mapping cites the exact
        # applicable rule cell. The former validator rejected only mapping.
        self.value = {"kind": "body_review", "passed": True, "issues": [], "checks": [
            {"field": field, "status": "supported", "detail": "已核对原文", "references": [
                self.reference(self.source, f"/episodes/9/{field}")]} for field in v.TARGETS],
            "ruleChecks": [{**rule, "status": "supported", "detail": "适用规则已核对", "references": [
                self.reference(self.rules, f"/{rule['rowNumber'] - 1}/cells/2")]} for rule in self.required]}
        self.value["checks"].append({"field": "mapping", "status": "supported", "detail": "范围已核对",
                                     "references": [copy.deepcopy(self.rule_ref)]})

    def tearDown(self):
        self.temp.cleanup()

    def document(self, kind, filename, data):
        file = self.root / filename
        file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return {"kind": kind, "file": str(file), "sha256": v.sha256(file), "data": data}

    def reference(self, document, pointer):
        return {"kind": document["kind"], "file": document["file"], "sha256": document["sha256"],
                "episode": 10, "timeSeconds": 0, "pointer": pointer, "quote": v.pointer(document["data"], pointer)}

    def review(self, value=None):
        return v.review(value if value is not None else self.value, self.draft, self.book,
                        episode=10, kind="body_review", original=False, required_rules=self.required)

    def test_revision_18_rule_only_mapping_check_is_valid_without_fabricated_source_reference(self):
        self.assertEqual([], self.review())
        self.assertEqual(["rule"], [ref["kind"] for ref in self.value["checks"][-1]["references"]])

    def test_every_body_field_still_needs_actual_source_evidence(self):
        for field in v.TARGETS:
            value = copy.deepcopy(self.value)
            next(check for check in value["checks"] if check["field"] == field)["references"] = [self.rule_ref]
            with self.subTest(field=field), self.assertRaisesRegex(v.InvalidOutput, "缺少原视频/原文依据"):
                self.review(value)

    def test_mapping_check_only_accepts_applicable_rule_cells(self):
        source_ref = self.reference(self.source, "/episodes/9/content")
        for references in ([source_ref], [self.rule_ref, source_ref],
                           [self.reference(self.rules, "/10/cells/2")],
                           [self.rule_ref, self.reference(self.rules, "/10/cells/2")],
                           [self.reference(self.rules, "/11/sheetName")]):
            value = copy.deepcopy(self.value)
            value["checks"][-1]["references"] = copy.deepcopy(references)
            with self.subTest(references=references), self.assertRaises(v.InvalidOutput):
                self.review(value)

    def test_revision_17_copied_sha_error_and_foreign_paths_remain_strict_failures(self):
        for target in (0, -1):
            for field in ("sha256", "file"):
                value = copy.deepcopy(self.value)
                reference = value["checks"][target]["references"][0]
                reference[field] = reference[field][2:] if field == "sha256" else "/other-task/" + Path(reference[field]).name
                with self.subTest(target=target, field=field), self.assertRaisesRegex(v.InvalidOutput, "不属于本任务"):
                    self.review(value)

    def test_revision_19_mapping_issue_cannot_borrow_rule_reference_from_rule_checks_or_detail(self):
        self.value["passed"] = False
        checked = next(row for row in self.value["checks"] if row["field"] == "synopsis")
        checked["status"] = "needs_revision"
        self.value["issues"] = [{"field": "synopsis", "code": "mapping", "quote": "乙",
                                  "detail": "Sheet1第12行C12要求不同动作，见对应ruleChecks",
                                  "references": [self.reference(self.source, "/episodes/9/synopsis")]}]
        with self.assertRaisesRegex(v.InvalidOutput, "mapping问题必须引用当前替换规则单元格"):
            self.review()
        self.value["issues"][0]["references"].append(copy.deepcopy(self.rule_ref))
        self.assertEqual(self.value["issues"], self.review())
        self.assertFalse(self.value["passed"])

    def test_rule_check_row_coverage_and_factual_failures_still_block_approval(self):
        value = copy.deepcopy(self.value)
        value["ruleChecks"].pop()
        with self.assertRaisesRegex(v.InvalidOutput, "遗漏本集适用规则"):
            self.review(value)
        value = copy.deepcopy(self.value)
        value["ruleChecks"][-1]["references"] = [self.reference(self.rules, "/10/cells/2")]
        with self.assertRaisesRegex(v.InvalidOutput, "其他表格行"):
            self.review(value)


if __name__ == "__main__":
    unittest.main()
