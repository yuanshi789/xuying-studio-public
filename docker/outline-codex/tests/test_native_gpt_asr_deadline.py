"""ASR queue deadlines and timeout attribution; no network or model calls."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parents[1]))

import native_gpt_media_transport as transport
import original_native_one_pass_workflow as workflow
from run_store import RunnerError


class _Clock:
    def __init__(self):
        self.value = 0.0
        self.lock = threading.Lock()

    def now(self):
        with self.lock:
            return self.value

    def advance(self, seconds):
        with self.lock:
            self.value += seconds


class SharedASRDeadlineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.clock = _Clock()
        self.rows = {}
        self.videos = []
        for episode in range(1, 4):
            video = {"episode": episode, "sha256": str(episode) * 64,
                     "durationSeconds": 60.0, "hasAudio": True}
            self.videos.append(video)
            self.rows[episode] = self.subtitle(video, 0, 60)
        self.manifest = {"runDir": str(self.root), "videos": self.videos}

    def subtitle(self, video, start, end):
        path = self.root / f"subtitle-{video['episode']}-{start}-{end}.json"
        data = {"episode": video["episode"], "videoSha256": video["sha256"],
                "start": start, "end": end, "recognitionStatus": "text_detected",
                "profile": {"id": "actual-asr-profile"}, "emptyReason": None,
                "segments": [{"start": start, "end": end, "text": "完整原声，不跳过尾句"}]}
        raw = json.dumps(data, ensure_ascii=False).encode()
        path.write_bytes(raw)
        return {"episode": video["episode"], "file": str(path),
                "sha256": hashlib.sha256(raw).hexdigest(), "data": data,
                "segmentIds": [f"asr-{video['episode']}-{start}"]}

    def run_serial_asr_queue(self, deadline):
        # Three concurrent source stages enter the CPU ASR's single inference
        # lock together. The last request waits 120 seconds before inference.
        arrivals = threading.Barrier(3)
        inference_lock = threading.Lock()
        records = []

        def fetch(_manifest, episode, check, *, asr_timeout, asr_deadline, asr_diagnostics):
            arrived = self.clock.now()
            self.assertEqual(asr_deadline, deadline)
            arrivals.wait(timeout=5)
            with inference_lock:
                record = {"episode": episode, "wait": self.clock.now() - arrived,
                          "asrTimeout": asr_timeout, "completed": False}
                records.append(record)
                # Virtual seconds keep the test fast and let the same active
                # callback terminate queued or active work at the real budget.
                for _ in range(60):
                    if self.clock.now() - arrived >= asr_timeout:
                        raise TimeoutError("owned ASR HTTP deadline")
                    self.clock.advance(1)
                    check()
                record["completed"] = True
                return {"evidence": [self.rows[episode]], "coverage": {"tailCoverageUncertain": False}}

        with patch.object(transport.time, "monotonic", self.clock.now), \
                patch.object(transport.media, "prefetch_subtitles", side_effect=fetch) as fetched:
            with ThreadPoolExecutor(max_workers=3) as pool:
                futures = [pool.submit(transport._subtitle_material, self.manifest, episode,
                                       lambda: None, stage_deadline=deadline) for episode in range(1, 4)]
                outcomes = []
                for future in futures:
                    try:
                        outcomes.append(future.result(timeout=5))
                    except Exception as error:
                        outcomes.append(error)
            self.assertEqual(fetched.call_count, 3)  # No retry or new ASR turn.
        return outcomes, records

    def test_concurrent_queue_over_90_seconds_completes_inside_original_stage(self):
        original = {key: deepcopy(row) for key, row in self.rows.items()}
        outcomes, records = self.run_serial_asr_queue(300)
        self.assertTrue(all(not isinstance(value, Exception) for value in outcomes))
        self.assertEqual(max(row["wait"] for row in records), 120)
        self.assertTrue(all(row["completed"] for row in records))
        self.assertTrue(all(row["asrTimeout"] == 300 for row in records))
        self.assertEqual(self.clock.now(), 180)
        self.assertEqual(self.rows, original)
        self.assertTrue(all(not packet["truncated"] and len(segments) == 1 for segments, packet in outcomes))

    def test_real_shared_budget_exhaustion_cancels_without_refreshing_or_retrying(self):
        outcomes, records = self.run_serial_asr_queue(150)
        errors = [value for value in outcomes if isinstance(value, Exception)]
        self.assertTrue(errors)
        self.assertTrue(all(isinstance(error, transport.NativeMediaTimeout) for error in errors))
        self.assertTrue(all(error.code == "TURN_TIMEOUT" for error in errors))
        self.assertEqual(self.clock.now(), 150)
        self.assertFalse(records[-1]["completed"])
        self.assertTrue(all(row["asrTimeout"] == 150 for row in records))

    def test_supplement_windows_reuse_remaining_budget_and_preserve_exact_scope(self):
        video = self.videos[0]
        video["durationSeconds"] = 300
        windows = [{"start": 10., "end": 14.}, {"start": 210., "end": 215.}]
        requests = []

        def transcribe(_manifest, request, check, *, asr_timeout, asr_deadline, asr_diagnostics):
            self.assertEqual(asr_deadline, 200)
            requests.append((deepcopy(request), asr_timeout))
            self.clock.advance(95)
            check()
            return self.subtitle(video, request["start"], request["end"])

        with patch.object(transport.time, "monotonic", self.clock.now), \
                patch.object(transport.media, "transcribe_segment", side_effect=transcribe), \
                patch.object(transport.media, "prefetch_subtitles", side_effect=AssertionError("full video outside scope")):
            segments, packet = transport._subtitle_material(self.manifest, 1, lambda: None,
                                                            stage_deadline=200, windows=windows)
        self.assertEqual([timeout for _, timeout in requests], [200, 105])
        self.assertEqual([(row["start"], row["end"]) for row, _ in requests], [(10., 14.), (210., 215.)])
        self.assertEqual(packet["authorizedWindows"], windows)
        self.assertEqual(len(segments), 2)
        self.assertEqual(self.clock.now(), 190)

    def test_under_one_second_cannot_round_up_and_submit_asr(self):
        with patch.object(transport.time, "monotonic", return_value=99.5), \
                patch.object(transport.media, "prefetch_subtitles") as fetched:
            with self.assertRaises(transport.NativeMediaTimeout):
                transport._subtitle_material(self.manifest, 1, lambda: None, stage_deadline=100)
        fetched.assert_not_called()


class TimeoutOriginTests(unittest.TestCase):
    def runner(self, admission):
        instance = object.__new__(workflow.NativeOnePassWorkflow)
        instance.phase_admission = SimpleNamespace(acquire=admission, peak=1)
        instance._workflow_lock = threading.RLock()
        instance.phase_metrics = []
        instance._deadline = lambda: 900
        instance.active = lambda: None
        instance.ctx = SimpleNamespace(checkpoint=lambda *_args: None)
        return instance

    def test_admitted_media_timeout_keeps_owned_metric_and_is_not_a_slot_timeout(self):
        clock = _Clock()

        @contextmanager
        def admit(*_args):
            yield {"phase": "source", "phaseQueueSeconds": .017333}

        runner = self.runner(admit)

        def prepare(*_args, **_kwargs):
            clock.advance(100.213325)
            raise TimeoutError("ASR 语音转写超时")

        runner._once_owned = Mock(side_effect=prepare)
        with patch.object(workflow.time, "monotonic", clock.now):
            with self.assertRaises(transport.NativeMediaTimeout) as caught:
                runner._once("read", {}, "onepass-read-video-3", lambda *_args: None, video={"episode": 3})
        self.assertEqual(caught.exception.timeout_origin, "local_media")
        self.assertNotIn("槽位", str(caught.exception))
        self.assertEqual(runner.phase_metrics[0]["phaseQueueSeconds"], .017333)
        self.assertEqual(runner.phase_metrics[0]["ownedStageSeconds"], 100.213325)
        runner._once_owned.assert_called_once()

    def test_only_pre_admission_timeout_is_attributed_to_a_slot(self):
        @contextmanager
        def reject(*_args):
            raise TimeoutError("等待模型阶段槽位超时")
            yield  # Make this a context manager that never admits work.

        runner = self.runner(reject)
        runner._once_owned = Mock()
        with self.assertRaises(RunnerError) as caught:
            runner._once("read", {}, "source", lambda *_args: None, video={"episode": 3})
        self.assertNotIsInstance(caught.exception, transport.NativeMediaTimeout)
        self.assertIn("槽位", str(caught.exception))
        self.assertFalse(runner.phase_metrics)
        runner._once_owned.assert_not_called()

    def test_native_media_timeout_never_sends_a_provider_request(self):
        client = object.__new__(transport.NativeGptMediaClient)
        client._require_active = lambda: None
        client._prepare = Mock(side_effect=TimeoutError("ASR subprocess exceeded wait"))
        client.direct = Mock()
        client.last_call_receipt = None
        with self.assertRaises(transport.NativeMediaTimeout):
            client.ask("read", output_schema={})
        client._prepare.assert_called_once()
        client.direct.ask.assert_not_called()
        self.assertIsNone(client.last_call_receipt)

    def test_task_deadline_remains_the_original_limit(self):
        runner = object.__new__(workflow.NativeOnePassWorkflow)
        runner.ctx = SimpleNamespace(deadline=150)
        runner.started, runner.seconds, runner.stage_seconds = 0, 3600, 900
        with patch.object(workflow.time, "monotonic", return_value=100):
            self.assertEqual(runner._deadline(), 150)
        with patch.object(workflow.time, "monotonic", return_value=149):
            self.assertEqual(runner._deadline(), 150)


if __name__ == "__main__":
    unittest.main(verbosity=2)
