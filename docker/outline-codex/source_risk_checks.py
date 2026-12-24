"""Bounded original-media risk checks inside the single source supplement.

The model declares and decides risks. This module checks closed IDs, allowed
fields, media windows, and real frame/ASR bytes only. It never infers plot
facts from keywords, marks model evidence as original media, or runs a model.
"""
from __future__ import annotations

from copy import deepcopy
import json
import math
from pathlib import Path

from compact_evidence import evidence_id

import native_video_evidence as native
import timed_native_evidence as timed
import validation as v

PROFILE = "bounded-original-media-risk-check-v1"
MAX_CHECKS = 3
KINDS = ("name", "death", "harm", "cause", "bilingual")
PERSON_FIELDS = ("name", "nameStatus", "nameEvidence", "aliases")
EVENT_FIELDS = ("action", "cause", "result", "subjects", "speakerId", "mode")
SOURCE_STATUSES = ("needs_check", "uncertain")
ANSWER_STATUSES = ("confirmed", "corrected", "unresolved")
NOTICE = ("程序仅校验闭合编号、授权字段、窗口与真实媒体引用；风险由模型判断。"
          "抽样检查不等于全片事实准确，未覆盖的高风险事实不能据此宣称已核验。")


class RiskError(v.InvalidOutput):
    """A source-bound risk check failed; factual failures are not retries."""
    recovery_category = "source_fact_or_media"


def _need(condition, message):
    if not condition:
        raise RiskError(message)


def _index(rows, label):
    _need(isinstance(rows, list), label + "须为数组")
    result = {}
    for row in rows:
        _need(isinstance(row, dict) and isinstance(row.get("id"), str)
              and row["id"].strip() and row["id"] not in result, label + "编号为空或重复")
        result[row["id"]] = row
    return result


def _window(row, video):
    _need(all(type(row.get(key)) in (int, float) and math.isfinite(row[key]) for key in ("start", "end"))
          and 0 <= row["start"] <= row["end"] <= video["durationSeconds"]
          and row["start"] < video["durationSeconds"], "风险窗口不在同一原视频媒体时段内")


def source_refs_schema():
    """ID-only wire references are decoded from verified actual call receipts."""
    return v.obj({"frameIds": v.arr(v.TEXT), "subtitleIds": v.arr(v.TEXT)})







def risk_checks_schema(video):
    position = {"type": "number", "minimum": 0, "maximum": video["durationSeconds"]}
    result = v.arr(v.obj({
        "id": v.TEXT, "kind": {"type": "string", "enum": list(KINDS)},
        "targetKind": {"type": "string", "enum": ["person", "event"]}, "targetId": v.TEXT,
        "start": position, "end": position,
        "fields": {**v.arr({"type": "string", "enum": list(PERSON_FIELDS + EVENT_FIELDS)}), "minItems": 1},
        "sourceRefs": source_refs_schema(),
        "status": {"type": "string", "enum": list(SOURCE_STATUSES)},
    }))
    result.update(maxItems=MAX_CHECKS, description=(
        "从本集来源中自选至多3项最高风险的姓名、死亡、伤害、因果或双语事实。"
        "每项只绑定本集人物/事件及需核字段、真实原视频时间窗口，供唯一补证复看。"
        "frameIds来自frameIndex，subtitleIds来自subtitleIndex；看不到可靠来源时可为空，不猜ID。"
        "首读不能自行将风险标为通过；未列出风险不等于全片无风险。"))
    return result



def with_risk_schema(base, video):
    result = deepcopy(base)
    _need(result.get("type") == "object" and isinstance(result.get("properties"), dict), "风险扩展须接对象schema")
    _need("riskChecks" not in result["properties"], "riskChecks不能重复接入")
    result["properties"]["riskChecks"] = risk_checks_schema(video)
    result["required"] = list(result.get("required", [])) + ["riskChecks"]
    return result


def split_raw(raw):
    _need(isinstance(raw, dict) and "riskChecks" in raw, "首读缺少typed riskChecks目录")
    facts = deepcopy(raw)
    checks = facts.pop("riskChecks")
    return facts, checks


