"""Kept target-scene subtitles remain text claims, never rename authority."""
from copy import deepcopy
from pathlib import Path
import os
import sys
import unittest

RUNTIME = Path(os.environ.get('OUTLINE_IDENTITY_RUNTIME') or
    os.environ.get('OUTLINE_GEMINI_WRITER_RUNTIME') or Path(__file__).resolve().parents[1] / 'candidate')
sys.path.insert(0, str(RUNTIME))
import desktop_identity_conflicts as identity
import desktop_identity_name_evidence as names


def fixture(count=1):
    frames = [
        {'frameId': 'target', 'episode': 69, 'timeSeconds': 10.2,
         'videoSha256': 'a' * 64, 'sha256': 'b' * 64, 'path': '/example/target.png'},
        {'frameId': 'target-neighbor', 'episode': 69, 'timeSeconds': 10.7,
         'videoSha256': 'a' * 64, 'sha256': 'c' * 64, 'path': '/example/neighbor.png'},
        {'frameId': 'source', 'episode': 6, 'timeSeconds': 17.,
         'videoSha256': 'd' * 64, 'sha256': 'e' * 64, 'path': '/example/source.png'},
    ]
    evidence = {'frameId': 'target', 'quote': '林舟啊'}
    group = {'id': 'group', 'recoveryProtocol': 'identity-unresolved-video-v1',
        'targetEpisode': 69, 'variants': ['林舟'],
        'allowedFrameIds': [f['frameId'] for f in frames],
        'candidateSourcePersons': [{'episode': 6, 'person': {'name': '林舟'}},
            {'episode': 6, 'person': {'name': '沈诚'}}],
        'sourcePersons': [{'episode': 6, 'person': {'name': '林舟'}},
            {'episode': 6, 'person': {'name': '沈诚'}}],
        'occurrences': [{'occurrenceId': f'o{n+1}', 'episode': 69, 'field': 'summary',
            'variant': '林舟', 'start': n * 2, 'end': n * 2 + 2, 'before': '林舟'} for n in range(count)]}
    decision = {'groupId': 'group', 'resolution': 'contextual_people', 'canonicalName': '',
        'reason': '完整目标视频保留每处原名。', 'evidence': [deepcopy(evidence)],
        'occurrences': [{'occurrenceId': f'o{n+1}', 'canonicalName': '林舟',
            'evidence': [deepcopy(evidence)]} for n in range(count)]}
    return decision, group, frames


def transcription(frame, text):
    return {'kind': 'identity_name_text', 'frameKey': names.frame_key(frame),
        'imageSha256': frame['sha256'], 'visibleTexts': [text], 'uncertain': False}


