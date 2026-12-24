"""Identity citations are mechanical transport, never a weaker fact gate."""
import copy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import compact_evidence as compact
import media_tools as media
import validation as v
from autonomous_workflow import AutonomousWorkflow
from workflow import WorkflowBlocked
import test_compact_evidence as compact_fixtures
import test_autonomous_workflow as fixtures


class CompactIdentityTests(unittest.TestCase):
    setUp = compact_fixtures.CompactEvidenceTests.setUp
    tearDown = compact_fixtures.CompactEvidenceTests.tearDown
    make_frame = compact_fixtures.CompactEvidenceTests.make_frame
    make_subtitle = compact_fixtures.CompactEvidenceTests.make_subtitle

    def batch(self, references=None, episode=1):
        refs = references if references is not None else [
            {"id": compact.evidence_id(self.frame)},
            {"id": compact.evidence_id(self.subtitle, 1)}]
        return {"kind": "identity_ledger_batch", "episodes": [{
            "kind": "identity_ledger", "episode": episode,
            "names": [{"name": "未确认人物", "aliases": [], "status": "unresolved",
                       "description": "保留未确定身份", "references": copy.deepcopy(refs)}],
            "scenes": [{"start": 0, "end": 15, "mode": "unknown", "speakers": [],
                        "references": copy.deepcopy(refs)}], "unresolved": ["发话者未确认"]}]}

    def test_valid_ids_restore_exact_canonical_sources_without_changing_claims(self):
        registry = compact.CompactIdentityEvidence(self.book, episodes=[1])
        wire = self.batch(); original = copy.deepcopy(wire)
        decoded = registry.decode_batch(wire)
        checked = v.identity_batch(decoded, [1], {1: 15}, self.book)
        row = checked["episodes"][0]
        self.assertEqual("unresolved", row["names"][0]["status"])
        self.assertEqual("unknown", row["scenes"][0]["mode"])
        self.assertEqual(["发话者未确认"], row["unresolved"])
        for claim in row["names"] + row["scenes"]:
            frame, subtitle = claim["references"]
            self.assertEqual({key: self.frame[key] for key in ("kind", "file", "sha256", "episode", "timeSeconds")},
                             {key: frame[key] for key in ("kind", "file", "sha256", "episode", "timeSeconds")})
            self.assertEqual("", frame["pointer"]); self.assertEqual("", frame["quote"])
            self.assertEqual(self.subtitle["file"], subtitle["file"])
            self.assertEqual(self.subtitle["sha256"], subtitle["sha256"])
            self.assertEqual(1, subtitle["timeSeconds"])
            self.assertEqual("/segments/1/text", subtitle["pointer"])
            self.assertEqual("  原始台词保留姓名  ", subtitle["quote"])
        self.assertEqual(original, wire)

    def test_cross_episode_unknown_and_modified_ids_fail_before_identity_quarantine(self):
        other = self.make_frame("episode-two.jpg", 14.32, episode=2)
        book = v.EvidenceBook([self.subtitle], [self.frame, other])
        registry = compact.CompactIdentityEvidence(book, episodes=[1, 2])
        for identifier in (compact.evidence_id(other), "missing", compact.evidence_id(self.frame) + "0"):
            wire = self.batch([{"id": identifier}])
            wire["episodes"] += self.batch([{"id": compact.evidence_id(other)}], episode=2)["episodes"]
            with self.subTest(identifier=identifier), self.assertRaises(compact.CompactEvidenceError):
                registry.decode_batch(wire)

    def test_model_metadata_override_and_empty_references_are_rejected(self):
        registry = compact.CompactIdentityEvidence(self.book, episodes=[1])
        for key, value in (("quote", "改写台词"), ("pointer", "/segments/2/text"),
                           ("episode", 2), ("file", "/invented.jpg"), ("sha256", "a" * 64)):
            with self.subTest(key=key), self.assertRaises(v.InvalidOutput):
                registry.decode_batch(self.batch([{"id": compact.evidence_id(self.subtitle, 1), key: value}]))
        with self.assertRaises(compact.CompactEvidenceError):
            registry.decode_batch(self.batch([]))

    def test_new_original_frame_and_subtitle_can_be_registered_after_model_tools(self):
        registry = compact.CompactIdentityEvidence(self.book, episodes=[1])
        frame = self.make_frame("supplement.jpg", 13.45)
        subtitle = self.make_subtitle("supplement.json", [{"start": 10, "end": 11, "text": "真实补充原话"}])
        book = v.EvidenceBook([self.subtitle, subtitle], [self.frame, frame])
        registry.refresh(book)
        # Identity is not subject to body_review's two-reference limit.
        wire = self.batch([{"id": compact.evidence_id(self.frame)},
                           {"id": compact.evidence_id(frame)}, {"id": compact.evidence_id(subtitle, 0)}])
        decoded = registry.decode_batch(wire)
        checked = v.identity_batch(decoded, [1], {1: 15}, book)
        self.assertEqual(3, len(checked["episodes"][0]["scenes"][0]["references"]))
        self.assertEqual(frame["file"], decoded["episodes"][0]["names"][0]["references"][1]["file"])

    def test_changed_source_and_changed_episode_metadata_fail_refresh(self):
        registry = compact.CompactIdentityEvidence(self.book, episodes=[1])
        moved = {**self.frame, "episode": 2}
        with self.assertRaises(compact.CompactEvidenceError):
            registry.refresh(v.EvidenceBook([self.subtitle], [moved]))
        Path(self.subtitle["file"]).write_text("{}")
        with self.assertRaises(compact.CompactEvidenceError):
            registry.refresh(self.book)
        decoded = registry.decode_batch(self.batch())
        with self.assertRaises(v.InvalidOutput):
            v.identity_batch(decoded, [1], {1: 15}, self.book)

    def test_batch_order_and_original_temporal_gate_remain_strict(self):
        registry = compact.CompactIdentityEvidence(self.book, episodes=[1])
        for rows in ([], self.batch()["episodes"] * 2, self.batch(episode=2)["episodes"]):
            with self.subTest(rows=rows), self.assertRaises(compact.CompactEvidenceError):
                registry.decode_batch({"kind": "identity_ledger_batch", "episodes": rows})
        decoded = registry.decode_batch(self.batch())
        decoded["episodes"][0]["scenes"][0]["end"] = 12
        with self.assertRaisesRegex(v.InvalidOutput, "遗漏结尾"):
            v.identity_batch(decoded, [1], {1: 15}, self.book)

    def test_schema_changes_only_reference_shape(self):
        schema = compact.identity_batch_schema()
        canonical = v.schema("identity_batch")
        restored = copy.deepcopy(schema)
        for section in ("names", "scenes"):
            properties = restored["properties"]["episodes"]["items"]["properties"][section]["items"]["properties"]
            self.assertEqual({"id"}, set(properties["references"]["items"]["properties"]))
            self.assertEqual(12, properties["references"]["maxItems"])
            properties["references"] = copy.deepcopy(canonical["properties"]["episodes"]["items"]["properties"][section]["items"]["properties"]["references"])
        self.assertEqual(canonical, restored)


