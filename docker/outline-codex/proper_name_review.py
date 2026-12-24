"""Bounded native-frame reconsideration of ASR-only identity repair requests.

ASR selects a time window, never a spelling. Visual observations below remain
model judgments, not OCR-certified facts; validation enforces their exact
window, frame, issue and text bindings without inventing a correct name.
"""
from copy import deepcopy
import json
import math
from pathlib import Path
import re

import media_tools as media
import validation as v

MAX_FRAMES = 3


def disputes(review, evidence, episode, *, body_sha256):
    result = []
    for issue in review["issues"]:
        if issue["code"] != "identity" or {ref["kind"] for ref in issue["references"]} != {"subtitle"}:
            continue
        references = deepcopy(issue["references"])
        evidence.references(references, episode=episode, allowed={"subtitle"})
        windows = []
        for ref in references:
            document = evidence.documents[("subtitle", ref["file"])]
            match = re.fullmatch(r"/segments/(\d+)/text", ref["pointer"])
            segment = document["data"]["segments"][int(match[1])]
            start, end = segment["start"], segment["end"]
            if (type(start) not in (int, float) or type(end) not in (int, float)
                    or not math.isfinite(start) or not math.isfinite(end) or not 0 <= start <= end):
                raise v.InvalidOutput("专名争议ASR时间窗无效")
            window = {"start": start, "end": end, "sourceFile": ref["file"], "sourceSha256": ref["sha256"],
                      "segmentIndex": int(match[1]), "videoSha256": document["data"].get("videoSha256")}
            if window not in windows:
                windows.append(window)
        result.append({"id": v.digest({"episode": episode, "bodySha256": body_sha256, "issue": issue}),
                       "field": issue["field"], "issue": deepcopy(issue), "windows": windows})
    return result


def prepare(manifest, episode, selected, check, *, remaining_frames, scope):
    """At most three frames total, bounded by the preceding review's allowance."""
    video = next(item for item in manifest["videos"] if item["episode"] == episode)
    windows = []
    for item in selected:
        for window in item["windows"]:
            if (window["videoSha256"] != video["sha256"]
                    or window["end"] > video["durationSeconds"] + .1):
                raise v.InvalidOutput("专名争议时间窗与当前原视频不一致")
            if window not in windows:
                windows.append(window)
    if len(windows) > MAX_FRAMES:
        raise v.InvalidOutput("专名争议超过本轮定点核字额度，不能猜名或遍历全片")
    check()
    existing = [frame for frame in media.collect_frames(Path(manifest["runDir"]), manifest)
                if frame["episode"] == episode]
    output, extracted = [], 0
    fractions = (.25, .5, .75) if len(windows) == 1 else ((.33, .67) if len(windows) == 2 else (.5,))
    # One center per distinct interval before giving a single interval extra
    # samples. A blank initial frame cannot be the only mandatory viewpoint.
    samples = [(window, fraction) for fraction in fractions for window in windows][:MAX_FRAMES]
    for window, fraction in samples:
        check()
        stamp = round(min(video["durationSeconds"] - .001,
                          window["start"] + (window["end"] - window["start"]) * fraction), 3)
        cached = [frame for frame in existing if window["start"] <= frame["timeSeconds"] <= window["end"]
                  and frame["file"] not in {item["file"] for item in output}]
        nearby = min(cached, key=lambda frame: abs(frame["timeSeconds"] - stamp), default=None)
        if nearby is not None and (abs(nearby["timeSeconds"] - stamp) <= .2 or extracted >= remaining_frames):
            frame = nearby
        elif extracted < remaining_frames:
            frame = media.extract_frame(manifest, episode, stamp, check, scope=scope)
            extracted += 1
            existing.append(frame)
        else:
            continue
        if (frame["videoSha256"] != video["sha256"] or frame["episode"] != episode
                or not window["start"] <= frame["timeSeconds"] <= window["end"]
                or media.sha256(Path(frame["file"])) != frame["sha256"]):
            raise v.InvalidOutput("专名核字原帧不属于争议时间窗或原视频")
        if frame["file"] not in {item["file"] for item in output}:
            output.append(frame)
    if any(not any(any(window["start"] <= frame["timeSeconds"] <= window["end"] for window in item["windows"])
                   for frame in output) for item in selected):
        raise v.InvalidOutput("剩余补帧额度内未取得专名争议原图，保留未解决状态")
    return output


def schema(review_schema):
    return v.obj({"kind": {"const": "identity_reconsideration"}, "review": deepcopy(review_schema),
                  "decisions": v.arr(v.obj({"disputeId": v.TEXT,
                      "status": {"enum": ["confirmed", "withdrawn", "unresolved"]},
                      "term": v.TEXT, "visibleText": v.TEXT, "frameId": v.TEXT, "detail": v.TEXT}))})


