"""Independent exact-video neighborhood limits for cross-episode name pixels."""
from copy import deepcopy
import unittest

from test_name_citation_recovery_independent import image, setup_fixture
import test_name_discovery_pure_independent as discovery_fixtures
import desktop_name_citation_recovery as pure
import desktop_name_citation_recovery_runtime as runtime
from run_store import RunnerError


def fixture():
    _body, _group, _frames, _texts, raw, _reply = setup_fixture()
    frames = [image('target', 1, 9.), image('neighbor', 2, 9.), image('scene', 1, 6.)]
    for index, row in enumerate(raw['decisions']):
        row['referenceKind'] = 'on_screen'
        row['nameEvidence'] = [{'frameId': frames[index % 2]['frameId'], 'timeSeconds': 9.,
            'quote': '顾清禾', 'nameStart': 0, 'nameEnd': 3}]
    return frames, raw


class CrossEpisodeCitationControls(unittest.TestCase):
    def test_equal_timestamps_on_distinct_videos_are_not_deduplicated(self):
        frames, raw = fixture()
        choices = pure.candidates(raw, frames, {1: 20., 2: 10.})
        self.assertEqual([(row.get('episode', 1), row['timeSeconds']) for row in choices[:4]],
            [(1, 8.5), (2, 8.5), (1, 9.5), (2, 9.5)])
        self.assertEqual(len({(row.get('episode', 1), row['timeSeconds']) for row in choices}), len(choices))

    def test_each_video_uses_its_own_duration_boundary(self):
        frames, raw = fixture()
        choices = pure.candidates(raw, frames, {1: 20., 2: 9.25})
        self.assertTrue(all(row['timeSeconds'] < 9.25 for row in choices if row.get('episode') == 2))
        self.assertTrue(any(row['timeSeconds'] > 9.25 for row in choices if row.get('episode', 1) == 1))

    def test_mention_never_expands_neighbor_name_anchor(self):
        frames, raw = fixture()
        for row in raw['decisions']: row['referenceKind'] = 'mention'
        choices = pure.candidates(raw, frames, {1: 20., 2: 10.})
        self.assertTrue(choices)
        self.assertTrue(all(row.get('episode', 1) == 1 for row in choices))

    def test_scalar_legacy_duration_never_expands_other_video(self):
        frames, raw = fixture()
        self.assertTrue(all('episode' not in row for row in pure.candidates(raw, frames, 20.)))

    def test_unattached_neighbor_cannot_be_introduced_as_a_new_anchor(self):
        frames, raw = fixture()
        raw['decisions'][0]['nameEvidence'][0]['frameId'] = 'not-attached'
        with self.assertRaises(ValueError): pure.candidates(raw, frames, {1: 20., 2: 10.})

    def test_target_navigation_cannot_be_redirected_with_extra_episode_field(self):
        frames, raw = fixture()
        parent = {'kind': 'video', 'targetEpisode': 1, 'mode': 'video', 'frames': frames, 'evidenceFrames': []}
        choice = pure.candidates(raw, frames, {1: 20., 2: 10.})[0]
        ledger = {'requests': [], 'navigation': [{**choice, 'episode': 2,
            'frame': image('forged-neighbor', 2, choice['timeSeconds'])}]}
        with self.assertRaises(RunnerError): runtime._budget({'requests': []}, parent, ledger, raw, {1: 20., 2: 10.})

    def test_cross_episode_new_pixel_consumes_same_twelve_pixel_budget(self):
        extension, record, raw = discovery_fixtures.DiscoverySharedBudgetControls().fixture()
        neighbor = image('neighbor', 2, 7.)
        record['frames'].append(neighbor)
        # Keep 12 original target pixels while adding a frozen neighbor name anchor.
        raw['decisions'][0]['referenceKind'] = 'on_screen'
        raw['decisions'][0]['sceneEvidence'].append({'frameId': '', 'timeSeconds': 7., 'quote': '目标场景'})
        raw['decisions'][0]['nameEvidence'] = [{'frameId': 'neighbor', 'timeSeconds': 7.,
            'quote': '顾清禾', 'nameStart': 0, 'nameEnd': 3}]
        ledger = {'requests': [], 'navigation': []}
        runtime._budget(extension, record, ledger, raw, {1: 20., 2: 20.})
        ledger['navigation'] = [pure.candidates(raw, record['frames'] + record['evidenceFrames'], {1: 20., 2: 20.})[0]]
        self.assertEqual(ledger['navigation'][0]['episode'], 2)
        with self.assertRaises(RunnerError): runtime._budget(extension, record, ledger, raw, {1: 20., 2: 20.})


if __name__ == '__main__': unittest.main()
