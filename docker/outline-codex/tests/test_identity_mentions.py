"""Regression controls for mention boundaries, aliases and exact name patches.

Synthetic decisions exercise contracts, never supply production plot answers.
An optional read-only snapshot checks discovery without deciding any real name.
"""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import sys
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, os.environ.get('OUTLINE_IDENTITY_RUNTIME', str(Path(__file__).resolve().parents[1])))
import desktop_identity_conflicts as identity


def sources(*names):
    return {1: {'persons': [{'name': name, 'description': '合成测试',
        'nameEvidence': '00:01 字卡标注“' + name + '”'} for name in names]}}


def bodies(text):
    return {1: {'episode': 1, 'summary': text, 'synopsis': '', 'content': '', 'notes': []}}


FRAMES = [{'frameId': 'actual-provided-frame', 'episode': 1}]


def result(groups, canonical='', resolution='same_person', patches=()):
    return {'decisions': [{'variants': group['variants'], 'resolution': resolution,
        'canonicalName': canonical if resolution == 'same_person' else '',
        'evidence': [{'frameId': FRAMES[0]['frameId'], 'quote': '合成原图姓名：' + canonical}],
        'reason': '仅合成模型裁决，不是程序事实判断'} for group in groups], 'patches': list(patches)}


def patch(before, after):
    return {'episode': 1, 'field': 'summary', 'before': before, 'after': after}


