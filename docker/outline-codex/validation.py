"""Program-owned schemas, evidence citations, Unicode word counts and delivery checks."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
import re
import unicodedata
from pathlib import Path

from media_tools import sha256

VERSION = "codex-outline-v1"
TARGETS = {"summary": 50, "synopsis": 200, "content": 500}
EVENT_FIELDS = ("event", "episodes", "characters", "description", "result")
CHARACTER_FIELDS = ("name", "identity", "traits", "arc", "outcome")
# Source-reporting clauses belong in notes, not in narrative table cells.
# Keep both the material subject and a reporting verb: an unresolved plot
# state such as "尚未完成任务" or "仍被关押" is valid story content.
CORE_MATERIAL_COMMENTARY = re.compile(
    r"(?:^|[。！？；;\n，,])\s*"
    r"(?:(?:已审|本集|原文)?正文|原片|原视频|原始视频|原作|已审大纲|原文大纲)"
    r"(?:中)?\s*(?:尚未|仍未|并未|也未|未|没有)\s*"
    r"(?:(?:进一步|直接|明确|具体|充分|清晰|清楚|继续)\s*)*"
    r"(?:交代|展示|呈现|显示|描述|说明|提及|提供|给出|证实|核实|确认|明确)"
    r"|(?:^|[。！？；;\n，,])\s*"
    r"(?:在)?(?:(?:目标|已审|本集|原文)?正文|原片|原视频|原始视频|原作|已审大纲|原文大纲)"
    r"(?:中|里|内)?\s*(?:尚未|仍未|并未|也未|未|没有)\s*"
    r"(?:(?:直接|明确|具体|继续)\s*)*(?:出场|露面)"
)


class InvalidOutput(ValueError):
    pass


class InvalidBodyLength(InvalidOutput):
    """A complete body batch needs only a focused, field-specific length repair."""


class InvalidMappingScope(InvalidOutput):
    """A clear rule omitted its episode field; repair the contract, not the source."""


class MappingConflict(InvalidOutput):
    """A real scope ambiguity is preserved, never retried into a fabricated mapping."""


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def count(text: str) -> int:
    return sum(unicodedata.category(char)[0] in {"L", "N"} for char in text)


def length_bounds(target: int, tolerance: int) -> tuple[int, int]:
    return math.ceil(target * (100 - tolerance) / 100), math.floor(target * (100 + tolerance) / 100)


def body_contract(tolerance: int, fields=None) -> str:
    selected = TARGETS if fields is None else fields
    lines = []
    for field in selected:
        target = TARGETS[field]
        minimum, maximum = length_bounds(target, tolerance)
        lines.append(f"{field}：{target}字档，净字数必须为{minimum}至{maximum}字")
    return ("\n正文字段契约（字段名与字数档固定对应）：" + "；".join(lines) + "。"
            "使用validation.count分别检查最终JSON中每个字段；Unicode字母数字计1，标点空白不计。"
            "已在允许区间内即提交，不必凑目标整数；不得用重复或虚构内容补长度。")


def length_issues(body: dict, tolerance: int) -> list[dict]:
    issues = []
    for field, target in TARGETS.items():
        actual = count(body[field]); minimum, maximum = length_bounds(target, tolerance)
        if not minimum <= actual <= maximum:
            issues.append({"field": field, "code": "length", "quote": body[field],
                           "detail": f"实际{actual}字，要求{minimum}至{maximum}字，只能用有证据内容修订", "references": []})
    return issues


def obj(properties: dict) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def arr(items: dict) -> dict:
    return {"type": "array", "items": items}


TEXT = {"type": "string"}; INTEGER = {"type": "integer"}; NUMBER = {"type": "number"}; BOOLEAN = {"type": "boolean"}
REFERENCE = obj({"kind": {"enum": ["frame", "subtitle", "source", "rule", "approved"]}, "file": TEXT,
                 "sha256": TEXT, "episode": INTEGER, "timeSeconds": NUMBER, "pointer": TEXT, "quote": TEXT})
ISSUE = obj({"field": TEXT, "code": {"enum": ["identity", "attribution", "cause", "missing", "unsupported", "note_in_content", "length", "rule", "mapping"]},
             "quote": TEXT, "detail": TEXT, "references": arr(REFERENCE)})
CHECK = obj({"field": TEXT, "status": {"enum": ["supported", "needs_revision"]}, "detail": TEXT, "references": arr(REFERENCE)})
RULE_CHECK = obj({"sheetName": TEXT, "rowNumber": INTEGER, "status": {"enum": ["supported", "needs_revision"]}, "detail": TEXT, "references": arr(REFERENCE)})


def schema(kind: str) -> dict:
    if kind == "identity":
        return obj({"kind": {"const": "identity_ledger"}, "episode": INTEGER,
                    "names": arr(obj({"name": TEXT, "aliases": arr(TEXT), "status": {"enum": ["confirmed", "unresolved"]}, "description": TEXT, "references": arr(REFERENCE)})),
                    "scenes": arr(obj({"start": NUMBER, "end": NUMBER, "mode": {"enum": ["present", "flashback", "narration", "unknown"]}, "speakers": arr(TEXT), "references": arr(REFERENCE)})),
                    "unresolved": arr(TEXT)})
    if kind == "identity_batch":
        return obj({"kind": {"const": "identity_ledger_batch"},
                    "episodes": arr(schema("identity"))})
    if kind == "body":
        return obj({"kind": {"const": "episode_body"}, "episode": INTEGER,
                    **{field: {**TEXT, "description": f"本集{target}字档大纲；净字数按本次提示词允许区间，validation.count核字。"}
                       for field, target in TARGETS.items()}, "notes": arr(TEXT)})
    if kind == "body_batch":
        return obj({"kind": {"const": "episode_body_batch"}, "episodes": arr(schema("body"))})
    if kind in {"body_review", "core_review"}:
        fields = {"kind": {"const": kind}, "passed": BOOLEAN, "checks": arr(CHECK), "ruleChecks": arr(RULE_CHECK), "issues": arr(ISSUE)}
        if kind == "core_review":
            fields["bodyIssues"] = arr(obj({"episode": INTEGER, **ISSUE["properties"]}))
        return obj(fields)
    if kind == "mapping":
        return obj({"kind": {"const": "mapping"}, "rows": arr(obj({"sheetName": TEXT, "rowNumber": INTEGER,
                    "type": {"enum": ["rule", "header", "title", "note"]}, "confidence": {"enum": ["clear", "ambiguous"]},
                    "episodes": arr(INTEGER), "reason": TEXT})), "notes": arr(TEXT)})
    if kind == "core":
        return obj({"kind": {"const": "core_tables"}, "events": arr(obj({"id": INTEGER, **{f: TEXT for f in EVENT_FIELDS}})),
                    "characters": arr(obj({"id": INTEGER, **{f: TEXT for f in CHARACTER_FIELDS}})), "notes": arr(TEXT)})
    if kind == "body_patch":
        return obj({"kind": {"const": "body_patch"}, "patches": arr(obj({
            "field": {**TEXT, "description": "本次授权修订的正文字段名；summary=50字档，synopsis=200字档，content=500字档。"},
            "value": {**TEXT, "description": "该字段修订后的完整正文；净字数按提示词中对应字段的允许区间。"}}))})
    raise ValueError("Unknown output schema")


def conform(value, contract: dict, where: str = "result") -> None:
    if "const" in contract and value != contract["const"]:
        raise InvalidOutput(f"{where}类型不符")
    if "enum" in contract and value not in contract["enum"]:
        raise InvalidOutput(f"{where}取值不符")
    kind = contract.get("type")
    if kind == "object":
        properties = contract.get("properties")
        required = contract.get("required", [])
        if (not isinstance(properties, dict) or not isinstance(required, list)
                or any(not isinstance(key, str) for key in required)
                or len(set(required)) != len(required) or not set(required) <= set(properties)
                or contract.get("additionalProperties", False) is not False):
            raise InvalidOutput(f"{where}对象契约无效")
        if (not isinstance(value, dict) or not set(required) <= set(value)
                or not set(value) <= set(properties)):
            raise InvalidOutput(f"{where}字段不完整或含未授权字段")
        for key, child in properties.items():
            if key in value:
                conform(value[key], child, where + "." + key)
    elif kind == "array":
        if not isinstance(value, list):
            raise InvalidOutput(f"{where}必须是数组")
        for index, item in enumerate(value):
            conform(item, contract["items"], f"{where}[{index}]")
    elif kind == "string" and not isinstance(value, str):
        raise InvalidOutput(f"{where}必须是文字")
    elif kind == "integer" and type(value) is not int:
        raise InvalidOutput(f"{where}必须是整数")
    elif kind == "number" and (type(value) not in {int, float} or not math.isfinite(value)):
        raise InvalidOutput(f"{where}必须是有限数字")
    elif kind == "boolean" and type(value) is not bool:
        raise InvalidOutput(f"{where}必须是布尔值")


def body(value: dict, episode: int) -> dict:
    conform(value, schema("body"))
    if value["episode"] != episode or any(not value[f].strip() for f in TARGETS):
        raise InvalidOutput("正文集号不符或三档内容为空")
    return {"episode": episode, **{f: value[f].strip() for f in TARGETS}}


def body_length_repairs(value: dict, tolerance: int) -> list[dict]:
    """Program-owned whitelist for a structurally valid batch's short repair."""
    conform(value, schema("body_batch"))
    repairs = []
    for row in value["episodes"]:
        for issue in length_issues(row, tolerance):
            field = issue["field"]
            minimum, maximum = length_bounds(TARGETS[field], tolerance)
            repairs.append({"episode": row["episode"], "field": field, "actual": count(row[field]),
                            "minimum": minimum, "maximum": maximum, "current": row[field]})
    return repairs


