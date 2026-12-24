"""Crash-window integration with native HTTP parsing and immutable receipts.

HTTP uses synthetic envelopes. Receipt creation, hashes, session validation,
ledger replay and span application use the actual candidate implementation.
"""
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
RUNTIME = Path(os.environ.get('OUTLINE_IDENTITY_RUNTIME') or HERE.parent)
os.environ['OUTLINE_GEMINI_WRITER_RUNTIME'] = str(RUNTIME)
os.environ['OUTLINE_IDENTITY_RUNTIME'] = str(RUNTIME)
sys.path.insert(0, str(RUNTIME))
LOCAL_TESTS = next((parent / 'docker/outline-codex/tests' for parent in HERE.parents
    if (parent / 'docker/outline-codex/tests').is_dir()), None)
if LOCAL_TESTS is not None:
    sys.path.insert(1, str(LOCAL_TESTS))
import test_identity_safe_continuity_runtime as continuity_fixture
import test_identity_correction_runtime as correction_fixture
import test_identity_evidence_runtime as evidence_fixture
import desktop_identity_safe_continuity_runtime as continuity
import desktop_identity_correction_runtime as correction
import desktop_identity_evidence_runtime as evidence
import validation as v
from run_store import RunnerError, RunCancelled


def before_tag(ctx, key, *, scope=None):
    original = ctx.save_session
    def interrupted(name, value):
        if key in value and (scope is None or name.startswith('gemini-' + scope + '-')):
            raise RunCancelled()
        return original(name, value)
    return patch.object(ctx, 'save_session', side_effect=interrupted)


class ContinuityReservationTests(unittest.TestCase):
    def setUp(self):
        self.h = continuity_fixture.SafeContinuityRuntimeTests(
            'test_success_is_real_text_only_and_replays_after_ancestor_resume')
        self.h.setUp()

    def tearDown(self):
        self.h.tearDown()

    def interrupt(self, *, legacy=False):
        h = self.h
        with before_tag(h.ctx, 'identityContinuity'), self.assertRaises(RunCancelled):
            h.resolve(continuity_fixture.wire.reply(result=continuity_fixture.fixtures.verdict(h.candidate)))
        ledger = h.ctx.checkpoints[h.key]
        self.assertEqual(ledger['requests'][0]['status'], 'reserved')
        name = ledger['requests'][0]['session']
        self.assertEqual(h.ctx.sessions[name]['status'], 'completed')
        self.assertNotIn('identityContinuity', h.ctx.sessions[name])
        if legacy:
            ledger['requests'][0].pop('session')
        return name, deepcopy(h.ctx.sessions)

    def test_completed_reserved_call_reconciles_after_resume_with_zero_new_http(self):
        h = self.h
        name, sources = self.interrupt()
        original_slot = deepcopy(h.ctx.checkpoints[h.key]['requests'][0])
        old_run = h.ctx.run_id
        h.resume()
        h.no_http()
        ledger = h.ctx.checkpoints[h.key]
        self.assertEqual(ledger['status'], 'committed')
        self.assertEqual(h.ctx.calls, 0)
        self.assertEqual(len(ledger['requests']), 1)
        self.assertEqual(ledger['requests'][0]['reservationRecovery']['reservation'], original_slot)
        self.assertEqual(h.ctx.store.get(old_run)['sessions'], sources)
        self.assertEqual(h.flow.body_records[8]['originalRunId'], old_run)
        self.assertEqual(h.flow.body_records[8]['reusedFromRunId'], old_run)
        self.assertEqual(h.flow.body_records[8]['session'], name)
        h.no_http()
        self.assertEqual(h.ctx.calls, 0)

    def test_legacy_slot_without_session_recovers_only_unique_exact_receipt(self):
        h = self.h
        _, original = self.interrupt(legacy=True)
        h.ctx.checkpoints = json.loads(json.dumps(h.ctx.checkpoints, ensure_ascii=False, sort_keys=True))
        h.no_http()
        self.assertEqual(h.ctx.checkpoints[h.key]['status'], 'committed')
        self.assertEqual(h.ctx.sessions, original)
        self.assertEqual(h.ctx.calls, 2)  # original safe body + original continuity

    def test_ambiguous_legacy_receipts_do_not_choose_or_resend(self):
        h = self.h
        name, _ = self.interrupt(legacy=True)
        h.ctx.sessions['gemini-identity-safe-continuity-8-' + 'f' * 12] = deepcopy(h.ctx.sessions[name])
        before = deepcopy(h.ctx.checkpoints)
        h.no_http(error=True)
        self.assertEqual(h.ctx.checkpoints, before)
        self.assertEqual(h.ctx.calls, 2)

    def test_cancelled_running_incomplete_or_wrong_bindings_never_reconcile(self):
        h = self.h
        name, sources = self.interrupt()
        changes = [('quiescent', False), ('status', 'cancelled'), ('status', 'running'),
            ('result', None), ('httpRequestBodySent', False), ('executionId', '9' * 32),
            ('identityContinuity', {'wrong': True})]
        for field, value in changes:
            h.ctx.sessions = deepcopy(sources)
            h.ctx.sessions[name][field] = value
            before = deepcopy(h.ctx.checkpoints)
            with self.subTest(field=field, value=value):
                h.no_http(error=True)
                self.assertEqual(h.ctx.checkpoints, before)
                self.assertEqual(h.ctx.calls, 2)
        for field, value in [('model', 'wrong-model'), ('schemaSHA256', '0' * 64),
                ('promptSHA256', '0' * 64), ('resultSHA256', '0' * 64), ('finishReason', 'SAFETY')]:
            h.ctx.sessions = deepcopy(sources)
            h.ctx.sessions[name]['nativeTextReceipt'][field] = value
            with self.subTest(receiptField=field):
                h.no_http(error=True)
                self.assertEqual(h.ctx.calls, 2)

    def test_stop_stays_stopped_and_does_not_commit_recovered_result(self):
        h = self.h
        self.interrupt()
        before = deepcopy(h.ctx.checkpoints)
        with patch.object(h.flow, 'active', side_effect=RunCancelled()), self.assertRaises(RunCancelled):
            h.no_http()
        self.assertEqual(h.ctx.checkpoints, before)
        self.assertEqual(h.ctx.calls, 2)

    def test_recovery_metadata_tamper_rejected_on_next_replay(self):
        h = self.h
        self.interrupt()
        h.no_http()
        h.ctx.checkpoints[h.key]['requests'][0]['reservationRecovery']['sourceSessionSha256'] = '0' * 64
        h.no_http(error=True)
        self.assertEqual(h.ctx.calls, 2)


