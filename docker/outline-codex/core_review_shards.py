"""Explicit replacement core-review partitions; never manufacture approvals.

The plan checks transport, immutable scope and reported issue linkage. It does
not establish factual truth. A merged report must still pass CoreEvidence's
decoder and validation.review against the same complete frozen materials.
"""
from __future__ import annotations

from copy import deepcopy
import json

from core_evidence import CORE_CHECK_FIELDS, MAX_REFERENCES, core_review_schema
from core_patch import CorePatchPlan
import validation as v


VERSION = "replacement-core-review-shards-v1"
PARTS = ("events", "characters-notes")


class CoreReviewShardError(v.InvalidOutput):
    pass


class CoreReviewShardPlan:
    """Two complete-input reviewers, disjoint owned checks, preserved dissent."""

    def __init__(self, current, approved, required_rules, binding, evidence_index):
        if (not isinstance(approved, list) or not approved or any(
                not isinstance(row, dict) or type(row.get("episode")) is not int or row["episode"] <= 0
                or any(not isinstance(row.get(field), str) or not row[field].strip() for field in v.TARGETS)
                for row in approved)):
            raise CoreReviewShardError("核心分片缺少完整已审正文")
        self._approved = {row["episode"]: deepcopy(row) for row in approved}
        if len(self._approved) != len(approved):
            raise CoreReviewShardError("核心分片已审集号重复")
        v.core(current, list(self._approved))
        if not isinstance(binding, dict) or not binding or not isinstance(required_rules, list):
            raise CoreReviewShardError("核心分片缺少本轮绑定或规则范围")
        self._rules = {}
        for rule in required_rules:
            if (not isinstance(rule, dict) or not isinstance(rule.get("sheetName"), str)
                    or not rule["sheetName"].strip() or type(rule.get("rowNumber")) is not int
                    or rule["rowNumber"] <= 0 or rule.get("type") != "rule" or rule.get("confidence") != "clear"
                    or not isinstance(rule.get("episodes"), list) or not rule["episodes"]
                    or any(type(n) is not int or n <= 0 for n in rule["episodes"])
                    or len(set(rule["episodes"])) != len(rule["episodes"])
                    or not set(rule["episodes"]).intersection(self._approved)):
                raise CoreReviewShardError("核心分片规则未明确或不适用")
            address = rule["sheetName"], rule["rowNumber"]
            if address in self._rules:
                raise CoreReviewShardError("核心分片规则行重复")
            self._rules[address] = deepcopy(rule)
        self._evidence = {}
        if not isinstance(evidence_index, list) or not evidence_index:
            raise CoreReviewShardError("核心分片缺少完整证据索引")
        for row in evidence_index:
            if (not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"].strip()
                    or row["id"] in self._evidence or row.get("kind") not in {"approved", "source", "rule"}
                    or type(row.get("episode")) is not int or row["episode"] not in self._approved):
                raise CoreReviewShardError("核心分片只接受本轮替换原文、规则和已审证据")
            if row["kind"] == "rule":
                rule = self._rules.get((row.get("sheetName"), row.get("rowNumber")))
                scope = row.get("episodes")
                if (rule is None or not isinstance(scope, list) or not scope
                        or any(type(n) is not int for n in scope)
                        or len(scope) != len(set(scope))
                        or set(scope) != set(rule["episodes"]).intersection(self._approved)):
                    raise CoreReviewShardError("核心分片规则证据范围不一致")
            elif row.get("field") not in v.TARGETS:
                raise CoreReviewShardError("核心分片正文证据字段无效")
            if row["kind"] == "approved" and row.get("text") != self._approved[row["episode"]][row["field"]]:
                raise CoreReviewShardError("核心分片已审证据与冻结正文不一致")
            self._evidence[row["id"]] = deepcopy(row)
        approved_fields = [(row["episode"], row["field"]) for row in self._evidence.values() if row["kind"] == "approved"]
        if (len(approved_fields) != len(set(approved_fields))
                or set(approved_fields) != {(number, field) for number in self._approved for field in v.TARGETS}):
            raise CoreReviewShardError("核心分片已审证据字段遗漏或重复")
        self._current = deepcopy(current)
        self._fields = CORE_CHECK_FIELDS + (("mapping",) if self._rules else ())
        self._owners = {"events": ("events",) + (("mapping",) if self._rules else ()),
                        "characters-notes": ("characters", "notes")}
        self._binding = {"version": VERSION, "coreSha256": v.digest(current),
                         "bodySetSha256": v.digest(approved), "ruleScopeSha256": v.digest(required_rules),
                         "runBindingSha256": v.digest(binding), "evidenceIndexSha256": v.digest(evidence_index)}

    @property
    def binding(self):
        return deepcopy(self._binding)

    def _part(self, part):
        if part not in PARTS:
            raise CoreReviewShardError("核心审查分片未知")
        return self._owners[part]

    def schema(self, part):
        owned = self._part(part)
        base = core_review_schema(required_fields=self._fields, repair_targets=True)
        fields = deepcopy(base["properties"])
        fields["kind"] = {"const": "core_review_shard"}
        fields["part"] = {"const": part}
        fields["binding"] = v.obj({key: {"const": value} for key, value in self._binding.items()})
        checks = fields["checks"]["properties"]
        cross = v.obj({"field": {**v.TEXT, "enum": [field for field in self._fields if field not in owned]},
                       **deepcopy(checks["events"]["properties"])})
        cross["properties"]["status"] = {"const": "needs_revision"}
        fields["checks"] = v.obj({field: checks[field] for field in owned})
        fields["crossChecks"] = v.arr(cross)
        if part != "events":
            fields["ruleChecks"]["maxItems"] = 0
        # Register only actual IDs up front; canonical decoding still checks
        # complete original metadata and file hashes after the reports merge.
        def bind_ids(node):
            if isinstance(node, dict):
                if "references" in node.get("properties", {}):
                    node["properties"]["references"]["items"]["properties"]["id"]["enum"] = list(self._evidence)
                for value in node.values():
                    bind_ids(value)
            elif isinstance(node, list):
                for value in node:
                    bind_ids(value)
        bind_ids(fields)
        return v.obj(fields)

    def instructions(self, part):
        owned = self._part(part)
        return ("本轮显式使用核心独审分片，不生成或修订大纲。当前part=" + part
                + "，必须完整检查负责字段=" + json.dumps(owned, ensure_ascii=False)
                + "。全部冻结正文、核心稿、规则及证据均已提供，不裁剪材料；"
                  "逐条核对负责表的全部行和单元格，并检查与其他表、备注及正文的主体、范围、因果、时序、事实强度和当前状态一致。"
                  "events分片另须对完整核心稿逐行核对全部适用规则及mapping；characters-notes分片仍按完整规则检查人物和备注，但ruleChecks只返回空数组。"
                  "checks只返回本片负责字段，各字段存在本片issues时为needs_revision，否则实际核查后才可supported。"
                  "发现其他片字段错误同样报告issues，并在crossChecks提供该字段实际needs_revision检查与依据；没有对应问题不填crossChecks，不能代报supported。"
                  "所有核心issues保留明确targets和逐字quote；mapping冲突targets为空。缺漏用missing，不能因分工漏报。"
                  "正文自身错误通过bodyIssues报告具体episode、field及本集source或适用rule，不用approved自证；保持全部原始事实标准。"
                  "passed只在本片issues和bodyIssues均为空时为true；不沿用别片结论或旧批准。"
                  "程序合并时保留所有问题，存在分歧只会阻止批准，不替你判断真假；最终仍完整校验。"
                  "\n本轮不可变共同绑定：" + json.dumps(self._binding, ensure_ascii=False, separators=(",", ":")))

    def _refs(self, item, *, field=None, body_episode=None):
        refs = item["references"]
        if not 1 <= len(refs) <= MAX_REFERENCES:
            raise CoreReviewShardError("核心分片每项须保留1至12项依据")
        selected = []
        for ref in refs:
            row = self._evidence.get(ref["id"])
            if row is None:
                raise CoreReviewShardError("核心分片引用未知或过期编号")
            if field == "mapping" and row["kind"] != "rule":
                raise CoreReviewShardError("mapping只引用本轮适用规则")
            if body_episode is not None:
                scope = row["episodes"] if row["kind"] == "rule" else [row["episode"]]
                if row["kind"] not in {"source", "rule"} or body_episode not in scope:
                    raise CoreReviewShardError("正文问题不能以approved自证或引用其他集")
            selected.append(row)
        return selected

    def validate_shard(self, part, wire):
        owned = self._part(part)
        v.conform(wire, self.schema(part))
        if wire["binding"] != self._binding or wire["part"] != part:
            raise CoreReviewShardError("核心分片绑定或分工不一致")
        issues, body_issues = wire["issues"], wire["bodyIssues"]
        if wire["passed"] != (not issues and not body_issues):
            raise CoreReviewShardError("核心分片通过结论与问题不一致")
        problem_fields = {issue["field"] for issue in issues}
        for issue in issues:
            field = issue["field"]
            if not issue["detail"].strip():
                raise CoreReviewShardError("核心问题缺少实际说明")
            if field == "mapping" and issue["targets"]:
                raise CoreReviewShardError("mapping冲突不授权核心内容补丁")
            text = json.dumps(self._current.get(field), ensure_ascii=False)
            if (issue["quote"] and issue["quote"] not in text
                    or not issue["quote"] and issue["code"] not in {"missing", "mapping"}):
                raise CoreReviewShardError("核心问题未逐字定位当前字段")
            self._refs(issue, field=field)
        addressed = [issue for issue in issues if issue["field"] != "mapping"]
        if addressed:
            # This pass authorizes only target locations. Short references
            # were checked above and cannot be fabricated into full metadata.
            # CorePatchPlan does not inspect evidence; an ephemeral empty
            # reference list lets it validate addresses without fake citations.
            # The original references stay in both returned and merged wires;
            # canonical evidence validation remains mandatory after merging.
            locations = [{**deepcopy(issue), "references": []} for issue in addressed]
            CorePatchPlan(self._current, locations, list(self._approved))
        for field, check in wire["checks"].items():
            self._check(field, check, problem_fields)
        cross_fields = []
        for check in wire["crossChecks"]:
            field = check["field"]
            if field in owned or field in cross_fields or field not in problem_fields or check["status"] != "needs_revision":
                raise CoreReviewShardError("跨片检查必须且只能报告真实非本片问题")
            cross_fields.append(field)
            self._check(field, check, problem_fields)
        if set(cross_fields) != problem_fields.difference(owned):
            raise CoreReviewShardError("跨片问题缺少模型实际负面检查")
        rule_seen = set()
        for check in wire["ruleChecks"]:
            address = check["sheetName"], check["rowNumber"]
            refs = self._refs(check)
            if (address not in self._rules or address in rule_seen or not check["detail"].strip()
                    or not any(row["kind"] == "rule" and (row["sheetName"], row["rowNumber"]) == address for row in refs)
                    or check["status"] == "needs_revision" and not issues):
                raise CoreReviewShardError("规则检查遗漏、重复、引用错误或无对应问题")
            rule_seen.add(address)
        if rule_seen != (set(self._rules) if part == "events" else set()):
            raise CoreReviewShardError("核心分片必须按分工完整返回规则行")
        for issue in body_issues:
            episode = self._approved.get(issue["episode"])
            if (episode is None or issue["field"] not in v.TARGETS
                    or issue["code"] in {"mapping", "length"}
                    or not issue["detail"].strip()
                    or issue["quote"] and issue["quote"] not in episode[issue["field"]]
                    or not issue["quote"] and issue["code"] != "missing"):
                raise CoreReviewShardError("正文问题未绑定当前已审集号或逐字内容")
            self._refs(issue, body_episode=issue["episode"])
        return deepcopy(wire)

    def _check(self, field, check, problem_fields):
        refs = self._refs(check, field=field)
        if (not check["detail"].strip() or (check["status"] == "needs_revision") != (field in problem_fields)
                or field != "mapping" and not any(row["kind"] == "approved" for row in refs)):
            raise CoreReviewShardError("字段检查缺少已审依据、实际说明或与问题不一致")

    def merge(self, reports):
        if not isinstance(reports, dict) or set(reports) != set(PARTS):
            raise CoreReviewShardError("两份指定核心分片缺一不可，不能重复或替代")
        checked = {part: self.validate_shard(part, reports[part]) for part in PARTS}
        issues = [deepcopy(issue) for part in PARTS for issue in checked[part]["issues"]]
        body_issues = [deepcopy(issue) for part in PARTS for issue in checked[part]["bodyIssues"]]
        fields_with_issues = {issue["field"] for issue in issues}
        selected = {}
        for field in self._fields:
            owner = next(part for part in PARTS if field in self._owners[part])
            check = checked[owner]["checks"][field]
            if field in fields_with_issues and check["status"] != "needs_revision":
                negative = [item for part in PARTS for item in checked[part]["crossChecks"] if item["field"] == field]
                if not negative:
                    raise CoreReviewShardError("存在问题但没有模型实际负面检查，禁止制造结论")
                check = {key: value for key, value in negative[0].items() if key != "field"}
            selected[field] = deepcopy(check)
        passed = all(checked[part]["passed"] for part in PARTS)
        if passed != (not issues and not body_issues):
            raise CoreReviewShardError("合并后的通过结论与全部问题不一致")
        result = {"kind": "core_review", "passed": passed, "checks": selected,
                  "ruleChecks": deepcopy(checked["events"]["ruleChecks"]), "issues": issues, "bodyIssues": body_issues}
        v.conform(result, core_review_schema(required_fields=self._fields, repair_targets=True))
        return result