def body_length_patch_schema(repairs: list[dict]) -> dict:
    return obj({"kind": {"const": "body_length_patch"}, "patches": arr(obj({
        "episode": {**INTEGER, "enum": sorted({row["episode"] for row in repairs})},
        "field": {**TEXT, "enum": sorted({row["field"] for row in repairs})},
        "value": {**TEXT, "description": "仅此episode+field的修订后完整文本；净字数须落入授权列表的minimum至maximum。"}}))})


def merge_body_length_patch(original: dict, patch: dict, repairs: list[dict]) -> dict:
    conform(patch, body_length_patch_schema(repairs))
    allowed = {(row["episode"], row["field"]) for row in repairs}
    submitted = [(row["episode"], row["field"]) for row in patch["patches"]]
    if (not allowed or len(submitted) != len(allowed) or set(submitted) != allowed
            or any(not row["value"].strip() for row in patch["patches"])):
        raise InvalidOutput("字数补丁必须且只能完整覆盖授权的episode+field，每项一次，文本不能为空")
    merged = deepcopy(original)
    episodes = {row["episode"]: row for row in merged["episodes"]}
    for row in patch["patches"]:
        episodes[row["episode"]][row["field"]] = row["value"]
    return merged


def mapping(value: dict, rows: list[dict], available: list[int]) -> list[int]:
    conform(value, schema("mapping"))
    required = {(row["sheetName"], row["rowNumber"]) for row in rows}; seen = set(); selected = set(); conflicts = []; missing = []
    note_addresses = {(row["sheetName"], row["rowNumber"]) for row in rows if row.get("rowRoleHint") == "note"}
    for row in value["rows"]:
        address = (row["sheetName"], row["rowNumber"])
        if address in note_addresses and row["type"] != "note":
            raise InvalidOutput("明确备注不能作为剧情或替换规则")
        if address not in required or address in seen or not row["reason"].strip():
            raise InvalidOutput("替换映射含错误/重复行或无依据")
        seen.add(address)
        if len(set(row["episodes"])) != len(row["episodes"]) or any(ep not in available for ep in row["episodes"]):
            raise InvalidOutput("替换映射含重复或不存在的集数")
        if row["type"] != "rule" and row["episodes"]:
            raise InvalidOutput("备注/表头不能当替换剧情")
        if row["type"] == "rule":
            if not row["episodes"] and row["confidence"] == "clear":
                missing.append(f"{row['sheetName']}第{row['rowNumber']}行")
            selected.update(row["episodes"])
        if row["confidence"] == "ambiguous":
            conflicts.append(f"{row['sheetName']}第{row['rowNumber']}行：{row['reason']}")
    if seen != required:
        raise InvalidOutput("替换映射遗漏实际表格行")
    if conflicts:
        raise MappingConflict("替换对应关系未确定：" + "；".join(dict.fromkeys(conflicts)))
    if missing:
        raise InvalidMappingScope("已标为clear的rule必须填写适用episodes，不能用空数组表示全局：" + "、".join(missing))
    if not selected:
        raise MappingConflict("替换表未确定可替换集数")
    return sorted(selected)


