"""Transport a body review and its field-scoped, unapproved repair proposal.

This module works with the production canonical, workbook or compact review
contracts. It never replaces their citation decoder or factual validator. An
accepted proposal is a new candidate, not an approval: the caller must review
its complete body again in a new model session before saving approved-body.
"""
from __future__ import annotations

from copy import deepcopy
import json
import re

import validation as v


VERSION = "body-review-patch-v1"
FIELDS = tuple(v.TARGETS)
BODY_SCHEMA = v.obj({"episode": v.INTEGER, **{field: v.TEXT for field in FIELDS}})
_REVIEW_FIELDS = tuple(v.schema("body_review")["properties"])
_EXTENSIONS = ("episode", "baseSha256", "sourceBindingSha256", "suggestedPatches")
SUGGESTION_RULES = (
    "本轮先独立核对summary、synopsis、content全部正文及全部适用规则；真实问题照常保留在issues，"
    "不能因为给出修订建议改为通过。"
    "若存在可修订的正文问题，同时用suggestedPatches给出issues.field命中字段的完整修订文字，"
    "每个命中字段恰好一次；同字段多个问题合并解决，不返回整份正文或其他字段。"
    "只能修改summary/synopsis/content，集号、非命中正文、备注、已审稿和批准状态禁止修改。"
    "修订依据仍为本集原始证据及适用规则；当前稿、问题反馈和自己的建议不是事实来源。"
    "先核对主客体、动作、条件、否定、时序和结果再修改，不能新添无依据的反应、动机或已发生结果。"
    "episode、baseSha256、sourceBindingSha256必须等于本轮程序给出的绑定，禁止借用其他集或旧稿。"
    "没有issues，或存在field=mapping的真实适用范围冲突时，suggestedPatches必须为空数组；"
    "范围冲突须保留原问题，不能用改写正文掩盖。"
    "建议只是未批准候选，合并后另开独立会话完整复审；不得在本轮自行核销原问题、删问题或修改passed。"
)


class BodyReviewPatchError(v.InvalidOutput):
    pass


