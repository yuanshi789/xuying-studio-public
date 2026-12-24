"""Explicit, compact sentence decisions for replacement-only independent review.

This contract verifies complete model answers, immutable locations, registered
evidence and issue linkage. It does not prove factual support. In particular it
does not turn a field-level conclusion into sentence verdicts or fabricate the
old verbose semanticComparisons report. Callers must retain the raw wire and
run WorkbookEvidence.decode_review and validation.review after decode().
"""
from __future__ import annotations

from copy import deepcopy

import validation as v
from semantic_review import (
    FIELDS, EXTENSION as LEGACY_EXTENSION, SENTENCE_EXTENSION,
    ReplacementSemanticReview, SemanticReviewError, _semantic_sentence_spans,
)
from workbook_evidence import MAX_REFERENCES, body_review_schema


VERSION = "replacement-compact-semantic-review-v1"
EXTENSION = "compactSemanticComparisons"
BINDING = "semanticBinding"


class ReplacementCompactSemanticReview:
    """One explicit model decision per immutable draft sentence, without prose.

Complete field explanations remain in checks; content problems remain in
issues. A source ID refers to the complete original evidence cell, not to an
automatically selected supporting quote. Whether that cell entails a sentence
remains the independent reviewer's judgment and requires external evaluation.
"""

    def __init__(self, draft: dict, evidence_index: list[dict]):
        # Retain the existing immutable input/scope validation only. Its
        # verbose output validator is intentionally not used or fabricated.
        validated = ReplacementSemanticReview(draft, evidence_index)
        self._draft = deepcopy(draft)
        self._evidence = {row["id"]: deepcopy(row) for row in evidence_index}
        self._base_schema = body_review_schema()
        self._binding = {"version": VERSION, "bodySha256": v.digest(draft),
                         "evidenceSha256": v.digest(evidence_index)}
        self._sentences = {}
        for field in FIELDS:
            text = draft[field]
            rows = [{"id": f"d:{self._binding['bodySha256'][:16]}:{field}:{start}:{end}",
                     "start": start, "end": end, "text": text[start:end]}
                    for start, end in _semantic_sentence_spans(text)]
            net = set(validated._net_positions(text))
            covered = {position for row in rows for position in range(row["start"], row["end"])
                       if position in net}
            if not rows or covered != net:
                raise SemanticReviewError("紧凑审查须完整定位字段全部净字：" + field)
            self._sentences[field] = rows

    def _contract(self, base: dict) -> dict:
        result = deepcopy(base)
        result["properties"][BINDING] = v.obj({
            key: {"type": "string", "const": value} for key, value in self._binding.items()})
        comparisons = {}
        for field, rows in self._sentences.items():
            item = v.obj({
                "sentenceId": {**v.TEXT, "enum": [row["id"] for row in rows]},
                "verdict": {"enum": ["supported", "unsupported", "uncertain"]},
                "sourceIds": {"type": "array", "minItems": 1, "maxItems": MAX_REFERENCES,
                              "uniqueItems": True,
                              "items": {**v.TEXT, "enum": list(self._evidence)}},
                "issueIndexes": {"type": "array", "uniqueItems": True,
                                 "items": {**v.INTEGER, "minimum": 0}},
            })
            comparisons[field] = {"type": "array", "minItems": len(rows),
                                  "maxItems": len(rows), "items": item}
        result["properties"][EXTENSION] = v.obj(comparisons)
        result["required"].extend([BINDING, EXTENSION])
        return result

    def schema(self, base_wire_schema: dict) -> dict:
        forbidden = {EXTENSION, BINDING, LEGACY_EXTENSION, SENTENCE_EXTENSION}
        if (not isinstance(base_wire_schema, dict)
                or base_wire_schema.get("type") != "object"
                or base_wire_schema.get("properties", {}).get("kind", {}).get("const") != "body_review"
                or not isinstance(base_wire_schema.get("required"), list)
                or forbidden.intersection(base_wire_schema.get("properties", {}))):
            raise SemanticReviewError("紧凑审查只能显式扩展未扩展的正文独审契约")
        self._base_schema = deepcopy(base_wire_schema)
        return self._contract(base_wire_schema)

    def index(self) -> dict:
        return {**deepcopy(self._binding), "episode": self._draft["episode"],
                "sentences": deepcopy(self._sentences), "evidenceIds": list(self._evidence),
                "capability": "仅校验逐句完整作答、不可变定位、引用编号和问题联动；不证明事实正确。"}

    @staticmethod
    def instructions() -> str:
        return (
            "本轮显式使用compactSemanticComparisons。完整检查summary、synopsis、content和全部旧问题；"
            "每字段的每个句子ID恰好作答一次，相同文字不同位置也分别判断。"
            "每句只返回sentenceId、verdict、sourceIds、issueIndexes，不抄正文、原文，不逐句重复detail。"
            "完整字段核查说明仍写checks.detail，所有具体差异仅在issues详述一次；报告精简不减少核查。"
            "逐句核对全部分句的主体、发话者、受话者、被转述命题主体、动作、因果、旁白和回忆归属，"
            "并核对人数、排他性、条件、例外、否定、数量、次数、比较、程度、先后、可能与已发生、"
            "确定性、群体反应、心理动机、关系及结果。合理推测、文学衔接或另一档大纲不能充当依据。"
            "短档可省略次要细节，不能增加或收窄事实；同时检查原材料中改变主要因果的遗漏。"
            "sourceIds只选本集完整原文与适用规则索引中的1至12个直接相关原evidenceId，不猜编号；"
            "编号绑定完整原始单元格，引用存在并不证明它支持当前句。无直接依据用unsupported，"
            "原材料仍无法澄清用uncertain，不为了通过写supported。适用替换规则优先，"
            "未被规则改变的事实依原文；不能用与替换规则冲突的旧情节支持候选。"
            "unsupported或uncertain须关联issues的零起始下标；对应issue同字段，quote逐字定位本句，"
            "引用至少一个本句sourceIds，passed为false。不能用length问题代替语义问题。"
            "supported句的issueIndexes为空；不是从没有issue自动推导supported，须实际逐句判断。"
            "原文遗漏可用missing且quote为空，单独报告而非捏造缺失句ID。"
            "保留现有checks、ruleChecks、issues、净字要求和全部适用规则，checks详细说明完整核查，"
            "其状态必须与同字段issues一致；未发现范围问题时mapping不因其他字段有错而失败。"
            "semanticBinding原样返回当前version、bodySha256、evidenceSha256；不沿用旧稿或旧批准。"
            "复审仍回查当前全文及旧问题，不能只看改词或上一轮结论。"
            "程序只验证作答、定位、引用和问题联动；不替你判断真假，不自动生成或改变verdict。"
        )

    def decode(self, wire: dict) -> dict:
        """Validate compact decisions; preserve the original base response."""
        v.conform(wire, self._contract(self._base_schema))
        if wire[BINDING] != self._binding:
            raise SemanticReviewError("紧凑审查绑定不是当前正文和原始证据")
        issues = wire["issues"]
        if wire["passed"] != (not issues):
            raise SemanticReviewError("紧凑审查通过结论与问题不一致")
        problem_fields = {issue["field"] for issue in issues}
        seen = set()
        for check in wire["checks"]:
            field = check["field"]
            if field in seen or field not in {*FIELDS, "mapping"} or not check["detail"].strip():
                raise SemanticReviewError("紧凑审查字段结论重复、不完整或缺少说明")
            seen.add(field)
            if (check["status"] == "needs_revision") != (field in problem_fields):
                raise SemanticReviewError("紧凑审查字段结论与问题不一致")
        if not set(FIELDS).issubset(seen):
            raise SemanticReviewError("紧凑审查缺少完整正文字段结论")
        linked_issues = set()
        for field in FIELDS:
            registry = {row["id"]: row for row in self._sentences[field]}
            items = wire[EXTENSION][field]
            submitted = [item["sentenceId"] for item in items]
            if len(submitted) != len(registry) or set(submitted) != set(registry):
                raise SemanticReviewError("紧凑审查每句须且只能作答一次：" + field)
            for item in items:
                source_ids, linked = item["sourceIds"], item["issueIndexes"]
                if (not 1 <= len(source_ids) <= MAX_REFERENCES
                        or len(source_ids) != len(set(source_ids))
                        or not set(source_ids).issubset(self._evidence)):
                    raise SemanticReviewError("紧凑审查只能引用1至12个不同的当前原始依据编号")
                if len(linked) != len(set(linked)):
                    raise SemanticReviewError("紧凑审查不能重复关联问题")
                if item["verdict"] == "supported":
                    if linked:
                        raise SemanticReviewError("supported句不能同时关联待修订问题")
                    continue
                if not linked or wire["passed"]:
                    raise SemanticReviewError("无依据或未明确句须关联问题且不得通过")
                for index in linked:
                    if type(index) is not int or not 0 <= index < len(issues):
                        raise SemanticReviewError("紧凑审查关联了不存在的问题")
                    issue = issues[index]
                    if (issue["field"] != field or issue["code"] == "length"
                            or not issue["detail"].strip() or not issue["quote"].strip()
                            or issue["quote"] not in registry[item["sentenceId"]]["text"]):
                        raise SemanticReviewError("紧凑审查须关联同字段、同句逐字定位的内容问题")
                    if not set(source_ids).intersection(ref.get("id") for ref in issue["references"]):
                        raise SemanticReviewError("紧凑审查问题须保留本句所选原始依据编号")
                    linked_issues.add(index)
        for index, issue in enumerate(issues):
            if (issue["field"] in FIELDS and issue["quote"].strip()
                    and issue["code"] != "length" and index not in linked_issues):
                raise SemanticReviewError("正文内容问题须关联实际待修订句，不能全部标supported")
        result = deepcopy(wire)
        del result[BINDING]
        del result[EXTENSION]
        v.conform(result, self._base_schema)
        return result
