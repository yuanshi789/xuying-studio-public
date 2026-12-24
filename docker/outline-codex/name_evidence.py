"""Use complete ASR only to locate bounded native frames for factual checks.

No name, setting or promise is inferred or corrected here. ASR cues are only
navigation. Author and reviewer receive the same source-bound native frames
and judge their visible text and attribution independently.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import re

import media_tools as media
import frame_text_hints


VERSION = "bounded-factual-cues-v4"
MAX_NAME_LOCATIONS = 3
MAX_SPARSE_LOCATIONS = 3
MAX_LOCATIONS = 6
MAX_FRAMES = 9
INSTRUCTION = (
    "\n字幕定点核查：已提供自报姓名、世界设定、条件承诺及转写稀疏段附近的原尺寸图。"
    "逐处看清文字并结合原片确认归属；ASR仅用于定位时间，不能证明姓名汉字或其他事实，标签也仅标明待核类型。"
    "原图与语音转写冲突时按清楚原图核字，未看清则在现有额度内补证。"
    "若图片索引附有frameTextHints，OCR文字和置信度仅是unverified-ocr候选，不能替代你对原图的判断，也不能直接写入正文。"
    "分别核对主要人物、明确设定、合作条件与兑现程度；猜测、承诺和已发生事实不可混写。"
    "转写稀疏段可能漏掉对白或为静默，须看原图后判断；一处证据不能替整段因果或片尾作证。"
)
# Avoid broad phrases such as “我是”: they often introduce an occupation or a
# relationship, not a name. Even a false positive here creates only navigation.
_CUE = re.compile(r"我的名字(?:是|叫)|本人名叫|我名叫|我叫|我姓|在下(?:名叫|姓)?")
_NOT_A_NAME = re.compile(r"(?:你|他|她|它|大家|别人|人来|人去|人把|人给)")
_NOT_AN_INTRO = re.compile(r"(?:雨|雪|班|午|面|方|棋|跪)(?:$|[，。！？；])|班路上|一(?:步|次|场|回)|无意|無意|不敢|告辞|告辭|有礼|有禮|多谢|多謝|佩服|愿意|願意")
# These locate vocabulary categories, never a particular dynasty, country,
# character or plot answer. False positives remain labelled navigation only.
_WORLD = re.compile(r"王朝|皇朝|帝[国國]|共和[国國]|公[国國]|王[国國]|[国國][号號]|朝代|朝廷|[仙魔人妖]界|[户戶]籍|路引")
_WORLD_AUXILIARY = {"朝廷", "户籍", "戶籍", "路引"}
_CONDITION = re.compile(r"若是|如果|倘若|只要|假如|前提是|条件是|條件是")
_PROMISE = re.compile(r"我(?:保[证證]|承[诺諾]|答[应應]|保你|保他|保她)|事[后後]|就(?:答[应應]|放|保|[让讓]|[帮幫]|[给給]|替|能|可)")
_PURPOSES = {"self_introduction": "姓名字幕核字", "world_setting": "世界设定原字幕",
             "condition": "条件原字幕", "promise": "承诺原字幕", "sparse_asr": "转写稀疏段原图"}


def _number(value):
    return type(value) in {int, float} and math.isfinite(value)


def _same_moment(first, second):
    return abs(first["estimatedCenterSeconds"] - second["estimatedCenterSeconds"]) <= 1.0


def _select(candidates):
    """Reserve bounded slots for distinct introductions and one causal pair."""
    selected = []
    for kind, limit in (("self_introduction", MAX_NAME_LOCATIONS), ("world_setting", 1)):
        group = []
        for _, item in sorted(candidates, key=lambda entry: entry[0]):
            if item["cueKind"] == kind and not any(_same_moment(item, prior) for prior in group):
                group.append(item)
                if len(group) == limit:
                    break
        selected.extend(group)
    conditions = [item for _, item in sorted(candidates, key=lambda entry: entry[0])
                  if item["cueKind"] == "condition"]
    promises = [item for _, item in sorted(candidates, key=lambda entry: entry[0])
                if item["cueKind"] == "promise"]
    # Prefer a condition with a nearby subsequent promise, so the two selected
    # pictures can expose a missing causal bargain without scanning every deal.
    pairs = ((condition, promise) for condition in conditions for promise in promises
             if -1 <= promise["estimatedCenterSeconds"] - condition["estimatedCenterSeconds"] <= 20)
    pair = min(pairs, default=None, key=lambda pair: (
            pair[0]["locatingMethod"] != "short_segment_midpoint",
            pair[1]["locatingMethod"] != "short_segment_midpoint",
            not pair[1]["cue"].startswith("我"), pair[0]["estimatedCenterSeconds"],
            abs(pair[1]["estimatedCenterSeconds"] - pair[0]["estimatedCenterSeconds"]),
            pair[0]["sourceFile"], pair[1]["sourceFile"]))
    if pair:
        selected.extend(pair)
    else:
        # A standalone pledge or condition still deserves a check, but it is
        # not joined to an unrelated distant line as if they were one bargain.
        selected.extend(conditions[:1])
        selected.extend(promises[:1])
    # Missing speech cannot trigger a keyword. Spend only unfilled slots on
    # at most three unusually sparse ASR intervals, without claiming they contain
    # dialogue, names or any particular event. No new transcription is needed.
    sparse = sorted((item for _, item in candidates if item["cueKind"] == "sparse_asr"), key=lambda item: (
        item["textCharactersPerSecond"], -(item["segmentEnd"] - item["segmentStart"]),
        item["segmentStart"], item["sourceFile"], item["segmentIndex"]))
    added = 0
    for item in sparse:
        if len(selected) >= MAX_LOCATIONS or added == MAX_SPARSE_LOCATIONS:
            break
        if not any(_same_moment(item, prior) for prior in selected):
            selected.append(item)
            added += 1
    # Keep all reserved identity/causal/sparse frames.  Previously the single
    # world-setting slot could select a dynasty line and silently discard every
    # later administrative term even when the six-location budget was unused.
    # Use at most one spare slot for a different explicit setting cue; it is
    # still navigation, never an inferred spelling or a replacement for ASR.
    selected_cues = {item["cue"] for item in selected if item["cueKind"] == "world_setting"}
    if len(selected) < MAX_LOCATIONS:
        for _, item in sorted(candidates, key=lambda entry: entry[0]):
            if (item["cueKind"] == "world_setting" and item["cue"] not in selected_cues
                    and not any(_same_moment(item, prior) for prior in selected)):
                selected.append(item)
                break
    return sorted(selected, key=lambda item: (item["estimatedCenterSeconds"], item["cueKind"],
                                               item["sourceFile"], item["segmentIndex"]))[:MAX_LOCATIONS]


def locate(manifest: dict, episode: int, documents: list[dict], check) -> list[dict]:
    """Validate every ASR segment; select at most six source-bound locations."""
    check()
    video = next((item for item in manifest["videos"] if item["episode"] == episode), None)
    if video is None or not _number(video.get("durationSeconds")) or video["durationSeconds"] <= 0:
        raise ValueError("姓名定位视频集号或时长无效")
    run_dir = Path(manifest["runDir"]).resolve()
    candidates = []
    for document in documents:
        check()
        path = media.safe_path(document.get("file", ""), run_dir)
        payload = json.loads(path.read_text(encoding="utf-8"))
        if (document.get("kind") != "subtitle" or document.get("episode") != episode
                or document.get("sha256") != media.sha256(path) or document.get("data") != payload
                or not isinstance(payload, dict) or payload.get("episode") != episode
                or payload.get("videoSha256") != video["sha256"]
                or not isinstance(payload.get("segments"), list)):
            raise ValueError("姓名定位字幕与当前集号、视频SHA或文件内容不匹配")
        for index, segment in enumerate(payload["segments"]):
            check()
            if not isinstance(segment, dict):
                raise ValueError("姓名定位字幕时间段无效")
            start, end, text = segment.get("start"), segment.get("end"), segment.get("text")
            if (not _number(start) or not _number(end) or not isinstance(text, str)
                    or not 0 <= start <= end <= video["durationSeconds"] + 0.1):
                raise ValueError("姓名定位字幕时间或内容无效")
            for kind, pattern in (("self_introduction", _CUE), ("world_setting", _WORLD),
                                  ("condition", _CONDITION), ("promise", _PROMISE)):
                for match in pattern.finditer(text):
                    if kind == "self_introduction":
                        suffix = text[match.end():].lstrip(" ：:,，")
                        if (not re.match(r"[\u3400-\u9fff]", suffix) or _NOT_A_NAME.match(suffix)
                                or (match.group() == "在下" and _NOT_AN_INTRO.match(suffix))):
                            continue
                    span = end - start
                    if span <= 4:
                        center = (start + end) / 2
                        method = "short_segment_midpoint"
                    else:
                        # ASR lacks word times; never label this estimate exact.
                        position = match.end() + 1.5 if kind == "self_introduction" else (match.start() + match.end()) / 2
                        center = start + span * min(len(text), position) / max(1, len(text))
                        method = "long_segment_proportional_estimate"
                    candidate = {"episode": episode, "videoSha256": video["sha256"],
                                 "sourceFile": str(path), "sourceSha256": document["sha256"],
                                 "segmentIndex": index, "segmentStart": start, "segmentEnd": end,
                                 "cueKind": kind, "cue": match.group(), "cueStart": match.start(), "cueEnd": match.end(),
                                 "locatingMethod": method, "estimatedCenterSeconds": round(center, 3)}
                    rank = (kind == "world_setting" and match.group() in _WORLD_AUXILIARY,
                            span > 4, match.group() == "我姓", round(span, 3), start,
                            str(path), index, match.start())
                    candidates.append((rank, candidate))
            span = end - start
            characters = sum(char.isalnum() for char in text)
            if span >= 6 and characters / span <= 1:
                candidate = {"episode": episode, "videoSha256": video["sha256"],
                             "sourceFile": str(path), "sourceSha256": document["sha256"],
                             "segmentIndex": index, "segmentStart": start, "segmentEnd": end,
                             "cueKind": "sparse_asr", "cue": "转写稀疏段", "cueStart": 0, "cueEnd": len(text),
                             "textCharactersPerSecond": round(characters / span, 6),
                             "locatingMethod": "sparse_segment_midpoint", "estimatedCenterSeconds": round((start + end) / 2, 3)}
                candidates.append(((False, True, False, round(span, 3), start, str(path), index, 0), candidate))
    return _select(candidates)


def prepare(manifest: dict, episode: int, documents: list[dict], check) -> list[dict]:
    """Preload at most nine native frames, reusing only verified frame caches."""
    locations = locate(manifest, episode, documents, check)
    video = next(item for item in manifest["videos"] if item["episode"] == episode)
    run_dir = Path(manifest["runDir"]).resolve()
    result = []
    if locations:
        existing = {(item["episode"], item["timeSeconds"]): item
                    for item in media.collect_frames(run_dir, manifest)}
        for location in locations:
            # Stay within this segment and strictly before the final video
            # millisecond. Very short segments can legitimately yield one frame.
            end = min(location["segmentEnd"], max(0, (math.ceil(video["durationSeconds"] * 1000) - 1) / 1000))
            start = min(location["segmentStart"], end)
            offsets = (-0.35, 0.35) if location["cueKind"] == "self_introduction" else (0,)
            stamps = sorted({round(min(end, max(start, location["estimatedCenterSeconds"] + offset)), 3)
                             for offset in offsets})
            frames = []
            for stamp in stamps:
                check()
                frame = existing.get((episode, stamp))
                if frame is None:
                    target = run_dir / "evidence" / f"ep-{episode}" / f"frame-{round(stamp * 1000)}-{video['sha256'][:12]}.jpg"
                    if target.exists() or target.is_symlink():
                        # A killed ffmpeg caller can leave its complete JPEG
                        # before registering the sidecar. Never trust that
                        # orphan, but rebuild this exact derived file so a
                        # normal interruption does not require manual repair.
                        if (target.is_symlink() or media.safe_path(target, run_dir) != target
                                or not target.is_file() or target.with_suffix(".json").exists()):
                            raise ValueError("姓名定位原帧缓存路径或登记不一致")
                        check()
                        target.unlink()
                    frame = media.extract_frame(manifest, episode, stamp, check)
                    existing[(episode, stamp)] = frame
                path = media.safe_path(frame["file"], run_dir)
                if (frame.get("kind") != "frame" or frame.get("episode") != episode or frame.get("videoSha256") != video["sha256"]
                        or frame.get("timeSeconds") != stamp or frame.get("sha256") != media.sha256(path)):
                    raise ValueError("姓名定位原帧与当前集号、视频SHA或文件内容不匹配")
                check()
                frames.append(frame)
            result.append({**location, "frames": frames})
    check()
    # OCR is an optional, source-bound hint. It never supplies an answer or
    # changes the ASR navigation cue; failed/busy/uncertain OCR leaves result
    # untouched so the native images remain the authoritative material for the
    # author and independent reviewer.
    result = frame_text_hints.attach(manifest, episode, result, check)
    media.write_json(run_dir / "evidence" / f"ep-{episode}" / "name-locations.json",
                     {"version": VERSION, "episode": episode, "videoSha256": video["sha256"], "locations": result})
    return result


def image_details(locations: list[dict]) -> dict[str, dict]:
    """Exact frame-to-image labels; no ASR factual answer is included."""
    details = {}
    for location in locations:
        hints = location.get("frameTextHints", [])
        for frame in location["frames"]:
            detail = {"purpose": _PURPOSES[location["cueKind"]], "episode": location["episode"],
                      "timeSeconds": frame["timeSeconds"], "id": frame["evidenceId"],
                      "cueKind": location["cueKind"], "cue": location["cue"], "segmentIndex": location["segmentIndex"],
                      "locatingMethod": location["locatingMethod"]}
            if hints:
                detail["frameTextHints"] = hints
            details[frame["file"]] = detail
    return details
