"""Lossless short citations for one episode's original outline and applicable rule cells.

This is only a wire-format adapter. Decode before validation.review; persist the
canonical review as usual. Registry construction never analyses, paraphrases or
repairs story text, mappings, quotes or file hashes.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re


VERSION = "workbook-evidence-v2"
MAX_REFERENCES = 12  # Preserve validation.REFERENCE's existing per-item capacity.
ID_RULES = (
    "替换审查references只返回{id}，从本集索引直接选择id，不填写quote或其他引用元数据。"
    "source编号只绑定本集原文的非空文字字段；rule编号只绑定本轮适用规则行中的非空原始单元格。"
    "每项判断保留1至12项直接依据；原文正文checks仍须引用source，mapping只引用适用rule。"
    "程序从所选编号绑定的真实文件恢复完整路径、SHA、原始数组索引、时间0和该文字字段的完整原文，继续严格审查。"
    "issues中的quote仍须逐字定位当前待审稿，不属于这里的引用元数据。"
    "编号不能推算，不能借用其他集、其他轮次或其他规则的编号。"
)


class WorkbookEvidenceError(ValueError):
    pass


def body_review_schema() -> dict:
    """Keep the production body-review contract, replacing only reference fields."""
    import validation as v

    result = deepcopy(v.schema("body_review"))
    for section in ("checks", "issues", "ruleChecks"):
        result["properties"][section]["items"]["properties"]["references"] = {
            "type": "array", "minItems": 1, "maxItems": MAX_REFERENCES,
            "items": v.obj({"id": v.TEXT})}
    return result


def _hash(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _address(row: dict) -> tuple[str, int]:
    if (not isinstance(row, dict) or not isinstance(row.get("sheetName"), str)
            or not row["sheetName"].strip() or type(row.get("rowNumber")) is not int or row["rowNumber"] <= 0):
        raise WorkbookEvidenceError("规则工作表名或原始行号无效")
    return row["sheetName"], row["rowNumber"]


def _document(book, kind: str, filename: str) -> dict:
    if not isinstance(filename, str) or not Path(filename).is_absolute():
        raise WorkbookEvidenceError("工作簿证据必须显式绑定本任务的实际绝对路径")
    doc = book.documents.get((kind, filename))
    if doc is None or doc.get("kind") != kind or doc.get("file") != filename:
        raise WorkbookEvidenceError("原文或规则文件不在本任务证据索引内")
    expected = doc.get("sha256")
    if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise WorkbookEvidenceError("工作簿证据缺少有效完整SHA256")
    try:
        raw = Path(filename).read_bytes()
        actual = json.loads(raw)
    except (OSError, ValueError, UnicodeError) as error:
        raise WorkbookEvidenceError("工作簿证据文件不存在、不可读或JSON无效") from error
    if hashlib.sha256(raw).hexdigest() != expected:
        raise WorkbookEvidenceError("工作簿证据文件SHA已改变")
    if actual != doc.get("data"):
        raise WorkbookEvidenceError("工作簿证据索引与实际文件内容不一致")
    return {"kind": kind, "file": filename, "sha256": expected, "data": actual}


class WorkbookEvidence:
    """Immutable, explicitly selected source/rule documents and one episode scope.

    source_file/rule_file must come from the program-owned task documents, not
    model output. required_rules must be the full applicable mapping rows (not
    addresses guessed by this adapter). The index includes all nonempty cells
    in those rows without assuming a particular workbook layout/column meaning.
    """

    def __init__(self, book, *, episode: int, source_file: str, rule_file: str, required_rules: list[dict]):
        if type(episode) is not int or episode <= 0:
            raise WorkbookEvidenceError("替换审查集号无效")
        self.episode = episode
        self.source_file, self.rule_file = source_file, rule_file
        self._required = deepcopy(required_rules)
        if not isinstance(self._required, list):
            raise WorkbookEvidenceError("适用规则必须为当前映射行列表")
        addresses = set()
        for row in self._required:
            address = _address(row)
            episodes = row.get("episodes")
            if (address in addresses or row.get("type") != "rule" or row.get("confidence") != "clear"
                    or not isinstance(episodes, list) or not episodes
                    or any(type(number) is not int or number <= 0 for number in episodes)
                    or len(episodes) != len(set(episodes)) or episode not in episodes):
                raise WorkbookEvidenceError("规则重复、未确定或不适用于当前集，不能注册短引用")
            addresses.add(address)
        self._required.sort(key=_address)
        self._snapshots = None
        self._references, self._index = {}, []
        self.refresh(book)

    def refresh(self, book):
        """Recheck full file bindings; a registry cannot be rebound to changed inputs."""
        source = _document(book, "source", self.source_file)
        rules = _document(book, "rule", self.rule_file)
        snapshots = [source, rules]
        if self._snapshots is not None and snapshots != self._snapshots:
            raise WorkbookEvidenceError("已有工作簿短引用的文件、SHA或内容绑定已改变")
        source_data, rule_data = source["data"], rules["data"]
        if (not isinstance(source_data, dict) or source_data.get("kind") != "original"
                or not isinstance(source_data.get("episodes"), list)):
            raise WorkbookEvidenceError("原文证据不是有效的原文大纲，不能把待审稿登记为来源")
        selected = None; seen_episodes = set()
        for index, row in enumerate(source_data["episodes"]):
            number = row.get("episode") if isinstance(row, dict) else None
            if type(number) is not int or number <= 0 or number in seen_episodes:
                raise WorkbookEvidenceError("原文大纲存在错误或重复集号")
            seen_episodes.add(number)
            if number == self.episode:
                selected = index, row
        if selected is None:
            raise WorkbookEvidenceError("原文中不存在当前集")
        if not isinstance(rule_data, list):
            raise WorkbookEvidenceError("替换规则证据必须是原始行数组")
        indexed_rules = {}
        for index, row in enumerate(rule_data):
            address = _address(row)
            cells = row.get("cells")
            if address in indexed_rules or not isinstance(cells, list) or any(not isinstance(cell, str) for cell in cells):
                raise WorkbookEvidenceError("替换表原始行重复或单元格结构无效")
            indexed_rules[address] = index, row
        required = {_address(row) for row in self._required}
        if not required.issubset(indexed_rules):
            raise WorkbookEvidenceError("适用映射行不在当前替换表内")
        binding = {"version": VERSION, "episode": self.episode, "requiredRules": self._required,
                   "documents": [{key: doc[key] for key in ("kind", "file", "sha256")} for doc in snapshots]}
        namespace = _hash(binding)[:16]
        references, rows = {}, []

        def register(identifier, doc, pointer, text, metadata):
            if not isinstance(text, str) or not text.strip():
                raise WorkbookEvidenceError("短引用只能绑定实际非空文字叶子")
            reference = {"kind": doc["kind"], "file": doc["file"], "sha256": doc["sha256"],
                         "episode": self.episode, "timeSeconds": 0, "pointer": pointer, "quote": text}
            if identifier in references:
                raise WorkbookEvidenceError("工作簿短引用ID冲突")
            references[identifier] = {"reference": reference, "text": text}
            rows.append({"id": identifier, "kind": doc["kind"], "episode": self.episode, **metadata, "text": text})

        source_index, current = selected
        for field, text in current.items():
            if not isinstance(text, str) or not text.strip():
                continue
            escaped = field.replace("~", "~0").replace("/", "~1")
            register(f"s:{namespace}:{field}", source, f"/episodes/{source_index}/{escaped}", text, {"field": field})
        if not any(row["kind"] == "source" for row in rows):
            raise WorkbookEvidenceError("当前集原文没有非空文字字段")
        for address in sorted(required):
            row_index, row = indexed_rules[address]
            if row.get("rowRoleHint") == "note":
                raise WorkbookEvidenceError("明确备注不能注册为替换规则证据")
            nonempty = False
            for column, text in enumerate(row["cells"]):
                if row.get("cellRoleHints", [])[column:column + 1] == ["note"]:
                    continue
                if not text.strip():
                    continue
                nonempty = True
                register(f"r:{namespace}:{row_index}:{column}", rules, f"/{row_index}/cells/{column}", text,
                         {"sheetName": row["sheetName"], "rowNumber": row["rowNumber"], "cellIndex": column})
            if not nonempty:
                raise WorkbookEvidenceError("适用替换规则行没有非空单元格")
        if self._snapshots is not None and references != self._references:
            raise WorkbookEvidenceError("已有短引用ID缺失或对应文字已改变")
        # Publish the new view only after every input has been validated.
        self._snapshots = deepcopy(snapshots)
        self._references, self._index = references, rows
        return self

    def index(self) -> list[dict]:
        """Full exact selected text, without repeated paths, SHA or other episodes."""
        return deepcopy(self._index)

    def decode_review(self, wire: dict) -> dict:
        """Resolve selected IDs to exact canonical citations, without model-written metadata."""
        import validation as v

        v.conform(wire, body_review_schema())
        # Fail here even if a caller forgets refresh; the normal validator also
        # rechecks files after decode, protecting against a later change.
        for doc in self._snapshots:
            try:
                current = hashlib.sha256(Path(doc["file"]).read_bytes()).hexdigest()
            except OSError as error:
                raise WorkbookEvidenceError("工作簿证据文件已缺失或不可读") from error
            if current != doc["sha256"]:
                raise WorkbookEvidenceError("工作簿证据文件已改变，不能解码旧短引用")
        result = deepcopy(wire)
        for section in ("checks", "issues", "ruleChecks"):
            for item in result[section]:
                if not 1 <= len(item["references"]) <= MAX_REFERENCES:
                    raise WorkbookEvidenceError("每项判断的短引用必须为1至12项")
                canonical = []
                for short in item["references"]:
                    saved = self._references.get(short["id"])
                    if saved is None:
                        raise WorkbookEvidenceError("工作簿短引用ID不存在、属于其他集/轮次或不适用规则")
                    canonical.append(deepcopy(saved["reference"]))
                item["references"] = canonical
        v.conform(result, v.schema("body_review"))
        return result
