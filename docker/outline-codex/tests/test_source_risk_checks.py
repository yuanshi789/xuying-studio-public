"""Risk-gate contracts bind actual local frame/ASR files; no model/network calls."""
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))

from compact_evidence import evidence_id
import native_video_evidence as native
import source_risk_checks as risk
import timed_native_evidence as timed
import validation as v
from test_source_field_repair import _facts


class SourceRiskChecksTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.video = {"episode": 1, "durationSeconds": 10.0, "sha256": "a" * 64, "sizeBytes": 100}
        self.image = self.root / "source.png"
        self.image.write_bytes(b"same-video-png")
        self.frame_id = evidence_id({"kind": "frame", "episode": 1, "sha256": "b" * 64, "timeSeconds": 2.0})
        self.raw = {**_facts(), "riskChecks": [{"id": "risk1", "kind": "cause", "targetKind": "event",
            "targetId": "e1", "start": 1.0, "end": 4.0, "fields": ["cause"],
            "sourceRefs": {"frameIds": [self.frame_id], "subtitleIds": []}, "status": "needs_check"}]}


    def call(self, result, *, supplement=False, audio=False):
        start, end = (1.0, 4.0) if supplement else (0.0, 10.0)
        call = {"callId": "supplement-call" if supplement else "primary-call", "requestSHA256": "c" * 64,
            "responseSHA256": "d" * 64, "resultSHA256": v.digest(result), "requestHash": "e" * 64,
            "requestSHA256Scope": "http-request-body", "responseSHA256Scope": "json-body",
            "videoSHA256": self.video["sha256"], "videoBytes": self.video["sizeBytes"],
            "videoIncluded": False, "derivedMediaIncluded": True, "episode": 1, "durationSeconds": 10.0,
            "model": "gpt-6.1-sol", "effort": "max", "provider": native.PROVIDER,
            "finishReason": "completed", "candidateCount": 1, "candidateCountScope": "parsed-final-message",
            "status": "completed", "transport": "gpt-local-media-responses", "mediaProfile": native.MEDIA_PROFILE,
            "sourceReadMode": "local-asr-and-png", "sampledVisualSource": True, "completeVideoRead": False,
            "completedResponseParsed": True, "quiescent": True, "httpRequests": 1,
            "inputImages": 1, "localFramesExtracted": 1, "frameBudget": 12,
            "sourceFrames": [{"id": self.frame_id, "path": str(self.image), "sha256": v.sha256(self.image),
                "sourceFrameSHA256": "b" * 64, "episode": 1, "timeSeconds": 2.0, "videoSha256": self.video["sha256"]}],
            "subtitleCount": 0, "subtitleSources": [], "subtitleSegments": [], "subtitleCoverage": {"hasAudio": False},
            "subtitleMaterialSHA256": v.digest([]), "subtitleTruncated": False,
            "authorizedWindows": [{"start": start, "end": end}],
            "responseDiagnostics": {"completedResponseParsed": True, "responseSHA256": "d" * 64,
                                    "responseSHA256Scope": "json-body"}}
        if audio:
            profile = {"version": "whisper-test", "model": "small"}
            profile["id"] = hashlib.sha256(json.dumps(profile, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            payload = {"episode": 1, "videoSha256": self.video["sha256"], "start": start, "end": end,
                "profile": profile, "recognitionStatus": "text_detected", "emptyReason": None,
                "segments": [{"start": 1.0, "end": 3.0, "text": "因为张三收到邀请"}]}
            path = self.root / ("supplement-asr.json" if supplement else "primary-asr.json")
            path.write_text(json.dumps(payload, ensure_ascii=False))
            sha = v.sha256(path)
            segment_id = evidence_id({"kind": "subtitle", "episode": 1, "sha256": sha}, segment_index=0)
            delivered = [{"id": segment_id, **payload["segments"][0]}]
            call.update(subtitleCount=1, subtitleCoverage={"hasAudio": True}, subtitleSegments=delivered,
                subtitleMaterialSHA256=v.digest(delivered), subtitleSources=[{"path": str(path), "sha256": sha,
                    "episode": 1, "videoSHA256": self.video["sha256"], "start": start, "end": end,
                    "profile": profile, "segmentCount": 1, "recognitionStatus": "text_detected", "emptyReason": None}])
        return call


    def prepared(self):
        return risk.prepare(self.raw, self.video, self.call(self.raw))

    def answer(self, *, status="confirmed", changes=None):
        return {"risk1": {"status": status, "changes": {} if changes is None else changes,
            "sourceRefs": {"frameIds": [self.frame_id], "subtitleIds": []}, "newEvidence": [],
            "notes": ["定点原画面读取"]}}


    def apply(self, answers, *, audio=False, after=None, call=None):
        contract = self.prepared()["contract"]
        before, _ = risk.split_raw(self.raw)
        envelope = {"protocol": "id-reference-source-patch-v1", "answers": {}, "riskAnswers": answers}
        actual_call = self.call(envelope, supplement=True, audio=audio) if call is None else call
        return risk.merge(before, before if after is None else after, contract, answers, self.video,
            actual_call, supplement_raw=envelope)

    def test_schema_addition_keeps_source_fact_schema_separate(self):
        schema = risk.with_risk_schema(timed.schema(self.video), self.video)
        v.conform(self.raw, schema)
        facts, checks = risk.split_raw(self.raw)
        self.assertEqual(facts, _facts())
        self.assertEqual(checks, self.raw["riskChecks"])
        self.assertEqual(schema["properties"]["riskChecks"]["maxItems"], 3)
        with self.assertRaises(v.InvalidOutput):
            v.conform(self.raw, timed.schema(self.video))

    def test_prepare_binds_primary_result_and_routes_risks_to_unique_supplement(self):
        before = copy.deepcopy(self.raw)
        prepared = self.prepared()
        self.assertEqual(self.raw, before)
        self.assertEqual(len(prepared["issues"]), 1)
        self.assertEqual(prepared["issues"][0]["field"], "risk_source_check")
        self.assertTrue(prepared["issues"][0]["blocking"])
        self.assertFalse(prepared["receipt"]["programPass"])
        self.assertFalse(prepared["receipt"]["factPass"])
        self.assertEqual(prepared["contract"]["fullRawSha256"], v.digest(self.raw))

    def test_confirmed_records_real_frame_bytes_sha_time_and_sample_limit(self):
        result = self.apply(self.answer())
        self.assertEqual(result["facts"], _facts())
        receipt = result["receipt"]
        proof = receipt["checks"][0]["mediaReferences"]["frames"][0]
        self.assertEqual(proof["sha256"], v.sha256(self.image))
        self.assertEqual(proof["timeSeconds"], 2.0)
        self.assertTrue(receipt["programPass"])
        self.assertFalse(receipt["factPass"])
        self.assertFalse(receipt["completeVideoRead"])
        self.assertEqual(receipt["additionalModelCalls"], 0)
        self.assertIn("抽样检查不等于全片事实准确", receipt["notice"])


    def test_precise_event_patch_preserves_all_source_rows_and_topology(self):
        raw_before = copy.deepcopy(self.raw)
        answer = self.answer(status="corrected", changes={"cause": "因为张三收到邀请"})
        result = self.apply(answer)
        self.assertEqual(self.raw, raw_before)
        self.assertEqual(result["facts"]["events"][0]["cause"], "因为张三收到邀请")
        self.assertEqual(result["facts"]["evidence"], self.raw["evidence"])
        self.assertEqual(result["facts"]["persons"], self.raw["persons"])
        self.assertEqual(result["receipt"]["checks"][0]["before"], {"cause": ""})

    def test_real_asr_segments_are_bound_to_original_file_sha_index_and_raw_text(self):
        answers = self.answer(status="corrected", changes={"cause": "因为张三收到邀请"})
        envelope = {"riskAnswers": answers}
        call = self.call(envelope, supplement=True, audio=True)
        answers["risk1"]["sourceRefs"]["subtitleIds"] = [call["subtitleSegments"][0]["id"]]
        envelope["riskAnswers"] = answers
        call["resultSHA256"] = v.digest(envelope)
        before, _ = risk.split_raw(self.raw)
        result = risk.merge(before, before, self.prepared()["contract"], answers, self.video,
                            call, supplement_raw=envelope)
        segment = result["receipt"]["checks"][0]["mediaReferences"]["asrSegments"][0]
        self.assertEqual(segment["text"], "因为张三收到邀请")
        self.assertEqual(segment["start"], 1.0)
        self.assertEqual(segment["fileSHA256"], v.sha256(Path(segment["file"])))
        self.assertEqual(segment["segmentIndex"], 0)


    def test_unresolved_blocks_body_and_preserves_failure_receipt(self):
        with self.assertRaises(risk.RiskError) as caught:
            self.apply(self.answer(status="unresolved"))
        self.assertEqual(caught.exception.risk_receipt["unresolvedRiskIds"], ["risk1"])
        self.assertFalse(caught.exception.risk_receipt["programPass"])
        self.assertEqual(caught.exception.recovery_category, "source_fact_or_media")

    def test_no_risk_does_not_claim_fact_approval_or_add_source_calls(self):
        self.raw["riskChecks"] = []
        prepared = self.prepared()
        before, _ = risk.split_raw(self.raw)
        result = risk.merge(before, before, prepared["contract"], {}, self.video)
        self.assertEqual(prepared["issues"], [])
        self.assertFalse(result["receipt"]["samplePerformed"])
        self.assertFalse(result["receipt"]["factPass"])
        self.assertEqual(result["receipt"]["coverage"], "no-declared-risk-sample")

    def test_primary_hash_media_ids_window_and_target_closure_reject_fabrication(self):
        for mutation, message in (({"targetId": "unknown"}, "不属于"), ({"fields": []}, "不闭合"),
                                  ({"fields": ["id"]}, "取值不符"), ({"start": 11.0}, "风险窗口"),
                                  ({"sourceRefs": {"frameIds": ["ev1"], "subtitleIds": []}}, "未属于")):
            raw = copy.deepcopy(self.raw)
            raw["riskChecks"][0].update(mutation)
            with self.subTest(mutation=mutation), self.assertRaisesRegex(v.InvalidOutput, message):
                risk.prepare(raw, self.video, self.call(raw))
        bad_call = self.call(self.raw)
        bad_call["resultSHA256"] = "f" * 64
        with self.assertRaisesRegex(risk.RiskError, "完整模型结果"):
            risk.prepare(self.raw, self.video, bad_call)


    def test_risk_count_cannot_exceed_the_bound(self):
        self.raw["riskChecks"] = [{**self.raw["riskChecks"][0], "id": "r" + str(index)} for index in range(4)]
        with self.assertRaisesRegex(risk.RiskError, "超过授权预算"):
            self.prepared()

    def test_patch_cannot_change_id_topology_raw_quotes_or_unlisted_field(self):
        for field in ("id", "sceneId", "start", "evidenceIds", "text", "action"):
            answers = self.answer(status="corrected", changes={field: "unauthorized"})
            with self.subTest(field=field), self.assertRaises(v.InvalidOutput):
                self.apply(answers)

    def test_media_file_changes_or_fake_ids_are_rejected(self):
        contract = self.prepared()["contract"]
        answers = self.answer()
        envelope = {"riskAnswers": answers}
        call = self.call(envelope, supplement=True)
        self.image.write_bytes(b"changed-frame")
        before, _ = risk.split_raw(self.raw)
        with self.assertRaises(v.InvalidOutput):
            risk.merge(before, before, contract, answers, self.video, call, supplement_raw=envelope)
        self.image.write_bytes(b"same-video-png")
        call["sourceFrames"][0]["id"] = "made-up-frame"
        with self.assertRaisesRegex(risk.RiskError, "原帧SHA/时间"):
            risk.merge(before, before, contract, answers, self.video, call, supplement_raw=envelope)


    def test_model_evidence_or_asr_alone_cannot_approve_high_risk(self):
        answers = self.answer()
        answers["risk1"]["sourceRefs"]["frameIds"] = []
        with self.assertRaisesRegex(risk.RiskError, "真实原画面"):
            self.apply(answers)


    def test_asr_text_or_segment_id_cannot_be_swapped_even_with_new_material_hash(self):
        for mutation in ({"text": "伪造原话"}, {"id": "ev1"}):
            answers = self.answer()
            envelope = {"riskAnswers": answers}
            call = self.call(envelope, supplement=True, audio=True)
            call["subtitleSegments"][0].update(mutation)
            call["subtitleMaterialSHA256"] = v.digest(call["subtitleSegments"])
            before, _ = risk.split_raw(self.raw)
            with self.subTest(mutation=mutation), self.assertRaises(v.InvalidOutput):
                risk.merge(before, before, self.prepared()["contract"], answers, self.video,
                           call, supplement_raw=envelope)


    def test_conflicting_ordinary_patch_or_two_risk_values_is_not_content_retry(self):
        after = _facts()
        after["events"][0]["cause"] = "普通补证的另一事实"
        with self.assertRaisesRegex(risk.RiskError, "事实冲突"):
            self.apply(self.answer(status="corrected", changes={"cause": "风险补证的新事实"}), after=after)
        self.raw["riskChecks"].append({**copy.deepcopy(self.raw["riskChecks"][0]), "id": "risk2"})
        answers = self.answer(status="corrected", changes={"cause": "一个事实"})
        answers["risk2"] = copy.deepcopy(answers["risk1"])
        answers["risk2"]["changes"]["cause"] = "另一个事实"
        with self.assertRaisesRegex(risk.RiskError, "事实冲突"):
            self.apply(answers)

    def test_precise_name_patch_keeps_unknown_or_visible_spelling_contract(self):
        self.raw["riskChecks"][0].update(kind="name", targetKind="person", targetId="p1",
            fields=["name", "nameStatus", "nameEvidence"])
        answer = self.answer(status="corrected", changes={"name": "李四", "nameEvidence": "姓名牌李四"})
        proof = {**copy.deepcopy(self.raw["evidence"][0]), "id": "new-name", "text": "姓名牌李四"}
        answer["risk1"]["newEvidence"] = [proof]
        result = self.apply(answer)
        self.assertEqual(result["facts"]["persons"][0]["name"], "李四")
        self.assertEqual(result["facts"]["evidence"][:-1], self.raw["evidence"])
        self.assertEqual(result["facts"]["evidence"][-1], proof)
        with self.assertRaisesRegex(risk.RiskError, "未知姓名"):
            self.apply(self.answer(status="corrected", changes={"nameStatus": "unknown"}))


    def test_new_event_evidence_appends_only_same_scene_original_window_refs(self):
        answers = self.answer(status="corrected", changes={"cause": "因为收到邀请"})
        proof = {**copy.deepcopy(self.raw["evidence"][0]), "id": "new-cause", "text": "因为收到邀请"}
        answers["risk1"]["newEvidence"] = [proof]
        result = self.apply(answers)
        self.assertEqual(result["facts"]["events"][0]["evidenceIds"], ["ev1", "new-cause"])
        self.assertEqual(result["receipt"]["checks"][0]["newEvidenceIds"], ["new-cause"])
        self.assertEqual(result["facts"]["evidence"][0], self.raw["evidence"][0])


    def test_new_risk_evidence_cannot_cover_old_ids_quotes_or_missing_actual_frame(self):
        for mutation in ({"id": "ev1"}, {"start": 3.0, "end": 3.5}):
            answers = self.answer(status="corrected", changes={"cause": "因为收到邀请"})
            proof = {**copy.deepcopy(self.raw["evidence"][0]), "id": "new-cause", "text": "原片新看到的字",
                     **mutation}
            answers["risk1"]["newEvidence"] = [proof]
            with self.subTest(mutation=mutation), self.assertRaises(v.InvalidOutput):
                self.apply(answers)


    def test_answer_is_bound_to_actual_full_supplement_result(self):
        answers = self.answer()
        envelope = {"riskAnswers": answers}
        call = self.call({"riskAnswers": {}}, supplement=True)
        before, _ = risk.split_raw(self.raw)
        with self.assertRaisesRegex(risk.RiskError, "完整source补证结果"):
            risk.merge(before, before, self.prepared()["contract"], answers, self.video,
                       call, supplement_raw=envelope)


if __name__ == "__main__":
    unittest.main(verbosity=2)
