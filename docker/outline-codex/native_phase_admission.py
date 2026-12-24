"""FIFO phases with one source slot reserved until every source is terminal."""
from collections import deque
from contextlib import contextmanager
import threading
import time


class PhaseAdmission:
    def __init__(self, capacity=4, *, pending_sources=()):
        if capacity != 4:
            raise ValueError('新流程全局模型并发固定为4')
        self.capacity = capacity
        self.condition = threading.Condition()
        self.queues = {'source': deque(), 'writer': deque()}
        self.next_phase = 'source'
        self.active = 0
        self.peak = 0
        self.active_by_phase = {'source': 0, 'writer': 0}
        sources = tuple(pending_sources)
        if (any(type(episode) is not int or episode <= 0 for episode in sources)
                or len(set(sources)) != len(sources)):
            raise ValueError('待取证集号须为不重复的正整数')
        self.pending_sources = set(sources)

    def source_terminal(self, episode):
        """A primary read and its optional supplement share this lifecycle."""
        with self.condition:
            if episode not in self.pending_sources:
                raise ValueError('源终态集号不在当前待取证集合')
            self.pending_sources.remove(episode)
            self.condition.notify_all()

    def _eligible(self, phase):
        writer_limit = self.capacity - int(bool(self.pending_sources))
        return (bool(self.queues[phase]) and self.active < self.capacity
                and (phase == 'source' or self.active_by_phase['writer'] < writer_limit))

    def _selected(self):
        if self._eligible(self.next_phase):
            return self.next_phase
        other = 'writer' if self.next_phase == 'source' else 'source'
        return other if self._eligible(other) else None

    @contextmanager
    def acquire(self, phase, deadline, check):
        if phase not in self.queues:
            raise ValueError('无效模型阶段')
        ticket = object()
        queued = time.monotonic()
        admitted = False
        with self.condition:
            self.queues[phase].append(ticket)
            self.condition.notify_all()
        try:
            while True:
                check()
                with self.condition:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError('等待模型阶段槽位超时')
                    selected = self._selected()
                    if selected == phase and self.queues[phase][0] is ticket:
                        self.queues[phase].popleft()
                        self.active += 1; self.peak = max(self.peak, self.active)
                        self.active_by_phase[phase] += 1
                        self.next_phase = 'writer' if phase == 'source' else 'source'
                        metric = {'phase': phase, 'phaseQueueSeconds': round(time.monotonic() - queued, 6),
                            'sourcePendingCountAtAdmission': len(self.pending_sources),
                            'writerCapacityAtAdmission': self.capacity - int(bool(self.pending_sources)),
                            'activeSourceAtAdmission': self.active_by_phase['source'],
                            'activeWriterAtAdmission': self.active_by_phase['writer']}
                        admitted = True
                        self.condition.notify_all()
                        break
                    self.condition.wait(min(.05, remaining))
            yield metric
        finally:
            with self.condition:
                if admitted:
                    self.active -= 1
                    self.active_by_phase[phase] -= 1
                elif ticket in self.queues[phase]:
                    self.queues[phase].remove(ticket)
                self.condition.notify_all()
