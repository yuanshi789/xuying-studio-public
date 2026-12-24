"""Optional first-turn image packing for isolated performance experiments.

The production path stays unchanged unless ``OUTLINE_CODEX_PREBUILT_EVIDENCE_IMAGES``
is explicitly enabled.  The helper only reuses already-created, caller-validated
frame records; it never extracts, resizes, or drops evidence.
"""
from __future__ import annotations

import os
from typing import Iterable, Mapping


ENABLE_ENV = "OUTLINE_CODEX_PREBUILT_EVIDENCE_IMAGES"
COUNT_ENV = "OUTLINE_CODEX_PREBUILT_KEY_FRAME_COUNT"
DEFAULT_COUNT = 3
MAX_COUNT = 6


def enabled() -> bool:
    """Return whether the opt-in experiment is enabled for this process."""
    return os.environ.get(ENABLE_ENV, "").strip().lower() in {"1", "true", "yes", "on"}


def configured_count() -> int:
    """Read the bounded number of key frames used by the experiment.

    Invalid values fail closed when the experiment is explicitly enabled rather
    than silently changing the evidence contract.
    """
    raw = os.environ.get(COUNT_ENV, str(DEFAULT_COUNT)).strip()
    try:
        count = int(raw)
    except ValueError:
        raise ValueError(f"{COUNT_ENV}必须是1至{MAX_COUNT}的整数") from None
    if not 1 <= count <= MAX_COUNT:
        raise ValueError(f"{COUNT_ENV}必须是1至{MAX_COUNT}的整数")
    return count


def _unique_frames(frames: Iterable[Mapping]) -> list[dict]:
    """Keep one validated frame record per path in deterministic time order."""
    records = {}
    for frame in frames:
        if not isinstance(frame, Mapping):
            continue
        file = frame.get("file")
        if not isinstance(file, str) or not file:
            continue
        records.setdefault(file, dict(frame))
    return sorted(records.values(), key=lambda value: (value.get("timeSeconds", 0), value["file"]))


def select_key_frames(frames: Iterable[Mapping], count: int) -> list[dict]:
    """Select evenly spaced native frames without creating new evidence."""
    if type(count) is not int or not 1 <= count <= MAX_COUNT:
        raise ValueError(f"关键帧数量必须是1至{MAX_COUNT}的整数")
    ordered = _unique_frames(frames)
    if len(ordered) <= count:
        return ordered
    if count == 1:
        return [ordered[len(ordered) // 2]]
    indexes = sorted({round(index * (len(ordered) - 1) / (count - 1)) for index in range(count)})
    return [ordered[index] for index in indexes]


def pack_images(base_images: Iterable[str], frames: Iterable[Mapping], *, experiment: bool | None = None,
                count: int | None = None, episode: int | None = None,
                video_sha256: str | None = None) -> list[str]:
    """Append deterministic key-frame paths to an existing image list.

    ``base_images`` is preserved byte-for-byte in order.  Newly appended paths
    are deduplicated against that list in the opt-in branch, where the
    resulting list is the exact image order sent to the model. Frame records
    must already be validated by
    ``media.initial_overview`` or ``media.collect_frames``. When the optional
    episode/SHA binding is supplied, a mismatch fails closed before any path is
    appended.
    """
    if experiment is None:
        experiment = enabled()
    images = list(base_images)
    if not experiment:
        return images
    records = list(frames)
    if episode is not None:
        for frame in records:
            if frame.get("episode") != episode:
                raise ValueError("关键帧集号与当前任务不一致")
    if video_sha256 is not None:
        for frame in records:
            if frame.get("videoSha256") != video_sha256:
                raise ValueError("关键帧与当前视频SHA不一致")
    selected = select_key_frames(records, configured_count() if count is None else count)
    for frame in selected:
        path = frame["file"]
        if path not in images:
            images.append(path)
    return images
