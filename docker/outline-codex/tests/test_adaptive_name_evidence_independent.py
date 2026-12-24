"""Independent adversarial controls; synthetic media, no external requests.

The legacy wire hashes were measured from the deployed 9884905f baseline.
They protect real consumed requests from being reinterpreted by a new prompt.
"""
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
import desktop_name_assertion_runtime as old_runtime
import desktop_identity_name_evidence as text_protocol
import desktop_name_evidence as adaptive


def fixture():
    before = {'episode': 1, 'summary': '林昭远打来电话。', 'synopsis': '林昭远打来电话。',
              'content': '林昭远打来电话。', 'notes': ['保留历史备注']}
    sources = {1: {'persons': [{'name': '林昭远', 'description': '年轻男子',
                               'nameEvidence': '00:03 字幕称呼林昭远'}]},
               2: {'persons': [{'name': '顾清禾', 'description': '年轻男子',
                               'nameEvidence': '00:03 字幕称呼顾清禾'}]}}
    group, = legacy.discover_name_obligations(sources, {1: before})
    group['sourcePersons'] = legacy.source_person_candidates(sources)
    group = legacy._bind_group(group)
    frames = [frame('scene', 1), frame('name', 2)]
    texts = {'name': transcription(frames[1], '顾清禾')}
    return before, group, frames, texts


def frame(identifier, episode=1, second=3.25):
    return {'frameId': identifier, 'episode': episode, 'timeSeconds': second,
            'sha256': hashlib.sha256(identifier.encode()).hexdigest(),
            'videoSha256': hashlib.sha256(str(episode).encode()).hexdigest()}


def transcription(image, *texts):
    return {'kind': 'identity_name_text', 'frameKey': text_protocol.frame_key(image),
            'imageSha256': image['sha256'], 'visibleTexts': list(texts), 'uncertain': False}


class LegacyWireCompatibility(unittest.TestCase):
    def test_deployed_v1_prompt_and_schema_remain_byte_identical(self):
        _body, group, frames, texts = fixture()
        prompt, schema = legacy.name_assertion_request(group, frames, texts)
        self.assertEqual(hashlib.sha256(prompt.encode()).hexdigest(),
                         'b87eb0121695bfedeaaf2c14a0a5eb8e71e9c304856b6e48ff7e2d924452df2d')
        self.assertEqual(hashlib.sha256(json.dumps(schema, ensure_ascii=False,
            sort_keys=True, separators=(',', ':')).encode()).hexdigest(),
            'a7127e9f97d742cd2252aba777ce2944c6ecdf8cbc7172e53836098853d74d43')

    def test_recovery_does_not_increase_consumed_v1_request_limits(self):
        self.assertEqual(old_runtime.KEY, 'desktop-name-assertion-v1')
        self.assertEqual(old_runtime.MAX_VIDEO_REQUESTS_PER_TARGET, 2)
        self.assertEqual(old_runtime.MAX_TEXT_REQUESTS_PER_PIXEL, 2)
        self.assertEqual(old_runtime.MAX_CITATION_PIXELS_PER_TARGET, 6)


def adaptive_fixture(*, canonical='顾清禾', name_kind='full_name', reference='on_screen',
                     caption=None, name_episode=2):
    before, group, frames, _texts = fixture()
    frames[1] = frame('name', name_episode)
    caption = canonical if caption is None else caption
    texts = {'name': transcription(frames[1], caption)}
    start = caption.find(canonical)
    raw = {'kind': 'name_evidence_patch_v1', 'targetEpisode': 1, 'decisions': [
        {'occurrenceId': row['occurrenceId'], 'resolution': 'supported',
         'canonicalName': canonical, 'referenceKind': reference, 'nameKind': name_kind,
         'nameEvidence': [{'frameId': 'name', 'timeSeconds': 3.25, 'quote': caption,
                           'nameStart': start, 'nameEnd': start + len(canonical)}],
         'sceneEvidence': [{'frameId': 'scene', 'timeSeconds': 3.25, 'quote': '人物接听电话'}],
         'reason': '合成目标视频语义与独立原图字块逐位置绑定。'}
        for row in group['occurrences']]}
    return before, group, frames, texts, raw


