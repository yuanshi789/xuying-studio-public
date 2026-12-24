"""Focused contracts for the current local-media GPT one-pass workflow.

These tests deliberately avoid model calls, files from production, and the
historical test fixtures.  They exercise the boundary where the workflow
binds a source call to a GPT/max request and where completed invalid source
output is retained for a bounded protocol correction.
"""
from contextlib import contextmanager
from copy import deepcopy
import sys
import threading
import time
from pathlib import Path
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parents[1]))

import native_video_evidence as native
import original_native_one_pass_workflow as workflow_module
import source_field_repair as source_repair
import validation as v


class _Context:
    execution_id = "exec-contract"

    def __init__(self):
        self.checkpoints = []

    def checkpoint(self, key, value):
        self.checkpoints.append((key, deepcopy(value)))


class _MediaClient:
    def __init__(self, video, raw, call):
        self.video = video
        self.raw = raw
        self.last_call_receipt = call
        self.kwargs = None
        self.context = _Context()

    def ask(self, prompt, **kwargs):
        self.kwargs = kwargs
        self.last_call_receipt["session"] = kwargs["session"]
        return self.raw

    def close(self):
        return True

    def is_quiescent(self):
        return True


@contextmanager
def _admit(_phase, _deadline, _check):
    yield {"phase": _phase}


def _workflow(raw, client):
    instance = object.__new__(workflow_module.NativeOnePassWorkflow)
    instance.phase_admission = type("Admission", (), {"acquire": staticmethod(_admit), "peak": 1})()
    instance._workflow_lock = threading.RLock()
    instance._clients = []
    instance.phase_metrics = []
    instance._deadline = lambda: time.monotonic() + 30
    instance.active = lambda: None
    instance._reserve = lambda: None
    instance._new_client = lambda _video, _deadline: client
    instance.ctx = _Context()
    instance.content_binding = "binding"
    instance.usage = {"calls": 0}
    instance.usage_key = "usage"
    instance.max_calls = 20
    return instance


def _call(video):
    return {
        "callId": "source-call",
        "executionId": "exec-contract",
        "requestSHA256": "a" * 64,
        "responseSHA256": "b" * 64,
        "model": "gpt-6.1-sol",
        "effort": "max",
        "status": "completed",
        "transport": "gpt-local-media-responses",
        "videoSHA256": video["sha256"],
        "episode": video["episode"],
        "finishReason": "completed",
        "quiescent": True,
        "resultSHA256": v.digest({"episode": video["episode"]}),
        "stageHTTPAttempts": 1,
        "localFramesExtracted": 1,
    }


class CurrentWorkflowAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.video = {
            "path": "/source/ep-1.mp4", "sha256": "d" * 64,
            "sizeBytes": 100, "episode": 1, "durationSeconds": 60.0,
        }
        self.raw = {"episode": 1}

    def test_source_once_passes_authorized_windows_to_gpt_media_client(self):
        client = _MediaClient(self.video, self.raw, _call(self.video))
        runner = _workflow(self.raw, client)

        checked, raw, receipt = runner._once(
            "read source", {}, "onepass-read-video-1",
            lambda value, call: value,
            video=self.video,
            authorized_windows=[{"start": 4.0, "end": 9.0}],
        )

        self.assertEqual(checked, self.raw)
        self.assertEqual(raw, self.raw)
        self.assertEqual(receipt["model"], "gpt-6.1-sol")
        self.assertEqual(receipt["effort"], "max")
        self.assertEqual(client.kwargs["authorized_windows"], [{"start": 4.0, "end": 9.0}])
        self.assertIs(client.kwargs["video"], self.video)
        self.assertEqual(runner.phase_metrics[0]["session"], "onepass-read-video-1")

    def test_completed_invalid_source_call_is_attached_to_exception_once(self):
        client = _MediaClient(self.video, self.raw, _call(self.video))
        runner = _workflow(self.raw, client)

        with self.assertRaises(v.InvalidOutput) as caught:
            runner._once(
                "read source", {}, "onepass-read-video-1",
                lambda _value, _call: (_ for _ in ()).throw(v.InvalidOutput("bad source")),
                video=self.video,
                authorized_windows=[{"start": 4.0, "end": 9.0}],
            )

        error = caught.exception
        self.assertEqual(error.source_call_receipt["stageHTTPAttempts"], 1)
        self.assertEqual(error.source_raw_sha256, v.digest(self.raw))
        output_records = [value for key, value in runner.ctx.checkpoints if key.startswith("onepass-output-")]
        self.assertGreaterEqual(len(output_records), 1)
        self.assertFalse(output_records[-1]["programValidationPassed"])
        self.assertEqual(output_records[-1]["call"]["model"], "gpt-6.1-sol")
        self.assertEqual(len(runner.phase_metrics), 1)

    def test_protocol_correction_is_limited_to_wire_errors(self):
        for code in ("protocol_invalid", "answers_shape", "new_evidence_id_missing"):
            with self.subTest(code=code):
                self.assertTrue(workflow_module.protocol_recovery_allowed(
                    source_repair.ProtocolError("wire", code)))

        for code in ("conflicting_new_evidence", "conflicting_authorized_value", "source_validation_failed"):
            with self.subTest(code=code):
                self.assertFalse(workflow_module.protocol_recovery_allowed(
                    source_repair.ProtocolError("fact", code)))

    def test_current_admission_requires_gpt_max_reader_and_writer(self):
        request = {
            "originalNativeOnePass": True, "kind": "original",
            "originalNativeVideoEvidence": True, "model": "gpt-6.1-sol",
            "effort": "max", "nativeSourceModel": native.SOURCE_MODEL,
            "nativeSourceEffort": native.SOURCE_EFFORT,
            "nativeWorkflowProfile": workflow_module.PROFILE,
            "workflowPlanVersion": workflow_module.PLAN_VERSION,
            "sourceSupplementLimit": 1, "modelGlobalConcurrency": 4,
            "tolerancePercent": 10,
            "input": {"expectedEpisodes": [], "template": {}, "videos": []},
        }
        self.assertTrue(workflow_module.enabled(request))
        for field, value in (("model", "gemini-3.1-pro"), ("effort", "ultra")):
            with self.subTest(field=field):
                rejected = deepcopy(request)
                rejected[field] = value
                with self.assertRaises(ValueError):
                    workflow_module.enabled(rejected)


class CurrentFailureProgressTests(unittest.TestCase):
    def _runner(self):
        runner = object.__new__(workflow_module.NativeOnePassWorkflow)
        runner._workflow_lock = threading.RLock()
        runner.started = time.monotonic()
        runner.sources = {2: {"episode": 2}}
        runner.generated = {2: {"episode": 2, "outline50": "已经生成的第二集"}}
        runner.program_validations = {2: {"programValidationPassed": True}}
        runner.episode_notes = {}
        runner.request = {"title": "失败进度回归"}
        runner._pipeline = {
            "stage": "source-supplement", "totalEpisodes": 2,
            "episodeStages": [
                {"episode": 1, "stage": "source-supplement",
                 "sourceDiagnostic": {"blockingIssueCount": 1, "sourceSupplementCount": 1}},
                {"episode": 2, "stage": "generated"},
            ],
        }
        runner.persisted = []
        runner.updated = []
        runner.ctx = type("ProgressContext", (), {
            "persist": lambda _context, **state: runner.persisted.append(deepcopy(state)),
            "update": lambda _context, progress, **state: runner.updated.append(
                (progress, deepcopy(state))),
        })()
        return runner

    def test_transport_failure_progress_persists_diagnostic_and_healthy_preview(self):
        for error in (TimeoutError("private transport detail"),
                      ValueError("private decoder detail")):
            with self.subTest(error=type(error).__name__):
                runner = self._runner()
                runner._progress("failed", 1, error)

                state = runner.persisted[-1]["pipelineProgress"]
                failed, healthy = state["episodeStages"]
                self.assertEqual(failed["stage"], "failed")
                self.assertEqual(failed["sourceDiagnostic"],
                                 {"blockingIssueCount": 1, "sourceSupplementCount": 1})
                self.assertEqual(failed["error"]["message"],
                                 "本集模型传输未完成，原始记录已保留")
                self.assertNotIn("private", failed["error"]["message"])
                self.assertEqual(healthy["stage"], "generated")
                self.assertEqual(state["generatedCount"], 1)
                self.assertEqual(state["videoReadCount"], 1)
                self.assertEqual(state["stage"], "write-outline")
                self.assertEqual(runner.updated[-1][1]["preview"]["episodes"],
                                 [runner.generated[2]])
                self.assertIn("第1集：未完成，已保留阶段（1/2集）", runner.updated[-1][0])

    def test_invalid_output_progress_keeps_bounded_validation_message(self):
        runner = self._runner()
        error = v.InvalidOutput("正文净字数不合格：" + "检" * 600)
        runner._progress("failed", 1, error)

        failed = runner.persisted[-1]["pipelineProgress"]["episodeStages"][0]
        self.assertEqual(failed["error"]["message"], str(error)[:500])
        self.assertEqual(len(failed["error"]["message"]), 500)
        self.assertEqual(failed["sourceDiagnostic"]["blockingIssueCount"], 1)
        self.assertEqual(runner.updated[-1][1]["preview"]["episodes"],
                         [runner.generated[2]])


