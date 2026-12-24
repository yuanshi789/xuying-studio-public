"""Turn timing includes automatic corrections without counting cached work twice."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import codex_rpc
from codex_rpc import CodexClient
from run_store import RunnerError, safe_diagnostic
from test_rpc import Context


class Clock:
    def __init__(self):
        self.value = datetime(2026, 10, 4, tzinfo=timezone.utc)

    def now(self):
        return self.value.isoformat()

    def advance(self, seconds):
        self.value += timedelta(seconds=seconds)


class FakeRPC:
    """Synchronous completion notifications; no model or subprocess is started."""
    def __init__(self, client, clock, turns=(), resumed_turns=()):
        self.client = client
        self.clock = clock
        self.turns = iter(turns)
        self.resumed_turns = list(resumed_turns)
        self.started = 0
        self.resumed = 0
        self.process = self
        self.closed = False
        self.start_error = None

    def request(self, method, params, **kwargs):
        if method in {"thread/start", "thread/resume"}:
            if self.start_error:
                self.clock.advance(7)
                raise self.start_error
            self.resumed += method == "thread/resume"
            return {"thread": {"id": params.get("threadId", "thread-test"),
                               "turns": deepcopy(self.resumed_turns)}}
        if method == "turn/start":
            self.started += 1
            duration, outcome = next(self.turns)
            self.clock.advance(duration)
            turn_id = "turn-" + str(self.started)
            if outcome == "model-error":
                self.client._notify({"method": "error", "params": {
                    "threadId": params["threadId"], "willRetry": False,
                    "error": {"message": "provider unavailable"}}})
            elif outcome != "hang":
                turn = {"id": turn_id, "status": "completed", "items": [
                    {"type": "agentMessage", "text": outcome}]}
                self.client._notify({"method": "turn/completed", "params": {
                    "threadId": params["threadId"], "turn": turn}})
            return {"turn": {"id": turn_id}}
        return {}

    def poll(self):
        return 0 if self.closed else None

    def remember_processes(self):
        pass

    def diagnostic(self, value):
        return safe_diagnostic(value)

    def close(self):
        self.closed = True
        return True


class RPCMetricsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.context = Context(Path(self.temp.name))
        self.clock = Clock()
        clock_patch = patch.object(codex_rpc, "now", self.clock.now)
        clock_patch.start()
        self.addCleanup(clock_patch.stop)

    def client(self, turns=(), resumed_turns=()):
        client = CodexClient(self.context, environment={})
        client.rpc = FakeRPC(client, self.clock, turns, resumed_turns)
        self.addCleanup(client.close)
        return client

    def test_same_session_preserves_each_turn_and_accumulates_duration(self):
        client = self.client([(499, '{"answer":1}'), (143, '{"answer":2}')])
        client.ask("extract", session="writer")
        client.ask("correct evidence", session="writer")
        state = self.context.session("writer")
        self.assertEqual([499, 143], [row["durationSeconds"] for row in state["turnMetrics"]])
        self.assertEqual(642, state["cumulativeDurationSeconds"])
        self.assertTrue(state["cumulativeDurationComplete"])
        self.assertEqual(143, state["durationSeconds"])
        self.assertEqual(2, len({row["attemptId"] for row in state["turnMetrics"]}))
        self.assertEqual(["completed", "completed"], [row["status"] for row in state["turnMetrics"]])
        self.assertTrue(all(set(row) <= {"attemptId", "threadId", "turnId", "startedAt", "completedAt",
                                       "durationSeconds", "status", "errorCode"}
                            for row in state["turnMetrics"]))

    def test_cached_request_does_not_change_timing_or_start_model(self):
        client = self.client([(499, '{"answer":1}')])
        result = client.ask("extract", session="writer")
        completed = self.context.session("writer")
        self.clock.advance(3600)
        self.assertEqual(result, client.ask("extract", session="writer"))
        self.assertEqual(completed, self.context.session("writer"))
        self.assertEqual(1, client.rpc.started)
        self.assertEqual(1, self.context.calls)

    def test_invalid_json_correction_includes_failed_and_successful_turns(self):
        client = self.client([(499, "invalid json"), (143, '{"answer":2}')])
        with self.assertRaises(RunnerError) as invalid:
            client.ask("extract", session="writer")
        self.assertEqual("INVALID_RESULT", invalid.exception.code)
        self.assertFalse(client.rpc.closed)
        client.ask("repair json", session="writer")
        state = self.context.session("writer")
        self.assertEqual(642, state["cumulativeDurationSeconds"])
        first, second = state["turnMetrics"]
        self.assertEqual(("failed", "INVALID_RESULT", 499),
                         (first["status"], first["errorCode"], first["durationSeconds"]))
        self.assertEqual(("completed", None, 143),
                         (second["status"], second["errorCode"], second["durationSeconds"]))
        self.assertIsNone(state["errorCode"])

    def test_model_failure_records_its_error_and_duration(self):
        client = self.client([(17, "model-error")])
        with self.assertRaises(RunnerError) as failed:
            client.ask("extract", session="writer")
        self.assertEqual("MODEL_ERROR", failed.exception.code)
        state = self.context.session("writer")
        self.assertEqual(17, state["cumulativeDurationSeconds"])
        self.assertEqual("MODEL_ERROR", state["turnMetrics"][0]["errorCode"])
        self.assertEqual("failed", state["turnMetrics"][0]["status"])

    def test_timeout_records_its_error_and_duration(self):
        client = self.client([(19, "hang")])
        with patch.object(codex_rpc.time, "monotonic", side_effect=[0, 2]):
            with self.assertRaises(RunnerError) as failed:
                client.ask("extract", session="writer", timeout_seconds=1)
        self.assertEqual("TURN_TIMEOUT", failed.exception.code)
        state = self.context.session("writer")
        self.assertEqual(19, state["cumulativeDurationSeconds"])
        self.assertEqual("TURN_TIMEOUT", state["turnMetrics"][0]["errorCode"])

    def resumed_client(self, *, legacy=False, unfinished=False, result='{"answer":1}'):
        initial = self.client([(23, '{"answer":1}')])
        initial.ask("extract", session="writer")
        saved = self.context.session("writer")
        saved["status"] = "running"
        if legacy or unfinished:
            for key in ("turnMetrics", "cumulativeDurationSeconds", "cumulativeDurationComplete"):
                saved.pop(key, None)
        if legacy:
            saved.pop("attemptId", None)
        if unfinished:
            saved.update(completedAt=None, durationSeconds=None)
        self.context.sessions["writer"] = saved
        self.clock.advance(3600)
        recovered_turn = {"id": saved["turnId"], "status": "completed", "items": [
            {"type": "agentMessage", "text": result}]}
        return self.client(resumed_turns=[recovered_turn]), saved

    def test_recovered_completed_turn_preserves_duration_without_duplicate_or_call(self):
        client, saved = self.resumed_client()
        self.assertEqual({"answer": 1}, client.ask("extract", session="writer"))
        state = self.context.session("writer")
        self.assertEqual(23, state["cumulativeDurationSeconds"])
        self.assertEqual(23, state["durationSeconds"])
        self.assertEqual(1, len(state["turnMetrics"]))
        self.assertEqual(saved["attemptId"], state["attemptId"])
        self.assertEqual(0, client.rpc.started)
        self.assertEqual(1, client.rpc.resumed)
        self.assertEqual(1, self.context.calls)
        client.ask("extract", session="writer")
        self.assertEqual(state, self.context.session("writer"))

    def test_unfinished_recovery_keeps_duration_unknown_instead_of_counting_downtime(self):
        client, saved = self.resumed_client(unfinished=True)
        client.ask("extract", session="writer")
        state = self.context.session("writer")
        self.assertIsNone(state["durationSeconds"])
        self.assertIsNone(state["completedAt"])
        self.assertEqual(0, state["cumulativeDurationSeconds"])
        self.assertFalse(state["cumulativeDurationComplete"])
        self.assertEqual(1, len(state["turnMetrics"]))
        self.assertIn("recoveredAt", state["turnMetrics"][0])
        self.assertEqual("completed", state["turnMetrics"][0]["status"])
        self.assertEqual(0, client.rpc.started)

    def test_invalid_recovered_result_is_failed_once_and_can_be_corrected(self):
        client, saved = self.resumed_client(unfinished=True, result="invalid json")
        with self.assertRaises(RunnerError):
            client.ask("extract", session="writer")
        failed = self.context.session("writer")
        self.assertEqual(1, len(failed["turnMetrics"]))
        self.assertEqual("INVALID_RESULT", failed["turnMetrics"][0]["errorCode"])
        self.assertFalse(failed["cumulativeDurationComplete"])
        # Real thread turn IDs are unique across restarts.
        client.rpc.started = 1
        client.rpc.turns = iter([(143, '{"answer":2}')])
        client.ask("repair json", session="writer")
        state = self.context.session("writer")
        self.assertEqual([None, 143], [row["durationSeconds"] for row in state["turnMetrics"]])
        self.assertEqual(143, state["cumulativeDurationSeconds"])
        self.assertFalse(state["cumulativeDurationComplete"])

    def test_legacy_timing_is_preserved_before_next_turn(self):
        client = self.client([(499, '{"answer":1}'), (143, '{"answer":2}')])
        client.ask("extract", session="writer")
        saved = self.context.session("writer")
        for key in ("attemptId", "turnMetrics", "cumulativeDurationSeconds", "cumulativeDurationComplete"):
            saved.pop(key, None)
        self.context.sessions["writer"] = saved
        client.ask("correct evidence", session="writer")
        state = self.context.session("writer")
        self.assertEqual(642, state["cumulativeDurationSeconds"])
        self.assertEqual([499, 143], [row["durationSeconds"] for row in state["turnMetrics"]])

    def test_repeated_completion_does_not_double_count_or_extend_duration(self):
        client = self.client([(499, '{"answer":1}')])
        client.ask("extract", session="writer")
        original = self.context.session("writer")
        self.clock.advance(3600)
        self.context.save_session("writer", client._finished_metrics("writer"))
        self.assertEqual(original, self.context.session("writer"))

    def test_new_setup_failure_does_not_reuse_previous_turn(self):
        client = self.client([(499, '{"answer":1}')])
        client.ask("extract", session="writer")
        resumed = self.client()
        resumed.rpc.start_error = RunnerError("RPC_REJECTED", "unavailable")
        with self.assertRaises(RunnerError):
            resumed.ask("new request", session="writer")
        state = self.context.session("writer")
        self.assertEqual(506, state["cumulativeDurationSeconds"])
        first, second = state["turnMetrics"]
        self.assertEqual(("completed", 499), (first["status"], first["durationSeconds"]))
        self.assertEqual(("failed", "RPC_REJECTED", 7, None),
                         (second["status"], second["errorCode"], second["durationSeconds"], second["turnId"]))


if __name__ == "__main__":
    unittest.main()
