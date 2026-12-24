"""Parallel core reviews remain isolated, complete, cancellable and unapproved until merge."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import validation as v
from run_store import RunCancelled, RunnerError
from test_store import request
import test_workflow as fixtures
from workflow import BodyRevisionRequired, Workflow, WorkflowBlocked


def embedded(prompt, marker):
    return json.JSONDecoder().raw_decode(prompt.split(marker, 1)[1])[0]


class ScopedClient:
    def __init__(self, owner, scope):
        self.owner, self.scope = owner, scope
        self.closed = threading.Event()
        self.started = False

    def start(self):
        self.started = True

    def close(self):
        self.closed.set()
        return self.owner.close_quiet

    def ask(self, prompt, images, output_schema, session, timeout_seconds, **options):
        self.owner.assertEqual(self.scope, session)
        self.owner.assertEqual('core_review_shard', output_schema['properties']['kind']['const'])
        with self.owner.lock:
            self.owner.active_clients += 1
            self.owner.max_active_clients = max(self.owner.max_active_clients, self.owner.active_clients)
        try:
            self.owner.before_review(self, prompt)
            if self.closed.is_set():
                raise RunCancelled()
            self.owner.require_active()
            part = output_schema['properties']['part']['const']
            evidence = embedded(prompt, '本轮核心引用编号索引：')
            approved = next(row for row in evidence if row['kind'] == 'approved')
            rule = next(row for row in evidence if row['kind'] == 'rule')
            binding = {key: item['const'] for key, item in output_schema['properties']['binding']['properties'].items()}
            checks = {field: {'status': 'supported', 'detail': '合成测试已完整核对',
                              'references': [{'id': (rule if field == 'mapping' else approved)['id']}]}
                      for field in output_schema['properties']['checks']['properties']}
            result = {'kind': 'core_review_shard', 'part': part, 'binding': binding,
                      'passed': True, 'checks': checks, 'crossChecks': [], 'issues': [], 'bodyIssues': [],
                      'ruleChecks': ([{'sheetName': rule['sheetName'], 'rowNumber': rule['rowNumber'],
                                     'status': 'supported', 'detail': '合成测试已核对规则',
                                     'references': [{'id': rule['id']}]}] if part == 'events' else [])}
            self.owner.after_review(result, session, prompt)
            with self.owner.lock:
                self.owner.review_calls.append((session, prompt, deepcopy(result)))
            return result
        finally:
            with self.owner.lock:
                self.owner.active_clients -= 1


class ParallelCoreWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.ReplacementTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.ctx, self.primary = self.fixture.ctx, self.fixture.client
        self.ctx.request.update(parallelCoreReview=True, maxRepairRounds=1)
        self.lock = threading.RLock()
        self.cancelled = threading.Event()
        self.cancel_reviews_calls = 0
        self.block_new_clients = False
        self.close_quiet = True
        self.clients, self.review_calls = [], []
        self.active_clients = self.max_active_clients = 0
        self.before_review = lambda client, prompt: None
        self.after_review = lambda result, session, prompt: None
        self.ctx.create_client = self.create_client
        self.ctx.cancel_review_clients = self.cancel_review_clients
        self.ctx.require_active = self.require_active
        self.workflow = Workflow(self.ctx, self.primary)
        self.workflow.prepare()
        self.workflow.approved = [{'episode': 1, 'summary': '甲' * 50, 'synopsis': '乙' * 200, 'content': '丙' * 500}]
        self.workflow.passes = [{'episode': 1, 'passed': True, 'sequence': 1}]
        self.workflow.usage['sequence'] = 1
        self.original_bodies = deepcopy(self.workflow.approved)
        self.addCleanup(self.cancel_review_clients)

    def require_active(self):
        if self.cancelled.is_set():
            raise RunCancelled()

    def create_client(self, scope):
        with self.lock:
            self.require_active()
            if self.block_new_clients:
                raise RunCancelled()
            client = ScopedClient(self, scope)
            self.clients.append(client)
            return client

    def cancel_review_clients(self):
        with self.lock:
            self.cancel_reviews_calls += 1
            self.block_new_clients = True
            clients = list(self.clients)
        return all([client.close() for client in clients])

    def event_problem(self, result, quote='起因与结果'):
        result['passed'] = False
        result['checks']['events']['status'] = 'needs_revision'
        result['issues'] = [{'field': 'events', 'code': 'unsupported', 'quote': quote,
                             'detail': '合成错误需要修订',
                             'references': deepcopy(result['checks']['events']['references']),
                             'targets': [{'op': 'set_cell', 'table': 'events', 'rowId': 1, 'column': 'event'}]}]

    def assert_quiet(self):
        self.assertEqual(0, self.active_clients)
        self.assertTrue(all(client.closed.is_set() for client in self.clients))
        self.assertIsNone(self.workflow._review_executor)

    def test_complete_materials_overlap_and_receipt_keeps_two_actual_sessions(self):
        overlap = threading.Barrier(2)
        self.before_review = lambda client, prompt: overlap.wait(3)
        core, receipt = self.workflow.make_core([1])
        expected_sessions = ['core-review-0-0-events', 'core-review-0-0-characters-notes']
        self.assertEqual(2, self.max_active_clients)
        self.assertEqual(expected_sessions, receipt['reviewSessions'])
        self.assertEqual(expected_sessions[0], receipt['reviewSession'])
        audit = receipt['parallelReview']
        self.assertEqual(expected_sessions, audit['reviewSessions'])
        self.assertEqual(2, len(audit['shards']))
        bodies = self.workflow.approved
        self.assertEqual(v.digest(bodies), audit['sharedBinding']['bodySetSha256'])
        for session, prompt, response in self.review_calls:
            self.assertEqual(self.original_bodies[0]['content'], next(
                row['text'] for row in embedded(prompt, '本轮核心引用编号索引：')
                if row['kind'] == 'approved' and row['field'] == 'content'))
            self.assertEqual(core, {key: embedded(prompt, '待审核心表：')[key]
                                    for key in ('events', 'characters', 'notes')})
            self.assertIn('替换第1集对应行为', prompt)
            self.assertEqual(v.digest(response), next(row['rawSha256'] for row in audit['shards']
                                                      if row['reviewSession'] == session))
        self.assertEqual(self.original_bodies, bodies)
        self.assertTrue(receipt['reviewPassed'])
        self.assertEqual(0, self.cancel_reviews_calls)
        self.assert_quiet()

    def test_failed_part_cancels_waiting_sibling_and_joins_before_raising(self):
        started = threading.Event()
        def before(client, prompt):
            if client.scope.endswith('-events'):
                started.set()
                self.assertTrue(client.closed.wait(3))
            else:
                self.assertTrue(started.wait(3))
                raise WorkflowBlocked('合成核心分片失败')
        self.before_review = before
        with self.assertRaisesRegex(WorkflowBlocked, '合成核心分片失败'):
            self.workflow.make_core([1])
        self.assertEqual(1, self.cancel_reviews_calls)
        self.assertFalse((self.ctx.run_dir / 'result.json').exists())
        self.assertEqual(self.original_bodies, self.workflow.approved)
        self.assert_quiet()

    def test_stop_cancels_both_reviewers_without_approval(self):
        overlap = threading.Barrier(2)
        def before(client, prompt):
            overlap.wait(3)
            self.cancelled.set()
            self.assertTrue(client.closed.wait(3))
        self.before_review = before
        with self.assertRaises(RunCancelled):
            self.workflow.make_core([1])
        self.assertFalse((self.ctx.run_dir / 'result.json').exists())
        self.assert_quiet()

    def test_non_quiescent_client_cannot_approve(self):
        self.close_quiet = False
        with self.assertRaises(RunnerError) as caught:
            self.workflow.make_core([1])
        self.assertEqual('RPC_NOT_QUIESCENT', caught.exception.code)
        self.assertFalse((self.ctx.run_dir / 'result.json').exists())
        self.assert_quiet()

    def test_one_remaining_review_call_cannot_approve_and_cancels_started_peer(self):
        # One call generates the core, leaving exactly one shared review call.
        calls_before = self.workflow.usage['calls']
        primary_before = len(self.primary.calls)
        self.workflow.max_calls = calls_before + 2
        started = threading.Event()

        def create_client(scope):
            if scope.endswith('-characters-notes'):
                self.assertTrue(started.wait(3))
            return self.create_client(scope)

        def before(client, prompt):
            self.assertTrue(client.scope.endswith('-events'))
            started.set()
            self.assertTrue(client.closed.wait(3))

        self.ctx.create_client = create_client
        self.before_review = before
        with patch('core_review_shards.CoreReviewShardPlan.merge') as merge:
            with self.assertRaisesRegex(WorkflowBlocked, '模型调用预算已用完'):
                self.workflow.make_core([1])
            merge.assert_not_called()
        self.assertTrue(started.is_set())
        self.assertEqual(calls_before + 2, self.workflow.usage['calls'])
        self.assertEqual(self.workflow.max_calls,
                         self.ctx.load_checkpoint(self.workflow.usage_key)['calls'])
        self.assertEqual(primary_before + 1, len(self.primary.calls))
        self.assertEqual([], self.review_calls)
        self.assertFalse(any(value.get('response', {}).get('kind') == 'core_review_shard'
                             for value in self.ctx.checkpoints.values()))
        self.assertEqual(1, self.cancel_reviews_calls)
        self.assertFalse((self.ctx.run_dir / 'result.json').exists())
        self.assertEqual(self.original_bodies, self.workflow.approved)
        self.assert_quiet()

    def assert_cached_part_cannot_cover_failed_peer(self, *, stop):
        # Populate real, validated model checkpoints through Workflow.ask,
        # then retain just one review part for the next attempt.
        self.workflow.make_core([1])
        shard_keys = {value['response']['part']: key
                      for key, value in self.ctx.checkpoints.items()
                      if value.get('response', {}).get('kind') == 'core_review_shard'}
        self.assertEqual({'events', 'characters-notes'}, set(shard_keys))
        cached_key = shard_keys['events']
        cached_report = deepcopy(self.ctx.checkpoints[cached_key])
        del self.ctx.checkpoints[shard_keys['characters-notes']]
        calls_before = self.workflow.usage['calls']
        primary_before = len(self.primary.calls)
        self.review_calls.clear()
        cached_read = threading.Event()
        attempted = []
        load_checkpoint = self.ctx.load_checkpoint

        def load(key):
            value = load_checkpoint(key)
            if key == cached_key and value is not None:
                cached_read.set()
            return value

        def before(client, prompt):
            attempted.append(client.scope)
            self.assertTrue(client.scope.endswith('-characters-notes'))
            self.assertTrue(cached_read.wait(3))
            if stop:
                self.cancelled.set()
                self.assertTrue(client.closed.wait(3))
            else:
                raise WorkflowBlocked('未缓存分片失败')

        self.ctx.load_checkpoint = load
        self.before_review = before
        expected_error = RunCancelled if stop else WorkflowBlocked
        with patch('core_review_shards.CoreReviewShardPlan.merge') as merge:
            with self.assertRaises(expected_error):
                self.workflow.make_core([1])
            merge.assert_not_called()
        self.assertTrue(cached_read.is_set())
        self.assertEqual(['core-review-0-0-characters-notes'], attempted)
        self.assertEqual(calls_before + 1, self.workflow.usage['calls'])
        self.assertEqual(calls_before + 1,
                         self.ctx.load_checkpoint(self.workflow.usage_key)['calls'])
        self.assertEqual(primary_before, len(self.primary.calls))
        self.assertEqual([], self.review_calls)
        self.assertEqual(cached_report, self.ctx.checkpoints[cached_key])
        self.assertNotIn(shard_keys['characters-notes'], self.ctx.checkpoints)
        self.assertEqual(1, self.cancel_reviews_calls)
        self.assertFalse((self.ctx.run_dir / 'result.json').exists())
        self.assertEqual(self.original_bodies, self.workflow.approved)
        self.assert_quiet()

    def test_cached_part_cannot_approve_when_uncached_peer_fails(self):
        self.assert_cached_part_cannot_cover_failed_peer(stop=False)

    def test_cached_part_cannot_approve_when_uncached_peer_is_cancelled(self):
        self.assert_cached_part_cannot_cover_failed_peer(stop=True)

    def test_repaired_core_requires_both_fresh_review_sessions_with_complete_new_core(self):
        def after(result, session, prompt):
            if session == 'core-review-0-0-events':
                self.event_problem(result)
        self.after_review = after
        original_ask = self.primary.ask
        def primary(prompt, images, output_schema, session, timeout_seconds, **options):
            if output_schema['properties']['kind']['const'] == 'core_patch':
                self.primary.calls.append((session, prompt))
                return {'kind': 'core_patch', 'baseSha256': output_schema['properties']['baseSha256']['const'],
                        'patches': [{'op': 'set_cell', 'table': 'events', 'rowId': 1,
                                     'column': 'event', 'value': '合成已修订事件'}]}
            return original_ask(prompt, images, output_schema, session, timeout_seconds, **options)
        self.primary.ask = primary
        core, receipt = self.workflow.make_core([1])
        self.assertEqual('合成已修订事件', core['events'][0]['event'])
        self.assertEqual(['core-review-0-1-events', 'core-review-0-1-characters-notes'], receipt['reviewSessions'])
        self.assertEqual(['core-review-0-0-events', 'core-review-0-0-characters-notes'],
                         receipt['repairPatches'][0]['reviewSessions'])
        self.assertEqual(4, len(self.clients))
        self.assertEqual(4, len({client.scope for client in self.clients}))
        for session, prompt, _ in self.review_calls:
            if session.startswith('core-review-0-1-'):
                self.assertEqual('合成已修订事件', embedded(prompt, '待审核心表：')['events'][0]['event'])
        self.assertNotIn(receipt['repairPatches'][0]['repairSession'], receipt['reviewSessions'])
        self.assert_quiet()

    def test_body_error_routes_back_without_core_approval_or_patch(self):
        def after(result, session, prompt):
            if result['part'] == 'characters-notes':
                evidence = embedded(prompt, '本轮核心引用编号索引：')
                source = next(row for row in evidence if row['kind'] == 'source' and row['field'] == 'content')
                result['passed'] = False
                result['bodyIssues'] = [{'episode': 1, 'field': 'content', 'code': 'unsupported', 'quote': '丙',
                                        'detail': '合成正文错误', 'references': [{'id': source['id']}]}]
        self.after_review = after
        with self.assertRaises(BodyRevisionRequired):
            self.workflow.make_core([1])
        self.assertFalse(any(session.startswith('core-repair') for session, _ in self.primary.calls))
        self.assert_quiet()

    def test_changed_source_file_cannot_pass_merged_original_validator(self):
        overlap = threading.Barrier(2)
        def before(client, prompt):
            overlap.wait(3)
            if client.scope.endswith('-events'):
                (self.ctx.run_dir / 'inputs' / 'source.json').write_text('{}')
        self.before_review = before
        with self.assertRaises(ValueError):
            self.workflow.make_core([1])
        self.assertFalse((self.ctx.run_dir / 'result.json').exists())
        self.assert_quiet()

    def test_flag_switch_invalidates_existing_approval_and_model_bindings(self):
        enabled = self.workflow
        self.ctx.request['parallelCoreReview'] = False
        disabled = Workflow(self.ctx, self.primary)
        self.assertNotEqual(enabled.binding, disabled.binding)
        self.assertNotEqual(enabled.content_binding, disabled.content_binding)
        body = deepcopy(self.original_bodies[0])
        self.ctx.checkpoint(enabled.body_key(1), {'binding': enabled.content_binding, 'body': body,
            'sha256': v.digest(body), 'pass': {'episode': 1, 'passed': True, 'bodySha256': v.digest(body), 'sequence': 1}})
        self.assertIsNone(disabled.restore_body(1))

    def test_missing_scoped_client_capabilities_are_rejected_without_fallback(self):
        for name in ('create_client', 'cancel_review_clients'):
            previous = getattr(self.ctx, name)
            setattr(self.ctx, name, None)
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, '独立客户端'):
                Workflow(self.ctx, self.primary)
            setattr(self.ctx, name, previous)


class ParallelCoreAdmissionTests(unittest.TestCase):
    def test_disabled_default_type_scope_and_mutual_exclusion(self):
        with tempfile.TemporaryDirectory() as root:
            source = Path(root)
            self.assertFalse(request(source)['parallelCoreReview'])
            for invalid in (None, 'true', 1, [], {}):
                with self.subTest(value=invalid), self.assertRaises(RunnerError):
                    request(source, parallelCoreReview=invalid)
            with self.assertRaisesRegex(RunnerError, '仅适用于替换'):
                request(source, parallelCoreReview=True)
            with self.assertRaisesRegex(RunnerError, '不能同时'):
                request(source, kind='replacement', parallelCoreReview=True, coreReviewSuggestions=True)


if __name__ == '__main__':
    unittest.main()
