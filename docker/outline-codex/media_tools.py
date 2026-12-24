"""Deterministic local media/workbook tools available to Codex in one isolated run."""
from __future__ import annotations

import argparse
from collections import OrderedDict
from contextlib import contextmanager, nullcontext
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import urllib.request
from typing import Callable

from run_store import safe_diagnostic

VIDEO_SUFFIXES = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".ts", ".flv", ".wmv"}
FRAME_BUDGET_FILE = ".frame-budget.json"
FRAME_BUDGET_LOCK = ".frame-budget.lock"


def frame_budget_path(run_dir: Path, scope: str | None = None) -> Path:
    """The process-local scope selects a budget, never a separate evidence tree."""
    scope = scope if scope is not None else os.environ.get("OUTLINE_MEDIA_SCOPE", "primary")
    if not isinstance(scope, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", scope):
        raise ValueError("媒体工具作用域无效")
    root = Path(run_dir).resolve()
    return root / FRAME_BUDGET_FILE if scope == "primary" else root / ".frame-budgets" / (scope + ".json")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class _FrameSHA256Cache:
    """One manifest's byte-integrity cache; never a fact/review cache.

    Every call reopens all path components without following symlinks and
    verifies the file descriptor and directory entry before and after use.
    A hit only reuses a complete SHA calculated from these unchanged bytes.
    """

    PROFILE = "execution-frame-byte-sha256-v2-freshness-fence"
    FRESHNESS_NS = 1_000_000_000
    CLOCK_DRIFT_NS = 100_000_000

    def __init__(self, root: Path, *, capacity=32768, entries=None, lock=None):
        self.root = Path(root).resolve()
        if type(capacity) is not int or capacity < 1:
            raise ValueError("原帧SHA缓存容量无效")
        self.capacity = capacity
        self._token = object()
        self._entries = OrderedDict() if entries is None else entries
        self._lock = threading.RLock() if lock is None else lock
        self._stripes = tuple(threading.Lock() for _ in range(64))
        self._clock_last = (time.time_ns(), time.monotonic_ns())
        self._clock_safe_after = self._clock_last[1]
        self._counts = dict(hits=0, misses=0, bytesRead=0, avoidedReadBytes=0,
                            invalidations=0, evictions=0, unstable=0,
                            freshnessBypasses=0, clockAnomalies=0,
                            collectCalls=0, frameRecords=0, wallSeconds=0.0, cpuSeconds=0.0)

    def _cacheable(self, identity):
        # A newly written tmpfs file can retain the same ctime within one
        # kernel clock tick. Stat equality is not sufficient for such files.
        # Sample under the shared lock so sibling threads cannot reorder the
        # wall/monotonic observations and manufacture a clock anomaly.
        with self._lock:
            wall, monotonic = time.time_ns(), time.monotonic_ns()
            prior_wall, prior_monotonic = self._clock_last
            wall_delta, monotonic_delta = wall - prior_wall, monotonic - prior_monotonic
            if (wall <= 0 or wall_delta < 0 or monotonic_delta < 0
                    or abs(wall_delta - monotonic_delta) > self.CLOCK_DRIFT_NS):
                self.clear()
                self._counts["clockAnomalies"] += 1
                self._clock_safe_after = monotonic + self.FRESHNESS_NS
            self._clock_last = (wall, monotonic)
            age = wall - identity[4]
            return (identity[4] > 0 and age >= self.FRESHNESS_NS
                    and monotonic >= self._clock_safe_after)

    @staticmethod
    def _identity(value):
        return (value.st_dev, value.st_ino, value.st_size,
                value.st_mtime_ns, value.st_ctime_ns)

    @contextmanager
    def _opened(self, path):
        # Do not resolve the image: resolving first would erase a symlink.
        path = Path(path)
        if not path.is_absolute():
            path = self.root / path
        if ".." in path.parts or not path.is_relative_to(self.root):
            raise ValueError("原帧SHA路径超出本执行范围")
        parts = path.relative_to(self.root).parts
        if not parts:
            raise ValueError("原帧SHA路径不是常规文件")
        descriptors, chain = [], []
        try:
            directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            descriptors.append(directory)
            root_identity = self._identity(os.fstat(directory))[:2]
            for component in parts[:-1]:
                parent = directory
                directory = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                                    dir_fd=parent)
                descriptors.append(directory)
                chain.append((parent, component, self._identity(os.fstat(directory))[:2]))
            descriptor = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                                 dir_fd=directory)
            descriptors.append(descriptor)
            before = os.fstat(descriptor)
            linked = os.stat(parts[-1], dir_fd=directory, follow_symlinks=False)
            if (not stat.S_ISREG(before.st_mode) or not stat.S_ISREG(linked.st_mode)
                    or self._identity(before) != self._identity(linked)):
                raise ValueError("原帧SHA文件类型或路径绑定变化")
            yield descriptor, directory, parts[-1], self._identity(before), str(path), root_identity, chain
        finally:
            for descriptor in reversed(descriptors):
                os.close(descriptor)

    def _stable(self, descriptor, directory, name, identity, root_identity, chain):
        root = os.stat(self.root, follow_symlinks=False)
        if not stat.S_ISDIR(root.st_mode) or self._identity(root)[:2] != root_identity:
            raise ValueError("原帧SHA根目录绑定变化")
        for parent, component, expected in chain:
            current = os.stat(component, dir_fd=parent, follow_symlinks=False)
            if not stat.S_ISDIR(current.st_mode) or self._identity(current)[:2] != expected:
                raise ValueError("原帧SHA目录绑定变化")
        current = os.fstat(descriptor)
        linked = os.stat(name, dir_fd=directory, follow_symlinks=False)
        if (not stat.S_ISREG(current.st_mode) or not stat.S_ISREG(linked.st_mode)
                or self._identity(current) != identity or self._identity(linked) != identity):
            raise ValueError("原帧在SHA校验期间变化，禁止复用")

    def digest(self, path):
        started, cpu_started = time.monotonic(), time.thread_time()
        key = str(Path(path) if Path(path).is_absolute() else self.root / path)
        # Single-flight for one path. Independent paths can hash concurrently.
        stripe = self._stripes[hash(key) % len(self._stripes)]
        entry_key = (self._token, key)
        try:
            with stripe, self._opened(path) as opened:
                descriptor, directory, name, identity, key, root_identity, chain = opened
                eligible_at_start = self._cacheable(identity)
                with self._lock:
                    previous = self._entries.get(entry_key)
                if previous is not None and previous[0] == identity and eligible_at_start:
                    self._stable(descriptor, directory, name, identity, root_identity, chain)
                    if self._cacheable(identity):
                        with self._lock:
                            if entry_key in self._entries:
                                self._entries.move_to_end(entry_key)
                            self._counts["hits"] += 1
                            self._counts["avoidedReadBytes"] += identity[2]
                        return previous[1]
                with self._lock:
                    self._counts["misses"] += 1
                    if not eligible_at_start:
                        self._counts["freshnessBypasses"] += 1
                    if previous is not None:
                        self._entries.pop(entry_key, None)
                        self._counts["invalidations"] += 1
                digest = hashlib.sha256()
                while chunk := os.read(descriptor, 1024 * 1024):
                    digest.update(chunk)
                    with self._lock:
                        self._counts["bytesRead"] += len(chunk)
                self._stable(descriptor, directory, name, identity, root_identity, chain)
                result = digest.hexdigest()
                # Eligibility must already hold when the full hash starts.
                # Crossing the one-second fence during a long read does not
                # make the earlier potentially coarse-tick bytes cacheable.
                eligible_at_end = self._cacheable(identity)
                if eligible_at_start and eligible_at_end:
                    with self._lock:
                        self._entries[entry_key] = (identity, result)
                        self._entries.move_to_end(entry_key)
                        while len(self._entries) > self.capacity:
                            self._entries.popitem(last=False)
                            self._counts["evictions"] += 1
                return result
        except (OSError, ValueError):
            with self._lock:
                self._entries.pop(entry_key, None)
                self._counts["unstable"] += 1
            raise
        finally:
            with self._lock:
                self._counts["wallSeconds"] += time.monotonic() - started
                self._counts["cpuSeconds"] += time.thread_time() - cpu_started

    def statistics(self):
        with self._lock:
            return {"profile": self.PROFILE, **self._counts,
                    "entryCount": sum(key[0] is self._token for key in self._entries),
                    "globalEntryCount": len(self._entries), "globalCapacity": self.capacity,
                    "freshnessFenceNS": self.FRESHNESS_NS,
                    "factOrApprovalCached": False}

    def count(self, name):
        with self._lock:
            self._counts[name] += 1

    def digest_frame(self, path, episode):
        value = Path(path)
        if not value.is_absolute():
            value = self.root / value
        if (value.parent != self.root / "evidence" / f"ep-{episode}"
                or not re.fullmatch(r"frame-[A-Za-z0-9_-]+\.(?:png|jpg|jpeg)", value.name)):
            raise ValueError("原帧SHA缓存仅允许本集常规原图路径")
        return self.digest(value)

    def clear(self):
        with self._lock:
            for key in list(self._entries):
                if key[0] is self._token:
                    del self._entries[key]


