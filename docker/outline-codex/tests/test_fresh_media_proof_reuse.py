"""Fresh pixels retain byte authentication while unchanged proofs are reused."""
from copy import deepcopy
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import desktop_media_validation_cache as media_cache
import desktop_name_proof_cache as proof_cache
from desktop_identity_correction_runtime import _frames_valid, _video
from run_store import RunnerError, RunCancelled
import test_name_proof_cache as fixture


class FreshProofReuseTests(unittest.TestCase):
    def setUp(self):
        self.h = fixture.ProofCacheTests('test_identical_completed_proof_is_authenticated_once_and_copy_isolated')
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)
        self.h.flow.preloaded_frame = lambda ep, second: deepcopy(
            self.h.flow.preload_images[(ep, self.h.flow.videos[ep]['sha256'], float(second))])

    def verify(self):
        result = self.h.verify()
        _frames_valid(self.h.flow, self.h.record['frames'])
        _video(self.h.flow, 1)
        return result

    def get(self, record=None):
        return self.h.get(record=record, verify=self.verify)

    def freeze_media_stats(self):
        original = self.h.store._state_signature
        paths = [self.h.frame, self.h.video]
        signatures = {str(path): original(path) for path in paths}
        byte_signatures = {str(path): media_cache._signature(path) for path in paths}
        self.enterContext(patch.object(self.h.store, '_state_signature',
            side_effect=lambda path: signatures.get(str(path), original(path))))
        real = media_cache._signature
        self.enterContext(patch.object(media_cache, '_signature',
            side_effect=lambda path: byte_signatures.get(str(path), real(path))))

    def test_recent_unchanged_files_reuse_full_proof_but_rehash_each_hit(self):
        with patch.object(proof_cache.media, 'sha256', wraps=proof_cache.media.sha256) as digest:
            with proof_cache.validation_scope(self.h.flow):
                self.get()
                for _ in range(4):
                    before = digest.call_count
                    self.assertEqual(self.get()['value'], 1)
                    self.assertGreaterEqual(digest.call_count - before, 2)
        self.assertEqual(self.h.calls, 1)

    def test_restored_frame_created_inside_scope_can_reuse_after_authentication(self):
        self.h.flow.preload_images.clear()
        original_verify = self.verify
        def materialize():
            if not self.h.flow.preload_images:
                path = self.h.frame.with_name('restored.png')
                path.write_bytes(self.h.frame.read_bytes())
                row = {**self.h.attachment, 'path': str(path)}
                self.h.flow.preload_images[(1, self.h.flow.videos[1]['sha256'], 1.)] = row
            return original_verify()
        with proof_cache.validation_scope(self.h.flow):
            for _ in range(5):
                self.h.get(verify=materialize)
        # First validation materializes a new dependency; second authenticates
        # the now-complete snapshot. Later calls reuse only that exact proof.
        self.assertEqual(self.h.calls, 2)

    def test_same_size_same_stamp_frame_mutation_reauthenticates_and_rejects(self):
        self.freeze_media_stats()
        with self.assertRaises(RunnerError), proof_cache.validation_scope(self.h.flow):
            self.get()
            self.h.frame.write_bytes(b'frame-two')
            self.get()
        self.assertEqual(self.h.calls, 2)

    def test_same_size_same_stamp_video_mutation_reauthenticates_and_rejects(self):
        self.freeze_media_stats()
        with self.assertRaises(RunnerError), proof_cache.validation_scope(self.h.flow):
            self.get()
            self.h.video.write_bytes(b'video-two')
            self.get()
        self.assertEqual(self.h.calls, 2)

    def test_same_stamp_mutation_after_hit_is_rejected_at_scope_exit(self):
        self.freeze_media_stats()
        with self.assertRaises(RunnerError), proof_cache.validation_scope(self.h.flow):
            self.get(); self.get()
            self.assertEqual(self.h.calls, 1)
            self.h.frame.write_bytes(b'frame-two')

    def test_wall_clock_advance_does_not_remove_recent_byte_check(self):
        self.freeze_media_stats()
        with self.assertRaises(RunnerError), proof_cache.validation_scope(self.h.flow):
            self.get()
            with patch('time.time_ns', return_value=time.time_ns() + 3_600_000_000_000):
                self.h.frame.write_bytes(b'frame-two')
                self.get()
        self.assertEqual(self.h.calls, 2)

    def test_fresh_hit_preserves_stop_and_delete_fences(self):
        with proof_cache.validation_scope(self.h.flow):
            self.get(); self.get()
            self.assertEqual(self.h.calls, 1)
            self.h.flow.ctx.cancel_event.set()
            with self.assertRaises(RunCancelled): self.get()
            self.h.flow.ctx.cancel_event.clear()
            with patch.object(self.h.store, 'require_job_not_deleted',
                    side_effect=RunnerError('JOB_DELETED', 'deleted', 410)):
                with self.assertRaises(RunnerError): self.get()
            self.assertEqual(self.h.calls, 1)

    def test_unknown_reserved_failed_records_never_reuse_completed_proof(self):
        with proof_cache.validation_scope(self.h.flow):
            self.get(); self.get()
            for status in ('unknown', 'reserved', 'failed'):
                record = {**self.h.record, 'status': status}
                self.get(record); self.get(record)
        self.assertEqual(self.h.calls, 7)

    def test_fresh_final_scope_reauthenticates_once(self):
        with proof_cache.validation_scope(self.h.flow):
            self.get(); self.get()
        with proof_cache.validation_scope(self.h.flow):
            self.get(); self.get()
        self.assertEqual(self.h.calls, 2)

    @unittest.skipUnless(sys.platform.startswith('linux') and Path('/dev/shm').is_dir(),
        'actual Linux tmpfs')
    def test_actual_linux_tmpfs_same_size_mtime_restore_20_iterations(self):
        with tempfile.TemporaryDirectory(dir='/dev/shm') as root:
            for index in range(20):
                path = Path(root) / str(index)
                path.write_bytes(b'frame-one')
                frame = {**self.h.attachment, 'path': str(path)}
                self.h.record['frames'] = [frame]
                self.h.flow.preload_images[(1, self.h.flow.videos[1]['sha256'], 1.)] = deepcopy(frame)
                with self.assertRaises(RunnerError), proof_cache.validation_scope(self.h.flow):
                    self.get(); self.get()
                    before = path.stat(); path.write_bytes(b'frame-two')
                    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
                    self.get()


if __name__ == '__main__':
    unittest.main()
