"""Offline scheduling/cancellation tests; no model or production task calls."""
from copy import deepcopy
import json
import hashlib
from pathlib import Path
import sys
import shutil
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

RUNTIME = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(RUNTIME))
import desktop_agent_workflow as workflow
import desktop_media_prefetch as prefetch
import desktop_outline_tools
import validation as v
from run_store import RunCancelled, RunnerError


def wait_until(check, timeout=3):
    until = time.monotonic() + timeout
    while not check():
        if time.monotonic() >= until:
            raise AssertionError('condition did not complete')
        threading.Event().wait(.005)


def item(episode, revision='a'):
    return {'key': ('run', episode, 'v' * 64, revision * 64), 'episode': episode,
        'videoSha256': 'v' * 64, 'observationSha256': revision * 64,
        'plans': [(episode, 0.0, 1.0, 8, 'scene')]}


class Harness:
    def __init__(self, path, prepare, active=lambda: None):
        self.available = {}
        self.guard = threading.RLock()
        def candidates(excluded, claimed, limit):
            with self.guard:
                return [row for ep, row in sorted(self.available.items())
                    if ep not in claimed and row['key'] not in excluded][:limit]
        def valid(row):
            with self.guard:
                return self.available.get(row['episode'], {}).get('key') == row['key']
        self.prefetch = prefetch.MediaPrefetch(str(path), path / 'events.jsonl',
            candidates, prepare, active, valid)
    def offer(self, *rows):
        with self.guard:
            self.available.update((row['episode'], row) for row in rows)
        self.prefetch.notify()
    def events(self):
        path = self.prefetch.log_path
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


