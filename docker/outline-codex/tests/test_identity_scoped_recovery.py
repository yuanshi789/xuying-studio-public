"""Synthetic controls for source-bound occurrence-level identity changes.

No production names, plots, or model calls are used here.
"""
from copy import deepcopy
import os
from pathlib import Path
import sys
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, os.environ.get('OUTLINE_IDENTITY_RUNTIME', str(Path(__file__).resolve().parents[1])))
import desktop_identity_conflicts as identity


def person(name):
    return {'name': name, 'description': '合成来源人物', 'nameEvidence': '00:01 字卡“' + name + '”'}


def fixture():
    sources = {1: {'persons': [person('林小生'), person('林晓生'), person('李长川')]}}
    bodies = {1: {'kind': 'episode_body', 'episode': 1,
        'summary': '父亲林小生牵着儿子林晓生，父亲林小生关门。',
        'synopsis': '', 'content': '', 'notes': ['历史误写“林小生”应作为引述保留。']},
        2: {'kind': 'episode_body', 'episode': 2,
            'summary': '另一集保留原文。', 'synopsis': '', 'content': '', 'notes': []}}
    frames = [{'frameId': 'father-card', 'episode': 1}, {'frameId': 'son-card', 'episode': 1},
        {'frameId': 'foreign-card', 'episode': 9}]
    groups = identity.scoped_groups(identity.discover_conflicts(sources, bodies), sources, frames)
    group = next(group for group in groups if '林小生' in group['variants'])
    decision = {'groupId': group['id'], 'resolution': 'contextual_people', 'canonicalName': '',
        'evidence': [{'frameId': 'father-card', 'quote': '李长川'}],
        'reason': '合成模型判断：同一误写在父亲和儿子语境有不同归属。',
        'occurrences': []}
    for row in group['occurrences']:
        if row['field'] not in identity.BODY_FIELDS:
            continue
        father = row['variant'] == '林小生'
        decision['occurrences'].append({'occurrenceId': row['occurrenceId'],
            'canonicalName': '李长川' if father else '林晓生',
            'evidence': [{'frameId': 'father-card' if father else 'son-card',
                'quote': '李长川' if father else '林晓生'}]})
    return sources, bodies, frames, group, decision


