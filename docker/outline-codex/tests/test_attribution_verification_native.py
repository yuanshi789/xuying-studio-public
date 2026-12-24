"""Synthetic native transport and loopback HTTP; no paid model or plot answers."""
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

HERE = Path(__file__).resolve().parent
RUNTIME = Path(os.environ.get('OUTLINE_IDENTITY_RUNTIME', str(HERE.parent / 'candidate')))
os.environ['OUTLINE_IDENTITY_RUNTIME'] = os.environ['OUTLINE_GEMINI_WRITER_RUNTIME'] = str(RUNTIME)
sys.path[:0] = [str(RUNTIME), str(HERE),
    str(HERE.parents[1] / 'identity-scene-recovery-release-v4/independent-tests')]
import test_semantic_completion_native as fixture
import test_attribution_attachment_transport as transport_fixture
import test_attribution_gateway_contract as gateway_fixture
import desktop_attribution_verification as pure
import desktop_attribution_verification_runtime as runtime
import desktop_semantic_recovery_runtime as completion
import desktop_name_assertion_proof as proof
import validation as v
from run_store import RunnerError


class PauseBeforeVerification(Exception):
    pass


class VerificationNative(unittest.TestCase):
    def setUp(self):
        self.f = fixture.SemanticCompletionNative('test_relation_correction_and_three_fields_restore')
        self.f.setUp()
        self.addCleanup(self.f.tearDown)
        self.f.relation = True
        self.prompts = []
        self.revise = False

        def respond(raw, material):
            if material.get('verificationProtocol') != pure.PROTOCOL:
                return
            self.prompts.append(deepcopy(material))
            if self.revise:
                for row in raw['edits']:
                    row['after'] = row['after'].replace('说明此事', '解释缘由')
            else:
                raw['edits'] = []
            for row in raw['decisions']:
                row['reason'] = '独立核对后确认原映射，保留原证明'
            for row in raw['attributionCorrections']:
                row['reason'] = '独立核对后确认原关系，保留原证明'
        self.f.mutate = respond

    def paused(self):
        with patch.object(runtime, 'recover', side_effect=PauseBeforeVerification), self.assertRaises(PauseBeforeVerification):
            self.f.resolve()
        plan = self.f.plan()
        old = deepcopy(plan['adaptiveNameEvidence']['attributionCompletion'])
        self.assertNotIn(pure.KEY, plan['adaptiveNameEvidence'])
        return old

    def resume(self):
        # The reused base fixture supports one predecessor only. Preserve its
        # actual in-memory stores so this regression can traverse two resumes.
        previous = self.f.h.ctx
        old_id, old_store = previous.run_id, previous.store
        self.f.h.resume()
        current = self.f.h.ctx
        if current.run_id == old_id:
            current.run_id, current.execution_id = 'd' * 32, 'f' * 32
        store = current.store
        get, request, checkpoint = store.get, store.request, store.load_checkpoint
        store.get = lambda run: get(run) if run in {current.run_id, old_id} else old_store.get(run)
        store.request = lambda run: request(run) if run in {current.run_id, old_id} else old_store.request(run)
        store.load_checkpoint = lambda run, key: checkpoint(run, key) if run in {current.run_id, old_id} else old_store.load_checkpoint(run, key)

    def test_old_completed_proposal_gets_one_check_then_commit_and_zero_http_resume(self):
        old = self.paused()
        self.resume()
        self.f.resolve()
        plan = self.f.plan()
        self.assertEqual(plan['status'], 'committed')
        self.assertEqual(plan['adaptiveNameEvidence']['attributionCompletion'], old)
        self.assertEqual(len(self.prompts), 1)
        self.assertEqual(self.f.calls.count('semantic'), 2)
        self.assertEqual(len(plan['adaptiveNameEvidence'][pure.KEY]['1']['requests']), 1)
        self.assertTrue(all('说明此事' in self.f.h.flow.bodies[1][key] for key in ('summary', 'synopsis', 'content')))
        self.assertEqual(self.f.h.flow.bodies[1]['notes'], self.f.h.base['notes'])
        self.assertEqual(self.f.h.flow.repairs[-1]['attributionVerificationHttpRequests'], 1)
        ledger = deepcopy(plan['adaptiveNameEvidence'][pure.KEY])
        self.f.h.no_http()
        self.resume()
        self.f.h.no_http()
        self.assertEqual(self.f.h.ctx.calls, 0)
        self.assertEqual(self.f.plan()['adaptiveNameEvidence'][pure.KEY], ledger)

    def test_one_response_repairs_only_proposed_edits_and_capsule_restores(self):
        self.revise = True
        self.f.resolve()
        self.assertTrue(all('解释缘由' in self.f.h.flow.bodies[1][key] for key in ('summary', 'synopsis', 'content')))
        receipt = self.f.h.flow.body_records[1]
        self.assertIn(pure.KEY, receipt['derivation']['adaptiveEvidence']['extension'])
        self.assertTrue(self.f.h.flow.restore_session_valid(self.f.h.flow.sessions[receipt['session']],
            receipt, self.f.h.flow.bodies[1], self.f.h.ctx.run_id))
        self.f.h.resume()
        self.f.h.no_http()
        self.assertEqual(self.f.h.ctx.calls, 0)

    def test_unknown_verification_is_never_resent_same_or_cross_run(self):
        ask = self.f.h.flow._ask_native
        def crash(scope, prompt, *args, **kwargs):
            if '"verificationProtocol":"' + pure.PROTOCOL + '"' in prompt:
                raise PauseBeforeVerification()
            return ask(scope, prompt, *args, **kwargs)
        with patch.object(self.f.h.flow, '_ask_native', side_effect=crash), self.assertRaises(PauseBeforeVerification):
            self.f.resolve()
        rows = self.f.plan()['adaptiveNameEvidence'][pure.KEY]['1']['requests']
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['status'], 'reserved')
        self.f.h.no_http(fails=True)
        self.f.h.resume()
        self.f.h.no_http(fails=True)
        self.assertEqual(self.f.h.ctx.calls, 0)

    def test_completed_response_before_marker_is_recovered_without_second_request(self):
        ask = self.f.h.flow._ask_native
        def crash(scope, prompt, *args, **kwargs):
            result = ask(scope, prompt, *args, **kwargs)
            if '"verificationProtocol":"' + pure.PROTOCOL + '"' in prompt:
                raise PauseBeforeVerification()
            return result
        with patch.object(self.f.h.flow, '_ask_native', side_effect=crash), self.assertRaises(PauseBeforeVerification):
            self.f.resolve()
        self.assertEqual(len(self.prompts), 1)
        self.f.resolve()
        self.assertEqual(len(self.prompts), 1)
        self.assertEqual(self.f.plan()['status'], 'committed')
        self.f.h.resume()
        self.f.h.no_http()

    def test_deleted_ledger_or_forged_completion_marker_cannot_commit(self):
        self.f.resolve()
        capsule = deepcopy(self.f.h.flow.body_records[1])
        capsule['derivation']['adaptiveEvidence']['extension'].pop(pure.KEY)
        self.assertFalse(self.f.h.flow.restore_session_valid(self.f.h.flow.sessions[capsule['session']],
            capsule, self.f.h.flow.bodies[1], self.f.h.ctx.run_id))
        self.f.plan()['adaptiveNameEvidence'].pop(pure.KEY)
        self.f.h.no_http(fails=True)

    def resolve_with_verification_failure(self):
        delegate, owner = self.f.opener(), self
        self.verification_payloads = []
        class FailOnce:
            def open(self, request, timeout):
                payload = json.loads(request.data)
                text = '\n'.join(part.get('text', '') for part in payload['contents'][0]['parts'])
                if '"verificationProtocol":"' + pure.PROTOCOL + '"' in text:
                    owner.verification_payloads.append(deepcopy(payload))
                    if len(owner.verification_payloads) == 1:
                        owner.f.h.ctx.clients[-1]._record_body_sent()
                        owner.f.h.f.requests.append(payload)
                        raise HTTPError(request.full_url, 503, 'synthetic transient failure',
                            {'Content-Type': 'application/json'}, io.BytesIO(b'{}'))
                return delegate.open(request, timeout)
        with patch('urllib.request.build_opener', return_value=FailOnce()):
            fixture.runtime.resolve_name_assertions(self.f.h.flow)

    def test_one_known_transport_failure_retries_same_request_only_in_remaining_slot(self):
        self.resolve_with_verification_failure()
        ledger = self.f.plan()['adaptiveNameEvidence'][pure.KEY]['1']
        self.assertEqual([row['status'] for row in ledger['requests']], ['failed', 'completed'])
        self.assertEqual(len(self.verification_payloads), 2)
        self.assertEqual(self.verification_payloads[0], self.verification_payloads[1])
        self.assertEqual(self.f.plan()['status'], 'committed')
        self.f.h.resume()
        self.f.h.no_http()
        self.assertEqual(self.f.h.ctx.calls, 0)

    def test_old_two_slots_leave_one_failed_verification_and_no_fourth_call(self):
        self.f.failures = 1
        with self.assertRaises(RunnerError):
            self.resolve_with_verification_failure()
        extension = self.f.plan()['adaptiveNameEvidence']
        self.assertEqual(len(extension['attributionCompletion']['1']['requests']), 2)
        self.assertEqual(len(extension[pure.KEY]['1']['requests']), 1)
        self.assertEqual(len(self.verification_payloads), 1)
        self.f.h.no_http(fails=True)
        self.f.h.resume()
        self.f.h.no_http(fails=True)
        self.assertEqual(self.f.h.ctx.calls, 0)

    def test_verification_schema_crosses_actual_native_and_loopback_gateway_29_and_48_images(self):
        self.paused()
        plan = self.f.plan()
        extension = plan['adaptiveNameEvidence']
        parent = extension['attributionCompletion']['1']['requests'][-1]
        parent, raw, outcome = completion.proposal(self.f.h.flow, plan, extension, parent['group'])
        intent = runtime.intent(parent, raw, outcome)
        network = gateway_fixture.GatewayAttributionHTTP('test_real_r10_29_and_max_48_reach_upstream_once_with_all_bytes')
        network.setUp()
        self.addCleanup(network.tearDown)
        transport = transport_fixture.AttributionAttachmentTransport('test_actual_entry_accepts_25_29_30_and_48_bound_images_once_each')
        transport.setUp()
        self.addCleanup(transport.doCleanups)
        for count in (29, 48):
            with self.subTest(count=count):
                material, paths = transport.material(count)
                request = {**deepcopy(intent), 'frames': material['frames']}
                prompt, schema = pure.request(request)
                self.assertEqual(schema, completion.pure.schema(request))
                response = deepcopy(raw)
                with patch('urllib.request.build_opener', return_value=transport.f.opener(transport_fixture.fixture.reply(result=response))):
                    _, session = transport.flow._ask_native(proof.scope(request), prompt, schema,
                        video=transport.f.video, images=paths)
                saved = transport.ctx.session(session)
                self.assertEqual(saved['inputImages'], count)
                self.assertEqual(saved['httpRequests'], 1)
                payload = transport.f.requests[-1]
                code, result = network.post(payload)
                self.assertEqual(code, 200)
                self.assertTrue(result['syntheticUpstream'])
                self.assertEqual(network.sent[-1], payload)
        self.assertEqual(len(network.sent), 2)


if __name__ == '__main__':
    unittest.main()
