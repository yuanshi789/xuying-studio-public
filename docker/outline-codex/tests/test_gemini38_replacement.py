"""Gemini 3.8 canonical replacement through synthetic native HTTP replies."""
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from xml.sax.saxutils import escape
from zipfile import ZipFile
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_gemini_writer_retry import Context, core, reply
from canonical_xlsx import parse
import effective_execution_config as config
import native_video_evidence as native
import validation as v
from gemini_replacement_desktop_workflow import GeminiReplacementNativeWorkflow
from replacement_native_canonical_hybrid import PROFILE, PLAN_VERSION
from replacement_native_workflow import rule_id
from run_store import normalize_request, RunCancelled, RunnerError


def workbook(path, sheets):
    """Minimal source workbook; production parser still verifies exact bytes."""
    with ZipFile(path, 'w') as book:
        names, relationships = [], []
        for index, (name, rows) in enumerate(sheets.items(), 1):
            names.append(f'<sheet name="{escape(name)}" sheetId="{index}" r:id="r{index}"/>')
            relationships.append(f'<Relationship Id="r{index}" Target="worksheets/sheet{index}.xml" Type="worksheet"/>')
            values = []
            for number, row in enumerate(rows, 1):
                cells = ''.join(f'<c r="{chr(65 + column)}{number}" t="inlineStr"><is><t>{escape(str(value))}</t></is></c>'
                    for column, value in enumerate(row))
                values.append(f'<row r="{number}">{cells}</row>')
            book.writestr(f'xl/worksheets/sheet{index}.xml',
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
                + ''.join(values) + '</sheetData></worksheet>')
        book.writestr('xl/workbook.xml',
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
            + ''.join(names) + '</sheets></workbook>')
        book.writestr('xl/_rels/workbook.xml.rels',
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            + ''.join(relationships) + '</Relationships>')
    snapshot = parse(path)
    return {'path': path.name, 'sha256': snapshot['sourceSha256'], 'workbookCanonical': snapshot}


