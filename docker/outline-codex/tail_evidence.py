"""Bounded native-frame evidence for an ASR-uncovered ending.

OCR chooses navigation frames; its text never becomes a transcript or fact.
An unavailable/incomplete OCR pass is explicit, with no selected-frame fallback.
"""
from __future__ import annotations

from copy import deepcopy
import json
import math
from pathlib import Path
import time

import frame_text_hints as hints
import media_tools as media


VERSION = "uncovered-tail-v2-boundary"
MAX_WINDOW_SECONDS = 20
MAX_PROBE_FRAMES = 9
MAX_SELECTED_FRAMES = 3
MAX_PREPARE_SECONDS = 30
INSTRUCTION = (
    "\n语音覆盖/边界异常区域核查：提供的原尺寸图来自未转写片尾或ASR越界异常尾窗的等宽时间桶，异常尾窗另含末端原帧。"
    "越界内容已隔离；保留的ASR台词也不能证明异常尾窗的内容准确，须重点核对重复台词和片尾动作。"
    "OCR只用于选出文字候选有变化的时刻，仍标为unverified-ocr；须亲自看原图确认字幕、说话人和动作，"
    "不能直接把OCR写进正文。抽样不证明片尾已完整覆盖，必要时按现有额度继续核对具体疑点。"
)


class TailEvidenceBudgetExceeded(TimeoutError):
    pass


def _number(value):
    return type(value) in {int, float} and math.isfinite(value)


def _normalize(text):
    return "".join(char.casefold() for char in text if char.isalnum())


def _window(manifest, episode, documents, coverage, check):
    video = next((row for row in manifest["videos"] if row.get("episode") == episode), None)
    if (video is None or not _number(video.get("durationSeconds")) or video["durationSeconds"] <= 0
            or coverage.get("episode") != episode
            or coverage.get("durationSeconds") != video["durationSeconds"]):
        raise ValueError("片尾诊断与当前视频集号或时长不匹配")
    if coverage.get("tailCoverageUncertain") is not True:
        if (coverage.get("timestampBoundaryWindows")
                or any(any(document.get("data", {}).get("segmentDiagnostics", {}).values())
                       for document in documents)):
            raise ValueError("字幕边界异常不能标记为覆盖完整")
        return video, [], []
    run_dir, duration = Path(manifest["runDir"]).resolve(), video["durationSeconds"]
    source = media.safe_path(video["path"], Path(manifest["sourceRoot"]))
    source_stat = source.stat()
    if [source_stat.st_size, source_stat.st_mtime_ns] != video["sourceStat"]:
        raise ValueError("片尾原视频已经改变，不能沿用旧证据")
    segments, boundary_windows = [], []
    if not documents:
        raise ValueError("片尾诊断缺少当前视频的已验证ASR文件")
    for document in documents:
        check()
        path = media.safe_path(document.get("file", ""), run_dir)
        actual = json.loads(path.read_text(encoding="utf-8"))
        if (document.get("kind") != "subtitle" or document.get("episode") != episode
                or document.get("sha256") != media.sha256(path) or document.get("data") != actual
                or not isinstance(actual, dict) or actual.get("episode") != episode
                or actual.get("videoSha256") != video["sha256"] or not isinstance(actual.get("segments"), list)):
            raise ValueError("片尾ASR文件与当前原视频或实际内容不匹配")
        boundary = media.asr_boundary_window(actual, duration)
        if boundary is not None and boundary not in boundary_windows:
            boundary_windows.append(boundary)
        for segment in actual["segments"]:
            if (not isinstance(segment, dict) or not isinstance(segment.get("text"), str)
                    or not _number(segment.get("start")) or not _number(segment.get("end"))
                    or not 0 <= segment["start"] <= segment["end"] <= duration + 0.1):
                raise ValueError("片尾ASR段时间或内容无效")
            if segment["text"].strip():
                segments.append(segment)
    last_end = max((min(duration, row["end"]) for row in segments), default=None)
    if coverage.get("lastTextEndSeconds") != last_end:
        raise ValueError("片尾诊断与全部已验证ASR最后非空段不一致")
    boundary_windows.sort(key=lambda row: row["start"])
    if coverage.get("timestampBoundaryWindows", []) != boundary_windows:
        raise ValueError("字幕边界诊断与已验证ASR异常时间窗不一致")
    windows = list(boundary_windows)
    # Preserve the legacy uncovered-tail window. A timestamp anomaly can mark
    # coverage uncertain even when a retained, clipped segment reaches EOF.
    if not boundary_windows or duration - (last_end or 0) > 12:
        start = max(last_end or 0, duration - MAX_WINDOW_SECONDS)
        end = (math.ceil(duration * 1000) - 1) / 1000
        if start >= end:
            raise ValueError("片尾未覆盖时间窗无效")
        uncovered = {"start": start, "end": end}
        if not any(row["start"] <= start and row["end"] >= end for row in windows):
            windows.append(uncovered)
    # Never sample exactly at EOF; all other windows still remain bound to
    # their actual audio chunk, including a boundary in the middle of a video.
    windows = [{"start": row["start"],
                "end": min(row["end"], (math.ceil(duration * 1000) - 1) / 1000)} for row in windows]
    if any(row["start"] >= row["end"] for row in windows):
        raise ValueError("字幕边界补证时间窗无效")
    recent = [_normalize(row["text"]) for row in segments if row["end"] >= (last_end or 0) - 15]
    return video, windows, recent


