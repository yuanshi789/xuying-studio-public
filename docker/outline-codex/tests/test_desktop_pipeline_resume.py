"""Drive failed-source retry through real observe/cache validation and scheduling."""
from copy import deepcopy
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import threading
import time
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import effective_execution_config as config
import gemini_desktop_workflow as workflow
from synthetic_clock_fixture import adapt_synthetic_native_response
from test_gemini_provider_recovery import _Context, GeminiProviderRecoveryTests


class PipelineResumeTests(unittest.TestCase):
    def test_retry_calls_only_failed_64_and_122_and_preserves_validated_observations(self):
        with TemporaryDirectory() as tmp:
            context = _Context(tmp)
            context.request = GeminiProviderRecoveryTests._actual_request()
            episodes = [1, 2, 3, 4, 63, 64, 121, 122, 123]
            context.request['input']['expectedEpisodes'] = episodes
            context.request['inputFingerprint'] = workflow.v.digest(context.request['input'])
            raw = b'\x00\x00\x00\x18ftypisom' + b'synthetic-complete-video'
            video_path = Path(tmp).resolve() / 'source.mp4'
            video_path.write_bytes(raw)
            token = Path(tmp) / 'token'
            token.write_text('SYNTHETIC_NOT_SECRET')
            videos = {ep: {'episode': ep, 'path': str(video_path),
                'sha256': hashlib.sha256(raw).hexdigest(), 'sizeBytes': len(raw),
                'durationSeconds': 1.0} for ep in episodes}
            failures = {64, 122}
            called = []

            class Opener:
                def open(self, request, timeout):
                    payload = json.loads(request.data)
                    text = json.dumps(payload, ensure_ascii=False)
                    episode = int(re.search(r'本片是第(\d+)集', text)[1])
                    called.append(episode)
                    if episode in failures:
                        # Expire the real owned stage while its HTTP worker
                        # awaits an empty connection. Cancellation releases
                        # the worker, preserving the actual socket cause in
                        # the transport's failed, quiescent session record.
                        owner = next(client for client in context.control.clients
                            if getattr(client, '_worker', None) is threading.current_thread())
                        owner.stage_deadline = time.monotonic() - 1
                        if not owner._stop.wait(2):
                            raise AssertionError('expired owner did not cancel HTTP worker')
                        raise http.client.RemoteDisconnected('synthetic source interruption')
                    context.save_session(f'desktop-read-{episode}', {'httpRequestBodySent': True})
                    endpoint = 'v1beta/' + request.full_url.split('/v1beta/', 1)[1]
                    header = config.gateway_configuration(base_url=config.PROVIDER_ORIGIN,
                        endpoint=endpoint, payload=payload, route='direct_https')
                    observation = GeminiProviderRecoveryTests._actual_observation()
                    observation['episode'] = episode
                    observation['persons'][0]['nameEvidence'] = f'第{episode}集 0秒'
                    response = {'candidates': [{'content': {'role': 'model',
                        'parts': [{'text': json.dumps(observation, ensure_ascii=False)}]},
                        'finishReason': 'STOP'}]}

                    class Reply:
                        status = 200
                        headers = {'Content-Type': 'application/json',
                            config.HEADER: config.gateway_configuration_header(header)}
                        def __enter__(self): return self
                        def __exit__(self, *args): pass
                        def read(self, _limit):
                            return json.dumps(adapt_synthetic_native_response(response, request)).encode()
                    return Reply()

            def flow():
                result = workflow.GeminiDesktopWorkflow(context)
                result.videos = deepcopy(videos)
                # This test targets the real source/checkpoint layer; body
                # resume is independently exercised by the core-outage test.
                def write(episodes):
                    for ep in episodes:
                        result.body_records[ep] = {'episode': ep}
                result.write_batch = write
                return result

            with patch.dict(os.environ, {'CODEX_GATEWAY_URL': 'http://synthetic.invalid',
                    'GATEWAY_AUTH_TOKEN_FILE': str(token)}), \
                    patch('urllib.request.build_opener', return_value=Opener()):
                first = flow()
                first.run_original_pipeline()
                self.assertEqual({row['episode'] for row in first.errors}, failures, first.errors)
                for row in first.errors:
                    self.assertEqual(row['errorCode'], 'TURN_TIMEOUT')
                    self.assertEqual(row['transportFailure']['transportExceptionType'], 'RemoteDisconnected')
                    self.assertIn('RemoteDisconnected（0响应）', row['error'])
                    public = first.stages[row['episode']]['error']
                    self.assertEqual(public['transportFailure'], row['transportFailure'])
                self.assertFalse(first.pipeline_incomplete_message().startswith('自动恢复未授权'))
                original = deepcopy(first.sources)
                calls_before = len(called)
                failures.clear()
                # A normal retry is a new execution of the same job, with an
                # explicitly quiescent predecessor; failed request budgets
                # must never be reset inside the original execution.
                previous = context
                previous_request = deepcopy(context.request)
                previous_state = {'runId': previous.run_id,
                    'jobId': previous.request['jobId'],
                    'executionId': previous.execution_id,
                    'inputFingerprint': previous.request['inputFingerprint'],
                    'status': 'failed', 'quiescent': True,
                    'sessions': deepcopy(previous.sessions)}
                context = _Context(Path(tmp) / 'resumed')
                context.run_id, context.execution_id = 'e' * 32, 'f' * 32
                context.runtime_identity = {'runtimeFingerprint': '9' * 64}
                context.source_root = Path(tmp)
                context.previous_run_dir = previous.run_dir
                context.request = deepcopy(previous_request)
                context.request['input'].update(resumeFromRunId=previous.run_id,
                    previousInputFingerprint=previous_request['inputFingerprint'])
                context.request['inputFingerprint'] = workflow.v.digest(context.request['input'])
                context.load_previous_checkpoint = lambda key: deepcopy(previous.checkpoints.get(key))
                context.store.request = lambda run: deepcopy(previous_request if run == previous.run_id else context.request)
                context.store.get = lambda run: deepcopy(previous_state if run == previous.run_id else {
                    'runId': context.run_id, 'jobId': context.request['jobId'],
                    'inputFingerprint': context.request['inputFingerprint'],
                    'executionId': context.execution_id, 'status': 'running',
                    'quiescent': False, 'sessions': context.sessions})
                resumed = flow()
                resumed.run_original_pipeline()
            self.assertEqual(sorted(called[calls_before:]), [64, 122], resumed.errors)
            self.assertEqual(resumed.errors, [])
            self.assertEqual(set(resumed.body_records), set(episodes))
            for episode, observation in original.items():
                self.assertEqual(resumed.sources[episode], observation)
                session = resumed.source_sessions[episode]
                self.assertTrue(resumed.reads[session]['reused'])


if __name__ == '__main__':
    unittest.main()
