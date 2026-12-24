"""Only proven empty owned network failures retain transient cause in summaries."""
from copy import deepcopy
from types import SimpleNamespace
import threading
import unittest

from desktop_agent_workflow import DesktopWorkflow
from run_store import RunnerError


MESSAGE = '直接独审总阶段达到时间预算'
SESSION = 'desktop-read-64-retry-1'


def saved_session():
    return {'executionId': 'a' * 32, 'status': 'failed', 'quiescent': True,
        'errorCode': 'TURN_TIMEOUT', 'httpRequests': 1, 'result': None,
        'request': 'PRIVATE_REQUEST_NOT_FOR_PUBLIC_OUTPUT',
        'responseDiagnostics': {'profile': 'direct-response-metadata-v1',
            'failureClassification': 'native_non_http_failure',
            'transportExceptionType': 'RemoteDisconnected', 'bytesRead': 0,
            'completedEvents': 0, 'completedResponseParsed': False, 'nativeSTOPObserved': False,
            'rawProviderBody': 'PRIVATE_PROVIDER_NOT_FOR_PUBLIC_OUTPUT'}}


def flow(state=None):
    target = SimpleNamespace(kind='original', lock=threading.RLock(), repairs=[{'type': 'source', 'episode': 64,
        'session': SESSION, 'errorCode': 'TURN_TIMEOUT', 'error': MESSAGE}],
        expected=[64, 65], body_records={}, errors=[])
    target.ctx = SimpleNamespace(execution_id='a' * 32,
        session=lambda name: deepcopy(saved_session() if state is None else state))
    return target


def failure(target, *, phase='read', error=None):
    return DesktopWorkflow.pipeline_failure(target, 64, phase, error or RunnerError('TURN_TIMEOUT', MESSAGE, 504))