class MentionControls(unittest.TestCase):
    def test_unnamed_matchmaking_role_does_not_spawn_prefix_conflicts(self):
        source = sources('相亲男')
        text = bodies('相亲对象走来，误认相亲男为长辈；相亲男随后离开，余慧慧拒绝相亲。')
        original = deepcopy((source, text))
        self.assertEqual(identity.discover_conflicts(source, text), [])
        self.assertEqual((source, text), original)

    def test_internal_reference_plus_action_does_not_create_name(self):
        source = sources('林清禾', '禾儿母亲', '许员外', '员外爷')
        text = bodies('林清禾在母亲陪伴下进门，许员外领着家丁出来。')
        original = deepcopy((source, text))
        self.assertEqual(identity.discover_conflicts(source, text), [])
        self.assertEqual((source, text), original)

    def test_roles_visual_descriptions_and_relationships_are_not_typo_names(self):
        labels = ['皇上', '皇帝', '太医', '太监', '小皇子', '小皇孙', '白衣男子',
            '白衣女子', '蓝衣侍从', '灰衣侍从', '侍女甲', '侍女乙', '王府侍从', '王府侍女']
        self.assertEqual(identity.discover_conflicts(sources(*labels), bodies('，'.join(labels))), [])

    def test_kinship_office_and_visual_labels_do_not_spawn_conflicts(self):
        labels = ['大姑', '大姐', '大姐夫', '大嫂', '宋家长', '宋部长',
            '卷发女子', '短发女子', '短发女孩', '长发女子']
        source = sources(*labels)
        for person in source[1]['persons']:
            person['nameEvidence'] = '00:01 对白称呼“' + person['name'] + '”'
        self.assertEqual(identity.discover_conflicts(source, bodies('，'.join(labels))), [])

    def test_role_filter_does_not_hide_real_name_conflicts(self):
        labels = ['大姐夫', '宋部长', '卷发女子', '余宏运', '余承运',
            '宋锦荣', '陆锦荣']
        source = sources(*labels)
        for person in source[1]['persons']:
            person['nameEvidence'] = '00:01 对白提及“' + person['name'] + '”'
        groups = identity.discover_conflicts(source, bodies('，'.join(labels)))
        self.assertEqual({tuple(group['variants']) for group in groups},
            {('余宏运', '余承运'), ('宋锦荣', '陆锦荣')})

    def test_explicit_name_card_can_use_role_shaped_name(self):
        source = sources('大姐夫', '大姐妇')
        for person in source[1]['persons']:
            person['nameEvidence'] = '00:01 字卡标注“' + person['name'] + '”'
        groups = identity.discover_conflicts(source, bodies('大姐夫和大姐妇离开。'))
        self.assertEqual(groups[0]['variants'], ['大姐夫', '大姐妇'])

    def test_explicit_unquoted_nickname_is_not_filtered(self):
        source = sources('大妹', '大梅')
        source[1]['persons'][1]['nameEvidence'] = '00:02 字卡标注大梅'
        for evidence in ['00:01 母亲介绍她名叫大妹', '00:01 字卡标注大妹（长女）',
                '00:01 字卡标注大妹[长女]']:
            with self.subTest(evidence=evidence):
                source[1]['persons'][0]['nameEvidence'] = evidence
                groups = identity.discover_conflicts(source, bodies('大妹与大梅走进屋内。'))
                self.assertEqual(groups[0]['variants'], ['大妹', '大梅'])

    def test_negative_or_other_person_naming_clause_does_not_name_a_role(self):
        for evidence in ['本片无字卡，仅称呼“宋部长”', '00:01 未见字卡“宋部长”',
                '宋部长来访，00:02 字卡标注“宋锦荣”']:
            with self.subTest(evidence=evidence):
                self.assertTrue(identity._reference_only('宋部长', [{'nameEvidence': evidence}]))

    def test_contextual_titles_without_name_card_do_not_form_typo_group(self):
        source = sources('林姑娘', '林娘娘', '林奶娘', '周大哥', '周大虎')
        for person in source[1]['persons']:
            person['nameEvidence'] = '00:01 对白称呼“' + person['name'] + '”'
        self.assertEqual(identity.discover_conflicts(source, bodies('林姑娘遇见林娘娘，周大哥又被称周大虎。')), [])

    def test_named_nickname_and_named_title_not_suffix_blacklisted(self):
        for original, typo in [('安哥儿', '安哥尔'), ('许嬷嬷', '许嬷磨'), ('周大娘', '周大狼')]:
            with self.subTest(original=original):
                groups = identity.discover_conflicts(sources(original), bodies(original + '遇见' + typo + '。'))
                self.assertEqual({frozenset(g['variants']) for g in groups}, {frozenset((original, typo))})

    def test_actual_equal_length_misspelling_remains_suspicion(self):
        groups = identity.discover_conflicts(sources('张沐晴'), bodies('张沐晴来访，张沐睛离开。'))
        self.assertEqual(groups[0]['variants'], ['张沐晴', '张沐睛'])
        self.assertNotIn('canonicalName', groups[0])

    def test_modern_costumes_and_family_groups_do_not_spawn_action_substrings(self):
        labels = ['灰西装男子', '蓝西装男子', '白裙女子', '绿裙女子', '军装男子',
            '条纹西装男', '浅蓝西装男', '郑家男子', '郑家女子', '郑家父子',
            '郑家子弟', '郑家弟弟', '主持人', '唐装老人', '唐装老者',
            '年轻男子', '年轻女子', '白发老者', '白须老者']
        text = bodies('蓝西装男子来访，蓝西装男并未离开。主持人命人开门，'
            '条纹西装男看向条纹西装的口袋。郑家男子与郑家父子交谈。')
        original = deepcopy(text)
        self.assertEqual(identity.discover_conflicts(sources(*labels), text), [])
        self.assertEqual(text, original)

    def test_short_relation_or_office_label_without_named_card_is_not_typo_anchor(self):
        source = sources('郑少', '郑总', '郑父', '郑母', '郑弟', '郑爷', '郑家主', '郑宁')
        for person in source[1]['persons']:
            person['nameEvidence'] = '00:01 对白称呼“' + person['name'] + '”'
        self.assertEqual(identity.discover_conflicts(source,
            bodies('郑家主处理郑家的事务，郑少和郑宁向郑父汇报。')), [])

    def test_explicitly_named_short_title_is_not_silently_exempted(self):
        source = sources('郑总', '郑聪')
        groups = identity.discover_conflicts(source, bodies('郑总和郑聪一前一后离开。'))
        self.assertEqual(groups[0]['variants'], ['郑总', '郑聪'])

    def test_quantified_region_is_not_an_unobserved_name_typo(self):
        self.assertEqual(identity.discover_conflicts(sources('岭南王'),
            bodies('岭南王宣称岭南四省归他管辖。')), [])
        # Numeric names explicitly observed in the source still participate.
        groups = identity.discover_conflicts(sources('赵小三', '赵小山'),
            bodies('赵小三和赵小山分别离开。'))
        self.assertEqual(groups[0]['variants'], ['赵小三', '赵小山'])

    def test_observed_short_and_full_forms_share_one_group_not_nested_mentions(self):
        groups = identity.discover_conflicts(sources('林安', '林安晴'), bodies('林安把门打开，林安晴在门外。'))
        self.assertEqual(len(groups), 1)
        self.assertEqual([(m['variant'], m['start'], m['end']) for m in groups[0]['occurrences']],
            [('林安', 0, 2), ('林安晴', 7, 10)])

    def test_no_short_form_invented_from_full_name(self):
        self.assertEqual(identity.discover_conflicts(sources('林安晴'), bodies('林安晴到了。')), [])

    def test_source_quoted_short_form_can_be_considered_without_automatic_verdict(self):
        source = sources('安哥儿')
        source[1]['persons'].append({'name': '母亲', 'nameEvidence': '00:02 对孩子称“安哥”'})
        groups = identity.discover_conflicts(source, bodies('安哥在门口等候，安哥儿终于到来。'))
        self.assertEqual(groups[0]['variants'], ['安哥', '安哥儿'])
        self.assertNotIn('canonicalName', groups[0])

    def test_short_prefix_is_only_a_suspicion_not_a_verified_name_boundary(self):
        body = bodies('林安睛到了，林安晴在门外。')
        groups = identity.discover_conflicts(sources('林安', '林安晴'), body)
        short = next(m for m in groups[0]['occurrences'] if m['variant'] == '林安')
        # This deliberately documents a selector limit: a known short form
        # can mask an unobserved longer typo. Only the model seeing actual
        # context/evidence can decide; discovery must not elect or modify it.
        self.assertEqual(short['before'], body[1]['summary'])
        self.assertNotIn('canonicalName', groups[0])
        value = result(groups, resolution='unresolved')
        out = identity.validate_resolution(value, groups, body, FRAMES)
        self.assertEqual(out['unresolvedGroupIds'], [groups[0]['id']])
        self.assertEqual(body[1]['summary'], '林安睛到了，林安晴在门外。')

    def test_full_typo_and_nested_short_typo_create_only_widest_mention(self):
        body = bodies('林洛清凝来访。')
        groups = identity.discover_conflicts(sources('林洛清宁', '洛清宁'), body)
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]['variants'], ['林洛清凝', '林洛清宁'])
        out = identity.validate_resolution(result(groups, '林洛清宁', patches=[
            patch('林洛清凝来访。', '林洛清宁来访。')]), groups, body, FRAMES)
        self.assertEqual(out['bodies'][1]['summary'], '林洛清宁来访。')

    def test_two_similar_but_distinct_people_remain_model_decision(self):
        body = bodies('林舟与林周交谈。')
        groups = identity.discover_conflicts(sources('林舟', '林周'), body)
        out = identity.validate_resolution(result(groups, resolution='distinct_people'), groups, body, FRAMES)
        self.assertEqual(out['bodies'], body)