def _media_index(call, video):
    """Verify real bytes and derive ASR IDs from original file SHA/index."""
    native.validate_call(call, video)
    frames = {}
    for row in call["sourceFrames"]:
        expected = evidence_id({"kind": "frame", "episode": row["episode"],
            "sha256": row["sourceFrameSHA256"], "timeSeconds": row["timeSeconds"]})
        _need(row["id"] == expected, "风险画面ID不属于真实原帧SHA/时间")
        frames[row["id"]] = deepcopy(row)
    delivered = call.get("subtitleSegments")
    _need(isinstance(delivered, list) and len(delivered) == call["subtitleCount"]
          and v.digest(delivered) == call["subtitleMaterialSHA256"], "风险ASR段未绑定真实传输材料SHA")
    segments = _index(delivered, "实际传输ASR段")
    original = {}
    for source in call["subtitleSources"]:
        payload = json.loads(Path(source["path"]).read_bytes())
        record = {"kind": "subtitle", "episode": source["episode"], "sha256": source["sha256"]}
        for index, segment in enumerate(payload["segments"]):
            identifier = evidence_id(record, segment_index=index)
            original[identifier] = {"id": identifier, "start": segment["start"], "end": segment["end"],
                "text": segment["text"], "file": source["path"], "fileSHA256": source["sha256"],
                "segmentIndex": index, "videoSHA256": source["videoSHA256"], "episode": source["episode"],
                "profile": deepcopy(source["profile"])}
    for identifier, segment in segments.items():
        source = original.get(identifier)
        _need(source is not None and all(segment.get(key) == source[key] for key in ("start", "end", "text")),
              "风险ASR编号、原话或时段与真实原文件不同")
    return {"frames": frames, "subtitles": {key: original[key] for key in segments}}



def decode_refs(refs, media, window, *, require_frame=False):
    v.conform(refs, source_refs_schema())
    result = {"frames": [], "asrSegments": []}
    for wire_key, media_key, receipt_key in (("frameIds", "frames", "frames"),
                                             ("subtitleIds", "subtitles", "asrSegments")):
        identifiers = refs[wire_key]
        _need(all(identifier.strip() for identifier in identifiers)
              and len(identifiers) == len(set(identifiers)), "风险来源ID为空或重复")
        for identifier in identifiers:
            row = media[media_key].get(identifier)
            _need(row is not None, "风险来源ID未属于本次真实媒体调用：" + identifier)
            start = row["timeSeconds"] if media_key == "frames" else row["start"]
            end = start if media_key == "frames" else row["end"]
            _need(window["start"] <= start <= end <= window["end"], "风险来源不在指定抽样窗口")
            result[receipt_key].append(deepcopy(row))
    _need(not require_frame or bool(result["frames"]), "风险完成必须引用本次补证真实原画面，不能仅模型evidence或ASR自证")
    return result



def _targets(facts):
    return {"person": _index(facts["persons"], "人物"), "event": _index(facts["events"], "事件")}