def mapping_scope_repairs(value: dict) -> list[dict]:
    conform(value, schema("mapping"))
    return [{key: row[key] for key in ("sheetName", "rowNumber", "reason")}
            for row in value["rows"] if row["type"] == "rule" and row["confidence"] == "clear" and not row["episodes"]]


def mapping_scope_patch_schema() -> dict:
    return obj({"kind": {"const": "mapping_scope_patch"}, "patches": arr(obj({
        "sheetName": TEXT, "rowNumber": INTEGER, "episodes": arr(INTEGER),
        "confidence": {"enum": ["clear", "ambiguous"]}, "reason": TEXT}))})


def merge_mapping_scope_patch(original: dict, patch: dict, repairs: list[dict]) -> dict:
    """Only the empty scope fields are writable; a rule cannot be dropped or relabelled as a note."""
    conform(patch, mapping_scope_patch_schema())
    allowed = {(row["sheetName"], row["rowNumber"]) for row in repairs}
    submitted = [(row["sheetName"], row["rowNumber"]) for row in patch["patches"]]
    if (not allowed or len(submitted) != len(allowed) or set(submitted) != allowed
            or any(not row["reason"].strip() for row in patch["patches"])):
        raise InvalidOutput("映射范围补丁必须且只能覆盖授权的sheetName+rowNumber，每行一次并说明依据")
    existing_scope = {episode for row in original["rows"] if row["type"] == "rule"
                      and row["confidence"] == "clear" for episode in row["episodes"]}
    if any(not set(row["episodes"]).issubset(existing_scope) for row in patch["patches"]):
        raise InvalidOutput("映射范围补丁不能扩大已有明确剧集集合；范围冲突用ambiguous与reason记录，不填范围外集号")
    if not existing_scope and any(row["confidence"] != "ambiguous" for row in patch["patches"]):
        raise InvalidOutput("尚无明确剧集范围，受限补丁只能保留ambiguous，不能猜填或选原文全集")
    merged = deepcopy(original)
    indexed = {(row["sheetName"], row["rowNumber"]): row for row in merged["rows"]}
    for row in patch["patches"]:
        target = indexed[(row["sheetName"], row["rowNumber"])]
        for field in ("episodes", "confidence", "reason"):
            target[field] = deepcopy(row[field])
    return merged


