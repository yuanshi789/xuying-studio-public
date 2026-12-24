"""Real native HTTP plumbing with synthetic bytes, including commit restoration."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from test_gemini_scoped_identity_receipts import PNG
from test_gemini_writer_retry import GeminiWriterRecovery, body, reply, writer
import desktop_identity_conflicts as identity


class NativeIdentityCommit(unittest.TestCase):
    setUp = GeminiWriterRecovery.setUp
    tearDown = GeminiWriterRecovery.tearDown
    opener = GeminiWriterRecovery.opener

    def test_native_resolver_commits_and_restores_with_unchanged_episode(self):
        self.context.run_id = 'c' * 32
        self.flow.expected = [1, 2]
        self.flow.videos[1]['durationSeconds'] = 5.
        self.flow.sources = {1: {'persons': [
            {'name': name, 'description': '合成来源', 'nameEvidence': '00:01 字卡“' + name + '”'}
            for name in ('林晴', '林睛')]}}
        self.flow.bodies = {1: body(), 2: {**body(), 'episode': 2}}
        self.flow.bodies[1]['summary'] = '林晴和林睛' + '甲' * 45
        before = deepcopy(self.flow.bodies)
        def frame(episode, seconds):
            path = self.root / (str(episode) + '-' + str(seconds) + '.png')
            path.write_bytes(PNG)
            return {'episode': episode, 'timeSeconds': seconds, 'path': str(path),
                'sha256': writer.media.sha256(path), 'videoSha256': self.video['sha256']}
        self.flow.preloaded_frame = frame
        original_ask = self.flow.ask_agent
        def ask(stage, prompt, schema, images):
            material = json.loads(prompt.split('<identity_material>\n')[1].split('\n</identity_material>')[0])
            decisions = []
            for group in material['suspectedConflicts']:
                decisions.append({'groupId': group['id'], 'resolution': 'same_person',
                    'canonicalName': '林晴', 'evidence': [{'frameId': group['allowedFrameIds'][0], 'quote': '林晴'}],
                    'reason': '合成原图字卡辨认', 'occurrences': []})
            with patch('urllib.request.build_opener', return_value=self.opener(reply(result={'decisions': decisions}))):
                return original_ask(stage, prompt, schema, images=images)
        self.flow.ask_agent = ask
        self.flow.resolve_identity_conflicts()
        self.assertEqual(1, self.context.calls)
        self.assertEqual(before[2], self.flow.bodies[2])
        self.assertEqual('林晴和林晴' + '甲' * 45, self.flow.bodies[1]['summary'])
        self.assertEqual({'1'}, set(self.context.checkpoints['desktop-identity-commit']['bodies']))
        commit, origin = self.flow.identity_commit_checkpoint()
        self.assertIsNotNone(commit)
        self.assertIsNone(origin)
        self.flow.resolve_identity_conflicts()
        self.assertEqual(1, self.context.calls)


if __name__ == '__main__':
    unittest.main()