def _source_facts():
    return {
        "episode": 1,
        "persons": [{
            "id": "p1", "name": "张三", "nameStatus": "visible_spelling",
            "nameEvidence": "张三来了", "role": "主角", "aliases": [],
            "referenceMatch": {"status": "unknown", "anchorId": "",
                               "visualEvidenceIds": [], "basis": ""},
            "relations": [],
        }],
        "scenes": [{"id": "s1", "start": 0.0, "end": 5.0, "mode": "present"}],
        "events": [{
            "id": "e1", "sceneId": "s1", "start": 1.0, "end": 2.0,
            "mode": "present", "subjects": ["p1"], "speakerId": "p1",
            "speechMode": "dialogue", "action": "张三到来", "cause": "",
            "result": "众人注意到他", "evidenceIds": ["ev1"],
        }],
        "evidence": [{
            "id": "ev1", "sceneId": "s1", "start": 1.0, "end": 2.0,
            "kind": "subtitle", "personIds": ["p1"], "visiblePersonIds": [],
            "mentionedPersonIds": [], "speakerId": "p1",
            "speechMode": "dialogue", "text": "张三来了", "observation": "",
        }],
        "ending": "张三到来。", "endingEvidenceIds": ["ev1"],
        "notes": ["contract fixture"], "evidenceRequests": [],
    }


