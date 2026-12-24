import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import desktop_identity_conflicts as identity
from desktop_identity_corrections import (discover_correction_hints, correction_groups,
    validate_correction_resolution)


class IdentityCorrectionHintsTests(unittest.TestCase):
    def fixture(self):
        sources = {
            1: {'persons': [{'name': '林小雨', 'description': '短发女子',
                'nameEvidence': '00:02人物字卡写着林小雨'}]},
            7: {'persons': [{'name': '赵思思', 'description': '床边女子',
                'nameEvidence': '00:10母亲猜测难道是赵思思，00:20电话称思思'}]},
            8: {'persons': [{'name': '林小雨', 'description': '短发女子',
                'nameEvidence': '本集未直接出现姓名；00:01延续前一集场景'}]},
        }
        bodies = {
            7: {'episode': 7, 'summary': '母亲致电赵思思。赵思思在房间醒来。',
                'synopsis': '母亲猜测是赵思思，电话中对方否认。房间的赵思思醒来。',
                'content': '赵思思接听电话并否认。赵思思在房间醒来。',
                'notes': ['旧备注：房间里是赵思思。']},
            8: {'episode': 8, 'summary': '林小雨起床。', 'synopsis': '林小雨起床。',
                'content': '林小雨起床。', 'notes': [
                    '女主身份核对：确认女主为林小雨，前集第7集尾声初读误判为赵思思在此依据原片进行更正。']},
        }
        return sources, bodies

    def test_explicit_correction_is_suspicion_without_electing_a_name(self):
        sources, bodies = self.fixture()
        before = copy.deepcopy((sources, bodies))
        hints = discover_correction_hints(sources, bodies)
        self.assertEqual(len(hints), 1)
        self.assertEqual(hints[0]['targetEpisode'], 7)
        self.assertEqual(set(hints[0]['candidateNames']), {'林小雨', '赵思思'})
        group, = correction_groups(hints, sources, bodies)
        self.assertNotIn('canonicalName', group)
        self.assertEqual(group['requiredResolution'], 'contextual_people')
        self.assertTrue(group['requiresTargetVideo'])
        self.assertFalse(group['programCertifiedFactualAccuracy'])
        self.assertEqual(len(group['occurrences']), 6)
        self.assertEqual({row['episode'] for row in group['occurrences']}, {7})
        self.assertTrue(all(row['field'] in identity.BODY_FIELDS for row in group['occurrences']))
        self.assertEqual(before, (sources, bodies))

    def test_unrelated_notes_do_not_start_reviews(self):
        sources, bodies = self.fixture()
        for note in [
            '第7集林小雨听说赵思思更正了合同。',
            '前集女主误判为赵思思，现确认为林小雨。',
            '第7集赵思思姓名已更正为林小雨。',
            '第7集女主误判为赵思思，本集林小雨暂无证据。',
            '第99集女主误判为赵思思，现确认为林小雨。',
            '第8集女主误判为赵思思，现确认为林小雨。',
        ]:
            with self.subTest(note=note):
                bodies[8]['notes'] = [note]
                self.assertEqual(discover_correction_hints(sources, bodies), [])

    def test_names_invented_only_in_note_are_not_candidates(self):
        sources, bodies = self.fixture()
        bodies[8]['notes'] = ['第7集女主误判为赵思思，现确认为王虚构。']
        self.assertEqual(discover_correction_hints(sources, bodies), [])

    def test_previous_reference_is_navigation_not_all_mentioned_episodes(self):
        sources, bodies = self.fixture()
        bodies[8]['notes'] = ['根据第1集人物字卡，确认女主为林小雨；前集第7集误判为赵思思，现更正。']
        self.assertEqual([row['targetEpisode'] for row in discover_correction_hints(sources, bodies)], [7])

    def test_error_can_precede_explicit_episode(self):
        sources, bodies = self.fixture()
        bodies[8]['notes'] = ['人物误判：第7集女主是赵思思的判断应更正为林小雨。']
        self.assertEqual([row['targetEpisode'] for row in discover_correction_hints(sources, bodies)], [7])

    def test_rejects_stale_notes_source_and_target_bodies(self):
        sources, bodies = self.fixture()
        hints = discover_correction_hints(sources, bodies)
        for field in ('target', 'note', 'source'):
            local_sources, local_bodies = copy.deepcopy((sources, bodies))
            if field == 'target':
                local_bodies[7]['summary'] += '发生新事。'
            elif field == 'note':
                local_bodies[8]['notes'][0] += '追加说明。'
            else:
                local_sources[1]['persons'][0]['nameEvidence'] = '00:03字卡林小雨'
            with self.subTest(field=field), self.assertRaises(identity.InvalidResolution):
                correction_groups(hints, local_sources, local_bodies)

    def test_witnesses_prefer_existing_name_cards_and_do_not_invent_evidence(self):
        sources, bodies = self.fixture()
        group, = correction_groups(discover_correction_hints(sources, bodies), sources, bodies)
        witnesses = group['witnessSourcePersons']
        self.assertEqual(witnesses[0]['episode'], 1)
        self.assertEqual(witnesses[0]['person'], sources[1]['persons'][0])
        self.assertIn('sourceObservationSha256', witnesses[0])

    def test_relative_name_card_does_not_displace_exact_caption_name(self):
        sources, bodies = self.fixture()
        sources[1]['persons'][0]['nameEvidence'] = '00:01画面左侧字幕标明：林小雨 房屋销售'
        sources[5] = {'persons': [{'name': '林小雨', 'description': '短发女子',
            'nameEvidence': '00:10处字卡【林小雨小叔】；00:25处字卡【林小雨堂妹】；01:13父母喊“小雨”。'}]}
        group, = correction_groups(discover_correction_hints(sources, bodies), sources, bodies)
        self.assertEqual(group['witnessSourcePersons'][0]['episode'], 1)
        self.assertNotIn(5, [row['episode'] for row in group['witnessSourcePersons']])

    def test_direct_named_caption_variants_rank_ahead_of_uncertain_source(self):
        for caption in ('字幕标明：', '字幕显示【', '字卡显示【', '姓名标注“'):
            sources, bodies = self.fixture()
            sources[1]['persons'][0]['nameEvidence'] = '00:02林小雨对他讲话。'
            sources[4] = {'persons': [{'name': '林小雨', 'description': '短发女子',
                'nameEvidence': '00:04' + caption + '林小雨 房屋销售'}]}
            with self.subTest(caption=caption):
                group, = correction_groups(discover_correction_hints(sources, bodies), sources, bodies)
                self.assertEqual(group['witnessSourcePersons'][0]['episode'], 4)

    def test_duplicate_hints_do_not_duplicate_spans(self):
        sources, bodies = self.fixture()
        hints = discover_correction_hints(sources, bodies)
        groups = correction_groups(hints, sources, bodies)
        self.assertEqual(correction_groups(hints * 2, sources, bodies), groups)

    def contextual_fixture(self):
        sources, bodies = self.fixture()
        raw_group, = correction_groups(discover_correction_hints(sources, bodies), sources, bodies)
        frames = [{'frameId': 'target-phone', 'episode': 7},
            {'frameId': 'target-room', 'episode': 7}, {'frameId': 'source-card', 'episode': 1}]
        group, = identity.scoped_groups([raw_group], sources, frames)
        occurrences = []
        for row in group['occurrences']:
            same_field = [other for other in group['occurrences'] if other['field'] == row['field']]
            phone = row['start'] == min(other['start'] for other in same_field)
            evidence = [{'frameId': 'target-phone', 'quote': '电话字幕提到赵思思'}] if phone else [
                {'frameId': 'source-card', 'quote': '原字卡显示林小雨'},
                {'frameId': 'target-room', 'quote': '姓名字卡同一人物在房间醒来'}]
            occurrences.append({'occurrenceId': row['occurrenceId'],
                'canonicalName': '赵思思' if phone else '林小雨', 'evidence': evidence})
        decision = {'groupId': group['id'], 'resolution': 'contextual_people', 'canonicalName': '',
            'reason': '仅合成测试：电话名字保持，房间人物由独立原图核证。',
            'evidence': [{'frameId': 'target-room', 'quote': '房间人物可见'}],
            'occurrences': occurrences}
        return bodies, group, frames, decision

    def test_contextual_patch_preserves_real_phone_reference_and_every_note(self):
        bodies, group, frames, decision = self.contextual_fixture()
        result = validate_correction_resolution(decision, group, bodies, frames)
        self.assertEqual(result['bodies'][7]['summary'], '母亲致电赵思思。林小雨在房间醒来。')
        self.assertEqual(result['bodies'][7]['synopsis'], '母亲猜测是赵思思，电话中对方否认。房间的林小雨醒来。')
        self.assertEqual(result['bodies'][7]['content'], '赵思思接听电话并否认。林小雨在房间醒来。')
        self.assertEqual(result['bodies'][7]['notes'], bodies[7]['notes'])
        self.assertEqual(result['bodies'][8], bodies[8])
        self.assertEqual(len(result['patches']), 3)

    def test_name_card_without_target_scene_cannot_authorize_attribution(self):
        bodies, group, frames, decision = self.contextual_fixture()
        decision['occurrences'][1]['evidence'] = [{'frameId': 'source-card', 'quote': '字卡林小雨'}]
        with self.assertRaises(identity.InvalidResolution):
            validate_correction_resolution(decision, group, bodies, frames)

    def test_global_replace_or_no_change_group_verdict_cannot_bypass_occurrences(self):
        bodies, group, frames, decision = self.contextual_fixture()
        for mode in ('same_person', 'distinct_people', 'accepted_aliases'):
            decision['resolution'] = mode
            with self.subTest(mode=mode), self.assertRaises(identity.InvalidResolution):
                validate_correction_resolution(decision, group, bodies, frames)


if __name__ == '__main__':
    unittest.main()
