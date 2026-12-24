"""Admission is transport scheduling, never model retry or content rewriting."""
from concurrent.futures import ThreadPoolExecutor
import sys
from pathlib import Path
import threading
import unittest

sys.path.insert(0, str(Path(__file__).parents[1]))
from gateway_admission import AccountAdmission, AdmissionError


class AdmissionTests(unittest.TestCase):
    def queued(self, queue, mode="extract", size=10):
        ticket = queue.reserve(size)
        queue.enqueue(ticket, mode)
        self.addCleanup(queue.release, ticket)
        return ticket

    def test_shared_capacity_and_mode_fairness_with_fifo(self):
        queue = AccountAdmission(capacity=1)
        first = self.queued(queue)
        second = self.queued(queue)
        third = self.queued(queue, "replace")
        fourth = self.queued(queue, "replace")
        self.assertEqual((1, 3), queue.acquire(first, lambda: False))
        order = []
        lock = threading.Lock()

        def consume(ticket):
            active, _ = queue.acquire(ticket, lambda: False)
            with lock:
                self.assertEqual(1, active)
                order.append(ticket)
            queue.release(ticket)

        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [pool.submit(consume, ticket) for ticket in (second, third, fourth)]
            queue.release(first)
            for future in futures:
                future.result(timeout=2)
        self.assertEqual([third, second, fourth], order)
        self.assertEqual((0, 0, 0), (queue.in_flight, queue.reserved, queue.reserved_bytes))

    def test_unready_upload_does_not_block_a_ready_request(self):
        queue = AccountAdmission(capacity=2)
        upload = queue.reserve(10)
        self.addCleanup(queue.release, upload)
        first, second = self.queued(queue), self.queued(queue)
        self.assertEqual(1, queue.acquire(first, lambda: False)[0])
        self.assertEqual(2, queue.acquire(second, lambda: False)[0])
        queue.release(first)
        queue.release(first)
        self.assertEqual(1, queue.in_flight)

    def test_reservation_limits_bound_upload_bytes_and_count(self):
        queue = AccountAdmission(capacity=1, max_queue=1, max_bytes=20)
        first = queue.reserve(15)
        self.addCleanup(queue.release, first)
        with self.assertRaisesRegex(AdmissionError, "queue_full"):
            queue.reserve(6)
        second = queue.reserve(5)
        self.addCleanup(queue.release, second)
        with self.assertRaisesRegex(AdmissionError, "queue_full"):
            queue.reserve(1)
        queue.release(first)
        self.assertEqual((1, 5), (queue.reserved, queue.reserved_bytes))

    def test_cancelled_queue_head_leaves_no_ghost_admission(self):
        queue = AccountAdmission(capacity=1)
        first = self.queued(queue)
        second = self.queued(queue)
        with self.assertRaisesRegex(AdmissionError, "cancelled_while_queued"):
            queue.acquire(first, lambda: True)
        queue.release(first)
        self.assertEqual((1, 0), queue.acquire(second, lambda: False))

    def test_timed_out_waiter_cannot_consume_a_permit(self):
        queue = AccountAdmission(capacity=1, timeout=0.02)
        active = self.queued(queue)
        queue.acquire(active, lambda: False)
        waiting = self.queued(queue, "replace")
        with self.assertRaisesRegex(AdmissionError, "queue_timeout"):
            queue.acquire(waiting, lambda: False)
        queue.release(waiting)
        self.assertEqual(1, queue.in_flight)
        queue.release(active)
        self.assertEqual((0, 0, 0), (queue.in_flight, queue.reserved, queue.reserved_bytes))

    def test_non_finite_limits_are_rejected(self):
        for kwargs in ({"capacity": 0}, {"max_queue": 0}, {"max_bytes": 0},
                       {"timeout": float("nan")}, {"timeout": float("inf")}, {"timeout": -1}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                AccountAdmission(**kwargs)

    def test_one_gib_reservation_preserves_individual_and_aggregate_bounds(self):
        mib = 1024 * 1024
        queue = AccountAdmission(capacity=16, max_bytes=1024 * mib,
                                 max_request_bytes=256 * mib)
        held = [queue.reserve(64 * mib) for _ in range(16)]
        try:
            self.assertEqual(queue.reserved_bytes, 1024 * mib)
            with self.assertRaises(AdmissionError) as full:
                queue.reserve(1)
            self.assertEqual(full.exception.rejection_reason, 'pending_bytes_exhausted')
            with self.assertRaises(AdmissionError) as too_large:
                queue.reserve(256 * mib + 1)
            self.assertEqual(too_large.exception.rejection_reason, 'request_bytes_exceeded')
            queue.release(held.pop())
            replacement = queue.reserve(64 * mib)
            held.append(replacement)
            self.assertEqual(queue.reserved_bytes, 1024 * mib)
        finally:
            for ticket in held:
                queue.release(ticket)
        self.assertEqual((queue.in_flight, queue.reserved, queue.reserved_bytes), (0, 0, 0))
        with self.assertRaises(ValueError):
            AccountAdmission(max_bytes=1024 * mib + 1)


if __name__ == "__main__":
    unittest.main()
