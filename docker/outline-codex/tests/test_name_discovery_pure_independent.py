"""Independent discovery projection, navigation and shared-budget tests."""
from copy import deepcopy
from types import SimpleNamespace
import unittest

from test_name_citation_recovery_independent import image
import desktop_name_discovery_runtime as discovery
import desktop_name_citation_recovery as citation
import desktop_name_citation_recovery_runtime as citation_runtime
from run_store import RunnerError


def material_fixture():
    parent = {'decisions': [
        {'occurrenceId': 'a', 'resolution': 'unresolved', 'canonicalName': '', 'reason': '寻找林昭远失败'},
        {'occurrenceId': 'b', 'resolution': 'supported', 'canonicalName': '顾清禾',
            'nameEvidence': [{'quote': '顾清禾'}], 'reason': '已确定'}]}
    material = {'group': {'groupId': 'stable-group', 'occurrences': [
        {'occurrenceId': 'a', 'variant': '林昭远', 'context': '林昭远递交文件', 'start': 0, 'end': 3},
        {'occurrenceId': 'b', 'variant': '顾清禾', 'context': '顾清禾接文件', 'start': 7, 'end': 10}],
        'sourcePersons': [{'name': '林昭远', 'description': '林昭远递文件'}]},
        'knownNames': ['林昭远', '顾清禾'], 'nameTexts': {'real-frame': {'visibleTexts': ['林昭远、顾清禾']}},
        'frames': [{'frameId': 'real-frame'}]}
    return material, parent


class DiscoveryProjectionControls(unittest.TestCase):
    def test_obsolete_navigation_is_masked_without_mutating_real_pixel_text(self):
        material, parent = material_fixture()
        old_parent, pixels, frames = deepcopy(parent), deepcopy(material['nameTexts']), deepcopy(material['frames'])
        result = discovery.masked_material(material, parent)
        self.assertEqual(result['group']['occurrences'][0]['variant'], '[原称谓1]')
        self.assertEqual(result['group']['occurrences'][0]['context'], '[原称谓1]递交文件')
        self.assertEqual(result['group']['sourcePersons'][0]['name'], '[原称谓1]')
        self.assertEqual(result['knownNames'], ['顾清禾'])
        self.assertEqual(result['nameTexts'], pixels)
        self.assertEqual(result['frames'], frames)
        self.assertEqual(parent, old_parent)
        self.assertNotIn('林昭远', result['priorUnresolvedDecision']['decisions'][0]['reason'])

    def test_projection_keeps_occurrence_offsets_ids_and_supported_decision(self):
        material, parent = material_fixture()
        expected = deepcopy(material)
        result = discovery.masked_material(material, parent)
        for before, after in zip(expected['group']['occurrences'], result['group']['occurrences']):
            for key in ('occurrenceId', 'start', 'end'):
                self.assertEqual(before[key], after[key])
        self.assertEqual(result['group']['groupId'], 'stable-group')
        self.assertEqual(result['priorUnresolvedDecision']['decisions'][1], parent['decisions'][1])

    def test_supported_name_is_not_hidden_by_another_unresolved_occurrence(self):
        material, parent = material_fixture()
        material['group']['occurrences'][0].update(variant='顾清禾', context='顾清禾来电')
        result = discovery.masked_material(material, parent)
        self.assertEqual(result['group']['occurrences'][0]['variant'], '顾清禾')
        self.assertIn('顾清禾', result['knownNames'])

    def test_overlapping_obsolete_spellings_mask_longest_first(self):
        material, parent = material_fixture()
        parent['decisions'].append({'occurrenceId': 'c', 'resolution': 'unresolved', 'canonicalName': '', 'reason': '旧名'})
        material['group']['occurrences'].append({'occurrenceId': 'c', 'variant': '林昭', 'context': '林昭远与林昭'})
        result = discovery.masked_material(material, parent)
        self.assertEqual(result['group']['occurrences'][2]['context'], '[原称谓1]与[原称谓2]')


