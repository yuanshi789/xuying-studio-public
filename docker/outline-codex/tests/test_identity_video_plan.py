"""Unresolved target planning, real transport and atomic body proof replay."""
from copy import deepcopy
import os
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = Path(os.environ.get('OUTLINE_GEMINI_WRITER_RUNTIME', str(ROOT / 'candidate')))
BASE = Path(__file__).resolve().parent
if not (BASE / 'test_identity_correction_runtime.py').is_file():
    BASE = ROOT.parent / 'entity-clock-release/independent-tests-attempt2'
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(RUNTIME))
os.environ['OUTLINE_GEMINI_WRITER_RUNTIME'] = str(RUNTIME)
import test_identity_correction_runtime as original
from test_gemini_writer_retry import reply, RunnerError, v
import desktop_identity_video_runtime as plan
from desktop_identity_corrections import unresolved_target_groups


class IdentityVideoPlanTests(unittest.TestCase):
    setUpBase = original.CorrectionRuntimeTests.setUpBase
    opener = original.CorrectionRuntimeTests.opener
    frame = original.CorrectionRuntimeTests.frame
    decision = original.CorrectionRuntimeTests.decision
    resume_through_empty_run = original.CorrectionRuntimeTests.resume_through_empty_run

    def setUp(self):
        original.CorrectionRuntimeTests.setUp(self)
        self.pending = [deepcopy(self.group)]
        self.context.checkpoints.pop('desktop-identity-commit')
        self.witnesses = deepcopy(self.group['witnessSourcePersons'])
        self.select = patch.object(self.flow, 'identity_witness_candidates', side_effect=lambda groups:
            [{**deepcopy(group), 'witnessSourcePersons': deepcopy(self.witnesses)} for group in groups])
        self.select.start()

    def tearDown(self):
        self.select.stop()
        original.CorrectionRuntimeTests.tearDown(self)

    def run_plan(self, *results):
        with patch('urllib.request.build_opener',
                side_effect=[self.opener(reply(result=result)) for result in results]):
            return plan.resolve_remaining(self.flow, self.pending, [], [], [], [], {'synthetic': True})

    def planned_reply(self, unresolved=False):
        self.group, = plan._target_groups(self.flow, plan._normalized(self.pending), [])
        return self.decision(unresolved=unresolved)

    def test_only_exact_body_occurrences_become_targets_and_notes_stay_background(self):
        group = deepcopy(self.pending[0])
        group['variants'].append('林小雨')
        group['occurrences'].append({'episode': 8, 'field': 'notes.0', 'variant': '林小雨',
            'start': 0, 'end': 3, 'before': 'untrusted note context'})
        before = deepcopy((group, self.flow.sources, self.flow.bodies))
        targets = unresolved_target_groups([group], self.flow.sources, self.flow.bodies)
        self.assertEqual([7], [row['targetEpisode'] for row in targets])
        self.assertTrue(all(row['field'] in v.TARGETS for row in targets[0]['occurrences']))
        self.assertEqual(['赵思思'], targets[0]['variants'])
        self.assertEqual(before, (group, self.flow.sources, self.flow.bodies))

    def test_stale_or_overlapping_spans_fail_before_http(self):
        for mutation in ('stale', 'overlap'):
            group = deepcopy(self.pending[0])
            if mutation == 'stale':
                group['occurrences'][0]['start'] += 1
            else:
                row = deepcopy(group['occurrences'][0])
                row['end'] -= 1
                row['variant'] = row['variant'][:-1]
                row['before'] = plan.identity._context(self.flow.bodies[7][row['field']], row['start'], row['end'])
                group['variants'].append(row['variant'])
                group['occurrences'].append(row)
            with self.assertRaises(ValueError):
                unresolved_target_groups([group], self.flow.sources, self.flow.bodies)
        self.assertEqual(self.context.calls, 0)

    def test_complete_target_proof_commits_only_authorized_spans_with_replayable_receipt(self):
        raw = self.planned_reply()
        original_body = deepcopy(self.context.checkpoints['desktop-body-7'])
        sources, notes = deepcopy(self.flow.sources), deepcopy(self.flow.notes)
        self.assertTrue(self.run_plan(raw))
        self.assertEqual(self.context.calls, 1)
        for field in v.TARGETS:
            self.assertEqual(self.flow.bodies[7][field].count('赵思思'), 1)
            self.assertEqual(self.flow.bodies[7][field].count('林小雨'), 1)
        self.assertEqual(self.flow.sources, sources)
        self.assertEqual(self.flow.notes, notes)
        self.assertEqual(self.context.checkpoints['desktop-body-7'], original_body)
        committed, _ = self.flow.identity_commit_checkpoint()
        self.assertEqual(committed['bodySetSha256'], v.digest(self.flow.bodies))
        self.assertEqual(len(committed['record']['groupProofs']), 1)
        ledger = self.context.checkpoints[plan.KEY]
        self.assertEqual(ledger['status'], 'proved')
        self.assertEqual([row['kind'] for row in ledger['reservations']], ['video'])
        self.assertEqual(ledger['limits'], {'video': 2, 'name-text': 12, 'revision': 1})

    def test_successful_target_replays_without_payment_after_empty_resume_run(self):
        self.run_plan(self.planned_reply())
        old_proof = deepcopy(self.context.checkpoints['desktop-identity-unresolved-target-7']['proof'])
        expected = deepcopy(self.flow.bodies)
        self.select.stop()
        self.resume_through_empty_run()
        self.select = patch.object(self.flow, 'identity_witness_candidates', side_effect=lambda groups:
            [{**deepcopy(group), 'witnessSourcePersons': deepcopy(self.witnesses)} for group in groups])
        self.select.start()
        with patch('urllib.request.build_opener', side_effect=AssertionError('No repeated paid call')):
            self.assertTrue(self.run_plan())
        self.assertEqual(self.flow.bodies, expected)
        self.assertEqual(self.context.calls, 0)
        self.assertEqual(self.context.checkpoints['desktop-identity-commit']['record']['groupProofs'], [old_proof])

    def test_missing_plan_or_unknown_reserved_request_cannot_reset_global_allowance(self):
        self.run_plan(self.planned_reply())
        self.flow.bodies = deepcopy(self.base)
        ledger = self.context.checkpoints.pop(plan.KEY)
        with self.assertRaises(RunnerError), patch('urllib.request.build_opener', side_effect=AssertionError('no HTTP')):
            self.run_plan()
        self.context.checkpoints[plan.KEY] = ledger
        ledger['reservations'].append({'kind': 'video', 'targetEpisode': 7,
            'runId': self.context.run_id, 'session': 'gemini-identity-unresolved-video-7-0123456789ab'})
        with self.assertRaises(RunnerError), patch('urllib.request.build_opener', side_effect=AssertionError('no HTTP')):
            self.run_plan()

    def test_failed_targets_never_install_partial_bodies(self):
        bad = self.planned_reply(unresolved=True)
        with self.assertRaises(RunnerError):
            self.run_plan(bad, bad)
        self.assertEqual(self.flow.bodies, self.base)
        self.assertNotIn('desktop-identity-commit', self.context.checkpoints)
        self.assertEqual(len(self.context.checkpoints[plan.KEY]['reservations']), 2)

    def test_old_length_changing_proof_and_new_target_share_original_offsets_and_receipt(self):
        self.flow.sources[1]['persons'][0]['name'] = '林雨'
        self.flow.sources[1]['persons'][0]['nameEvidence'] = '00:01姓名字卡林雨'
        old, remaining = deepcopy(self.pending[0]), deepcopy(self.pending[0])
        first = {field: min(row['start'] for row in old['occurrences'] if row['field'] == field)
            for field in v.TARGETS}
        old['occurrences'] = [row for row in old['occurrences'] if row['start'] == first[row['field']]]
        remaining['occurrences'] = [row for row in remaining['occurrences'] if row['start'] != first[row['field']]]
        old['id'], remaining['id'] = 'old-certified-group', 'still-unresolved-group'
        witness = {'episode': 1, 'person': deepcopy(self.flow.sources[1]['persons'][0]),
            'sourcePersonIndex': 0, 'sourceObservationSha256': v.digest(self.flow.sources[1]), 'witness': True}
        self.witnesses = [witness]
        old['witnessSourcePersons'] = [witness]
        frames = [{'frameId': 'old-name-card', **self.frame(1, 1.)}]
        old, = plan.identity.scoped_groups([old], self.flow.sources, frames)
        decision = {'groupId': old['id'], 'resolution': 'same_person', 'canonicalName': '林雨',
            'evidence': [{'frameId': 'old-name-card', 'quote': '姓名字卡林雨'}],
            'reason': 'synthetic prior paid proof', 'occurrences': []}
        raw = {'decisions': [decision]}
        import json
        material = {'suspectedConflicts': [old], 'originalFrames': frames,
            'originalBodySha256': {'7': v.digest(self.base[7])}}
        prompt = 'synthetic proof\n<identity_material>\n' + json.dumps(material, ensure_ascii=False) + '\n</identity_material>'
        with patch('urllib.request.build_opener', return_value=self.opener(reply(result=raw))):
            actual, session = self.flow._ask_native('identity', prompt,
                plan.identity.scoped_decision_schema([old]), images=[frames[0]['path']])
        proof = {'group': old, 'decision': decision, 'frames': frames, 'session': session,
            'sessionSummary': deepcopy(self.flow.sessions[session]), 'runId': self.context.run_id,
            'callResultSha256': v.digest(actual), 'requestPrompt': self.flow.identity_request_prompt(session, prompt)}
        self.assertTrue(self.flow.identity_proof_valid(proof))
        resolution = plan.identity.validate_scoped_group(decision, old, self.flow.bodies, frames)
        self.pending = [remaining]
        self.group, = plan._target_groups(self.flow, plan._normalized(self.pending), [proof])
        scoped, pictures, _ = plan.correction._evidence_frames(self.flow, self.group, 0)
        scene = next(frame for frame in pictures if frame['episode'] == 7)
        new = {'decisions': [{'groupId': scoped['id'], 'resolution': 'contextual_people', 'canonicalName': '',
            'evidence': [{'frameId': scene['frameId'], 'quote': '目标场景'}], 'reason': 'synthetic keep other mention',
            'occurrences': [{'occurrenceId': row['occurrenceId'], 'canonicalName': row['variant'],
                'evidence': [{'frameId': scene['frameId'], 'quote': '电话与房间指代分开核对'}]}
                for row in scoped['occurrences']]}]}
        frozen = deepcopy(proof)
        with patch('urllib.request.build_opener', return_value=self.opener(reply(result=new))):
            plan.resolve_remaining(self.flow, self.pending, [resolution], [proof], [], [session], {})
        self.assertEqual(proof, frozen)
        for field in v.TARGETS:
            self.assertEqual(self.flow.bodies[7][field], self.base[7][field].replace('赵思思', '林雨', 1))
        committed, _ = self.flow.identity_commit_checkpoint()
        self.assertEqual(committed['record']['groupProofs'][0], frozen)
        self.assertEqual(len(committed['record']['groupProofs']), 2)

    def test_targets_use_writer_concurrency_and_only_commit_after_all_proofs_return(self):
        target = deepcopy(self.pending[0])
        self.flow.sources[9] = deepcopy(self.flow.sources[7])
        self.flow.videos[9] = {**self.flow.videos[7], 'episode': 9}
        self.flow.bodies[9] = {**deepcopy(self.base[7]), 'episode': 9}
        for row in target['occurrences']:
            row['episode'] = 9
        target['id'] = 'second-target-group'
        self.pending.append(target)
        barrier = threading.Barrier(2)
        active = set()
        def worker(flow, group, before, history, **kwargs):
            active.add(group['targetEpisode'])
            barrier.wait(timeout=2)
            raise RunnerError('SYNTHETIC_STOP_AFTER_CONCURRENT_ENTRY', 'synthetic', 422)
        with patch.object(plan.correction, 'resolve_target', side_effect=worker), self.assertRaises(RunnerError):
            self.run_plan()
        self.assertEqual(active, {7, 9})
        self.assertNotIn('desktop-identity-commit', self.context.checkpoints)
        self.assertEqual(self.flow.bodies[7], self.base[7])


if __name__ == '__main__':
    unittest.main()