class CurrentSourcePatchFlowTests(unittest.TestCase):
    def setUp(self):
        self.video = {
            "path": "/source/ep-1.mp4", "sha256": "d" * 64,
            "sizeBytes": 100, "episode": 1, "durationSeconds": 60.0,
        }
        self.raw = _source_facts()
        issue = source_repair._issue("event", "e1", "cause", "原因需补证", 1.0, 3.0)
        self.contract = {
            "profile": source_repair.PROFILE, "episode": 1,
            "videoSha256": self.video["sha256"], "durationSeconds": 60.0,
            "sourceRawSha256": v.digest(self.raw), "projectedSha256": v.digest(self.raw),
            "projected": deepcopy(self.raw), "projectionLog": [], "issues": [issue],
            "issueSetSha256": v.digest([issue]),
        }
        self.raw_patch = {
            "protocol": source_repair.PROTOCOL, "kind": source_repair.PATCH_KIND,
            "episode": 1, "sourceRawSha256": self.contract["sourceRawSha256"],
            "issueSetSha256": self.contract["issueSetSha256"],
            "answers": {issue["id"]: {
                "resolved": True, "value": "受到邀请", "existingEvidenceIds": ["ev1"],
                "newEvidence": [], "notes": [],
            }},
            "riskAnswers": {},
        }

    def _run(self, merge_effects, outputs):
        clients = []
        for index, raw in enumerate(outputs):
            if index == 0:
                raw = {**raw, 'riskChecks': []}
            call = _call(self.video)
            call.update(callId=f"call-{index}", resultSHA256=v.digest(raw))
            clients.append(_MediaClient(self.video, raw, call))
        runner = _workflow(self.raw, clients[0])
        source_queue = iter(clients)
        runner._new_client = lambda _video, _deadline: next(source_queue)
        runner._reserve = lambda: runner.usage.update(calls=runner.usage["calls"] + 1)
        runner.manifest = {"videos": [self.video]}
        runner._cast_context = lambda: {"indexRawSha256": "e" * 64}
        runner.sources = {}
        runner.episode_notes = {}
        runner.run_dir = Path("/unused-contract-test")
        runner.progress = []
        runner._progress = lambda *args, **kwargs: runner.progress.append((args, deepcopy(kwargs)))
        stack = [
            patch.object(workflow_module.native, "validate_call", side_effect=lambda call, _video: call),
            patch.object(workflow_module.cast_index, "source_prompt", return_value=""),
            patch.object(workflow_module.source_repair, "prepare", return_value=self.contract),
            patch.object(workflow_module.source_repair, "merge", side_effect=merge_effects),
            patch.object(workflow_module.source_repair, "validate_final", return_value=deepcopy(self.raw)),
            patch.object(workflow_module.source_risk, "prepare", return_value={
                'contract': {'checks': [], 'fullRawSha256': v.digest({**self.raw, 'riskChecks': []}),
                             'riskSetSha256': v.digest([])}, 'issues': [],
                'receipt': {'programPass': True, 'checks': []}}),
            patch.object(workflow_module.source_risk, "merge", return_value={
                'facts': deepcopy(self.raw), 'receipt': {'programPass': True, 'checks': []}}),
            patch.object(workflow_module.media, "write_json"),
        ]
        for mocked in stack:
            mocked.start()
            self.addCleanup(mocked.stop)
        return runner, clients

    def test_wire_failure_has_one_correction_and_keeps_failed_call_phase(self):
        bad_patch = {**self.raw_patch, "answers": []}
        runner, clients = self._run(
            [source_repair.ProtocolError("answers format", "answers_shape"),
             (deepcopy(self.raw), {"programValidationPassed": True})],
            [self.raw, bad_patch, self.raw_patch],
        )

        packet = runner._source_episode(1)

        self.assertEqual(runner.usage["calls"], 3)
        self.assertEqual(packet["sourceSupplementCount"], 1)
        attempts = packet["sourceSupplementAttempts"]
        self.assertEqual([row["status"] for row in attempts], ["failed", "completed"])
        self.assertEqual([row["modelCalls"] for row in attempts], [1, 1])
        self.assertEqual(attempts[0]["call"]["callId"], "call-1")
        self.assertEqual(attempts[0]["resultSha256"], v.digest(bad_patch))
        self.assertEqual(attempts[1]["call"]["callId"], "call-2")
        self.assertEqual(len(runner.phase_metrics), 3)
        self.assertEqual({row["session"] for row in runner.phase_metrics}, {
            "onepass-read-video-1", "evidence-flow-source-supplement-1",
            "evidence-flow-source-supplement-1-protocol-correction",
        })
        for client in clients[1:]:
            self.assertEqual(client.kwargs["authorized_windows"], [{"start": 1.0, "end": 3.0}])
        recovery = [value for key, value in runner.ctx.checkpoints if key == "source-auto-recovery-1"][-1]
        self.assertEqual(recovery["result"], "succeeded")
        self.assertEqual(recovery["attempts"], attempts)
        self.assertEqual(sum(row["call"]["localFramesExtracted"] for row in attempts), 2)

    def test_second_wire_failure_is_terminal_and_does_not_call_a_third_patch(self):
        bad_patch = {**self.raw_patch, "answers": []}
        runner, clients = self._run(
            [source_repair.ProtocolError("first", "answers_shape"),
             source_repair.ProtocolError("second", "answers_shape")],
            [self.raw, bad_patch, bad_patch],
        )

        with self.assertRaises(source_repair.ProtocolError):
            runner._source_episode(1)

        self.assertEqual(runner.usage["calls"], 3)
        self.assertEqual(len(runner.phase_metrics), 3)
        recovery = [value for key, value in runner.ctx.checkpoints if key == "source-auto-recovery-1"][-1]
        self.assertEqual(recovery["result"], "failed")
        self.assertEqual(len(recovery["attempts"]), 2)
        self.assertTrue(all(row["call"] and row["modelCalls"] == 1 for row in recovery["attempts"]))
        self.assertNotIn(1, runner.sources)

    def test_fact_conflict_does_not_enter_protocol_correction(self):
        runner, _ = self._run(
            [source_repair.ProtocolError("conflicting fact", "conflicting_authorized_value")],
            [self.raw, self.raw_patch],
        )

        with self.assertRaises(source_repair.ProtocolError):
            runner._source_episode(1)

        self.assertEqual(runner.usage["calls"], 2)
        self.assertEqual(len(runner.phase_metrics), 2)
        self.assertFalse(any(key.startswith("source-auto-recovery-") for key, _ in runner.ctx.checkpoints))
        failed = [value for key, value in runner.ctx.checkpoints if key == "source-field-repair-failure-1"][-1]
        self.assertEqual(failed["sourcePatchCall"]["callId"], "call-1")
        self.assertFalse(failed["sourceFinalValidationPassed"])


if __name__ == "__main__":
    unittest.main()
