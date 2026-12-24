"""Read-only, source-bound XLSX cells shared by preview and model materials.

Formula expressions, existing cached values, comments and merge origins remain
separate.  No formula evaluation, external-link fetch or workbook rewrite occurs.
"""
from __future__ import annotations

from copy import deepcopy
from decimal import Decimal, InvalidOperation
import hashlib
import posixpath
from pathlib import Path
import re
from xml.etree import ElementTree as ET
from zipfile import ZipFile

VERSION = "canonical-xlsx-v1"
MAX_ROWS, MAX_COLUMNS, MAX_CELLS, MAX_TEXT = 5000, 100, 100000, 2000000
NS = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
DOC_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NOTE_SHEETS = {"备注", "说明", "填写说明", "使用说明", "模板说明", "备注说明"}
NOTE_LABEL = re.compile(r"^(?:备注|说明|填写说明|使用说明|资料来源|内容来源|素材来源|版本核验|字数口径)(?:\s*[：:]\s*.*)?$", re.S)


def _address(value: str) -> tuple[int, int]:
    match = re.fullmatch(r"([A-Z]+)([1-9]\d*)", value or "")
    if not match:
        raise ValueError("工作簿单元格地址无效")
    column = 0
    for character in match[1]:
        column = column * 26 + ord(character) - 64
    row = int(match[2])
    if row > MAX_ROWS or column > MAX_COLUMNS:
        raise ValueError("工作簿超过5000行或100列限制")
    return row, column