class ScopedIdentityControls(unittest.TestCase):
    def setUp(self):
        self.sources, self.bodies, self.frames, self.group, self.decision = fixture()

    def check(self, value=None, group=None, frames=None):
        return identity.validate_scoped_group(value or self.decision, group or self.group,
            self.bodies, self.frames if frames is None else frames)

    def test_contextual_source_name_outside_typo_group_changes_only_exact_occurrences(self):
        before = deepcopy(self.bodies)
        self.assertNotIn('李长川', self.group['variants'])
        result = self.check()
        self.assertEqual(result['bodies'][1]['summary'], '父亲李长川牵着儿子林晓生，父亲李长川关门。')
        self.assertEqual(result['bodies'][1]['notes'], before[1]['notes'])
        self.assertEqual(result['bodies'][2], before[2])
        self.assertEqual(self.bodies, before)
        self.assertEqual(result['changedEpisodes'], [1])
        self.assertEqual(len(result['patches']), 2)
        self.assertTrue(all(item['before'] == '林小生' and item['after'] == '李长川' for item in result['patches']))
        self.assertFalse(result['resolvedGroups'][0]['programCertifiedFactualAccuracy'])

    def test_same_spelling_can_map_to_distinct_people_at_distinct_positions(self):
        value = deepcopy(self.decision)
        value['occurrences'][-1] = {**value['occurrences'][-1], 'canonicalName': '林晓生',
            'evidence': [{'frameId': 'son-card', 'quote': '林晓生'}]}
        result = self.check(value)
        self.assertEqual(result['bodies'][1]['summary'], '父亲李长川牵着儿子林晓生，父亲林晓生关门。')

    def test_unobserved_canonical_name_rejected_even_when_quote_claims_it(self):
        value = deepcopy(self.decision)
        value['occurrences'][0]['canonicalName'] = '张虚构'
        value['occurrences'][0]['evidence'][0]['quote'] = '张虚构'
        with self.assertRaises(identity.InvalidResolution): self.check(value)

    def test_body_only_canonical_cannot_be_promoted_to_source_candidate(self):
        value = deepcopy(self.decision)
        value['occurrences'][0]['canonicalName'] = '王来宾'
        value['occurrences'][0]['evidence'][0]['quote'] = '王来宾'
        self.bodies[1]['notes'].append('王来宾已核准')  # An untrusted note is not source evidence.
        with self.assertRaises(identity.InvalidResolution): self.check(value)

    def test_external_episode_candidate_is_not_authorized(self):
        group = deepcopy(self.group)
        group['candidateSourcePersons'].append({'episode': 9, 'person': person('张海外')})
        value = deepcopy(self.decision)
        value['occurrences'][0]['canonicalName'] = '张海外'
        value['occurrences'][0]['evidence'] = [{'frameId': 'foreign-card', 'quote': '张海外'}]
        with self.assertRaises(identity.InvalidResolution): self.check(value, group)

    def test_foreign_frame_still_rejected_if_allowed_ids_are_tampered(self):
        group = deepcopy(self.group)
        group['allowedFrameIds'].append('foreign-card')
        value = deepcopy(self.decision)
        value['evidence'] = [{'frameId': 'foreign-card', 'quote': '李长川'}]
        with self.assertRaises(identity.InvalidResolution): self.check(value, group)

    def test_frame_must_be_actually_provided_and_allowed(self):
        for name in ('missing-card', 'foreign-card'):
            with self.subTest(frame=name):
                value = deepcopy(self.decision)
                value['occurrences'][0]['evidence'][0]['frameId'] = name
                with self.assertRaises(identity.InvalidResolution): self.check(value)

    def test_canonical_requires_name_in_source_frame_quote(self):
        value = deepcopy(self.decision)
        value['occurrences'][0]['evidence'][0]['quote'] = '两个人站在门口'
        with self.assertRaises(identity.InvalidResolution): self.check(value)

    def test_duplicate_missing_and_unknown_occurrence_ids_rejected(self):
        for mode in ('duplicate', 'missing', 'unknown'):
            value = deepcopy(self.decision)
            if mode == 'duplicate': value['occurrences'].append(deepcopy(value['occurrences'][0]))
            elif mode == 'missing': value['occurrences'].pop()
            else: value['occurrences'][0]['occurrenceId'] = 'someone-elses-position'
            with self.subTest(mode=mode), self.assertRaises(identity.InvalidResolution): self.check(value)

    def test_model_cannot_add_free_text_patch_or_expand_name_span(self):
        value = deepcopy(self.decision)
        value['occurrences'][0]['after'] = '李长川殴打儿子'  # Not in the protocol.
        with self.assertRaises(identity.InvalidResolution): self.check(value)
        group = deepcopy(self.group)
        next(item for item in group['occurrences'] if item['field'] == 'summary')['start'] = 0
        with self.assertRaises(identity.InvalidResolution): self.check(group=group)

    def test_noncontextual_decision_cannot_smuggle_occurrence_changes(self):
        for mode in ('accepted_aliases', 'distinct_people', 'unresolved'):
            value = deepcopy(self.decision)
            value['resolution'] = mode
            with self.subTest(mode=mode), self.assertRaises(identity.InvalidResolution): self.check(value)

    def test_no_change_decisions_preserve_bodies(self):
        for mode in ('accepted_aliases', 'distinct_people'):
            value = deepcopy(self.decision)
            value.update(resolution=mode, occurrences=[])
            value['nameClaims'] = [{'variant': variant,
                'evidence': [{'frameId': 'father-card', 'quote': variant}]}
                for variant in self.group['variants']]
            with self.subTest(mode=mode):
                result = self.check(value)
                self.assertEqual(result['bodies'], self.bodies)
                self.assertEqual(result['changedEpisodes'], [])

    def test_unresolved_has_no_completion_and_no_patch(self):
        value = deepcopy(self.decision)
        value.update(resolution='unresolved', occurrences=[], evidence=[])
        result = self.check(value)
        self.assertEqual(result['unresolvedGroupIds'], [self.group['id']])
        self.assertEqual(result['bodies'], self.bodies)

    def test_replay_reconstructs_exact_body_and_preserves_notes(self):
        proof = {'group': self.group, 'decision': self.decision, 'frames': self.frames}
        replay = identity.replay_scoped_body(self.bodies[1], [proof])
        self.assertEqual(replay, self.check()['bodies'][1])
        self.assertEqual(replay['notes'], self.bodies[1]['notes'])

    def test_merge_rejects_overlap_across_two_proofs(self):
        result = self.check()
        with self.assertRaises(identity.InvalidResolution):
            identity.merge_scoped_resolutions(self.bodies, [result, result])

    def test_group_id_mismatch_rejected(self):
        value = deepcopy(self.decision)
        value['groupId'] = 'different-group'
        with self.assertRaises(identity.InvalidResolution): self.check(value)


if __name__ == '__main__':
    unittest.main()

