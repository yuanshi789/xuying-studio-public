"""Best-effort, source-bound OCR hints for native video evidence frames.

The OCR service is deliberately advisory.  ASR, OCR and model output remain
separate evidence streams: this module never changes subtitles, bodies or
approval receipts.  A missing/slow/busy OCR service simply leaves the native
frame available to the author and reviewer.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

from run_store import RunCancelled
import media_tools as media


VERSION = "frame-text-hints-v1"
MAX_FRAMES = 9
MAX_JPEG_BYTES = 2 * 1024 * 1024
MAX_TOTAL_BYTES = 12 * 1024 * 1024
MAX_TOTAL_PIXELS = 24_883_200
MAX_JSON_BYTES = 16 * 1024 * 1024 + 16 * 1024
OCR_TIMEOUT_SECONDS = 20
_ID = re.compile(r"[A-Za-z0-9._:-]{1,96}\Z")
_HEX = re.compile(r"[0-9a-f]{64}\Z")


def _number(value):
    return type(value) in {int, float} and math.isfinite(value)


def _url():
    raw = os.environ.get("FRAME_OCR_URL") or os.environ.get("OUTLINE_FRAME_TEXT_URL")
    if not raw:
        return None
    parsed = urllib.parse.urlparse(raw.rstrip("/"))
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password:
        return None
    if parsed.query or parsed.fragment:
        return None
    return raw.rstrip("/")


def _token():
    path = os.environ.get("FRAME_OCR_AUTH_TOKEN_FILE")
    if not path or not Path(path).is_absolute():
        return None
    try:
        value = Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not value or any(char.isspace() for char in value):
        return None
    return value


def _request(path, method, payload=None, timeout=5):
    origin = _url()
    token = _token()
    if not origin or not token:
        return None
    data = None if payload is None else json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    headers = {"Authorization": "Bearer " + token}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(origin + path, data=data, headers=headers, method=method)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read(MAX_JSON_BYTES + 1)
    if len(raw) > MAX_JSON_BYTES:
        raise ValueError("OCR响应过大")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("OCR响应不是对象")
    return value


def profile(check):
    """Read the current OCR engine identity; failure means skip OCR."""
    check()
    if not _url() or not _token():
        return None
    try:
        value = _request("/frame-text/profile", "GET", timeout=5)
        if value is None:
            return None
        engine = value.get("engineProfile", value)
        if value.get("recognitionStatus") not in (None, "unverified-ocr"):
            return None
        if not isinstance(engine, dict) or not isinstance(engine.get("id"), str) or not _ID.fullmatch(engine["id"]):
            return None
        return copy.deepcopy(engine)
    except (OSError, ValueError, TypeError, urllib.error.URLError, urllib.error.HTTPError):
        return None


def _image_info(path):
    from PIL import Image
    raw = path.read_bytes()
    if len(raw) > MAX_JPEG_BYTES:
        raise ValueError("OCR单张图片超过2MiB")
    if not raw.startswith(b"\xff\xd8"):
        raise ValueError("OCR只接受JPEG原图")
    with Image.open(path) as image:
        if image.format != "JPEG":
            raise ValueError("OCR只接受JPEG原图")
        width, height = image.size
        image.verify()
    if (not 1 <= width <= 4096 or not 1 <= height <= 4096
            or width * height > 8_294_400):
        raise ValueError("OCR图片尺寸超限")
    return raw, width, height


def _frame_inputs(run_dir, episode, locations, check):
    result, seen, pixels, total_bytes = [], set(), 0, 0
    for location in locations:
        for frame in location.get("frames", []):
            check()
            path = media.safe_path(frame.get("file", ""), run_dir)
            frame_id = frame.get("evidenceId")
            if not isinstance(frame_id, str) or not _ID.fullmatch(frame_id):
                raise ValueError("OCR原帧证据ID无效")
            if frame_id in seen:
                continue
            seen.add(frame_id)
            raw, width, height = _image_info(path)
            actual = media.sha256(path)
            if actual != frame.get("sha256") or frame.get("episode") != episode:
                raise ValueError("OCR原帧SHA或集号不匹配")
            pixels += width * height
            total_bytes += len(raw)
            if total_bytes > MAX_TOTAL_BYTES:
                raise ValueError("OCR批量图片字节总量超限")
            if pixels > MAX_TOTAL_PIXELS:
                raise ValueError("OCR批量像素总量超限")
            result.append({"id": frame_id, "sha256": actual, "width": width, "height": height,
                           "timeSeconds": frame.get("timeSeconds"), "raw": raw})
            if len(result) > MAX_FRAMES:
                raise ValueError("OCR批量图片超过9张")
    return result


def _request_payload(frames):
    payload = {"frames": [{"id": item["id"], "sha256": item["sha256"],
                            "jpegBase64": base64.b64encode(item["raw"]).decode("ascii")} for item in frames]}
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    if len(encoded) > MAX_JSON_BYTES:
        raise ValueError("OCR请求JSON超过16MiB上限")
    return payload


def _post_child(request_file):
    value = json.loads(Path(request_file).read_text(encoding="utf-8"))
    if not isinstance(value, dict) or set(value) != {"frames"}:
        raise ValueError("OCR请求结构无效")
    response = _request("/frame-text", "POST", value, timeout=62)
    if response is None:
        raise ValueError("OCR服务未配置")
    print(json.dumps(response, ensure_ascii=False, separators=(",", ":")))


def _validate_response(response, frames, engine):
    if (not isinstance(response, dict) or response.get("recognitionStatus") != "unverified-ocr"
            or response.get("engineProfile") != engine or not isinstance(response.get("frames"), list)):
        raise ValueError("OCR响应身份不匹配")
    expected = {item["id"]: item for item in frames}
    if len(response["frames"]) != len(expected):
        raise ValueError("OCR响应遗漏或重复图片")
    output = []
    for item in response["frames"]:
        if not isinstance(item, dict) or item.get("id") not in expected or item.get("sha256") != expected[item["id"]]["sha256"]:
            raise ValueError("OCR响应图片身份不匹配")
        source = expected[item["id"]]
        if item.get("width") != source["width"] or item.get("height") != source["height"]:
            raise ValueError("OCR响应图片尺寸不匹配")
        width, height = source["width"], source["height"]
        crop = item.get("cropBox")
        if crop != [0, math.floor(height * 0.72), width, height]:
            raise ValueError("OCR响应裁剪区域不是固定底部28%")
        lines = item.get("lines")
        if not isinstance(lines, list) or len(lines) > 128:
            raise ValueError("OCR响应文字行无效")
        checked = []
        for line in lines:
            if not isinstance(line, dict) or not isinstance(line.get("text"), str) or len(line["text"]) > 2000:
                raise ValueError("OCR响应文字无效")
            confidence = line.get("confidence")
            box = line.get("box")
            if (not _number(confidence) or not 0 <= confidence <= 1 or not isinstance(box, list) or len(box) != 4):
                raise ValueError("OCR响应置信度或框无效")
            points = []
            for point in box:
                if (not isinstance(point, list) or len(point) != 2 or
                        not all(_number(value) for value in point) or not 0 <= point[0] <= width or
                        not math.floor(height * 0.72) <= point[1] <= height):
                    raise ValueError("OCR响应文字框超出固定裁剪区域")
                points.append([point[0], point[1]])
            checked.append({"text": line["text"], "confidence": confidence, "box": points})
        output.append({"id": item["id"], "sha256": item["sha256"], "width": width,
                       "height": height, "cropBox": crop, "lines": checked})
    return output


def _cache_path(run_dir, episode, frames, engine):
    identity = {"version": VERSION, "episode": episode, "engineProfile": engine,
                "frames": [{key: item[key] for key in ("id", "sha256", "width", "height", "timeSeconds")} for item in frames]}
    digest = hashlib.sha256(json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:32]
    # ``frame-*.json`` is reserved for immutable native-frame sidecars and is
    # consumed by media.collect_frames. Advisory OCR caches must never enter
    # that namespace, including when the next stage reloads the evidence.
    return run_dir / "evidence" / f"ep-{episode}" / f"ocr-text-hints-{digest}.json", identity


def _load_cache(path, identity, frames):
    if not path.is_file():
        return None
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
        if (cached.get("version") != VERSION or cached.get("identity") != identity
                or cached.get("engineProfile") != identity["engineProfile"]):
            return None
        return _validate_response({"recognitionStatus": cached["recognitionStatus"],
                                   "engineProfile": cached["engineProfile"], "frames": cached["frames"]}, frames,
                                  identity["engineProfile"])
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None


def _attach_hints(locations, outputs, engine):
    by_id = {item["id"]: item for item in outputs}
    result = copy.deepcopy(locations)
    for location in result:
        hints = []
        for frame in location.get("frames", []):
            item = by_id.get(frame.get("evidenceId"))
            if item is not None:
                hints.append({"recognitionStatus": "unverified-ocr", "engineProfile": engine,
                              "frameId": item["id"], "frameSha256": item["sha256"],
                              "cropBox": item["cropBox"], "lines": item["lines"]})
        if hints:
            location["frameTextHints"] = hints
    return result


def attach(manifest, episode, locations, check):
    """Attach validated OCR hints, or return original locations on any failure."""
    if not locations:
        return locations
    try:
        check()
        engine = profile(check)
        if engine is None:
            return locations
        run_dir = Path(manifest["runDir"]).resolve()
        frames = _frame_inputs(run_dir, episode, locations, check)
        if not frames:
            return locations
        path, identity = _cache_path(run_dir, episode, frames, engine)
        cached = _load_cache(path, identity, frames)
        if cached is None:
            payload = _request_payload(frames)
            request_path = run_dir / "evidence" / f"ep-{episode}" / (".frame-text-request-" + identity["frames"][0]["sha256"][:16] + ".json")
            media.write_json(request_path, payload)
            try:
                raw = media.run_process([sys.executable, str(Path(__file__).resolve()), "_post", "--request", str(request_path)],
                                        check, timeout=OCR_TIMEOUT_SECONDS)
            finally:
                request_path.unlink(missing_ok=True)
            response = json.loads(raw)
            checked = _validate_response(response, frames, engine)
            cached = checked
            media.write_json(path, {"version": VERSION, "identity": identity, "engineProfile": engine,
                                    "recognitionStatus": "unverified-ocr", "frames": checked})
        check()
        return _attach_hints(locations, cached, engine)
    except RunCancelled:
        raise
    except (OSError, ValueError, TypeError, TimeoutError, urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError):
        # OCR is optional evidence. Never write a fake empty response after a
        # timeout, busy service, malformed result or missing token.
        return locations


def main():
    if len(sys.argv) != 4 or sys.argv[1] != "_post" or sys.argv[2] != "--request":
        raise SystemExit("usage: frame_text_hints.py _post --request REQUEST.json")
    _post_child(media.safe_path(sys.argv[3], Path(sys.argv[3]).resolve().parents[2]))


if __name__ == "__main__":
    main()