class CorrectionReservationTests(unittest.TestCase):
    def setUp(self):
        self.h = correction_fixture.CorrectionRuntimeTests(
            'test_full_target_video_plus_original_images_only_exact_spans_change')
        self.h.setUp()

    def tearDown(self):
        self.h.tearDown()

    def test_full_video_completed_before_tag_recovers_through_empty_parent(self):
        h = self.h
        with before_tag(h.context, 'identityCorrection'), self.assertRaises(RunCancelled):
            h.resolve(h.decision())
        saved = deepcopy(h.context.checkpoints[h.key])
        self.assertEqual(saved['attempts'][0]['status'], 'reserved')
        archives = h.resume_through_empty_run()
        h.no_http()
        restored = h.context.checkpoints[h.key]
        self.assertEqual(restored['status'], 'committed')
        self.assertEqual(restored['requestsUsed'], 1)
        self.assertEqual(h.context.calls, 0)
        self.assertEqual(restored['attempts'][0]['reservationRecovery']['reservation'], saved['attempts'][0])
        self.assertEqual(h.flow.body_records[7]['reusedFromRunId'], 'd' * 32)
        self.assertEqual(h.flow.bodies[7]['notes'], h.base[7]['notes'])
        h.no_http()
        self.assertEqual(h.context.calls, 0)

    def test_completed_before_tag_with_missing_ledger_never_resends(self):
        h = self.h
        with before_tag(h.context, 'identityCorrection'), self.assertRaises(RunCancelled):
            h.resolve(h.decision())
        h.context.checkpoints.pop(h.key)
        original = deepcopy(h.context.checkpoints)
        with patch.object(h.flow, '_ask_native', side_effect=AssertionError('forbidden repeat')):
            h.no_http('DESKTOP_IDENTITY_CORRECTION_INVALID')
        self.assertEqual(h.context.checkpoints, original)
        self.assertEqual(h.context.calls, 1)

    def test_missing_ledger_in_ancestor_does_not_reset_paid_allowance(self):
        h = self.h
        with before_tag(h.context, 'identityCorrection'), self.assertRaises(RunCancelled):
            h.resolve(h.decision())
        h.context.checkpoints.pop(h.key)
        h.resume_through_empty_run()
        original = deepcopy(h.context.checkpoints)
        with patch.object(h.flow, '_ask_native', side_effect=AssertionError('forbidden repeat')):
            h.no_http('DESKTOP_IDENTITY_CORRECTION_INVALID')
        self.assertEqual(h.context.checkpoints, original)
        self.assertEqual(h.context.calls, 0)

    def test_untagged_full_video_observation_binds_target_and_ignores_text_images(self):
        h = self.h
        with before_tag(h.context, 'identityCorrection'), self.assertRaises(RunCancelled):
            h.resolve(h.decision())
        name = h.context.checkpoints[h.key]['attempts'][0]['session']
        state = deepcopy(h.context.sessions[name])
        self.assertEqual(correction._untagged_video_target(h.flow, name, state), 7)
        for field, value in [('inputVideos', 0), ('transport', 'gemini-native-text')]:
            changed = {**state, field: value}
            self.assertIsNone(correction._untagged_video_target(h.flow, name, changed))
        self.assertIsNone(correction._untagged_video_target(h.flow,
            'gemini-identity-evidence-revision-7-' + 'a' * 12, state))
        state['nativeVideoReceipt']['videoSHA256'] = '0' * 64
        with self.assertRaises(RunnerError) as error:
            correction._untagged_video_target(h.flow, name, state)
        self.assertEqual(error.exception.code, 'DESKTOP_IDENTITY_CORRECTION_INVALID')


