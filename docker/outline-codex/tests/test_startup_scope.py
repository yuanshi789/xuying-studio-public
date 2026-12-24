import copy
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

import validation as v
from run_store import RunStore, RunnerError, RunCancelled, atomic_json
from server import WorkflowContext
from gemini_desktop_workflow import GeminiDesktopWorkflow
from desktop_source_binding_scope import SourceBindingAncestry


class StartupScopeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = RunStore(Path(self.temp.name))
        self.ids = ['a'*32, 'b'*32, 'c'*32]
        self.requests = {}
        for index, run in enumerate(reversed(self.ids)):
            inputs = {'template': 'same', 'videos': []}
            if index:
                previous = list(reversed(self.ids))[index - 1]
                inputs.update(resumeFromRunId=previous,
                    previousInputFingerprint=self.requests[previous]['inputFingerprint'])
            request = {'jobId': 'job-test', 'kind': 'original', 'model': 'gemini-test',
                'effort': 'provider_default', 'input': inputs, 'inputFingerprint': v.digest(inputs)}
            self.requests[run] = request
            directory = self.store.directory(run); directory.mkdir()
            state = {'runId': run, 'jobId': request['jobId'], 'executionId': 'exec-' + run,
                'inputFingerprint': request['inputFingerprint'], 'status': 'running' if run == self.ids[0] else 'failed',
                'quiescent': run != self.ids[0], 'stopRequested': False, 'sessions': {}}
            atomic_json(directory / 'request.json', request)
            self.store._write_state_unlocked(directory, state)
        self.flow = GeminiDesktopWorkflow.__new__(GeminiDesktopWorkflow)
        self.flow.ctx = WorkflowContext.__new__(WorkflowContext)
        self.flow.ctx.store = self.store
        self.flow.ctx.run_id = self.ids[0]
        self.flow.ctx.execution_id = 'exec-' + self.ids[0]
        self.flow.ctx.cancel_event = threading.Event()
        self.flow.ctx.control = types.SimpleNamespace(client=types.SimpleNamespace())
        self.flow.ctx.deadline = time.monotonic() + 3600
        self.flow.request = self.requests[self.ids[0]]
        self.flow.inputs = self.flow.request['input']
        self.flow.tolerance = 10
        self.flow.content_key = 'content'

    def change(self, run, name, field, value):
        path = self.store.directory(run) / name
        data = json.loads(path.read_text()); data[field] = value; atomic_json(path, data)

    def test_only_membership_reused_source_state_not_returned(self):
        with patch.object(self.flow, '_content_block_ancestor', wraps=self.flow._content_block_ancestor) as call:
            with SourceBindingAncestry(self.flow, enabled=True) as scope:
                self.assertIsNone(scope.require(self.ids[2]))
                self.assertIsNone(scope.require(self.ids[2]))
                self.assertEqual(call.call_count, 1)
            self.assertEqual(scope.cache, {})

    def test_default_and_current_never_reuse(self):
        for enabled, source in [(False, self.ids[2]), (True, self.ids[0])]:
            with self.subTest(enabled=enabled, source=source):
                with patch.object(self.flow, '_content_block_ancestor', wraps=self.flow._content_block_ancestor) as call:
                    with SourceBindingAncestry(self.flow, enabled=enabled) as scope:
                        scope.require(source); scope.require(source)
                    self.assertEqual(call.call_count, 2)

    def test_intermediate_request_state_and_control_changes_rejected(self):
        for name, field, value in [('request.json','model','changed'), ('state.json','sessions',{'changed': {}}),
                ('control.json','executionId','changed'), ('control.json','stopRequested',True),
                ('control.json','_ownerTokenHash','new-owner')]:
            with self.subTest(name=name, field=field):
                path = self.store.directory(self.ids[1]) / name; original = path.read_bytes()
                try:
                    with SourceBindingAncestry(self.flow, enabled=True) as scope:
                        scope.require(self.ids[2])
                        self.change(self.ids[1], name, field, value)
                        with self.assertRaises(RunnerError) as error: scope.require(self.ids[2])
                        self.assertEqual(error.exception.code, 'DESKTOP_SOURCE_BINDINGS_CHANGED')
                        scope.cache.clear()
                finally: path.write_bytes(original)

    def test_atomic_same_byte_replacement_rejected(self):
        with SourceBindingAncestry(self.flow, enabled=True) as scope:
            scope.require(self.ids[2])
            path = self.store.directory(self.ids[1]) / 'request.json'
            other = path.with_suffix('.replacement'); other.write_bytes(path.read_bytes()); os.replace(other,path)
            with self.assertRaises(RunnerError): scope.require(self.ids[2])
            scope.cache.clear()

    def test_in_place_mtime_disguise_rejected_by_ctime(self):
        with SourceBindingAncestry(self.flow, enabled=True) as scope:
            scope.require(self.ids[2])
            path = self.store.directory(self.ids[1]) / 'request.json'; before = path.stat()
            payload = path.read_bytes(); path.write_bytes(payload.replace(b'gemini-test', b'gemini-best'))
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
            with self.assertRaises(RunnerError): scope.require(self.ids[2])
            scope.cache.clear()

    def test_normal_current_progress_mutation_allowed(self):
        with SourceBindingAncestry(self.flow, enabled=True) as scope:
            scope.require(self.ids[2])
            state = self.store.get(self.ids[0]); state['progress'] = 'next'
            self.store._write_state_unlocked(self.store.directory(self.ids[0]), state)
            scope.require(self.ids[2])

    def test_current_stop_and_execution_rejected(self):
        for field, value in [('stopRequested', True), ('executionId', 'different')]:
            with self.subTest(field=field):
                path = self.store.directory(self.ids[0]) / 'control.json'; original = path.read_bytes()
                try:
                    with SourceBindingAncestry(self.flow, enabled=True) as scope:
                        scope.require(self.ids[2]); self.change(self.ids[0], 'control.json', field, value)
                        with self.assertRaises(RunCancelled): scope.require(self.ids[2])
                        path.write_bytes(original)
                finally: path.write_bytes(original)

    def test_deleted_job_rejected_even_when_cached(self):
        with SourceBindingAncestry(self.flow, enabled=True) as scope:
            scope.require(self.ids[2])
            with patch.object(self.store, 'require_job_not_deleted', side_effect=RunnerError('JOB_DELETED', 'deleted', 410)):
                with self.assertRaises(RunnerError): scope.require(self.ids[2])

    def test_missing_control_materialization_preserves_full_auth(self):
        (self.store.directory(self.ids[1]) / 'control.json').unlink()
        with patch.object(self.flow, '_content_block_ancestor', wraps=self.flow._content_block_ancestor) as call:
            with SourceBindingAncestry(self.flow, enabled=True) as scope:
                scope.require(self.ids[2]); scope.require(self.ids[2])
            self.assertEqual(call.call_count, 1)

    def test_none_is_not_cached(self):
        with patch.object(self.flow, '_content_block_ancestor', return_value=None) as call:
            with SourceBindingAncestry(self.flow, enabled=True) as scope:
                scope.require(self.ids[2]); scope.require(self.ids[2]); self.assertEqual(scope.cache,{})
            self.assertEqual(call.call_count,2)

    def test_exit_checks_intermediate_state(self):
        with self.assertRaises(RunnerError):
            with SourceBindingAncestry(self.flow, enabled=True) as scope:
                scope.require(self.ids[2]); self.change(self.ids[1], 'state.json', 'sessions', {'late': {}})

    def test_input_change_rejected_before_reuse(self):
        with self.assertRaises(RunnerError):
            with SourceBindingAncestry(self.flow, enabled=True) as scope:
                scope.require(self.ids[2]); self.flow.inputs['other'] = 'new'; scope.require(self.ids[2])

if __name__ == '__main__': unittest.main()
