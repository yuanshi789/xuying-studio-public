"""Defer a proven stopped transport exhaustion or SSE error without a reply.

No approval, retry, content edits or source tools live here. The pending body,
all notes, failed sessions and exact direct stage remain independently bound;
one failure keeps core/export blocked after healthy sibling reviews finish.
"""
from copy import deepcopy
import re

from direct_review_transport import transport_failure
from run_store import RunnerError
import validation as v

PROFILE = 'isolated-direct-review-transport-failure-v2-upstream-no-completed'
_STAGE_FIELDS = ('profile', 'runId', 'executionId', 'jobId', 'inputFingerprint',
    'runtimeFingerprint', 'episode', 'videoSha256', 'frameIndexSHA256',
    'subtitleIndexSHA256', 'bodySha256', 'reviewSession')


class DirectReviewTransportExhausted(Exception):
    """Only a bound, stopped seeded HTTP failure creates this marker."""
    def __init__(self, original_error, owned_error, stage_key, review_session, failed_session, pending_sha256,
                 *, failure_mode='transport_budget_exhausted'):
        super().__init__(str(original_error))
        self.original_error, self.owned_error = original_error, owned_error
        self.stage_key, self.review_session, self.failed_session = stage_key, review_session, failed_session
        self.pending_sha256 = pending_sha256
        self.code = owned_error.code
        self.failure_mode = failure_mode


def stopped_upstream_failure(error, session):
    """An owned SSE error is isolatable, never a completed fact reply or retry.

    A gateway finishing its byte transport does not mean the provider sent
    response.completed. Do not adopt any deltas, commentary or partial JSON.
    No provider text/error payload is read and no new request is started.
    """
    saved = session if isinstance(session, dict) else {}
    diag = saved.get('responseDiagnostics')
    if not isinstance(diag, dict):
        return False
    events = diag.get('eventTypes')
    return (isinstance(error, RunnerError) and error.code == 'MODEL_ERROR'
        and saved.get('status') == 'failed' and saved.get('errorCode') == error.code
        and saved.get('transport') == 'responses-direct'
        and type(saved.get('httpRequests')) is int and saved['httpRequests'] == 1
        and saved.get('result') is None and saved.get('quiescent') is True
        and diag.get('profile') == 'direct-response-metadata-v1'
        and diag.get('contentType') == 'sse' and diag.get('requestOutcome') == 'failed'
        and diag.get('completedResponseParsed') is False
        and type(diag.get('completedEvents')) is int and diag['completedEvents'] == 0
        and diag.get('failureClassification') == 'upstream_error'
        and isinstance(events, dict) and type(events.get('error')) is int and events['error'] > 0
        and events.get('response.completed', 0) == 0)


def _blocked(detail):
    from workflow import WorkflowBlocked
    return WorkflowBlocked(detail)


def _pending(w, episode, body_sha256, pending_sha256):
    saved = w.ctx.load_checkpoint(w.pending_body_key(episode))
    if (not isinstance(saved, dict) or saved.get('pending') is not True
            or saved.get('binding') != w.content_binding or saved.get('sha256') != pending_sha256
            or saved.get('sha256') != v.digest({key: value for key, value in saved.items() if key != 'sha256'})
            or not isinstance(saved.get('body'), dict) or saved['body'].get('episode') != episode
            or v.digest(saved['body']) != body_sha256 or saved.get('issues') != []
            or not isinstance(saved.get('writerSession'), str) or not saved['writerSession']
            or not isinstance(saved.get('authorNotes'), list) or any(not isinstance(note, str) for note in saved['authorNotes'])
            or not isinstance(saved.get('repairSessions'), list) or any(not isinstance(item, str) for item in saved['repairSessions'])
            or not isinstance(saved.get('feedback'), list)):
        raise _blocked('网络延期与当前待审正文、全部备注或来源SHA不一致，不能局部延期')
    if v.body({'kind': 'episode_body', **saved['body'], 'notes': []}, episode) != saved['body']:
        raise _blocked('网络延期须保留完整有效的三档未审正文')
    for issue in saved['feedback']:
        v.conform({key: value for key, value in issue.items() if key != 'episode'}, v.ISSUE)
        if issue['field'] not in v.TARGETS:
            raise _blocked('网络延期仍存在全局映射问题，不能局部延期')
    return saved


