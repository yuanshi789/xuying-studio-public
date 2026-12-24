import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import media_tools as media
import validation as v
from compact_evidence import evidence_id
from workflow import Workflow, WorkflowBlocked
from test_workflow import Context, Client


class RepairEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.ctx = Context(Path(self.temp.name))
        self.frames = {episode: [self.frame(episode, seconds) for seconds in range(12)]
                       for episode in (1, 2)}
        self.client = Client(self.ctx, self.frames[1][0])
        self.workflow = Workflow(self.ctx, self.client)
        self.workflow.manifest["videos"] = [
            {"episode": episode, "durationSeconds": 60, "sha256": str(episode) * 64}
            for episode in (1, 2)]
        for episode in (1, 2):
            file = self.ctx.run_dir / "evidence" / f"ep-{episode}" / "subtitle-test.json"
            media.write_json(file, {"episode": episode, "videoSha256": str(episode) * 64,
                                   "segments": [{"start": 1, "end": 3, "text": f"本集原始对白{episode}"}]})
        self.current = {"episode": 1, "summary": "甲" * 50,
                        "synopsis": "乙" * 200, "content": "丙" * 500}

    def frame(self, episode, seconds):
        file = self.ctx.run_dir / "evidence" / f"ep-{episode}" / f"frame-{seconds}.jpg"
        media.write_json(file, {"episode": episode, "seconds": seconds})
        record = {"kind": "frame", "file": str(file), "sha256": media.sha256(file),
                  "episode": episode, "timeSeconds": seconds, "videoSha256": str(episode) * 64}
        record["evidenceId"] = evidence_id(record)
        media.write_json(file.with_suffix(".json"), record)
        return record

    def issue(self, frames):
        return {"field": "content", "code": "attribution", "quote": "丙", "detail": "核查归属",
                "references": [{key: frame[key] for key in ("kind", "file", "sha256", "episode", "timeSeconds")}
                               | {"pointer": "", "quote": ""} for frame in frames]}

    def name_location(self, frames):
        return {"episode": frames[0]["episode"], "cueKind": "self_introduction", "cue": "我叫",
                "segmentIndex": 0, "locatingMethod": "short_segment_midpoint", "frames": frames}

    def test_first_repair_turn_gets_only_current_verified_subtitles_and_targeted_native_images(self):
        self.workflow.name_evidence[1] = [self.name_location(self.frames[1][2:4])]
        self.workflow.document("identity-1", "source", {"episode": 1, "name": "unverified"})
        self.workflow.document("review-body-1", "source", self.current)
        issues = [self.issue(self.frames[1][1:3])]
        updated = self.workflow.repair_body(self.current, issues, "repair-1-0-1")
        self.assertEqual(self.current["summary"], updated["summary"])
        self.assertEqual(self.current["synopsis"], updated["synopsis"])
        self.assertEqual("丁" * 500, updated["content"])
        images = self.client.image_calls[0][1]
        self.assertEqual([frame["file"] for frame in self.frames[1][1:4]], images)
        prompt = self.client.calls[0][1]
        self.assertIn("本集原始对白1", prompt)
        self.assertNotIn("本集原始对白2", prompt)
        self.assertIn("不能作原始证据", prompt)
        self.assertIn("最多4帧、最多1次转写", prompt)
        self.assertNotIn("identity-1.json", prompt)
        self.assertNotIn("review-body-1.json", prompt)
        subtitles, _ = json.JSONDecoder().raw_decode(prompt.split("complete=false才按需读取缺失段落）：", 1)[1])
        self.assertEqual(1, len(subtitles))
        self.assertEqual(0, subtitles[0]["segments"][0]["index"])
        self.assertEqual(media.sha256(Path(subtitles[0]["file"])), subtitles[0]["sha256"])
        index, _ = json.JSONDecoder().raw_decode(prompt.split("修订直接提供的原图索引：", 1)[1])
        for item, path in zip(index, images):
            self.assertEqual(path, item["file"])
            self.assertEqual(media.sha256(Path(path)), item["sha256"])
            self.assertEqual(images.index(path) + 1, item["image"])
            self.assertEqual(1, item["episode"])
        self.assertEqual(1, self.workflow.usage["calls"])

    def test_issue_frames_are_limited_to_four_and_all_images_to_nine_with_deduplication(self):
        self.workflow.name_evidence[1] = [self.name_location(self.frames[1][3:12])]
        images, index = self.workflow.repair_images(1, [self.issue(self.frames[1][:6])])
        self.assertEqual([frame["file"] for frame in self.frames[1][:9]], images)
        self.assertEqual(9, len(index))
        self.workflow.name_evidence = {}
        images, _ = self.workflow.repair_images(1, [self.issue(self.frames[1][:6])])
        self.assertEqual([frame["file"] for frame in self.frames[1][:4]], images)

    def test_other_episode_unknown_sha_and_time_references_cannot_reach_a_repair_model(self):
        original = self.issue([self.frames[1][0]])
        cases = [self.issue([self.frames[2][0]])]
        for key, value in (("file", str(self.ctx.run_dir / "unknown.jpg")),
                           ("sha256", "f" * 64), ("timeSeconds", 30)):
            issue = copy.deepcopy(original)
            issue["references"][0][key] = value
            cases.append(issue)
        for issue in cases:
            with self.subTest(reference=issue["references"][0]), self.assertRaises(WorkflowBlocked):
                self.workflow.repair_body(self.current, [issue], "repair-1-0-1")
        self.assertEqual([], self.client.calls)

    def test_wrong_episode_or_changed_helper_frame_is_not_attached(self):
        self.workflow.name_evidence[1] = [self.name_location(self.frames[2][:1])]
        with self.assertRaises(WorkflowBlocked):
            self.workflow.repair_images(1, [])
        location = self.name_location(copy.deepcopy(self.frames[1][:1]))
        location["frames"][0]["evidenceId"] = "unknown"
        self.workflow.name_evidence[1] = [location]
        with self.assertRaises(WorkflowBlocked):
            self.workflow.repair_images(1, [])
        self.assertEqual([], self.client.calls)

    def test_replacement_repair_does_not_read_or_attach_video_evidence(self):
        self.workflow.kind = "replacement"
        source = {"episodes": [copy.deepcopy(self.current)]}
        self.workflow.input["source"] = {"document": source, "documentSha256": v.digest(source)}
        self.workflow.rows = [{"sheetName": "替换表", "rowNumber": 2, "cells": ["第1集", "原动作", "新动作"]}]
        self.workflow.mapping = {"kind": "mapping", "rows": [{"sheetName": "替换表", "rowNumber": 2,
            "type": "rule", "confidence": "clear", "episodes": [1], "reason": "明确集号"}], "notes": []}
        self.workflow.document("source", "source", source)
        self.workflow.document("replacement-rows", "rule", self.workflow.rows)
        with patch.object(self.workflow, "subtitle_index", side_effect=AssertionError("no video subtitles")), \
             patch.object(self.workflow, "repair_images", side_effect=AssertionError("no video images")), \
             patch.object(self.workflow, "descriptors", side_effect=AssertionError("no media descriptors")):
            self.workflow.repair_body(self.current, [self.issue([])], "repair-1-0-1")
        self.assertEqual([], self.client.image_calls[0][1])
        self.assertNotIn("修订直接提供的原图索引", self.client.calls[0][1])

    def test_evidence_pack_does_not_authorize_unrequested_fields(self):
        def response(*args, **kwargs):
            return {"kind": "body_patch", "patches": [
                {"field": "content", "value": "丁" * 500}, {"field": "summary", "value": "戊" * 50}]}
        with patch.object(self.client, "ask", side_effect=response), self.assertRaisesRegex(WorkflowBlocked, "授权字段"):
            self.workflow.repair_body(self.current, [self.issue(self.frames[1][:1])], "repair-1-0-1")
        self.assertEqual("甲" * 50, self.current["summary"])

    def next_run(self, workflow):
        root = Path(tempfile.mkdtemp(dir=self.temp.name,
                    prefix="revision-" + str(workflow.request.get("revision", 0) + 1) + "-"))
        context = Context(root)
        context.source_root = workflow.ctx.source_root
        context.request = copy.deepcopy(workflow.request)
        context.request["revision"] += 1
        context.request["input"].update(resumeFromRunId="a" * 32, previousInputFingerprint="b" * 64)
        context.previous_run_dir = workflow.run_dir
        context.load_previous_checkpoint = lambda key: workflow.ctx.load_checkpoint(key)
        client = Client(context, self.frames[1][0])
        following = type(workflow)(context, client)
        following.manifest = {**copy.deepcopy(workflow.manifest), "runDir": str(context.run_dir)}
        self.assertEqual(workflow.content_binding, following.content_binding)
        self.assertNotEqual(workflow.run_dir, following.run_dir)
        return following

    def save_problem(self):
        issue = self.issue(self.frames[1][1:3])
        subtitle = next(item for item in media.collect_subtitles(self.workflow.run_dir, self.workflow.manifest)
                        if item["episode"] == 1)
        issue["references"].append({"kind": "subtitle", "file": subtitle["file"], "sha256": subtitle["sha256"],
                                    "episode": 1, "timeSeconds": 2, "pointer": "/segments/0/text", "quote": "本集原始对白1"})
        self.workflow.save_pending_body(self.current, writer_session="body-1",
                                        issues=[issue])
        return copy.deepcopy(self.ctx.checkpoints)

    def test_distinct_run_directories_restore_verified_frames_and_finish_independent_review(self):
        old_checkpoints = self.save_problem()
        workflow = self.next_run(self.workflow)
        saved = workflow.load_pending_body(1)
        references = saved["issues"][0]["references"]
        for reference in references:
            self.assertTrue(Path(reference["file"]).is_relative_to(workflow.run_dir))
            workflow.evidence().references([reference], episode=1, allowed={"frame", "subtitle"})
        workflow.client.frame = {**references[0], "videoSha256": "1" * 64}
        approved = workflow.resume_pending_body(saved)
        self.assertEqual("丁" * 500, approved["content"])
        self.assertEqual(["resume-repair-1-1", "review-1-0-0"], [label for label, _ in workflow.client.calls])
        self.assertTrue(workflow.passes[0]["passed"])
        self.assertEqual(old_checkpoints, self.ctx.checkpoints)
        self.assertTrue(all(Path(frame["file"]).is_file() for frame in self.frames[1]))

    def test_relocated_pending_checkpoint_can_resume_again_in_a_third_work_directory(self):
        self.save_problem()
        second = self.next_run(self.workflow)
        second_saved = second.load_pending_body(1)
        second_checkpoints = copy.deepcopy(second.ctx.checkpoints)
        third = self.next_run(second)
        saved = third.load_pending_body(1)
        self.assertEqual(second_saved["body"], saved["body"])
        for issue in saved["issues"] + saved["feedback"]:
            for reference in issue["references"]:
                self.assertTrue(Path(reference["file"]).is_relative_to(third.run_dir))
                third.evidence().references([reference], episode=1, allowed={"frame", "subtitle"})
        old_refs = next(value for key, value in self.ctx.checkpoints.items()
                        if key.startswith("pending-body-"))["issues"][0]["references"]
        for old_ref, new_ref in zip(old_refs, saved["issues"][0]["references"]):
            self.assertEqual({key: val for key, val in old_ref.items() if key != "file"},
                             {key: val for key, val in new_ref.items() if key != "file"})
            self.assertEqual(Path(old_ref["file"]).read_bytes(), Path(new_ref["file"]).read_bytes())
        self.assertEqual(second_checkpoints, second.ctx.checkpoints)
        images, _ = third.repair_images(1, saved["issues"])
        self.assertEqual(2, len(images))

    def test_previous_frame_with_a_different_video_binding_is_rejected(self):
        self.save_problem()
        workflow = self.next_run(self.workflow)
        record = self.frames[1][1]
        media.write_json(Path(record["file"]).with_suffix(".json"), {**record, "videoSha256": "f" * 64})
        with self.assertRaisesRegex(WorkflowBlocked, "已绑定来源"):
            workflow.load_pending_body(1)
        self.assertEqual([], workflow.client.calls)
        self.assertFalse((workflow.run_dir / "evidence").exists())

    def test_interrupted_frame_registration_is_rebuilt_from_the_verified_previous_source(self):
        self.save_problem()
        workflow = self.next_run(self.workflow)
        saved = workflow.load_pending_body(1)
        target = Path(saved["issues"][0]["references"][0]["file"])
        target.with_suffix(".json").unlink()
        workflow.ctx.checkpoints.clear()
        workflow.pending_bodies.clear()
        with patch("workflow.shutil.copyfile", wraps=__import__("shutil").copyfile) as copied:
            saved = workflow.load_pending_body(1)
        self.assertEqual(1, copied.call_count)
        self.assertEqual(self.frames[1][1]["file"], copied.call_args.args[0])
        workflow.evidence().references(saved["issues"][0]["references"], episode=1, allowed={"frame", "subtitle"})

    def test_previous_subtitle_quote_time_segment_and_unknown_file_are_still_rejected(self):
        for key, value in (("quote", "不能伪造的对白"), ("timeSeconds", 50),
                           ("pointer", "/segments/7/text"),
                           ("file", str(self.workflow.run_dir / "unknown-subtitle.json"))):
            self.save_problem()
            checkpoint = next(value for name, value in self.ctx.checkpoints.items() if name.startswith("pending-body-"))
            checkpoint["issues"][0]["references"][-1][key] = value
            checkpoint["sha256"] = v.digest({name: item for name, item in checkpoint.items() if name != "sha256"})
            workflow = self.next_run(self.workflow)
            with self.subTest(field=key), self.assertRaises(WorkflowBlocked):
                workflow.load_pending_body(1)
            self.assertEqual([], workflow.client.calls)

    def test_conflicting_or_symlinked_restore_target_is_rejected(self):
        self.save_problem()
        workflow = self.next_run(self.workflow)
        source = self.frames[1][1]
        target = workflow.run_dir / "evidence" / "ep-1" / f"frame-1000-{source['videoSha256'][:12]}.jpg"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"conflicting bytes")
        with self.assertRaises(WorkflowBlocked):
            workflow.load_pending_body(1)
        self.assertEqual(b"conflicting bytes", target.read_bytes())
        target.unlink()
        target.symlink_to(source["file"])
        with self.assertRaises(WorkflowBlocked):
            workflow.load_pending_body(1)
        self.assertTrue(target.is_symlink())

    def test_misquoted_issue_location_still_repairs_and_independently_reviews_once(self):
        original_ask = self.client.ask
        malformed_quote = "丙并非原文的抄写错误"

        def response(prompt, images, output_schema, session, timeout_seconds):
            result = original_ask(prompt, images, output_schema, session, timeout_seconds)
            if session == "review-1-0-0":
                result["passed"] = False
                result["checks"][-1]["status"] = "needs_revision"
                result["issues"] = [self.issue(self.frames[1][:1])]
                result["issues"][0]["quote"] = malformed_quote
            return result

        with patch.object(self.client, "ask", side_effect=response):
            approved = self.workflow.approve_body(self.current, writer_session="body-1")
        self.assertEqual("丁" * 500, approved["content"])
        self.assertEqual(["review-1-0-0", "repair-1-0-1", "review-1-0-1"], [name for name, _ in self.client.calls])
        wire = next(value["response"] for key, value in self.ctx.checkpoints.items()
                    if key.startswith("model-") and value["response"].get("issues"))
        self.assertEqual(malformed_quote, wire["issues"][0]["quote"])
        prompt = next(prompt for name, prompt in self.client.calls if name == "repair-1-0-1")
        issues, _ = json.JSONDecoder().raw_decode(prompt.split("\n问题：", 1)[1])
        self.assertEqual(self.current["content"], issues[0]["quote"])
        self.assertTrue(self.workflow.passes[0]["passed"])

    def test_autonomous_restore_then_standard_media_preparation_reuses_native_cache_paths(self):
        from PIL import Image
        from asr_fixtures import profile, response as asr_response
        from autonomous_workflow import AutonomousWorkflow
        from compact_evidence import CompactEvidence

        root = Path(self.temp.name) / "native-old"
        root.mkdir()
        context = Context(root)
        video = context.source_root / "episode.mp4"
        video.write_bytes(b"bound video fixture")
        stat = video.stat()
        record = {"episode": 1, "path": str(video), "sha256": media.sha256(video), "durationSeconds": 60,
                  "hasAudio": True, "sourceStat": [stat.st_size, stat.st_mtime_ns]}
        context.request["input"]["videos"] = [copy.deepcopy(record)]
        workflow = AutonomousWorkflow(context, Client(context, self.frames[1][0]))
        workflow.manifest["videos"] = [record]
        calls = []

        def process(command, check, **kwargs):
            check()
            calls.append(command)
            if command[0] == "ffmpeg":
                if "-frames:v" in command:
                    stamp = command[command.index("-ss") + 1]
                    Image.new("RGB", (32, 32), (int(float(stamp)) * 3, 45, 90)).save(command[-1])
                else:
                    Path(command[-1]).write_bytes(b"audio fixture")
                return b""
            self.assertIn("_asr-http", command)
            return json.dumps(asr_response([{"start": 0, "end": 60, "text": "完整对白"}], 60)).encode()

        with patch.object(media, "current_asr_profile", return_value=profile()), \
             patch.object(media, "run_process", side_effect=process):
            prepared = workflow.prepare_media(1)
            frame = prepared["frames"][0]
            subtitle = workflow.subtitle_index(1)[0]
            issue = self.issue([frame])
            issue["references"].append({"kind": "subtitle", "file": subtitle["file"], "sha256": subtitle["sha256"],
                                        "episode": 1, "timeSeconds": 1, "pointer": "/segments/0/text", "quote": "完整对白"})
            workflow.save_pending_body(self.current, writer_session=workflow.AUTHOR_SESSION, issues=[issue])
            previous_paths = [reference["file"] for reference in issue["references"]]
            for _ in range(2):
                following = self.next_run(workflow)
                saved = following.load_pending_body(1)
                restored_refs = copy.deepcopy(saved["issues"][0]["references"])
                calls.clear()
                following.prepare_media(1)
                index = CompactEvidence(following.evidence(), episode=1).index()
                self.assertTrue(index)
                self.assertFalse(any("_asr-http" in command for command in calls))
                self.assertFalse(any(command[0] == "ffmpeg" and "-frames:v" in command
                                     and float(command[command.index("-ss") + 1]) == 0 for command in calls))
                for reference, old_path in zip(restored_refs, previous_paths):
                    self.assertEqual(Path(old_path).name, Path(reference["file"]).name)
                    following.evidence().references([reference], episode=1, allowed={"frame", "subtitle"})
                original_ask = following.client.ask

                def review_response(prompt, images, output_schema, session, timeout_seconds):
                    if output_schema["properties"]["kind"]["const"] != "body_review":
                        return original_ask(prompt, images, output_schema, session, timeout_seconds)
                    native = next(item for item in media.collect_frames(following.run_dir, following.manifest)
                                  if item["timeSeconds"] == 0)
                    return {"kind": "body_review", "passed": True, "issues": [], "ruleChecks": [], "checks": [
                        {"field": field, "status": "supported", "detail": "原始证据核对", "references": [
                            {"id": native["evidenceId"]}]} for field in v.TARGETS]}

                with patch.object(following.client, "ask", side_effect=review_response):
                    checked, issues, _ = following.review_body(self.current, 0)
                self.assertTrue(checked["passed"])
                self.assertEqual([], issues)
                previous_paths = [reference["file"] for reference in restored_refs]
                workflow = following


if __name__ == "__main__":
    unittest.main()
