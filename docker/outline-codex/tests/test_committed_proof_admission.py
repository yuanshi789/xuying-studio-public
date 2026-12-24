"""Independent admission check: damaged completed proof cannot reopen HTTP."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tests'))
import test_name_assertion_runtime as fixture_module


class CommittedProofAdmission(unittest.TestCase):
    def test_removed_committed_citation_proof_is_rejected_before_new_http(self):
        fixture = fixture_module.NameAssertionRuntimeTests('test_success_only_patches_original_spans_and_authenticates_receipt')
        fixture.setUp()
        try:
            fixture.resolve()
            calls_before = fixture.ctx.calls
            plan = fixture.plan()
            video = next(row for row in plan['requests'] if row['kind'] == 'video')
            self.assertTrue(video['verificationKeys'])
            video['verificationKeys'] = []
            with patch('urllib.request.build_opener', side_effect=AssertionError('New HTTP forbidden')) as opener:
                with self.assertRaises((fixture_module.RunnerError, ValueError)):
                    fixture_module.runtime.resolve_name_assertions(fixture.flow)
            self.assertEqual(fixture.ctx.calls, calls_before)
            opener.assert_not_called()
        finally:
            fixture.tearDown()


if __name__ == '__main__':
    unittest.main()
