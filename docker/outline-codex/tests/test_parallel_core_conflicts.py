"""Known limitation: conflicting shard authorizations fail closed, including replay.

These regression tests preserve the current safety boundary. They do not claim
that cross-shard disagreements are automatically resolved or repaired.
"""
from copy import deepcopy
import unittest

from core_patch import CorePatchError
import test_parallel_core_workflow as fixtures
from workflow import Workflow


class ParallelCoreConflictTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.ParallelCoreWorkflowTests("runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.after_review = self.conflicting_character_authorizations

    @staticmethod
    def conflicting_character_authorizations(result, session, prompt):
        """Both findings are valid alone; deletion and editing conflict together."""
        result["passed"] = False
        references = deepcopy(next(iter(result["checks"].values()))["references"])
        check = {"status": "needs_revision", "detail": "合成测试：同一人物须修订",
                 "references": references}
        deleting = result["part"] == "events"
        target = {"op": "delete_row" if deleting else "set_cell", "table": "characters",
                  "rowId": 1, "column": "*" if deleting else "identity"}
        result["issues"] = [{"field": "characters", "code": "unsupported", "quote": "身份",
                             "detail": "合成测试：删除该人物行" if deleting else "合成测试：更正该人物身份",
                             "references": references, "targets": [target]}]
        if deleting:
            result["crossChecks"] = [{"field": "characters", **check}]
        else:
            result["checks"]["characters"] = check

    def assert_conflict_blocks_release(self):
        case = self.fixture
        with self.assertRaisesRegex(CorePatchError, "与其他授权冲突"):
            case.workflow.make_core([1])
        self.assertEqual(case.original_bodies, case.workflow.approved)
        self.assertFalse(any(session.startswith("core-repair")
                             for session, _ in case.primary.calls))
        self.assertFalse((case.ctx.run_dir / "result.json").exists())
        self.assertFalse((case.ctx.run_dir / "receipt.json").exists())
        case.assert_quiet()

    def test_conflicting_valid_shards_block_patch_and_approval(self):
        self.assert_conflict_blocks_release()
        case = self.fixture
        self.assertEqual(2, len(case.review_calls))
        self.assertEqual({"events", "characters-notes"},
                         {response["part"] for _, _, response in case.review_calls})
        self.assertEqual(1, case.cancel_reviews_calls)

    def test_reexecuting_same_binding_reuses_conflicting_reports_and_still_blocks(self):
        self.assert_conflict_blocks_release()
        case = self.fixture
        initial_binding = case.workflow.binding
        initial_calls = len(case.review_calls)

        # Model a fresh execution/control with the same request and durable
        # checkpoints. The public API does not resume terminal needs_review
        # runs; this directly verifies checkpoint behavior on re-execution.
        case.block_new_clients = False
        case.workflow = Workflow(case.ctx, case.primary)
        case.workflow.prepare()
        case.workflow.approved = deepcopy(case.original_bodies)
        case.workflow.passes = [{"episode": 1, "passed": True, "sequence": 1}]

        self.assertEqual(initial_binding, case.workflow.binding)
        self.assert_conflict_blocks_release()
        self.assertEqual(2, initial_calls)
        self.assertEqual(initial_calls, len(case.review_calls))
        self.assertEqual(2, case.cancel_reviews_calls)


if __name__ == "__main__":
    unittest.main()
