"""Default-off, request-capped singleton direct authors on the shared workflow.

Only the coordinator prepares sources and freezes continuity. Workers own
separate direct HTTP clients; durable drafts still require the existing full
independent review. The queue never grants fact approval or produces prose.
"""
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from copy import deepcopy

import original_direct_author as direct_author
from run_store import RunnerError
import validation as v

FLAG = 'originalBoundedParallelAuthor'
PROFILE = 'request-capped-singleton-direct-authors-bounded-ready-v2'
AUTHOR_SLOTS = 12
READY_SLOTS = 12


def enabled(request):
    value = request.get(FLAG, False)
    if type(value) is not bool or (FLAG in request and request.get('kind') != 'original'):
        raise ValueError(FLAG + '必须是布尔值且仅适用于原文')
    if value and (not direct_author.enabled(request)
                  or request.get('originalBoundedDirectReview') is not True
                  or request.get('reviewConcurrency', 1) != 3
                  or request.get('originalDraftAhead', False) is not False):
        raise ValueError(FLAG + '须直接原文作者、完整独审及三个隔离审组，不能混用单作者预写')
    return value


def _saved(w, episode):
    return w.load_pending_body(episode) is not None or w.load_candidate(episode) is not None


def _submit_ready(w, episode, ledger, pending):
    """Existing review path, guarded against make_body's author fallback."""
    w.active()
    w.prepare_media(episode)
    unfinished = w.load_pending_body(episode)
    if unfinished is not None:
        pending.append((episode, unfinished['body'], unfinished['authorNotes'],
            w._submit_review(unfinished['body'], unfinished['authorNotes'],
                unfinished['feedback'], 0, saved=unfinished)))
        return
    if w.load_candidate(episode) is None:
        raise w.joint_runtime.blocked('并行作者没有保存本集完整待审稿，不能另起隐藏作者回合')
    draft = w.make_body(episode, ledger, approve=False)
    with w._workflow_lock:
        notes = list(w._note_sources.get(episode, []))
        w._replace_approved(draft)
        w.save_pending_body(draft, writer_session=w.AUTHOR_SESSION, author_notes=notes)
    pending.append((episode, draft, notes, w._submit_review(draft, notes, [], 0)))


def _defer_missing_evidence(w, episode, error):
    """Only a source-bound, stopped needs-evidence author can fail locally.

    Stops, shared budget, transport/schema failure and nonquiescent clients
    remain global failures. No missing author buys a pass or reaches core.
    """
    if not isinstance(error, RunnerError) or error.code != 'DIRECT_AUTHOR_EVIDENCE_UNRESOLVED':
        raise error
    w.active()
    key = direct_author.stage_key(w, [episode])
    record = w.ctx.load_checkpoint(key)
    expected = direct_author._binding(w, [episode])
    captures = record.get('responseCaptures') if isinstance(record, dict) else None
    if (not isinstance(record, dict) or any(record.get(name) != value for name, value in expected.items())
            or record.get('sha256') != v.digest({name: value for name, value in record.items() if name != 'sha256'})
            or record.get('classification') != 'unreviewed_author_source_transport'
            or record.get('status') != 'failed' or record.get('errorCode') != error.code
            or record.get('factPass') is not False or record.get('quiescent') is not True
            or not isinstance(captures, list) or not captures
            or any(not isinstance(row, dict) or not isinstance(row.get('httpResponse'), dict)
                   or row['httpResponse'].get('status') != 'needs_evidence'
                   or row['httpResponse'].get('bodyBatch') is not None
                   or row.get('httpResponseSha256') != v.digest(row['httpResponse']) for row in captures)
            or record.get('authorRawSha256') is not None or _saved(w, episode)):
        raise error
    marker = {'profile': PROFILE, 'binding': w.content_binding, 'executionId': w.ctx.execution_id,
        'episode': episode, 'classification': 'missing_author_evidence_unresolved',
        'stageKey': key, 'stageSHA256': record['sha256'], 'errorCode': error.code,
        'quiescent': True, 'factPass': False}
    marker['sha256'] = v.digest(marker)
    with w._workflow_lock:
        w.ctx.checkpoint('parallel-author-deferred-' + v.digest({
            'binding': w.content_binding, 'executionId': w.ctx.execution_id, 'episode': episode}), marker)
        w._deferred_author_failures[episode] = marker
    w._publish_preview(f'第{episode}集仍缺原证，已保存缺口；继续处理其他集')


