"""Two-round identity orchestration controls; all materials are synthetic."""
from copy import deepcopy
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from desktop_agent_workflow import DesktopWorkflow
import desktop_identity_conflicts as identity
import validation as v
from run_store import RunnerError
from test_identity_evidence_allocation import Context, body


class ScopedWorkflowControls(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.ctx = Context(self.root)
        self.flow = DesktopWorkflow(self.ctx, None)
        self.flow.expected = [1, 2]
        self.flow.videos = {ep: {'episode': ep, 'durationSeconds': 10., 'sha256': str(ep) * 64} for ep in (1, 2)}
        self.flow.sources = {1: {'persons': [self.person('林晴'), self.person('林睛')]},
            2: {'persons': [self.person('周安'), self.person('周桉')]}}
        self.flow.bodies = {ep: body(ep) for ep in (1, 2)}
        self.flow.bodies[1]['summary'] = '林晴与林睛' + '甲' * 45
        self.flow.bodies[2]['summary'] = '周安与周桉' + '乙' * 45
        self.flow.identity_proof_valid = lambda proof: proof.get('sessionSummary', {}).get('status') == 'completed'
        self.before = deepcopy(self.flow.bodies)
        self.flow.preloaded_frame = lambda ep, seconds: {'episode': ep, 'timeSeconds': seconds,
            'path': f'/actual/{ep}/{seconds}.png', 'sha256': str(ep) * 64,
            'videoSha256': str(ep) * 64}
        self.calls = []

    @staticmethod
    def person(name):
        return {'name': name, 'description': '合成测试人物', 'nameEvidence': '00:01 字卡“' + name + '”'}

    def ask(self, responder):
        def invoke(stage, prompt, schema, images):
            material = json.loads(prompt.split('<identity_material>\n', 1)[1].split('\n</identity_material>', 1)[0])
            self.calls.append(material)
            session = f'identity-{len(self.calls)}'
            self.flow.sessions[session] = {'status': 'completed'}
            value = responder(material, len(self.calls))
            return value, session
        self.flow.ask_agent = invoke

    def decision(self, group, material, unresolved=False):
        name = '林晴' if '林晴' in group['variants'] else '周安'
        candidate_episodes = {item['episode'] for item in group['candidateSourcePersons']
            if item['person']['name'] == name}
        frame = next(frame for frame in material['originalFrames']
            if frame['frameId'] in group['allowedFrameIds'] and frame['episode'] in candidate_episodes)
        return {'groupId': group['id'], 'resolution': 'unresolved' if unresolved else 'same_person',
            'canonicalName': '' if unresolved else name,
            'evidence': [] if unresolved else [{'frameId': frame['frameId'], 'quote': name}],
            'reason': '合成原图明确人物姓名' if not unresolved else '合成字形暂不清楚', 'occurrences': []}

    def test_freezes_good_group_and_only_retries_failed_scope(self):
        def response(material, attempt):
            self.assertEqual(self.before, self.flow.bodies)
            self.assertFalse(any(key.startswith('desktop-body-') or key == 'desktop-identity-commit' for key in self.ctx.saved))
            return {'decisions': [self.decision(group, material,
                unresolved=attempt == 1 and '周安' in group['variants'])
                for group in material['suspectedConflicts']]}
        self.ask(response)
        self.flow.resolve_identity_conflicts()
        self.assertEqual(2, len(self.calls))
        self.assertEqual(2, len(self.calls[0]['suspectedConflicts']))
        self.assertEqual(1, len(self.calls[1]['suspectedConflicts']))
        self.assertIn('周安', self.calls[1]['suspectedConflicts'][0]['variants'])
        self.assertEqual({2}, {frame['episode'] for frame in self.calls[1]['originalFrames']})
        self.assertEqual('林晴与林晴' + '甲' * 45, self.flow.bodies[1]['summary'])
        self.assertEqual('周安与周安' + '乙' * 45, self.flow.bodies[2]['summary'])
        self.assertEqual(2, len(self.flow.identity_group_proofs))
        self.assertEqual({'identity-1', 'identity-2'}, {proof['session'] for proof in self.flow.identity_group_proofs})

    def test_second_failure_keeps_all_bodies_and_checkpoints_untouched(self):
        self.ask(lambda material, attempt: {'decisions': [self.decision(group, material,
            unresolved='周安' in group['variants']) for group in material['suspectedConflicts']]})
        with self.assertRaisesRegex(RunnerError, '人物证据仍不足'):
            self.flow.resolve_identity_conflicts()
        self.assertEqual(3, len(self.calls))
        self.assertEqual(self.before, self.flow.bodies)
        self.assertEqual({'desktop-identity-pending'}, set(self.ctx.saved))
        self.assertEqual(2, self.ctx.saved['desktop-identity-pending']['requestsUsed'])

    def test_witness_round_does_not_reintroduce_a_frozen_group(self):
        frozen_proof = []
        def response(material, attempt):
            if attempt == 2:
                frozen_proof.append(deepcopy(self.ctx.saved['desktop-identity-pending']['proofs'][0]))
            if attempt == 3:
                self.assertEqual('season-source-v1', material['witnessStage'])
                self.assertEqual(1, len(material['suspectedConflicts']))
                self.assertIn('周安', material['suspectedConflicts'][0]['variants'])
                self.assertEqual(frozen_proof,
                    self.ctx.saved['desktop-identity-pending']['proofs'])
            return {'decisions': [self.decision(group, material,
                unresolved=attempt < 3 and '周安' in group['variants'])
                for group in material['suspectedConflicts']]}
        self.ask(response)
        self.flow.resolve_identity_conflicts()
        self.assertEqual(3, len(self.calls))
        proofs = self.flow.identity_group_proofs
        self.assertEqual(2, len(proofs))
        self.assertEqual(2, len({proof['group']['id'] for proof in proofs}))
        self.assertEqual(frozen_proof[0], proofs[0])
        self.assertEqual({'identity-1', 'identity-3'}, {proof['session'] for proof in proofs})
        self.assertEqual('林晴与林晴' + '甲' * 45, self.flow.bodies[1]['summary'])
        self.assertEqual('周安与周安' + '乙' * 45, self.flow.bodies[2]['summary'])

    def test_duplicate_scope_is_rejected_without_writing_a_body(self):
        def response(material, attempt):
            first = self.decision(material['suspectedConflicts'][0], material)
            return {'decisions': [first, deepcopy(first)]}
        self.ask(response)
        with self.assertRaisesRegex(RunnerError, '恰好覆盖'):
            self.flow.resolve_identity_conflicts()
        self.assertEqual(2, len(self.calls))
        self.assertEqual(self.before, self.flow.bodies)
        self.assertEqual({'desktop-identity-pending'}, set(self.ctx.saved))

    def test_stop_signal_is_not_turned_into_an_identity_retry(self):
        def stop(*args, **kwargs):
            raise RunnerError('STOP_REQUESTED', '已停止', 409)
        self.flow.ask_agent = stop
        with self.assertRaisesRegex(RunnerError, '已停止'):
            self.flow.resolve_identity_conflicts()
        self.assertEqual(self.before, self.flow.bodies)
        self.assertEqual({'desktop-identity-pending'}, set(self.ctx.saved))
        self.assertEqual(1, self.ctx.saved['desktop-identity-pending']['requestsUsed'])

    def test_exhausted_budget_does_not_reset_on_continuation(self):
        # Supply one real, out-of-conflict-episode name-card witness so the
        # bounded third recovery call is exercised.
        self.flow.videos[3] = {'episode': 3, 'durationSeconds': 10., 'sha256': '3' * 64}
        self.flow.sources[3] = {'persons': [self.person('林晴')]}
        self.ask(lambda material, attempt: {'decisions': [self.decision(group, material, unresolved=True)
            for group in material['suspectedConflicts']]})
        for _ in range(2):
            with self.assertRaises(RunnerError):
                self.flow.resolve_identity_conflicts()
        # The bounded whole-season witness stage is a separate, persisted
        # recovery opportunity after the two ordinary identity calls.
        self.assertEqual(3, len(self.calls))
        self.assertTrue(self.ctx.saved['desktop-identity-pending']['witnessDone'])
        with self.assertRaises(RunnerError):
            self.flow.resolve_identity_conflicts()
        self.assertEqual(3, len(self.calls))
        self.assertEqual(self.before, self.flow.bodies)

    def test_stale_discovery_hash_restarts_after_filter_change(self):
        """A changed conflict selector must not brick an otherwise identical retry."""
        current = identity.discover_conflicts(self.flow.sources, self.flow.bodies)
        self.assertEqual(2, len(current))
        self.ctx.saved['desktop-identity-pending'] = {
            'protocol': 'identity_scoped_v2', 'contentKey': self.flow.content_key,
            'bodySetSha256': v.digest(self.flow.bodies),
            'sourcesSha256': v.digest(self.flow.sources),
            'groupsSha256': '0' * 64, 'baseGroupsSha256': '1' * 64,
            'witnessStage': 'season-source-v1', 'requestsUsed': 2,
            'witnessDone': True, 'proofs': [], 'errors': [{'type': 'old-failure'}],
            'sessions': [], 'lastResult': None, 'lastSession': None,
            'terminalFailure': None}
        self.ask(lambda material, attempt: {'decisions': [self.decision(group, material)
            for group in material['suspectedConflicts']]})
        self.flow.resolve_identity_conflicts()
        self.assertEqual(1, len(self.calls))
        pending = self.ctx.saved['desktop-identity-pending']
        self.assertEqual(1, pending['requestsUsed'])
        self.assertTrue(any(error.get('type') == 'identity-recovery-reset'
            for error in pending['errors']))
        self.assertEqual(2, len(self.flow.identity_group_proofs))

    def test_changed_body_binding_does_not_use_stale_discovery_reset(self):
        self.ctx.saved['desktop-identity-pending'] = {
            'protocol': 'identity_scoped_v2', 'contentKey': self.flow.content_key,
            'bodySetSha256': '0' * 64, 'sourcesSha256': v.digest(self.flow.sources),
            'groupsSha256': '1' * 64, 'baseGroupsSha256': '2' * 64,
            'witnessStage': 'season-source-v1', 'requestsUsed': 2,
            'witnessDone': True, 'proofs': [], 'errors': [], 'sessions': [],
            'lastResult': None, 'lastSession': None, 'terminalFailure': None}
        self.flow.ask_agent = lambda *args, **kwargs: self.fail('stale body must not be replayed')
        with self.assertRaisesRegex(RunnerError, '人物恢复状态与当前材料不一致'):
            self.flow.resolve_identity_conflicts()

    def test_frozen_group_survives_stop_and_is_not_called_again(self):
        self.ask(lambda material, attempt: {'decisions': [self.decision(group, material,
            unresolved=attempt == 1 and '周安' in group['variants'])
            for group in material['suspectedConflicts']]})
        original_active = self.flow.active
        def stop_before_second_call():
            saved = self.ctx.saved.get('desktop-identity-pending', {})
            if saved.get('proofs'):
                raise RunnerError('STOP_REQUESTED', '合成停止', 409)
        self.flow.active = stop_before_second_call
        with self.assertRaisesRegex(RunnerError, '合成停止'):
            self.flow.resolve_identity_conflicts()
        self.assertEqual(1, len(self.calls))
        self.assertEqual(1, self.ctx.saved['desktop-identity-pending']['requestsUsed'])
        self.flow.active = original_active
        self.flow.resolve_identity_conflicts()
        self.assertEqual(2, len(self.calls))
        self.assertEqual(1, len(self.calls[-1]['suspectedConflicts']))
        self.assertIn('周安', self.calls[-1]['suspectedConflicts'][0]['variants'])

    def test_atomic_commit_replays_without_any_new_model_call(self):
        self.ask(lambda material, attempt: {'decisions': [self.decision(group, material)
            for group in material['suspectedConflicts']]})
        original_checkpoint = self.ctx.checkpoint
        def interrupt_after_commit(key, value):
            original_checkpoint(key, value)
            if key == 'desktop-identity-commit':
                raise RunnerError('STOP_REQUESTED', '合成提交后停止', 409)
        self.ctx.checkpoint = interrupt_after_commit
        with self.assertRaisesRegex(RunnerError, '合成提交后停止'):
            self.flow.resolve_identity_conflicts()
        self.assertEqual(self.before, self.flow.bodies)
        self.assertFalse(any(key.startswith('desktop-body-') for key in self.ctx.saved))
        commit = self.ctx.saved['desktop-identity-commit']
        self.assertEqual({'1', '2'}, set(commit['bodies']))
        self.ctx.checkpoint = original_checkpoint
        self.flow.restore_session_valid = lambda *args: True  # Synthetic author transport only.
        for payload in commit['bodies'].values():
            self.flow.bodies[payload['body']['episode']] = deepcopy(payload['body'])
        self.flow.resolve_identity_conflicts()
        self.assertEqual(1, len(self.calls))

    def test_inherited_commit_survives_two_continuations_without_new_calls(self):
        self.ask(lambda material, attempt: {'decisions': [self.decision(group, material)
            for group in material['suspectedConflicts']]})
        self.flow.resolve_identity_conflicts()
        original = deepcopy(self.ctx.saved['desktop-identity-commit'])
        self.flow.restore_session_valid = lambda *args: True  # Synthetic author transport only.
        for _ in range(2):
            prior = deepcopy(self.ctx.saved['desktop-identity-commit'])
            self.ctx.saved.clear()
            self.flow.desktop_checkpoint = lambda key: ((self.ctx.saved[key], None)
                if key in self.ctx.saved else (prior, 'a' * 32)
                if key == 'desktop-identity-commit' else (None, None))
            self.flow.resolve_identity_conflicts()
            self.assertEqual(original, self.ctx.saved['desktop-identity-commit'])
            self.assertEqual(original, prior)
            self.assertEqual(1, len(self.calls))

    def test_inherited_commit_with_changed_body_is_not_forwarded(self):
        self.ask(lambda material, attempt: {'decisions': [self.decision(group, material)
            for group in material['suspectedConflicts']]})
        self.flow.resolve_identity_conflicts()
        prior = deepcopy(self.ctx.saved['desktop-identity-commit'])
        self.ctx.saved.clear()
        self.flow.restore_session_valid = lambda *args: True  # Synthetic author transport only.
        self.flow.desktop_checkpoint = lambda key: ((prior, 'a' * 32)
            if key == 'desktop-identity-commit' else (None, None))
        self.flow.bodies[1]['summary'] += '改变'
        with self.assertRaisesRegex(RunnerError, '人物归并提交与当前正文不一致'):
            self.flow.resolve_identity_conflicts()
        self.assertNotIn('desktop-identity-commit', self.ctx.saved)
        self.assertEqual(1, len(self.calls))

    def test_stopped_after_all_groups_freeze_can_commit_without_retry(self):
        self.ask(lambda material, attempt: {'decisions': [self.decision(group, material)
            for group in material['suspectedConflicts']]})
        original = self.flow.commit_identity_resolutions
        self.flow.commit_identity_resolutions = lambda *args: (_ for _ in ()).throw(
            RunnerError('STOP_REQUESTED', '合成冻结后停止', 409))
        with self.assertRaises(RunnerError):
            self.flow.resolve_identity_conflicts()
        self.assertEqual(2, len(self.ctx.saved['desktop-identity-pending']['proofs']))
        self.flow.commit_identity_resolutions = original
        self.flow.resolve_identity_conflicts()
        self.assertEqual(1, len(self.calls))
        self.assertIn('desktop-identity-commit', self.ctx.saved)

    def test_safety_failure_cannot_be_automatically_replayed(self):
        calls = []
        def blocked(*args, **kwargs):
            calls.append(1)
            error = RunnerError('INVALID_RESULT', '合成安全拒绝', 422)
            error.native_writer_state = {'responseDiagnostics': {'nativeFinishReason': 'SAFETY'}}
            raise error
        self.flow.ask_agent = blocked
        with self.assertRaises(RunnerError):
            self.flow.resolve_identity_conflicts()
        with self.assertRaisesRegex(RunnerError, '安全或预算限制'):
            self.flow.resolve_identity_conflicts()
        self.assertEqual(1, len(calls))
        self.assertEqual(self.before, self.flow.bodies)


    def test_retry_frame_set_respects_native_attachment_limit_and_group_fairness(self):
        groups, frames = [], []
        for number in range(7):
            ids = [f'frame-{number}-{index}' for index in range(4)]
            groups.append({'id': str(number), 'allowedFrameIds': ids})
            frames.extend({'frameId': frame_id, 'episode': number} for frame_id in ids)
        selected = self.flow.identity_attached_frames(groups, frames)
        self.assertEqual(24, len(selected))
        self.assertEqual(set(range(7)), {row['episode'] for row in selected[:7]})
        self.assertEqual(24, len({row['frameId'] for row in selected}))

    def test_regular_office_reference_does_not_become_a_spelling_conflict(self):
        source = {1: {'persons': [{'name': '顾家管事', 'nameEvidence': '01:02 对话提到管事'}]}}
        bodies = {1: {'summary': '顾家管事处理顾家之事。', 'synopsis': '', 'content': '', 'notes': []}}
        self.assertEqual([], identity.discover_conflicts(source, bodies))
        self.assertFalse(identity._reference_only('管家', [{'nameEvidence': '01:02 字卡姓名“管家”'}]))
        self.assertTrue(identity._reference_only('管家', [{'nameEvidence': '01:02 字卡显示人物身份'}]))


if __name__ == '__main__':
    unittest.main()