def prior_verdict(group, *, canonical='顾清禾', reference='on_screen'):
    return {'kind': legacy.RESPONSE_KIND, 'targetEpisode': group['targetEpisode'], 'decisions': [
        {'occurrenceId': row['occurrenceId'], 'resolution': 'supported',
         'canonicalName': canonical, 'referenceKind': reference,
         'evidence': [{'frameId': 'name', 'quote': canonical},
                      {'frameId': 'scene', 'quote': '人物接听电话'}],
         'reason': '原已付费目标视频语义判断。'} for row in group['occurrences']]}


def citation_fixture():
    values = adaptive_fixture(reference='mention')
    image = frame('new-target-caption', 1, 4.0)
    values[2].append(image)
    values[3][image['frameId']] = transcription(image, '顾清禾')
    for row in values[4]['decisions']:
        row['nameEvidence'][0].update(frameId=image['frameId'], timeSeconds=4.0)
    return values


class IndependentPixelSpanControls(unittest.TestCase):
    def check(self, values, prior=None):
        before, group, frames, texts, raw = values
        return adaptive.validate(raw, group, before, frames, texts, prior=prior)

    def reject(self, values, prior=None):
        with self.assertRaises(ValueError):
            self.check(values, prior)

    def test_contiguous_spelling_inside_natural_caption_is_supported(self):
        values = adaptive_fixture(caption='顾清禾那小子组了个局')
        original = deepcopy(values)
        result = self.check(values)
        self.assertEqual(result['unresolvedOccurrenceIds'], [])
        self.assertEqual(result['body']['content'], '顾清禾打来电话。')
        self.assertEqual(result['body']['notes'], values[0]['notes'])
        self.assertEqual(values, original)
        self.assertFalse(result['factualAccuracyVerified'])

    def test_program_does_not_join_separate_text_blocks_into_name(self):
        values = adaptive_fixture()
        values[3]['name']['visibleTexts'] = ['顾', '清禾']
        self.reject(values)

    def test_program_does_not_join_name_across_separate_images(self):
        values = adaptive_fixture()
        values[2].append(frame('name-tail', 2, 4.0))
        values[3]['name']['visibleTexts'] = ['顾']
        values[3]['name-tail'] = transcription(values[2][-1], '清禾')
        for row in values[4]['decisions']:
            row['nameEvidence'] = [
                {'frameId': 'name', 'timeSeconds': 3.25, 'quote': '顾', 'nameStart': 0, 'nameEnd': 1},
                {'frameId': 'name-tail', 'timeSeconds': 4.0, 'quote': '清禾', 'nameStart': 0, 'nameEnd': 2}]
        self.reject(values)

    def test_model_cannot_remove_whitespace_inside_visible_name(self):
        for caption in ('顾 清禾', '顾清\n禾'):
            values = adaptive_fixture()
            values[3]['name']['visibleTexts'] = [caption]
            for row in values[4]['decisions']:
                row['nameEvidence'][0]['quote'] = caption
                row['nameEvidence'][0]['nameEnd'] = len(caption)
            with self.subTest(caption=caption):
                self.reject(values)

    def test_model_cannot_rewrite_or_crop_blindly_read_quote(self):
        values = adaptive_fixture()
        values[3]['name']['visibleTexts'] = ['请联系顾清禾']
        self.reject(values)

    def test_name_span_cannot_select_other_visible_characters(self):
        values = adaptive_fixture(caption='请联系顾清禾')
        for row in values[4]['decisions']:
            row['nameEvidence'][0]['nameStart'] = 0
            row['nameEvidence'][0]['nameEnd'] = 3
        self.reject(values)

    def test_negative_boolean_and_out_of_range_spans_are_rejected(self):
        for start, end in ((-1, 3), (0, 99), (True, 3), (0, False), (0.0, 3), (3, 0)):
            values = adaptive_fixture()
            for row in values[4]['decisions']:
                row['nameEvidence'][0].update(nameStart=start, nameEnd=end)
            with self.subTest(span=(start, end)):
                self.reject(values)

    def test_known_longer_name_cannot_be_sliced_into_short_alias(self):
        values = adaptive_fixture(canonical='清禾', name_kind='screen_alias', caption='顾清禾')
        self.reject(values)

    def test_actual_screen_alias_needs_visible_pixels_not_source_claim(self):
        values = adaptive_fixture(canonical='小顾', name_kind='screen_alias', caption='小顾过来')
        result = self.check(values)
        self.assertEqual(result['body']['content'], '小顾打来电话。')
        values[3]['name']['visibleTexts'] = ['年轻男子接听电话']
        self.reject(values)

    def test_alias_cannot_be_upgraded_to_unseen_full_name(self):
        values = adaptive_fixture()
        values[3]['name']['visibleTexts'] = ['小顾']
        self.reject(values)

    def test_forged_transcription_frame_binding_is_rejected(self):
        for field in ('imageSha256', 'frameKey'):
            values = adaptive_fixture()
            values[3]['name'][field] = 'f' * 64
            with self.subTest(field=field):
                self.reject(values)

    def test_omitted_unreadable_text_does_not_veto_individually_clear_blocks(self):
        # The existing blind-text contract uses uncertain for other omitted
        # blurry text. visibleTexts still contains only individually clear
        # blocks; changing that meaning would break authenticated old reads.
        values = adaptive_fixture()
        values[3]['name']['uncertain'] = True
        self.assertEqual(self.check(values)['unresolvedOccurrenceIds'], [])
        values[3]['name']['visibleTexts'] = []
        self.reject(values)

    def test_attached_frame_requires_exact_timestamp(self):
        values = adaptive_fixture()
        for row in values[4]['decisions']:
            row['nameEvidence'][0]['timeSeconds'] = 3.5
        self.reject(values)

    def test_dynamic_timestamp_uses_actual_target_frame(self):
        values = adaptive_fixture(reference='mention', name_episode=1)
        values[2][1]['timeSeconds'] = 4.0
        values[3]['name'] = transcription(values[2][1], '顾清禾')
        for row in values[4]['decisions']:
            row['nameEvidence'][0]['frameId'] = ''
            row['nameEvidence'][0]['timeSeconds'] = 4.0
        self.assertEqual(self.check(values)['unresolvedOccurrenceIds'], [])

    def test_dynamic_timestamp_cannot_borrow_other_episode_frame(self):
        values = adaptive_fixture(reference='mention', name_episode=2)
        for row in values[4]['decisions']:
            row['nameEvidence'][0]['frameId'] = ''
        self.reject(values)

    def test_mention_cannot_use_only_cross_episode_spelling(self):
        self.reject(adaptive_fixture(reference='mention', name_episode=2))

    def test_mention_accepts_target_caption_even_when_character_is_offscreen(self):
        values = adaptive_fixture(reference='mention', name_episode=1, caption='请给顾清禾打电话')
        self.assertEqual(self.check(values)['unresolvedOccurrenceIds'], [])

    def test_on_screen_requires_target_scene_in_addition_to_name_pixels(self):
        values = adaptive_fixture()
        for row in values[4]['decisions']:
            row['sceneEvidence'] = []
        self.reject(values)

    def test_unknown_missing_and_duplicate_occurrence_ids_are_rejected(self):
        for mode in ('unknown', 'missing', 'duplicate'):
            values = adaptive_fixture()
            rows = values[4]['decisions']
            if mode == 'unknown':
                rows[0]['occurrenceId'] = 'invented-span'
            elif mode == 'missing':
                rows.pop()
            else:
                rows[-1] = deepcopy(rows[0])
            with self.subTest(mode=mode):
                self.reject(values)

    def test_one_unresolved_occurrence_prevents_partial_body_rewrite(self):
        values = adaptive_fixture()
        values[4]['decisions'][0].update(resolution='unresolved', canonicalName='',
            referenceKind='unresolved', nameKind='unresolved', nameEvidence=[], sceneEvidence=[])
        result = self.check(values)
        self.assertEqual(result['body'], values[0])
        self.assertEqual(result['patches'], [])
        self.assertEqual(len(result['unresolvedOccurrenceIds']), 1)

    def test_unresolved_occurrence_cannot_hide_claimed_name_evidence(self):
        values = adaptive_fixture()
        values[4]['decisions'][0].update(resolution='unresolved', canonicalName='',
            referenceKind='unresolved', nameKind='unresolved')
        self.reject(values)


