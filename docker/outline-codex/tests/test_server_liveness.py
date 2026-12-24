"""Exercise server liveness against the real RunStore.
No model/network/media calls and no production data are used.
"""
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import server
from run_store import RunnerError


def wait_for(test, seconds=4):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = test()
        if value:
            return value
        time.sleep(.01)
    raise AssertionError('condition did not settle')


class Client:
    def __init__(self, context=None):
        self.context = context
        self.cancelled = threading.Event()
        self.quiet = True
    def start(self): pass
    def close(self): return self.quiet
    def cancel(self): self.cancelled.set(); return self.quiet


class Liveness(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.source = root / 'source'
        self.source.mkdir()
        self.manager = server.RunManager(root / 'runs', self.source,
            lambda ctx, client: {'status': 'completed', 'result': {'episodes': [1]}}, Client)
        self.addCleanup(self.manager.shutdown)
        self.guard = patch.object(server, 'require_current_original', lambda value: None)
        self.guard.start(); self.addCleanup(self.guard.stop)
        self.request = {'jobId': 'testjob', 'revision': 0, 'inputFingerprint': 'a' * 64,
            'workerToken': 'worker1', 'kind': 'original', 'title': '测试',
            'budgetSeconds': 3600, 'maxModelCalls': 120, 'input': {}}
        state, _ = self.manager.store.create(self.request)
        self.run = state['runId']
        self.controls = []

    def launch(self, workflow):
        self.manager.workflow = workflow
        self.manager._launch(self.run)
        control = self.manager._controls[self.run]
        self.controls.append(control)
        return control

    def fake_dead(self):
        control = server.Control()
        control.execution_id = 'execution1'
        control.deadline = time.monotonic() + 3600
        control.thread = threading.Thread(target=lambda: None)
        control.thread.start(); control.thread.join()
        self.manager.store.update(self.run, lambda row: row.update(
            status='running', executionId=control.execution_id, processes={}))
        self.manager._controls[self.run] = control
        return control

    def final(self):
        value = self.manager.store.get(self.run)
        return value if value.get('quiescent') is True else None

    def test_long_failure_keeps_details_and_bounds_progress(self):
        message = '未完成的集数已保存具体错误：' + 'HTTP 502；' * 200
        def failure(context, client): raise RunnerError('DESKTOP_BODY_INCOMPLETE', message)
        self.launch(failure)
        final = wait_for(self.final)
        self.assertEqual(final['status'], 'failed')
        self.assertEqual(final['progress'], message[:500])
        self.assertEqual(final['issues'][0]['message'], message)

    def test_transient_cleanup_storage_error_reaps_original_outcome(self):
        original = self.manager.store.get
        broken = {'count': 0}
        def get(run_id, **kw):
            control = self.manager._controls.get(run_id)
            if control and control.pending_final is not None and broken['count'] == 0:
                broken['count'] += 1
                raise OSError('temporary read failure with secret-like content')
            return original(run_id, **kw)
        with patch.object(self.manager.store, 'get', side_effect=get):
            control = self.launch(lambda ctx, client: {'status': 'completed', 'result': {'episodes': [1]}})
            wait_for(lambda: self.run not in self.manager._controls)
        self.assertEqual(original(self.run)['status'], 'completed')
        self.assertEqual(control.cleanup_error_count, 1)

    def test_persistent_corruption_is_bounded_visible_and_not_quiet(self):
        original = self.manager.store.get
        def get(run_id, **kw):
            control = self.manager._controls.get(run_id)
            if control and control.pending_final is not None:
                raise UnicodeDecodeError('utf-8', b'\x9b', 0, 1, 'invalid start byte')
            return original(run_id, **kw)
        with patch.object(self.manager.store, 'get', side_effect=get):
            control = self.launch(lambda ctx, client: {'status': 'completed', 'result': {'episodes': [1]}})
            wait_for(lambda: control.cleanup_blocked)
            wait_for(lambda: control.reaper is None or not control.reaper.is_alive())
            self.manager._inspect_liveness()
            with self.assertRaises(RunnerError) as caught:
                self.manager.attach(self.run, {'workerToken': 'worker1', 'previousWorkerToken': 'worker1', 'response': 'control'})
            self.assertEqual(caught.exception.code, 'RUN_FINALIZATION_BLOCKED')
        self.assertEqual(control.cleanup_error_count, 3)
        self.assertFalse(original(self.run)['quiescent'])
        record = json.loads((self.manager.store.directory(self.run) / 'cleanup-failure.json').read_text())
        self.assertEqual(record['errorType'], 'UnicodeDecodeError')
        self.assertTrue(record['blocked'])
        self.assertNotIn('worker1', json.dumps(record))
        self.assertNotIn('secret', json.dumps(record))

    def test_dead_thread_only_reaps_and_never_starts_new_work(self):
        control = self.fake_dead()
        with patch.object(self.manager, '_launch') as launch:
            self.manager._inspect_liveness()
            final = wait_for(self.final)
            launch.assert_not_called()
        self.assertEqual(final['status'], 'failed')
        self.assertEqual(final['issues'][0]['code'], 'RUN_EXECUTION_LOST')
        self.assertIsNone(control.pending_final)

    def test_stale_progress_with_live_thread_does_not_trigger_cleanup(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def workflow(context, client):
            entered.set(); release.wait(3)
            return {'status': 'completed', 'result': {'episodes': [1]}}
        control = self.launch(workflow)
        self.assertTrue(entered.wait(1))
        self.manager.store.update(self.run, lambda row: row.update(updatedAt='2000-01-01T00:00:00Z'))
        self.manager._inspect_liveness()
        self.assertFalse(control.cancel_event.is_set())
        self.assertIsNone(control.reaper)
        release.set(); wait_for(self.final)

    def budget_work(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def workflow(context, client):
            entered.set(); release.wait(3)
            return {'status': 'completed', 'result': {'mustNotPublish': True}}
        control = self.launch(workflow)
        self.assertTrue(entered.wait(1))
        control.deadline = time.monotonic() - 1
        self.manager._inspect_liveness()
        wait_for(lambda: control.client.cancelled.is_set())
        self.assertTrue(control.thread.is_alive())
        self.assertFalse(self.manager.store.get(self.run)['quiescent'])
        return control, release

    def test_deadline_cancels_then_waits_for_thread_and_preserves_budget_failure(self):
        control, release = self.budget_work()
        release.set()
        final = wait_for(self.final)
        self.assertEqual(final['status'], 'needs_review')
        self.assertEqual(final['issues'][0]['code'], 'BUDGET_EXHAUSTED')
        self.assertIsNone(final['result'])
        self.assertNotIn(self.run, self.manager._controls)

    def test_cancel_none_is_not_mistaken_for_non_quiet(self):
        control = self.fake_dead()
        class CancelWithoutResult(Client):
            def cancel(self): self.cancelled.set()
        client = CancelWithoutResult(); control.add_client(client)
        control.budget_expired = True
        self.assertTrue(self.manager._cleanup_attempt(self.run, control, 'execution1', None))
        self.assertTrue(client.cancelled.is_set())
        self.assertEqual(self.final()['issues'][0]['code'], 'BUDGET_EXHAUSTED')

    def test_liveness_fault_is_isolated_from_other_runs_and_bounded(self):
        control = self.fake_dead()
        bad = server.Control()
        bad.execution_id = 'broken-execution'
        class BrokenThread:
            def is_alive(self): raise RuntimeError('private diagnostic must not escape')
        bad.thread = BrokenThread()
        bad_id = '1' * 32
        self.manager._controls = {bad_id: bad, self.run: control}
        try:
            self.manager._inspect_liveness()
            wait_for(self.final)
            for _ in range(5): self.manager._inspect_liveness()
            self.assertEqual(bad.liveness_error_count, 3)
            diagnostic = json.loads((self.manager.store.directory(bad_id) / 'liveness-failure.json').read_text())
            self.assertEqual(diagnostic['errorType'], 'RuntimeError')
            self.assertNotIn('private diagnostic', json.dumps(diagnostic))
        finally:
            self.manager._controls.pop(bad_id, None)

    def test_stop_wins_over_budget_terminal(self):
        control, release = self.budget_work()
        self.manager.stop(self.run, {'workerToken': 'worker1', 'response': 'control'})
        release.set()
        final = wait_for(self.final)
        self.assertEqual(final['status'], 'stopped')
        self.assertTrue(final['stopRequested'])
        self.assertIsNone(final['result'])

    def test_non_quiet_client_cannot_finish_and_stop_reaps_dead_control(self):
        control = self.fake_dead()
        client = Client(); client.quiet = False; control.add_client(client)
        self.manager.stop(self.run, {'workerToken': 'worker1', 'response': 'control'})
        wait_for(lambda: control.reaper is not None)
        time.sleep(.6)
        self.assertFalse(self.manager.store.get(self.run)['quiescent'])
        client.quiet = True
        final = wait_for(self.final)
        self.assertEqual(final['status'], 'stopped')

    def test_stale_control_cannot_mutate_successor(self):
        control = self.fake_dead()
        successor = server.Control()
        self.manager._controls[self.run] = successor
        try:
            with patch.object(self.manager.store, 'update') as update:
                self.assertTrue(self.manager._cleanup_attempt(self.run, control, 'execution1', None))
                update.assert_not_called()
        finally:
            self.manager._controls.pop(self.run, None)

    def test_one_broken_client_does_not_skip_other_owned_cleanup(self):
        control = self.fake_dead()
        class BrokenClient(Client):
            def close(self): raise OSError('cleanup failed')
        client = Client()
        control.add_client(BrokenClient()); control.add_client(client)
        self.assertFalse(self.manager._cleanup_attempt(self.run, control, 'execution1', None))
        self.assertTrue(client.cancelled.is_set())
        self.assertFalse(self.manager.store.get(self.run)['quiescent'])

    def test_changed_execution_cannot_be_marked_quiet(self):
        control = self.fake_dead()
        self.manager.store.update(self.run, lambda row: row.update(executionId='new-execution',
            processes={'foreign': {'pid': 456, 'identity': {'startTime': 'foreign'}}}))
        with patch.object(server, 'terminate_persisted_processes') as terminate, \
                patch.object(self.manager, '_dense_source_quiet') as dense:
            self.assertFalse(self.manager._cleanup_attempt(self.run, control, 'execution1', None))
            terminate.assert_not_called()
            dense.assert_not_called()
        self.assertFalse(self.manager.store.get(self.run)['quiescent'])
        self.assertEqual(self.manager.store.get(self.run)['executionId'], 'new-execution')

    def test_changed_process_ownership_cannot_be_marked_quiet(self):
        control = self.fake_dead()
        old = self.manager.store.get(self.run)
        self.manager.store.update(self.run, lambda row: row.update(processes={'late': {'pid': 123}}))
        with self.assertRaises(RunnerError) as caught:
            self.manager._finish(self.run, control, 'execution1', {'status': 'failed'}, True, old)
        self.assertEqual(caught.exception.code, 'PROCESS_OWNERSHIP_CHANGED')
        self.assertFalse(self.manager.store.get(self.run)['quiescent'])

    def test_repeated_stop_does_not_unblock_unchanged_storage(self):
        control = self.fake_dead()
        control.cleanup_blocked = True; control.cleanup_error_count = 3
        control.cleanup_failure_signature = self.manager.store._state_signature(
            self.manager.store.directory(self.run) / 'state.json')
        self.manager.stop(self.run, {'workerToken': 'worker1', 'response': 'control'})
        self.assertTrue(control.cleanup_blocked)
        self.assertIsNone(control.reaper)
        self.manager.store.update(self.run, lambda row: row.update(progress='持久状态已严格修复'))
        self.manager.stop(self.run, {'workerToken': 'worker1', 'response': 'control'})
        final = wait_for(self.final)
        self.assertEqual(final['status'], 'stopped')
        self.assertFalse(control.cleanup_blocked)


if __name__ == '__main__': unittest.main(verbosity=2)