def prepare(raw, video, source_call):
    """Build separate risk contracts/issues without changing source facts."""
    facts, checks = split_raw(raw)
    v.conform(checks, risk_checks_schema(video))
    _need(len(checks) <= MAX_CHECKS, "高风险抽样目录超过授权预算")
    native.video_binding(video)
    _need(source_call.get("resultSHA256") == v.digest(raw), "风险首读目录未绑定实际完整模型结果")
    targets, media = _targets(facts), _media_index(source_call, video)
    seen, issues, inventory = set(), [], []
    for check in checks:
        _window(check, video)
        _need(check["id"].strip() and check["id"] not in seen, "风险编号为空或重复")
        seen.add(check["id"])
        kind, identifier = check["targetKind"], check["targetId"]
        _need(identifier in targets[kind], "风险目标不属于本集闭合人物/事件集合")
        allowed = PERSON_FIELDS if kind == "person" else EVENT_FIELDS
        fields = check["fields"]
        _need(bool(fields) and len(fields) == len(set(fields)) and set(fields) <= set(allowed), "风险字段与目标类型不闭合")
        _need((check["kind"] == "name") == (kind == "person"), "姓名风险须绑定人物，其余风险须绑定事件")
        refs = decode_refs(check["sourceRefs"], media, check)
        target = targets[kind][identifier]
        inventory.append({**deepcopy(check), "before": {field: deepcopy(target[field]) for field in fields},
                          "primaryMediaReferences": refs})
        issues.append({"id": check["id"], "targetKind": kind, "targetId": identifier,
            "field": "risk_source_check", "reason": "原片高风险定点抽样：" + check["kind"],
            "start": check["start"], "end": check["end"], "blocking": True,
            "metadata": {"riskKind": check["kind"], "correctableFields": deepcopy(fields)}})
    contract = {"profile": PROFILE, "episode": video["episode"], "video": native.video_binding(video),
        "fullRawSha256": v.digest(raw), "factsSha256": v.digest(facts), "riskSetSha256": v.digest(checks),
        "primaryCallId": source_call["callId"], "checks": inventory}
    contract["sha256"] = v.digest(contract)
    receipt = _receipt(contract, [], program_pass=not checks)
    return {"contract": contract, "issues": issues, "receipt": receipt}



def _verify_contract(contract, video, before):
    _need(isinstance(contract, dict) and contract.get("profile") == PROFILE
          and contract.get("sha256") == v.digest({key: value for key, value in contract.items() if key != "sha256"})
          and contract.get("episode") == video["episode"] and contract.get("video") == native.video_binding(video)
          and contract.get("factsSha256") == v.digest(before), "风险合同、原事实或原视频绑定发生变化")
    checks = [{key: value for key, value in row.items() if key not in {"before", "primaryMediaReferences"}}
              for row in contract["checks"]]
    _need(v.digest(checks) == contract["riskSetSha256"], "风险目录哈希与首读目录不同")
    _need(v.digest({**before, "riskChecks": checks}) == contract["fullRawSha256"], "风险完整首读哈希与原事实/目录不同")
    v.conform(checks, risk_checks_schema(video))


def answers_schema(contract):
    properties = {}
    for check in contract["checks"]:
        types = {"name": v.TEXT, "nameStatus": {"type": "string", "enum": ["visible_spelling", "spoken_only", "unknown"]},
                 "nameEvidence": v.TEXT, "aliases": v.arr(v.TEXT), "action": v.TEXT, "cause": v.TEXT,
                 "result": v.TEXT, "subjects": v.arr(v.TEXT), "speakerId": v.TEXT,
                 "mode": {"type": "string", "enum": list(timed.MODES)}}
        changes = v.obj({field: deepcopy(types[field]) for field in check["fields"]})
        changes["required"] = []
        properties[check["id"]] = v.obj({"status": {"type": "string", "enum": list(ANSWER_STATUSES)},
            "changes": changes, "sourceRefs": source_refs_schema(),
            "newEvidence": v.arr(timed.evidence_schema(contract["video"], start=check["start"], end=check["end"])),
            "notes": v.arr(v.TEXT)})
    return v.obj(properties)


def patch_prompt(contract):
    return ("在本次唯一source补证中同时回答riskAnswers，不新增审校回合。"
        "逐项复看风险指定窗口原画面与ASR，confirmed表示原字段保留且changes={}；"
        "corrected只在changes返回该风险授权字段的精确值；unresolved保留changes={}并阻止正文。"
        "sourceRefs只引用本次frameIndex/subtitleIndex的实际ID，不能用模型evidence自证。"
        "newEvidence只填本次真实新观察，使用新ID和风险窗口，原行与原话不得改写；confirmed可以为空。"
        "姓名纠正的新依据用subtitle或visual（姓名牌原字在observation），语音不得冒充可见字形。"
        "已确认/纠正每项至少引用一幅本次窗口原画面；姓名原字以本集字幕/附着本人姓名牌为先，ASR同音不能证明字形。"
        "不能改人物/事件ID、场景编号、时间拓扑、引用拓扑或原话。notes简短说明。"
        "抽样不是全片事实批准；发现证据仍不足就明确unresolved。\n风险合同："
        + json.dumps({"profile": PROFILE, "fullRawSha256": contract["fullRawSha256"],
            "riskSetSha256": contract["riskSetSha256"], "checks": contract["checks"]},
            ensure_ascii=False, separators=(",", ":")))