class UnchangedTargetSubtitleTests(unittest.TestCase):
    def test_complete_kept_decision_with_repeated_global_quote_is_deduplicated(self):
        decision, group, frames = fixture(18)
        before = deepcopy((decision, group, frames))
        plan = names.name_evidence_plan(decision, group, frames)
        self.assertEqual(plan['claims'], [{'name': '林舟', 'originalFrameId': 'target',
            'candidateFrameIds': ['target']}])
        self.assertEqual(plan['frames'], [frames[0]])
        self.assertEqual((decision, group, frames), before)

    def test_each_body_field_is_allowed_but_notes_are_not(self):
        for field in identity.BODY_FIELDS:
            decision, group, frames = fixture()
            group['occurrences'][0]['field'] = field
            self.assertEqual(len(names.name_evidence_plan(decision, group, frames)['claims']), 1)
        decision, group, frames = fixture()
        group['occurrences'][0]['field'] = 'notes.0'
        with self.assertRaises(names.InvalidNameEvidence):
            names.name_evidence_plan(decision, group, frames)

    def test_scene_name_still_requires_original_pixel_blind_transcription(self):
        decision, group, frames = fixture()
        with self.assertRaises(names.InvalidNameEvidence):
            names.validate_evidence_only_revision(decision, decision, group, frames, {})
        raw = transcription(frames[0], '林舟啊')
        self.assertEqual(names.validate_evidence_only_revision(decision, decision, group,
            frames, {names.frame_key(frames[0]): raw}), decision)

    def test_neighbor_text_does_not_prove_original_scene_quote(self):
        decision, group, frames = fixture()
        raw = transcription(frames[1], '林舟啊')
        with self.assertRaises(names.InvalidNameEvidence):
            names.validate_evidence_only_revision(decision, decision, group, frames,
                {names.frame_key(frames[1]): raw})

    def test_wrong_text_or_wrong_image_cannot_pass(self):
        decision, group, frames = fixture()
        for raw in [transcription(frames[0], '林远啊'),
                    {**transcription(frames[0], '林舟啊'), 'imageSha256': 'f' * 64}]:
            with self.assertRaises(names.InvalidNameEvidence):
                names.validate_evidence_only_revision(decision, decision, group, frames,
                    {names.frame_key(frames[0]): raw})

    def test_old_protocols_remain_strict(self):
        for protocol in [None, 'identity-correction-video-v1', 'other']:
            decision, group, frames = fixture()
            group['recoveryProtocol'] = protocol
            with self.assertRaises(names.InvalidNameEvidence):
                names.name_evidence_plan(decision, group, frames)

    def test_top_level_only_quote_does_not_gain_an_exception(self):
        decision, group, frames = fixture()
        decision['occurrences'][0]['evidence'] = [{'frameId': 'target', 'quote': '青年转身'}]
        with self.assertRaises(names.InvalidNameEvidence):
            names.name_evidence_plan(decision, group, frames)

    def test_top_level_quote_must_exactly_match_a_kept_occurrence(self):
        decision, group, frames = fixture()
        decision['evidence'][0]['quote'] = '林舟'
        with self.assertRaises(names.InvalidNameEvidence):
            names.name_evidence_plan(decision, group, frames)

    def test_nonempty_global_canonical_does_not_gain_an_exception(self):
        decision, group, frames = fixture()
        decision['canonicalName'] = '林舟'
        with self.assertRaises(names.InvalidNameEvidence):
            names.name_evidence_plan(decision, group, frames)

    def test_actual_rename_cannot_reuse_same_target_quote(self):
        decision, group, frames = fixture()
        group['occurrences'][0]['variant'] = '沈诚'
        with self.assertRaises(names.InvalidNameEvidence):
            names.name_evidence_plan(decision, group, frames)
        with self.assertRaises(identity.InvalidResolution):
            identity._scoped_plan(decision, group, frames)

    def test_kept_occurrence_cannot_excuse_later_rename_with_same_quote(self):
        decision, group, frames = fixture(2)
        group['occurrences'][1]['variant'] = '沈诚'
        # Group evidence and o1 are accepted first; o2 must still be checked.
        with self.assertRaises(names.InvalidNameEvidence):
            names.name_evidence_plan(decision, group, frames)
        with self.assertRaises(identity.InvalidResolution):
            identity._scoped_plan(decision, group, frames)

    def test_different_name_inside_scene_quote_is_not_authorized(self):
        decision, group, frames = fixture()
        group['variants'].append('沈诚')
        for item in decision['evidence'] + decision['occurrences'][0]['evidence']:
            item['quote'] = '林舟问沈诚'
        with self.assertRaises(names.InvalidNameEvidence):
            names.name_evidence_plan(decision, group, frames)

    def test_other_episode_cannot_supply_the_target_scene(self):
        decision, group, frames = fixture()
        frames[0]['episode'] = 68
        with self.assertRaises(names.InvalidNameEvidence):
            names.name_evidence_plan(decision, group, frames)

    def test_occurrence_from_other_episode_cannot_use_target_scene(self):
        decision, group, frames = fixture()
        group['occurrences'][0]['episode'] = 68
        with self.assertRaises(names.InvalidNameEvidence):
            names.name_evidence_plan(decision, group, frames)

    def test_missing_or_duplicate_occurrence_id_does_not_gain_exception(self):
        for duplicate in [False, True]:
            decision, group, frames = fixture()
            group['occurrences'] = group['occurrences'] * 2 if duplicate else []
            with self.assertRaises(names.InvalidNameEvidence):
                names.name_evidence_plan(decision, group, frames)

    def test_unattached_image_remains_rejected(self):
        decision, group, frames = fixture()
        group['allowedFrameIds'].remove('target')
        with self.assertRaises(names.InvalidNameEvidence):
            names.name_evidence_plan(decision, group, frames)

    def test_group_name_claim_is_not_an_unchanged_occurrence(self):
        decision, group, frames = fixture()
        decision['nameClaims'] = [{'variant': '林舟', 'evidence': deepcopy(decision['evidence'])}]
        with self.assertRaises(names.InvalidNameEvidence):
            names.name_evidence_plan(decision, group, frames)

    def test_source_name_card_for_real_rename_remains_available_and_required(self):
        decision, group, frames = fixture()
        group['occurrences'][0]['variant'] = '沈诚'
        decision['evidence'] = [{'frameId': 'source', 'quote': '林舟'}]
        decision['occurrences'][0]['evidence'] = deepcopy(decision['evidence']) + [
            {'frameId': 'target', 'quote': '青年转身'}]
        self.assertEqual(names.name_evidence_plan(decision, group, frames)['claims'],
            [{'name': '林舟', 'originalFrameId': 'source', 'candidateFrameIds': ['source']}])
        identity._scoped_plan(decision, group, frames)


if __name__ == '__main__':
    unittest.main()
