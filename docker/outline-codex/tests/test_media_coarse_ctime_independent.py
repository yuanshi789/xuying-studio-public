"""Linux coarse-ctime boundary simulation; no model/production operations."""
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

A = Path(__file__).resolve().parents[1]
if os.environ.get('OUTLINE_IDENTITY_RUNTIME'):
    sys.path.insert(0, os.environ['OUTLINE_IDENTITY_RUNTIME'])
else:
    sys.path[:0] = [str(A / 'media-cache-coarse-clock-fix/candidate'),
        str(A / 'identity-scene-recovery-release/candidate')]
sys.path.insert(1, str(A / 'identity-scene-recovery-release/independent-tests'))
import desktop_media_validation_cache as media_cache
import desktop_name_proof_cache as proof_cache
import test_name_proof_cache as proof_fixture
from run_store import RunnerError


class IndependentCoarseCtime(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'original.mp4'
        self.path.write_bytes(b'original-media')
        self.initial = hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.flow = SimpleNamespace()
        self.signature = media_cache._signature(self.path)

    def test_recent_same_signature_rehashes_instead_of_returning_old_bytes(self):
        with patch.object(media_cache, '_signature', return_value=self.signature):
            with media_cache.media_validation_scope(self.flow):
                self.assertEqual(media_cache.digest(self.flow, self.path), self.initial)
                self.path.write_bytes(b'changed--media')
                self.assertEqual(self.path.stat().st_size, self.signature[2])
                changed = hashlib.sha256(self.path.read_bytes()).hexdigest()
                self.assertNotEqual(changed, self.initial)
                self.assertEqual(media_cache.digest(self.flow, self.path), changed)

    def test_recent_same_signature_change_after_last_use_fails_scope_exit(self):
        with patch.object(media_cache, '_signature', return_value=self.signature):
            with self.assertRaises(RunnerError):
                with media_cache.media_validation_scope(self.flow):
                    self.assertEqual(media_cache.digest(self.flow, self.path), self.initial)
                    self.path.write_bytes(b'changed--media')

    def test_stable_original_still_hashes_once_inside_scope(self):
        old = time.time_ns() - 3600 * 1_000_000_000
        stable = (*self.signature[:3], old, old)
        with patch.object(media_cache, '_signature', return_value=stable):
            with media_cache.media_validation_scope(self.flow) as cache:
                self.assertEqual(media_cache.digest(self.flow, self.path), self.initial)
                self.assertEqual(media_cache.digest(self.flow, self.path), self.initial)
            self.assertEqual(cache.hash_calls, 1)
            self.assertEqual(cache.cache_hits, 1)

    def test_future_file_clock_never_becomes_a_cache_hit(self):
        future = time.time_ns() + 3600 * 1_000_000_000
        signature = (*self.signature[:3], future, future)
        with patch.object(media_cache, '_signature', return_value=signature):
            with media_cache.media_validation_scope(self.flow) as cache:
                media_cache.digest(self.flow, self.path)
                media_cache.digest(self.flow, self.path)
            self.assertEqual(cache.cache_hits, 0)
            self.assertEqual(cache.hash_calls, 3)

    def test_warm_full_proof_cannot_hide_recent_media_change_at_scope_exit(self):
        fixture = proof_fixture.ProofCacheTests('test_identical_completed_proof_is_authenticated_once_and_copy_isolated')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        original = proof_cache.NameProofCache._media_snapshot
        cache = proof_cache.NameProofCache(fixture.flow)
        cache.stable_before_ns = time.time_ns() + 10_000_000_000
        frozen = original(cache, fixture.record)
        stamp = media_cache._signature(fixture.frame)
        expected = fixture.attachment['sha256']
        def verify():
            result = fixture.verify()
            self.assertEqual(media_cache.digest(fixture.flow, fixture.frame), expected)
            return result
        with patch.object(media_cache, '_signature', return_value=stamp), \
                patch.object(proof_cache.NameProofCache, '_media_snapshot', return_value=frozen):
            with self.assertRaises(RunnerError):
                with proof_cache.validation_scope(fixture.flow):
                    fixture.get(verify=verify)
                    fixture.frame.write_bytes(b'frame-two')
                    fixture.get(verify=verify)
                    self.assertEqual(fixture.calls, 1)

    def test_recent_media_reuses_only_after_fresh_byte_authentication(self):
        fixture = proof_fixture.ProofCacheTests('test_identical_completed_proof_is_authenticated_once_and_copy_isolated')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        original_signature = fixture.store._state_signature
        frozen = original_signature(fixture.frame)
        media_signature = media_cache._signature(fixture.frame)
        def signature(path):
            return frozen if Path(path) == fixture.frame else original_signature(path)
        def verify():
            result = fixture.verify()
            if media_cache.digest(fixture.flow, fixture.frame) != fixture.attachment['sha256']:
                raise RunnerError('INDEPENDENT_MEDIA_CHANGED', 'original frame bytes changed', 422)
            return result
        with patch.object(fixture.store, '_state_signature', side_effect=signature), \
                patch.object(media_cache, '_signature', return_value=media_signature), \
                patch.object(proof_cache.media, 'sha256', wraps=proof_cache.media.sha256) as digest:
            with self.assertRaises(RunnerError):
                with proof_cache.validation_scope(fixture.flow):
                    first = fixture.get(verify=verify)
                    before = digest.call_count
                    second = fixture.get(verify=verify)
                    self.assertEqual(first, second)
                    self.assertEqual(fixture.calls, 1)
                    self.assertTrue(any(Path(call.args[0]) == fixture.frame
                        for call in digest.call_args_list[before:]))
                    fixture.frame.write_bytes(b'frame-two')
                    self.assertEqual(fixture.frame.stat().st_size, frozen[2])
                    fixture.get(verify=verify)
        self.assertEqual(fixture.calls, 2)

    def test_recent_ancestor_json_same_stat_still_binds_actual_bytes(self):
        fixture = proof_fixture.ProofCacheTests('test_identical_completed_proof_is_authenticated_once_and_copy_isolated')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        ancestry = proof_cache.NameProofCache(fixture.flow).ancestry
        path = fixture.store.directory(fixture.ids[2]) / 'state.json'
        signature = fixture.store._state_signature(path)
        with patch.object(fixture.store, '_state_signature', return_value=signature):
            first = ancestry._signature(fixture.ids[2], 'state.json')
            original = path.read_bytes()
            path.write_bytes(b' ' + original[1:])
            second = ancestry._signature(fixture.ids[2], 'state.json')
            self.assertEqual(first[:5], second[:5])
            self.assertNotEqual(first, second)


if __name__ == '__main__':
    unittest.main()