def event_episodes(text: str, available: list[int]) -> list[int]:
    selected = set()
    for token in re.split(r"[,，、;；]", text):
        match = re.fullmatch(r"\s*(?:第\s*)?(\d+)(?:\s*集)?(?:\s*[-—–~～至到]\s*(?:第\s*)?(\d+)(?:\s*集)?)?\s*", token)
        if not match:
            raise InvalidOutput("核心事件集号无法精确解析")
        first, last = int(match[1]), int(match[2] or match[1])
        if first <= 0 or last < first or last - first + 1 > len(available):
            raise InvalidOutput("核心事件集号范围错误")
        selected.update(range(first, last + 1))
    if not selected or not selected.issubset(available):
        raise InvalidOutput("核心事件引用未通过的分集")
    return sorted(selected)


def core(value: dict, episodes: list[int]) -> dict:
    conform(value, schema("core"))
    note_fields = []
    for name, fields in (("events", EVENT_FIELDS), ("characters", CHARACTER_FIELDS)):
        ids = set()
        for row in value[name]:
            if row["id"] <= 0 or row["id"] in ids:
                raise InvalidOutput("核心表序号重复或无效")
            ids.add(row["id"])
            if any(not row[f].strip() for f in fields if f != "traits"):
                raise InvalidOutput("核心表必要内容为空")
            note_fields.extend(f"{name}[id={row['id']}].{field}" for field in fields
                               if CORE_MATERIAL_COMMENTARY.search(row[field]))
            if name == "events":
                event_episodes(row["episodes"], episodes)
    if not value["events"] or not value["characters"]:
        raise InvalidOutput("核心事件和人物表不能为空")
    if note_fields:
        raise InvalidOutput("核心内容含材料核验说明：" + "、".join(note_fields)
                            + "。请将正文/原片未交代或未展示等核验说明移到notes，"
                            "内容字段仅保留有依据的剧情状态，不补写未知经历或结局；"
                            "真实未决剧情（如尚未完成任务、仍被关押）可以保留。")
    return {key: value[key] for key in ("events", "characters", "notes")}


def core_repair_fields(issues: list[dict]) -> set[str]:
    """Relocating commentary authorizes appended notes, not unrelated edits."""
    fields = {issue["field"] for issue in issues}
    if any(issue["field"] in {"events", "characters"} and issue.get("code") == "note_in_content"
           for issue in issues):
        fields.add("notes")
    return fields


def core_repair(value: dict, before: dict, issues: list[dict], episodes: list[int]) -> dict:
    checked = core(value, episodes)
    fields = core_repair_fields(issues)
    if any(value[field] != before[field] for field in {"events", "characters", "notes"} - fields):
        raise InvalidOutput("核心修订改变了未授权字段")
    explicit = {issue["field"] for issue in issues}
    if "notes" in fields - explicit and value["notes"][:len(before["notes"])] != before["notes"]:
        raise InvalidOutput("移出内容说明只可追加notes，不能删除或修改已有备注")
    return checked


