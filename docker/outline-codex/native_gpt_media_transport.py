"""Local media source reader backed entirely by gpt-6.1-sol/max.

The model receives a bounded, source-bound set of PNG frames and the server's
ASR transcript. The MP4 itself never leaves the runner. This client keeps the
source workflow's interface so the evidence and bounded-repair contracts remain
unchanged while the actual role is switched to GPT.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
import time
import uuid
import os
import fcntl
import stat
import subprocess
import tempfile
import threading

from PIL import Image
from desktop_outline_tools import DesktopTools, _json_read, _sha256

import media_tools as media
from direct_review_transport import DirectReviewClient
from run_store import RunnerError, RunCancelled
from native_video_evidence import desktop_gpt_source_enabled
import validation as v

MODEL = "gpt-6.1-sol"
EFFORT = "max"
PROFILE = "native-gpt-local-media-v1"
MEDIA_PROFILE = "gpt-local-frames-asr-v1"
PROVIDER = "https://sub2.xlbby.com"
MAX_FRAMES = 12


class NativeMediaTimeout(RunnerError):
    """Local media preparation failed before the provider request was sent."""

    def __init__(self, message):
        super().__init__("TURN_TIMEOUT", message, 504)
        self.timeout_origin = "local_media"


def wait_native_retry(context, deadline, attempt, disposition, check):
    """Cancellable finite backoff for a proven incomplete GPT transport."""
    check()
    header = disposition.get("retryAfterSeconds") if isinstance(disposition, dict) else None
    delay = header if isinstance(header, (int, float)) and math.isfinite(header) and header >= 0 else min(2., .5 * 2**attempt)
    target = min(deadline, time.monotonic() + delay)
    while time.monotonic() < target:
        check()
        time.sleep(min(.05, target - time.monotonic()))
    check()
    if time.monotonic() >= deadline:
        raise RunnerError("TURN_TIMEOUT", "GPT原文来源恢复等待已达到原阶段时间预算", 504)
    return {"requestedBackoffSeconds": delay, "backoffSeconds": round(max(0., delay), 3)}


def _authorized_windows(duration: float, windows=None) -> list[dict]:
    if type(duration) not in (int, float) or not math.isfinite(duration) or duration <= 0:
        raise RunnerError("INVALID_MEDIA", "视频时长无效", 422)
    if windows is None:
        return [{"start": 0.0, "end": duration}]
    if not isinstance(windows, list) or not windows:
        raise RunnerError("INVALID_SOURCE_WINDOW", "补证缺少显式授权媒体窗口", 422)
    intervals = []
    for row in windows:
        if not isinstance(row, dict) or set(row) != {"start", "end"}:
            raise RunnerError("INVALID_SOURCE_WINDOW", "授权媒体窗口结构无效", 422)
        start, end = row["start"], row["end"]
        if (any(type(value) not in (int, float) or not math.isfinite(value) for value in (start, end))
                or not 0 <= start <= end <= duration or start >= duration):
            raise RunnerError("INVALID_SOURCE_WINDOW", "授权媒体窗口超出原视频", 422)
        intervals.append({"start": start, "end": end})
    merged = []
    for row in sorted(intervals, key=lambda row: (row["start"], row["end"])):
        if merged and row["start"] <= merged[-1]["end"]:
            merged[-1]["end"] = max(merged[-1]["end"], row["end"])
        else:
            merged.append(dict(row))
    if len(merged) > MAX_FRAMES:
        raise RunnerError("INPUT_BUDGET_EXCEEDED", "不连续补证窗口超过画面预算，不能省略授权窗口", 422)
    return merged


def _times(duration: float, windows=None, focus_windows=None, *, visual_start=0.0, visual_end=None) -> list[float]:
    """Fit endpoint/whole-window sampling into one strict request budget."""
    intervals = _authorized_windows(duration, windows)
    if visual_end is None:
        visual_end = (math.ceil(duration * 1000) - 1) / 1000
    if (any(type(value) not in (int, float) or not math.isfinite(value) for value in (visual_start, visual_end))
            or not 0 <= visual_start <= visual_end < duration):
        raise RunnerError("INVALID_VIDEO_TIMELINE", "画面采样缺少真实原帧时间上限", 422)
    def bounds(row):
        first = math.ceil(max(row['start'], visual_start) * 1000) / 1000
        # extract_frame rounds milliseconds. Floor the measured decoded PTS
        # first so its conversion can never seek after the last actual frame.
        last = math.floor(min(row['end'], visual_end) * 1000) / 1000
        if first > last:
            raise RunnerError('NO_VISUAL_SOURCE_IN_WINDOW', '授权/风险窗口没有可用的真实原帧，不能扩大窗口或用音轨尾部冒充画面', 422)
        return first, last
    budget = min(MAX_FRAMES, max(4, math.ceil(duration / 12))) if windows is None else MAX_FRAMES
    allocated = [1] * len(intervals)
    for _ in range(budget - len(intervals)):
        index = max(range(len(intervals)), key=lambda index:
                    (intervals[index]["end"] - intervals[index]["start"]) / allocated[index])
        allocated[index] += 1
    times = set()
    for window, count in zip(intervals, allocated):
        # media_tools uses integer-millisecond timestamps. Never round a frame
        # out of its authorized window or to the exact video end.
        first, last = bounds(window)
        points = [(first + last) / 2] if count == 1 else [first + (last - first) * i / (count - 1) for i in range(count)]
        times.update(round(min(last, max(first, point)), 3) for point in points)
    if focus_windows is None:
        return sorted(times)
    focused = _authorized_windows(duration, focus_windows)
    if not all(any(allowed['start'] <= row['start'] <= row['end'] <= allowed['end']
                   for allowed in intervals) for row in focused):
        raise RunnerError('INVALID_SOURCE_WINDOW', '重点取证窗口不在授权范围内', 422)
    # Broad structural issues must not erase the precise risk windows when
    # authorization intervals are merged. Reserve one frame in every scope,
    # then add focus endpoints and fill with the ordinary coverage points.
    selected = {round(sum(bounds(row)) / 2, 3) for row in intervals + focused}
    if len(selected) > MAX_FRAMES:
        raise RunnerError('INPUT_BUDGET_EXCEEDED', '授权与重点窗口超过单次画面预算', 422)
    prioritized = [point for row in focused for point in bounds(row)] + sorted(times)
    for point in prioritized:
        if len(selected) >= MAX_FRAMES:
            break
        selected.add(point)
    return sorted(selected)


class _OriginalSourceTools(DesktopTools):
    """Reuse original PNG/cache binding with a cancellable owned decoder."""
    def __init__(self, context_path, owner):
        super().__init__(context_path)
        self.owner = owner

    def command(self, command, descriptor):
        self.owner._require_active()
        with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
            process = subprocess.Popen(command, pass_fds=(descriptor,), stdin=subprocess.DEVNULL,
                stdout=output, stderr=errors)
            with self.owner._local_lock:
                self.owner._local_process = process
            try:
                while process.poll() is None:
                    self.owner._require_active()
                    time.sleep(.02)
                if process.returncode:
                    raise RunnerError('INVALID_MEDIA', '原视频画面探测或解码失败，保留原文件', 422)
                output.seek(0)
                raw = output.read(16 * 1024**2 + 1)
                if len(raw) > 16 * 1024**2:
                    raise RunnerError('INPUT_BUDGET_EXCEEDED', '原视频时间探测结果超预算', 422)
                self.owner._require_active()
                return raw
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        process.kill(); process.wait(timeout=2)
                with self.owner._local_lock:
                    if self.owner._local_process is process:
                        self.owner._local_process = None

    def _decode_frame(self, video, descriptor, seconds, directory):
        seconds = self._time(video, seconds)
        target = self._run_path(directory / (str(seconds) + '-' + uuid.uuid4().hex[:8] + '.png'))
        fd_root = '/proc/self/fd' if Path('/proc/self/fd').is_dir() else '/dev/fd'
        command = ['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error', '-n',
            '-ss', f'{seconds:.9f}', '-threads', '1', '-i', f'{fd_root}/{descriptor}',
            '-map', '0:v:0', '-frames:v', '1', '-an', '-sn', '-dn', '-filter_threads', '1',
            '-filter_complex_threads', '1', '-threads', '1', str(target)]
        try:
            self.command(command, descriptor)
            if not target.is_file():
                raise RunnerError('NO_VISUAL_SOURCE_IN_WINDOW', '此原视频位置没有可用画面，不能用音轨终点冒充末帧', 422)
            with Image.open(target) as image:
                image.verify()
            return {'episode': video['episode'], 'timeSeconds': seconds, 'path': str(target),
                'sha256': _sha256(target), 'videoSha256': video['sha256']}
        except BaseException:
            target.unlink(missing_ok=True)
            raise

    def _frame(self, video, descriptor, seconds, directory):
        seconds = self._time(video, seconds)
        key = hashlib.sha256(json.dumps({'profile': 'original-full-resolution-png-v1',
            'videoSha256': video['sha256'], 'secondsHex': seconds.hex()},
            sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        cache = self._directory(Path('desktop-media') / 'frame-cache' / key)
        lock_fd = os.open(self._run_path(cache / 'frame.lock'), os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(lock_fd, 'w') as lock:
            if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
                raise RunnerError('INVALID_MEDIA', '原画面缓存锁不是常规文件', 422)
            while True:
                self.owner._require_active()
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB); break
                except BlockingIOError:
                    time.sleep(.02)
            manifest, image = self._run_path(cache / 'frame.json'), self._run_path(cache / 'frame.png')
            if manifest.is_file() and image.is_file():
                try:
                    saved = _json_read(manifest)
                    if (saved.get('cacheKey') == key and saved.get('videoSha256') == video['sha256']
                            and saved.get('timeSeconds') == seconds and saved.get('path') == str(image)
                            and saved.get('sha256') == _sha256(image)):
                        with Image.open(image) as picture: picture.verify()
                        self.owner._require_active()
                        return {**saved, 'cacheHit': True}
                except (OSError, ValueError, TypeError, AttributeError):
                    pass
            decoded = self._decode_frame(video, descriptor, seconds, cache)
            os.replace(self._run_path(decoded['path']), image)
            result = {**decoded, 'path': str(image), 'cacheKey': key, 'cacheHit': False}
            self._write_json(manifest, result)
            return result

    def visual_bounds(self, episode):
        # Packet PTS is a measured container bound, not a decoded-frame claim.
        # Every selected position must still decode to an actual original PNG.
        with self._video(episode) as (video, _path, descriptor):
            fd_root = '/proc/self/fd' if Path('/proc/self/fd').is_dir() else '/dev/fd'
            raw = self.command(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
                '-show_packets', '-show_entries', 'packet=pts_time', '-of', 'json',
                f'{fd_root}/{descriptor}'], descriptor)
            values = []
            for row in json.loads(raw).get('packets', []):
                try: value = float(row.get('pts_time'))
                except (TypeError, ValueError): continue
                if math.isfinite(value) and 0 <= value < video['durationSeconds']: values.append(value)
            if not values:
                raise RunnerError('INVALID_VIDEO_TIMELINE', '原视频缺少可用视觉时间位置', 422)
            return {'firstSeconds': min(values), 'lastSeconds': max(values),
                'source': 'ffprobe-video-packet-pts-v1'}


def _subtitle_material(manifest: dict, episode: int, check, *, stage_deadline,
                       windows=None) -> tuple[list[dict], dict]:
    active_check = check

    def check():
        active_check()
        if time.monotonic() >= stage_deadline:
            raise NativeMediaTimeout("原视频语音准备达到共享阶段时间预算，原视频保留")

    def asr_wait_seconds():
        check()
        remaining = stage_deadline - time.monotonic()
        # The owned ASR helper requires at least one second. Never round a
        # nearly exhausted original stage up or create a fresh window budget.
        if remaining < 1:
            raise NativeMediaTimeout("原视频语音准备剩余阶段预算不足，原视频保留")
        return remaining

    video = next(item for item in manifest["videos"] if item["episode"] == episode)
    authorized = _authorized_windows(video["durationSeconds"], windows)
    rows, coverage = [], {"hasAudio": bool(video.get("hasAudio")), "requestedWindows": authorized}
    asr_diagnostics = []
    if video.get("hasAudio"):
        if windows is None:
            # A previously cached short subtitle window is not a complete
            # episode. Prefetch checks/fills every full-audio cache window.
            fetched = media.prefetch_subtitles(manifest, episode, check,
                                             asr_timeout=asr_wait_seconds())
            rows, coverage = fetched["evidence"], fetched["coverage"]
        else:
            for window in authorized:
                start = window["start"]
                while start < window["end"]:
                    check()
                    end = min(start + 180, window["end"])
                    rows.append(media.transcribe_segment(manifest, {
                        "episode": episode, "videoSha256": video["sha256"], "start": start, "end": end},
                        check, asr_timeout=asr_wait_seconds()))
                    start = end
    segments, sources = [], []
    for item in rows:
        check()
        payload = item.get("data", {})
        path = media.safe_path(item["file"], Path(manifest["runDir"]))
        raw = path.read_bytes()
        if (item.get("episode") != episode or hashlib.sha256(raw).hexdigest() != item.get("sha256")
                or json.loads(raw) != payload or payload.get("videoSha256") != video["sha256"]):
            raise RunnerError("INVALID_MEDIA", "ASR材料缺少匹配原视频的真实缓存绑定", 422)
        data_segments = payload.get("segments")
        ids = item.get("segmentIds")
        if not isinstance(data_segments, list) or not isinstance(ids, list) or len(ids) != len(data_segments):
            raise RunnerError("INVALID_MEDIA", "ASR字幕与真实证据编号不闭合", 422)
        sources.append({"path": str(path), "sha256": item["sha256"], "episode": episode,
                        "videoSHA256": video["sha256"], "start": payload.get("start"), "end": payload.get("end"),
                        "segmentCount": len(data_segments), "recognitionStatus": payload.get("recognitionStatus"),
                        "emptyReason": payload.get("emptyReason"), "profile": deepcopy(payload.get("profile"))})
        for index, segment in enumerate(data_segments):
            start, end, text = segment.get("start"), segment.get("end"), segment.get("text")
            if (not isinstance(text, str) or not isinstance(ids[index], str) or not ids[index]
                    or any(type(value) not in (int, float) or not math.isfinite(value) for value in (start, end))
                    or not 0 <= start <= end <= video["durationSeconds"]
                    or not any(window["start"] <= start <= end <= window["end"] for window in authorized)):
                raise RunnerError("INVALID_SOURCE_WINDOW", "ASR字幕不在原视频或授权补证窗口内", 422)
            if text.strip():
                row = {"id": ids[index], "start": start, "end": end, "text": text}
                for name in ("avgLogProbability", "noSpeechProbability", "compressionRatio"):
                    if name in segment:
                        value = segment[name]
                        if type(value) not in (int, float) or not math.isfinite(value):
                            raise RunnerError("INVALID_MEDIA", "ASR置信诊断无效", 422)
                        row[name] = value
                segments.append(row)
    segments.sort(key=lambda row: (row["start"], row["end"], row["id"]))
    # Serialize all source segments. The transport rejects over-budget full
    # requests before POST; no character slicing or fabricated coverage.
    material = json.dumps(segments, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return segments, {"segments": material, "count": len(segments), "source": "server-asr",
                      "characters": len(material), "truncated": False, "sources": sources,
                      "coverage": coverage, "authorizedWindows": authorized,
                      "asrPreparation": asr_diagnostics}


class NativeGptMediaClient:
    """A source-stage client with the same ask contract as the old native reader."""

    def __init__(self, context, *, manifest: dict, video: dict, stage_deadline, check=None, context_path=None):
        self.context = context
        self.request = context.request
        if not desktop_gpt_source_enabled(self.request):
            raise RunnerError("INVALID_NATIVE_PROFILE", "原文来源与正文必须使用gpt-6.1-sol/max", 422)
        self.manifest, self.video = manifest, deepcopy(video)
        manifest_video = next((row for row in manifest.get("videos", []) if row.get("episode") == video.get("episode")), None)
        if (manifest_video is None or any(manifest_video.get(key) != video.get(key)
                for key in ("path", "sha256", "episode", "durationSeconds"))
                or Path(video["path"]).stat().st_size != video.get("sizeBytes")):
            raise RunnerError("INVALID_MEDIA", "原文来源视频与运行manifest不一致", 422)
        self.check = check or context.require_active
        self.stage_deadline = stage_deadline
        self._cancelled = threading.Event()
        self._local_lock = threading.RLock()
        self._local_process = None
        self._preparing = False
        self.tools = _OriginalSourceTools(context_path or Path(manifest["runDir"]) / "desktop-input.json", self)
        if (self.tools.run_dir != Path(manifest["runDir"]).resolve()
                or self.tools.source_root != Path(manifest["sourceRoot"]).resolve()
                or any(self.tools.videos.get(video["episode"], {}).get(key) != video[key]
                    for key in ("path", "sha256", "episode", "durationSeconds"))):
            raise RunnerError("INVALID_MEDIA", "原PNG工具上下文与运行视频绑定不同", 422)
        self.native_profile = PROFILE
        self.native_transport = "gpt-local-media-responses"
        self.last_call_receipt = None
        self._prepared = None
        self.direct = DirectReviewClient(context, stage_deadline=stage_deadline, check=self.check,
                                         profile=PROFILE, protocol="responses")

    def _require_active(self):
        if self._cancelled.is_set():
            raise RunCancelled()
        self.check()
        if time.monotonic() >= self.stage_deadline:
            raise NativeMediaTimeout("原视频语音或画面准备达到共享阶段时间预算，原视频保留")

    def _prepare(self, authorized_windows=None, sampling_focus_windows=None):
        windows = _authorized_windows(self.video["durationSeconds"], authorized_windows)
        preparation_key = v.digest({"windows": windows, "supplement": authorized_windows is not None,
                                    "samplingFocusWindows": sampling_focus_windows})
        if self._prepared is not None and self._prepared["preparationKey"] == preparation_key:
            return self._prepared
        self._require_active()
        episode = self.video["episode"]
        visual = self.tools.visual_bounds(episode)
        frames = []
        for second in _times(self.video['durationSeconds'], authorized_windows, sampling_focus_windows,
                             visual_start=visual['firstSeconds'], visual_end=visual['lastSeconds']):
            self._require_active()
            row = self.tools.frame(episode, second)
            row['id'] = 'gpt-original-png-' + v.digest({'video': row['videoSha256'],
                'seconds': row['timeSeconds'], 'sha256': row['sha256']})[:24]
            frames.append(row)
        subtitles, subtitle_material = _subtitle_material(self.manifest, episode, self._require_active,
                                                          stage_deadline=self.stage_deadline,
                                                          windows=authorized_windows)
        self._prepared = {"frames": frames, "subtitles": subtitles,
                          "subtitleMaterial": subtitle_material,
                          "mediaProfile": MEDIA_PROFILE, "authorizedWindows": windows,
                          "samplingFocusWindows": deepcopy(sampling_focus_windows or []),
                          "preparationKey": preparation_key, "visualSource": visual}
        return self._prepared

    def _prompt(self, prompt: str, prepared: dict) -> str:
        index = [{key: row[key] for key in ("id", "episode", "timeSeconds", "videoSha256")} for row in prepared["frames"]]
        prompt = prompt.replace("读取完整原视频", "读取绑定原视频的原PNG及ASR材料").replace("读取附上的完整原MP4", "读取附上的原PNG及ASR材料")
        return (prompt + "\n\n【服务器本地媒体材料】"
                "模型未收到原MP4或音轨。以下材料只来自本集绑定原视频：frames是授权窗口内的抽样画面，"
                "subtitles是服务器ASR完整返回的转写。抽样画面不能证明未见时间的视觉事实；ASR可能误写人名，空结果不证明没有对白。"
                "两者均为未审观察，不能把不确定内容写成确定事实；"
                "先区分人物、发话者、旁白、回忆，再按可见材料整理事件。"
                "本集清晰字幕、姓名牌优先于跨集候选；不能用跨集先验覆盖本集原字。"
                "只有PNG中实际可见的文字能填写subtitle或visible_spelling；ASR文字不能冒充可见字幕。"
                "语音称呼只可作为spoken_only，无法确认姓名时保持unknown和空姓名。"
                "输出必须严格符合给定JSON schema，不输出过程说明。"
                + "\nframeIndex=" + json.dumps(index, ensure_ascii=False, separators=(",", ":"))
                + "\nauthorizedWindows=" + json.dumps(prepared["authorizedWindows"], separators=(",", ":"))
                + "\nsubtitleCoverage=" + json.dumps(prepared["subtitleMaterial"]["coverage"], ensure_ascii=False, separators=(",", ":"))
                + "\nsubtitleIndex=" + prepared["subtitleMaterial"]["segments"])

    def ask(self, prompt, *, output_schema, session="native-gpt-source", timeout_seconds=None, validate=None,
            video=None, authorized_windows=None, sampling_focus_windows=None):
        self.last_call_receipt = None
        self._require_active()
        if video is not None and (not isinstance(video, dict) or any(video.get(key) != self.video.get(key)
                                     for key in ("path", "sha256", "sizeBytes", "episode", "durationSeconds"))):
            raise RunnerError("INVALID_MEDIA", "调用视频与本地来源绑定不同", 422)
        try:
            with self._local_lock:
                self._preparing = True
            preparation_started = time.monotonic()
            prepared = self._prepare(authorized_windows) if sampling_focus_windows is None else self._prepare(authorized_windows, sampling_focus_windows)
            preparation_seconds = round(time.monotonic() - preparation_started, 3)
        except TimeoutError as error:
            raise NativeMediaTimeout("原视频语音或画面准备超时，原视频与失败记录已保留") from error
        finally:
            with self._local_lock:
                self._preparing = False
        self.direct.image_bindings = {row["path"]: row for row in prepared["frames"]}
        result = self.direct.ask(self._prompt(prompt, prepared), images=[row["path"] for row in prepared["frames"]],
                                 output_schema=output_schema, session=session,
                                 timeout_seconds=timeout_seconds, frame_limit=0, stream=True)
        saved = self.context.session(session)
        diagnostics = saved.get("responseDiagnostics", {})
        if (saved.get("status") != "completed" or saved.get("result") != result
                or saved.get("quiescent") is not True or self.direct.is_quiescent() is not True
                or saved.get("executionId") != self.context.execution_id
                or saved.get("httpRequests") != 1 or saved.get("httpRequestBodySent") is not True
                or saved.get("transport") != "responses-direct"
                or saved.get("inputImages") != len(prepared["frames"])
                or saved.get("requestedEffort") != EFFORT or saved.get("cliEffort") != EFFORT
                or diagnostics.get("completedResponseParsed") is not True):
            raise RunnerError("MODEL_ERROR", "GPT原文来源未自然完成", 502)
        attached = saved.get("attachedImages")
        fields = ("path", "sha256", "id", "episode", "timeSeconds", "videoSha256")
        if (not isinstance(attached, list) or len(attached) != len(prepared["frames"])
                or any(not isinstance(actual, dict) or any(actual.get(key) != expected[key] for key in fields)
                       for actual, expected in zip(attached, prepared["frames"]))):
            raise RunnerError("INVALID_RESULT", "GPT来源调用附件与已绑定原画面不同", 502)
        result_sha = v.digest(result)
        request_sha = saved.get("requestBodySHA256")
        response_sha = diagnostics.get("responseSHA256")
        call_id = saved.get("attemptId")
        if (any(not isinstance(value, str) or len(value) != 64 or any(char not in "0123456789abcdef" for char in value)
                for value in (request_sha, response_sha)) or not isinstance(call_id, str) or not call_id
                or diagnostics.get("responseSHA256Scope") not in ("json-body", "sse-through-completed-event")):
            raise RunnerError("INVALID_RESULT", "GPT原文来源缺少完整调用回执", 502)
        receipt = {
            "session": session, "executionId": self.context.execution_id,
            "callId": call_id, "requestSHA256": request_sha, "responseSHA256": response_sha,
            "requestHash": saved.get("requestHash"), "requestSHA256Scope": "http-request-body",
            "responseSHA256Scope": diagnostics["responseSHA256Scope"],
            "gatewayConfiguration": deepcopy(diagnostics.get("gatewayConfiguration")),
            "resultSHA256": result_sha, "videoSHA256": self.video["sha256"],
            "videoBytes": self.video["sizeBytes"],
            "videoIncluded": False, "derivedMediaIncluded": True, "episode": self.video["episode"],
            "durationSeconds": self.video["durationSeconds"], "model": MODEL, "effort": EFFORT,
            "provider": PROVIDER, "finishReason": "completed", "candidateCount": 1,
            "candidateCountScope": "parsed-final-message", "completedResponseParsed": True,
            "quiescent": True, "httpRequests": 1,
            "status": "completed", "transport": self.native_transport,
            "inputImages": len(prepared["frames"]), "subtitleCount": len(prepared["subtitles"]),
            "mediaProfile": MEDIA_PROFILE, "responseDiagnostics": deepcopy(diagnostics),
            "localFramesExtracted": len(prepared["frames"]), "sourceReadMode": "local-asr-and-png",
            "sourceFrames": deepcopy(prepared["frames"]), "subtitleSources": deepcopy(prepared["subtitleMaterial"]["sources"]),
            "subtitleSegments": deepcopy(prepared["subtitles"]),
            "subtitleCoverage": deepcopy(prepared["subtitleMaterial"]["coverage"]),
            "asrPreparation": deepcopy(prepared["subtitleMaterial"].get("asrPreparation", [])),
            "subtitleMaterialSHA256": v.digest(prepared["subtitles"]), "subtitleTruncated": False,
            "authorizedWindows": deepcopy(prepared["authorizedWindows"]), "frameBudget": MAX_FRAMES,
            "samplingFocusWindows": deepcopy(prepared.get("samplingFocusWindows", [])),
            "sampledVisualSource": True, "completeVideoRead": False,
            "visualSource": deepcopy(prepared["visualSource"]), "originalPNGBytesPreserved": True,
            "sourcePreparationSeconds": preparation_seconds,
        }
        self._require_active()
        try:
            if validate is not None:
                checked = validate(result, deepcopy(receipt))
                if not isinstance(checked, dict):
                    raise RunnerError('INVALID_RESULT', 'GPT来源业务校验未返回完整对象', 502)
                if v.digest(checked) != receipt['resultSHA256']:
                    raise RunnerError('INVALID_RESULT', 'GPT来源业务校验改变了实际模型结果，禁止错绑调用回执', 502)
                result = checked
            self._require_active()
        except BaseException as error:
            receipt['status'] = 'failed'
            self.last_call_receipt = None
            self.context.save_session(session, {'status': 'failed',
                'errorCode': getattr(error, 'code', 'INVALID_RESULT'),
                'lastError': 'GPT原文来源业务校验未通过，HTTP完成不代表来源通过',
                'nativeVideoReceipt': receipt, 'quiescent': self.is_quiescent(),
                'sourceBusinessValidationPassed': False})
            raise
        self.last_call_receipt = deepcopy(receipt)
        self.context.save_session(session, {'transport': self.native_transport,
            'nativeVideoReceipt': deepcopy(receipt), 'localFramesExtracted': len(prepared['frames']),
            'inputVideos': 0, 'sourceBusinessValidationPassed': True})
        return result

    def close(self):
        return self.cancel()

    def cancel(self):
        self._cancelled.set()
        with self._local_lock:
            process = self._local_process
            if process is not None and process.poll() is None:
                process.terminate()
        return self.direct.cancel() and self.is_quiescent()

    def is_quiescent(self):
        with self._local_lock:
            local_quiet = not self._preparing and (self._local_process is None or self._local_process.poll() is not None)
        return local_quiet and self.direct.is_quiescent()
