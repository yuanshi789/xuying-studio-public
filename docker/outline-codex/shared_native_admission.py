"""Process-wide, work-conserving admission for native requests from all runs.

No request content or credentials enter this scheduler. The gateway retains
its independent configured request ceiling. Permits survive a caller's
cancellation until its owned HTTP worker has really exited.
"""
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
import math
import os
import threading
import time

PROFILE = 'native-run-fair-writer-first-admission-v2'


@dataclass(eq=False)
class _Ticket:
    run_id: str
    phase: str
    enqueued: float


class Lease:
    def __init__(self, scheduler, ticket, deadline, receipt):
        self.scheduler, self.ticket = scheduler, ticket
        self.deadline, self.receipt = deadline, receipt
        self.released = False

    def release(self):
        with self.scheduler.condition:
            if self.released:
                return
            self.released = True
            self.scheduler.active.remove(self.ticket)
            self.scheduler._clean_run(self.ticket.run_id)
            self.scheduler.condition.notify_all()

    def release_after_worker(self, worker):
        if worker is None or not worker.is_alive():
            self.release()
            return
        # A timed-out caller is not proof that an HTTP request has ended.
        # Keep its quota until that existing worker closes its owned sockets.
        def drain():
            worker.join()
            self.release()
        threading.Thread(target=drain, daemon=True, name='native-admission-drain').start()


class NativeAdmission:
    def __init__(self, capacity=8, *, clock=time.monotonic):
        if type(capacity) is not int or not 1 <= capacity <= 32:
            raise ValueError('native request capacity must be between one and 32')
        self.capacity, self.clock = capacity, clock
        self.condition = threading.Condition()
        self.queue, self.active = deque(), set()
        self.last_run, self.last_phases = None, {}
        self.peak = 0

    def snapshot(self):
        with self.condition:
            return {'profile': PROFILE, 'capacity': self.capacity, 'activeRequests': len(self.active),
                'queuedRequests': len(self.queue), 'peakActiveRequests': self.peak,
                'activeSourceRequests': sum(t.phase == 'source' for t in self.active),
                'activeWriterRequests': sum(t.phase == 'writer' for t in self.active)}

    def _clean_run(self, run):
        if not any(t.run_id == run for t in self.active) and not any(t.run_id == run for t in self.queue):
            self.last_phases.pop(run, None)

    def _selected(self):
        if len(self.active) >= self.capacity or not self.queue:
            return None
        runs = list(dict.fromkeys(t.run_id for t in self.queue))
        counts = {run: sum(t.run_id == run for t in self.active) for run in runs}
        smallest = min(counts.values())
        eligible = [run for run in runs if counts[run] == smallest]
        run = eligible[(eligible.index(self.last_run) + 1) % len(eligible)] if self.last_run in eligible else eligible[0]
        heads = {}
        for ticket in self.queue:
            if ticket.run_id == run:
                heads.setdefault(ticket.phase, ticket)
        # Keep cross-run fairness above, then finish available bodies and
        # their bounded repairs before growing this run's source backlog.
        # Reads still borrow every free slot when no writer is queued; the
        # bounded desktop pipeline replenishes sources as writers terminate.
        return heads.get('writer') or heads['source']

    def acquire(self, run_id, phase, deadline, check):
        if (not isinstance(run_id, str) or not run_id or phase not in {'source', 'writer'}
                or type(deadline) not in (int, float) or not math.isfinite(deadline) or not callable(check)):
            raise ValueError('invalid native admission contract')
        check()
        ticket = _Ticket(run_id, phase, self.clock())
        with self.condition:
            self.queue.append(ticket)
            self.condition.notify_all()
        admitted = False
        try:
            while True:
                check()
                with self.condition:
                    remaining = deadline - self.clock()
                    if remaining <= 0:
                        raise TimeoutError('native admission reached the original stage deadline')
                    if self._selected() is ticket:
                        self.queue.remove(ticket)
                        self.active.add(ticket)
                        self.peak = max(self.peak, len(self.active))
                        self.last_run, self.last_phases[run_id] = run_id, phase
                        admitted = True
                        receipt = {**self.snapshot(), 'phase': phase,
                            'runActiveRequestsAtAdmission': sum(t.run_id == run_id for t in self.active),
                            'queueSeconds': round(max(0., self.clock() - ticket.enqueued), 6),
                            'deadlineReset': False}
                        self.condition.notify_all()
                        return Lease(self, ticket, deadline, receipt)
                    self.condition.wait(min(.05, remaining))
        finally:
            if not admitted:
                with self.condition:
                    self.queue.remove(ticket)
                    self._clean_run(run_id)
                    self.condition.notify_all()


def configured_admission(environment=None):
    environment = os.environ if environment is None else environment
    value = environment.get('OUTLINE_NATIVE_CONCURRENCY', '8')
    if not isinstance(value, str) or value not in {str(n) for n in range(1, 33)}:
        raise ValueError('OUTLINE_NATIVE_CONCURRENCY must be an integer between 1 and 32')
    return NativeAdmission(int(value))


SHARED_NATIVE_ADMISSION = configured_admission()


@contextmanager
def owned_native_slot(client, timeout_seconds):
    from run_store import MAX_STAGE_TIMEOUT_SECONDS, RunnerError
    timeout = MAX_STAGE_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
        raise RunnerError('INVALID_TIMEOUT', '原生视频时间预算无效', 422)
    begun = time.monotonic()
    deadline = min(client.stage_deadline, begun + timeout, begun + MAX_STAGE_TIMEOUT_SECONDS)
    try:
        lease = SHARED_NATIVE_ADMISSION.acquire(client.context.run_id, client.admission_phase,
            deadline, client._require_active)
    except TimeoutError:
        raise RunnerError('TURN_TIMEOUT', '等待模型资源达到原阶段预算，未新增请求', 504) from None
    try:
        yield lease
    finally:
        lease.release_after_worker(client._worker)
