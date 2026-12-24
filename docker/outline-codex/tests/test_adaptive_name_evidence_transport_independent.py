"""Real transport image-admission checks for resumed adaptive requests.

Uses tiny PNGs in distinct old/new run directories. No HTTP opener or model.
"""
from copy import deepcopy
import base64
import hashlib
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, os.environ.get('OUTLINE_IDENTITY_RUNTIME', str(HERE.parent / 'candidate')))
sys.path.insert(1, str(HERE.parent / 'baseline-tests') if (HERE.parent / 'baseline-tests').is_dir() else str(HERE))
from test_gemini_writer_retry import Context
import desktop_name_evidence_runtime as recovery
from native_gemini_video_transport import NativeGeminiVideoClient
from run_store import RunnerError

PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aDXkAAAAASUVORK5CYII=')


class ResumeImageAdmissionControls(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.old = self.root / 'old-run'
        self.new = self.root / 'new-run'
        self.old.mkdir()
        self.new.mkdir()
        self.ctx = Context(self.new)
        self.flow = SimpleNamespace(videos={1: {'sha256': 'a' * 64, 'durationSeconds': 100}},
                                    preloaded_frame=self.current_frame)
        self.client = SimpleNamespace(request=self.ctx.request, context=self.ctx,
                                      _require_active=self.ctx.require_active)

    def tearDown(self):
        self.temp.cleanup()

    def frame(self, root, second):
        path = root / ('frame-' + str(second) + '.png')
        path.write_bytes(PNG)
        return {'frameId': 'pixel-' + str(second), 'episode': 1, 'timeSeconds': float(second),
                'path': str(path), 'sha256': hashlib.sha256(PNG).hexdigest(), 'videoSha256': 'a' * 64}

    def current_frame(self, episode, second):
        self.assertEqual(episode, 1)
        return self.frame(self.new, second)

    def materialize(self, old_count, added_count):
        frames = [self.frame(self.old, index) for index in range(old_count)]
        additions = [self.frame(self.old, old_count + index) for index in range(added_count)]
        references = [(frame, {'visibleTexts': ['顾清禾']}, {}, True) for frame in additions]
        prior = {'decisions': [{'canonicalName': '顾清禾', 'evidence': [
            {'frameId': frames[0]['frameId'], 'quote': '顾清禾'},
            {'frameId': frames[-1]['frameId'], 'quote': '目标场景'}]}]}
        group = {'targetEpisode': 1, 'variants': ['林昭远']}
        original = deepcopy(frames)
        with patch.object(recovery, 'references', return_value=references):
            materialized, sources = recovery._frames(self.flow, {}, {}, group, {}, {'frames': frames}, prior)
        self.assertEqual(frames, original)
        return materialized, sources, additions

    def admit(self, frames):
        images = [{'path': frame['path'], 'sha256': frame['sha256']} for frame in frames]
        return NativeGeminiVideoClient._original_image_parts(self.client, images)

    def test_old_seventeen_plus_two_verified_frames_are_real_transport_compatible(self):
        frames, sources, _ = self.materialize(17, 2)
        self.assertEqual(len(frames), 19)
        self.assertTrue(all(Path(frame['path']).is_relative_to(self.new) for frame in frames))
        self.assertTrue(all(Path(frame['path']).is_relative_to(self.old) for frame in sources))
        for current, source in zip(frames, sources):
            self.assertEqual({key: value for key, value in current.items() if key != 'path'},
                             {key: value for key, value in source.items() if key != 'path'})
        parts, receipts = self.admit(frames)
        self.assertEqual(len(parts), 19)
        self.assertEqual(len(receipts), 19)
        self.assertTrue(all(receipt['mimeType'] == 'image/png' for receipt in receipts))

    def test_twenty_four_cap_preserves_required_old_citations_and_useful_text(self):
        frames, _sources, additions = self.materialize(24, 12)
        identifiers = {frame['frameId'] for frame in frames}
        self.assertEqual(len(frames), 24)
        self.assertTrue({'pixel-0', 'pixel-23'} <= identifiers)
        self.assertTrue({frame['frameId'] for frame in additions} <= identifiers)
        self.assertEqual(len(self.admit(frames)[0]), 24)

    def test_transport_refuses_old_run_paths_even_if_pixels_are_valid(self):
        frame = self.frame(self.old, 1)
        with self.assertRaises(RunnerError) as caught:
            self.admit([frame])
        self.assertEqual(caught.exception.code, 'INVALID_NATIVE_IMAGES')

    def test_transport_refuses_twenty_five_run_local_frames(self):
        frames = [self.frame(self.new, i) for i in range(25)]
        with self.assertRaises(RunnerError) as caught:
            self.admit(frames)
        self.assertEqual(caught.exception.code, 'INVALID_NATIVE_IMAGES')

    def test_symlink_does_not_satisfy_run_local_copy_requirement(self):
        old = self.frame(self.old, 1)
        link = self.new / 'link.png'
        link.symlink_to(old['path'])
        with self.assertRaises(RunnerError) as caught:
            self.admit([{**old, 'path': str(link)}])
        self.assertEqual(caught.exception.code, 'INVALID_NATIVE_IMAGES')


if __name__ == '__main__':
    unittest.main()
