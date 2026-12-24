from pathlib import Path
import json
import sys
import tempfile
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run_store import RunnerError, RunStore
from server import RunManager, make_server
from test_store import request


def eventually(predicate, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = predicate()
        if result: return result
        time.sleep(.01)
    raise AssertionError('condition did not become true')


class FakeClient:
    instances = []
    def __init__(self, context):
        self.context = context; self.closed = False
        self.instances.append(self)
    def start(self): pass
    def cancel(self): self.closed = True; return True
    def close(self): self.closed = True; return True


class RunnerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name); self.source = self.root / 'source'; self.source.mkdir()
        self.request = request(self.source)
        FakeClient.instances = []
        self.managers = []
        self.addCleanup(self.cleanup_managers)

    def cleanup_managers(self):
        for manager in self.managers: manager.shutdown()

    def manager(self, workflow):
        manager = RunManager(self.root / 'runs', self.source, workflow, FakeClient)
        self.managers.append(manager)
        return manager

    def waiting(self, context, client):
        context.checkpoint('saved', {'phase': 'episodes'})
        while True:
            context.require_active(); time.sleep(.01)

    def test_idempotent_create_and_takeover_do_not_duplicate_model_work(self):
        manager = self.manager(self.waiting)
        state, created = manager.create(self.request); run = state['runId']
        eventually(lambda: len(FakeClient.instances) == 1)
        for _ in range(3): self.assertFalse(manager.create(self.request)[1])
        self.assertEqual(len(FakeClient.instances), 1)
        manager.attach(run, {'workerToken': 'worker2', 'previousWorkerToken': 'worker1'})
        with self.assertRaises(RunnerError): manager.stop(run, {'workerToken': 'worker1'})
        manager.stop(run, {'workerToken': 'worker2'})
        finished = eventually(lambda: (value if (value := manager.store.get(run))['quiescent'] else None))
        self.assertEqual(finished['status'], 'stopped'); self.assertIsNone(finished['result'])
        self.assertTrue(FakeClient.instances[0].closed)
        self.assertEqual(manager.store.load_checkpoint(run, 'saved'), {'phase': 'episodes'})
        with self.assertRaises(RunnerError): manager.attach(run, {'workerToken': 'worker2', 'resume': True})

    def test_shutdown_is_recoverable_and_requires_explicit_resume(self):
        manager = self.manager(self.waiting)
        state, _ = manager.create(self.request); run = state['runId']
        eventually(lambda: manager.store.load_checkpoint(run, 'saved'))
        manager.shutdown()
        self.assertEqual(manager.store.get(run)['status'], 'recoverable')
        def resume(context, client):
            self.assertEqual(context.load_checkpoint('saved'), {'phase': 'episodes'})
            return {'status': 'completed', 'result': {'episodes': [1]}, 'receipt': {'checked': True}}
        restarted = self.manager(resume)
        self.assertEqual(len(FakeClient.instances), 1)
        restarted.attach(run, {'workerToken': 'worker2', 'previousWorkerToken': 'worker1', 'resume': True})
        completed = eventually(lambda: (value if (value := restarted.store.get(run))['status'] == 'completed' else None))
        self.assertTrue(completed['quiescent']); self.assertEqual(len(FakeClient.instances), 2)
        self.assertEqual(completed['workerToken'], 'worker2')

    def test_crash_recovery_keeps_stopped_jobs_stopped_and_does_not_start_models(self):
        store = RunStore(self.root / 'runs')
        state, _ = store.create(self.request); run = state['runId']
        store.update(run, lambda value: value.update(status='running', executionId='dead', sessions={'writer': {'threadId': 'thread1'}}))
        restarted = self.manager(self.waiting)
        self.assertEqual(restarted.store.get(run)['status'], 'recoverable')
        self.assertEqual(restarted.store.get(run)['sessions']['writer']['threadId'], 'thread1')
        restarted.stop(run, {'workerToken': 'worker1'})
        again = self.manager(self.waiting)
        self.assertEqual(again.store.get(run)['status'], 'stopped')
        self.assertEqual(FakeClient.instances, [])

    def test_late_success_after_stop_never_publishes(self):
        entered = threading.Event(); release = threading.Event()
        def workflow(context, client):
            entered.set(); release.wait(3)
            return {'status': 'completed', 'result': {'shouldNotPublish': True}}
        manager = self.manager(workflow)
        state, _ = manager.create(self.request); run = state['runId']
        self.assertTrue(entered.wait(2))
        manager.stop(run, {'workerToken': 'worker1'}); release.set()
        stopped = eventually(lambda: (value if (value := manager.store.get(run))['quiescent'] else None))
        self.assertEqual(stopped['status'], 'stopped'); self.assertIsNone(stopped['result'])

    def test_stop_before_post_tombstone_cannot_launch(self):
        manager = self.manager(self.waiting)
        state = manager.stop_by_input(self.request)
        same, created = manager.create(self.request)
        self.assertFalse(created); self.assertEqual(same['runId'], state['runId'])
        self.assertEqual(same['status'], 'stopped'); self.assertEqual(FakeClient.instances, [])

    def test_runtime_change_blocks_resume_without_touching_saved_session(self):
        manager = self.manager(self.waiting)
        state, _ = manager.create(self.request); run = state['runId']
        eventually(lambda: manager.store.load_checkpoint(run, 'saved'))
        manager.shutdown()
        manager.store.runtime_identity['runtimeFingerprint'] = 'f' * 64
        with self.assertRaises(RunnerError) as changed:
            manager.attach(run, {'workerToken': 'worker2', 'previousWorkerToken': 'worker1', 'resume': True})
        self.assertEqual(changed.exception.code, 'RUNTIME_CHANGED')
        self.assertEqual(manager.store.get(run)['workerToken'], 'worker1')
        self.assertEqual(manager.store.load_checkpoint(run, 'saved'), {'phase': 'episodes'})

    def test_budget_exhaustion_preserves_preview_and_requires_review(self):
        def exhausted(context, client):
            context.update('分集已完成', preview={'episodes': [1]})
            raise RunnerError('CALL_BUDGET_EXHAUSTED', '模型调用预算用完')
        manager = self.manager(exhausted)
        state, _ = manager.create(self.request)
        final = eventually(lambda: (value if (value := manager.store.get(state['runId']))['quiescent'] else None))
        self.assertEqual(final['status'], 'needs_review'); self.assertIsNone(final['result'])
        self.assertEqual(final['preview'], {'episodes': [1]})

    def test_quiescence_waits_for_all_owned_tools(self):
        entered = threading.Event(); allow_cleanup = threading.Event()
        class SlowToolClient(FakeClient):
            def close(self):
                entered.set()
                return allow_cleanup.is_set()
        manager = self.manager(lambda context, client: {'status': 'completed', 'result': {'episodes': [1]}})
        manager.client_factory = SlowToolClient
        state, _ = manager.create(self.request); run = state['runId']
        self.assertTrue(entered.wait(2))
        eventually(lambda: manager.store.get(run)['status'] == 'stopping')
        manager.stop(run, {'workerToken': 'worker1'})
        self.assertFalse(manager.store.get(run)['quiescent'])
        self.assertIn(run, manager._controls)
        allow_cleanup.set()
        final = eventually(lambda: (value if (value := manager.store.get(run))['quiescent'] else None))
        self.assertEqual(final['status'], 'stopped'); self.assertIsNone(final['result'])

    def test_authenticated_http_contract_and_owner_conflict(self):
        manager = self.manager(self.waiting)
        server = make_server(manager, 'test-token', ('127.0.0.1', 0))
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        base = f'http://127.0.0.1:{server.server_port}'
        with self.assertRaises(HTTPError) as unauthorized: urlopen(base + '/health')
        self.assertEqual(unauthorized.exception.code, 401)
        def call(path, body=None):
            req = Request(base + path, data=None if body is None else json.dumps(body).encode(),
                          headers={'Authorization': 'Bearer test-token', 'Content-Type': 'application/json'})
            with urlopen(req) as response: return response.status, json.load(response)
        self.assertEqual(call('/health'), (200, {'status': 'ok'}))
        code, state = call('/v1/runs', self.request)
        self.assertEqual(code, 201)
        self.assertEqual(call('/v1/runs', self.request)[0], 200)
        code, stopped = call('/v1/runs/stop-by-input', self.request)
        self.assertEqual(code, 202); self.assertEqual(stopped['runId'], state['runId'])
        with self.assertRaises(HTTPError) as stale:
            call(f'/v1/runs/{state["runId"]}/stop', {'workerToken': 'old-owner'})
        self.assertEqual(stale.exception.code, 409)


if __name__ == '__main__': unittest.main()