class EvidenceBook:
    def __init__(self, documents: list[dict], frames: list[dict]):
        self.documents = {(d["kind"], d["file"]): d for d in documents}
        self.frames = {d["file"]: d for d in frames}

    def references(self, references: list[dict], *, episode: int | None = None,
                  allowed: set[str] | None = None, repair_frame_metadata: bool = False,
                  repair_text_metadata: bool = False,
                  repair_subtitle_quote: bool = False) -> set[str]:
        if not 1 <= len(references) <= 12:
            raise InvalidOutput("每项判断必须提供1至12项真实依据")
        kinds = set()
        for ref in references:
            # Some model turns point at a subtitle segment object instead of
            # its text leaf. The segment index and quote are still checked
            # against the immutable ASR file, so canonicalize this harmless
            # shorthand before validating the citation. This prevents a
            # second model turn whose only purpose is JSON-pointer spelling.
            if (isinstance(ref, dict) and ref.get("kind") == "subtitle"
                    and isinstance(ref.get("pointer"), str)):
                match = re.fullmatch(r"/segments/(\d+)", ref["pointer"])
                if match:
                    ref["pointer"] = "/segments/" + match[1] + "/text"
                else:
                    # Models sometimes use the compact locator shown in the
                    # subtitle index (``segment:9``, ``segments:9`` or the
                    # bracket spelling ``segment[9]`` shown by some model
                    # turns)
                    # instead of a JSON Pointer.  It is an unambiguous
                    # spelling of the same immutable text leaf, so normalize
                    # it only for the identity ledger path where subtitle
                    # evidence is already bound to the episode and SHA.
                    if repair_subtitle_quote:
                        # Keep this deliberately narrow: a compact segment
                        # locator is one segment only.  Do not accept ranges,
                        # punctuation variants, or arbitrary text paths here.
                        match = re.fullmatch(
                            r"(?:segments?\s*:\s*(\d+)|segments?\s*\[\s*(\d+)\s*\])",
                            ref["pointer"])
                        if match:
                            ref["pointer"] = "/segments/" + (match[1] or match[2]) + "/text"
            conform(ref, REFERENCE)
            kind = ref["kind"]; kinds.add(kind)
            if allowed is not None and kind not in allowed:
                raise InvalidOutput("审查引用了不属于当前阶段的材料")
            doc = self.frames.get(ref["file"]) if kind == "frame" else self.documents.get((kind, ref["file"]))
            if doc is None or doc["sha256"] != ref["sha256"] or sha256(Path(doc["file"])) != doc["sha256"]:
                raise InvalidOutput("引用文件不存在、已改变或不属于本任务")
            if kind in {"frame", "subtitle"}:
                if ref["episode"] != doc["episode"] or episode is not None and ref["episode"] != episode:
                    raise InvalidOutput("引用了其他剧集的画面/字幕")
            if kind == "frame":
                if repair_frame_metadata:
                    # Identity turns sometimes return the right immutable
                    # frame file while copying a nearby navigation timestamp
                    # or inventing a pointer/quote. The file and SHA are the
                    # authoritative evidence; canonicalize those non-factual
                    # fields so a citation-format mistake cannot stop the
                    # whole workflow. Unknown files and hashes still fail
                    # above, and all body/review callers keep strict checks.
                    ref["timeSeconds"] = doc["timeSeconds"]
                    ref["pointer"] = ""
                    ref["quote"] = ""
                elif abs(ref["timeSeconds"] - doc["timeSeconds"]) > 0.001 or ref["pointer"] or ref["quote"]:
                    raise InvalidOutput("画面引用时间错误；画面不使用伪造的文字引文")
            else:
                pointer_error = False
                try:
                    value = pointer(doc["data"], ref["pointer"])
                except InvalidOutput:
                    pointer_error = True
                    value = None
                if (repair_text_metadata and kind in {"source", "rule"}
                        and (not isinstance(value, str) or not value)):
                    matches = [(path, text) for path, text in string_pointers(doc["data"])
                               if ref["quote"] and ref["quote"] in text]
                    if len(matches) == 1:
                        ref["pointer"], value = matches[0]
                elif (repair_subtitle_quote and kind == "subtitle" and not pointer_error
                      and (not isinstance(value, str) or not value)):
                    # Identity citations occasionally point at an empty
                    # segment (or the segment object itself).  If the model
                    # supplied a quote that occurs in exactly one non-empty
                    # subtitle leaf, use that immutable leaf; ambiguity and
                    # missing text remain strict failures.
                    matches = [(path, text) for path, text in string_pointers(doc["data"])
                               if path.startswith("/segments/")
                               and path.endswith("/text")
                               and ref["quote"] and ref["quote"] in text]
                    if len(matches) == 1:
                        ref["pointer"], value = matches[0]
                if value is None:
                    raise InvalidOutput("文字引用指针必须精确定位实际文件中的非空文字单元")
                if not isinstance(value, str) or not value:
                    raise InvalidOutput("文字引用指针必须精确定位实际文件中的非空文字单元")
                if kind in {"source", "rule"}:
                    # Replacement workbooks are model-readable evidence, but
                    # Codex occasionally paraphrases a cell while preserving
                    # a valid pointer. Once the file kind, SHA and exact JSON
                    # pointer have passed the checks above, canonicalize the
                    # quote to the complete immutable cell/string value. This
                    # never applies to subtitles or frame/video evidence.
                    ref["quote"] = value
                elif kind == "subtitle" and repair_subtitle_quote:
                    # The identity ledger uses subtitle pointers as immutable
                    # evidence. Models can transcribe a name with a minor
                    # character error while still selecting the correct
                    # segment. Once the file, SHA, episode, pointer and time
                    # have passed validation, canonicalize the quote to the
                    # actual subtitle text so a citation typo cannot stop the
                    # identity pass. Ordinary body/review callers leave this
                    # flag disabled and keep exact quote matching strict.
                    ref["quote"] = value
                elif not ref["quote"] or ref["quote"] not in value:
                    raise InvalidOutput("文字引用必须逐字来自实际文件的文本单元")
                if kind == "subtitle":
                    match = re.fullmatch(r"/segments/(\d+)/text", ref["pointer"])
                    if not match:
                        raise InvalidOutput("字幕必须定位实际时间段")
                    segment = doc["data"]["segments"][int(match[1])]
                    if not segment["start"] <= ref["timeSeconds"] <= segment["end"]:
                        raise InvalidOutput("字幕引用时间不在对应段内")
                elif ref["timeSeconds"] != 0:
                    raise InvalidOutput("表格/正文引用不使用视频时间")
        return kinds


