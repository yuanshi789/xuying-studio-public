"""Additional independent snapshot boundaries; no model or production access."""
import os
from pathlib import Path
import unittest
from unittest.mock import patch
import desktop_name_proof_cache as cache
import test_name_proof_cache as fixtures


class IndependentFreshSnapshots(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.ProofCacheTests('test_identical_completed_proof_is_authenticated_once_and_copy_isolated')
        self.f.setUp();self.addCleanup(self.f.doCleanups)

    def test_mutation_during_fresh_hash_disables_the_snapshot(self):
        proof=cache.NameProofCache(self.f.flow)
        original=cache.media.sha256
        def changing(path):
            result=original(path)
            if Path(path)==self.f.frame:self.f.frame.write_bytes(b'frame-new-with-different-size')
            return result
        with patch.object(cache.media,'sha256',side_effect=changing):
            self.assertIsNone(proof._media_snapshot(self.f.record))

    def test_not_sent_projection_never_reuses_a_completed_proof(self):
        with cache.validation_scope(self.f.flow):
            self.f.get();self.f.get();self.assertEqual(self.f.calls,1)
            reserved={**self.f.record,'status':'not-sent'}
            self.f.get(record=reserved);self.f.get(record=reserved)
            self.assertEqual(self.f.calls,3)

    def test_equal_bytes_replaced_inode_still_reauthenticates(self):
        with cache.validation_scope(self.f.flow):
            self.f.get();self.f.get();self.assertEqual(self.f.calls,1)
            old=self.f.frame.stat().st_ino
            replacement=self.f.frame.with_suffix('.new');replacement.write_bytes(self.f.frame.read_bytes())
            os.replace(replacement,self.f.frame)
            self.assertNotEqual(old,self.f.frame.stat().st_ino)
            self.f.get();self.assertEqual(self.f.calls,2)

if __name__=='__main__':unittest.main()
