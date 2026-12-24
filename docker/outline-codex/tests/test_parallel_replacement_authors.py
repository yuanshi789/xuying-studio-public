import copy
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import media_tools as media
import validation as v
from run_store import RunCancelled
from workflow import Workflow, WorkflowBlocked
import test_workflow as fixtures


def payload(prompt, marker):
    return json.JSONDecoder().raw_decode(prompt.split(marker, 1)[1])[0]


class ScopedReplacementClient(fixtures.ReplacementClient):
    def __init__(self, owner, scope):
        super().__init__(owner.ctx, {'kind': 'frame', 'file': 'unused', 'sha256': 'unused'})
        self.owner, self.scope = owner, scope
        self.closed = threading.Event()
        self.started = False

    def start(self):
        self.started = True

    def close(self):
        self.closed.set()
        return True

    def ask(self, prompt, images, output_schema, session, timeout_seconds):
        owner = self.owner
        kind = output_schema['properties']['kind']['const']
        episode = int(session.split('-')[1]) if kind in {'episode_body', 'body_review'} else None
        if kind == 'body_patch':
            episode = payload(prompt, '当前正文：')['episode']
        with owner.lock:
            owner.active_calls += 1
            owner.max_active_calls = max(owner.max_active_calls, owner.active_calls)
            if kind == 'body_review':
                owner.active_reviews += 1
                owner.max_active_reviews = max(owner.max_active_reviews, owner.active_reviews)
        try:
            if kind == 'mapping':
                self.calls.append((session, prompt))
                return {'kind': kind, 'rows': copy.deepcopy(owner.mapping_rows), 'notes': []}
            if kind == 'episode_body':
                if owner.ctx.request.get('replacementAuthorConcurrency', 1) > 1:
                    owner.assertEqual(f'author-{episode}', self.scope)
                self.calls.append((session, prompt))
                with owner.lock:
                    owner.author_episodes.append(episode)
                    owner.author_prompts[episode] = prompt
                owner.before_author(episode, self)
                self.check_active()
                return {'kind': kind, 'episode': episode, 'summary': '甲' * 50,
                        'synopsis': '乙' * 200, 'content': '丙' * 500, 'notes': [f'第{episode}集作者线索']}
            if kind == 'body_review':
                if owner.ctx.request.get('replacementAuthorConcurrency', 1) > 1:
                    owner.assertTrue(self.scope.startswith(f'review-{episode}-'))
                self.calls.append((session, prompt))
                with owner.lock:
                    owner.review_prompts.setdefault(episode, []).append(prompt)
                    owner.review_notes[episode] = copy.deepcopy(owner.workflow.pending_bodies[episode]['authorNotes'])
                owner.before_review(episode, self)
                self.check_active()
                index = payload(prompt, '本集完整原文与全部适用规则单元格：')
                source = {'id': next(row['id'] for row in index if row['kind'] == 'source')}
                rule = {'id': next(row['id'] for row in index if row['kind'] == 'rule')}
                answer = {'kind': kind, 'passed': True, 'checks': [
                    {'field': field, 'status': 'supported', 'detail': 'fixture checked',
                     'references': [source, rule]} for field in v.TARGETS],
                    'ruleChecks': [{'sheetName': '规则', 'rowNumber': episode + 6, 'status': 'supported',
                                    'detail': 'fixture rule checked', 'references': [rule]}], 'issues': []}
                answer['checks'].append({'field': 'mapping', 'status': 'supported', 'detail': '范围不变',
                                         'references': [rule]})
                current = payload(prompt, '当前待审稿：')
                answer['semanticComparisons'] = {}
                for field in v.TARGETS:
                    # The source fixture explicitly contains these synthetic
                    # values. Never invent a source span for an arbitrary draft.
                    quote = current[field]
                    matching = [row for row in index if row['kind'] == 'source' and quote in row['text']]
                    owner.assertTrue(matching, f'no exact fixture source for {field}')
                    answer['semanticComparisons'][field] = [{
                        'draftQuote': quote, 'dimensions': ['statement'],
                        'sourceSpans': [{'id': matching[0]['id'], 'quote': quote}],
                        'verdict': 'supported', 'detail': '合成测试字段与登记原文逐字一致', 'issueIndexes': []}]
                owner.after_review(episode, answer)
                return answer
            if kind == 'body_patch':
                owner.assertTrue(self.scope.startswith(('repair-', 'resume-repair-')))
                owner.before_repair(episode, self)
                self.check_active()
            if kind == 'core_tables':
                owner.core_started = True
                owner.assertEqual(owner.episodes, [row['episode'] for row in owner.workflow.passes])
            answer = super().ask(prompt, images, output_schema, session, timeout_seconds)
            if kind == 'core_review':
                index = payload(prompt, '本轮核心引用编号索引：')
                rules = [row for row in index if row['kind'] == 'rule']
                owner.assertEqual(len(owner.episodes), len(rules))
                answer['ruleChecks'] = [
                    {'sheetName': '规则', 'rowNumber': episode + 6, 'status': 'supported',
                     'detail': 'fixture rule checked', 'references': [{'id': rules[i]['id']}]}
                    for i, episode in enumerate(owner.episodes)]
            return answer
        finally:
            with owner.lock:
                owner.active_calls -= 1
                if kind == 'body_review':
                    owner.active_reviews -= 1

    def check_active(self):
        if self.closed.is_set():
            raise RunCancelled()


class ParallelReplacementAuthorTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.ctx = fixtures.Context(Path(temporary.name))
        self.episodes = [1, 2, 3]
        source = {'kind': 'original', 'episodes': [
            {'episode': episode, 'summary': '甲' * 50, 'synopsis': '乙' * 200,
             'content': f'第{episode}集未经压缩的原文。' + '丙' * 500 + '。' + '丁' * 500}
            for episode in self.episodes]}
        replacement = self.ctx.source_root / 'replacement.xlsx'
        replacement.write_bytes(b'fixture replacement')
        self.ctx.request.update(kind='replacement', replacementAuthorConcurrency=2, reviewConcurrency=2)
        self.ctx.request['input'] = {'template': self.ctx.request['input']['template'],
            'source': {'document': source, 'documentSha256': v.digest(source)},
            'replacement': {'path': str(replacement), 'sha256': media.sha256(replacement)}}
        self.mapping_rows = [{'sheetName': '规则', 'rowNumber': episode + 6, 'type': 'rule',
                              'episodes': [episode], 'confidence': 'clear', 'reason': '原表明确对应集号'}
                             for episode in self.episodes]
        rows = [{'sheetName': '规则', 'rowNumber': episode + 6, 'cells': [f'替换第{episode}集对应行为']}
                for episode in self.episodes]
        mocked = patch.object(media, 'workbook_rows', side_effect=lambda path: copy.deepcopy(rows) if path == replacement else [
            {'sheetName': name, 'rowNumber': 1, 'cells': ['header']} for name in ('原文大纲', '核心事件', '核心人物')])
        mocked.start()
        self.addCleanup(mocked.stop)
        self.lock = threading.RLock()
        self.cancelled = threading.Event()
        self.clients = []
        self.block_new_clients = False
        self.author_episodes, self.author_prompts, self.review_prompts, self.review_notes = [], {}, {}, {}
        self.active_calls = self.max_active_calls = self.active_reviews = self.max_active_reviews = 0
        self.core_started = False
        self.before_author = self.before_review = self.before_repair = lambda episode, client: None
        self.after_review = lambda episode, answer: None
        self.client = ScopedReplacementClient(self, 'primary')
        self.ctx.create_client = self.create_client
        self.ctx.cancel_review_clients = self.cancel_clients
        self.ctx.require_active = self.require_active
        self.addCleanup(self.cancel_clients)

    def require_active(self):
        if self.cancelled.is_set():
            raise RunCancelled()

    def create_client(self, scope):
        with self.lock:
            self.require_active()
            if self.block_new_clients:
                raise RunCancelled()
            client = ScopedReplacementClient(self, scope)
            self.clients.append(client)
            return client

    def cancel_clients(self):
        with self.lock:
            self.block_new_clients = True
            clients = list(self.clients)
        for client in clients:
            client.close()

    def wait(self, event):
        self.assertTrue(event.wait(5), 'parallel replacement synchronization timed out')

    def run_workflow(self):
        self.workflow = Workflow(self.ctx, self.client)
        return self.workflow.run()

    def assert_completed(self, result):
        self.assertEqual('completed', result['status'], result['issues'])
        self.assertEqual(self.episodes, [row['episode'] for row in result['result']['episodes']])
        self.assertEqual(self.episodes, [row['episode'] for row in result['receipt']['bodyPasses']])
        self.assertGreater(result['receipt']['coreTables']['startSequence'],
                           max(row['sequence'] for row in result['receipt']['bodyPasses']))
        self.assertLessEqual(self.max_active_calls, 2)
        self.assertTrue(all(client.started and client.closed.is_set() for client in self.clients))

    def test_two_authors_overlap_fast_chain_starts_third_and_notes_stay_per_episode(self):
        two_authors, third_author = threading.Event(), threading.Event()

        def author(episode, client):
            if episode == 1:
                self.wait(two_authors)
                self.wait(third_author)
            elif episode == 2:
                two_authors.set()
            else:
                self.assertEqual([2], [row['episode'] for row in self.workflow.passes])
                self.assertFalse(self.core_started)
                third_author.set()

        self.before_author = author
        result = self.run_workflow()
        self.assert_completed(result)
        self.assertEqual(2, self.max_active_calls)
        self.assertEqual({f'{kind}-{episode}' + ('-0-0' if kind == 'review' else '')
                          for kind in ('author', 'review') for episode in self.episodes},
                         {client.scope for client in self.clients})
        for episode in self.episodes:
            material = payload(self.author_prompts[episode], '本集完整原文和适用原单元格（备注单列，不是剧情）：')
            self.assertEqual(episode, material['sourceEpisode']['episode'])
            self.assertEqual([episode], material['applicableRules'][0]['episodes'])
            self.assertEqual([f'替换第{episode}集对应行为'], material['ruleCells'][0]['cells'])
            self.assertNotIn('最近已审前文', self.author_prompts[episode])
            notes = payload(self.review_prompts[episode][0],
                            '作者待核问题仅作为未核实线索，已过滤为本任务工作簿字段和原文/规则引用：')
            # Existing replacement prompts deliberately remove free-form
            # notes. The per-episode review checkpoint must still bind the
            # author's original notes without taking a shared list slice.
            self.assertEqual([], notes)
            self.assertEqual([f'第{episode}集作者线索'], self.review_notes[episode])

    def test_review_limit_one_still_allows_two_authors(self):
        self.ctx.request['reviewConcurrency'] = 1
        both_authors = threading.Barrier(2)
        both_drafts, second_review = threading.Event(), threading.Event()
        saved, entered = set(), set()
        def author(episode, client):
            if episode in (1, 2):
                both_authors.wait(timeout=5)
        self.before_author = author
        self.workflow = Workflow(self.ctx, self.client)
        save_pending = self.workflow.save_pending_body

        def save(current, **kwargs):
            save_pending(current, **kwargs)
            with self.lock:
                saved.add(current['episode'])
                if {1, 2}.issubset(saved):
                    both_drafts.set()

        def review(episode, client):
            with self.lock:
                entered.add(episode)
                first = len(entered) == 1
            if first:
                self.wait(both_drafts)
                self.assertFalse(second_review.wait(0.1), 'review limit allowed a second active reviewer')
            else:
                second_review.set()

        self.before_review = review
        with patch.object(self.workflow, 'save_pending_body', side_effect=save):
            result = self.workflow.run()
        self.assert_completed(result)
        self.assertEqual(1, self.max_active_reviews)
        self.assertEqual(2, self.max_active_calls)

    def test_reviewers_overlap_at_limit_two(self):
        started = set()
        both = threading.Event()

        def review(episode, client):
            with self.lock:
                started.add(episode)
                if {1, 2}.issubset(started):
                    both.set()
            if episode in (1, 2):
                self.wait(both)

        self.before_review = review
        self.assert_completed(self.run_workflow())
        self.assertEqual(2, self.max_active_reviews)

    def test_repair_uses_separate_client_and_session(self):
        failed = set()

        def verdict(episode, answer):
            if episode == 2 and episode not in failed:
                failed.add(episode)
                check = next(row for row in answer['checks'] if row['field'] == 'content')
                check['status'] = 'needs_revision'
                answer.update(passed=False, issues=[{'field': 'content', 'code': 'attribution',
                    'quote': '丙', 'detail': 'fixture action attribution', 'references': copy.deepcopy(check['references'])}])

        self.after_review = verdict
        result = self.run_workflow()
        self.assert_completed(result)
        self.assertEqual('丁' * 500, result['result']['episodes'][1]['content'])
        self.assertEqual(['repair-2-0-1'], result['receipt']['bodyPasses'][1]['repairSessions'])
        self.assertIn('repair-2-0-1', [client.scope for client in self.clients])

    def test_author_failure_closes_sibling_and_drains_without_core(self):
        second_author = threading.Event()

        def author(episode, client):
            if episode == 1:
                self.wait(second_author)
                raise WorkflowBlocked('fixture author failed')
            second_author.set()
            self.wait(client.closed)

        self.before_author = author
        result = self.run_workflow()
        self.assertEqual('needs_review', result['status'])
        self.assertTrue(any('fixture author failed' in issue for issue in result['issues']))
        self.assertFalse(self.core_started)
        self.assertEqual(0, self.active_calls)
        self.assertEqual({1, 2}, set(self.author_episodes))
        self.assertTrue(self.client.closed.is_set())
        self.assertTrue(all(client.closed.is_set() for client in self.clients))

    def test_review_failure_cancels_sibling_author_and_keeps_pending(self):
        second_author = threading.Event()

        def author(episode, client):
            if episode == 2:
                second_author.set()
                self.wait(client.closed)

        def review(episode, client):
            self.wait(second_author)
            raise WorkflowBlocked('fixture review failed')

        self.before_author, self.before_review = author, review
        result = self.run_workflow()
        self.assertEqual('needs_review', result['status'])
        self.assertFalse(self.core_started)
        saved = self.ctx.checkpoints[self.workflow.pending_body_key(1)]
        self.assertTrue(saved['pending'])
        self.assertEqual(['第1集作者线索'], saved['authorNotes'])
        self.assertEqual(0, self.active_calls)
        self.assertTrue(all(client.closed.is_set() for client in self.clients))

    def test_user_stop_drains_both_authors_and_preserves_cancellation(self):
        started = set()

        def author(episode, client):
            with self.lock:
                started.add(episode)
                if len(started) == 2:
                    self.cancelled.set()
            self.wait(client.closed)

        self.before_author = author
        with self.assertRaises(RunCancelled):
            self.run_workflow()
        self.assertFalse(self.core_started)
        self.assertEqual(0, self.active_calls)
        saved = copy.deepcopy(self.ctx.checkpoints)
        self.assertTrue(all(client.closed.is_set() for client in self.clients))
        self.assertEqual(saved, self.ctx.checkpoints)

    def test_frozen_material_changes_abort_before_body_approval(self):
        mutations = {
            'mapping': lambda: self.workflow.mapping['rows'][0].update(episodes=[2]),
            'rows': lambda: self.workflow.rows[0]['cells'].append('changed'),
            'source_index': lambda: self.workflow.input['source']['document']['episodes'].reverse(),
            'generation': lambda: setattr(self.workflow, 'mapping_generation', 99),
            'source_file': lambda: (self.ctx.run_dir / 'inputs' / 'source.json').write_text('{}'),
            'mapping_file': lambda: (self.ctx.run_dir / 'inputs' / 'mapping.json').write_text('{}'),
            'rules_file': lambda: (self.ctx.run_dir / 'inputs' / 'replacement-rows.json').write_text('[]'),
            'uploaded_table': lambda: Path(self.ctx.request['input']['replacement']['path']).write_bytes(b'changed')}
        # Each corruption gets its own complete fixture because the snapshots,
        # checkpoints and cancellation flags intentionally cannot be reused.
        for name in mutations:
            if name != 'mapping':
                self.doCleanups()
                self.setUp()
            with self.subTest(name=name):
                changed = threading.Event()
                def author(episode, client):
                    if episode == 1:
                        mutations[name]()
                        changed.set()
                    else:
                        self.wait(changed)
                self.before_author = author
                result = self.run_workflow()
                self.assertEqual('needs_review', result['status'])
                self.assertTrue(any('改变' in issue for issue in result['issues']), result['issues'])
                self.assertFalse(self.core_started)
                self.assertEqual([], self.workflow.passes)
                self.assertEqual(0, self.active_calls)

    def test_resume_reuses_approved_and_pending_episodes_without_author_calls(self):
        self.ctx.request['maxRepairRounds'] = 0

        def verdict(episode, answer):
            if episode == 1:
                check = next(row for row in answer['checks'] if row['field'] == 'content')
                check['status'] = 'needs_revision'
                answer.update(passed=False, issues=[{'field': 'content', 'code': 'cause', 'quote': '丙',
                    'detail': 'fixture unresolved cause', 'references': copy.deepcopy(check['references'])}])

        self.after_review = verdict
        first = self.run_workflow()
        self.assertEqual('needs_review', first['status'])
        self.assertEqual([2, 3], [row['episode'] for row in self.workflow.passes])
        self.assertFalse(self.core_started)
        self.author_episodes.clear()
        self.clients.clear()
        self.ctx.request['maxRepairRounds'] = 1
        self.after_review = lambda episode, answer: None
        # Stage responses are immutable caches. A new revision owns fresh
        # review sessions while restoring only the durable body checkpoints.
        from test_pending_review import next_revision
        next_revision(self.ctx)
        result = self.run_workflow()
        self.assert_completed(result)
        self.assertEqual([], self.author_episodes)
        self.assertEqual({'review-1-0-0', 'resume-repair-1-1'}, {client.scope for client in self.clients})

    def test_default_one_keeps_primary_author_path(self):
        self.ctx.request.pop('replacementAuthorConcurrency')
        self.ctx.request['reviewConcurrency'] = 1
        result = self.run_workflow()
        self.assert_completed(result)
        self.assertEqual([], self.clients)
        self.assertEqual(self.episodes, self.author_episodes)
        self.assertEqual(1, self.max_active_calls)

    def test_parallel_author_requires_scoped_client_support(self):
        del self.ctx.create_client
        result = self.run_workflow()
        self.assertEqual('needs_review', result['status'])
        self.assertTrue(any('独立客户端' in issue for issue in result['issues']))
        self.assertEqual([], self.author_episodes)
        self.assertFalse(self.core_started)

    def test_original_kind_ignores_replacement_author_opt_in(self):
        self.ctx.request['kind'] = 'original'
        workflow = Workflow(self.ctx, self.client)
        self.assertEqual(1, workflow.replacement_author_concurrency)


if __name__ == '__main__':
    unittest.main()