def _stage(w, episode, body_sha256, pending_sha256, stage_key, review_session, failed_session, owned_error):
    from original_direct_review import MAX_HTTP_ROUNDS, PROFILE as DIRECT_PROFILE
    stage = w.ctx.load_checkpoint(stage_key)
    video = next((row for row in w.manifest['videos'] if row['episode'] == episode), None)
    expected = {'profile': DIRECT_PROFILE, 'runId': w.ctx.run_id, 'executionId': w.ctx.execution_id,
        'jobId': w.request['jobId'], 'inputFingerprint': w.request['inputFingerprint'],
        'runtimeFingerprint': w.runtime_identity['runtimeFingerprint'], 'episode': episode,
        'videoSha256': video['sha256'] if video else None, 'bodySha256': body_sha256, 'reviewSession': review_session,
        'pendingCheckpointSha256': pending_sha256}
    if (not isinstance(stage, dict) or video is None or stage.get('status') != 'failed'
            or stage.get('quiescent') is not True or 'passed' in stage or 'completeReviewSHA256' in stage
            or stage.get('sha256') != v.digest({key: value for key, value in stage.items() if key != 'sha256'})
            or any(stage.get(key) != value for key, value in expected.items())
            or any(not isinstance(stage.get(key), str) or not re.fullmatch('[a-f0-9]{64}', stage[key])
                   for key in ('frameIndexSHA256', 'subtitleIndexSHA256'))
            or stage_key != 'direct-review-stage-' + v.digest({key: stage.get(key) for key in _STAGE_FIELDS})
            or stage.get('maxHTTPRounds') != MAX_HTTP_ROUNDS
            or not isinstance(stage.get('rounds'), list) or not 1 <= len(stage['rounds']) <= MAX_HTTP_ROUNDS
            or stage['rounds'][-1].get('session') != failed_session
            or stage['rounds'][-1].get('kind') != 'failed'):
        raise _blocked('网络延期缺真实终态/静止/当前原片绑定的完整独审失败回执')
    final_saved = w.ctx.session(failed_session)
    upstream_stopped = stopped_upstream_failure(owned_error, final_saved)
    if len(stage['rounds']) != MAX_HTTP_ROUNDS and not upstream_stopped:
        raise _blocked('网络延期不能将未耗尽预算的未知错误当成已停止上游故障')
    for number, row in enumerate(stage['rounds'], 1):
        name = review_session + f'-direct-audit-{number}'
        saved = w.ctx.session(name)
        if (row.get('round') != number or row.get('session') != name
                or type(saved.get('httpRequests')) is not int or saved['httpRequests'] != 1
                or saved.get('transport') != 'responses-direct' or saved.get('profile') != DIRECT_PROFILE
                or saved.get('executionId') != w.ctx.execution_id):
            raise _blocked('网络延期HTTP次数或当前会话身份不一致')
        if row.get('kind') == 'failed':
            final_round = number == len(stage['rounds'])
            cause = owned_error if final_round else RunnerError(row.get('errorCode'), '已持久保存的独审网络失败', 502)
            disposition = transport_failure(cause, saved)
            final_upstream = final_round and upstream_stopped
            if ((disposition['retryableTransport'] is not True and not final_upstream)
                    or row.get('transportFailure') != disposition
                    or row.get('sessionSHA256') != v.digest(saved) or row.get('quiescent') is not True
                    or row.get('transportRetryIssued') is not (not final_round)):
                raise _blocked('网络延期不能使用未知、已完成、非静止或事实/格式错误的请求')
        elif row.get('kind') == 'needs_evidence':
            result = saved.get('result')
            if (saved.get('status') != 'completed' or not isinstance(result, dict)
                    or result.get('status') != 'needs_evidence' or result.get('review') is not None
                    or row.get('responseSHA256') != v.digest(result)):
                raise _blocked('网络延期不能继承事实通过结果或未绑定的补证回合')
        else:
            raise _blocked('网络延期独审回合含未知或事实完成结果')
    return stage


