"""Synthetic completed-native replay; no network, model or old-state writes."""
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

sys.dont_write_bytecode = True
sys.path.insert(0, os.environ.get('OUTLINE_CORE_RECOVERY_RUNTIME',
    str(Path(__file__).resolve().parents[1] / 'candidate')))
import validation as v
import effective_execution_config as config
import native_video_evidence as native
from gemini_desktop_workflow import GeminiDesktopWorkflow, WRITER_PROFILE
from desktop_core_recovery import completed_core, ERROR, _source
from native_gemini_video_transport import TEXT_PROFILE, PROVIDER
from run_store import RunnerError

OLD, NEW, ANCESTOR = '1' * 32, '2' * 32, '3' * 32
EXECUTION, CURRENT_EXECUTION = 'a' * 32, 'b' * 32
SESSION = 'gemini-core-' + 'c' * 12


def stamp(second):
    return f'2026-10-15T10:00:{second:02d}+00:00'


def core():
    return {'kind': 'core_tables', 'events': [{'id': 1, 'event': '守城', 'episodes': '1',
        'characters': '守卫', 'description': '守卫带领众人守城。', 'result': '众人脱险。'}],
        'characters': [{'id': 1, 'name': '守卫', 'identity': '城门守卫', 'traits': '勇敢',
            'arc': '带领众人守城。', 'outcome': '留守城门。'}],
        'notes': ['核心备注', '第1集：重复备注']}


def native_call(raw, *, start=3, end=4, call_id='d' * 32, schema=None):
    receipt = {'status': 'completed', 'provider': PROVIDER, 'model': 'gemini-3.8-flash-high',
        'effort': 'provider_default', 'callId': call_id, 'resultSHA256': v.digest(raw),
        'requestSHA256': '1' * 64, 'responseSHA256': '2' * 64,
        'finishReason': 'STOP', 'candidateCount': 1, 'videoIncluded': False,
        'schemaSHA256': v.digest(schema or v.schema('core'))}
    source = {'status': 'completed', 'transport': 'gemini-native-text', 'profile': TEXT_PROFILE,
        'executionId': EXECUTION, 'quiescent': True, 'httpRequests': 1, 'httpRequestBodySent': True,
        'attemptId': call_id, 'startedAt': stamp(start), 'completedAt': stamp(end),
        'result': deepcopy(raw), 'nativeTextReceipt': receipt,
        'requestHash': v.digest({'profile': TEXT_PROFILE, 'executionId': EXECUTION,
            'requestSHA256': receipt['requestSHA256']}),
        'responseDiagnostics': {'nativeSTOPObserved': True, 'completedResponseParsed': True}}
    summary = {'status': 'completed', 'transport': 'gemini-native-text', 'profile': WRITER_PROFILE,
        'model': receipt['model'], 'effort': receipt['effort'], 'executionId': EXECUTION,
        'resultSha256': v.digest(raw), 'callResultSha256': v.digest(raw),
        'startedAt': source['startedAt'], 'completedAt': source['completedAt'],
        **{key: receipt[key] for key in ('requestSHA256', 'responseSHA256', 'callId', 'finishReason', 'candidateCount')},
        'quiescent': True, 'httpRequests': 1, 'requestHash': source['requestHash'],
        'nativeReceiptSHA256': v.digest(receipt), 'toolCount': 0}
    return source, summary