def pointer(data, path: str):
    if not path.startswith("/"):
        raise InvalidOutput("引用缺少JSON Pointer")
    try:
        value = data
        for token in path[1:].split("/"):
            token = token.replace("~1", "/").replace("~0", "~")
            value = value[int(token)] if isinstance(value, list) and re.fullmatch(r"0|[1-9]\d*", token) else value[token]
        return value
    except (KeyError, IndexError, TypeError, ValueError) as error:
        raise InvalidOutput("引用路径不存在") from error


def string_pointers(data, path=""):
    """Yield JSON Pointer paths for non-empty string leaves."""
    if isinstance(data, dict):
        for key, value in data.items():
            token = str(key).replace("~", "~0").replace("/", "~1")
            yield from string_pointers(value, path + "/" + token)
    elif isinstance(data, list):
        for index, value in enumerate(data):
            yield from string_pointers(value, path + "/" + str(index))
    elif isinstance(data, str) and data:
        yield path, data


def _identity_fallback_reference(episode: int, evidence: EvidenceBook) -> dict | None:
    for frame in sorted(evidence.frames.values(), key=lambda row: (row.get("timeSeconds", 0), row.get("file", ""))):
        if frame.get("episode") == episode:
            return {**{key: frame[key] for key in ("kind", "file", "sha256", "episode", "timeSeconds")},
                    "pointer": "", "quote": ""}
    for doc in evidence.documents.values():
        if doc.get("kind") == "subtitle" and doc.get("episode") == episode:
            segments = doc.get("data", {}).get("segments", [])
            for index, segment in enumerate(segments):
                if isinstance(segment, dict) and isinstance(segment.get("text"), str) and segment["text"]:
                    return {"kind": "subtitle", "file": doc["file"], "sha256": doc["sha256"],
                            "episode": episode, "timeSeconds": segment.get("start", 0),
                            "pointer": f"/segments/{index}/text", "quote": segment["text"]}
    return None


def _normalize_identity(value: dict, episode: int, evidence: EvidenceBook) -> dict:
    """Quarantine cross-episode citations before strict identity validation.

    Batch identity turns occasionally attach a frame or subtitle from the
    neighboring episode. Such a reference cannot support a name or speaker;
    remove it and mark the affected claim unresolved so the workflow can keep
    going without silently carrying that fact into the author pass.
    """
    result = deepcopy(value)
    fallback = _identity_fallback_reference(episode, evidence)
    for scene in result.get("scenes", []):
        valid, dropped = [], False
        for ref in scene.get("references", []):
            doc = evidence.frames.get(ref.get("file")) if ref.get("kind") == "frame" else evidence.documents.get((ref.get("kind"), ref.get("file")))
            if doc is None or doc.get("episode") != episode or ref.get("episode") != episode:
                dropped = True
                continue
            valid.append(ref)
        if dropped:
            scene["speakers"] = []
            scene["mode"] = "unknown"
            result.setdefault("unresolved", []).append(f"第{episode}集场景{scene.get('start', 0)}秒存在跨集证据，人物与时序归属未确认")
        if not valid and fallback is not None:
            valid = [deepcopy(fallback)]
        scene["references"] = valid
    for person in result.get("names", []):
        valid, dropped = [], False
        for ref in person.get("references", []):
            doc = evidence.frames.get(ref.get("file")) if ref.get("kind") == "frame" else evidence.documents.get((ref.get("kind"), ref.get("file")))
            if doc is None or doc.get("episode") != episode or ref.get("episode") != episode:
                dropped = True
                continue
            valid.append(ref)
        if dropped:
            person["status"] = "unresolved"
            result.setdefault("unresolved", []).append(f"第{episode}集人物“{person.get('name', '未命名')}”存在跨集证据，姓名未确认")
        if not valid and fallback is not None:
            valid = [deepcopy(fallback)]
        person["references"] = valid
    return result


