"""Source-bound facts produced in the existing mapping/identity evidence turn.

This module validates provenance and declared coverage, not story truth. A
checklist is fallible model working material; it is never an EvidenceBook source
and never replaces the independent source/rule review or its pass conditions.
"""
from __future__ import annotations

from copy import deepcopy
import re

import validation as v
from workbook_evidence import WorkbookEvidence, _document


VERSION = "source-fact-checklist-v2"
SLOTS = ("actor", "action", "object", "result", "negation", "temporal", "attribution")
FIELDS = tuple(v.TARGETS)
MAX_FACTS = 32
MAX_REFERENCES = 12


class FactChecklistError(v.InvalidOutput):
    pass


def checklist_schema(*, short_references=False) -> dict:
    reference = v.obj({"id": v.TEXT}) if short_references else deepcopy(v.REFERENCE)
    refs = {"type": "array", "items": reference, "minItems": 1, "maxItems": MAX_REFERENCES}
    fact = v.obj({"id": v.TEXT, **{slot: v.TEXT for slot in SLOTS},
                  "basis": {"enum": ["preserved_source", "replacement_rule"]},
                  "status": {"enum": ["confirmed", "unresolved"]},
                  "requiredFields": {"type": "array", "items": {"enum": list(FIELDS)}, "maxItems": 3},
                  "references": refs})
    return v.obj({"kind": {"const": "fact_checklist"}, "episode": v.INTEGER,
                  "sourceBindingSha256": v.TEXT,
                  "facts": {"type": "array", "items": fact, "minItems": 1, "maxItems": MAX_FACTS},
                  "unresolved": v.arr(v.obj({"detail": v.TEXT, "references": deepcopy(refs)}))})


def mapping_schema() -> dict:
    """Extend the existing mapping response; do not add another model turn.

    Use full canonical references because the mapping's applicability has not
    yet been validated, so a per-episode short registry does not exist yet.
    """
    result = deepcopy(v.schema("mapping"))
    result["properties"]["factChecklists"] = v.arr(checklist_schema())
    result["required"].append("factChecklists")
    return result


def identity_schema() -> dict:
    """Video integration seam: emit facts during the existing identity turn."""
    result = deepcopy(v.schema("identity"))
    result["properties"]["factChecklist"] = checklist_schema()
    result["required"].append("factChecklist")
    return result


def split_mapping(value: dict) -> tuple[dict, list[dict]]:
    v.conform(value, mapping_schema())
    mapping = {key: deepcopy(value[key]) for key in v.schema("mapping")["properties"]}
    return mapping, deepcopy(value["factChecklists"])


def coverage_schema() -> dict:
    return v.arr(v.obj({"factId": v.TEXT, "field": {"enum": list(FIELDS)}, "quote": v.TEXT}))


def body_schema() -> dict:
    result = deepcopy(v.schema("body"))
    result["properties"]["factCoverage"] = coverage_schema()
    result["required"].append("factCoverage")
    return result


def review_schema(*, short_references=True) -> dict:
    from workbook_evidence import body_review_schema
    result = body_review_schema() if short_references else deepcopy(v.schema("body_review"))
    reference = v.obj({"id": v.TEXT}) if short_references else deepcopy(v.REFERENCE)
    result["properties"]["factChecks"] = v.arr(v.obj({
        "factId": v.TEXT, "field": {"enum": list(FIELDS)},
        "status": {"enum": ["supported", "needs_revision"]}, "detail": v.TEXT,
        "references": {"type": "array", "items": reference, "minItems": 1, "maxItems": MAX_REFERENCES}}))
    result["required"].append("factChecks")
    return result


