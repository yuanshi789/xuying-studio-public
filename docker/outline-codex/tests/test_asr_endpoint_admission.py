"""One ASR worker admission across threads/processes, with original deadlines."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parents[1]))

import media_tools as media
from asr_fixtures import profile, response
from run_store import RunCancelled


class EndpointAdmissionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.source = self.root / 'source'; self.source.mkdir()
        self.work = self.root / 'run'; self.work.mkdir()
        self.videos = []
        for episode in range(1, 5):
            file = self.source / f'{episode}.mp4'
            file.write_bytes(f'original video {episode}'.encode())
            info = file.stat()
            self.videos.append({'episode': episode, 'path': str(file), 'sha256': media.sha256(file),
                                'sourceStat': [info.st_size, info.st_mtime_ns],
                                'hasAudio': True, 'durationSeconds': 10.})
        self.original_bytes = {row['path']: Path(row['path']).read_bytes() for row in self.videos}
        self.manifest = {'sourceRoot': str(self.source), 'runDir': str(self.work), 'videos': self.videos}
        self.profile = profile()
        self.endpoint = 'http://asr-fixture-' + self.root.name + ':8000'
        environment = patch.dict(os.environ, {'OUTLINE_ASR_URL': self.endpoint})
        environment.start(); self.addCleanup(environment.stop)
        lookup = patch.object(media, 'current_asr_profile', return_value=self.profile)
        lookup.start(); self.addCleanup(lookup.stop)
        self.lock = threading.Lock()
        self.posts, self.active, self.peak = [], 0, 0

    def request(self, episode):
        video = self.videos[episode - 1]
        return {'episode': episode, 'videoSha256': video['sha256'], 'start': 0., 'end': 10.}

    def service(self, argv, check, timeout=180):
        check()
        if argv[0] == 'ffmpeg':
            Path(argv[-1]).write_bytes(b'complete authorized audio')
            return b''
        self.assertIn('_asr-http', argv)
        with self.lock:
            self.posts.append({'argv': argv, 'timeout': timeout})
            self.active += 1; self.peak = max(self.peak, self.active)
        try:
            # This fixture refuses overlapping inference, as a busy sidecar
            # would. We do not simulate success from concurrent uploads.
            self.assertEqual(self.active, 1)
            finish = time.monotonic() + .08
            while time.monotonic() < finish:
                check(); time.sleep(.005)
            return json.dumps(response([{'start': 0., 'end': 10., 'text': '完整原声尾句'}], 10., self.profile)).encode()
        finally:
            with self.lock:
                self.active -= 1

    def test_four_parallel_episodes_serialize_before_upload_and_charge_queue_to_original_budget(self):
        barrier = threading.Barrier(4)
        deadline = time.monotonic() + 5
        diagnostics = {episode: [] for episode in range(1, 5)}

        def transcribe(episode):
            barrier.wait(timeout=2)
            return media.transcribe_segment(self.manifest, self.request(episode), lambda: None,
                                             asr_timeout=5, asr_deadline=deadline,
                                             asr_diagnostics=diagnostics[episode])

        with patch.object(media, 'run_process', side_effect=self.service):
            with ThreadPoolExecutor(max_workers=4) as workers:
                results = list(workers.map(transcribe, range(1, 5)))
        self.assertEqual(self.peak, 1)
        self.assertEqual(len(self.posts), 4)
        self.assertEqual([row['episode'] for row in results], [1, 2, 3, 4])
        records = [items[0] for items in diagnostics.values()]
        self.assertGreater(max(row['queueSeconds'] for row in records), .15)
        self.assertTrue(all(row['status'] == 'completed' for row in records))
        self.assertTrue(all(0 < row['timeout'] < 5 for row in self.posts))
        for post in self.posts:
            timeout = float(post['argv'][post['argv'].index('--timeout-seconds') + 1])
            self.assertLessEqual(timeout, post['timeout'])
        for row in results:
            self.assertEqual(row['data']['segments'][0]['end'], 10.)
            self.assertEqual(row['data']['videoSha256'], self.videos[row['episode'] - 1]['sha256'])
            self.assertEqual(row['sha256'], media.sha256(Path(row['file'])))
        self.assertFalse(list(self.work.rglob('*.wav')))
        self.assertEqual(self.original_bytes, {name: Path(name).read_bytes() for name in self.original_bytes})

    def test_same_window_is_rechecked_under_admission_and_not_transcribed_twice(self):
        barrier = threading.Barrier(4)

        def transcribe(_number):
            barrier.wait(timeout=2)
            return media.transcribe_segment(self.manifest, self.request(1), lambda: None, asr_timeout=5)

        with patch.object(media, 'run_process', side_effect=self.service):
            with ThreadPoolExecutor(max_workers=4) as workers:
                results = list(workers.map(transcribe, range(4)))
        self.assertEqual(len(self.posts), 1)
        self.assertTrue(all(result == results[0] for result in results))
        self.assertFalse(list(self.work.rglob('*.wav')))

    def test_waiter_deadline_expires_before_audio_or_post_and_does_not_release_owner(self):
        with media._asr_endpoint_admission(lambda: None, time.monotonic() + 5):
            with patch.object(media, 'run_process', side_effect=self.service):
                with ThreadPoolExecutor(max_workers=1) as workers:
                    future = workers.submit(media.transcribe_segment, self.manifest, self.request(2), lambda: None,
                                             asr_timeout=1, asr_deadline=time.monotonic() + .08)
                    with self.assertRaises(TimeoutError):
                        future.result(timeout=2)
                self.assertEqual(self.posts, [])
            with self.assertRaises(TimeoutError):
                with media._asr_endpoint_admission(lambda: None, time.monotonic() + .02):
                    self.fail('Timed-out waiter released predecessor admission')
        with media._asr_endpoint_admission(lambda: None, time.monotonic() + 1):
            pass
        self.assertFalse(list(self.work.rglob('*.wav')))
        self.assertFalse(list(self.work.rglob('subtitle-*.json')))

    def test_cancelled_waiter_is_fast_and_never_posts_or_releases_owner(self):
        cancel = threading.Event()

        def check():
            if cancel.is_set():
                raise RunCancelled()

        with media._asr_endpoint_admission(lambda: None, time.monotonic() + 5):
            with ThreadPoolExecutor(max_workers=1) as workers:
                future = workers.submit(media.transcribe_segment, self.manifest, self.request(2), check,
                                         asr_timeout=5)
                time.sleep(.03)
                started = time.monotonic(); cancel.set()
                with self.assertRaises(RunCancelled):
                    future.result(timeout=1)
                self.assertLess(time.monotonic() - started, .2)
            with self.assertRaises(TimeoutError):
                with media._asr_endpoint_admission(lambda: None, time.monotonic() + .02):
                    self.fail('Cancelled waiter released predecessor admission')
        self.assertEqual(self.posts, [])

    def test_another_endpoint_can_run_while_first_endpoint_is_admitted(self):
        with media._asr_endpoint_admission(lambda: None, time.monotonic() + 1):
            with patch.dict(os.environ, {'OUTLINE_ASR_URL': self.endpoint + '/other'}):
                with media._asr_endpoint_admission(lambda: None, time.monotonic() + .1):
                    pass

    def test_separate_process_shares_same_endpoint_admission(self):
        code = ('import sys,time\n'
                f'sys.path.insert(0, {str(Path(media.__file__).parent)!r})\n'
                'import media_tools as media\n'
                'try:\n'
                '    with media._asr_endpoint_admission(lambda: None, time.monotonic()+.1):\n'
                '        print("unexpected-admission"); sys.exit(9)\n'
                'except TimeoutError:\n'
                '    print("deadline-without-upload")\n')
        with media._asr_endpoint_admission(lambda: None, time.monotonic() + 5):
            result = subprocess.run([sys.executable, '-c', code], capture_output=True, timeout=4,
                                    env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'))
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(result.stdout.strip(), b'deadline-without-upload')

    def test_transcription_failure_releases_admission_without_retry_or_cache(self):
        posts = []

        def fail(argv, check, timeout=180):
            check()
            if argv[0] == 'ffmpeg':
                Path(argv[-1]).write_bytes(b'authorized audio')
                return b''
            posts.append(argv)
            raise ValueError('real upstream failure fixture')

        with patch.object(media, 'run_process', side_effect=fail):
            with self.assertRaisesRegex(ValueError, 'upstream failure'):
                media.transcribe_segment(self.manifest, self.request(1), lambda: None, asr_timeout=5)
        self.assertEqual(len(posts), 1)
        with media._asr_endpoint_admission(lambda: None, time.monotonic() + .1):
            pass
        self.assertFalse(list(self.work.rglob('*.wav')))
        self.assertFalse(list(self.work.rglob('subtitle-*.json')))


if __name__ == '__main__':
    unittest.main(verbosity=2)
