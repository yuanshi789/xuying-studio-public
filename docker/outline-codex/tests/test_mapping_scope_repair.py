import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import media_tools as media
import validation as v
from workflow import Workflow, WorkflowBlocked
from test_workflow import Context


def mapped(row, kind, episodes, reason, confidence="clear"):
    return {"sheetName": "改编规则", "rowNumber": row, "type": kind, "episodes": episodes,
            "confidence": confidence, "reason": reason}


def candidate():
    return {"kind": "mapping", "notes": ["保留原集号，只处理有明确内容的集数"], "rows": [
        mapped(1, "header", [], "原文与替换列标题"),
        mapped(2, "rule", [], "全局人物改名设定"),
        mapped(3, "rule", [], "新增人物仅在相关情节出现"),
        mapped(4, "rule", [2], "替换内容明确标注第二集"),
        mapped(5, "rule", [4], "替换内容明确标注第四集"),
        mapped(6, "note", [], "只有可选字数标签，未填写实际要求")
    ]}


def scope_patch(episodes=None, confidence="clear"):
    return {"kind": "mapping_scope_patch", "patches": [
        {"sheetName": "改编规则", "rowNumber": row, "episodes": [2, 4] if episodes is None else episodes,
         "confidence": confidence, "reason": "适用于明确的改编范围；仅在本集涉及时落实"}
        for row in (2, 3)]}


class MappingScopeRepairTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.ctx = Context(Path(self.temp.name))
        self.rule_file = self.ctx.source_root / "replacement.xlsx"
        self.rule_file.write_bytes(b"test-only workbook reader fixture")
        self.source = {"episodes": [{"episode": ep, "content": f"原文第{ep}集事实"} for ep in range(1, 6)]}
        self.ctx.request["kind"] = "replacement"
        self.ctx.request["input"] = {
            "template": self.ctx.request["input"]["template"], "expectedEpisodes": list(range(1, 6)),
            "source": {"document": self.source, "documentSha256": v.digest(self.source)},
            "replacement": {"path": str(self.rule_file), "sha256": media.sha256(self.rule_file)}}
        self.rows = [
            {"sheetName": "改编规则", "rowNumber": row, "cells": cells}
            for row, cells in enumerate([
                ["原文", "替换"], ["角色甲", "角色乙"], ["新增", "商会联络人，只在第四集谈判中出现"],
                ["第二集内容", "第二集：角色乙提出合作条件"], ["第四集内容", "第四集：联络人参与谈判"],
                ["每集字数（选填）", ""]], 1)]
        workbook = patch.object(media, "workbook_rows", side_effect=lambda path: self.rows if path == self.rule_file else [
            {"sheetName": name, "rowNumber": 1, "cells": ["标题"]} for name in ("原文大纲", "核心事件", "核心人物")])
        workbook.start()
        self.addCleanup(workbook.stop)
        self.calls = []

    def client(self, *answers):
        owner = self

        class SequenceClient:
            def ask(self, prompt, images, output_schema, session, timeout_seconds):
                owner.calls.append({"session": session, "prompt": prompt, "schema": output_schema})
                index = len(owner.calls) - 1
                if index >= len(answers):
                    raise AssertionError("unexpected extra model call")
                return copy.deepcopy(answers[index])

        return SequenceClient()

    def test_clear_empty_scope_is_corrected_in_the_same_session_without_rewriting_valid_rows(self):
        original = candidate()
        workflow = Workflow(self.ctx, self.client(original, scope_patch()))

        self.assertEqual([2, 4], workflow.prepare())
        self.assertEqual(["mapping", "mapping"], [call["session"] for call in self.calls])
        self.assertEqual("mapping_scope_patch", self.calls[1]["schema"]["properties"]["kind"]["const"])
        self.assertNotIn("原文与规则文件", self.calls[1]["prompt"])
        self.assertIn("已有明确剧集规则集合：[2, 4]", self.calls[1]["prompt"])
        self.assertEqual(original["rows"][0], workflow.mapping["rows"][0])
        self.assertEqual(original["rows"][3:], workflow.mapping["rows"][3:])
        self.assertEqual(original["notes"], workflow.mapping["notes"])
        self.assertEqual([2, 4], workflow.mapping["rows"][1]["episodes"])
        self.assertEqual([2, 3, 4], [row["rowNumber"] for row in workflow.rules_for([2])])
        self.assertEqual([], workflow.rules_for([1, 3, 5]))
        self.assertEqual([], original["rows"][1]["episodes"])
        self.assertFalse(any(key.startswith("approved-body-") for key in self.ctx.checkpoints))

    def test_repair_cannot_turn_a_rule_into_a_note_or_change_its_address(self):
        for operation in ("note", "other-row", "omitted-row", "duplicate-row"):
            with self.subTest(operation=operation):
                self.calls.clear()
                repaired = scope_patch()
                if operation == "note":
                    repaired["patches"][0]["type"] = "note"
                elif operation == "other-row":
                    repaired["patches"][0]["rowNumber"] = 6
                elif operation == "omitted-row":
                    repaired["patches"].pop()
                else:
                    repaired["patches"][1] = copy.deepcopy(repaired["patches"][0])
                workflow = Workflow(self.ctx, self.client(candidate(), repaired))
                with self.assertRaisesRegex(WorkflowBlocked, "字段/证据检查"):
                    workflow.prepare()
                self.assertEqual(2, len(self.calls))
                self.assertFalse(any(key.startswith("mapping-review-") for key in self.ctx.checkpoints))

    def test_true_ambiguity_is_preserved_without_even_a_format_retry(self):
        proposed = candidate()
        proposed["rows"][1].update(confidence="ambiguous", reason="有拆分要求但未给原集与新集对应")
        workflow = Workflow(self.ctx, self.client(proposed))
        with self.assertRaisesRegex(WorkflowBlocked, "拆分要求"):
            workflow.prepare()
        self.assertEqual(1, len(self.calls))
        self.assertEqual(proposed, workflow.mapping)

    def test_missing_scope_may_remain_ambiguous_without_inventing_all_original_episodes(self):
        proposed = candidate()
        proposed["rows"] = proposed["rows"][:3]
        self.rows = self.rows[:3]
        repaired = scope_patch([], "ambiguous")
        for row in repaired["patches"]:
            row["reason"] = "仅提供人物设定，未提供明确的剧集内容范围"
        workflow = Workflow(self.ctx, self.client(proposed, repaired))
        with self.assertRaisesRegex(WorkflowBlocked, "未提供明确"):
            workflow.prepare()
        self.assertEqual(2, len(self.calls))
        self.assertEqual("ambiguous", workflow.mapping["rows"][1]["confidence"])
        self.assertEqual([], workflow.mapping["rows"][1]["episodes"])
        self.assertNotEqual(list(range(1, 6)), workflow.mapping["rows"][1]["episodes"])

    def test_second_empty_or_nonexistent_scope_cannot_pass_or_create_an_approval(self):
        for episodes in ([], [6], [2, 2]):
            with self.subTest(episodes=episodes):
                self.calls.clear()
                workflow = Workflow(self.ctx, self.client(candidate(), scope_patch(episodes)))
                with self.assertRaises(WorkflowBlocked):
                    workflow.prepare()
                self.assertEqual(2, len(self.calls))
                self.assertFalse(any(key.startswith("approved-body-") for key in self.ctx.checkpoints))

    def test_scope_patch_cannot_expand_a_partial_mapping_to_all_original_episodes(self):
        original = candidate()
        workflow = Workflow(self.ctx, self.client(original, scope_patch(list(range(1, 6)))))
        with self.assertRaisesRegex(WorkflowBlocked, "不能扩大已有明确剧集集合"):
            workflow.prepare()
        self.assertEqual(2, len(self.calls))
        self.assertEqual([2], original["rows"][3]["episodes"])
        self.assertEqual([4], original["rows"][4]["episodes"])
        self.assertFalse(any(key.startswith("mapping-review-") for key in self.ctx.checkpoints))

    def test_scope_patch_cannot_add_an_available_episode_between_the_authorized_episodes(self):
        workflow = Workflow(self.ctx, self.client(candidate(), scope_patch([2, 3, 4])))
        with self.assertRaisesRegex(WorkflowBlocked, "不能扩大已有明确剧集集合"):
            workflow.prepare()
        self.assertEqual(2, len(self.calls))
        self.assertFalse(any(key.startswith("mapping-review-") for key in self.ctx.checkpoints))

    def test_no_explicit_scope_cannot_be_replaced_by_a_guessed_all_episode_patch(self):
        proposed = candidate()
        proposed["rows"] = proposed["rows"][:3]
        self.rows = self.rows[:3]
        workflow = Workflow(self.ctx, self.client(proposed, scope_patch(list(range(1, 6)))))
        with self.assertRaisesRegex(WorkflowBlocked, "不能扩大已有明确剧集集合"):
            workflow.prepare()
        self.assertEqual(2, len(self.calls))
        self.assertEqual([], proposed["rows"][1]["episodes"])
        self.assertFalse(any(key.startswith("mapping-review-") for key in self.ctx.checkpoints))

    def test_ambiguous_conflict_can_be_recorded_without_expanding_the_existing_scope(self):
        repaired = scope_patch([2, 4], "ambiguous")
        for row in repaired["patches"]:
            row["reason"] = "人物设定可能关联明确范围外情节，需要完整映射核实"
        workflow = Workflow(self.ctx, self.client(candidate(), repaired))
        with self.assertRaisesRegex(WorkflowBlocked, "需要完整映射核实"):
            workflow.prepare()
        self.assertEqual([2, 4], workflow.mapping["rows"][1]["episodes"])
        self.assertEqual([2], workflow.mapping["rows"][3]["episodes"])
        self.assertEqual([4], workflow.mapping["rows"][4]["episodes"])
        self.assertEqual(2, len(self.calls))

    def test_validator_separates_missing_scope_from_real_ambiguity(self):
        with self.assertRaises(v.InvalidMappingScope):
            v.mapping(candidate(), self.rows, list(range(1, 6)))
        proposed = candidate()
        proposed["rows"][2]["confidence"] = "ambiguous"
        with self.assertRaises(v.MappingConflict):
            v.mapping(proposed, self.rows, list(range(1, 6)))

    def valid_mapping(self):
        value = candidate()
        for row in value["rows"]:
            if row["type"] == "rule" and not row["episodes"]:
                row["episodes"] = [2, 4]
        return value

    def test_invalid_supplied_mapping_is_reparsed_immediately_without_mutating_the_input(self):
        for defect in ("ambiguous", "missing-scope", "missing-row", "nonexistent-episode"):
            with self.subTest(defect=defect):
                self.calls.clear()
                self.ctx.checkpoints.clear()
                old = self.valid_mapping()
                if defect == "ambiguous":
                    old["rows"][1].update(confidence="ambiguous", reason="旧轮未能判明范围")
                elif defect == "missing-scope":
                    old["rows"][1]["episodes"] = []
                elif defect == "missing-row":
                    old["rows"].pop()
                else:
                    old["rows"][1]["episodes"] = [99]
                self.ctx.request["input"]["mapping"] = old
                before = copy.deepcopy(self.ctx.request)
                valid = self.valid_mapping()
                workflow = Workflow(self.ctx, self.client(valid))

                self.assertEqual([2, 4], workflow.prepare())

                self.assertEqual(1, len(self.calls))
                self.assertIn("提交的旧映射未通过", self.calls[0]["prompt"])
                self.assertIn("绝非用户确认", self.calls[0]["prompt"])
                self.assertEqual(valid, workflow.mapping)
                self.assertEqual(before, self.ctx.request)

    def test_valid_supplied_mapping_is_reused_without_a_model_call(self):
        valid = self.valid_mapping()
        self.ctx.request["input"]["mapping"] = valid
        workflow = Workflow(self.ctx, self.client())

        self.assertEqual([2, 4], workflow.prepare())

        self.assertEqual([], self.calls)
        self.assertEqual(valid, workflow.mapping)

    def test_reparsing_invalid_supplied_mapping_still_preserves_a_true_conflict(self):
        old = self.valid_mapping()
        old["rows"][1].update(confidence="ambiguous", reason="旧映射未核实")
        self.ctx.request["input"]["mapping"] = old
        conflict = copy.deepcopy(old)
        conflict["rows"][1]["reason"] = "原表实际要求重新编号，未给对应关系"
        workflow = Workflow(self.ctx, self.client(conflict))

        with self.assertRaisesRegex(WorkflowBlocked, "原表实际要求重新编号"):
            workflow.prepare()

        self.assertEqual(1, len(self.calls))
        self.assertEqual(conflict, workflow.mapping)
        self.assertFalse(any(key.startswith("approved-body-") for key in self.ctx.checkpoints))

    def test_bound_pending_review_has_priority_over_an_invalid_supplied_mapping(self):
        valid = self.valid_mapping()
        self.ctx.request["input"]["mapping"] = valid
        previous = Workflow(self.ctx, self.client())
        previous.prepare()
        previous.save_mapping_review(pending=True, issues=[{"field": "mapping", "code": "mapping",
            "quote": "", "detail": "独审定位到第四集范围需复核", "references": []}])
        old = copy.deepcopy(valid)
        old["rows"][1].update(confidence="ambiguous", reason="无绑定的旧接口说明")
        self.ctx.request["input"]["mapping"] = old
        current = Workflow(self.ctx, self.client(valid))

        self.assertEqual([2, 4], current.prepare())

        self.assertEqual(1, len(self.calls))
        self.assertIn("独审定位到第四集范围需复核", self.calls[0]["prompt"])
        self.assertNotIn("无绑定的旧接口说明", self.calls[0]["prompt"])
        self.assertEqual(1, current.mapping_generation)


if __name__ == "__main__":
    unittest.main()