def mapping_prompt(binding_sha256: str) -> str:
    """No plot examples or audited answers are embedded in this instruction."""
    return (
        "\n在本次已有原文/替换规则取证中，同时返回factChecklists；不另写大纲。"
        "只覆盖映射中明确适用且原文存在的集号；只从该集原文大纲正文与适用替换规则取证，"
        "备注、标题、表头和填写说明不能当剧情。每项应保留或替换后的关键事实按actor/action/object/result/"
        "negation/temporal/attribution列清谁做什么、对象、实际结果、否定、先后和旁白/回忆/发话归属。"
        "事实的原始措辞不必照抄，引用必须逐字定位实际源文件文字叶子、完整SHA和原数组pointer。"
        "每事实显式填写basis：preserved_source表示未被替换的原文保留事实，必须引用本集实际source正文；"
        "replacement_rule表示适用规则明确新增或替代的事实，必须引用实际适用rule。"
        "规则允许改变或整段替代原文剧情；新增/替代事实不要求原文存在同一动作或结果，"
        "也不必虚添source。只有原文确实支持保留的对应部分时才可同时引用source，不能用无关原文凑引用。"
        "依据分类不能代替核对实际文字，规则明确覆盖的旧事件不得残留；"
        "未替换因果仍以原文为准，不据已有成品、旧草稿或审计答案反推。"
        "每个confirmed事实的requiredFields必须含content；只把决定主线的关键动作及结果指定给summary，"
        "summary指定项也须在synopsis保留；其他因果可只放synopsis/content。"
        "不能为50字档把关键结果写成模糊过程、丢掉否定或颠倒主体/回忆归属；三档均复用同一清单。"
        "未发生或未揭示的结果明确记为未发生/未揭示，不能补成已成功；无法确认的事实标unresolved，"
        "requiredFields为空并在unresolved写具体原材料疑点，不凭作者补完。"
        "编号用f1、f2等，每集不超过32项；清单只是待独立核实的模型工作材料，不能作为新事实来源。"
        "sourceBindingSha256由程序提供，原样填写：" + binding_sha256
    )


def replacement_source_binding(book, *, source_file: str, rule_file: str, input_binding: str) -> str:
    """Compute the pre-mapping binding from verified actual source bytes."""
    if not isinstance(input_binding, str) or not re.fullmatch(r"[a-f0-9]{64}", input_binding):
        raise FactChecklistError("事实清单缺少程序输入绑定")
    documents = [_document(book, kind, path) for kind, path in (("source", source_file), ("rule", rule_file))]
    return v.digest({"version": VERSION, "inputBinding": input_binding,
                     "documents": [{key: doc[key] for key in ("kind", "file", "sha256")} for doc in documents]})


