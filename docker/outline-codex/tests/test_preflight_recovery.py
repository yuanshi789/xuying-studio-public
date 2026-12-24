"""Pure authenticated recovery proofs preserve every failure and source file."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))

from preflight_recovery import prove
from run_store import RunStore, RunnerError, digest, normalize_request
from server import RunManager, make_server
from test_native_resume_admission import current_request


class PreflightRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'source'
        self.source.mkdir()
        self.store = RunStore(self.root / 'runs')
        self.base = current_request(self.source, self.store.runtime_identity['runtimeFingerprint'])
        self.real, _ = self.store.create(normalize_request(self.base, self.source))
        with patch('run_store.now', return_value='2026-10-10T03:40:10+00:00'):
            self.store.update(self.real['runId'], lambda row: row.update(status='failed', quiescent=True,
                executionId='real-execution', processes={}, createdAt='2026-10-10T03:40:00+00:00',
                pipelineProgress={'startedAt': '2026-10-10T03:40:01+00:00', 'elapsedSeconds': 1.5, 'stage': 'build-cast-index'}))
        self.rejected = []
        previous = self.real
        for revision in (1, 2):
            request = deepcopy(self.base)
            request['revision'] = revision
            request['input'].update(resumeFromRunId=previous['runId'], previousInputFingerprint=previous['inputFingerprint'])
            request['inputFingerprint'] = digest(request['input'])
            state = self.store.stop_by_input(request)
            self.rejected.append((request, state))
            previous = state
        self.current, self.tombstone = self.rejected[-1]

    def proof(self, request=None):
        with self.store.locked():
            return prove(self.store, self.tombstone['runId'], {'request': request or self.current}, self.source)

    def snapshot(self):
        return {str(path.relative_to(self.root)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in self.root.rglob('*') if path.is_file()}

    def test_exact_chain_source_hash_and_elapsed_proof_is_read_only(self):
        before = self.snapshot()
        proof = self.proof()
        self.assertEqual(proof['sourceRunId'], self.real['runId'])
        self.assertEqual([row['revision'] for row in proof['rejectedChain']], [2, 1])
        self.assertEqual(proof['sourceElapsedSeconds'], 9)
        self.assertEqual(proof['sourceState']['pipelineProgress']['elapsedSeconds'], 1.5)
        self.assertEqual(proof['inputContentFingerprint'], digest(self.base['input']))
        self.assertEqual(len(proof['sourceMediaBindings']), 2)
        self.assertTrue(all(row['verified'] for row in proof['sourceMediaBindings']))
        self.assertTrue(proof['readOnly'])
        self.assertFalse(proof['resultsReused'])
        self.assertFalse(proof['modelCallsStarted'])
        self.assertNotIn('fixture-owner', json.dumps(proof))
        self.assertNotIn('workerToken', json.dumps(proof))
        self.assertNotIn('sessions', proof['sourceState'])
        self.assertEqual(self.snapshot(), before)

    def test_false_tombstone_execution_or_output_metadata_is_rejected(self):
        for change in ({'executionId': 'hidden'}, {'sessions': {'attempt': {}}}, {'process': {'pid': 123}},
                {'processes': {'hidden': {'pid': 123}}}, {'modelCalls': 1}, {'result': {}}, {'preview': {}},
                {'runtimeFingerprint': 'e' * 64}, {'quiescent': False}, {'status': 'failed'}, {'mapping': {}},
                {'modelCalls': False}):
            original = self.store.get(self.tombstone['runId'])
            self.store.update(self.tombstone['runId'], lambda row: row.update(change))
            with self.subTest(change=change), self.assertRaises(RunnerError):
                self.proof()
            self.store.update(self.tombstone['runId'], lambda row: (row.clear(), row.update(original)))

    def test_hidden_request_or_checkpoint_directory_rejects_tombstone(self):
        directory = self.store.directory(self.rejected[0][1]['runId'])
        for name in ('request.json', 'checkpoints'):
            path = directory / name
            if name.endswith('.json'):
                path.write_text('{}')
            else:
                path.mkdir()
            with self.subTest(name=name), self.assertRaises(RunnerError):
                self.proof()
            if path.is_dir():
                path.rmdir()
            else:
                path.unlink()

    def test_source_content_hash_changes_are_rejected(self):
        (self.source / 'episode.mp4').write_bytes(b'changed')
        with self.assertRaises(RunnerError):
            self.proof()

    def test_source_request_hash_corruption_is_rejected(self):
        path = self.store.directory(self.real['runId']) / 'request.json'
        request = json.loads(path.read_text())
        request['title'] = 'changed'
        path.write_text(json.dumps(request))
        with self.assertRaises(RunnerError):
            self.proof()

    def test_profile_model_effort_and_unknown_input_drift_are_rejected(self):
        for key, value in (('nativeWorkflowProfile', 'legacy'), ('model', 'gemini-3.1-pro'),
                ('effort', 'ultra'), ('expectedRuntimeFingerprint', 'e' * 64), ('budgetSeconds', 500)):
            request = deepcopy(self.current)
            request[key] = value
            with self.subTest(key=key), self.assertRaises(RunnerError):
                self.proof(request)
        request = deepcopy(self.current)
        request['input']['facts'] = []
        request['inputFingerprint'] = digest(request['input'])
        with self.assertRaises(RunnerError):
            self.proof(request)

    def test_same_job_contiguous_chain_and_current_owner_are_required(self):
        for field, value in (('jobId', 'other-job'), ('revision', 8), ('inputFingerprint', 'e' * 64),
                ('workerToken', 'stale-owner')):
            request = deepcopy(self.current)
            request[field] = value
            with self.subTest(field=field), self.assertRaises(RunnerError):
                self.proof(request)

    def test_actual_source_quiescence_runtime_and_start_are_required(self):
        for change in ({'quiescent': False}, {'processes': {'hidden': {'pid': 123}}},
                {'runtimeFingerprint': 'e' * 64}, {'pipelineProgress': None}, {'executionId': None}):
            original = self.store.get(self.real['runId'])
            self.store.update(self.real['runId'], lambda row: row.update(change))
            with self.subTest(change=change), self.assertRaises(RunnerError):
                self.proof()
            self.store.update(self.real['runId'], lambda row: (row.clear(), row.update(original)))

    def test_invalid_rejection_timestamps_and_unexpected_proof_keys_are_rejected(self):
        original = self.store.get(self.tombstone['runId'])
        for value in ('bad-time', '2026-10-10T00:00:00', '2099-01-01T00:00:00+00:00'):
            self.store.update(self.tombstone['runId'], lambda row: row.update(createdAt=value))
            with self.subTest(value=value), self.assertRaises(RunnerError):
                self.proof()
            self.store.update(self.tombstone['runId'], lambda row: (row.clear(), row.update(original)))
        with self.assertRaises(RunnerError):
            prove(self.store, self.tombstone['runId'], {'request': self.current, 'sourceRunId': self.real['runId']}, self.source)

    def test_authenticated_http_proof_never_launches_models_or_changes_state(self):
        manager = RunManager(self.store.root, self.source, None, None)
        self.addCleanup(manager.shutdown)
        server = make_server(manager, 'fixture-http-auth', ('127.0.0.1', 0))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f'http://127.0.0.1:{server.server_port}/v1/runs/{self.tombstone["runId"]}/preflight-recovery'
        payload = json.dumps({'request': self.current}).encode()
        with self.assertRaises(HTTPError) as denied:
            urlopen(Request(url, data=payload, headers={'Content-Type': 'application/json'}))
        self.assertEqual(denied.exception.code, 401)
        before = self.snapshot()
        with patch.object(manager, '_launch', side_effect=AssertionError('must not launch')):
            response = urlopen(Request(url, data=payload, headers={'Content-Type': 'application/json',
                'Authorization': 'Bearer fixture-http-auth'}))
            self.assertEqual(response.status, 200)
            self.assertEqual(json.loads(response.read())['sourceRunId'], self.real['runId'])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(manager._controls, {})


if __name__ == '__main__':
    unittest.main()
