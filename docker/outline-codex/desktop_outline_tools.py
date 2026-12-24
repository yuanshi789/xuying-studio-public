"""Small, deterministic media and body tools for a file-based Codex run.

The context pins source videos by SHA256. Sources are opened read-only; all
generated files and the append-only media action log stay inside this run.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import stat
import subprocess
import sys
import time
import unicodedata
import uuid

from PIL import Image, ImageDraw

TARGETS = {"summary": 50, "synopsis": 200, "content": 500}
BODY_KEYS = {"kind", "episode", *TARGETS, "notes"}
MAX_STRIP_FRAMES = 16
OBSERVE_TIMEOUT_SECONDS = 180


def now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _number(value, label):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(label + " must be a finite number")
    return float(value)


def _identity(value):
    return value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns


def _sha256(path):
    result = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def _json_read(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "r", encoding="utf-8") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > 16 * 1024 * 1024:
            raise ValueError("JSON input must be a regular file of at most 16 MiB")
        return json.load(source, parse_constant=lambda value: (_ for _ in ()).throw(ValueError("Invalid JSON number: " + value)))


class DesktopTools:
    def __init__(self, context_path):
        path = Path(context_path)
        if not path.is_absolute() or ".." in path.parts:
            raise ValueError("context must be an absolute path")
        self.context = _json_read(path)
        if not isinstance(self.context, dict):
            raise ValueError("context must be a JSON object")
        self.source_root = self._root("sourceRoot")
        self.run_dir = self._root("runDir")
        if self.run_dir == self.source_root or self.run_dir.is_relative_to(self.source_root):
            raise ValueError("runDir must be outside the read-only sourceRoot")
        self._run_path(path)
        self.tolerance = self.context.get("tolerancePercent", 10)
        if type(self.tolerance) is not int or not 0 <= self.tolerance < 100:
            raise ValueError("tolerancePercent must be an integer from 0 to 99")
        rows = self.context.get("videos")
        if not isinstance(rows, list):
            raise ValueError("videos must be an array")
        self.videos = {}
        for video in rows:
            if not isinstance(video, dict) or type(video.get("episode")) is not int or video["episode"] < 1:
                raise ValueError("video episode must be a positive integer")
            if video["episode"] in self.videos:
                raise ValueError("video episode is duplicated")
            digest = video.get("sha256")
            if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
                raise ValueError("video SHA256 is invalid")
            if _number(video.get("durationSeconds"), "durationSeconds") <= 0:
                raise ValueError("video duration must be positive")
            self.videos[video["episode"]] = video

    def _root(self, key):
        value = self.context.get(key)
        if not isinstance(value, str) or not Path(value).is_absolute() or ".." in Path(value).parts:
            raise ValueError(key + " must be an absolute directory")
        result = Path(value).resolve(strict=True)
        if not result.is_dir():
            raise ValueError(key + " is not a directory")
        return result

    @staticmethod
    def _inside(path, root):
        if ".." in path.parts or not path.is_relative_to(root):
            raise ValueError("path is outside its permitted directory")
        current = root
        for component in path.relative_to(root).parts:
            current /= component
            if current.is_symlink():
                raise ValueError("symlink paths are not permitted")
        if not path.resolve().is_relative_to(root):
            raise ValueError("resolved path is outside its permitted directory")
        return path

    def _run_path(self, path):
        path = Path(path)
        if not path.is_absolute():
            path = self.run_dir / path
        self._inside(path, self.run_dir)
        if path.resolve().is_relative_to(self.source_root):
            raise ValueError("outputs cannot enter sourceRoot")
        return path

    def _directory(self, relative):
        path = self._run_path(relative)
        path.mkdir(parents=True, exist_ok=True)
        return self._run_path(path)

    def _write_json(self, path, value):
        path = self._run_path(path)
        temporary = self._run_path(path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp"))
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as target:
                json.dump(value, target, ensure_ascii=False, allow_nan=False)
                target.flush()
                os.fsync(target.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    def _log(self, record):
        path = self._run_path("desktop-media-actions.jsonl")
        descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "a", encoding="utf-8") as target:
            if not stat.S_ISREG(os.fstat(target.fileno()).st_mode):
                raise ValueError("media action log is not a regular file")
            fcntl.flock(target, fcntl.LOCK_EX)
            target.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")
            target.flush()
            os.fsync(target.fileno())

    @contextmanager
    def _video(self, episode):
        if episode not in self.videos:
            raise ValueError("episode has no video in this context")
        video = self.videos[episode]
        path = Path(video.get("path", ""))
        if not path.is_absolute():
            raise ValueError("video path must be absolute")
        self._inside(path, self.source_root)
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            before = os.fstat(descriptor)
            if not stat.S_ISREG(before.st_mode):
                raise ValueError("video is not a regular file")
            digest = hashlib.sha256()
            while chunk := os.read(descriptor, 1024 * 1024):
                digest.update(chunk)
            if digest.hexdigest() != video["sha256"]:
                raise ValueError("video SHA256 differs from the context")
            os.lseek(descriptor, 0, os.SEEK_SET)
            self._stable_source(path, descriptor, before)
            yield video, path, descriptor
            self._stable_source(path, descriptor, before)
        finally:
            os.close(descriptor)

    def _stable_source(self, path, descriptor, before):
        self._inside(path, self.source_root)
        linked = path.stat(follow_symlinks=False)
        if (_identity(os.fstat(descriptor)) != _identity(before)
                or _identity(linked) != _identity(before)):
            raise ValueError("source video changed during the operation")

    @staticmethod
    def _time(video, seconds):
        seconds = _number(seconds, "video time")
        if not 0 <= seconds < video["durationSeconds"]:
            raise ValueError("frame time must be within the video, before its endpoint")
        return seconds

    def _decode_frame(self, video, descriptor, seconds, directory):
        seconds = self._time(video, seconds)
        output = self._run_path(directory / (f"{seconds:.6f}-" + uuid.uuid4().hex[:8] + ".png"))
        # Seek before opening the video. The inherited read-only descriptor
        # pins the validated file even if its original name is replaced.
        fd_root = "/proc/self/fd" if Path("/proc/self/fd").is_dir() else "/dev/fd"
        command = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-n",
            "-ss", f"{seconds:.9f}", "-threads", "1", "-i", f"{fd_root}/{descriptor}",
            "-map", "0:v:0", "-frames:v", "1", "-an", "-sn", "-dn",
            "-filter_threads", "1", "-filter_complex_threads", "1", "-threads", "1", str(output)]
        process = subprocess.run(command, pass_fds=(descriptor,), capture_output=True, timeout=60)
        if process.returncode or not output.is_file():
            raise ValueError("ffmpeg could not decode this frame: " + process.stderr.decode("utf-8", errors="replace")[-1200:])
        with Image.open(output) as image:
            image.verify()
        return {"episode": video["episode"], "timeSeconds": seconds, "path": str(output),
            "sha256": _sha256(output), "videoSha256": video["sha256"]}

    def _frame(self, video, descriptor, seconds, directory):
        """Reuse only exact original video bytes/time, across tool processes."""
        seconds = self._time(video, seconds)
        key = hashlib.sha256(json.dumps({"profile": "original-full-resolution-png-v1",
            "videoSha256": video["sha256"], "secondsHex": seconds.hex()},
            sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        cache = self._directory(Path("desktop-media") / "frame-cache" / key)
        lock_path = self._run_path(cache / "frame.lock")
        lock_fd = os.open(lock_path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(lock_fd, "w") as lock:
            if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
                raise ValueError("frame cache lock is not a regular file")
            fcntl.flock(lock, fcntl.LOCK_EX)
            manifest, image_path = self._run_path(cache / "frame.json"), self._run_path(cache / "frame.png")
            if manifest.is_file() and image_path.is_file():
                try:
                    saved = _json_read(manifest)
                    if (isinstance(saved, dict) and saved.get("cacheKey") == key and saved.get("videoSha256") == video["sha256"]
                            and saved.get("timeSeconds") == seconds and saved.get("path") == str(image_path)
                            and saved.get("sha256") == _sha256(image_path)):
                        with Image.open(image_path) as image:
                            image.verify()
                        return {"episode": video["episode"], "timeSeconds": seconds,
                            "path": str(image_path), "sha256": saved["sha256"],
                            "videoSha256": video["sha256"], "cacheKey": key, "cacheHit": True}
                except (OSError, ValueError, KeyError, TypeError):
                    pass
            decoded = self._decode_frame(video, descriptor, seconds, cache)
            os.replace(self._run_path(decoded["path"]), image_path)
            result = {**decoded, "path": str(image_path), "cacheKey": key, "cacheHit": False}
            self._write_json(manifest, result)
            return result

    def frame(self, episode, seconds):
        started, action_id = now(), uuid.uuid4().hex
        directory = self._directory(Path("desktop-media") / action_id)
        with self._video(episode) as (video, path, descriptor):
            result = self._frame(video, descriptor, seconds, directory)
        self._log({"actionId": action_id, "type": "frame", "videoPath": str(path),
            **result, "startedAt": started, "completedAt": now()})
        return {"ok": True, **result}

    def strip(self, episode, start, end, step, view="subtitle"):
        if view not in {"subtitle", "full"}:
            raise ValueError("strip view must be subtitle or full")
        start, end, step = (_number(value, label) for value, label in ((start, "start"), (end, "end"), (step, "step")))
        if start < 0 or end < start or step <= 0:
            raise ValueError("strip requires 0 <= start <= end and step > 0")
        frame_count = math.floor((end - start) / step + 1e-9) + 1
        if frame_count > MAX_STRIP_FRAMES:
            raise ValueError("strip exceeds 16 frames; select a shorter interval or a larger step")
        started, action_id = now(), uuid.uuid4().hex
        with self._video(episode) as (video, path, descriptor):
            self._time(video, start)
            if end >= video["durationSeconds"]:
                raise ValueError("strip end must be before the video endpoint")
            times = [start + index * step for index in range(frame_count)]
            key = hashlib.sha256(json.dumps({"profile": "exact-strip-png-v1",
                "episode": episode, "videoSha256": video["sha256"], "view": view,
                "secondsHex": [value.hex() for value in times]},
                sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            cache = self._directory(Path("desktop-media") / "strip-cache" / key)
            lock_path = self._run_path(cache / "strip.lock")
            lock_fd = os.open(lock_path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            with os.fdopen(lock_fd, "w") as lock:
                if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
                    raise ValueError("strip cache lock is not a regular file")
                fcntl.flock(lock, fcntl.LOCK_EX)
                manifest = self._run_path(cache / "strip.json")
                output = self._run_path(cache / "strip.png")
                # Pin the same original source and verify every raw frame receipt
                # even for an artifact hit. A cached collage does not prove it was viewed.
                frames = [self._frame(video, descriptor, value, cache) for value in times]
                crop = {"topFraction": .62 if view == "subtitle" else 0.0, "bottomFraction": 1.0}
                rebuild_reason = None
                result = None
                if manifest.is_file() and output.is_file():
                    try:
                        saved = _json_read(manifest)
                        frame_keys = ("episode", "timeSeconds", "path", "sha256", "videoSha256", "cacheKey")
                        if (not isinstance(saved, dict) or saved.get("stripCacheKey") != key
                                or saved.get("episode") != episode or saved.get("videoSha256") != video["sha256"]
                                or saved.get("view") != view or saved.get("crop") != crop
                                or saved.get("path") != str(output) or not isinstance(saved.get("frames"), list)
                                or [{name: row.get(name) for name in frame_keys} for row in saved["frames"]]
                                != [{name: row.get(name) for name in frame_keys} for row in frames]
                                or saved.get("sha256") != _sha256(output)):
                            rebuild_reason = "strip-artifact-or-manifest-mismatch"
                        else:
                            with Image.open(output) as image:
                                image.verify()
                            result = {**saved, "frames": frames, "cacheHit": True}
                            result.pop("cacheRebuiltReason", None)
                    except (OSError, ValueError, KeyError, TypeError, AttributeError):
                        rebuild_reason = "strip-cache-invalid"
                elif manifest.exists() or output.exists():
                    rebuild_reason = "strip-cache-incomplete"
                if result is None:
                    tiles = []
                    for frame in frames:
                        with Image.open(frame["path"]) as original:
                            image = original.convert("RGB")
                            if view == "subtitle":
                                top = math.floor(image.height * .62)
                                image = image.crop((0, top, image.width, image.height))
                            image.thumbnail((640, 640), Image.Resampling.LANCZOS)
                            tile = Image.new("RGB", (image.width, image.height + 24), "black")
                            tile.paste(image, (0, 24))
                            ImageDraw.Draw(tile).text((8, 5), f"ep {episode} | {frame['timeSeconds']:.3f}s", fill="white")
                            tiles.append(tile)
                    columns = min(4, math.ceil(math.sqrt(len(tiles))))
                    width, height = max(tile.width for tile in tiles), max(tile.height for tile in tiles)
                    collage = Image.new("RGB", (columns * width, math.ceil(len(tiles) / columns) * height), "black")
                    for index, tile in enumerate(tiles):
                        collage.paste(tile, ((index % columns) * width, (index // columns) * height))
                    temporary_output = self._run_path(cache / ("strip." + uuid.uuid4().hex + ".tmp.png"))
                    collage.save(temporary_output, format="PNG")
                    os.replace(temporary_output, output)
                    result = {"episode": episode, "path": str(output), "sha256": _sha256(output),
                        "videoSha256": video["sha256"], "frames": frames,
                        "crop": {"topFraction": .62 if view == "subtitle" else 0.0, "bottomFraction": 1.0},
                        "view": view, "stripCacheKey": key, "cacheHit": False}
                    if rebuild_reason:
                        result["cacheRebuiltReason"] = rebuild_reason
                    self._write_json(manifest, result)
        self._log({"actionId": action_id, "type": "strip", "videoPath": str(path),
            **result, "startedAt": started, "completedAt": now()})
        return {"ok": True, **result}

    def check(self, path, episodes):
        expected = self.context.get("expectedEpisodes")
        if expected is not None and (not isinstance(expected, list) or any(episode not in expected for episode in episodes)):
            raise ValueError("selected episodes are outside this task")
        value = _json_read(self._run_path(path))
        if isinstance(value, dict) and value.get("kind") == "episode_body":
            rows = [value]
        elif isinstance(value, list):
            rows = value
        elif isinstance(value, dict) and set(value) in ({"episodes"}, {"kind", "episodes"}) and value.get("kind", "episode_body_batch") == "episode_body_batch":
            rows = value["episodes"]
        else:
            return {"ok": False, "counts": [], "issues": [{"code": "structure", "detail": "expected an episode body or an episode body array/batch"}]}
        if not isinstance(rows, list):
            return {"ok": False, "counts": [], "issues": [{"code": "structure", "detail": "episodes must be an array"}]}
        counts, issues, seen = [], [], []
        for index, row in enumerate(rows):
            episode = row.get("episode") if isinstance(row, dict) else None
            prefix = {"index": index, "episode": episode}
            if not isinstance(row, dict) or set(row) != BODY_KEYS or row.get("kind") != "episode_body":
                issues.append({**prefix, "code": "structure", "detail": "body must have exactly kind, episode, summary, synopsis, content, notes"})
                continue
            if type(episode) is not int or episode not in episodes or episode in seen:
                issues.append({**prefix, "code": "episode", "detail": "episode must be selected, positive and unique"})
            else:
                seen.append(episode)
            if not isinstance(row["notes"], list) or any(not isinstance(note, str) for note in row["notes"]):
                issues.append({**prefix, "field": "notes", "code": "structure", "detail": "notes must be an array of strings"})
            result = {"episode": episode}
            for field, target in TARGETS.items():
                if not isinstance(row[field], str):
                    issues.append({**prefix, "field": field, "code": "structure", "detail": "body field must be a string"})
                    continue
                actual = sum(unicodedata.category(char)[0] in {"L", "N"} for char in row[field])
                minimum = math.ceil(target * (100 - self.tolerance) / 100)
                maximum = math.floor(target * (100 + self.tolerance) / 100)
                result[field] = {"actual": actual, "minimum": minimum, "maximum": maximum}
                if not minimum <= actual <= maximum:
                    issues.append({**prefix, "field": field, "code": "length", "actual": actual,
                        "minimum": minimum, "maximum": maximum, "detail": "repair only this field using the supplied material"})
            counts.append(result)
        for episode in episodes:
            if episode not in seen:
                issues.append({"episode": episode, "code": "missing", "detail": "selected episode is missing"})
        return {"ok": not issues, "counts": counts, "issues": issues}

    def observe(self, episode, question, start, end):
        if not isinstance(question, str) or not question.strip() or len(question) > 3000:
            raise ValueError("question must contain 1 to 3000 characters")
        start, end = _number(start, "start"), _number(end, "end")
        started, request_id = now(), uuid.uuid4().hex
        with self._video(episode) as (video, path, _descriptor):
            if not 0 <= start <= end <= video["durationSeconds"]:
                raise ValueError("observe interval exceeds the source video")
        directory = self._directory("desktop-tool-requests")
        request_path = directory / (request_id + ".json")
        result_path = directory / (request_id + ".result.json")
        request = {"requestId": request_id, "episode": episode, "question": question.strip(),
            "start": start, "end": end, "videoSha256": video["sha256"], "createdAt": started}
        self._write_json(request_path, request)
        self._log({"actionId": request_id, "type": "observe-request", "videoPath": str(path), **request})
        deadline = time.monotonic() + OBSERVE_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            if result_path.exists():
                result = _json_read(self._run_path(result_path))
                if not isinstance(result, dict) or type(result.get("ok")) is not bool:
                    raise ValueError("observe service returned an invalid result")
                self._log({"actionId": request_id, "type": "observe-result", "episode": episode,
                    "videoSha256": video["sha256"], "path": str(result_path),
                    "sha256": _sha256(result_path), "ok": result["ok"], "completedAt": now()})
                return {**result, "requestId": request_id, "resultPath": str(result_path)}
            time.sleep(min(.25, max(0, deadline - time.monotonic())))
        self._log({"actionId": request_id, "type": "observe-timeout", "episode": episode,
            "videoSha256": video["sha256"], "completedAt": now()})
        return {"ok": False, "requestId": request_id, "requestPath": str(request_path),
            "error": "observe did not return within 180 seconds; the request is preserved"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context", required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    frame = commands.add_parser("frame")
    frame.add_argument("--episode", type=int, required=True)
    frame.add_argument("--seconds", type=float, required=True)
    strip = commands.add_parser("strip")
    strip.add_argument("--episode", type=int, required=True)
    strip.add_argument("--start", type=float, required=True)
    strip.add_argument("--end", type=float, required=True)
    strip.add_argument("--step", type=float, required=True)
    strip.add_argument("--view", choices=("subtitle", "full"), default="subtitle")
    check = commands.add_parser("check")
    check.add_argument("--path", required=True)
    check.add_argument("--episodes", required=True)
    observe = commands.add_parser("observe")
    observe.add_argument("--episode", type=int, required=True)
    observe.add_argument("--question", required=True)
    observe.add_argument("--start", type=float, required=True)
    observe.add_argument("--end", type=float, required=True)
    args = parser.parse_args(argv)
    try:
        tools = DesktopTools(args.context)
        if args.command == "frame":
            result = tools.frame(args.episode, args.seconds)
        elif args.command == "strip":
            result = tools.strip(args.episode, args.start, args.end, args.step, args.view)
        elif args.command == "observe":
            result = tools.observe(args.episode, args.question, args.start, args.end)
        else:
            episodes = [int(value.strip()) for value in args.episodes.split(",")]
            if not episodes or any(value < 1 for value in episodes) or len(episodes) != len(set(episodes)):
                raise ValueError("episodes must be a comma-separated list of unique positive integers")
            result = tools.check(args.path, episodes)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return 0 if result["ok"] else 1
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
