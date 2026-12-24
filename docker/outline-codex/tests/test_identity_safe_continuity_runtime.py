"""Native text-wire integration; source-video authentication is separately tested.

Only the pre-existing source-video validator and HTTP opener are mocked. Safe
body and continuity calls use real native sessions, receipts, hashes and wire.
"""
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
import urllib.error
from unittest.mock import patch

HERE=Path(__file__).resolve().parent
RUNTIME=Path(os.environ.get('OUTLINE_IDENTITY_RUNTIME') or os.environ.get('OUTLINE_GEMINI_WRITER_RUNTIME') or HERE.parent)
sys.path.insert(0,str(RUNTIME))
with patch.dict(os.environ, {'OUTLINE_GEMINI_WRITER_RUNTIME': str(RUNTIME)}):
    import test_gemini_writer_retry as wire
import test_identity_safe_continuity as fixtures
import desktop_identity_safe_continuity as pure
import desktop_identity_safe_continuity_runtime as runtime
import validation as v
from run_store import RunnerError


class SafeContinuityRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.f=wire.GeminiWriterRecovery('test_max_tokens_retries_only_failed_episode_and_preserves_original_media')
        self.f.setUp();self.ctx=self.f.context
        self.ctx.request['input']['expectedEpisodes']=[7,8]
        self.ctx.request['inputFingerprint']=v.digest(self.ctx.request['input'])
        self.flow=self.f.flow=wire.writer.GeminiDesktopWorkflow(self.ctx)
        inputs=fixtures.fixture();self.body=deepcopy(inputs['body_checkpoint']['body'])
        self.flow.sources={7:inputs['previous_source'],8:inputs['target_source']}
        self.flow.videos={ep:{**self.f.video,'episode':ep} for ep in (7,8)}
        self.flow.source_sessions={ep:f'synthetic-source-{ep}' for ep in (7,8)}
        self.flow.reads={self.flow.source_sessions[ep]:{'session':self.flow.source_sessions[ep],
            'observationSha256':v.digest(self.flow.sources[ep]),'videoSha256':self.f.video['sha256'],
            'nativeMediaReceipt':{'syntheticSourceOnly':ep},'originalRunId':self.ctx.run_id} for ep in (7,8)}
        self.source_check=patch.object(wire.writer.GeminiDesktopWorkflow,'_validate_flash_source_cache',return_value={})
        self.source_check.start()
        with patch('urllib.request.build_opener',return_value=self.f.opener(wire.reply(result=self.body))):
            raw,session=self.flow._ask_native('write-safe-summary-8','synthetic safe source body',v.schema('body'),video=None,images=[])
        self.flow.safe_summary_fallbacks[8]={'kind':'safe-source-summary','session':session,
            'sourceObservationSha256':v.digest(self.flow.sources[8]),'sourceVideoSha256':self.f.video['sha256'],
            'videoSent':False,'imagesSent':False,'factualAccuracyVerified':False}
        receipt=self.flow.body_candidate_record(8,raw,session,raw,None)
        self.checkpoint={'profile':'desktop-agent-v1','contentKey':self.flow.content_key,
            'body':deepcopy(raw),'receipt':deepcopy(receipt),'session':deepcopy(self.flow.sessions[session])}
        self.ctx.checkpoint('desktop-body-8',self.checkpoint)
        self.flow.bodies={8:deepcopy(raw)};self.flow.body_records={8:deepcopy(receipt)}
        self.flow.notes={8:deepcopy(raw['notes'])}
        self.key='desktop-identity-continuity-8'
        self.candidate=pure.build_candidate(**runtime._inputs(self.flow,8))

    def tearDown(self):
        self.source_check.stop();self.f.tearDown()

    def resolve(self,*responses):
        with patch('urllib.request.build_opener',side_effect=[self.f.opener(row) for row in responses]):
            runtime.resolve_continuity(self.flow)

    def no_http(self,error=False):
        with patch('urllib.request.build_opener',side_effect=AssertionError('No repeat HTTP')):
            if error:
                with self.assertRaises((RunnerError,ValueError)):runtime.resolve_continuity(self.flow)
            else:runtime.resolve_continuity(self.flow)

    def resume(self):
        old_ctx,old_flow=self.ctx,self.flow
        old_state={**old_ctx.store.get(old_ctx.run_id),'status':'failed','quiescent':True}
        old_request=deepcopy(old_ctx.request);old_checks=deepcopy(old_ctx.checkpoints)
        ctx=wire.Context(self.f.root);ctx.run_id='a'*32;ctx.execution_id='b'*32
        ctx.request=deepcopy(old_request);ctx.request['input'].update(resumeFromRunId=old_ctx.run_id,
            previousInputFingerprint=old_request['inputFingerprint'])
        ctx.request['inputFingerprint']=v.digest(ctx.request['input']);ctx.draft_source_run_id=old_ctx.run_id
        local_get=ctx.store.get
        ctx.store=SimpleNamespace(get=lambda run:local_get(run) if run==ctx.run_id else deepcopy(old_state),
            request=lambda run:deepcopy(ctx.request) if run==ctx.run_id else deepcopy(old_request),
            require_job_not_deleted=lambda job:None,
            load_checkpoint=lambda run,key:ctx.load_checkpoint(key) if run==ctx.run_id else deepcopy(old_checks.get(key)))
        flow=wire.writer.GeminiDesktopWorkflow(ctx)
        for key in ('sources','videos','reads','source_sessions','bodies','body_records','notes','safe_summary_fallbacks'):
            setattr(flow,key,deepcopy(getattr(old_flow,key)))
        self.ctx,self.flow,self.f.context,self.f.flow=ctx,flow,ctx,flow
        for client in old_ctx.clients:client.close()

    def test_success_is_real_text_only_and_replays_after_ancestor_resume(self):
        self.resolve(wire.reply(result=fixtures.verdict(self.candidate)))
        saved=self.ctx.checkpoints[self.key];after=deepcopy(self.flow.bodies[8])
        self.assertEqual(saved['status'],'committed');self.assertEqual(self.ctx.calls,2)
        self.assertEqual(self.ctx.checkpoints['desktop-body-8'],self.checkpoint)
        for native_source in self.ctx.sessions.values():
            self.assertNotIn('originalImageAttachments',native_source['nativeTextReceipt'])
        parts=self.f.requests[-1]['contents'][0]['parts']
        self.assertTrue(all('inlineData' not in part for part in parts))
        receipt=self.flow.body_records[8];record=saved['requests'][0]
        self.assertTrue(self.flow.restore_session_valid(record['sessionSummary'],receipt,after,record['runId']))
        self.assertEqual(after['notes'],self.body['notes'])
        self.no_http();self.assertEqual(self.ctx.calls,2)
        self.resume();self.no_http();self.assertEqual(self.ctx.calls,0)
        self.assertEqual(self.flow.bodies[8],after)

    def test_safe_body_rejects_explicit_null_or_nonempty_original_attachments(self):
        session_name=self.checkpoint['receipt']['session']
        original_source=deepcopy(self.ctx.sessions[session_name])
        for attachments in (None,[{'path':'synthetic-image.png'}]):
            with self.subTest(attachments=attachments):
                source=deepcopy(original_source)
                source['nativeTextReceipt']['originalImageAttachments']=attachments
                self.ctx.sessions[session_name]=source
                cp=deepcopy(self.checkpoint)
                cp['session']['nativeReceiptSHA256']=v.digest(source['nativeTextReceipt'])
                self.ctx.checkpoints['desktop-body-8']=cp
                self.assertTrue(self.flow.restore_session_valid(cp['session'],cp['receipt'],cp['body'],self.ctx.run_id))
                with self.assertRaisesRegex(RunnerError,'真实无媒体'):
                    runtime._inputs(self.flow,8)
        self.assertEqual(self.ctx.calls,1)

    def test_continuity_request_rejects_explicit_null_or_nonempty_original_attachments(self):
        self.resolve(wire.reply(result=fixtures.verdict(self.candidate)))
        original_record=deepcopy(self.ctx.checkpoints[self.key]['requests'][0])
        original_source=deepcopy(self.ctx.sessions[original_record['session']])
        for attachments in (None,[{'path':'synthetic-image.png'}]):
            with self.subTest(attachments=attachments):
                source=deepcopy(original_source)
                source['nativeTextReceipt']['originalImageAttachments']=attachments
                self.ctx.sessions[original_record['session']]=source
                record=deepcopy(original_record)
                record['sessionSha256']=v.digest(source)
                record['sessionSummary']['nativeReceiptSHA256']=v.digest(source['nativeTextReceipt'])
                self.assertEqual(self.flow.completed_native_source(record['sessionSummary'],record['session'],self.ctx.run_id),source)
                with self.assertRaisesRegex(RunnerError,'纯文本原生HTTP'):
                    runtime._request_source(self.flow,record,self.candidate)
        self.assertEqual(self.ctx.calls,2)

    def test_original_input_scope_and_content_key_cannot_be_changed(self):
        self.ctx.checkpoints['desktop-body-8']['contentKey']='0'*64
        with self.assertRaisesRegex(RunnerError,'当前已完成输入范围'):runtime._inputs(self.flow,8)
        self.ctx.checkpoints['desktop-body-8']=deepcopy(self.checkpoint)
        self.flow.expected=[7]
        with self.assertRaisesRegex(RunnerError,'当前已完成输入范围'):runtime._inputs(self.flow,8)
        self.assertEqual(self.ctx.calls,1)

    def test_unresolved_and_invalid_completed_reply_keep_body_and_do_not_repeat(self):
        raw=fixtures.verdict(self.candidate,False)
        self.resolve(wire.reply(result=raw))
        self.assertEqual(self.ctx.checkpoints[self.key]['status'],'unresolved')
        self.assertEqual(self.flow.bodies[8],self.body)
        self.no_http();self.assertEqual(self.ctx.calls,2)

    def test_invalid_span_complete_reply_keeps_body(self):
        raw=fixtures.verdict(self.candidate);raw['decisions'][-1]=deepcopy(raw['decisions'][0])
        self.resolve(wire.reply(result=raw))
        self.assertEqual(self.ctx.checkpoints[self.key]['status'],'unresolved')
        self.assertEqual(self.flow.bodies[8],self.body)
        self.no_http();self.assertEqual(self.ctx.calls,2)

    def failing_opener(self):
        test=self
        class Opener:
            def open(self,request,timeout):
                test.ctx.clients[-1]._record_body_sent()
                raise urllib.error.HTTPError(request.full_url,502,'synthetic error',
                    {'Content-Type':'application/json'},io.BytesIO(b'{"error":{"message":"unavailable"}}'))
        return Opener()

    def test_502_then_success_preserves_failed_request_and_does_not_repeat(self):
        with patch('urllib.request.build_opener',side_effect=[self.failing_opener(),
                self.f.opener(wire.reply(result=fixtures.verdict(self.candidate)))]),patch.object(runtime,'wait_native_retry'):
            runtime.resolve_continuity(self.flow)
        self.assertEqual([r['status'] for r in self.ctx.checkpoints[self.key]['requests']],['failed','completed'])
        self.no_http();self.assertEqual(self.ctx.calls,3)

    def test_three_502_failures_finish_optional_stage_without_failing_body(self):
        with patch('urllib.request.build_opener',side_effect=[self.failing_opener() for _ in range(3)]),patch.object(runtime,'wait_native_retry'):
            runtime.resolve_continuity(self.flow)
        self.assertEqual(self.ctx.checkpoints[self.key]['status'],'unresolved')
        self.assertEqual(self.flow.bodies[8],self.body)
        self.assertEqual(self.ctx.calls,4)
        self.resume();self.no_http();self.assertEqual(self.ctx.calls,0)

    def test_safety_is_not_retried_and_does_not_discard_completed_body(self):
        self.resolve(wire.reply('SAFETY'))
        self.assertEqual(self.ctx.checkpoints[self.key]['status'],'unresolved')
        self.assertEqual(self.flow.bodies[8],self.body)
        self.no_http();self.assertEqual(self.ctx.calls,2)

    def test_deleted_ledger_cannot_reset_already_paid_request(self):
        self.resolve(wire.reply(result=fixtures.verdict(self.candidate)))
        self.ctx.checkpoints.pop(self.key);self.no_http(error=True)
        self.assertEqual(self.ctx.calls,2)

    def test_source_tampering_cannot_replay_committed_overlay(self):
        self.resolve(wire.reply(result=fixtures.verdict(self.candidate)))
        self.flow.sources[7]['ending']+='另一个场景。';self.no_http(error=True)
        self.assertEqual(self.ctx.calls,2)

    def test_reserved_unknown_call_is_not_resent(self):
        with patch.object(self.flow,'_ask_native',side_effect=RuntimeError('synthetic crash after reserve')):
            with self.assertRaises(RuntimeError):runtime.resolve_continuity(self.flow)
        self.assertEqual(self.ctx.checkpoints[self.key]['requests'][0]['status'],'reserved')
        self.no_http(error=True);self.assertEqual(self.ctx.calls,1)


if __name__=='__main__':unittest.main()