class Gemini38ReplacementTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        token = self.root / 'token'; token.write_text('SYNTHETIC_NOT_SECRET')
        self.env = patch.dict(os.environ, {'CODEX_GATEWAY_URL': 'http://synthetic.invalid',
            'GATEWAY_AUTH_TOKEN_FILE': str(token)})
        self.env.start(); self.addCleanup(self.env.stop)
        self.body = {'kind': 'episode_body', 'episode': 1,
            'summary': '甲' * 50, 'synopsis': '甲' * 200, 'content': '甲' * 500, 'notes': ['原文备注']}
        self.template = workbook(self.root / 'template.xlsx', {
            '原文大纲': [['集号', '50字', '200字', '500字', '备注']],
            '核心事件': [['事件']], '核心人物': [['人物']]})
        self.rules = workbook(self.root / 'rules.xlsx', {'规则': [['第1集：将甲的关系改为盟友']]})
        self.sent = []

    def request(self, source_kind='generated-outline'):
        document = {'kind': 'original', 'episodes': [{key: value for key, value in self.body.items()
            if key not in ('kind', 'notes')}], 'notes': ['第1集：原文备注']}
        source = {'kind': source_kind, 'document': document, 'documentSha256': v.digest(document)}
        if source_kind == 'canonical-xlsx':
            source = {'kind': source_kind, **workbook(self.root / 'source.xlsx', {'原文大纲': [
                ['集号', '50字', '200字', '500字', '备注'],
                ['1', self.body['summary'], self.body['synopsis'], self.body['content'], '原文备注']]})}
        return {'jobId': 'synthetic-replacement', 'workerToken': 'synthetic-worker',
            'inputFingerprint': 'a' * 64, 'revision': 0, 'kind': 'replacement', 'title': '合成剧',
            'replacementNativeCanonicalHybrid': True, 'replacementWorkflowProfile': PROFILE,
            'replacementPlanVersion': PLAN_VERSION, 'nativeWorkflowProfile': native.GEMINI38_REPLACEMENT_PROFILE,
            'model': native.FLASH_SOURCE_MODEL, 'effort': 'provider_default', 'actualEngine': 'gemini-native',
            'originalNativeVideoEvidence': False, 'originalNativeAllGemini': False,
            'tolerancePercent': 10, 'replacementTargetScope': 'explicit-rule-union',
            'useModelForReplacementBody': True, 'maxContentRepairRounds': 1,
            'nativeGatewayTransportRoute': 'direct_https', 'targetEpisodes': [1],
            'input': {'template': deepcopy(self.template), 'replacement': deepcopy(self.rules),
                'source': source, 'expectedEpisodes': [1]}}

    def flow(self, source_kind='generated-outline'):
        context = Context(self.root)
        context.reserve_model_call = lambda: setattr(context, 'calls', context.calls + 1)
        context.request = normalize_request(self.request(source_kind), self.root)
        context.update = lambda message, **values: context.persist(progress=message, **values)
        flow = GeminiReplacementNativeWorkflow(context)
        self.addCleanup(lambda: [client.close() for client in context.clients])
        return context, flow

    def opener(self, context, flow):
        owner = self
        class Opener:
            def open(self, request, timeout):
                context.clients[-1]._record_body_sent()
                payload = json.loads(request.data)
                owner.sent.append((request.full_url, payload))
                schema = payload['generationConfig']['responseSchema']['properties']
                if 'rows' in schema:
                    result = {'rows': [{'id': rule_id(row), 'type': 'complex', 'episodes': [1],
                        'source': '', 'target': '', 'change': row['text'], 'ambiguous': False,
                        'reason': '合成规则范围明确'} for row in flow.prepared['rulesParsed']], 'notes': []}
                elif 'checks' in schema:
                    prompt = payload['contents'][0]['parts'][-1]['text']
                    material = json.loads(prompt.split('\n', 1)[1])
                    evidence = material['originalEvidence'][0]['sentenceId']
                    result = {'checks': [{'sentenceId': row['sentenceId'], 'status': 'supported',
                        'evidenceIds': [evidence], 'specificIssue': ''} for row in material['sentences']],
                        'ruleChecks': [{'ruleId': row['ruleId'], 'status': 'supported',
                            'specificIssue': ''} for row in material['rules']], 'notes': []}
                elif 'events' in schema:
                    result = core()
                else:
                    result = deepcopy(owner.body)
                info = config.gateway_configuration(base_url=config.PROVIDER_ORIGIN,
                    endpoint='v1beta/models/gemini-3.8-flash-high:generateContent',
                    payload=payload, route='direct_https')
                class Response:
                    status = 200
                    headers = {'Content-Type': 'application/json', config.HEADER:
                        config.gateway_configuration_header(info)}
                    def __enter__(self): return self
                    def __exit__(self, *args): pass
                    def read(self, limit): return json.dumps(reply(result=result)).encode()
                return Response()
        return Opener()

    def test_both_source_forms_keep_complete_canonical_chain_and_native_receipts(self):
        for source_kind in ('generated-outline', 'canonical-xlsx'):
            with self.subTest(source=source_kind):
                self.sent.clear()
                context, flow = self.flow(source_kind)
                before = deepcopy(context.request)
                with patch('urllib.request.build_opener', return_value=self.opener(context, flow)), \
                        patch('direct_review_transport.DirectReviewClient.ask', side_effect=AssertionError('GPT forbidden')):
                    result = flow.run()
                self.assertEqual('completed', result['status'], result.get('issues'))
                self.assertEqual(before, context.request)
                self.assertEqual(4, context.calls)
                self.assertTrue(all('/native_text/replace/v1beta/models/gemini-3.8-flash-high:generateContent'
                    in url for url, _ in self.sent))
                self.assertTrue(all(len(payload['contents'][0]['parts']) == 1 for _, payload in self.sent))
                receipt = result['receipt']
                self.assertEqual('gemini-native', receipt['actualEngine'])
                self.assertTrue(receipt['modelReviewPerformed'])
                calls = [receipt['mappingCall'], receipt['programValidations'][0]['writerCall'],
                    receipt['compactAudits'][0]['audit'], receipt['coreCall']]
                self.assertEqual(['mapping', 'complex-write', 'compact-review', 'build-core'],
                    [row['role'] for row in calls])
                self.assertTrue(all(row['transport'] == 'gemini-native-text'
                    and row['model'] == native.FLASH_SOURCE_MODEL
                    and row['finishReason'] == 'STOP' for row in calls))
                manifest = config.build_execution_manifest(context.request, context.runtime_identity)
                public = config.public_execution_manifest(manifest, context.sessions)
                self.assertEqual(4, len(public['gatewayObservations']))
                self.assertTrue(public['modelReviewPerformed'])
                self.assertEqual(receipt, context.checkpoints['replacement-native-delivery']['receipt'])

    def test_profile_and_model_are_frozen_and_old_gpt_contract_is_unchanged(self):
        request = self.request()
        for field, value in [('model', native.GEMINI4_SOURCE_MODEL), ('effort', 'high'),
                ('actualEngine', 'codex-app-server')]:
            with self.subTest(field=field), self.assertRaises((RunnerError, ValueError)):
                normalize_request({**request, field: value}, self.root)
        old = {key: value for key, value in request.items() if key not in
            ('nativeWorkflowProfile', 'actualEngine', 'originalNativeVideoEvidence', 'originalNativeAllGemini')}
        old.update(model='gpt-6.1-sol', effort='ultra')
        self.assertEqual('ultra', normalize_request(old, self.root)['effort'])

    def test_cancel_before_first_call_never_starts_gpt_or_native_http(self):
        context, flow = self.flow()
        context.cancelled = True
        with patch('urllib.request.build_opener', side_effect=AssertionError('no HTTP')), \
                self.assertRaises(RunCancelled):
            flow.run()
        self.assertEqual(0, context.calls)

    def test_public_manifest_rejects_model_profile_mismatch(self):
        context, _ = self.flow()
        manifest = config.build_execution_manifest(context.request, context.runtime_identity)
        manifest['geminiReplacementProfile'] = native.GEMINI4_REPLACEMENT_PROFILE
        with self.assertRaises(config.ConfigurationMismatch):
            config.public_execution_manifest(manifest, {})

    def test_server_selects_gemini_workflow_and_never_constructs_codex_client(self):
        from server import RunManager
        from replacement_native_workflow import ReplacementIdleClient
        manager = RunManager(self.root / 'state', self.root,
            client_factory=lambda context: (_ for _ in ()).throw(AssertionError('Codex client forbidden')))
        self.addCleanup(manager.shutdown)
        selected = []
        def workflow(context, client):
            selected.append(type(client))
            return {'status': 'completed', 'result': {}, 'receipt': {}, 'issues': []}
        with patch('gemini_replacement_desktop_workflow.run_gemini_replacement_desktop_workflow', workflow):
            state, _ = manager.create(self.request())
            for _ in range(100):
                state = manager.store.get(state['runId'])
                if state['quiescent']:
                    break
                time.sleep(.01)
        self.assertEqual('completed', state['status'], state.get('issues'))
        self.assertEqual([ReplacementIdleClient], selected)
        self.assertEqual(0, state['modelCalls'])

    def test_recoverable_run_keeps_frozen_gemini_profile_when_defaults_change(self):
        from server import RunManager
        manager = RunManager(self.root / 'resume-state', self.root,
            client_factory=lambda context: (_ for _ in ()).throw(AssertionError('Codex client forbidden')))
        self.addCleanup(manager.shutdown)
        seen = []
        def workflow(context, client):
            seen.append((context.request['model'], context.request['nativeWorkflowProfile']))
            if len(seen) == 1:
                raise RunnerError('RPC_EXITED', 'synthetic recoverable interruption', 503)
            return {'status': 'completed', 'result': {}, 'receipt': {}, 'issues': []}
        def wait_for_quiet(run_id):
            for _ in range(100):
                current = manager.store.get(run_id)
                if current['quiescent']: return current
                time.sleep(.01)
            self.fail('synthetic run did not become quiescent')
        with patch('gemini_replacement_desktop_workflow.run_gemini_replacement_desktop_workflow', workflow):
            state, _ = manager.create(self.request())
            self.assertEqual('recoverable', wait_for_quiet(state['runId'])['status'])
            with patch.dict(os.environ, {'OUTLINE_CODEX_REPLACEMENT_MODEL': 'gpt-6.1-sol'}):
                manager.attach(state['runId'], {'workerToken': 'synthetic-worker', 'resume': True})
                self.assertEqual('completed', wait_for_quiet(state['runId'])['status'])
        self.assertEqual([(native.FLASH_SOURCE_MODEL, native.GEMINI38_REPLACEMENT_PROFILE)] * 2, seen)
        self.assertEqual(0, manager.store.get(state['runId'])['modelCalls'])

    def test_gateway_forwards_38_replace_route_unchanged_and_records_actual_model(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading
        import urllib.request
        import gateway
        from gemini_writer_contract import bind_prompt
        schema = {'type': 'OBJECT', 'properties': {'value': {'type': 'STRING'}}, 'required': ['value']}
        prompt = bind_prompt('synthetic replacement material', schema, None, [])
        payload = {'contents': [{'role': 'user', 'parts': [{'text': prompt}]}],
            'generationConfig': {'responseMimeType': 'application/json', 'responseSchema': schema}}
        received = []
        class Upstream(BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_POST(self):
                received.append((self.path, json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
                raw = json.dumps(reply(result={'value': 'synthetic'})).encode()
                self.send_response(200); self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)
        upstream = ThreadingHTTPServer(('127.0.0.1', 0), Upstream)
        service = ThreadingHTTPServer(('127.0.0.1', 0), gateway.Gateway)
        service.token = 'test-token'; service.native_video_key = 'test-key'
        service.keys = {'extract': 'test-key', 'replace': 'test-key'}
        service.native_video_base_url = 'http://127.0.0.1:' + str(upstream.server_port)
        service.base_url = service.native_video_base_url + '/v1'
        service.transport_route = 'direct_https'
        service.opener = urllib.request.build_opener(gateway.NoRedirect())
        service.admission = gateway.AccountAdmission()
        threads = [threading.Thread(target=server.serve_forever, daemon=True) for server in (upstream, service)]
        for thread in threads: thread.start()
        try:
            route = '/native_text/replace/v1beta/models/gemini-3.8-flash-high:generateContent'
            request = urllib.request.Request('http://127.0.0.1:' + str(service.server_port) + route,
                json.dumps(payload).encode(), {'Authorization': 'Bearer test-token', 'Content-Type': 'application/json'})
            with patch('effective_execution_config._approved_origin', return_value=config.PROVIDER_ORIGIN), \
                    patch.object(gateway, 'log_record'):
                with urllib.request.urlopen(request, timeout=3) as response:
                    self.assertEqual(200, response.status)
                    observed = json.loads(response.headers[config.HEADER])
                    self.assertEqual(native.FLASH_SOURCE_MODEL, observed['model'])
                    response.read()
            self.assertEqual([('/v1beta/models/gemini-3.8-flash-high:generateContent', payload)], received)
        finally:
            for server in (service, upstream): server.shutdown(); server.server_close()
            for thread in threads: thread.join(timeout=2)


if __name__ == '__main__': unittest.main()
