"""New replacement admission stays independent and freezes Sol/max roles."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from canonical_xlsx import VERSION
from replacement_native_canonical_hybrid import PROFILE, PLAN_VERSION
from run_store import RunnerError, digest, normalize_request


def replacement_request(root, **changes):
    (root / 'template.xlsx').write_bytes(b'synthetic-template')
    (root / 'replacement.xlsx').write_bytes(b'synthetic-rules')
    document = {'kind': 'original', 'episodes': [{'episode': 1,
        'summary': '甲' * 50, 'synopsis': '乙' * 200, 'content': '丙' * 500}]}
    source = {'kind': 'generated-outline', 'document': document, 'documentSha256': digest(document)}
    snapshot = {'version': VERSION, 'sourceSha256': 'b' * 64, 'sheets': []}
    request = {'jobId': 'current-replacement', 'workerToken': 'synthetic-worker',
        'inputFingerprint': 'a' * 64, 'revision': 0, 'kind': 'replacement', 'title': '测试剧',
        'replacementNativeCanonicalHybrid': True, 'replacementWorkflowProfile': PROFILE,
        'replacementPlanVersion': PLAN_VERSION, 'model': 'gpt-6.1-sol', 'effort': 'max',
        'tolerancePercent': 10, 'replacementTargetScope': 'explicit-rule-union',
        'useModelForReplacementBody': True, 'maxContentRepairRounds': 1,
        'nativeGatewayTransportRoute': 'direct_https', 'targetEpisodes': [1],
        'input': {'template': {'path': 'template.xlsx', 'sha256': 'c' * 64},
            'source': source, 'replacement': {'path': 'replacement.xlsx',
                'sha256': 'b' * 64, 'workbookCanonical': snapshot}}}
    request.update(changes)
    return request


class CurrentReplacementAdmissionTests(unittest.TestCase):
    def test_current_replacement_freezes_model_and_keeps_original_document_read_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = replacement_request(root)
            original = deepcopy(raw)
            admitted = normalize_request(raw, root)
        self.assertEqual('gpt-6.1-sol', admitted['model'])
        self.assertEqual('max', admitted['effort'])
        self.assertEqual(PROFILE, admitted['replacementWorkflowProfile'])
        self.assertEqual(original, raw)
        self.assertNotIn('originalNativeOnePass', admitted)

    def test_unsupported_model_or_effort_cannot_enter_current_replacement_route(self):
        for changes in ({'model': 'gemini-3.1-pro-low', 'effort': 'provider_default'},
                {'model': 'gpt-6-astra'}, {'effort': 'ultra'}, {'effort': 'high'}, {'effort': None}):
            with self.subTest(changes=changes), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                with self.assertRaises(RunnerError):
                    normalize_request(replacement_request(root, **changes), root)

    def test_shared_admission_guard_does_not_depend_on_route_checker_model_validation(self):
        with tempfile.TemporaryDirectory() as directory, patch('replacement_native_route.enabled', return_value=True):
            root = Path(directory)
            with self.assertRaisesRegex(RunnerError, '统一使用gpt-6.1-sol/max'):
                normalize_request(replacement_request(root, model='gpt-6-astra', effort='high'), root)

    def test_old_stopped_replacement_cannot_be_normalized_into_a_new_run(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaisesRegex(RunnerError, '原停止任务保持停止'):
                normalize_request(replacement_request(root, replacementNativeCanonicalHybrid=False), root)


if __name__ == '__main__':
    unittest.main()