class SchedulingTests(unittest.TestCase):
    def test_no_speculation_until_source_arrives_and_nonblocking_notify(self):
        with tempfile.TemporaryDirectory() as tmp:
            entered, release = threading.Event(), threading.Event()
            def prepare(row, check):
                entered.set()
                release.wait(3)
                check()
                return []
            harness = Harness(Path(tmp), prepare)
            self.assertIsNone(harness.prefetch.future)
            try:
                harness.offer(item(1))
                self.assertTrue(entered.wait(2))
                returned = threading.Event()
                notify = threading.Thread(target=lambda: (harness.offer(item(2)), returned.set()))
                notify.start()
                self.assertTrue(returned.wait(1), 'reader waited for media to finish')
                notify.join()
            finally:
                release.set()
                harness.prefetch.close()

    def test_bounded_ordered_queue_refills_without_future_per_episode(self):
        with tempfile.TemporaryDirectory() as tmp:
            entered, release = threading.Event(), threading.Event()
            prepared = []
            def prepare(row, check):
                if row['episode'] == 6:
                    entered.set()
                    release.wait(3)
                check()
                prepared.append(row['episode'])
                return []
            harness = Harness(Path(tmp), prepare)
            try:
                harness.offer(item(6))
                self.assertTrue(entered.wait(2))
                harness.offer(*(item(ep) for ep in (8, 2, 5, 1, 4, 3)))
                with harness.prefetch.condition:
                    self.assertEqual([row['episode'] for row in harness.prefetch.queue], [1, 2, 3, 4])
                    owned = harness.prefetch.future
                harness.offer(item(1))
                self.assertIs(harness.prefetch.future, owned)
                harness.prefetch.claim([6])
                release.set()
                wait_until(lambda: len(prepared) == 6)
                self.assertEqual(prepared, [1, 2, 3, 4, 5, 8])
                self.assertEqual(len(prepared), len(set(prepared)))
                self.assertTrue(any(row['event'] == 'yielded' and row['episode'] == 6
                    for row in harness.events()))
            finally:
                release.set()
                harness.prefetch.close()

    def test_process_wide_pool_has_at_most_two_running_workers(self):
        with tempfile.TemporaryDirectory() as tmp:
            release, lock = threading.Event(), threading.Lock()
            running, maximum = 0, 0
            def prepare(row, check):
                nonlocal running, maximum
                with lock:
                    running += 1
                    maximum = max(maximum, running)
                try:
                    release.wait(3)
                    check()
                    return []
                finally:
                    with lock:
                        running -= 1
            harnesses = []
            try:
                for index in range(5):
                    directory = Path(tmp) / str(index)
                    directory.mkdir()
                    harness = Harness(directory, prepare)
                    harnesses.append(harness)
                    harness.offer(*(item(ep) for ep in range(1, 12)))
                    self.assertLessEqual(len(harness.prefetch.queue), 4)
                wait_until(lambda: maximum == 2)
                self.assertEqual(running, 2)
            finally:
                # Mark every run closed before releasing the fake current frame.
                closers = [threading.Thread(target=h.prefetch.close) for h in harnesses]
                for closer in closers:
                    closer.start()
                release.set()
                for closer in closers:
                    closer.join(3)
                    self.assertFalse(closer.is_alive())
            self.assertEqual(maximum, 2)

    def test_prefetch_failure_is_logged_and_writer_keeps_normal_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            complete = threading.Event()
            def prepare(row, check):
                check()
                if row['episode'] == 1:
                    raise OSError('synthetic cache preparation error')
                complete.set()
                return []
            harness = Harness(Path(tmp), prepare)
            try:
                harness.offer(item(1), item(2))
                self.assertTrue(complete.wait(2))
                harness.prefetch.claim([1])
                self.assertIsNone(harness.prefetch.cancelled)
                self.assertTrue(any(row['event'] == 'failed' and row['episode'] == 1
                    for row in harness.events()))
            finally:
                harness.prefetch.close()

    def test_changed_source_binding_yields_old_work_and_admits_new_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            entered, release, done = threading.Event(), threading.Event(), threading.Event()
            def prepare(row, check):
                if row['observationSha256'] == 'a' * 64:
                    entered.set()
                    release.wait(3)
                check()
                done.set()
                return []
            harness = Harness(Path(tmp), prepare)
            try:
                harness.offer(item(1))
                self.assertTrue(entered.wait(2))
                harness.offer(item(1, 'b'))
                release.set()
                self.assertTrue(done.wait(2))
                wait_until(lambda: any(row['event'] == 'ready' for row in harness.events()))
                ready = [row for row in harness.events() if row['event'] == 'ready']
                self.assertEqual([row['observationSha256'] for row in ready], ['b' * 64])
            finally:
                release.set()
                harness.prefetch.close()

    def test_close_joins_current_frame_and_cancels_queue_without_more_frames(self):
        with tempfile.TemporaryDirectory() as tmp:
            entered, release, closed = threading.Event(), threading.Event(), threading.Event()
            frames = []
            def prepare(row, check):
                for index in range(16):
                    check()
                    frames.append((row['episode'], index))
                    entered.set()
                    release.wait(3)
                    check()
                return []
            harness = Harness(Path(tmp), prepare)
            harness.offer(*(item(ep) for ep in range(1, 6)))
            self.assertTrue(entered.wait(2))
            closer = threading.Thread(target=lambda: (harness.prefetch.close(), closed.set()))
            closer.start()
            wait_until(lambda: harness.prefetch.closed)
            self.assertFalse(closed.is_set(), 'close returned before current frame exited')
            release.set()
            self.assertTrue(closed.wait(2))
            closer.join()
            self.assertEqual(frames, [(1, 0)])
            self.assertIsNone(harness.prefetch.future)
            self.assertEqual(harness.prefetch.queue, [])

    def test_real_cancel_is_rethrown_not_recorded_as_cache_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            def prepare(row, check):
                raise RunCancelled()
            harness = Harness(Path(tmp), prepare)
            harness.offer(item(1), item(2))
            wait_until(lambda: harness.prefetch.cancelled is not None)
            with self.assertRaises(RunCancelled):
                harness.prefetch.claim([1])
            with self.assertRaises(RunCancelled):
                harness.prefetch.notify()
            with self.assertRaises(RunCancelled):
                harness.prefetch.close()
            self.assertFalse(any(row['event'] == 'failed' for row in harness.events()))
            self.assertFalse(any(row['event'] == 'started' and row['episode'] == 2
                for row in harness.events()))

    def test_callback_candidate_error_clears_owned_future_and_close_does_not_hang(self):
        with tempfile.TemporaryDirectory() as tmp:
            entered, release = threading.Event(), threading.Event()
            def prepare(row, check):
                entered.set()
                release.wait(3)
                check()
                return []
            harness = Harness(Path(tmp), prepare)
            harness.offer(item(1))
            self.assertTrue(entered.wait(2))
            def broken(*args):
                raise ValueError('synthetic candidate bookkeeping defect')
            harness.prefetch.candidates = broken
            release.set()
            wait_until(lambda: harness.prefetch.closed)
            harness.prefetch.close()
            self.assertIsNone(harness.prefetch.future)
            self.assertTrue(any(row['event'] == 'scheduling-failed' for row in harness.events()))

    def test_callback_candidate_cancellation_survives_to_foreground_and_close(self):
        with tempfile.TemporaryDirectory() as tmp:
            entered, release = threading.Event(), threading.Event()
            def prepare(row, check):
                entered.set()
                release.wait(3)
                check()
                return []
            harness = Harness(Path(tmp), prepare)
            harness.offer(item(1))
            self.assertTrue(entered.wait(2))
            def cancelled(*args):
                raise RunCancelled()
            harness.prefetch.candidates = cancelled
            release.set()
            wait_until(lambda: harness.prefetch.cancelled is not None)
            with self.assertRaises(RunCancelled):
                harness.prefetch.claim([2])
            with self.assertRaises(RunCancelled):
                harness.prefetch.close()
            self.assertIsNone(harness.prefetch.future)


