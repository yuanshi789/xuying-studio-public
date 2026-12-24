"""Bounded cross-run clock recovery using real native receipt generation."""
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
RUNTIME = Path(os.environ.get('OUTLINE_IDENTITY_RUNTIME') or HERE.parent / 'candidate')
TESTS = HERE
sys.path[:0] = [str(RUNTIME), str(TESTS)]
os.environ['OUTLINE_IDENTITY_RUNTIME'] = str(RUNTIME)
os.environ['OUTLINE_GEMINI_WRITER_RUNTIME'] = str(RUNTIME)
import test_source_time_recovery as fixture
import desktop_source_clock_recovery as recovery
import desktop_source_clock as clock
import native_gemini_video_transport as transport
import gemini_desktop_workflow as workflow
import validation as v
from run_store import RunnerError, RunCancelled


class ClockRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.h = fixture.SourceTimeRecoveryTests('test_scope_failure_fresh_rebuild_is_bounded')
        self.h.setUp()
        self.archives = {}
        self.sequence = 0
        self.bind_store()
        self.h.ctx.request['inputFingerprint'] = v.digest(self.h.ctx.request['input'])
        self.h.flow = workflow.GeminiDesktopWorkflow(self.h.ctx)
        self.h.flow.videos = {1: self.h.video}
        self.key = 'desktop-source-clock-recovery-1'

    def tearDown(self):
        self.h.tearDown()

    def bind_store(self):
        ctx = self.h.ctx
        def current():
            return {'runId': ctx.run_id, 'jobId': ctx.request['jobId'], 'inputFingerprint': ctx.request['inputFingerprint'],
                'runtimeFingerprint': ctx.runtime_identity['runtimeFingerprint'], 'executionId': ctx.execution_id,
                'status': 'running', 'quiescent': False, 'sessions': deepcopy(ctx.sessions)}
        ctx.store = SimpleNamespace(get=lambda run: current() if run == ctx.run_id else deepcopy(self.archives[run]['state']),
            request=lambda run: deepcopy(ctx.request) if run == ctx.run_id else deepcopy(self.archives[run]['request']),
            require_job_not_deleted=lambda job: None,
            load_checkpoint=lambda run, key: ctx.load_checkpoint(key) if run == ctx.run_id
                else deepcopy(self.archives[run]['checkpoints'].get(key)))

    def legacy(self):
        h = self.h
        changed = deepcopy(h.good)
        changed['ending'] = 'synthetic scope violation'
        original = transport.NativeGeminiVideoClient.ask
        def legacy_ask(client, *args, **kwargs):
            kwargs.pop('source_clock', None)
            return original(client, *args, source_clock=False, **kwargs)
        with patch.object(transport.NativeGeminiVideoClient, 'ask', legacy_ask), self.assertRaises(RunnerError):
            h.run_responses(h.bad, changed, h.bad)
        self.assertEqual(h.ctx.calls, 3)
        self.assertEqual(h.state()['phase'], 'failed')
        self.assertTrue(h.state()['rebuildUsed'])
        return deepcopy(h.ctx.sessions)

    def resume(self):
        h = self.h
        prior = h.ctx
        self.archives[prior.run_id] = {'state': {**prior.store.get(prior.run_id), 'status': 'stopped', 'quiescent': True},
            'request': deepcopy(prior.request), 'checkpoints': deepcopy(prior.checkpoints)}
        self.sequence += 1
        ctx = fixture._Context(h.root)
        ctx.run_id = f'{self.sequence:032x}'
        ctx.execution_id = f'{self.sequence+20:032x}'
        ctx.runtime_identity = {'runtimeFingerprint': 'e' * 64}
        ctx.request = deepcopy(prior.request)
        ctx.request['input'].update(resumeFromRunId=prior.run_id,
            previousInputFingerprint=prior.request['inputFingerprint'])
        ctx.request['inputFingerprint'] = v.digest(ctx.request['input'])
        ctx.draft_source_run_id = prior.run_id
        h.ctx = ctx
        self.bind_store()
        h.flow = workflow.GeminiDesktopWorkflow(ctx)
        h.flow.videos = {1: h.video}
        for client in prior.control.snapshot_clients():
            if callable(getattr(client, 'close', None)):client.close()

    def wire(self, value):
        result = deepcopy(value)
        for group in ('scenes', 'uncertainties'):
            for row in result[group]:
                for key in ('start', 'end'):
                    row[key+'Clock'] = clock.duration_clock(row.pop(key))
        return result

    def no_http(self, error=None):
        with patch('urllib.request.build_opener', side_effect=AssertionError('No additional HTTP allowed')):
            if error:
                with self.assertRaises(RunnerError) as caught:self.h.flow.observe(1)
                self.assertEqual(caught.exception.code, error)
            else:
                return self.h.flow.observe(1)

    def test_three_historical_calls_preserved_through_empty_parent_and_new_clock_success(self):
        original = self.legacy()
        prior = self.h.ctx.run_id
        duration = round(sum(s['durationSeconds'] for s in original.values()), 3)
        self.resume(); self.resume()
        value = self.h.run_responses(self.wire(self.h.good))
        self.assertEqual(value, self.h.good)
        ledger = self.h.ctx.checkpoints[self.key]
        self.assertEqual(ledger['history']['httpRequests'], 3)
        self.assertEqual(ledger['history']['durationSeconds'], duration)
        self.assertEqual(ledger['requestsUsed'], 1)
        self.assertEqual(ledger['totals']['newHttpRequests'], 1)
        self.assertEqual(self.archives[prior]['state']['sessions'], original)
        self.no_http()
        self.assertEqual(self.h.ctx.calls, 1)

    def test_first_clock_time_failure_then_stop_resume_uses_second_and_final_slot(self):
        self.legacy(); self.resume()
        ctx = self.h.ctx
        original = ctx.checkpoint
        def stop_ready(key, value):
            original(key, value)
            if key == self.key and value.get('phase') == 'ready' and value.get('requestsUsed') == 1:
                ctx.cancel_event.set()
        with patch.object(ctx, 'checkpoint', stop_ready), self.assertRaises(RunCancelled):
            self.h.run_responses(self.wire(self.h.bad))
        first = ctx.run_id
        self.assertEqual(ctx.calls, 1)
        self.resume()
        self.assertEqual(self.h.run_responses(self.wire(self.h.good)), self.h.good)
        saved = self.h.ctx.checkpoints[self.key]
        self.assertEqual(saved['requestsUsed'], 2)
        self.assertEqual(saved['requests'][0]['runId'], first)
        self.assertEqual(saved['totals']['historicalHttpRequests'], 3)
        self.assertEqual(saved['totals']['newHttpRequests'], 2)
        self.assertEqual(self.h.ctx.calls, 1)

    def test_completed_native_before_ledger_commit_recovers_with_zero_new_http(self):
        self.legacy(); self.resume()
        ctx = self.h.ctx
        original = ctx.checkpoint
        def stop_completed(key, value):
            if key == self.key and value.get('phase') == 'completed':raise RunCancelled()
            original(key, value)
        with patch.object(ctx, 'checkpoint', stop_completed), self.assertRaises(RunCancelled):
            self.h.run_responses(self.wire(self.h.good))
        self.assertEqual(ctx.checkpoints[self.key]['requests'][0]['status'], 'reserved')
        self.assertEqual(ctx.calls, 1)
        prior = ctx.run_id
        self.resume()
        self.assertEqual(self.no_http(), self.h.good)
        self.assertEqual(self.h.ctx.calls, 0)
        saved = self.h.ctx.checkpoints[self.h.flow._source_request(1)[1]]
        self.assertEqual(saved['receipt']['originalRunId'], prior)

    def test_unknown_reserved_slot_is_not_sent_after_resume(self):
        self.legacy(); self.resume()
        ctx = self.h.ctx
        original = ctx.checkpoint
        def stop_reserved(key, value):
            original(key, value)
            if key == self.key and value.get('phase') == 'inflight':ctx.cancel_event.set()
        with patch.object(ctx, 'checkpoint', stop_reserved), self.assertRaises(RunCancelled):
            self.h.run_responses()
        self.assertEqual(ctx.calls, 0)
        self.resume()
        self.no_http('DESKTOP_SOURCE_CLOCK_RECOVERY_EXHAUSTED')
        saved = self.h.ctx.checkpoints[self.key]
        self.assertEqual(saved['requestsUsed'], 1)
        self.assertEqual(saved['totals']['unknownRequestCount'], 1)
        self.assertEqual(self.h.ctx.calls, 0)

    def test_two_new_time_failures_are_terminal_across_another_run(self):
        self.legacy(); self.resume()
        with self.assertRaises(RunnerError):self.h.run_responses(self.wire(self.h.bad), self.wire(self.h.bad))
        self.assertEqual(self.h.ctx.calls, 2)
        self.resume()
        self.no_http('DESKTOP_SOURCE_CLOCK_RECOVERY_EXHAUSTED')
        self.assertEqual(self.h.ctx.calls, 0)

    def test_clock_failure_of_other_kind_does_not_fallthrough_or_retry(self):
        self.legacy(); self.resume()
        wrong = self.wire(self.h.good);wrong['episode']=2
        with self.assertRaises(RunnerError):self.h.run_responses(wrong)
        self.assertEqual(self.h.ctx.calls, 1)
        self.resume()
        self.no_http('DESKTOP_SOURCE_CLOCK_RECOVERY_EXHAUSTED')
        self.assertEqual(self.h.ctx.calls, 0)

    def test_missing_clock_ledger_after_paid_call_cannot_create_new_window(self):
        self.legacy(); self.resume()
        self.h.run_responses(self.wire(self.h.good))
        self.h.ctx.checkpoints.pop(self.key)
        self.h.ctx.checkpoints.pop(self.h.flow._source_request(1)[1])
        self.resume()
        self.no_http('DESKTOP_SOURCE_CLOCK_RECOVERY_INVALID')
        self.assertNotIn(self.key, self.h.ctx.checkpoints)

    def test_corrupted_legacy_time_ledger_is_not_accepted(self):
        self.legacy()
        self.h.state()['correctionsUsed'] = 0
        self.resume()
        self.no_http('DESKTOP_SOURCE_CLOCK_RECOVERY_INVALID')

    def test_active_predecessor_blocks_before_model(self):
        self.legacy(); old=self.h.ctx.run_id;self.resume()
        self.archives[old]['state'].update(status='running',quiescent=False)
        self.no_http('RPC_NOT_QUIESCENT')

    def test_source_or_model_change_cannot_claim_prior_failure(self):
        self.legacy();self.resume()
        source_key = self.h.flow._source_request(1)[1]
        self.h.ctx.request['nativeSourceModel']='other-model'
        with self.assertRaises(RunnerError), patch('urllib.request.build_opener',side_effect=AssertionError('No model')):
            recovery.recover(self.h.flow,1,source_key,lambda *args:None)

    def test_stop_before_entry_does_not_write_new_ledger(self):
        self.legacy();self.resume();self.h.ctx.cancel_event.set()
        with self.assertRaises(RunCancelled):self.no_http()
        self.assertNotIn(self.key,self.h.ctx.checkpoints)

    def test_provider_content_refusal_is_terminal_without_additional_read(self):
        self.legacy(); self.resume()
        with patch('urllib.request.build_opener',return_value=self.h.opener(self.wire(self.h.good),'SAFETY')):
            with self.assertRaises(RunnerError):self.h.flow.observe(1)
        self.assertEqual(self.h.ctx.calls,1)
        saved=self.h.ctx.checkpoints[self.key]
        self.assertEqual(saved['phase'],'terminal')
        self.assertEqual(saved['totals']['newHttpRequests'],1)
        self.resume(); self.no_http('DESKTOP_SOURCE_CLOCK_RECOVERY_EXHAUSTED')
        self.assertEqual(self.h.ctx.calls,0)

    def test_provider_transport_failure_does_not_enter_second_clock_slot(self):
        self.legacy(); self.resume()
        class BrokenOpener:
            def open(self,*args,**kwargs):raise TimeoutError('synthetic closed transport failure')
        with patch('urllib.request.build_opener',return_value=BrokenOpener()):
            with self.assertRaises(RunnerError):self.h.flow.observe(1)
        self.assertEqual(self.h.ctx.calls,1)
        self.assertEqual(self.h.ctx.checkpoints[self.key]['requestsUsed'],1)
        self.resume(); self.no_http('DESKTOP_SOURCE_CLOCK_RECOVERY_EXHAUSTED')
        self.assertEqual(self.h.ctx.calls,0)

    def test_second_slot_cannot_change_plot_and_cannot_trigger_fresh_rebuild(self):
        self.legacy(); self.resume()
        changed=deepcopy(self.h.good);changed['ending']='unauthorized synthetic plot change'
        with self.assertRaises(RunnerError) as caught:
            self.h.run_responses(self.wire(self.h.bad),self.wire(changed))
        self.assertEqual(caught.exception.code,'DESKTOP_SOURCE_TIME_SCOPE')
        self.assertEqual(self.h.ctx.calls,2)
        self.assertNotIn(self.h.flow._source_request(1)[1],self.h.ctx.checkpoints)
        self.assertEqual(self.h.ctx.checkpoints[self.key]['phase'],'terminal')
        self.resume(); self.no_http('DESKTOP_SOURCE_CLOCK_RECOVERY_EXHAUSTED')

    def test_resigned_reset_budget_cannot_hide_already_paid_sessions(self):
        self.legacy(); self.resume(); self.h.run_responses(self.wire(self.h.good))
        saved=self.h.ctx.checkpoints[self.key]
        saved.update(phase='ready',requestsUsed=0,requests=[])
        saved.pop('sha256');saved['sha256']=v.digest(saved)
        self.h.ctx.checkpoints.pop(self.h.flow._source_request(1)[1])
        self.resume();self.no_http('DESKTOP_SOURCE_CLOCK_RECOVERY_INVALID')

    def test_duplicate_slots_cannot_expand_or_hide_budget(self):
        self.legacy(); self.resume(); self.h.run_responses(self.wire(self.h.good))
        saved=self.h.ctx.checkpoints[self.key]
        saved['requests'].append(deepcopy(saved['requests'][0]));saved['requestsUsed']=2
        saved.pop('sha256');saved['sha256']=v.digest(saved)
        self.h.ctx.checkpoints.pop(self.h.flow._source_request(1)[1])
        self.resume();self.no_http('DESKTOP_SOURCE_CLOCK_RECOVERY_INVALID')

    def test_resigned_success_with_tampered_adapter_cannot_be_accepted_or_resent(self):
        self.legacy(); self.resume(); self.h.run_responses(self.wire(self.h.good))
        saved=self.h.ctx.checkpoints[self.key]
        session=self.h.ctx.sessions[saved['requests'][0]['session']]
        session['nativeVideoReceipt']['nativeOutputAdapter']['conversions'][0]['seconds']=1234
        saved['requests'][0]['sessionSha256']=v.digest(session)
        saved.pop('sha256');saved['sha256']=v.digest(saved)
        self.h.ctx.checkpoints.pop(self.h.flow._source_request(1)[1])
        self.resume()
        with patch('urllib.request.build_opener',side_effect=AssertionError('Tamper cannot trigger HTTP')):
            with self.assertRaises((ValueError,RunnerError)):self.h.flow.observe(1)
        self.assertEqual(self.h.ctx.calls,0)

    def test_resigned_repair_candidate_must_match_first_actual_failed_receipt(self):
        self.legacy();self.resume()
        ctx=self.h.ctx;original=ctx.checkpoint
        def stop_ready(key,value):
            original(key,value)
            if key==self.key and value.get('phase')=='ready' and value.get('requestsUsed')==1:
                ctx.cancel_event.set()
        with patch.object(ctx,'checkpoint',stop_ready),self.assertRaises(RunCancelled):
            self.h.run_responses(self.wire(self.h.bad))
        saved=ctx.checkpoints[self.key]
        saved['candidate']['ending']='tampered repair base'
        saved.pop('sha256');saved['sha256']=v.digest(saved)
        self.resume();self.no_http('DESKTOP_SOURCE_CLOCK_RECOVERY_INVALID')
        self.assertEqual(self.h.ctx.calls,0)


if __name__ == '__main__':unittest.main()
