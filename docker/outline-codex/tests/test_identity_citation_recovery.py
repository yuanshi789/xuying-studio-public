"""Synthetic paid video replies recover only through bound citation repair."""
from copy import deepcopy
import json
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

import desktop_identity_conflicts as identity
import desktop_identity_correction_runtime as correction
import desktop_identity_evidence_runtime as evidence
import desktop_identity_name_evidence as names
import test_identity_correction_runtime as fixtures
from test_gemini_writer_retry import reply, v, RunnerError


class IdentityCitationRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.CorrectionRuntimeTests(
            'test_full_target_video_plus_original_images_only_exact_spans_change')
        self.f.evidence_integration = True
        self.f.setUp()
        self.flow, self.ctx = self.f.flow, self.f.context
        self.flow.videos[9] = {**self.flow.videos[1], 'episode': 9}
        self.flow.sources[9] = {'persons': [{'name': '陈若兰',
            'description': '独立合成候选', 'nameEvidence': '00:02姓名字卡陈若兰'}],
            'scenes': [{'start': 0., 'end': 99., 'summary': '独立合成字卡'}]}
        self.group = {**deepcopy(self.f.group), 'id': 'synthetic-citation-target-7',
            'recoveryProtocol': correction.UNRESOLVED_PROTOCOL}
        self.group.pop('correctionHints')
        self.group['witnessSourcePersons'] = [
            {'episode': ep, 'person': deepcopy(self.flow.sources[ep]['persons'][0]), 'witness': True}
            for ep in (1, 9)]
        self.key = 'desktop-identity-unresolved-target-7'
        self.evidence_key = 'desktop-identity-unresolved-evidence-7'
        self.scene = self.frame(7, 15.)
        self.card = self.frame(1, 1.)
        self.wrong_card = self.frame(9, 2.)
        self.reservations = []
        self.image_allowance = 7
        self.revision_allowance = 1
        self.configure_recovery()
        self.original_bodies = deepcopy(self.flow.bodies)
        self.original_sources = deepcopy(self.flow.sources)
        self.original_notes = deepcopy(self.flow.notes)
        self.original_records = deepcopy(self.flow.body_records)
        self.preserved = {f'desktop-identity-unresolved-target-{ep}':
            {'status': 'committed', 'proof': {'syntheticPreservedDigest': str(ep)}}
            for ep in range(10, 21)}
        self.ctx.checkpoints.update(deepcopy(self.preserved))

    def tearDown(self):
        self.f.tearDown()

    def configure_recovery(self):
        self.flow.identity_video_target_episodes = (7,)
        self.flow.identity_video_budget_reserve = self.reserve

    def frame(self, episode, second):
        frame = self.f.frame(episode, second)
        return {**frame, 'frameId': 'identity-pixel-' + v.digest({key: frame[key]
            for key in ('episode', 'timeSeconds', 'videoSha256', 'sha256')})[:32],
            'conflictGroupIds': [self.group['id']]}

    def reserve(self, kind, target, session):
        self.assertEqual(target, 7)
        self.assertIn(kind, {'name-text', 'revision'})
        limit = self.image_allowance if kind == 'name-text' else self.revision_allowance
        if sum(row[0] == kind for row in self.reservations) >= limit:
            raise RunnerError('DESKTOP_IDENTITY_VIDEO_BUDGET', 'synthetic shared budget exhausted', 422)
        self.reservations.append((kind, target, session))

    def decision(self, scoped, number):
        rows = []
        for occurrence in scoped['occurrences']:
            first = min(row['start'] for row in scoped['occurrences']
                if row['field'] == occurrence['field'])
            keep = occurrence['start'] == first
            rows.append({'occurrenceId': occurrence['occurrenceId'],
                'canonicalName': '赵思思' if keep else '林小雨',
                'evidence': [{'frameId': self.scene['frameId'], 'quote': '合成目标场景中的人物动作'}]
                    + ([] if keep else [{'frameId': self.wrong_card['frameId'], 'quote': '姓名字卡林小雨'}])})
        return {'groupId': scoped['id'], 'resolution': 'contextual_people', 'canonicalName': '',
            'evidence': [{'frameId': self.scene['frameId'], 'quote': '合成目标场景'},
                {'frameId': self.wrong_card['frameId'], 'quote': '姓名字卡林小雨'}],
            'reason': f'合成第{number}轮逐位置判断', 'occurrences': rows}

    def seed_paid_rejections(self, *, first_has_card=True, later_disagrees=False):
        """Real native request receipts; no validator or model provenance is mocked."""
        binding = correction._binding(self.flow, self.group, self.f.base[7])
        attempts, self.originals = [], []
        for number in (1, 2):
            frames = [self.scene, self.wrong_card]
            if number == 1 and first_has_card:
                frames.append(self.card)
            scoped, = identity.scoped_groups([self.group], self.flow.sources, frames)
            decision = self.decision(scoped, number)
            if number == 2 and later_disagrees:
                next(row for row in decision['occurrences']
                    if row['canonicalName'] == '林小雨')['canonicalName'] = '赵思思'
            prompt = correction._prompt(self.flow, scoped, self.f.base[7], frames, {}, [])
            schema = identity.scoped_decision_schema([scoped])
            with patch('urllib.request.build_opener',
                    return_value=self.f.opener(reply(result={'decisions': [decision]}))):
                raw, session = self.flow._ask_native('identity-unresolved-video-7', prompt, schema,
                    video=self.flow.videos[7], images=[row['path'] for row in frames])
            self.ctx.save_session(session, {'identityUnresolvedVideo': deepcopy(binding)})
            wire = self.flow.identity_request_prompt(session, prompt, schema, [row['path'] for row in frames])
            attempts.append({'number': number, 'status': 'rejected', 'runId': self.ctx.run_id,
                'session': session, 'sessionSha256': v.digest(self.ctx.session(session)),
                'schemaSha256': v.digest(schema), 'requestPrompt': wire, 'frames': deepcopy(frames)})
            self.originals.append({'group': scoped, 'decision': raw['decisions'][0], 'frames': deepcopy(frames),
                'session': session, 'sessionSummary': deepcopy(self.flow.sessions[session]),
                'runId': self.ctx.run_id, 'callResultSha256': v.digest(raw), 'requestPrompt': wire})
        self.ctx.checkpoint(self.key, {**binding, 'status': 'pending', 'beforeBody': deepcopy(self.f.base[7]),
            'requestsUsed': 2, 'attempts': attempts, 'errors': [], 'proof': None})
        self.old_attempts = deepcopy(attempts)
        self.old_sessions = {row['session']: deepcopy(self.ctx.sessions[row['session']]) for row in attempts}
        self.assertEqual(self.ctx.calls, 2)

    def text(self, visible=None):
        return {'kind': 'identity_name_text', 'frameKey': names.frame_key(self.card),
            'imageSha256': self.card['sha256'], 'visibleTexts': ['林小雨'] if visible is None else visible,
            'uncertain': False}

    def revision(self):
        decision = deepcopy(self.originals[0]['decision'])
        for items in [decision['evidence'], *[row['evidence'] for row in decision['occurrences']]]:
            for item in items:
                if item['frameId'] == self.wrong_card['frameId']:
                    item['frameId'] = self.card['frameId']
        return {'decisions': [decision]}

    def recover(self, *responses):
        with patch('urllib.request.build_opener',
                side_effect=[self.f.opener(reply(result=row)) for row in responses]):
            return self.resolve()

    def resolve(self):
        return correction.resolve_target(self.flow, self.group, self.f.base[7],
            reservation_guard=lambda *args: self.fail('A paid video response must not trigger another MP4'))

    def no_http(self, *, success=True):
        with patch('urllib.request.build_opener', side_effect=AssertionError('No repeated HTTP permitted')):
            if success:
                return self.resolve()
            with self.assertRaises((RunnerError, ValueError)):
                self.resolve()

    def assert_preserved(self):
        self.assertEqual(self.ctx.checkpoints[self.key]['attempts'], self.old_attempts)
        for session, value in self.old_sessions.items():
            self.assertEqual(self.ctx.sessions[session], value)
        for key, value in self.preserved.items():
            self.assertEqual(self.ctx.checkpoints[key], value)
        self.assertEqual(self.flow.bodies, self.original_bodies)
        self.assertEqual(self.flow.sources, self.original_sources)
        self.assertEqual(self.flow.notes, self.original_notes)
        self.assertEqual(self.flow.body_records, self.original_records)
        self.assertFalse((self.flow.root / 'episodes' / '7.json').exists())

    def test_first_paid_reply_recovers_when_last_has_no_same_source_attachment(self):
        self.seed_paid_rejections()
        saved = self.recover(self.text(), self.revision())
        self.assertEqual(saved['status'], 'committed')
        self.assertEqual(saved['requestsUsed'], 2)
        self.assertEqual(saved['evidenceRepair']['originalAttemptNumber'], 1)
        self.assertEqual(saved['proof']['evidenceRevision']['originalProof'], self.originals[0])
        self.assertEqual(saved['proof']['decision'], self.revision()['decisions'][0])
        self.assertEqual(self.ctx.calls, 4)
        self.assertEqual([row[0] for row in self.reservations], ['name-text', 'revision'])
        self.assertTrue(self.flow.restore_session_valid(saved['proof']['sessionSummary'], saved['receipt'],
            saved['afterBody'], saved['proof']['runId']))
        self.assert_preserved()
        self.assertEqual(self.no_http(), saved)
        self.assertEqual(self.ctx.calls, 4)

    def test_fresh_bad_citation_uses_one_video_then_blind_image_and_revision(self):
        scoped, frames, _coverage = correction._evidence_frames(self.flow, self.group, 0)
        self.scene = next(frame for frame in frames if frame['episode'] == 7)
        self.card = next(frame for frame in frames if frame['episode'] == 1)
        self.wrong_card = next(frame for frame in frames if frame['episode'] == 9)
        decision = self.decision(scoped, 1)
        self.originals = [{'decision': decision}]
        video_reservations = []
        responses = [{'decisions': [decision]}, self.text(), self.revision()]
        with patch('urllib.request.build_opener',
                side_effect=[self.f.opener(reply(result=row)) for row in responses]):
            saved = correction.resolve_target(self.flow, self.group, self.f.base[7],
                reservation_guard=lambda *args: video_reservations.append(args))
        self.assertEqual(saved['status'], 'committed')
        self.assertEqual(saved['requestsUsed'], 1)
        self.assertEqual(len(video_reservations), 1)
        self.assertEqual(saved['evidenceRepair']['originalAttemptNumber'], 1)
        self.assertEqual(saved['proof']['evidenceRevision']['originalProof']['decision'], decision)
        self.assertEqual(saved['attempts'][0]['status'], 'rejected')
        self.assertEqual(self.ctx.calls, 3)
        self.assertEqual([row[0] for row in self.reservations], ['name-text', 'revision'])
        media = [[part['inlineData']['mimeType'] for part in payload['contents'][0]['parts']
            if 'inlineData' in part] for payload in self.f.requests]
        self.assertEqual(media[0].count('video/mp4'), 1)
        self.assertTrue(all(mime == 'image/png' for row in media[1:] for mime in row))
        self.assertTrue(self.flow.restore_session_valid(saved['proof']['sessionSummary'], saved['receipt'],
            saved['afterBody'], saved['proof']['runId']))
        self.assertEqual(self.flow.bodies, self.original_bodies)
        self.assertEqual(self.flow.sources, self.original_sources)
        self.assertEqual(self.flow.notes, self.original_notes)
        for key, value in self.preserved.items():
            self.assertEqual(self.ctx.checkpoints[key], value)
        self.assertEqual(self.no_http(), saved)
        self.assertEqual(self.ctx.calls, 3)

    def test_new_requests_are_one_blind_image_and_one_real_citation_reply(self):
        self.seed_paid_rejections()
        self.recover(self.text(), self.revision())
        for payload in self.f.requests[2:]:
            media = [part['inlineData']['mimeType'] for part in payload['contents'][0]['parts']
                if 'inlineData' in part]
            self.assertTrue(media)
            self.assertTrue(all(mime == 'image/png' for mime in media))
        blind = json.dumps(self.f.requests[2], ensure_ascii=False)
        self.assertNotIn('林小雨', blind)
        self.assertNotIn('赵思思', blind)
        self.assertNotIn('identity_material', blind)
        revision = json.dumps(self.f.requests[3], ensure_ascii=False)
        self.assertIn('evidenceRevisionBinding', revision)
        self.assertEqual(self.ctx.checkpoints[self.evidence_key]['requests'][-1]['kind'], 'revision')

    def fresh_non_citation_rejection(self, invalidate, *, malformed=False):
        replies = []
        for number in (0, 1):
            scoped, frames, _coverage = correction._evidence_frames(self.flow, self.group, number)
            self.scene = next(frame for frame in frames if frame['episode'] == 7)
            self.wrong_card = next(frame for frame in frames if frame['episode'] == 9)
            decision = self.decision(scoped, number + 1)
            if number == 0:
                invalidate(decision)
            else:
                decision['evidence'] = [{'frameId': self.scene['frameId'], 'quote': '合成完整场景'}]
                for row in decision['occurrences']:
                    row.update(canonicalName='赵思思', evidence=deepcopy(decision['evidence']))
            replies.append({'decisions': [decision]})
        video_reservations = []
        self.flow.identity_video_budget_reserve = lambda *args: self.fail('Non-citation rejection needs no image HTTP')
        with patch('urllib.request.build_opener',
                side_effect=[self.f.opener(reply(result=row)) for row in replies]):
            if malformed:
                with self.assertRaises(RunnerError) as error:
                    correction.resolve_target(self.flow, self.group, self.f.base[7],
                        reservation_guard=lambda *args: video_reservations.append(args))
                self.assertEqual(error.exception.code, 'INVALID_RESULT')
                self.assertEqual(self.ctx.calls, 1)
            saved = correction.resolve_target(self.flow, self.group, self.f.base[7],
                reservation_guard=lambda *args: video_reservations.append(args))
        self.assertEqual(saved['status'], 'committed')
        self.assertEqual(saved['requestsUsed'], 2)
        self.assertEqual(len(video_reservations), 2)
        self.assertEqual(self.ctx.calls, 2)
        self.assertNotIn('evidenceRepair', saved)
        self.assertNotIn('evidenceRevision', saved['proof'])
        self.assertEqual([row['status'] for row in saved['attempts']],
            ['failed' if malformed else 'rejected', 'accepted'])
        for payload in self.f.requests:
            media = [part['inlineData']['mimeType'] for part in payload['contents'][0]['parts'] if 'inlineData' in part]
            self.assertEqual(media.count('video/mp4'), 1)
        self.assertEqual(saved['afterBody'], self.f.base[7])
        self.assertEqual(self.flow.bodies, self.original_bodies)
        self.assertEqual(self.no_http(), saved)

    def test_fresh_malformed_first_reply_keeps_original_second_video_path(self):
        self.fresh_non_citation_rejection(lambda decision: decision.pop('reason'), malformed=True)

    def test_fresh_missing_target_scene_is_not_treated_as_citation_only(self):
        self.fresh_non_citation_rejection(lambda decision: decision['occurrences'][1].update(
            evidence=[{'frameId': self.wrong_card['frameId'], 'quote': '姓名字卡林小雨'}]))

    def test_later_paid_identity_disagreement_blocks_cherry_picking_earlier_reply(self):
        self.seed_paid_rejections(later_disagrees=True)
        self.no_http(success=False)
        self.assertEqual(self.ctx.calls, 2)
        self.assertEqual(self.reservations, [])
        self.assert_preserved()

    def test_no_same_source_original_attachment_is_not_repaired_by_new_pixels(self):
        self.seed_paid_rejections(first_has_card=False)
        self.no_http(success=False)
        self.assertEqual(self.ctx.calls, 2)
        self.assertEqual(self.reservations, [])
        self.assert_preserved()

    def assert_invalid_revision(self, change):
        self.seed_paid_rejections()
        revised = self.revision()
        change(revised['decisions'][0])
        with self.assertRaises((RunnerError, ValueError)):
            self.recover(self.text(), revised)
        self.assertEqual(self.ctx.calls, 4)
        self.assertEqual(sum(row[0] == 'revision' for row in self.reservations), 1)
        self.assert_preserved()
        self.no_http(success=False)
        self.assertEqual(self.ctx.calls, 4)

    def test_revision_cannot_change_the_frozen_canonical_name(self):
        def change(decision):
            next(row for row in decision['occurrences'] if row['canonicalName'] == '林小雨')['canonicalName'] = '赵思思'
        self.assert_invalid_revision(change)

    def test_revision_cannot_change_original_target_scene_quote(self):
        self.assert_invalid_revision(lambda decision: decision['occurrences'][0]['evidence'][0].update(
            quote='另一个合成动作'))

    def test_revision_cannot_remove_an_authorized_occurrence(self):
        self.assert_invalid_revision(lambda decision: decision['occurrences'].pop())

    def test_recovery_and_selected_first_attempt_survive_an_empty_predecessor(self):
        self.seed_paid_rejections()
        saved = self.recover(self.text(), self.revision())
        self.f.resume_through_empty_run()
        self.flow, self.ctx = self.f.flow, self.f.context
        self.configure_recovery()
        self.flow.identity_video_budget_reserve = lambda *args: self.fail('Frozen proof must not reserve again')
        self.assertEqual(self.no_http(), saved)
        self.assertEqual(self.ctx.calls, 0)
        self.assertEqual(self.flow.bodies, self.original_bodies)

    def test_rejected_first_reply_can_be_repaired_after_empty_predecessor(self):
        self.seed_paid_rejections()
        self.f.resume_through_empty_run()
        self.flow, self.ctx = self.f.flow, self.f.context
        self.configure_recovery()
        saved = self.recover(self.text(), self.revision())
        self.assertEqual(saved['evidenceRepair']['originalAttemptNumber'], 1)
        self.assertEqual(saved['proof']['evidenceRevision']['originalProof'], self.originals[0])
        self.assertEqual(saved['attempts'], self.old_attempts)
        self.assertEqual(self.ctx.calls, 2)
        self.assertEqual(self.flow.bodies, self.original_bodies)
        self.assertEqual(self.no_http(), saved)

    def test_exhausted_shared_revision_budget_never_sends_new_video_or_revision(self):
        self.seed_paid_rejections()
        self.revision_allowance = 0
        with self.assertRaises(RunnerError):
            self.recover(self.text())
        self.assertEqual(self.ctx.calls, 3)
        self.assertEqual([row[0] for row in self.reservations], ['name-text'])
        self.assert_preserved()

    def test_unknown_reserved_blind_call_cannot_be_resent_on_resume(self):
        self.seed_paid_rejections()
        with patch.object(self.flow, '_ask_native', side_effect=RuntimeError('synthetic crash before image HTTP')):
            with self.assertRaises(RuntimeError):
                self.resolve()
        self.assertEqual(self.ctx.calls, 2)
        self.assertEqual(self.ctx.checkpoints[self.evidence_key]['requests'][0]['status'], 'reserved')
        self.no_http(success=False)
        self.assertEqual(self.ctx.calls, 2)

    def test_tampering_first_request_binding_blocks_citation_recovery(self):
        self.seed_paid_rejections()
        self.ctx.checkpoints[self.key]['attempts'][0]['requestPrompt'] += ' altered'
        self.no_http(success=False)
        self.assertEqual(self.ctx.calls, 2)
        self.assertEqual(self.reservations, [])


if __name__ == '__main__':
    unittest.main()
