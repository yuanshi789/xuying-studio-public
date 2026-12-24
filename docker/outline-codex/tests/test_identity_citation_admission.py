"""Synthetic admission boundaries; no model, transport or real story material."""
from copy import deepcopy
import os
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, os.environ.get('OUTLINE_GEMINI_WRITER_RUNTIME', str(ROOT / 'candidate')))
import desktop_identity_citation_recovery as recovery
import desktop_identity_conflicts as identity
import desktop_identity_name_evidence as names


class CitationAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.body = {'kind': 'episode_body', 'episode': 7, 'summary': '赵思思静坐。赵思思离开。',
            'synopsis': '合成剧情', 'content': '合成正文', 'notes': ['合成旧备注']}
        text = self.body['summary']
        occurrences = [{'episode': 7, 'field': 'summary', 'variant': '赵思思',
            'start': start, 'end': start + 3, 'before': identity._context(text, start, start + 3),
            'occurrenceId': f'o{number}'} for number, start in enumerate((0, 6), 1)]
        self.frames = [{'frameId': key, 'episode': episode, 'timeSeconds': second,
            'videoSha256': str(episode) * 64, 'sha256': str(episode) * 64,
            'path': f'/synthetic/{key}.png'} for key, episode, second in
            [('scene', 7, 5.), ('wrong', 9, 2.), ('card', 1, 1.)]]
        self.group = {'id': 'synthetic-admission-7', 'recoveryProtocol': 'identity-unresolved-video-v1',
            'targetEpisode': 7, 'requiresTargetVideo': True, 'requiredResolution': 'contextual_people',
            'variants': ['赵思思'], 'occurrences': occurrences,
            'sourcePersons': [{'episode': 7, 'person': {'name': '赵思思'}}],
            'witnessSourcePersons': [{'episode': 1, 'person': {'name': '林小雨'}},
                {'episode': 9, 'person': {'name': '陈若兰'}}],
            'allowedFrameIds': ['scene', 'wrong', 'card']}
        self.group['candidateSourcePersons'] = deepcopy(self.group['sourcePersons']
            + self.group['witnessSourcePersons'])
        self.scene = {'frameId': 'scene', 'quote': '合成人物静坐'}
        wrong = {'frameId': 'wrong', 'quote': '姓名字卡林小雨'}
        self.decision = {'groupId': self.group['id'], 'resolution': 'contextual_people',
            'canonicalName': '', 'reason': '合成独立判断', 'evidence': [deepcopy(self.scene), deepcopy(wrong)],
            'occurrences': [{'occurrenceId': 'o1', 'canonicalName': '赵思思', 'evidence': [deepcopy(self.scene)]},
                {'occurrenceId': 'o2', 'canonicalName': '林小雨', 'evidence': [deepcopy(self.scene), wrong]}]}

    def candidate(self):
        return recovery.validate_candidate(self.decision, self.group, self.frames, self.body)

    def rejected(self):
        with self.assertRaises(ValueError):
            self.candidate()

    def revised(self):
        result = deepcopy(self.decision)
        for row in [result, *result['occurrences']]:
            for item in row['evidence']:
                if item['frameId'] == 'wrong':
                    item['frameId'] = 'card'
        return result

    def test_wrong_citation_is_candidate_only_and_default_strict_stays_closed(self):
        original = deepcopy((self.decision, self.group, self.frames, self.body))
        with self.assertRaisesRegex(ValueError, '同来源'):
            identity.validate_scoped_group(self.decision, self.group, {7: self.body}, self.frames)
        self.assertIsNone(self.candidate())
        plan = recovery.evidence_plan(self.decision, self.group, self.frames)
        self.assertEqual(plan['protocol'], names.PROTOCOL)
        self.assertEqual(plan['claims'], [{'name': '林小雨', 'originalFrameId': 'card',
            'candidateFrameIds': ['card']}])
        self.assertEqual([frame['frameId'] for frame in plan['frames']], ['card'])
        _plans, candidate = identity._scoped_plan(self.decision, self.group, self.frames, citation_recovery=True)
        self.assertEqual(candidate, {'id': self.group['id'], 'citationRecoveryCandidate': True,
            'programCertifiedFactualAccuracy': False})
        self.assertEqual((self.decision, self.group, self.frames, self.body), original)

    def test_missing_name_quote_still_requires_attached_same_source_pixels(self):
        self.decision['evidence'] = [deepcopy(self.scene)]
        self.decision['occurrences'][1]['evidence'] = [deepcopy(self.scene)]
        self.assertIsNone(self.candidate())
        self.frames.pop()
        self.rejected()

    def test_legacy_protocol_and_other_resolution_cannot_enter(self):
        for key, value in [('recoveryProtocol', 'identity-correction-video-v1'),
                ('requiresTargetVideo', False), ('targetEpisode', 8)]:
            with self.subTest(key=key):
                saved = self.group[key]
                self.group[key] = value
                self.rejected()
                self.group[key] = saved
        self.decision.update(resolution='same_person', canonicalName='林小雨', occurrences=[])
        self.rejected()

    def test_each_kept_or_renamed_position_requires_its_target_scene(self):
        for index in range(2):
            with self.subTest(index=index):
                old = self.decision['occurrences'][index]['evidence']
                self.decision['occurrences'][index]['evidence'] = [{'frameId': 'card', 'quote': '林小雨'}]
                self.rejected()
                self.decision['occurrences'][index]['evidence'] = old

    def test_no_missing_duplicate_or_nonbody_positions(self):
        old = deepcopy(self.decision['occurrences'])
        self.decision['occurrences'].pop()
        self.rejected()
        self.decision['occurrences'] = old + [deepcopy(old[0])]
        self.rejected()
        self.decision['occurrences'] = old
        self.group['occurrences'][0]['field'] = 'notes.0'
        self.rejected()

    def test_original_span_context_and_target_episode_are_immutable(self):
        for field, value in [('before', '另一个上下文'), ('start', 1), ('episode', 8)]:
            with self.subTest(field=field):
                old = self.group['occurrences'][0][field]
                self.group['occurrences'][0][field] = value
                self.rejected()
                self.group['occurrences'][0][field] = old
        self.body['episode'] = 8
        self.rejected()

    def test_overlapping_original_spans_are_rejected(self):
        self.group['occurrences'][1] = {**deepcopy(self.group['occurrences'][0]), 'occurrenceId': 'o2'}
        self.rejected()

    def test_allowed_frame_and_original_source_scope_cannot_expand(self):
        self.group['allowedFrameIds'].remove('card')
        self.rejected()
        self.group['allowedFrameIds'].append('card')
        self.group['witnessSourcePersons'] = [self.group['witnessSourcePersons'][1]]
        self.rejected()

    def test_unknown_canonical_and_extra_decision_fields_are_rejected(self):
        self.decision['occurrences'][1]['canonicalName'] = '张青云'
        self.rejected()
        self.decision['occurrences'][1]['canonicalName'] = '林小雨'
        self.decision['extra'] = True
        self.rejected()

    def test_nonrename_wrong_source_quote_cannot_use_repair_exception(self):
        self.decision['occurrences'][0]['evidence'].append({'frameId': 'wrong', 'quote': '赵思思'})
        self.rejected()

    def test_name_source_pixels_require_valid_hash_and_time(self):
        for key, value in [('sha256', 'invalid'), ('timeSeconds', float('nan'))]:
            with self.subTest(key=key):
                saved = self.frames[2][key]
                self.frames[2][key] = value
                self.rejected()
                self.frames[2][key] = saved

    def test_semantic_projection_ignores_reason_evidence_order_but_not_identity(self):
        revised = self.revised()
        revised['reason'] = '不同轮次的合成理由'
        revised['occurrences'].reverse()
        self.assertEqual(recovery.semantic_projection(self.decision), recovery.semantic_projection(revised))
        revised['occurrences'][0]['canonicalName'] = '赵思思'
        self.assertNotEqual(recovery.semantic_projection(self.decision), recovery.semantic_projection(revised))

    def test_target_scene_quotes_with_names_and_top_level_are_locked(self):
        subtitle = {'frameId': 'scene', 'quote': '电话字幕赵思思'}
        self.decision['evidence'].append(deepcopy(subtitle))
        self.decision['occurrences'][0]['evidence'].append(deepcopy(subtitle))
        revised = self.revised()
        self.assertIsNone(recovery.validate_target_scene_preservation(
            self.decision, revised, self.group, self.frames))
        for index in range(3):
            changed = deepcopy(revised)
            scope = [changed, *changed['occurrences']][index]
            scope['evidence'][0]['quote'] = '另一个场景'
            with self.subTest(index=index), self.assertRaises(ValueError):
                recovery.validate_target_scene_preservation(self.decision, changed, self.group, self.frames)
        revised['evidence'].remove(subtitle)
        with self.assertRaises(ValueError):
            recovery.validate_target_scene_preservation(self.decision, revised, self.group, self.frames)


if __name__ == '__main__':
    unittest.main()