class DiscoveryNavigationControls(unittest.TestCase):
    def flow(self):
        scenes = [{'start': float(i), 'end': float(i) + .5} for i in range(9)]
        return SimpleNamespace(sources={episode: {'scenes': deepcopy(scenes)} for episode in (3, 4, 5, 6, 7)},
            videos={episode: {'durationSeconds': 10.0} for episode in (3, 4, 5, 6, 7)},
            name_evidence_samples=lambda text, duration: [{'timeSeconds': float(i)} for i in range(10)])

    def test_only_immediate_neighbors_with_interleaved_bounded_navigation(self):
        flow = self.flow()
        plan = {'candidates': [{'episode': i, 'person': {'name': '不用匹配旧姓名', 'nameEvidence': '字幕导航'}} for i in (3,4,5,6,7)]}
        nav = discovery.navigation(flow, plan, 5)
        self.assertEqual(len(nav), 12)
        self.assertEqual([row['episode'] for row in nav], [4, 6] * 6)
        self.assertEqual([row['timeSeconds'] for row in nav[:6]], [.25, .25, 4.25, 4.25, 8.25, 8.25])
        self.assertEqual(len({(r['episode'], r['timeSeconds']) for r in nav}), 12)
        self.assertEqual(nav, discovery.navigation(flow, plan, 5))

    def test_navigation_filters_invalid_scene_timestamps(self):
        flow = self.flow()
        flow.sources = {4: {'scenes': [{'start': 2., 'end': 1.}, {'start': -1., 'end': 2.},
            {'start': 0., 'end': 10.01}, {'start': float('nan'), 'end': 1.}, {'start': 3., 'end': 3.5}]}}
        nav = discovery.navigation(flow, {'candidates': []}, 5)
        self.assertEqual(nav, [{'episode': 4, 'timeSeconds': 3.25, 'origin': 'neighbor-scene-midpoint'}])

    def test_missing_neighbor_is_not_invented(self):
        flow = self.flow(); flow.videos = {5: {'durationSeconds': 10.}}
        self.assertEqual(discovery.navigation(flow, {'candidates': []}, 5), [])

    def test_final_scene_ending_at_duration_has_valid_in_range_midpoint(self):
        flow = self.flow()
        flow.sources = {4: {'scenes': [{'start': 8., 'end': 10.}, {'start': 10., 'end': 10.}]}}
        self.assertEqual(discovery.navigation(flow, {'candidates': []}, 5),
            [{'episode': 4, 'timeSeconds': 9., 'origin': 'neighbor-scene-midpoint'}])

    def test_repeated_source_and_scene_anchors_are_deduplicated_per_video(self):
        flow = self.flow()
        flow.sources = {4: {'scenes': [{'start': 0., 'end': 1.}]}}
        flow.name_evidence_samples = lambda text, duration: [{'timeSeconds': .5}, {'timeSeconds': .5}, {'timeSeconds': 1.5}]
        plan = {'candidates': [{'episode': 4, 'person': {'nameEvidence': '定位'}}] * 3}
        self.assertEqual(discovery.navigation(flow, plan, 5), [
            {'episode': 4, 'timeSeconds': .5, 'origin': 'neighbor-scene-midpoint'},
            {'episode': 4, 'timeSeconds': 1.5, 'origin': 'neighbor-source-navigation'}])


class DiscoverySharedBudgetControls(unittest.TestCase):
    def fixture(self):
        original = {'kind': 'video', 'status': 'completed', 'targetEpisode': 1,
            'frames': [image('base', 1, 0.)], 'evidenceFrames': [image('prior-' + str(i), 1, float(i)) for i in range(1,7)]}
        record = {'kind': 'video', 'requestProtocol': discovery.PROTOCOL, 'targetEpisode': 1, 'mode': 'video',
            'frames': original['frames'] + original['evidenceFrames'],
            'evidenceFrames': [image('new-' + str(i), 1, float(i)) for i in range(7,13)]}
        raw = {'kind': 'name_evidence_patch_v1', 'targetEpisode': 1, 'decisions': [{
            'nameEvidence': [{'frameId': '', 'timeSeconds': 7., 'quote': '顾清禾', 'nameStart': 0, 'nameEnd': 3}],
            'sceneEvidence': [{'frameId': '', 'timeSeconds': float(i), 'quote': '场景'} for i in range(8,13)]}]}
        return {'requests': [original]}, record, raw

    def test_discovery_and_parent_union_share_twelve_new_target_pixels(self):
        extension, record, raw = self.fixture()
        self.assertEqual(discovery.shared_times(extension, record, raw, 20.), set(float(i) for i in range(1,13)))
        ledger = {'requests': [], 'navigation': []}
        citation_runtime._budget(extension, record, ledger, raw, 20.)
        ledger['navigation'] = [citation.candidates(raw, record['frames'] + record['evidenceFrames'], 20.)[0]]
        with self.assertRaises(RunnerError): citation_runtime._budget(extension, record, ledger, raw, 20.)

    def test_old_derived_frame_cannot_become_free_when_reattached_to_discovery(self):
        extension, record, raw = self.fixture()
        raw['decisions'][0]['nameEvidence'][0]['timeSeconds'] = 1.
        self.assertIn(1., discovery.shared_times(extension, record, raw, 20.))

    def test_original_attached_frame_does_not_count_as_new_target_pixel(self):
        extension, record, raw = self.fixture()
        raw['decisions'][0]['nameEvidence'][0]['timeSeconds'] = 0.
        self.assertNotIn(0., discovery.shared_times(extension, record, raw, 20.))


if __name__ == '__main__': unittest.main()