_FRAME_SHA_SCOPES = OrderedDict()
_FRAME_SHA_SCOPE_LOCK = threading.RLock()
_FRAME_SHA_SCOPE_LIMIT = 8
_FRAME_SHA_ENTRIES = OrderedDict()
_FRAME_SHA_ENTRY_LOCK = threading.RLock()
_FRAME_SHA_ENTRY_LIMIT = 32768


def _frame_sha_cache(run_dir, manifest):
    # A fresh execution prepares a fresh manifest object, even when the run
    # directory is reused. The strong reference prevents Python id reuse.
    root = Path(run_dir).resolve()
    scope = (id(manifest), root)
    with _FRAME_SHA_SCOPE_LOCK:
        previous = _FRAME_SHA_SCOPES.get(scope)
        if previous is not None:
            if previous[0] is not manifest or previous[1].root != root:
                raise ValueError("原帧SHA执行作用域冲突")
            _FRAME_SHA_SCOPES.move_to_end(scope)
            return previous[1]
        cache = _FrameSHA256Cache(root, capacity=_FRAME_SHA_ENTRY_LIMIT,
                                 entries=_FRAME_SHA_ENTRIES, lock=_FRAME_SHA_ENTRY_LOCK)
        _FRAME_SHA_SCOPES[scope] = (manifest, cache)
        while len(_FRAME_SHA_SCOPES) > _FRAME_SHA_SCOPE_LIMIT:
            _, (_, removed) = _FRAME_SHA_SCOPES.popitem(last=False)
            removed.clear()
        return cache


def frame_sha_cache_statistics(run_dir, manifest):
    """Content-free counters; callers decide where metadata is persisted."""
    return _frame_sha_cache(run_dir, manifest).statistics()


def safe_path(value: str | Path, root: Path, *, exists: bool = True) -> Path:
    root = root.resolve()
    candidate = Path(value)
    path = (candidate if candidate.is_absolute() else root / candidate).resolve()
    if not path.is_relative_to(root):
        raise ValueError("文件路径超出本任务允许范围")
    if exists and not path.is_file():
        raise ValueError(f"文件不存在：{path.name}")
    return path


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".write-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as target:
            json.dump(value, target, ensure_ascii=False, indent=2, allow_nan=False)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def begin_frame_budget(run_dir: Path, session: str, limit: int = 4, *, scope: str | None = None) -> None:
    """Arm a per-model-turn budget for newly requested frames.

    Navigation frames prepared before a Codex turn are reusable and do not
    consume this budget.  The marker lives inside the run directory so the
    media tool can enforce it even when the request originates in Codex's
    child process.  A lock file prevents two concurrent frame commands from
    claiming the same final slot.
    """
    if not isinstance(session, str) or not session or type(limit) is not int or limit < 0:
        raise ValueError("抽帧预算参数无效")
    run_dir = Path(run_dir).resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    lock_path = run_dir / FRAME_BUDGET_LOCK
    budget_path = frame_budget_path(run_dir, scope)
    with lock_path.open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        write_json(budget_path, {"session": session, "limit": limit, "used": 0})
        fcntl.flock(lock, fcntl.LOCK_UN)


def end_frame_budget(run_dir: Path, session: str, *, scope: str | None = None) -> int:
    """Disarm a turn budget without touching generated frame evidence."""
    run_dir = Path(run_dir).resolve()
    lock_path = run_dir / FRAME_BUDGET_LOCK
    budget_path = frame_budget_path(run_dir, scope)
    if not budget_path.exists():
        return 0
    used = 0
    with lock_path.open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            current = json.loads(budget_path.read_text(encoding="utf-8"))
            if current.get("session") == session:
                used = current.get("used", 0)
                budget_path.unlink(missing_ok=True)
        except (OSError, ValueError, TypeError):
            # A malformed marker is no longer enforceable; removing only the
            # marker for this owned session is safer than blocking later work.
            budget_path.unlink(missing_ok=True)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
    return used if type(used) is int and used >= 0 else 0


def clear_frame_budget(run_dir: Path, *, scope: str = "primary") -> None:
    """Remove a stale marker before runner-owned navigation work resumes."""
    run_dir = Path(run_dir).resolve()
    budget_path = frame_budget_path(run_dir, scope)
    if not budget_path.exists():
        return
    lock_path = run_dir / FRAME_BUDGET_LOCK
    with lock_path.open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        budget_path.unlink(missing_ok=True)
        fcntl.flock(lock, fcntl.LOCK_UN)


