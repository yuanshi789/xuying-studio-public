"""Process-local admission for one provider/credential lane.

Only a caller's proven, closed overloaded response changes lane health.
No payload, key, stable credential hash or hidden reasoning is persisted.
Waiting uses the caller's original deadline and never reserves a model call.
This module never sends, retries, cancels or shortens an HTTP request.
"""
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
import math
import threading
import time
import uuid

PROFILE = 'shared-provider-overload-admission-v1'


@dataclass(eq=False)
class _Ticket:
    run_id: str


@dataclass
class _Lane:
    opaque_id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    queue: deque = field(default_factory=deque)
    active: int = 0
    peak: int = 0
    overload_streak: int = 0
    generation: int = 0
    recovering: bool = False
    cooldown_until: float = 0.0


class _Lease:
    def __init__(self, guard, lane, run_id, generation, receipt):
        self.guard, self.lane, self.run_id = guard, lane, run_id
        self.generation, self.receipt = generation, receipt
        self.noted = False

    def succeeded(self):
        self.guard._outcome(self, 'completed')

    def overloaded(self):
        """Call only after the strict owned zero-body overload classifier."""
        self.guard._outcome(self, 'proven_empty_overloaded_response')

    def failed(self):
        self.guard._outcome(self, 'other_failure')

    def retained(self):
        self.guard._outcome(self, 'retained_without_new_http')


class ProviderOverloadGuard:
    def __init__(self, *, normal_limit=2, cooldown_seconds=(30, 60, 120),
                 clock=time.monotonic):
        if type(normal_limit) is not int or normal_limit < 1:
            raise ValueError('invalid normal limit')
        if (not cooldown_seconds or any(type(value) not in (int, float)
                or not math.isfinite(value) or value < 0 for value in cooldown_seconds)):
            raise ValueError('invalid cooldowns')
        self.normal_limit = normal_limit
        self.cooldowns = tuple(cooldown_seconds)
        self.clock = clock
        self.condition = threading.Condition()
        # Credentials only participate in process-memory identity. Neither
        # this key nor a deterministic hash of it enters a receipt or log.
        self._lanes = {}

    def _lane(self, provider, credential):
        key = (provider, credential)
        hash(key)
        return self._lanes.setdefault(key, _Lane())

    def _public(self, lane):
        return {'profile': PROFILE, 'laneId': lane.opaque_id,
            'normalConcurrency': self.normal_limit,
            'effectiveConcurrency': 1 if lane.recovering else self.normal_limit,
            'activeRequests': lane.active, 'peakActiveRequests': lane.peak,
            'overloadStreak': lane.overload_streak, 'recovering': lane.recovering,
            'cooldownRemainingSeconds': round(max(0, lane.cooldown_until - self.clock()), 6)}

    def snapshot(self, provider, credential):
        with self.condition:
            return self._public(self._lane(provider, credential))

    @contextmanager
    def acquire(self, provider, credential, run_id, deadline, check):
        if (not isinstance(run_id, str) or not run_id or not callable(check)
                or type(deadline) not in (int, float) or not math.isfinite(deadline)):
            raise ValueError('invalid admission contract')
        queued = self.clock()
        ticket, admitted, lease = _Ticket(run_id), False, None
        with self.condition:
            lane = self._lane(provider, credential)
            lane.queue.append(ticket)
            self.condition.notify_all()
        try:
            while True:
                check()
                with self.condition:
                    now = self.clock()
                    remaining = deadline - now
                    if remaining <= 0:
                        raise TimeoutError('原模型阶段预算已到，未新增请求')
                    limit = 1 if lane.recovering else self.normal_limit
                    if (lane.queue[0] is ticket and lane.active < limit
                            and now >= lane.cooldown_until):
                        lane.queue.popleft()
                        lane.active += 1
                        lane.peak = max(lane.peak, lane.active)
                        receipt = {**self._public(lane), 'admission': 'admitted',
                            'halfOpenProbe': lane.recovering,
                            'providerQueueSeconds': round(max(0, now - queued), 6),
                            'deadlineReset': False}
                        lease = _Lease(self, lane, run_id, lane.generation, receipt)
                        admitted = True
                        self.condition.notify_all()
                        break
                    self.condition.wait(min(.05, remaining))
            yield lease
        finally:
            with self.condition:
                if admitted:
                    lane.active -= 1
                elif ticket in lane.queue:
                    lane.queue.remove(ticket)
                self.condition.notify_all()

    def _outcome(self, lease, outcome):
        with self.condition:
            if lease.noted:
                raise RuntimeError('admitted request outcome already recorded')
            lease.noted = True
            lane = lease.lane
            if outcome == 'proven_empty_overloaded_response':
                lane.generation += 1
                lane.overload_streak += 1
                lane.recovering = True
                cooldown = self.cooldowns[min(lane.overload_streak - 1, len(self.cooldowns) - 1)]
                lane.cooldown_until = max(lane.cooldown_until, self.clock() + cooldown)
                # Cooling is time-bounded, never a permanent per-run ban.
                # Per-stage retry counts and the unchanged stage/run deadline
                # remain the caller's authority for issuing another attempt.
                lease.receipt.update(cooldownScheduledSeconds=cooldown)
            elif outcome == 'completed' and lease.generation == lane.generation:
                # A stale sibling success from before the overload does not
                # undo a newer error. A successful half-open probe recovers.
                lane.overload_streak = 0
                lane.recovering = False
                lane.cooldown_until = 0.0
            lease.receipt.update(outcome=outcome,
                overloadStreakAfter=lane.overload_streak,
                recoveringAfter=lane.recovering,
                effectiveConcurrencyAfter=1 if lane.recovering else self.normal_limit)
            self.condition.notify_all()


# Only the guarded original-one-pass Chat path uses this shared singleton.
# Its PhaseAdmission still caps the complete workflow at four HTTP stages.
# Proven overload keeps the existing single-probe recovery and cooldowns.
SHARED_PROVIDER_GUARD = ProviderOverloadGuard(normal_limit=4)
