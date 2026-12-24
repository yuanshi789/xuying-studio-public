"""A no-change verdict must prove every spelling it leaves in the body.

All names, locations and scenes are synthetic; no production identity is
encoded here. A nonempty image quote alone must never certify a spelling.
"""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.dont_write_bytecode = True
sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import desktop_identity_conflicts as identity
from desktop_agent_workflow import DesktopWorkflow
from test_identity_scoped_recovery import fixture


class ExactNameClaimControls(unittest.TestCase):
    def setUp(self):
        self.sources, self.bodies, self.frames, self.group, _ = fixture()
        self.decision = {'groupId': self.group['id'], 'resolution': 'distinct_people',
            'canonicalName': '', 'evidence': [{'frameId': 'father-card', 'quote': '二人正在争执'}],
            'reason': '合成模型声称是不同人物，逐名拼写还需原片证明。', 'occurrences': [],
            'nameClaims': [{'variant': name, 'evidence': [{'frameId': 'father-card',
                'quote': '原片字幕写着' + name}]} for name in self.group['variants']]}

    def check(self, decision=None, group=None, frames=None):
        return identity.validate_scoped_group(decision or self.decision, group or self.group,
            self.bodies, self.frames if frames is None else frames)

    def test_no_change_requires_each_distinct_spelling_supported_by_name_quote(self):
        for mode in ('distinct_people', 'accepted_aliases'):
            value = deepcopy(self.decision)
            value['resolution'] = mode
            with self.subTest(mode=mode):
                result = self.check(value)
                self.assertEqual(result['bodies'], self.bodies)
                self.assertEqual(result['unresolvedGroupIds'], [])
                self.assertEqual(result['changedEpisodes'], [])

    def test_unrelated_scene_quote_cannot_freeze_names_as_distinct_or_aliases(self):
        for mode in ('distinct_people', 'accepted_aliases'):
            value = deepcopy(self.decision)
            value['resolution'] = mode
            value.pop('nameClaims')
            with self.subTest(mode=mode), self.assertRaises(identity.InvalidResolution):
                self.check(value)

    def test_different_observed_name_does_not_prove_candidate_spelling(self):
        value = deepcopy(self.decision)
        value['nameClaims'][0]['evidence'][0]['quote'] = '李长川'
        with self.assertRaises(identity.InvalidResolution): self.check(value)

    def test_gender_relationship_and_generic_title_cannot_prove_spelling(self):
        for quote in ('他是她的父亲', '男子女子分别坐着', '哎林少', '谢谢林先生', '剧情无不良导向'):
            value = deepcopy(self.decision)
            value['nameClaims'][0]['evidence'][0]['quote'] = quote
            with self.subTest(quote=quote), self.assertRaises(identity.InvalidResolution):
                self.check(value)

    def test_missing_duplicate_unknown_or_empty_claims_cannot_freeze_group(self):
        for mutation in ('missing', 'duplicate', 'unknown', 'empty', 'no_evidence'):
            value = deepcopy(self.decision)
            if mutation == 'missing': value['nameClaims'].pop()
            elif mutation == 'duplicate': value['nameClaims'].append(deepcopy(value['nameClaims'][0]))
            elif mutation == 'unknown': value['nameClaims'][0]['variant'] = '张虚构'
            elif mutation == 'empty': value['nameClaims'] = []
            else: value['nameClaims'][0]['evidence'] = []
            with self.subTest(mutation=mutation), self.assertRaises(identity.InvalidResolution):
                self.check(value)

    def test_claim_frame_must_be_supplied_and_allowed_for_this_group(self):
        for frame_id in ('foreign-card', 'not-supplied'):
            value = deepcopy(self.decision)
            value['nameClaims'][0]['evidence'][0]['frameId'] = frame_id
            with self.subTest(frame_id=frame_id), self.assertRaises(identity.InvalidResolution):
                self.check(value)

    def test_allowed_id_cannot_launder_frame_from_unrelated_episode(self):
        group = deepcopy(self.group)
        group['allowedFrameIds'].append('foreign-card')
        value = deepcopy(self.decision)
        value['nameClaims'][0]['evidence'][0]['frameId'] = 'foreign-card'
        with self.assertRaises(identity.InvalidResolution): self.check(value, group=group)

    def test_failed_name_claims_leave_every_body_byte_unchanged(self):
        before = deepcopy(self.bodies)
        value = deepcopy(self.decision)
        value['nameClaims'][0]['evidence'][0]['quote'] = '楼下的人'
        with self.assertRaises(identity.InvalidResolution): self.check(value)
        self.assertEqual(self.bodies, before)

    def test_contextual_result_still_only_edits_program_owned_name_spans(self):
        _, _, _, _, decision = fixture()
        result = self.check(decision)
        self.assertEqual(result['bodies'][1]['summary'], '父亲李长川牵着儿子林晓生，父亲李长川关门。')
        self.assertEqual(result['bodies'][1]['notes'], self.bodies[1]['notes'])

    def test_unresolved_with_empty_evidence_stays_explicit_failure(self):
        value = deepcopy(self.decision)
        value.update(resolution='unresolved', nameClaims=[], evidence=[])
        result = self.check(value)
        self.assertEqual(result['unresolvedGroupIds'], [self.group['id']])
        self.assertEqual(result['changedEpisodes'], [])
        self.assertEqual(result['bodies'], self.bodies)