class WorkflowTests(unittest.TestCase):
    def flow(self, root):
        context = SimpleNamespace(run_dir=root, run_id='a' * 32,
            require_active=lambda: None,
            request={'kind': 'original', 'title': '合成夹具', 'model': 'gpt-6.1-sol', 'effort': 'max',
                'input': {'expectedEpisodes': [1, 2], 'template': {'sha256': 'c' * 64}}})
        flow = workflow.DesktopWorkflow(context, None)
        flow.videos = {ep: {'episode': ep, 'sha256': str(ep) * 64, 'durationSeconds': 10.0}
            for ep in (1, 2)}
        flow.frame_cache_predecessor = lambda: None
        return flow

    @staticmethod
    def observation(ep=1):
        return {'episode': ep, 'persons': [], 'scenes': [
            {'start': 0, 'end': 3, 'mode': '当下', 'description': '合成测试', 'dialogue': ''},
            {'start': 3, 'end': 7, 'mode': '当下', 'description': '合成测试', 'dialogue': ''},
            {'start': 7, 'end': 10, 'mode': '当下', 'description': '合成测试', 'dialogue': ''}],
            'ending': '合成结尾', 'uncertainties': []}

    def test_candidates_require_admitted_binding_and_do_not_choose_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            flow = self.flow(Path(tmp))
            flow.sources[1] = self.observation()
            flow.source_sessions[1] = 'source-session'
            flow.reads['source-session'] = {'status': 'completed', 'session': 'source-session',
                'videoSha256': flow.videos[1]['sha256'], 'observationSha256': 'wrong'}
            self.assertEqual(flow.media_prefetch_candidates(set(), set(), 4), [])
            flow.reads['source-session']['observationSha256'] = v.digest(flow.sources[1])
            with patch.object(flow, 'name_frame_locations', side_effect=AssertionError('no name selection')):
                choices = flow.media_prefetch_candidates(set(), set(), 4)
            self.assertEqual(len(choices), 1)
            self.assertEqual([row[3] for row in choices[0]['plans']], [8, 8, 8, 16])
            self.assertEqual(flow.media_prefetch_candidates({choices[0]['key']}, set(), 4), [])
            self.assertEqual(flow.media_prefetch_candidates(set(), {1}, 4), [])

    def test_notification_happens_after_source_and_observation_persist(self):
        with tempfile.TemporaryDirectory() as tmp:
            flow = self.flow(Path(tmp))
            observed = self.observation()
            sequence = []
            flow.observe = lambda ep: observed
            flow.publish = lambda *args: sequence.append(args[-1])
            def notify():
                self.assertEqual(flow.sources[1], observed)
                self.assertEqual(json.loads((flow.root / 'observations/1.json').read_text()), observed)
                self.assertTrue((flow.agent_dir / 'cast-notes.json').exists())
                sequence.append('prefetch')
            flow.media_prefetch = SimpleNamespace(notify=notify)
            flow.read_episode(1)
            self.assertEqual(sequence, ['read-video', 'prefetch', 'source-ready'])

    def test_original_active_precedes_extra_check_once_at_every_frame_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            flow = self.flow(Path(tmp))
            calls = []
            flow.active = lambda: calls.append('active')
            class FakeTools:
                def __init__(self, *_args, **_kwargs):
                    pass
                def _frame(self, *args):
                    calls.append('frame')
                    return {}
                def strip(self, *args, **kwargs):
                    self._frame()
                    self._frame()
                    return {name: [] if name == 'frames' else 'fixture'
                        for name in ('episode', 'path', 'sha256', 'videoSha256', 'crop', 'view', 'frames', 'stripCacheKey')}
            with patch.object(desktop_outline_tools, 'DesktopTools', FakeTools):
                flow.preloaded_scene_strip(1, 0, 1, 8, extra_active=lambda: calls.append('local'))
            self.assertEqual(calls, ['active', 'local',
                'active', 'local', 'frame', 'active', 'local',
                'active', 'local', 'frame', 'active', 'local', 'active', 'local'])

    def test_real_run_cancel_wins_over_local_handoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            flow = self.flow(Path(tmp))
            def active():
                raise RunCancelled()
            flow.active = active
            with self.assertRaises(RunCancelled):
                flow.preloaded_scene_strip(1, 0, 1, 8,
                    extra_active=lambda: (_ for _ in ()).throw(prefetch.PrefetchYield()))

    def test_plan_matches_actual_baseline_selection_and_float_arithmetic(self):
        # Frozen V1 plan contract: 96 combinations, including exact float.hex values.
        # Baseline desktop_agent_workflow.py SHA256: 1eae974a168e35101f9dd51f944a5221cd0c90956f3279a9ba223a216112fa1e
        actual_matrix = []
        for duration in (.000001, .5, 10.0, 137.123456789):
            for episodes in ([1], [1, 2]):
                for scene_count in (1, 2, 3, 8):
                    for name_count in (0, 1, 2):
                        videos = {ep: {'durationSeconds': duration} for ep in episodes}
                        observations = [{'episode': ep, 'scenes': [
                            {'start': index * duration / scene_count,
                             'end': (index + 1) * duration / scene_count}
                            for index in range(scene_count)]} for ep in episodes]
                        actual = prefetch.local_strip_plans(observations, videos, name_count)
                        actual_matrix.append([[row[0], float(row[1]).hex(), float(row[2]).hex(),
                            *row[3:]] for row in actual])
        digest = hashlib.sha256(json.dumps(actual_matrix, ensure_ascii=False,
            separators=(',', ':')).encode()).hexdigest()
        self.assertEqual(digest, 'edb58f07f97344a6ea3b84b4418b357df0e4bb24fa2cf506732ba46b7b421e1b')

    @unittest.skipUnless(shutil.which('ffmpeg'), 'ffmpeg required for real cache handoff')
    def test_real_strip_lock_handoff_keeps_first_frame_and_decodes_each_time_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp).resolve()
            source, work = directory / 'sources', directory / 'work'
            source.mkdir()
            work.mkdir()
            video = source / 'synthetic.mp4'
            subprocess.run(['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error',
                '-f', 'lavfi', '-i', 'testsrc2=size=128x96:rate=8', '-t', '2',
                '-c:v', 'mpeg4', '-threads', '1', str(video)], check=True, timeout=20)
            source_sha = hashlib.sha256(video.read_bytes()).hexdigest()
            flow = self.flow(work)
            flow.videos = {1: {'episode': 1, 'sha256': source_sha,
                'durationSeconds': 2.0, 'path': str(video)}}
            flow.context_file.write_text(json.dumps({'runDir': str(work), 'sourceRoot': str(source),
                'videos': list(flow.videos.values())}))
            candidate = item(1)
            candidate.update(videoSha256=source_sha, plans=[(1, 0.0, 1.75, 8, 'synthetic')])
            entered, release, writer_started, writer_done = [threading.Event() for _ in range(4)]
            decoded, result, errors = [], [], []
            original_decode = desktop_outline_tools.DesktopTools._decode_frame
            def gated_decode(tool, video, descriptor, seconds, directory):
                row = original_decode(tool, video, descriptor, seconds, directory)
                decoded.append((threading.current_thread().name, float(seconds).hex()))
                if len(decoded) == 1:
                    entered.set()
                    if not release.wait(3):
                        raise AssertionError('foreground failed to release synthetic frame')
                return row
            harness = Harness(work, lambda row, check: flow.prepare_prefetch_media(row, check))
            flow.media_prefetch = harness.prefetch
            def foreground():
                try:
                    harness.prefetch.claim([1])
                    writer_started.set()
                    result.append(flow.preloaded_scene_strip(1, 0.0, 1.75, 8))
                except Exception as error:
                    errors.append(error)
                finally:
                    writer_done.set()
            with patch.object(desktop_outline_tools.DesktopTools, '_decode_frame', gated_decode):
                author = threading.Thread(target=foreground, name='foreground-real-strip')
                try:
                    harness.offer(candidate)
                    self.assertTrue(entered.wait(3))
                    author.start()
                    self.assertTrue(writer_started.wait(2))
                    self.assertFalse(writer_done.is_set())
                    release.set()
                    self.assertTrue(writer_done.wait(10))
                    author.join()
                    harness.prefetch.close()
                    self.assertEqual(errors, [])
                    self.assertEqual(len(decoded), 8)
                    self.assertEqual(len({seconds for _thread, seconds in decoded}), 8)
                    self.assertEqual([seconds for _thread, seconds in decoded],
                        [float(index * .25).hex() for index in range(8)])
                    self.assertEqual(sum(name.startswith('desktop-media-prefetch') for name, _ in decoded), 1)
                    cached = desktop_outline_tools.DesktopTools(flow.context_file).strip(1, 0, 1.75, .25, 'full')
                    self.assertTrue(cached['cacheHit'])
                    self.assertTrue(all(row['cacheHit'] for row in cached['frames']))
                    self.assertEqual(cached['sha256'], result[0]['sha256'])
                    self.assertEqual(len(decoded), 8)
                    self.assertTrue(any(row['event'] == 'yielded' for row in harness.events()))
                finally:
                    release.set()
                    if author.ident is not None:
                        author.join(10)
                    harness.prefetch.close()
            self.assertEqual(hashlib.sha256(video.read_bytes()).hexdigest(), source_sha)


if __name__ == '__main__':
    unittest.main()
