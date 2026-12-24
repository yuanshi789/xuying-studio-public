"""Run isolated, full-video serial/parallel OCR and compare complete results."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time


def differences(left, right, path="", limit=20):
    found = []
    if type(left) is not type(right):
        return [{"path": path, "serial": left, "parallel": right}]
    if isinstance(left, dict):
        for key in sorted(left.keys() | right.keys()):
            if key not in left or key not in right:
                found.append({"path": path + "/" + key, "serial": left.get(key), "parallel": right.get(key)})
            else:
                found.extend(differences(left[key], right[key], path + "/" + key, limit - len(found)))
            if len(found) >= limit:
                return found[:limit]
    elif isinstance(left, list):
        if len(left) != len(right):
            found.append({"path": path + "/length", "serial": len(left), "parallel": len(right)})
        for index, (a, b) in enumerate(zip(left, right)):
            if len(found) >= limit:
                break
            found.extend(differences(a, b, path + "/" + str(index), limit - len(found)))
    elif left != right:
        found.append({"path": path, "serial": left, "parallel": right})
    return found[:limit]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--video", action="append", required=True, help="label=/absolute/video.mp4")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cpu-threads", type=int, default=6)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    summary = {"cpuThreadsPerEngine": args.cpu_threads, "maxSide": 1280, "samples": []}
    for source in args.video:
        label, path = source.split("=", 1)
        if not label or any(character not in "abcdefghijklmnopqrstuvwxyz0123456789-_" for character in label):
            parser.error("video labels must use lowercase letters, digits, hyphens or underscores")
        with open(path, "rb") as video:
            digest = hashlib.file_digest(video, "sha256").hexdigest()
        sample = {"label": label, "sourceSha256": digest, "runs": []}
        results = []
        for workers in (1, 4):
            output = args.output / f"{label}-workers-{workers}.json"
            if output.exists():
                raise RuntimeError(f"Refusing to overwrite previous benchmark result: {output}")
            environment = dict(os.environ, OCR_FRAME_WORKERS=str(workers), OCR_CPU_THREADS=str(args.cpu_threads))
            started = time.perf_counter()
            subprocess.run([sys.executable, str(Path(__file__).with_name("subtitle_ocr.py")),
                            "--video", path, "--output", str(output), "--max-side", "1280"],
                           env=environment, check=True, timeout=1800)
            wall = time.perf_counter() - started
            raw = output.read_bytes()
            result = json.loads(raw)
            results.append(result)
            run = {"workers": workers, "seconds": wall, "segments": len(result["segments"]),
                   "outputSha256": hashlib.sha256(raw).hexdigest(), "outputBytes": len(raw), "file": output.name}
            sample["runs"].append(run)
            print(json.dumps({"label": label, **run}, ensure_ascii=False), flush=True)
        sample["exactJsonEquality"] = results[0] == results[1]
        sample["exactByteEquality"] = sample["runs"][0]["outputSha256"] == sample["runs"][1]["outputSha256"]
        sample["speedup"] = sample["runs"][0]["seconds"] / sample["runs"][1]["seconds"]
        sample["firstDifferences"] = differences(results[0], results[1])
        summary["samples"].append(sample)
        (args.output / "comparison.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"label": label, "exactJsonEquality": sample["exactJsonEquality"],
                          "exactByteEquality": sample["exactByteEquality"], "speedup": sample["speedup"]}), flush=True)


if __name__ == "__main__":
    main()