class IndependentCitationOnlyControls(unittest.TestCase):
    check = IndependentPixelSpanControls.check
    reject = IndependentPixelSpanControls.reject
    def test_citation_only_accepts_matching_real_semantic_projection(self):
        values = citation_fixture()
        prior = prior_verdict(values[1], reference='mention')
        result = self.check(values, prior)
        self.assertEqual(result['unresolvedOccurrenceIds'], [])
        self.assertEqual(adaptive.semantic_projection(values[4]), adaptive.semantic_projection(prior))

    def test_citation_only_cannot_change_old_name(self):
        values = citation_fixture()
        prior = prior_verdict(values[1], canonical='林昭远', reference='mention')
        self.reject(values, prior)

    def test_citation_only_cannot_change_on_screen_vs_mention(self):
        values = citation_fixture()
        prior = prior_verdict(values[1], reference='on_screen')
        self.reject(values, prior)

    def test_citation_only_cannot_turn_prior_unresolved_into_supported(self):
        values = citation_fixture()
        prior = prior_verdict(values[1], reference='mention')
        prior['decisions'][0].update(resolution='unresolved', canonicalName='',
            referenceKind='unresolved', evidence=[])
        self.reject(values, prior)

    def test_citation_only_cannot_omit_original_target_scene(self):
        values = citation_fixture()
        prior = prior_verdict(values[1], reference='mention')
        for row in values[4]['decisions']:
            row['sceneEvidence'] = []
        self.reject(values, prior)

    def test_citation_only_cannot_rewrite_original_target_scene_quote(self):
        values = citation_fixture()
        prior = prior_verdict(values[1], reference='mention')
        for row in values[4]['decisions']:
            row['sceneEvidence'][0]['quote'] = '未经旧模型确认的新场景'
        self.reject(values, prior)

    def test_citation_only_cannot_reuse_prior_from_another_episode(self):
        values = citation_fixture()
        prior = prior_verdict(values[1], reference='mention')
        prior['targetEpisode'] = 2
        self.reject(values, prior)


