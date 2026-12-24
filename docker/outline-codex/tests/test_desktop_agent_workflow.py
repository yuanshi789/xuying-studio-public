"""Regression cases for selective repair, source binding and honest progress."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import desktop_agent_workflow as d
import validation as v


def body(ep, short=False):
    return {'kind': 'episode_body', 'episode': ep, 'summary': '甲' * (10 if short else 50),
        'synopsis': '乙' * 200, 'content': '丙' * 500, 'notes': ['这是测试备注']}


class Context:
    def __init__(self, root):
        self.run_dir = root
        self.run_id, self.execution_id = 'a' * 32, 'b' * 32
        self.previous_run_dir = None
        self.request = {'kind': 'original', 'title': '合成回归样例', 'model': 'gpt-6.1-sol', 'effort': 'max',
            'input': {'expectedEpisodes': [1, 2], 'template': {'sha256': 'c' * 64}}}
        self.saved, self.updates = {}, []

    def require_active(self):
        pass

    def checkpoint(self, key, value):
        self.saved[key] = deepcopy(value)

    def load_checkpoint(self, key):
        return self.saved.get(key)

    def load_previous_checkpoint(self, key):
        return None

    def persist(self, **value):
        self.updates.append(deepcopy(value))


class DesktopWorkflowTests(unittest.TestCase):
    def test_source_and_author_prompts_share_attribution_guard(self):
        self.assertIn('亲属、关系或身份只能在同一连续原片时段', d.SOURCE_PROMPT)
        self.assertIn('每个触碰、踩踏、推拉、递交、阻拦、指向或目光动作', d.SOURCE_PROMPT)
        self.assertIn('身体部位按原片能确定的最小范围书写', d.FACT_ATTRIBUTION_GUARD)
        with TemporaryDirectory() as tmp:
            workflow = d.DesktopWorkflow(Context(Path(tmp)), None)
            prompt = workflow.common_prompt()
            self.assertIn('不把不定的一人扩大成唯一人物', prompt)
            self.assertIn('目光只有在连续画面建立脸部朝向和目标联系', prompt)

    def test_preloaded_images_keep_author_off_mcp_and_prompt_forbids_repeat_inspect(self):
        with TemporaryDirectory() as tmp:
            workflow = d.DesktopWorkflow(Context(Path(tmp)), None)
            images = ['/run/episode-1-a.png', '/run/episode-1-b.png']
            with patch.object(workflow, 'preload_material', return_value=(
                    '\n<preloaded_source_data>{}</preloaded_source_data>', images)):
                prompt, attached = workflow.returned_body_prompt(1)

            class FakeClient:
                def __init__(self):
                    self.calls = 0
                def enable_desktop_image_tool(self, _context):
                    self.calls += 1

            client = FakeClient()
            workflow.configure_author_image_tool(client, attached)
            self.assertEqual(attached, images)
            self.assertEqual(client.calls, 0)
            self.assertIn('已直接预载本集 originalImages', prompt)
            self.assertIn('不要调用或请求 desktop MCP 的 outline_images.inspect', prompt)
            self.assertIn('必要的新时段、不同视图或动作连续画面', prompt)
            self.assertIn('frame/strip', prompt)
            self.assertIn('view_image', prompt)
            self.assertNotIn('只能使用 observe', prompt)
            continuation = workflow.image_access_continuation(True)
            self.assertIn('必要新时段、不同视图或连续动作', continuation)
            self.assertIn('frame/strip 和 view_image', continuation)

    def test_missing_preloaded_images_retains_mcp_and_prompt_allows_inspect(self):
        with TemporaryDirectory() as tmp:
            workflow = d.DesktopWorkflow(Context(Path(tmp)), None)
            with patch.object(workflow, 'preload_material', return_value=(
                    '\n<preloaded_source_data>{}</preloaded_source_data>', [])):
                prompt, attached = workflow.returned_body_prompt(1)

            class FakeClient:
                def __init__(self):
                    self.calls = 0
                def enable_desktop_image_tool(self, _context):
                    self.calls += 1

            client = FakeClient()
            workflow.configure_author_image_tool(client, attached)
            self.assertEqual(client.calls, 1)
            self.assertIn('没有成功预载本集原图', prompt)
            self.assertIn('desktop MCP outline_images.inspect', prompt)

    def test_author_material_excludes_future_episode_people_and_supplements(self):
        """Parallel source reads must not leak future names into an author turn."""
        with TemporaryDirectory() as tmp:
            workflow = d.DesktopWorkflow(Context(Path(tmp)), None)
            workflow.template_rows = []
            workflow.videos = {
                episode: {'episode': episode, 'sha256': str(episode) * 64,
                          'durationSeconds': 10.0}
                for episode in (1, 2, 3)
            }

            def observation(episode, name):
                return {
                    'episode': episode,
                    'persons': [{'name': name, 'description': '人物',
                                 'nameEvidence': f'第{episode}集 1秒'}],
                    'scenes': [{'start': 0, 'end': 10, 'mode': '当下',
                                'description': '场景', 'dialogue': ''}],
                    'ending': '结尾', 'uncertainties': []}

            workflow.sources = {
                1: observation(1, '前集人物'),
                2: observation(2, '当前人物'),
                3: observation(3, '未来人物'),
            }
            workflow.shared_supplements = {
                'prior': {'episode': 1, 'videoSha256': str(1) * 64,
                          'observation': observation(1, '前集补读人物')},
                'current': {'episode': 2, 'videoSha256': str(2) * 64,
                            'observation': observation(2, '当前补读人物')},
                'future': {'episode': 3, 'videoSha256': str(3) * 64,
                           'observation': observation(3, '未来补读人物')},
            }
            workflow.preloaded_frame = lambda episode, seconds: {
                'episode': episode, 'timeSeconds': seconds,
                'path': f'/run/episode-{episode}.png',
                'sha256': f'{episode}' * 64,
                'videoSha256': str(episode) * 64,
            }

            prompt, _images = workflow.preload_material([2])
            payload = json.loads(prompt.split('<preloaded_source_data>\n', 1)[1].split(
                '\n</preloaded_source_data>', 1)[0])
            self.assertEqual([row['episode'] for row in payload['cast']], [1, 2])
            self.assertNotIn('未来人物', prompt)
            self.assertNotIn('未来补读人物', prompt)
            self.assertEqual(
                [row['episode'] for row in payload['crossEpisodePersonClues']], [1])

    def test_earlier_source_cannot_point_identity_frames_to_future_episode(self):
        with TemporaryDirectory() as tmp:
            workflow = d.DesktopWorkflow(Context(Path(tmp)), None)
            workflow.videos = {ep: {'episode': ep, 'sha256': str(ep) * 64,
                'durationSeconds': 10.0} for ep in (1, 2, 3)}
            sources = {1: {'persons': [{'name': '人物甲', 'description': '人物',
                'nameEvidence': '第3集1秒姓名字卡'}]},
                2: {'persons': [{'name': '人物甲', 'description': '人物', 'nameEvidence': ''}]}}
            self.assertEqual(workflow.identity_frame_clues([2], sources), [])

    def test_only_failed_episode_is_repaired_and_notes_not_lost(self):
        with TemporaryDirectory() as tmp:
            context = Context(Path(tmp))
            workflow = d.DesktopWorkflow(context, None)
            workflow.common_prompt = lambda: '任务测试提示'
            calls = []

            def ask(scope, prompt, schema):
                calls.append(scope)
                session = 's' + str(len(calls))
                workflow.sessions[session] = {'status': 'completed', 'threadId': 'thread', 'turnId': session,
                    'executionId': context.execution_id, 'completedAt': d.now()}
                if len(calls) == 1:
                    for ep in [1, 2]:
                        (Path(tmp) / 'episodes' / f'{ep}.json').write_text(json.dumps(body(ep, short=ep == 1)))
                else:
                    self.assertEqual(scope, 'write-1')
                    self.assertIn('summary', prompt)
                    self.assertEqual(workflow.body_records[2]['session'], 's1')
                    (Path(tmp) / 'episodes/1.json').write_text(json.dumps(body(1)))
                return {'completedEpisodes': [1, 2]}, session

            workflow.ask_agent = ask
            workflow.write_batch([1, 2])
            self.assertEqual(calls, ['write-1-2', 'write-1'])
            self.assertEqual(sorted(workflow.body_records), [1, 2])
            self.assertEqual(workflow.notes[1], ['这是测试备注'])
            self.assertEqual(len(workflow.repairs), 1)
            self.assertEqual(workflow.repairs[0]['issues'][0]['episode'], 1)
            self.assertEqual(context.updates[-1]['pipelineProgress']['generatedCount'], 2)

    def test_counts_are_net_characters_and_wrong_episode_is_rejected(self):
        sample = body(1)
        sample['summary'] = '甲，' * 45
        self.assertEqual(v.count(d.validate_body(sample, 1, 10)['summary']), 45)
        with self.assertRaises(v.InvalidOutput):
            d.validate_body(sample, 2, 10)
        sample['summary'] = '甲，' * 44
        with self.assertRaises(v.InvalidBodyLength):
            d.validate_body(sample, 1, 10)

    def test_old_or_other_input_checkpoint_never_becomes_current_body(self):
        with TemporaryDirectory() as tmp:
            context = Context(Path(tmp))
            context.saved['desktop-body-1'] = {'profile': d.PROFILE, 'contentKey': 'different-input', 'body': body(1)}
            workflow = d.DesktopWorkflow(context, None)
            workflow.common_prompt = lambda: ''
            def ask(scope, prompt, schema):
                self.assertEqual(scope, 'write-1')
                raise d.RunnerError('TEST_TRANSPORT_ERROR', '合成传输错误', 502)
            workflow.ask_agent = ask
            with self.assertRaises(d.RunnerError):
                workflow.write_batch([1])
            self.assertFalse(workflow.body_records)
            self.assertFalse(workflow.bodies)

    def test_source_episode_and_times_remain_bound_to_original_video(self):
        video = {'episode': 2, 'durationSeconds': 30}
        observation = {'episode': 2, 'persons': [], 'scenes': [{'start': 0, 'end': 30, 'mode': '当下',
            'description': '合成测试', 'dialogue': ''}], 'ending': '合成结尾', 'uncertainties': []}
        self.assertEqual(d.validate_observation(observation, video), observation)
        observation['scenes'][0]['end'] = 31
        with self.assertRaises(v.InvalidOutput):
            d.validate_observation(observation, video)


if __name__ == '__main__':
    unittest.main()
