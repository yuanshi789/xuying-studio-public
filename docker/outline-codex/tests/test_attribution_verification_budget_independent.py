"""Independent shared-budget tests; synthetic records contain no drama facts."""
from copy import deepcopy
import unittest

from desktop_attribution_verification_runtime import check_budget
from run_store import RunnerError


def completion(*statuses):
    return {
        "limits": {"semanticRequests": 3, "completedSemanticResponses": 1},
        "requests": [
            {"status": status, "session": f"synthetic-completion-{index}"}
            for index, status in enumerate(statuses)
        ],
    }


def verification(*statuses):
    return {
        "requests": [
            {"status": status, "session": f"synthetic-verification-{index}"}
            for index, status in enumerate(statuses)
        ],
    }


class IndependentAttributionVerificationBudgetTests(unittest.TestCase):
    def assert_rejected(self, original, later):
        with self.assertRaises((RunnerError, ValueError)):
            check_budget(original, later)

    def test_normal_proposal_and_one_verification_fit(self):
        for state in ("reserved", "completed", "failed"):
            with self.subTest(state=state):
                original, later = completion("completed"), verification(state)
                before = deepcopy((original, later))
                check_budget(original, later)
                self.assertEqual((original, later), before)

    def test_proven_unsent_slot_is_retained_and_counted(self):
        original = completion("not-sent", "completed")
        later = verification("reserved")
        before = deepcopy((original, later))
        check_budget(original, later)
        self.assertEqual((original, later), before)
        self.assertEqual(original["requests"][0]["status"], "not-sent")

    def test_full_parent_budget_does_not_authorize_a_fourth_slot(self):
        original = completion("not-sent", "failed", "completed")
        check_budget(original, verification())
        for state in ("reserved", "completed", "failed"):
            with self.subTest(state=state):
                self.assert_rejected(original, verification(state))

    def test_transport_failure_can_use_last_shared_slot(self):
        original = completion("completed")
        later = verification("failed", "completed")
        before = deepcopy((original, later))
        check_budget(original, later)
        self.assertEqual((original, later), before)

    def test_successful_verification_must_be_the_only_success_and_last(self):
        for second in ("reserved", "failed", "completed"):
            with self.subTest(second=second):
                self.assert_rejected(completion("completed"),
                                     verification("completed", second))

    def test_unsent_parent_slot_cannot_be_reclaimed_for_transport_retry(self):
        self.assert_rejected(completion("not-sent", "completed"),
                             verification("failed", "completed"))

    def test_parent_cannot_redefine_shared_limit(self):
        for changed in (0, 2, 4, True, 3.0, "3", None):
            with self.subTest(changed=changed):
                original = completion("completed")
                original["limits"]["semanticRequests"] = changed
                self.assert_rejected(original, verification("reserved"))

    def test_budget_check_never_removes_history_to_make_room(self):
        original = completion("not-sent", "failed", "completed")
        later = verification("completed")
        before = deepcopy((original, later))
        self.assert_rejected(original, later)
        self.assertEqual((original, later), before)


if __name__ == "__main__":
    unittest.main()