@contextmanager
def _frame_budget_slot(run_dir: Path, file: Path, *, scope: str | None = None):
    """Claim one new frame slot while serializing file creation.

    The lock is held through ffmpeg so two model commands cannot both consume
    the last slot for the same run.  Existing frame files are returned without
    claiming a slot, which makes retries and repeated citations cheap.
    """
    run_dir = Path(run_dir).resolve()
    budget_path = frame_budget_path(run_dir, scope)
    lock_path = run_dir / FRAME_BUDGET_LOCK
    lock = lock_path.open("a+")
    fcntl.flock(lock, fcntl.LOCK_EX)
    claimed = False
    try:
        if file.exists():
            yield False
            return
        if not budget_path.is_file():
            if scope is not None or os.environ.get("OUTLINE_MEDIA_SCOPE"):
                raise ValueError("当前模型阶段没有有效的抽帧预算")
            yield False
            return
        try:
            payload = json.loads(budget_path.read_text(encoding="utf-8"))
            limit, used = payload.get("limit"), payload.get("used")
            if type(limit) is not int or type(used) is not int or used < 0 or limit < 0:
                raise ValueError
        except (OSError, ValueError, TypeError, AttributeError):
            raise ValueError("当前模型阶段的抽帧预算无效")
        if used >= limit:
            raise ValueError(f"本阶段补帧已达到上限（{limit}张）；请使用已有证据或直接按outputSchema返回")
        payload["used"] = used + 1
        write_json(budget_path, payload)
        claimed = True
        try:
            yield True
        except BaseException:
            # Failed/cancelled ffmpeg calls do not consume a useful slot.
            try:
                current = json.loads(budget_path.read_text(encoding="utf-8"))
                if current.get("used") == used + 1:
                    current["used"] = used
                    write_json(budget_path, current)
            except (OSError, ValueError, TypeError):
                pass
            raise
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


def _process_stage(argv: list[str]) -> str:
    """Allowlisted labels only: never put command, file or service URLs in errors."""
    executable = Path(argv[0]).name
    if executable == "ffprobe":
        return "ffprobe 视频探测"
    if executable == "ffmpeg":
        if "-frames:v" in argv:
            return "ffmpeg 抽帧"
        if "-vn" in argv:
            return "ffmpeg 音频提取"
        return "ffmpeg 媒体处理"
    if len(argv) > 2 and Path(argv[1]).name == "media_tools.py":
        if argv[2] == "_asr-profile":
            return "ASR 健康检查"
        if argv[2] == "_asr-http":
            return "ASR 语音转写"
    return "媒体子进程"


def run_process(argv: list[str], check: Callable[[], None], timeout: float = 180) -> bytes:
    # No shell interpolation; file paths remain data. Read stderr from a file to avoid pipe deadlocks.
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=output, stderr=errors)
        deadline = time.monotonic() + timeout
        try:
            while process.poll() is None:
                check()
                if time.monotonic() > deadline:
                    raise TimeoutError(f"{_process_stage(argv)}超时（时限{timeout:g}秒），原视频保留")
                time.sleep(0.1)
            check()
            if process.returncode:
                errors.seek(0, os.SEEK_END)
                size = errors.tell()
                errors.seek(max(0, size - 4096))
                tail = errors.read(4096)
                if size > 4096:
                    # A cut credential prefix cannot be recognized by the
                    # redactor. Only retain complete lines from a bounded tail.
                    tail = tail.partition(b"\n")[2]
                detail = tail.decode("utf-8", errors="replace").strip()
                message = f"{Path(argv[0]).name}未能完成处理，原视频保留（退出码{process.returncode}）"
                if detail:
                    # Redact before limiting characters so a truncation cannot
                    # expose a key whose identifying prefix was removed.
                    message += f"：{safe_diagnostic(detail, limit=4096)[-1000:]}"
                raise ValueError(safe_diagnostic(message, limit=1200))
            output.seek(0)
            return output.read()
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill(); process.wait(timeout=2)


def probe_video(path: Path, check: Callable[[], None]) -> dict:
    raw = run_process(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,width,height",
                       "-of", "json", str(path)], check, 60)
    data = json.loads(raw)
    duration = float(data.get("format", {}).get("duration", 0))
    videos = [stream for stream in data.get("streams", []) if stream.get("codec_type") == "video"]
    if not videos or not math.isfinite(duration) or duration <= 0:
        raise ValueError("上传文件不是可识别的视频或缺少有效时长")
    return {"durationSeconds": duration, "width": videos[0].get("width", 0), "height": videos[0].get("height", 0),
            "hasAudio": any(s.get("codec_type") == "audio" for s in data.get("streams", []))}


def prepare_videos(request: dict, source_root: Path, run_dir: Path, check: Callable[[], None]) -> dict:
    videos = []
    seen = set()
    for item in request.get("input", {}).get("videos", []):
        check()
        if not isinstance(item, dict) or Path(str(item.get("path", ""))).suffix.lower() not in VIDEO_SUFFIXES:
            continue  # A mixed directory intentionally contributes video files only.
        episode = item.get("episode")
        if type(episode) is not int or episode <= 0 or episode in seen:
            raise ValueError("视频集号缺失或重复，不能猜测分集")
        path = safe_path(item["path"], source_root)
        digest = sha256(path)
        if digest != item.get("sha256"):
            raise ValueError(f"第{episode}集视频与上传SHA不一致")
        seen.add(episode)
        stat = path.stat()
        videos.append({"episode": episode, "path": str(path), "sha256": digest,
                       "sourceStat": [stat.st_size, stat.st_mtime_ns], **probe_video(path, check)})
    if not videos:
        raise ValueError("没有可处理的视频；图片和文档不会当作视频")
    videos.sort(key=lambda value: value["episode"])
    manifest = {"sourceRoot": str(source_root.resolve()), "runDir": str(run_dir.resolve()), "videos": videos}
    write_json(run_dir / "media-context.json", manifest)
    return manifest


def trusted_manifest(manifest: dict, request: dict, source_root: Path, run_dir: Path) -> dict:
    """Bind the broker's paths to the server-owned request, never a model-written root."""
    authorized = {item["episode"]: item for item in request["input"].get("videos", [])
                  if isinstance(item, dict) and Path(str(item.get("path", ""))).suffix.lower() in VIDEO_SUFFIXES}
    checked = []
    for video in manifest.get("videos", []):
        item = authorized.get(video.get("episode"))
        if not item or video.get("sha256") != item.get("sha256"):
            raise ValueError("转写上下文未绑定服务器授权视频")
        expected = safe_path(item["path"], source_root)
        if Path(video.get("path", "")).resolve() != expected:
            raise ValueError("转写上下文原视频路径被改变")
        stat = expected.stat()
        if video.get("sourceStat") != [stat.st_size, stat.st_mtime_ns]:
            raise ValueError("转写上下文视频已改变")
        checked.append({**video, "path": str(expected)})
    if len(checked) != len(authorized) or {item["episode"] for item in checked} != set(authorized):
        raise ValueError("转写上下文集号不完整或重复")
    return {"sourceRoot": str(source_root.resolve()), "runDir": str(run_dir.resolve()), "videos": checked}


