"""Shared native request fairness, cancellation and slot lifetime; no model calls."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from shared_native_admission import NativeAdmission, owned_native_slot
import shared_native_admission as shared
from run_store import RunCancelled, RunnerError


def wait_for(check):
    deadline = time.monotonic() + 3
    while not check():
        if time.monotonic() >= deadline:
            raise AssertionError('scheduler state did not converge')
        time.sleep(.005)


def acquire(scheduler, run='run-a', phase='source', **kwargs):
    return scheduler.acquire(run, phase, kwargs.get('deadline', time.monotonic()+5), kwargs.get('check', lambda: None))


class AdmissionTests(unittest.TestCase):
    def test_configured_capacity_defaults_to_eight_and_accepts_supported_tiers(self):
        self.assertEqual(shared.configured_admission({}).capacity, 8)
        for capacity in (1, 8, 16, 32):
            with self.subTest(capacity=capacity):
                scheduler = shared.configured_admission({'OUTLINE_NATIVE_CONCURRENCY': str(capacity)})
                leases = [acquire(scheduler) for _ in range(capacity)]
                self.assertEqual(scheduler.snapshot()['activeRequests'], capacity)
                for lease in leases:
                    lease.release()

    def test_configured_capacity_rejects_invalid_values_instead_of_resetting(self):
        for value in ('', '0', '33', '-1', '1.5', '16 ', ' 16', '+16', '016', 'true', None, True, 16):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'OUTLINE_NATIVE_CONCURRENCY'):
                shared.configured_admission({'OUTLINE_NATIVE_CONCURRENCY': value})
        for value in (0, 33, True, 16.0, '16'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                NativeAdmission(value)

    def test_sixteen_slots_are_shared_equally_by_eight_waiting_runs(self):
        scheduler = shared.configured_admission({'OUTLINE_NATIVE_CONCURRENCY': '16'})
        held = [acquire(scheduler, 'initial-holder') for _ in range(16)]
        entered, lock, release = [], threading.Lock(), threading.Event()
        def contender(run, phase):
            lease = acquire(scheduler, run, phase)
            try:
                with lock:
                    entered.append((run, phase))
                self.assertTrue(release.wait(4))
            finally:
                lease.release()
        with ThreadPoolExecutor(max_workers=32) as executor:
            futures = [executor.submit(contender, f'run-{run}', phase)
                for run in range(8) for phase in ('source', 'writer') for _ in range(2)]
            try:
                wait_for(lambda: scheduler.snapshot()['queuedRequests'] == 32)
                for lease in held:
                    lease.release()
                wait_for(lambda: len(entered) == 16)
                self.assertEqual({run: sum(item[0] == run for item in entered)
                    for run in {item[0] for item in entered}}, {f'run-{run}': 2 for run in range(8)})
                self.assertEqual([phase for _, phase in entered], ['writer'] * 16)
                self.assertEqual(scheduler.snapshot()['queuedRequests'], 16)
            finally:
                release.set()
                for lease in held:
                    lease.release()
            for future in futures:
                future.result(3)
        self.assertEqual(scheduler.snapshot()['peakActiveRequests'], 16)
        self.assertEqual(scheduler.snapshot()['activeRequests'], 0)
        self.assertEqual(scheduler.snapshot()['queuedRequests'], 0)

    def test_single_phase_borrows_all_eight_without_an_empty_reserved_slot(self):
        scheduler = NativeAdmission()
        leases = [acquire(scheduler) for _ in range(8)]
        self.assertEqual(scheduler.snapshot()['activeRequests'], 8)
        for lease in leases:
            lease.release(); lease.release()
        self.assertEqual(scheduler.snapshot()['activeRequests'], 0)

    def test_two_runs_share_capacity_and_prioritize_ready_writers(self):
        scheduler = NativeAdmission(8)
        blockers = [acquire(scheduler) for _ in range(8)]
        entered, releases = [], []
        lock = threading.Lock()
        def contender(run, phase):
            lease = acquire(scheduler, run, phase)
            with lock:
                entered.append((run, phase)); releases.append(lease)
        with ThreadPoolExecutor(max_workers=20) as executor:
            futures = [executor.submit(contender, run, phase)
                for run in ('run-a', 'run-b') for phase in ('source','writer') for _ in range(5)]
            wait_for(lambda: scheduler.snapshot()['queuedRequests'] == 20)
            for lease in blockers: lease.release()
            wait_for(lambda: len(entered) == 8)
            self.assertEqual(sum(run == 'run-a' for run, phase in entered), 4)
            self.assertEqual(sum(phase == 'writer' for run, phase in entered), 8)
            while not all(f.done() for f in futures):
                with lock:
                    batch, releases[:] = list(releases), []
                for lease in batch: lease.release()
                time.sleep(.005)
            for future in futures: future.result()
            for lease in releases: lease.release()
        self.assertEqual(scheduler.snapshot()['peakActiveRequests'], 8)
        self.assertEqual(scheduler.snapshot()['activeRequests'], 0)
        self.assertEqual(scheduler.snapshot()['queuedRequests'], 0)

    def test_three_runs_rotate_without_starving_the_third(self):
        scheduler = NativeAdmission(1)
        blocker = acquire(scheduler, 'blocker')
        entered = []
        def contender(run):
            lease = acquire(scheduler, run, 'writer'); entered.append(run)
            lease.release()
        with ThreadPoolExecutor(max_workers=9) as executor:
            futures = [executor.submit(contender, run) for run in ('a','b','c') for _ in range(3)]
            wait_for(lambda: scheduler.snapshot()['queuedRequests'] == 9)
            blocker.release()
            for future in futures: future.result(3)
        self.assertEqual(entered[:3], ['a','b','c'])

    def test_a_waiting_writer_receives_next_free_slot_while_readers_are_busy(self):
        scheduler = NativeAdmission(2)
        held = [acquire(scheduler), acquire(scheduler)]
        with ThreadPoolExecutor(max_workers=2) as executor:
            reader = executor.submit(acquire, scheduler)
            wait_for(lambda: scheduler.snapshot()['queuedRequests'] == 1)
            writer = executor.submit(acquire, scheduler, 'run-a', 'writer')
            wait_for(lambda: scheduler.snapshot()['queuedRequests'] == 2)
            held.pop().release()
            writing = writer.result(2)
            self.assertFalse(reader.done())
            held.pop().release()
            reading = reader.result(2)
            writing.release(); reading.release()

    def test_queued_repair_wins_even_when_writers_already_outnumber_readers(self):
        scheduler = NativeAdmission(8)
        held = [acquire(scheduler, 'run-a', 'writer') for _ in range(7)]
        held.append(acquire(scheduler, 'run-a', 'source'))
        with ThreadPoolExecutor(max_workers=2) as executor:
            reader = executor.submit(acquire, scheduler)
            wait_for(lambda: scheduler.snapshot()['queuedRequests'] == 1)
            repair = executor.submit(acquire, scheduler, 'run-a', 'writer')
            wait_for(lambda: scheduler.snapshot()['queuedRequests'] == 2)
            held.pop().release()
            repairing = repair.result(2)
            self.assertFalse(reader.done())
            repairing.release()
            reading = reader.result(2)
            reading.release()
        for lease in held:
            lease.release()
        self.assertEqual(scheduler.snapshot()['activeRequests'], 0)

    def test_cancelled_or_expired_waiter_never_consumes_a_slot(self):
        scheduler = NativeAdmission(1); held = acquire(scheduler)
        cancelled = threading.Event()
        def check():
            if cancelled.is_set(): raise RunCancelled()
        with ThreadPoolExecutor(max_workers=1) as executor:
            waiting = executor.submit(acquire, scheduler, 'run-b', 'writer', check=check)
            wait_for(lambda: scheduler.snapshot()['queuedRequests'] == 1);cancelled.set()
            with self.assertRaises(RunCancelled): waiting.result(2)
        with self.assertRaises(TimeoutError): acquire(scheduler, deadline=time.monotonic()+.025)
        self.assertEqual(scheduler.snapshot()['queuedRequests'], 0)
        self.assertEqual(scheduler.snapshot()['activeRequests'], 1)
        held.release()

    def test_cancelled_http_keeps_slot_until_the_real_worker_exits(self):
        scheduler = NativeAdmission(1);lease = acquire(scheduler)
        stop = threading.Event();worker = threading.Thread(target=stop.wait);worker.start()
        lease.release_after_worker(worker)
        self.assertEqual(scheduler.snapshot()['activeRequests'], 1)
        stop.set();worker.join(2)
        wait_for(lambda: scheduler.snapshot()['activeRequests'] == 0)

    def test_waiting_does_not_enter_the_body_or_extend_original_deadline(self):
        scheduler = NativeAdmission(1);held = acquire(scheduler);body = []
        deadline = time.monotonic()+.05
        client = SimpleNamespace(context=SimpleNamespace(run_id='run-b'), admission_phase='writer',
            stage_deadline=deadline, _require_active=lambda: None, _worker=None)
        with patch.object(shared, 'SHARED_NATIVE_ADMISSION', scheduler):
            with self.assertRaises(RunnerError) as error:
                with owned_native_slot(client, 900):body.append('reserved-model-call')
        self.assertEqual(error.exception.code,'TURN_TIMEOUT');self.assertEqual(body,[])
        self.assertEqual(client.stage_deadline,deadline)
        held.release()

    def test_owner_exception_releases_permit_and_receipt_has_no_credentials(self):
        scheduler=NativeAdmission(1)
        client=SimpleNamespace(context=SimpleNamespace(run_id='run-a'),admission_phase='writer',
            stage_deadline=time.monotonic()+5,_require_active=lambda:None,_worker=None)
        with patch.object(shared,'SHARED_NATIVE_ADMISSION',scheduler):
            with self.assertRaisesRegex(ValueError,'preflight'):
                with owned_native_slot(client,3) as lease:
                    self.assertFalse(lease.receipt['deadlineReset'])
                    self.assertNotIn('run-a', str(lease.receipt))
                    raise ValueError('preflight')
        self.assertEqual(scheduler.snapshot()['activeRequests'],0)


if __name__=='__main__':unittest.main()
