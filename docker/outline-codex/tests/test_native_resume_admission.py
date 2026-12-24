"""Normal native retry admits only source-bound resume metadata, no models."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))

from effective_execution_config import PROFILE, PLAN_VERSION, MEDIA_PROFILE
from original_native_one_pass_workflow import NativeOnePassWorkflow, enabled
from run_store import RunStore, RunnerError, digest, normalize_request
from server import Control, WorkflowContext


def current_request(source, runtime, revision=0, **extra):
    declarations = []
    for name in ('template.xlsx', 'episode.mp4'):
        path = source / name
        if not path.exists():
            path.write_bytes(name.encode())
        import hashlib
        declarations.append({'path': name, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()})
    request = {'jobId': 'qa-resume', 'workerToken': 'fixture-owner', 'revision': revision,
        'kind': 'original', 'title': '纯准入回归', 'model': 'gpt-6.1-sol', 'effort': 'max',
        'configVersion': 'codex-outline-v1', 'tolerancePercent': 10,
        'originalNativeOnePass': True, 'originalNativeVideoEvidence': True,
        'nativeSourceModel': 'gpt-6.1-sol', 'nativeSourceEffort': 'max',
        'nativeWorkflowProfile': PROFILE, 'workflowPlanVersion': PLAN_VERSION,
        'sourceSupplementLimit': 1, 'modelGlobalConcurrency': 4,
        'nativeVideoMediaProfile': MEDIA_PROFILE, 'nativeGatewayTransportRoute': 'direct_https',
        'expectedRuntimeFingerprint': runtime,
        'input': {'template': declarations[0], 'expectedEpisodes': [1],
            'videos': [{**declarations[1], 'episode': 1}]}}
    request.update(extra)
    request['inputFingerprint'] = digest(request['input'])
    return request


class NativeResumeAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'source'
        self.source.mkdir()
        self.store = RunStore(self.root / 'runs')
        self.base = current_request(self.source, self.store.runtime_identity['runtimeFingerprint'])
        self.prior, _ = self.store.create(normalize_request(self.base, self.source))
        self.store.update(self.prior['runId'], lambda row: row.update(status='failed', quiescent=True, processes={}))

    def retry(self):
        request = deepcopy(self.base)
        request['revision'] = 1
        request['input'].update(resumeFromRunId=self.prior['runId'],
            previousInputFingerprint=self.prior['inputFingerprint'])
        request['inputFingerprint'] = digest(request['input'])
        return request

    def context(self, request):
        normalized = normalize_request(request, self.source)
        state, _ = self.store.create(normalized)
        state = self.store.update(state['runId'], lambda row: row.update(status='running', executionId='current-execution'))
        class Manager:
            pass
        manager = Manager()
        manager.store, manager.source_root = self.store, self.source
        return WorkflowContext(manager, state, Control())

    def test_normal_retry_normalizes_and_builds_current_workflow_without_checkpoint_import(self):
        request = self.retry()
        self.assertTrue(enabled(request))
        context = self.context(request)
        self.assertIsNone(context.previous_run_dir)
        self.assertIsNone(context.draft_source_run_id)
        workflow = NativeOnePassWorkflow(context, None)
        self.assertEqual(workflow.request['model'], 'gpt-6.1-sol')
        self.assertEqual(workflow.request['effort'], 'max')
        self.assertEqual(workflow.usage['calls'], 0)

    def test_resume_keys_must_be_complete_formatted_and_hash_bound(self):
        for change in ({'resumeFromRunId': 'a' * 32}, {'previousInputFingerprint': 'b' * 64},
                {'resumeFromRunId': True, 'previousInputFingerprint': 'b' * 64},
                {'resumeFromRunId': 'a' * 31, 'previousInputFingerprint': 'b' * 64},
                {'resumeFromRunId': 'a' * 32, 'previousInputFingerprint': 123},
                {'resumeFromRunId': 'a' * 32, 'previousInputFingerprint': 'B' * 64}):
            request = deepcopy(self.base)
            request['input'].update(change)
            request['inputFingerprint'] = digest(request['input'])
            with self.subTest(change=change), self.assertRaises(RunnerError):
                normalize_request(request, self.source)
        request = self.retry()
        request['inputFingerprint'] = 'f' * 64
        with self.assertRaises(RunnerError):
            normalize_request(request, self.source)

    def test_result_fact_draft_or_legacy_input_injection_is_rejected(self):
        for key in ('mapping', 'facts', 'result', 'approvedEpisodes', 'nativeObservationImports', 'subtitleEvidence'):
            request = self.retry()
            request['input'][key] = []
            request['inputFingerprint'] = digest(request['input'])
            with self.subTest(key=key), self.assertRaises(RunnerError):
                normalize_request(request, self.source)

    def test_tombstone_is_never_a_resume_source(self):
        rejected = self.retry()
        tombstone = self.store.stop_by_input(rejected)
        request = self.retry()
        request['revision'] = 2
        request['input'].update(resumeFromRunId=tombstone['runId'], previousInputFingerprint=tombstone['inputFingerprint'])
        request['inputFingerprint'] = digest(request['input'])
        with self.assertRaises(RunnerError):
            self.context(request)

    def test_changed_video_input_does_not_reuse_prior_source(self):
        request = self.retry()
        request['input']['videos'][0]['sha256'] = 'e' * 64
        request['inputFingerprint'] = digest(request['input'])
        with self.assertRaises(RunnerError):
            self.context(request)

    def test_mismatched_previous_fingerprint_is_rejected(self):
        request = self.retry()
        request['input']['previousInputFingerprint'] = 'e' * 64
        request['inputFingerprint'] = digest(request['input'])
        with self.assertRaises(RunnerError):
            self.context(request)

    def test_source_still_running_is_rejected(self):
        self.store.update(self.prior['runId'], lambda row: row.update(status='running', quiescent=False))
        with self.assertRaises(RunnerError):
            self.context(self.retry())

    def test_new_runtime_resume_keeps_history_without_importing_old_drafts(self):
        request = self.retry()
        self.store.runtime_identity['runtimeFingerprint'] = 'e' * 64
        request['expectedRuntimeFingerprint'] = 'e' * 64
        context = self.context(request)
        self.assertIsNone(context.previous_run_dir)
        self.assertIsNone(context.draft_source_run_id)
        self.assertIsNone(context.load_previous_checkpoint('approved-body'))


if __name__ == '__main__':
    unittest.main()
