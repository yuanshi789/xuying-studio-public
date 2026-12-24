"""Independent pure-protocol checks using synthetic original-video receipts."""
from copy import deepcopy
import json
import unittest

import test_semantic_completion_native as fixture
import desktop_attribution_verification as verification
import desktop_semantic_recovery as semantic
import desktop_semantic_recovery_runtime as runtime
import validation as v


class IndependentAttributionVerificationProtocolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = fixture.SemanticCompletionNative(
            "test_name_completion_commits_and_receipt_restores")
        cls.fixture.setUp()
        cls.fixture.relation = True
        cls.fixture.resolve()
        plan = cls.fixture.plan()
        extension = plan["adaptiveNameEvidence"]
        parent = extension[semantic.KEY]["1"]["requests"][-1]
        actual = cls.fixture.h.ctx.session(parent["session"])
        cls.frames = runtime.evidence_frames(cls.fixture.h.flow, parent, actual["result"])
        cls.texts = runtime.adaptive().verified_texts(
            cls.fixture.h.flow, plan, extension, cls.frames)
        outcome = semantic.validate(actual["result"], parent, cls.frames, cls.texts)
        cls.original = deepcopy(parent)
        cls.original.update(
            requestProtocol=verification.PROTOCOL,
            proposalSource={key: parent[key] for key in ("runId", "session", "sessionSha256")},
            proposalResponse=deepcopy(actual["result"]),
            proposalBody=deepcopy(outcome["afterBody"]),
        )

    @classmethod
    def tearDownClass(cls):
        cls.fixture.tearDown()

    def setUp(self):
        self.record = deepcopy(self.original)
        self.raw = deepcopy(self.record["proposalResponse"])

    def validate(self):
        return verification.validate(self.raw, self.record, self.frames, self.texts)

    def test_empty_edits_confirm_all_original_edits_without_mutation(self):
        self.raw["edits"] = []
        before = deepcopy((self.raw, self.record))
        effective = verification.effective_response(self.raw, self.record)
        self.assertEqual(effective["edits"], self.record["proposalResponse"]["edits"])
        result = self.validate()
        self.assertEqual(result["body"], self.record["proposalBody"])
        self.assertEqual(result["body"]["notes"], self.record["beforeBody"]["notes"])
        self.assertFalse(result["factualAccuracyVerified"])
        self.assertEqual((self.raw, self.record), before)

    def test_partial_edit_keeps_other_fields_and_distinct_digests(self):
        self.raw["edits"] = [deepcopy(self.raw["edits"][0])]
        self.raw["edits"][0]["after"] = self.raw["edits"][0]["after"].replace("说明", "陈述")
        effective = verification.effective_response(self.raw, self.record)
        self.assertEqual(len(effective["edits"]), 3)
        self.assertEqual(effective["edits"][1:], self.record["proposalResponse"]["edits"][1:])
        result = self.validate()
        self.assertIn("陈述", result["body"]["summary"])
        self.assertEqual(result["body"]["synopsis"], self.record["proposalBody"]["synopsis"])
        proof = result["attributionEditVerification"]
        self.assertEqual(proof["proposalResponseSha256"], v.digest(self.record["proposalResponse"]))
        self.assertEqual(proof["verificationResponseSha256"], v.digest(self.raw))
        self.assertEqual(proof["effectiveResponseSha256"], v.digest(effective))
        self.assertNotEqual(proof["proposalResponseSha256"], proof["verificationResponseSha256"])

    def test_field_before_or_dependencies_cannot_expand_scope(self):
        mutations = [
            lambda row: row.update(field="content"),
            lambda row: row.update(before=row["before"] + "无关句。"),
            lambda row: row.update(dependencyOccurrenceIds=["new-unrelated-occurrence"]),
        ]
        for mutate in mutations:
            with self.subTest(mutate=mutate):
                raw = deepcopy(self.raw)
                mutate(raw["edits"][0])
                with self.assertRaises(ValueError):
                    verification.effective_response(raw, self.record)

    def test_duplicate_edit_is_rejected(self):
        self.raw["edits"].append(deepcopy(self.raw["edits"][0]))
        with self.assertRaises(ValueError):
            verification.effective_response(self.raw, self.record)

    def test_new_name_or_relationship_without_original_evidence_is_rejected(self):
        row = self.raw["decisions"][0]
        row.update(resolution="supported", canonicalName="另一个名字", referenceKind="on_screen",
                   nameKind="full_name", nameEvidence=[], sceneEvidence=[])
        with self.assertRaises(ValueError):
            self.validate()
        self.raw = deepcopy(self.record["proposalResponse"])
        self.raw["attributionCorrections"][0]["relatedName"] = "没有字块证明的人"
        with self.assertRaises(ValueError):
            self.validate()

    def test_new_original_supported_name_can_replace_unverified_proposal(self):
        old_id = self.raw["decisions"][0]["occurrenceId"]
        supported = deepcopy(next(row for row in self.record["parentDecision"]["decisions"]
                                  if row["resolution"] == "supported"))
        supported["occurrenceId"] = old_id
        self.raw["decisions"][0] = supported
        self.raw["attributionCorrections"] = []
        changed = next(edit for edit in self.raw["edits"]
                       if "[[" + old_id + "]]" in edit["after"])
        changed["after"] = changed["after"].replace("说明此事", "在现场说明此事")
        result = self.validate()
        self.assertFalse(result["unresolvedOccurrenceIds"])
        self.assertNotIn("的母亲", result["body"][changed["field"]])
        self.assertEqual(result["body"]["notes"], self.record["beforeBody"]["notes"])
        with self.assertRaises(ValueError):
            verification.validate(self.raw, self.record, self.frames, {})

    def test_frozen_discovery_mapping_cannot_be_overwritten(self):
        frozen = deepcopy(next(row for row in self.record["parentDecision"]["decisions"]
                               if row["resolution"] == "supported"))
        frozen["canonicalName"] = "另一个名字"
        self.raw["decisions"].append(frozen)
        with self.assertRaises(ValueError):
            self.validate()

    def test_confirming_reason_changes_do_not_replace_certified_evidence(self):
        self.raw["decisions"][0]["reason"] = "再次完整看过同一原片后确认。"
        self.raw["attributionCorrections"][0]["reason"] = "再次确认原有关系。"
        self.raw["attributionCorrections"][0]["relationshipQuote"] = "新的解释不能替换旧认证原引文"
        self.raw["edits"] = []
        effective = verification.effective_response(self.raw, self.record)
        self.assertEqual(effective["decisions"], self.record["proposalResponse"]["decisions"])
        self.assertEqual(effective["attributionCorrections"],
                         self.record["proposalResponse"]["attributionCorrections"])
        self.assertEqual(self.validate()["body"], self.record["proposalBody"])

    def test_dependency_order_is_a_set_but_duplicates_are_rejected(self):
        # Reclassify one synthetic name from frozen support to an original
        # unresolved slot; the proposal already carries the same certified
        # replacement. This introduces no real drama or manual model answer.
        parent = next(row for row in self.record["parentDecision"]["decisions"]
                      if row["resolution"] == "supported")
        old = deepcopy(parent)
        parent.update(resolution="unresolved", canonicalName="", referenceKind="unresolved",
                      nameKind="unresolved", nameEvidence=[], sceneEvidence=[], reason="合成未决位置")
        proposal = self.record["proposalResponse"]
        proposal["decisions"].append(old)
        for edit in proposal["edits"]:
            edit["dependencyOccurrenceIds"].append(old["occurrenceId"])
        self.raw = deepcopy(proposal)
        for edit in self.raw["edits"]:
            edit["dependencyOccurrenceIds"].reverse()
        verification.effective_response(self.raw, self.record)
        self.assertEqual(self.validate()["body"], self.record["proposalBody"])
        self.raw["edits"][0]["dependencyOccurrenceIds"].append(old["occurrenceId"])
        with self.assertRaises(ValueError):
            verification.effective_response(self.raw, self.record)

    def test_unconfirmed_relationship_does_not_install_partial_body(self):
        self.raw["attributionCorrections"] = []
        self.raw["edits"] = []
        result = self.validate()
        self.assertTrue(result["unresolvedOccurrenceIds"])
        self.assertEqual(result["patches"], [])

    def test_placeholder_length_and_scene_rules_remain_required(self):
        mutations = [
            lambda row: row.update(after="没有原人物占位符。"),
            lambda row: row.update(after=row["after"] + "字" * 100),
            lambda row: row.update(sceneEvidence=[]),
        ]
        for mutate in mutations:
            with self.subTest(mutate=mutate):
                self.raw = deepcopy(self.record["proposalResponse"])
                mutate(self.raw["edits"][0])
                with self.assertRaises(ValueError):
                    self.validate()

    def test_prompt_binds_original_proposal_and_supplies_no_human_answer(self):
        prompt, schema = verification.request(self.record)
        material = json.JSONDecoder().raw_decode(prompt.split("\n<name_assertion_material>\n", 1)[1])[0]
        candidate = material["revisionCandidate"]
        self.assertEqual(candidate["source"], self.record["proposalSource"])
        self.assertEqual(candidate["response"], self.record["proposalResponse"])
        self.assertEqual(candidate["body"], self.record["proposalBody"])
        self.assertEqual(candidate["responseSha256"], v.digest(candidate["response"]))
        self.assertEqual(candidate["bodySha256"], v.digest(candidate["body"]))
        self.assertEqual(material["verificationProtocol"], verification.PROTOCOL)
        self.assertEqual(schema, semantic.schema(self.record))
        self.assertNotIn("correctAnswer", material)
        self.assertNotIn("humanCorrection", material)


if __name__ == "__main__":
    unittest.main()
