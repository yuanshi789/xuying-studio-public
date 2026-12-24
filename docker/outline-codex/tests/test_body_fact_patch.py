"""Exact sentence authorization, stale-draft binding and atomic body patches."""
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import validation as v
from body_fact_patch import BodyFactPatchError, BodyFactPatchPlan, build_body_fact_patch_plan


def draft():
    return {"episode": 10, "summary": "校友相见。众人羞辱维克多。",
            "synopsis": "约翰介绍收入。赛琳娜羡慕讨好他。维克多迟到。",
            "content": "排行榜确认结果。结果在酒会现场公布。维克多感慨神奇。\n"
                       "众人质问维克多。众人再次轮番羞辱他。"}


def issue(quote="在酒会现场公布", *, field="content", code="unsupported"):
    return {"field": field, "code": code, "quote": quote,
            "detail": "独审指出该表述未获本集证据支持。", "references": []}


def response(plan, *values):
    return {"kind": "body_fact_patch", "patches": [
        {"id": target["id"], "value": value} for target, value in zip(plan.index(), values)]}


class BodyFactPatchTests(unittest.TestCase):
    def setUp(self):
        self.current = draft()

    def plan(self, *issues):
        return BodyFactPatchPlan(self.current, list(issues or [issue()]), kind="replacement")

    def test_exact_unique_quote_expands_to_sentence_and_preserves_other_bytes(self):
        before = copy.deepcopy(self.current)
        plan = self.plan()
        answer = response(plan, "在场者得知排行榜结果。")
        original_answer = copy.deepcopy(answer)
        result = plan.apply(answer, current=self.current)
        expected = copy.deepcopy(before)
        expected["content"] = before["content"].replace("结果在酒会现场公布。", "在场者得知排行榜结果。")
        self.assertEqual(expected, result)
        self.assertEqual(before, self.current)
        self.assertEqual(original_answer, answer)
        self.assertEqual(v.digest(before), plan.base_sha256)
        target = plan.index()[0]
        self.assertEqual("结果在酒会现场公布。", target["current"])
        self.assertEqual(target["current"], before["content"][target["start"]:target["end"]])
        self.assertEqual([0], target["issueIndexes"])

    def test_strategy_excludes_nonlocal_codes_and_original_work(self):
        for code in ("identity", "cause", "missing", "length", "mapping", "rule", "note_in_content"):
            with self.subTest(code=code):
                self.assertIsNone(build_body_fact_patch_plan(self.current, [issue(code=code)], kind="replacement"))
        self.assertIsNone(build_body_fact_patch_plan(self.current, [issue()], kind="original"))
        self.assertIsNone(build_body_fact_patch_plan(self.current, [], kind="replacement"))
        self.assertIsNotNone(build_body_fact_patch_plan(self.current, [issue(code="attribution")], kind="replacement"))

    def test_one_nonlocal_issue_rejects_entire_local_plan(self):
        for other in (issue(code="cause"), issue("", code="missing"), issue(field="mapping"),
                      issue("不存在"), issue("酒会", code="length")):
            with self.subTest(issue=other):
                self.assertIsNone(build_body_fact_patch_plan(self.current, [issue(), other], kind="replacement"))

    def test_empty_ambiguous_overlapping_and_cross_sentence_quotes_are_not_guessed(self):
        self.current["content"] += "甲甲甲。"
        for quote in ("", " ", "。", "维克多", "甲甲", "神奇。\n众人", "结果。结果", "现场公布。维克多"):
            with self.subTest(quote=quote):
                self.assertIsNone(build_body_fact_patch_plan(self.current, [issue(quote)], kind="replacement"))

    def test_quote_in_other_field_does_not_make_address_ambiguous(self):
        self.current["summary"] = self.current["content"]
        plan = self.plan()
        result = plan.apply(response(plan, "排行榜结果得到确认。"), current=self.current)
        self.assertEqual(self.current["summary"], result["summary"])

    def test_overlapping_authorized_sentences_merge_issue_indexes(self):
        plan = self.plan(issue("酒会"), issue("现场公布"), issue("在酒会"))
        self.assertEqual(1, len(plan.index()))
        self.assertEqual([0, 1, 2], plan.index()[0]["issueIndexes"])

    def test_separate_sentences_and_fields_use_original_offsets_in_any_patch_order(self):
        plan = self.plan(issue("在酒会"), issue("再次轮番"), issue("羡慕讨好", field="synopsis"))
        values = {"赛琳娜羡慕讨好他。": "赛琳娜请求帮助。", "结果在酒会现场公布。": "结果确认。",
                  "众人再次轮番羞辱他。": "众人对他极尽羞辱。"}
        answer = {"kind": "body_fact_patch", "patches": [
            {"id": target["id"], "value": values[target["current"]]} for target in reversed(plan.index())]}
        result = plan.apply(answer, current=self.current)
        self.assertEqual(self.current["summary"], result["summary"])
        self.assertEqual("约翰介绍收入。赛琳娜请求帮助。维克多迟到。", result["synopsis"])
        self.assertEqual("排行榜确认结果。结果确认。维克多感慨神奇。\n众人质问维克多。众人对他极尽羞辱。", result["content"])

    def test_adjacent_authorized_sentences_remain_separate_targets(self):
        plan = self.plan(issue("在酒会"), issue("感慨神奇"))
        first, second = plan.index()
        self.assertEqual(first["end"], second["start"])
        self.assertEqual(2, len(plan.index()))

    def test_sentence_boundaries_include_closing_quotes_but_lock_newlines_and_indentation(self):
        samples = [
            ("前句。  错误！后句。", "错误", "错误！"),
            ("前句？错误？后句！", "错误", "错误？"),
            ("前句。她说：“错误！”后句。", "错误", "她说：“错误！”"),
            ("前句\r\n  错误\r\n后句", "错误", "错误"),
            ("First. Wrong! Last?", "Wrong", "Wrong!"),
            ("前句。  错误末句  ", "错误", "错误末句"),
        ]
        for text, quote, expected in samples:
            with self.subTest(text=text):
                self.current["content"] = text
                plan = self.plan(issue(quote))
                self.assertEqual(expected, plan.index()[0]["current"])
                result = plan.apply(response(plan, ""), current=self.current)
                self.assertEqual(text.replace(expected, ""), result["content"])

    def test_empty_string_deletes_whole_sentence_without_inventing_length_filler(self):
        plan = self.plan()
        result = plan.apply(response(plan, ""), current=self.current)
        self.assertEqual(self.current["content"].replace("结果在酒会现场公布。", ""), result["content"])
        # This module never approves length or facts: short candidates are
        # returned for the caller's unchanged whole-body review lifecycle.
        self.assertTrue(v.length_issues(result, 10))

    def test_deleting_all_authorized_sentences_cannot_empty_a_field(self):
        self.current["content"] = "甲错。乙错。"
        plan = self.plan(issue("甲错"), issue("乙错"))
        with self.assertRaisesRegex(BodyFactPatchError, "整档"):
            plan.apply(response(plan, "", ""), current=self.current)

    def test_missing_duplicate_extra_unknown_or_offset_patch_keys_are_rejected(self):
        plan = self.plan()
        good = response(plan, "排行榜确认结果。")
        row = good["patches"][0]
        patches = [[], [row, row], [{**row, "id": "unknown"}], [{**row, "field": "summary"}],
                   [{**row, "start": 0}], [{**row, "end": 999}], [{**row, "value": None}],
                   [{**row, "value": "  \n"}], [{"id": row["id"]}]]
        before = copy.deepcopy(self.current)
        for rows in patches:
            with self.subTest(rows=rows), self.assertRaises(v.InvalidOutput):
                plan.apply({"kind": "body_fact_patch", "patches": rows}, current=self.current)
        with self.assertRaises(v.InvalidOutput):
            plan.apply({**good, "content": "越权改写"}, current=self.current)
        self.assertEqual(before, self.current)

    def test_any_change_to_body_invalidates_plan_even_outside_authorized_field(self):
        plan = self.plan()
        for key, value in (("episode", 11), ("summary", "新摘要。"), ("synopsis", "新梗概。"),
                           ("content", self.current["content"] + "新句。")):
            stale = {**self.current, key: value}
            with self.subTest(key=key), self.assertRaisesRegex(BodyFactPatchError, "过期"):
                plan.apply(response(plan, "结果确认。"), current=stale)

    def test_target_id_from_other_body_cannot_apply_to_current_plan(self):
        plan = self.plan()
        changed = {**self.current, "summary": "不同摘要。"}
        other = BodyFactPatchPlan(changed, [issue()], kind="replacement")
        with self.assertRaises(v.InvalidOutput):
            plan.apply(response(other, "结果确认。"), current=self.current)

    def test_external_mutations_of_index_schema_and_issues_cannot_expand_authorization(self):
        issues = [issue()]
        plan = BodyFactPatchPlan(self.current, issues, kind="replacement")
        index = plan.index()
        index[0].update(start=0, end=999, current="全字段")
        index[0]["issueIndexes"].append(20)
        issues[0].update(field="summary", quote="校友")
        contract = plan.schema()
        contract["properties"]["patches"]["items"]["properties"]["id"]["enum"].append("unauthorized")
        self.assertEqual([0], plan.index()[0]["issueIndexes"])
        self.assertEqual("结果在酒会现场公布。", plan.index()[0]["current"])
        with self.assertRaises(v.InvalidOutput):
            plan.apply({"kind": "body_fact_patch", "patches": [{"id": "unauthorized", "value": "越权"}]}, current=self.current)

    def test_noop_and_malformed_source_or_issue_are_rejected(self):
        plan = self.plan()
        with self.assertRaisesRegex(BodyFactPatchError, "实质"):
            plan.apply(response(plan, plan.index()[0]["current"]), current=self.current)
        for body in ({**self.current, "episode": True}, {**self.current, "summary": " "},
                     {**self.current, "extra": "field"}):
            with self.subTest(body=body), self.assertRaises(v.InvalidOutput):
                build_body_fact_patch_plan(body, [issue()], kind="replacement")
        with self.assertRaises(v.InvalidOutput):
            build_body_fact_patch_plan(self.current, [{**issue(), "targets": []}], kind="replacement")


if __name__ == "__main__":
    unittest.main()
