"""Private authenticated HTTP runner for durable, separately scoped outline jobs."""
from __future__ import annotations

import asyncio
from copy import copy, deepcopy
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import inspect
import json
import logging
import os
from pathlib import Path
import re
import signal
import threading
import time
from urllib.parse import parse_qs, urlsplit
import uuid

from codex_rpc import CodexClient, terminate_persisted_processes
from run_store import RunStore, RunnerError, RunCancelled, TERMINAL, digest, normalize_request, now, safe_diagnostic, require_current_original, atomic_json


def _proven_absent_process_record(record):
    """Only suppress a late, dead Linux record; unknown/live ownership stays visible."""
    if not isinstance(record, dict) or record.get('identity') is not None:
        return False
    pid, members = record.get('pid'), record.get('members')
    if type(pid) is not int or pid <= 0 or not isinstance(members, list):
        return False
    pids = [pid]
    for member in members:
        if (not isinstance(member, dict) or type(member.get('pid')) is not int
                or member['pid'] <= 0 or not isinstance(member.get('startTime'), str)
                or not member['startTime']):
            return False
        pids.append(member['pid'])
    try:
        return Path('/proc').is_dir() and all(not Path(f'/proc/{item}').exists() for item in pids)
    except OSError:
        return False


class WorkflowContext:
    def __init__(self, manager, state, control):
        self.manager, self.store, self.control = manager, manager.store, control
        self.run_id, self.execution_id = state["runId"], state["executionId"]
        self.request = self.store.request(self.run_id)
        self.runtime_identity = deepcopy(self.store.runtime_identity)
        self.store.require_runtime(state)
        self.source_root, self.run_dir = manager.source_root, self.store.directory(self.run_id) / "work"
        self.run_dir.mkdir(exist_ok=True)
        self.cancel_event = control.cancel_event
        self.client_scope = "primary"
        self.deadline = time.monotonic() + self.request["budgetSeconds"]
        control.deadline = self.deadline
        self._last_progress = (None, 0.0)
        self.previous_run_dir = None
        # Cross-runtime text import is an explicit, audited workflow feature;
        # never expose the old run as a generic checkpoint source.
        self.draft_source_run_id = None
        prior = self.request["input"].get("resumeFromRunId")
        if prior:
            previous = self.store.get(prior)
            if previous["jobId"] != state["jobId"] or previous["status"] not in TERMINAL:
                raise RunnerError("INVALID_RESUME", "来源检查点不属于已结束的同一任务")
            if self.request["input"].get("previousInputFingerprint") != previous["inputFingerprint"]:
                raise RunnerError("INVALID_RESUME", "来源检查点输入绑定不匹配")
            if previous.get("runtimeFingerprint") == self.runtime_identity["runtimeFingerprint"]:
                self.previous_run_dir = self.store.directory(prior) / "work"
            else:
                # A deployment may change prompts, skills, or validators while
                # the uploaded videos remain valid.  Old checkpoints are then
                # deliberately ignored; the new runtime starts from the same
                # bound inputs instead of failing the whole project retry.
                self.previous_run_dir = None
                self.draft_source_run_id = prior

    def require_active(self):
        if self.cancel_event.is_set():
            raise RunCancelled()
        # All reviewers depend on the primary client's single media broker.
        # Surface its failure in every RPC monitor instead of leaving sibling
        # transcription tools waiting for a broker that has already exited.
        broker_error = getattr(self.control.client, "_broker_error", None)
        if broker_error is not None:
            raise broker_error
        if time.monotonic() > self.deadline:
            raise RunnerError("BUDGET_EXHAUSTED", "任务达到时间预算，已保存完成阶段", 422)
        # Every model/media operation checks the bounded sidecar so large
        # completed results do not block the worker on JSON deserialization.
        state = self.store.get_control(self.run_id)
        if state["executionId"] != self.execution_id or state["status"] != "running" or state["stopRequested"]:
            raise RunCancelled()

    def trip_provider_breaker(self, error):
        """Stop admitting new model calls after a proven provider outage.

        Only the native transport can mark an error as account exhaustion.
        Existing HTTP requests are allowed to finish; the breaker is checked
        when a subsequent call reserves its model budget.
        """
        if not getattr(error, "provider_unavailable", False):
            return False
        self.control.trip_provider_breaker(error)
        error.code = "PROVIDER_UNAVAILABLE"
        error.message = "视频读取供应方当前无可用账号，本次执行已暂停，可恢复后重试"
        error.args = (error.message,)
        error.http_status = 503
        return True

    def persist(self, **values):
        def mutate(state):
            update = deepcopy(values)
            record = update.pop("process", None)
            if record is not None:
                terminal = state.get('status') in TERMINAL
                if not (terminal and state.get('quiescent') is True and _proven_absent_process_record(record)):
                    scope = record.get("scope", "primary")
                    state.setdefault("processes", {})[scope] = record
                    if scope == "primary":
                        state["process"] = record
                    if terminal:
                        state['quiescent'] = False
            state.update(update)
        return self.store.update(self.run_id, mutate, execution_id=self.execution_id)

    def update(self, progress: str, preview=None, issues=None):
        self.require_active()
        previous, updated = self._last_progress
        if previous == progress and time.monotonic() - updated < 1 and preview is None and issues is None:
            return
        values = {"progress": progress[:500]}
        if preview is not None:
            values["preview"] = preview
        if issues is not None:
            values["issues"] = issues
        self.persist(**values)
        self._last_progress = (progress, time.monotonic())

    def checkpoint(self, key, value):
        self.require_active()
        self.store.checkpoint(self.run_id, self.execution_id, key, value)

    def load_checkpoint(self, key):
        return self.store.load_checkpoint(self.run_id, key)

    def load_previous_checkpoint(self, key):
        prior = self.request["input"].get("resumeFromRunId")
        return self.store.load_checkpoint(prior, key) if self.previous_run_dir is not None else None

    def session(self, name):
        return deepcopy(self.store.get(self.run_id)["sessions"].get(name, {}))

    def save_session(self, name, value):
        def mutate(state):
            previous = state["sessions"].get(name, {})
            merged = {**previous, **deepcopy(value)}
            state["sessions"][name] = merged
            state["threadId"], state["turnId"] = merged.get("threadId"), merged.get("turnId")
        self.store.update(self.run_id, mutate, execution_id=self.execution_id)

    def tool_activity(self, name, value):
        if not name:
            return
        def mutate(state):
            activity = state["sessions"].setdefault(name, {}).setdefault("toolActivity", [])
            activity.append(deepcopy(value))
            if len(activity) > 4000:
                del activity[:-4000]
        self.store.update(self.run_id, mutate, execution_id=self.execution_id)

    def create_client(self, scope=None):
        """Create a separately scoped model client owned by this run.

        Parallel review workers use their own Codex RPC process.  The run
        manager keeps ownership so cancellation and quiescence cover every
        process, while the primary client continues to own the single media
        broker for the run.
        """
        scope = scope or "review-" + uuid.uuid4().hex
        if not isinstance(scope, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", scope) or scope == "primary":
            raise RunnerError("INVALID_CLIENT_SCOPE", "审校客户端作用域无效", 422)
        with self.manager._lock:
            self.require_active()
            if self.control.review_cancelled:
                raise RunCancelled()
            if scope in self.control.client_scopes:
                raise RunnerError("CLIENT_SCOPE_IN_USE", "本次执行已创建该审校客户端", 409)
            context = copy(self)
            context.client_scope = scope
            client = self.manager.client_factory(context)
            self.manager.register_client(self.run_id, client)
            self.control.client_scopes.add(scope)
            return client

    def cancel_review_clients(self):
        """Stop sibling reviews after a workflow failure without cancelling saved results."""
        with self.manager._lock:
            self.control.review_cancelled = True
            clients = [client for client in self.control.snapshot_clients()
                       if client.context.client_scope != "primary"]
        quiet = True
        for client in clients:
            quiet = bool(client.cancel()) and quiet
        return quiet

    def reserve_model_call(self):
        if self.control.provider_unavailable.is_set():
            raise RunnerError("PROVIDER_UNAVAILABLE",
                              "视频读取供应方当前无可用账号，本次执行已暂停，可恢复后重试", 503)
        def mutate(state):
            if state["stopRequested"] or state["status"] != "running":
                raise RunCancelled()
            if self.control.provider_unavailable.is_set():
                raise RunnerError("PROVIDER_UNAVAILABLE",
                                  "视频读取供应方当前无可用账号，本次执行已暂停，可恢复后重试", 503)
            if state["modelCalls"] >= self.request["maxModelCalls"]:
                raise RunnerError("CALL_BUDGET_EXHAUSTED", "任务达到模型调用预算，已保存完成阶段", 422)
            state["modelCalls"] += 1
        self.store.update(self.run_id, mutate, execution_id=self.execution_id)


class Control:
    def __init__(self):
        self.cancel_event = threading.Event()
        self.client = None
        self.clients = []
        self.clients_lock = threading.RLock()
        self.thread = None
        self.reaper = None
        self.execution_id = None
        self.pending_final = None
        self.deadline = None
        self.budget_expired = False
        self.execution_lost = False
        self.cleanup_lock = threading.RLock()
        self.cleanup_error_count = 0
        self.liveness_error_count = 0
        self.cleanup_blocked = False
        self.cleanup_failure_signature = None
        self.service_interruption = False
        self.review_cancelled = False
        self.client_scopes = {"primary"}
        self.provider_unavailable = threading.Event()
        self.provider_failure = None
        self.provider_failure_lock = threading.RLock()

    def trip_provider_breaker(self, error):
        with self.provider_failure_lock:
            if self.provider_failure is None:
                self.provider_failure = {
                    "code": "PROVIDER_UNAVAILABLE",
                    "message": "视频读取供应方当前无可用账号，本次执行已暂停，可恢复后重试",
                }
            self.provider_unavailable.set()
            return deepcopy(self.provider_failure)

    def add_client(self, client):
        with self.clients_lock:
            if client not in self.clients:
                self.clients.append(client)

    def snapshot_clients(self):
        with self.clients_lock:
            return list(self.clients)


class RunManager:
    def _dense_source_quiet(self,state,*,cancel=False):
        request=self.store.request(state['runId'])
        if request.get('originalDesktopDenseAuto') is not True:return True
        from desktop_dense_auto import requests_quiet
        root=Path(os.environ.get('DENSE_AUTO_ROOT','/runner-state/dense-auto'))
        return requests_quiet(root,state.get('denseAutoSourceRequests',[]),cancel=cancel)

    def _recover_runtime_state(self,current,quiet):
        if not quiet:
            current.update(status='stopping',quiescent=False,progress='等待旧执行进程退出')
            return
        current.update(status='stopped' if current.get('stopRequested') else 'recoverable',
                       quiescent=True,process=None,processes={},
                       progress='已停止' if current.get('stopRequested') else '执行器已重启，等待接续会话')
        if not current.get('stopRequested') and current.get('runtimeFingerprint')!=self.store.runtime_identity['runtimeFingerprint']:
            current.update(status='needs_review',progress='执行器代码或技能已变化，旧检查点保留',
                           issues=[{'code':'RUNTIME_CHANGED','message':'请使用新修订运行；旧阶段不能直接恢复'}])

    def _await_interrupted_source(self,run_id, stop_requested=False):
        while not self._shutting_down:
            time.sleep(.5)
            control=self.store.get_control(run_id)
            if control['status']!='stopping':return
            state=self.store.get(run_id)
            quiet=terminate_persisted_processes(state)
            quiet=self._dense_source_quiet(state,cancel=True) and quiet
            if quiet:
                if stop_requested:
                    self.store.update(run_id,lambda current: current.update(status='stopped', stopRequested=True,
                                                                            quiescent=True, process=None, processes={},
                                                                            progress='已停止'))
                else:
                    self.store.update(run_id,lambda current:self._recover_runtime_state(current,True))
                return

    CLEANUP_ERROR_LIMIT = 3

    def __init__(self, root: Path, source_root: Path, workflow=None, client_factory=None):
        self.store, self.source_root = RunStore(root), source_root.resolve(strict=True)
        self.workflow, self.client_factory = workflow, client_factory or CodexClient
        self._lock = threading.RLock()
        self._controls = {}
        self._shutting_down = False
        self._monitor_stop = threading.Event()
        # A service restart never starts models by itself. Dead sessions need an explicit attach+resume.
        for state in self.store.all():
            if state["status"] not in TERMINAL:
                quiet = terminate_persisted_processes(state)
                quiet = self._dense_source_quiet(state,cancel=True) and quiet
                self.store.update(state['runId'],lambda current:self._recover_runtime_state(current,quiet))
                if not quiet and self.store.request(state['runId']).get('originalDesktopDenseAuto') is True:
                    threading.Thread(target=self._await_interrupted_source,args=(state['runId'],),daemon=True,
                                     name='outline-source-recovery-'+state['runId'][:8]).start()
        self._monitor = threading.Thread(target=self._monitor_liveness, daemon=True,
                                         name='outline-liveness')
        self._monitor.start()

    def _monitor_liveness(self):
        while not self._monitor_stop.wait(1):
            self._inspect_liveness()

    def _inspect_liveness(self):
        # Neither a quiet progress clock nor a renewed HTTP lease proves that
        # a workflow is alive. Only local thread identity and its fixed
        # execution deadline trigger cleanup; this never launches model work.
        with self._lock:
            controls = list(self._controls.items())
        for run_id, control in controls:
            if control.liveness_error_count >= self.CLEANUP_ERROR_LIMIT:
                continue
            try:
                alive = control.thread is not None and control.thread.is_alive()
                expired = (control.pending_final is None and control.deadline is not None
                           and time.monotonic() >= control.deadline)
                if expired:
                    control.budget_expired = True
                    control.cancel_event.set()
                if expired or not alive:
                    self._start_reaper(run_id, control)
            except Exception as error:
                control.liveness_error_count += 1
                diagnostic = {'profile': 'run-liveness-failure-v1', 'runId': run_id,
                    'executionId': control.execution_id, 'at': now(),
                    'errorType': type(error).__name__, 'attempts': control.liveness_error_count,
                    'retryLimit': self.CLEANUP_ERROR_LIMIT, 'quiescenceConfirmed': False}
                try:
                    atomic_json(self.store.directory(run_id) / 'liveness-failure.json', diagnostic)
                except Exception:
                    logging.error('Outline liveness diagnostic could not be saved [run=%s]', run_id)
                logging.error('Outline liveness check failed [run=%s type=%s attempt=%s/%s]',
                    run_id, type(error).__name__, control.liveness_error_count, self.CLEANUP_ERROR_LIMIT)

    def _start_reaper(self, run_id, control):
        with self._lock:
            if (self._shutting_down or self._controls.get(run_id) is not control
                    or control.cleanup_blocked or control.execution_id is None
                    or control.reaper is not None and control.reaper.is_alive()):
                return
            control.reaper = threading.Thread(target=self._await_quiescent,
                args=(run_id, control, control.execution_id, control.pending_final),
                daemon=True, name='outline-reap-' + run_id[:8])
            control.reaper.start()

    def create(self, body):
        with self._lock:
            if isinstance(body, dict):
                # A late create must stay deleted even after the source files
                # have been removed. RunStore.create repeats this under its lock.
                self.store.require_job_not_deleted(body.get("jobId"))
            request = normalize_request(body, self.source_root)
            if self._shutting_down:
                raise RunnerError("SHUTTING_DOWN", "执行器正在停止接收任务", 503)
            state, created = self.store.create(request)
            if created:
                self._launch(state["runId"])
            return self.store.get(state["runId"]), created

    def _launch(self, run_id):
        if run_id in self._controls:
            return
        state = self.store.get(run_id)
        if state["status"] != "queued" or state["stopRequested"]:
            return
        control = Control()
        self._controls[run_id] = control
        control.thread = threading.Thread(target=self._work, args=(run_id, control),
                                          name="outline-codex-" + run_id[:8], daemon=True)
        control.thread.start()

    def register_client(self, run_id, client):
        with self._lock:
            control = self._controls.get(run_id)
            if control is None or control.cancel_event.is_set():
                raise RunCancelled()
            control.add_client(client)

    def _work(self, run_id, control):
        execution_id = uuid.uuid4().hex
        control.execution_id = execution_id
        final = {"status": "failed", "progress": "执行未完成", "issues": [{"code": "RUN_FAILED"}]}
        try:
            def claim(state):
                if state["status"] != "queued" or state["stopRequested"] or control.cancel_event.is_set():
                    raise RunCancelled()
                state.update(status="running", executionId=execution_id, quiescent=False, progress="正在启动执行器")
            state = self.store.update(run_id, claim)
            context = WorkflowContext(self, state, control)
            require_current_original(context.request)
            if context.request.get('kind') == 'replacement' and context.request.get('replacementNativeCanonicalHybrid') is not True:
                raise RunnerError('LEGACY_REPLACEMENT_DISABLED', '新执行器禁止旧替换路由，原停止任务保持停止', 409)
            if context.request.get('replacementNativeCanonicalHybrid') is True:
                from replacement_native_workflow import ReplacementIdleClient
                client = ReplacementIdleClient(context)
            elif context.request.get('originalNativeOnePass') is True:
                from original_native_one_pass_workflow import NativeOnePassIdleClient
                client = NativeOnePassIdleClient(context)
            elif context.request.get('originalNativeAllGemini') is True:
                from original_native_video_workflow import NativeWorkflowIdleClient
                client = NativeWorkflowIdleClient(context)
            else:
                client = self.client_factory(context)
            control.client = client
            control.add_client(client)
            context.require_active()
            client.start()
            context.require_active()
            workflow = self.workflow
            if workflow is None:
                if context.request.get('nativeWorkflowProfile') in {
                        'replacement-gemini-3.8-writer-v1',
                        'replacement-gemini-4-writer-v1'}:
                    from gemini_replacement_desktop_workflow import run_gemini_replacement_desktop_workflow
                    workflow = run_gemini_replacement_desktop_workflow
                elif context.request.get('nativeWorkflowProfile') in ('original-gemini-flash-writer-v1', 'original-gemini-4-writer-v1'):
                    from gemini_desktop_workflow import run_gemini_desktop_workflow
                    workflow = run_gemini_desktop_workflow
                elif context.request.get('desktopAgentWorkflow') == 'desktop-agent-v1':
                    from desktop_agent_workflow import run_desktop_workflow
                    workflow = run_desktop_workflow
                elif context.request.get('replacementNativeCanonicalHybrid') is True:
                    from replacement_native_workflow import run_replacement_native_workflow
                    workflow = run_replacement_native_workflow
                elif context.request.get('originalNativeOnePass') is True:
                    from original_native_one_pass_workflow import run_onepass_workflow
                    workflow = run_onepass_workflow
                else:
                    from workflow import run_workflow
                    workflow = run_workflow
            result = workflow(context, client)
            if inspect.isawaitable(result):
                result = asyncio.run(result)
            context.require_active()
            allowed_results = {'completed', 'failed'} if context.request.get('replacementNativeCanonicalHybrid') is True else {'completed', 'needs_review'}
            if not isinstance(result, dict) or result.get("status") not in allowed_results:
                raise RunnerError("INVALID_WORKFLOW_RESULT", "工作流没有返回可校验的结果", 502)
            final = {key: deepcopy(result[key]) for key in ("status", "result", "receipt", "mapping", "issues", "preview")
                     if key in result}
            final["progress"] = "已完成" if final["status"] == "completed" else "替换未完成，已保留具体错误" if final['status'] == 'failed' else "稿件仍有待核问题"
        except RunCancelled:
            final = {"status": "stopped", "progress": "已停止"}
        except RunnerError as error:
            status = "recoverable" if error.code in {"RPC_EXITED", "RPC_TIMEOUT", "PROVIDER_UNAVAILABLE"} else "failed"
            if error.code in {"BUDGET_EXHAUSTED", "CALL_BUDGET_EXHAUSTED", "TURN_TIMEOUT"}:
                status = "needs_review"
            final = {"status": status,
                     "progress": error.message[:500], "issues": [{"code": error.code, "message": error.message}]}
        except BaseException as error:
            final = {"status": "failed", "progress": "执行异常，已保存完成阶段",
                     "issues": [{"code": "RUN_FAILED", "message": safe_diagnostic(f"{type(error).__name__}: {error}")}]}
        finally:
            # Preserve the actual outcome before any I/O in cleanup. A damaged
            # state file must not kill this thread and strand an apparently
            # running task without a reaper or an explicit diagnosis.
            final['progress'] = str(final.get('progress', '执行未完成'))[:500]
            control.pending_final = final
            if not self._cleanup_attempt(run_id, control, execution_id, final):
                self._start_reaper(run_id, control)

    def _cleanup_attempt(self, run_id, control, execution_id, final):
        with control.cleanup_lock:
            if self._controls.get(run_id) is not control:
                return True  # A stale reaper cannot touch a successor control.
            try:
                quiet, close_error = True, None
                if (final is None and control.thread is not None and not control.thread.is_alive()):
                    control.execution_lost = True
                    control.cancel_event.set()  # Fence surviving sibling callbacks before closing them.
                for client in control.snapshot_clients():
                    if client is not None:
                        try:
                            if control.budget_expired or control.execution_lost:
                                client.cancel()  # Several clients return no quiescence value here.
                        except BaseException as error:
                            close_error = close_error or error
                        try:
                            quiet = bool(client.close()) and quiet
                        except BaseException as error:
                            close_error = close_error or error
                if close_error is not None:
                    raise close_error
                # Deadline cleanup may close owned HTTP calls while the
                # workflow unwinds, but may never declare that live thread
                # quiescent. Its own finally is the only in-thread exception.
                if (control.thread is not threading.current_thread() and control.thread is not None
                        and control.thread.is_alive()):
                    return False
                state = self.store.get(run_id)
                if state.get('executionId') not in {None, execution_id}:
                    raise RunnerError('STALE_EXECUTION', '运行执行身份已变化')
                if state.get('process') or state.get('processes'):
                    quiet = terminate_persisted_processes(state) and quiet
                quiet = self._dense_source_quiet(state, cancel=True) and quiet
                if final is None:
                    final = {'status': 'failed', 'progress': '执行线程异常退出，已保留完成阶段',
                             'issues': [{'code': 'RUN_EXECUTION_LOST',
                                         'message': '执行线程异常退出，已保留完成阶段'}]}
                return self._finish(run_id, control, execution_id, final, quiet, state)
            except BaseException as error:
                control.cleanup_error_count += 1
                control.cleanup_blocked = control.cleanup_error_count >= self.CLEANUP_ERROR_LIMIT
                try:
                    control.cleanup_failure_signature = self.store._state_signature(
                        self.store.directory(run_id) / 'state.json')
                except OSError:
                    control.cleanup_failure_signature = None
                diagnostic = {'profile': 'run-finalization-failure-v1', 'runId': run_id,
                    'executionId': execution_id, 'at': now(), 'phase': 'finalization',
                    'errorType': type(error).__name__, 'attempts': control.cleanup_error_count,
                    'retryLimit': self.CLEANUP_ERROR_LIMIT, 'blocked': control.cleanup_blocked,
                    'quiescenceConfirmed': False}
                # This sidecar never replaces or repairs state.json. It contains
                # no provider text, credentials, completed bodies or owner token.
                try:
                    atomic_json(self.store.directory(run_id) / 'cleanup-failure.json', diagnostic)
                except BaseException:
                    logging.error('Outline cleanup diagnostic could not be saved [run=%s]', run_id)
                logging.error('Outline cleanup pending [run=%s type=%s attempt=%s/%s blocked=%s]',
                    run_id, type(error).__name__, control.cleanup_error_count,
                    self.CLEANUP_ERROR_LIMIT, control.cleanup_blocked)
                return False

    def _finish(self, run_id, control, execution_id, final, quiet, cleaned_state=None):
        with self._lock:
            if self._controls.get(run_id) is not control:
                return True
            def finish(state):
                if state.get('executionId') not in {None, execution_id}:
                    raise RunnerError('STALE_EXECUTION', '运行执行身份已变化')
                if cleaned_state is not None and (state.get('process') != cleaned_state.get('process')
                        or state.get('processes', {}) != cleaned_state.get('processes', {})):
                    raise RunnerError('PROCESS_OWNERSHIP_CHANGED', '执行进程归属在收尾期间变化')
                if not quiet:
                    state.update(status='stopping', quiescent=False, progress='等待执行进程退出')
                elif state.get('stopRequested'):
                    state.update(status='stopped', progress='已停止', quiescent=True, process=None, processes={})
                elif control.budget_expired:
                    state.update(status='needs_review', progress='任务达到时间预算，已保存完成阶段',
                        issues=[{'code': 'BUDGET_EXHAUSTED', 'message': '任务达到时间预算，已保存完成阶段'}],
                        quiescent=True, process=None, processes={})
                elif control.service_interruption:
                    state.update(status='recoverable', progress='等待接续已保存会话',
                                 quiescent=True, process=None, processes={})
                elif control.cancel_event.is_set() and not control.execution_lost:
                    state.update(status='stopped', progress='已停止', quiescent=True, process=None, processes={})
                else:
                    state.update(final, quiescent=True, process=None, processes={})
            self.store.update(run_id, finish)
            if quiet:
                self._controls.pop(run_id, None)
            return quiet

    def _await_quiescent(self, run_id, control, execution_id, final):
        # False close() remains stopping. Storage/cleanup exceptions have a
        # finite retry budget and a durable diagnostic instead of silent spin.
        while not control.cleanup_blocked:
            time.sleep(.5)
            if self._shutting_down:
                return
            final = control.pending_final if control.pending_final is not None else final
            if self._cleanup_attempt(run_id, control, execution_id, final):
                return

    def attach(self, run_id, body):
        self._check_token(body.get("workerToken"))
        with self._lock:
            state = self.store.attach_control(run_id, body)
            control = self._controls.get(run_id)
            if control is not None and (control.cleanup_blocked
                    or control.liveness_error_count >= self.CLEANUP_ERROR_LIMIT):
                raise RunnerError('RUN_FINALIZATION_BLOCKED',
                    '执行器收尾失败，已保存诊断及完成阶段，需要修复持久状态后再接续', 503)
            if body.get("response") in {"control", "progress"}:
                if body.get("resume") is True:
                    self._launch(run_id)
                return state
            # The sidecar is the owner authority for both API views. Full
            # callers additionally persist the token for legacy internal code.
            state = self.store.update(run_id, lambda value: value.update(workerToken=body["workerToken"]))
            if state["status"] == "queued":
                self._launch(run_id)
            return self.store.get(run_id)

    @staticmethod
    def _check_token(token):
        if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", token):
            raise RunnerError("INVALID_OWNER", "workerToken 无效", 422)

    def stop(self, run_id, body):
        self._check_token(body.get("workerToken"))
        with self._lock:
            if body.get("response") in {"control", "progress"}:
                identity = self.store.get_control(run_id)
                state = self.store.stop_by_input({**identity, "workerToken": body["workerToken"]}, control=True)
                self._signal_stop(run_id, state)
                return state
            def stop_state(state):
                if state["status"] not in TERMINAL:
                    state.update(status="stopping", stopRequested=True, progress="正在停止")
            state = self.store.update(run_id, stop_state, token=body["workerToken"])
            self._signal_stop(run_id, state)
            return self.store.get(run_id)

    def stop_by_input(self, body):
        self.validate_identity(body)
        self._check_token(body.get("workerToken"))
        with self._lock:
            # The stop path only needs the bounded control projection. The
            # normal quiescence reaper finalizes the full persisted state.
            state = self.store.stop_by_input(body, control=True)
            self._signal_stop(state["runId"], state)
            return state

    def delete(self, run_id):
        with self._lock:
            if run_id in self._controls:
                raise RunnerError("RUN_NOT_QUIESCENT", "运行仍在执行，不能删除", 409)
            return self.store.delete(run_id)

    def delete_job(self, job_id):
        self.store.validate_job_id(job_id)
        with self._lock, self.store.locked():
            for run_id in self._controls:
                if self.store.get(run_id)["jobId"] == job_id:
                    raise RunnerError("RUN_NOT_QUIESCENT", "任务仍在执行，不能删除", 409)
            return self.store.delete_job(job_id)

    @staticmethod
    def validate_identity(body):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", str(body.get("jobId", ""))) or (
                type(body.get("revision")) is not int or body["revision"] < 0) or (
                not re.fullmatch(r"[a-f0-9]{64}", str(body.get("inputFingerprint", "")))):
            raise RunnerError("INVALID_IDENTITY", "任务幂等身份无效", 422)

    def _signal_stop(self, run_id, state):
        if state["status"] in TERMINAL:
            if 'processes' not in state:
                state = ({**state, 'processes': state.get('_processes', {}),
                    'process': state.get('_process')} if '_processes' in state else self.store.get(run_id))
            if state.get('process') or state.get('processes'):
                quiet = terminate_persisted_processes(state) and self._dense_source_quiet(state, cancel=True)
                def reap_terminal(value):
                    if value.get('status') not in TERMINAL or value.get('executionId') != state.get('executionId'):
                        return
                    if (value.get('process') != state.get('process')
                            or value.get('processes', {}) != state.get('processes', {})):
                        value['quiescent'] = False
                        return  # A concurrent live callback must retain its newly owned process.
                    value['quiescent'] = quiet
                    if quiet:
                        value.update(process=None, processes={})
                self.store.update(run_id, reap_terminal)
            return
        control = self._controls.get(run_id)
        if control:
            control.cancel_event.set()
            if control.thread is not None and not control.thread.is_alive():
                # Only a changed, readable, identically bound full state may
                # unblock exhausted cleanup after a deliberate repair. Repeated
                # stop calls against unchanged damaged storage never reset it.
                if control.cleanup_blocked:
                    try:
                        signature = self.store._state_signature(self.store.directory(run_id) / 'state.json')
                        if signature != control.cleanup_failure_signature:
                            repaired = self.store.get(run_id)
                            if repaired.get('executionId') == control.execution_id and repaired.get('stopRequested'):
                                control.cleanup_blocked = False
                                control.cleanup_error_count = 0
                    except (OSError, ValueError, RunnerError):
                        pass
                self._start_reaper(run_id, control)
            clients = control.snapshot_clients()
            if clients:
                def cancel_all():
                    for client in clients:
                        try:
                            client.cancel()
                        except BaseException:
                            pass
                threading.Thread(target=cancel_all, daemon=True, name="outline-cancel").start()
        else:
            # A control projection omits process identities. A restarted
            # runner only reads the full state when reaping is needed.
            if "processes" not in state:
                if "_processes" in state:
                    state = {**state, "processes": state.get("_processes", {}),
                             "process": state.get("_process")}
                else:
                    state = self.store.get(run_id)
            if ("denseAutoSourceRequests" not in state
                    and self.store.request(run_id).get("originalDesktopDenseAuto") is True):
                state = self.store.get(run_id)
            if terminate_persisted_processes(state) and self._dense_source_quiet(state,cancel=True):
                self.store.update(run_id, lambda value: value.update(status="stopped", stopRequested=True,
                                                                      quiescent=True, process=None, processes={}, progress="已停止"))
            else:
                threading.Thread(target=self._await_interrupted_source, args=(run_id, True), daemon=True,
                                 name="outline-stop-reap-" + run_id[:8]).start()

    def shutdown(self):
        # Graceful service shutdown is a recoverable interruption, not a user-requested stop.
        with self._lock:
            self._shutting_down = True
            self._monitor_stop.set()
            controls = list(self._controls.items())
        for run_id, control in controls:
            control.service_interruption = True
            control.cancel_event.set()
            for client in control.snapshot_clients():
                client.cancel()
            control.thread.join(timeout=10)
            if control.reaper:
                control.reaper.join(timeout=2)