class PatchControls(unittest.TestCase):
    def setUp(self):
        self.body = bodies('林安把门打开，林安晴在门外，林安在院中等候。')
        self.groups = identity.discover_conflicts(sources('林安', '林安晴'), self.body)
        self.patches = [patch('林安把门打开', '林安晴把门打开'), patch('林安在院中等候', '林安晴在院中等候')]

    def validate(self, value):
        return identity.validate_resolution(value, self.groups, self.body, FRAMES)

    def test_insertions_preserve_actions_correct_full_name_and_later_offsets(self):
        original = deepcopy(self.body)
        out = self.validate(result(self.groups, '林安晴', patches=self.patches))
        self.assertEqual(out['bodies'][1]['summary'], '林安晴把门打开，林安晴在门外，林安晴在院中等候。')
        self.assertEqual(self.body, original)
        self.assertEqual(out['changedEpisodes'], [1])

    def test_observed_short_name_patch_preserves_following_action(self):
        body = bodies('林安盘问来客，林安抱着包袱离开，林安晴随后到达。')
        groups = identity.discover_conflicts(sources('林安', '林安晴'), body)
        out = identity.validate_resolution(result(groups, '林安晴', patches=[
            patch('林安盘问来客', '林安晴盘问来客'),
            patch('林安抱着包袱离开', '林安晴抱着包袱离开')]), groups, body, FRAMES)
        self.assertEqual(out['bodies'][1]['summary'], '林安晴盘问来客，林安晴抱着包袱离开，林安晴随后到达。')

    def test_deletions_use_new_offsets_and_preserve_other_text(self):
        body = bodies('林安晴在门前，林安把门打开，林安晴在院里。')
        groups = identity.discover_conflicts(sources('林安', '林安晴'), body)
        out = identity.validate_resolution(result(groups, '林安', patches=[
            patch('林安晴在门前', '林安在门前'), patch('林安晴在院里', '林安在院里')]), groups, body, FRAMES)
        self.assertEqual(out['bodies'][1]['summary'], '林安在门前，林安把门打开，林安在院里。')

    def test_missing_one_patch_does_not_certify_complete_fix(self):
        with self.assertRaises(identity.InvalidResolution):
            self.validate(result(self.groups, '林安晴', patches=self.patches[:1]))

    def test_consuming_action_or_changing_plot_is_rejected(self):
        for after in ['林安晴门打开', '林安晴把门关闭']:
            with self.subTest(after=after), self.assertRaises(identity.InvalidResolution):
                self.validate(result(self.groups, '林安晴', patches=[patch('林安把门打开', after), self.patches[1]]))

    def test_duplicate_location_rejected(self):
        with self.assertRaises(identity.InvalidResolution):
            self.validate(result(self.groups, '林安晴', patches=self.patches + self.patches[:1]))

    def test_accepted_aliases_are_evidence_bound_no_changes(self):
        out = self.validate(result(self.groups, resolution='accepted_aliases'))
        self.assertEqual(out['bodies'], self.body)
        self.assertEqual(out['changedEpisodes'], [])
        self.assertEqual(out['unresolvedGroupIds'], [])
        self.assertFalse(out['resolvedGroups'][0]['programCertifiedFactualAccuracy'])

    def test_aliases_cannot_patch_or_have_canonical_name(self):
        for change in ('patch', 'canonical'):
            value = result(self.groups, resolution='accepted_aliases')
            if change == 'patch': value['patches'] = self.patches
            else: value['decisions'][0]['canonicalName'] = '林安晴'
            with self.subTest(change=change), self.assertRaises(identity.InvalidResolution):
                self.validate(value)

    def test_aliases_need_provided_frame_and_nonempty_evidence(self):
        for evidence in ([], [{'frameId': 'invented', 'quote': '林安'}]):
            value = result(self.groups, resolution='accepted_aliases')
            value['decisions'][0]['evidence'] = evidence
            with self.subTest(evidence=evidence), self.assertRaises(identity.InvalidResolution):
                self.validate(value)

    def test_unresolved_is_preserved_as_blocker_and_cannot_modify_body(self):
        value = result(self.groups, resolution='unresolved')
        out = self.validate(value)
        self.assertEqual(out['unresolvedGroupIds'], [self.groups[0]['id']])
        self.assertEqual(out['bodies'], self.body)
        value['patches'] = self.patches
        with self.assertRaises(identity.InvalidResolution): self.validate(value)


class RealReadOnlyReplay(unittest.TestCase):
    @unittest.skipUnless(os.environ.get('OUTLINE_IDENTITY_REAL_FIXTURE'), 'optional private real-failure snapshot')
    def test_real_failed_inputs_are_filtered_without_fact_election_or_mutation(self):
        path = Path(os.environ['OUTLINE_IDENTITY_REAL_FIXTURE'])
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        value = json.loads(path.read_text())
        source = {row['observation']['episode']: row['observation'] for row in value['sources'].values()}
        body = {int(k): v for k, v in value['bodies'].items()}
        original = deepcopy((source, body))
        groups = identity.discover_conflicts(source, body)
        self.assertLess(len(groups), len(value['input']['suspectedConflicts']))
        self.assertTrue(groups)
        self.assertTrue(all('canonicalName' not in group for group in groups))
        for group in groups:
            for occurrence in group['occurrences']:
                if occurrence['field'] in identity.BODY_FIELDS:
                    text = body[occurrence['episode']][occurrence['field']]
                    self.assertEqual(text[occurrence['start']:occurrence['end']], occurrence['variant'])
        self.assertEqual((source, body), original)
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)


if __name__ == '__main__': unittest.main(verbosity=2)
