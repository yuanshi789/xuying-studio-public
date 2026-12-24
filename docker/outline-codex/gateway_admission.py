"""Bounded process-local quota shared by both gateway routes and endpoints."""
from collections import deque
import math
import threading
import time

DEFAULT_REQUEST_BYTES = 64 * 1024 * 1024
MAX_REQUEST_BYTES = 256 * 1024 * 1024
MAX_PENDING_BYTES = 1024 * 1024 * 1024


class AdmissionError(Exception):
    def __init__(self, reason, rejection_reason=None):
        super().__init__(reason)
        self.reason = reason
        self.rejection_reason = rejection_reason or reason


class Ticket:
    def __init__(self, size):
        self.size = size
        self.mode = None
        self.enqueued = None
        self.admitted = False
        self.released = False


class AccountAdmission:
    """Mode round-robin, FIFO within each mode; no automatic upstream retries.

    Reserve before reading a body to bound retained uploads as well as waiting
    requests. A reservation is not an upstream permit; slow uploads cannot
    block a ready request. All callers must release reservations in finally.
    """

    def __init__(self, capacity=2, max_queue=16, max_bytes=64 * 1024 * 1024,
                 timeout=300.0, max_request_bytes=DEFAULT_REQUEST_BYTES):
        if (type(capacity) is not int or not 1 <= capacity <= 32
                or type(max_queue) is not int or not 1 <= max_queue <= 128
                or type(max_bytes) is not int or not 1 <= max_bytes <= MAX_PENDING_BYTES
                or type(max_request_bytes) is not int or not 1 <= max_request_bytes <= MAX_REQUEST_BYTES
                or type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0):
            raise ValueError("Invalid gateway admission limits")
        self.capacity = capacity
        self.max_queue = max_queue
        self.max_bytes = max_bytes
        self.max_request_bytes = max_request_bytes
        self.timeout = timeout
        self.condition = threading.Condition()
        self.queues = {"extract": deque(), "replace": deque()}
        self.next_mode = "extract"
        self.in_flight = 0
        self.reserved = 0
        self.reserved_bytes = 0

    def reserve(self, size):
        if type(size) is not int or size <= 0:
            raise AdmissionError('invalid_request_size')
        if size > self.max_request_bytes:
            raise AdmissionError('request_too_large', 'request_bytes_exceeded')
        with self.condition:
            if self.reserved >= self.capacity + self.max_queue:
                raise AdmissionError("queue_full", 'request_slots_exhausted')
            if self.reserved_bytes + size > self.max_bytes:
                raise AdmissionError("queue_full", 'pending_bytes_exhausted')
            self.reserved += 1
            self.reserved_bytes += size
            return Ticket(size)

    def enqueue(self, ticket, mode):
        with self.condition:
            ticket.mode = mode
            ticket.enqueued = time.monotonic()
            self.queues[mode].append(ticket)
            self.condition.notify_all()
            return sum(map(len, self.queues.values()))

    def acquire(self, ticket, cancelled):
        with self.condition:
            while True:
                if cancelled():
                    raise AdmissionError("cancelled_while_queued")
                remaining = self.timeout - (time.monotonic() - ticket.enqueued)
                if remaining <= 0:
                    raise AdmissionError("queue_timeout")
                selected = (self.next_mode if self.queues[self.next_mode]
                            else ("replace" if self.next_mode == "extract" else "extract"))
                if (self.in_flight < self.capacity and self.queues[selected]
                        and self.queues[selected][0] is ticket):
                    self.queues[selected].popleft()
                    self.next_mode = "replace" if selected == "extract" else "extract"
                    ticket.admitted = True
                    self.in_flight += 1
                    self.condition.notify_all()
                    return self.in_flight, sum(map(len, self.queues.values()))
                self.condition.wait(min(0.1, remaining))

    def release(self, ticket):
        with self.condition:
            if ticket.released:
                return
            ticket.released = True
            if ticket.admitted:
                self.in_flight -= 1
            elif ticket.mode is not None:
                self.queues[ticket.mode].remove(ticket)
            self.reserved -= 1
            self.reserved_bytes -= ticket.size
            self.condition.notify_all()