def _source_binding(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise BodyReviewPatchError("正文审修建议必须绑定有效的完整来源SHA256")
    return value


def _body(value):
    v.conform(value, BODY_SCHEMA)
    if value["episode"] <= 0 or any(not value[field].strip() for field in FIELDS):
        raise BodyReviewPatchError("正文审修建议必须绑定本集完整三档正文")


def _judgments(review):
    """Citation expansion may change references, never review findings."""
    result = {key: deepcopy(review[key]) for key in ("kind", "passed")}
    for section in ("checks", "ruleChecks", "issues"):
        result[section] = [{key: deepcopy(value) for key, value in row.items()
                            if key != "references"} for row in review[section]]
    return result


def _expected_findings(wire, current):
    # The production normalizer may broaden an inexact draft locator to that
    # same field. Reproduce only that existing, deterministic transformation;
    # do not authorize a callback to rewrite findings or source quotations.
    canonical_shape = {key: deepcopy(wire[key]) for key in _REVIEW_FIELDS}
    for section in ("checks", "ruleChecks", "issues"):
        for row in canonical_shape[section]:
            row["references"] = []
    return _judgments(v.normalize_body_issue_locations(canonical_shape, current))


class BodyReviewPatch:
    """Bind one full review and optional repairs to a body and source scope.

    ``source_binding`` is the program's content/input/mapping binding SHA, not
    a model-generated digest. ``contract`` is the exact existing wire contract;
    it may include extra review gates decoded by the caller's original decoder.
    No dependency on an unpublished semantic or core-review module is needed.
    """

    def __init__(self, current: dict, *, source_binding: str, contract: dict | None = None,
                 tolerance: int = 10):
        _body(current)
        if type(tolerance) is not int or not 0 <= tolerance <= 99:
            raise BodyReviewPatchError("正文审修建议的字数浮动比例必须为0至99的整数")
        contract = v.schema("body_review") if contract is None else contract
        if (not isinstance(contract, dict) or contract.get("type") != "object"
                or contract.get("properties", {}).get("kind", {}).get("const") != "body_review"
                or not set(_REVIEW_FIELDS).issubset(contract.get("properties", {}))
                or not isinstance(contract.get("required"), list)
                or not set(_REVIEW_FIELDS).issubset(contract["required"])
                or any(field in contract["properties"] for field in _EXTENSIONS)
                or contract.get("additionalProperties") is not False):
            raise BodyReviewPatchError("正文审修建议只能扩展原有完整正文审查契约")
        self._current = deepcopy(current)
        self._contract = deepcopy(contract)
        self._tolerance = tolerance
        self.source_binding = _source_binding(source_binding)
        self.base_sha256 = v.digest(current)
        self.episode = current["episode"]

    def index(self):
        return {"version": VERSION, "episode": self.episode,
                "bodySha256": self.base_sha256, "sourceBindingSha256": self.source_binding}

    def schema(self):
        result = deepcopy(self._contract)
        result["properties"].update({
            "episode": {"type": "integer", "const": self.episode},
            "baseSha256": {"type": "string", "const": self.base_sha256},
            "sourceBindingSha256": {"type": "string", "const": self.source_binding},
            "suggestedPatches": {"type": "array", "items": v.obj({
                "field": {"enum": list(FIELDS)},
                "value": {**v.TEXT, "description": "仅issues.field授权的该整格修订正文；字数按本轮三档允许区间。"}})},
        })
        result["required"] += list(_EXTENSIONS)
        return result

    def instructions(self):
        binding = {"episode": self.episode, "baseSha256": self.base_sha256,
                   "sourceBindingSha256": self.source_binding}
        return (SUGGESTION_RULES + v.body_contract(self._tolerance)
                + "\n本轮正文审修建议绑定：" + json.dumps(binding, ensure_ascii=False))

    def _unchanged(self, current, source_binding):
        _body(current)
        if current != self._current or v.digest(current) != self.base_sha256:
            raise BodyReviewPatchError("正文原稿已改变，不能应用其他集或过期审修建议")
        if _source_binding(source_binding) != self.source_binding:
            raise BodyReviewPatchError("正文来源或适用范围已改变，不能应用过期审修建议")

    def decode(self, wire: dict, *, current: dict, source_binding: str,
               decode_review, validate_review):
        """Validate findings and atomically return a locked, unapproved body.

        The original decoder must recheck its evidence/file bindings. The
        validator must run the unchanged ``validation.review`` with the old
        body and actual evidence/scope; neither sees a proposal as evidence.
        Candidate length/structure checks here do not establish factual truth.
        The caller must retain the failed review and run a new full independent
        review of a successful candidate, rather than reusing this verdict.
        """
        if not callable(decode_review) or not callable(validate_review):
            raise BodyReviewPatchError("正文审修建议必须先执行原引用解码和完整事实校验")
        self._unchanged(current, source_binding)
        v.conform(wire, self.schema())
        review_wire = {key: deepcopy(value) for key, value in wire.items() if key not in _EXTENSIONS}
        expected = _expected_findings(review_wire, self._current)
        canonical = decode_review(review_wire)
        v.conform(canonical, v.schema("body_review"))
        canonical = v.normalize_body_issue_locations(canonical, self._current)
        if _judgments(canonical) != expected:
            raise BodyReviewPatchError("正文审修建议不能改变passed、问题、检查结论或问题顺序")
        validate_review(canonical)
        if _judgments(canonical) != expected:
            raise BodyReviewPatchError("正文事实校验改变了原审查问题或结论")
        self._unchanged(current, source_binding)
        suggestions = deepcopy(wire["suggestedPatches"])
        result = {"review": canonical, "candidate": None, "patch": None, "targets": []}
        issues = canonical["issues"]
        if not issues or any(issue["field"] == "mapping" for issue in issues):
            if suggestions:
                raise BodyReviewPatchError("无正文问题或存在适用范围冲突时禁止应用正文修订建议")
            return result
        targets = [field for field in FIELDS if any(issue["field"] == field for issue in issues)]
        submitted = [row["field"] for row in suggestions]
        if (not targets or len(submitted) != len(targets) or set(submitted) != set(targets)
                or any(not row["value"].strip() for row in suggestions)):
            raise BodyReviewPatchError("正文修订建议必须且只能完整覆盖issues授权字段，每格一次且不能为空")
        candidate = deepcopy(self._current)
        for row in suggestions:
            value = row["value"].strip()
            if value == self._current[row["field"]]:
                raise BodyReviewPatchError("正文修订建议的每个授权字段都须有实质修订")
            candidate[row["field"]] = value
        _body(candidate)
        v.body({"kind": "episode_body", **candidate, "notes": []}, self.episode)
        length_errors = v.length_issues(candidate, self._tolerance)
        if length_errors:
            raise BodyReviewPatchError("正文修订建议合并后净字数不合格："
                                       + json.dumps(length_errors, ensure_ascii=False))
        patch = {"kind": "body_patch", "episode": self.episode, "baseSha256": self.base_sha256,
                 "sourceBindingSha256": self.source_binding, "patches": suggestions}
        result.update(candidate=candidate, patch=patch, targets=targets)
        return result
