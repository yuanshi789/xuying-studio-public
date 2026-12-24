"""Behavioral tests of the real desktop reader/writer coordinator; no model calls."""
from concurrent.futures import ThreadPoolExecutor
import threading
import time
import unittest

from desktop_agent_workflow import DesktopWorkflow
from run_store import RunCancelled, RunnerError


def wait_for(check):
    deadline = time.monotonic() + 3
    while not check():
        if time.monotonic() >= deadline:
            raise AssertionError('pipeline state did not converge')
        time.sleep(.005)


class Flow:
    run_original_pipeline = DesktopWorkflow.run_original_pipeline
    pipeline_failure = DesktopWorkflow.pipeline_failure

    def __init__(self, count=16):
        self.expected = list(range(1, count + 1))
        self.lock = threading.RLock()
        self.sources, self.body_records, self.errors = {}, {}, []
        self.repairs = []
        self.read_started, self.read_finished, self.write_started = [], set(), []
        self.read_gates, self.write_gates = {}, {}
        self.read_failures, self.write_failures = set(), set()
        self.cancelled = threading.Event()
        self.bootstrap_observations = []
        self.active_readers, self.active_writers = 0, 0
        self.peak_readers, self.peak_writers, self.peak_lead = 0, 0, 0
        self.finished = set()

    def active(self):
        if self.cancelled.is_set():
            raise RunCancelled()

    def gated(self, gate):
        while gate is not None and not gate.wait(.01):
            self.active()
        self.active()

    def publish(self, *args, **kwargs):
        pass

    def read_episode(self, episode):
        self.active()
        with self.lock:
            self.read_started.append(episode)
            self.active_readers += 1
            self.peak_readers = max(self.peak_readers, self.active_readers)
            self.peak_lead = max(self.peak_lead, len(set(self.read_started) - self.finished))
        try:
            self.gated(self.read_gates.get(episode))
            if episode in self.read_failures:
                with self.lock:
                    self.finished.add(episode)
                raise RunnerError('TURN_TIMEOUT', 'synthetic read timeout', 504)
            with self.lock:
                self.sources[episode] = {'episode': episode}
        finally:
            with self.lock:
                self.read_finished.add(episode)
                self.active_readers -= 1

    def write_batch(self, episodes):
        episode, = episodes
        self.active()
        with self.lock:
            self.write_started.append(episode)
            self.bootstrap_observations.append(set(self.expected[:6]) <= self.read_finished)
            self.active_writers += 1
            self.peak_writers = max(self.peak_writers, self.active_writers)
        try:
            self.gated(self.write_gates.get(episode))
            if episode in self.write_failures:
                raise RunnerError('TURN_TIMEOUT', 'synthetic writer timeout', 504)
            with self.lock:
                self.body_records[episode] = {'episode': episode}
        finally:
            with self.lock:
                self.finished.add(episode)
                self.active_writers -= 1

    def release(self):
        for event in (*self.read_gates.values(), *self.write_gates.values()):
            event.set()


class PipelineSchedulingTests(unittest.TestCase):
    def test_opening_six_are_a_barrier_and_final_single_episode_is_written(self):
        flow = Flow(7)
        flow.read_gates[6] = threading.Event()
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(flow.run_original_pipeline)
            try:
                wait_for(lambda: set(range(1, 7)) <= set(flow.read_started))
                self.assertEqual(flow.write_started, [])
                self.assertNotIn(7, flow.read_started)
                flow.release()
                future.result(3)
            finally:
                flow.release()
        self.assertEqual(set(flow.body_records), set(flow.expected))
        self.assertTrue(all(flow.bootstrap_observations))

    def test_slow_writers_bound_total_source_lead_including_active_reads(self):
        flow = Flow(50)
        gate = threading.Event()
        flow.write_gates = {ep: gate for ep in flow.expected}
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(flow.run_original_pipeline)
            try:
                wait_for(lambda: len(flow.read_started) == 8 and len(flow.write_started) == 6)
                self.assertEqual(len(flow.body_records), 0)
                self.assertFalse(future.done())
                gate.set()
                future.result(3)
            finally:
                gate.set()
        self.assertEqual(set(flow.body_records), set(flow.expected))
        self.assertLessEqual(flow.peak_lead, 8)
        self.assertLessEqual(flow.peak_writers, 6)
        self.assertLessEqual(flow.peak_readers, 4)

    def test_writer_success_or_failure_wakes_reads_while_other_reads_are_blocked(self):
        for failure in (False, True):
            with self.subTest(failure=failure):
                flow = Flow(10)
                other_writers = threading.Event()
                first_writer = threading.Event()
                flow.write_gates = {ep: other_writers for ep in flow.expected}
                flow.write_gates[1] = first_writer
                flow.read_gates = {7: threading.Event(), 8: threading.Event()}
                if failure:
                    flow.write_failures.add(1)
                with ThreadPoolExecutor(max_workers=1) as pool:
                    future = pool.submit(flow.run_original_pipeline)
                    try:
                        wait_for(lambda: len(flow.read_started) == 8 and len(flow.write_started) == 6)
                        first_writer.set()
                        wait_for(lambda: 9 in flow.read_started)
                        self.assertNotIn(7, flow.read_finished)
                        self.assertNotIn(8, flow.read_finished)
                        flow.release()
                        future.result(3)
                    finally:
                        flow.release()
                self.assertEqual(set(flow.body_records), set(flow.expected) - ({1} if failure else set()))
                self.assertEqual(len(flow.errors), int(failure))

    def test_read_timeout_does_not_block_opening_barrier_or_later_episodes(self):
        flow = Flow(125)
        flow.read_failures = {2, 64, 122}
        flow.run_original_pipeline()
        self.assertEqual(set(flow.body_records), set(flow.expected) - flow.read_failures)
        self.assertEqual({row['episode'] for row in flow.errors}, flow.read_failures)
        self.assertLessEqual(flow.peak_lead, 8)
        self.assertTrue(all(flow.bootstrap_observations))

    def test_all_failed_sources_and_short_runs_finish_without_deadlock(self):
        for count in (0, 1, 3, 6, 9):
            with self.subTest(count=count):
                flow = Flow(count)
                flow.read_failures = set(flow.expected)
                flow.run_original_pipeline()
                self.assertEqual(len(flow.errors), count)
                self.assertEqual(flow.write_started, [])
        flow = Flow(1)
        flow.run_original_pipeline()
        self.assertEqual(set(flow.body_records), {1})

    def test_stop_drains_owned_workers_without_launching_remaining_season(self):
        flow = Flow(125)
        gate = threading.Event()
        flow.write_gates = {ep: gate for ep in flow.expected}
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(flow.run_original_pipeline)
            wait_for(lambda: len(flow.read_started) == 8 and len(flow.write_started) == 6)
            flow.cancelled.set()
            with self.assertRaises(RunCancelled):
                future.result(3)
        self.assertEqual(flow.active_readers, 0)
        self.assertEqual(flow.active_writers, 0)
        self.assertEqual(len(flow.read_started), 8)
        self.assertEqual(flow.errors, [])


if __name__ == '__main__':
    unittest.main()
