"""Offline behavior checks: completed receipt handoff, drafts, source and claim races."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import test_media_prefetch as fixtures
from test_media_prefetch import wait_until, workflow, prefetch, v, desktop_outline_tools


class CompletedPrefetchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.flow = fixtures.WorkflowTests().flow(Path(self.tmp.name))
        self.flow.expected = [1, 2, 3]
        self.flow.videos[3] = {'episode': 3, 'sha256': '3' * 64, 'durationSeconds': 10.0}
        for ep in self.flow.expected:
            source = fixtures.WorkflowTests.observation(ep)
            session = 'source-' + str(ep)
            self.flow.sources[ep], self.flow.source_sessions[ep] = source, session
            self.flow.reads[session] = {'status': 'completed', 'session': session,
                'videoSha256': self.flow.videos[ep]['sha256'], 'observationSha256': v.digest(source)}

    def choices(self):
        return self.flow.media_prefetch_candidates(set(), set(), 4)

    def coordinator(self, prepare):
        f = self.flow
        media = prefetch.MediaPrefetch('run', Path(self.tmp.name)/'events.jsonl',
            f.media_prefetch_candidates, prepare, f.active, f.media_prefetch_binding_valid)
        return media

    def events(self):
        p = Path(self.tmp.name)/'events.jsonl'
        return [json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []

    def test_verified_completed_receipt_skipped_but_draft_file_and_body_still_eligible(self):
        self.flow.body_records[1] = {'episode': 1, 'bodySha256': 'a' * 64}
        self.flow.bodies[2] = {'episode': 2, 'unapproved': True}
        (self.flow.root/'episodes/2.json').write_text('{"episode":2,"unapproved":true}')
        self.assertEqual([r['episode'] for r in self.choices()], [2, 3])
        self.assertEqual(self.choices()[0]['plans'], prefetch.local_strip_plans(
            [self.flow.sources[2]], self.flow.videos))

    def test_binding_yields_after_verified_restore_without_changing_source(self):
        candidate = self.choices()[0]
        before = deepcopy(self.flow.sources[1])
        self.assertTrue(self.flow.media_prefetch_binding_valid(candidate))
        with self.flow.lock:
            self.flow.body_records[1] = {'episode': 1, 'bodySha256': 'a' * 64}
        self.assertFalse(self.flow.media_prefetch_binding_valid(candidate))
        self.assertEqual(self.flow.sources[1], before)
        self.assertTrue(self.flow.media_prefetch_binding_valid(self.choices()[0]))

    def test_source_and_receipt_validation_remain_required_for_unfinished_episode(self):
        candidate = self.choices()[0]
        self.flow.sources[1]['ending'] = 'different source'
        self.assertFalse(self.flow.media_prefetch_binding_valid(candidate))
        self.assertNotIn(1, [r['episode'] for r in self.choices()])
        self.flow.reads['source-1']['observationSha256'] = v.digest(self.flow.sources[1])
        renewed = self.choices()[0]
        self.assertNotEqual(renewed['key'], candidate['key'])
        self.assertTrue(self.flow.media_prefetch_binding_valid(renewed))

    def test_running_and_queued_completed_restore_yield_but_unfinished_work_proceeds(self):
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()
        prepared=[]
        def prepare(item, check):
            if item['episode']==1:
                entered.set()
                self.assertTrue(release.wait(3))
            check()
            prepared.append(item['episode'])
            if item['episode']==3:finished.set()
            return []
        media=self.coordinator(prepare)
        try:
            media.notify()
            self.assertTrue(entered.wait(2))
            with self.flow.lock:
                self.flow.body_records[1]={'episode':1}
                self.flow.body_records[2]={'episode':2}
            media.notify()
            release.set()
            self.assertTrue(finished.wait(2))
            wait_until(lambda:media.future is None)
            self.assertEqual(prepared,[3])
            self.assertTrue(any(r['event']=='yielded' and r['episode']==1 for r in self.events()))
            self.assertFalse(any(r['event']=='started' and r['episode']==2 for r in self.events()))
            self.assertIsNone(media.cancelled)
        finally:
            release.set();media.close()

    def test_concurrent_claim_and_restore_do_not_deadlock_or_cancel_remaining_episode(self):
        entered, release, done = threading.Event(), threading.Event(), threading.Event()
        barrier=threading.Barrier(3);errors=[];prepared=[]
        def prepare(item,check):
            if item['episode']==1:
                entered.set();self.assertTrue(release.wait(3))
            check();prepared.append(item['episode']);done.set();return []
        media=self.coordinator(prepare)
        def restore():
            try:
                barrier.wait(2)
                with self.flow.lock:self.flow.body_records[1]={'episode':1}
                media.notify()  # Preserve coordinator -> workflow lock order.
            except BaseException as error:errors.append(error)
        def claim():
            try:barrier.wait(2);media.claim([1,2])
            except BaseException as error:errors.append(error)
        threads=[threading.Thread(target=restore),threading.Thread(target=claim)]
        try:
            media.notify();self.assertTrue(entered.wait(2))
            for t in threads:t.start()
            barrier.wait(2)
            for t in threads:t.join(2);self.assertFalse(t.is_alive())
            release.set();self.assertTrue(done.wait(2))
            wait_until(lambda:media.future is None)
            self.assertEqual(errors,[]);self.assertEqual(prepared,[3])
            self.assertIsNone(media.cancelled)
        finally:
            release.set()
            for t in threads:
                if t.ident is not None:t.join(2)
            media.close()

    def test_bad_restore_receipt_does_not_certify_body_or_remove_prefetch_candidate(self):
        f=self.flow
        f.actual_engine='codex-app-server'
        f.identity_commit_checkpoint=lambda:(None,None)
        body={'episode':1,'summary':'a','synopsis':'b','content':'c','notes':[]}
        saved={'profile':workflow.PROFILE,'contentKey':f.content_key,'body':body,
            'receipt':{'episode':1,'session':'writer','bodySha256':'wrong','counts':{},'completedAt':'now'},
            'session':{}}
        f.desktop_checkpoint=lambda key:(saved,'a'*32)
        f.restore_unapproved_drafts=lambda eps:None
        called=[];f.write_returned_body=lambda ep:called.append(ep)
        with patch.object(workflow,'validate_body',side_effect=lambda b,*args:b):
            f.write_batch([1])
        self.assertEqual(called,[1]);self.assertNotIn(1,f.body_records)
        self.assertIn(1,[r['episode'] for r in self.choices()])

    def test_foreground_media_remains_available_for_completed_episode(self):
        # Identity/supplement validation may intentionally need prior pixels.
        # The new exclusion is confined to speculative eligibility.
        f=self.flow;f.body_records[1]={'episode':1};calls=[]
        class FakeTools:
            def __init__(self,*args,**kwargs):pass
            def strip(self,*args,**kwargs):
                calls.append((args,kwargs))
                return {name:[] if name=='frames' else 'fixture' for name in
                    ('episode','path','sha256','videoSha256','crop','view','frames','stripCacheKey')}
        with patch.object(desktop_outline_tools,'DesktopTools',FakeTools):
            f.preloaded_scene_strip(1,0,1,8)
        self.assertEqual(len(calls),1)
        self.assertEqual(calls[0][1],{'view':'full'})


if __name__=='__main__':unittest.main()
