import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import media_tools as media
import prebuilt_evidence as packed
import tail_evidence as tails
import validation as v
from autonomous_workflow import AutonomousWorkflow
from run_store import RunCancelled, RunnerError
from workflow import WorkflowBlocked, run_workflow
from test_workflow import Context, Client


def body(episode):
    return {"kind": "episode_body", "episode": episode, "summary": "甲" * 50,
            "synopsis": "乙" * 200, "content": "丙" * 500, "notes": [f"第{episode}集待核线索"]}


class BatchClient(Client):
    def __init__(self, context, frames):
        super().__init__(context, frames[1])
        self.frames = frames
        self.batch_calls = []
        self.block_review = False
        self.bad_batch = False
        self.compact_reference_calls = []

    def ask(self, prompt, images, output_schema, session, timeout_seconds, frame_limit=None):
        kind = output_schema["properties"]["kind"]["const"]
        if kind == "identity_ledger_batch":
            episodes, _ = json.JSONDecoder().raw_decode(prompt.split("本批集号：", 1)[1])
            self.calls.append((session, prompt))
            rows = []
            for episode in episodes:
                record = self.frames[episode]
                from compact_evidence import evidence_id
                evidence = {"id": evidence_id(record)}
                rows.append({"kind": "identity_ledger", "episode": episode, "names": [],
                             "scenes": [{"start": 0, "end": 60, "mode": "present", "speakers": [],
                                         "references": [evidence]}], "unresolved": []})
            return {"kind": kind, "episodes": rows}
        if kind == "episode_body_batch":
            episodes, _ = json.JSONDecoder().raw_decode(prompt.split("本批次集号：", 1)[1])
            self.calls.append((session, prompt))
            self.batch_calls.append((episodes, session, frame_limit, images))
            if self.bad_batch:
                episodes = [episodes[0]] * len(episodes)
            return {"kind": kind, "episodes": [body(episode) for episode in episodes]}
        if kind == "body_review":
            self.calls.append((session, prompt))
            self.image_calls.append((session, list(images)))
            if self.block_review:
                raise WorkflowBlocked("independent review interrupted")
            episode = int(session.split("-")[1])
            record = self.frames[episode]
            evidence = {key: record[key] for key in ("kind", "file", "sha256", "episode", "timeSeconds")}
            evidence.update(pointer="", quote="")
            reference_fields = output_schema["properties"]["checks"]["items"]["properties"]["references"]["items"]["properties"]
            if set(reference_fields) == {"id"}:
                from compact_evidence import evidence_id
                evidence = {"id": evidence_id(record)}
                self.compact_reference_calls.append(session)
            return {"kind": kind, "passed": True, "issues": [], "ruleChecks": [], "checks": [
                {"field": field, "status": "supported", "detail": "source checked", "references": [evidence]}
                for field in v.TARGETS]}
        return super().ask(prompt, images, output_schema, session, timeout_seconds)


class TimeoutBatchClient(BatchClient):
    """Simulate a completed tool session whose final model turn timed out."""

    def __init__(self, context, frames):
        super().__init__(context, frames)
        self.author_attempts = []
        self.restarts = []
        self.first_error = RunnerError("TURN_TIMEOUT", "fixture author timeout", 504)
        self.second_error = None
        self.invalid_submission = False
        self.after_first_error = lambda: None

    def restart_after_timeout(self, session):
        self.restarts.append(session)

    def ask(self, prompt, images, output_schema, session, timeout_seconds, frame_limit=None):
        if output_schema["properties"]["kind"]["const"] != "episode_body_batch":
            return super().ask(prompt, images, output_schema, session, timeout_seconds, frame_limit)
        self.calls.append((session, prompt))
        self.author_attempts.append({"session": session, "prompt": prompt, "images": list(images),
                                     "timeout": timeout_seconds, "frame_limit": frame_limit,
                                     "schema": copy.deepcopy(output_schema)})
        if len(self.author_attempts) == 1:
            self.batch_episodes, _ = json.JSONDecoder().raw_decode(prompt.split("本批次集号：", 1)[1])
            self.after_first_error()
            raise self.first_error
        if self.second_error:
            raise self.second_error
        if self.invalid_submission:
            return {"kind": "episode_body_batch", "episodes": []}
        # The finalization prompt intentionally does not resend source files
        # or the episode list. Continue the first session's retained context.
        return {"kind": "episode_body_batch", "episodes": [body(episode) for episode in self.batch_episodes]}


class AutonomousWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.ctx = Context(Path(self.temp.name))
        self.ctx.request["input"]["expectedEpisodes"] = [1, 2, 3, 4]
        self.frames, self.videos, self.overviews = {}, [], {}
        for episode in range(1, 5):
            file = self.ctx.run_dir / "evidence" / f"ep-{episode}" / "frame-test.jpg"
            media.write_json(file, {"fixture": episode})
            record = {"kind": "frame", "file": str(file), "sha256": media.sha256(file),
                      "episode": episode, "timeSeconds": 0, "videoSha256": str(episode) * 64}
            media.write_json(file.with_suffix(".json"), record)
            self.frames[episode] = record
            overview_file = file.parent / "overview.jpg"
            media.write_json(overview_file, {"overview": episode})
            navigation = [record]
            for seconds in (30, 54, 57, 59.9):
                image = file.parent / f"frame-{seconds}.jpg"
                media.write_json(image, {"fixture": episode, "seconds": seconds})
                frame = {**record, "file": str(image), "sha256": media.sha256(image), "timeSeconds": seconds}
                media.write_json(image.with_suffix(".json"), frame)
                navigation.append(frame)
            self.overviews[episode] = {"overview": str(overview_file), "frames": navigation}
            self.videos.append({"episode": episode, "sha256": str(episode) * 64,
                                "durationSeconds": 60, "hasAudio": True, "path": f"{episode}.mp4"})
        self.ctx.request["input"]["videos"] = copy.deepcopy(self.videos)
        self.client = BatchClient(self.ctx, self.frames)
        self.prefetched = []
        self.uncertain_episodes = set()
        manifest = {"sourceRoot": str(self.ctx.source_root), "runDir": str(self.ctx.run_dir), "videos": self.videos}
        patches = [patch.object(media, "workbook_rows", return_value=[
            {"sheetName": name, "rowNumber": 1, "cells": ["template"]}
            for name in ("原文大纲", "核心事件", "核心人物")]),
            patch.object(media, "prepare_videos", side_effect=lambda *args: {
                **manifest, "videos": [row for row in self.videos if row["episode"] in self.ctx.request["input"]["expectedEpisodes"]]}),
            patch.object(media, "initial_overview", side_effect=lambda manifest, episode, check: self.overviews[episode]),
            patch.object(media, "prefetch_subtitles", side_effect=self.prefetch),
            patch.object(tails, "prepare", return_value={"status": "skipped", "locations": [], "reason": "fixture"})]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def prefetch(self, manifest, episode, check, *, asr_timeout):
        check()
        self.prefetched.append(episode)
        file = self.ctx.run_dir / "evidence" / f"ep-{episode}" / "subtitle-test.json"
        payload = {"episode": episode, "videoSha256": str(episode) * 64,
                   "segments": [{"start": 55, "end": 59, "text": f"片尾原始台词{episode}"}]}
        media.write_json(file, payload)
        return {"evidence": [{"kind": "subtitle", "episode": episode, "file": str(file),
                              "sha256": media.sha256(file), "data": payload}],
                "coverage": {"episode": episode, "tailCoverageUncertain": episode in self.uncertain_episodes,
                             "tailGapSeconds": 1}}

    def select_episodes(self, episodes):
        self.ctx.request["input"]["expectedEpisodes"] = episodes
        for number, frame in self.frames.items():
            if number not in episodes:
                for file in Path(frame["file"]).parent.glob("frame*.json"):
                    file.unlink()

    def test_two_episode_batches_share_author_and_still_pass_all_release_gates(self):
        output = run_workflow(self.ctx, self.client)
        self.assertEqual("completed", output["status"], output["issues"])
        self.assertEqual([[1, 2], [3, 4]], [call[0] for call in self.client.batch_calls])
        self.assertEqual({"original-author-continuous"}, {call[1] for call in self.client.batch_calls})
        self.assertEqual([6, 6], [call[2] for call in self.client.batch_calls])
        self.assertTrue(all(len(call[3]) == 2 for call in self.client.batch_calls))
        sessions = [name for name, _ in self.client.calls]
        # Identity attribution is a first-class, bounded batch pass.  It must
        # run once per author batch and its ledger must be handed to the
        # corresponding author prompt rather than being silently skipped.
        # The scheduler may re-enter the final single episode after the
        # preceding batch is committed; that tail identity pass is still
        # bounded and must be present in the audit trail.
        self.assertEqual(["identity-batch-1", "identity-batch-3"],
                         [name for name in sessions if name.startswith("identity-batch-")])
        self.assertEqual(["review-1-0-0", "review-2-0-0", "review-3-0-0", "review-4-0-0"],
                         self.client.compact_reference_calls)
        self.assertLess(sessions.index("review-4-0-0"), sessions.index("core-author-0"))
        self.assertGreater(output["receipt"]["coreTables"]["startSequence"],
                           max(row["sequence"] for row in output["receipt"]["bodyPasses"]))
        previews = [(label, data["preview"]) for label, data in self.ctx.updates if "候选已生成" in label]
        self.assertEqual([2, 2, 4, 4], [len(data["episodes"]) for _, data in previews])
        self.assertTrue(all(not data["events"] and not data["characters"] for _, data in previews))
        prompts = [prompt for name, prompt in self.client.calls if name == AutonomousWorkflow.AUTHOR_SESSION]
        self.assertIn("片尾原始台词2", prompts[0])
        self.assertIn('"tailGapSeconds": 1', prompts[0])
        self.assertIn('"identityLedger"', prompts[0])
        self.assertIn('"episode": 2', prompts[1].split("最近已审前文：", 1)[1].split("本批原始证据：", 1)[0])
        identity_prompt = next(prompt for name, prompt in self.client.calls if name == "identity-batch-1")
        self.assertIn("不要调用shell、Python、rg、sed、cat", identity_prompt)
        self.assertNotIn("技能实际路径", identity_prompt)

    def test_configured_three_episode_author_batches_keep_each_episode_gate(self):
        self.select_episodes([1, 2, 3, 4])
        with patch.dict(os.environ, {AutonomousWorkflow.AUTHOR_BATCH_SIZE_ENV: "3"}):
            output = run_workflow(self.ctx, self.client)
        self.assertEqual("completed", output["status"], output["issues"])
        self.assertEqual([[1, 2, 3], [4]], [call[0] for call in self.client.batch_calls])
        self.assertEqual([1, 2, 3, 4], [row["episode"] for row in output["result"]["episodes"]])
        self.assertEqual([1, 2, 3, 4], [row["episode"] for row in output["receipt"]["bodyPasses"]])
        author_prompt = next(prompt for session, prompt in self.client.calls
                             if session == AutonomousWorkflow.AUTHOR_SESSION)
        self.assertIn("禁止运行shell、Python、ffmpeg、media_tools、transcribe", author_prompt)

    def test_author_batch_duration_cap_keeps_large_episodes_out_of_one_turn(self):
        workflow = AutonomousWorkflow(self.ctx, self.client)
        workflow.manifest = {"videos": [
            {"episode": episode, "durationSeconds": 180}
            for episode in range(1, 5)
        ]}
        with patch.dict(os.environ, {AutonomousWorkflow.AUTHOR_BATCH_SIZE_ENV: "3"}, clear=False):
            self.assertEqual([1], workflow.next_batch(1))

    def test_author_batch_duration_cap_allows_short_episodes_up_to_limit(self):
        workflow = AutonomousWorkflow(self.ctx, self.client)
        workflow.manifest = {"videos": [
            {"episode": episode, "durationSeconds": 100}
            for episode in range(1, 5)
        ]}
        with patch.dict(os.environ, {AutonomousWorkflow.AUTHOR_BATCH_SIZE_ENV: "3"}, clear=False):
            self.assertEqual([1, 2, 3], workflow.next_batch(1))

    def test_author_batch_duration_cap_rejects_invalid_bounds(self):
        workflow = AutonomousWorkflow(self.ctx, self.client)
        workflow.manifest = {"videos": self.videos}
        for value in ("119", "601", "seconds"):
            with self.subTest(value=value), patch.dict(
                    os.environ, {AutonomousWorkflow.AUTHOR_BATCH_SECONDS_ENV: value}, clear=False):
                with self.assertRaisesRegex(WorkflowBlocked, "OUTLINE_CODEX_AUTHOR_BATCH_SECONDS"):
                    workflow.next_batch(1)

    def test_prebuilt_images_are_grouped_by_episode_when_opted_in(self):
        self.select_episodes([1, 2])
        with patch.dict(os.environ, {packed.ENABLE_ENV: "1", packed.COUNT_ENV: "3"}):
            output = run_workflow(self.ctx, self.client)
        self.assertEqual("completed", output["status"], output["issues"])
        images = self.client.batch_calls[0][3]
        first_episode = [path for path in images if "/ep-1/" in path]
        second_episode = [path for path in images if "/ep-2/" in path]
        self.assertTrue(first_episode and second_episode)
        self.assertLess(images.index(first_episode[-1]), images.index(second_episode[0]))
        self.assertTrue(all("/ep-1/" in path for path in first_episode))
        self.assertTrue(all("/ep-2/" in path for path in second_episode))

    def test_author_and_independent_review_receive_same_labelled_name_frames(self):
        from compact_evidence import evidence_id
        self.select_episodes([1, 2])
        extracted = []

        def subtitles(manifest, episode, check, *, asr_timeout):
            prepared = self.prefetch(manifest, episode, check, asr_timeout=asr_timeout)
            document = prepared["evidence"][0]
            document["data"]["segments"] = [{"start": 49.74, "end": 50.78, "text": "我叫林小云"}]
            media.write_json(Path(document["file"]), document["data"])
            document["sha256"] = media.sha256(Path(document["file"]))
            return prepared

        def extract(manifest, episode, seconds, check):
            check()
            extracted.append((episode, seconds))
            file = self.ctx.run_dir / "evidence" / f"ep-{episode}" / f"frame-name-{seconds}.jpg"
            media.write_json(file, {"native-name-frame": [episode, seconds]})
            record = {"kind": "frame", "episode": episode, "videoSha256": str(episode) * 64,
                      "file": str(file), "timeSeconds": seconds, "sha256": media.sha256(file)}
            record["evidenceId"] = evidence_id(record)
            media.write_json(file.with_suffix(".json"), record)
            return record

        with patch.object(media, "prefetch_subtitles", side_effect=subtitles), patch.object(media, "extract_frame", side_effect=extract):
            output = run_workflow(self.ctx, self.client)
        self.assertEqual("completed", output["status"], output["issues"])
        self.assertEqual([(1, 49.91), (1, 50.61), (2, 49.91), (2, 50.61)], extracted)
        author_images = self.client.batch_calls[0][3]
        author_prompt = next(prompt for session, prompt in self.client.calls if session == AutonomousWorkflow.AUTHOR_SESSION)
        author_index, _ = json.JSONDecoder().raw_decode(author_prompt.split("直接提供的图片顺序：", 1)[1])
        for episode in (1, 2):
            session = f"review-{episode}-0-0"
            review_images = next(images for name, images in self.client.image_calls if name == session)
            review_prompt = next(prompt for name, prompt in self.client.calls if name == session)
            review_index, _ = json.JSONDecoder().raw_decode(review_prompt.split("姓名字幕核字图片索引：", 1)[1])
            self.assertEqual(2, len(review_index))
            for item in review_index:
                path = review_images[item["image"] - 1]
                self.assertIn(path, author_images)
                corresponding = author_index[author_images.index(path)]
                self.assertEqual(episode, corresponding["episode"])
                self.assertEqual(item["id"], corresponding["id"])
                self.assertEqual("姓名字幕核字", corresponding["purpose"])
            self.assertIn("ASR仅用于定位时间", review_prompt)
            self.assertIn("不能证明姓名汉字", review_prompt)

    def test_swapped_length_fields_are_corrected_in_one_focused_retry_before_candidate(self):
        self.select_episodes([1, 2])
        original_ask = self.client.ask
        author_prompts = []

        def response(prompt, images, output_schema, session, timeout_seconds, frame_limit=None):
            kind = output_schema["properties"]["kind"]["const"]
            if kind not in {"episode_body_batch", "body_length_patch"}:
                return original_ask(prompt, images, output_schema, session, timeout_seconds, frame_limit)
            author_prompts.append(prompt)
            self.assertEqual(AutonomousWorkflow.AUTHOR_SESSION, session)
            if len(author_prompts) == 1:
                for field, target in v.TARGETS.items():
                    self.assertIn(f"{field}：{target}字档", prompt)
                    description = output_schema["properties"]["episodes"]["items"]["properties"][field]["description"]
                    self.assertIn(f"{target}字档", description)
                result = original_ask(prompt, images, output_schema, session, timeout_seconds, frame_limit)
                for row in result["episodes"]:
                    row.update(summary="甲" * 180, synopsis="乙" * 50)
                return result
            # Both episodes' errors must reach this single corrective turn.
            for episode in (1, 2):
                self.assertIn(f"第{episode}集 summary：实际180字，要求45至55字", prompt)
                self.assertIn(f"第{episode}集 synopsis：实际50字，要求180至220字", prompt)
            self.assertEqual([], images)
            self.assertEqual(0, frame_limit)
            self.assertNotIn("本批原始证据：", prompt)
            self.assertFalse(any(key.startswith("candidate-body-") for key in self.ctx.checkpoints))
            self.assertFalse(any("候选已生成" in label for label, _ in self.ctx.updates))
            staged = [value for key, value in self.ctx.checkpoints.items() if key.startswith("pending-body-")]
            self.assertEqual([1, 2], sorted(value["body"]["episode"] for value in staged))
            self.assertTrue(all(value["pending"] and len(value["issues"]) == 2 for value in staged))
            submitted = json.loads(prompt.split("授权字数修订列表：", 1)[1])
            self.assertEqual("body_length_patch", kind)
            self.assertEqual({(episode, field) for episode in (1, 2) for field in ("summary", "synopsis")},
                             {(row["episode"], row["field"]) for row in submitted})
            return {"kind": kind, "patches": [{"episode": row["episode"], "field": row["field"],
                "value": "丁" * 45 if row["field"] == "summary" else "戊" * 180} for row in submitted]}

        with patch.object(self.client, "ask", side_effect=response):
            output = run_workflow(self.ctx, self.client)
        self.assertEqual("completed", output["status"], output["issues"])
        self.assertEqual(2, len(author_prompts))
        self.assertEqual([1, 2], [row["episode"] for row in output["receipt"]["bodyPasses"]])
        self.assertEqual(["review-1-0-0", "review-2-0-0"], self.client.compact_reference_calls)
        self.assertEqual([2, 2], [len(data["preview"]["episodes"]) for label, data in self.ctx.updates
                                 if "候选已生成" in label])
        for row in output["result"]["episodes"]:
            self.assertEqual("丁" * 45, row["summary"])
            self.assertEqual("戊" * 180, row["synopsis"])
            self.assertEqual("丙" * 500, row["content"])

    def test_repeated_swapped_fields_stay_pending_without_release_or_auto_swapping(self):
        self.select_episodes([1, 2])
        original_ask = self.client.ask
        attempts = []

        def response(prompt, images, output_schema, session, timeout_seconds, frame_limit=None):
            kind = output_schema["properties"]["kind"]["const"]
            if kind not in {"episode_body_batch", "body_length_patch"}:
                return original_ask(prompt, images, output_schema, session, timeout_seconds, frame_limit)
            attempts.append(prompt)
            if kind == "body_length_patch":
                repairs = json.loads(prompt.split("授权字数修订列表：", 1)[1])
                return {"kind": kind, "patches": [{"episode": row["episode"], "field": row["field"],
                    "value": row["current"]} for row in repairs]}
            return {"kind": "episode_body_batch", "episodes": [
                {**body(episode), "summary": "甲" * 180, "synopsis": "乙" * 50} for episode in (1, 2)]}

        with patch.object(self.client, "ask", side_effect=response):
            output = run_workflow(self.ctx, self.client)
        self.assertEqual("needs_review", output["status"])
        # One author batch plus up to three focused patches are allowed. The
        # fixture deliberately returns the same invalid fields, so the
        # workflow stops after the configured patch ceiling without releasing
        # or auto-swapping them.
        self.assertEqual(4, len(attempts))
        self.assertEqual([1, 2], [row["episode"] for row in output["preview"]["episodes"]])
        self.assertTrue(all(v.count(row["summary"]) == 180 for row in output["preview"]["episodes"]))
        self.assertFalse(output["receipt"]["passed"])
        self.assertFalse(any(key.startswith("candidate-body-") for key in self.ctx.checkpoints))
        self.assertFalse(any(session.startswith("review-") for session, _ in self.client.calls))
        for episode in (1, 2):
            for field in ("summary", "synopsis"):
                self.assertIn(f"第{episode}集 {field}：", "；".join(output["issues"]))

    def test_unreviewed_checkpoint_resumes_as_candidate_never_as_pass(self):
        self.select_episodes([1, 2])
        self.client.block_review = True
        workflow = AutonomousWorkflow(self.ctx, self.client)
        output = workflow.run()
        self.assertEqual("needs_review", output["status"])
        self.assertFalse(output["receipt"]["passed"])
        self.assertEqual([], workflow.passes)
        self.assertFalse(any(key.startswith("approved-body-") for key in self.ctx.checkpoints))
        self.assertEqual(2, len(output["preview"]["episodes"]))
        self.client.block_review = False
        self.client.calls.clear()
        output = AutonomousWorkflow(self.ctx, self.client).run()
        self.assertEqual("completed", output["status"], output["issues"])
        self.assertEqual(1, len(self.client.batch_calls))
        self.assertEqual(["review-1-0-0", "review-2-0-0"],
                         [name for name, _ in self.client.calls if name.startswith("review-")])

    def test_serial_quality_failure_defers_one_episode_and_processes_later_episodes(self):
        self.select_episodes([1, 2])
        self.ctx.request["maxRepairRounds"] = 0
        original_ask = self.client.ask

        def response(prompt, images, output_schema, session, timeout_seconds, frame_limit=None):
            result = original_ask(prompt, images, output_schema, session, timeout_seconds, frame_limit)
            if output_schema["properties"]["kind"]["const"] == "body_review" and session.startswith("review-1-"):
                evidence = result["checks"][0]["references"][0]
                issue = {"field": "content", "code": "cause", "quote": "丙",
                         "detail": "第1集关键因果仍需回查", "references": [evidence]}
                result["passed"] = False
                result["issues"] = [issue]
                next(check for check in result["checks"] if check["field"] == "content")["status"] = "needs_revision"
            return result

        with patch.object(self.client, "ask", side_effect=response):
            output = run_workflow(self.ctx, self.client)
        self.assertEqual("needs_review", output["status"])
        self.assertIn("第1集", "；".join(output["issues"]))
        self.assertIn("review-2-0-0", [name for name, _ in self.client.calls])
        self.assertEqual([2], output["receipt"]["recoveryProgress"]["approvedEpisodes"])

    def test_approved_resume_skips_author_media_and_body_review(self):
        first = AutonomousWorkflow(self.ctx, self.client).run()
        self.assertEqual("completed", first["status"])
        self.client.calls.clear()
        self.prefetched.clear()
        result = AutonomousWorkflow(self.ctx, self.client).run()
        self.assertEqual("completed", result["status"], result["issues"])
        self.assertEqual([], self.prefetched)
        self.assertFalse(any(name.startswith(("review-", "original-author", "identity")) for name, _ in self.client.calls))

    def test_unreached_batch_candidate_survives_multiple_automatic_revisions(self):
        self.select_episodes([1, 2])
        self.client.block_review = True
        for revision in range(3):
            self.ctx.request['revision'] = revision
            self.client.block_review = revision < 2
            output = AutonomousWorkflow(self.ctx, self.client).run()
            self.assertEqual('needs_review' if revision < 2 else 'completed', output['status'], output['issues'])
            previous = copy.deepcopy(self.ctx.checkpoints)
            self.ctx.checkpoints.clear()
            self.ctx.load_previous_checkpoint = lambda key, saved=previous: copy.deepcopy(saved.get(key))
        self.assertEqual(1, len(self.client.batch_calls))
        self.assertEqual([1, 2], [row['episode'] for row in output['receipt']['bodyPasses']])

    def test_runtime_and_input_sha_change_invalidate_candidate_keys(self):
        original = AutonomousWorkflow(self.ctx, self.client).candidate_key(1)
        self.ctx.runtime_identity["runtimeFingerprint"] = "d" * 64
        self.assertNotEqual(original, AutonomousWorkflow(self.ctx, self.client).candidate_key(1))
        self.ctx.runtime_identity["runtimeFingerprint"] = "c" * 64
        self.ctx.request["input"]["videos"][0]["sha256"] = "e" * 64
        self.assertNotEqual(original, AutonomousWorkflow(self.ctx, self.client).candidate_key(1))

    def test_probe_report_is_not_a_formal_candidate_checkpoint(self):
        workflow = AutonomousWorkflow(self.ctx, self.client)
        self.ctx.checkpoint(workflow.candidate_key(1), {"probeOnly": True, "candidate": body(1),
            "binding": workflow.content_binding, "sha256": v.digest(body(1)), "writerSession": workflow.AUTHOR_SESSION})
        with self.assertRaisesRegex(WorkflowBlocked, "候选检查点"):
            workflow.load_candidate(1)

    def test_duplicate_batch_episodes_cannot_reach_review_or_core(self):
        self.client.bad_batch = True
        output = AutonomousWorkflow(self.ctx, self.client).run()
        self.assertEqual("needs_review", output["status"])
        self.assertFalse(output["receipt"]["passed"])
        self.assertFalse(any(name.startswith(("review-", "core-")) for name, _ in self.client.calls))

    def test_nonconsecutive_selected_episodes_are_not_combined(self):
        self.select_episodes([1, 3])
        result = AutonomousWorkflow(self.ctx, self.client).run()
        self.assertEqual("completed", result["status"], result["issues"])
        self.assertEqual([[1], [3]], [call[0] for call in self.client.batch_calls])

    def test_core_revision_keeps_real_continuous_author_receipt(self):
        self.client.core_body_error = True
        result = AutonomousWorkflow(self.ctx, self.client).run()
        self.assertEqual("completed", result["status"], result["issues"])
        revised = next(row for row in result["receipt"]["bodyPasses"] if row["episode"] == 1)
        self.assertEqual(AutonomousWorkflow.AUTHOR_SESSION, revised["writerSession"])
        self.assertEqual(["corebody-1-1"], revised["repairSessions"])
        self.assertEqual("丁" * 500, result["result"]["episodes"][0]["content"])

    def test_author_has_all_approved_history_without_registering_it_as_current_evidence(self):
        workflow = AutonomousWorkflow(self.ctx, self.client)
        workflow.run()
        file = self.ctx.run_dir / "inputs" / "author-approved-history.json"
        history = json.loads(file.read_text())
        self.assertEqual([1, 2], [row["episode"] for row in history["episodes"]])
        self.assertNotIn(str(file), [doc["file"] for doc in workflow.docs])
        prompt = [prompt for name, prompt in self.client.calls if name == workflow.AUTHOR_SESSION][-1]
        self.assertIn(str(file), prompt)
        self.assertIn("不能替代本集原片证据", prompt)

    def test_uncertain_tail_frames_reach_author_and_independent_review(self):
        self.select_episodes([1, 2])
        self.uncertain_episodes.add(2)
        output = run_workflow(self.ctx, self.client)
        self.assertEqual("completed", output["status"], output["issues"])
        tail_frames = {row["file"] for row in self.overviews[2]["frames"] if row["timeSeconds"] in (54, 57)}
        self.assertTrue(tail_frames.issubset(self.client.batch_calls[0][3]))
        self.assertTrue(tail_frames.issubset(dict(self.client.image_calls)["review-2-0-0"]))

    def test_compact_review_keeps_full_subtitles_once_and_binds_visible_tail_image(self):
        self.select_episodes([1, 2])
        self.uncertain_episodes.add(2)

        def long_subtitles(manifest, episode, check, *, asr_timeout):
            result = self.prefetch(manifest, episode, check, asr_timeout=asr_timeout)
            document = result["evidence"][0]
            # Exceed the old 240-segment display cap. Every original line must
            # remain available, without a second canonical/compact copy.
            document["data"]["segments"] = [
                {"start": index / 5, "end": index / 5 + 0.1,
                 "text": f"本集原字幕【{episode:03d}:{index:04d}】"}
                for index in range(251)]
            media.write_json(Path(document["file"]), document["data"])
            document["sha256"] = media.sha256(Path(document["file"]))
            return result

        with patch.object(media, "prefetch_subtitles", side_effect=long_subtitles):
            output = run_workflow(self.ctx, self.client)
        self.assertEqual("completed", output["status"], output["issues"])
        prompt = dict(self.client.calls)["review-2-0-0"]
        for index in range(251):
            self.assertEqual(1, prompt.count(f"本集原字幕【002:{index:04d}】"))
        self.assertNotIn("本集原字幕【001:", prompt)

        def prompt_json(label):
            return json.JSONDecoder().raw_decode(prompt.split(label, 1)[1])[0]

        evidence = prompt_json("本集引用编号索引：")
        self.assertEqual({2}, {row["episode"] for row in evidence})
        frames = {row["id"]: row for row in evidence if row["kind"] == "frame"}
        locations = {row["id"]: row["file"] for row in prompt_json("原图位置（相对于工作目录；编号与上方索引一致）：")}
        image_index = prompt_json("本次直接提供的图片顺序（导航图不能代替原帧引用）：")
        actual_images = dict(self.client.image_calls)["review-2-0-0"]
        self.assertEqual(list(range(1, len(actual_images) + 1)), [row["image"] for row in image_index])
        tail_image = next(i + 1 for i, path in enumerate(actual_images) if Path(path).name == "frame-57.jpg")
        tail = next(row for row in image_index if row["image"] == tail_image)
        self.assertEqual(57, frames[tail["id"]]["timeSeconds"])
        self.assertEqual(str(self.ctx.run_dir / locations[tail["id"]]), actual_images[tail_image - 1])
        # A nearby frame exists in the same index: the provided tail image's
        # citation must not silently resolve to that different timestamp.
        self.assertNotEqual(tail["id"], next(key for key, row in frames.items() if row["timeSeconds"] == 59.9))
        for row in image_index:
            if row.get("kind") == "navigation":
                self.assertNotIn("id", row)
            else:
                self.assertEqual(str(self.ctx.run_dir / locations[row["id"]]), actual_images[row["image"] - 1])

    def test_client_retains_canonical_references_for_old_review_schema(self):
        self.select_episodes([1, 2])
        with patch.object(AutonomousWorkflow, "compact_reviews", False):
            output = AutonomousWorkflow(self.ctx, self.client).run()
        self.assertEqual("completed", output["status"], output["issues"])
        self.assertEqual([], self.client.compact_reference_calls)

    def test_author_timeout_submits_once_in_same_session_then_requires_independent_reviews(self):
        self.select_episodes([1, 2])
        self.ctx.request["stageTimeoutSeconds"] = 900
        client = TimeoutBatchClient(self.ctx, self.frames)
        output = run_workflow(self.ctx, client)
        self.assertEqual("completed", output["status"], output["issues"])
        self.assertEqual([AutonomousWorkflow.AUTHOR_SESSION], client.restarts)
        self.assertEqual(2, len(client.author_attempts))
        first, final = client.author_attempts
        self.assertEqual(first["session"], final["session"])
        self.assertEqual(first["schema"], final["schema"])
        self.assertEqual(900, first["timeout"])
        self.assertLessEqual(final["timeout"], 180)
        self.assertEqual(0, final["frame_limit"])
        self.assertEqual([], final["images"])
        self.assertTrue(first["images"])
        self.assertNotIn("本批原始证据：", final["prompt"])
        self.assertNotIn("片尾原始台词", final["prompt"])
        self.assertNotIn(str(self.ctx.run_dir), final["prompt"])
        sessions = [session for session, _ in client.calls]
        # The identity batch runs before the author; filter it out when
        # asserting the timeout recovery sequence. Both author turns stay in
        # the same session, followed by independent episode reviews.
        author_and_reviews = [session for session in sessions
                              if session == AutonomousWorkflow.AUTHOR_SESSION
                              or session.startswith("review-")]
        self.assertEqual([AutonomousWorkflow.AUTHOR_SESSION] * 2 + ["review-1-0-0", "review-2-0-0"],
                         author_and_reviews[:4])
        self.assertLess(sessions.index("review-2-0-0"), sessions.index("core-author-0"))
        self.assertTrue(output["receipt"]["passed"])

    def test_timeout_finalization_respects_remaining_total_budget(self):
        self.select_episodes([1, 2])
        self.ctx.request.update(stageTimeoutSeconds=900, budgetSeconds=200)
        client = TimeoutBatchClient(self.ctx, self.frames)
        with patch("workflow.time.monotonic", return_value=1000) as clock:
            client.after_first_error = lambda: setattr(clock, "return_value", 1111)
            output = run_workflow(self.ctx, client)
        self.assertEqual("completed", output["status"], output["issues"])
        self.assertEqual(200, client.author_attempts[0]["timeout"])
        self.assertEqual(89, client.author_attempts[1]["timeout"])

    def test_failed_second_author_turn_never_retries_or_publishes(self):
        self.select_episodes([1, 2])
        client = TimeoutBatchClient(self.ctx, self.frames)
        client.second_error = RunnerError("TURN_TIMEOUT", "fixture finalization timeout", 504)
        with self.assertRaises(RunnerError) as raised:
            run_workflow(self.ctx, client)
        self.assertEqual("TURN_TIMEOUT", raised.exception.code)
        self.assertEqual(2, len(client.author_attempts))
        self.assertEqual(1, len(client.restarts))
        self.assertFalse(any(session.startswith(("review-", "core-")) for session, _ in client.calls))
        self.assertFalse(any(key.startswith(("candidate-body-", "approved-body-")) for key in self.ctx.checkpoints))
        self.assertFalse((self.ctx.run_dir / "result.json").exists())

    def test_invalid_finalization_cannot_become_candidate_or_core(self):
        self.select_episodes([1, 2])
        client = TimeoutBatchClient(self.ctx, self.frames)
        client.invalid_submission = True
        output = run_workflow(self.ctx, client)
        self.assertEqual("needs_review", output["status"])
        self.assertFalse(output["receipt"]["passed"])
        # The timeout finalization returns an invalid empty batch. ask() gets
        # one structural retry after the recovery turn, then fails closed.
        self.assertEqual(3, len(client.author_attempts))
        self.assertFalse(any(session.startswith(("review-", "core-")) for session, _ in client.calls))
        self.assertFalse(any(key.startswith("candidate-body-") for key in self.ctx.checkpoints))

    def test_recovered_candidate_still_cannot_publish_when_review_fails(self):
        self.select_episodes([1, 2])
        client = TimeoutBatchClient(self.ctx, self.frames)
        client.block_review = True
        output = run_workflow(self.ctx, client)
        self.assertEqual("needs_review", output["status"])
        self.assertFalse(output["receipt"]["passed"])
        self.assertEqual(2, len(output["preview"]["episodes"]))
        self.assertTrue(any(key.startswith("candidate-body-") for key in self.ctx.checkpoints))
        self.assertFalse(any(key.startswith("approved-body-") for key in self.ctx.checkpoints))
        self.assertFalse(any(session.startswith("core-") for session, _ in client.calls))
        self.assertFalse((self.ctx.run_dir / "result.json").exists())

    def test_call_budget_exhaustion_does_not_restart_timed_out_author(self):
        self.select_episodes([1, 2])
        self.ctx.request["maxModelCalls"] = 1
        client = TimeoutBatchClient(self.ctx, self.frames)
        output = run_workflow(self.ctx, client)
        self.assertEqual("needs_review", output["status"])
        self.assertIn("模型调用预算已用完", "；".join(output["issues"]))
        # The identity ledger consumed the single allowed model call, so the
        # timed-out author was never submitted and cannot be restarted.
        self.assertEqual(0, len(client.author_attempts))
        self.assertEqual([], client.restarts)

    def test_total_budget_exhaustion_does_not_restart_timed_out_author(self):
        self.select_episodes([1, 2])
        self.ctx.request["budgetSeconds"] = 200
        client = TimeoutBatchClient(self.ctx, self.frames)
        with patch("workflow.time.monotonic", return_value=1000) as clock:
            client.after_first_error = lambda: setattr(clock, "return_value", 1200)
            output = run_workflow(self.ctx, client)
        self.assertEqual("needs_review", output["status"])
        self.assertFalse(output["receipt"]["passed"])
        self.assertEqual(1, len(client.author_attempts))
        self.assertEqual([], client.restarts)

    def test_stop_during_timeout_does_not_restart_or_publish(self):
        self.select_episodes([1, 2])
        client = TimeoutBatchClient(self.ctx, self.frames)
        def stopped():
            raise RunCancelled("fixture stopped")
        client.after_first_error = lambda: setattr(self.ctx, "require_active", stopped)
        with self.assertRaises(RunCancelled):
            run_workflow(self.ctx, client)
        self.assertEqual(1, len(client.author_attempts))
        self.assertEqual([], client.restarts)
        self.assertFalse((self.ctx.run_dir / "result.json").exists())

    def test_other_author_error_and_review_timeout_do_not_use_author_recovery(self):
        self.select_episodes([1, 2])
        client = TimeoutBatchClient(self.ctx, self.frames)
        client.first_error = RunnerError("RPC_ERROR", "fixture provider error")
        with self.assertRaises(RunnerError):
            run_workflow(self.ctx, client)
        self.assertEqual([], client.restarts)
        self.assertEqual(1, len(client.author_attempts))
        # Exercise an independent review timeout through the real workflow.
        # Only write_batch opts into author finalization.
        client = BatchClient(self.ctx, self.frames)
        original_ask = client.ask
        client.restarts = []
        client.restart_after_timeout = client.restarts.append
        def fail_review(prompt, images, output_schema, session, timeout_seconds, frame_limit=None):
            if output_schema["properties"]["kind"]["const"] == "body_review":
                raise RunnerError("TURN_TIMEOUT", "fixture review timeout", 504)
            return original_ask(prompt, images, output_schema, session, timeout_seconds, frame_limit)
        client.ask = fail_review
        with self.assertRaises(RunnerError):
            run_workflow(self.ctx, client)
        self.assertEqual([], client.restarts)
        self.assertFalse(any(session.startswith("core-") for session, _ in client.calls))

    def test_stop_is_not_converted_to_a_candidate_or_success(self):
        with patch.object(self.ctx, "require_active", side_effect=InterruptedError("stopped")):
            with self.assertRaises(InterruptedError):
                AutonomousWorkflow(self.ctx, self.client).run()
        self.assertEqual([], self.client.calls)
        self.assertFalse((self.ctx.run_dir / "result.json").exists())


if __name__ == "__main__":
    unittest.main()