class ReplacementFacts:
    """One episode's immutable original/rule bindings and explicit fact slots.

    input_binding is the pre-mapping binding owned by the workflow. The same
    full sourceBindingSha256 can be printed before mapping: it excludes mapping
    output because mapping and facts are generated together. After mapping,
    the accepted snapshot also binds the exact validated applicable rows.
    """

    def __init__(self, book, *, episode: int, source_file: str, rule_file: str,
                 required_rules: list[dict], input_binding: str):
        self.book, self.episode = book, episode
        self.registry = WorkbookEvidence(book, episode=episode, source_file=source_file,
                                         rule_file=rule_file, required_rules=required_rules)
        self.required_rules = deepcopy(required_rules)
        source = book.documents[("source", source_file)]
        rules = book.documents[("rule", rule_file)]
        self.binding_sha256 = replacement_source_binding(book, source_file=source_file, rule_file=rule_file,
                                                        input_binding=input_binding)
        source_index = next(i for i, row in enumerate(source["data"]["episodes"]) if row["episode"] == episode)
        rule_indices = {(row["sheetName"], row["rowNumber"]): i for i, row in enumerate(rules["data"])}
        self._references = {}
        for row in self.registry.index():
            if row["kind"] == "source":
                if row["field"] not in FIELDS:
                    continue  # Source notes and metadata are not plot evidence.
                doc = source
                pointer = f"/episodes/{source_index}/{row['field']}"
            else:
                doc = rules
                pointer = f"/{rule_indices[(row['sheetName'], row['rowNumber'])]}/cells/{row['cellIndex']}"
            self._references[row["id"]] = {"kind": doc["kind"], "file": doc["file"],
                                          "sha256": doc["sha256"], "episode": episode,
                                          "timeSeconds": 0, "pointer": pointer, "quote": row["text"]}
        if not any(ref["kind"] == "source" for ref in self._references.values()):
            raise FactChecklistError("当前集没有可取证的原文正文字段")
        self._canonical_references = {
            v.digest({key: value for key, value in ref.items() if key != "quote"}): deepcopy(ref)
            for ref in self._references.values()}

    def index(self) -> list[dict]:
        return [row for row in self.registry.index() if row["id"] in self._references]

    def _decode_references(self, values, *, short: bool) -> list[dict]:
        self.registry.refresh(self.book)  # Recheck real bytes, not just metadata.
        if not 1 <= len(values) <= MAX_REFERENCES:
            raise FactChecklistError("每项事实必须有1至12项实际原文/规则依据")
        refs = []
        for value in values:
            ref = self._references.get(value["id"]) if short else self._canonical_references.get(
                v.digest({key: item for key, item in value.items() if key != "quote"}))
            if ref is None:
                raise FactChecklistError("事实引用不是本集正文或实际适用规则的精确来源")
            if not short and (not value["quote"] or value["quote"] not in ref["quote"]):
                raise FactChecklistError("事实引用的文字必须逐字来自实际来源单元格")
            refs.append(deepcopy(ref))
        self.book.references(refs, episode=self.episode, allowed={"source", "rule"})
        return refs

    @staticmethod
    def _require_fact_basis(basis: str, references: list[dict]):
        required_kind = "source" if basis == "preserved_source" else "rule"
        if not any(ref["kind"] == required_kind for ref in references):
            if basis == "preserved_source":
                raise FactChecklistError("原文保留事实必须引用当前集实际原文正文")
            raise FactChecklistError("规则新增或替代事实必须引用当前集实际适用规则")

    def decode(self, value: dict, *, short_references=False) -> dict:
        """Bind the model's claims without inventing or approving their facts."""
        v.conform(value, checklist_schema(short_references=short_references))
        result = deepcopy(value)
        if value["episode"] != self.episode or value["sourceBindingSha256"] != self.binding_sha256:
            raise FactChecklistError("事实清单的集号或原材料绑定不符")
        if not 1 <= len(value["facts"]) <= MAX_FACTS:
            raise FactChecklistError("事实清单必须含1至32项实际取证事实")
        seen = set()
        for fact in result["facts"]:
            if not re.fullmatch(r"f[1-9]\d*", fact["id"]) or fact["id"] in seen:
                raise FactChecklistError("事实编号为空、非法或重复")
            seen.add(fact["id"])
            if any(not fact[slot].strip() for slot in SLOTS):
                raise FactChecklistError("关键事实的主体、结果、否定、时序或归属槽位缺失")
            required = fact["requiredFields"]
            if len(required) != len(set(required)):
                raise FactChecklistError("事实必保留字段重复")
            if fact["status"] == "confirmed":
                if "content" not in required or "summary" in required and "synopsis" not in required:
                    raise FactChecklistError("确认事实须保留完整正文，关键摘要事实也须保留200字档")
            elif required:
                raise FactChecklistError("未确认事实不能被指定为正文必须采用的内容")
            fact["references"] = self._decode_references(fact["references"], short=short_references)
            if fact["status"] == "confirmed":
                self._require_fact_basis(fact["basis"], fact["references"])
        for item in result["unresolved"]:
            if not item["detail"].strip():
                raise FactChecklistError("未解原材料疑点不能空置")
            item["references"] = self._decode_references(item["references"], short=short_references)
        return result

    def freeze(self, value: dict, *, short_references=False) -> dict:
        checklist = self.decode(value, short_references=short_references)
        snapshot = {"version": VERSION, "checklist": checklist,
                    "applicableRulesSha256": v.digest(self.required_rules)}
        snapshot["sha256"] = v.digest(snapshot)
        return snapshot

    def verify(self, snapshot: dict) -> dict:
        if (not isinstance(snapshot, dict) or set(snapshot) != {"version", "checklist", "applicableRulesSha256", "sha256"}
                or snapshot["version"] != VERSION or snapshot["applicableRulesSha256"] != v.digest(self.required_rules)
                or snapshot["sha256"] != v.digest({key: value for key, value in snapshot.items() if key != "sha256"})):
            raise FactChecklistError("冻结事实清单或适用规则绑定已改变")
        return self.decode(snapshot["checklist"])

    def required_pairs(self, snapshot: dict) -> set[tuple[str, str]]:
        return {(fact["id"], field) for fact in self.verify(snapshot)["facts"] for field in fact["requiredFields"]}

    def author_prompt(self, snapshot: dict) -> str:
        import json
        checklist = self.verify(snapshot)
        return ("\n本集取证事实清单（模型工作材料，可纠错；引用仍须回查原文/规则，不得将清单作为来源）："
                + json.dumps(checklist, ensure_ascii=False)
                + "\n按requiredFields保留对应事实的主体、动作、对象、实际结果、否定、时序和归属；"
                  "不是逐字复述，summary只保留被指定的主线关键结果，content写全因果。"
                  "factCoverage对每个指定的factId/field返回当前正文中实际存在的完整短句quote；"
                  "覆盖声明不等于事实正确，独立审稿仍回查全部原文和适用规则，清单外遗漏也要查。")

    def validate_coverage(self, snapshot: dict, draft: dict, coverage: list[dict]) -> list[dict]:
        v.conform(coverage, coverage_schema())
        expected, seen = self.required_pairs(snapshot), set()
        if draft.get("episode") != self.episode:
            raise FactChecklistError("事实覆盖声明不是当前集正文")
        for row in coverage:
            pair = row["factId"], row["field"]
            if pair not in expected or pair in seen:
                raise FactChecklistError("事实覆盖声明重复、跨集或扩展了未指定事实")
            seen.add(pair)
            if not row["quote"].strip() or row["quote"] not in draft.get(row["field"], ""):
                raise FactChecklistError("事实覆盖声明未逐字定位当前正文")
        if seen != expected:
            raise FactChecklistError("正文未声明完整覆盖全部指定关键事实和结果")
        return deepcopy(coverage)

    def review_prompt(self, snapshot: dict) -> str:
        import json
        checklist = self.verify(snapshot)
        return ("\n取证阶段事实清单及指定档位（均为可纠错模型工作材料，绝不作为引用来源）："
                + json.dumps(checklist, ensure_ascii=False)
                + "\n本轮仍完整核对全部原文与适用规则，检查清单本身和清单外遗漏；"
                  "不要只核对作者的factCoverage或照抄清单结论。对每个requiredFields对应的factId/field，"
                  "返回factChecks并按该事实basis回查直接依据：preserved_source必须引用当前集source正文，"
                  "replacement_rule必须引用当前实际适用rule，只有原文存在真实对应时才可同时引用source。"
                  "新增或整段替代事实无需也禁止附上无关原文凑引用；不能凭basis标签或清单本身确认事实。"
                  "仍完整审查原文与规则的适用、未改因果及被覆盖旧内容；核对动作主体、对象、实际结果、"
                  "否定、先后和旁白/回忆归属。压缩可省细节，但不得把指定关键结果稀释成过程。"
                  "发现清单错误或正文遗漏/歪曲，写needs_revision，同时在普通issues定位对应正文字段、"
                  "具体问题和实际来源，不生成supported占位；原有checks/ruleChecks仍须完整返回。")

    def decode_review(self, snapshot: dict, wire: dict, *, short_references=True) -> tuple[dict, list[dict]]:
        """Keep normal review and fact verdicts; caller still runs v.review.

        No supported verdict is synthesized. Every needs_revision fact must
        correspond to a normal model-written issue for its body field.
        """
        v.conform(wire, review_schema(short_references=short_references))
        by_id = {fact["id"]: fact for fact in self.verify(snapshot)["facts"]}
        expected, seen = self.required_pairs(snapshot), set()
        normal = {key: deepcopy(wire[key]) for key in v.schema("body_review")["properties"]}
        normal = self.registry.decode_review(normal) if short_references else normal
        checks = deepcopy(wire["factChecks"])
        for row in checks:
            pair = row["factId"], row["field"]
            if pair not in expected or pair in seen or not row["detail"].strip():
                raise FactChecklistError("事实审查项重复、未授权或没有实际审查说明")
            seen.add(pair)
            row["references"] = self._decode_references(row["references"], short=short_references)
            self._require_fact_basis(by_id[row["factId"]]["basis"], row["references"])
            if row["status"] == "needs_revision" and (normal["passed"] or not any(
                    issue["field"] == row["field"] for issue in normal["issues"])):
                raise FactChecklistError("事实审查发现问题却缺少模型实际正文修订问题")
        if seen != expected:
            raise FactChecklistError("独立审稿未覆盖全部指定关键事实及结果")
        return normal, checks


def validate_mapping_checklists(mapping: dict, values: list[dict], *, rows: list[dict], available: list[int],
                                book, source_file: str, rule_file: str, input_binding: str) -> dict[int, dict]:
    episodes = v.mapping(mapping, rows, available)
    if not isinstance(values, list):
        raise FactChecklistError("映射取证事实清单必须按集返回")
    by_episode = {}
    for value in values:
        episode = value.get("episode") if isinstance(value, dict) else None
        if type(episode) is not int or episode not in episodes or episode in by_episode:
            raise FactChecklistError("事实清单遗漏、重复或包含未映射剧集")
        required = [row for row in mapping["rows"] if row["type"] == "rule" and episode in row["episodes"]]
        registry = ReplacementFacts(book, episode=episode, source_file=source_file, rule_file=rule_file,
                                    required_rules=required, input_binding=input_binding)
        by_episode[episode] = registry.freeze(value)
    if set(by_episode) != set(episodes):
        raise FactChecklistError("映射取证未为全部明确对应剧集建立事实清单")
    return by_episode
