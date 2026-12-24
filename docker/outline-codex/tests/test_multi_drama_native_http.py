"""Real loopback HTTP verifies the shared eight-slot cap and unsent cancellation."""
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time
import unittest
from unittest.mock import patch

import test_gemini_writer_retry as fixture
import native_gemini_video_transport as transport
import shared_native_admission as shared
from shared_native_admission import NativeAdmission
from run_store import RunCancelled
from test_multi_drama_native_admission import wait_for

SCHEMA = fixture.v.obj({'value': fixture.v.TEXT})


class HTTPAdmissionTests(unittest.TestCase):
    setUp = fixture.GeminiWriterRecovery.setUp
    tearDown = fixture.GeminiWriterRecovery.tearDown

    def test_real_http_never_exceeds_eight_and_queued_cancel_uses_no_model_call(self):
        scheduler=NativeAdmission(8);release=threading.Event();entered=[];lock=threading.Lock()
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                with lock: entered.append(self.path)
                release.wait(5)
                raw=json.dumps(fixture.reply(result={'value': 'observed'})).encode()
                self.send_response(200);self.send_header('Content-Type','application/json')
                actual = fixture.config.gateway_configuration(base_url=fixture.config.PROVIDER_ORIGIN,
                    endpoint='v1beta/models/gemini-3.8-flash-high:generateContent', payload=payload, route='direct_https')
                self.send_header(fixture.config.HEADER, fixture.config.gateway_configuration_header(actual))
                self.send_header('Content-Length',str(len(raw)));self.end_headers()
                try:self.wfile.write(raw)
                except (BrokenPipeError,ConnectionResetError):pass
        class Server(ThreadingHTTPServer):
            request_queue_size=32
            daemon_threads=True
        server=Server(('127.0.0.1',0),Handler)
        serving=threading.Thread(target=server.serve_forever,kwargs={'poll_interval':.01},daemon=True);serving.start()
        clients=[];contexts=[]
        for n in range(12):
            context=fixture.Context(self.root);context.run_id='run-a' if n<8 else 'run-b';contexts.append(context)
            client=transport.NativeGeminiVideoClient(context,stage_deadline=time.monotonic()+10,
                admission_phase='source' if n<8 else 'writer')
            client.url=f'http://127.0.0.1:{server.server_port}/request-{n}';clients.append(client)
        try:
            with patch.object(shared,'SHARED_NATIVE_ADMISSION',scheduler),ThreadPoolExecutor(max_workers=12) as executor:
                futures=[executor.submit(client.ask,'read original',video=self.video,output_schema=SCHEMA)
                    for client in clients[:8]]
                wait_for(lambda:len(entered)==8)
                futures += [executor.submit(client.ask,'write original',video=self.video,output_schema=SCHEMA)
                    for client in clients[8:]]
                wait_for(lambda:scheduler.snapshot()['queuedRequests']==4)
                clients[10].cancel()
                with self.assertRaises(RunCancelled):futures[10].result(2)
                self.assertEqual(contexts[10].calls,0);self.assertEqual(contexts[10].sessions,{})
                self.assertNotIn('/request-10',entered)
                self.assertEqual(scheduler.snapshot()['activeRequests'],8)
                self.assertEqual(scheduler.snapshot()['queuedRequests'],3)
                release.set()
                for n,future in enumerate(futures):
                    if n!=10:self.assertEqual(future.result(4),{'value':'observed'})
            self.assertEqual(len(entered),11)
            self.assertEqual(scheduler.snapshot()['peakActiveRequests'],8)
            self.assertEqual(scheduler.snapshot()['activeRequests'],0)
            self.assertEqual(scheduler.snapshot()['queuedRequests'],0)
            self.assertGreater(contexts[8].sessions['native-video']['nativeAdmission']['queueSeconds'],0)
            self.assertEqual(contexts[8].sessions['native-video']['nativeAdmission']['phase'],'writer')
        finally:
            release.set()
            for client in clients:client.close()
            server.shutdown();server.server_close();serving.join(2)

if __name__=='__main__':unittest.main()
