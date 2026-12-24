import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import media_tools as media
import proper_name_review as spelling
import validation as v
from run_store import RunCancelled, RunnerError, runtime_identity
from workflow import Workflow, WorkflowBlocked
from test_workflow import Context


class ProperNameReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.ctx = Context(Path(self.temp.name))
        video = self.ctx.source_root / 'episode.mp4'
        video.write_bytes(b'synthetic video, no story answer')
        stat = video.stat()
        self.manifest = {'sourceRoot': str(self.ctx.source_root), 'runDir': str(self.ctx.run_dir), 'videos': [
            {'episode': 1, 'path': str(video), 'sha256': media.sha256(video),
             'sourceStat': [stat.st_size, stat.st_mtime_ns], 'durationSeconds': 30}]}
        path = self.ctx.run_dir / 'evidence/ep-1/subtitle-synthetic.json'
        payload = {'episode': 1, 'videoSha256': media.sha256(video), 'segments': [
            {'start': 10, 'end': 14, 'text': '清云队正向谷口进发'}]}
        media.write_json(path, payload)
        self.reference = {'kind': 'subtitle', 'file': str(path), 'sha256': media.sha256(path),
                          'episode': 1, 'timeSeconds': 10, 'pointer': '/segments/0/text', 'quote': payload['segments'][0]['text']}
        self.draft = {'episode': 1, 'summary': '甲' * 50, 'synopsis': '乙' * 200, 'content': '队伍赶到谷口' + '丙' * 494}
        self.issue = {'field': 'content', 'code': 'identity', 'quote': '队伍赶到谷口',
                      'detail': '转写显示清云队，应恢复队名', 'references': [copy.deepcopy(self.reference)]}
        self.review = {'kind': 'body_review', 'passed': False, 'checks': [
            {'field': field, 'status': 'needs_revision' if field == 'content' else 'supported',
             'detail': 'synthetic review', 'references': [copy.deepcopy(self.reference)]} for field in v.TARGETS],
             'ruleChecks': [], 'issues': [self.issue]}
        self.calls, self.extracted = [], []
        self.status, self.mutate = 'confirmed', lambda value: None
        self.client = type('Client', (), {})()
        self.client.last_frame_usage = 0
        self.client.ask = self.ask
        self.workflow = Workflow(self.ctx, self.client)
        self.workflow.manifest = self.manifest
        self.workflow.save_pending_body(self.draft, writer_session='writer')
        p = patch.object(media, 'run_process', side_effect=self.fake_extract)
        p.start(); self.addCleanup(p.stop)

    def fake_extract(self, argv, check, timeout=180):
        check()
        stamp = float(argv[argv.index('-ss') + 1]); self.extracted.append(stamp)
        Path(argv[-1]).write_bytes(('synthetic native frame at ' + str(stamp)).encode())
        return b''

    def book(self):
        return v.EvidenceBook(media.collect_subtitles(self.ctx.run_dir, self.manifest), media.collect_frames(self.ctx.run_dir, self.manifest))

    def decode(self, value):
        v.review(value, self.draft, self.book(), episode=1, kind='body_review', original=True)
        return value

    def ask(self, prompt, images, output_schema, session, timeout_seconds, frame_limit=None):
        self.calls.append((prompt, images, session, frame_limit))
        selected = json.JSONDecoder().raw_decode(prompt.split('待重新判断问题：', 1)[1])[0]
        frame = self.book().frames[images[1] if len(images) > 1 else images[0]]
        ref = {**{k: frame[k] for k in ('kind', 'file', 'sha256', 'episode', 'timeSeconds')}, 'quote': '', 'pointer': ''}
        review = copy.deepcopy(self.review)
        if self.status == 'confirmed':
            review['issues'][0].update(detail='原图逐字可见青云队，当前泛称应恢复青云队', references=[ref])
        else:
            review['passed'], review['issues'] = True, []
            review['checks'][-1].update(status='supported', references=[ref])
        result = {'kind': 'identity_reconsideration', 'review': review, 'decisions': [
            {'disputeId': selected[0]['id'], 'status': self.status, 'term': '青云队',
             'visibleText': '青云队正向谷口进发', 'frameId': frame['evidenceId'], 'detail': '看原图后重新判断'}]}
        self.mutate(result)
        return result

    def reconsider(self):
        return self.workflow._reconsider_asr_identity(self.draft, self.review, self.decode, 'review-1-0-0',
            self.client, set(), v.schema('body_review'))

    def test_native_sampling_and_same_reviewer_one_turn_no_answer_injection(self):
        result = self.reconsider()
        self.assertEqual([11, 12, 13], self.extracted)
        self.assertEqual(1, len(self.calls))
        self.assertEqual(('review-1-0-0', 0), self.calls[0][2:])
        self.assertIn('青云队', result['issues'][0]['detail'])
        self.assertNotIn('青云队', self.calls[0][0])
        self.assertEqual(self.draft, self.workflow.pending_bodies[1]['body'])
        saved = [item for key, item in self.ctx.checkpoints.items() if key.startswith('identity-reconsideration-')][0]
        self.assertEqual('reconsidered', saved['status'])
        self.assertEqual(3, saved['supplementFramesUsed'])
        self.assertEqual(v.digest(self.draft), saved['bodySha256'])

    def test_actual_review_body_routes_asr_only_issue_before_any_author_repair(self):
        old_ask = self.client.ask
        review_calls = []
        def answer(prompt, images, output_schema, session, timeout_seconds, frame_limit=None):
            if output_schema['properties']['kind']['const'] == 'body_review':
                review_calls.append(session)
                return copy.deepcopy(self.review)
            return old_ask(prompt, images, output_schema, session, timeout_seconds, frame_limit)
        self.client.ask = answer
        checked, issues, session = self.workflow.review_body(self.draft, '0-0', client=self.client)
        self.assertEqual(['review-1-0-0'], review_calls)
        self.assertEqual(1, len(self.calls))
        self.assertEqual('review-1-0-0', session)
        self.assertIn('青云队', issues[0]['detail'])
        self.assertFalse(checked['passed'])
        self.assertEqual(self.draft, self.workflow.pending_bodies[1]['body'])

    def test_protocol_retries_count_all_review_frames_before_supplement(self):
        attempts = []
        def answer(*args, **kwargs):
            attempts.append(1)
            self.client.last_frame_usage = 2
            if len(attempts) == 1:
                raise RunnerError('INVALID_RESULT', 'invalid first result')
            return copy.deepcopy(self.review)
        self.client.ask = answer
        self.workflow.ask('review', 'prompt', 'body_review', self.decode, session='review-1-0-0')
        self.assertEqual(4, self.workflow._session_frame_usage['review-1-0-0'])
        self.client.ask = self.ask
        with self.assertRaisesRegex(WorkflowBlocked, '剩余补帧额度'): self.reconsider()
        self.assertEqual([], self.extracted)

    def test_cached_review_after_process_recovery_preserves_consumed_frame_budget(self):
        def answer(*args, **kwargs):
            self.client.last_frame_usage = 4
            return copy.deepcopy(self.review)
        self.client.ask = answer
        self.workflow.ask('review', 'prompt', 'body_review', self.decode, session='review-1-0-0')
        self.workflow = Workflow(self.ctx, self.client)
        self.workflow.manifest = self.manifest
        self.client.last_frame_usage = 0
        self.client.ask = lambda *args, **kwargs: self.fail('cache must not invoke model')
        self.workflow.ask('review', 'prompt', 'body_review', self.decode, session='review-1-0-0')
        self.assertEqual(4, self.workflow._session_frame_usage['review-1-0-0'])
        self.client.ask = self.ask
        with self.assertRaisesRegex(WorkflowBlocked, '剩余补帧额度'): self.reconsider()
        self.assertEqual([], self.extracted)

    def test_missing_or_invalid_cached_frame_usage_never_grants_fresh_allowance(self):
        self.client.ask = lambda *args, **kwargs: copy.deepcopy(self.review)
        self.workflow.ask('review', 'prompt', 'body_review', self.decode, session='review-1-0-0')
        key = next(key for key in self.ctx.checkpoints if key.startswith('model-'))
        for value in (None, -1, False, 7):
            with self.subTest(value=value):
                if value is None:
                    self.ctx.checkpoints[key].pop('frameUsage', None)
                else:
                    self.ctx.checkpoints[key]['frameUsage'] = value
                self.workflow = Workflow(self.ctx, self.client)
                self.workflow.manifest = self.manifest
                if value is not None and (type(value) is not int or value < 0):
                    with self.assertRaisesRegex(WorkflowBlocked, '补帧计数无效'):
                        self.workflow.ask('review', 'prompt', 'body_review', self.decode, session='review-1-0-0')
                else:
                    self.workflow.ask('review', 'prompt', 'body_review', self.decode, session='review-1-0-0')
                    self.assertGreaterEqual(self.workflow._session_frame_usage['review-1-0-0'], 4)

    def test_malformed_reconsideration_response_is_single_attempt(self):
        attempts = []
        def answer(*args, **kwargs):
            attempts.append(1)
            raise RunnerError('INVALID_RESULT', 'invalid proof')
        self.client.ask = answer
        with self.assertRaisesRegex(WorkflowBlocked, '不重复调用'): self.reconsider()
        self.assertEqual(1, len(attempts))

    def test_wrong_asr_request_may_be_withdrawn_only_by_actual_reviewer(self):
        self.status = 'withdrawn'
        self.assertTrue(self.reconsider()['passed'])
        self.assertEqual([], self.workflow.passes)

    def test_unclear_glyphs_stop_without_author_patch_or_repeat(self):
        self.status = 'unresolved'
        with self.assertRaisesRegex(WorkflowBlocked, '仍未解决'): self.reconsider()
        with self.assertRaisesRegex(WorkflowBlocked, '核字一次'): self.reconsider()
        self.assertEqual(1, len(self.calls))
        self.assertEqual([], self.workflow.passes)
        self.assertEqual([], self.workflow.pending_bodies[1]['issues'])

    def test_same_run_process_recovery_cannot_repeat_paid_reconsideration(self):
        self.reconsider()
        self.workflow = Workflow(self.ctx, self.client)
        self.workflow.manifest = self.manifest
        with self.assertRaisesRegex(WorkflowBlocked, '核字一次'): self.reconsider()
        self.assertEqual(1, len(self.calls))
        records = [item for key, item in self.ctx.checkpoints.items() if key.startswith('identity-reconsideration-')]
        self.assertEqual('reconsidered', records[0]['status'])

    def test_unrelated_visible_text_cannot_prove_term(self):
        self.mutate = lambda value: value['decisions'][0].update(visibleText='立即出发')
        with self.assertRaisesRegex(WorkflowBlocked, '无关字幕'): self.reconsider()
        self.assertEqual(1, len(self.calls))

    def test_blank_frame_cannot_withdraw_dispute(self):
        self.status = 'withdrawn'
        self.mutate = lambda value: value['decisions'][0].update(term='', visibleText='')
        with self.assertRaisesRegex(WorkflowBlocked, '无关字幕'): self.reconsider()

    def test_existing_cause_issue_cannot_disappear_during_spelling_reconsideration(self):
        self.review['issues'].append({**self.issue, 'code': 'cause', 'detail': '另有因果缺口'})
        self.status = 'withdrawn'
        with self.assertRaisesRegex(WorkflowBlocked, '其它既有审查问题'): self.reconsider()

    def test_identity_issue_must_cite_exact_term_frame_not_asr(self):
        self.mutate = lambda value: value['review']['issues'][0].update(references=[self.reference])
        with self.assertRaisesRegex(WorkflowBlocked, '实际核字帧'): self.reconsider()

    def test_changed_dispute_id_cannot_bypass(self):
        self.mutate = lambda value: value['decisions'][0].update(disputeId='invented')
        with self.assertRaisesRegex(WorkflowBlocked, '真实争议'): self.reconsider()

    def test_unprovided_frame_cannot_bypass(self):
        self.mutate = lambda value: value['decisions'][0].update(frameId='frame:1:unrelated:29')
        with self.assertRaisesRegex(WorkflowBlocked, '本争议时间窗'): self.reconsider()

    def test_relabeling_identity_as_missing_cannot_hide_request(self):
        def mutate(value):
            value['decisions'][0]['status'] = 'withdrawn'
            value['review']['checks'][-1]['references'] = value['review']['issues'][0]['references']
            value['review']['issues'][0]['code'] = 'missing'
        self.mutate = mutate
        with self.assertRaisesRegex(WorkflowBlocked, '换问题类型'): self.reconsider()

    def test_primary_budget_untouched_and_prior_review_usage_deducted(self):
        media.begin_frame_budget(self.ctx.run_dir, 'concurrent-author', limit=4, scope='primary')
        before = media.frame_budget_path(self.ctx.run_dir, 'primary').read_bytes()
        self.workflow._session_frame_usage['review-1-0-0'] = 3
        self.reconsider()
        self.assertEqual([11], self.extracted)
        self.assertEqual(before, media.frame_budget_path(self.ctx.run_dir, 'primary').read_bytes())
        self.assertFalse(media.frame_budget_path(self.ctx.run_dir, 'spelling-1').exists())

    def test_exhausted_budget_only_reuses_verified_window_cache(self):
        cached = media.extract_frame(self.manifest, 1, 12, lambda: None)
        self.extracted.clear(); self.client.last_frame_usage = 4
        self.reconsider()
        self.assertEqual([], self.extracted)
        self.assertEqual([cached['file']], self.calls[0][1])

    def test_exhausted_budget_without_cache_cannot_add_hidden_frames(self):
        self.client.last_frame_usage = 4
        with self.assertRaisesRegex(WorkflowBlocked, '剩余补帧额度'): self.reconsider()
        self.assertEqual([], self.extracted); self.assertEqual([], self.calls)

    def test_cancel_never_adds_model_turns(self):
        self.ctx.require_active = lambda: (_ for _ in ()).throw(RunCancelled())
        with self.assertRaises(RunCancelled): self.reconsider()
        self.assertEqual([], self.calls)

    def test_regular_review_unchanged_without_asr_identity_issue(self):
        self.review['issues'][0]['code'] = 'cause'
        self.assertIs(self.review, self.reconsider())
        self.assertEqual([], self.calls); self.assertEqual([], self.extracted)

    def test_explicit_scope_requires_budget_and_runtime_tracks_module(self):
        with self.assertRaisesRegex(ValueError, '有效的抽帧预算'):
            media.extract_frame(self.manifest, 1, 12, lambda: None, scope='spelling-1')
        self.assertIn('proper_name_review.py', runtime_identity()['runtimeSources'])


if __name__ == '__main__': unittest.main()
