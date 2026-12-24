"""Explicit candidate adapter injection; production Workflow remains unchanged."""
from copy import deepcopy
import sys
import types
import unittest
from unittest.mock import patch

import semantic_review as semantic
import test_replacement_semantic_workflow as fixtures
from test_replacement_semantic_workflow import payload
from workflow import WorkflowBlocked


class SentenceClient(fixtures.SemanticWorkflowClient):
    """Only constructs declared synthetic model replies, never infers facts."""

    def __init__(self, owner):
        super().__init__(owner)
        self.missing_sentence_attempts = 0
        self.bad_source_id_attempts = 0

    def ask(self, prompt, images, output_schema, session, timeout_seconds):
        kind = output_schema["properties"]["kind"]["const"]
        if kind != "body_review":
            return super().ask(prompt, images, output_schema, session, timeout_seconds)
        self.owner.assertIn(semantic.SENTENCE_EXTENSION, output_schema["properties"])
        self.owner.assertNotIn(semantic.EXTENSION, output_schema["properties"])
        # Reuse the existing synthetic report factory. Its old schema-name
        # assertion does not describe the actual schema sent by Workflow.
        fixture_schema = deepcopy(output_schema)
        fixture_schema["properties"][semantic.EXTENSION] = fixture_schema["properties"].pop(semantic.SENTENCE_EXTENSION)
        response = super().ask(prompt, images, fixture_schema, session, timeout_seconds)
        self.calls[-1] = (session, prompt, deepcopy(output_schema))
        comparisons = response.pop(semantic.EXTENSION)
        response[semantic.SENTENCE_EXTENSION] = {}
        binding = payload(prompt, "语义对照绑定：")
        self.owner.assertEqual(semantic.SENTENCE_VERSION, binding["version"])
        for field, rows in binding["sentences"].items():
            converted = []
            for row in rows:
                item = deepcopy(comparisons[field][0])
                item.pop("draftQuote")
                source_ids = {span["id"] for span in item.pop("sourceSpans")}
                item["sentenceId"] = row["id"]
                item["sourceSentenceIds"] = [source["id"] for source in binding["sourceSentences"]
                                              if source["evidenceId"] in source_ids]
                item["dimensions"] = list(dict.fromkeys(item["dimensions"] + ["subject", "scope"]))
                item["issueIndexes"] = [index for index in item["issueIndexes"]
                                        if response["issues"][index]["quote"] in row["text"]]
                if not item["issueIndexes"]:
                    item.update(verdict="supported", detail="合成回复声明本句主体与范围已核")
                converted.append(item)
            response[semantic.SENTENCE_EXTENSION][field] = converted
        if self.missing_sentence_attempts:
            self.missing_sentence_attempts -= 1
            response[semantic.SENTENCE_EXTENSION]["content"].pop()
        if self.bad_source_id_attempts:
            self.bad_source_id_attempts -= 1
            response[semantic.SENTENCE_EXTENSION]["content"][0]["sourceSentenceIds"] = ["unknown-source"]
        self.responses[-1] = deepcopy(response)
        return response


class SentenceSemanticWorkflowTests(unittest.TestCase):
    def setUp(self):
        fixtures.ReplacementSemanticWorkflowTests.setUp(self)
        self.client = SentenceClient(self)
        self.workflow.client = self.client
        # The production implementation explicitly imports the legacy class
        # inside review_body. Substitute a module facade only for this test;
        # the new class's canonical validator still uses its real module.
        facade = types.ModuleType("semantic_review")
        facade.ReplacementSemanticReview = semantic.ReplacementSentenceSemanticReview
        module_patch = patch.dict(sys.modules, {"semantic_review": facade})
        module_patch.start()
        self.addCleanup(module_patch.stop)

    def test_declared_issue_uses_same_repair_and_full_recheck_rounds(self):
        result = self.workflow.approve_body(self.draft, writer_session="fixture-import")
        self.assertEqual(self.correct, result)
        self.assertEqual(["review-1-0-0", "repair-1-0-1", "review-1-0-1"],
                         [row[0] for row in self.client.calls])
        saved = [row["response"] for key, row in self.ctx.checkpoints.items()
                 if key.startswith("model-") and row["response"].get("kind") == "body_review"]
        self.assertEqual(2, len(saved))
        self.assertTrue(all(semantic.SENTENCE_EXTENSION in row for row in saved))
        self.assertFalse(saved[0]["passed"])
        self.assertTrue(saved[1]["passed"])
        self.assertEqual(1, len(self.workflow.passes))

    def test_source_locator_error_keeps_same_session_single_structural_retry(self):
        self.client.bad_source_id_attempts = 1
        checked, issues, _ = self.workflow.review_body(self.correct, "0-0")
        self.assertTrue(checked["passed"])
        self.assertEqual([], issues)
        self.assertEqual(["review-1-0-0"] * 2, [row[0] for row in self.client.calls])
        self.assertIn("sentenceSemanticComparisons.content[0].sourceSentenceIds[0]",
                      self.client.calls[-1][1])

    def test_missing_sentence_cannot_add_retry_or_create_pass(self):
        self.client.missing_sentence_attempts = 3
        with self.assertRaisesRegex(WorkflowBlocked, "每个ID一次"):
            self.workflow.review_body(self.correct, "0-0")
        self.assertEqual(["review-1-0-0"] * 2, [row[0] for row in self.client.calls])
        self.assertEqual([], self.workflow.passes)
        self.assertFalse(any(key.startswith("model-") for key in self.ctx.checkpoints))


if __name__ == "__main__":
    unittest.main()
