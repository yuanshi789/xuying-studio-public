"""Lossless, round-bound short citations for independent core-table review.

This adapter transports the evidence selected by the reviewer. It never chooses
evidence, changes a factual finding, repairs a draft quote or approves a review.
The decoded result must still pass validation.review with the original inputs.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
from pathlib import Path

from compact_evidence import CompactEvidence
from workbook_evidence import _address, _document, _hash


VERSION = "core-evidence-v1"
MAX_REFERENCES = 12
SECTIONS = ("checks", "issues", "ruleChecks", "bodyIssues")
FIELDS = ("summary", "synopsis", "content")
ID_RULES = (
    "本轮核心独审的全部references只返回{id}，从下方索引选择实际支持结论的原文编号。"
    "每项判断仍为1至12项依据，不能超额、省略或把多个引用拼成一个编号。"
    "程序从所选编号绑定的真实文件无损恢复file/SHA/pointer/quote，并继续严格事实审查。"
    "不得填写引用元数据，不猜测编号、不借用其他轮次编号。"
    "issues和bodyIssues中的quote仍须逐字定位待审核心表或对应已审正文，不由程序补写。"
    "events/characters/notes每项check仍须引用approved；mapping只引用本轮适用rule。"
    "bodyIssues只引用该集原始视频/字幕（原文任务）或该集source/适用rule（替换任务），"
    "不能以approved证明正文自身正确。source导航项未附正文时须读取指定文件的真实文字再选编号。"
)


class CoreEvidenceError(ValueError):
    pass


def core_review_schema() -> dict:
    import validation as v

    result = deepcopy(v.schema("core_review"))
    for section in SECTIONS:
        result["properties"][section]["items"]["properties"]["references"] = {
            "type": "array", "minItems": 1, "maxItems": MAX_REFERENCES,
            "items": v.obj({"id": v.TEXT})}
    return result


def _episodes(rows, selected):
    if not isinstance(rows, list):
        raise CoreEvidenceError("分集证据必须为原始数组")
    indexed = {}
    for index, row in enumerate(rows):
        number = row.get("episode") if isinstance(row, dict) else None
        if type(number) is not int or number <= 0 or number in indexed:
            raise CoreEvidenceError("分集证据集号无效或重复")
        indexed[number] = (index, row)
    if not set(selected).issubset(indexed):
        raise CoreEvidenceError("分集证据缺少本轮已审集号")
    return indexed


class CoreEvidence:
    """Immutable body/rule scope with separately refreshed original media.

    Document paths and binding are program-owned, never model input. Media are
    loaded only for a reported bodyIssue's episode, retaining the initial book
    so supplementary evidence cannot delete or rebind an existing citation.
    """

    def __init__(self, book, *, approved_file, approved, episodes, required_rules,
                 binding, original, source_file=None, rule_file=None):
        if (not isinstance(episodes, list) or not episodes
                or any(type(n) is not int or n <= 0 for n in episodes)
                or len(set(episodes)) != len(episodes)):
            raise CoreEvidenceError("核心审查集号范围无效")
        if not isinstance(binding, dict) or not binding:
            raise CoreEvidenceError("核心短引用缺少本轮绑定")
        self.episodes = sorted(episodes)
        self.original = original
        self._approved = deepcopy(approved)
        self._required = deepcopy(required_rules)
        self._paths = [("approved", approved_file)]
        if original:
            if source_file is not None or rule_file is not None or required_rules:
                raise CoreEvidenceError("原文核心审查不接受替换来源")
        else:
            self._paths += [("source", source_file), ("rule", rule_file)]
        self._snapshots = [_document(book, kind, file) for kind, file in self._paths]
        approved_doc = self._snapshots[0]
        if (approved_doc["data"] != {"episodes": self._approved}
                or set(_episodes(self._approved, self.episodes)) != set(self.episodes)):
            raise CoreEvidenceError("核心短引用与本轮完整已审正文不一致")
        if not isinstance(self._required, list):
            raise CoreEvidenceError("核心适用规则必须为列表")
        addresses = {}
        for row in self._required:
            address = _address(row)
            numbers = row.get("episodes")
            if (address in addresses or row.get("type") != "rule" or row.get("confidence") != "clear"
                    or not isinstance(numbers, list) or not numbers
                    or any(type(n) is not int or n <= 0 for n in numbers)
                    or len(set(numbers)) != len(numbers) or not set(numbers).intersection(self.episodes)):
                raise CoreEvidenceError("核心适用规则重复、未确定或范围不符")
            addresses[address] = set(numbers).intersection(self.episodes)
        self.namespace = _hash({"version": VERSION, "binding": binding, "episodes": self.episodes,
            "requiredRules": self._required, "documents": [
                {key: doc[key] for key in ("kind", "file", "sha256")} for doc in self._snapshots]})[:20]
        self.media_prefix = f"m:{self.namespace}:"
        self._references, self._index = {}, []

        def register(doc, pointer, text, *, episode, scope, metadata):
            if not isinstance(text, str) or not text.strip():
                raise CoreEvidenceError("核心短引用必须绑定真实非空文字叶子")
            identifier = f"{doc['kind'][0]}:{self.namespace}:{len(self._index)}"
            reference = {"kind": doc["kind"], "file": doc["file"], "sha256": doc["sha256"],
                         "episode": episode, "timeSeconds": 0, "pointer": pointer, "quote": text}
            self._references[identifier] = {"reference": reference, "episodes": set(scope)}
            row = {"id": identifier, "kind": doc["kind"], "episode": episode, **metadata}
            # Core checks operate on approved bodies and exact rule cells. The
            # original source remains available for targeted body rechecks;
            # do not duplicate every original body in the model context.
            row.update({"file": doc["file"], "pointer": pointer, "textOmitted": True}
                       if doc["kind"] == "source" else {"text": text})
            self._index.append(row)

        for doc in self._snapshots:
            if doc["kind"] in {"approved", "source"}:
                data = doc["data"]
                if not isinstance(data, dict) or (doc["kind"] == "source" and data.get("kind") != "original"):
                    raise CoreEvidenceError("核心证据不是已审正文或实际原文大纲")
                rows = _episodes(data.get("episodes"), self.episodes)
                for number in self.episodes:
                    index, row = rows[number]
                    count = 0
                    for field in FIELDS:
                        if not isinstance(row.get(field), str) or not row[field].strip():
                            continue
                        count += 1
                        register(doc, f"/episodes/{index}/{field}", row[field], episode=number,
                                 scope=[number], metadata={"field": field})
                    if count == 0 or doc["kind"] == "approved" and count != len(FIELDS):
                        raise CoreEvidenceError("核心正文证据缺少实际文字字段")
            else:
                if not isinstance(doc["data"], list):
                    raise CoreEvidenceError("替换规则证据必须为原始行数组")
                indexed = {}
                for index, row in enumerate(doc["data"]):
                    address = _address(row)
                    if address in indexed or not isinstance(row.get("cells"), list) or any(
                            not isinstance(cell, str) for cell in row["cells"]):
                        raise CoreEvidenceError("替换表原始行重复或单元格无效")
                    indexed[address] = (index, row)
                if not set(addresses).issubset(indexed):
                    raise CoreEvidenceError("核心适用规则行不在原始替换表内")
                for address in sorted(addresses):
                    index, row = indexed[address]
                    nonempty = False
                    for column, text in enumerate(row["cells"]):
                        if not text.strip():
                            continue
                        nonempty = True
                        scope = addresses[address]
                        register(doc, f"/{index}/cells/{column}", text, episode=min(scope), scope=scope,
                                 metadata={"sheetName": address[0], "rowNumber": address[1],
                                           "cellIndex": column, "episodes": sorted(scope)})
                    if not nonempty:
                        raise CoreEvidenceError("核心适用规则行没有实际非空文字")
        self._initial_book = deepcopy(book)
        self._book = book
        self._media = {}

    def index(self):
        return deepcopy(self._index)

    def refresh(self, book):
        snapshots = [_document(book, kind, file) for kind, file in self._paths]
        if snapshots != self._snapshots:
            raise CoreEvidenceError("核心短引用已有文件或文字绑定改变")
        refreshed = deepcopy(self._media)
        for registry in refreshed.values():
            registry.refresh(book)
        self._media, self._book = refreshed, book
        return self

    def decode_review(self, wire):
        import validation as v

        v.conform(wire, core_review_schema())
        for doc in self._snapshots:
            try:
                actual = hashlib.sha256(Path(doc["file"]).read_bytes()).hexdigest()
            except OSError as error:
                raise CoreEvidenceError("核心引用文件不可读") from error
            if actual != doc["sha256"]:
                raise CoreEvidenceError("核心引用文件改变，不能解码旧编号")
        result = deepcopy(wire)
        for section in SECTIONS:
            for item in result[section]:
                refs = item["references"]
                if not 1 <= len(refs) <= MAX_REFERENCES:
                    raise CoreEvidenceError("每项核心判断必须提供1至12项引用")
                body_episode = item.get("episode") if section == "bodyIssues" else None
                if section == "bodyIssues" and body_episode not in self.episodes:
                    raise CoreEvidenceError("正文问题必须定位本轮已审集号")
                canonical = []
                for short in refs:
                    identifier = short["id"]
                    if identifier.startswith(self.media_prefix):
                        if section != "bodyIssues" or not self.original:
                            raise CoreEvidenceError("原片短引用只用于原文正文问题")
                        registry = self._media.get(body_episode)
                        if registry is None:
                            registry = CompactEvidence(self._initial_book, episode=body_episode)
                        registry.refresh(self._book)
                        reference = registry.decode_references([{"id": identifier[len(self.media_prefix):]}])[0]
                        self._media[body_episode] = registry
                    else:
                        saved = self._references.get(identifier)
                        if saved is None:
                            raise CoreEvidenceError("核心短引用编号未知、过期或不属于本轮材料")
                        reference = deepcopy(saved["reference"])
                        if section == "bodyIssues":
                            if (self.original or reference["kind"] not in {"source", "rule"}
                                    or body_episode not in saved["episodes"]):
                                raise CoreEvidenceError("正文问题必须引用该集原始依据或该集适用规则")
                            reference["episode"] = body_episode
                    canonical.append(reference)
                item["references"] = canonical
        v.conform(result, v.schema("core_review"))
        return result