class PipelineDiagnosticTests(unittest.TestCase):
    def test_owned_final_read_timeout_carries_only_fixed_network_proof(self):
        detail = failure(flow())
        self.assertEqual(detail['message'], 'TURN_TIMEOUT: ' + MESSAGE + '；RemoteDisconnected（0响应）')
        self.assertEqual(detail['transportFailure'], {
            'profile': 'owned-empty-transport-failure-v1', 'errorCode': 'TURN_TIMEOUT',
            'transportExceptionType': 'RemoteDisconnected', 'bytesRead': 0,
            'sameExecution': True, 'quiescent': True})
        self.assertNotIn('PRIVATE_', str(detail))
        self.assertNotIn(SESSION, str(detail))

    def test_partial_success_policy_foreign_or_nonquiet_sessions_never_gain_retry_evidence(self):
        changes = [{'executionId': 'b' * 32}, {'status': 'completed'}, {'quiescent': False},
            {'errorCode': 'CALL_BUDGET_EXHAUSTED'}, {'httpRequests': 0}, {'httpRequests': True},
            {'result': {'partial': True}}, {'responseDiagnostics': None}]
        diagnostic_changes = [{'bytesRead': 1}, {'bytesRead': False}, {'bytesRead': None},
            {'completedEvents': 1}, {'completedResponseParsed': True}, {'nativeSTOPObserved': True},
            {'transportExceptionType': 'HTTPError'}, {'transportExceptionType': 'RunCancelled'},
            {'transportExceptionType': 'OSError'}, {'transportExceptionType': 'URLError'},
            {'failureClassification': 'invalid_native_protocol'}, {'httpStatus': 401},
            {'nativeBlockReason': 'SAFETY'}, {'nativeFinishReason': 'MAX_TOKENS'}]
        for change in changes:
            with self.subTest(change=change):
                state = saved_session(); state.update(change)
                self.assertNotIn('transportFailure', failure(flow(state)))
        for change in diagnostic_changes:
            with self.subTest(diagnostic=change):
                state = saved_session(); state['responseDiagnostics'].update(change)
                self.assertNotIn('transportFailure', failure(flow(state)))

    def test_missing_old_or_other_episode_repair_cannot_explain_new_budget_failure(self):
        for repairs in ([], [{'type': 'source', 'episode': 63, 'session': SESSION, 'errorCode': 'TURN_TIMEOUT'}],
                [{'type': 'source', 'episode': 64, 'session': 'desktop-read-63',
                    'errorCode': 'TURN_TIMEOUT', 'error': MESSAGE}],
                [{'type': 'source', 'episode': 64, 'session': SESSION,
                    'errorCode': 'TURN_TIMEOUT', 'error': 'earlier different failure'}]):
            target = flow(); target.repairs = repairs
            self.assertNotIn('transportFailure', failure(target))
        target = flow()
        target.repairs.append({'type': 'source', 'episode': 64, 'session': 'desktop-read-64-rebuild-1',
            'errorCode': 'DESKTOP_SOURCE_VALIDATION', 'error': 'wrong clock'})
        self.assertNotIn('transportFailure', failure(target))
        self.assertNotIn('transportFailure', failure(flow(), error=RunnerError('CALL_BUDGET_EXHAUSTED', MESSAGE, 422)))

    def test_writer_uses_actual_exception_session_and_same_empty_network_proof(self):
        error = RunnerError('TURN_TIMEOUT', MESSAGE, 504)
        error.native_writer_session = 'gemini-write-64-' + 'e' * 12
        self.assertIn('transportFailure', failure(flow(), phase='write', error=error))
        error.native_writer_session = 'gemini-write-65-' + 'e' * 12
        self.assertNotIn('transportFailure', failure(flow(), phase='write', error=error))
        self.assertNotIn('transportFailure', failure(flow(), phase='write'))

    def test_mixed_quality_budget_and_identity_failures_block_entire_aggregate(self):
        target = flow()
        detail = failure(target)
        transport = {'episode': 64, 'phase': 'read', 'error': detail['message'],
            'errorCode': detail['code'], 'transportFailure': detail['transportFailure']}
        for code, message in [('DESKTOP_SOURCE_VALIDATION', '来源字段不合格'),
                ('TURN_TIMEOUT', '模型阶段预算耗尽'), ('DESKTOP_IDENTITY_UNRESOLVED', '人物证据不足')]:
            with self.subTest(code=code):
                target.errors = [transport, {'episode': 65, 'phase': 'read', 'errorCode': code, 'error': message}]
                aggregate = DesktopWorkflow.pipeline_incomplete_message(target)
                self.assertTrue(aggregate.startswith('自动恢复未授权：存在非通信或未证实的失败；'))
                self.assertIn(message, aggregate)
        target.errors = [transport]
        self.assertTrue(DesktopWorkflow.pipeline_incomplete_message(target).startswith('自动恢复未授权'))
        target.body_records[65] = {'episode': 65}
        self.assertFalse(DesktopWorkflow.pipeline_incomplete_message(target).startswith('自动恢复未授权'))


    def test_unproven_pre_post_timeout_is_blocked_alone_and_with_quality_failure(self):
        for message in ('原生视频POST前阶段已到期', '独审阶段已到期，禁止新增POST'):
            for mixed in (False, True):
                with self.subTest(message=message, mixed=mixed):
                    state = saved_session()
                    state.update(httpRequests=0, responseDiagnostics={})
                    target = flow(state)
                    target.repairs[-1]['error'] = message
                    diagnostic = failure(target, error=RunnerError('TURN_TIMEOUT', message, 504))
                    self.assertNotIn('transportFailure', diagnostic)
                    target.errors = [{'episode': 64, 'phase': 'read',
                        'errorCode': diagnostic['code'], 'error': diagnostic['message']}]
                    if mixed:
                        target.errors.append({'episode': 65, 'phase': 'read',
                            'errorCode': 'DESKTOP_SOURCE_VALIDATION', 'error': '来源字段不合格'})
                    else:
                        target.body_records[65] = {'episode': 65}
                    self.assertTrue(DesktopWorkflow.pipeline_incomplete_message(target)
                        .startswith('自动恢复未授权：存在非通信或未证实的失败；'))

    def test_no_proven_failure_missing_error_and_replacement_keep_explicit_boundary(self):
        target = flow()
        self.assertTrue(DesktopWorkflow.pipeline_incomplete_message(target).startswith('自动恢复未授权'))
        target.errors = [{'episode': 64, 'phase': 'read',
            'errorCode': 'DESKTOP_SOURCE_VALIDATION', 'error': '来源字段不合格'}]
        self.assertTrue(DesktopWorkflow.pipeline_incomplete_message(target).startswith('自动恢复未授权'))
        target.kind = 'replacement'
        self.assertFalse(DesktopWorkflow.pipeline_incomplete_message(target).startswith('自动恢复未授权'))


if __name__ == '__main__':
    unittest.main()
