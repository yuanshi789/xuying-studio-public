"""Compact model citations with lossless, fail-closed canonical restoration.

Body reviews and identity batches use this wire format. Canonical results still
use validation.REFERENCE and must pass their existing validators after decoding.
No top-level validation/media_tools imports: media tools may import evidence_id
locally when returning newly collected evidence to the model.
"""
from __future__ import annotations

from copy import deepcopy
from decimal import Decimal
import hashlib
import json
import math
from pathlib import Path
import re


SHA_PREFIX_LENGTH = 16
MAX_REFERENCES = 2
SUBTITLE_SOURCE_NOTICE = (
    "\n字幕索引的source标明文字来源：asr是语音转写，null或缺失表示来源未说明。"
    "文件指纹、集号和时间绑定通过核验只证明引用来自该文件，不证明文字识别或发话归属正确。"
    "ASR文字仅供对白措辞候选和时间定位，不能单凭转写确认专名汉字或画面发话人；"
    "姓名、被提及者、发话者及推断主体须结合原图分别核对，邻句不能默认属于同一人。"
)
ID_RULES = (
    "画面id=frame:<集号>:<实际文件SHA256前16位>:<timeSeconds的精确十进制秒>；"
    "时间不四舍五入，不使用科学计数法，去掉小数末尾的0和多余小数点（14.320→14.32，0.0→0）。"
    "字幕id=subtitle:<集号>:<实际字幕文件内容SHA256前16位>:<原始segments数组索引>；"
    "索引从0开始，不使用筛选后的位置，也不用字幕文件名中的hash。"
    "每项判断引用1至2项最直接的实际证据。references只输出{id}，"
    "程序按所选编号填入该原始字幕段的完整引文，画面引文为空；不输出quote或重抄元数据。补证id遵循同一规则。"
)


class CompactEvidenceError(ValueError):
    pass


def _episode(record):
    episode = record.get("episode")
    if type(episode) is not int or episode < 1:
        raise CompactEvidenceError("证据集号无效")
    return episode


def _sha(record):
    sha = record.get("sha256")
    if not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{64}", sha):
        raise CompactEvidenceError("证据缺少有效的完整SHA256")
    return sha


