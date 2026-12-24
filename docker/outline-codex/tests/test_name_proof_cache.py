from copy import deepcopy
import hashlib
import os
from pathlib import Path
import types
import time
import unittest
from unittest.mock import patch

import test_startup_scope as scope_fixture
from run_store import RunnerError, RunCancelled
from desktop_name_proof_cache import authenticated, proof_validation_scope, validation_scope
import desktop_name_assertion_proof as proof
import desktop_name_assertion_commit as commit
import desktop_name_assertion_runtime as runtime
from gemini_desktop_workflow import GeminiDesktopWorkflow
from desktop_agent_workflow import DesktopWorkflow


class ProofCacheTests(unittest.TestCase):
    change = scope_fixture.StartupScopeTests.change
    def setUp(self):
        scope_fixture.StartupScopeTests.setUp(self)
        root = Path(self.temp.name)
        self.frame = root / 'frame.png'; self.frame.write_bytes(b'frame-one')
        self.video = root / 'video.mp4'; self.video.write_bytes(b'video-one')
        sha = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
        self.flow.videos = {1: {'episode':1, 'path':str(self.video), 'sha256':sha(self.video),
            'sizeBytes':self.video.stat().st_size, 'durationSeconds':30}}
        self.attachment = {'episode':1, 'timeSeconds':1., 'path':str(self.frame),
            'sha256':sha(self.frame), 'videoSha256':sha(self.video), 'frameId':'f1'}
        self.flow.preload_images = {(1,sha(self.video),1.):deepcopy(self.attachment)}
        self.record = {'runId':self.ids[2], 'status':'completed', 'kind':'name-text',
            'frames':[deepcopy(self.attachment)], 'session':'source'}
        self.calls = 0

    def historical_fixture_clock(self):
        # These existing reuse tests model settled historical files. Fresh-file
        # corruption uses the real clock in this file and the new boundary suite.
        clock = patch('time.time_ns', return_value=time.time_ns() + 2_000_000_000)
        clock.start()
        self.addCleanup(clock.stop)

    def verify(self):
        self.calls += 1
        self.flow._content_block_ancestor(self.record['runId'])
        return {'status':'completed','value':self.calls}

    def get(self, record=None, binding='same', verify=None):
        return authenticated(self.flow, 'test', binding, record or self.record, verify or self.verify)

    def test_identical_completed_proof_is_authenticated_once_and_copy_isolated(self):
        self.historical_fixture_clock()
        with proof_validation_scope(self.flow):
            first=self.get(); first['value']=999
            self.assertEqual(self.get()['value'],1)
        self.assertEqual(self.calls,1)
        self.get(); self.assertEqual(self.calls,2)

    def test_all_changed_ancestors_are_reauthenticated(self):
        for filename in ('request.json','state.json','control.json'):
            with self.subTest(filename=filename), proof_validation_scope(self.flow):
                first=self.get(); self.change(self.ids[1], filename, 'unrelated', self.calls)
                self.assertGreater(self.get()['value'],first['value'])

    def test_changed_original_or_current_pixel_reauthenticates(self):
        with proof_validation_scope(self.flow):
            self.get(); self.frame.write_bytes(b'frame-two'); self.get()
            self.assertEqual(self.calls,2)
            self.video.write_bytes(b'video-two');self.get();self.assertEqual(self.calls,3)
            self.flow.preload_images[next(iter(self.flow.preload_images))]['sha256']='other'
            self.get();self.assertEqual(self.calls,4)

    def test_current_state_progress_does_not_invalidate_historical_source(self):
        self.historical_fixture_clock()
        with proof_validation_scope(self.flow):
            self.get();state=self.store.get(self.ids[0]);state['progress']='tick'
            self.store._write_state_unlocked(self.store.directory(self.ids[0]),state)
            self.get();self.assertEqual(self.calls,1)

    def test_current_source_state_update_is_reauthenticated(self):
        self.record['runId']=self.ids[0]
        with proof_validation_scope(self.flow):
            self.get();state=self.store.get(self.ids[0]);state['sessions']={'source':{'result':'changed'}}
            self.store._write_state_unlocked(self.store.directory(self.ids[0]),state)
            self.get();self.assertEqual(self.calls,2)

    def test_record_and_plan_binding_cannot_hit_an_old_proof(self):
        with proof_validation_scope(self.flow):
            self.get();self.get(binding='other');self.assertEqual(self.calls,2)
            self.record['session']='new';self.get();self.assertEqual(self.calls,3)

    def test_unknown_reserved_failed_never_cached_and_exception_not_cached(self):
        with proof_validation_scope(self.flow):
            for status in ('reserved','unknown','failed'):
                record={**self.record,'status':status};self.get(record);self.get(record)
            self.assertEqual(self.calls,6)
            def invalid(): self.calls+=1;raise RunnerError('INVALID','failure')
            for _ in range(2):
                with self.assertRaises(RunnerError):self.get(verify=invalid)
            self.assertEqual(self.calls,8)

    def test_record_mutated_during_validation_is_not_cached_under_old_key(self):
        original=deepcopy(self.record)
        def mutate():
            self.calls+=1;self.record['session']='changed-during-verify';return {'value':self.calls}
        with proof_validation_scope(self.flow):
            self.get(verify=mutate)
            self.record=original
            self.get();self.assertEqual(self.calls,2)

    def test_stop_and_deleted_job_remain_live_on_hit(self):
        self.historical_fixture_clock()
        with proof_validation_scope(self.flow):
            self.get();self.flow.ctx.cancel_event.set()
            with self.assertRaises(RunCancelled):self.get()
            self.flow.ctx.cancel_event.clear()
            with patch.object(self.store,'require_job_not_deleted',side_effect=RunnerError('JOB_DELETED','gone')):
                with self.assertRaises(RunnerError):self.get()

    def test_fresh_stage_reauthenticates_and_nested_receipt_shares_current(self):
        self.historical_fixture_clock()
        with validation_scope(self.flow):
            self.get();self.get();self.assertEqual(self.calls,1)
            with validation_scope(self.flow):
                self.get();self.assertEqual(self.calls,2)
                with validation_scope(self.flow,fresh=False):self.get();self.assertEqual(self.calls,2)

    def test_commit_starts_cold_then_shares_receipt_validation(self):
        self.historical_fixture_clock()
        def receipt(*a,**kw):return self.get()
        def validate(*a,**kw):
            first=self.get();second=commit.validate_receipt(self.flow,{}, {}, {}, 'origin',_shared_context={})
            self.assertEqual(first,second)
            return first
        with patch.object(commit,'_validate_commit',side_effect=validate),patch.object(commit,'_validate_receipt',side_effect=receipt):
            with validation_scope(self.flow):
                self.get();result=commit.validate_commit(self.flow,{})
                self.assertEqual(result['value'],2)
        self.assertEqual(self.calls,2)

    def test_actual_source_and_text_wrappers_use_cache_and_revalidate_mutated_record(self):
        self.historical_fixture_clock()
        plan={'id':'id','beforeBodySetSha256':'b','sourceBindings':{}}
        with patch.object(proof,'_source_uncached',side_effect=lambda *a:self.verify()):
            with proof_validation_scope(self.flow):
                proof.source(self.flow,plan,self.record);proof.source(self.flow,plan,self.record)
                self.assertEqual(self.calls,1)
                self.record['session']='different';proof.source(self.flow,plan,self.record)
                self.assertEqual(self.calls,2)
        with patch.object(proof,'_text_result_uncached',side_effect=lambda *a:self.verify()):
            with proof_validation_scope(self.flow):
                ref={'kind':'historical-name-text','record':self.record}
                proof.text_result(self.flow,{},ref);proof.text_result(self.flow,{},ref)
                self.assertEqual(self.calls,3)


