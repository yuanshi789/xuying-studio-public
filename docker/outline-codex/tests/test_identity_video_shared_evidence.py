"""Actual native-wire receipts back cross-target single-image reuse."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import threading
import unittest
from unittest.mock import patch

import desktop_identity_correction_runtime as correction
import desktop_identity_evidence_runtime as evidence
import desktop_identity_conflicts as identity
import desktop_identity_name_evidence as names
import test_identity_correction_runtime as fixtures
from test_gemini_writer_retry import reply, v, RunnerError


class SharedVideoEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.CorrectionRuntimeTests('test_full_target_video_plus_original_images_only_exact_spans_change')
        self.f.evidence_integration = True
        self.f.setUp()
        self.flow, self.ctx = self.f.flow, self.f.context
        self.flow.identity_video_target_episodes = (7, 8)
        self.reservations = []
        self.flow.identity_video_budget_reserve = lambda kind, target, session: self.reservations.append((kind,target,session))
        self.flow.sources[8] = deepcopy(self.flow.sources[7])
        self.flow.bodies[8] = {**deepcopy(self.flow.bodies[7]), 'episode':8}
        self.proofs = {target:self.proof(target) for target in (7,8)}
        self.card = names.name_evidence_plan(self.proofs[7]['decision'],self.proofs[7]['group'],
            self.proofs[7]['frames'])['frames'][0]

    def tearDown(self):
        self.f.tearDown()

    def proof(self,target):
        group=deepcopy(self.f.group)
        group.update(targetEpisode=target,recoveryProtocol=evidence.VIDEO_PROTOCOL,
            id='video-target-'+str(target))
        for row in group['occurrences']:
            row['episode']=target
        for row in group['sourcePersons']:
            row['episode']=target
        group['witnessSourcePersons']=[row for row in group['witnessSourcePersons'] if row['episode']==1]
        scoped,frames,coverage=correction._evidence_frames(self.flow,group,0)
        card=next(row for row in frames if row['episode']==1)
        scene=next(row for row in frames if row['episode']==target)
        rows=[]
        for occurrence in scoped['occurrences']:
            first=min(r['start'] for r in scoped['occurrences'] if r['field']==occurrence['field'])
            phone=occurrence['start']==first
            rows.append({'occurrenceId':occurrence['occurrenceId'],
                'canonicalName':'赵思思' if phone else '林小雨',
                'evidence':[{'frameId':scene['frameId'],'quote':'电话否认或房间人物的原场景'}]
                    + ([] if phone else [{'frameId':card['frameId'],'quote':'姓名字卡林小雨'}])})
        decision={'groupId':scoped['id'],'resolution':'contextual_people','canonicalName':'',
            'evidence':[{'frameId':scene['frameId'],'quote':'目标原场景'}],
            'reason':'合成视频逐位置核证','occurrences':rows}
        prompt=correction._prompt(self.flow,scoped,self.flow.bodies[target],frames,coverage,[])
        schema=identity.scoped_decision_schema([scoped])
        with patch('urllib.request.build_opener',return_value=self.f.opener(reply(result={'decisions':[decision]}))):
            raw,session=self.flow._ask_native('identity-unresolved-video-'+str(target),prompt,schema,
                video=self.flow.videos[target],images=[row['path'] for row in frames])
        return {'group':scoped,'decision':raw['decisions'][0],'frames':frames,'session':session,
            'sessionSummary':deepcopy(self.flow.sessions[session]),'runId':self.ctx.run_id,
            'callResultSha256':v.digest(raw),'requestPrompt':self.flow.identity_request_prompt(session,prompt,schema,[row['path'] for row in frames])}

    def text(self):
        return {'kind':'identity_name_text','frameKey':names.frame_key(self.card),
            'imageSha256':self.card['sha256'],'visibleTexts':['林小雨'],'uncertain':False}

    def ensure(self,target):
        return evidence.ensure_proof(self.flow,self.proofs[target])

    def first(self):
        with patch('urllib.request.build_opener',return_value=self.f.opener(reply(result=self.text()))):
            return self.ensure(7)

    def test_two_video_targets_share_one_real_blind_request(self):
        before=deepcopy(self.proofs)
        first=self.first()
        with patch('urllib.request.build_opener',side_effect=AssertionError('No duplicate model call')):
            second=self.ensure(8)
            evidence.validate_proof(self.flow,first)
            evidence.validate_proof(self.flow,second)
        self.assertEqual(3,self.ctx.calls)  # Two videos and one real single-image request.
        self.assertEqual(1,len(self.reservations))
        self.assertEqual('name-text',self.reservations[0][0])
        self.assertEqual('shared-name-text',second['nameEvidenceReview']['checks'][0]['kind'])
        owner=second['nameEvidenceReview']['checks'][0]['sourceRecord']
        self.assertEqual(first['nameEvidenceReview']['checks'][0],owner)
        self.assertEqual([],self.ctx.checkpoints['desktop-identity-unresolved-evidence-8']['requests'])
        self.assertNotIn('desktop-identity-evidence-7',self.ctx.checkpoints)
        self.assertEqual(before,self.proofs)

    def test_same_pixel_parallel_requests_are_single_flight(self):
        barrier=threading.Barrier(2)
        def run(target):
            barrier.wait(timeout=5)
            return self.ensure(target)
        with patch('urllib.request.build_opener',return_value=self.f.opener(reply(result=self.text()))):
            with ThreadPoolExecutor(max_workers=2) as pool:
                results=list(pool.map(run,(7,8)))
        self.assertEqual(3,self.ctx.calls)
        self.assertEqual(1,len(self.reservations))
        self.assertEqual(1,sum(r['nameEvidenceReview']['checks'][0]['kind']=='shared-name-text' for r in results))

    def test_reference_tampering_is_rejected_without_http(self):
        self.first()
        with patch('urllib.request.build_opener',side_effect=AssertionError('No duplicate model call')):
            proof=self.ensure(8)
            for key,value in [('originalProofSha256','0'*64),('session','fake'),('runId','0'*32)]:
                changed=deepcopy(proof)
                changed['nameEvidenceReview']['checks'][0][key]=value
                with self.assertRaises(RunnerError):evidence.validate_proof(self.flow,changed)
            for field,value in [('sha256','0'*64),('videoSha256','0'*64),('timeSeconds',99.)]:
                changed=deepcopy(proof)
                changed['nameEvidenceReview']['checks'][0]['targetFrame'][field]=value
                with self.assertRaises(RunnerError):evidence.validate_proof(self.flow,changed)

    def test_changed_native_result_cannot_be_reused(self):
        self.first()
        record=self.ctx.checkpoints['desktop-identity-unresolved-evidence-7']['requests'][0]
        self.ctx.sessions[record['session']]['result']['visibleTexts']=['伪造人物']
        with patch('urllib.request.build_opener',side_effect=AssertionError('No replacement call')):
            with self.assertRaises(RunnerError):self.ensure(8)
        self.assertEqual(3,self.ctx.calls)

    def test_deleting_owner_ledger_cannot_reset_shared_pixel(self):
        self.first()
        self.ctx.checkpoints.pop('desktop-identity-unresolved-evidence-7')
        with patch('urllib.request.build_opener',side_effect=AssertionError('No replacement call')):
            with self.assertRaises(RunnerError):self.ensure(8)
        self.assertEqual(3,self.ctx.calls)

    def test_unknown_reserved_owner_blocks_second_target(self):
        with patch.object(self.flow,'_ask_native',side_effect=RuntimeError('crash after reservation')):
            with self.assertRaises(RuntimeError):self.ensure(7)
        self.assertEqual(1,len(self.reservations))
        with patch('urllib.request.build_opener',side_effect=AssertionError('No replay of unknown call')):
            with self.assertRaises(RunnerError):self.ensure(8)
        self.assertEqual(2,self.ctx.calls)

    def test_global_budget_rejection_happens_before_http(self):
        def reject(*args):raise RunnerError('BUDGET_EXCEEDED','synthetic total cap',422)
        self.flow.identity_video_budget_reserve=reject
        with patch('urllib.request.build_opener',side_effect=AssertionError('No HTTP beyond cap')):
            with self.assertRaisesRegex(RunnerError,'synthetic total cap'):self.ensure(7)
        self.assertEqual(2,self.ctx.calls)
        self.assertNotIn('desktop-identity-unresolved-evidence-7',self.ctx.checkpoints)

    def test_old_note_workflow_namespace_cannot_populate_shared_cache(self):
        self.first()
        record=self.ctx.checkpoints['desktop-identity-unresolved-evidence-7']['requests'][0]
        record.pop('recoveryProtocol')
        with patch('urllib.request.build_opener',side_effect=AssertionError('No replacement call')):
            with self.assertRaises(RunnerError):self.ensure(8)

    def test_model_change_cannot_reuse_old_blind_result(self):
        self.first()
        self.flow.request['model']='gemini-4'
        with patch('urllib.request.build_opener',side_effect=AssertionError('No implicit model call')):
            with self.assertRaises(RunnerError):self.ensure(8)
        self.assertEqual(3,self.ctx.calls)

    def test_shared_owner_survives_empty_intermediate_run_without_http(self):
        self.first()
        archives=self.f.resume_through_empty_run()
        self.flow,self.ctx=self.f.flow,self.f.context
        self.flow.identity_video_target_episodes=(7,8)
        self.flow.identity_video_budget_reserve=lambda *args:self.fail('Cached result cannot reserve')
        with patch('urllib.request.build_opener',side_effect=AssertionError('No inherited duplicate call')):
            proof=self.ensure(8)
            evidence.validate_proof(self.flow,proof)
        self.assertEqual(0,self.ctx.calls)
        source=proof['nameEvidenceReview']['checks'][0]['sourceRecord']
        self.assertIn(source['runId'],archives)

    def test_completed_untagged_reserved_owner_reconciles_without_http(self):
        self.first()
        key='desktop-identity-unresolved-evidence-7'
        ledger=self.ctx.checkpoints[key]
        record=ledger['requests'][0]
        session=record['session']
        self.ctx.sessions[session].pop('identityUnresolvedEvidence')
        reservation={k:deepcopy(value) for k,value in record.items()
            if k not in {'sessionSha256','sessionSummary'}}
        reservation['status']='reserved'
        ledger['requests']=[reservation]
        ledger['checks']={};ledger['proofs']={}
        with patch('urllib.request.build_opener',side_effect=AssertionError('No completed duplicate call')):
            proof=self.ensure(8)
            evidence.validate_proof(self.flow,proof)
        self.assertEqual(3,self.ctx.calls)
        shared=proof['nameEvidenceReview']['checks'][0]['sourceRecord']
        self.assertEqual(session,shared['session'])
        self.assertIn('reservationRecovery',shared)
