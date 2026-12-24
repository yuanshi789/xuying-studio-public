"""Independent controls for name obligations; no production writes or models."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import sys
import unittest

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, os.environ.get('OUTLINE_IDENTITY_RUNTIME', str(HERE.parent / 'candidate')))
import desktop_name_assertions as assertions
import desktop_identity_conflicts as identity
import desktop_identity_name_evidence as name_text


def body(text):
    return {'episode': 1, 'summary': text, 'synopsis': text, 'content': text,
            'notes': ['未审原名仍在历史备注中。'], 'extra': {'nested': [1, '不修改']}}


def sources(*names):
    return {1: {'persons': [{'name': name, 'description': '原读待核人物',
             'nameEvidence': '00:03 字幕称呼，原读可能有误'} for name in names]}}


def frame(frame_id, episode=1):
    return {'frameId': frame_id, 'episode': episode, 'timeSeconds': 3.25,
            'sha256': hashlib.sha256(frame_id.encode()).hexdigest(),
            'videoSha256': hashlib.sha256(str(episode).encode()).hexdigest()}


def transcription(image, *texts):
    return {'kind': 'identity_name_text', 'frameKey': name_text.frame_key(image),
            'imageSha256': image['sha256'], 'visibleTexts': list(texts), 'uncertain': False}


def fixture(text='林昭远接到电话。', canonical='林昭远', kind='on_screen'):
    original = body(text)
    source = sources('林昭远', '顾清禾')
    source[2] = deepcopy(source[1])
    group, = assertions.discover_name_obligations(source, {1: original})
    # The runtime adds only source candidates represented by attached media.
    group['sourcePersons'] = assertions.source_person_candidates(source)
    group = assertions._bind_group(group)
    images = [frame('name', 2), frame('scene')]
    texts = {'name': transcription(images[0], canonical)}
    evidence = [{'frameId': 'name', 'quote': canonical}, {'frameId': 'scene', 'quote': '男子接听电话'}]
    raw = {'kind': assertions.RESPONSE_KIND, 'targetEpisode': 1, 'decisions': [
        {'occurrenceId': row['occurrenceId'], 'resolution': 'supported',
         'canonicalName': canonical, 'referenceKind': kind, 'evidence': deepcopy(evidence),
         'reason': '合成视频逐位置归属判断，完整姓名由独立图文支持。'} for row in group['occurrences']]}
    return original, group, images, texts, raw


class DiscoveryControls(unittest.TestCase):
    def test_isolated_full_name_does_not_need_near_spelling_partner(self):
        original = body('独孤望川走进院子。')
        result = assertions.discover_name_obligations(sources('独孤望川'), {1: original})
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['variants'], ['独孤望川'])
        self.assertEqual(len(result[0]['occurrences']), 3)
        self.assertTrue(all(row['evidenceRole'] == 'navigation_only' for row in result[0]['sourcePersons']))

    def test_notes_neither_create_nor_receive_obligations(self):
        original = body('男子离开。')
        original['notes'] = ['顾清禾姓名更正，独孤望川出现。']
        self.assertEqual(assertions.discover_name_obligations(sources('顾清禾', '独孤望川'), {1: original}), [])

    def test_only_body_three_fields_are_authorized(self):
        original = body('顾清禾离开。')
        original['notes'] = ['顾清禾']
        original['extra']['name'] = '顾清禾'
        group, = assertions.discover_name_obligations(sources('顾清禾'), {1: original})
        self.assertEqual({row['field'] for row in group['occurrences']}, set(assertions.BODY_FIELDS))
        self.assertEqual(len(group['occurrences']), 3)

    def test_generic_roles_filtered_but_real_singleton_names_retained(self):
        labels = ['男子', '西装男子', '母亲', '林先生', '女助理', '妻子', '司机', '保姆',
                  '女服务员', '林老师', 'SyntheticHelper', '李婶', '西装友人', '顾清禾', '欧阳望川']
        group, = assertions.discover_name_obligations(sources(*labels), {1: body('、'.join(labels))})
        self.assertEqual(group['variants'], ['欧阳望川', '顾清禾'])

    def test_nickname_with_explicit_source_naming_is_only_a_suspicion(self):
        source = sources('郑总')
        source[1]['persons'][0]['nameEvidence'] = '00:02 姓名标注“郑总”'
        group, = assertions.discover_name_obligations(source, {1: body('郑总离开。')})
        self.assertEqual(group['variants'], ['郑总'])
        self.assertNotIn('factualAccuracyVerified', group)

    def test_relational_and_visual_descriptions_are_not_name_candidates(self):
        labels = ['阿泽的朋友', '未命名孕妇', '蓝衣女同事', '设计师女主角', '陈某新欢',
                  '红衣女秘书', '陌生男保镖', '顾清禾']
        source = sources(*labels)
        group, = assertions.discover_name_obligations(source, {1: body('、'.join(labels))})
        self.assertEqual(group['variants'], ['顾清禾'])
        self.assertEqual({row['person']['name'] for row in assertions.source_person_candidates(source)}, {'顾清禾'})

    def test_role_shaped_name_requires_explicit_naming_clause(self):
        source = sources('保姆', '顾清禾')
        source[1]['persons'][0]['nameEvidence'] = '00:02 保姆站在字卡“顾清禾”旁边'
        self.assertEqual({row['person']['name'] for row in assertions.source_person_candidates(source)}, {'顾清禾'})
        source[1]['persons'][0]['nameEvidence'] = '00:02 姓名标注“保姆”'
        self.assertEqual({row['person']['name'] for row in assertions.source_person_candidates(source)}, {'保姆', '顾清禾'})

    def test_runtime_candidate_helper_and_discovery_share_eligibility(self):
        source = sources('妻子', '司机', '顾清禾', '欧阳望川', '女服务员', '李婶')
        candidates = assertions.source_person_candidates(source)
        group, = assertions.discover_name_obligations(source, {1: body('、'.join(x['name'] for x in source[1]['persons']))})
        self.assertEqual({row['person']['name'] for row in candidates}, set(group['variants']))

    def test_discovery_does_not_repeat_unrelated_cast_in_every_group(self):
        source = sources('顾清禾', '林昭远', '许听澜')
        group, = assertions.discover_name_obligations(source, {1: body('顾清禾离开。')})
        self.assertEqual({row['person']['name'] for row in group['sourcePersons']}, {'顾清禾'})
        self.assertEqual(len(assertions.source_person_candidates(source)), 3)

    def test_longest_known_name_shields_internal_short_name(self):
        group, = assertions.discover_name_obligations(sources('张三', '张三丰'), {1: body('张三丰对张三说话。')})
        rows = [row for row in group['occurrences'] if row['field'] == 'content']
        self.assertEqual([(row['variant'], row['start'], row['end']) for row in rows],
                         [('张三丰', 0, 3), ('张三', 4, 6)])

    def test_body_only_near_spelling_still_creates_obligation(self):
        group, = assertions.discover_name_obligations(sources('顾清禾'), {1: body('顾青禾转身离开。')})
        self.assertEqual(group['variants'], ['顾青禾'])

    def test_repeated_names_have_independent_occurrence_ids(self):
        group, = assertions.discover_name_obligations(sources('顾清禾'), {1: body('顾清禾看向顾清禾。')})
        ids = [row['occurrenceId'] for row in group['occurrences']]
        self.assertEqual(len(ids), 6)
        self.assertEqual(len(set(ids)), 6)

    def test_discovery_is_deterministic_and_does_not_mutate_inputs(self):
        source, original = sources('林昭远', '顾清禾'), body('顾清禾见到林昭远。')
        before = deepcopy((source, original))
        first = assertions.discover_name_obligations(source, {1: original})
        second = assertions.discover_name_obligations({'1': source[1]}, {'1': original})
        self.assertEqual(first, second)
        self.assertEqual((source, original), before)

    def test_limit_is_explicit_failure_not_partial_coverage(self):
        with self.assertRaises(assertions.InvalidNameAssertion):
            assertions.discover_name_obligations(sources('顾清禾'), {1: body('顾清禾。')}, max_occurrences=2)

    def test_pending_selection_changes_group_binding_and_preserves_coordinates(self):
        group, = assertions.discover_name_obligations(sources('林昭远', '顾清禾'), {1: body('顾清禾见到林昭远。')})
        selected, = assertions.select_pending_groups([group], {'林昭远'})
        self.assertNotEqual(selected['id'], group['id'])
        self.assertEqual(selected['occurrences'], [row for row in group['occurrences'] if row['variant'] == '林昭远'])
        self.assertEqual(selected['beforeBodySha256'], group['beforeBodySha256'])
        self.assertEqual(assertions.select_pending_groups([group], {'不存在'}), [])

    def test_notes_only_change_invalidates_bound_body_without_creating_spans(self):
        original, group, images, texts, raw = fixture()
        original['notes'].append('新历史说明')
        with self.assertRaises(assertions.InvalidNameAssertion):
            assertions.validate_name_assertion(raw, group, original, images, texts)


class CompleteNameTextControls(unittest.TestCase):
    def test_natural_chinese_caption_contexts(self):
        for quote in ['通知顾清禾', '顾清禾能不能快点', '我是顾清禾', '不是顾清禾',
                      '顾清禾不在这里', '请给顾清禾打电话', '有人提到顾清禾', '姓名：顾清禾', '顾清禾']:
            with self.subTest(quote=quote):
                self.assertTrue(assertions.name_supported('顾清禾', [quote], ['顾清禾']))

    def test_longer_known_name_never_supports_prefix(self):
        self.assertFalse(assertions.name_supported('张三', ['张三丰'], ['张三', '张三丰']))
        self.assertFalse(assertions.name_supported('张三', ['我是张三丰'], ['张三', '张三丰']))
        self.assertTrue(assertions.name_supported('张三丰', ['我是张三丰'], ['张三', '张三丰']))

    def test_unknown_longer_name_is_not_cut_at_arbitrary_han_suffix(self):
        self.assertFalse(assertions.name_supported('张三', ['张三丰'], ['张三']))
        self.assertFalse(assertions.name_supported('清禾', ['顾清禾'], ['清禾']))

    def test_full_name_is_never_built_from_titles_short_forms_or_blocks(self):
        for texts in [['顾先生'], ['清禾'], ['顾', '清禾'], ['顾清', '禾'], ['顾 清禾'], ['顾清\n禾']]:
            with self.subTest(texts=texts):
                self.assertFalse(assertions.name_supported('顾清禾', texts, ['顾清禾']))

    def test_negation_still_proves_mentioned_spelling_not_identity(self):
        self.assertTrue(assertions.name_supported('顾清禾', ['那不是顾清禾'], ['顾清禾']))

    def test_occurrence_outside_longer_name_can_still_be_supported(self):
        self.assertTrue(assertions.name_supported('张三', ['张三丰，张三'], ['张三', '张三丰']))


class DecisionAndReplayControls(unittest.TestCase):
    def check(self, values):
        original, group, images, texts, raw = values
        return assertions.validate_name_assertion(raw, group, original, images, texts)

    def test_supported_unchanged_name_requires_real_complete_spelling(self):
        values = fixture()
        result = self.check(values)
        self.assertEqual(result['afterBody'], values[0])
        self.assertEqual(len(result['patches']), 3)
        self.assertTrue(result['requiresNativeReceiptValidation'])
        self.assertFalse(result['factualAccuracyVerified'])

    def test_original_name_cannot_pass_with_scene_only_text(self):
        values = fixture()
        values[3]['name']['visibleTexts'] = ['男子正在电话中说话']
        with self.assertRaises(assertions.InvalidNameAssertion): self.check(values)

    def test_replacement_changes_only_authorized_spans_and_preserves_notes_and_extra(self):
        values = fixture('林昭远向林昭远挥手。', canonical='顾清禾')
        original_before = deepcopy(values[0])
        proof = self.check(values)
        self.assertEqual(values[0], original_before)
        for field in assertions.BODY_FIELDS:
            self.assertEqual(proof['afterBody'][field], '顾清禾向顾清禾挥手。')
        self.assertEqual(proof['afterBody']['notes'], original_before['notes'])
        self.assertEqual(proof['afterBody']['extra'], original_before['extra'])
        self.assertEqual(assertions.replay_name_assertion(proof, values[0], values[2], values[3]), proof['afterBody'])

    def test_variable_length_replacements_replay_right_to_left(self):
        values = list(fixture('林昭远向林昭远挥手。', canonical='顾清禾'))
        extra = {'episode': 2, 'sourcePersonIndex': 2, 'person': {'name': '独孤望川'}, 'evidenceRole': 'navigation_only'}
        values[1]['sourcePersons'].append(extra)
        values[1] = assertions._bind_group(values[1])
        values[3]['name'] = transcription(values[2][0], '独孤望川')
        for row in values[4]['decisions']:
            row['canonicalName'] = '独孤望川'; row['evidence'][0]['quote'] = '独孤望川'
        self.assertEqual(self.check(values)['afterBody']['content'], '独孤望川向独孤望川挥手。')

    def test_mention_allows_telephone_negation_and_offscreen_person(self):
        for caption in ['请给顾清禾打电话', '那不是顾清禾', '有人提到顾清禾']:
            values = list(fixture(canonical='顾清禾', kind='mention'))
            values[3] = {'scene': transcription(values[2][1], caption)}
            for row in values[4]['decisions']:
                row['evidence'] = [{'frameId': 'scene', 'quote': caption}]
            with self.subTest(caption=caption):
                self.assertEqual(self.check(values)['unresolvedOccurrenceIds'], [])

    def test_mention_cannot_borrow_name_only_from_another_episode(self):
        with self.assertRaises(assertions.InvalidNameAssertion): self.check(fixture(kind='mention'))

    def test_on_screen_name_frame_can_correct_navigation_episode_typo(self):
        values = fixture()
        values[2][0]['episode'] = 3
        values[3]['name'] = transcription(values[2][0], '林昭远')
        result = self.check(values)
        self.assertEqual(result['unresolvedOccurrenceIds'], [])

    def test_on_screen_without_complete_blind_name_text_still_rejected(self):
        values = fixture()
        values[3]['name']['visibleTexts'] = ['男子正在电话中说话']
        with self.assertRaises(assertions.InvalidNameAssertion): self.check(values)

    def test_mention_target_subtitle_can_name_someone_absent_from_target_source_persons(self):
        values = list(fixture(canonical='顾清禾', kind='mention'))
        values[1]['sourcePersons'] = [row for row in values[1]['sourcePersons']
                                      if not (row['episode'] == 1 and row['person']['name'] == '顾清禾')]
        values[1] = assertions._bind_group(values[1])
        values[3] = {'scene': transcription(values[2][1], '那不是顾清禾')}
        for row in values[4]['decisions']:
            row['evidence'] = [{'frameId': 'scene', 'quote': '那不是顾清禾'}]
        self.assertEqual(self.check(values)['unresolvedOccurrenceIds'], [])

    def test_on_screen_needs_target_scene_in_addition_to_name_card(self):
        values = fixture()
        for row in values[4]['decisions']: row['evidence'] = row['evidence'][:1]
        with self.assertRaises(assertions.InvalidNameAssertion): self.check(values)

    def test_one_target_name_frame_can_prove_both_requirements(self):
        values = fixture()
        values[3]['scene'] = transcription(values[2][1], '林昭远')
        for row in values[4]['decisions']: row['evidence'] = [{'frameId': 'scene', 'quote': '林昭远'}]
        self.assertEqual(self.check(values)['unresolvedOccurrenceIds'], [])

    def test_unresolved_group_never_applies_partial_patch(self):
        values = fixture(canonical='顾清禾')
        values[4]['decisions'][0].update(resolution='unresolved', canonicalName='', referenceKind='unresolved', evidence=[])
        proof = self.check(values)
        self.assertEqual(proof['afterBody'], values[0]); self.assertEqual(proof['patches'], [])
        self.assertEqual(proof['status'], 'unresolved')

    def test_missing_duplicate_unknown_and_added_occurrences_rejected(self):
        for mode in ['missing', 'duplicate', 'unknown', 'added']:
            values = fixture(); decisions = values[4]['decisions']
            if mode == 'missing': decisions.pop()
            elif mode == 'duplicate': decisions[1] = deepcopy(decisions[0])
            elif mode == 'unknown': decisions[0]['occurrenceId'] = 'foreign-span'
            else: decisions.append(deepcopy(decisions[0]))
            with self.subTest(mode=mode), self.assertRaises(assertions.InvalidNameAssertion): self.check(values)

    def test_unknown_canonical_name_cannot_be_introduced_by_the_model(self):
        values = fixture(canonical='许听澜')
        with self.assertRaises(assertions.InvalidNameAssertion): self.check(values)

    def test_raw_cannot_request_new_prose_or_notes(self):
        for key in ['body', 'notes', 'patches']:
            values = fixture(); values[4][key] = '模型改写全文'
            with self.subTest(key=key), self.assertRaises(assertions.InvalidNameAssertion): self.check(values)

    def test_frame_binding_sha_time_video_and_id_tampering_rejected(self):
        for field, value in [('sha256', 'a' * 64), ('videoSha256', 'b' * 64), ('timeSeconds', 7.0), ('frameId', 'new-id')]:
            values = fixture(); values[2][0][field] = value
            with self.subTest(field=field), self.assertRaises(assertions.InvalidNameAssertion): self.check(values)

    def test_unknown_frames_and_duplicate_frame_ids_rejected(self):
        values = fixture(); values[4]['decisions'][0]['evidence'][0]['frameId'] = 'not-attached'
        with self.assertRaises(assertions.InvalidNameAssertion): self.check(values)
        values = fixture(); values[2].append(deepcopy(values[2][0]))
        with self.assertRaises(assertions.InvalidNameAssertion): self.check(values)

    def test_transcript_of_longer_name_cannot_be_laundered_by_short_quote(self):
        values = list(fixture())
        values[3]['name']['visibleTexts'] = ['林昭远川']
        with self.assertRaises(assertions.InvalidNameAssertion): self.check(values)

    def test_name_quote_must_equal_one_actual_transcribed_block(self):
        values = fixture()
        for row in values[4]['decisions']: row['evidence'][0]['quote'] = '原字幕显示林昭远'
        with self.assertRaises(assertions.InvalidNameAssertion): self.check(values)

    def test_untranscribed_scene_frame_is_allowed_but_cannot_prove_a_name(self):
        values = fixture(); self.assertNotIn('scene', values[3]); self.check(values)
        values[3].clear()
        with self.assertRaises(assertions.InvalidNameAssertion): self.check(values)

    def test_group_span_tampering_and_body_change_rejected(self):
        for mode in ['offset', 'variant', 'field', 'content']:
            values = fixture()
            if mode == 'content': values[0]['content'] += '额外剧情'
            else: values[1]['occurrences'][0][{'offset': 'start', 'variant': 'variant', 'field': 'field'}[mode]] = {'offset': 1, 'variant': '顾清禾', 'field': 'notes.0'}[mode]
            with self.subTest(mode=mode), self.assertRaises(assertions.InvalidNameAssertion): self.check(values)

    def test_replay_rejects_mutated_after_body_plan_decision_and_proof_flags(self):
        values = fixture(); proof = self.check(values)
        for mode in ['body', 'afterBody', 'patches', 'decision', 'status', 'factualAccuracyVerified']:
            changed = deepcopy(proof)
            if mode in ['body', 'afterBody']: changed[mode]['notes'].append('伪改备注')
            elif mode == 'patches': changed[mode][0]['canonicalName'] = '顾清禾'
            elif mode == 'decision': changed[mode]['decisions'][0]['reason'] = '另一个回答'
            elif mode == 'status': changed[mode] = 'completed'
            else: changed[mode] = True
            with self.subTest(mode=mode), self.assertRaises(assertions.InvalidNameAssertion):
                assertions.replay_name_assertion(changed, values[0], values[2], values[3])

    def test_request_contains_exact_material_and_is_not_blind_transcription(self):
        values = fixture(); prompt, schema = assertions.name_assertion_request(values[1], values[2], values[3])
        material = json.loads(prompt.split('<name_assertion_material>\n')[1].split('\n</name_assertion_material>')[0])
        self.assertEqual(material['group'], values[1]); self.assertEqual(material['frames'], values[2])
        self.assertEqual(material['nameTexts'], values[3]); self.assertEqual(schema['properties']['kind']['enum'], [assertions.RESPONSE_KIND])
        self.assertIn('目标集完整原视频', prompt)


class ReadOnlyRealFixtureCoverage(unittest.TestCase):
    def test_all_source_name_body_spans_in_real_fixture_are_obligations_including_singletons(self):
        default = HERE.parents[1] / 'identity-delivery-recovery-candidate/tests/r4-recovery-input-private.json'
        path = Path(os.environ.get('OUTLINE_NAME_ASSERTION_PRIVATE_FIXTURE', str(default)))
        if not path.is_file(): self.skipTest('Optional captured private real fixture is not installed')
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        data = json.loads(path.read_text()); run = data['runs'][data['runId']]
        source = {row['observation']['episode']: row['observation'] for row in run['checkpoints'].values()
                  if isinstance(row.get('observation'), dict) and 'persons' in row['observation']}
        bodies = {int(key): value for key, value in run['episodes'].items()}
        self.assertEqual(set(source), set(bodies))
        groups = assertions.discover_name_obligations(source, bodies)
        actual = {(row['episode'], row['field'], row['start'], row['end'], row['variant'])
                  for group in groups for row in group['occurrences']}
        source_rows, eligible = assertions._people(source)
        references = {row['person']['name'] for row in source_rows}
        required = {(episode, field, start, end, name) for episode, original in bodies.items()
                    for field in assertions.BODY_FIELDS
                    for start, end, name in identity._literal_spans(original[field], references) if name in eligible}
        self.assertTrue(required); self.assertTrue(required.issubset(actual))
        old_variants = {name for group in identity.discover_conflicts(source,
            {ep: {field: value[field] for field in assertions.BODY_FIELDS} for ep, value in bodies.items()})
                        for name in group['variants']}
        singleton_spans = {row for row in required if row[-1] not in old_variants}
        self.assertTrue(singleton_spans); self.assertTrue(singleton_spans.issubset(actual))
        self.assertTrue(all(row[1] in assertions.BODY_FIELDS for row in actual))
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)
        self.assertLessEqual(len(actual), assertions.MAX_OCCURRENCES)


if __name__ == '__main__':
    unittest.main()
