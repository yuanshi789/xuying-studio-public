"""Transport a failed core review and its unapproved, cell-scoped suggestion.

This extension removes a separate author round, never the next independent
review. The caller supplies the existing citation decoder and factual validator;
both must succeed before a suggestion can be applied. A returned candidate is
not approved and must receive a complete review in a different model session.
"""
from __future__ import annotations

from copy import deepcopy

import validation as v
from core_evidence import CORE_CHECK_FIELDS, core_review_schema
from core_patch import CorePatchError, CorePatchPlan, review_target_schema


VERSION = "core-review-patch-v1"
SUGGESTION_RULES = (
    "本轮先独立核对完整核心表，真实问题照常保留在issues，不能因给出修订建议改为通过。"
    "若只有核心内容问题，使用suggestedPatches同时给出issues.targets授权位置的修订值，"
    "每个授权位置恰好一次，其他单元格和已审正文禁止修改。"
    "baseSha256必须等于本轮当前完整核心稿SHA。修改只是未审候选，程序合并后交另一独立会话完整复审。"
    "没有issues，或存在bodyIssues、mapping范围冲突时，suggestedPatches必须为空数组；"
    "不能借核心补丁掩盖正文或范围问题。发现正文同源错误仍必须报告bodyIssues。"
    "set_cell/set_note/append_note返回value文字；add_row返回对应表完整新行；"
    "delete_row/delete_note不返回value。不得返回整张核心表、通过标志或额外字段。"
)


class CoreReviewPatchError(CorePatchError):
    pass


def _suggested_patch_schema():
    variants = []
    for address in review_target_schema()["anyOf"]:
        fields = deepcopy(address["properties"])
        operation = fields["op"]
        for op in operation.get("enum", [operation.get("const")]):
            item = deepcopy(fields)
            item["op"] = {"const": op}
            if op == "add_row":
                table = item["table"]["const"]
                item["value"] = deepcopy(v.schema("core")["properties"][table]["items"])
            elif op not in {"delete_row", "delete_note"}:
                item["value"] = deepcopy(v.TEXT)
            variants.append(v.obj(item))
    return {"anyOf": variants}


def _judgments(review):
    """Only registered-reference expansion may change during decoding."""
    result = {key: deepcopy(value) for key, value in review.items()
              if key not in {"checks", "issues", "ruleChecks", "bodyIssues"}}
    for section in ("checks", "issues", "ruleChecks", "bodyIssues"):
        result[section] = [{key: deepcopy(value) for key, value in row.items()
                            if key not in {"references", "targets"}}
                           for row in review[section]]
    return result


class CoreReviewPatch:
    """Bind one review and optional suggestion to an immutable whole-core SHA."""

    def __init__(self, current: dict, episodes: list[int], *, required_fields=CORE_CHECK_FIELDS):
        v.conform(current, v.schema("core"))
        if (not isinstance(episodes, list) or not episodes
                or any(type(number) is not int or number <= 0 for number in episodes)
                or len(set(episodes)) != len(episodes)):
            raise CoreReviewPatchError("核心审修建议缺少唯一有效的已审集号")
        self._current = deepcopy(current)
        self._episodes = deepcopy(episodes)
        self.base_sha256 = v.digest(current)
        self._review_schema = core_review_schema(required_fields=required_fields, repair_targets=True)
        self._required_fields = tuple(required_fields)

    def schema(self):
        result = deepcopy(self._review_schema)
        result["properties"]["baseSha256"] = {"type": "string", "const": self.base_sha256}
        result["properties"]["suggestedPatches"] = {
            "type": "array", "items": _suggested_patch_schema(),
            "description": "仅核心问题的授权位置补丁；无问题或存在正文/范围问题时必须为空。"}
        result["required"] += ["baseSha256", "suggestedPatches"]
        return result

    def instructions(self):
        return SUGGESTION_RULES + "\n本轮baseSha256：" + self.base_sha256

    def decode(self, wire: dict, *, decode_review, validate_review):
        """Validate original findings first, then return an unapproved candidate.

        ``decode_review`` must be the existing registry's decoder with
        ``repair_targets=True``. ``validate_review`` must invoke the existing
        ``validation.review`` with the original evidence, scope and bodies,
        unless ``decode_review`` already does so before returning.
        Neither callback receives the suggested edits as evidence.
        """
        if not callable(decode_review) or not callable(validate_review):
            raise CoreReviewPatchError("核心审修建议必须先执行原引用解码和完整事实校验")
        v.conform(wire, self.schema())
        review_wire = {key: deepcopy(value) for key, value in wire.items()
                       if key not in {"baseSha256", "suggestedPatches"}}
        expected = deepcopy(review_wire)
        expected["checks"] = [{"field": field, **expected["checks"][field]}
                              for field in self._required_fields]
        expected_judgments = _judgments(expected)
        canonical = decode_review(review_wire)
        v.conform(canonical, v.schema("core_review"))
        if _judgments(canonical) != expected_judgments:
            raise CoreReviewPatchError("核心审修建议不能改变passed、问题、检查结论或问题顺序")
        validate_review(canonical)
        if _judgments(canonical) != expected_judgments:
            raise CoreReviewPatchError("核心事实校验改变了原审查问题或结论")
        suggestions = deepcopy(wire["suggestedPatches"])
        blocked = bool(canonical["bodyIssues"]) or any(
            issue["field"] == "mapping" or issue["code"] == "mapping" for issue in canonical["issues"])
        result = {"review": canonical, "candidate": None, "patch": None, "targets": []}
        if not canonical["issues"] or blocked:
            if suggestions:
                raise CoreReviewPatchError("无核心问题或存在正文/范围问题时禁止应用核心修订建议")
            return result
        if not suggestions:
            raise CoreReviewPatchError("核心问题必须附全部明确授权位置的修订建议")
        addressed = [{**deepcopy(issue), "targets": deepcopy(raw["targets"])}
                     for issue, raw in zip(canonical["issues"], wire["issues"])]
        plan = CorePatchPlan(self._current, addressed, self._episodes)
        patch = {"kind": "core_patch", "baseSha256": wire["baseSha256"], "patches": suggestions}
        candidate = plan.apply(patch, current=self._current)
        result.update(candidate=candidate, patch=patch, targets=plan.index())
        return result
