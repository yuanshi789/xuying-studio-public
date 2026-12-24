"""Synthetic HTTP boundary with actual native wire/session/receipt machinery.

Existing original-source authentication and frame decoding use fixtures; they
are independently covered by the production Java/source tests. No paid model.
"""
from copy import deepcopy
import base64
import hashlib
import json
import os
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
RUNTIME = Path(os.environ.get('OUTLINE_ENTITY_RUNTIME', str(HERE.parent / 'candidate')))
BASE_TESTS = HERE.parents[1] / 'source-clock-candidate' / 'independent-tests'
sys.path[:0] = [str(RUNTIME), str(BASE_TESTS)]
os.environ['OUTLINE_GEMINI_WRITER_RUNTIME'] = str(RUNTIME)
import test_gemini_writer_retry as wire
import desktop_entity_conflicts as pure
import desktop_entity_conflict_runtime as runtime
import validation as v
from run_store import RunnerError, RunCancelled

PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aDXkAAAAASUVORK5CYII=')


class EntityRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.f = wire.GeminiWriterRecovery('test_max_tokens_retries_only_failed_episode_and_preserves_original_media')
        self.f.setUp()
        self.ctx, self.flow = self.f.context, self.f.flow
        body = wire.body()
        body.update(summary='他来到青云集团。' + '人' * 42, synopsis='他在清云集团工作。' + '事' * 192,
            content='清云集团联系他。' + '情' * 493, notes=['历史备注不可改'])
        with patch('urllib.request.build_opener', return_value=self.f.opener(wire.reply(result=body))):
            raw, session = self.flow._ask_native('write-1', 'synthetic original body', v.schema('body'))
        receipt = self.flow.body_candidate_record(1, raw, session, raw, None)
        self.base = deepcopy(body)
        self.flow.bodies = {1: deepcopy(body)}
        self.flow.body_records = {1: deepcopy(receipt)}
        self.flow.notes = {1: deepcopy(body['notes'])}
        self.body_checkpoint = {'profile': 'desktop-agent-v1', 'contentKey': self.flow.content_key,
            'body': deepcopy(body), 'receipt': deepcopy(receipt), 'session': deepcopy(self.flow.sessions[session])}
        self.ctx.checkpoint('desktop-body-1', self.body_checkpoint)
        self.flow.sources = {1: {'episode': 1, 'scenes': [
            {'start': 0., 'end': .45, 'description': '他在青云集团。', 'dialogue': '青云集团来信。'},
            {'start': .45, 'end': .99, 'description': '他在清云集团。', 'dialogue': '清云集团来信。'}]}}
        self.flow.source_sessions = {1: 'synthetic-source-1'}
        self.flow.reads = {'synthetic-source-1': {'session': 'synthetic-source-1',
            'observationSha256': v.digest(self.flow.sources[1]), 'videoSha256': self.f.video['sha256'],
            'nativeMediaReceipt': {'syntheticSourceOnly': 1}, 'originalRunId': self.ctx.run_id}}
        self.source_check = patch.object(wire.writer.GeminiDesktopWorkflow, '_validate_flash_source_cache', return_value={})
        self.source_check.start()
        self.flow.preloaded_frame = self.frame

    def frame(self, episode, second):
        path = self.f.root / f'frame-{episode}-{second:.9f}.png'
        if not path.exists():
            path.write_bytes(PNG)
        return {'episode': episode, 'timeSeconds': second, 'path': str(path),
            'sha256': hashlib.sha256(PNG).hexdigest(), 'videoSha256': self.f.video['sha256']}

    def tearDown(self):
        self.source_check.stop()
        self.f.tearDown()

    def verdict(self, material, unresolved=False):
        decisions = []
        for group in material['groups']:
            canonical = next(row for row in group['candidates'] if row['name'] == '青云集团')
            occurrences = []
            for row in group['occurrences']:
                choice = 'unresolved' if unresolved else 'keep' if row['variant'] == '青云集团' else 'replace'
                occurrences.append({'occurrenceId': row['occurrenceId'], 'decision': choice,
                    'candidateId': canonical['candidateId'] if choice == 'replace' else '',
                    'reason': '合成原图裁决', 'evidence': [] if unresolved else [
                        {'frameId': group['allowedFrameIds'][0], 'quote': '青云集团'}]})
            decisions.append({'groupId': group['id'], 'occurrences': occurrences})
        return {'kind': pure.KIND, 'decisions': decisions}

    def opener(self, unresolved=False, reason='STOP'):
        test = self
        class DynamicOpener:
            def open(self, request, timeout):
                payload = json.loads(request.data)
                text = '\n'.join(part.get('text', '') for part in payload['contents'][0]['parts'])
                content = text.split('\n<entity_material>\n', 1)[1]
                material, _ = json.JSONDecoder().raw_decode(content)
                response = wire.reply(reason, result=test.verdict(material, unresolved))
                return test.f.opener(response).open(request, timeout)
        return DynamicOpener()

    def resolve(self, unresolved=False, reason='STOP'):
        with patch('urllib.request.build_opener', return_value=self.opener(unresolved, reason)):
            runtime.resolve_entities(self.flow)

    def no_http(self, fails=False):
        with patch('urllib.request.build_opener', side_effect=AssertionError('No repeat HTTP')):
            if fails:
                with self.assertRaises((RunnerError, ValueError, KeyError)):
                    runtime.resolve_entities(self.flow)
            else:
                runtime.resolve_entities(self.flow)

    def resume(self):
        old_ctx, old_flow = self.ctx, self.flow
        old_state = {**old_ctx.store.get(old_ctx.run_id), 'status': 'failed', 'quiescent': True}
        old_request = deepcopy(old_ctx.request)
        old_checks = json.loads(json.dumps(old_ctx.checkpoints))
        ctx = wire.Context(self.f.root)
        ctx.run_id, ctx.execution_id = 'a' * 32, 'b' * 32
        ctx.request = deepcopy(old_request)
        ctx.request['input'].update(resumeFromRunId=old_ctx.run_id,
            previousInputFingerprint=old_request['inputFingerprint'])
        ctx.request['inputFingerprint'] = v.digest(ctx.request['input'])
        ctx.draft_source_run_id = old_ctx.run_id
        local_get = ctx.store.get
        ctx.store = SimpleNamespace(get=lambda run: local_get(run) if run == ctx.run_id else deepcopy(old_state),
            request=lambda run: deepcopy(ctx.request) if run == ctx.run_id else deepcopy(old_request),
            require_job_not_deleted=lambda job: None,
            load_checkpoint=lambda run, key: ctx.load_checkpoint(key) if run == ctx.run_id else deepcopy(old_checks.get(key)))
        flow = wire.writer.GeminiDesktopWorkflow(ctx)
        for name in ('sources', 'videos', 'reads', 'source_sessions', 'bodies', 'body_records', 'notes', 'sessions'):
            setattr(flow, name, deepcopy(getattr(old_flow, name)))
        flow.preloaded_frame = self.frame
        self.ctx, self.flow, self.f.context, self.f.flow = ctx, flow, ctx, flow
        for client in old_ctx.clients:
            client.close()

    def test_success_and_same_run_restore_preserve_original_body(self):
        self.resolve()
        self.assertEqual(self.ctx.calls, 2)
        self.assertEqual(self.flow.bodies[1]['content'], self.base['content'].replace('清云集团', '青云集团'))
        self.assertEqual(self.ctx.checkpoints['desktop-body-1'], self.body_checkpoint)
        self.assertEqual(self.flow.bodies[1]['notes'], self.base['notes'])
        receipt = self.flow.body_records[1]
        self.assertFalse(receipt['factualAccuracyVerified'])
        self.assertTrue(self.flow.restore_session_valid(self.flow.sessions[receipt['session']], receipt,
            self.flow.bodies[1], self.ctx.run_id))
        self.no_http()
        self.assertEqual(self.ctx.calls, 2)

    def test_ancestor_restore_after_json_serialization(self):
        self.resolve()
        self.resume()
        self.flow.reads['synthetic-source-1']['reused'] = True
        self.no_http()
        self.assertEqual(self.ctx.calls, 0)
        receipt = self.flow.body_records[1]
        self.assertEqual(receipt['originalRunId'], 'c' * 32)
        self.assertTrue(self.flow.restore_session_valid(self.flow.sessions[receipt['session']], receipt,
            self.flow.bodies[1], 'c' * 32))

    def test_two_unresolved_calls_never_commit_and_budget_survives_resume(self):
        with self.assertRaisesRegex(RunnerError, '证据仍不足'):
            self.resolve(unresolved=True)
        self.assertEqual(self.ctx.calls, 3)
        self.assertNotIn(runtime.COMMIT_KEY, self.ctx.checkpoints)
        self.assertEqual(self.flow.bodies[1], self.base)
        batch = next(value for key, value in self.ctx.checkpoints.items() if key.startswith('desktop-entity-batch-'))
        first = {(row['episode'], row['timeSeconds']) for row in batch['requests'][0]['frames']}
        second = {(row['episode'], row['timeSeconds']) for row in batch['requests'][1]['frames']}
        self.assertFalse(first & second)
        self.resume()
        self.no_http(fails=True)
        self.assertEqual(self.ctx.calls, 0)

    def test_completed_reservation_reconciliation_uses_zero_http(self):
        self.resolve()
        self.ctx.checkpoints.pop(runtime.COMMIT_KEY)
        batch = next(value for key, value in self.ctx.checkpoints.items() if key.startswith('desktop-entity-batch-'))
        record = batch['requests'][0]
        record['status'] = 'reserved'
        for key in ('sessionSummary', 'sessionSha256'):
            record.pop(key)
        self.flow.bodies[1] = deepcopy(self.base)
        self.flow.body_records[1] = deepcopy(self.body_checkpoint['receipt'])
        self.no_http()
        self.assertIn(runtime.COMMIT_KEY, self.ctx.checkpoints)
        self.assertEqual(self.ctx.calls, 2)

    def test_unknown_reservation_never_reissues(self):
        groups = pure.discover(self.flow.sources, self.flow.bodies, self.flow.videos)
        key, batch = runtime._load_batch(self.flow, groups, self.flow.bodies, runtime._history(self.flow))
        frames = runtime._frames(self.flow, groups, [])
        material = pure.contract(groups, self.flow.bodies, runtime._source_bindings(self.flow, groups), frames)
        schema = pure.schema(material)
        batch['requests'] = [{'status': 'reserved', 'runId': self.ctx.run_id,
            'session': runtime.reservation.session_name(runtime._scope(batch)), 'frames': frames,
            'material': material, 'requestPrompt': runtime._wire(pure.prompt(material), schema, None, frames),
            'schemaSha256': v.digest(schema)}]
        self.ctx.checkpoint(key, batch)
        self.no_http(fails=True)
        self.assertEqual(self.ctx.calls, 1)

    def test_tampered_prompt_rejected_without_new_request(self):
        self.resolve()
        batch = next(value for key, value in self.ctx.checkpoints.items() if key.startswith('desktop-entity-batch-'))
        batch['requests'][0]['requestPrompt'] += ' altered'
        self.no_http(fails=True)
        self.assertEqual(self.ctx.calls, 2)

    def test_tampered_original_frame_rejected(self):
        self.resolve()
        batch = next(value for key, value in self.ctx.checkpoints.items() if key.startswith('desktop-entity-batch-'))
        Path(batch['requests'][0]['frames'][0]['path']).write_bytes(b'wrong pixels')
        self.no_http(fails=True)

    def test_stop_never_opens_http(self):
        self.ctx.cancelled = True
        with patch('urllib.request.build_opener', side_effect=AssertionError('No HTTP')):
            with self.assertRaises(RunCancelled):
                runtime.resolve_entities(self.flow)
        self.assertEqual(self.ctx.calls, 1)

    def test_no_suspicion_zero_http(self):
        self.flow.sources[1] = {'episode': 1, 'scenes': []}
        self.flow.bodies[1] = wire.body()
        self.no_http()
        self.assertEqual(self.ctx.calls, 1)

    def test_untagged_paid_scope_cannot_disappear_when_no_groups_remain(self):
        self.flow.sources[1] = {'episode': 1, 'scenes': []}
        self.flow.bodies[1] = wire.body()
        self.ctx.sessions['gemini-entity-name-' + '1' * 24 + '-' + '2' * 12] = {
            'status': 'completed', 'httpRequests': 1, 'quiescent': True}
        self.no_http(fails=True)
        self.assertEqual(self.ctx.calls, 1)

    def test_body_only_variants_use_navigation_without_invented_source_names(self):
        for scene in self.flow.sources[1]['scenes']:
            scene['description'], scene['dialogue'] = '他走进办公楼。', '请到办公室。'
        self.flow.reads['synthetic-source-1']['observationSha256'] = v.digest(self.flow.sources[1])
        self.resolve()
        batch = next(value for key, value in self.ctx.checkpoints.items() if key.startswith('desktop-entity-batch-'))
        self.assertTrue(batch['groups'][0]['nameEvidenceMissing'])
        self.assertTrue(all(row.get('navigationOnly') and row['variant'] is None for row in batch['groups'][0]['windows']))
        self.assertEqual(self.ctx.calls, 2)

    def test_safety_failure_has_one_call_and_no_repeat(self):
        with self.assertRaises(RunnerError):
            self.resolve(reason='SAFETY')
        self.assertEqual(self.ctx.calls, 2)
        self.assertNotIn(runtime.COMMIT_KEY, self.ctx.checkpoints)
        self.no_http(fails=True)
        self.assertEqual(self.ctx.calls, 2)

    def test_source_changes_do_not_accept_previous_decision(self):
        self.resolve()
        self.flow.sources[1]['scenes'][0]['description'] = '他离开青云集团。'
        self.flow.reads['synthetic-source-1']['observationSha256'] = v.digest(self.flow.sources[1])
        self.no_http(fails=True)

    def test_entity_request_deadline_is_180_seconds(self):
        self.ctx.deadline = time.monotonic() + 1000
        actual = wire.writer.NativeGeminiTextClient
        deadlines = []
        def construct(*args, **kwargs):
            deadlines.append(kwargs['stage_deadline'] - time.monotonic())
            return actual(*args, **kwargs)
        with patch.object(wire.writer, 'NativeGeminiTextClient', side_effect=construct):
            self.resolve()
        self.assertEqual(len(deadlines), 1)
        self.assertTrue(179 <= deadlines[0] <= 180)

    def test_more_than_three_groups_use_at_most_two_concurrent_batches(self):
        groups = [{'id': str(index)} for index in range(7)]
        guard = threading.Lock()
        active = maximum = 0
        covered = []
        def resolve(flow, chunk, before, history):
            nonlocal active, maximum
            with guard:
                active += 1
                maximum = max(active, maximum)
                covered.extend(row['id'] for row in chunk)
            time.sleep(.015)
            with guard:
                active -= 1
            self.assertLessEqual(len(chunk), 3)
            return {'id': v.digest(chunk)[:24], 'groups': chunk, 'requests': []}, {
                'plans': [], 'proofs': [], 'unresolvedOccurrenceIds': []}
        with patch.object(pure, 'discover', return_value=groups), patch.object(runtime, '_resolve_batch', side_effect=resolve):
            self.no_http()
        self.assertEqual(maximum, 2)
        self.assertEqual(sorted(covered), [str(index) for index in range(7)])


if __name__ == '__main__':
    unittest.main()
