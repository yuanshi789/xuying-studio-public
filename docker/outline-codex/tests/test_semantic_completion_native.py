"""Synthetic native-HTTP receipts, not a production/model quality claim."""
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

R=Path(__file__).resolve().parents[1]
C=Path(os.environ.get('OUTLINE_IDENTITY_RUNTIME',str(R/'semantic-recovery-candidate')))
os.environ['OUTLINE_IDENTITY_RUNTIME']=str(C)
os.environ['OUTLINE_GEMINI_WRITER_RUNTIME']=str(C)
sys.path[:0]=[str(C),str(R/'identity-name-citation-recovery-release/independent-tests')]
import test_name_discovery_native as fixture
import desktop_name_assertion_runtime as runtime
import desktop_name_assertion_proof as proof
import desktop_semantic_recovery as pure
import desktop_semantic_recovery_runtime as recovery
import desktop_identity_name_evidence as names
from run_store import RunnerError


class SemanticCompletionNative(unittest.TestCase):
    def setUp(self):
        self.f=fixture.DiscoveryNativeTests('test_unresolved_discovers_then_repairs_citation'); self.f.setUp()
        self.h=self.f.h; self.calls=[]; self.relation=False; self.invalid=False; self.failures=0; self.block=False
        self.payloads=[]; self.mutate=None
    def tearDown(self):self.f.tearDown()
    def unresolved(self,row):
        return {'occurrenceId':row['occurrenceId'],'resolution':'unresolved','canonicalName':'',
            'referenceKind':'unresolved','nameKind':'unresolved','nameEvidence':[],'sceneEvidence':[],'reason':'原名缺证'}
    def supported(self,row,material):
        frame=next(f for f in material['frames'] if f['episode']==1 and f['timeSeconds']==.25)
        return {'occurrenceId':row['occurrenceId'],'resolution':'supported','canonicalName':'顾清禾',
            'referenceKind':'on_screen','nameKind':'full_name',
            'nameEvidence':[{'frameId':frame['frameId'],'timeSeconds':.25,'quote':'顾清禾','nameStart':0,'nameEnd':3}],
            'sceneEvidence':[{'frameId':frame['frameId'],'timeSeconds':.25,'quote':'原片人物递文件'}],'reason':'同人已证'}
    def opener(self):
        test=self
        class Opener:
            def open(self,request,timeout):
                payload=json.loads(request.data);text='\n'.join(p.get('text','') for p in payload['contents'][0]['parts'])
                if '<single_image_binding>' in text:
                    test.calls.append('blind'); m=test.h.material(text,'single_image_binding')
                    raw={'kind':'identity_name_text','frameKey':m['frameKey'],'imageSha256':m['imageSha256'],
                        'uncertain':False,'visibleTexts':['顾清禾']}
                else:
                    m=test.h.material(text,'name_assertion_material'); rows=m['group']['occurrences']
                    semantic='nameCatalog' in m
                    discovery='priorUnresolvedDecision' in m
                    if semantic:
                        test.calls.append('semantic');test.payloads.append(payload)
                        if test.block:return test.h.f.opener(fixture.fixtures.wire.reply('SAFETY')).open(request,timeout)
                        if test.failures:
                            test.failures-=1;test.h.ctx.clients[-1]._record_body_sent();test.h.f.requests.append(payload)
                            raise HTTPError(request.full_url,503,'synthetic unavailable',{'Content-Type':'application/json'},io.BytesIO(b'{}'))
                        decisions=[test.supported(r,m) for r in m['parentDecision']['decisions'] if r['resolution']=='unresolved']
                        raw={'kind':pure.RESPONSE_KIND,'targetEpisode':1,'decisions':decisions,'attributionCorrections':[],'edits':[]}
                        if test.relation:
                            bad=rows[-1];raw['decisions'][-1]=test.unresolved(bad)
                            scene=deepcopy(test.supported(bad,m)['sceneEvidence'])
                            raw['attributionCorrections']=[{'occurrenceId':bad['occurrenceId'],'relatedName':'顾清禾',
                                'relation':'mother','relationshipQuote':'孩子叫她妈妈','reason':'原片母女见面并非前场递文件人','sceneEvidence':scene}]
                            for row in rows:
                                before=m['beforeBody'][row['field']].split('。')[0]+'。'
                                raw['edits'].append({'field':row['field'],'before':before,
                                    'after':'[['+row['occurrenceId']+']]说明此事。','dependencyOccurrenceIds':[bad['occurrenceId']],
                                    'reason':'纠正相关三档动作归属','sceneEvidence':scene})
                        if test.invalid:raw['decisions'][0]['canonicalName']='未证假名'
                        if test.mutate:test.mutate(raw,m)
                    else:
                        test.calls.append('discovery' if discovery else 'adaptive')
                        decisions=[test.supported(row,m) if discovery and test.relation and i<len(rows)-1 else test.unresolved(row)
                            for i,row in enumerate(rows)]
                        raw={'kind':'name_evidence_patch_v1','targetEpisode':1,'decisions':decisions}
                return test.h.f.opener(fixture.fixtures.wire.reply(result=raw)).open(request,timeout)
        return Opener()
    def resolve(self):
        with patch('urllib.request.build_opener',return_value=self.opener()):runtime.resolve_name_assertions(self.h.flow)
    def plan(self):return self.h.ctx.checkpoints[runtime.KEY]
    def test_name_completion_commits_and_receipt_restores(self):
        self.resolve();self.assertEqual(self.calls,['adaptive','discovery','semantic','blind'])
        self.assertEqual(self.plan()['status'],'committed')
        receipt=self.h.flow.body_records[1]
        self.assertTrue(self.h.flow.restore_session_valid(self.h.flow.sessions[receipt['session']],receipt,self.h.flow.bodies[1],self.h.ctx.run_id))
        self.assertEqual(self.h.flow.bodies[1]['notes'],self.h.base['notes'])
        self.assertEqual(self.h.flow.repairs[-1]['attributionHttpRequests'],1)
    def test_success_same_and_cross_run_are_zero_http(self):
        self.resolve();self.h.no_http();self.h.resume();self.h.no_http();self.assertEqual(self.h.ctx.calls,0)
    def test_relation_correction_and_three_fields_restore(self):
        self.relation=True;self.resolve()
        self.assertEqual(self.h.flow.bodies[1]['content'][:10],'顾清禾的母亲说明此事')
        self.assertTrue(all('说明此事' in self.h.flow.bodies[1][f] for f in ('summary','synopsis','content')))
        self.assertEqual(self.h.flow.bodies[1]['notes'],self.h.base['notes'])
        self.h.resume();self.h.no_http();self.assertEqual(self.h.ctx.calls,0)
    def test_unknown_new_request_does_not_repeat(self):
        class Crash(Exception):pass
        original=self.h.flow._ask_native
        def crash(scope,*args,**kw):
            if scope.startswith('attribution-completion-'):raise Crash()
            return original(scope,*args,**kw)
        with patch.object(self.h.flow,'_ask_native',side_effect=crash),self.assertRaises(Crash):self.resolve()
        self.h.no_http(fails=True);self.assertEqual(self.calls,['adaptive','discovery'])
    def test_completed_crash_before_marker_recovers_without_http(self):
        class Crash(Exception):pass
        original=self.h.flow._ask_native
        def crash(scope,*args,**kw):
            result=original(scope,*args,**kw)
            if scope.startswith('attribution-completion-'):raise Crash()
            return result
        with patch.object(self.h.flow,'_ask_native',side_effect=crash),self.assertRaises(Crash):self.resolve()
        self.resolve();self.assertEqual(self.calls.count('semantic'),1)
        self.h.resume();self.h.no_http();self.assertEqual(self.h.ctx.calls,0)
    def test_length_failure_preserves_original_body(self):
        self.relation=True
        self.mutate=lambda raw,m:raw['edits'][0].update(after=raw['edits'][0]['after']+'字'*100)
        with self.assertRaises((ValueError,RunnerError)):self.resolve()
        self.assertEqual(self.h.flow.bodies[1],self.h.base)
    def test_edit_outside_authorized_sentences_rejected(self):
        self.relation=True
        body=deepcopy(self.h.base);body['summary']='林昭远来到客厅。还有其它事情。'+'人'*35
        self.h.replace_original_body(body)
        def mutate(raw,m):
            raw['edits'][0]['before']='人'*35
            raw['edits'][0]['after']='人'*34+'错'
        self.mutate=mutate
        with self.assertRaises((ValueError,RunnerError)):self.resolve()
        self.assertEqual(self.h.flow.bodies[1],self.h.base)
    def test_paid_bad_response_does_not_repeat(self):
        self.invalid=True
        with self.assertRaises((ValueError,RunnerError)):self.resolve()
        self.h.no_http(fails=True);self.h.resume();self.h.no_http(fails=True);self.assertEqual(self.h.ctx.calls,0)
    def test_safety_is_not_transport_retry(self):
        self.block=True
        with self.assertRaises(RunnerError):self.resolve()
        self.assertEqual(self.calls.count('semantic'),1);self.h.no_http(fails=True)
    def test_transport_retry_exact_request_then_zero_http_resume(self):
        self.failures=1;self.resolve()
        self.assertEqual(len(self.payloads),2);self.assertEqual(self.payloads[0],self.payloads[1])
        self.h.resume();self.h.no_http();self.assertEqual(self.h.ctx.calls,0)
    def test_relation_cannot_remove_frozen_name_mapping(self):
        self.relation=True
        self.mutate=lambda raw,m:raw['edits'][0].update(after='另一个人说明此事。')
        with self.assertRaises((ValueError,RunnerError)):self.resolve()
        self.assertEqual(self.h.flow.bodies[1],self.h.base)
    def test_frozen_blank_frame_pointer_reuses_attached_pixel(self):
        self.relation=True
        original=self.supported
        def timed(row,material):
            result=original(row,material)
            result['sceneEvidence'][0]['frameId']=''
            return result
        self.supported=timed
        self.resolve();self.h.resume();self.h.no_http();self.assertEqual(self.h.ctx.calls,0)
    def test_relation_unknown_person_is_rejected(self):
        self.relation=True
        self.mutate=lambda raw,m:raw['attributionCorrections'][0].update(relatedName='未证人物')
        with self.assertRaises((ValueError,RunnerError)):self.resolve()
        self.assertEqual(self.h.flow.bodies[1],self.h.base)
    def test_deleted_ledger_rejects_paid_history(self):
        self.resolve();self.plan()['adaptiveNameEvidence'].pop(pure.KEY);self.h.no_http(fails=True)
    def test_capsule_omitting_semantic_response_is_rejected(self):
        self.resolve();receipt=deepcopy(self.h.flow.body_records[1]);receipt['derivation']['adaptiveEvidence']['extension'].pop(pure.KEY)
        self.assertFalse(self.h.flow.restore_session_valid(self.h.flow.sessions[receipt['session']],receipt,self.h.flow.bodies[1],self.h.ctx.run_id))

if __name__=='__main__':unittest.main()
