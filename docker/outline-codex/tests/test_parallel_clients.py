"""Concurrent real fake-RPC processes exercise scope, budgets and stop ownership."""
from concurrent.futures import ThreadPoolExecutor
from copy import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import codex_rpc
import media_tools as media
from codex_rpc import CodexClient
from run_store import RunCancelled, RunnerError
from server import Control, RunManager, WorkflowContext
from test_rpc import Context
from test_runner import eventually
from test_store import request


RPC_SCRIPT = r'''
import json, os, pathlib, sys, time
sys.path.insert(0, RUNNER_DIRECTORY)
import media_tools as media
scope = os.environ['OUTLINE_MEDIA_SCOPE']
root = pathlib.Path.cwd()
def send(value): print(json.dumps(value), flush=True)
for line in sys.stdin:
    message = json.loads(line)
    method, number = message['method'], message.get('id')
    if method == 'initialized': continue
    if method == 'initialize': answer = {}
    elif method == 'thread/start': answer = {'thread': {'id': scope + '-thread'}}
    elif method == 'thread/resume': answer = {'thread': {'id': message['params']['threadId'], 'turns': []}}
    elif method == 'turn/start':
        tid = message['params']['threadId']; turn = scope + '-turn'
        send({'id': number, 'result': {'turn': {'id': turn}}})
        (root / ('entered-' + scope)).write_text('running')
        send({'method': 'fixture/entered', 'params': {'scope': scope}})
        while not (root / ('release-' + scope)).exists(): time.sleep(.01)
        limit = json.loads(media.frame_budget_path(root).read_text())['limit']
        # Existing evidence is shared, while each caller's allowance is separate.
        shared = root / 'shared-frame.jpg'
        with media._frame_budget_slot(root, shared):
            if not shared.exists(): shared.write_bytes(b'existing evidence')
        for index in range(limit):
            frame = root / (scope + '-' + str(index) + '.jpg')
            with media._frame_budget_slot(root, frame): frame.write_bytes(b'new evidence')
        blocked = False
        try:
            with media._frame_budget_slot(root, root / (scope + '-extra.jpg')): pass
        except ValueError: blocked = True
        answer = {'scope': scope, 'limit': limit, 'blocked': blocked,
                  'used': json.loads(media.frame_budget_path(root).read_text())['used']}
        send({'method': 'turn/completed', 'params': {'threadId': tid,
              'turn': {'id': turn, 'status': 'completed', 'items': [
                  {'type': 'agentMessage', 'text': json.dumps(answer)}]}}})
        continue
    else: answer = {}
    send({'id': number, 'result': answer})
'''


class ParallelClientTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.script = self.root / 'fake_rpc.py'
        self.script.write_text(RPC_SCRIPT.replace('RUNNER_DIRECTORY', repr(str(Path(media.__file__).parent))))
        self.command = [sys.executable, '-u', str(self.script)]
        self.context = Context(self.root)
        self.clients = []
        self.addCleanup(self.close_clients)
        (self.root / 'shared-frame.jpg').write_bytes(b'existing evidence')

    def close_clients(self):
        for client in self.clients:
            client.close()

    def client(self, scope='primary', context=None):
        context = copy(context or self.context)
        context.client_scope = scope
        client = CodexClient(context, self.command, {'PATH': os.environ['PATH']})
        self.clients.append(client)
        client.start(start_media_broker=scope == 'primary')
        return client

    def test_real_parallel_turns_have_independent_budgets_and_reuse_shared_evidence(self):
        clients = [self.client(scope) for scope in ('primary', 'review-1', 'review-2')]
        pool = ThreadPoolExecutor(max_workers=3)
        self.addCleanup(lambda: pool.shutdown(wait=True, cancel_futures=True))
        futures = [pool.submit(client.ask, 'fixture', session=client.scope, timeout_seconds=8, frame_limit=limit)
                   for client, limit in zip(clients, (2, 1, 3))]
        eventually(lambda: all((self.root / ('entered-' + client.scope)).exists() for client in clients))
        self.assertTrue(all(not future.done() for future in futures))
        self.assertEqual(3, len({client.rpc.process.pid for client in clients}))
        (self.root / 'release-primary').touch()
        self.assertEqual(2, futures[0].result(timeout=3)['used'])
        media.clear_frame_budget(self.root)
        self.assertFalse(media.frame_budget_path(self.root, 'primary').exists())
        self.assertTrue(media.frame_budget_path(self.root, 'review-1').exists())
        self.assertTrue(media.frame_budget_path(self.root, 'review-2').exists())
        for client in clients[1:]: (self.root / ('release-' + client.scope)).touch()
        answers = [future.result(timeout=3) for future in futures]
        self.assertEqual([2, 1, 3], [answer['used'] for answer in answers])
        self.assertTrue(all(answer['blocked'] for answer in answers))
        self.assertEqual([2, 1, 3], [client.last_frame_usage for client in clients])
        self.assertEqual(b'existing evidence', (self.root / 'shared-frame.jpg').read_bytes())
        self.assertTrue(all(not media.frame_budget_path(self.root, client.scope).exists() for client in clients))

    def test_homes_and_shell_scopes_are_isolated_without_authentication_in_tools(self):
        token = self.root / 'gateway-token'; token.write_text('gateway-secret')
        configs, homes = [], []
        with patch.dict(os.environ, {'GATEWAY_AUTH_TOKEN_FILE': str(token),
                                    'CODEX_GATEWAY_URL': 'http://gateway:8094'}):
            for scope in ('primary', 'review-1', 'review-2'):
                context = copy(self.context); context.client_scope = scope
                client = CodexClient(context, self.command)
                self.clients.append(client)
                homes.append(client.rpc.env['CODEX_HOME'])
                config = (Path(homes[-1]) / 'config.toml').read_text()
                configs.append(config)
                self.assertIn(f'OUTLINE_MEDIA_SCOPE = "{scope}"', config)
                self.assertNotIn('gateway-secret', config)
                shell_config = config.split('[shell_environment_policy.set]', 1)[1]
                self.assertNotIn('TOKEN', shell_config)
                self.assertNotIn('CODEX_HOME', shell_config)
        self.assertEqual(3, len(set(homes)))
        self.assertEqual(str(self.root / '.codex-home'), homes[0])

    def test_review_restart_never_starts_a_second_media_broker(self):
        self.context.request['kind'] = 'original'
        primary, reviewer = self.client(), self.client('review-1')
        self.assertIsNotNone(primary._broker_thread)
        self.assertIsNone(reviewer._broker_thread)
        with self.assertRaises(RunnerError) as error:
            reviewer.ask('stall', session='review', timeout_seconds=.05)
        self.assertEqual('TURN_TIMEOUT', error.exception.code)
        old_home, old_scope = reviewer.rpc.env.get('CODEX_HOME'), reviewer.scope
        reviewer.restart_after_timeout('review')
        self.assertIsNone(reviewer._broker_thread)
        self.assertTrue(primary._broker_thread.is_alive())
        self.assertEqual(old_home, reviewer.rpc.env.get('CODEX_HOME'))
        self.assertEqual(old_scope, reviewer.rpc.env['OUTLINE_MEDIA_SCOPE'])

    def test_reassigned_review_session_never_resumes_a_thread_from_another_home(self):
        primary, reviewer = self.client(), self.client('review-1')
        (self.root / 'release-primary').touch()
        (self.root / 'release-review-1').touch()
        primary.ask('first review', session='shared-label', frame_limit=0)
        self.assertEqual('primary-thread', self.context.session('shared-label')['threadId'])
        reviewer.ask('new independent review', session='shared-label', frame_limit=0)
        saved = self.context.session('shared-label')
        self.assertEqual('review-1-thread', saved['threadId'])
        self.assertEqual('review-1', saved['clientScope'])

    def test_cancel_review_clients_fences_late_start_and_registration(self):
        source = self.root / 'source'; source.mkdir()
        manager = RunManager(self.root / 'runs', source, client_factory=lambda ctx: CodexClient(ctx, self.command, {'PATH': os.environ['PATH']}))
        state, _ = manager.store.create(request(source))
        state = manager.store.update(state['runId'], lambda value: value.update(status='running', executionId='owner'))
        control = Control(); manager._controls[state['runId']] = control
        context = WorkflowContext(manager, state, control)
        reviewer = context.create_client(scope='review-before-stop')
        self.clients.append(reviewer)
        with self.assertRaises(RunnerError) as duplicate:
            context.create_client(scope='review-before-stop')
        self.assertEqual('CLIENT_SCOPE_IN_USE', duplicate.exception.code)
        self.assertTrue(context.cancel_review_clients())
        self.assertFalse(context.cancel_event.is_set())
        with self.assertRaises(RunCancelled): reviewer.start()
        with self.assertRaises(RunCancelled): context.create_client(scope='review-after-stop')
        self.assertEqual(1, len(control.snapshot_clients()))

    def test_scope_marker_absence_is_not_an_unlimited_model_budget(self):
        with patch.dict(os.environ, {'OUTLINE_MEDIA_SCOPE': 'review-1'}):
            with self.assertRaisesRegex(ValueError, '有效的抽帧预算'):
                with media._frame_budget_slot(self.root, self.root / 'missing.jpg'): pass
            with self.assertRaisesRegex(ValueError, '有效的抽帧预算'):
                with media._sequence_budget(self.root, [self.root / 'missing.jpg'], lambda: None): pass
            with media._frame_budget_slot(self.root, self.root / 'shared-frame.jpg') as claimed:
                self.assertFalse(claimed)

    def test_shared_broker_failure_is_visible_to_review_clients(self):
        source = self.root / 'source'; source.mkdir()
        manager = RunManager(self.root / 'runs', source, client_factory=lambda ctx: CodexClient(ctx, self.command, {'PATH': os.environ['PATH']}))
        state, _ = manager.store.create(request(source))
        state = manager.store.update(state['runId'], lambda value: value.update(status='running', executionId='owner'))
        control = Control(); manager._controls[state['runId']] = control
        context = WorkflowContext(manager, state, control)
        primary = manager.client_factory(context)
        reviewer = context.create_client(scope='review-1')
        self.clients.extend([primary, reviewer]); control.client = primary
        primary._broker_error = RunnerError('MEDIA_BROKER_FAILED', 'fixture broker failure')
        with self.assertRaises(RunnerError) as failure: reviewer._require_active()
        self.assertIs(primary._broker_error, failure.exception)


class ParallelManagerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.source = self.root / 'source'; self.source.mkdir()
        self.script = self.root / 'fake_rpc.py'
        self.script.write_text(RPC_SCRIPT.replace('RUNNER_DIRECTORY', repr(str(Path(media.__file__).parent))))

    def test_stop_owns_all_three_rpc_processes_and_never_publishes_late_results(self):
        clients = []
        entered = {scope: threading.Event() for scope in ('primary', 'review-1', 'review-2')}
        def factory(context):
            client = CodexClient(context, [sys.executable, '-u', str(self.script)], {'PATH': os.environ['PATH']})
            notify = client.rpc.notify
            def ready(message):
                notify(message)
                if message.get('method') == 'fixture/entered' and message.get('params', {}).get('scope') == client.scope:
                    entered[client.scope].set()
            client.rpc.notify = ready
            clients.append(client)
            return client
        def workflow(context, primary):
            (context.run_dir / 'shared-frame.jpg').write_bytes(b'existing evidence')
            reviews = [context.create_client(scope=f'review-{number}') for number in (1, 2)]
            for reviewer in reviews: reviewer.start(start_media_broker=False)
            with ThreadPoolExecutor(max_workers=3) as pool:
                futures = [pool.submit(client.ask, 'stall', session=client.scope, timeout_seconds=60)
                           for client in [primary, *reviews]]
                for future in futures: future.result()
            return {'status': 'completed', 'result': {'mustNotPublish': True}}
        manager = RunManager(self.root / 'runs', self.source, workflow=workflow, client_factory=factory)
        self.addCleanup(manager.shutdown)
        state, _ = manager.create(request(self.source)); run_id = state['runId']
        work = manager.store.directory(run_id) / 'work'
        # Startup readiness has its own budget; the stop deadline below stays strict.
        deadline = time.monotonic() + 30
        for scope, ready in entered.items():
            self.assertTrue(ready.wait(max(0, deadline - time.monotonic())), f'{scope} did not enter its stalled turn')
        self.assertTrue(all((work / ('entered-' + scope)).exists() for scope in entered))
        before = manager.store.get(run_id)
        self.assertEqual('running', before['status'])
        self.assertEqual({'primary', 'review-1', 'review-2'}, set(before['processes']))
        self.assertEqual(3, len({record['pid'] for record in before['processes'].values()}))
        manager.stop(run_id, {'workerToken': 'worker1'})
        stopped = eventually(lambda: (value if (value := manager.store.get(run_id))['quiescent'] else None), timeout=8)
        self.assertEqual('stopped', stopped['status'])
        self.assertIsNone(stopped['result'])
        self.assertEqual({}, stopped['processes'])
        self.assertEqual(3, len(clients))
        self.assertTrue(all(client.rpc.process.poll() is not None for client in clients))
        self.assertFalse(list(work.glob('.frame-budgets/*.json')))

    def test_crash_recovery_reaps_every_persisted_scope_before_releasing_run(self):
        root = self.root / 'runs'
        manager = RunManager(root, self.source)
        state, _ = manager.store.create(request(self.source)); run_id = state['runId']
        records = {scope: {'pid': index} for index, scope in enumerate(('primary', 'review-1', 'review-2'))}
        manager.store.update(run_id, lambda value: value.update(status='running', executionId='crashed', processes=records))
        with patch.object(codex_rpc, 'terminate_persisted_process', return_value=True) as terminate:
            recovered = RunManager(root, self.source)
        self.assertEqual(list(records.values()), [call.args[0] for call in terminate.call_args_list])
        self.assertTrue(recovered.store.get(run_id)['quiescent'])
        self.assertEqual({}, recovered.store.get(run_id)['processes'])
        manager.store.update(run_id, lambda value: value.update(status='running', quiescent=False, processes=records))
        with patch.object(codex_rpc, 'terminate_persisted_process', side_effect=[True, False, True]) as terminate:
            incomplete = RunManager(root, self.source)
        self.assertEqual(3, terminate.call_count)
        self.assertEqual('stopping', incomplete.store.get(run_id)['status'])
        self.assertFalse(incomplete.store.get(run_id)['quiescent'])