def _validate_fields(target, target_kind, people):
    if target_kind == "person":
        _need(target["nameStatus"] != "unknown" or not target["name"], "风险补丁未知姓名必须为空")
        _need(target["nameStatus"] == "unknown" or target["name"].strip() and target["nameEvidence"].strip(),
              "风险补丁姓名缺原文依据")
        _need(target["nameStatus"] != "visible_spelling" or target["name"] in target["nameEvidence"],
              "风险补丁姓名原字未在所记录依据内")
        _need(all(alias.strip() for alias in target["aliases"]), "风险补丁别名有空项")
    else:
        _need(target["action"].strip() and len(target["subjects"]) == len(set(target["subjects"]))
              and set(target["subjects"]) <= set(people)
              and (not target["speakerId"] or target["speakerId"] in people), "风险补丁事件行动或参与者不闭合")


def _new_proofs(answer, check, decoded, result, known, *, corrected):
    """Append explicitly observed rows without replacing originals or topology."""
    people, scenes = _index(result["persons"], "人物"), _index(result["scenes"], "场景")
    ids, target = [], _targets(result)[check["targetKind"]][check["targetId"]]
    _need(len({proof["id"] for proof in answer["newEvidence"]}) == len(answer["newEvidence"]), "风险新证据ID重复")
    for proof in answer["newEvidence"]:
        _need(proof["id"].strip() and proof["id"] not in known, "风险新证据不能覆盖已有原行/原话")
        timed.validate_evidence(proof, {"durationSeconds": check["end"]}, people, scenes)
        _need(check["start"] <= proof["start"] <= proof["end"] <= check["end"], "风险新证据超出授权窗口")
        if proof["kind"] == "speech":
            _need(any(segment["start"] <= proof["end"] and segment["end"] >= proof["start"]
                      and proof["text"] in segment["text"] for segment in decoded["asrSegments"]),
                  "风险原声证据没有真实引用ASR原句/时段支持")
        else:
            _need(any(proof["start"] <= frame["timeSeconds"] <= proof["end"] for frame in decoded["frames"]),
                  "风险字幕/画面观察没有同段真实原帧引用")
        if check["targetKind"] == "event":
            _need(proof["sceneId"] == target["sceneId"] and proof["start"] <= target["end"]
                  and proof["end"] >= target["start"], "风险新事件证据须属于同场景且与目标事件时间相交")
            target["evidenceIds"].append(proof["id"])
        else:
            _need(check["targetId"] in proof["personIds"], "风险姓名新证据未绑定目标人物")
        known[proof["id"]] = deepcopy(proof)
        result["evidence"].append(deepcopy(proof))
        ids.append(proof["id"])
    if corrected and not ids:
        refs = target["evidenceIds"] if check["targetKind"] == "event" else [
            proof["id"] for proof in result["evidence"] if check["targetId"] in proof["personIds"]]
        _need(any(identifier in known and check["start"] <= known[identifier]["start"]
                  <= known[identifier]["end"] <= check["end"] for identifier in refs),
              "风险修正缺少本窗口新证据或已登记来源依据")
    return ids



def _receipt(contract, records, *, program_pass):
    return {"profile": PROFILE, "episode": contract["episode"], "contractSha256": contract["sha256"],
        "fullRawSha256": contract["fullRawSha256"], "riskSetSha256": contract["riskSetSha256"],
        "declaredRiskCount": len(contract["checks"]), "declaredRisks": deepcopy(contract["checks"]),
        "checks": deepcopy(records), "sampleRanges": [{"riskId": row["id"], "start": row["start"], "end": row["end"]}
            for row in contract["checks"]], "programPass": program_pass, "factPass": False,
        "samplePerformed": bool(records), "completeVideoRead": False,
        "coverage": "bounded-declared-risk-sample-only" if contract["checks"] else "no-declared-risk-sample",
        "modelReviewPerformed": False, "sourceSupplementOnly": True, "additionalModelCalls": 0,
        "notice": NOTICE}



