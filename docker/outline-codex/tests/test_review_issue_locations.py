import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import validation as v
import test_compact_evidence as fixtures


class ReviewIssueLocationTests(unittest.TestCase):
    setUp = fixtures.CompactEvidenceTests.setUp
    tearDown = fixtures.CompactEvidenceTests.tearDown
    make_frame = fixtures.CompactEvidenceTests.make_frame
    make_subtitle = fixtures.CompactEvidenceTests.make_subtitle
    wire = fixtures.CompactEvidenceTests.wire

    def issue_review(self, quote="多出的修饰词乙"):
        value = self.registry.decode_review(self.wire())
        value["passed"] = False
        value["checks"][1]["status"] = "needs_revision"
        value["issues"] = [{"field": "synopsis", "code": "attribution", "quote": quote,
            "detail": "发话主体需要按照原画面重新核对", "references": copy.deepcopy(value["checks"][1]["references"])}]
        return value

    def validate(self, value):
        return v.review(value, self.body, self.book, episode=1, kind="body_review", original=True)

    def test_inexact_draft_locator_keeps_factual_issue_and_broadens_only_the_same_field(self):
        raw = self.issue_review()
        before = copy.deepcopy(raw)
        normalized = v.normalize_body_issue_locations(raw, self.body)
        self.assertEqual(before, raw)
        self.assertEqual(self.body["synopsis"], normalized["issues"][0]["quote"])
        self.assertIn("程序定位说明", normalized["issues"][0]["detail"])
        for key in ("passed", "checks", "ruleChecks"):
            self.assertEqual(raw[key], normalized[key])
        for key in ("field", "code", "references"):
            self.assertEqual(raw["issues"][0][key], normalized["issues"][0][key])
        self.assertEqual(normalized["issues"], self.validate(normalized))
        self.assertFalse(normalized["passed"])
        self.assertEqual(normalized, v.normalize_body_issue_locations(normalized, self.body))

    def test_exact_locator_and_missing_empty_locator_are_unchanged(self):
        for quote, code in (("乙", "attribution"), ("", "missing")):
            raw = self.issue_review(quote)
            raw["issues"][0]["code"] = code
            self.assertEqual(raw, v.normalize_body_issue_locations(raw, self.body))
            self.assertTrue(self.validate(raw))

    def test_invalid_empty_locator_or_detail_is_not_invented(self):
        for mode in ("empty-locator", "empty-detail"):
            raw = self.issue_review("" if mode == "empty-locator" else "改述")
            if mode == "empty-detail":
                raw["issues"][0]["detail"] = " "
            self.assertEqual(raw, v.normalize_body_issue_locations(raw, self.body))
            with self.assertRaises(v.InvalidOutput):
                self.validate(raw)

    def test_malformed_cross_episode_and_fabricated_source_references_still_fail(self):
        for mutation in ("file", "sha", "episode", "time", "source-quote"):
            raw = self.issue_review()
            reference = raw["issues"][0]["references"][1 if mutation == "source-quote" else 0]
            field, value = {"file": ("file", str(self.root / "missing.jpg")), "sha": ("sha256", "f" * 64),
                "episode": ("episode", 2), "time": ("timeSeconds", 42),
                "source-quote": ("quote", "并非原始字幕的引文")}[mutation]
            reference[field] = value
            normalized = v.normalize_body_issue_locations(raw, self.body)
            self.assertEqual(raw["issues"][0]["references"], normalized["issues"][0]["references"])
            with self.assertRaises(v.InvalidOutput):
                self.validate(normalized)

    def test_invalid_field_mapping_or_approval_cannot_be_normalized_into_a_pass(self):
        for mutation in ("field", "mapping", "passed", "check"):
            raw = self.issue_review()
            if mutation == "field": raw["issues"][0]["field"] = "other"
            elif mutation == "mapping": raw["issues"][0]["code"] = "mapping"
            elif mutation == "passed": raw["passed"] = True
            else: raw["checks"][1]["status"] = "supported"
            normalized = v.normalize_body_issue_locations(raw, self.body)
            with self.assertRaises(v.InvalidOutput):
                self.validate(normalized)

    def test_structurally_malformed_report_fails_before_location_normalization(self):
        raw = self.issue_review()
        raw["issues"][0]["quote"] = {"text": "错误类型"}
        with self.assertRaises(v.InvalidOutput):
            v.normalize_body_issue_locations(raw, self.body)


if __name__ == "__main__":
    unittest.main()
