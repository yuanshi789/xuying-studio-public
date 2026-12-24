"""Explicit-only same-run lean length patch; ordinary factual review is unchanged.

This module is not wired into server dispatch. Its mixin can be selected for an
isolated run. A raw patch journal is separate from the raw author journal: a
derived merged candidate must never be represented as a model wire response.
Zero frame allowance prevents new frames, not all tools. Any observed tool
activity in a focused turn causes rejection after the wire response is saved.
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

from codex_rpc import CodexClient
from original_lean_author import LeanOriginalRuntime, PROFILE as LEAN_PROFILE
from original_desktop_ocr import DesktopOCRWorkflow
import validation as v
from workflow import WorkflowBlocked

PROFILE = 'same-run-lean-length-patch-v1'
MAX_PATCH_TURNS = 2


def _state_identity(state):
    """Bind the exact completed physical turn, not merely its session label."""
    return {key: state.get(key) for key in
            ('clientScope', 'status', 'threadId', 'turnId', 'requestHash', 'attemptId')}


class _LockedFocusedClient:
    """Caller owns the plain _turn_lock; do not recursively call public ask."""
    def __init__(self, workflow, origin, batch, repairs, expected):
        self.w, self.origin, self.batch, self.repairs = workflow, origin, batch, repairs
        self.expected = expected
        self.record = None
        self.last_frame_usage = 0

    def ask(self, prompt, *, images, output_schema, session, timeout_seconds, frame_limit):
        client = self.w.client
        before = self.w.ctx.session(session)
        if (_state_identity(before) != _state_identity(self.expected)
                or v.digest(before.get('result')) != v.digest(self.expected.get('result'))):
            raise WorkflowBlocked('字数补丁作者会话在锁内发生变化，保留原稿')
        if images or frame_limit != 0 or session != self.w.AUTHOR_SESSION:
            raise WorkflowBlocked('精简字数回合不能重新附图、补帧或更换作者会话')
        try:
            value = client._ask_with_budget(prompt, images, output_schema, session, timeout_seconds, 0)
        except BaseException as error:
            self.w._length_record(self.origin, self.batch, self.repairs, before,
                                  self.w.ctx.session(session), error=error)
            raise
        finally:
            self.last_frame_usage = getattr(client, 'last_frame_usage', 0)
        # Preserve the exact returned object before structure, tool and length
        # checks; neither this raw object nor its SHA is replaced by a merge.
        self.record = self.w._length_record(self.origin, self.batch, self.repairs, before,
                                          self.w.ctx.session(session), response=value,
                                          frame_usage=self.last_frame_usage)
        return value


class FocusedLengthResumeMixin:
    """Only initial, purely program-owned length issues may reuse the author."""
    def __init__(self, context, client):
        super().__init__(context, client)
        # This prototype remains cache-incompatible even before a server
        # integration adds its module to the global runtime source manifest.
        code_sha = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        profile = {'profile': PROFILE, 'codeSha256': code_sha}
        self.binding = v.digest({'base': self.binding, 'focusedLengthResume': profile})
        self.content_binding = v.digest({'base': self.content_binding, 'focusedLengthResume': profile})
        self.usage_key = 'usage-' + self.binding
        self.usage = context.load_checkpoint(self.usage_key) or {'calls': 0, 'sequence': 0}
        self.joint_runtime = type(self.joint_runtime)(self)

    def _length_origin(self, saved):
        # Cross-run drafts deliberately retain their normal independent repair
        # path. A previous session, even with the same name, proves nothing.
        if (self.kind != 'original' or self.request.get('originalLeanAuthorBody') is not True
                or getattr(self.ctx, 'previous_run_dir', None) is not None
                or self.input.get('resumeFromRunId') or getattr(self.ctx, 'draft_source_run_id', None)
                or not isinstance(self.joint_runtime, LeanOriginalRuntime)
                or not isinstance(self.client, CodexClient) or self.client.context is not self.ctx
                or self.client.scope != 'primary' or not callable(getattr(self.ctx, 'session', None))):
            return None
        if (saved.get('binding') != self.content_binding or saved.get('pending') is not True
                or saved.get('sha256') != v.digest({k: value for k, value in saved.items() if k != 'sha256'})
                or saved.get('writerSession') != self.AUTHOR_SESSION or saved.get('repairSessions') != []):
            return None
        current, issues = saved.get('body'), saved.get('issues')
        if (not isinstance(current, dict) or not issues
                or issues != v.length_issues(current, self.tolerance) or saved.get('feedback') != issues):
            return None
        if self.ctx.load_checkpoint(self.pending_body_key(current['episode'])) != saved:
            return None
        state = self.ctx.session(self.AUTHOR_SESSION)
        if (state.get('status') != 'completed' or state.get('clientScope', 'primary') != 'primary'
                or not state.get('threadId') or not state.get('turnId')):
            return None
        for record in reversed(self.joint_runtime.journal_state()['records']):
            if (record.get('protocolVersion') != LEAN_PROFILE or record.get('state') != 'validated_unreviewed_batch'
                    or current['episode'] not in record['episodes']
                    or current['episode'] in record['invalidatedEpisodes']
                    or record.get('inputFingerprint') != self.request['inputFingerprint']
                    or record.get('rawSha256') != v.digest(state.get('result'))):
                continue
            # decode verifies current video/template/runtime/model/effort and
            # complete lean schema. The authorNotes remain unverified concerns.
            decoded = self.joint_runtime.decode(record)
            if record.get('decodedSha256') != v.digest(decoded):
                raise WorkflowBlocked('原作者已验证记录的派生摘要改变，不能精简修订')
            raw = next(row for row in decoded['bodyBatch']['episodes'] if row['episode'] == current['episode'])
            if (v.body(raw, current['episode']) != current or raw['notes'] != saved['authorNotes']
                    or any(raw[field] != current[field] for field in v.TARGETS)):
                return None
            return {'authorJournalKey': self.joint_runtime.key, 'authorRecordSha256': record['sha256'],
                    'authorRawSha256': record['rawSha256'], 'authorRecordSnapshot': deepcopy(record),
                    'rawEpisode': deepcopy(raw), 'state': state}
        return None

    def _length_journal_key(self, episode):
        return 'focused-length-patches-' + v.digest({'binding': self.content_binding, 'episode': episode})

    def _length_journal(self, episode):
        saved = self.ctx.load_checkpoint(self._length_journal_key(episode))
        if saved is None:
            return {'profile': PROFILE, 'binding': self.content_binding,
                    'runId': getattr(self.ctx, 'run_id', None), 'episode': episode, 'records': []}
        if (saved.get('profile') != PROFILE or saved.get('binding') != self.content_binding
                or saved.get('runId') != getattr(self.ctx, 'run_id', None) or saved.get('episode') != episode
                or saved.get('sha256') != v.digest({k: value for k, value in saved.items() if k != 'sha256'})):
            raise WorkflowBlocked('精简字数补丁日志绑定或摘要损坏')
        prior = None
        for record in saved['records']:
            if (record.get('previousRecordSha256') != prior
                    or record.get('sha256') != v.digest({k: value for k, value in record.items() if k != 'sha256'})
                    or ('rawResponse' in record and record.get('rawSha256') != v.digest(record['rawResponse']))):
                raise WorkflowBlocked('精简字数补丁原始响应链损坏')
            prior = record['sha256']
        return saved

    def _length_record(self, origin, batch, repairs, before, after, *, response=None, error=None, frame_usage=0):
        episode = batch['episodes'][0]['episode']
        with self._workflow_lock:
            journal = self._length_journal(episode)
            record = {'classification': 'unreviewed_length_patch', 'state': 'captured_unreviewed_patch',
                'authorJournalKey': origin['authorJournalKey'], 'authorRecordSha256': origin['authorRecordSha256'],
                'authorRawSha256': origin['authorRawSha256'], 'authorRecordSnapshot': deepcopy(origin['authorRecordSnapshot']),
                'inputBatch': deepcopy(batch),
                'inputBatchSha256': v.digest(batch), 'authorizedRepairs': deepcopy(repairs),
                'beforeSession': _state_identity(before), 'afterSession': _state_identity(after),
                'afterResultSha256': v.digest(after.get('result')), 'frameUsage': frame_usage,
                'toolActivity': [deepcopy(row) for row in after.get('toolActivity', [])
                    if row.get('threadId') == after.get('threadId') and row.get('turnId') == after.get('turnId')],
                'previousRecordSha256': journal['records'][-1]['sha256'] if journal['records'] else None}
            if error is None:
                record.update(rawResponse=deepcopy(response), rawSha256=v.digest(response))
            else:
                record.update(state='turn_failed_no_wire_response', errorCode=getattr(error, 'code', type(error).__name__))
            record['sha256'] = v.digest(record)
            journal['records'].append(record)
            journal['sha256'] = v.digest({k: value for k, value in journal.items() if k != 'sha256'})
            self.ctx.checkpoint(self._length_journal_key(episode), journal)
            return record

    def _length_finish_record(self, record, *, merged=None, error=None):
        episode = record['inputBatch']['episodes'][0]['episode']
        with self._workflow_lock:
            journal = self._length_journal(episode)
            if journal['records'][-1]['sha256'] != record['sha256']:
                raise WorkflowBlocked('精简字数日志在合并前发生变化')
            updated = journal['records'][-1]
            if error is not None:
                updated.update(state='rejected_patch', validationError=str(error))
            else:
                issues = v.body_length_repairs(merged, self.tolerance)
                updated.update(state='requires_length_repair' if issues else 'lengths_in_range_unreviewed',
                    mergedCandidate=deepcopy(merged), mergedCandidateSha256=v.digest(merged), remainingLengthRepairs=issues)
            updated['sha256'] = v.digest({k: value for k, value in updated.items() if k != 'sha256'})
            journal['sha256'] = v.digest({k: value for k, value in journal.items() if k != 'sha256'})
            self.ctx.checkpoint(self._length_journal_key(episode), journal)

    def resume_pending_body(self, saved, *, client=None):
        import original_direct_author
        if original_direct_author.enabled(self.request):
            handled, result = original_direct_author.resume_length(self, saved, client=client)
            if handled:
                return result
        origin = self._length_origin(saved)
        if origin is None:
            return super().resume_pending_body(saved, client=client)
        # The primary author might have started the next batch while this
        # review worker queued. Recheck after acquiring its actual plain lock.
        with self.client._turn_lock:
            fresh = self._length_origin(saved)
            if fresh is None or _state_identity(fresh['state']) != _state_identity(origin['state']):
                use_normal = True
            else:
                use_normal = False
                current = deepcopy(saved['body'])
                batch = {'kind': 'episode_body_batch', 'episodes': [origin['rawEpisode']]}
                expected = fresh['state']
                repair_sessions = list(saved['repairSessions'])
                for attempt in range(MAX_PATCH_TURNS):
                    repairs = v.body_length_repairs(batch, self.tolerance)
                    if not repairs:
                        break
                    proxy = _LockedFocusedClient(self, origin, batch, repairs, expected)
                    label = f'focused-length-{current["episode"]}-{attempt + 1}'
                    prompt = ('沿用当前作者会话此前提供的原始证据与候选；本回合只修授权列表中的净字数。'
                        '不要使用任何工具，不查图、不抽帧、不转写、不重扫原材料。'
                        '只输出body_length_patch，各授权episode+field恰好一次，value为修订后完整文本。'
                        '其余正文和notes由程序锁定；不得添加未经证实的剧情、动机或重复填充句。'
                        '进入minimum至maximum即提交，不凑整数；合并稿仍须三档字数检查和独立事实审校。'
                        '\n授权字数修订列表：' + json.dumps(repairs, ensure_ascii=False))
                    def validate(value):
                        record = proxy.record
                        if record is None:
                            raise WorkflowBlocked('精简补丁没有本回合原始响应记录，不能复用缓存')
                        try:
                            after = record['afterSession']
                            if (after['status'] != 'completed' or after['threadId'] != expected.get('threadId')
                                    or not after['turnId'] or after['turnId'] == expected.get('turnId')
                                    or record['afterResultSha256'] != record['rawSha256']
                                    or record['frameUsage'] != 0 or record['toolActivity']):
                                raise v.InvalidOutput('字数补丁出现工具活动、会话变化或未完成状态')
                            merged = v.merge_body_length_patch(batch, value, repairs)
                            for raw in merged['episodes']:
                                v.body(raw, raw['episode'])
                        except (v.InvalidOutput, ValueError) as error:
                            self._length_finish_record(record, error=error)
                            raise
                        self._length_finish_record(record, merged=merged)
                    try:
                        patch = self.ask(label, prompt, v.body_length_patch_schema(repairs), validate,
                            session=self.AUTHOR_SESSION, images=[], frame_limit=0, client=proxy, single_attempt=True)
                    except WorkflowBlocked as error:
                        if proxy.record is not None:
                            # Workflow.ask rejects schema before its validator;
                            # preserve that rejection alongside the raw patch.
                            latest = self._length_journal(current['episode'])['records'][-1]
                            if latest['state'] == 'captured_unreviewed_patch':
                                self._length_finish_record(proxy.record, error=error)
                        raise
                    batch = v.merge_body_length_patch(batch, patch, repairs)
                    current = v.body(batch['episodes'][0], current['episode'])
                    repair_sessions.append(self.AUTHOR_SESSION)
                    self.save_pending_body(current, writer_session=saved['writerSession'],
                        author_notes=saved['authorNotes'], issues=v.length_issues(current, self.tolerance),
                        feedback=saved['feedback'], repair_sessions=repair_sessions)
                    expected = self.ctx.session(self.AUTHOR_SESSION)
                if v.length_issues(current, self.tolerance):
                    raise WorkflowBlocked('精简字数补丁达到有限回合上限，最新未审正文已保存')
        if use_normal:
            return super().resume_pending_body(saved, client=client)
        # No approvals are created by the focused path. Full review, note
        # reconciliation, actual body pass and core-last stay in the base code.
        return self.approve_body(current, writer_session=saved['writerSession'],
            author_notes=saved['authorNotes'], feedback=saved['feedback'], repair_sessions=repair_sessions, client=client)


class FocusedLengthDesktopWorkflow(FocusedLengthResumeMixin, DesktopOCRWorkflow):
    """Explicit constructor only; not a server selection or production patch."""
