"""Production-based wiring checks for unapproved, same-turn body suggestions.

No model or media call is made: deliberately synthetic text tests approval and
session fences, not the factual quality or speed of real replacement output.
"""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_workflow as base
import fact_checklist as facts
import validation as v
import workflow as w
from run_store import RunnerError


class SuggestionClient(base.ReplacementClient):
    def __init__(self, owner, scope):
        super().__init__(owner.ctx, {"kind": "frame", "file": "unused", "sha256": "unused"})
        self.owner = owner
        self.scope = scope
        self.started = False
        self.closed = False
        self.reused = []

    def start(self):
        if self.closed:
            raise AssertionError("closed reviewer reused")
        self.started = True

    def close(self):
        if self.owner.close_fails and self.scope != "primary":
            return False
        self.closed = True
        return True

    def reuse_review_thread(self, session, previous_session):
        self.reused.append((session, previous_session))

    def ask(self, prompt, images, output_schema, session, timeout_seconds):
        if self.closed:
            raise AssertionError("model turn on closed reviewer")
        kind = output_schema["properties"]["kind"]["const"]
        call = {"scope": self.scope, "session": session, "kind": kind,
                "contract": deepcopy(output_schema)}
        self.owner.calls.append(call)
        result = super().ask(prompt, images, output_schema, session, timeout_seconds)
        if kind == "mapping" and "factChecklists" in output_schema["properties"]:
            registry = facts.ReplacementFacts(self.owner.workflow.fact_evidence(), episode=1,
                source_file=str(self.context.run_dir / "inputs/source.json"),
                rule_file=str(self.context.run_dir / "inputs/replacement-rows.json"),
                required_rules=result["rows"], input_binding=self.owner.workflow.mapping_base_binding)
            source_id = next(row["id"] for row in registry.index() if row["kind"] == "source")
            result["factChecklists"] = [{"kind": "fact_checklist", "episode": 1,
                "sourceBindingSha256": registry.binding_sha256, "facts": [{
                    "id": "f1", "actor": "甲", "action": "拒绝", "object": "交付请求", "result": "未完成交付",
                    "negation": "未交付", "temporal": "本集当下", "attribution": "甲行为不是旁白代为执行",
                    "status": "confirmed", "requiredFields": list(v.TARGETS),
                    "references": [deepcopy(registry._references[source_id])]}], "unresolved": []}]
        if kind == "episode_body" and "factCoverage" in output_schema["properties"]:
            result["factCoverage"] = [{"factId": "f1", "field": field, "quote": result[field][:10]}
                                      for field in v.TARGETS]
        if kind != "body_review":
            return result
        current, _ = json.JSONDecoder().raw_decode(prompt.split("当前待审稿：", 1)[1])
        self.owner.reviewed_bodies.append(deepcopy(current))
        self.owner.before_review(current, self)
        self.owner.review_count += 1
        should_fail = self.owner.fail_first and self.owner.review_count == 1 or self.owner.fail_final
        if should_fail:
            field = "mapping" if self.owner.mapping_conflict else "content"
            result["passed"] = False
            next(row for row in result["checks"] if row["field"] == field)["status"] = "needs_revision"
            references = next(row for row in result["checks"] if row["field"] == field)["references"]
            result["issues"] = [{"field": field,
                "code": "mapping" if self.owner.mapping_conflict else "unsupported",
                "quote": "" if self.owner.mapping_conflict else current["content"][0],
                "detail": "需要回查原始规则或剧情", "references": deepcopy(references)}]
        properties = output_schema["properties"]
        if "suggestedPatches" in properties:
            for field in ("episode", "baseSha256", "sourceBindingSha256"):
                result[field] = properties[field]["const"]
            result["suggestedPatches"] = []
            if should_fail and not self.owner.mapping_conflict:
                result["suggestedPatches"] = [{"field": "content", "value":
                    ("己" if current["content"].startswith("丁") else "丁") * 500}]
        if "factChecks" in properties:
            result["factChecks"] = [{"factId": "f1", "field": field,
                "status": "needs_revision" if should_fail and field == "content" else "supported",
                "detail": "已回查实际原文及适用规则而非只沿用清单",
                "references": deepcopy(next(row for row in result["checks"] if row["field"] == field)["references"])}
                for field in v.TARGETS]
            if self.owner.fact_gate_failure == "omit":
                del result["factChecks"]
            elif self.owner.fact_gate_failure == "missing-pair":
                result["factChecks"].pop()
            elif self.owner.fact_gate_failure == "unsupported-without-issue":
                result["factChecks"][0]["status"] = "needs_revision"
            elif self.owner.fact_gate_failure == "wrong-source":
                result["factChecks"][0]["references"] = deepcopy(result["checks"][-1]["references"])
            elif self.owner.fact_gate_failure == "foreign-fact":
                result["factChecks"][0]["factId"] = "f2"
        self.owner.reviews.append({"scope": self.scope, "session": session,
                                   "body": deepcopy(current), "raw": deepcopy(result)})
        return result


class BodySuggestionWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.fixture = base.ReplacementTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.ctx = self.fixture.ctx
        self.ctx.request.update(bodyReviewSuggestions=True, reviewConcurrency=1)
        self.calls, self.clients, self.reviews, self.reviewed_bodies = [], [], [], []
        self.review_count = 0
        self.fail_first = True
        self.fail_final = False
        self.mapping_conflict = False
        self.close_fails = False
        self.fact_gate_failure = None
        self.before_review = lambda current, client: None
        self.primary = SuggestionClient(self, "primary")
        self.ctx.create_client = self.create_client
        self.ctx.cancel_review_clients = self.cancel_clients

    def create_client(self, *, scope):
        client = SuggestionClient(self, scope)
        self.clients.append(client)
        return client

    def cancel_clients(self):
        for client in self.clients:
            client.close()

    def run_workflow(self):
        self.workflow = w.Workflow(self.ctx, self.primary)
        return self.workflow.run()

    def test_suggestion_skips_repair_turn_but_full_new_review_precedes_approval(self):
        observed_unapproved = []
        def before_review(current, client):
            if current["content"].startswith("丁"):
                observed_unapproved.append(not any(key.startswith("approved-body-")
                                                  for key in self.ctx.checkpoints))
                self.assertTrue(all(other.closed for other in self.clients if other is not client))
        self.before_review = before_review
        output = self.run_workflow()
        self.assertEqual("completed", output["status"], output["issues"])
        self.assertEqual("丁" * 500, output["result"]["episodes"][0]["content"])
        self.assertEqual(2, self.review_count)
        self.assertEqual([True], observed_unapproved)
        self.assertNotIn("body_patch", [row["kind"] for row in self.calls])
        first, final = self.reviews
        self.assertFalse(first["raw"]["passed"])
        self.assertEqual(1, len(first["raw"]["issues"]))
        self.assertTrue(final["raw"]["passed"])
        self.assertNotEqual(first["scope"], final["scope"])
        self.assertNotEqual(first["session"], final["session"])
        for row in self.reviews:
            self.assertEqual({"summary", "synopsis", "content", "mapping"},
                             {check["field"] for check in row["raw"]["checks"]})
            self.assertEqual([("规则", 7)], [(check["sheetName"], check["rowNumber"])
                                              for check in row["raw"]["ruleChecks"]])
        passed = output["receipt"]["bodyPasses"][0]
        self.assertEqual(final["session"], passed["reviewSession"])
        self.assertIn(first["session"], passed["repairSessions"])
        self.assertEqual(v.digest(final["body"]), passed["bodySha256"])
        self.assertGreater(output["receipt"]["coreTables"]["startSequence"], passed["sequence"])

    def test_every_enabled_review_uses_a_new_closed_client_without_thread_reuse(self):
        output = self.run_workflow()
        self.assertEqual("completed", output["status"], output["issues"])
        reviews = [row for row in self.calls if row["kind"] == "body_review"]
        self.assertEqual(2, len(reviews))
        self.assertTrue(all(row["scope"] != "primary" for row in reviews))
        self.assertEqual(2, len({row["scope"] for row in reviews}))
        for client in self.clients:
            self.assertTrue(client.started)
            self.assertTrue(client.closed)
            self.assertEqual([], client.reused)
            self.assertEqual(1, sum(row["scope"] == client.scope and row["kind"] == "body_review"
                                    for row in self.calls))

    def test_failed_final_review_never_approves_or_starts_core_tables(self):
        self.ctx.request["maxRepairRounds"] = 1
        self.fail_final = True
        output = self.run_workflow()
        self.assertEqual("needs_review", output["status"])
        self.assertNotIn("core_tables", [row["kind"] for row in self.calls])
        self.assertEqual([], self.workflow.passes)
        self.assertFalse(any(key.startswith("approved-body-") for key in self.ctx.checkpoints))
        self.assertTrue(self.reviews)
        self.assertTrue(all(row["raw"]["passed"] is False for row in self.reviews))

    def test_mapping_range_conflict_has_no_proposal_or_body_repair(self):
        self.mapping_conflict = True
        output = self.run_workflow()
        self.assertEqual("needs_review", output["status"])
        self.assertEqual(1, self.review_count)
        self.assertNotIn("body_patch", [row["kind"] for row in self.calls])
        self.assertNotIn("core_tables", [row["kind"] for row in self.calls])
        self.assertEqual([], self.reviews[0]["raw"]["suggestedPatches"])
        self.assertFalse(any(key.startswith("approved-body-") for key in self.ctx.checkpoints))

    def test_switch_off_retains_baseline_contract_and_sessions(self):
        self.ctx.request["bodyReviewSuggestions"] = False
        self.fail_first = False
        output = self.run_workflow()
        self.assertEqual("completed", output["status"], output["issues"])
        review = next(row for row in self.calls if row["kind"] == "body_review")
        self.assertEqual("primary", review["scope"])
        self.assertEqual("review-1-0-0", review["session"])
        self.assertNotIn("suggestedPatches", review["contract"]["properties"])
        self.assertEqual([], self.clients)

    def test_switch_change_cannot_reuse_old_approved_body(self):
        self.fail_first = False
        first = self.run_workflow()
        self.assertEqual("completed", first["status"], first["issues"])
        old_binding = self.workflow.content_binding
        self.ctx.request["bodyReviewSuggestions"] = False
        second = w.Workflow(self.ctx, SuggestionClient(self, "next-primary"))
        second.prepare()
        self.assertNotEqual(old_binding, second.content_binding)
        self.assertIsNone(second.restore_body(1))

    def test_enabled_protocol_requires_fresh_client_capability(self):
        del self.ctx.create_client
        with self.assertRaises((ValueError, w.WorkflowBlocked)):
            w.Workflow(self.ctx, self.primary)

    def test_unreleased_review_client_cannot_start_another_review_or_approve(self):
        self.close_fails = True
        try:
            output = self.run_workflow()
        except (RunnerError, w.WorkflowBlocked):
            pass
        else:
            self.assertNotEqual("completed", output["status"])
        self.assertEqual(1, self.review_count)
        self.assertNotIn("core_tables", [row["kind"] for row in self.calls])
        self.assertFalse(any(key.startswith("approved-body-") for key in self.ctx.checkpoints))

    def test_fact_checks_are_composed_with_suggestions_and_rechecked_on_new_body(self):
        self.ctx.request["replacementFactsChecklist"] = True
        output = self.run_workflow()
        self.assertEqual("completed", output["status"], output["issues"])
        self.assertEqual(2, self.review_count)
        self.assertNotIn("body_patch", [row["kind"] for row in self.calls])
        for row in self.reviews:
            self.assertEqual({("f1", field) for field in v.TARGETS},
                             {(check["factId"], check["field"]) for check in row["raw"]["factChecks"]})
        fact_records = [value for key, value in self.ctx.checkpoints.items() if key.startswith("fact-review-")]
        self.assertEqual(2, len(fact_records))
        self.assertEqual({v.digest(body) for body in self.reviewed_bodies},
                         {record["bodySha256"] for record in fact_records})
        snapshot_sha = self.workflow.fact_snapshot(1)["sha256"]
        self.assertEqual({snapshot_sha}, {record["checklistSha256"] for record in fact_records})
        for record in fact_records:
            self.assertEqual(self.workflow.content_binding, record["binding"])
            self.assertEqual("independent_source_review", record["classification"])
            for check in record["factChecks"]:
                self.assertIn("source", {ref["kind"] for ref in check["references"]})
                self.assertTrue(all(Path(ref["file"]).name in {"source.json", "replacement-rows.json"}
                                    for ref in check["references"]))

    def _assert_bad_fact_gate_blocks_approval(self, failure):
        self.ctx.request["replacementFactsChecklist"] = True
        self.fail_first = False
        self.fact_gate_failure = failure
        output = self.run_workflow()
        self.assertEqual("needs_review", output["status"])
        self.assertFalse(any(key.startswith("approved-body-") for key in self.ctx.checkpoints))
        self.assertFalse(any(key.startswith("fact-review-") for key in self.ctx.checkpoints))
        self.assertNotIn("core_tables", [row["kind"] for row in self.calls])

    def test_missing_fact_checks_cannot_bypass_suggestion_decoder(self):
        self._assert_bad_fact_gate_blocks_approval("omit")

    def test_incomplete_fact_field_pairs_cannot_bypass_suggestion_decoder(self):
        self._assert_bad_fact_gate_blocks_approval("missing-pair")

    def test_unresolved_fact_cannot_be_supported_by_a_pass_flag_without_an_issue(self):
        self._assert_bad_fact_gate_blocks_approval("unsupported-without-issue")

    def test_fact_checks_cannot_replace_source_with_only_a_rule(self):
        self._assert_bad_fact_gate_blocks_approval("wrong-source")

    def test_fact_checks_cannot_expand_frozen_checklist_with_another_fact(self):
        self._assert_bad_fact_gate_blocks_approval("foreign-fact")

    def _failed_initial_review(self):
        self.workflow = w.Workflow(self.ctx, self.primary)
        self.workflow.prepare()
        current = {"episode": 1, "summary": "甲" * 50, "synopsis": "乙" * 200, "content": "丙" * 500}
        initial = self.workflow.review_body(current, "0-0")
        return current, initial, self.workflow._body_review_proposals[initial[2]]

    def test_rehashed_proposal_cannot_change_an_unreported_field(self):
        current, initial, proposal = self._failed_initial_review()
        proposal["candidate"]["summary"] = "戊" * 50
        proposal["sha256"] = v.digest({key: value for key, value in proposal.items() if key != "sha256"})
        with self.assertRaises(w.WorkflowBlocked):
            self.workflow.approve_body(current, writer_session="body-1", initial_review=initial)
        self.assertEqual(1, self.review_count)
        self.assertEqual([], self.workflow.passes)

    def test_rehashed_proposal_cannot_use_a_different_source_or_mapping_binding(self):
        current, initial, proposal = self._failed_initial_review()
        proposal["binding"] = "0" * 64
        proposal["sha256"] = v.digest({key: value for key, value in proposal.items() if key != "sha256"})
        with self.assertRaises(w.WorkflowBlocked):
            self.workflow.approve_body(current, writer_session="body-1", initial_review=initial)
        self.assertEqual(1, self.review_count)
        self.assertEqual([], self.workflow.passes)

    def test_changed_source_cannot_reuse_old_fact_or_body_approval(self):
        self.ctx.request["replacementFactsChecklist"] = True
        self.fail_first = False
        output = self.run_workflow()
        self.assertEqual("completed", output["status"], output["issues"])
        old_binding = self.workflow.content_binding
        source = deepcopy(self.ctx.request["input"]["source"]["document"])
        source["episodes"][0]["content"] += "新原文"
        self.ctx.request["input"]["source"].update(document=source, documentSha256=v.digest(source))
        second = w.Workflow(self.ctx, self.primary)
        self.workflow = second  # The fake mapping model binds the new actual source.
        second.prepare()
        self.assertNotEqual(old_binding, second.content_binding)
        self.assertIsNone(second.restore_body(1))

    def test_changed_frozen_fact_material_cannot_inherit_an_old_body_approval(self):
        self.ctx.request["replacementFactsChecklist"] = True
        self.fail_first = False
        output = self.run_workflow()
        self.assertEqual("completed", output["status"], output["issues"])
        old_binding = self.workflow.content_binding
        key = "facts-mapping-" + self.workflow.mapping_base_binding
        saved = self.ctx.checkpoints[key]
        snapshot = saved["checklists"]["1"]
        # Synthetic mutable-work-material test, not a real plot correction.
        # Even a structurally valid, rehashed new checklist must bind anew.
        snapshot["checklist"]["facts"][0]["temporal"] = "本集另一个当前时段"
        snapshot["sha256"] = v.digest({name: value for name, value in snapshot.items() if name != "sha256"})
        saved["sha256"] = v.digest({name: value for name, value in saved.items() if name != "sha256"})
        second = w.Workflow(self.ctx, self.primary)
        self.workflow = second
        second.prepare()
        self.assertNotEqual(old_binding, second.content_binding)
        self.assertIsNone(second.restore_body(1))


if __name__ == "__main__":
    unittest.main()
