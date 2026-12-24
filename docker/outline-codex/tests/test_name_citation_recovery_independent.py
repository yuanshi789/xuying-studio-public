"""Independent citation-only controls; synthetic fixtures and zero model calls."""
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
import desktop_name_assertions as legacy
import desktop_name_evidence as evidence
import desktop_name_citation_recovery as citation
import desktop_identity_name_evidence as name_text
import validation as v


def image(identifier, episode=1, second=9.0):
    return {'frameId': identifier, 'episode': episode, 'timeSeconds': second,
        'sha256': hashlib.sha256(identifier.encode()).hexdigest(),
        'videoSha256': hashlib.sha256(str(episode).encode()).hexdigest()}


def text(frame, *blocks, uncertain=False):
    return {'kind': 'identity_name_text', 'frameKey': name_text.frame_key(frame),
        'imageSha256': frame['sha256'], 'visibleTexts': list(blocks), 'uncertain': uncertain}


def setup_fixture():
    before = {'episode': 1, 'summary': '林昭远来电。', 'synopsis': '林昭远来电。',
        'content': '林昭远来电。', 'notes': ['历史备注保留']}
    sources = {1: {'persons': [{'name': '林昭远', 'description': '来电者',
        'nameEvidence': '00:09 字幕林昭远'}]},
        2: {'persons': [{'name': '顾清禾', 'description': '另一人物',
        'nameEvidence': '00:10 字幕顾清禾'}]}}
    group, = legacy.discover_name_obligations(sources, {1: before})
    group['sourcePersons'] = legacy.source_person_candidates(sources)
    group = legacy._bind_group(group)
    frames = [image('old-empty', 1, 9.0), image('new-name', 1, 9.5), image('scene', 1, 6.0)]
    texts = {'old-empty': text(frames[0]), 'new-name': text(frames[1], '快联系顾清禾吧')}
    raw = {'kind': evidence.RESPONSE_KIND, 'targetEpisode': 1, 'decisions': [
        {'occurrenceId': row['occurrenceId'], 'resolution': 'supported',
         'canonicalName': '顾清禾', 'referenceKind': 'mention', 'nameKind': 'full_name',
         'nameEvidence': [{'frameId': 'old-empty', 'timeSeconds': 9.0, 'quote': '顾清禾',
             'nameStart': 0, 'nameEnd': 3}],
         'sceneEvidence': [{'frameId': 'scene', 'timeSeconds': 6.0, 'quote': '人物接到来电'}],
         'reason': '真实视频已决定该位置是被提及人，原取图未遇字幕。'} for row in group['occurrences']]}
    response = {'kind': citation.RESPONSE_KIND, 'targetEpisode': 1,
        'parentResultSHA256': v.digest(raw), 'citations': [
        {'occurrenceId': row['occurrenceId'], 'nameEvidence': [
            {'frameId': 'new-name', 'timeSeconds': 9.5, 'quote': '快联系顾清禾吧',
             'nameStart': 3, 'nameEnd': 6}]} for row in group['occurrences']]}
    return before, group, frames, texts, raw, response


