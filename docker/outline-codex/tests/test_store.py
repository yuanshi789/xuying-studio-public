import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run_store import RunCancelled, RunnerError, RunStore, digest, normalize_request, safe_diagnostic


def request(source: Path, **values):
    for name in ('template.xlsx', 'episode.mp4'):
        (source / name).write_bytes(name.encode())
    result = {'jobId': 'job1', 'workerToken': 'worker1', 'revision': 0, 'inputFingerprint': 'a' * 64,
              'kind': 'original', 'title': '测试剧', 'input': {'template': {'path': 'template.xlsx', 'sha256': 'b' * 64},
              'expectedEpisodes': [1], 'videos': [{'episode': 1, 'path': 'episode.mp4', 'sha256': 'c' * 64}]}}
    result.update(values)
    return normalize_request(result, source)


def season_request(source: Path, count: int, **values):
    (source / 'template.xlsx').write_bytes(b'template')
    videos = []
    for episode in range(1, count + 1):
        path = source / f'episode-{episode}.mp4'
        path.write_bytes(f'episode-{episode}'.encode())
        videos.append({'episode': episode, 'path': path.name, 'sha256': 'c' * 64})
    result = {'jobId': 'job1', 'workerToken': 'worker1', 'revision': 0, 'inputFingerprint': 'a' * 64,
              'kind': 'original', 'title': '测试剧', 'input': {'template': {'path': 'template.xlsx', 'sha256': 'b' * 64},
              'expectedEpisodes': list(range(1, count + 1)), 'videos': videos}}
    result.update(values)
    return normalize_request(result, source)


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'source'; self.source.mkdir()
        self.store = RunStore(self.root / 'runs')
        self.request = request(self.source)

    def test_review_concurrency_is_frozen_on_admission(self):
        with patch.dict(os.environ, {"OUTLINE_CODEX_REVIEW_CONCURRENCY": "2"}):
            normalized = request(self.source)
        self.assertEqual(normalized['reviewConcurrency'], 2)
        state, _ = self.store.create(normalized)
        with patch.dict(os.environ, {"OUTLINE_CODEX_REVIEW_CONCURRENCY": "1"}):
            restored = normalize_request(self.store.request(state['runId']), self.source)
            self.assertEqual(restored['reviewConcurrency'], 2)
            self.assertEqual(request(self.source)['reviewConcurrency'], 1)

    def test_explicit_review_concurrency_overrides_environment(self):
        with patch.dict(os.environ, {"OUTLINE_CODEX_REVIEW_CONCURRENCY": "invalid"}):
            self.assertEqual(request(self.source, reviewConcurrency=1)['reviewConcurrency'], 1)
            with self.assertRaisesRegex(RunnerError, '必须为1至4'):
                request(self.source)

    def test_review_concurrency_rejects_invalid_values(self):
        for value in (0, 5, True, '2', None, 1.5):
            with self.subTest(value=value), self.assertRaisesRegex(RunnerError, 'reviewConcurrency'):
                request(self.source, reviewConcurrency=value)

    def test_replacement_author_concurrency_is_frozen_and_persisted(self):
        self.assertEqual(1, self.request['replacementAuthorConcurrency'])
        for concurrency in (1, 2):
            normalized = request(self.source, replacementAuthorConcurrency=concurrency,
                                 jobId=f'author-concurrency-{concurrency}')
            state, _ = self.store.create(normalized)
            stored = self.store.request(state['runId'])
            self.assertEqual(concurrency, stored['replacementAuthorConcurrency'])
            self.assertEqual(concurrency, normalize_request(stored, self.source)['replacementAuthorConcurrency'])

    def test_replacement_author_environment_is_frozen_on_admission(self):
        with patch.dict(os.environ, {'OUTLINE_CODEX_REPLACEMENT_AUTHOR_CONCURRENCY': '2'}):
            normalized = request(self.source)
        self.assertEqual(2, normalized['replacementAuthorConcurrency'])
        state, _ = self.store.create(normalized)
        with patch.dict(os.environ, {'OUTLINE_CODEX_REPLACEMENT_AUTHOR_CONCURRENCY': '1'}):
            restored = normalize_request(self.store.request(state['runId']), self.source)
            self.assertEqual(2, restored['replacementAuthorConcurrency'])
            self.assertEqual(1, request(self.source)['replacementAuthorConcurrency'])

    def test_explicit_replacement_author_concurrency_overrides_environment(self):
        for configured in ('invalid', '0', '3', ''):
            with self.subTest(configured=configured), patch.dict(os.environ, {
                    'OUTLINE_CODEX_REPLACEMENT_AUTHOR_CONCURRENCY': configured}):
                self.assertEqual(1, request(self.source, replacementAuthorConcurrency=1)['replacementAuthorConcurrency'])
                with self.assertRaisesRegex(RunnerError, '必须为1至2'):
                    request(self.source)

    def test_replacement_author_concurrency_rejects_invalid_values(self):
        for value in (0, 3, True, '2', None, 1.5):
            with self.subTest(value=value), self.assertRaisesRegex(RunnerError, 'replacementAuthorConcurrency'):
                request(self.source, replacementAuthorConcurrency=value)

    def test_deletion_refuses_unreleased_review_processes(self):
        state, _ = self.store.create(self.request)
        self.store.update(state['runId'], lambda row: row.update(
            status='stopped', quiescent=True, process=None,
            processes={'review-1-0-0': {'pid': 123}}))
        for delete in (lambda: self.store.delete(state['runId']), lambda: self.store.delete_job('job1')):
            with self.assertRaisesRegex(RunnerError, '完全停止'):
                delete()
            self.assertTrue(self.store.directory(state['runId']).exists())
        self.assertFalse((self.store.root/'deleted-jobs'/'job1.json').exists())

    def test_normalization_rejects_traversal_symlinks_duplicate_episodes(self):
        (self.root / 'outside').write_text('outside')
        (self.source / 'link').symlink_to(self.root / 'outside')
        for path in ('../outside', 'link', str(self.root / 'outside')):
            data = copy.deepcopy(self.request); data['input']['template']['path'] = path
            with self.subTest(path=path), self.assertRaises(RunnerError):
                normalize_request(data, self.source)
        data = copy.deepcopy(self.request)
        data['input']['videos'] *= 2
        with self.assertRaisesRegex(RunnerError, '重复'):
            normalize_request(data, self.source)

    def test_idempotency_survives_reopen_and_rejects_changed_input(self):
        state, created = self.store.create(self.request)
        self.assertTrue(created)
        self.assertEqual(state['runId'], digest(['job1', 0, 'a' * 64])[:32])
        reopened = RunStore(self.root / 'runs')
        second = dict(self.request, workerToken='worker2')
        same, created = reopened.create(second)
        self.assertFalse(created)
        self.assertEqual(same['workerToken'], 'worker1')
        with self.assertRaisesRegex(RunnerError, '输入已变化'):
            reopened.create(dict(self.request, title='另一部剧'))
        self.assertEqual(reopened.request(state['runId']), self.request)

    def test_control_projection_is_bounded_and_stop_does_not_rewrite_full_state(self):
        state, _ = self.store.create(self.request)
        run_id = state['runId']
        huge = {'episodes': [{'content': '证据' * 500000}]}
        self.store.update(run_id, lambda value: value.update(
            status='running', executionId='execution', result=huge, process=None, processes={}))
        control_path = self.store.directory(run_id) / 'control.json'
        self.assertTrue(control_path.is_file())
        control = self.store.get_control(run_id)
        self.assertNotIn('result', control)
        self.assertNotIn('_ownerTokenHash', self.store.control_response(control))
        before = (self.store.directory(run_id) / 'state.json').stat().st_size
        stopped = self.store.stop_by_input(dict(self.request), control=True)
        self.assertEqual('stopping', stopped['status'])
        self.assertTrue(stopped['stopRequested'])
        self.assertEqual(before, (self.store.directory(run_id) / 'state.json').stat().st_size)
        self.assertEqual('running', self.store.get(run_id)['status'])
        self.assertEqual('stopping', self.store.get_control(run_id)['status'])

    def test_stop_tombstone_prevents_late_create(self):
        state = self.store.stop_by_input(self.request)
        self.assertTrue(state['quiescent'])
        same, created = self.store.create(self.request)
        self.assertFalse(created)
        self.assertEqual(same['status'], 'stopped')
        self.assertTrue(same['tombstone'])

    def test_owner_compare_and_swap_fences_late_stop(self):
        state, _ = self.store.create(self.request)
        with self.assertRaisesRegex(RunnerError, '接管'):
            self.store.stop_by_input(dict(self.request, workerToken='worker2'))
        stopped = self.store.stop_by_input(dict(self.request, workerToken='worker2', previousWorkerToken='worker1'))
        self.assertEqual(stopped['workerToken'], 'worker2')
        with self.assertRaises(RunnerError):
            self.store.stop_by_input(self.request)

    def test_checkpoint_cannot_be_written_by_old_execution_or_after_stop(self):
        state, _ = self.store.create(self.request); run = state['runId']
        self.store.update(run, lambda value: value.update(status='running', executionId='current'))
        self.store.checkpoint(run, 'current', 'stage-one', {'passed': True})
        self.assertEqual(self.store.load_checkpoint(run, 'stage-one'), {'passed': True})
        with self.assertRaises(RunCancelled): self.store.checkpoint(run, 'old', 'stage-one', {'passed': False})
        with self.assertRaisesRegex(RunnerError, '执行身份'):
            self.store.update(run, lambda value: value.update(result={}), execution_id='old')
        self.store.stop_by_input(self.request)
        with self.assertRaises(RunCancelled): self.store.checkpoint(run, 'current', 'stage-one', {})
        self.assertEqual(self.store.load_checkpoint(run, 'stage-one'), {'passed': True})

    def test_diagnostic_redacts_credentials_but_keeps_cause(self):
        text = safe_diagnostic('HTTP 403 api_key=abc password="do not save" Bearer abcdef sk-xyz token-private permission denied', ['token-private'])
        self.assertIn('HTTP 403', text); self.assertIn('permission denied', text)
        for secret in ('abc', 'do not save', 'abcdef', 'sk-xyz', 'token-private'):
            self.assertNotIn(secret, text)
        self.assertLessEqual(len(safe_diagnostic('x' * 10000)), 1600)

    def test_runtime_change_blocks_idempotent_reuse_and_preserves_state(self):
        state, _ = self.store.create(self.request)
        self.assertEqual(len(state['runtimeFingerprint']), 64)
        self.assertIn('codex_rpc.py', state['runtimeSources'])
        self.assertIn('gateway.py', state['runtimeSources'])
        before = self.store.get(state['runId'])
        self.store.runtime_identity['runtimeFingerprint'] = 'f' * 64
        with self.assertRaises(RunnerError) as mismatch:
            self.store.create(self.request)
        self.assertEqual(mismatch.exception.code, 'RUNTIME_CHANGED')
        self.assertEqual(self.store.get(state['runId']), before)

    def test_stage_timeout_defaults_and_has_runner_upper_bound(self):
        self.assertEqual(900, self.request['stageTimeoutSeconds'])
        with self.assertRaisesRegex(RunnerError, 'stageTimeoutSeconds'):
            request(self.source, stageTimeoutSeconds=901)

    def test_new_requests_default_to_sol_ultra(self):
        self.assertEqual('gpt-6.1-sol', self.request['model'])
        self.assertEqual('ultra', self.request['effort'])

    def test_explicit_legacy_model_and_effort_are_preserved(self):
        for effort in ('high', 'ultra'):
            with self.subTest(effort=effort):
                normalized = request(self.source, model='gpt-6-astra', effort=effort)
                self.assertEqual('gpt-6-astra', normalized['model'])
                self.assertEqual(effort, normalized['effort'])
                state, _ = self.store.create(normalized)
                persisted = self.store.request(state['runId'])
                self.assertEqual('gpt-6-astra', persisted['model'])
                self.assertEqual(effort, persisted['effort'])
                self.store.update(state['runId'], lambda value: value.update(status='stopped', quiescent=True))
                self.store.delete(state['runId'])

    def test_unsupported_model_and_effort_are_rejected(self):
        for field, value in (('model', 'other'), ('model', {}), ('effort', 'extreme'), ('effort', {})):
            with self.subTest(field=field, value=value):
                with self.assertRaises(RunnerError) as caught:
                    request(self.source, **{field: value})
                self.assertEqual('INVALID_MODEL', caught.exception.code)

    def test_large_manifest_gets_scaled_missing_budgets_and_state_keeps_them(self):
        large = season_request(self.source, 92)
        self.assertEqual(82800, large['budgetSeconds'])
        self.assertEqual(3008, large['maxModelCalls'])
        state, created = self.store.create(large)
        self.assertTrue(created)
        self.assertEqual(82800, state['budgetSeconds'])
        self.assertEqual(3008, state['maxModelCalls'])
        self.assertEqual(82800, self.store.request(state['runId'])['budgetSeconds'])
        self.assertEqual(3008, self.store.public(state)['maxModelCalls'])

    def test_explicit_legacy_budget_is_not_auto_scaled(self):
        request_with_legacy_limits = season_request(self.source, 92, budgetSeconds=3600, maxModelCalls=120)
        self.assertEqual(3600, request_with_legacy_limits['budgetSeconds'])
        self.assertEqual(120, request_with_legacy_limits['maxModelCalls'])


if __name__ == '__main__': unittest.main()
