"""Isolated real-model smoke test; never exports or marks a website job complete."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import time
import uuid

from media_tools import sha256, safe_path
from run_store import digest
from server import RunManager


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--video", required=True)
    parser.add_argument("--template", required=True)
    parser.add_argument("--budget", type=int, default=240)
    args = parser.parse_args()
    source_root = Path(os.environ["SOURCE_ROOT"])
    root = Path(os.environ["RUN_ROOT"]).parent / "capability-probes"
    schema = {"type": "object", "properties": {
        "durationSeconds": {"type": "number"}, "frameText": {"type": "string"},
        "netCount": {"type": "integer"}}, "required": ["durationSeconds", "frameText", "netCount"],
        "additionalProperties": False}

    def workflow(context, client):
        source = str(safe_path(args.video, source_root))
        prompt = ("执行一次工具能力测试。只使用下列原视频，不写大纲：" + source + "。"
                  "必须实际调用ffprobe读时长；ffmpeg抽第10秒的原尺寸图到当前目录probe-frame.png；"
                  "使用view_image打开该图片，记录画面中能看清的字幕到frameText，看不清就写空字符串。"
                  "再用Python按Unicode类别L/N实际统计‘字幕核对工具检查123’的净字数。"
                  "把durationSeconds/frameText/netCount三个字段写到当前目录probe-result.json，并以同一JSON结束。"
                  "不得更改原视频，不得读取其他任务文件，不得自行报告未执行的工具结果。")
        answer = client.ask(prompt, output_schema=schema, session="capability", timeout_seconds=args.budget)
        file = context.run_dir / "probe-result.json"
        if not file.is_file() or json.loads(file.read_text()) != answer or answer.get("netCount") != 11:
            raise ValueError("Real tool file/count verification failed")
        if not (context.run_dir / "probe-frame.png").is_file() or answer.get("durationSeconds", 0) <= 10:
            raise ValueError("Real frame/probe result missing")
        activity = client.get_tool_activity("capability")
        if not any(item.get("type") == "imageView" and item.get("status") == "completed" for item in activity):
            raise ValueError("No completed view_image evidence")
        return {"status": "completed", "result": answer, "receipt": {"capabilityProbeOnly": True}, "issues": []}

    manager = RunManager(root, source_root, workflow=workflow)
    video = safe_path(args.video, source_root)
    template = safe_path(args.template, source_root)
    input_data = {"videos": [{"episode": 1, "path": args.video, "sha256": sha256(video), "name": "capability.mp4"}],
                  "template": {"path": args.template, "sha256": sha256(template)}, "expectedEpisodes": [1]}
    request = {"jobId": "capability-" + uuid.uuid4().hex[:16], "revision": 0,
               "inputFingerprint": digest(input_data), "workerToken": uuid.uuid4().hex,
               "kind": "original", "title": "工具能力实测", "model": "gpt-6-astra", "effort": "high",
               "configVersion": "codex-outline-v1", "budgetSeconds": args.budget, "maxModelCalls": 2,
               "input": input_data}
    started = time.monotonic()
    try:
        state, _ = manager.create(request)
        print(json.dumps({"runId": state["runId"], "started": True}), flush=True)
        while state["status"] not in {"completed", "failed", "needs_review", "stopped"} or not state["quiescent"]:
            time.sleep(1)
            state = manager.store.get(state["runId"])
        report = {"runId": state["runId"], "status": state["status"], "quiescent": state["quiescent"],
                  "seconds": round(time.monotonic() - started, 2), "result": state.get("result"),
                  "issues": state.get("issues"), "sessions": state.get("sessions"),
                  "websiteJobCreated": False}
        (root / (state["runId"] + "-report.json")).write_text(json.dumps(report, ensure_ascii=False, indent=2))
        print(json.dumps({key: report[key] for key in report if key != "sessions"}, ensure_ascii=False), flush=True)
        if state["status"] != "completed":
            raise SystemExit(1)
    finally:
        manager.shutdown()


if __name__ == "__main__":
    main()
