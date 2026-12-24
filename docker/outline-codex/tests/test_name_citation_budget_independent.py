"""Independent persistent-budget and frozen navigation controls; no network."""
from copy import deepcopy
import unittest

from test_name_citation_recovery_independent import setup_fixture, image
import desktop_name_citation_recovery as pure
import desktop_name_citation_recovery_runtime as runtime
from run_store import RunnerError


def fixture():
    _before, _group, frames, _texts, raw, _response = setup_fixture()
    for row in raw['decisions']:
        row['nameEvidence'][0]['frameId'] = ''
    parent = {'kind': 'video', 'targetEpisode': 1, 'mode': 'video',
        'frames': frames[1:], 'evidenceFrames': [frames[0]]}
    extension = {'requests': [{'kind': 'name-text', 'targetEpisode': 1,
        'frames': [frames[0]], 'status': 'completed'}]}
    ledger = {'requests': [], 'navigation': []}
    return extension, parent, ledger, raw


class CitationPersistentBudgetControls(unittest.TestCase):
    def check(self, values):
        return runtime._budget(*values, 20.0)

    def reject(self, values):
        with self.assertRaises((RunnerError, ValueError, KeyError)):
            self.check(values)

    def test_original_and_neighbor_share_one_twelve_pixel_budget(self):
        extension, parent, ledger, raw = values = fixture()
        extension['requests'] = [{'kind': 'name-text', 'targetEpisode': 1,
            'frames': [image('consumed-' + str(i), 1, float(i))], 'status': 'completed'}
            for i in range(12)]
        self.check(values)
        choice = pure.candidates(raw, parent['frames'] + parent['evidenceFrames'], 20.0)[0]
        ledger['navigation'] = [{**choice, 'frame': image('next', 1, choice['timeSeconds'])}]
        self.reject(values)

    def test_reserved_and_failed_name_pixels_also_consume_budget(self):
        for status in ('failed', 'reserved'):
            values = fixture()
            values[0]['requests'] = [{'kind': 'name-text', 'targetEpisode': 1,
                'frames': [image('consumed-' + str(i), 1, float(i))], 'status': status}
                for i in range(13)]
            with self.subTest(status=status): self.reject(values)

    def test_existing_same_pixel_does_not_consume_a_new_unique_slot(self):
        extension, _parent, _ledger, _raw = values = fixture()
        extension['requests'].append(deepcopy(extension['requests'][0]))
        self.check(values)

    def test_other_target_pixel_cost_is_not_added_to_this_target_budget(self):
        extension, _parent, _ledger, _raw = values = fixture()
        extension['requests'] += [{'kind': 'name-text', 'targetEpisode': 2,
            'frames': [image('other-' + str(i), 2, float(i))], 'status': 'completed'}
            for i in range(12)]
        self.check(values)

    def test_raw_scene_times_are_in_shared_new_pixel_limit(self):
        extension, parent, ledger, raw = values = fixture()
        frames = [image('raw-' + str(i), 1, float(i)) for i in range(1, 13)]
        parent['frames'], parent['evidenceFrames'] = [], frames
        extension['requests'] = []
        for index, row in enumerate(raw['decisions']):
            row['nameEvidence'] = [{'frameId': '', 'timeSeconds': float(index * 3 + j),
                'quote': '顾清禾', 'nameStart': 0, 'nameEnd': 3} for j in (1, 2, 3)]
            row['sceneEvidence'] = [{'frameId': '', 'timeSeconds': float(10 + index), 'quote': '目标场景'}]
        self.check(values)
        choice = pure.candidates(raw, frames, 20.0)[0]
        ledger['navigation'] = [choice]
        self.reject(values)

    def test_navigation_is_exact_prefix_not_arbitrary_selected_time(self):
        for field, value in (('timeSeconds', 3.0), ('anchorTimeSeconds', 8.0),
                ('offsetSeconds', -6.0), ('origin', 'model-selected')):
            extension, parent, ledger, raw = values = fixture()
            choices = pure.candidates(raw, parent['frames'] + parent['evidenceFrames'], 20.0)
            ledger['navigation'] = [{**choices[0], field: value}]
            with self.subTest(field=field): self.reject(values)

    def test_navigation_cannot_skip_order_or_duplicate_completed_position(self):
        for mode in ('out-of-order', 'duplicate'):
            extension, parent, ledger, raw = values = fixture()
            choices = pure.candidates(raw, parent['frames'] + parent['evidenceFrames'], 20.0)
            ledger['navigation'] = [choices[1]] if mode == 'out-of-order' else [choices[0], choices[0]]
            with self.subTest(mode=mode): self.reject(values)

    def test_neighbor_frame_must_match_the_reserved_target_and_time(self):
        for episode, second in ((2, 8.5), (1, 8.6)):
            extension, parent, ledger, raw = values = fixture()
            choice = pure.candidates(raw, parent['frames'] + parent['evidenceFrames'], 20.0)[0]
            ledger['navigation'] = [{**choice, 'frame': image('forged', episode, second)}]
            with self.subTest(episode=episode, second=second): self.reject(values)

    def test_citation_request_budget_is_bounded_at_three_actual_attempts(self):
        values = fixture()
        values[2]['requests'] = [{'kind': 'citation-repair', 'status': 'failed'} for _ in range(3)]
        self.check(values)
        values[2]['requests'].append({'kind': 'citation-repair', 'status': 'reserved'})
        self.reject(values)

    def test_completed_citation_response_cannot_be_followed_by_another_attempt(self):
        values = fixture()
        values[2]['requests'] = [{'kind': 'citation-repair', 'status': 'completed'}]
        self.check(values)
        values[2]['requests'].append({'kind': 'citation-repair', 'status': 'reserved'})
        self.reject(values)

    def test_video_cannot_hide_in_citation_subledger(self):
        values = fixture()
        values[2]['requests'] = [{'kind': 'video', 'status': 'reserved'}]
        self.reject(values)


if __name__ == '__main__':
    unittest.main()