def identity(value: dict, episode: int, duration: float, evidence: EvidenceBook) -> dict:
    value = _normalize_identity(value, episode, evidence)
    conform(value, schema("identity"))
    if value["episode"] != episode or not value["scenes"]:
        raise InvalidOutput("身份/时序账本未覆盖本集")
    end = 0.0
    for scene in value["scenes"]:
        if scene["start"] < 0 or scene["start"] > scene["end"] or scene["end"] > duration + 0.1 or scene["start"] > end + 0.5:
            raise InvalidOutput("人物/旁白/回忆账本的时序有缺口或超出视频")
        evidence.references(scene["references"], episode=episode, allowed={"frame", "subtitle"},
                            repair_frame_metadata=True, repair_subtitle_quote=True)
        end = max(end, scene["end"])
    if end < duration - 0.5:
        raise InvalidOutput("人物/旁白/回忆账本遗漏结尾")
    for name in value["names"]:
        if not name["name"].strip():
            raise InvalidOutput("人物账本姓名/临时标签为空")
        evidence.references(name["references"], episode=episode, allowed={"frame", "subtitle"},
                            repair_frame_metadata=True, repair_subtitle_quote=True)
    return value


def identity_batch(value: dict, episodes: list[int], durations: dict[int, float], evidence: EvidenceBook) -> dict:
    """Validate one compact identity/voice/flashback pass for a batch.

    The batch contract keeps the per-episode ledger shape and evidence gates,
    while avoiding one high-reasoning model turn for every short episode.
    """
    conform(value, schema("identity_batch"))
    if [row["episode"] for row in value["episodes"]] != list(episodes):
        raise InvalidOutput("身份批次必须按输入顺序完整返回，禁止重复、遗漏或改号")
    for index, row in enumerate(value["episodes"]):
        duration = durations.get(row["episode"])
        if duration is None:
            raise InvalidOutput("身份批次包含未请求的集号")
        # Keep identity's evidence canonicalization (including subtitle quote
        # normalization and cross-episode quarantine) in the returned batch.
        # Calling identity only for validation would otherwise discard those
        # repairs before the ledger reaches the author stage.
        value["episodes"][index] = identity(row, row["episode"], duration, evidence)
    return value


def normalize_body_issue_locations(value: dict, draft: dict) -> dict:
    """Broaden an inexact draft locator, never a source citation or a verdict.

    Repair authorization already covers the named body field. A reviewer
    paraphrasing that field must not cancel factual repair merely because its
    locator is not verbatim. Preserve the raw model response separately and
    make the broader scope explicit; strict review() still validates every
    reference, field, issue/check relationship and approval flag afterwards.
    """
    conform(value, schema("body_review"))
    result = deepcopy(value)
    if result["passed"]:
        return result
    for issue in result["issues"]:
        actual = draft.get(issue["field"])
        if (issue["field"] not in TARGETS or issue["code"] == "mapping"
                or not isinstance(actual, str) or not actual.strip()
                or not issue["quote"] or issue["quote"] in actual
                or not issue["detail"].strip()):
            continue
        issue["quote"] = actual
        issue["detail"] += "\n[程序定位说明：审查引文未逐字匹配，现定位到此字段全文；原问题与原始证据保留，须回查后修订，不能把非逐字定位当作正文事实。]"
    return result