class EvidenceReservationTests(unittest.TestCase):
    def setUp(self):
        self.h = evidence_fixture.IdentityEvidenceRuntimeTests(
            'test_single_image_request_is_blind_and_success_replays_without_http')
        self.h.setUp()

    def tearDown(self):
        self.h.tearDown()

    def test_single_image_completed_before_tag_recovers_without_another_http(self):
        h = self.h
        with before_tag(h.ctx, 'identityEvidence'), self.assertRaises(RunCancelled):
            h.ensure(evidence_fixture.reply(result=h.text(h.card, ['林小雨'])))
        sources = deepcopy(h.ctx.sessions)
        slot = deepcopy(h.ctx.checkpoints[h.key]['requests'][0])
        proof = h.no_http()
        self.assertEqual(h.ctx.calls, 2)
        self.assertEqual(h.ctx.sessions, sources)
        self.assertEqual(len(proof['nameEvidenceReview']['checks']), 1)
        self.assertEqual(h.ctx.checkpoints[h.key]['requests'][0]['reservationRecovery']['reservation'], slot)
        h.no_http()
        self.assertEqual(h.ctx.calls, 2)

    def test_revision_completed_before_tag_recovers_without_reinterpreting_decision(self):
        h = self.h
        with before_tag(h.ctx, 'identityEvidence', scope='identity-evidence-revision-7'), self.assertRaises(RunCancelled):
            h.ensure(evidence_fixture.reply(result=h.text(h.card, [])),
                evidence_fixture.reply(result=h.text(h.neighbor, ['林小雨'])),
                evidence_fixture.reply(result=h.revision()))
        sources = deepcopy(h.ctx.sessions)
        slot = deepcopy(h.ctx.checkpoints[h.key]['requests'][-1])
        proof = h.no_http()
        self.assertEqual(h.ctx.calls, 4)
        self.assertEqual(h.ctx.sessions, sources)
        self.assertEqual(proof['decision'], h.revision()['decisions'][0])
        self.assertEqual(h.ctx.checkpoints[h.key]['requests'][-1]['reservationRecovery']['reservation'], slot)
        self.assertEqual(sum(row['kind'] == 'revision' for row in h.ctx.checkpoints[h.key]['requests']), 1)
        h.no_http()
        self.assertEqual(h.ctx.calls, 4)


if __name__ == '__main__':
    unittest.main()
