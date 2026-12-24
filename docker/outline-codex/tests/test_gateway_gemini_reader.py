"""Actual local HTTP routing proof for Gemini video and GPT text roles."""
from copy import deepcopy
import json
import unittest
import urllib.error
import urllib.request

from test_effective_execution_config import current_request, gemini_payload, GEMINI_ENDPOINT
import test_gateway as gateway_fixture
import effective_execution_config as config


class GeminiReaderGatewayTests(unittest.TestCase):
    setUp = gateway_fixture.GatewayTests.setUp
    tearDown = gateway_fixture.GatewayTests.tearDown
    wait_records = gateway_fixture.GatewayTests.wait_records

    def configure_video(self):
        self.service.native_video_base_url = self.service.base_url[:-3]
        self.service.native_video_key = 'native-video-test-key'

        def respond(handler):
            body = json.dumps({'candidates': [{'finishReason': 'STOP', 'content': {
                'role': 'model', 'parts': [{'text': '{"value":"complete"}'}]}}]}).encode()
            handler.send_response(200)
            handler.send_header('Content-Type', 'application/json')
            handler.send_header('Content-Length', str(len(body)))
            handler.end_headers()
            handler.wfile.write(body)
        self.upstream.respond = respond

    def send(self, payload, *, endpoint=GEMINI_ENDPOINT):
        request = urllib.request.Request('http://127.0.0.1:' + str(self.service.server_port)
            + '/native_video/' + endpoint, json.dumps(payload).encode(),
            {'Authorization': 'Bearer local-test-token', 'Content-Type': 'application/json'})
        try:
            response = urllib.request.urlopen(request, timeout=3)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            return response.status, dict(response.headers), response.read()

    def test_complete_inline_mp4_has_distinct_native_credential_and_true_role(self):
        self.configure_video()
        payload = gemini_payload()
        before = deepcopy(payload)
        code, headers, body = self.send(payload)
        self.assertEqual(200, code)
        self.assertEqual([('/' + GEMINI_ENDPOINT, 'Bearer native-video-test-key')], self.upstream.received)
        self.assertEqual(before, json.loads(self.upstream.bodies[0]))
        self.assertEqual(before, payload)
        observed = config.observe_gateway_configuration(headers, current_request(), video=True)
        self.assertEqual('gemini-3.1-pro-low', observed['model'])
        self.assertEqual('provider_default', observed['effectiveEffort'])
        self.assertEqual('complete-original-mp4-with-audio', observed['sourceMode'])
        self.assertFalse(observed['providerExecutionVerified'])
        self.assertFalse(observed['providerSamplingVerified'])
        self.assertEqual('STOP', json.loads(body)['candidates'][0]['finishReason'])

    def test_image_or_text_request_cannot_be_labeled_video(self):
        self.configure_video()
        for mime in ('image/png', 'audio/wav'):
            payload = gemini_payload()
            payload['contents'][0]['parts'][0]['inlineData']['mimeType'] = mime
            self.assertEqual(422, self.send(payload)[0])
        payload = gemini_payload()
        payload['contents'][0]['parts'] = [{'text': 'not-video'}]
        self.assertEqual(422, self.send(payload)[0])
        self.assertEqual([], self.upstream.received)

    def test_native_reader_keeps_the_fixed_model_and_no_gemini_text_endpoint(self):
        self.configure_video()
        self.assertEqual(404, self.send(gemini_payload(), endpoint='v1beta/models/other:generateContent')[0])
        self.assertEqual(404, gateway_fixture.GatewayTests.request(self,
            '/native_text/extract/' + GEMINI_ENDPOINT, payload=gemini_payload())[0])
        self.assertEqual([], self.upstream.received)

    def test_absent_or_lower_sampling_cannot_claim_high_sampling_header(self):
        self.configure_video()
        payload = gemini_payload()
        payload['contents'][0]['parts'][0].pop('videoMetadata')
        payload['contents'][0]['parts'][0].pop('mediaResolution')
        self.assertEqual(422, self.send(payload)[0])
        self.assertEqual([], self.upstream.received)


if __name__ == '__main__':
    unittest.main()
