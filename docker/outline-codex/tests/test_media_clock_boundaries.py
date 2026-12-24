"""Fresh files must not gain immutability from coarse filesystem timestamps."""
from copy import deepcopy
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

import desktop_media_validation_cache as cache
from desktop_identity_correction_runtime import _video
from desktop_name_proof_cache import authenticated, proof_validation_scope
from desktop_source_binding_scope import SourceBindingAncestry
import test_startup_scope as startup
import test_name_proof_cache as proof_fixture
from run_store import RunnerError


class RecentMediaClockTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/'video.mp4';self.path.write_bytes(b'original')
        self.expected=hashlib.sha256(b'original').hexdigest()
        self.flow=types.SimpleNamespace(videos={1:{'episode':1,'path':str(self.path),'sha256':self.expected,
            'sizeBytes':8,'durationSeconds':1}},active=lambda:None)
    def mutate(self):
        before=self.path.stat();self.path.write_bytes(b'changed!');os.utime(self.path,ns=(before.st_atime_ns,before.st_mtime_ns))
    def test_identical_recent_signature_rehashes_on_second_use(self):
        signature=cache._signature(self.path)
        with patch.object(cache,'_signature',return_value=signature),self.assertRaises(RunnerError):
            with cache.media_validation_scope(self.flow) as scope:
                _video(self.flow,1);self.mutate();_video(self.flow,1)
        self.assertEqual(scope.hash_calls,2);self.assertEqual(scope.cache_hits,0)
    def test_identical_recent_signature_rehashes_at_scope_exit(self):
        signature=cache._signature(self.path)
        with patch.object(cache,'_signature',return_value=signature),self.assertRaises(RunnerError):
            with cache.media_validation_scope(self.flow) as scope:
                _video(self.flow,1);self.mutate()
        self.assertEqual(scope.hash_calls,2)
    def test_settled_file_keeps_one_hash(self):
        old=list(cache._signature(self.path));old[3]=old[4]=time.time_ns()-2_000_000_000
        with patch.object(cache,'_signature',return_value=tuple(old)):
            with cache.media_validation_scope(self.flow) as scope:
                _video(self.flow,1);_video(self.flow,1)
        self.assertEqual((scope.hash_calls,scope.cache_hits),(1,1))
    def test_fresh_unchanged_file_uses_read_read_exit(self):
        with cache.media_validation_scope(self.flow) as scope:
            _video(self.flow,1);_video(self.flow,1)
        self.assertEqual((scope.hash_calls,scope.cache_hits),(3,0))
    @unittest.skipUnless(sys.platform.startswith('linux') and Path('/dev/shm').is_dir(),'actual Linux tmpfs')
    def test_actual_linux_tmpfs_same_size_mtime_restore_20_iterations(self):
        with tempfile.TemporaryDirectory(dir='/dev/shm') as root:
            for index in range(20):
                path=Path(root)/str(index);path.write_bytes(b'original')
                flow=types.SimpleNamespace(videos={1:{'episode':1,'path':str(path),'sha256':self.expected,
                    'sizeBytes':8,'durationSeconds':1}},active=lambda:None)
                with self.assertRaises(RunnerError):
                    with cache.media_validation_scope(flow):
                        _video(flow,1);before=path.stat();path.write_bytes(b'changed!')
                        os.utime(path,ns=(before.st_atime_ns,before.st_mtime_ns));_video(flow,1)


class FreshProofAndAncestryTests(unittest.TestCase):
    def setUp(self):
        self.h=proof_fixture.ProofCacheTests('test_identical_completed_proof_is_authenticated_once_and_copy_isolated')
        self.h.setUp();self.addCleanup(self.h.doCleanups)
    def test_fresh_media_never_skips_full_proof_with_identical_stat(self):
        original=self.h.store._state_signature;frozen=original(self.h.frame)
        def signature(path):return frozen if Path(path)==self.h.frame else original(path)
        with patch.object(self.h.store,'_state_signature',side_effect=signature):
            with proof_validation_scope(self.h.flow):
                self.h.get();self.h.frame.write_bytes(b'frame-two');self.h.get()
        self.assertEqual(self.h.calls,2)
    def test_recent_ancestor_content_change_same_stat_is_rejected(self):
        store=self.h.store;frozen={};original=store._state_signature
        def signature(path):return frozen.setdefault(str(path),original(path))
        with patch.object(store,'_state_signature',side_effect=signature):
            with SourceBindingAncestry(self.h.flow,enabled=True) as scope:
                scope.require(self.h.ids[2])
                path=store.directory(self.h.ids[1])/'request.json';before=path.stat()
                path.write_bytes(path.read_bytes().replace(b'gemini-test',b'gemini-best'))
                os.utime(path,ns=(before.st_atime_ns,before.st_mtime_ns))
                with self.assertRaises(RunnerError):scope.require(self.h.ids[2])
                scope.cache.clear()
    def test_recent_ancestor_change_after_last_use_rejected_at_exit(self):
        store=self.h.store;frozen={};original=store._state_signature
        def signature(path):return frozen.setdefault(str(path),original(path))
        with patch.object(store,'_state_signature',side_effect=signature),self.assertRaises(RunnerError):
            with SourceBindingAncestry(self.h.flow,enabled=True) as scope:
                scope.require(self.h.ids[2]);path=store.directory(self.h.ids[1])/'state.json'
                path.write_bytes(path.read_bytes().replace(b'failed',b'staled'))

if __name__=='__main__':unittest.main()