class CitationSemanticFreezeControls(unittest.TestCase):
    def test_citation_merge_preserves_every_original_field_and_notes(self):
        before, group, frames, texts, raw, response = setup_fixture()
        original, sent = deepcopy(raw), deepcopy(response)
        merged = citation.merge(raw, response)
        self.assertEqual(citation.frozen(merged), citation.frozen(raw))
        self.assertEqual(raw, original)
        self.assertEqual(response, sent)
        result = evidence.validate(merged, group, before, frames, texts)
        self.assertEqual(result['body']['content'], '顾清禾来电。')
        self.assertEqual(result['body']['notes'], before['notes'])
        self.assertFalse(result['factualAccuracyVerified'])
        for old, new in zip(raw['decisions'], merged['decisions']):
            self.assertEqual({k: x for k, x in old.items() if k != 'nameEvidence'},
                {k: x for k, x in new.items() if k != 'nameEvidence'})

    def test_new_response_cannot_supply_semantic_scene_or_reason_fields(self):
        _, _, _, _, raw, response = setup_fixture()
        for field in ('canonicalName', 'resolution', 'referenceKind', 'nameKind', 'sceneEvidence', 'reason'):
            with self.subTest(field=field):
                forged = deepcopy(response)
                forged['citations'][0][field] = deepcopy(raw['decisions'][0][field])
                with self.assertRaises(ValueError): citation.merge(raw, forged)

    def test_new_response_cannot_supply_extra_top_level_fields(self):
        _, _, _, _, raw, response = setup_fixture()
        response['decisions'] = deepcopy(raw['decisions'])
        with self.assertRaises(ValueError): citation.merge(raw, response)

    def test_parent_target_digest_and_integer_type_are_strict(self):
        _, _, _, _, raw, response = setup_fixture()
        for field, value in (('targetEpisode', 2), ('targetEpisode', True),
                ('parentResultSHA256', 'f' * 64), ('kind', evidence.RESPONSE_KIND)):
            with self.subTest(field=field, value=value):
                forged = {**deepcopy(response), field: value}
                with self.assertRaises(ValueError): citation.merge(raw, forged)

    def test_all_occurrences_exactly_once_required(self):
        _, _, _, _, raw, response = setup_fixture()
        for mode in ('missing', 'duplicate', 'unknown'):
            forged = deepcopy(response)
            if mode == 'missing': forged['citations'].pop()
            elif mode == 'duplicate': forged['citations'][-1] = deepcopy(forged['citations'][0])
            else: forged['citations'][0]['occurrenceId'] = 'unknown'
            with self.subTest(mode=mode), self.assertRaises(ValueError): citation.merge(raw, forged)

    def test_raw_parent_change_cannot_reuse_existing_citation_response(self):
        _, _, _, _, raw, response = setup_fixture()
        for field, value in (('canonicalName', '顾清合'), ('referenceKind', 'on_screen'),
                ('nameKind', 'screen_alias'), ('reason', '改变原解释')):
            modified = deepcopy(raw)
            modified['decisions'][0][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError): citation.merge(modified, response)

    def test_unresolved_parent_cannot_enter_citation_only_request(self):
        _, _, frames, texts, raw, _ = setup_fixture()
        raw['decisions'][0].update(resolution='unresolved', canonicalName='',
            referenceKind='unresolved', nameKind='unresolved', nameEvidence=[], sceneEvidence=[])
        with self.assertRaises(ValueError):
            citation.request({'parentDecision': raw, 'frames': frames, 'nameTexts': texts})

    def test_wire_schema_exposes_citations_only_not_new_story_decisions(self):
        _, _, frames, texts, raw, _ = setup_fixture()
        prompt, schema = citation.request({'parentDecision': raw, 'frames': frames, 'nameTexts': texts})
        item = schema['properties']['citations']['items']
        self.assertEqual(set(item['properties']), {'occurrenceId', 'nameEvidence'})
        self.assertFalse(item['additionalProperties'])
        self.assertIn('<name_citation_material>', prompt)
        self.assertEqual(schema['properties']['parentResultSHA256']['enum'], [v.digest(raw)])


