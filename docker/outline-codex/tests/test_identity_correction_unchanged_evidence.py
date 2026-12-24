"""Independent evidence boundary regressions for retained versus renamed mentions."""
import unittest

import desktop_identity_correction_runtime as runtime
from desktop_identity_corrections import validate_correction_resolution
import test_identity_correction_runtime as fixtures


class UnchangedMentionEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.CorrectionRuntimeTests('test_full_target_video_plus_original_images_only_exact_spans_change')
        self.fixture.setUp()
        self.group, self.frames, _ = runtime._evidence_frames(self.fixture.flow, self.fixture.group, 0)
        self.decision = self.fixture.decision()['decisions'][0]
        by_occurrence = {row['occurrenceId']: row for row in self.group['occurrences']}
        self.unchanged, self.changed = [], []
        for row in self.decision['occurrences']:
            if row['canonicalName'] == by_occurrence[row['occurrenceId']]['variant']:
                self.unchanged.append(row)
                for evidence in row['evidence']:
                    evidence['quote'] = '电话中对方正在否认母亲的猜测'
            else:
                self.changed.append(row)
        self.target = next(row for row in self.frames if row['episode'] == 7)
        self.card = next(row for row in self.frames if row['episode'] == 1)

    def tearDown(self):
        self.fixture.tearDown()

    def validate(self):
        return validate_correction_resolution(self.decision, self.group,
            {7: self.fixture.base[7]}, self.frames)

    def test_retained_phone_mentions_need_scene_evidence_not_a_full_name_card(self):
        resolution = self.validate()
        self.assertEqual(len(self.unchanged), 3)
        self.assertEqual(len(self.changed), 3)
        self.assertEqual(len(resolution['patches']), 3)
        for field in runtime.identity.BODY_FIELDS:
            self.assertEqual(resolution['bodies'][7][field].count('赵思思'), 1)
            self.assertEqual(resolution['bodies'][7][field].count('林小雨'), 1)
        self.assertEqual(resolution['bodies'][7]['notes'], self.fixture.base[7]['notes'])

    def test_retained_mention_still_requires_target_scene_frame(self):
        self.unchanged[0]['evidence'] = [{'frameId': self.card['frameId'], 'quote': '来源姓名字卡林小雨'}]
        with self.assertRaisesRegex(runtime.identity.InvalidResolution, '目标集原图'):
            self.validate()

    def test_retained_mention_cannot_discard_all_evidence(self):
        self.unchanged[0]['evidence'] = []
        with self.assertRaises(runtime.identity.InvalidResolution):
            self.validate()

    def test_changed_mention_requires_literal_name_quote_in_source_frame(self):
        self.changed[0]['evidence'] = [
            {'frameId': self.card['frameId'], 'quote': '相同人物的脸部'},
            {'frameId': self.target['frameId'], 'quote': '房间里醒来的人物'}]
        with self.assertRaisesRegex(runtime.identity.InvalidResolution, '改名必须'):
            self.validate()

    def test_target_scene_quote_cannot_replace_candidate_name_source_evidence(self):
        self.changed[0]['evidence'] = [{'frameId': self.target['frameId'], 'quote': '林小雨在房间醒来'}]
        with self.assertRaisesRegex(runtime.identity.InvalidResolution, '改名必须'):
            self.validate()

    def test_retained_mention_cannot_use_an_unattached_frame(self):
        self.unchanged[0]['evidence'] = [{'frameId': 'unattached-target-frame', 'quote': '电话中否认猜测'}]
        with self.assertRaises(runtime.identity.InvalidResolution):
            self.validate()


if __name__ == '__main__':
    unittest.main()
