"""Separate bounded queue waiting from one owned HTTP/retry budget.

Activation occurs once after provider admission. Never resets on a retry,
never changes global/run deadlines, and never alters response completion rules.
"""
import math
import threading
import time

PROFILE = 'provider-admitted-owned-budget-v1'

class ModelOwnedBudget:
    def __init__(self, *, queue_deadline, global_deadline, owned_seconds, clock=time.monotonic):
        for value in (queue_deadline, global_deadline, owned_seconds):
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError('invalid owned model budget')
        if owned_seconds <= 0 or owned_seconds > 900:
            raise ValueError('owned budget must remain within existing 900-second limit')
        self.queue_deadline = min(queue_deadline, global_deadline)
        self.global_deadline, self.owned_seconds, self.clock = global_deadline, owned_seconds, clock
        self.started = self.owned_deadline = None
        self.lock = threading.RLock()

    @property
    def deadline(self):
        with self.lock:
            return self.queue_deadline if self.owned_deadline is None else self.owned_deadline

    def admit(self):
        with self.lock:
            current = self.clock()
            if current >= self.deadline:
                raise TimeoutError('original queue or owned model deadline expired')
            if self.owned_deadline is None:
                self.started = current
                self.owned_deadline = min(self.global_deadline, current + self.owned_seconds)
            return self.owned_deadline

    def receipt(self):
        with self.lock:
            return {'ownedBudgetProfile': PROFILE, 'ownedBudgetActivated': self.owned_deadline is not None,
                'ownedBudgetSeconds': self.owned_seconds,
                'ownedBudgetRemainingSeconds': round(max(0, self.deadline - self.clock()), 6),
                'globalDeadlinePreserved': True, 'retryDeadlineReset': False}
