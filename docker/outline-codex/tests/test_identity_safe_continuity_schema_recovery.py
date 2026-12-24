"""Independent real-native-wire regression for the shipped empty-enum defect.

All narrative fixtures are synthetic. Only HTTP delivery and the pre-existing
source-video authentication adapter are mocked by the shared wire fixture.
"""
from copy import deepcopy
import io
import json
import unittest
import urllib.error
from unittest.mock import patch

import test_identity_safe_continuity_runtime as base
import test_identity_safe_continuity as fixtures
import desktop_identity_safe_continuity as pure
import desktop_identity_safe_continuity_runtime as runtime
from desktop_identity_correction_runtime import _wire
from run_store import RunnerError
import validation as v


class SafeContinuitySchemaRecoveryTests(unittest.TestCase):
    def setUp(self):
        # The frozen lightweight Context predates this application callback.
        # Production implements it; it does not validate native HTTP receipts.
        self.breaker=patch.object(base.wire.Context,'trip_provider_breaker',lambda self,error:None,create=True)
        self.breaker.start()
        self.h=base.SafeContinuityRuntimeTests('test_success_is_real_text_only_and_replays_after_ancestor_resume')
        self.h.setUp()

    def tearDown(self):
        self.h.tearDown()
        self.breaker.stop()

    def http_error(self, message=None, code=400):
        h=self.h
        error={'error':{'code':code,'status':'INVALID_ARGUMENT',
            'message':runtime.LEGACY_SCHEMA_ERROR if message is None else message}}
        class Opener:
            def open(self,request,timeout):
                h.ctx.clients[-1]._record_body_sent()
                h.f.requests.append(json.loads(request.data))
                raise urllib.error.HTTPError(request.full_url,code,'synthetic error',
                    {'Content-Type':'application/json'},io.BytesIO(json.dumps(error).encode()))
        return Opener()

    def legacy(self, opener=None, response=None):
        h=self.h;candidate=h.candidate;request=runtime._legacy_request(candidate)
        record={'status':'reserved','runId':h.ctx.run_id,
            'requestPrompt':_wire(request['prompt'],request['schema'],None,[]),
            'schemaSha256':v.digest(request['schema'])}
        response_opener=opener or (h.f.opener(response) if response is not None else self.http_error())
        try:
            with patch('urllib.request.build_opener',return_value=response_opener):
                raw,session=h.flow._ask_native('identity-safe-continuity-8',request['prompt'],request['schema'],video=None,images=[])
            record.update(status='completed',session=session,sessionSummary=deepcopy(h.flow.sessions[session]))
        except RunnerError as error:
            session=error.native_writer_session
            record.update(status='failed',session=session,errorCode=error.code)
        h.ctx.save_session(session,{'identityContinuity':runtime._tag(h.flow,8,candidate)})
        record['sessionSha256']=v.digest(h.ctx.session(session))
        ledger={**runtime._tag(h.flow,8,candidate),'status':'unresolved','candidate':deepcopy(candidate),
            'requests':[record],'outcome':runtime.LEGACY_OUTCOME}
        h.ctx.checkpoint(h.key,ledger)
        return deepcopy(ledger),deepcopy(h.ctx.sessions[session])

    def test_real_wire_has_no_empty_enum_but_local_invalid_person_stays_rejected(self):
        h=self.h
        h.resolve(base.wire.reply(result=fixtures.verdict(h.candidate)))
        schema=h.f.requests[-1]['generationConfig']['responseSchema']
        def visit(value):
            if isinstance(value,dict):
                if 'enum' in value:self.assertNotIn('',value['enum'])
                for item in value.values():visit(item)
            elif isinstance(value,list):
                for item in value:visit(item)
        visit(schema)
        self.assertEqual(schema['properties']['decisions']['items']['properties']['sourcePersonId'],{'type':'STRING'})
        for person in ('made-up-person-id','',None):
            raw=fixtures.verdict(h.candidate);raw['decisions'][0]['sourcePersonId']=person
            with self.subTest(person=person),self.assertRaises(ValueError):
                pure.validate_response(raw,h.candidate,**runtime._inputs(h.flow,8))

    def test_known_legacy_400_recovers_once_across_runs_preserving_original_request(self):
        h=self.h;old,source=self.legacy();old_run=h.ctx.run_id
        self.assertTrue(runtime._legacy_schema_rejected(source))
        h.resume()
        h.resolve(base.wire.reply(result=fixtures.verdict(h.candidate)))
        ledger=h.ctx.checkpoints[h.key]
        self.assertEqual(ledger['status'],'committed')
        self.assertEqual(ledger['requests'][0],old['requests'][0])
        self.assertEqual(len(ledger['requests']),2)
        self.assertEqual(h.ctx.calls,1)
        self.assertEqual(ledger['schemaCompatibility'],runtime._schema_compatibility(h.candidate,ledger['requests']))
        self.assertEqual(h.ctx.store.get(old_run)['sessions'][old['requests'][0]['session']],source)
        h.no_http();self.assertEqual(h.ctx.calls,1)

    def test_other_400_and_content_safety_cannot_migrate(self):
        self.legacy(opener=self.http_error('invalid request from another field'))
        self.h.resume();self.h.no_http(error=True);self.assertEqual(self.h.ctx.calls,0)

    def test_content_safety_legacy_response_is_not_resubmitted(self):
        self.legacy(response=base.wire.reply('SAFETY'))
        self.h.resume();self.h.no_http(error=True);self.assertEqual(self.h.ctx.calls,0)

    def test_completed_legacy_semantic_response_is_not_resubmitted(self):
        self.legacy(response=base.wire.reply(result=fixtures.verdict(self.h.candidate,False)))
        self.h.resume();self.h.no_http(error=True);self.assertEqual(self.h.ctx.calls,0)

    def test_unknown_schema_and_changed_wire_cannot_be_accepted_as_known_failure(self):
        old,_=self.legacy();h=self.h
        for field,value in (('schemaSha256','0'*64),('requestPrompt','changed wire')):
            h.ctx.checkpoints[h.key]=deepcopy(old)
            h.ctx.checkpoints[h.key]['requests'][0][field]=value
            with self.subTest(field=field):h.no_http(error=True)
        self.assertEqual(h.ctx.calls,2)

    def test_old_paid_http_counts_toward_three_request_limit_and_cannot_reset(self):
        old,_=self.legacy();h=self.h;h.resume()
        with patch('urllib.request.build_opener',side_effect=[h.failing_opener(),h.failing_opener()]),patch.object(runtime,'wait_native_retry'):
            runtime.resolve_continuity(h.flow)
        ledger=h.ctx.checkpoints[h.key]
        self.assertEqual(ledger['status'],'unresolved')
        self.assertEqual(len(ledger['requests']),3)
        self.assertEqual(ledger['requests'][0],old['requests'][0])
        self.assertEqual(h.ctx.calls,2)
        h.no_http();self.assertEqual(h.ctx.calls,2)

    def test_compatibility_marker_tampering_cannot_restore_budget(self):
        self.legacy();h=self.h;h.resume()
        h.resolve(base.wire.reply(result=fixtures.verdict(h.candidate,False)))
        h.ctx.checkpoints[h.key]['schemaCompatibility']['failedRequestSha256']='0'*64
        h.no_http(error=True);self.assertEqual(h.ctx.calls,1)

    def test_unfinished_legacy_call_cannot_migrate_even_with_rebound_session_hash(self):
        self.legacy();h=self.h
        record=h.ctx.checkpoints[h.key]['requests'][0]
        h.ctx.sessions[record['session']]['quiescent']=False
        record['sessionSha256']=v.digest(h.ctx.sessions[record['session']])
        h.no_http(error=True);self.assertEqual(h.ctx.calls,2)

    def test_unknown_reserved_call_cannot_migrate(self):
        self.legacy();h=self.h
        h.ctx.checkpoints[h.key]['requests'][0]['status']='reserved'
        h.no_http(error=True);self.assertEqual(h.ctx.calls,2)

    def test_legacy_failure_with_any_candidate_is_not_schema_only_recoverable(self):
        self.legacy();h=self.h
        record=h.ctx.checkpoints[h.key]['requests'][0]
        h.ctx.sessions[record['session']]['nativeTextReceipt']['candidateCount']=1
        record['sessionSha256']=v.digest(h.ctx.sessions[record['session']])
        h.no_http(error=True);self.assertEqual(h.ctx.calls,2)

    def test_completed_overlay_public_reuse_binds_direct_ancestor_without_changing_saved_proof(self):
        h=self.h
        h.resolve(base.wire.reply(result=fixtures.verdict(h.candidate)))
        ledger=deepcopy(h.ctx.checkpoints[h.key]);origin=h.ctx.run_id
        h.resume();h.no_http()
        session=h.flow.sessions[ledger['requests'][0]['session']]
        self.assertEqual(session['originalRunId'],origin)
        self.assertEqual(session['reusedFromRunId'],h.ctx.request['input']['resumeFromRunId'])
        self.assertEqual(h.flow.body_records[8]['reusedFromRunId'],session['reusedFromRunId'])
        self.assertEqual(h.flow.body_records[8]['originalRunId'],origin)
        self.assertEqual(h.ctx.checkpoints[h.key],ledger)
        self.assertEqual(h.ctx.calls,0)

    def test_persisted_sorted_json_preserves_wire_recovery_and_completed_receipt_replay(self):
        h=self.h;old,_=self.legacy()
        h.ctx.checkpoints=json.loads(json.dumps(h.ctx.checkpoints,ensure_ascii=False,sort_keys=True))
        h.ctx.sessions=json.loads(json.dumps(h.ctx.sessions,ensure_ascii=False,sort_keys=True))
        h.resume()
        h.resolve(base.wire.reply(result=fixtures.verdict(h.candidate)))
        self.assertEqual(h.ctx.calls,1)
        ledger=h.ctx.checkpoints[h.key]
        self.assertEqual(ledger['status'],'committed')
        self.assertEqual(ledger['requests'][0],old['requests'][0])
        h.ctx.checkpoints=json.loads(json.dumps(h.ctx.checkpoints,ensure_ascii=False,sort_keys=True))
        h.ctx.sessions=json.loads(json.dumps(h.ctx.sessions,ensure_ascii=False,sort_keys=True))
        record=h.ctx.checkpoints[h.key]['requests'][-1]
        receipt=json.loads(json.dumps(h.flow.body_records[8],ensure_ascii=False,sort_keys=True))
        self.assertTrue(h.flow.restore_session_valid(record['sessionSummary'],receipt,h.flow.bodies[8],record['runId']))
        h.no_http();self.assertEqual(h.ctx.calls,1)


if __name__=='__main__':unittest.main()
