"""Collision recovery uses native transport/receipt machinery with synthetic HTTP.

The historical-collision authenticator is isolated here; its exact real-wire
replay has a separate suite. These tests do not send requests to a provider.
"""
from copy import deepcopy
import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
RUNTIME=Path(os.environ.get('OUTLINE_GEMINI_WRITER_RUNTIME',str(ROOT/'candidate')))
BASE=Path(__file__).resolve().parent
if not (BASE/'test_gemini_writer_retry.py').is_file():
    BASE=ROOT.parent/'entity-clock-release/independent-tests'
sys.path.insert(0,str(RUNTIME))
os.environ['OUTLINE_GEMINI_WRITER_RUNTIME']=str(RUNTIME)
_fixture=importlib.util.spec_from_file_location('_identity_collision_wire_fixture',BASE/'test_gemini_writer_retry.py')
wire=importlib.util.module_from_spec(_fixture)
_fixture.loader.exec_module(wire)
import desktop_identity_conflicts as identity
import desktop_identity_collision_runtime as runtime
import validation as v
from run_store import RunnerError,RunCancelled
PNG=base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aDXkAAAAASUVORK5CYII=')


class CollisionRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.f=wire.GeminiWriterRecovery('test_max_tokens_retries_only_failed_episode_and_preserves_original_media')
        self.f.setUp();self.ctx,self.flow=self.f.context,self.f.flow
        self.f.video['durationSeconds']=60.
        self.flow.preloaded_frame=self.frame
        self.flow.sources={1:{'episode':1,'persons':[{'name':name,'description':'合成人物',
            'nameEvidence':f'字卡1秒显示“{name}”'} for name in ('林清','林青','王宁','王凝','赵安','赵岸','陈玉','陈宇')]}}
        self.base=wire.body()
        for field,prefix in [('summary','林清见王宁，赵安遇陈玉。'),('synopsis','林青见王凝，赵岸遇陈宇。'),
                ('content','林青见王凝，赵岸遇陈宇。')]:
            self.base[field]=prefix+'甲'*(v.TARGETS[field]-v.count(prefix))
        self.base['notes']=['林青是历史备注，不改']
        self.flow.bodies={1:deepcopy(self.base)};self.flow.notes={1:deepcopy(self.base['notes'])}
        self.groups=identity.discover_conflicts(self.flow.sources,self.flow.bodies)
        self.assertEqual(4,len(self.groups))
        self.original_frames=[{'frameId':f'identity-frame-{n}',**self.frame(1,float(n))} for n in (1,2,3)]
        proofs,sessions=[],[]
        remaining=deepcopy(self.groups)
        self.old_wire=[]
        for index in range(3):
            scoped=identity.scoped_groups(remaining,self.flow.sources,self.original_frames)
            material={'suspectedConflicts':scoped,'originalFrames':self.original_frames,
                'originalBodySha256':{'1':v.digest(self.base)}}
            prompt='synthetic legacy identity\n<identity_material>\n'+json.dumps(material,ensure_ascii=False)+'\n</identity_material>'
            result=self.verdict(material,accept_count=1 if index<2 else 0)
            schema=identity.scoped_decision_schema(scoped)
            with patch('urllib.request.build_opener',return_value=self.f.opener(wire.reply(result=result))):
                raw,session=self.flow._ask_native('identity',prompt,schema,images=[r['path'] for r in self.original_frames])
            sessions.append(session)
            if index<2:
                proof={'group':scoped[0],'decision':raw['decisions'][0],'frames':deepcopy(self.original_frames),
                    'session':session,'sessionSummary':deepcopy(self.flow.sessions[session]),'runId':self.ctx.run_id,
                    'callResultSha256':v.digest(raw),'requestPrompt':self.flow.identity_request_prompt(session,prompt)}
                self.assertTrue(self.flow.identity_proof_valid(proof));proofs.append(proof)
                remaining=remaining[1:]
        self.original={'protocol':'identity_scoped_v2','contentKey':self.flow.content_key,
            'bodySetSha256':v.digest(self.flow.bodies),'sourcesSha256':v.digest(self.flow.sources),
            'groupsSha256':v.digest(self.groups),'baseGroupsSha256':v.digest(self.groups),'witnessStage':'season-source-v1',
            'requestsUsed':2,'limit':2,'witnessDone':True,'proofs':proofs,'errors':[],'sessions':sessions,
            'lastResult':raw,'lastSession':session,'terminalFailure':None}
        self.ctx.checkpoint('desktop-identity-pending',self.original)
        self.cert={'protocol':'synthetic-collision-auth','savedSha256':v.digest(self.original),
            'originRunId':self.ctx.run_id,'oldGroups':deepcopy(self.groups),'priorSessions':[{'session':s} for s in sessions],
            'thirdFrames':deepcopy(self.original_frames),'allSentFrames':deepcopy(self.original_frames)}
        self.auth=patch.dict(sys.modules,{'desktop_identity_collision_auth':SimpleNamespace(authenticate_collision=self.authenticate)})
        self.auth.start();self.commits=[];self.flow.commit_identity_resolutions=self.commit

    def tearDown(self):
        self.auth.stop();self.f.tearDown()

    def authenticate(self,flow,saved,origin):
        if saved!=self.original or origin!=self.cert['originRunId']:
            raise RunnerError('DESKTOP_IDENTITY_COLLISION_INVALID','合成原历史认证失败',422)
        return deepcopy(self.cert)

    def frame(self,ep,seconds):
        path=Path(self.ctx.run_dir)/f'frame-{ep}-{seconds}.png'
        data=PNG+str((ep,seconds)).encode()
        path.write_bytes(data)
        return {'episode':ep,'timeSeconds':seconds,'path':str(path),'sha256':hashlib.sha256(data).hexdigest(),
            'videoSha256':self.flow.videos[ep]['sha256']}

    def verdict(self,material,accept_count=999):
        rows=[]
        for index,group in enumerate(material['suspectedConflicts']):
            accepted=index<accept_count
            name=group['sourcePersons'][0]['person']['name']
            rows.append({'groupId':group['id'],'resolution':'same_person' if accepted else 'unresolved',
                'canonicalName':name if accepted else '',
                'evidence':[{'frameId':group['allowedFrameIds'][0],'quote':name}] if accepted else [],
                'reason':'合成原图裁决','occurrences':[]})
        return {'decisions':rows}

    def opener(self,accept_count=999,reason='STOP'):
        test=self
        class Dynamic:
            def open(self,request,timeout):
                payload=json.loads(request.data)
                prompt='\n'.join(r.get('text','') for r in payload['contents'][0]['parts'])
                material=json.loads(prompt.split('\n<identity_material>\n',1)[1].split('\n</identity_material>',1)[0])
                test.last_material=deepcopy(material)
                return test.f.opener(wire.reply(reason,result=test.verdict(material,accept_count))).open(request,timeout)
        return Dynamic()

    def commit(self,material,accepted,proofs,errors,sessions,raw,session):
        self.commits.append({'material':material,'accepted':deepcopy(accepted),'proofs':deepcopy(proofs),
            'errors':deepcopy(errors),'sessions':list(sessions),'raw':raw,'session':session})

    def resolve(self,accept_count=999,reason='STOP',saved=True):
        with patch('urllib.request.build_opener',return_value=self.opener(accept_count,reason)):
            return runtime.recover_collision(self.flow,self.groups,self.original if saved else None,
                self.cert['originRunId'] if saved else None)

    def no_http(self,saved=True):
        with patch('urllib.request.build_opener',side_effect=AssertionError('must not repeat HTTP')):
            return runtime.recover_collision(self.flow,self.groups,self.original if saved else None,
                self.cert['originRunId'] if saved else None)

    def resume(self):
        old_ctx,old_flow=self.ctx,self.flow
        old_state={**old_ctx.store.get(old_ctx.run_id),'status':'failed','quiescent':True}
        old_request=deepcopy(old_ctx.request);old_checks=deepcopy(old_ctx.checkpoints)
        root=Path(self.f.root)/'resume';root.mkdir(exist_ok=True)
        ctx=wire.Context(root);ctx.run_id,ctx.execution_id='a'*32,'b'*32
        ctx.request=deepcopy(old_request)
        ctx.request['input'].update(resumeFromRunId=old_ctx.run_id,previousInputFingerprint=old_request['inputFingerprint'])
        ctx.request['inputFingerprint']=v.digest(ctx.request['input']);ctx.draft_source_run_id=old_ctx.run_id
        local_get=ctx.store.get
        ctx.store=SimpleNamespace(get=lambda run:local_get(run) if run==ctx.run_id else deepcopy(old_state),
            request=lambda run:deepcopy(ctx.request) if run==ctx.run_id else deepcopy(old_request),
            require_job_not_deleted=lambda job:None,
            load_checkpoint=lambda run,key:ctx.load_checkpoint(key) if run==ctx.run_id else deepcopy(old_checks.get(key)))
        flow=wire.writer.GeminiDesktopWorkflow(ctx)
        for key in ('sources','videos','bodies','notes','sessions'):
            setattr(flow,key,deepcopy(getattr(old_flow,key)))
        flow.preloaded_frame=self.frame;flow.commit_identity_resolutions=self.commit
        self.ctx,self.flow,self.f.context,self.f.flow=ctx,flow,ctx,flow

    def test_success_preserves_old_three_calls_and_two_proofs(self):
        self.assertTrue(self.resolve());self.assertEqual(4,self.ctx.calls)
        self.assertEqual(self.original,self.ctx.checkpoints['desktop-identity-pending'])
        self.assertEqual(self.base,self.flow.bodies[1]);self.assertEqual(1,len(self.commits))
        commit=self.commits[0];self.assertEqual(self.original['proofs'],commit['proofs'][:2])
        self.assertEqual(4,len(commit['proofs']));self.assertEqual(4,len(commit['sessions']))
        self.assertEqual(2,len(self.last_material['suspectedConflicts']))
        self.assertNotIn('originalTextFields',self.last_material)
        self.assertTrue(all(self.flow.identity_proof_valid(p) for p in commit['proofs']))
        self.assertTrue(self.no_http());self.assertEqual(4,self.ctx.calls)

    def test_two_unresolved_calls_block_and_do_not_reset_on_resume(self):
        with self.assertRaisesRegex(RunnerError,'禁止无限重试'):
            self.resolve(accept_count=0)
        self.assertEqual(5,self.ctx.calls);self.assertEqual([],self.commits)
        self.assertEqual(2,self.ctx.checkpoints[runtime.KEY]['requestsUsed'])
        self.resume()
        with self.assertRaisesRegex(RunnerError,'禁止无限重试'):
            self.no_http(saved=False)
        self.assertEqual(0,self.ctx.calls);self.assertEqual(self.base,self.flow.bodies[1])

    def test_completed_reservation_reconciliation_is_zero_http(self):
        self.resolve();ledger=self.ctx.checkpoints[runtime.KEY]
        ledger['attempts'][0]=deepcopy(ledger['attempts'][0]['reservationRecovery']['reservation'])
        self.assertTrue(self.no_http());self.assertEqual(4,self.ctx.calls)
        self.assertEqual('completed',self.ctx.checkpoints[runtime.KEY]['attempts'][0]['status'])

    def test_unknown_reservation_never_sends_again(self):
        self.resolve();ledger=self.ctx.checkpoints[runtime.KEY]
        reservation=deepcopy(ledger['attempts'][0]['reservationRecovery']['reservation'])
        self.ctx.sessions.pop(reservation['session']);ledger['attempts'][0]=reservation
        with self.assertRaisesRegex(RunnerError,'禁止重复发送'):
            self.no_http()
        self.assertEqual(4,self.ctx.calls)

    def test_missing_reconciliation_proof_is_rejected(self):
        self.resolve();self.ctx.checkpoints[runtime.KEY]['attempts'][0].pop('reservationRecovery')
        with self.assertRaisesRegex(RunnerError,'实际传输对账'):
            self.no_http()

    def test_missing_ledger_with_actual_call_never_resets(self):
        self.resolve();self.ctx.checkpoints.pop(runtime.KEY)
        with self.assertRaisesRegex(RunnerError,'账本缺失'):
            self.no_http()

    def test_tampered_ledger_budget_rejected(self):
        self.resolve();self.ctx.checkpoints[runtime.KEY]['requestsUsed']=0
        with self.assertRaisesRegex(RunnerError,'累计预算'):
            self.no_http()

    def test_tampered_native_attachment_order_rejected(self):
        self.resolve();record=self.ctx.checkpoints[runtime.KEY]['attempts'][0]
        receipt=self.ctx.sessions[record['session']]['nativeTextReceipt'];receipt['originalImageAttachments'].reverse()
        with self.assertRaises(RunnerError):self.no_http()

    def test_safety_failure_keeps_spent_slot_and_never_retries(self):
        with self.assertRaises(RunnerError):self.resolve(reason='SAFETY')
        self.assertEqual(4,self.ctx.calls);self.assertEqual(1,self.ctx.checkpoints[runtime.KEY]['requestsUsed'])
        with self.assertRaisesRegex(RunnerError,'前次请求已终止'):
            self.no_http()
        self.assertEqual([],self.commits)

    def test_resume_uses_current_run_image_paths_and_retains_old_proofs(self):
        self.resume();self.assertTrue(self.resolve())
        self.assertEqual(1,self.ctx.calls)
        record=self.ctx.checkpoints[runtime.KEY]['attempts'][0]
        self.assertTrue(all(Path(f['path']).is_relative_to(self.ctx.run_dir) for f in record['frames']))
        self.assertEqual(self.original['proofs'],self.commits[0]['proofs'][:2])

    def test_failed_proof_authentication_does_not_spend_second_slot(self):
        original=self.flow.identity_proof_valid
        def validate(proof):
            return False if proof['session'].startswith('gemini-'+runtime.SCOPE) else original(proof)
        with patch.object(self.flow,'identity_proof_valid',side_effect=validate):
            with self.assertRaisesRegex(RunnerError,'真实请求来源'):
                self.resolve()
        self.assertEqual(4,self.ctx.calls)

    def test_prompt_distinguishes_body_positions_from_notes(self):
        text=runtime._prompt(self.flow,[],[],{},[])
        self.assertIn('summary/synopsis/content正文的全部occurrenceId',text)
        self.assertIn('notes位置仅是历史备注上下文，不得放入返回的occurrences',text)

    def test_description_fragment_group_removal_does_not_remove_real_names(self):
        item={'id':'clothing','variants':['深色外套男','深色外套与'],
            'sourcePersons':[{'episode':1,'person':{'name':'深色外套男'}}],'occurrences':[]}
        self.assertEqual(['clothing'],runtime._preserved_groups(self.groups,self.groups+[item]))
        item['sourcePersons'][0]['person']['name']='赵安'
        with self.assertRaises(RunnerError):runtime._preserved_groups(self.groups,self.groups+[item])

    def test_old_success_proof_mutation_blocks_before_http(self):
        self.original['proofs'][0]['decision']['canonicalName']='虚构'
        with self.assertRaisesRegex(RunnerError,'原成功人物凭证'):
            self.no_http()
        self.assertEqual(3,self.ctx.calls)

    def test_existing_ledger_cannot_return_to_legacy_reset_after_shape_change(self):
        self.resolve();changed=deepcopy(self.original);changed['sessions']=[]
        with patch('urllib.request.build_opener',side_effect=AssertionError('no new HTTP')):
            with self.assertRaisesRegex(RunnerError,'原人物检查点变化'):
                runtime.recover_collision(self.flow,self.groups,changed,self.ctx.run_id)

    def test_existing_paid_request_with_missing_pending_and_ledger_blocks(self):
        self.resolve();self.ctx.checkpoints.pop(runtime.KEY)
        with self.assertRaisesRegex(RunnerError,'账本缺失'):
            self.no_http(saved=False)

    def test_existing_ledger_cannot_skip_when_discovery_returns_zero_groups(self):
        self.resolve();self.groups=[]
        with self.assertRaisesRegex(RunnerError,'衣着描述假姓名'):
            self.no_http()

    def test_existing_ledger_requires_original_collision_certificate(self):
        self.resolve()
        with patch.object(sys.modules['desktop_identity_collision_auth'],'authenticate_collision',return_value=None):
            with self.assertRaisesRegex(RunnerError,'旧碰撞无法重新认证'):
                self.no_http()

    def test_base_hook_runs_before_no_groups_return_and_discovery_reset(self):
        self.resolve()
        with patch('desktop_identity_conflicts.discover_conflicts',return_value=[]):
            with patch('urllib.request.build_opener',side_effect=AssertionError('no new HTTP')):
                with self.assertRaisesRegex(RunnerError,'衣着描述假姓名'):
                    self.flow.resolve_identity_conflicts()


if __name__=='__main__':unittest.main()
