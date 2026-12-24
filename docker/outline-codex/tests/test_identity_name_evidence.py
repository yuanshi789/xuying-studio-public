import copy
import unittest

from desktop_identity_name_evidence import (InvalidNameEvidence, frame_key,
    name_evidence_plan, name_text_cache_key, single_frame_request,
    validate_evidence_only_revision, validate_name_text, verified_name_links)


def frame(fid, episode, second, video='a', image='b'):
    return {'frameId': fid, 'episode': episode, 'timeSeconds': second,
        'videoSha256': video * 64, 'sha256': image * 64, 'path': '/ignored/' + fid}


class NameEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.frames = [frame('name', 1, 1), frame('adjacent', 1, 2, image='c'),
            frame('far', 1, 10, image='d'), frame('other-video', 1, 1.5, video='e'),
            frame('scene', 3, 30, video='f', image='1')]
        self.group = {'id': 'group', 'targetEpisode': 3,
            'variants': ['王小青', '赵紫宁'],
            'allowedFrameIds': [f['frameId'] for f in self.frames],
            'candidateSourcePersons': [{'episode': 1, 'person': {'name': '王小青'}},
                {'episode': 3, 'person': {'name': '赵紫宁'}}]}
        self.raw = {'groupId': 'group', 'resolution': 'contextual_people', 'canonicalName': '',
            'reason': '原视频可见目标动作，姓名来源另有原图。',
            'evidence': [{'frameId': 'name', 'quote': '王小青'}],
            'occurrences': [{'occurrenceId': 'o1', 'canonicalName': '王小青',
                'evidence': [{'frameId': 'name', 'quote': '王小青'},
                    {'frameId': 'scene', 'quote': '女子坐下'}]}]}
        self.result = self.transcription(self.frames[1], ['王小青', '房屋销售'])

    def transcription(self, image, texts, uncertain=False):
        return {'kind': 'identity_name_text', 'frameKey': frame_key(image),
            'imageSha256': image['sha256'], 'visibleTexts': texts, 'uncertain': uncertain}

    def revised(self, target='adjacent'):
        output = copy.deepcopy(self.raw)
        output['evidence'][0]['frameId'] = target
        output['occurrences'][0]['evidence'][0]['frameId'] = target
        return output

    def test_prompt_is_blind_to_expected_names_and_source_narrative(self):
        prompt, schema = single_frame_request(self.frames[0])
        self.assertNotIn('王小青', prompt)
        self.assertNotIn('赵紫宁', prompt)
        self.assertNotIn('person', str(schema))
        self.assertNotIn(self.frames[0]['path'], prompt)
        self.assertEqual(schema['properties']['frameKey']['enum'], [frame_key(self.frames[0])])

    def test_stable_cache_key_ignores_path_and_id_but_binds_source(self):
        image = self.frames[0]
        copied = {**image, 'frameId': 'next-run-name', 'path': '/next-run/frame.png'}
        self.assertEqual(frame_key(image), frame_key(copied))
        self.assertEqual(name_text_cache_key(image, 'gemini-model'), name_text_cache_key(copied, 'gemini-model'))
        self.assertNotEqual(name_text_cache_key(image, 'gemini-model'), name_text_cache_key(image, 'other-model'))
        for field, value in [('timeSeconds', 1.5), ('episode', 2), ('sha256', '2'*64), ('videoSha256', '3'*64)]:
            self.assertNotEqual(frame_key(image), frame_key({**image, field: value}))

    def test_candidates_are_only_attached_same_video_neighboring_images(self):
        plan = name_evidence_plan(self.raw, self.group, self.frames)
        self.assertEqual(plan['claims'], [{'name': '王小青', 'originalFrameId': 'name',
            'candidateFrameIds': ['name', 'adjacent']}])
        self.assertEqual([f['frameId'] for f in plan['frames']], ['name', 'adjacent'])

    def test_unselected_role_label_in_visual_observation_does_not_request_transcription(self):
        group = copy.deepcopy(self.group)
        group['candidateSourcePersons'].append({'episode': 3, 'person': {'name': '护士'}})
        raw = copy.deepcopy(self.raw)
        raw['evidence'].append({'frameId': 'scene', 'quote': '护士站在女子旁边'})
        plan = name_evidence_plan(raw, group, self.frames)
        self.assertEqual({item['name'] for item in plan['claims']}, {'王小青'})

    def test_source_episode_cannot_be_invented(self):
        raw = copy.deepcopy(self.raw)
        raw['evidence'][0]['frameId'] = 'scene'
        with self.assertRaises(InvalidNameEvidence):
            name_evidence_plan(raw, self.group, self.frames)

    def test_scene_only_noop_needs_no_single_image_calls(self):
        raw = copy.deepcopy(self.raw)
        raw['occurrences'][0]['canonicalName'] = '赵紫宁'
        raw['evidence'] = [{'frameId': 'scene', 'quote': '女子坐下'}]
        raw['occurrences'][0]['evidence'] = copy.deepcopy(raw['evidence'])
        plan = name_evidence_plan(raw, self.group, self.frames)
        self.assertEqual(plan['claims'], [])
        self.assertEqual(plan['frames'], [])
        self.assertEqual(validate_evidence_only_revision(raw, raw, self.group, self.frames, {}), raw)

    def test_empty_plan_cannot_authorize_new_full_name_quote(self):
        raw = copy.deepcopy(self.raw)
        raw['evidence'] = [{'frameId': 'scene', 'quote': '女子坐下'}]
        raw['occurrences'][0]['evidence'] = copy.deepcopy(raw['evidence'])
        with self.assertRaises(InvalidNameEvidence):
            validate_evidence_only_revision(raw, self.revised(), self.group, self.frames, {})

    def test_frame_shape_rejects_nonfinite_time_and_wrong_hash(self):
        for key, value in [('timeSeconds', float('nan')), ('timeSeconds', True), ('sha256', 'not-a-hash')]:
            with self.assertRaises(InvalidNameEvidence):
                frame_key({**self.frames[0], key: value})

    def test_transcription_must_match_image_and_have_exact_shape(self):
        for change in [{'imageSha256': '3'*64}, {'frameKey': '4'*64}, {'extra': '王小青'},
                {'uncertain': 'false'}, {'visibleTexts': [123]}, {'visibleTexts': ['']}]:
            with self.assertRaises(InvalidNameEvidence):
                validate_name_text({**self.result, **change}, self.frames[1])

    def test_uncertain_omitted_text_cannot_authorize_name(self):
        plan = name_evidence_plan(self.raw, self.group, self.frames)
        result = self.transcription(self.frames[1], [], uncertain=True)
        links = verified_name_links(plan, {frame_key(self.frames[1]): result})
        self.assertEqual(links[0]['verifiedFrameIds'], [])

    def test_unclear_watermark_does_not_invalidate_confirmed_name_card(self):
        plan = name_evidence_plan(self.raw, self.group, self.frames)
        result = self.transcription(self.frames[1], ['王小青'], uncertain=True)
        links = verified_name_links(plan, {frame_key(self.frames[1]): result})
        self.assertEqual(links[0]['verifiedFrameIds'], ['adjacent'])

    def test_separate_text_blocks_cannot_be_joined_into_name(self):
        plan = name_evidence_plan(self.raw, self.group, self.frames)
        result = self.transcription(self.frames[1], ['王小', '青'])
        links = verified_name_links(plan, {frame_key(self.frames[1]): result})
        self.assertEqual(links[0]['verifiedFrameIds'], [])

    def test_vertical_whitespace_in_same_block_can_be_read(self):
        plan = name_evidence_plan(self.raw, self.group, self.frames)
        result = self.transcription(self.frames[1], ['王\n小\n青'])
        links = verified_name_links(plan, {frame_key(self.frames[1]): result})
        self.assertEqual(links[0]['verifiedFrameIds'], ['adjacent'])

    def test_matching_name_on_unrelated_same_episode_frame_is_not_usable(self):
        results = {frame_key(self.frames[2]): self.transcription(self.frames[2], ['王小青'])}
        with self.assertRaises(InvalidNameEvidence):
            validate_evidence_only_revision(self.raw, self.revised('far'), self.group, self.frames, results)

    def test_actual_evidence_revision_keeps_raw_decision_immutable(self):
        before = copy.deepcopy(self.raw)
        results = {frame_key(self.frames[1]): self.result}
        revised = self.revised()
        self.assertEqual(validate_evidence_only_revision(self.raw, revised, self.group, self.frames, results), revised)
        self.assertEqual(self.raw, before)

    def test_narrative_alone_or_wrong_frame_cannot_authorize_quoted_name(self):
        for results in [{}, {frame_key(self.frames[1]): self.result}]:
            with self.assertRaises(InvalidNameEvidence):
                validate_evidence_only_revision(self.raw, self.raw, self.group, self.frames, results)

    def test_semantic_changes_are_rejected(self):
        for change in ['name', 'reason', 'id', 'drop', 'duplicate', 'extra']:
            revised = self.revised()
            if change == 'name': revised['occurrences'][0]['canonicalName'] = '赵紫宁'
            if change == 'reason': revised['reason'] = '我改变了剧情'
            if change == 'id': revised['occurrences'][0]['occurrenceId'] = 'o2'
            if change == 'drop': revised['occurrences'] = []
            if change == 'duplicate': revised['occurrences'] *= 2
            if change == 'extra': revised['approved'] = True
            with self.assertRaises(InvalidNameEvidence):
                validate_evidence_only_revision(self.raw, revised, self.group, self.frames,
                    {frame_key(self.frames[1]): self.result})

    def test_original_target_scene_evidence_cannot_be_rewritten_or_dropped(self):
        for remove in [False, True]:
            revised = self.revised()
            if remove:
                revised['occurrences'][0]['evidence'].pop()
            else:
                revised['occurrences'][0]['evidence'][-1]['quote'] = '女子起身'
            with self.assertRaises(InvalidNameEvidence):
                validate_evidence_only_revision(self.raw, revised, self.group, self.frames,
                    {frame_key(self.frames[1]): self.result})


if __name__ == '__main__':
    unittest.main()
