"""Source-bound, fair identity evidence and the existing two-turn boundary."""
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
sys.path.insert(0, os.environ.get('OUTLINE_GEMINI_WRITER_RUNTIME', str(Path(__file__).resolve().parents[1])))

import effective_execution_config as config
from desktop_agent_workflow import DesktopWorkflow
from gemini_desktop_workflow import GeminiDesktopWorkflow
from run_store import RunnerError


def body(episode):
    return {'kind': 'episode_body', 'episode': episode, 'summary': '甲' * 50,
        'synopsis': '乙' * 200, 'content': '丙' * 500, 'notes': []}


class Context:
    def __init__(self, root):
        self.run_dir, self.run_id, self.execution_id = root, 'a' * 32, 'b' * 32
        self.request = {'kind': 'original', 'title': '合成取证夹具',
            'desktopAgentWorkflow': 'desktop-agent-v1',
            'nativeWorkflowProfile': 'original-gemini-flash-writer-v1',
            'workflowPlanVersion': config.PLAN_VERSION,
            'model': 'gemini-3.8-flash-high', 'effort': 'provider_default',
            'originalNativeVideoEvidence': True, 'originalNativeAllGemini': True,
            'originalNativeOnePass': False, 'actualEngine': 'gemini-native',
            'nativeSourceModel': 'gemini-3.8-flash-high', 'nativeSourceEffort': 'provider_default',
            'nativeVideoMediaProfile': 'native-video-fps2-high-v1',
            'nativeGatewayTransportRoute': 'direct_https', 'tolerancePercent': 10,
            'input': {'expectedEpisodes': [1], 'template': {'sha256': 'c' * 64}}}
        self.saved = {}
    def require_active(self):
        pass
    def checkpoint(self, key, value):
        self.saved[key] = deepcopy(value)
    def load_checkpoint(self, key):
        return deepcopy(self.saved.get(key))
    def load_previous_checkpoint(self, key):
        return None
    def persist(self, **values):
        pass


def group(index, episode=None, evidence=None):
    episode = index if episode is None else episode
    return {'id': f'group-{index}', 'variants': ['陈林', '陈琳'],
        'sourcePersons': [{'episode': episode, 'person': {'name': '陈林',
            'nameEvidence': evidence or '字卡位于1秒、3秒、5秒、7秒'}}],
        'occurrences': [{'episode': episode, 'field': 'summary', 'variant': '陈林', 'start': 0, 'end': 2},
            {'episode': episode, 'field': 'synopsis', 'variant': '陈琳', 'start': 0, 'end': 2}]}


class IdentityEvidenceAllocationTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.context = Context(self.root)
        self.flow = DesktopWorkflow(self.context, None)
        self.flow.videos = {ep: {'episode': ep, 'durationSeconds': 10., 'sha256': f'{ep:064x}'}
            for ep in range(1, 31)}
        self.loaded = []
        self.flow.preloaded_frame = self.frame

    def frame(self, episode, seconds):
        self.loaded.append((episode, seconds))
        return {'episode': episode, 'timeSeconds': seconds, 'path': f'/actual/{episode}/{seconds}.png',
            'sha256': f'{episode:032x}{int(seconds * 100):032x}',
            'videoSha256': self.flow.videos[episode]['sha256']}

    def test_many_locations_in_early_groups_do_not_starve_later_groups(self):
        frames, coverage = self.flow.identity_evidence_frames([group(index) for index in range(1, 9)])
        self.assertEqual(set(range(1, 9)), {frame['episode'] for frame in frames[:8]})
        self.assertTrue(all(frame['timeSeconds'] == 1. for frame in frames[:8]))
        self.assertEqual(16, len(frames))
        self.assertEqual([], coverage['groupsNotCoveredWithinBudget'])

    def test_explicit_original_times_precede_neighbor_images_and_no_pixel_clamping(self):
        frames, _ = self.flow.identity_evidence_frames([group(1, evidence='字卡3秒与9.9秒')])
        self.assertEqual([(1, 3.), (1, 9.9), (1, 3.5)], self.loaded)
        self.assertTrue(all(frame['timeSeconds'] < 10 for frame in frames))

    def test_shared_first_frame_covers_groups_without_duplicate_load(self):
        frames, coverage = self.flow.identity_evidence_frames([
            group(1, 1, '字卡1秒'), group(2, 1, '字卡1秒'), group(3, 3, '字卡2秒')])
        shared = next(frame for frame in frames if (frame['episode'], frame['timeSeconds']) == (1, 1.))
        self.assertEqual(['group-1', 'group-2'], shared['conflictGroupIds'])
        self.assertEqual(1, self.loaded.count((1, 1.)))
        self.assertEqual(['group-1', 'group-2', 'group-3'], coverage['coveredGroupIds'])

    def test_only_unambiguous_in_range_original_locations_produce_images(self):
        groups = [group(1, evidence='第2集 字卡2秒'),
            group(2, evidence='第1集与第2集 字卡2秒'), group(3, evidence='第99集 字卡2秒'),
            group(4, evidence='字卡10秒'), group(5, evidence='字卡时刻未知')]
        frames, coverage = self.flow.identity_evidence_frames(groups)
        self.assertEqual({2}, {frame['episode'] for frame in frames})
        self.assertEqual(['group-2', 'group-3', 'group-4', 'group-5'],
            coverage['groupsWithoutNewLocatedFrames'])
        self.assertEqual([2, 4, 5], coverage['sourceEpisodes'])

    def test_global_limit_reports_groups_without_a_frame_instead_of_claiming_coverage(self):
        frames, coverage = self.flow.identity_evidence_frames([group(index) for index in range(1, 31)])
        self.assertEqual(24, len(frames))
        self.assertEqual([f'group-{index}' for index in range(25, 31)], coverage['groupsNotCoveredWithinBudget'])
        self.assertEqual(set(range(1, 25)), {frame['episode'] for frame in frames})

    def test_same_episode_bystanders_cannot_displace_conflict_name_locations(self):
        def person(episode, name, seconds):
            return {'episode': episode, 'person': {'name': name,
                'nameEvidence': f'00:0{seconds} 字卡“{name}”'}}
        first = person(1, '林清', 7)
        second = person(2, '林青', 8)
        related = person(1, '林清父亲', 9)
        unrelated = [person(1, name, seconds) for name, seconds in
            [('周安', 1), ('郑宁', 2), ('李晓', 3), ('王平', 4)]]
        item = {'id': 'names', 'variants': ['林清', '林青'],
            'sourcePersons': [first, related, second],
            'candidateSourcePersons': unrelated + [first, related, second]}
        before = deepcopy(item)
        prepared = self.flow.scoped_identity_frame_groups([item])
        frames, _ = self.flow.identity_evidence_frames(prepared)
        self.assertEqual([(1, 7.), (2, 8.)],
            [(frame['episode'], frame['timeSeconds']) for frame in frames[:2]])
        self.assertEqual(['林清', '林青', '林清父亲', '周安'],
            [row['person']['name'] for row in prepared[0]['sourcePersons'][:4]])
        self.assertEqual(item, before)

    def test_only_explicit_witness_candidates_precede_original_name_locations(self):
        def person(episode, name, seconds):
            return {'episode': episode, 'person': {'name': name,
                'nameEvidence': f'00:0{seconds} 字卡“{name}”'}}
        first, second = person(1, '林清', 7), person(2, '林青', 8)
        unrelated = person(1, '周安', 1)
        witness = {**person(3, '林秋', 5), 'witness': True}
        item = {'id': 'names', 'variants': ['林清', '林青'],
            'sourcePersons': [first, second], 'witnessSourcePersons': [witness],
            'candidateSourcePersons': [unrelated, first, second, witness]}
        before = deepcopy(item)
        prepared = self.flow.scoped_identity_frame_groups([item])
        frames, _ = self.flow.identity_evidence_frames(prepared)
        self.assertEqual([(3, 5.), (1, 7.), (2, 8.)],
            [(frame['episode'], frame['timeSeconds']) for frame in frames[:3]])
        self.assertEqual(item, before)

    def test_repeated_source_locations_follow_each_distinct_conflict_candidate(self):
        def person(episode, name, seconds):
            return {'episode': episode, 'person': {'name': name,
                'nameEvidence': f'00:0{seconds} 字卡“{name}”'}}
        rows = [person(1, '林清', 7), person(1, '林清', 8), person(2, '林青', 6)]
        item = {'id': 'names', 'variants': ['林清', '林青'],
            'sourcePersons': rows, 'candidateSourcePersons': rows}
        prepared = self.flow.scoped_identity_frame_groups([item])
        frames, _ = self.flow.identity_evidence_frames(prepared)
        self.assertEqual([(1, 7.), (2, 6.), (1, 8.)],
            [(frame['episode'], frame['timeSeconds']) for frame in frames[:3]])

    def gemini(self):
        flow = GeminiDesktopWorkflow(self.context)
        flow.videos = self.flow.videos
        flow.preloaded_frame = self.frame
        return flow

    def test_gemini_supplement_only_unresolved_groups_round_robin_without_reloading(self):
        flow = self.gemini()
        groups = [group(index) for index in range(1, 9)]
        for index, item in enumerate(groups):
            item['variants'] = [f'候选{index}甲', f'候选{index}乙']
        raw = {'decisions': [{'variants': item['variants'], 'resolution': 'unresolved'} for item in groups[:7]]}
        raw['decisions'].append({'variants': groups[7]['variants'], 'resolution': 'accepted_aliases'})
        existing = [{'episode': 1, 'timeSeconds': .5}]
        old = deepcopy(existing)
        new = flow.identity_retry_material(raw, groups, existing)
        self.assertEqual(old, existing)
        self.assertNotIn((1, .5), self.loaded)
        self.assertEqual(set(range(1, 8)), {frame['episode'] for frame in new[:7]})
        self.assertNotIn(8, {frame['episode'] for frame in new})
        self.assertEqual(0, flow.repairs[-1]['extraReviewModelCalls'])
        self.assertEqual(1, flow.identity_retry_video['episode'])

    def test_gemini_keeps_complete_video_supplement_when_neighbor_times_are_outside_video(self):
        flow = self.gemini()
        flow.videos = {1: {**flow.videos[1], 'durationSeconds': .1}}
        item = group(1, evidence='字卡0秒')
        raw = {'decisions': [{'variants': item['variants'], 'resolution': 'unresolved'}]}
        self.assertEqual([], flow.identity_retry_material(raw, [item], []))
        self.assertEqual(1, flow.identity_retry_video['episode'])

    def test_gemini_keeps_original_video_supplement_with_known_episode_but_no_timestamp(self):
        flow = self.gemini()
        item = group(1, evidence='第2集 人物被叫作陈林，时刻未记录')
        raw = {'decisions': [{'variants': item['variants'], 'resolution': 'unresolved'}]}
        self.assertEqual([], flow.identity_retry_material(raw, [item], []))
        self.assertEqual([], self.loaded)
        self.assertEqual(2, flow.identity_retry_video['episode'])
        self.assertTrue(flow.repairs[-1]['originalVideoIncludedInNextCall'])
        self.assertEqual(['group-1'], flow.repairs[-1]['frameCoverage']['groupsWithoutNewLocatedFrames'])

    def test_unresolved_still_blocks_after_two_calls_without_mutating_completed_bodies(self):
        flow = self.gemini()
        flow.expected = [1]
        flow.bodies = {1: body(1)}
        flow.bodies[1].update(summary='陈林' + '甲' * 48, synopsis='陈琳' + '乙' * 198)
        before = deepcopy(flow.bodies)
        item = group(1, evidence='字卡1秒')
        raw = {'decisions': [{'groupId': item['id'], 'resolution': 'unresolved',
            'canonicalName': '', 'evidence': [{'frameId': 'identity-frame-1', 'quote': '字形模糊'}],
            'reason': '实际原图字形不能确定', 'occurrences': []}]}
        calls = []
        def ask(stage, prompt, schema, images):
            calls.append((stage, prompt, schema, images))
            result = deepcopy(raw)
            material = json.loads(prompt.split('\n<identity_material>\n', 1)[1].split('\n</identity_material>', 1)[0])
            result['decisions'][0]['evidence'][0]['frameId'] = material['originalFrames'][0]['frameId']
            return result, f'identity-{len(calls)}'
        flow.ask_agent = ask
        with patch('desktop_identity_conflicts.discover_conflicts', return_value=[item]):
            with self.assertRaisesRegex(RunnerError, '人物证据仍不足'):
                flow.resolve_identity_conflicts()
        self.assertEqual(2, len(calls))
        self.assertEqual(before, flow.bodies)
        self.assertEqual({'desktop-identity-pending'}, set(self.context.saved))
        self.assertEqual(2, self.context.saved['desktop-identity-pending']['requestsUsed'])
        for stage, prompt, schema, images in calls:
            self.assertEqual('identity', stage)
            self.assertIn('accepted_aliases', prompt)
            self.assertIn('只按出现位置原始span生成姓名替换', prompt)
            self.assertIn('canonicalName必须为""', prompt)
            self.assertIn('allowedFrameIds', prompt)
            self.assertIn('原片字卡PNG已直接附带', prompt)
            self.assertNotIn('frame/strip', prompt)
            self.assertNotIn('view_image', prompt)
            self.assertNotIn('必要时可用原片工具', prompt)
            self.assertIn('accepted_aliases', schema['properties']['decisions']['items']['properties']['resolution']['enum'])
        material = json.loads((flow.agent_dir / 'identity-conflict-input.json').read_text())
        self.assertEqual(['group-1'], material['frameCoverage']['coveredGroupIds'])


if __name__ == '__main__':
    unittest.main()
