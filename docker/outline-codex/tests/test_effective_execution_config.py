"""Current roles are strict; historical manifests remain truthful read-only data."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import effective_execution_config as config


def current_request():
    return {'originalNativeOnePass': True, 'kind': 'original',
        'nativeWorkflowProfile': config.PROFILE, 'model': 'gpt-6.1-sol', 'effort': 'max',
        'workflowPlanVersion': config.PLAN_VERSION, 'sourceSupplementLimit': 1,
        'modelGlobalConcurrency': 4, 'originalNativeVideoEvidence': True,
        'nativeSourceModel': 'gpt-6.1-sol', 'nativeSourceEffort': 'max',
        'nativeVideoMediaProfile': config.MEDIA_PROFILE, 'tolerancePercent': 10,
        'nativeGatewayTransportRoute': 'direct_https'}


class EffectiveConfigurationTests(unittest.TestCase):
    def test_current_source_header_proves_actual_sol_max_responses_route(self):
        payload = {'model': 'gpt-6.1-sol', 'reasoning': {'effort': 'max'},
            'input': [{'role': 'user', 'content': [{'type': 'input_text', 'text': 'synthetic'},
                {'type': 'input_image', 'image_url': 'data:image/png;base64,AA==', 'detail': 'original'}]}]}
        actual = config.gateway_configuration(base_url=config.PROVIDER_ORIGIN + '/v1',
            endpoint='responses', payload=payload, route='direct_https')
        observed = config.observe_gateway_configuration(
            {config.HEADER: config.gateway_configuration_header(actual)}, current_request(), video=True)
        self.assertEqual('gpt-6.1-sol', observed['model'])
        self.assertEqual('max', observed['effectiveEffort'])
        self.assertEqual('/v1/responses', observed['endpoint'])
        self.assertEqual('server-local-asr-png', observed['sourceMode'])
        self.assertFalse(observed['providerExecutionVerified'])
        self.assertNotIn('synthetic', json.dumps(observed))

    def test_outgoing_model_effort_route_and_origin_drift_are_rejected(self):
        for endpoint in ('responses', 'responses/compact', 'chat/completions'):
            for model, effort in (('gemini-3.1-pro-low', 'provider_default'),
                    ('gpt-6-astra', 'max'), ('gpt-6.1-sol', 'ultra'), ('gpt-6.1-sol', None)):
                with self.subTest(endpoint=endpoint, model=model, effort=effort):
                    payload = {'model': model, 'reasoning_effort': effort, 'reasoning': {'effort': effort}}
                    with self.assertRaises(config.ConfigurationMismatch):
                        config.gateway_configuration(base_url=config.PROVIDER_ORIGIN, endpoint=endpoint,
                            payload=payload, route='direct_https')
        with self.assertRaises(config.ConfigurationMismatch):
            config.gateway_configuration(base_url='https://example.invalid', endpoint='responses',
                payload={'model': 'gpt-6.1-sol', 'reasoning': {'effort': 'max'}}, route='direct_https')

    def test_current_manifest_and_saved_observation_are_closed(self):
        request = current_request()
        runtime = {'runtimeFingerprint': 'a' * 64, 'sourceManifestSHA256': 'b' * 64}
        manifest = config.build_execution_manifest(request, runtime)
        actual = config.gateway_configuration(base_url=config.PROVIDER_ORIGIN, endpoint='responses',
            payload={'model': 'gpt-6.1-sol', 'reasoning': {'effort': 'max'}}, route='direct_https')
        observed = config.observe_gateway_configuration({config.HEADER: config.gateway_configuration_header(actual)},
            request, video=True)
        sessions = {'onepass-read-video-1-http-0': {'status': 'completed',
            'responseDiagnostics': {'httpStatus': 200, 'gatewayConfiguration': observed}}}
        public = config.public_execution_manifest(manifest, sessions)
        self.assertEqual('gpt-6.1-sol', public['roles']['videoReader']['model'])
        self.assertEqual('max', public['roles']['videoReader']['requestedEffort'])
        self.assertEqual(1, len(public['gatewayObservations']))
        self.assertEqual(manifest, {key: value for key, value in public.items() if key != 'gatewayObservations'})
        corrupted = deepcopy(manifest)
        corrupted['roles']['videoReader']['model'] = 'gemini-3.1-pro-low'
        with self.assertRaises(config.ConfigurationMismatch):
            config.public_execution_manifest(corrupted, {})

    def test_historical_gemini_manifests_are_readable_but_not_executable(self):
        for plan in (config.HISTORICAL_READ_ONLY_PLAN_VERSION, config.PLAN_VERSION):
            with self.subTest(plan=plan):
                seed = {'runtimeFingerprint': 'a' * 64, 'sourceManifestSHA256': 'b' * 64,
                    'planVersion': plan}
                historical = config._historical_original_manifest(seed, 'direct_https')
                observed = config._historical_role(True, 'direct_https')
                observed.pop('requestedEffort')
                observed.update(schema=config.SCHEMA, requestedFps=2,
                    requestedResolution='MEDIA_RESOLUTION_HIGH', gatewayConfigurationObserved=True,
                    providerExecutionVerified=False, providerSamplingVerified=False)
                sessions = {'onepass-read-video-1-http-0': {'status': 'completed',
                    'responseDiagnostics': {'gatewayConfiguration': observed, 'httpStatus': 200}}}
                snapshot = deepcopy(historical)
                public = config.public_execution_manifest(historical, sessions)
                self.assertEqual('gemini-3.1-pro-low', public['roles']['videoReader']['model'])
                self.assertEqual(1, len(public['gatewayObservations']))
                self.assertEqual(snapshot, historical)
                old_request = current_request()
                old_request.update(nativeWorkflowProfile=config.HISTORICAL_PROFILE,
                    nativeSourceModel='gemini-3.1-pro-low', nativeSourceEffort='provider_default',
                    nativeVideoMediaProfile=config.HISTORICAL_MEDIA_PROFILE, effort='ultra', workflowPlanVersion=plan)
                with self.assertRaises(config.ConfigurationMismatch):
                    config.build_execution_manifest(old_request, seed)
                altered = deepcopy(historical)
                altered['media']['localFramesExtracted'] = False
                with self.assertRaises(config.ConfigurationMismatch):
                    config.public_execution_manifest(altered, {})


    def test_retired_gpt_reader_is_only_truthful_read_only_history(self):
        request = current_request()
        manifest = config._historical_gpt_manifest(
            {'runtimeFingerprint': 'a' * 64, 'sourceManifestSHA256': 'b' * 64}, 'direct_https')
        reader = config._gpt_source_role('direct_https')
        reader.pop('requestedEffort')
        reader.update(schema=config.SCHEMA, sourceMode='server-local-asr-png',
            providerSamplingVerified=False, gatewayConfigurationObserved=True, providerExecutionVerified=False)
        public = config.public_execution_manifest(manifest, {'onepass-read-video-1-http-0': {
            'status': 'failed', 'responseDiagnostics': {'gatewayConfiguration': reader}}})
        self.assertEqual('gpt-6.1-sol', public['roles']['videoReader']['model'])
        self.assertEqual('server-local-frames-and-asr', public['media']['input'])
        self.assertEqual(1, len(public['gatewayObservations']))
        request.update(nativeWorkflowProfile=config.HISTORICAL_GPT_PROFILE,
            nativeSourceModel='gpt-6.1-sol', nativeSourceEffort='max',
            nativeVideoMediaProfile='gpt-local-frames-asr-v1')
        with self.assertRaises(config.ConfigurationMismatch):
            config.build_execution_manifest(request, manifest)
    def test_r7_gemini_id_history_remains_readable_and_not_executable(self):
        manifest = config._historical_gemini_id_manifest(
            {'runtimeFingerprint': 'a' * 64, 'sourceManifestSHA256': 'b' * 64}, 'direct_https')
        public = config.public_execution_manifest(manifest, {})
        self.assertEqual('gemini-3.1-pro-low', public['roles']['videoReader']['model'])
        self.assertEqual('complete-original-mp4-with-audio', public['media']['input'])
        self.assertEqual(manifest, {k: val for k, val in public.items() if k != 'gatewayObservations'})
        request = current_request()
        request.update(nativeWorkflowProfile=config.HISTORICAL_GEMINI_ID_PROFILE,
            nativeSourceModel='gemini-3.1-pro-low', nativeSourceEffort='provider_default',
            nativeVideoMediaProfile='native-video-fps2-high-v1')
        with self.assertRaises(config.ConfigurationMismatch):
            config.build_execution_manifest(request, manifest)

    def test_gemini_requests_cannot_be_forwarded_or_observed_as_gpt(self):
        endpoint = 'v1beta/models/gemini-3.1-pro-low:generateContent'
        with self.assertRaises(config.ConfigurationMismatch):
            config.gateway_configuration(base_url=config.PROVIDER_ORIGIN,
                endpoint=endpoint, payload={}, route='direct_https')
        role = config._historical_role(True, 'direct_https')
        role.pop('requestedEffort')
        role.update(schema=config.SCHEMA, sourceMode='complete-original-mp4-with-audio',
            requestedFps=2, requestedResolution='MEDIA_RESOLUTION_HIGH')
        with self.assertRaises(config.ConfigurationMismatch):
            config.observe_gateway_configuration({config.HEADER: config.gateway_configuration_header(role)},
                current_request(), video=True)


if __name__ == '__main__':
    unittest.main()
