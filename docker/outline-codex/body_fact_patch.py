"""Sentence-scoped candidate repairs for uniquely located replacement issues.

This is an explicit repair strategy, not a factual validator. Only replacement
unsupported/attribution issues with one exact, single-sentence quote qualify.
Cause, mapping, identity, missing, length, ambiguous and cross-sentence issues
remain the caller's existing full-field strategy. No prose is generated here.
Every merged candidate still requires whole-body independent fact and length
review; even a replacement inside an authorized sentence can introduce errors.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import re

import validation as v


LOCAL_CODES = frozenset({"unsupported", "attribution"})
BODY_SCHEMA = v.obj({"episode": v.INTEGER, **{field: v.TEXT for field in v.TARGETS}})
# Closing quotes belong to the sentence they close. Newlines separate spans
# but remain locked, so deleting a sentence cannot collapse paragraph breaks.
SENTENCE_END = re.compile(r'''[。.!?！？]+["'”’」』）)\]】》]*|\r\n|\r|\n''')


class BodyFactPatchError(v.InvalidOutput):
    pass


@dataclass(frozen=True)
class _Target:
    field: str
    start: int
    end: int
    issue_indexes: tuple[int, ...]


def _sentence_spans(text: str) -> list[tuple[int, int]]:
    spans = []
    start = 0
    for match in SENTENCE_END.finditer(text):
        end = match.start() if match.group().startswith(("\r", "\n")) else match.end()
        while start < end and text[start].isspace():
            start += 1
        if start < end:
            spans.append((start, end))
        start = match.end()
    while start < len(text) and text[start].isspace():
        start += 1
    end = len(text)
    while start < end and text[end - 1].isspace():
        end -= 1
    if start < end:
        spans.append((start, end))
    return spans


def _locate_targets(current: dict, issues: list[dict], *, kind: str) -> list[_Target] | None:
    if kind != "replacement":
        return None
    v.conform(current, BODY_SCHEMA)
    if current["episode"] <= 0 or any(not current[field].strip() for field in v.TARGETS):
        raise BodyFactPatchError("正文局部补丁原稿集号无效或正文为空")
    if not isinstance(issues, list):
        raise BodyFactPatchError("正文局部补丁问题必须是独审问题列表")
    if not issues:
        return None
    for issue in issues:
        v.conform(issue, v.ISSUE)
    located = []
    for index, issue in enumerate(issues):
        field, quote = issue["field"], issue["quote"]
        if (field not in v.TARGETS or issue["code"] not in LOCAL_CODES
                or not quote.strip() or not issue["detail"].strip()):
            return None
        text = current[field]
        start = text.find(quote)
        # Search from start+1 to detect overlapping repeated matches as well.
        if start < 0 or text.find(quote, start + 1) >= 0:
            return None
        end = start + len(quote)
        containing = [(left, right) for left, right in _sentence_spans(text)
                      if left <= start and end <= right]
        if len(containing) != 1:
            return None
        left, right = containing[0]
        located.append(_Target(field, left, right, (index,)))
    merged = []
    for field in v.TARGETS:
        spans = sorted((target for target in located if target.field == field),
                       key=lambda target: (target.start, target.end))
        for target in spans:
            if merged and merged[-1].field == field and target.start < merged[-1].end:
                previous = merged[-1]
                merged[-1] = _Target(field, previous.start, max(previous.end, target.end),
                                    tuple(sorted(set(previous.issue_indexes + target.issue_indexes))))
            else:
                merged.append(target)
    return merged


class BodyFactPatchPlan:
    """Bind program-owned sentence offsets to one immutable full-body draft."""

    def __init__(self, current: dict, issues: list[dict], *, kind: str):
        targets = _locate_targets(current, issues, kind=kind)
        if targets is None:
            raise BodyFactPatchError("这些独审问题不适用正文局部修订策略")
        self._before = deepcopy(current)
        self._base_sha256 = v.digest(current)
        self._targets = tuple(targets)

    @property
    def base_sha256(self) -> str:
        return self._base_sha256

    def _id(self, target: _Target) -> str:
        return f"b:{self.base_sha256[:16]}:{target.field}:{target.start}:{target.end}"

    def index(self) -> list[dict]:
        return [{"id": self._id(target), "field": target.field, "start": target.start,
                 "end": target.end, "current": self._before[target.field][target.start:target.end],
                 "issueIndexes": list(target.issue_indexes)} for target in self._targets]

    def schema(self) -> dict:
        return deepcopy(v.obj({"kind": {"const": "body_fact_patch"}, "patches": {
            "type": "array", "minItems": len(self._targets), "maxItems": len(self._targets),
            "items": v.obj({"id": {**v.TEXT, "enum": [self._id(target) for target in self._targets]},
                            "value": {**v.TEXT, "description": "该授权整句的替换文本；空字符串仅表示删除该整句。不得回传完整字段或其他句子。"}})}}))

    def apply(self, patch: dict, *, current: dict) -> dict:
        """Validate all targets before atomic, offset-based candidate merging."""
        if v.digest(current) != self.base_sha256 or current != self._before:
            raise BodyFactPatchError("正文局部补丁原稿已改变，不能应用过期补丁")
        v.conform(patch, self.schema())
        submitted = [row["id"] for row in patch["patches"]]
        allowed = {self._id(target) for target in self._targets}
        if len(submitted) != len(allowed) or set(submitted) != allowed:
            raise BodyFactPatchError("正文局部补丁必须且只能覆盖全部授权位置，每项一次")
        if any(row["value"] and not row["value"].strip() for row in patch["patches"]):
            raise BodyFactPatchError("正文局部补丁不能用纯空白替换整句；删除须使用空字符串")
        replacements = {row["id"]: row["value"] for row in patch["patches"]}
        merged = deepcopy(self._before)
        # All offsets refer to the original draft. Reverse order keeps earlier
        # offsets stable even when later replacements grow or delete text.
        for target in reversed(self._targets):
            text = merged[target.field]
            merged[target.field] = text[:target.start] + replacements[self._id(target)] + text[target.end:]
        if any(not merged[field].strip() for field in v.TARGETS):
            raise BodyFactPatchError("正文局部补丁不能删除整档正文")
        if merged == self._before:
            raise BodyFactPatchError("正文局部补丁没有实质修订")
        return merged


def build_body_fact_patch_plan(current: dict, issues: list[dict], *, kind: str) -> BodyFactPatchPlan | None:
    """Select only the explicit local strategy; never guess an edit location.

    None means the issue set belongs to the existing full-field strategy.
    Invalid source/review shapes still raise instead of being reinterpreted.
    """
    if _locate_targets(current, issues, kind=kind) is None:
        return None
    return BodyFactPatchPlan(current, issues, kind=kind)