def _frame_input(manifest: dict, episode: int, seconds: float):
    video = next((v for v in manifest["videos"] if v["episode"] == episode), None)
    if (video is None or type(seconds) not in {int, float} or not math.isfinite(seconds)
            or not 0 <= seconds < video["durationSeconds"]):
        raise ValueError("抽帧时间或集号超出视频范围")
    source = safe_path(video["path"], Path(manifest["sourceRoot"]))
    stat = source.stat()
    if [stat.st_size, stat.st_mtime_ns] != video["sourceStat"]:
        raise ValueError("原视频发生变化，不能沿用旧证据")
    milliseconds = int(round(seconds * 1000))
    stamp = milliseconds / 1000
    if stamp >= video["durationSeconds"]:
        raise ValueError("毫秒精度的抽帧时间到达视频末尾，请选择更早的时间")
    run_dir = Path(manifest["runDir"]).resolve()
    file = safe_path(f"evidence/ep-{episode}/frame-{milliseconds}-{video['sha256'][:12]}.jpg", run_dir, exists=False)
    return video, source, stamp, file


def extract_frame(manifest: dict, episode: int, seconds: float, check: Callable[[], None], *, _budget_reserved=False,
                  scope: str | None = None) -> dict:
    check()
    video, source, stamp, file = _frame_input(manifest, episode, seconds)
    run_dir = Path(manifest["runDir"]).resolve()
    file.parent.mkdir(parents=True, exist_ok=True)
    with nullcontext() if _budget_reserved else _frame_budget_slot(run_dir, file, scope=scope):
        if not file.exists():
            try:
                run_process(["ffmpeg", "-nostdin", "-v", "error", "-threads", "1", "-filter_threads", "1",
                             "-ss", str(stamp), "-i", str(source), "-frames:v", "1", "-q:v", "2",
                             "-threads", "1", "-y", str(file)], check)
            except BaseException:
                # ffmpeg can leave a truncated output on cancellation.  Do
                # not let that path become a falsely reusable evidence file.
                file.unlink(missing_ok=True)
                raise
    record = {"kind": "frame", "file": str(file), "sha256": sha256(file), "episode": episode,
              "timeSeconds": stamp, "videoSha256": video["sha256"]}
    from compact_evidence import evidence_id
    record["evidenceId"] = evidence_id(record)
    write_json(file.with_suffix(".json"), record)
    return record


