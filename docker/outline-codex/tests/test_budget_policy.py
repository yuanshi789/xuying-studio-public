"""Manifest call capacity, persisted counters and fixed limits (no network)."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from budget_policy import MAX_MODEL_CALLS, model_call_limit, validate_upgrade_proof
from run_store import RunStore, RunnerError, digest, normalize_request, runtime_identity, scaled_budgets
from server import Control, WorkflowContext
from effective_execution_config import PLAN_VERSION
from test_workflow import Context
from workflow import Workflow


def manifest_request(source, count, **values):
    (source / 'template.xlsx').write_bytes(b'template')
    (source / 'episode.mp4').write_bytes(b'video')
    raw = {'jobId': 'budget-fixture', 'revision': 0, 'workerToken': 'fixture',
        'kind': 'original', 'title': '合成容量测试', 'model': 'gemini-3.8-flash-high',
        'effort': 'provider_default', 'desktopAgentWorkflow': 'desktop-agent-v1',
        'nativeWorkflowProfile': 'original-gemini-flash-writer-v1', 'workflowPlanVersion': PLAN_VERSION,
        'nativeSourceModel': 'gemini-3.8-flash-high', 'nativeSourceEffort': 'provider_default',
        'nativeVideoMediaProfile': 'native-video-fps2-high-v1', 'nativeGatewayTransportRoute': 'direct_https',
        'originalNativeVideoEvidence': True, 'originalNativeAllGemini': True,
        'originalNativeOnePass': False, 'actualEngine': 'gemini-native', 'tolerancePercent': 10,
        'input': {'template': {'path': 'template.xlsx', 'sha256': 'b' * 64},
            'expectedEpisodes': list(range(1, count + 1)),
            'videos': [{'path': 'episode.mp4', 'sha256': 'c' * 64, 'episode': episode}
                for episode in range(1, count + 1)]}}
    raw['input'].update(values.pop('inputLinks', {}))
    raw.update(values)
    raw['inputFingerprint'] = digest(raw['input'])
    return normalize_request(raw, source)


class BudgetPolicyTests(unittest.TestCase):
    def test_manifest_capacity_has_no_500_call_plateau_and_time_is_unchanged(self):
        expected = [(1, 3600, 120), (20, 3600, 704), (21, 18900, 736),
            (65, 58500, 2144), (92, 82800, 3008), (189, 86400, 6112), (500, 86400, 16064)]
        for episodes, seconds, calls in expected:
            with self.subTest(episodes=episodes):
                self.assertEqual((seconds, calls), scaled_budgets(episodes))
        self.assertEqual((3600, 120), scaled_budgets(None))

    def test_invalid_manifest_cannot_inflate_call_capacity(self):
        for value in (0, -1, 501, True, '189', 1.5, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                model_call_limit(value)

    def test_policy_module_is_part_of_the_real_runtime_fingerprint(self):
        sources = runtime_identity()['runtimeSources']
        self.assertIn('budget_policy.py', sources)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name in sources:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'fixture')
            before = runtime_identity(root)
            (root / 'budget_policy.py').write_bytes(b'changed-policy')
            after = runtime_identity(root)
            self.assertNotEqual(before['runtimeFingerprint'], after['runtimeFingerprint'])
            changed = [name for name in before['runtimeSources']
                if before['runtimeSources'][name] != after['runtimeSources'][name]]
            self.assertEqual(['budget_policy.py'], changed)

    def test_189_episode_task_persists_capacity_and_can_reserve_call_501(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / 'source'
            source.mkdir()
            store = RunStore(root / 'runs')
            request = manifest_request(source, 189)
            state, _ = store.create(request)
            execution = 'a' * 32
            store.update(state['runId'], lambda data: data.update(status='running',
                executionId=execution, modelCalls=500))
            context = SimpleNamespace(store=store, control=Control(), run_id=state['runId'],
                request=request, execution_id=execution)
            WorkflowContext.reserve_model_call(context)
            reopened = RunStore(root / 'runs')
            persisted = reopened.get(state['runId'])
            self.assertEqual(501, persisted['modelCalls'])
            self.assertEqual(6112, persisted['maxModelCalls'])
            self.assertEqual(request, reopened.request(state['runId']))
            store.update(state['runId'], lambda data: data.update(modelCalls=6111))
            WorkflowContext.reserve_model_call(context)
            with self.assertRaises(RunnerError) as caught:
                WorkflowContext.reserve_model_call(context)
            self.assertEqual('CALL_BUDGET_EXHAUSTED', caught.exception.code)
            self.assertEqual(6112, store.get(state['runId'])['modelCalls'])

    def test_explicit_old_fixed_limits_are_not_changed_by_readmission(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary)
            for calls in (120, 500, MAX_MODEL_CALLS):
                request = manifest_request(source, 189, maxModelCalls=calls, budgetSeconds=3600)
                self.assertEqual(calls, request['maxModelCalls'])
                self.assertEqual(3600, request['budgetSeconds'])
            for calls in (0, True, MAX_MODEL_CALLS + 1):
                with self.subTest(calls=calls), self.assertRaises(RunnerError):
                    manifest_request(source, 189, maxModelCalls=calls)

    def test_workflow_accepts_new_capacity_but_retains_integer_and_stage_caps(self):
        with tempfile.TemporaryDirectory() as temporary:
            context = Context(Path(temporary))
            context.request['maxModelCalls'] = 6112
            flow = Workflow(context, None)
            self.assertEqual(6112, flow.max_calls)
            self.assertEqual(2, flow.max_repairs)
            self.assertEqual(900, flow.stage_seconds)
            for invalid in (True, MAX_MODEL_CALLS + 1):
                context.request['maxModelCalls'] = invalid
                with self.assertRaises(ValueError):
                    Workflow(context, None)
            context.request['maxModelCalls'] = MAX_MODEL_CALLS
            context.request['maxRepairRounds'] = 3
            with self.assertRaises(ValueError):
                Workflow(context, None)

    @staticmethod
    def upgrade_request():
        return {'revision': 2, 'maxModelCalls': 6112, 'budgetSeconds': 86400,
            'expectedRuntimeFingerprint': 'd' * 64,
            'input': {'expectedEpisodes': list(range(1, 190)),
                'resumeFromRunId': 'a' * 32, 'previousInputFingerprint': 'b' * 64},
            'modelCallBudgetUpgrade': {'profile': 'stage-envelope-runtime-upgrade-v1',
                'fromPolicy': 'episode-scaled-v1', 'toPolicy': 'stage-envelope-v2',
                'sourceRunId': 'a' * 32, 'sourceRevision': 1, 'sourceInputFingerprint': 'b' * 64,
                'sourceRuntimeFingerprint': 'c' * 64, 'sourceMaxModelCalls': 500,
                'sourceModelCalls': 500, 'sourceBudgetSeconds': 86400, 'targetRevision': 2,
                'targetRuntimeFingerprint': 'd' * 64, 'targetMaxModelCalls': 6112, 'episodeCount': 189}}

    def test_upgrade_proof_is_optional_and_validates_without_mutating_input(self):
        validate_upgrade_proof({})
        request = self.upgrade_request()
        before = deepcopy(request)
        validate_upgrade_proof(request)
        self.assertEqual(before, request)
        # A genuine code upgrade can occur before global exhaustion. Only the
        # exhausted-candidate recovery helper additionally requires used==limit.
        request['modelCallBudgetUpgrade']['sourceModelCalls'] = 499
        validate_upgrade_proof(request)

    def test_upgrade_proof_rejects_every_field_missing_unknown_and_wrong_types(self):
        request = self.upgrade_request()
        for field in request['modelCallBudgetUpgrade']:
            changed = deepcopy(request)
            changed['modelCallBudgetUpgrade'].pop(field)
            with self.subTest(missing=field), self.assertRaises(ValueError):
                validate_upgrade_proof(changed)
        for value in (None, [], 'proof', True):
            changed = deepcopy(request)
            changed['modelCallBudgetUpgrade'] = value
            with self.subTest(shape=value), self.assertRaises(ValueError):
                validate_upgrade_proof(changed)
        for field in ('sourceRevision', 'targetRevision', 'sourceMaxModelCalls', 'sourceModelCalls',
                'sourceBudgetSeconds', 'targetMaxModelCalls', 'episodeCount'):
            for invalid in (True, '1', 1.5, -1, 1 << 64):
                changed = deepcopy(request)
                changed['modelCallBudgetUpgrade'][field] = invalid
                with self.subTest(field=field, invalid=invalid), self.assertRaises(ValueError):
                    validate_upgrade_proof(changed)
        changed = deepcopy(request)
        changed['modelCallBudgetUpgrade']['extra'] = 'unverified'
        with self.assertRaises(ValueError):
            validate_upgrade_proof(changed)

    def test_upgrade_proof_binds_policy_lineage_runtime_limits_and_manifest(self):
        mutations = {'profile': 'other', 'fromPolicy': 'operator-fixed-v1', 'toPolicy': 'other',
            'sourceRunId': 'b' * 32, 'sourceRevision': 0, 'sourceInputFingerprint': 'c' * 64,
            'sourceRuntimeFingerprint': 'not-a-hash', 'sourceMaxModelCalls': 499,
            'sourceModelCalls': 501, 'sourceBudgetSeconds': 86399, 'targetRevision': 3,
            'targetRuntimeFingerprint': 'e' * 64, 'targetMaxModelCalls': 6111, 'episodeCount': 188}
        for field, value in mutations.items():
            request = self.upgrade_request()
            request['modelCallBudgetUpgrade'][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate_upgrade_proof(request)
        for field, value in [('revision', 3), ('revision', True), ('maxModelCalls', 6111),
                ('budgetSeconds', 86399), ('expectedRuntimeFingerprint', 'e' * 64)]:
            request = self.upgrade_request()
            request[field] = value
            with self.subTest(request_field=field), self.assertRaises(ValueError):
                validate_upgrade_proof(request)
        request = self.upgrade_request()
        request['input']['expectedEpisodes'][1] = 1
        with self.assertRaises(ValueError):
            validate_upgrade_proof(request)

    def test_normal_admission_validates_declared_proof_before_creating_a_run(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / 'source'
            source.mkdir()
            declaration = self.upgrade_request()
            arguments = dict(revision=declaration['revision'],
                expectedRuntimeFingerprint=declaration['expectedRuntimeFingerprint'],
                modelCallBudgetUpgrade=declaration['modelCallBudgetUpgrade'])
            with self.assertRaises(RunnerError) as caught:
                manifest_request(source, 189, **arguments)
            self.assertEqual('INVALID_REQUEST', caught.exception.code)
            links = {key: declaration['input'][key] for key in ('resumeFromRunId', 'previousInputFingerprint')}
            request = manifest_request(source, 189, inputLinks=links, **arguments)
            self.assertEqual(declaration['modelCallBudgetUpgrade'], request['modelCallBudgetUpgrade'])
            self.assertNotIn('modelCallBudgetUpgrade', request['input'])
            before = deepcopy(request)
            store = RunStore(root / 'runs')
            state, _ = store.create(request)
            self.assertEqual(before, store.request(state['runId']))
            self.assertEqual(0, state['modelCalls'])
            invalid = deepcopy(arguments)
            invalid['modelCallBudgetUpgrade']['sourceModelCalls'] = 501
            with self.assertRaises(RunnerError):
                manifest_request(source, 189, inputLinks=links, **invalid)


if __name__ == '__main__':
    unittest.main()