def make_server(manager: RunManager, token: str, address=("127.0.0.1", 8093)):
    if not token or "\n" in token:
        raise ValueError("Runner authentication token must be configured")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _format, *args):
            pass

        def respond(self, status, value):
            body = json.dumps(value, ensure_ascii=False).encode()
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                # A client timeout while stopping is not an internal runner
                # failure; the socket is already closed.
                return False
            return True

        def do_GET(self):
            self.dispatch(False)

        def do_POST(self):
            self.dispatch(True)

        def do_DELETE(self):
            self.dispatch(False, delete=True)

        def dispatch(self, post, delete=False):
            if not hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + token):
                self.respond(401, {"error": {"code": "UNAUTHORIZED", "message": "需要执行器授权"}})
                return
            try:
                target = urlsplit(self.path)
                body = {}
                if post:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= 16_000_000:
                        raise RunnerError("INVALID_BODY", "请求大小无效", 413)
                    body = json.loads(self.rfile.read(length))
                    if not isinstance(body, dict):
                        raise RunnerError("INVALID_BODY", "请求必须是 JSON 对象", 422)
                if target.path == "/health" and not post:
                    self.respond(200, {"status": "ok"})
                    return
                if target.path == "/v1/runs" and post:
                    state, created = manager.create(body)
                    self.respond(201 if created else 200, manager.store.public(state))
                    return
                if target.path == "/v1/runs/stop-by-input" and post:
                    response = body.get("response", "full")
                    if response not in {"full", "control", "progress"}:
                        raise RunnerError("INVALID_RESPONSE", "response 必须是 full、control 或 progress", 422)
                    state = manager.stop_by_input(body)
                    if response == "full":
                        state = manager.store.get(state["runId"])
                    value = (manager.store.get_progress(state["runId"]) if response == "progress" else
                             manager.store.control_response(state) if response == "control" else manager.store.public(state))
                    self.respond(202, value)
                    return
                if target.path == "/v1/runs/by-input" and not post:
                    query = parse_qs(target.query, strict_parsing=True)
                    identity = {"jobId": query["jobId"][0], "revision": int(query["revision"][0]),
                                "inputFingerprint": query["inputFingerprint"][0]}
                    manager.validate_identity(identity)
                    view = query.get("view", ["full"])[0]
                    if view not in {"full", "control", "progress"}:
                        raise RunnerError("INVALID_VIEW", "view 必须是 full、control 或 progress", 422)
                    if view == "progress":
                        run_id = digest([identity["jobId"], identity["revision"], identity["inputFingerprint"]])[:32]
                        value = manager.store.get_progress(run_id)
                    else:
                        state = manager.store.by_input(identity, control=view == "control")
                        value = manager.store.control_response(state) if view == "control" else manager.store.public(state)
                    self.respond(200, value)
                    return
                job = re.fullmatch(r"/v1/jobs/([A-Za-z0-9_-]{1,64})", target.path)
                if delete and job:
                    self.respond(200, manager.delete_job(job.group(1)))
                    return
                match = re.fullmatch(r"/v1/runs/([a-f0-9]{32})(?:/(attach|stop|delete))?", target.path)
                if match:
                    run_id, action = match.groups()
                    requested_view = "full"
                    if post and body.get("response", "full") not in {"full", "control", "progress"}:
                        raise RunnerError("INVALID_RESPONSE", "response 必须是 full、control 或 progress", 422)
                    if delete and action == "delete":
                        self.respond(200, manager.delete(run_id))
                        return
                    if not post and action is None:
                        view = parse_qs(target.query, strict_parsing=True).get("view", ["full"])[0]
                        if view not in {"full", "control", "progress"}:
                            raise RunnerError("INVALID_VIEW", "view 必须是 full、control 或 progress", 422)
                        requested_view = view
                        state = (manager.store.get_progress(run_id) if view == "progress" else
                                 manager.store.get(run_id, control=view == "control"))
                        if view == "control":
                            state = manager.store.control_response(state)
                    elif post and action == "attach":
                        state = manager.attach(run_id, body)
                    elif post and action == "stop":
                        state = manager.stop(run_id, body)
                    else:
                        raise RunnerError("NOT_FOUND", "接口不存在", 404)
                    response = body.get("response", "full") if post else requested_view
                    if response not in {"full", "control", "progress"}:
                        raise RunnerError("INVALID_RESPONSE", "response 必须是 full、control 或 progress", 422)
                    if response == "progress":
                        value = manager.store.get_progress(run_id)
                    elif response == "control":
                        value = manager.store.control_response(manager.store.get_control(run_id))
                    else:
                        # GET owns a fresh decoded snapshot until response serialization.
                        value = manager.store.public(state, copy_content=post or delete)
                    self.respond(202 if action == "stop" else 200, value)
                    return
                raise RunnerError("NOT_FOUND", "接口不存在", 404)
            except RunnerError as error:
                self.respond(error.http_status, {"error": {"code": error.code, "message": error.message}})
            except (ValueError, KeyError, TypeError):
                self.respond(422, {"error": {"code": "INVALID_REQUEST", "message": "请求格式不正确"}})
            except Exception:
                self.respond(500, {"error": {"code": "INTERNAL_ERROR", "message": "执行器内部错误"}})

    return ThreadingHTTPServer(address, Handler)


def main():
    token_file = os.environ["RUNNER_AUTH_TOKEN_FILE"]
    token = Path(token_file).read_text().strip()
    manager = RunManager(Path(os.environ.get("RUN_ROOT", "/runner-state/runs")),
                         Path(os.environ.get("SOURCE_ROOT", "/source")))
    server = make_server(manager, token, (os.environ.get("RUNNER_HOST", "0.0.0.0"),
                                          int(os.environ.get("RUNNER_PORT", "8093"))))
    def stop(_signum, _frame):
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        manager.shutdown()


if __name__ == "__main__":
    main()
