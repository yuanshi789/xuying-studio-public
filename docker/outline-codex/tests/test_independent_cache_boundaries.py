"""Independent negative-path cache and real preloaded-frame concurrency checks."""
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
import hashlib,json,os,threading,time,unittest
from pathlib import Path
from unittest.mock import patch
import test_name_proof_cache as fixtures
from desktop_name_proof_cache import authenticated,proof_validation_scope,validation_scope
from desktop_media_validation_cache import digest,media_validation_scope
from desktop_agent_workflow import DesktopWorkflow
from desktop_identity_correction_runtime import _video
from run_store import RunnerError,RunCancelled
import media_tools

class IndependentBoundaries(unittest.TestCase):
    def setUp(self):
        fixtures.ProofCacheTests.setUp(self)
        # Existing warm-cache checks use actual settled historical files.
        # Fresh same-tick changes are covered in test_media_coarse_ctime_independent.
        time.sleep(1.05)
    change=fixtures.ProofCacheTests.change
    verify=fixtures.ProofCacheTests.verify
    get=fixtures.ProofCacheTests.get

    def disguise(self,path,old,new):
        before=path.stat();raw=path.read_bytes();assert len(old)==len(new) and old in raw
        path.write_bytes(raw.replace(old,new,1));os.utime(path,ns=(before.st_atime_ns,before.st_mtime_ns))
        self.assertEqual(path.stat().st_size,before.st_size)
        self.assertEqual(path.stat().st_mtime_ns,before.st_mtime_ns)
        self.assertNotEqual(path.stat().st_ctime_ns,before.st_ctime_ns)

    def test_ancestor_session_bytes_same_size_same_mtime_force_reauth(self):
        path=self.store.directory(self.ids[2])/'state.json'
        self.change(self.ids[2],'state.json','sessions',{'source':{'text':'aaaa'}})
        with proof_validation_scope(self.flow):
            self.get();self.get();self.assertEqual(self.calls,1)
            self.disguise(path,b'aaaa',b'bbbb');self.get();self.assertEqual(self.calls,2)

    def test_pixel_ctime_invalidates_proof_and_real_expected_hash(self):
        with validation_scope(self.flow):
            self.get();self.get();self.assertEqual(self.calls,1)
            self.disguise(self.frame,b'frame-one',b'frame-two');self.get();self.assertEqual(self.calls,2)
            self.assertNotEqual(digest(self.flow,self.frame),self.attachment['sha256'])

    def test_video_ctime_disguise_rejected_after_warm_proof(self):
        with self.assertRaises(RunnerError):
            with validation_scope(self.flow):
                self.get();_video(self.flow,1)
                self.disguise(self.video,b'video-one',b'video-two');_video(self.flow,1)

    def test_record_result_provenance_and_plan_change_cannot_hit(self):
        with proof_validation_scope(self.flow):
            self.get();self.get();self.assertEqual(self.calls,1)
            for field,value in [('sessionSha256','new-result'),('session','different'),('parentSource',{'runId':self.ids[1]}),('runId',self.ids[1])]:
                self.record[field]=value;self.get()
            self.get(binding={'planModel':'new'});self.assertEqual(self.calls,6)

    def test_parent_model_bytes_same_mtime_fail_original_auth(self):
        with proof_validation_scope(self.flow):
            self.get()
            p=self.store.directory(self.ids[1])/'request.json';self.disguise(p,b'gemini-test',b'gemini-best')
            with self.assertRaises(RunnerError):self.get()

    def test_inmemory_model_identity_rejected_before_cache_return(self):
        with proof_validation_scope(self.flow):
            self.get();self.flow.request['model']='changed'
            with self.assertRaises(RunnerError):self.get()

    def test_current_run_identity_rejected(self):
        with proof_validation_scope(self.flow):
            self.get();self.flow.ctx.execution_id='changed'
            with self.assertRaises(RunnerError):self.get()

    def test_real_stop_control_remains_visible_on_warm_hit(self):
        with proof_validation_scope(self.flow):
            self.get();self.change(self.ids[0],'control.json','stopRequested',True)
            with self.assertRaises(RunCancelled):self.get()

    def test_real_deletion_tombstone_remains_visible_on_warm_hit(self):
        with proof_validation_scope(self.flow):
            self.get();p=Path(self.temp.name)/'deleted-jobs';p.mkdir();(p/'job-test.json').write_text('{}')
            with self.assertRaises(RunnerError) as error:self.get()
            self.assertEqual(error.exception.code,'JOB_DELETED')

    def test_final_scope_reauthenticates_after_stage_cached_read(self):
        with validation_scope(self.flow):
            self.get();self.get();self.assertEqual(self.calls,1)
            with validation_scope(self.flow,fresh=True):
                self.get();self.get();self.assertEqual(self.calls,2)
        with proof_validation_scope(self.flow):self.get();self.assertEqual(self.calls,3)

    def test_record_mutation_during_warm_verifier_does_not_cache_old_key(self):
        with proof_validation_scope(self.flow):
            self.get() # initialize sidecar/preload conditions before adversarial callback
            original=deepcopy(self.record)
            def mutation():
                self.calls+=1;self.record['session']='during';return {'value':self.calls}
            self.get(binding='different',verify=mutation)
            self.record=original;self.get(binding='different')
            self.assertEqual(self.calls,3)

    def test_worker_threads_do_not_inherit_parent_proof_cache(self):
        with proof_validation_scope(self.flow):
            self.get();self.get();self.assertEqual(self.calls,1)
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(self.get).result();pool.submit(self.get).result()
            self.assertEqual(self.calls,3)

    def test_actual_preloaded_frame_singleflight_under_simultaneous_new_requests(self):
        self.flow.preload_images={};self.flow.preload_image_lock=threading.RLock();self.flow.context_file='unused'
        self.flow.agent_dir=Path(self.temp.name)
        self.flow.preloaded_frame=DesktopWorkflow.preloaded_frame.__get__(self.flow,type(self.flow))
        barrier=threading.Barrier(12);calls=[]
        def extract(_tools,episode,seconds):
            calls.append((episode,seconds));time.sleep(.015)
            return deepcopy(self.attachment)
        def work(_):
            barrier.wait(timeout=5)
            with media_validation_scope(self.flow):return self.flow.preloaded_frame(1,1.)
        with patch('desktop_outline_tools.DesktopTools.frame',new=extract),patch('desktop_outline_tools.DesktopTools.__init__',return_value=None):
            with ThreadPoolExecutor(max_workers=12) as pool:results=list(pool.map(work,range(12)))
        self.assertEqual(calls,[(1,1.)]);self.assertTrue(all(r==self.attachment or {k:v for k,v in self.attachment.items() if k!='frameId'}==r for r in results))
        results[0]['sha256']='bad';self.assertNotEqual(self.flow.preload_images[(1,self.attachment['videoSha256'],1.)]['sha256'],'bad')

    def test_cached_preloaded_frame_still_honors_cancel(self):
        self.flow.preload_image_lock=threading.RLock()
        self.flow.preloaded_frame=DesktopWorkflow.preloaded_frame.__get__(self.flow,type(self.flow))
        with media_validation_scope(self.flow):
            self.flow.preloaded_frame(1,1.);self.flow.ctx.cancel_event.set()
            with self.assertRaises(RunCancelled):self.flow.preloaded_frame(1,1.)

if __name__=='__main__':unittest.main(verbosity=2)