def prompt(selected, frames):
    index = [{"image": i + 1, "frameId": frame["evidenceId"], "timeSeconds": frame["timeSeconds"]}
             for i, frame in enumerate(frames)]
    return ("上一份独审提出了仅以ASR为依据的专名修订。该结论尚未批准，禁止直接交给作者改名。"
            "这是同一独审会话的一次定点重新判断，不重写正文、不遍历全片、不新增抽帧或转写。"
            "请直接看所附争议时间窗内的原尺寸帧，逐字核对人名、队伍/组织名、地名和称号。"
            "ASR及先前独审detail仅用于定位，不能证明汉字；原身份账本若曾未确认，不能因你先前写了‘原字幕明确’就升级。"
            "每项disputeId返回一次decisions：confirmed表示原图确实看清了term，visibleText须逐字抄出该帧含此term的字幕或姓名卡；"
            "withdrawn表示经原图核对撤销原错误问题，也必须给出实际看清的替代term和visibleText；"
            "unresolved表示无字幕、字不清或画面不证明该专名。"
            "不可用同窗无关字幕、无字画面或人物在场证明名字字形，不把语音同音字当可见文字。"
            "frameId必须对应你实际看清文字的所附图片；若看不清就unresolved，不能猜名。"
            "同时返回完整review，继续检查所有字段并保留其它真实问题；可以撤销错误identity问题。"
            "仍需改专名时，review中对应identity问题必须引用该具体原帧，detail写出已核字term；"
            "不能把原identity问题换成missing/unsupported绕过核字。没有核实的改名建议不能保留为强制事实。"
            "本次新增工具帧额度为0，所有判断仍受原事实/字数契约约束。\n待重新判断问题："
            + json.dumps(selected, ensure_ascii=False) + "\n原图顺序：" + json.dumps(index, ensure_ascii=False))


def validate(value, selected, frames, decode):
    """Require a specific visible spelling decision before authorizing a repair."""
    expected = {item["id"]: item for item in selected}
    by_id = {frame["evidenceId"]: frame for frame in frames}
    seen = set()
    for decision in value["decisions"]:
        identifier = decision["disputeId"]
        if identifier not in expected or identifier in seen or not decision["detail"].strip():
            raise v.InvalidOutput("专名重判必须逐项覆盖真实争议，不得重复或遗漏")
        seen.add(identifier)
        if decision["status"] == "unresolved":
            raise v.InvalidOutput("专名定点核字仍未解决，不能把ASR猜名传给作者：" + decision["detail"])
        frame = by_id.get(decision["frameId"])
        if (frame is None or not any(window["start"] <= frame["timeSeconds"] <= window["end"]
                                     for window in expected[identifier]["windows"])):
            raise v.InvalidOutput("专名核字引用不是本争议时间窗的所附原帧")
        if not decision["term"].strip() or decision["term"] not in decision["visibleText"]:
            raise v.InvalidOutput("专名核字缺少对应原帧可见的逐字文字，不能用无关字幕证明")
    if seen != set(expected):
        raise v.InvalidOutput("专名重判遗漏争议")
    reviewed = decode(value["review"])
    for decision in value["decisions"]:
        original = expected[decision["disputeId"]]
        candidates = [issue for issue in reviewed["issues"]
                      if issue["field"] == original["field"] and issue["code"] == "identity"]
        if decision["status"] == "withdrawn" and candidates:
            raise v.InvalidOutput("已撤销的专名争议不能继续要求作者改名")
        if decision["status"] == "withdrawn":
            frame = by_id[decision["frameId"]]
            field_check = next(item for item in reviewed["checks"] if item["field"] == original["field"])
            if not any(ref["kind"] == "frame" and ref["file"] == frame["file"]
                       and ref["sha256"] == frame["sha256"] for ref in field_check["references"]):
                raise v.InvalidOutput("撤销专名问题的字段结论必须引用实际核字帧")
        if decision["status"] == "confirmed":
            frame = by_id[decision["frameId"]]
            if not any(decision["term"] in issue["detail"] and any(ref["kind"] == "frame"
                       and ref["file"] == frame["file"] and ref["sha256"] == frame["sha256"]
                       for ref in issue["references"]) for issue in candidates):
                raise v.InvalidOutput("保留的专名修订未引用实际核字帧和已核字专名")
    if any(issue["code"] == "identity" and {ref["kind"] for ref in issue["references"]} == {"subtitle"}
           for issue in reviewed["issues"]):
        raise v.InvalidOutput("专名重判仍有ASR-only身份问题，禁止继续强制改名")
    return reviewed
