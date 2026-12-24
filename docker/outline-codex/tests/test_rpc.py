from copy import deepcopy
from datetime import datetime
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from codex_rpc import CodexClient, JsonRpcProcess, process_identity, terminate_persisted_process
from run_store import RunCancelled, RunnerError, digest
from test_runner import eventually

RPC_SCRIPT = r'''
import json, os, subprocess, sys, time

def send(value):
    print(json.dumps(value), flush=True)

if os.environ.get('SPAWN_CHILD'):
    child = subprocess.Popen([sys.executable, '-c', 'import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(120)'])
    open('child.pid', 'w').write(str(child.pid))
for line in sys.stdin:
    event = json.loads(line)
    method = event['method']; number = event.get('id')
    if method == 'initialized': continue
    if method == 'initialize': answer = {}
    elif method == 'reject':
        send({'id': number, 'error': {'code': -32000, 'message': 'HTTP 403 Bearer gateway-secret sk-provider-secret denied'}})
        continue
    elif method == 'thread/start': answer = {'thread': {'id': 'thread-' + str(number)}}
    elif method == 'thread/resume':
        answer = {'thread': {'id': event['params']['threadId'], 'turns': []}}
    elif method == 'turn/start':
        tid = event['params']['threadId']; turn = 'turn-' + str(number)
        send({'id': number, 'result': {'turn': {'id': turn}}})
        if os.environ.get('HANG_TURN'):
            continue
        send({'method': 'item/completed', 'params': {'threadId': tid, 'turnId': turn, 'item': {'id': 'cmd', 'type': 'commandExecution', 'command': 'python3 media_tools.py frame', 'exitCode': 0}}})
        send({'method': 'item/completed', 'params': {'threadId': tid, 'turnId': turn, 'item': {'id': 'img', 'type': 'imageView', 'path': '/test/frames/frame-1000.jpg'}}})
        send({'method': 'turn/completed', 'params': {'threadId': tid, 'turn': {'id': turn, 'status': 'completed', 'items': [{'type': 'agentMessage', 'text': '{"answer":42}'}]}}})
        continue
    elif method == 'turn/interrupt': answer = {}
    else: answer = {}
    send({'id': number, 'result': answer})
'''


class Context:
    def __init__(self, root):
        self.run_dir = root.resolve(); self.source_root = self.run_dir
        self.request = {'kind': 'replacement', 'model': 'gpt-6-astra', 'effort': 'ultra'}
        self.cancel_event = threading.Event(); self.sessions = {}; self.calls = 0; self.process = None
        self.lock = threading.Lock()
    def require_active(self):
        if self.cancel_event.is_set(): raise RunCancelled()
    def persist(self, **values): self.process = values.get('process')
    def session(self, name):
        with self.lock: return deepcopy(self.sessions.get(name, {}))
    def save_session(self, name, values):
        with self.lock: self.sessions[name] = dict(self.sessions.get(name, {}), **deepcopy(values))
    def tool_activity(self, name, value):
        with self.lock: self.sessions.setdefault(name, {}).setdefault('toolActivity', []).append(deepcopy(value))
    def reserve_model_call(self): self.calls += 1


class RPCTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.context = Context(self.root)
        script = self.root / 'fake_rpc.py'; script.write_text(RPC_SCRIPT)
        self.command = [sys.executable, '-u', str(script)]

    def client(self):
        client = CodexClient(self.context, self.command, {'PATH': os.environ['PATH'], 'TEST_TOKEN': 'gateway-secret'})
        self.addCleanup(client.close)
        return client

    def test_json_rpc_session_cache_and_tool_evidence(self):
        client = self.client(); client.start()
        image = self.root / 'image.png'; image.write_bytes(b'image-bytes')
        result = client.ask('return json', images=[image], session='writer')
        self.assertEqual(result, {'answer': 42}); self.assertEqual(self.context.calls, 1)
        completed = self.context.session('writer')
        self.assertEqual('completed', completed['status'])
        self.assertGreaterEqual(datetime.fromisoformat(completed['completedAt']), datetime.fromisoformat(completed['startedAt']))
        self.assertGreaterEqual(completed['durationSeconds'], 0)
        self.assertIsNone(completed['errorCode'])
        activity = client.get_tool_activity('writer')
        self.assertTrue(any(row.get('command') == 'python3 media_tools.py frame' for row in activity))
        self.assertTrue(any(row.get('type') == 'imageView' and row.get('path') == '/test/frames/frame-1000.jpg' for row in activity))
        self.assertTrue(any(row.get('type') == 'inputImage' and len(row.get('sha256', '')) == 64 for row in activity))
        self.assertEqual(client.ask('return json', images=[image], session='writer'), result)
        self.assertEqual(self.context.calls, 1)
        self.assertEqual(completed, self.context.session('writer'))
        client.ask('review independently', session='reviewer')
        self.assertNotEqual(self.context.session('writer')['threadId'], self.context.session('reviewer')['threadId'])
        self.assertEqual(len(client.get_tool_activity('writer')), len(activity))

    def test_rpc_error_preserves_code_cause_and_redacts_keys(self):
        client = self.client(); client.start()
        with self.assertRaises(RunnerError) as captured: client.rpc.request('reject', {})
        message = captured.exception.message
        self.assertIn('-32000', message); self.assertIn('403', message); self.assertIn('denied', message)
        self.assertNotIn('gateway-secret', message); self.assertNotIn('sk-provider-secret', message)

    def test_invalid_completed_json_can_be_repaired_without_restarting_session(self):
        script = Path(self.command[-1])
        source = script.read_text()
        source = source.replace("'text': '{\"answer\":42}'", "'text': ('not-json' if 'invalid' in event['params']['input'][0]['text'] else '{\"answer\":42}')")
        script.write_text(source)
        client = self.client(); client.start()
        with self.assertRaises(RunnerError) as invalid: client.ask('invalid', session='writer')
        self.assertEqual(invalid.exception.code, 'INVALID_RESULT')
        failed = self.context.session('writer')
        self.assertEqual('failed', failed['status'])
        self.assertEqual('INVALID_RESULT', failed['errorCode'])
        self.assertGreaterEqual(failed['durationSeconds'], 0)
        self.assertIsNone(client.rpc.process.poll()); self.assertFalse(client._broker_stop.is_set())
        self.assertEqual(client.ask('repair json', session='writer'), {'answer': 42})
        repaired = self.context.session('writer')
        self.assertEqual('completed', repaired['status'])
        self.assertNotEqual(failed['startedAt'], repaired['startedAt'])
        self.assertIsNone(repaired['errorCode']); self.assertIsNone(repaired['lastError'])

    def test_rpc_boundary_caps_a_runaway_model_stage(self):
        # Keep this test fast while exercising the same deadline path used by
        # production: the app-server acknowledges turn/start and then stalls.
        import codex_rpc
        with patch.object(codex_rpc, 'MAX_STAGE_TIMEOUT_SECONDS', 0.05):
            client = CodexClient(self.context, self.command,
                                 {'PATH': os.environ['PATH'], 'HANG_TURN': '1'})
            self.addCleanup(client.close)
            client.start()
            started = time.monotonic()
            with self.assertRaises(RunnerError) as captured:
                client.ask('stall', session='writer', timeout_seconds=10)
            self.assertEqual('TURN_TIMEOUT', captured.exception.code)
            self.assertLess(time.monotonic() - started, 2)
            failed = self.context.session('writer')
            self.assertEqual('failed', failed['status'])
            self.assertEqual('TURN_TIMEOUT', failed['errorCode'])
            self.assertGreaterEqual(failed['durationSeconds'], 0.05)
            self.assertIsNotNone(failed['completedAt'])

    def test_per_run_home_has_no_upstream_secret_or_shell_token(self):
        token = self.root / 'gateway-token'; token.write_text('gateway-secret')
        with patch.dict(os.environ, {'GATEWAY_AUTH_TOKEN_FILE': str(token), 'CODEX_GATEWAY_URL': 'http://outline-codex-gateway:8094',
                                     'JUBAO_API_KEY': 'sk-must-not-copy'}):
            client = CodexClient(self.context, self.command)
        env = client.rpc.env; config = (self.root / '.codex-home/config.toml').read_text()
        self.assertNotIn('JUBAO_API_KEY', env); self.assertNotIn('sk-must-not-copy', config)
        self.assertNotIn('gateway-secret', config); self.assertIn('/replace/v1', config)
        self.assertIn('inherit = "none"', config); self.assertIn('enable_request_compression = false', config)
        self.assertIn('multi_agent = false', config)
        self.assertNotIn('use_legacy_landlock', config)

    def test_config_and_every_rpc_turn_use_supported_effort_without_changing_business_request(self):
        token = self.root / 'gateway-token'; token.write_text('gateway-secret')
        for model, effort, cli_effort in (('gpt-6.1-sol', 'ultra', 'max'),
                                           ('gpt-6.1-sol', 'medium', 'medium'),
                                           ('gpt-6.1-sol', 'high', 'high'),
                                           ('gpt-6.1-sol', 'xhigh', 'xhigh'),
                                           ('gpt-6.1-sol', 'max', 'max'),
                                           ('gpt-6-astra', 'high', 'high')):
            with self.subTest(model=model, effort=effort):
                self.context.request.update(model=model, effort=effort)
                self.context.sessions.clear()
                business_request = deepcopy(self.context.request)
                with patch.dict(os.environ, {'GATEWAY_AUTH_TOKEN_FILE': str(token),
                                             'CODEX_GATEWAY_URL': 'http://outline-codex-gateway:8094'}):
                    client = CodexClient(self.context, self.command)
                self.addCleanup(client.close)
                config = (self.root / '.codex-home/config.toml').read_text()
                self.assertIn(f'model = "{model}"', config)
                self.assertIn(f'model_reasoning_effort = "{cli_effort}"', config)
                client.start()
                with patch.object(client.rpc, 'request', wraps=client.rpc.request) as rpc:
                    for session in ('author', 'reviewer', 'repair'):
                        self.assertEqual({'answer': 42}, client.ask('return json', session=session))
                    starts = [call.args[1] for call in rpc.call_args_list if call.args[0] == 'thread/start']
                    turns = [call.args[1] for call in rpc.call_args_list if call.args[0] == 'turn/start']
                self.assertEqual(3, len(starts))
                self.assertEqual(3, len(turns))
                for params in starts:
                    self.assertEqual(model, params['model'])
                    self.assertEqual(cli_effort, params['config']['model_reasoning_effort'])
                for params in turns:
                    self.assertEqual(model, params['model'])
                    self.assertEqual(cli_effort, params['effort'])
                for session in ('author', 'reviewer', 'repair'):
                    saved = self.context.session(session)
                    self.assertEqual(effort, saved['requestedEffort'])
                    self.assertEqual(cli_effort, saved['cliEffort'])
                self.assertEqual(business_request, self.context.request)
                self.assertTrue(client.close())

                # Persisted thread resume has its own config boundary; the
                # request must remain correct after process reconstruction.
                with patch.dict(os.environ, {'GATEWAY_AUTH_TOKEN_FILE': str(token),
                                             'CODEX_GATEWAY_URL': 'http://outline-codex-gateway:8094'}):
                    resumed = CodexClient(self.context, self.command)
                self.addCleanup(resumed.close); resumed.start()
                with patch.object(resumed.rpc, 'request', wraps=resumed.rpc.request) as rpc:
                    self.assertEqual({'answer': 42}, resumed.ask('revised json', session='author'))
                resume_options = [call.args[1] for call in rpc.call_args_list if call.args[0] == 'thread/resume']
                resume_turns = [call.args[1] for call in rpc.call_args_list if call.args[0] == 'turn/start']
                self.assertEqual(1, len(resume_options)); self.assertEqual(1, len(resume_turns))
                self.assertEqual(cli_effort, resume_options[0]['config']['model_reasoning_effort'])
                self.assertEqual(cli_effort, resume_turns[0]['effort'])
                self.assertEqual(business_request, self.context.request)
                self.assertTrue(resumed.close())

    def test_sol_ultra_never_reuses_legacy_medium_cache_or_recovered_turn(self):
        self.context.request.update(model='gpt-6.1-sol', effort='ultra')
        old_hash = digest({'prompt': 'return json', 'images': [], 'schema': None,
                           'model': 'gpt-6.1-sol', 'effort': 'ultra'})
        current_hash = digest({'prompt': 'return json', 'images': [], 'schema': None,
                               'model': 'gpt-6.1-sol', 'effort': 'max'})
        for status in ('completed', 'running'):
            with self.subTest(status=status):
                self.context.sessions.clear(); self.context.calls = 0
                self.context.save_session('writer', {'threadId': 'legacy-thread', 'turnId': 'legacy-turn',
                    'requestHash': old_hash, 'status': status, 'result': {'answer': 'legacy-medium'}})
                client = self.client(); client.start()
                original_request = client.rpc.request
                def legacy_completed_turn(method, params, **kwargs):
                    answer = original_request(method, params, **kwargs)
                    if method == 'thread/resume':
                        answer['thread']['turns'] = [{'id': 'legacy-turn', 'status': 'completed',
                            'items': [{'type': 'agentMessage', 'text': '{"answer":"legacy-medium"}'}]}]
                    return answer
                with patch.object(client.rpc, 'request', side_effect=legacy_completed_turn) as rpc:
                    self.assertEqual({'answer': 42}, client.ask('return json', session='writer'))
                self.assertEqual(1, self.context.calls)
                turns = [call.args[1] for call in rpc.call_args_list if call.args[0] == 'turn/start']
                self.assertEqual(1, len(turns)); self.assertEqual('max', turns[0]['effort'])
                saved = self.context.session('writer')
                self.assertEqual(current_hash, saved['requestHash'])
                self.assertEqual(('ultra', 'max'), (saved['requestedEffort'], saved['cliEffort']))
                self.assertEqual('ultra', self.context.request['effort'])
                self.assertEqual({'answer': 42}, client.ask('return json', session='writer'))
                self.assertEqual(saved, self.context.session('writer'))
                self.assertEqual(1, self.context.calls)
                self.assertTrue(client.close())

    def test_supported_effort_keeps_legacy_cache_without_new_model_call(self):
        self.context.request.update(model='gpt-6-astra', effort='high')
        saved = {'requestHash': digest({'prompt': 'return json', 'images': [], 'schema': None,
                  'model': 'gpt-6-astra', 'effort': 'high'}), 'status': 'completed', 'result': {'answer': 42}}
        self.context.save_session('writer', saved)
        client = self.client(); client.start()
        with patch.object(client.rpc, 'request', wraps=client.rpc.request) as rpc:
            self.assertEqual({'answer': 42}, client.ask('return json', session='writer'))
        self.assertEqual(saved, self.context.session('writer'))
        self.assertEqual(0, self.context.calls); rpc.assert_not_called()

    def test_session_setup_failure_records_redacted_diagnostics(self):
        client = self.client(); client.start()
        original = client.rpc.request
        def reject_start(method, *args, **kwargs):
            if method == 'thread/start':
                raise RunnerError('RPC_REJECTED', 'denied gateway-secret sk-provider-secret')
            return original(method, *args, **kwargs)
        with patch.object(client.rpc, 'request', side_effect=reject_start):
            with self.assertRaises(RunnerError): client.ask('return json', session='writer')
        failed = self.context.session('writer')
        self.assertEqual('failed', failed['status'])
        self.assertEqual('RPC_REJECTED', failed['errorCode'])
        self.assertGreaterEqual(failed['durationSeconds'], 0)
        self.assertNotIn('gateway-secret', failed['lastError'])
        self.assertNotIn('sk-provider-secret', failed['lastError'])

    def test_invalid_image_does_not_change_completed_session_metrics(self):
        client = self.client(); client.start()
        client.ask('return json', session='writer')
        completed = self.context.session('writer')
        with self.assertRaises(FileNotFoundError):
            client.ask('new request', images=[self.root / 'missing.png'], session='writer')
        self.assertEqual(completed, self.context.session('writer'))

    def test_cancel_kills_process_tree_including_child_ignoring_sigterm(self):
        client = CodexClient(self.context, self.command, {'PATH': os.environ['PATH'], 'SPAWN_CHILD': '1'})
        self.addCleanup(client.close); client.start()
        eventually(lambda: (self.root / 'child.pid').is_file())
        pid = int((self.root / 'child.pid').read_text())
        def cleanup_child():
            try: os.kill(pid, signal.SIGKILL)
            except ProcessLookupError: pass
        self.addCleanup(cleanup_child)
        time.sleep(.15)
        self.assertTrue(client.cancel())
        self.assertIsNotNone(client.rpc.process.poll())
        def child_exited():
            if Path('/proc').exists():
                return process_identity(pid) is None
            result = subprocess.run(['ps', '-p', str(pid), '-o', 'stat='], capture_output=True, text=True)
            return not result.stdout.strip() or result.stdout.lstrip().startswith('Z')
        eventually(child_exited)

    def test_persisted_identity_prevents_killing_reused_pid(self):
        record = {'identity': {'pid': 100, 'startTime': 'old'}, 'members': [{'pid': 101, 'startTime': 'old'}]}
        with patch('codex_rpc.process_identity', return_value={'pid': 100, 'startTime': 'new'}), patch('os.kill') as kill, patch('os.killpg') as killpg:
            self.assertTrue(terminate_persisted_process(record))
            kill.assert_not_called(); killpg.assert_not_called()

    def test_broker_stays_outside_sandbox_and_stops_before_quiescence(self):
        self.context.request['kind'] = 'original'
        (self.root / 'media-context.json').write_text('{"videos":[]}')
        entered = threading.Event(); exited = threading.Event()
        def service(manifest, check):
            self.assertEqual(manifest, {'videos': []}); entered.set()
            try:
                while True: check(); time.sleep(.01)
            finally: exited.set()
        with patch('media_tools.service_transcription_requests', service, create=True), patch('media_tools.trusted_manifest', side_effect=lambda value, *_: value):
            client = self.client(); client.start()
            self.assertTrue(entered.wait(2))
            self.assertTrue(client.close()); self.assertTrue(exited.is_set())
            self.assertFalse(client._broker_thread.is_alive())


if __name__ == '__main__': unittest.main()
