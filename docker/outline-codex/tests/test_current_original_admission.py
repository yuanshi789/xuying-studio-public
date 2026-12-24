from pathlib import Path
import tempfile
import unittest

import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from effective_execution_config import PROFILE, PLAN_VERSION
from original_native_one_pass_workflow import body_schema
import validation as v
from run_store import RunnerError, digest, normalize_request


def original_request(source: Path, **overrides):
    (source / 'template.xlsx').write_bytes(b'template')
    (source / 'episode.mp4').write_bytes(b'video')
    request = {
        'jobId': 'new-original', 'workerToken': 'worker',
        'revision': 0,
        'kind': 'original', 'title': '测试剧', 'model': 'gpt-6.1-sol',
        'effort': 'max', 'tolerancePercent': 10,
        'originalNativeOnePass': True,
        'nativeWorkflowProfile': PROFILE, 'workflowPlanVersion': PLAN_VERSION,
        'originalNativeVideoEvidence': True,
        'nativeSourceModel': 'gpt-6.1-sol',
        'nativeSourceEffort': 'max',
        'nativeVideoMediaProfile': 'gpt-local-frames-asr-v1',
        'nativeGatewayTransportRoute': 'direct_https',
        'sourceSupplementLimit': 1, 'modelGlobalConcurrency': 4,
        'originalJointAuthor': False, 'originalFactDecisions': False,
        'originalLeanAuthorBody': False, 'originalDesktopOCR': False,
        'originalDesktopPromptCompact': False, 'originalDesktopDenseAuto': False,
        'originalDomainReviewParallel': False, 'originalBoundedDirectReview': False,
        'originalBoundedDirectAuthor': False, 'originalNativeFramePresentation': False,
        'originalSubtitleStripNavigation': False, 'originalDraftAhead': False,
        'originalBoundedParallelAuthor': False,
        'input': {
            'template': {'path': 'template.xlsx', 'sha256': 'b' * 64},
            'expectedEpisodes': [1],
            'videos': [{'episode': 1, 'path': 'episode.mp4', 'sha256': 'c' * 64}],
        },
    }
    request.update(overrides)
    request['inputFingerprint'] = digest(request['input'])
    return request


class CurrentOriginalAdmissionTests(unittest.TestCase):
    def test_current_profile_is_admitted_and_freezes_new_plan(self):
        with tempfile.TemporaryDirectory() as directory:
            request = normalize_request(original_request(Path(directory)), Path(directory))
        self.assertEqual(PROFILE, request['nativeWorkflowProfile'])
        self.assertEqual(PLAN_VERSION, request['workflowPlanVersion'])
        self.assertEqual(10, request['tolerancePercent'])

    def test_retired_original_requests_are_rejected_at_the_single_admission_boundary(self):
        cases = (
            {'originalNativeOnePass': None},
            {'originalNativeOnePass': False},
            {'nativeWorkflowProfile': 'lean-timed-evidence-v2'},
            {'workflowPlanVersion': 'lean-timed-evidence-v2'},
        )
        for changes in cases:
            with self.subTest(changes=changes), tempfile.TemporaryDirectory() as directory:
                with self.assertRaisesRegex(RunnerError, 'LEGACY_ORIGINAL_DISABLED|新原文任务'):
                    normalize_request(original_request(Path(directory), **changes), Path(directory))

    def test_body_contract_leaves_counting_to_the_program(self):
        contract = body_schema()
        descriptions = [contract['properties'][field]['description'] for field in v.TARGETS]
        self.assertTrue(all('validation.count' not in text for text in descriptions))
        self.assertTrue(all('工具' not in text and 'Python' not in text for text in descriptions))
        body = {'kind': 'episode_body', 'episode': 1,
                'summary': '甲' * 50, 'synopsis': '乙' * 200,
                'content': '丙' * 500, 'notes': []}
        v.conform(body, contract)
        self.assertEqual([], v.length_issues(body, 10))

    def test_current_workflow_rejects_mixing_retired_flags(self):
        with tempfile.TemporaryDirectory() as directory:
            request = original_request(Path(directory), originalNativeAllGemini=True)
            with self.assertRaisesRegex(RunnerError, '一次生成|旧模式|全Gemini|统一使用gpt-6.1-sol/max|不能混用'):
                normalize_request(request, Path(directory))


if __name__ == '__main__':
    unittest.main()