@contextmanager
def _sequence_budget(run_dir: Path, files: list[Path], check: Callable[[], None]):
    """Reserve the whole sequence before extraction; roll back new evidence on failure."""
    run_dir.mkdir(parents=True, exist_ok=True)
    with (run_dir / FRAME_BUDGET_LOCK).open("a+") as lock:
        while True:
            check()
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(0.05)
        budget_path = frame_budget_path(run_dir)
        payload = None
        new_files = [file for file in files if not file.exists()]
        try:
            if new_files and not budget_path.is_file() and os.environ.get("OUTLINE_MEDIA_SCOPE"):
                raise ValueError("当前模型阶段没有有效的抽帧预算")
            if budget_path.is_file():
                try:
                    payload = json.loads(budget_path.read_text(encoding="utf-8"))
                    limit, used = payload.get("limit"), payload.get("used")
                    if type(limit) is not int or type(used) is not int or min(limit, used) < 0 or used > limit:
                        raise ValueError
                except (OSError, ValueError, TypeError, AttributeError):
                    raise ValueError("当前模型阶段的抽帧预算无效") from None
                if len(new_files) > limit - used:
                    raise ValueError(f"连续帧需要新增{len(new_files)}张，当前阶段只剩{limit-used}张预算；请明确减少count或复用已有帧")
                write_json(budget_path, {**payload, "used": used + len(new_files)})
            try:
                yield
            except BaseException:
                for file in new_files:
                    file.unlink(missing_ok=True)
                    file.with_suffix(".json").unlink(missing_ok=True)
                if payload is not None:
                    write_json(budget_path, payload)
                raise
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def extract_sequence(manifest: dict, episode: int, start: float, end: float,
                     check: Callable[[], None], count: int = 6) -> dict:
    """Inspect one short action with full-size, SHA-bound frames and a navigation board."""
    from PIL import Image, ImageDraw
    check()
    if type(episode) is not int or type(count) is not int or not 2 <= count <= 12:
        raise ValueError("连续帧集号或数量无效；count必须为2至12")
    if (any(type(value) not in {int, float} or not math.isfinite(value) for value in (start, end))
            or not 0 <= start < end or end - start > 4):
        raise ValueError("连续帧必须选择实际视频内不超过4秒的窗口")
    times = [round(start + (end - start) * index / (count - 1), 3) for index in range(count)]
    if len(set(times)) != count:
        raise ValueError("窗口过短，毫秒精度无法容纳所需数量的不同时间点")
    # Validate both requested and rounded endpoints; never clamp a request or
    # silently return fewer frames than requested.
    _frame_input(manifest, episode, start)
    _frame_input(manifest, episode, end)
    inputs = [_frame_input(manifest, episode, second) for second in times]
    video = inputs[0][0]
    run_dir = Path(manifest["runDir"]).resolve()
    files = [item[3] for item in inputs]
    target = safe_path(f"evidence/ep-{episode}/sequence-{int(round(times[0]*1000))}-"
                       f"{int(round(times[-1]*1000))}-{count}-{video['sha256'][:12]}.jpg", run_dir, exists=False)
    with _sequence_budget(run_dir, files, check):
        frames = [extract_frame(manifest, episode, second, check, _budget_reserved=True) for second in times]
        portrait = video.get("height", 0) > video.get("width", 0)
        width, height = (216, 384) if portrait else (320, 180)
        columns = min(4, count)
        board = Image.new("RGB", (columns * width, math.ceil(count / columns) * (height + 24)), "white")
        draw = ImageDraw.Draw(board)
        for index, frame in enumerate(frames):
            check()
            with Image.open(frame["file"]) as image:
                image.thumbnail((width, height))
                x, y = (index % columns) * width, (index // columns) * (height + 24)
                board.paste(image, (x, y))
                draw.text((x + 4, y + height), f"EP {episode}  {frame['timeSeconds']:.3f}s", fill="black")
        descriptor, temporary = tempfile.mkstemp(prefix=".sequence-", suffix=".jpg", dir=target.parent)
        os.close(descriptor)
        try:
            board.save(temporary, quality=90)
            check()
            _frame_input(manifest, episode, start)
            board_sha = sha256(Path(temporary))
            os.replace(temporary, target)
        finally:
            Path(temporary).unlink(missing_ok=True)
            board.close()
    return {"kind": "frame_sequence", "episode": episode, "start": times[0], "end": times[-1],
            "count": count, "board": str(target), "boardSha256": board_sha, "frames": frames,
            "warning": "导航图用于定位动作顺序；核对姓名或细节时查看对应原尺寸帧"}


def initial_overview(manifest: dict, episode: int, check: Callable[[], None]) -> dict:
    """An overview is a navigation aid; original frames remain available for actual reading."""
    from PIL import Image, ImageDraw
    video = next(v for v in manifest["videos"] if v["episode"] == episode)
    # Bounded overview selection does not assert complete plot/subtitle coverage.
    # Twelve evenly distributed navigation frames are enough to locate a
    # scene while keeping the model's evidence index small.  Full-size frames
    # remain available through the bounded on-demand frame tool.
    count = min(12, max(3, math.ceil(video["durationSeconds"] / 12)))
    times = sorted({round(min(video["durationSeconds"] - 0.01, i * video["durationSeconds"] / count), 3)
                    for i in range(count)} | {round(max(0, video["durationSeconds"] - offset), 3)
                                             for offset in (0.1, 3, 6)})
    frames = [extract_frame(manifest, episode, second, check) for second in times]
    # Portrait drama frames became only ~108px wide in the old landscape
    # cells, hiding entrances and title cards even as navigation. Preserve
    # orientation here; native files are still the authority for text/actions.
    portrait = video.get("height", 0) > video.get("width", 0)
    width, height, columns = (216, 384, 4) if portrait else (320, 180, 4)
    board = Image.new("RGB", (columns * width, math.ceil(len(frames) / columns) * (height + 24)), "white")
    draw = ImageDraw.Draw(board)
    for i, frame in enumerate(frames):
        check()
        with Image.open(frame["file"]) as image:
            image.thumbnail((width, height))
            x, y = (i % columns) * width, (i // columns) * (height + 24)
            board.paste(image, (x, y)); draw.text((x + 4, y + height), f"EP {episode}  {frame['timeSeconds']:.3f}s", fill="black")
    target = Path(manifest["runDir"]) / "evidence" / f"ep-{episode}" / "overview.jpg"
    board.save(target, quality=90)
    # Keep evidence already extracted. Deleting it made a reviewer spend its
    # supplement budget recreating known frames and could invalidate earlier
    # references on resume. Prompt indexes, not file deletion, bound context.
    return {"overview": str(target), "frames": frames,
            "warning": "仅定位时间，不能用拼图替代原尺寸画面核字；疑点必须继续抽帧并view_image"}


def collect_frames(run_dir: Path, manifest: dict) -> list[dict]:
    from compact_evidence import evidence_id
    videos = {v["episode"]: v for v in manifest.get("videos", [])}
    records = []
    frame_hashes = _frame_sha_cache(run_dir, manifest)
    frame_hashes.count("collectCalls")
    for file in (run_dir / "evidence").glob("ep-*/frame-*.json"):
        # Older OCR hint caches shared the frame- prefix. They are advisory
        # text, never image sidecars or admissible frame evidence. Keep those
        # files intact while validating every actual frame record strictly.
        if re.fullmatch(r"frame-text-hints-[0-9a-f]{32}\.json", file.name):
            continue
        item = json.loads(file.read_text())
        video = videos.get(item.get("episode"))
        image = safe_path(item.get("file", ""), run_dir)
        if not video or item.get("kind") != "frame" or item.get("videoSha256") != video["sha256"]:
            raise ValueError("画面证据与当前视频不匹配")
        # Paths, source binding, sidecar JSON, time and evidence IDs are still
        # checked every time. Only unchanged regular image bytes reuse SHA.
        if item.get("sha256") != frame_hashes.digest_frame(item.get("file", ""), item["episode"]) or not 0 <= item.get("timeSeconds", -1) < video["durationSeconds"]:
            raise ValueError("画面证据校验失败")
        frame_hashes.count("frameRecords")
        records.append({**item, "evidenceId": evidence_id(item)})
    return records


def workbook_rows(path: Path, canonical: dict | None = None) -> list[dict]:
    from canonical_xlsx import rows
    return rows(path, canonical)


def validate_subtitles(items: list[dict], manifest: dict, source_root: Path) -> list[dict]:
    videos = {v["episode"]: v for v in manifest["videos"]}
    accepted = []
    for item in items:
        video = videos.get(item.get("episode"))
        if not video or item.get("videoSha256") != video["sha256"]:
            raise ValueError("字幕缓存未绑定本次原视频SHA，禁止复用")
        path = safe_path(item.get("path", ""), source_root)
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("videoSha256") != video["sha256"]:
            raise ValueError("字幕证据文件缺少匹配的视频SHA")
        segments = data.get("segments")
        if not isinstance(segments, list):
            raise ValueError("字幕证据缺少时间段")
        for segment in segments:
            if not isinstance(segment.get("text"), str) or not 0 <= segment.get("start", -1) <= segment.get("end", -1) <= video["durationSeconds"] + 0.1:
                raise ValueError("字幕时间或内容无效")
        accepted.append({"kind": "subtitle", "episode": video["episode"], "file": str(path), "sha256": sha256(path), "data": data})
    return accepted


def collect_subtitles(run_dir: Path, manifest: dict) -> list[dict]:
    from compact_evidence import evidence_id
    videos = {video["episode"]: video for video in manifest.get("videos", [])}
    accepted = []
    for path in (run_dir / "evidence").glob("ep-*/subtitle-*.json"):
        path = safe_path(path, run_dir)
        data = json.loads(path.read_text(encoding="utf-8"))
        video = videos.get(data.get("episode"))
        if not video or data.get("videoSha256") != video["sha256"] or not isinstance(data.get("segments"), list):
            raise ValueError("工具字幕缓存与原视频不匹配")
        for segment in data["segments"]:
            if not isinstance(segment.get("text"), str) or not 0 <= segment.get("start", -1) <= segment.get("end", -1) <= video["durationSeconds"] + 0.1:
                raise ValueError("工具字幕时间段无效")
        record = {"kind": "subtitle", "episode": video["episode"], "file": str(path), "sha256": sha256(path), "data": data}
        accepted.append({**record, "segmentIds": [evidence_id(record, segment_index=index) for index in range(len(data["segments"]))]})
    return accepted


def request_transcription(manifest: dict, episode: int, start: float, end: float | None, timeout=600) -> dict:
    """Sandbox-side request: no networking and no access to service credentials."""
    video = next((v for v in manifest["videos"] if v["episode"] == episode), None)
    if video is None:
        raise ValueError("字幕请求集号不存在")
    end = min(video["durationSeconds"], start + 120) if end is None else end
    if not all(math.isfinite(value) for value in (start, end)) or not 0 <= start < end <= video["durationSeconds"] or end - start > 180:
        raise ValueError("每次转写选择实际视频内不超过180秒的片段")
    run_dir = Path(manifest["runDir"]).resolve()
    identifier = uuid.uuid4().hex
    request = {"id": identifier, "episode": episode, "start": start, "end": end, "videoSha256": video["sha256"]}
    scope = os.environ.get('OUTLINE_MEDIA_SCOPE', 'primary')
    if scope.startswith('domain-'):
        budget = json.loads(frame_budget_path(run_dir, scope).read_text())
        if not isinstance(budget.get('session'), str) or not budget['session']:
            raise ValueError('分域转写缺当前真实会话预算绑定')
        request['domainSourceOwner'] = {'scope': scope, 'session': budget['session']}
    write_json(run_dir / "tools" / "requests" / (identifier + ".json"), request)
    result = run_dir / "tools" / "results" / (identifier + ".json")
    deadline = time.monotonic() + timeout
    while not result.is_file():
        if time.monotonic() >= deadline:
            raise TimeoutError("内部语音转写未在时限内返回，可保留疑点并继续核对其他内容")
        time.sleep(0.2)
    response = json.loads(result.read_text(encoding="utf-8"))
    if response.get("status") != "completed":
        raise ValueError(response.get("error", "语音转写失败"))
    return response["evidence"]


def validate_asr_profile(profile):
    if not isinstance(profile, dict) or not isinstance(profile.get("version"), str):
        raise ValueError("语音服务缺少识别配置版本，请先升级ASR服务")
    settings = {key: value for key, value in profile.items() if key != "id"}
    encoded = json.dumps(settings, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    if len(encoded) > 16384 or profile.get("id") != hashlib.sha256(encoded).hexdigest():
        raise ValueError("语音服务识别配置校验失败")
    return profile


def asr_profile_http():
    origin = os.environ.get("OUTLINE_ASR_URL", "http://asr:8000").rstrip("/")
    with urllib.request.urlopen(origin + "/health", timeout=8) as response:
        data = json.loads(response.read(32768))
    if not isinstance(data, dict) or data.get("ready") is not True:
        raise ValueError("语音服务尚未准备好")
    return validate_asr_profile(data.get("profile"))


def current_asr_profile(check):
    # Query before every cache lookup so a service/model configuration change
    # cannot reuse an old empty result. The owned child remains cancellable.
    raw = run_process([sys.executable, str(Path(__file__).resolve()), "_asr-profile"], check, timeout=10)
    return validate_asr_profile(json.loads(raw))


def asr_metadata(data, profile, maximum_duration):
    if not isinstance(data, dict) or data.get("profile") != profile:
        raise ValueError("语音识别结果与当前配置版本不匹配，请检查ASR服务升级")
    duration, after_vad = data.get("duration"), data.get("durationAfterVad")
    if (any(type(value) not in {int, float} or not math.isfinite(value) for value in (duration, after_vad))
            or not 0 < duration <= maximum_duration + 0.1 or not 0 <= after_vad <= duration + 0.1):
        raise ValueError("语音服务缺少有效的音频及VAD时长诊断")
    segments = data.get("segments")
    if (not isinstance(segments, list) or any(not isinstance(row, dict) or not isinstance(row.get("text"), str)
                                            for row in segments)):
        raise ValueError("语音服务缺少有效字幕时间段，不能作为空转写保存")
    has_text = any(row["text"].strip() for row in segments)
    status = "text_detected" if has_text else "uncertain"
    reason = None if has_text else ("vad_removed_all_audio" if after_vad == 0 else "no_text_after_vad")
    if data.get("recognitionStatus") != status or data.get("emptyReason") != reason:
        raise ValueError("语音服务识别状态与字幕内容不一致")
    metadata = {"profile": profile, "duration": duration, "durationAfterVad": after_vad,
                "recognitionStatus": status, "emptyReason": reason}
    diagnostics = data.get("segmentDiagnostics")
    if profile.get("version") == "whisper-asr-v3-boundary" or diagnostics is not None:
        if (not isinstance(diagnostics, dict)
                or set(diagnostics) != {"clippedEndCount", "discardedStartOutsideCount"}
                or any(type(value) is not int or not 0 <= value <= 100000
                       for value in diagnostics.values())):
            raise ValueError("语音服务缺少有效的字幕边界诊断")
        metadata["segmentDiagnostics"] = diagnostics
    return metadata


def asr_boundary_window(data, video_duration):
    """Locate a disclosed decoder boundary anomaly; this is not plot evidence."""
    diagnostics = data.get("segmentDiagnostics")
    if diagnostics is None:
        return None
    if (not isinstance(diagnostics, dict)
            or set(diagnostics) != {"clippedEndCount", "discardedStartOutsideCount"}
            or any(type(value) is not int or not 0 <= value <= 100000 for value in diagnostics.values())):
        raise ValueError("字幕边界诊断无效")
    if not any(diagnostics.values()):
        return None
    start, duration = data.get("start"), data.get("duration")
    if (any(type(value) not in {int, float} or not math.isfinite(value)
            for value in (start, duration)) or start < 0 or duration <= 0
            or start + duration > video_duration + 0.1):
        raise ValueError("字幕边界诊断缺少匹配的原视频时间窗")
    end = min(video_duration, start + duration)
    return {"start": round(max(start, end - 20), 3), "end": round(end, 3)}


def transcribe_segment(manifest: dict, request: dict, check: Callable[[], None], *, asr_timeout: float = 540) -> dict:
    video = next((v for v in manifest["videos"] if v["episode"] == request.get("episode")), None)
    start, end = request.get("start"), request.get("end")
    if not video or request.get("videoSha256") != video["sha256"] or not video.get("hasAudio"):
        raise ValueError("转写请求缺少匹配原视频或该片段没有音轨")
    if any(type(value) not in {int, float} or not math.isfinite(value) for value in (start, end)) or not 0 <= start < end <= video["durationSeconds"] or end - start > 180:
        raise ValueError("转写范围不合法")
    source = safe_path(video["path"], Path(manifest["sourceRoot"]))
    stat = source.stat()
    if [stat.st_size, stat.st_mtime_ns] != video["sourceStat"]:
        raise ValueError("转写原视频已改变")
    if type(asr_timeout) not in {int, float} or not math.isfinite(asr_timeout) or asr_timeout < 1:
        raise ValueError("语音转写等待时限无效")
    check()
    profile = current_asr_profile(check)
    run_dir = Path(manifest["runDir"]).resolve()
    stamp = hashlib.sha256(json.dumps([video["sha256"], start, end, profile["id"]], separators=(",", ":")).encode()).hexdigest()[:24]
    file = safe_path(f"evidence/ep-{video['episode']}/subtitle-{stamp}.json", run_dir, exists=False)
    if not file.exists():
        file.parent.mkdir(parents=True, exist_ok=True)
        audio = file.with_suffix(".wav")
        try:
            run_process(["ffmpeg", "-nostdin", "-v", "error", "-threads", "1", "-filter_threads", "1",
                         "-ss", str(start), "-i", str(source), "-t", str(end-start),
                         "-vn", "-ac", "1", "-ar", "16000", "-threads", "1", "-y", str(audio)], check)
            # The HTTP request runs in an owned child: stop terminates it immediately, closing ASR's connection.
            raw = run_process([sys.executable, str(Path(__file__).resolve()), "_asr-http", "--audio", str(audio),
                               "--profile-id", profile["id"]],
                              check, timeout=asr_timeout)
            data = json.loads(raw)
            metadata = asr_metadata(data, profile, end-start)
            segments = []
            for segment in data.get("segments", []):
                local_start, local_end = segment.get("start"), segment.get("end")
                if any(type(value) not in {int, float} or not math.isfinite(value) for value in (local_start, local_end)) or not 0 <= local_start <= local_end <= end-start+0.1 or not isinstance(segment.get("text"), str):
                    raise ValueError("语音服务返回了无效字幕时间段")
                record = {"start": round(start + local_start, 3), "end": round(min(end, start + local_end), 3), "text": segment["text"]}
                for key in ("avgLogProbability", "noSpeechProbability", "compressionRatio"):
                    if key in segment:
                        value = segment[key]
                        if type(value) not in {int, float} or not math.isfinite(value):
                            raise ValueError("语音服务返回了无效置信诊断")
                        record[key] = value
                segments.append(record)
            data = {"episode": video["episode"], "videoSha256": video["sha256"], "source": "asr", "start": start, "end": end,
                    "segments": segments, **metadata,
                    "warning": "语音识别可能误写人名；边界诊断中的越界内容已隔离，异常尾窗须核对原画面；空结果不表示没有对白，需与画面字幕和称呼交叉核对"}
            write_json(file, data)
        finally:
            audio.unlink(missing_ok=True)
    data = json.loads(file.read_text(encoding="utf-8"))
    if (data.get("episode") != video["episode"] or data.get("videoSha256") != video["sha256"]
            or data.get("start") != start or data.get("end") != end):
        raise ValueError("工具字幕缓存与原视频或请求时间不匹配")
    asr_metadata(data, profile, end-start)
    for segment in data["segments"]:
        first, last = segment.get("start"), segment.get("end")
        if (any(type(value) not in {int, float} or not math.isfinite(value) for value in (first, last))
                or not start <= first <= last <= end + 0.1):
            raise ValueError("工具字幕缓存包含无效时间段")
    record = {"kind": "subtitle", "episode": video["episode"], "file": str(file), "sha256": sha256(file), "data": data}
    from compact_evidence import evidence_id
    return {**record, "segmentIds": [evidence_id(record, segment_index=index) for index in range(len(data["segments"]))]}


def prefetch_subtitles(manifest: dict, episode: int, check: Callable[[], None], *, asr_timeout: float = 90) -> dict:
    """Prefetch full audio, then inspect one under-covered tail without rewriting evidence.

    A missing text span can also be silence; coverage diagnostics report
    uncertainty, never assert that untranscribed dialogue necessarily exists.
    Existing source-bound segment caches remain separate and are reused.
    """
    check()
    video = next((item for item in manifest["videos"] if item["episode"] == episode), None)
    if video is None:
        raise ValueError("字幕预取集号不存在")
    duration = video.get("durationSeconds")
    if type(duration) not in {int, float} or not math.isfinite(duration) or duration <= 0:
        raise ValueError("字幕预取视频时长无效")
    coverage = {"episode": episode, "durationSeconds": duration, "hasAudio": bool(video.get("hasAudio")),
                "initialLastTextEndSeconds": None, "initialTailGapSeconds": None,
                "tailSupplementRequested": False, "tailWindow": None,
                "tailSupplementSkippedReason": None, "lastTextEndSeconds": None,
                "tailGapSeconds": None, "tailCoverageUncertain": False}
    coverage["timestampBoundaryWindows"] = []
    if not video.get("hasAudio"):
        coverage["tailSupplementSkippedReason"] = "no_audio"
        return {"evidence": [], "coverage": coverage}
    run_dir = Path(manifest["runDir"]).resolve()
    evidence, windows = [], []

    def fetch(start, end):
        check()
        item = transcribe_segment(manifest, {"episode": episode, "videoSha256": video["sha256"],
                                            "start": start, "end": end}, check, asr_timeout=asr_timeout)
        # Verify cached results as well as fresh ASR: never infer coverage
        # from an unbound file, stale video, or a blank timestamp-only segment.
        path = safe_path(item["file"], run_dir)
        payload = json.loads(path.read_text(encoding="utf-8"))
        if (item.get("kind") != "subtitle" or item.get("episode") != episode
                or item.get("sha256") != sha256(path) or item.get("data") != payload
                or payload.get("episode") != episode or payload.get("videoSha256") != video["sha256"]
                or payload.get("start") != start or payload.get("end") != end
                or not isinstance(payload.get("segments"), list)):
            raise ValueError("字幕预取缓存与原视频或请求时间不匹配")
        for segment in payload["segments"]:
            if not isinstance(segment, dict):
                raise ValueError("字幕预取缓存包含无效时间段")
            first, last = segment.get("start"), segment.get("end")
            if (not isinstance(segment.get("text"), str)
                    or any(type(value) not in {int, float} or not math.isfinite(value) for value in (first, last))
                    or not start <= first <= last <= end + 0.1):
                raise ValueError("字幕预取缓存时间或内容无效")
        boundary = asr_boundary_window(payload, duration)
        if boundary is not None and boundary not in coverage["timestampBoundaryWindows"]:
            coverage["timestampBoundaryWindows"].append(boundary)
        check()
        evidence.append(item)
        windows.append((start, end))

    def last_text_end():
        ends = [min(duration, segment["end"]) for item in evidence for segment in item["data"]["segments"]
                if segment["text"].strip()]
        return max(ends) if ends else None

    start = 0.0
    while start < duration:
        end = min(start + 180, duration)
        fetch(start, end)
        start = end
    initial_last = last_text_end()
    initial_gap = duration - (initial_last if initial_last is not None else 0)
    coverage.update(initialLastTextEndSeconds=initial_last, initialTailGapSeconds=round(initial_gap, 3))
    if initial_gap > 12:
        tail_start = max(0.0, duration - 20)
        coverage["tailWindow"] = {"start": tail_start, "end": duration}
        if (tail_start, duration) in windows:
            coverage["tailSupplementSkippedReason"] = "same_as_full_segment"
        else:
            coverage["tailSupplementRequested"] = True
            fetch(tail_start, duration)
    else:
        coverage["tailSupplementSkippedReason"] = "tail_gap_within_threshold"
    final_last = last_text_end()
    final_gap = duration - (final_last if final_last is not None else 0)
    boundary_windows = []
    for item in evidence:
        window = asr_boundary_window(item["data"], duration)
        if window is not None and window not in boundary_windows:
            boundary_windows.append(window)
    coverage.update(lastTextEndSeconds=final_last, tailGapSeconds=round(final_gap, 3),
                    tailCoverageUncertain=final_gap > 12 or bool(boundary_windows),
                    timestampBoundaryWindows=sorted(boundary_windows, key=lambda row: row["start"]))
    return {"evidence": evidence, "coverage": coverage}


def service_transcription_requests(manifest: dict, check: Callable[[], None]) -> None:
    """Runner-side bounded broker, called by the RPC monitor outside the model sandbox."""
    run_dir = Path(manifest["runDir"]).resolve()
    for file in sorted((run_dir / "tools" / "requests").glob("*.json")):
        check()
        if len(file.stem) != 32 or any(char not in "0123456789abcdef" for char in file.stem):
            continue
        destination = safe_path(f"tools/results/{file.name}", run_dir, exists=False)
        if destination.exists():
            continue
        try:
            request = json.loads(safe_path(file, run_dir).read_text(encoding="utf-8"))
            if request.get("id") != file.stem:
                raise ValueError("转写请求身份不匹配")
            owner = request.get('domainSourceOwner')
            if owner is not None:
                if (not isinstance(owner, dict) or set(owner) != {'scope', 'session'}
                        or not isinstance(owner['scope'], str) or not owner['scope'].startswith('domain-')
                        or not isinstance(owner['session'], str) or not owner['session']):
                    raise ValueError('分域转写来源owner无效')
                budget = json.loads(frame_budget_path(run_dir, owner['scope']).read_text())
                if budget.get('session') != owner['session']:
                    raise ValueError('分域转写未绑定当前scope实际回合')
            evidence = transcribe_segment(manifest, request, check)
            response = {"status": "completed", "evidence": evidence}
            if owner is not None:
                response['domainSourceAccess'] = {'requestId': request['id'],
                    'requestSha256': hashlib.sha256(file.read_bytes()).hexdigest(),
                    'scope': owner['scope'], 'session': owner['session'],
                    'episode': request['episode'], 'videoSha256': request['videoSha256'],
                    'start': request['start'], 'end': request['end'],
                    'evidenceFile': evidence['file'], 'evidenceSha256': evidence['sha256']}
        except (ValueError, TimeoutError, OSError) as error:
            # Cancellation exceptions from the runner are intentionally not swallowed.
            response = {"status": "failed", "error": str(error)}
        check()
        write_json(destination, response)


def asr_http(audio: Path, profile_id=None):
    boundary = "outline" + uuid.uuid4().hex
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"audio.wav\"\r\n"
            "Content-Type: audio/wav\r\n\r\n").encode() + audio.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    origin = os.environ.get("OUTLINE_ASR_URL", "http://asr:8000").rstrip("/")
    headers = {"Content-Type": "multipart/form-data; boundary=" + boundary}
    if profile_id is not None:
        if not isinstance(profile_id, str) or len(profile_id) != 64 or any(c not in "0123456789abcdef" for c in profile_id):
            raise ValueError("语音识别配置ID无效")
        headers["X-Outline-ASR-Profile"] = profile_id
    request = urllib.request.Request(origin + "/transcribe", data=body, headers=headers, method="POST")
    with urllib.request.urlopen(request, timeout=520) as response:
        return json.loads(response.read(16 * 1024 * 1024))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    frame = commands.add_parser("frame")
    frame.add_argument("--context", type=Path, required=True)
    frame.add_argument("--episode", type=int, required=True)
    frame.add_argument("--time", type=float, required=True)
    sequence = commands.add_parser("sequence", help="最多4秒的原尺寸连续帧和毫秒标签导航图")
    sequence.add_argument("--context", type=Path, required=True)
    sequence.add_argument("--episode", type=int, required=True)
    sequence.add_argument("--start", type=float, required=True)
    sequence.add_argument("--end", type=float, required=True, help="最后一张帧的时间，必须早于视频末尾")
    sequence.add_argument("--count", type=int, default=6)
    sheet = commands.add_parser("xlsx")
    sheet.add_argument("--context", type=Path, required=True)
    sheet.add_argument("--path", required=True)
    transcribe = commands.add_parser("transcribe")
    transcribe.add_argument("--context", type=Path, required=True)
    transcribe.add_argument("--episode", type=int, required=True)
    transcribe.add_argument("--start", type=float, default=0)
    transcribe.add_argument("--end", type=float)
    http = commands.add_parser("_asr-http")
    http.add_argument("--audio", type=Path, required=True)
    http.add_argument("--profile-id")
    commands.add_parser("_asr-profile")
    args = parser.parse_args()
    if args.command == "_asr-profile":
        print(json.dumps(asr_profile_http(), ensure_ascii=False))
        return
    if args.command == "_asr-http":
        print(json.dumps(asr_http(args.audio, args.profile_id), ensure_ascii=False))
        return
    manifest = json.loads(args.context.read_text())
    if args.command == "frame":
        result = extract_frame(manifest, args.episode, args.time, lambda: None)
    elif args.command == "sequence":
        cancelled = False
        def interrupt_sequence(_signum, _frame):
            # Never unwind Popen while it is still registering its child: an
            # orphan ffmpeg could recreate a JPEG after the batch rollback.
            nonlocal cancelled
            cancelled = True
        def check_sequence():
            if cancelled:
                raise InterruptedError("连续抽帧已取消")
        previous_handler = signal.signal(signal.SIGTERM, interrupt_sequence)
        try:
            result = extract_sequence(manifest, args.episode, args.start, args.end, check_sequence, args.count)
        finally:
            signal.signal(signal.SIGTERM, previous_handler)
    elif args.command == "transcribe":
        result = request_transcription(manifest, args.episode, args.start, args.end)
    else:
        result = workbook_rows(safe_path(args.path, Path(manifest["sourceRoot"])))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