class CompactIdentityWorkflowTests(unittest.TestCase):
    setUp = fixtures.AutonomousWorkflowTests.setUp
    prefetch = fixtures.AutonomousWorkflowTests.prefetch

    def test_workflow_keeps_wire_checkpoint_and_exports_only_canonical_ledger(self):
        original_ask = self.client.ask
        observed = []

        def ask(prompt, images, output_schema, session, timeout_seconds, frame_limit=None):
            result = original_ask(prompt, images, output_schema, session, timeout_seconds, frame_limit)
            observed.append((prompt, images, frame_limit))
            row = result["episodes"][0]
            subtitle = self.ctx.run_dir / "evidence" / "ep-1" / "subtitle-test.json"
            record = {"kind": "subtitle", "episode": 1, "sha256": media.sha256(subtitle)}
            row["names"] = [{"name": "未确认人物", "aliases": [], "status": "unresolved",
                             "description": "不能确认归属", "references": [{"id": compact.evidence_id(record, 0)}]}]
            return result

        self.client.ask = ask
        workflow = AutonomousWorkflow(self.ctx, self.client)
        workflow.prepare()
        ledger = workflow.identities([1])
        self.assertEqual(1, workflow.usage["calls"])
        self.assertEqual(4, observed[0][2])
        self.assertTrue(observed[0][1])
        self.assertIn("unknown/unresolved", observed[0][0])
        raw = next(item["response"] for item in self.ctx.checkpoints.values()
                   if isinstance(item, dict) and item.get("session") == "identity-batch-1")
        self.assertEqual({"id"}, set(raw["episodes"][0]["names"][0]["references"][0]))
        reference = ledger["1"]["names"][0]["references"][0]
        self.assertEqual("/segments/0/text", reference["pointer"])
        self.assertEqual("片尾原始台词1", reference["quote"])
        self.assertEqual("unresolved", ledger["1"]["names"][0]["status"])
        saved = json.loads((self.ctx.run_dir / "inputs" / "identity-1.json").read_text())
        self.assertEqual(ledger["1"], saved)

    def test_workflow_collects_new_tool_frame_before_decoding(self):
        original_ask = self.client.ask
        supplement = self.ctx.run_dir / "evidence" / "ep-1" / "frame-supplement.jpg"

        def ask(prompt, images, output_schema, session, timeout_seconds, frame_limit=None):
            result = original_ask(prompt, images, output_schema, session, timeout_seconds, frame_limit)
            supplement.write_bytes(b"new original video frame")
            record = {**self.frames[1], "file": str(supplement), "sha256": media.sha256(supplement),
                      "timeSeconds": 25.125}
            media.write_json(supplement.with_suffix(".json"), record)
            result["episodes"][0]["scenes"][0]["references"] = [{"id": compact.evidence_id(record)}]
            return result

        self.client.ask = ask
        workflow = AutonomousWorkflow(self.ctx, self.client)
        workflow.prepare()
        ledger = workflow.identities([1])
        self.assertEqual(1, workflow.usage["calls"])
        reference = ledger["1"]["scenes"][0]["references"][0]
        self.assertEqual(str(supplement), reference["file"])
        self.assertEqual(25.125, reference["timeSeconds"])
        self.assertEqual(media.sha256(supplement), reference["sha256"])

    def test_workflow_rejects_cross_episode_reference_instead_of_quarantining_claim(self):
        original_ask = self.client.ask

        def ask(prompt, images, output_schema, session, timeout_seconds, frame_limit=None):
            result = original_ask(prompt, images, output_schema, session, timeout_seconds, frame_limit)
            result["episodes"][0]["scenes"][0]["references"] = [{"id": compact.evidence_id(self.frames[2])}]
            return result

        self.client.ask = ask
        workflow = AutonomousWorkflow(self.ctx, self.client)
        workflow.prepare()
        with self.assertRaisesRegex(WorkflowBlocked, "短引用ID不存在、属于其他集"):
            workflow.identities([1])
        self.assertEqual(2, workflow.usage["calls"])
        self.assertFalse((self.ctx.run_dir / "inputs" / "identity-1.json").exists())
        self.assertEqual(set(), workflow.identity_ready)


if __name__ == "__main__":
    unittest.main()
