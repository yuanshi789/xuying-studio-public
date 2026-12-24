"""Short workbook citations preserve actual source/rule bindings and semantic review gates."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import validation as v
import workbook_evidence as workbook


class WorkbookEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        # Same 78-episode / 63-row shape as the observed replacement run;
        # deliberately noncontiguous workbook row numbers and two sheets.
        self.source = self.document("source", "source.json", {"kind": "original", "title": "测试剧", "episodes": [
            {"episode": number, "summary": f"第{number}集原文摘要", "synopsis": f"第{number}集原文梗概",
             "content": f"第{number}集原文内容保留主客体与时间。\n不得漏字。"} for number in range(1, 79)],
            "events": [], "characters": [], "notes": ["不能充当本集正文证据"]})
        rows = [{"sheetName": "Sheet1", "rowNumber": index + 1,
                 "cells": ["", f"原设定{index+1}", f"  新设定{index+1}\n第二句  ", ""]} for index in range(62)]
        rows[0]["cells"] = ["分类", "原剧", "替换", "填写说明"]
        rows.append({"sheetName": "姓名/规则~附页", "rowNumber": 300,
                     "cells": ["操作备注不能入正文", "=不是可执行公式", "新别称保持原字", ""]})
        self.rules = self.document("rule", "replacement-rows.json", rows)
        self.required = [{"sheetName": "Sheet1", "rowNumber": number, "type": "rule", "confidence": "clear",
                          "episodes": list(range(9, 46)), "reason": "B列原设定，C列替换，D列无值"} for number in range(2, 11)]
        self.required += [{"sheetName": "Sheet1", "rowNumber": 11, "type": "rule", "confidence": "clear",
                           "episodes": [9], "reason": "仅对应原第9集"},
                          {"sheetName": "姓名/规则~附页", "rowNumber": 300, "type": "rule", "confidence": "clear",
                           "episodes": [9], "reason": "跨页别称约束"}]
        self.book = v.EvidenceBook([self.source, self.rules], [])
        self.registry = self.make_registry()
        self.draft = {"episode": 9, "summary": "甲" * 50, "synopsis": "乙" * 200, "content": "丙" * 500}

    def tearDown(self):
        self.temp.cleanup()

    def document(self, kind, name, data):
        file = self.root / name
        file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"kind": kind, "file": str(file), "sha256": v.sha256(file), "data": data}

    def make_registry(self, book=None, episode=9, required=None, source_file=None, rule_file=None):
        return workbook.WorkbookEvidence(book or self.book, episode=episode,
                                         source_file=source_file or self.source["file"],
                                         rule_file=rule_file or self.rules["file"],
                                         required_rules=self.required if required is None else required)

    def row(self, *, field=None, sheet="Sheet1", number=11, cell=2, registry=None):
        rows = (registry or self.registry).index()
        if field:
            return next(row for row in rows if row.get("field") == field)
        return next(row for row in rows if (row.get("sheetName"), row.get("rowNumber"), row.get("cellIndex")) == (sheet, number, cell))

    @staticmethod
    def short(row):
        return {"id": row["id"]}

    def wire(self):
        value = {"kind": "body_review", "passed": True, "issues": [], "checks": [
            {"field": field, "status": "supported", "detail": "按对应原文事实核对", "references": [self.short(self.row(field=field))]}
            for field in v.TARGETS], "ruleChecks": []}
        value["checks"].append({"field": "mapping", "status": "supported", "detail": "对应规则适用范围一致",
                                 "references": [self.short(self.row())]})
        for rule in self.required:
            row = self.row(sheet=rule["sheetName"], number=rule["rowNumber"])
            value["ruleChecks"].append({"sheetName": rule["sheetName"], "rowNumber": rule["rowNumber"],
                                         "status": "supported", "detail": "已核实对应单元格", "references": [self.short(row)]})
        return value

    def validate(self, value):
        return v.review(value, self.draft, self.book, episode=9, kind="body_review", required_rules=self.required, original=False)

    def test_roundtrip_preserves_exact_binding_and_still_passes_full_semantic_contract(self):
        wire = self.wire(); before = copy.deepcopy(wire)
        decoded = self.registry.decode_review(wire)
        ref = decoded["checks"][0]["references"][0]
        self.assertEqual({"kind": "source", "file": self.source["file"], "sha256": self.source["sha256"],
                          "episode": 9, "timeSeconds": 0, "pointer": "/episodes/8/summary", "quote": "第9集原文摘要"}, ref)
        rule_ref = decoded["checks"][-1]["references"][0]
        self.assertEqual("/10/cells/2", rule_ref["pointer"])
        self.assertEqual("  新设定11\n第二句  ", rule_ref["quote"])
        self.assertEqual([], self.validate(decoded))
        self.assertEqual(before, wire)

    def test_index_has_complete_selected_text_but_no_other_episode_or_inapplicable_rule(self):
        rows = self.registry.index()
        self.assertEqual(3, sum(row["kind"] == "source" for row in rows))
        self.assertEqual({9}, {row["episode"] for row in rows})
        required = {(row["sheetName"], row["rowNumber"]) for row in self.required}
        self.assertEqual(required, {(row["sheetName"], row["rowNumber"]) for row in rows if row["kind"] == "rule"})
        for row in rows:
            self.assertNotIn("file", row); self.assertNotIn("sha256", row)
        self.assertNotIn("第8集原文", json.dumps(rows, ensure_ascii=False))
        self.assertEqual("=不是可执行公式", self.row(sheet="姓名/规则~附页", number=300, cell=1)["text"])
        rows[0]["text"] = "调用者篡改"
        self.assertNotEqual(rows, self.registry.index())

    def test_schema_only_changes_citation_wire_format_and_keeps_full_reference_capacity(self):
        original = v.schema("body_review"); wire = workbook.body_review_schema()
        for section in ("checks", "issues", "ruleChecks"):
            pointer = wire["properties"][section]["items"]["properties"]
            refs = pointer["references"]
            self.assertEqual((1, 12), (refs["minItems"], refs["maxItems"]))
            self.assertEqual({"id"}, set(refs["items"]["properties"]))
            self.assertFalse(refs["items"]["additionalProperties"])
            pointer["references"] = original["properties"][section]["items"]["properties"]["references"]
        self.assertEqual(original, wire)

    def test_indices_are_original_arrays_not_episode_number_or_excel_row_minus_one(self):
        source = copy.deepcopy(self.source["data"])
        source["episodes"] = [source["episodes"][8], source["episodes"][0]]
        file = self.document("source", "reordered-source.json", source)
        registry = self.make_registry(v.EvidenceBook([file, self.rules], []), source_file=file["file"])
        wire = self.wire()
        for check in wire["checks"][:-1]:
            check["references"] = [self.short(self.row(field=check["field"], registry=registry))]
        for item in wire["checks"][-1:] + wire["ruleChecks"]:
            old = item["references"][0]["id"]
            metadata = next(row for row in self.registry.index() if row["id"] == old)
            item["references"] = [self.short(self.row(sheet=metadata["sheetName"], number=metadata["rowNumber"], cell=metadata["cellIndex"], registry=registry))]
        value = registry.decode_review(wire)
        self.assertEqual("/episodes/0/summary", value["checks"][0]["references"][0]["pointer"])
        self.assertEqual("/62/cells/2", value["ruleChecks"][-1]["references"][0]["pointer"])

    def test_wrong_id_foreign_episode_and_nonapplicable_rule_are_rejected(self):
        other_rules = [row for row in self.required if 10 in row["episodes"]]
        other = self.make_registry(episode=10, required=other_rules)
        extended = copy.deepcopy(self.required) + [{"sheetName": "Sheet1", "rowNumber": 12, "type": "rule",
                                                   "confidence": "clear", "episodes": [9], "reason": "其他轮新增"}]
        foreign = self.make_registry(required=extended)
        invalid = ["unknown", self.row(field="summary")["id"] + "x", self.row(field="summary", registry=other)["id"],
                   self.row(number=12, registry=foreign)["id"]]
        for identifier in invalid:
            wire = self.wire(); wire["checks"][0]["references"] = [{"id": identifier}]
            with self.subTest(identifier=identifier), self.assertRaises(workbook.WorkbookEvidenceError):
                self.registry.decode_review(wire)

    def test_model_written_quote_is_rejected_even_when_exact(self):
        for quote in ("", " ", "原文摘要改写", self.row(field="summary")["text"], self.row(field="content")["text"], "新设定12"):
            wire = self.wire(); wire["checks"][0]["references"][0]["quote"] = quote
            before = copy.deepcopy(wire)
            with self.subTest(quote=quote), self.assertRaises(v.InvalidOutput):
                self.registry.decode_review(wire)
            self.assertEqual(before, wire)

    def test_full_references_or_extra_metadata_cannot_bypass_short_registry(self):
        for addition in ({"file": self.source["file"]}, {"sha256": "bad"}, {"episode": 10}, {"pointer": "/episodes/0/content"}):
            wire = self.wire(); wire["checks"][0]["references"][0].update(addition)
            with self.subTest(addition=addition), self.assertRaises(v.InvalidOutput):
                self.registry.decode_review(wire)

    def test_reference_count_bounds_are_enforced_without_changing_existing_capacity(self):
        for count in (0, 13):
            wire = self.wire(); wire["checks"][0]["references"] *= count
            with self.subTest(count=count), self.assertRaises(workbook.WorkbookEvidenceError):
                self.registry.decode_review(wire)
        wire = self.wire(); wire["checks"][0]["references"] *= 12
        self.assertEqual([], self.validate(self.registry.decode_review(wire)))

    def test_factual_issue_roundtrip_does_not_change_verdict_or_hide_mapping_rule_requirement(self):
        wire = self.wire(); wire["passed"] = False; wire["checks"][2]["status"] = "needs_revision"
        wire["issues"] = [{"field": "content", "code": "mapping", "quote": "丙", "detail": "本集动作不符合对应替换约束",
                             "references": [self.short(self.row())]}]
        decoded = self.registry.decode_review(wire)
        self.assertEqual("丙", decoded["issues"][0]["quote"])
        self.assertEqual(decoded["issues"], self.validate(decoded))
        self.assertFalse(decoded["passed"])
        wire["issues"][0]["references"] = [self.short(self.row(field="content"))]
        with self.assertRaisesRegex(v.InvalidOutput, "mapping问题必须引用"):
            self.validate(self.registry.decode_review(wire))

    def test_decoding_does_not_bypass_missing_source_wrong_rule_row_or_missing_check(self):
        wrong_source = self.wire(); wrong_source["checks"][0]["references"] = [self.short(self.row())]
        wrong_rule = self.wire(); wrong_rule["ruleChecks"][0]["references"] = [self.short(self.row(number=3))]
        missing_check = self.wire(); missing_check["checks"].pop(0)
        wrong_pass = self.wire(); wrong_pass["passed"] = False
        for wire in (wrong_source, wrong_rule, missing_check, wrong_pass):
            with self.subTest(wire=wire), self.assertRaises(v.InvalidOutput):
                self.validate(self.registry.decode_review(wire))

    def test_file_change_is_rejected_even_without_refresh(self):
        for doc in (self.source, self.rules):
            file = Path(doc["file"]); old = file.read_bytes(); file.write_bytes(old + b" ")
            with self.subTest(kind=doc["kind"]), self.assertRaises(workbook.WorkbookEvidenceError):
                self.registry.decode_review(self.wire())
            file.write_bytes(old)
        self.assertEqual([], self.validate(self.registry.decode_review(self.wire())))

    def test_post_decode_tampering_still_fails_final_reference_validation(self):
        decoded = self.registry.decode_review(self.wire())
        Path(self.source["file"]).write_text("{}")
        with self.assertRaises(v.InvalidOutput):
            self.validate(decoded)

    def test_registry_cannot_rebind_changed_file_path_sha_or_data(self):
        source_copy = self.document("source", "another-task-source.json", self.source["data"])
        changed_book = v.EvidenceBook([source_copy, self.rules], [])
        with self.assertRaises(workbook.WorkbookEvidenceError): self.registry.refresh(changed_book)
        changed_doc = copy.deepcopy(self.source); changed_doc["data"]["episodes"][8]["content"] = "索引假原文"
        with self.assertRaises(workbook.WorkbookEvidenceError): self.registry.refresh(v.EvidenceBook([changed_doc, self.rules], []))
        old = Path(self.source["file"]).read_bytes()
        changed_data = copy.deepcopy(self.source["data"]); changed_data["title"] = "同路径换文件"
        changed_doc = self.document("source", "source.json", changed_data)
        with self.assertRaises(workbook.WorkbookEvidenceError): self.registry.refresh(v.EvidenceBook([changed_doc, self.rules], []))
        Path(self.source["file"]).write_bytes(old)
        self.assertEqual([], self.validate(self.registry.decode_review(self.wire())))

    def test_scope_changes_invalidate_ids_without_changing_file_contents(self):
        changed = copy.deepcopy(self.required); changed[0]["reason"] = "更新后的合法对应说明"
        registry = self.make_registry(required=changed)
        self.assertNotEqual(self.registry.index()[0]["id"], registry.index()[0]["id"])
        with self.assertRaises(workbook.WorkbookEvidenceError): registry.decode_review(self.wire())
        reordered = self.make_registry(required=list(reversed(self.required)))
        self.assertEqual(self.registry.index(), reordered.index())

    def test_ambiguous_foreign_duplicate_or_missing_rule_cannot_be_registered(self):
        for updates in ({"episodes": [10]}, {"confidence": "ambiguous"}, {"type": "note"}, {"episodes": []}, {"episodes": [True, 9]}, {"rowNumber": 999}):
            rules = copy.deepcopy(self.required); rules[0].update(updates)
            with self.subTest(updates=updates), self.assertRaises(workbook.WorkbookEvidenceError): self.make_registry(required=rules)
        with self.assertRaises(workbook.WorkbookEvidenceError): self.make_registry(required=self.required + [self.required[0]])
        self.required[0]["reason"] = "调用者后改不会影响已注册数据"
        self.assertEqual([], self.validate(self.registry.decode_review(self.wire())))

    def test_original_episode_and_document_identity_are_required(self):
        for mutate in (lambda d: d.update(kind="replacement"), lambda d: d["episodes"].append(d["episodes"][8]),
                       lambda d: d["episodes"][8].update(summary=" ", synopsis="", content=" "),
                       lambda d: d["episodes"][8].update(episode=True)):
            data = copy.deepcopy(self.source["data"]); mutate(data)
            doc = self.document("source", "invalid-source.json", data)
            with self.subTest(data=data), self.assertRaises(workbook.WorkbookEvidenceError):
                self.make_registry(v.EvidenceBook([doc, self.rules], []), source_file=doc["file"])
        with self.assertRaises(workbook.WorkbookEvidenceError): self.make_registry(episode=True)
        with self.assertRaises(workbook.WorkbookEvidenceError): self.make_registry(source_file="source.json")

    def test_partial_original_registers_every_existing_nonempty_text_field(self):
        data = copy.deepcopy(self.source["data"])
        data["episodes"][8] = {"episode": 9, "content": "只有已存在的原文正文。\n保持完整。", "summary": " ",
                               "补充/人名~称呼": "原文自带的补充信息", "notText": ["不是文字叶子"]}
        doc = self.document("source", "partial-source.json", data)
        registry = self.make_registry(v.EvidenceBook([doc, self.rules], []), source_file=doc["file"])
        rows = [row for row in registry.index() if row["kind"] == "source"]
        self.assertEqual({"content", "补充/人名~称呼"}, {row["field"] for row in rows})
        wire = self.wire()
        for check in wire["checks"][:-1]:
            check["references"] = [self.short(self.row(field="content", registry=registry))]
        for item in wire["checks"][-1:] + wire["ruleChecks"]:
            old = item["references"][0]["id"]
            metadata = next(row for row in self.registry.index() if row["id"] == old)
            item["references"] = [self.short(self.row(sheet=metadata["sheetName"], number=metadata["rowNumber"], cell=metadata["cellIndex"], registry=registry))]
        decoded = registry.decode_review(wire)
        self.assertEqual("只有已存在的原文正文。\n保持完整。", decoded["checks"][0]["references"][0]["quote"])
        extra = self.row(field="补充/人名~称呼", registry=registry)
        wire["checks"][0]["references"] = [self.short(extra)]
        self.assertEqual("/episodes/8/补充~1人名~0称呼", registry.decode_review(wire)["checks"][0]["references"][0]["pointer"])

    def test_empty_rule_rows_and_duplicate_actual_addresses_are_rejected(self):
        for mode in ("empty", "duplicate", "nonstr"):
            data = copy.deepcopy(self.rules["data"])
            if mode == "empty": data[10]["cells"] = ["", " "]
            elif mode == "duplicate": data.append(data[10])
            else: data[10]["cells"][1] = 42
            doc = self.document("rule", "invalid-rules.json", data)
            with self.subTest(mode=mode), self.assertRaises(workbook.WorkbookEvidenceError):
                self.make_registry(v.EvidenceBook([self.source, doc], []), rule_file=doc["file"])


if __name__ == "__main__":
    unittest.main()
