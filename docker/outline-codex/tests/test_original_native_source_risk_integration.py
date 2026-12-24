"""Current workflow integration with real risk/repair/media validators.

Only the HTTP model client and pre-existing cast bootstrap are supplied by
fixtures. Risk preparation, source repair, risk merging, phase scheduling,
and filesystem receipts run as actual production code. No network calls.
"""
from copy import deepcopy
from pathlib import Path
import sys
import threading
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))

import original_native_one_pass_workflow as workflow_module
from native_phase_admission import PhaseAdmission
import source_field_repair as source_repair
import source_risk_checks as source_risk
import validation as v
import test_original_native_current_integration as flow_fixture
import test_source_risk_checks as risk_fixture


class RealRiskWorkflowIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.media_fixture = risk_fixture.SourceRiskChecksTests("runTest")
        self.media_fixture.setUp()
        self.addCleanup(self.media_fixture.doCleanups)
        self.raw = deepcopy(self.media_fixture.raw)
        self.video = deepcopy(self.media_fixture.video)
        video_file = self.media_fixture.root / "episode-1.mp4"
        video_file.write_bytes(b"fixture-transport-does-not-decode-video")
        self.video.update(path=str(video_file), sizeBytes=video_file.stat().st_size, sha256=v.sha256(video_file))
        self.media_fixture.video = self.video
        self.cast = {"anchors": [], "binding": "binding", "indexRawSha256": "e" * 64,
            "sourceEpisode": 1, "sourceVideoSHA256": self.video["sha256"]}

    def _ordinary_contract(self):
        fact_view, _ = source_risk.split_raw(self.raw)
        return source_repair.prepare(fact_view, self.video, self.cast)

    def _patch(self, *, status="confirmed", changes=None, malformed=False):
        contract = self._ordinary_contract()
        answers = {}
        for issue in contract["issues"]:
            self.assertEqual((issue["targetKind"], issue["targetId"], issue["field"]), ("event", "e1", "cause"))
            answers[issue["id"]] = {"resolved": True, "value": "受到邀请", "existingEvidenceIds": ["ev1"],
                "newEvidence": [], "notes": []}
        return {"protocol": source_repair.PROTOCOL, "kind": source_repair.PATCH_KIND, "episode": 1,
            "sourceRawSha256": contract["sourceRawSha256"], "issueSetSha256": contract["issueSetSha256"],
            "answers": [] if malformed else answers,
            "riskAnswers": self.media_fixture.answer(status=status, changes=changes)}

    def _runner(self, outputs):
        clients = []
        for index, output in enumerate(outputs):
            call = self.media_fixture.call(output, supplement=index > 0)
            call.update(callId="call-" + str(index), executionId="exec-contract")
            clients.append(flow_fixture._MediaClient(self.video, deepcopy(output), call))
        runner = flow_fixture._workflow(self.raw, clients[0])
        source_queue = iter(clients)
        runner._new_client = lambda _video, _deadline: next(source_queue)
        runner._reserve = lambda: runner.usage.update(calls=runner.usage["calls"] + 1)
        runner.phase_admission = PhaseAdmission(4, pending_sources=[1])
        runner.manifest = {"videos": [self.video]}
        runner._cast_context = lambda: deepcopy(self.cast)
        runner.sources = {}
        runner.episode_notes = {}
        runner.generated = {}
        runner.program_validations = {}
        runner.source_terminal = set()
        runner._abort = threading.Event()
        runner.request = {"title": "风险合同测试"}
        runner.run_dir = self.media_fixture.root / "run"
        runner.progress = []
        runner._progress = lambda *args, **kwargs: runner.progress.append((args, deepcopy(kwargs)))
        return runner, clients

    def test_risk_only_with_no_ordinary_issues_uses_exactly_one_source_supplement(self):
        self.assertEqual(self._ordinary_contract()["issues"], [])
        patch = self._patch()
        runner, clients = self._runner([self.raw, patch])

        packet = runner._source_episode(1)

        self.assertEqual(runner.usage["calls"], 2)
        self.assertEqual(packet["sourceSupplementCount"], 1)
        self.assertEqual(len(packet["sourceSupplementAttempts"]), 1)
        self.assertTrue(packet["sourceRiskChecks"]["programPass"])
        self.assertFalse(packet["sourceRiskChecks"]["factPass"])
        self.assertEqual(packet["sourceRiskChecks"]["checks"][0]["status"], "confirmed")
        self.assertEqual(packet["facts"], source_risk.split_raw(self.raw)[0])
        self.assertEqual(packet["primaryFacts"], self.raw)
        self.assertEqual(clients[1].kwargs["authorized_windows"], [{"start": 1.0, "end": 4.0}])
        self.assertEqual(clients[1].kwargs["sampling_focus_windows"], [{"start": 1.0, "end": 4.0}])
        source_file = runner.run_dir / "one-pass" / "source-001.json"
        self.assertTrue(source_file.is_file())
        self.assertFalse(any(key.startswith("source-auto-recovery-") for key, _ in runner.ctx.checkpoints))
        self.assertEqual(set(clients[1].kwargs["output_schema"]["properties"]["riskAnswers"]["properties"]), {"risk1"})

    def test_unresolved_risk_never_enters_writer_or_core_under_actual_scheduler(self):
        runner, _ = self._runner([self.raw, self._patch(status="unresolved")])
        runner.prepare = lambda: [1]
        runner._bootstrap_cast = lambda: deepcopy(self.cast)
        writes = []
        runner._write_episode = lambda episode: writes.append(episode)

        result = runner.run()

        self.assertEqual(result["status"], "needs_review")
        self.assertFalse(result["receipt"]["programValidationPassed"])
        self.assertEqual(writes, [])
        self.assertEqual(runner.generated, {})
        self.assertEqual(runner.sources, {})
        self.assertEqual(runner.usage["calls"], 2)
        self.assertNotIn("build-core", [args[0] for args, _ in runner.progress])
        self.assertFalse((runner.run_dir / "one-pass" / "source-001.json").exists())
        failures = [value for key, value in runner.ctx.checkpoints if key == "source-risk-failure-1"]
        self.assertEqual(failures[-1]["riskReceipt"]["unresolvedRiskIds"], ["risk1"])
        self.assertFalse(failures[-1]["sourceFinalValidationPassed"])
        self.assertFalse(any(key.startswith("source-auto-recovery-") for key, _ in runner.ctx.checkpoints))

    def test_protocol_correction_retains_real_risk_schema_window_and_failed_receipt(self):
        bad_patch, good_patch = self._patch(malformed=True), self._patch()
        runner, clients = self._runner([self.raw, bad_patch, good_patch])

        packet = runner._source_episode(1)

        self.assertEqual(runner.usage["calls"], 3)
        self.assertEqual(packet["sourceSupplementCount"], 1)
        attempts = packet["sourceSupplementAttempts"]
        self.assertEqual([attempt["status"] for attempt in attempts], ["failed", "completed"])
        self.assertEqual(attempts[0]["resultSha256"], v.digest(bad_patch))
        self.assertEqual(attempts[0]["call"]["callId"], "call-1")
        self.assertEqual(attempts[1]["call"]["callId"], "call-2")
        self.assertTrue(packet["sourceRiskChecks"]["programPass"])
        for client in clients[1:]:
            self.assertEqual(client.kwargs["authorized_windows"], [{"start": 1.0, "end": 4.0}])
            self.assertEqual(client.kwargs["sampling_focus_windows"], [{"start": 1.0, "end": 4.0}])
            self.assertEqual(set(client.kwargs["output_schema"]["properties"]["riskAnswers"]["properties"]), {"risk1"})
        self.assertEqual(clients[1].kwargs["output_schema"], clients[2].kwargs["output_schema"])
        recovery = [value for key, value in runner.ctx.checkpoints if key == "source-auto-recovery-1"][-1]
        self.assertEqual(recovery["result"], "succeeded")
        self.assertEqual(recovery["attempts"], attempts)
        self.assertEqual(len(runner.phase_metrics), 3)

    def test_second_protocol_failure_is_terminal_and_does_not_drop_risks(self):
        bad_patch = self._patch(malformed=True)
        runner, clients = self._runner([self.raw, bad_patch, bad_patch])

        with self.assertRaises(source_repair.ProtocolError):
            runner._source_episode(1)

        self.assertEqual(runner.usage["calls"], 3)
        self.assertEqual(len(clients), 3)
        self.assertEqual(runner.sources, {})
        recovery = [value for key, value in runner.ctx.checkpoints if key == "source-auto-recovery-1"][-1]
        self.assertEqual(recovery["result"], "failed")
        self.assertEqual(len(recovery["attempts"]), 2)
        self.assertIn("risk1", clients[2].kwargs["output_schema"]["properties"]["riskAnswers"]["properties"])

    def test_ordinary_wide_issue_preserves_narrow_risk_focus_in_same_call(self):
        self.raw["evidenceRequests"] = [{"id": "need-cause", "targetKind": "event", "targetId": "e1",
            "field": "cause", "reason": "原因需要原视频补证", "start": 0.0, "end": 8.0}]
        self.assertEqual(len(self._ordinary_contract()["issues"]), 1)
        runner, clients = self._runner([self.raw, self._patch()])

        packet = runner._source_episode(1)

        self.assertEqual(runner.usage["calls"], 2)
        self.assertEqual(packet["sourceSupplementCount"], 1)
        self.assertEqual(packet["facts"]["events"][0]["cause"], "受到邀请")
        self.assertEqual(clients[1].kwargs["authorized_windows"], [
            {"start": 0.0, "end": 8.0}, {"start": 1.0, "end": 4.0}])
        self.assertEqual(clients[1].kwargs["sampling_focus_windows"], [{"start": 1.0, "end": 4.0}])
        self.assertEqual(packet["sourceRiskChecks"]["checks"][0]["before"], {"cause": "受到邀请"})
        self.assertEqual(packet["sourceRiskChecks"]["checks"][0]["after"], {"cause": "受到邀请"})

    def test_real_risk_field_patch_survives_final_source_validation_without_touching_old_quotes(self):
        patch = self._patch(status="corrected", changes={"cause": "明确收到邀请"})
        runner, _ = self._runner([self.raw, patch])

        packet = runner._source_episode(1)

        self.assertEqual(packet["facts"]["events"][0]["cause"], "明确收到邀请")
        self.assertEqual(packet["facts"]["evidence"], self.raw["evidence"])
        self.assertEqual(packet["sourceRiskChecks"]["checks"][0]["before"], {"cause": ""})
        self.assertEqual(packet["sourceRiskChecks"]["checks"][0]["after"], {"cause": "明确收到邀请"})
        self.assertEqual(packet["sourceRiskChecks"]["checks"][0]["sourceCallId"], "call-1")
        self.assertFalse(packet["factPass"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
