"""Bounded timeout recovery resumes a real fake RPC process, never a live predecessor."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import codex_rpc
import media_tools
from codex_rpc import CodexClient, JsonRpcProcess
from run_store import RunCancelled, RunnerError
from test_rpc import Context
from test_runner import eventually


RESTART_RPC_SCRIPT = r'''
import json, os, pathlib, signal, subprocess, sys
counter = pathlib.Path('starts.txt')
generation = int(counter.read_text()) + 1 if counter.exists() else 1
counter.write_text(str(generation))
if generation > 1 and os.environ.get('FAIL_RESTART'):
    sys.exit(2)
def send(value):
    print(json.dumps(value), flush=True)
for line in sys.stdin:
    event = json.loads(line)
    method = event['method']; number = event.get('id')
    with open('operations.jsonl', 'a') as log:
        log.write(json.dumps({'generation': generation, 'method': method,
                              'threadId': event.get('params', {}).get('threadId')}) + '\n')
    if method == 'initialized': continue
    if method == 'initialize': answer = {}
    elif method == 'thread/start': answer = {'thread': {'id': 'persistent-thread'}}
    elif method == 'thread/resume': answer = {'thread': {'id': event['params']['threadId'], 'turns': []}}
    elif method == 'turn/start':
        tid = event['params']['threadId']; turn = 'turn-' + str(os.getpid()) + '-' + str(number)
        send({'id': number, 'result': {'turn': {'id': turn}}})
        if generation == 1:
            pathlib.Path('partial-work.txt').write_text('preserved draft')
            if os.environ.get('SPAWN_CHILD'):
                child = subprocess.Popen([sys.executable, '-c',
                    'import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(120)'])
                pathlib.Path('child.pid').write_text(str(child.pid))
            continue
        send({'method': 'turn/completed', 'params': {'threadId': tid,
            'turn': {'id': turn, 'status': 'completed', 'items': [
                {'type': 'agentMessage', 'text': '{"answer":42}'}]}}})
        continue
    elif method == 'turn/interrupt': answer = {}
    else: answer = {}
    send({'id': number, 'result': answer})
'''


class RPCRestartTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.context = Context(self.root)
        self.script = self.root / "rpc.py"
        self.script.write_text(RESTART_RPC_SCRIPT)

    def client(self, **env):
        client = CodexClient(self.context, [sys.executable, "-u", str(self.script)],
                             {"PATH": os.environ["PATH"], "TEST_SETTING": "same-environment", **env})
        self.addCleanup(client.close)
        client.start()
        return client

    def time_out(self, client):
        with self.assertRaises(RunnerError) as failed:
            client.ask("long author turn", session="writer", timeout_seconds=0.04)
        self.assertEqual("TURN_TIMEOUT", failed.exception.code)
        self.assertIsNone(client._active_turn)
        self.assertIsNotNone(client.rpc.process.poll())
        return deepcopy(self.context.session("writer"))

    def test_restart_resumes_thread_and_preserves_state_metrics_and_partial_files(self):
        client = self.client()
        saved = self.time_out(client)
        old = client.rpc
        client._notifications.put({"method": "error", "params": {"threadId": saved["threadId"],
                                  "willRetry": False, "error": "obsolete notification"}})
        client.restart_after_timeout("writer")
        self.assertIsNot(old, client.rpc)
        self.assertTrue(old.is_quiescent())
        self.assertNotEqual(old.process.pid, client.rpc.process.pid)
        self.assertEqual(old.command, client.rpc.command)
        self.assertEqual(old.env, client.rpc.env)
        self.assertEqual(old.cwd, client.rpc.cwd)
        self.assertEqual(saved, self.context.session("writer"))
        self.assertEqual(1, self.context.calls)
        self.assertEqual("preserved draft", (self.root / "partial-work.txt").read_text())
        self.assertTrue(client._notifications.empty())
        self.assertEqual(set(), client._loaded_threads)
        self.assertEqual({"answer": 42}, client.ask("submit existing work", session="writer", timeout_seconds=1))
        final = self.context.session("writer")
        self.assertEqual(saved["threadId"], final["threadId"])
        self.assertEqual(2, len(final["turnMetrics"]))
        self.assertEqual("TURN_TIMEOUT", final["turnMetrics"][0]["errorCode"])
        self.assertGreaterEqual(final["cumulativeDurationSeconds"], saved["cumulativeDurationSeconds"])
        self.assertEqual(2, self.context.calls)
        operations = [json.loads(line) for line in (self.root / "operations.jsonl").read_text().splitlines()]
        resumed = [row for row in operations if row["generation"] == 2 and row["method"].startswith("thread/")]
        self.assertEqual([{"generation": 2, "method": "thread/resume", "threadId": saved["threadId"]}], resumed)

    def test_sol_ultra_timeout_restart_preserves_business_effort_and_sends_max_on_resume(self):
        self.context.request.update(model='gpt-6.1-sol', effort='ultra')
        client = self.client()
        with patch.object(client.rpc, 'request', wraps=client.rpc.request) as initial_rpc:
            failed = self.time_out(client)
        self.assertEqual('max', next(call.args[1]['effort'] for call in initial_rpc.call_args_list
                                    if call.args[0] == 'turn/start'))
        self.assertEqual(('ultra', 'max'), (failed['requestedEffort'], failed['cliEffort']))
        client.restart_after_timeout('writer')
        self.assertEqual(failed, self.context.session('writer'))
        with patch.object(client.rpc, 'request', wraps=client.rpc.request) as resumed_rpc:
            self.assertEqual({'answer': 42}, client.ask('submit existing work', session='writer', timeout_seconds=1))
        resumes = [call.args[1] for call in resumed_rpc.call_args_list if call.args[0] == 'thread/resume']
        turns = [call.args[1] for call in resumed_rpc.call_args_list if call.args[0] == 'turn/start']
        self.assertEqual(1, len(resumes)); self.assertEqual(1, len(turns))
        self.assertEqual('max', resumes[0]['config']['model_reasoning_effort'])
        self.assertEqual('max', turns[0]['effort'])
        self.assertEqual('ultra', self.context.request['effort'])
        completed = self.context.session('writer')
        self.assertEqual(('ultra', 'max'), (completed['requestedEffort'], completed['cliEffort']))
        self.assertEqual(2, len(completed['turnMetrics']))
        self.assertEqual('TURN_TIMEOUT', completed['turnMetrics'][0]['errorCode'])

    def test_tool_child_ignoring_sigterm_is_gone_before_restart(self):
        client = self.client(SPAWN_CHILD="1")
        self.time_out(client)
        pid = int((self.root / "child.pid").read_text())
        def child_exited():
            if Path("/proc").exists():
                return codex_rpc.process_identity(pid) is None
            result = subprocess.run(["ps", "-p", str(pid), "-o", "stat="], capture_output=True, text=True)
            return not result.stdout.strip() or result.stdout.lstrip().startswith("Z")
        self.assertTrue(child_exited())
        self.assertTrue(client.rpc.is_quiescent())
        client.restart_after_timeout("writer")
        self.assertTrue(child_exited())
        self.assertEqual({"answer": 42}, client.ask("submit", session="writer", timeout_seconds=1))

    def test_broker_native_tool_is_reaped_and_new_broker_uses_fresh_stop_event(self):
        self.context.request["kind"] = "original"
        (self.root / "media-context.json").write_text('{"videos":[]}')
        entered = threading.Event()
        invocations = []
        tool_pid = self.root / "media.pid"
        def service(manifest, check):
            invocations.append(True)
            if len(invocations) > 1:
                return
            entered.set()
            script = "import os,pathlib,time; pathlib.Path(" + repr(str(tool_pid)) + ").write_text(str(os.getpid())); time.sleep(120)"
            media_tools.run_process([sys.executable, "-c", script], check)
        with patch.object(media_tools, "service_transcription_requests", side_effect=service), \
             patch.object(media_tools, "trusted_manifest", side_effect=lambda value, *_: value):
            client = self.client()
            self.assertTrue(entered.wait(2))
            eventually(tool_pid.is_file)
            old_thread, old_event = client._broker_thread, client._broker_stop
            self.time_out(client)
            self.assertFalse(old_thread.is_alive())
            with self.assertRaises(ProcessLookupError):
                os.kill(int(tool_pid.read_text()), 0)
            client.restart_after_timeout("writer")
            self.assertIsNot(old_thread, client._broker_thread)
            self.assertIsNot(old_event, client._broker_stop)
            self.assertTrue(old_event.is_set())
            self.assertFalse(client._broker_stop.is_set())
            self.assertEqual({"answer": 42}, client.ask("submit", session="writer", timeout_seconds=1))
            client.close()

    def test_restarting_same_timeout_twice_is_rejected_without_second_process(self):
        client = self.client(); self.time_out(client)
        client.restart_after_timeout("writer")
        current = client.rpc
        with self.assertRaises(RunnerError) as rejected:
            client.restart_after_timeout("writer")
        self.assertEqual("INVALID_RESTART", rejected.exception.code)
        self.assertIs(current, client.rpc)
        self.assertEqual("2", (self.root / "starts.txt").read_text())

    def test_wrong_session_non_timeout_or_active_turn_never_starts_replacement(self):
        client = self.client(); saved = self.time_out(client)
        with patch.object(codex_rpc, "JsonRpcProcess") as factory:
            with self.assertRaises(RunnerError) as wrong:
                client.restart_after_timeout("unrelated")
            self.assertEqual("INVALID_RESTART", wrong.exception.code)
            self.context.save_session("writer", {"errorCode": "MODEL_ERROR"})
            with self.assertRaises(RunnerError) as wrong:
                client.restart_after_timeout("writer")
            self.assertEqual("INVALID_RESTART", wrong.exception.code)
            self.context.save_session("writer", saved)
            client._active_turn = "still-active"
            with self.assertRaises(RunnerError) as active:
                client.restart_after_timeout("writer")
            self.assertEqual("RPC_BUSY", active.exception.code)
            client._active_turn = None
            client._ask_lock.acquire()
            try:
                with self.assertRaises(RunnerError) as busy:
                    client.restart_after_timeout("writer")
                self.assertEqual("RPC_BUSY", busy.exception.code)
            finally:
                client._ask_lock.release()
            factory.assert_not_called()

    def test_user_cancel_close_or_exhausted_total_budget_prevents_restart(self):
        client = self.client(); saved = self.time_out(client)
        with patch.object(codex_rpc, "JsonRpcProcess") as factory:
            self.context.cancel_event.set()
            with self.assertRaises(RunCancelled): client.restart_after_timeout("writer")
            self.context.cancel_event.clear()
            with patch.object(self.context, "require_active", side_effect=RunnerError("BUDGET_EXHAUSTED", "done")):
                with self.assertRaises(RunnerError) as budget: client.restart_after_timeout("writer")
                self.assertEqual("BUDGET_EXHAUSTED", budget.exception.code)
            client.cancel()
            with self.assertRaises(RunCancelled): client.restart_after_timeout("writer")
            client.close()
            with self.assertRaises(RunCancelled): client.restart_after_timeout("writer")
            factory.assert_not_called()
        self.assertEqual(saved, self.context.session("writer"))

    def test_stop_arriving_during_cleanup_is_checked_before_new_process(self):
        client = self.client(); self.time_out(client)
        old_close = client.rpc.close
        def stopped_while_closing():
            result = old_close()
            self.context.cancel_event.set()
            return result
        with patch.object(client.rpc, "close", side_effect=stopped_while_closing), \
             patch.object(codex_rpc, "JsonRpcProcess") as factory:
            with self.assertRaises(RunCancelled): client.restart_after_timeout("writer")
            factory.assert_not_called()

    def test_concurrent_explicit_cancel_fences_restart_even_without_context_event(self):
        client = self.client(); saved = self.time_out(client)
        starting, release = threading.Event(), threading.Event()
        outcome = {}
        original_start = JsonRpcProcess.start
        def blocked_start(rpc):
            starting.set()
            if not release.wait(3):
                raise AssertionError("restart was not released")
            original_start(rpc)
        def restart():
            try:
                client.restart_after_timeout("writer")
            except BaseException as error:
                outcome["error"] = error
        with patch.object(JsonRpcProcess, "start", blocked_start):
            worker = threading.Thread(target=restart)
            worker.start()
            stopper = None
            try:
                self.assertTrue(starting.wait(3))
                stopper = threading.Thread(target=client.cancel)
                stopper.start()
                self.assertTrue(client._shutdown_requested.wait(3))
                release.set()
                worker.join(3); stopper.join(3)
                self.assertFalse(worker.is_alive()); self.assertFalse(stopper.is_alive())
                self.assertIsInstance(outcome.get("error"), RunCancelled)
                self.assertEqual("1", (self.root / "starts.txt").read_text())
                self.assertTrue(client.rpc.is_quiescent())
                self.assertEqual(saved, self.context.session("writer"))
            finally:
                release.set()
                worker.join(3)
                if stopper is not None: stopper.join(3)

    def test_unconfirmed_process_or_broker_cleanup_never_starts_replacement(self):
        client = self.client(); self.time_out(client)
        with patch.object(codex_rpc, "JsonRpcProcess") as factory:
            for target, method in ((client.rpc, "close"), (client.rpc, "is_quiescent"), (client, "_stop_broker")):
                with self.subTest(method=method), patch.object(target, method, return_value=False):
                    with self.assertRaises(RunnerError) as pending: client.restart_after_timeout("writer")
                    self.assertEqual("RPC_NOT_QUIESCENT", pending.exception.code)
            client._broker_error = RunnerError("MEDIA_BROKER_FAILED", "tool cleanup error")
            with self.assertRaises(RunnerError) as failed: client.restart_after_timeout("writer")
            self.assertEqual("RPC_NOT_QUIESCENT", failed.exception.code)
            factory.assert_not_called()

    def test_failed_replacement_start_is_cleaned_up_without_erasing_session(self):
        client = self.client(FAIL_RESTART="1"); saved = self.time_out(client)
        with self.assertRaises(RunnerError) as failed:
            client.restart_after_timeout("writer")
        self.assertEqual("RPC_EXITED", failed.exception.code)
        self.assertTrue(client.rpc.is_quiescent())
        self.assertTrue(client._broker_stop.is_set())
        self.assertEqual(saved, self.context.session("writer"))
        self.assertEqual(1, self.context.calls)

    @unittest.skipIf(Path("/proc").exists(), "macOS process-group cleanup branch")
    def test_exited_group_signal_permission_race_requires_confirmed_group_absence(self):
        client = self.client(); saved = self.time_out(client)
        pid, original_killpg = client.rpc.process.pid, os.killpg
        probes = []

        def permission_race(group, signum):
            self.assertEqual(pid, group)
            probes.append(signum)
            if signum:
                raise PermissionError("group leader exited while signalling")
            return original_killpg(group, signum)

        with patch.object(codex_rpc.os, "killpg", side_effect=permission_race):
            self.assertTrue(client.rpc.close())
            self.assertTrue(client.rpc.is_quiescent())
        self.assertIn(0, probes)
        self.assertEqual(saved, self.context.session("writer"))

    @unittest.skipIf(Path("/proc").exists(), "macOS process-group cleanup branch")
    def test_permission_denied_group_probe_cannot_authorize_replacement(self):
        client = self.client(); saved = self.time_out(client)
        with patch.object(codex_rpc.os, "killpg", side_effect=PermissionError("group ownership cannot be verified")), \
             patch.object(codex_rpc, "JsonRpcProcess") as factory:
            self.assertFalse(client.rpc.close())
            self.assertFalse(client.rpc.is_quiescent())
            with self.assertRaises(RunnerError) as rejected:
                client.restart_after_timeout("writer")
            self.assertEqual("RPC_NOT_QUIESCENT", rejected.exception.code)
            factory.assert_not_called()
        self.assertEqual(saved, self.context.session("writer"))


if __name__ == "__main__":
    unittest.main()
