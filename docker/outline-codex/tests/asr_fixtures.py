import hashlib
import json


def profile(version="fixture-v1"):
    settings = {"version": version, "model": "small", "modelRevision": "fixture-sha",
                "options": {"vad_filter": True}}
    encoded = json.dumps(settings, sort_keys=True, separators=(",", ":")).encode()
    return {"id": hashlib.sha256(encoded).hexdigest(), **settings}


def response(segments, duration, current_profile=None, after_vad=None):
    if after_vad is None:
        after_vad = duration
    has_text = any(row["text"].strip() for row in segments)
    return {"segments": segments, "duration": duration, "durationAfterVad": after_vad,
            "profile": current_profile or profile(),
            "recognitionStatus": "text_detected" if has_text else "uncertain",
            "emptyReason": None if has_text else ("vad_removed_all_audio" if after_vad == 0 else "no_text_after_vad")}