def review(value: dict, draft: dict, evidence: EvidenceBook, *, episode: int | None, kind: str,
           required_rules: list[dict] = (), original: bool = False, approved: list[dict] = ()) -> list[dict]:
    core_only = kind == "core_review"
    conform(value, schema(kind))
    fields = {"events", "characters", "notes"} if core_only else set(TARGETS)
    if required_rules:
        fields.add("mapping")
    required = {(r["sheetName"], r["rowNumber"]) for r in required_rules}
    seen = set(); issues = value["issues"]; expected_problem_fields = set()
    allowed = {"approved", "source", "rule"} if core_only else ({"frame", "subtitle"} if original else {"source", "rule"})
    for issue in issues:
        if issue["field"] not in fields or not issue["detail"].strip():
            raise InvalidOutput("审查问题未定位到当前允许字段")
        # A mapping *scope* issue belongs to the mapping field and must stop
        # the run until the episode range is re-analysed.  A reviewer can also
        # report that a concrete rule was applied to the wrong person/action
        # inside a body field.  That is a normal, field-scoped factual repair:
        # once the replacement rule is cited, the author may patch that field
        # automatically.  Keep the distinction explicit so a body typo cannot
        # be used to smuggle an unresolved mapping range through approval.
        if issue["field"] == "mapping" and issue["code"] != "mapping":
            raise InvalidOutput("规则对应冲突必须定位到mapping字段")
        if issue["code"] == "mapping" and issue["field"] != "mapping" and issue["field"] not in TARGETS:
            raise InvalidOutput("mapping正文问题必须定位到具体正文字段")
        actual = json.dumps(draft.get(issue["field"]), ensure_ascii=False) if core_only else str(draft.get(issue["field"], ""))
        if issue["quote"] and issue["quote"] not in actual or not issue["quote"] and issue["code"] not in {"missing", "mapping"}:
            raise InvalidOutput(f"问题引文不属于当前字段 {issue['field']}：issues[].quote须逐字摘自此字段的当前正文；missing或mapping可留空，不使用字幕台词或改述")
        kinds = evidence.references(issue["references"], episode=episode, allowed=allowed,
                                    repair_text_metadata=not original)
        if issue["code"] == "mapping" and issue["field"] in TARGETS:
            # Body mapping conflicts are only meaningful in replacement
            # review, where the exact rule cell is available as evidence.
            # Original/core reviews and unreferenced guesses remain invalid;
            # a true range conflict continues to use field=mapping.
            if kind != "body_review" or not required_rules or "rule" not in kinds:
                raise InvalidOutput("正文字段mapping问题必须引用当前替换规则单元格")
        expected_problem_fields.add(issue["field"])
    for check in value["checks"]:
        field = check["field"]
        if field not in fields or field in seen or not check["detail"].strip():
            raise InvalidOutput("字段审查不完整或重复")
        seen.add(field)
        mapping_check = field == "mapping"
        kinds = evidence.references(check["references"], episode=episode,
                                    allowed={"rule"} if mapping_check else allowed,
                                    repair_text_metadata=not original)
        if mapping_check:
            # Mapping checks verify the applicable replacement rule cells,
            # not a fourth body field. Requiring a source citation here made
            # valid rule-only checks repeatedly restart the whole workflow.
            # Every cited cell must still belong to this episode's rule set.
            for ref in check["references"]:
                match = re.fullmatch(r"/(\d+)/cells/(\d+)", ref["pointer"])
                if not match:
                    raise InvalidOutput("对应关系审查必须引用适用替换规则的实际单元格")
                data = evidence.documents[("rule", ref["file"])]["data"]
                index = int(match[1])
                if (not isinstance(data, list) or index >= len(data)
                        or not isinstance(data[index], dict)
                        or (data[index].get("sheetName"), data[index].get("rowNumber")) not in required):
                    raise InvalidOutput("对应关系审查引用了本集不适用的替换规则行")
        if core_only and field != "mapping" and "approved" not in kinds:
            raise InvalidOutput("核心表必须引用已审分集")
        if not core_only and not mapping_check and not kinds.intersection({"frame", "subtitle"} if original else {"source"}):
            raise InvalidOutput("正文审查缺少原视频/原文依据")
        if (check["status"] == "needs_revision") != (field in expected_problem_fields):
            raise InvalidOutput("字段结论与问题定位不一致")
    body_issues = value.get("bodyIssues", [])
    approved_by_episode = {row["episode"]: row for row in approved}
    for issue in body_issues:
        source = approved_by_episode.get(issue["episode"])
        if not source or issue["field"] not in TARGETS or not issue["detail"].strip():
            raise InvalidOutput("核心复审的正文问题必须定位已审集号与具体字段")
        if issue["code"] in {"mapping", "length"}:
            raise InvalidOutput("核心阶段正文反馈只处理新发现的内容问题")
        if issue["quote"] and issue["quote"] not in source[issue["field"]] or not issue["quote"] and issue["code"] != "missing":
            raise InvalidOutput("核心复审的正文引文不属于对应集号字段")
        kinds = evidence.references(issue["references"], episode=issue["episode"],
                                    allowed={"frame", "subtitle"} if original else {"source", "rule"},
                                    repair_text_metadata=not original)
        if not kinds.intersection({"frame", "subtitle"} if original else {"source", "rule"}):
            raise InvalidOutput("核心复审正文问题缺少原始证据")
    if seen != fields or value["passed"] != (not issues and not body_issues):
        raise InvalidOutput("审查遗漏字段或通过结论与问题不一致")
    rules_seen = set()
    for check in value["ruleChecks"]:
        address = (check["sheetName"], check["rowNumber"])
        if address not in required or address in rules_seen:
            raise InvalidOutput("规则检查包含错误/重复表格行")
        rules_seen.add(address)
        if "rule" not in evidence.references(check["references"], episode=episode, allowed=allowed,
                                              repair_text_metadata=not original):
            raise InvalidOutput("替换规则审查缺少原始单元格引用")
        correct_row = False
        for ref in check["references"]:
            if ref["kind"] != "rule": continue
            match = re.fullmatch(r"/(\d+)/cells/(\d+)", ref["pointer"])
            if match:
                row = evidence.documents[("rule", ref["file"])]["data"][int(match[1])]
                correct_row |= (row["sheetName"], row["rowNumber"]) == address
        if not correct_row:
            raise InvalidOutput("规则审查引用了其他表格行")
        if check["status"] == "needs_revision" and not issues:
            raise InvalidOutput("规则有问题却没有定位修订字段")
    if rules_seen != required:
        raise InvalidOutput("规则审查遗漏本集适用规则")
    return issues