def run_episode_pipeline(w, episodes, restored, pending):
    """Harvest natural completions; reserve ready capacity before dispatch.

    Active authors plus completed, unsubmitted drafts are capped by the
    validated expected episode count and twelve. This supplies the same three
    independent reviewers without accumulating an unbounded unreviewed season. All workers use w.ask's shared model/time budget.
    """
    if not enabled(w.request) or not w._parallel_review_available():
        raise ValueError('并行原文作者须使用真实隔离审校客户端')
    runtime, ledger = w.joint_runtime, {}
    w._deferred_author_failures = {}
    todo, ready, running = deque(episodes), deque(), {}
    author_slots = min(AUTHOR_SLOTS, len(w.input['expectedEpisodes']))
    ready_slots = min(READY_SLOTS, len(w.input['expectedEpisodes']))
    executor = ThreadPoolExecutor(max_workers=author_slots, thread_name_prefix='outline-direct-author')
    completed = False
    try:
        while todo or ready or running or pending:
            w.active()
            # Check completed author exceptions without waiting on the oldest
            # episode. A local missing-evidence result preserves siblings.
            for future in tuple(running):
                if not future.done():
                    continue
                episode = running.pop(future)
                try:
                    future.result()
                except BaseException as error:
                    _defer_missing_evidence(w, episode, error)
                else:
                    if not _saved(w, episode):
                        raise runtime.blocked('并行作者完成但没有当前来源绑定的待审正文')
                    ready.append(episode)
            while pending and any(row[3].done() for row in pending):
                w._collect_review(pending)
            while ready and len(pending) < w.review_concurrency:
                _submit_ready(w, ready.popleft(), ledger, pending)
            # Source preparation is coordinator-owned. It deliberately does
            # not hold the workflow lock over file decoding or HTTP waits.
            while todo and len(running) < author_slots and len(ready) + len(running) < ready_slots:
                w.active()
                episode = todo.popleft()
                if restored[episode] is not None:
                    w._replace_approved(restored[episode])
                    w._publish_preview(f'第{episode}集已核对通过')
                    continue
                runtime.recover_episode(episode)
                if _saved(w, episode):
                    ready.append(episode)
                    continue
                admission = direct_author.prepare_admission(runtime, [episode], ledger)
                w.active()
                future = executor.submit(direct_author.write_admitted, runtime, admission)
                running[future] = episode
            if ready and len(pending) < w.review_concurrency:
                continue
            futures = list(running) + [row[3] for row in pending]
            if futures:
                wait(futures, timeout=.05, return_when=FIRST_COMPLETED)
        completed = True
        return ledger
    except BaseException:
        # Set a persistent workflow fence before snapshotting clients. A
        # worker already admitted but not yet registered must also fail its
        # next active/HTTP check instead of escaping cancellation and join.
        w._parallel_author_abort.set()
        raise
    finally:
        if not completed:
            for future in running:
                future.cancel()
            # The normal manager owns every scoped direct client, including
            # authors. Cancel all on global failure/stop before joining.
            w.ctx.cancel_review_clients()
        executor.shutdown(wait=True, cancel_futures=True)


def require_all(w):
    failures = getattr(w, '_deferred_author_failures', {})
    if failures:
        raise w.joint_runtime.blocked('部分分集作者仍缺原证，缺口已保存；全部正文独审通过前不生成核心表：'
            + '、'.join(str(episode) for episode in sorted(failures)))
