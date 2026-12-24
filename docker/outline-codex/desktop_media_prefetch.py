"""Bounded speculative preparation of the writer's unchanged original strips.

No model call, source judgment, name selection or alternative media is produced.
The existing frame/strip tools own cache validation and atomic cache writes.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import threading
import time

from run_store import RunCancelled


_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix='desktop-media-prefetch')


def local_strip_plans(observations, videos, name_count=0):
    """The original selection and float arithmetic, shared with foreground use."""
    scene_plans = []
    for observation in observations:
        episode, scenes = observation['episode'], observation['scenes']
        selected = sorted({0, len(scenes) // 2, len(scenes) - 1})
        scene_plans.extend((episode, scenes[index]['start'], scenes[index]['end'], 8,
            '本集原读scene实际时段的全画面时序抽样') for index in selected)
    local_budget = max(1, 5 - name_count)
    if len(scene_plans) > local_budget:
        scene_plans = [scene_plans[round(index * (len(scene_plans) - 1) / (local_budget - 1))]
            for index in range(local_budget)] if local_budget > 1 else scene_plans[:1]
    tail_episode = max(row['episode'] for row in observations)
    duration = videos[tail_episode]['durationSeconds']
    end = duration - min(.1, duration / 10)
    tail_plan = (tail_episode, max(0.0, end - 7.5), end, 16,
        '本集最后7.5秒全画面连续抽样，用于结尾动作及是否完成，不代表全片认证')
    return [*scene_plans, tail_plan]


class PrefetchYield(Exception):
    """Foreground owns this work now, or this speculative worker is closing."""


class MediaPrefetch:
    """One owned future/run, four pending episodes/run, two workers/process.

    `candidates` selects from existing admitted sources; it never waits for more
    sources. Source completion notifications and writers never wait for media.
    Lock order is coordinator -> workflow. Call notify/claim outside workflow's
    lock. Future callbacks finish ownership before close can return.
    """
    def __init__(self, run_id, log_path, candidates, prepare, active, valid, *, queue_size=4):
        if type(queue_size) is not int or not 1 <= queue_size <= 4:
            raise ValueError('media prefetch queue requires 1 to 4 episodes')
        self.run_id, self.log_path = run_id, log_path
        self.candidates, self.prepare, self.active, self.valid = candidates, prepare, active, valid
        self.queue_size = queue_size
        self.condition = threading.Condition(threading.RLock())
        self.log_lock = threading.Lock()
        self.queue, self.attempted, self.claimed = [], set(), set()
        self.future, self.item = None, None
        self.closed, self.cancelled = False, None

    def record(self, event, **details):
        row = {'event': event, 'runId': self.run_id,
            'at': datetime.now(timezone.utc).isoformat(), 'monotonicSeconds': time.monotonic(), **details}
        try:
            with self.log_lock, self.log_path.open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(row, ensure_ascii=False, separators=(',', ':')) + '\n')
        except OSError:
            # Telemetry is not a prerequisite for the original writer/cache.
            pass

    @staticmethod
    def identity(item):
        return {name: item[name] for name in ('episode', 'videoSha256', 'observationSha256')}

    def _fill_locked(self):
        excluded = self.attempted | ({self.item['key']} if self.item else set())
        selected = self.candidates(excluded, self.claimed, self.queue_size)
        old_keys, new_keys = {row['key'] for row in self.queue}, {row['key'] for row in selected}
        for row in self.queue:
            if row['key'] not in new_keys:
                self.record('dequeued', **self.identity(row), reason='foreground-or-source-order')
        for row in selected:
            if row['key'] not in old_keys:
                self.record('queued', **self.identity(row), stripCount=len(row['plans']))
        self.queue = selected

    def _start_locked(self):
        if self.closed or self.future is not None or not self.queue:
            return
        item = self.queue.pop(0)
        self.item = item
        self.future = _POOL.submit(self._execute, item)
        self.future.add_done_callback(self._finished)

    def _schedule_locked(self):
        try:
            self._fill_locked()
            self._start_locked()
        except RunCancelled as error:
            self.cancelled, self.closed = error, True
            self._drop_queue_locked()
            raise
        except Exception as error:
            # A scheduler/cache-preparation defect disables speculation only;
            # ownership of any existing future remains until its callback ends.
            self.closed = True
            self._drop_queue_locked()
            self.record('scheduling-failed', errorType=type(error).__name__, message=str(error)[:500])

    def _check(self, item):
        # The original tool checks run cancellation before this local boundary.
        with self.condition:
            if self.closed or item['episode'] in self.claimed:
                raise PrefetchYield()
            if not self.valid(item):
                raise PrefetchYield('source binding changed')

    def _execute(self, item):
        self.active()
        self._check(item)
        self.record('started', **self.identity(item), plans=item['plans'])
        started = time.monotonic()
        strips = self.prepare(item, lambda: self._check(item))
        self.active()
        self._check(item)
        self.record('ready', **self.identity(item),
            elapsedSeconds=time.monotonic() - started, strips=strips)

    def _finished(self, future):
        with self.condition:
            item = self.item
            if future.cancelled():
                self.record('cancelled', **self.identity(item), reason='queued-future-cancelled')
            else:
                try:
                    future.result()
                except RunCancelled as error:
                    self.cancelled = error
                    self.closed = True
                    self.record('cancelled', **self.identity(item), reason='run-cancelled')
                except PrefetchYield as error:
                    self.record('yielded', **self.identity(item),
                        reason=str(error) or ('closing' if self.closed else 'foreground'))
                except Exception as error:
                    # This cache optimization never changes the foreground
                    # failure policy. The normal writer will prepare the media.
                    self.record('failed', **self.identity(item),
                        errorType=type(error).__name__, message=str(error)[:500])
            self.attempted.add(item['key'])
            self.future, self.item = None, None
            try:
                if not self.closed:
                    self._schedule_locked()
                else:
                    self._drop_queue_locked()
            except RunCancelled:
                # Preserved in self.cancelled for foreground/close propagation.
                pass
            finally:
                self.condition.notify_all()

    def notify(self):
        with self.condition:
            if self.cancelled is not None:
                raise self.cancelled
            if not self.closed:
                self._schedule_locked()

    def claim(self, episodes):
        with self.condition:
            if self.cancelled is not None:
                raise self.cancelled
            self.claimed.update(episodes)
            self.record('writer-start', episodes=list(episodes))
            if not self.closed:
                self._schedule_locked()

    def _drop_queue_locked(self):
        for row in self.queue:
            self.record('cancelled', **self.identity(row), reason='queued-close')
        self.queue.clear()

    def close(self):
        with self.condition:
            self.closed = True
            self._drop_queue_locked()
            if self.future is not None:
                self.future.cancel()
            # No timeout: quiescent must mean the last per-frame decode exited.
            # Running ffmpeg retains the original bounded subprocess timeout.
            while self.future is not None:
                self.condition.wait()
            if self.cancelled is not None:
                raise self.cancelled