def sample_times(window):
    """Equal-width bin midpoints avoid boundary-only/last-black-frame sampling."""
    start, end = window["start"], window["end"]
    count = min(MAX_PROBE_FRAMES, max(1, math.ceil((end - start) / 1.5)))
    return sorted({round(start + (index + 0.5) * (end - start) / count, 3) for index in range(count)})


def boundary_sample_times(window):
    """Keep the same bounded sample size while inspecting the actual last beat."""
    times = sample_times(window)
    if times:
        times[-1] = round(window["end"] - min(0.1, (window["end"] - window["start"]) / 18), 3)
    return sorted(set(times))


def _choose(locations, recent):
    groups = {}
    for location in locations:
        lines = location["frameTextHints"][0]["lines"]
        novel = [line for line in lines if _normalize(line["text"])
                 and not any(_normalize(line["text"]) in prior for prior in recent)]
        signature = tuple(_normalize(line["text"]) for line in novel)
        if not signature:
            continue
        confidence = sum(line["confidence"] for line in novel) / len(novel)
        previous = groups.get(signature)
        if previous is None or confidence > previous[0]:
            groups[signature] = (confidence, location)
    candidates = sorted((row[1] for row in groups.values()), key=lambda row: row["frames"][0]["timeSeconds"])
    if not candidates:
        # A successful OCR pass with no new text still supplies one actual
        # frame for visual verification. This is not an OCR failure fallback,
        # and neither the label nor the OCR result asserts silence/completeness.
        selected = [deepcopy(locations[len(locations) // 2])]
        selected[0]["selectionReason"] = "completed_ocr_found_no_new_text_candidate"
        return selected
    if len(candidates) > MAX_SELECTED_FRAMES:
        positions = [round(index * (len(candidates) - 1) / (MAX_SELECTED_FRAMES - 1))
                     for index in range(MAX_SELECTED_FRAMES)]
        candidates = [candidates[index] for index in positions]
    selected = deepcopy(candidates)
    for location in selected:
        location["selectionReason"] = "distinct_unverified_ocr_text_candidate"
    return selected


def prepare(manifest, episode, documents, coverage, check):
    check()
    video, windows, recent = _window(manifest, episode, documents, coverage, check)
    result = {"version": VERSION, "status": "skipped", "episode": episode, "videoSha256": video["sha256"],
              "window": windows[0] if windows else None, "sampledFrames": [], "locations": [], "reason": "tail_coverage_not_uncertain"}
    if not windows:
        return result
    if len(windows) > 1:
        result["windows"] = windows
    run_dir = Path(manifest["runDir"]).resolve()
    deadline = time.monotonic() + MAX_PREPARE_SECONDS

    def bounded_check():
        check()
        if time.monotonic() >= deadline:
            raise TailEvidenceBudgetExceeded("片尾补证达到单次时间上限")

    locations = []
    try:
        frames = {(row["episode"], row["timeSeconds"]): row for row in media.collect_frames(run_dir, manifest)}
        def is_boundary(window):
            return any(row["start"] == window["start"] and row["end"] >= window["end"]
                       for row in coverage.get("timestampBoundaryWindows", []))
        samples = [(window, stamp) for window in windows
                   for stamp in (boundary_sample_times(window) if is_boundary(window) else sample_times(window))]
        for window, stamp in samples:
            bounded_check()
            frame = frames.get((episode, stamp))
            if frame is None:
                target = run_dir / "evidence" / f"ep-{episode}" / f"frame-{round(stamp * 1000)}-{video['sha256'][:12]}.jpg"
                if target.exists() or target.is_symlink():
                    if (target.is_symlink() or media.safe_path(target, run_dir) != target
                            or not target.is_file() or target.with_suffix(".json").exists()):
                        raise ValueError("片尾原帧缓存路径或登记不一致")
                    bounded_check()
                    target.unlink()
                frame = media.extract_frame(manifest, episode, stamp, bounded_check)
                frames[(episode, stamp)] = frame
            path = media.safe_path(frame["file"], run_dir)
            if (frame.get("kind") != "frame" or frame.get("episode") != episode
                    or frame.get("videoSha256") != video["sha256"] or frame.get("timeSeconds") != stamp
                    or frame.get("sha256") != media.sha256(path)):
                raise ValueError("片尾原帧与当前视频、集号、时间或SHA不匹配")
            result["sampledFrames"].append(frame)
            locations.append({"episode": episode, "videoSha256": video["sha256"], "cueKind": "uncovered_tail",
                              "locatingMethod": "uniform_uncovered_tail_bins", "window": window, "frames": [frame]})
        # Each OCR call has a nine-frame ceiling. Keep every anomalous audio
        # chunk represented without raising that ceiling for a long video.
        attached = []
        for window in windows:
            attached.extend(hints.attach(manifest, episode,
                                          [row for row in locations if row["window"] == window], bounded_check))
        locations = attached
        bounded_check()
        if any(len(location.get("frameTextHints", [])) != 1 for location in locations):
            result.update(status="incomplete", reason="ocr_unavailable_or_invalid")
        else:
            selected = []
            for window in windows:
                # Boundary-corrupted decoder text is not a safe novelty filter:
                # the native subtitle may repeat a word that ASR hallucinated.
                selected.extend(_choose([row for row in locations if row["window"] == window],
                                        [] if is_boundary(window) else recent))
            result.update(status="ready", reason="bounded_ocr_selection_complete", locations=selected)
    except TailEvidenceBudgetExceeded:
        result.update(status="incomplete", reason="prepare_time_budget_exhausted")
    check()
    media.write_json(run_dir / "evidence" / f"ep-{episode}" / "tail-locations.json", result)
    return result


def image_details(locations):
    result = {}
    for location in locations:
        for frame in location["frames"]:
            result[frame["file"]] = {"purpose": "ASR覆盖/边界异常核查原图", "cueKind": "uncovered_tail",
                                     "episode": location["episode"], "timeSeconds": frame["timeSeconds"],
                                     "id": frame["evidenceId"], "selectionReason": location["selectionReason"],
                                     "window": location["window"], "frameTextHints": location["frameTextHints"]}
    return result