def _seconds(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise CompactEvidenceError("证据时间必须是非负有限数")
    decimal = Decimal(str(value))
    if decimal == 0:
        return "0"
    exact = format(decimal, "f")
    return exact.rstrip("0").rstrip(".") if "." in exact else exact


def evidence_id(record: dict, segment_index: int | None = None) -> str:
    """Return the deterministic ID from actual tool metadata, never filenames."""
    episode, sha = _episode(record), _sha(record)
    kind = record.get("kind")
    if kind == "frame":
        if segment_index is not None:
            raise CompactEvidenceError("画面引用不使用字幕索引")
        return f"frame:{episode}:{sha[:SHA_PREFIX_LENGTH]}:{_seconds(record.get('timeSeconds'))}"
    if kind == "subtitle":
        if type(segment_index) is not int or segment_index < 0:
            raise CompactEvidenceError("字幕引用必须使用非负的原始段索引")
        return f"subtitle:{episode}:{sha[:SHA_PREFIX_LENGTH]}:{segment_index}"
    raise CompactEvidenceError("短引用仅支持原画面和字幕")


def body_review_schema() -> dict:
    """Copy the production schema, changing only its citation wire format."""
    import validation as v

    schema = deepcopy(v.schema("body_review"))
    short = v.obj({"id": v.TEXT})

    # Original-video reviews normally have no rule checks. Keep their wire
    # shape consistent; validation.review still rejects unauthorized rules.
    for section in ("checks", "issues", "ruleChecks"):
        properties = schema["properties"][section]["items"]["properties"]
        properties["references"] = {"type": "array", "items": deepcopy(short),
                                     "minItems": 1, "maxItems": MAX_REFERENCES}
    return schema


def identity_batch_schema() -> dict:
    """Keep every identity field and gate, changing only citation transport."""
    import validation as v

    schema = deepcopy(v.schema("identity_batch"))
    row = schema["properties"]["episodes"]["items"]["properties"]
    for section in ("names", "scenes"):
        row[section]["items"]["properties"]["references"] = {
            "type": "array", "items": v.obj({"id": v.TEXT}), "minItems": 1, "maxItems": 12}
    return schema


class CompactEvidence:
    """A turn-scoped registry of immutable evidence for exactly one episode.

    refresh accepts supplementary real media but never deletes or rebinds an
    existing ID/path. Call refresh with the full updated EvidenceBook just
    before decode_review, then pass the canonical result to validation.review.
    """

    def __init__(self, book, *, episode: int):
        self.episode = _episode({"episode": episode})
        self._references = {}
        self._sources = {}
        self._index = []
        self.refresh(book)

    def refresh(self, book):
        references, sources, rows, prefixes = {}, {}, [], {}
        documents = list(book.frames.values()) + [doc for doc in book.documents.values() if doc.get("kind") == "subtitle"]
        for doc in documents:
            if doc.get("episode") != self.episode:
                continue
            kind, sha = doc.get("kind"), _sha(doc)
            if kind not in {"frame", "subtitle"}:
                raise CompactEvidenceError("原始证据类型无效")
            file = doc.get("file")
            if not isinstance(file, str) or not file:
                raise CompactEvidenceError("证据缺少实际文件")
            try:
                path = Path(file)
                raw = path.read_bytes()
            except (OSError, ValueError) as error:
                raise CompactEvidenceError("证据文件不存在或不可读") from error
            if hashlib.sha256(raw).hexdigest() != sha:
                raise CompactEvidenceError("证据文件SHA已改变")
            prefix_key = (kind, self.episode, sha[:SHA_PREFIX_LENGTH])
            if prefix_key in prefixes and prefixes[prefix_key] != sha:
                raise CompactEvidenceError("证据SHA短前缀碰撞，不能选择其中一个")
            prefixes[prefix_key] = sha
            source_key = (kind, file)
            signature = {"kind": kind, "file": file, "sha256": sha, "episode": self.episode,
                         "videoSha256": doc.get("videoSha256")}
            base = {"kind": kind, "file": file, "sha256": sha, "episode": self.episode}

            def register(identifier, reference, text, row):
                value = {"reference": reference, "text": text}
                if identifier in references and references[identifier] != value:
                    raise CompactEvidenceError("短引用ID对应多个实际文件，存在歧义")
                if identifier not in references:
                    rows.append(row)
                references[identifier] = value

            if kind == "frame":
                identifier = evidence_id(doc)
                signature["timeSeconds"] = doc["timeSeconds"]
                canonical = {**base, "timeSeconds": doc["timeSeconds"], "pointer": "", "quote": ""}
                register(identifier, canonical, None,
                         {"id": identifier, "kind": kind, "episode": self.episode, "timeSeconds": doc["timeSeconds"]})
            else:
                try:
                    actual = json.loads(raw)
                except (ValueError, UnicodeError) as error:
                    raise CompactEvidenceError("字幕文件不是有效JSON") from error
                if actual != doc.get("data") or not isinstance(actual, dict) or not isinstance(actual.get("segments"), list):
                    raise CompactEvidenceError("字幕索引与实际文件内容不一致")
                for index, segment in enumerate(actual["segments"]):
                    if not isinstance(segment, dict) or not isinstance(segment.get("text"), str):
                        raise CompactEvidenceError("字幕时间段或文本无效")
                    start, end, text = segment.get("start"), segment.get("end"), segment["text"]
                    _seconds(start); _seconds(end)
                    if end < start:
                        raise CompactEvidenceError("字幕时间段结束早于开始")
                    if not text.strip():
                        continue
                    identifier = evidence_id(doc, index)
                    canonical = {**base, "timeSeconds": start, "pointer": f"/segments/{index}/text", "quote": ""}
                    register(identifier, canonical, text,
                             {"id": identifier, "kind": kind, "source": actual.get("source"),
                              "episode": self.episode, "segmentIndex": index,
                              "start": start, "end": end, "text": text})
            if source_key in sources and sources[source_key] != signature:
                raise CompactEvidenceError("同一证据文件的身份元数据冲突")
            sources[source_key] = signature
        for key, saved in self._sources.items():
            if sources.get(key) != saved:
                raise CompactEvidenceError("已有证据文件缺失或绑定已改变")
        for identifier, saved in self._references.items():
            if references.get(identifier) != saved:
                raise CompactEvidenceError("已有短引用ID缺失或绑定已改变")
        # Publish atomically only after every old and new record validates.
        self._references, self._sources = references, sources
        self._index = sorted(rows, key=lambda row: (row["kind"], row.get("timeSeconds", row.get("start", 0)), row["id"]))
        return self

    def index(self) -> list[dict]:
        """Original text and stable IDs, without repeated absolute paths/SHA."""
        return deepcopy(self._index)

    def decode_references(self, short_refs: list[dict]) -> list[dict]:
        """Restore references without changing the claim or its source choice."""
        import validation as v

        v.conform(short_refs, v.arr(v.obj({"id": v.TEXT})))
        if not short_refs:
            raise CompactEvidenceError("身份或审查判断必须引用真实证据")
        canonical = []
        for short in short_refs:
            saved = self._references.get(short["id"])
            if saved is None:
                raise CompactEvidenceError("短引用ID不存在、属于其他集或未被登记")
            reference = saved["reference"]
            quote = "" if reference["kind"] == "frame" else saved["text"]
            canonical.append({**reference, "quote": quote})
        return canonical

    def decode_review(self, wire: dict) -> dict:
        """Resolve selected IDs to exact source text; never guess or repair IDs."""
        import validation as v

        v.conform(wire, body_review_schema())
        result = deepcopy(wire)
        for section in ("checks", "issues", "ruleChecks"):
            for item in result[section]:
                short_refs = item["references"]
                # The existing lightweight conform() ignores array limits.
                # Enforce these here as well as in the model output schema.
                if not 1 <= len(short_refs) <= MAX_REFERENCES:
                    raise CompactEvidenceError("每项判断的短引用必须为1至2项")
                item["references"] = self.decode_references(short_refs)
        v.conform(result, v.schema("body_review"))
        return result


class CompactIdentityEvidence:
    """Separate immutable registries prevent citations crossing batch episodes."""

    def __init__(self, book, *, episodes: list[int]):
        self.episodes = [_episode({"episode": number}) for number in episodes]
        if not self.episodes or len(set(self.episodes)) != len(self.episodes):
            raise CompactEvidenceError("身份批次集号为空或重复")
        self.registries = {number: CompactEvidence(book, episode=number) for number in self.episodes}

    def refresh(self, book):
        # Publish all episode refreshes atomically. A rejected supplement must
        # not replace even part of the registry used by the previous turn.
        refreshed = deepcopy(self.registries)
        for registry in refreshed.values():
            registry.refresh(book)
        self.registries = refreshed
        return self

    def decode_batch(self, wire: dict) -> dict:
        import validation as v

        v.conform(wire, identity_batch_schema())
        if [row["episode"] for row in wire["episodes"]] != self.episodes:
            raise CompactEvidenceError("身份批次必须按输入顺序完整返回，禁止重复、遗漏或改号")
        result = deepcopy(wire)
        for row in result["episodes"]:
            registry = self.registries[row["episode"]]
            for section in ("names", "scenes"):
                for claim in row[section]:
                    claim["references"] = registry.decode_references(claim["references"])
        v.conform(result, v.schema("identity_batch"))
        return result