class IndependentDynamicPixelControls(unittest.TestCase):
    def test_citation_only_cannot_request_new_pixels(self):
        values = citation_fixture()
        values[4]['decisions'][0]['nameEvidence'][0]['frameId'] = ''
        with self.assertRaises(ValueError):
            adaptive.new_times(values[4], {'mode': 'citation-only'}, 10.0)

    def test_video_dynamic_pixels_reject_nonfinite_boolean_and_outside_duration(self):
        for second in (float('inf'), float('nan'), -0.5, True, 10.0, 11.0):
            values = adaptive_fixture()
            values[4]['decisions'][0]['nameEvidence'][0].update(frameId='', timeSeconds=second)
            with self.subTest(second=second), self.assertRaises(ValueError):
                adaptive.new_times(values[4], {'mode': 'video'}, 10.0)

    def test_reused_dynamic_pixel_is_counted_once(self):
        values = adaptive_fixture()
        for row in values[4]['decisions']:
            row['nameEvidence'][0].update(frameId='', timeSeconds=4.0)
        self.assertEqual(adaptive.new_times(values[4], {'mode': 'video'}, 10.0), [4.0])

    def test_more_than_twelve_dynamic_pixels_fail_without_silent_truncation(self):
        values = adaptive_fixture()
        values[4]['decisions'] = [deepcopy(row) for row in values[4]['decisions'] * 3]
        for index, row in enumerate(values[4]['decisions']):
            row['nameEvidence'] = [dict(row['nameEvidence'][0], frameId='', timeSeconds=2.0 * index),
                                   dict(row['nameEvidence'][0], frameId='', timeSeconds=2.0 * index + 1)]
        with self.assertRaises(ValueError):
            adaptive.new_times(values[4], {'mode': 'video'}, 50.0)


if __name__ == '__main__':
    unittest.main()
