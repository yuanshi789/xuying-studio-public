"""Recover original-image evidence across physically separate run directories."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import desktop_identity_correction_runtime as correction
import desktop_identity_evidence_runtime as evidence
import desktop_identity_name_evidence as names
import test_identity_correction_runtime as fixtures
import test_identity_evidence_runtime as evidence_fixtures
from test_gemini_writer_retry import Context, writer, reply, v, RunnerError


class CurrentRunImageEvidenceTests(unittest.TestCase):
    setUp,tearDown=evidence_fixtures.IdentityEvidenceRuntimeTests.setUp,evidence_fixtures.IdentityEvidenceRuntimeTests.tearDown
    text=evidence_fixtures.IdentityEvidenceRuntimeTests.text
    revision=evidence_fixtures.IdentityEvidenceRuntimeTests.revision
    ensure=evidence_fixtures.IdentityEvidenceRuntimeTests.ensure
    no_http=evidence_fixtures.IdentityEvidenceRuntimeTests.no_http
    failing_opener=evidence_fixtures.IdentityEvidenceRuntimeTests.failing_opener

    def isolated_resume(self):
        self.f.resume_through_empty_run()
        self.flow,self.ctx=self.f.flow,self.f.context
        self.ctx.run_dir=self.f.root/'resumed-run'
        self.ctx.run_dir.mkdir()
        self.flow.root=self.ctx.run_dir/'work'
        self.flow.root.mkdir()
        self.ctx.store.directory=lambda run:self.ctx.run_dir if run==self.ctx.run_id else self.f.root
        def current_frame(episode,seconds):
            path=self.flow.root/f'frame-{episode}-{seconds}.png'
            path.write_bytes(fixtures.PNG)
            return {'episode':episode,'timeSeconds':seconds,'path':str(path),
                'sha256':fixtures.writer.media.sha256(path),'videoSha256':self.f.video['sha256']}
        self.flow.preloaded_frame=current_frame

    def resume_failed_preflight(self):
        old_ctx,old_flow=self.ctx,self.flow
        old_state={**old_ctx.store.get(old_ctx.run_id),'status':'failed','quiescent':True}
        old_request=deepcopy(old_ctx.request);old_checks=deepcopy(old_ctx.checkpoints)
        next_dir=self.f.root/'next-run';next_dir.mkdir()
        ctx=Context(next_dir);ctx.run_id='1'*32;ctx.execution_id='2'*32
        ctx.request=deepcopy(old_request)
        ctx.request['input'].update(resumeFromRunId=old_ctx.run_id,
            previousInputFingerprint=old_request['inputFingerprint'])
        ctx.request['inputFingerprint']=v.digest(ctx.request['input'])
        ctx.draft_source_run_id=old_ctx.run_id
        local_get=ctx.store.get
        ctx.store=SimpleNamespace(
            get=lambda run:local_get(run) if run==ctx.run_id else deepcopy(old_state)
                if run==old_ctx.run_id else old_ctx.store.get(run),
            request=lambda run:deepcopy(ctx.request) if run==ctx.run_id else deepcopy(old_request)
                if run==old_ctx.run_id else old_ctx.store.request(run),
            require_job_not_deleted=lambda job:None,
            directory=lambda run:next_dir if run==ctx.run_id else old_ctx.run_dir
                if run==old_ctx.run_id else self.f.root,
            load_checkpoint=lambda run,key:ctx.load_checkpoint(key) if run==ctx.run_id
                else deepcopy(old_checks.get(key)) if run==old_ctx.run_id
                else old_ctx.store.load_checkpoint(run,key))
        flow=writer.GeminiDesktopWorkflow(ctx)
        for name in ('sources','videos','bodies','body_records','notes'):
            setattr(flow,name,deepcopy(getattr(old_flow,name)))
        flow.preloaded_frame=old_flow.preloaded_frame
        self.ctx,self.flow,self.f.context,self.f.flow=ctx,flow,ctx,flow
        for client in old_ctx.clients:client.close()
        return old_state,old_checks

    def test_native_transport_still_rejects_prior_run_attachment(self):
        self.isolated_resume()
        prompt,schema=names.single_frame_request(self.card)
        with patch('urllib.request.build_opener',side_effect=AssertionError('No network permitted')):
            with self.assertRaises(RunnerError) as error:
                self.flow._ask_native('identity-name-text-7',prompt,schema,images=[self.card['path']])
        self.assertEqual(error.exception.code,'INVALID_NATIVE_IMAGES')
        self.assertTrue(all(row.get('httpRequests',0)==0 for row in self.ctx.sessions.values()))

    def test_ancestor_image_materializes_in_current_run_without_changing_original_proof(self):
        self.isolated_resume()
        proof=self.ensure(reply(result=self.text(self.card,['林小雨'])))
        self.assertEqual(proof['frames'],self.original_before['frames'])
        self.assertEqual(self.original,self.original_before)
        self.assertEqual(self.ctx.calls,1)
        for record in self.ctx.checkpoints[self.key]['requests']:
            self.assertEqual(record['attachmentProtocol'],'identity-evidence-current-run-frames-v1')
            self.assertEqual(record['sourceFrames'],[self.card])
            for frame in record['frames']:
                self.assertTrue(Path(frame['path']).is_relative_to(self.ctx.run_dir))
                self.assertEqual(Path(frame['path']).read_bytes(),fixtures.PNG)
                self.assertEqual(names.frame_key(frame),names.frame_key(self.card))
        self.assertEqual(self.no_http(),proof)

    def test_ancestor_revision_uses_current_run_same_sha_frames_and_restores_without_http(self):
        self.isolated_resume()
        proof=self.ensure(reply(result=self.text(self.card,[])),
            reply(result=self.text(self.neighbor,['林小雨'])),reply(result=self.revision()))
        self.assertEqual(proof['frames'],self.original_before['frames'])
        self.assertEqual(proof['evidenceRevision']['originalProof'],self.original_before)
        for record in self.ctx.checkpoints[self.key]['requests']:
            self.assertEqual([{k:v for k,v in row.items() if k!='path'} for row in record['frames']],
                [{k:v for k,v in row.items() if k!='path'} for row in record['sourceFrames']])
            for frame in record['frames']:
                self.assertTrue(Path(frame['path']).is_relative_to(self.ctx.run_dir))
                self.assertEqual(Path(frame['path']).read_bytes(),fixtures.PNG)
        self.assertEqual(self.ctx.calls,3)
        resolved=correction.validate_correction_resolution(proof['decision'],proof['group'],
            {7:self.f.base[7]},proof['frames'])
        after=resolved['bodies'][7]
        receipt=correction._receipt(self.flow,self.f.base[7],after,proof)
        self.assertTrue(self.flow.restore_session_valid(proof['sessionSummary'],receipt,after,proof['runId']))
        self.assertEqual(self.no_http(),proof)

    def seed_actual_r6_preflight_failure(self):
        key,ledger=evidence._load(self.flow,self.original)
        prompt,schema=names.single_frame_request(self.card)
        record={'kind':'name-text','status':'reserved','runId':self.ctx.run_id,
            'frames':[deepcopy(self.card)],'schemaSha256':v.digest(schema),
            'requestPrompt':correction._wire(prompt,schema,None,[self.card]),
            'originalProofSha256':v.digest(self.original)}
        ledger['requests'].append(record);self.ctx.checkpoint(key,ledger)
        with patch('urllib.request.build_opener',side_effect=AssertionError('Old preflight cannot send HTTP')):
            with self.assertRaises(RunnerError) as failure:
                self.flow._ask_native('identity-name-text-7',prompt,schema,images=[self.card['path']])
        error=failure.exception
        self.assertEqual(error.code,'INVALID_NATIVE_IMAGES')
        session=getattr(error,'native_writer_session')
        self.ctx.save_session(session,{'identityEvidence':{name:ledger[name]
            for name in ('protocol','contentKey','targetEpisode','model','targetVideoSha256')}})
        record.update(status='failed',errorCode=error.code,session=session,
            sessionSha256=v.digest(self.ctx.session(session)))
        self.ctx.checkpoint(key,ledger)
        return deepcopy(record)

    def test_known_zero_http_preflight_is_preserved_and_recovers_using_current_run(self):
        self.isolated_resume()
        failed=self.seed_actual_r6_preflight_failure()
        self.assertEqual(self.ctx.calls,0)
        self.resume_failed_preflight()
        proof=self.ensure(reply(result=self.text(self.card,['林小雨'])))
        records=self.ctx.checkpoints[self.key]['requests']
        self.assertEqual(records[0],failed)
        self.assertEqual([row['status'] for row in records],['failed','completed'])
        self.assertEqual(self.ctx.calls,1)
        self.assertEqual(self.no_http(),proof)

    def test_preflight_failure_still_counts_in_six_record_budget(self):
        self.isolated_resume()
        failed=self.seed_actual_r6_preflight_failure()
        self.resume_failed_preflight()
        with patch('urllib.request.build_opener',side_effect=[self.failing_opener(502) for _ in range(5)]),\
                patch.object(evidence,'wait_native_retry'),self.assertRaises(RunnerError):
            evidence.ensure_proof(self.flow,self.original)
        self.assertEqual(self.ctx.calls,5)
        records=self.ctx.checkpoints[self.key]['requests']
        self.assertEqual(len(records),6)
        self.assertEqual(records[0],failed)
        self.assertEqual([row['status'] for row in records],['failed']*6)
        self.no_http(success=False)
        self.assertEqual(self.ctx.calls,5)

    def test_tampered_old_to_current_image_mapping_cannot_restore(self):
        self.isolated_resume()
        self.ensure(reply(result=self.text(self.card,['林小雨'])))
        saved=deepcopy(self.ctx.checkpoints[self.key])
        changes=[('sourceFrames','timeSeconds',999.),('sourceFrames','episode',999),
            ('sourceFrames','frameId','wrong-source'),('frames','timeSeconds',999.)]
        for container,key,value in changes:
            with self.subTest(container=container,field=key):
                self.ctx.checkpoints[self.key]=deepcopy(saved)
                self.ctx.checkpoints[self.key]['requests'][0][container][0][key]=value
                self.no_http(success=False)
        self.assertEqual(self.ctx.calls,1)

    def test_preflight_with_any_transport_fields_is_not_assumed_unsent(self):
        self.isolated_resume()
        failed=self.seed_actual_r6_preflight_failure()
        state,checks=self.resume_failed_preflight()
        original_source=deepcopy(state['sessions'][failed['session']])
        for field,value in [('httpRequests',0),('attemptId','unknown'),('nativeTextReceipt',{})]:
            with self.subTest(field=field):
                source={**deepcopy(original_source),field:value}
                state['sessions'][failed['session']]=source
                checks[self.key]['requests'][0]['sessionSha256']=v.digest(source)
                self.no_http(success=False)
        self.assertEqual(self.ctx.calls,0)

    def test_missing_receipt_with_unknown_error_remains_non_retryable(self):
        self.isolated_resume()
        self.seed_actual_r6_preflight_failure()
        self.ctx.checkpoints[self.key]['requests'][0]['errorCode']='UNKNOWN_FAILURE'
        self.resume_failed_preflight()
        self.no_http(success=False)
        self.assertEqual(self.ctx.calls,0)

    def test_changed_rematerialized_frame_is_rejected_before_http(self):
        self.isolated_resume()
        make_frame=self.flow.preloaded_frame
        def wrong_frame(episode,seconds):
            frame=make_frame(episode,seconds)
            Path(frame['path']).write_bytes(fixtures.PNG+b'changed')
            frame['sha256']=fixtures.writer.media.sha256(Path(frame['path']))
            return frame
        self.flow.preloaded_frame=wrong_frame
        self.no_http(success=False)
        self.assertEqual(self.ctx.calls,0)


if __name__=='__main__':unittest.main()