def key(w, episode, session):
    return 'review-transport-failure-' + v.digest({'binding': w.binding, 'episode': episode, 'session': session})


def _binding(w, error):
    return {'profile': PROFILE, 'binding': w.content_binding, 'runBinding': w.binding,
        'runId': w.ctx.run_id, 'executionId': w.ctx.execution_id, 'jobId': w.request['jobId'],
        'inputFingerprint': w.request['inputFingerprint'], 'runtimeFingerprint': w.runtime_identity['runtimeFingerprint'],
        'model': w.request['model'], 'effort': w.request['effort'], 'episode': error.episode,
        'bodySha256': error.body_sha256, 'pendingSha256': error.pending_sha256,
        'reviewSession': error.session, 'directStageKey': error.stage_key, 'failedSession': error.failed_session,
        'errorCode': error.owned_error.code, 'detail': str(error), 'factPass': False}


def checkpoint(w, error):
    with w._workflow_lock:
        _pending(w, error.episode, error.body_sha256, error.pending_sha256)
        stage = _stage(w, error.episode, error.body_sha256, error.pending_sha256, error.stage_key,
                       error.session, error.failed_session, error.owned_error)
        record = w.ctx.load_checkpoint(key(w, error.episode, error.session))
        expected = {**_binding(w, error), 'directStageSha256': stage['sha256']}
        if (not isinstance(record, dict) or any(record.get(name) != value for name, value in expected.items())
                or record.get('sha256') != v.digest({name: value for name, value in record.items() if name != 'sha256'})):
            raise _blocked('分集网络失败未完整持久保存或当前绑定改变，不能局部延期')
        return record


def isolate(w, draft, marker, client):
    from workflow import EpisodeTransportBlocked
    # Global cancellation, time and a prior global integrity failure always win.
    w.active()
    if (w.kind != 'original' or w.request.get('originalBoundedDirectReview') is not True
            or client is None or client is w.client or not w._parallel_review_available()
            or w.usage['calls'] >= w.max_calls):
        raise marker.original_error from marker
    episode = draft['episode']
    with w._workflow_lock:
        pending_sha256 = marker.pending_sha256
        error = EpisodeTransportBlocked(episode, v.digest(draft), pending_sha256, marker)
        _pending(w, episode, error.body_sha256, pending_sha256)
        stage = _stage(w, episode, error.body_sha256, pending_sha256, marker.stage_key,
                       marker.review_session, marker.failed_session, marker.owned_error)
        record = {**_binding(w, error), 'directStageSha256': stage['sha256']}
        record['sha256'] = v.digest(record)
        w.ctx.checkpoint(key(w, episode, error.session), record)
        checkpoint(w, error)
    raise error from marker.original_error


def defer(w, error):
    w.active()
    with w._workflow_lock:
        record = checkpoint(w, error)
        if error.episode in w._deferred_transport_failures:
            raise _blocked('本轮同集网络失败已延期，不能重复请求')
        w._deferred_transport_failures[error.episode] = deepcopy(record)
    w._publish_preview(f'第{error.episode}集独审请求失败，保留待审稿；继续核对其他集')


def require_all(w):
    if w._deferred_transport_failures:
        details = '；'.join(record['detail'] for _, record in sorted(w._deferred_transport_failures.items()))
        raise _blocked('部分分集独审请求失败，全部正文通过前禁止核心表和Excel：' + details)