class CitationPixelAndNavigationControls(unittest.TestCase):
    def test_only_complete_valid_semantics_with_missing_pixel_text_raise_recoverable_type(self):
        before, group, frames, texts, raw, _ = setup_fixture()
        with self.assertRaises(evidence.MissingNameText):
            evidence.validate(raw, group, before, frames, texts)
        cases = [('canonicalName', '男子'), ('referenceKind', 'unknown'),
            ('nameKind', 'nickname'), ('sceneEvidence', [{'frameId': 'not-attached',
                'timeSeconds': 6.0, 'quote': '错误场景'}])]
        for field, value in cases:
            forged = deepcopy(raw)
            forged['decisions'][-1][field] = value
            with self.subTest(field=field):
                try:
                    evidence.validate(forged, group, before, frames, texts)
                except evidence.MissingNameText:
                    self.fail('Other invalid semantic fields must veto paid citation recovery')
                except ValueError:
                    pass
                else:
                    self.fail('Invalid parent decision was accepted')

    def test_missing_text_does_not_hide_omitted_occurrence_or_changed_scene_time(self):
        before, group, frames, texts, raw, _ = setup_fixture()
        for mode in ('missing-occurrence', 'scene-time', 'name-span'):
            forged = deepcopy(raw)
            if mode == 'missing-occurrence': forged['decisions'].pop()
            elif mode == 'scene-time': forged['decisions'][-1]['sceneEvidence'][0]['timeSeconds'] = 6.1
            else: forged['decisions'][-1]['nameEvidence'][0]['nameStart'] = True
            with self.subTest(mode=mode):
                try:
                    evidence.validate(forged, group, before, frames, texts)
                except evidence.MissingNameText:
                    self.fail('Only missing exact pixel text may trigger a paid recovery')
                except ValueError:
                    pass
                else:
                    self.fail('Invalid response was accepted')

    def test_final_validation_still_rejects_unseen_name_or_changed_timestamp(self):
        before, group, frames, texts, raw, response = setup_fixture()
        for field, value in (('timeSeconds', 9.6), ('quote', '顾清禾'),
                ('nameStart', True), ('nameEnd', 99), ('frameId', 'old-empty')):
            forged = deepcopy(response)
            forged['citations'][0]['nameEvidence'][0][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                evidence.validate(citation.merge(raw, forged), group, before, frames, texts)

    def test_mention_cannot_borrow_other_episode_name_pixels(self):
        before, group, frames, texts, raw, response = setup_fixture()
        frames[1] = image('new-name', 2, 9.5)
        texts['new-name'] = text(frames[1], '快联系顾清禾吧')
        self.assertTrue(all(not items for items in citation.supports(raw, frames, texts).values()))
        with self.assertRaises(ValueError):
            evidence.validate(citation.merge(raw, response), group, before, frames, texts)

    def test_support_does_not_join_separate_visible_blocks(self):
        _, _, frames, texts, raw, _ = setup_fixture()
        texts['new-name'] = text(frames[1], '顾', '清禾')
        self.assertTrue(all(not items for items in citation.supports(raw, frames, texts).values()))

    def test_clear_blocks_are_reusable_when_other_blurry_text_is_omitted(self):
        _, _, frames, texts, raw, _ = setup_fixture()
        texts['new-name']['uncertain'] = True
        self.assertTrue(all(items for items in citation.supports(raw, frames, texts).values()))

    def test_support_must_cover_each_distinct_frozen_name(self):
        _, _, frames, texts, raw, _ = setup_fixture()
        raw['decisions'][1]['canonicalName'] = '苏晚晴'
        found = citation.supports(raw, frames, texts)
        self.assertTrue(found[raw['decisions'][0]['occurrenceId']])
        self.assertFalse(found[raw['decisions'][1]['occurrenceId']])

    def test_fixed_offsets_are_exact_and_do_not_clamp_or_escape_video(self):
        _, _, frames, _, raw, _ = setup_fixture()
        frames[0]['timeSeconds'] = .2
        for row in raw['decisions']: row['nameEvidence'][0]['timeSeconds'] = .2
        found = citation.candidates(raw, frames, 1.0)
        self.assertEqual(found, [{'timeSeconds': .7, 'anchorTimeSeconds': .2,
            'offsetSeconds': .5, 'origin': 'program-neighbor-search'}])

    def test_multiple_anchors_are_interleaved_and_deduplicated(self):
        _, _, frames, _, raw, _ = setup_fixture()
        frames.append(image('second-anchor', 1, 12.0))
        raw['decisions'][1]['nameEvidence'][0].update(frameId='second-anchor', timeSeconds=12.0)
        found = citation.candidates(raw, frames, 20.0)
        self.assertEqual([row['timeSeconds'] for row in found[:4]], [8.5, 11.5, 9.5, 12.5])
        self.assertEqual(len({row['timeSeconds'] for row in found}), len(found))
        self.assertTrue(all(row['origin'] == 'program-neighbor-search' for row in found))
        self.assertTrue(all(abs(row['offsetSeconds']) <= 2 for row in found))

    def test_cross_episode_anchor_does_not_authorize_target_neighbor_search(self):
        _, _, frames, _, raw, _ = setup_fixture()
        frames[0] = image('old-empty', 2, 9.0)
        self.assertEqual(citation.candidates(raw, frames, 20.0), [])


if __name__ == '__main__':
    unittest.main()
