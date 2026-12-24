"""Full-video target proofs through real native transport with synthetic HTTP."""
from copy import deepcopy
import base64
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = Path(os.environ.get('OUTLINE_GEMINI_WRITER_RUNTIME', str(ROOT / 'candidate')))
BASE = Path(__file__).resolve().parent
if not (BASE / 'test_identity_correction_runtime.py').is_file():
    BASE = ROOT.parent / 'entity-clock-release' / 'independent-tests-attempt2'
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(RUNTIME))
os.environ['OUTLINE_GEMINI_WRITER_RUNTIME'] = str(RUNTIME)
import test_identity_correction_runtime as original
from test_gemini_writer_retry import reply, RunnerError, v
import desktop_identity_correction_runtime as runtime


class IdentityVideoTargetRuntimeTests(unittest.TestCase):
    setUpBase = original.CorrectionRuntimeTests.setUpBase
    opener = original.CorrectionRuntimeTests.opener
    frame = original.CorrectionRuntimeTests.frame
    decision = original.CorrectionRuntimeTests.decision
    resume_through_empty_run = original.CorrectionRuntimeTests.resume_through_empty_run

    def setUp(self):
        original.CorrectionRuntimeTests.setUp(self)
        self.note_group = deepcopy(self.group)
        self.group = {**self.group, 'recoveryProtocol': runtime.UNRESOLVED_PROTOCOL,
            'id': 'identity-unresolved-target-synthetic-7'}
        self.group.pop('correctionHints')
        self.key = 'desktop-identity-unresolved-target-7'
        self.guards = []

    def tearDown(self):
        original.CorrectionRuntimeTests.tearDown(self)

    def guard(self, target, number, session):
        ledger = self.context.checkpoints.get(self.key, {})
        self.assertEqual(ledger.get('requestsUsed', 0), number - 1)
        self.assertEqual(self.context.session(session), {})
        self.guards.append((target, number, session))

    def resolve_target(self, *results, guard=None):
        with patch('urllib.request.build_opener',
                side_effect=[self.opener(reply(result=row)) for row in results]):
            return runtime.resolve_target(self.flow, self.group, self.base[7],
                reservation_guard=self.guard if guard is None else guard)

    def replay(self, code=None):
        with patch('urllib.request.build_opener', side_effect=AssertionError('No new HTTP')), \
                patch.object(self, 'guard', side_effect=AssertionError('No fresh reservation')):
            if code:
                with self.assertRaises(RunnerError) as caught:
                    runtime.resolve_target(self.flow, self.group, self.base[7], reservation_guard=self.guard)
                self.assertEqual(caught.exception.code, code)
                return None
            return runtime.resolve_target(self.flow, self.group, self.base[7], reservation_guard=self.guard)

    def test_full_target_video_returns_frozen_proof_without_installing_any_body(self):
        checkpoints = deepcopy(self.context.checkpoints)
        bodies, sources, notes = deepcopy(self.flow.bodies), deepcopy(self.flow.sources), deepcopy(self.flow.notes)
        records = deepcopy(self.flow.body_records)
        saved = self.resolve_target(self.decision())
        self.assertEqual(saved['status'], 'committed')
        self.assertEqual(saved['requestsUsed'], 1)
        self.assertEqual(saved['protocol'], runtime.UNRESOLVED_PROTOCOL)
        self.assertEqual(saved['proof']['group']['recoveryProtocol'], runtime.UNRESOLVED_PROTOCOL)
        self.assertEqual(saved['afterBody']['notes'], bodies[7]['notes'])
        self.assertNotEqual(saved['afterBody'], bodies[7])
        self.assertEqual((self.flow.bodies, self.flow.sources, self.flow.notes, self.flow.body_records),
            (bodies, sources, notes, records))
        self.assertFalse((self.flow.root / 'episodes' / '7.json').exists())
        for key, value in checkpoints.items():
            self.assertEqual(self.context.checkpoints[key], value)
        self.assertEqual(len(self.guards), 1)
        session = saved['proof']['session']
        self.assertRegex(session, r'^gemini-identity-unresolved-video-7-[a-f0-9]{12}$')
        self.assertEqual(self.context.sessions[session]['identityUnresolvedVideo']['protocol'],
            runtime.UNRESOLVED_PROTOCOL)
        self.assertNotIn('identityCorrection', self.context.sessions[session])
        parts = self.requests[0]['contents'][0]['parts']
        self.assertEqual(base64.b64decode(parts[0]['inlineData']['data']), Path(self.video['path']).read_bytes())
        self.assertEqual(parts[0]['inlineData']['mimeType'], 'video/mp4')
        self.assertEqual(self.replay(), saved)
        self.assertEqual(self.context.calls, 1)

    def test_note_correction_history_and_new_target_ledger_do_not_share_budget(self):
        new_group = self.group
        self.group = self.note_group
        raw = self.decision()
        self.group = new_group
        with patch('urllib.request.build_opener', return_value=self.opener(reply(result=raw))):
            runtime.resolve_corrections(self.flow)
        original_saved = deepcopy(self.context.checkpoints['desktop-identity-correction-7'])
        self.flow.bodies = deepcopy(self.base)
        self.flow.body_records = {7: {'old': 7}, 8: {'old': 8}}
        saved = self.resolve_target(self.decision())
        self.assertEqual(saved['requestsUsed'], 1)
        self.assertEqual(self.context.checkpoints['desktop-identity-correction-7'], original_saved)
        self.assertEqual(self.context.calls, 2)
        self.assertEqual(runtime._observed_attempts(self.flow, 7, runtime._history(self.flow)),
            {(row['runId'], row['session']) for row in original_saved['attempts']})
        self.assertEqual(runtime._observed_attempts(self.flow, 7, runtime._history(self.flow), group=self.group),
            {(row['runId'], row['session']) for row in saved['attempts']})

    def test_plan_guard_rejection_spends_no_target_slot_and_sends_no_http(self):
        def deny(*args):
            raise RunnerError('PLAN_BUDGET_EXCEEDED', 'synthetic plan limit', 422)
        with self.assertRaises(RunnerError) as caught:
            self.resolve_target(guard=deny)
        self.assertEqual(caught.exception.code, 'PLAN_BUDGET_EXCEEDED')
        self.assertEqual(self.context.calls, 0)
        self.assertNotIn(self.key, self.context.checkpoints)
        self.assertEqual(self.flow.bodies, self.base)

    def test_two_unresolved_video_calls_remain_spent_across_empty_resume_run(self):
        with self.assertRaises(RunnerError) as caught:
            self.resolve_target(self.decision(0, unresolved=True), self.decision(1, unresolved=True))
        self.assertEqual(caught.exception.code, 'DESKTOP_IDENTITY_CORRECTION_UNRESOLVED')
        self.assertEqual([(ep, n) for ep, n, _ in self.guards], [(7, 1), (7, 2)])
        self.assertEqual(self.context.checkpoints[self.key]['requestsUsed'], 2)
        self.resume_through_empty_run()
        self.replay('DESKTOP_IDENTITY_CORRECTION_UNRESOLVED')
        self.assertEqual(self.context.calls, 0)
        self.assertEqual(self.flow.bodies, self.base)

    def test_completed_untagged_reservation_recovers_without_repeating_video_or_guard(self):
        ask = self.flow._ask_native
        def interrupted(*args, **kwargs):
            ask(*args, **kwargs)
            raise RuntimeError('synthetic crash after HTTP before marker')
        with patch.object(self.flow, '_ask_native', side_effect=interrupted), self.assertRaises(RuntimeError):
            self.resolve_target(self.decision())
        self.assertEqual(self.context.checkpoints[self.key]['attempts'][0]['status'], 'reserved')
        saved = self.replay()
        self.assertEqual(saved['status'], 'committed')
        self.assertIn('reservationRecovery', saved['attempts'][0])
        self.assertEqual(self.context.calls, 1)
        self.assertEqual(self.flow.bodies, self.base)

    def test_missing_ledger_cannot_hide_paid_untagged_new_scope(self):
        saved = self.resolve_target(self.decision())
        self.context.checkpoints.pop(self.key)
        self.context.sessions[saved['proof']['session']].pop('identityUnresolvedVideo')
        self.replay('DESKTOP_IDENTITY_CORRECTION_INVALID')
        self.assertEqual(self.context.calls, 1)

    def test_frozen_target_proof_crosses_empty_resume_without_install_or_new_budget(self):
        saved = self.resolve_target(self.decision())
        self.resume_through_empty_run()
        recovered = self.replay()
        self.assertEqual(recovered, saved)
        self.assertEqual(self.context.calls, 0)
        self.assertEqual(self.flow.bodies, self.base)
        self.assertFalse((self.flow.root / 'episodes' / '7.json').exists())

    def test_unknown_reservation_without_completed_http_is_not_resent(self):
        checkpoint = self.context.checkpoint
        def interrupted(key, value):
            checkpoint(key, value)
            if key == self.key and value['attempts'][-1]['status'] == 'reserved':
                raise RuntimeError('synthetic crash before HTTP')
        with patch.object(self.context, 'checkpoint', side_effect=interrupted), self.assertRaises(RuntimeError):
            self.resolve_target(self.decision())
        self.replay('DESKTOP_IDENTITY_CORRECTION_INVALID')
        self.assertEqual(self.context.calls, 0)
        self.assertEqual(self.context.checkpoints[self.key]['requestsUsed'], 1)

    def test_new_target_rejects_partial_install_notes_and_foreign_episode_spans(self):
        with patch('urllib.request.build_opener', side_effect=AssertionError('No new HTTP')):
            with self.assertRaises(RunnerError):
                runtime.resolve_target(self.flow, self.group, self.base[7], install=True)
            for field, episode in [('notes.0', 7), ('summary', 8)]:
                group = deepcopy(self.group)
                group['occurrences'][0].update(field=field, episode=episode)
                with self.assertRaises(RunnerError):
                    runtime.resolve_target(self.flow, group, self.base[7])
        self.assertEqual(self.context.calls, 0)
        self.assertEqual(self.flow.bodies, self.base)

    def test_target_scene_frames_precede_names_at_attachment_cap_and_ids_are_stable(self):
        def crowded(*args, **kwargs):
            rows = [{'frameId': 'old-' + str(i), **self.frame(1, float(i)),
                'conflictGroupIds': [self.group['id']]} for i in range(24)]
            return rows, {'sourceEpisodes': [1]}
        with patch.object(self.flow, 'identity_evidence_frames', side_effect=crowded):
            scoped, frames, _ = runtime._evidence_frames(self.flow, self.group, 0)
            _, repeated, _ = runtime._evidence_frames(self.flow, self.group, 1)
        self.assertEqual(len(frames), 24)
        self.assertEqual([frame['episode'] for frame in frames[:4]], [7, 7, 7, 7])
        self.assertEqual([frame['frameId'] for frame in frames], [frame['frameId'] for frame in repeated])
        for frame in frames:
            self.assertEqual(frame['frameId'], 'identity-pixel-' + v.digest({key: frame[key]
                for key in ('episode', 'timeSeconds', 'videoSha256', 'sha256')})[:32])
        self.assertEqual(set(scoped['allowedFrameIds']), {frame['frameId'] for frame in frames})

    def test_verified_name_witness_pixels_are_reused_ahead_of_unverified_navigation(self):
        witness = self.frame(1, 50.)
        self.group['verifiedWitnessFrames'] = [{**witness, 'path': '/old-run/verified.png'}]
        def crowded(*args, **kwargs):
            return ([{'frameId': 'old-' + str(i), **self.frame(1, float(i)),
                'conflictGroupIds': [self.group['id']]} for i in range(24)], {'sourceEpisodes': [1]})
        with patch.object(self.flow, 'identity_evidence_frames', side_effect=crowded):
            _scoped, frames, _ = runtime._evidence_frames(self.flow, self.group, 0)
        self.assertEqual(len(frames), 24)
        self.assertEqual([frame['episode'] for frame in frames[:4]], [7] * 4)
        self.assertEqual((frames[4]['episode'], frames[4]['timeSeconds']), (1, 50.))
        self.assertEqual(frames[4]['sha256'], witness['sha256'])
        self.assertEqual(frames[4]['path'], witness['path'])
        self.assertEqual(self.group['verifiedWitnessFrames'][0]['path'], '/old-run/verified.png')

    def test_all_eight_scene_midpoints_are_attached_including_interior_scenes(self):
        self.flow.sources[7]['scenes'] = [{'start': float(i * 10), 'end': float((i + 1) * 10)}
            for i in range(8)]
        scoped, frames, coverage = runtime._evidence_frames(self.flow, self.group, 0)
        expected = [5., 15., 25., 35., 45., 55., 65., 75., 78.]
        self.assertEqual([frame['timeSeconds'] for frame in frames[:9]], expected)
        self.assertEqual([frame['episode'] for frame in frames[:9]], [7] * 9)
        self.assertTrue(all(frame['frameId'] in scoped['allowedFrameIds'] for frame in frames[:9]))
        self.assertTrue(any(frame['episode'] == 1 for frame in frames[9:]))
        selected = coverage['targetSceneCoverage']
        self.assertEqual(selected['validSceneIndexes'], list(range(8)))
        self.assertEqual(selected['selectedSceneIndexes'], list(range(8)))
        self.assertEqual(selected['omittedSceneIndexes'], [])
        self.assertEqual(selected['sampling'], 'all-valid-midpoints')
        self.assertEqual(selected['selectedTimesSeconds'], expected)

    def test_scene_sampling_over_twelve_keeps_first_last_and_name_witness_slots(self):
        self.flow.sources[7]['scenes'] = [{'start': float(i * 3), 'end': float((i + 1) * 3)}
            for i in range(25)]
        witness = self.frame(1, 50.)
        self.group['verifiedWitnessFrames'] = [witness]
        def crowded(*args, **kwargs):
            return ([{'frameId': 'old-' + str(i), **self.frame(1, float(i)),
                'conflictGroupIds': [self.group['id']]} for i in range(24)], {'sourceEpisodes': [1]})
        with patch.object(self.flow, 'identity_evidence_frames', side_effect=crowded):
            _scoped, frames, coverage = runtime._evidence_frames(self.flow, self.group, 0)
        self.assertEqual(len(frames), 24)
        selected = coverage['targetSceneCoverage']
        self.assertEqual(selected['selectedSceneIndexes'], [0, 2, 4, 7, 9, 11, 13, 15, 17, 20, 22, 24])
        self.assertEqual(selected['omittedSceneIndexes'], [1, 3, 5, 6, 8, 10, 12, 14, 16, 18, 19, 21, 23])
        self.assertEqual(selected['sampling'], 'equally-spaced-valid-midpoints')
        self.assertEqual(selected['sceneMidpointLimit'], 12)
        self.assertEqual(selected['sceneIndexBase'], 0)
        self.assertEqual([frame['episode'] for frame in frames[:13]], [7] * 13)
        self.assertEqual(frames[0]['timeSeconds'], 1.5)
        self.assertEqual(frames[11]['timeSeconds'], 73.5)
        self.assertEqual(frames[12]['timeSeconds'], 74.4)
        self.assertEqual((frames[13]['episode'], frames[13]['timeSeconds']), (1, 50.))
        self.assertEqual([frame['episode'] for frame in frames[13:]], [1] * 11)
        self.assertEqual(selected['selectedTimesSeconds'], [frame['timeSeconds'] for frame in frames[:13]])

    def test_invalid_scene_locations_are_excluded_before_midpoint_selection(self):
        self.flow.sources[7]['scenes'] = [
            {'start': 0., 'end': 10.}, {'start': float('nan'), 'end': 20.},
            {'start': 20., 'end': 30.}, None, {'start': 40., 'end': 50.},
            {'start': 95., 'end': 101.}]
        _scoped, frames, coverage = runtime._evidence_frames(self.flow, self.group, 0)
        self.assertEqual([frame['timeSeconds'] for frame in frames[:4]], [5., 25., 45., 48.])
        selected = coverage['targetSceneCoverage']
        self.assertEqual(selected['sceneCount'], 6)
        self.assertEqual(selected['validSceneIndexes'], [0, 2, 4])
        self.assertEqual(selected['selectedSceneIndexes'], [0, 2, 4])
        self.assertEqual(selected['omittedSceneIndexes'], [])

    def test_changed_verified_witness_pixels_are_rejected_before_http_or_reservation(self):
        self.group['verifiedWitnessFrames'] = [{**self.frame(1, 50.), 'sha256': '0' * 64}]
        with self.assertRaises(RunnerError) as caught:
            self.resolve_target()
        self.assertEqual(caught.exception.code, 'DESKTOP_IDENTITY_CORRECTION_INVALID')
        self.assertEqual(self.context.calls, 0)
        self.assertEqual(self.guards, [])
        self.assertNotIn(self.key, self.context.checkpoints)


if __name__ == '__main__':
    unittest.main()