class WitnessNavigationControls(unittest.TestCase):
    def setUp(self):
        self.flow = object.__new__(DesktopWorkflow)
        self.flow.videos = {episode: {'durationSeconds': 60.0} for episode in range(1, 5)}
        self.flow.sources = {
            1: {'persons': [{'name': '林小生', 'description': '男子，短发',
                'nameEvidence': '00:03-00:05 字卡“林小生”'}]},
            2: {'persons': [{'name': '林晓生', 'description': '年轻男子，短发',
                'nameEvidence': '00:08-00:10 字卡“林晓生”'}]},
            3: {'persons': [
                {'name': '男子', 'description': '男子', 'nameEvidence': '00:02 字幕男子'},
                {'name': '顾家管事', 'description': '管事', 'nameEvidence': '00:04 字幕顾家管事'},
                {'name': '林秋', 'description': '女子，长发', 'nameEvidence': '00:12 字卡“林秋”'},
            ]},
            4: {'persons': [{'name': '张海外', 'description': '老人',
                'nameEvidence': '00:20 字卡“张海外”'}]},
        }
        self.group = {'id': 'g', 'variants': ['林小生', '林晓生'],
            'sourcePersons': [{'episode': 1, 'person': self.flow.sources[1]['persons'][0]},
                {'episode': 2, 'person': self.flow.sources[2]['persons'][0]}],
            'occurrences': [{'episode': 1, 'field': 'summary', 'variant': '林小生',
                'start': 0, 'end': 3, 'before': '林小生'},
                {'episode': 2, 'field': 'summary', 'variant': '林晓生',
                'start': 0, 'end': 3, 'before': '林晓生'}]}

    def test_witness_candidates_are_source_observations_with_real_locations(self):
        result = self.flow.identity_witness_candidates([self.group])[0]
        self.assertTrue(result['witnessSourcePersons'])
        self.assertTrue(all(row['witness'] for row in result['witnessSourcePersons']))
        self.assertTrue(all(row['episode'] not in {1, 2} for row in result['witnessSourcePersons']))
        # A role-like source observation must not be used as a season witness.
        # Keep this assertion until the production generic-role filter is
        # tightened; it is intentionally a red test against the current leak.
        self.assertTrue(all(row['person']['name'] not in {'男子', '顾家管事'}
            for row in result['witnessSourcePersons']))
        self.assertTrue(all(0 <= row['witnessTimeSeconds'] < 60 for row in result['witnessSourcePersons']))

    def test_witness_navigation_does_not_promote_candidate_to_identity(self):
        result = self.flow.identity_witness_candidates([self.group])[0]
        self.assertNotIn('canonicalName', result['witnessSourcePersons'][0])
        self.assertNotIn(result['witnessSourcePersons'][0]['person']['name'], self.group['variants'])

    def test_witness_selection_is_bounded_and_deterministic(self):
        first = self.flow.identity_witness_candidates([self.group])[0]
        second = self.flow.identity_witness_candidates([self.group])[0]
        self.assertEqual(first['witnessSourcePersons'], second['witnessSourcePersons'])
        self.assertLessEqual(len(first['witnessSourcePersons']), 4)

    def test_witness_episode_does_not_authorize_its_entire_cast(self):
        selected = deepcopy(self.flow.sources[3]['persons'][2])
        group = {**deepcopy(self.group), 'witnessSourcePersons': [
            {'episode': 3, 'person': selected, 'witness': True, 'sourcePersonIndex': 2,
                'selectionReason': '合成只读候选', 'witnessTimeSeconds': 12.0}],
            'witnessEpisodes': [3]}
        self.flow.sources[3]['persons'].append({'name': '吴未选', 'description': '未选见证',
            'nameEvidence': '00:30 字卡“吴未选”'})
        frames = [{'frameId': 'w', 'episode': 3, 'conflictGroupIds': ['g']}]
        prepared = identity.scoped_groups([group], self.flow.sources, frames)[0]
        candidate_names = {row['person']['name'] for row in prepared['candidateSourcePersons']}
        self.assertIn('林秋', candidate_names)
        self.assertNotIn('吴未选', candidate_names)
        self.assertNotIn('男子', candidate_names)
        self.assertEqual(prepared['allowedFrameIds'], ['w'])

    def test_unlocated_or_out_of_range_witnesses_are_not_selected(self):
        self.flow.sources[3]['persons'] = [
            {'name': '张甲甲', 'description': '男子', 'nameEvidence': '未记时间的姓名'},
            {'name': '张乙乙', 'description': '男子', 'nameEvidence': '02:00 字卡“张乙乙”'},
            {'name': '张丙丙', 'description': '男子', 'nameEvidence': '00:50-01:20 字卡“张丙丙”'},
        ]
        result = self.flow.identity_witness_candidates([self.group])[0]
        self.assertFalse(any(row['episode'] == 3 for row in result['witnessSourcePersons']))


if __name__ == '__main__':
    unittest.main()