class Fixture:
    def __init__(self, root, count=2):
        self.root = root
        previous = {'kind': 'original', 'desktopAgentWorkflow': 'desktop-agent-v1',
            'workflowPlanVersion': config.PLAN_VERSION,
            'nativeWorkflowProfile': 'original-gemini-flash-writer-v1',
            'model': 'gemini-3.8-flash-high', 'effort': 'provider_default',
            'actualEngine': 'gemini-native',
            'originalNativeVideoEvidence': True, 'originalNativeAllGemini': True,
            'originalNativeOnePass': False, 'nativeSourceModel': 'gemini-3.8-flash-high',
            'nativeSourceEffort': 'provider_default', 'nativeVideoMediaProfile': 'native-video-fps2-high-v1',
            'nativeGatewayTransportRoute': 'direct_https', 'tolerancePercent': 10,
            'jobId': 'synthetic-core-job', 'title': '合成守城故事', 'revision': 1,
            'input': {'expectedEpisodes': list(range(1, count + 1)), 'template': {'sha256': 'e' * 64},
                'sourceMaterial': {'content': '完整合成输入'}}}
        previous['inputFingerprint'] = v.digest(previous['input'])
        current = deepcopy(previous)
        current['revision'] = 2
        current['input'].update(resumeFromRunId=OLD, previousInputFingerprint=previous['inputFingerprint'])
        current['inputFingerprint'] = v.digest(current['input'])
        self.requests = {OLD: previous, NEW: current}
        self.states = {NEW: {'runId': NEW, 'jobId': current['jobId'], 'executionId': CURRENT_EXECUTION,
            'inputFingerprint': current['inputFingerprint'], 'status': 'running'}}
        self.context = SimpleNamespace(request=current, run_id=NEW, execution_id=CURRENT_EXECUTION,
            run_dir=root / NEW / 'work', deadline=time.monotonic() + 30,
            runtime_identity={'runtimeFingerprint': 'f' * 64}, require_active=lambda: None,
            session=lambda name: {}, store=SimpleNamespace(
                get=lambda run: deepcopy(self.states[run]), request=lambda run: deepcopy(self.requests[run]),
                directory=lambda run: root / run, require_job_not_deleted=lambda job: None))
        self.context.run_dir.mkdir(parents=True)
        self.flow = GeminiDesktopWorkflow(self.context)
        self.flow.ask_agent = Mock(side_effect=AssertionError('unexpected model request'))
        self.bodies = []
        records = []
        for ep in self.flow.expected:
            full = {'kind': 'episode_body', 'episode': ep, 'summary': '守卫' * 25,
                'synopsis': '城门守卫' * 50, 'content': '守卫带领众人' * 84,
                'notes': ['重复备注', '分集来源备注']}
            delivered = {key: full[key] for key in ('episode', 'summary', 'synopsis', 'content')}
            record = {'episode': ep, 'session': 'gemini-write-' + str(ep) + '-' + 'f' * 12,
                'bodySha256': v.digest(delivered), 'counts': {key: v.count(full[key]) for key in v.TARGETS},
                'completedAt': stamp(1)}
            self.flow.bodies[ep], self.flow.body_records[ep], self.flow.notes[ep] = full, deepcopy(record), full['notes']
            self.bodies.append(delivered)
            records.append(record)
        source, summary = native_call(core())
        result = {'kind': 'original', 'title': previous['title'], 'episodes': deepcopy(self.bodies),
            **v.core(core(), self.flow.expected)}
        result['notes'] = list(dict.fromkeys(core()['notes'] + [f'第{ep}集：{note}'
            for ep in self.flow.expected for note in self.flow.notes[ep]]))
        receipt = {key: previous[key] for key in ('jobId', 'revision', 'inputFingerprint', 'model', 'effort', 'kind')}
        receipt.update(profile='desktop-agent-v1', actualEngine='gemini-native', templateSha256='e' * 64,
            expectedEpisodes=self.flow.expected, targetEpisodes=self.flow.expected, programValidationPassed=True,
            bodyResults=records, bodySetSha256=v.digest(self.bodies), resultSha256=v.digest(result),
            core={'session': SESSION, 'bodySetSha256': v.digest(self.bodies),
                'startedAt': stamp(2), 'completedAt': stamp(7)}, completedAt=stamp(8), repairs=[])
        self.states[OLD] = {'runId': OLD, 'jobId': previous['jobId'], 'inputFingerprint': previous['inputFingerprint'],
            'executionId': EXECUTION, 'status': 'completed', 'quiescent': True,
            'result': result, 'receipt': receipt, 'sessions': {SESSION: source}, 'desktopAgentSessions': {SESSION: summary}}
        self.write_bodies(OLD)

    @property
    def old(self):
        return self.states[OLD]

    def write_bodies(self, run):
        target = self.root / run / 'work' / 'episodes'
        target.mkdir(parents=True, exist_ok=True)
        for ep, body in self.flow.bodies.items():
            (target / f'{ep}.json').write_text(json.dumps(body, ensure_ascii=False))

    def result_digest(self):
        self.old['receipt']['resultSha256'] = v.digest(self.old['result'])

    def inherited(self):
        self.requests[ANCESTOR] = deepcopy(self.requests[OLD])
        self.states[ANCESTOR] = deepcopy(self.old)
        self.states[ANCESTOR]['runId'] = ANCESTOR
        self.write_bodies(ANCESTOR)
        self.requests[OLD]['input'].update(resumeFromRunId=ANCESTOR,
            previousInputFingerprint=self.requests[ANCESTOR]['inputFingerprint'])
        self.requests[OLD]['inputFingerprint'] = v.digest(self.requests[OLD]['input'])
        self.old['inputFingerprint'] = self.requests[OLD]['inputFingerprint']
        self.old['receipt']['inputFingerprint'] = self.requests[OLD]['inputFingerprint']
        self.context.request['input']['previousInputFingerprint'] = self.requests[OLD]['inputFingerprint']
        self.context.request['inputFingerprint'] = v.digest(self.context.request['input'])
        self.states[NEW]['inputFingerprint'] = self.context.request['inputFingerprint']
        self.old['executionId'] = '9' * 32
        self.old['sessions'] = {}
        self.old['desktopAgentSessions'][SESSION].update(originalRunId=ANCESTOR, reusedFromRunId=ANCESTOR)
        self.old['receipt']['core'].update(originalRunId=ANCESTOR, reusedFromRunId=ANCESTOR)

    def cell_patch(self):
        before = core()
        before['characters'][0]['outcome'] = '原片未交代最终去向。'
        try:
            v.core(before, self.flow.expected)
        except v.InvalidOutput as error:
            targets = self.flow.core_commentary_targets(before, error)
        before_name = 'gemini-core-' + 'e' * 12
        raw = {'kind': 'core_cell_patch', 'fields': {targets[0]['key']: '留守城门。'}, 'appendNotes': ['局修说明']}
        merged, checked = self.flow.merge_core_cell_patch(before, raw, targets, self.flow.expected)
        source, summary = native_call(raw, start=5, end=6, schema=self.flow.core_cell_patch_schema(targets))
        summary['resultSha256'] = v.digest(merged)
        first, first_summary = native_call(before, call_id='f' * 32)
        self.old['sessions'] = {SESSION: source, before_name: first}
        self.old['desktopAgentSessions'] = {SESSION: summary, before_name: first_summary}
        self.old['receipt']['repairs'] = [{'type': 'core', 'mode': 'native-cell-patch',
            'session': before_name, 'rejectedResultSha256': v.digest(before),
            'authorizedCells': [row['key'] for row in targets]}]
        self.old['result'].update(checked)
        self.old['result']['notes'] = list(dict.fromkeys(checked['notes'] + [f'第{ep}集：{note}'
            for ep in self.flow.expected for note in self.flow.notes[ep]]))
        self.result_digest()


class CompletedCoreRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.fixture = Fixture(Path(self.temporary.name))
        self.flow = self.fixture.flow

    def tearDown(self):
        self.temporary.cleanup()

    def recover(self):
        return self.flow.build_original_core('synthetic prompt', self.fixture.bodies)

    def rejected(self):
        before = deepcopy(self.fixture.states)
        with self.assertRaises(RunnerError) as caught:
            self.recover()
        self.assertEqual(ERROR, caught.exception.code)
        self.flow.ask_agent.assert_not_called()
        self.assertEqual(before, self.fixture.states)
        self.assertNotIn(SESSION, self.flow.sessions)

    def test_replays_native_core_without_model_and_preserves_every_old_byte(self):
        before = deepcopy(self.fixture.states)
        recovered, record = self.recover()
        self.assertEqual(v.core(core(), [1, 2]), recovered)
        self.assertEqual(core()['notes'], recovered['notes'])
        self.assertEqual(OLD, record['reusedFromRunId'])
        self.assertEqual(OLD, record['originalRunId'])
        self.assertEqual(stamp(2), record['startedAt'])
        self.assertEqual(stamp(7), record['completedAt'])
        self.assertEqual(stamp(3), self.flow.sessions[SESSION]['startedAt'])
        self.assertEqual(stamp(4), self.flow.sessions[SESSION]['completedAt'])
        self.assertEqual(before, self.fixture.states)
        self.flow.ask_agent.assert_not_called()

    def test_full_81_episode_collection_reuses_without_special_case(self):
        self.fixture = Fixture(Path(self.temporary.name) / 'eighty-one', count=81)
        self.flow = self.fixture.flow
        self.assertEqual(core()['notes'], self.recover()[0]['notes'])
        self.flow.ask_agent.assert_not_called()

    def test_inherited_core_binds_direct_prior_and_actual_ancestor_owner(self):
        self.fixture.inherited()
        _, record = self.recover()
        self.assertEqual(OLD, record['reusedFromRunId'])
        self.assertEqual(ANCESTOR, record['originalRunId'])
        self.assertEqual(ANCESTOR, self.flow.sessions[SESSION]['originalRunId'])

    def test_unreachable_actual_owner_is_rejected(self):
        self.fixture.inherited()
        self.fixture.requests[OLD]['input'].pop('resumeFromRunId')
        self.rejected()

    def test_owner_result_tampering_is_rejected_even_if_direct_prior_is_intact(self):
        self.fixture.inherited()
        self.fixture.states[ANCESTOR]['result']['notes'].append('伪造备注')
        self.rejected()

    def test_current_body_mutation_is_rejected(self):
        self.flow.bodies[1]['content'] += '变化'
        self.rejected()

    def entity_derivation_roundtrip(self):
        self.flow.body_records[1]['derivation'] = {
            'kind': 'native-entity-name-patch', 'batches': [{
                'beforeBodies': {1: deepcopy(self.flow.bodies[1]), 2: deepcopy(self.flow.bodies[2])},
                'callResultSha256': 'e' * 64}]}
        self.fixture.old['receipt']['bodyResults'][0] = json.loads(json.dumps(
            self.flow.body_records[1], ensure_ascii=False, sort_keys=True, allow_nan=False))

    def test_persisted_entity_derivation_roundtrip_accepts_integer_episode_keys(self):
        self.entity_derivation_roundtrip()
        self.assertEqual(core()['notes'], self.recover()[0]['notes'])
        self.flow.ask_agent.assert_not_called()

    def test_entity_derivation_nested_value_mutation_is_rejected(self):
        self.entity_derivation_roundtrip()
        self.flow.body_records[1]['derivation']['batches'][0]['beforeBodies'][2]['notes'].append('嵌套篡改')
        self.rejected()

    def test_entity_derivation_duplicate_json_keys_are_rejected(self):
        self.entity_derivation_roundtrip()
        before = self.flow.body_records[1]['derivation']['batches'][0]['beforeBodies']
        before['1'] = deepcopy(before[1])
        self.rejected()

    def test_current_body_notes_mutation_is_rejected(self):
        self.flow.bodies[1]['notes'].append('变化')
        self.rejected()

    def test_prior_body_notes_mutation_is_rejected(self):
        path = Path(self.temporary.name) / OLD / 'work' / 'episodes' / '1.json'
        body = json.loads(path.read_text())
        body['notes'].append('变化')
        path.write_text(json.dumps(body))
        self.rejected()

    def test_body_note_projection_mutation_is_rejected(self):
        self.flow.notes[1] = ['不同的投影备注']
        self.rejected()

    def test_result_digest_mutation_is_rejected(self):
        self.fixture.old['receipt']['resultSha256'] = 'f' * 64
        self.rejected()

    def test_core_tables_cannot_be_replaced_with_self_consistent_result_hash(self):
        self.fixture.old['result']['characters'][0]['outcome'] = '离开城门。'
        self.fixture.result_digest()
        self.rejected()

    def test_source_notes_cannot_be_mistaken_for_core_notes(self):
        self.fixture.old['result']['notes'] = ['第1集：分集来源备注']
        self.fixture.result_digest()
        self.rejected()

    def test_aggregate_notes_order_is_strict(self):
        self.fixture.old['result']['notes'].reverse()
        self.fixture.result_digest()
        self.rejected()

    def test_aggregate_notes_duplicates_are_not_allowed(self):
        self.fixture.old['result']['notes'].append('核心备注')
        self.fixture.result_digest()
        self.rejected()

    def test_body_set_hash_is_required(self):
        self.fixture.old['receipt']['core']['bodySetSha256'] = 'f' * 64
        self.rejected()

    def test_actual_session_result_is_replayed(self):
        self.fixture.old['sessions'][SESSION]['result']['notes'].append('伪造原生结果')
        self.rejected()

    def test_native_receipt_is_required(self):
        self.fixture.old['sessions'][SESSION]['nativeTextReceipt']['responseSHA256'] = 'f' * 64
        self.rejected()

    def test_native_schema_is_required_even_with_self_consistent_receipt_hash(self):
        receipt = self.fixture.old['sessions'][SESSION]['nativeTextReceipt']
        receipt['schemaSHA256'] = 'f' * 64
        self.fixture.old['desktopAgentSessions'][SESSION]['nativeReceiptSHA256'] = v.digest(receipt)
        self.rejected()

    def test_native_session_must_be_quiescent(self):
        self.fixture.old['sessions'][SESSION]['quiescent'] = False
        self.rejected()

    def test_completed_prior_must_be_quiescent(self):
        self.fixture.old['quiescent'] = False
        self.rejected()

    def test_core_cannot_precede_last_final_body(self):
        self.fixture.old['receipt']['bodyResults'][1]['completedAt'] = stamp(3)
        self.flow.body_records[2]['completedAt'] = stamp(3)
        self.rejected()

    def test_core_envelope_must_contain_real_session(self):
        self.fixture.old['receipt']['core']['startedAt'] = stamp(4)
        self.rejected()

    def test_public_native_time_cannot_be_rewritten(self):
        self.fixture.old['desktopAgentSessions'][SESSION]['startedAt'] = stamp(2)
        self.rejected()

    def test_final_body_completion_cannot_be_rewritten(self):
        self.flow.body_records[1]['completedAt'] = stamp(0)
        self.rejected()

    def test_model_mismatch_is_rejected(self):
        self.fixture.requests[OLD]['model'] = 'gemini-4-flash'
        self.rejected()

    def test_effort_mismatch_is_rejected(self):
        self.fixture.requests[OLD]['effort'] = 'high'
        self.rejected()

    def test_valid_model_transition_does_not_authorize_old_core_model(self):
        self.flow.request.update(model=native.GEMINI4_SOURCE_MODEL,
            nativeSourceModel=native.GEMINI4_SOURCE_MODEL,
            nativeWorkflowProfile=native.GEMINI4_WRITER_PROFILE,
            modelTransition=deepcopy(native.MODEL_TRANSITION))
        self.flow.model_transition = native.desktop_model_transition(self.flow.request)
        summary = self.fixture.old['desktopAgentSessions'][SESSION]
        self.assertTrue(self.flow.completed_session_valid(summary))
        self.assertIsNotNone(self.flow.completed_native_source(summary, SESSION, OLD))
        with self.assertRaisesRegex(RunnerError, '核心模型或 effort'):
            _source(self.flow, summary, SESSION, OLD)
        self.rejected()

    def test_core_effort_must_match_current_request_without_body_exemption(self):
        self.flow.request['effort'] = 'high'
        summary = self.fixture.old['desktopAgentSessions'][SESSION]
        self.assertTrue(self.flow.completed_session_valid(summary))
        with self.assertRaisesRegex(RunnerError, '核心模型或 effort'):
            _source(self.flow, summary, SESSION, OLD)
        self.rejected()

    def test_full_input_mutation_is_rejected_even_with_matching_fingerprints(self):
        old = self.fixture.requests[OLD]
        old['input']['sourceMaterial']['content'] = '修改后的输入'
        old['inputFingerprint'] = v.digest(old['input'])
        self.fixture.old['inputFingerprint'] = old['inputFingerprint']
        self.flow.inputs['previousInputFingerprint'] = old['inputFingerprint']
        self.flow.request['inputFingerprint'] = v.digest(self.flow.inputs)
        self.rejected()

    def test_current_input_fingerprint_must_be_exact(self):
        self.flow.inputs['unbound'] = 'extra'
        self.rejected()

    def test_explicit_previous_fingerprint_is_required(self):
        self.flow.inputs['previousInputFingerprint'] = 'f' * 64
        self.flow.request['inputFingerprint'] = v.digest(self.flow.inputs)
        self.rejected()

    def test_no_previous_run_keeps_existing_workflow(self):
        self.flow.inputs.pop('resumeFromRunId')
        self.assertIsNone(completed_core(self.flow, self.fixture.bodies))

    def test_unfinished_previous_run_keeps_existing_workflow(self):
        self.fixture.old['status'] = 'failed'
        self.assertIsNone(completed_core(self.flow, self.fixture.bodies))

    def test_valid_historical_cell_patch_is_explicitly_unsupported(self):
        self.fixture.cell_patch()
        self.assertIsNone(completed_core(self.flow, self.fixture.bodies))
        self.assertEqual('core-reuse-unsupported', self.flow.repairs[-1]['type'])
        self.assertNotIn(SESSION, self.flow.sessions)

    def test_corrupt_historical_cell_patch_cannot_trigger_new_model(self):
        self.fixture.cell_patch()
        self.fixture.old['receipt']['repairs'][0]['authorizedCells'] = ['unrelated']
        self.rejected()

    def test_cell_patch_final_result_corruption_is_rejected(self):
        self.fixture.cell_patch()
        self.fixture.old['result']['notes'].append('伪造备注')
        self.fixture.result_digest()
        self.rejected()


if __name__ == '__main__':
    unittest.main()