def _name(row: int, column: int) -> str:
    letters = ""
    while column:
        column, remainder = divmod(column - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters + str(row)


def _text(element) -> str:
    if element is None:
        return ""
    # Phonetic/ruby helpers are not part of the actual cell text.
    return "".join(item.text or "" for item in list(element.findall("s:t", NS))
                   + list(element.findall("s:r/s:t", NS)))


def _xml(archive: ZipFile, name: str):
    raw = archive.read(name)
    if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        raise ValueError("工作簿XML包含不支持的实体声明")
    return ET.fromstring(raw)


def _relationships(archive, base):
    directory, filename = posixpath.split(base)
    name = posixpath.join(directory, "_rels", filename + ".rels")
    if name not in archive.namelist():
        return {}
    result = {}
    for item in _xml(archive, name):
        if item.get("TargetMode") == "External":
            continue
        target = item.get("Target", "")
        path = posixpath.normpath(target.lstrip("/") if target.startswith("/")
                                  else posixpath.join(directory, target))
        if path.startswith("../") or path not in archive.namelist():
            raise ValueError("工作簿内部引用不存在或越界")
        result[item.get("Id")] = (path, item.get("Type", ""))
    return result


def _value(kind: str, raw: str | None, strings: list[str], inline=None) -> str:
    if kind == "inlineStr":
        return _text(inline)
    if raw is None:
        return ""
    if kind == "s":
        try:
            return strings[int(raw)]
        except (ValueError, IndexError) as error:
            raise ValueError("工作簿共享文本索引无效") from error
    if kind == "b":
        if raw not in {"0", "1"}:
            raise ValueError("工作簿布尔值无效")
        return "TRUE" if raw == "1" else "FALSE"
    if kind in {"", "n"} and raw:
        try:
            number = Decimal(raw)
            if not number.is_finite():
                raise ValueError("工作簿数值不是有限数字")
            return format(number, "f").rstrip("0").rstrip(".") if "." in format(number, "f") else format(number, "f")
        except InvalidOperation as error:
            raise ValueError("工作簿数值无效") from error
    return raw


def _kind(kind: str, present: bool) -> str:
    return ({"s": "string", "str": "string", "inlineStr": "string", "b": "boolean",
             "e": "error", "d": "date"}.get(kind, "number") if present else "blank")


def parse(path: Path) -> dict:
    raw = Path(path).read_bytes()
    if not 0 < len(raw) <= 10 * 1024 * 1024:
        raise ValueError("XLSX大小必须在1B到10MB之间")
    with ZipFile(Path(path)) as archive:
        entries = archive.infolist()
        if (len(entries) > 2000 or sum(item.file_size for item in entries) > 64 * 1024 * 1024
                or any(item.filename.lower().endswith("vbaproject.bin") for item in entries)):
            raise ValueError("工作簿内部文件超限或含宏")
        strings = []
        if "xl/sharedStrings.xml" in archive.namelist():
            strings = [_text(item) for item in _xml(archive, "xl/sharedStrings.xml")]
        relationships = _relationships(archive, "xl/workbook.xml")
        books = _xml(archive, "xl/workbook.xml").findall("s:sheets/s:sheet", NS)
        if len(books) > 20:
            raise ValueError("最多支持20个工作表")
        sheets = []
        for book in books:
            target = relationships.get(book.get("{" + DOC_REL + "}id"))
            if not target:
                raise ValueError("工作簿缺少工作表关系")
            xml = _xml(archive, target[0]); comments = {}
            for file, kind in _relationships(archive, target[0]).values():
                if kind.endswith("/comments"):
                    for comment in _xml(archive, file).findall("s:commentList/s:comment", NS):
                        comments[comment.get("ref")] = _text(comment.find("s:text", NS))
            source = []; maximum_row = maximum_column = 0
            for row in xml.findall("s:sheetData/s:row", NS):
                for cell in row.findall("s:c", NS):
                    address = cell.get("r"); number, column = _address(address)
                    maximum_row, maximum_column = max(maximum_row, number), max(maximum_column, column)
                    kind = cell.get("t", ""); value = cell.find("s:v", NS)
                    raw_value = None if value is None else value.text or ""
                    formula = cell.find("s:f", NS)
                    present = value is not None and (raw_value != "" or kind == "str")
                    text = _value(kind, raw_value, strings, cell.find("s:is", NS))
                    if formula is not None and not present:
                        text = ""
                    if not text and formula is None and address not in comments:
                        continue
                    source.append({"address": address, "rowNumber": number, "columnNumber": column,
                                   "kind": "formula" if formula is not None else _kind(kind, bool(text)),
                                   "text": text, "rawValue": raw_value,
                                   "formulaExpression": None if formula is None else formula.text or "",
                                   "formulaAttributes": {} if formula is None else dict(formula.attrib),
                                   "cachePresent": present if formula is not None else False,
                                   "cachedKind": _kind(kind, present) if formula is not None else None,
                                   "cachedValue": raw_value if formula is not None and present else None,
                                   "comment": comments.get(address)})
            merged = []
            for item in xml.findall("s:mergeCells/s:mergeCell", NS):
                ends = item.get("ref", "").split(":")
                if len(ends) != 2:
                    raise ValueError("工作簿合并范围无效")
                first, last = _address(ends[0]), _address(ends[1])
                if first[0] > last[0] or first[1] > last[1]:
                    raise ValueError("工作簿合并范围反向")
                merged.append({"firstRow": first[0], "lastRow": last[0], "firstColumn": first[1], "lastColumn": last[1]})
                maximum_row, maximum_column = max(maximum_row, last[0]), max(maximum_column, last[1])
            merged.sort(key=lambda item: (item["firstRow"], item["firstColumn"], item["lastRow"], item["lastColumn"]))
            if maximum_row * maximum_column > MAX_CELLS:
                raise ValueError("工作簿有效区域过大")
            display = [["" for _ in range(maximum_column)] for _ in range(maximum_row)]
            origins = [[_name(row + 1, column + 1) for column in range(maximum_column)] for row in range(maximum_row)]
            for item in source:
                display[item["rowNumber"] - 1][item["columnNumber"] - 1] = item["text"]
            for region in merged:
                anchor = _name(region["firstRow"], region["firstColumn"])
                value = display[region["firstRow"] - 1][region["firstColumn"] - 1]
                for row in range(region["firstRow"] - 1, region["lastRow"]):
                    for column in range(region["firstColumn"] - 1, region["lastColumn"]):
                        if not display[row][column]:
                            display[row][column] = value
                        if display[row][column] == value:
                            origins[row][column] = anchor
            retained = {item["rowNumber"] for item in source}
            rows = []; note_columns = set()
            for number, values in enumerate(display, 1):
                if any(value.strip() for value in values) or number in retained:
                    first = next((value.strip() for value in values if value.strip()), "")
                    note = book.get("name") in NOTE_SHEETS or bool(NOTE_LABEL.fullmatch(first))
                    if number <= 20 and sum(bool(value.strip()) for value in values) >= 2:
                        note_columns.update(index for index, value in enumerate(values) if value.strip() in {"备注", "说明", "填写说明"})
                    actual = [_name(number, index + 1) for index in range(maximum_column)]
                    rows.append({"rowNumber": number, "cells": values,
                                 "cellOrigins": origins[number - 1] if origins[number - 1] != actual else [],
                                 "rowRoleHint": "note" if note else "unclassified",
                                 "cellRoleHints": ["note" if index in note_columns else "unclassified" for index in range(maximum_column)] if note_columns else []})
            sheets.append({"name": book.get("name"), "rows": rows, "mergedRegions": merged,
                           "sourceCells": sorted(source, key=lambda item: (item["rowNumber"], item["columnNumber"]))})
    return validate_snapshot({"version": VERSION, "sourceSha256": hashlib.sha256(raw).hexdigest(), "sheets": sheets}, hashlib.sha256(raw).hexdigest())


def validate_snapshot(snapshot: dict, expected_sha256: str) -> dict:
    """Strict resource/shape check, without consulting files or computing values."""
    if (not isinstance(snapshot, dict) or set(snapshot) != {"version", "sourceSha256", "sheets"}
            or snapshot["version"] != VERSION or snapshot["sourceSha256"] != expected_sha256
            or not re.fullmatch(r"[a-f0-9]{64}", expected_sha256 or "")
            or not isinstance(snapshot["sheets"], list) or len(snapshot["sheets"]) > 20):
        raise ValueError("统一工作簿快照版本、来源SHA或结构无效")
    names = set(); cells = text = 0
    for sheet in snapshot["sheets"]:
        if (not isinstance(sheet, dict) or set(sheet) != {"name", "rows", "mergedRegions", "sourceCells"}
                or not isinstance(sheet["name"], str) or not sheet["name"] or sheet["name"] in names
                or not all(isinstance(sheet[key], list) for key in ["rows", "mergedRegions", "sourceCells"])):
            raise ValueError("统一工作表结构无效")
        names.add(sheet["name"]); numbers = set()
        for row in sheet["rows"]:
            if (not isinstance(row, dict) or set(row) != {"rowNumber", "cells", "cellOrigins", "rowRoleHint", "cellRoleHints"}
                    or type(row["rowNumber"]) is not int or not 1 <= row["rowNumber"] <= MAX_ROWS
                    or row["rowNumber"] in numbers or not isinstance(row["cells"], list)
                    or len(row["cells"]) > MAX_COLUMNS or any(not isinstance(value, str) for value in row["cells"])
                    or not isinstance(row["cellOrigins"], list) or len(row["cellOrigins"]) not in {0, len(row["cells"])}
                    or not isinstance(row["cellRoleHints"], list) or len(row["cellRoleHints"]) not in {0, len(row["cells"])}
                    or any(hint not in {"note", "unclassified"} for hint in row["cellRoleHints"])
                    or row["rowRoleHint"] not in {"note", "unclassified"}):
                raise ValueError("统一工作簿原始行坐标或单元格无效")
            for address in row["cellOrigins"]:
                _address(address)
            numbers.add(row["rowNumber"]); cells += len(row["cells"]); text += sum(len(v) for v in row["cells"])
        addresses = set()
        for cell in sheet["sourceCells"]:
            fields = {"address", "rowNumber", "columnNumber", "kind", "text", "rawValue", "formulaExpression", "formulaAttributes", "cachePresent", "cachedKind", "cachedValue", "comment"}
            if (not isinstance(cell, dict) or set(cell) != fields or _address(cell.get("address")) != (cell.get("rowNumber"), cell.get("columnNumber"))
                    or cell["address"] in addresses or cell["kind"] not in {"string", "number", "boolean", "error", "date", "blank", "formula"}
                    or not isinstance(cell["text"], str) or type(cell["cachePresent"]) is not bool
                    or not isinstance(cell["formulaAttributes"], dict)
                    or any(not isinstance(k, str) or not isinstance(v, str) for k, v in cell["formulaAttributes"].items())
                    or any(cell[k] is not None and not isinstance(cell[k], str) for k in ["rawValue", "formulaExpression", "cachedKind", "cachedValue", "comment"])):
                raise ValueError("统一工作簿原始单元格或公式缓存结构无效")
            addresses.add(cell["address"]); text += len(cell["text"]) + sum(len(cell[k] or "") for k in ["formulaExpression", "cachedValue", "comment"])
        for region in sheet["mergedRegions"]:
            if (not isinstance(region, dict) or set(region) != {"firstRow", "lastRow", "firstColumn", "lastColumn"}
                    or any(type(v) is not int for v in region.values())
                    or not 1 <= region["firstRow"] <= region["lastRow"] <= MAX_ROWS
                    or not 1 <= region["firstColumn"] <= region["lastColumn"] <= MAX_COLUMNS):
                raise ValueError("统一工作簿合并范围无效")
        if cells > MAX_CELLS or text > MAX_TEXT or len(sheet["sourceCells"]) > MAX_CELLS:
            raise ValueError("统一工作簿快照超出资源限制")
    return deepcopy(snapshot)


def rows(path: Path, snapshot: dict | None = None) -> list[dict]:
    actual = parse(path)
    if snapshot is not None:
        snapshot = validate_snapshot(snapshot, actual["sourceSha256"])
        if snapshot != actual:
            raise ValueError("预览和执行工作簿解析结果不一致，原文件已保留")
        actual = snapshot
    result = []
    for sheet in actual["sheets"]:
        hints = {row["rowNumber"]: row["rowRoleHint"] for row in sheet["rows"]}
        column_hints = {row["rowNumber"]: row["cellRoleHints"] for row in sheet["rows"]}
        for cell in sheet["sourceCells"]:
            role_hints = column_hints.get(cell["rowNumber"], [])
            note_column = len(role_hints) >= cell["columnNumber"] and role_hints[cell["columnNumber"] - 1] == "note"
            if cell["kind"] == "formula" and (not cell["cachePresent"] or cell["cachedKind"] == "error") and hints.get(cell["rowNumber"]) != "note" and not note_column:
                raise ValueError(f"{sheet['name']}!{cell['address']}公式没有已有缓存值；禁止自行计算或把公式当内容")
        for row in sheet["rows"]:
            if any(value.strip() for value in row["cells"]):
                result.append({"sheetName": sheet["name"], **deepcopy(row)})
    return result