def merge(before, after, contract, answers, video, supplement_call=None, *, supplement_raw=None):
    """Apply only declared field changes, preserving all original source rows."""
    _verify_contract(contract, video, before)
    v.conform(answers, answers_schema(contract))
    _need(after.get("episode") == video["episode"], "风险补丁集号不同")
    if not contract["checks"]:
        return {"facts": deepcopy(after), "receipt": _receipt(contract, [], program_pass=True)}
    _need(isinstance(supplement_call, dict), "风险抽样缺真实同次source补证调用")
    _need(isinstance(supplement_raw, dict) and supplement_raw.get("riskAnswers") == answers
          and supplement_call.get("resultSHA256") == v.digest(supplement_raw),
          "风险抽样答案未绑定实际完整source补证结果")
    media = _media_index(supplement_call, video)
    result, records, unresolved, updates = deepcopy(after), [], [], {}
    original, targets = _targets(before), _targets(result)
    known = _index(result["evidence"], "已有来源证据")
    for kind in ("person", "event"):
        _need(set(original[kind]) == set(targets[kind]), "风险补证不能增删人物或事件ID拓扑")
    for check in contract["checks"]:
        answer = answers[check["id"]]
        changes, status = answer["changes"], answer["status"]
        _need(all(note.strip() for note in answer["notes"]), "风险抽样备注有空项")
        _need((status == "corrected") == bool(changes), "仅corrected可携带风险字段修改，且必须非空")
        decoded = decode_refs(answer["sourceRefs"], media, check, require_frame=status != "unresolved")
        _need(status != "unresolved" or not answer["newEvidence"], "未解决风险不能注入事实新证据")
        kind, identifier = check["targetKind"], check["targetId"]
        target, original_target = targets[kind][identifier], original[kind][identifier]
        _need(status != "corrected" or any(original_target[field] != value for field, value in changes.items()),
              "风险corrected须有实际原字段变化，不能把原值重复写回冒充纠错")
        before_values = {field: deepcopy(target[field]) for field in check["fields"]}
        for field, value in changes.items():
            key = (kind, identifier, field)
            _need(key not in updates or updates[key] == value, "同目标风险字段的模型修改存在事实冲突")
            _need(target[field] == original_target[field] or target[field] == value,
                  "风险修改与同次普通来源补丁的授权值存在事实冲突")
            updates[key] = deepcopy(value)
            target[field] = deepcopy(value)
        _validate_fields(target, kind, targets["person"])
        evidence_before = deepcopy(target.get("evidenceIds", []))
        new_ids = _new_proofs(answer, check, decoded, result, known, corrected=status == "corrected")
        if status == "unresolved":
            unresolved.append(check["id"])
        records.append({"riskId": check["id"], "kind": check["kind"], "targetKind": kind,
            "targetId": identifier, "status": status, "window": {"start": check["start"], "end": check["end"]},
            "before": before_values, "after": {field: deepcopy(target[field]) for field in check["fields"]},
            "changes": deepcopy(changes), "mediaReferences": decoded, "notes": deepcopy(answer["notes"]),
            "newEvidenceIds": new_ids, "eventEvidenceIdsBefore": evidence_before,
            "eventEvidenceIdsAfter": deepcopy(target.get("evidenceIds", [])),
            "sourceCallId": supplement_call["callId"], "sourceRequestSHA256": supplement_call["requestSHA256"],
            "sourceResponseSHA256": supplement_call["responseSHA256"], "performedBy": "source_model_patch"})
    receipt = _receipt(contract, records, program_pass=not unresolved)
    receipt["unresolvedRiskIds"] = unresolved
    receipt["resultFactsSha256"] = v.digest(result)
    if unresolved:
        error = RiskError("原片风险抽样仍未解决，正文被阻止：" + ",".join(unresolved))
        error.risk_receipt = receipt
        raise error
    return {"facts": result, "receipt": receipt}