class StageProgressTests(unittest.TestCase):
    def test_progress_precedes_each_legacy_stage(self):
        flow=GeminiDesktopWorkflow.__new__(GeminiDesktopWorkflow);flow.kind='original'
        calls=[];flow.publish=lambda text,**kw:calls.append(('progress',text,kw['stage']))
        with patch.object(DesktopWorkflow,'resolve_identity_conflicts',side_effect=lambda:calls.append(('run','identity'))),\
                patch('desktop_identity_correction_runtime.resolve_corrections',side_effect=lambda f:calls.append(('run','correction'))),\
                patch('desktop_identity_safe_continuity_runtime.resolve_continuity',side_effect=lambda f:calls.append(('run','continuity'))),\
                patch('desktop_entity_conflict_runtime.resolve_entities',side_effect=lambda f:calls.append(('run','entity'))):
            flow.resolve_identity_conflicts()
        self.assertEqual([row[0] for row in calls],['progress','run']*4)
        self.assertTrue(all(row[2]=='identity-correction' for row in calls if row[0]=='progress'))

    def test_name_history_progress_published_before_history_load(self):
        flow=types.SimpleNamespace(kind='original',request={'actualEngine':'gemini-native','originalNativeAllGemini':True})
        seen=[];flow.publish=lambda text,**kw:seen.append(text)
        def history(_):self.assertTrue(seen);raise RuntimeError('stop before reads')
        with patch.object(runtime,'_history',side_effect=history):
            with self.assertRaises(RuntimeError):runtime._resolve_name_assertions(flow)

if __name__=='__main__':unittest.main()
