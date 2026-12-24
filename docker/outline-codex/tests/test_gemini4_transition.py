"""Gemini 4 routing and truthful 3.8 continuation, using synthetic HTTP replies."""
from copy import deepcopy
import hashlib
import json
from synthetic_clock_fixture import adapt_synthetic_native_response
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
sys.path.insert(0, os.environ.get('OUTLINE_GEMINI_WRITER_RUNTIME', str(Path(__file__).resolve().parents[1])))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_gemini_writer_retry import Context, body, core, reply
import effective_execution_config as config
import gemini_desktop_workflow as workflow
import native_video_evidence as native
import native_gemini_video_transport as transport
import validation as v
from run_store import RunnerError, require_current_original


class Gemini4TransitionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.contexts, self.sent = [], []
        self.token = self.root / 'token'
        self.token.write_text('SYNTHETIC_NOT_SECRET')
        self.env = patch.dict(os.environ, {'CODEX_GATEWAY_URL': 'http://synthetic.invalid',
            'GATEWAY_AUTH_TOKEN_FILE': str(self.token)})
        self.env.start()
        raw = b'\x00\x00\x00\x18ftypisom' + b'synthetic-complete-video'
        path = self.root / 'original.mp4'
        path.write_bytes(raw)
        self.video = {'path': str(path), 'sha256': hashlib.sha256(raw).hexdigest(),
            'sizeBytes': len(raw), 'episode': 1, 'durationSeconds': 1.0}

    def tearDown(self):
        for context in self.contexts:
            for client in context.clients:
                client.close()
        self.env.stop()
        self.temp.cleanup()

    def context(self, model=native.FLASH_SOURCE_MODEL):
        root = self.root / str(len(self.contexts))
        root.mkdir()
        context = Context(root)
        context.source_root = self.root
        context.run_id = ('a' if not self.contexts else 'b') * 32
        context.execution_id = ('c' if not self.contexts else 'd') * 32
        if model == native.GEMINI4_SOURCE_MODEL:
            context.request.update(model=model, nativeSourceModel=model,
                nativeWorkflowProfile=native.GEMINI4_WRITER_PROFILE)
        self.contexts.append(context)
        return context

    def flow(self, context):
        flow = workflow.GeminiDesktopWorkflow(context)
        flow.videos = {1: self.video}
        flow.returned_body_prompt = lambda episode: ('synthetic source', [])
        return flow

    def opener(self, context, result):
        owner = self
        class Opener:
            def open(self, request, timeout):
                context.clients[-1]._record_body_sent()
                endpoint = request.full_url.split('/v1beta/', 1)[1]
                endpoint = 'v1beta/' + endpoint
                payload = json.loads(request.data)
                owner.sent.append({'url': request.full_url, 'payload': payload})
                header = config.gateway_configuration(base_url=config.PROVIDER_ORIGIN,
                    endpoint=endpoint, payload=payload, route='direct_https')
                class Response:
                    status = 200
                    headers = {'Content-Type': 'application/json', config.HEADER: config.gateway_configuration_header(header)}
                    def __enter__(self): return self
                    def __exit__(self, *args): pass
                    def read(self, limit): return json.dumps(adapt_synthetic_native_response(reply(result=result), request)).encode()
                return Response()
        return Opener()

    def historical_flow(self):
        context = self.context()
        flow = self.flow(context)
        observation = {'episode': 1, 'persons': [], 'scenes': [{'start': 0, 'end': 1,
            'mode': 'present', 'description': '合成场景', 'dialogue': '合成对白'}],
            'ending': '合成结尾', 'uncertainties': []}
        with patch('urllib.request.build_opener', side_effect=[
                self.opener(context, observation), self.opener(context, body())]):
            flow.read_episode(1)
            flow.write_returned_body(1)
        context.request['inputFingerprint'] = v.digest(context.request['input'])
        return context, flow

    def continued_flow(self, old):
        context = self.context(native.GEMINI4_SOURCE_MODEL)
        context.request.update(modelTransition=deepcopy(native.MODEL_TRANSITION))
        context.request['input'].update(resumeFromRunId=old.run_id,
            previousInputFingerprint=old.request['inputFingerprint'])
        context.draft_source_run_id = old.run_id
        context.store = SimpleNamespace(request=lambda run: deepcopy(old.request),
            get=lambda run: {'executionId': old.execution_id, 'sessions': deepcopy(old.sessions)},
            require_job_not_deleted=lambda job: None,
            load_checkpoint=lambda run, key: deepcopy(old.checkpoints.get(key)))
        return context, self.flow(context)

    def test_new_and_historical_profiles_are_distinct_and_strict(self):
        for model in native.GEMINI_SOURCE_MODELS:
            request = self.context(model).request
            self.assertTrue(native.desktop_gemini_writer_enabled(request))
            require_current_original(request)
        request = self.context(native.GEMINI4_SOURCE_MODEL).request
        request['nativeWorkflowProfile'] = native.GEMINI_WRITER_PROFILE
        with self.assertRaises(ValueError): native.desktop_gemini_writer_enabled(request)
        request['nativeWorkflowProfile'] = native.GEMINI4_WRITER_PROFILE
        request['modelTransition'] = {**native.MODEL_TRANSITION, 'allowAll': True}
        with self.assertRaises(ValueError): native.desktop_gemini_writer_enabled(request)

    def test_model4_uses_actual_native_endpoint_and_receipt(self):
        context = self.context(native.GEMINI4_SOURCE_MODEL)
        flow = self.flow(context)
        with patch('urllib.request.build_opener', return_value=self.opener(context, body())):
            flow.write_returned_body(1)
        self.assertIn('/native_video/v1beta/models/gemini-4-argon-high:generateContent', self.sent[-1]['url'])
        summary = next(iter(flow.sessions.values()))
        self.assertEqual(native.GEMINI4_SOURCE_MODEL, summary['model'])
        receipt = next(iter(context.sessions.values()))['nativeVideoReceipt']
        self.assertEqual(receipt, native.validate_call(receipt, self.video, source_model=native.GEMINI4_SOURCE_MODEL))
        with self.assertRaises(ValueError): native.validate_call(receipt, self.video, source_model=native.FLASH_SOURCE_MODEL)

    def test_transition_reuses_truthful_old_source_body_and_calls4_for_core(self):
        old, old_flow = self.historical_flow()
        old_snapshot = deepcopy(old.checkpoints)
        context, flow = self.continued_flow(old)
        self.assertEqual(old_flow.content_key, flow.content_key)
        flow.read_episode(1)
        flow.write_batch([1])
        self.assertEqual(0, context.calls)
        self.assertEqual(old_flow.bodies, flow.bodies)
        source = next(iter(flow.reads.values()))
        self.assertEqual(native.FLASH_SOURCE_MODEL, source['nativeMediaReceipt']['model'])
        self.assertEqual(old.run_id, source['reusedFromRunId'])
        summary = next(iter(flow.sessions.values()))
        self.assertEqual(native.FLASH_SOURCE_MODEL, summary['model'])
        self.assertEqual(old.run_id, summary['reusedFromRunId'])
        with patch('urllib.request.build_opener', return_value=self.opener(context, core())):
            _, session = flow._ask_native('core', 'synthetic core', v.schema('core'))
        self.assertEqual(native.GEMINI4_SOURCE_MODEL, flow.sessions[session]['model'])
        self.assertIn('/native_text/extract/v1beta/models/gemini-4-argon-high:generateContent', self.sent[-1]['url'])
        self.assertEqual(old_snapshot, old.checkpoints)

    def test_transition_does_not_admit_missing_or_relabelled_body_source(self):
        old, _ = self.historical_flow()
        context, flow = self.continued_flow(old)
        key = next(k for k in old.checkpoints if k.startswith('desktop-read-'))
        old.checkpoints[key]['receipt']['nativeMediaReceipt']['model'] = native.GEMINI4_SOURCE_MODEL
        with self.assertRaisesRegex(RunnerError, '历史视频回执'):
            flow.read_episode(1)
        old.checkpoints['desktop-body-1']['session']['model'] = native.GEMINI4_SOURCE_MODEL
        with self.assertRaisesRegex(RunnerError, '历史正文回执'):
            flow.write_batch([1])
        self.assertEqual(0, context.calls)

    def test_old_identity_budget_is_not_silently_reopened(self):
        old, _ = self.historical_flow()
        old.checkpoints['desktop-identity-pending'] = {'requestsUsed': 2, 'terminalFailure': 'evidence'}
        old.checkpoints['desktop-identity-commit'] = {'status': 'committed'}
        _, flow = self.continued_flow(old)
        self.assertEqual((None, None), flow.desktop_checkpoint('desktop-identity-pending'))
        self.assertEqual((None, None), flow.desktop_checkpoint('desktop-identity-commit'))
        self.assertEqual('evidence', old.checkpoints['desktop-identity-pending']['terminalFailure'])

    def test_missing_explicit_transition_never_accepts_old_model(self):
        old, _ = self.historical_flow()
        context, flow = self.continued_flow(old)
        flow.request.pop('modelTransition')
        flow.model_transition = None
        self.assertFalse(flow.source_execution_compatible(old.request))
        old_summary = old.checkpoints['desktop-body-1']['session']
        self.assertFalse(flow.completed_session_valid(old_summary))

    def test_manifest_keeps_model_history_and_transition_exact(self):
        for model in native.GEMINI_SOURCE_MODELS:
            request = self.context(model).request
            manifest = config.build_execution_manifest(request, {'runtimeFingerprint': 'f' * 64})
            public = config.public_execution_manifest(manifest, {})
            self.assertEqual(model, public['roles']['videoReader']['model'])
            self.assertEqual(model, public['roles']['coreWriter']['model'])
        request = self.context(native.GEMINI4_SOURCE_MODEL).request
        request['modelTransition'] = deepcopy(native.MODEL_TRANSITION)
        manifest = config.build_execution_manifest(request, {'runtimeFingerprint': 'f' * 64})
        self.assertEqual(native.MODEL_TRANSITION, config.public_execution_manifest(manifest, {})['modelTransition'])
        manifest['modelTransition']['fromModel'] = 'invented'
        with self.assertRaises((ValueError, RunnerError)): config.public_execution_manifest(manifest, {})

    def test_gateway_accepts_model4_writer_endpoint_and_keeps_payload(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading
        import urllib.request
        import gateway
        context = self.context(native.GEMINI4_SOURCE_MODEL)
        flow = self.flow(context)
        with patch('urllib.request.build_opener', return_value=self.opener(context, core())):
            flow._ask_native('core', 'synthetic core', v.schema('core'))
        payload, received = self.sent[-1]['payload'], []
        class Upstream(BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_POST(self):
                received.append((self.path, json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
                data = json.dumps(reply(result=core())).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)
        upstream = ThreadingHTTPServer(('127.0.0.1', 0), Upstream)
        service = ThreadingHTTPServer(('127.0.0.1', 0), gateway.Gateway)
        service.token = 'test-token'
        service.native_video_key = 'test-video-key'
        service.keys = {'extract': 'test-key', 'replace': 'test-key'}
        service.native_video_base_url = 'http://127.0.0.1:' + str(upstream.server_port)
        service.base_url = service.native_video_base_url + '/v1'
        service.transport_route = 'direct_https'
        service.opener = urllib.request.build_opener(gateway.NoRedirect())
        service.admission = gateway.AccountAdmission()
        threads = [threading.Thread(target=server.serve_forever, daemon=True) for server in (upstream, service)]
        for thread in threads: thread.start()
        try:
            route = '/native_text/extract/v1beta/models/gemini-4-argon-high:generateContent'
            request = urllib.request.Request('http://127.0.0.1:' + str(service.server_port) + route,
                json.dumps(payload).encode(), {'Authorization': 'Bearer test-token', 'Content-Type': 'application/json'})
            with patch('effective_execution_config._approved_origin', return_value=config.PROVIDER_ORIGIN), patch.object(gateway, 'log_record'):
                with urllib.request.urlopen(request, timeout=3) as response:
                    self.assertEqual(200, response.status)
                    observed = json.loads(response.headers[config.HEADER])
                    self.assertEqual(native.GEMINI4_SOURCE_MODEL, observed['model'])
                    response.read()
            self.assertEqual([('/v1beta/models/gemini-4-argon-high:generateContent', payload)], received)
        finally:
            for server in (service, upstream): server.shutdown(); server.server_close()
            for thread in threads: thread.join(timeout=2)


if __name__ == '__main__': unittest.main()
