import hashlib
import os
from pathlib import Path
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import types
import unittest
from unittest.mock import patch

import media_tools as media
from desktop_agent_workflow import DesktopWorkflow
from desktop_identity_correction_runtime import _frames_valid, _video
from desktop_media_validation_cache import digest, media_validation_scope
from run_store import RunnerError


class MediaValidationCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / 'original.mp4'
        self.path.write_bytes(b'original-video-bytes')
        self.expected = hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.flow = DesktopWorkflow.__new__(DesktopWorkflow)
        self.flow.videos = {1: {'episode': 1, 'path': str(self.path), 'sha256': self.expected,
            'sizeBytes': self.path.stat().st_size, 'durationSeconds': 10.0}}
        self.flow.active = lambda: None
        self.flow.preload_image_lock = threading.RLock()
        self.flow.preload_images = {}

    def historical_fixture_clock(self):
        # These existing reuse tests model settled historical files. Fresh-file
        # corruption uses the real clock in this file and the new boundary suite.
        clock = patch('time.time_ns', return_value=time.time_ns() + 2_000_000_000)
        clock.start()
        self.addCleanup(clock.stop)

    def test_no_scope_keeps_original_hash_every_time(self):
        with patch.object(media, 'sha256', wraps=media.sha256) as hashed:
            self.assertEqual(digest(self.flow, self.path), self.expected)
            self.assertEqual(digest(self.flow, self.path), self.expected)
            self.assertEqual(hashed.call_count, 2)

    def test_repeated_mp4_authenticated_once_in_scope(self):
        self.historical_fixture_clock()
        with patch.object(media, 'sha256', wraps=media.sha256) as hashed:
            with media_validation_scope(self.flow) as cache:
                self.assertEqual(_video(self.flow, 1), _video(self.flow, 1))
                self.assertEqual(hashed.call_count, 1)
                self.assertEqual(cache.cache_hits, 1)
            self.assertEqual(cache.entries, {})

    def test_same_size_changed_bytes_and_restored_mtime_are_rehashed(self):
        info = self.path.stat()
        with patch.object(media, 'sha256', wraps=media.sha256) as hashed:
            with self.assertRaises(RunnerError):
                with media_validation_scope(self.flow):
                    _video(self.flow, 1)
                    self.path.write_bytes(b'x' * info.st_size)
                    os.utime(self.path, ns=(info.st_atime_ns, info.st_mtime_ns))
                    self.assertEqual(self.path.stat().st_mtime_ns, info.st_mtime_ns)
                    _video(self.flow, 1)
            self.assertEqual(hashed.call_count, 2)

    def test_atomic_same_byte_replacement_is_rehashed_and_allowed(self):
        with patch.object(media, 'sha256', wraps=media.sha256) as hashed:
            with media_validation_scope(self.flow):
                _video(self.flow, 1)
                replacement = self.root / 'replacement.mp4'
                replacement.write_bytes(self.path.read_bytes())
                before = self.path.stat()
                os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
                replacement.replace(self.path)
                _video(self.flow, 1)
            self.assertEqual(hashed.call_count, 3)

    def test_changed_metadata_same_bytes_revalidated_at_scope_exit(self):
        with patch.object(media, 'sha256', wraps=media.sha256) as hashed:
            with media_validation_scope(self.flow):
                _video(self.flow, 1)
                info = self.path.stat()
                os.utime(self.path, ns=(info.st_atime_ns, info.st_mtime_ns + 10_000))
            self.assertEqual(hashed.call_count, 2)

    def test_scope_exit_rejects_changed_bytes_after_last_use(self):
        with self.assertRaises(RunnerError) as raised:
            with media_validation_scope(self.flow):
                _video(self.flow, 1)
                self.path.write_bytes(b'other-data')
        self.assertEqual(raised.exception.code, 'DESKTOP_IDENTITY_CORRECTION_INVALID')

    def test_change_during_hash_never_enters_cache(self):
        original = media.sha256
        def race(path):
            value = original(path)
            Path(path).write_bytes(b'changed-during-read')
            return value
        with media_validation_scope(self.flow) as cache:
            with patch.object(media, 'sha256', side_effect=race):
                with self.assertRaises(RunnerError):
                    digest(self.flow, self.path)
            self.assertEqual(cache.entries, {})

    def test_fresh_final_validation_hashes_again_then_reuses_locally(self):
        self.historical_fixture_clock()
        with patch.object(media, 'sha256', wraps=media.sha256) as hashed:
            with media_validation_scope(self.flow):
                _video(self.flow, 1)
                with media_validation_scope(self.flow, fresh=True):
                    _video(self.flow, 1)
                    with media_validation_scope(self.flow, fresh=False):
                        _video(self.flow, 1)
                    _video(self.flow, 1)
                self.assertEqual(hashed.call_count, 2)

    def test_separate_scope_does_not_reuse_previous_digest(self):
        self.historical_fixture_clock()
        with patch.object(media, 'sha256', wraps=media.sha256) as hashed:
            for _ in range(2):
                with media_validation_scope(self.flow, fresh=False):
                    _video(self.flow, 1)
            self.assertEqual(hashed.call_count, 2)

    def test_separate_flows_do_not_share_cache(self):
        self.historical_fixture_clock()
        other = types.SimpleNamespace()
        with patch.object(media, 'sha256', wraps=media.sha256) as hashed:
            with media_validation_scope(self.flow):
                digest(self.flow, self.path)
                with media_validation_scope(other, fresh=False):
                    digest(other, self.path)
            self.assertEqual(hashed.call_count, 2)

    def test_parallel_threads_have_separate_scope(self):
        self.historical_fixture_clock()
        barrier = threading.Barrier(2)
        def work(_):
            with media_validation_scope(self.flow, fresh=False) as cache:
                digest(self.flow, self.path)
                barrier.wait(timeout=5)
                digest(self.flow, self.path)
                return cache.hash_calls, cache.cache_hits
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(work, range(2))), [(1, 1), (1, 1)])

    def test_exception_does_not_leave_cache_on_flow(self):
        with self.assertRaises(ValueError):
            with media_validation_scope(self.flow) as cache:
                digest(self.flow, self.path)
                raise ValueError('original failure')
        self.assertEqual(cache.entries, {})
        with patch.object(media, 'sha256', wraps=media.sha256) as hashed:
            digest(self.flow, self.path)
            self.assertEqual(hashed.call_count, 1)

    def _frame(self):
        path = self.root / 'frame.png'
        path.write_bytes(b'fixture-pixel-bytes')
        row = {'episode': 1, 'timeSeconds': 2.0, 'path': str(path),
               'sha256': hashlib.sha256(path.read_bytes()).hexdigest(), 'videoSha256': self.expected}
        self.flow.preload_images[(1, self.expected, 2.0)] = row
        return {**row, 'frameId': 'original-frame'}

    def test_frame_and_preloaded_frame_share_only_byte_digest(self):
        self.historical_fixture_clock()
        frame = self._frame()
        with patch.object(media, 'sha256', wraps=media.sha256) as hashed:
            with media_validation_scope(self.flow):
                _frames_valid(self.flow, [frame])
                _frames_valid(self.flow, [frame])
            self.assertEqual(hashed.call_count, 1)

    def test_cached_pixel_does_not_approve_wrong_video_or_time(self):
        frame = self._frame()
        with media_validation_scope(self.flow):
            _frames_valid(self.flow, [frame])
            for altered in ({**frame, 'videoSha256': '0' * 64}, {**frame, 'timeSeconds': 20.0}):
                with self.assertRaises(RunnerError):
                    _frames_valid(self.flow, [altered])

    def test_cached_pixel_does_not_approve_duplicate_frame_ids(self):
        frame = self._frame()
        with media_validation_scope(self.flow):
            _frames_valid(self.flow, [frame])
            with self.assertRaises(RunnerError):
                _frames_valid(self.flow, [frame, frame])

    def test_symlink_remains_rejected_by_existing_media_validator(self):
        link = self.root / 'link.mp4'
        link.symlink_to(self.path)
        with media_validation_scope(self.flow):
            _video(self.flow, 1)
            self.flow.videos[1]['path'] = str(link)
            with self.assertRaises(RunnerError):
                _video(self.flow, 1)


if __name__ == '__main__': unittest.main()
