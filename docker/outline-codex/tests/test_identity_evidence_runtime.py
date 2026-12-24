"""Exercise blind image checks and citation repair through actual native wire code."""
from copy import deepcopy
import io
import json
import unittest
import urllib.error
from unittest.mock import patch

import desktop_identity_correction_runtime as correction
import desktop_identity_evidence_runtime as evidence
import desktop_identity_name_evidence as names
import test_identity_correction_runtime as fixtures
from test_gemini_writer_retry import reply, v, RunnerError


class IdentityEvidenceRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.CorrectionRuntimeTests('test_full_target_video_plus_original_images_only_exact_spans_change')
        self.f.evidence_integration = True
        self.f.setUp()
        self.flow, self.ctx = self.f.flow, self.f.context
        self.group, self.frames, coverage = correction._evidence_frames(self.flow, self.f.group, 0)
        decision = self.f.decision()['decisions'][0]
        for row in decision['occurrences']:
            if row['canonicalName'] == '赵思思':
                row['evidence'][0]['quote'] = '电话中对方否认了母亲的猜测'
        prompt = correction._prompt(self.flow, self.group, self.f.base[7], self.frames, coverage, [])
        schema = correction.identity.scoped_decision_schema([self.group])
        with patch('urllib.request.build_opener', return_value=self.f.opener(reply(result={'decisions':[decision]}))):
            raw, session = self.flow._ask_native('identity', prompt, schema,
                video=self.flow.videos[7], images=[row['path'] for row in self.frames])
        self.original = {'group':deepcopy(self.group),'decision':deepcopy(raw['decisions'][0]),
            'frames':deepcopy(self.frames),'session':session,'sessionSummary':deepcopy(self.flow.sessions[session]),
            'runId':self.ctx.run_id,'callResultSha256':v.digest(raw),
            'requestPrompt':self.flow.identity_request_prompt(session,prompt,schema,[row['path'] for row in self.frames])}
        self.original_before = deepcopy(self.original)
        self.plan = names.name_evidence_plan(decision,self.group,self.frames)
        self.assertEqual(len(self.plan['claims']),1)
        claim = self.plan['claims'][0]
        by_id = {frame['frameId']:frame for frame in self.frames}
        self.card = by_id[claim['originalFrameId']]
        self.neighbor = by_id[next(frame_id for frame_id in claim['candidateFrameIds'] if frame_id!=self.card['frameId'])]
        self.key = 'desktop-identity-evidence-7'

    def tearDown(self):
        self.f.tearDown()

    def text(self, frame, texts, uncertain=False):
        return {'kind':'identity_name_text','frameKey':names.frame_key(frame),'imageSha256':frame['sha256'],
            'visibleTexts':texts,'uncertain':uncertain}

    def revision(self):
        decision=deepcopy(self.original['decision'])
        for occurrence in decision['occurrences']:
            for item in occurrence['evidence']:
                if item['frameId']==self.card['frameId']:
                    item['frameId']=self.neighbor['frameId']
        return {'decisions':[decision]}

    def ensure(self,*responses):
        with patch('urllib.request.build_opener',side_effect=[self.f.opener(row) for row in responses]):
            return evidence.ensure_proof(self.flow,self.original)

    def no_http(self,success=True):
        with patch('urllib.request.build_opener',side_effect=AssertionError('No repeat HTTP permitted')):
            if success:
                return evidence.ensure_proof(self.flow,self.original)
            with self.assertRaises((RunnerError,ValueError)):
                evidence.ensure_proof(self.flow,self.original)

    def test_single_image_request_is_blind_and_success_replays_without_http(self):
        proof=self.ensure(reply(result=self.text(self.card,['林小雨'])))
        self.assertEqual(self.ctx.calls,2)  # One original video, one blind original image.
        self.assertNotIn('evidenceRevision',proof)
        payload=self.f.requests[-1]
        parts=payload['contents'][0]['parts']
        images=[item['inlineData'] for item in parts if 'inlineData' in item]
        self.assertEqual([item['mimeType'] for item in images],['image/png'])
        wire=json.dumps(payload,ensure_ascii=False)
        self.assertNotIn('林小雨',wire);self.assertNotIn('赵思思',wire)
        self.assertNotIn('identity_material',wire)
        self.assertEqual(self.no_http(),proof)
        self.assertEqual(self.ctx.calls,2)
        self.assertEqual(self.original,self.original_before)

    def test_wrong_citation_checks_neighbor_then_one_real_evidence_only_revision(self):
        result=self.ensure(reply(result=self.text(self.card,[])),
            reply(result=self.text(self.neighbor,['林小雨'])),reply(result=self.revision()))
        self.assertEqual(self.ctx.calls,4)
        self.assertEqual(result['evidenceRevision']['originalProof'],self.original_before)
        self.assertEqual(result['decision'],self.revision()['decisions'][0])
        self.assertEqual(self.original,self.original_before)
        ledger=self.ctx.checkpoints[self.key]
        self.assertEqual([row['kind'] for row in ledger['requests']],['name-text','name-text','revision'])
        self.assertEqual([len(row['frames']) for row in ledger['requests'][:2]],[1,1])
        self.assertEqual(self.no_http(),result)
        self.assertEqual(self.ctx.calls,4)

    def test_revision_cannot_change_canonical_name_and_failed_revision_is_not_resent(self):
        revision=self.revision()
        revision['decisions'][0]['occurrences'][-1]['canonicalName']='赵思思'
        with self.assertRaises((RunnerError,ValueError)):
            self.ensure(reply(result=self.text(self.card,[])),reply(result=self.text(self.neighbor,['林小雨'])),
                reply(result=revision))
        self.assertEqual(self.ctx.calls,4)
        self.assertEqual(self.original,self.original_before)
        self.no_http(success=False)
        self.assertEqual(self.ctx.calls,4)
        self.assertEqual(sum(row['kind']=='revision' for row in self.ctx.checkpoints[self.key]['requests']),1)

    def test_failed_blind_transport_consumes_budget_and_is_not_automatically_resent(self):
        with self.assertRaises(RunnerError):
            self.ensure(reply('MAX_TOKENS'))
        self.assertEqual(self.ctx.calls,2)
        self.assertEqual(self.ctx.checkpoints[self.key]['requests'][0]['status'],'failed')
        self.no_http(success=False)
        self.assertEqual(self.ctx.calls,2)

    def test_unknown_reserved_blind_request_cannot_repeat(self):
        with patch.object(self.flow,'_ask_native',side_effect=RuntimeError('synthetic crash after reservation')):
            with self.assertRaises(RuntimeError):
                evidence.ensure_proof(self.flow,self.original)
        self.assertEqual(self.ctx.checkpoints[self.key]['requests'][0]['status'],'reserved')
        self.no_http(success=False)

    def test_deleting_ledger_does_not_reset_actual_image_request_budget(self):
        self.ensure(reply(result=self.text(self.card,['林小雨'])))
        self.ctx.checkpoints.pop(self.key)
        self.no_http(success=False)
        self.assertEqual(self.ctx.calls,2)

    def test_tampered_single_image_result_cannot_replay_as_real_request(self):
        self.ensure(reply(result=self.text(self.card,['林小雨'])))
        record=self.ctx.checkpoints[self.key]['requests'][0]
        self.ctx.sessions[record['session']]['result']['visibleTexts']=['另一个人']
        self.no_http(success=False)
        self.assertEqual(self.ctx.calls,2)

    def test_completed_image_before_cache_crash_resumes_without_http(self):
        checkpoint=self.ctx.checkpoint
        def crash(key,value):
            checkpoint(key,value)
            if key==self.key and value['requests'][-1]['status']=='completed' and not value['checks']:
                raise RuntimeError('crash after durable image response')
        with patch.object(self.ctx,'checkpoint',side_effect=crash),self.assertRaises(RuntimeError):
            self.ensure(reply(result=self.text(self.card,['林小雨'])))
        proof=self.no_http()
        self.assertEqual(self.ctx.calls,2)
        self.assertEqual(len(proof['nameEvidenceReview']['checks']),1)

    def test_completed_revision_before_freeze_crash_resumes_without_http(self):
        checkpoint=self.ctx.checkpoint
        def crash(key,value):
            checkpoint(key,value)
            if (key==self.key and value['requests'][-1]['kind']=='revision'
                    and value['requests'][-1]['status']=='completed' and not value['proofs']):
                raise RuntimeError('crash after durable citation revision')
        with patch.object(self.ctx,'checkpoint',side_effect=crash),self.assertRaises(RuntimeError):
            self.ensure(reply(result=self.text(self.card,[])),reply(result=self.text(self.neighbor,['林小雨'])),
                reply(result=self.revision()))
        proof=self.no_http()
        self.assertEqual(self.ctx.calls,4)
        self.assertEqual(proof['decision'],self.revision()['decisions'][0])

    def test_verified_proof_recovers_through_empty_ancestor_without_http(self):
        expected=self.ensure(reply(result=self.text(self.card,['林小雨'])))
        self.f.resume_through_empty_run()
        self.flow,self.ctx=self.f.flow,self.f.context
        self.assertEqual(self.no_http(),expected)
        self.assertEqual(self.ctx.calls,0)

    def failing_opener(self,status):
        test=self
        class Opener:
            def open(self,request,timeout):
                test.ctx.clients[-1]._record_body_sent()
                raise urllib.error.HTTPError(request.full_url,status,'synthetic upstream error',
                    {'Content-Type':'application/json'},io.BytesIO(b'{"error":{"message":"unavailable"}}'))
        return Opener()

    def test_proven_502_retries_once_then_preserves_both_receipts(self):
        with patch('urllib.request.build_opener',side_effect=[self.failing_opener(502),
                self.f.opener(reply(result=self.text(self.card,['林小雨'])))]),patch.object(evidence,'wait_native_retry'):
            proof=evidence.ensure_proof(self.flow,self.original)
        self.assertEqual(self.ctx.calls,3)
        self.assertEqual([row['status'] for row in self.ctx.checkpoints[self.key]['requests']],['failed','completed'])
        self.assertEqual(self.no_http(),proof)

    def test_safety_response_does_not_trigger_automatic_retry(self):
        with self.assertRaises(RunnerError):self.ensure(reply('SAFETY'))
        self.assertEqual(self.ctx.calls,2)
        self.no_http(success=False)
        self.assertEqual(self.ctx.calls,2)

    def test_six_failed_image_requests_exhaust_budget_across_resume(self):
        with patch('urllib.request.build_opener',side_effect=[self.failing_opener(502) for _ in range(6)]),\
                patch.object(evidence,'wait_native_retry'),self.assertRaises(RunnerError):
            evidence.ensure_proof(self.flow,self.original)
        self.assertEqual(self.ctx.calls,7)
        self.assertEqual([row['status'] for row in self.ctx.checkpoints[self.key]['requests']],['failed']*6)
        self.f.resume_through_empty_run()
        self.flow,self.ctx=self.f.flow,self.f.context
        self.no_http(success=False)
        self.assertEqual(self.ctx.calls,0)

    def test_two_rejected_video_calls_recover_via_evidence_only_and_restore_final_body(self):
        # Start a clean transport fixture, then reproduce a prior validator's
        # false rejection. All paid response/session/media bindings remain real.
        self.f.tearDown();self.f.setUp()
        self.flow,self.ctx=self.f.flow,self.f.context
        decisions=[self.f.decision(0),self.f.decision(1)]
        for response in decisions:
            for occurrence in response['decisions'][0]['occurrences']:
                if occurrence['canonicalName']=='赵思思':
                    occurrence['evidence'][0]['quote']='电话中对方否认了母亲的猜测'
        with patch.object(correction,'_proof_valid',side_effect=RunnerError('OLD_CHECK','old validator rejection',422)):
            with self.assertRaises(RunnerError):self.f.resolve(*decisions)
        saved=self.ctx.checkpoints[self.f.key]
        original_attempts=deepcopy(saved['attempts'])
        self.assertEqual([row['status'] for row in original_attempts],['rejected','rejected'])
        self.original=correction._rejected_proof(self.flow,saved['attempts'][-1],self.f.group,self.f.base[7])
        plan=names.name_evidence_plan(self.original['decision'],self.original['group'],self.original['frames'])
        claim=plan['claims'][0]
        frames={row['frameId']:row for row in self.original['frames']}
        self.card=frames[claim['originalFrameId']]
        self.neighbor=frames[next(row for row in claim['candidateFrameIds'] if row!=self.card['frameId'])]
        with patch('urllib.request.build_opener',side_effect=[
                self.f.opener(reply(result=self.text(self.card,[]))),
                self.f.opener(reply(result=self.text(self.neighbor,['林小雨']))),
                self.f.opener(reply(result=self.revision()))]):
            correction.resolve_corrections(self.flow)
        committed=self.ctx.checkpoints[self.f.key]
        self.assertEqual(committed['attempts'],original_attempts)
        self.assertEqual(committed['requestsUsed'],2)
        self.assertEqual(committed['status'],'committed')
        self.assertEqual(self.ctx.calls,5)
        self.assertIn('evidenceRevision',committed['proof'])
        self.assertTrue(self.flow.restore_session_valid(committed['proof']['sessionSummary'],
            committed['receipt'],committed['afterBody'],committed['proof']['runId']))
        for field in correction.identity.BODY_FIELDS:
            self.assertEqual(self.flow.bodies[7][field].count('赵思思'),1)
            self.assertEqual(self.flow.bodies[7][field].count('林小雨'),1)
        self.assertEqual(self.flow.bodies[7]['notes'],self.f.base[7]['notes'])
        with patch('urllib.request.build_opener',side_effect=AssertionError('No repeated HTTP')):
            correction.resolve_corrections(self.flow)
        self.assertEqual(self.ctx.calls,5)


if __name__=='__main__':unittest.main()
