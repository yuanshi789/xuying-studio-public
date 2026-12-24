"""Codex app-server stdio client. Notifications never become per-token database writes."""
from __future__ import annotations

from concurrent.futures import Future, TimeoutError as FutureTimeout
from copy import deepcopy
from datetime import datetime
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import queue
import re
import signal
import subprocess
import threading
import time
import uuid

from run_store import MAX_STAGE_TIMEOUT_SECONDS, RunCancelled, RunnerError, digest, now, safe_diagnostic


def original_mcp_image_metadata(item):
    """Public tool-result delivery metadata only; never persist PNG/base64 text."""
    if item.get('server') != 'outline_images' or item.get('tool') != 'inspect':
        return {}
    result = item.get('result')
    content = result.get('content', []) if isinstance(result, dict) else []
    if not isinstance(content, list):
        return {}
    receipts = []
    for index, block in enumerate(content[:-1]):
        if not isinstance(block, dict) or block.get('type') != 'text':
            continue
        text = block.get('text')
        picture = content[index + 1]
        if (not isinstance(text, str) or len(text) > 65536 or not isinstance(picture, dict)
                or picture.get('type') != 'image' or picture.get('mimeType') != 'image/png'):
            continue
        data = picture.get('data')
        if not isinstance(data, str) or len(data) > 8 * 1024 * 1024:
            continue
        try:
            receipt = json.loads(text)
            source = receipt['source']
            raw = base64.b64decode(data, validate=True)
            png_sha = hashlib.sha256(raw).hexdigest()
            if (not isinstance(source, dict) or type(receipt.get('imageIndex')) is not int
                    or not 1 <= receipt['imageIndex'] <= 4 or type(source.get('episode')) is not int
                    or png_sha != source.get('sha256') or len(raw) != receipt.get('imageBytes')):
                continue
            row = {key: deepcopy(source[key]) for key in ('episode', 'path', 'sha256', 'videoSha256', 'view', 'timeSeconds') if key in source}
            row.update(imageIndex=receipt['imageIndex'], imageBytes=len(raw), returnedPNGMatchesReceipt=True)
            receipts.append(row)
        except (ValueError, TypeError, KeyError):
            continue
    return {'returnedImageCount': sum(isinstance(block, dict) and block.get('type') == 'image' for block in content),
            'imageDeliveryReceipts': receipts[:4], 'factualAccuracyVerified': False}


def cli_reasoning_effort(model: str, requested_effort: str) -> str:
    # Codex 0.153.4 silently sends medium for Sol's unsupported "ultra"
    # spelling. Keep the business preference; use the advertised top effort
    # only at the CLI boundary. Other models and selected efforts stay exact.
    return "max" if model == "gpt-6.1-sol" and requested_effort == "ultra" else requested_effort


def process_identity(pid: int):
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1].split()
        if fields[0] == "Z":
            return None
        return {"pid": pid, "startTime": fields[19], "parentPid": int(fields[1])}
    except (OSError, ValueError, IndexError):
        return None


def descendants(pid: int) -> list[dict]:
    if not Path("/proc").exists():
        return []
    processes = [value for path in Path("/proc").iterdir() if path.name.isdigit()
                 if (value := process_identity(int(path.name))) is not None]
    family = {pid}
    while True:
        expanded = family | {value["pid"] for value in processes if value["parentPid"] in family}
        if expanded == family:
            return [value for value in processes if value["pid"] in family]
        family = expanded


def still_alive(identity: dict) -> bool:
    current = process_identity(identity["pid"])
    return current is not None and current["startTime"] == identity["startTime"]


def terminate_persisted_process(record: dict | None) -> bool:
    if not record:
        return True
    members = record.get("members", [])
    root = record.get("identity")
    if root and still_alive(root):
        members = members + descendants(root["pid"])
    for signum in (signal.SIGTERM, signal.SIGKILL):
        if root and still_alive(root):
            try:
                if os.getpgid(root["pid"]) == root["pid"]:
                    os.killpg(root["pid"], signum)
            except ProcessLookupError:
                pass
        for member in members:
            if still_alive(member):
                try:
                    os.kill(member["pid"], signum)
                except ProcessLookupError:
                    pass
        until = time.monotonic() + 1
        while time.monotonic() < until and any(still_alive(member) for member in members):
            time.sleep(0.03)
    return not any(still_alive(member) for member in members)


def terminate_persisted_processes(state: dict) -> bool:
    """Reap every client after a crash, including pre-scope runner state."""
    records = list(state.get("processes", {}).values())
    if state.get("process"):
        records.append(state["process"])
    quiet = True
    for record in records:
        quiet = terminate_persisted_process(record) and quiet
    return quiet


class JsonRpcProcess:
    def __init__(self, command, cwd: Path, env: dict, require_active, notify, process_changed):
        self.command, self.cwd, self.env = command, cwd, env
        self.require_active, self.notify, self.process_changed = require_active, notify, process_changed
        self.process = None
        self._pending = {}
        self._lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._close_lock = threading.Lock()
        self._reader_thread = None
        self._stderr_thread = None
        self._sequence = 0
        self._closed = False
        self._members = {}
        self._diagnostic_secrets = [value for key, value in env.items() if "TOKEN" in key or "KEY" in key]
        self.diagnostics = []

    def diagnostic(self, value):
        clean = safe_diagnostic(value, self._diagnostic_secrets)
        with self._lock:
            self.diagnostics.append(clean)
            del self.diagnostics[:-20]
        return clean

    def start(self):
        with self._lock:
            self.require_active()
            if self._closed:
                raise RunCancelled()
            self.process = subprocess.Popen(self.command, cwd=self.cwd, env=self.env, stdin=subprocess.PIPE,
                                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                            encoding="utf-8", bufsize=1, start_new_session=True)
            self.remember_processes()
            self._reader_thread = threading.Thread(target=self._read, daemon=True, name="codex-rpc-reader")
            self._stderr_thread = threading.Thread(target=self._discard_stderr, daemon=True, name="codex-rpc-stderr")
            self._reader_thread.start()
            self._stderr_thread.start()
        self.require_active()
        self.request("initialize", {"clientInfo": {"name": "outline-runner", "version": "1"},
                                    "capabilities": {"experimentalApi": True}}, timeout=30)
        self.send({"method": "initialized", "params": {}})

    def remember_processes(self):
        with self._lock:
            if self.process is None:
                return
            for member in descendants(self.process.pid):
                self._members[(member["pid"], member["startTime"])] = member
            identity = process_identity(self.process.pid)
            self.process_changed({"pid": self.process.pid, "identity": identity,
                                  "members": list(self._members.values())})

    def send(self, message):
        with self._write_lock:
            if self.process is None or self.process.poll() is not None:
                raise RunnerError("RPC_EXITED", "Codex 执行进程已退出", 502)
            try:
                self.process.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
                self.process.stdin.flush()
            except (BrokenPipeError, OSError):
                raise RunnerError("RPC_EXITED", "Codex 执行进程连接已断开", 502) from None

    def request(self, method, params, timeout=30, interruptible=True):
        if interruptible:
            self.require_active()
        with self._lock:
            self._sequence += 1
            identifier = self._sequence
            future = Future()
            self._pending[identifier] = future
        try:
            self.send({"id": identifier, "method": method, "params": params})
            deadline = time.monotonic() + timeout
            while True:
                if interruptible:
                    self.require_active()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RunnerError("RPC_TIMEOUT", "Codex 执行器响应超时", 504)
                try:
                    return future.result(timeout=min(0.1, remaining))
                except FutureTimeout:
                    continue
        finally:
            with self._lock:
                self._pending.pop(identifier, None)

    def _read(self):
        try:
            for line in self.process.stdout:
                if len(line) > 16_000_000:
                    raise ValueError("oversized frame")
                message = json.loads(line)
                if "id" in message and "method" not in message:
                    with self._lock:
                        future = self._pending.get(message["id"])
                        if future and not future.done():
                            if "error" in message:
                                error = message["error"] if isinstance(message["error"], dict) else {"message": message["error"]}
                                detail = self.diagnostic({"code": error.get("code"), "message": error.get("message")})
                                future.set_exception(RunnerError("RPC_REJECTED", "Codex 拒绝执行请求：" + detail, 502))
                            else:
                                future.set_result(message.get("result", {}))
                elif "id" in message:
                    self.send({"id": message["id"], "error": {"code": -32601,
                               "message": "Interactive requests are unavailable in this workflow"}})
                else:
                    self.notify(message)
        except (OSError, ValueError, RunnerError, RunCancelled) as error:
            self.diagnostic(f"{type(error).__name__}: {error}")
        finally:
            with self._lock:
                for future in self._pending.values():
                    if not future.done():
                        future.set_exception(RunnerError("RPC_EXITED", "Codex 执行进程连接已断开", 502))

    def _discard_stderr(self):
        # Keep bounded redacted errors in memory; never persist raw provider stderr.
        for line in self.process.stderr:
            self.diagnostic(line.rstrip())

    def close(self) -> bool:
        with self._close_lock:
            return self._close()

    def is_quiescent(self) -> bool:
        """A replacement RPC must never overlap surviving readers or tools."""
        process = self.process
        if process is not None and process.poll() is None:
            return False
        if any(reader and reader.is_alive() for reader in (self._reader_thread, self._stderr_thread)):
            return False
        if Path("/proc").exists():
            return not any(still_alive(member) for member in list(self._members.values()))
        if process is not None:
            # On macOS, tools share the dedicated app-server process group.
            try:
                os.killpg(process.pid, 0)
            except ProcessLookupError:
                return True
            except PermissionError:
                return False
            return False
        return True

    def _close(self) -> bool:
        with self._lock:
            self._closed = True
            process = self.process
            if process is None:
                return True
            self.remember_processes()
            record = {"identity": process_identity(process.pid), "members": list(self._members.values())}
        if Path("/proc").exists():
            quiet = terminate_persisted_process(record)
        else:
            # Local tests on macOS still terminate the app-server's dedicated process group.
            quiet = False
            for signum in (signal.SIGTERM, signal.SIGKILL):
                # Reap a process that exited during failed initialization
                # before signalling its former group (macOS can report EPERM
                # while the exited group leader is still a zombie).
                process.poll()
                try:
                    os.killpg(process.pid, signum)
                except ProcessLookupError:
                    pass
                except PermissionError:
                    # A leader can exit between poll() and killpg(). Reap it
                    # below, then prove the entire group is gone. EPERM by
                    # itself never permits a replacement process to start.
                    quiet = False
                if process.poll() is None:
                    try:
                        process.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        quiet = False
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            return False
        for reader in (self._reader_thread, self._stderr_thread):
            if reader and reader is not threading.current_thread():
                reader.join(timeout=1)
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream is not None and not stream.closed:
                stream.close()
        if not Path("/proc").exists():
            quiet = self.is_quiescent()
        return quiet


class CodexClient:
    def __init__(self, context, command=None, environment=None):
        self.context = context
        self.request = context.request
        self.cli_effort = cli_reasoning_effort(self.request["model"], self.request["effort"])
        self.scope = getattr(context, "client_scope", "primary")
        if not isinstance(self.scope, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", self.scope):
            raise RunnerError("INVALID_CLIENT_SCOPE", "执行客户端作用域无效", 422)
        self.last_frame_usage = 0
        self._owns_media_broker = False
        self._session = None
        self._active_turn = None
        self._active_thread = None
        self._notifications = queue.Queue()
        self._turn_lock = threading.Lock()
        self._ask_lock = threading.Lock()
        self._lifecycle_lock = threading.RLock()
        self._shutdown_requested = threading.Event()
        self._restarted_timeout = None
        self._loaded_threads = set()
        self._thread_sessions = {}
        self._last_remembered = 0.0
        self._broker_stop = threading.Event()
        self._broker_thread = None
        self._broker_error = None
        env = dict(environment if environment is not None else self._environment())
        env["OUTLINE_MEDIA_SCOPE"] = self.scope
        self.rpc = JsonRpcProcess(command or [os.environ.get("CODEX_BIN", "codex"), "app-server"],
                                  context.run_dir, env, self._require_active, self._notify,
                                  lambda value: context.persist(process={**value, "scope": self.scope}))

    def _require_active(self):
        if self._shutdown_requested.is_set():
            raise RunCancelled()
        self.context.require_active()

    def _environment(self):
        token_path = os.environ.get("GATEWAY_AUTH_TOKEN_FILE")
        gateway = os.environ.get("CODEX_GATEWAY_URL", "")
        if not token_path or not gateway.startswith("http://"):
            raise RunnerError("MISSING_GATEWAY", "尚未配置内部模型网关", 503)
        token = Path(token_path).read_text().strip()
        if not token or "\n" in token:
            raise RunnerError("INVALID_GATEWAY", "内部模型网关授权配置无效", 503)
        route = "extract" if self.request["kind"] == "original" else "replace"
        codex_home = (self.context.run_dir / ".codex-home" if self.scope == "primary" else
                      self.context.run_dir / ".codex-homes" / self.scope)
        codex_home.mkdir(mode=0o700, parents=True, exist_ok=True)
        base = gateway.rstrip("/") + "/" + route + "/v1"
        config = (f'model = {json.dumps(self.request["model"])}\n'
                  f'model_reasoning_effort = {json.dumps(self.cli_effort)}\n'
                  'model_provider = "outline_gateway"\n'
                  'approval_policy = "never"\nsandbox_mode = "danger-full-access"\n'
                  '[features]\nenable_request_compression = false\nmulti_agent = false\n'
                  '[model_providers.outline_gateway]\nname = "Outline gateway"\n'
                  f'base_url = {json.dumps(base)}\nwire_api = "responses"\nenv_key = "OUTLINE_CODEX_GATEWAY_TOKEN"\n'
                  '[shell_environment_policy]\ninherit = "none"\n'
                  '[shell_environment_policy.set]\nPATH = "/usr/local/bin:/usr/bin:/bin"\nLANG = "C.UTF-8"\n'
                  f'OUTLINE_MEDIA_SCOPE = {json.dumps(self.scope)}\n')
        (codex_home / "config.toml").write_text(config)
        os.chmod(codex_home / "config.toml", 0o600)
        # Deliberately do not inherit the service's environment, auth tokens or personal Codex home.
        return {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "LANG": "C.UTF-8",
                "CODEX_HOME": str(codex_home), "OUTLINE_CODEX_GATEWAY_TOKEN": token}

    def enable_desktop_image_tool(self, context_path):
        """Original author only; MCP stays inside the owned app-server process tree."""
        with self._lifecycle_lock:
            self._require_active()
            if (self.rpc.process is not None or self.request.get('kind') != 'original'
                    or not self.scope.startswith('desktop-')):
                raise RunnerError('INVALID_IMAGE_TOOL_SCOPE', '原图工具须在原文作者启动前注册', 422)
            path = Path(context_path)
            if not path.is_absolute() or path.is_symlink() or not path.is_file():
                raise RunnerError('INVALID_IMAGE_TOOL_CONTEXT', '原图工具上下文不存在', 422)
            if not path.resolve().is_relative_to(self.context.run_dir.resolve()):
                raise RunnerError('INVALID_IMAGE_TOOL_CONTEXT', '原图工具上下文不属于本任务', 422)
            config = Path(self.rpc.env['CODEX_HOME']) / 'config.toml'
            section = '[mcp_servers.outline_images]'
            previous = config.read_text()
            if section in previous:
                raise RunnerError('IMAGE_TOOL_ALREADY_CONFIGURED', '原图工具已注册', 422)
            script = Path(__file__).parent / 'desktop_image_tool.py'
            # Media helpers need only local files; do not inherit the gateway
            # token from their owning app-server process.
            command_args = ['-i', 'PATH=/usr/local/bin:/usr/bin:/bin', 'LANG=C.UTF-8',
                            'python3', str(script), '--context', str(path)]
            config.write_text(previous + '\n' + section + '\ncommand = "/usr/bin/env"\n'
                + 'args = ' + json.dumps(command_args) + '\n'
                + 'enabled_tools = ["inspect"]\nrequired = true\nstartup_timeout_sec = 20\ntool_timeout_sec = 120\n')
            os.chmod(config, 0o600)

    def start(self, *, start_media_broker=True):
        with self._lifecycle_lock:
            self._require_active()
            self.rpc.start()
            self._require_active()
            self._owns_media_broker = self.request["kind"] == "original" and start_media_broker and self.scope == "primary"
            if self._owns_media_broker:
                self._broker_thread = threading.Thread(target=self._service_tools, name="outline-media-broker", daemon=True)
                self._broker_thread.start()

    def restart_after_timeout(self, session: str):
        """Reopen one timed-out session only after its execution is fully stopped.

        The caller owns the bounded recovery policy. Persisted threads, results,
        model-call counts and timing history are deliberately left untouched.
        """
        if not self._ask_lock.acquire(blocking=False):
            raise RunnerError("RPC_BUSY", "模型仍在执行，不能同时重启", 409)
        try:
            with self._lifecycle_lock:
                self._require_active()
                if self._active_turn is not None or self._active_thread is not None:
                    raise RunnerError("RPC_BUSY", "模型仍在执行，不能同时重启", 409)
                saved = self.context.session(session)
                timeout_id = (session, saved.get("attemptId"), saved.get("turnId"), saved.get("startedAt"))
                if (session != self._session or saved.get("status") != "failed"
                        or saved.get("errorCode") != "TURN_TIMEOUT" or not saved.get("threadId")
                        or timeout_id == self._restarted_timeout):
                    raise RunnerError("INVALID_RESTART", "只能接续尚未恢复的本次超时会话", 409)
                old_rpc = self.rpc
                if not self._stop_execution(interrupt=False) or not old_rpc.is_quiescent():
                    raise RunnerError("RPC_NOT_QUIESCENT", "旧执行进程或媒体工具尚未全部退出，不能重启", 409)
                if self._broker_thread and self._broker_thread.is_alive():
                    raise RunnerError("RPC_NOT_QUIESCENT", "旧媒体工具尚未退出，不能重启", 409)
                if self._broker_error is not None:
                    # In particular, a tool cleanup error can outlive its
                    # broker thread. Do not assume that thread exit proves
                    # the failed native subprocess was successfully reaped.
                    raise RunnerError("RPC_NOT_QUIESCENT", "媒体工具退出状态不可确认，不能重启", 409)
                self._require_active()
                replacement = JsonRpcProcess(list(old_rpc.command), old_rpc.cwd, dict(old_rpc.env),
                                             self._require_active, self._notify,
                                             lambda value: self.context.persist(process={**value, "scope": self.scope}))
                # No old producer remains alive, so stale notifications cannot
                # leak into the resumed model turn. Threads load via resume.
                self._notifications = queue.Queue()
                self._loaded_threads.clear()
                self._thread_sessions.clear()
                self._last_remembered = 0.0
                self._broker_stop = threading.Event()
                self._broker_thread = None
                self._broker_error = None
                self.rpc = replacement
                self._restarted_timeout = timeout_id
                try:
                    self.start(start_media_broker=self._owns_media_broker)
                    self._require_active()
                except BaseException:
                    self._stop_execution(interrupt=False)
                    raise
        finally:
            self._ask_lock.release()

    def _service_tools(self):
        def active():
            if self._broker_stop.is_set():
                raise RunCancelled()
            self._require_active()
        try:
            from media_tools import service_transcription_requests, trusted_manifest
            manifest = None
            while not self._broker_stop.wait(0.2):
                active()
                manifest_path = self.context.run_dir / "media-context.json"
                if manifest_path.is_file():
                    if manifest is None:
                        manifest = trusted_manifest(json.loads(manifest_path.read_text()), self.request,
                                                    self.context.source_root, self.context.run_dir)
                    service_transcription_requests(manifest, active)
        except RunCancelled:
            return
        except Exception as error:
            self._broker_error = RunnerError("MEDIA_BROKER_FAILED", "媒体工具失败：" + self.rpc.diagnostic(error), 502)

    def _stop_broker(self):
        self._broker_stop.set()
        if self._broker_thread and threading.current_thread() is not self._broker_thread:
            self._broker_thread.join(timeout=7)
            return not self._broker_thread.is_alive()
        return True

    def _notify(self, message):
        method = message.get("method")
        params = message.get("params", {})
        if method in {"item/started", "item/completed"}:
            item = params.get("item", {})
            if item.get("type") in {"commandExecution", "mcpToolCall", "dynamicToolCall", "fileChange", "webSearch", "imageView"}:
                activity = {"itemId": item.get("id"), "type": item["type"], "threadId": params.get("threadId"),
                            "turnId": params.get("turnId"), "status": "completed" if method.endswith("completed") else "started", "at": now()}
                for key in ("command", "cwd", "tool", "server", "path", "imagePath"):
                    if key in item:
                        activity[key] = self.rpc.diagnostic(item[key])
                if "exitCode" in item:
                    activity["exitCode"] = item["exitCode"]
                if item.get('type') == 'mcpToolCall' and method == 'item/completed':
                    activity['toolStatus'] = item.get('status')
                    activity.update(original_mcp_image_metadata(item))
                session = self._thread_sessions.get(params.get("threadId"), self._session)
                if (item.get("type") == "imageView" and method == "item/completed"
                        and self.request.get("originalDesktopPromptCompact") is True
                        and self.scope == "primary" and session == self._source_batch_author()):
                    from author_png_preload import observe_completed_png
                    observe_completed_png(self.context, item, activity)
                if (item.get('type') == 'imageView' and method == 'item/completed'
                        and self.request.get('originalDomainReviewParallel') is True
                        and self.scope.startswith('domain-')):
                    from domain_review import observe_completed_image
                    observe_completed_image(self.context, item, activity)
                self.context.tool_activity(session, activity)
        if method == "error":
            detail = params.get("error", params)
            self.context.save_session(self._thread_sessions.get(params.get("threadId"), self._session) or "default",
                                      {"lastError": self.rpc.diagnostic(detail)})
        if method in {"turn/started", "turn/completed", "item/completed", "error"}:
            self._notifications.put(message)

    def ask(self, prompt: str, images=None, output_schema=None, session="default", timeout_seconds=None, frame_limit=4):
        # Protect the budget marker as well as the RPC turn. The inner RPC
        # lock alone begins too late to prevent a second caller resetting it.
        with self._turn_lock:
            self._require_active()
            return self._ask_with_budget(prompt, images, output_schema, session, timeout_seconds, frame_limit)

    def _source_batch_author(self):
        """Select exactly one author from the frozen request, never a session alias."""
        flags = ("originalFactDecisions", "originalJointAuthor", "originalLeanAuthorBody",
                 "originalDesktopOCR", "originalDesktopDenseAuto", "originalNativeFramePresentation",
                 "originalSubtitleStripNavigation")
        if any(name in self.request and type(self.request[name]) is not bool for name in flags):
            return None
        if self.request.get("originalDesktopDenseAuto", False):
            if (self.request.get("originalFactDecisions") is not True
                    or self.request.get("originalLeanAuthorBody") is not True
                    or any(self.request.get(name) is not False for name in (
                        "originalJointAuthor", "originalDesktopOCR", "originalNativeFramePresentation",
                        "originalSubtitleStripNavigation"))):
                return None
            return "original-desktop-dense-auto-author"
        if (self.request.get("originalJointAuthor", False)
                or self.request.get("originalFactDecisions") is False):
            return None
        lean = self.request.get("originalLeanAuthorBody", False)
        desktop = self.request.get("originalDesktopOCR", False)
        if desktop:
            if (not lean or self.request.get("originalFactDecisions") is not True
                    or self.request.get("originalNativeFramePresentation", False)
                    or self.request.get("originalSubtitleStripNavigation", False)):
                return None
            return "original-desktop-ocr-author"
        if lean:
            return "original-lean-author" if self.request.get("originalFactDecisions") is True else None
        # Legacy original decisions requests predate an explicit FactDecisions
        # field; retain their original admission, while rejecting explicit false.
        return "original-decisions-author-continuous"

    def begin_source_batch(self, session: str, binding: str) -> bool:
        """Give a new original batch a physical thread, retaining logical history.

        Same-batch retries and process recovery keep their thread and request
        identity. Only a completed prior turn (including terminal malformed
        output) may be archived. No RPC restart, broker shutdown, media budget
        reset or additional model request occurs here.
        """
        if (self.request.get("kind") != "original" or self.scope != "primary"
                or not isinstance(session, str) or session != self._source_batch_author()
                or not isinstance(binding, str) or not re.fullmatch(r"[0-9a-f]{64}", binding)):
            raise RunnerError("INVALID_SOURCE_BATCH", "只能为原文主作者绑定有效来源批次", 422)
        if not self._turn_lock.acquire(blocking=False):
            raise RunnerError("RPC_BUSY", "模型仍在执行，不能切换来源批次", 409)
        try:
            with self._lifecycle_lock:
                self._require_active()
                if self._active_turn is not None or self._active_thread is not None:
                    raise RunnerError("RPC_BUSY", "模型仍在执行，不能切换来源批次", 409)
                saved = self.context.session(session)
                if saved.get("clientScope", "primary") != self.scope:
                    raise RunnerError("INVALID_SOURCE_BATCH", "来源作者作用域不一致，不能切换批次", 409)
                if saved.get("sourceBatchBinding") == binding:
                    return False
                if (saved.get("sourceBatchBinding") is not None
                        and not re.fullmatch(r"[0-9a-f]{64}", str(saved["sourceBatchBinding"]))):
                    raise RunnerError("INVALID_SOURCE_BATCH", "已保存来源批次绑定无效，不能切换", 409)
                history = deepcopy(saved.get("sourceBatchHistory", []))
                if (not isinstance(history, list) or any(not isinstance(row, dict) for row in history)
                        or any(row.get("binding") == binding for row in history)):
                    raise RunnerError("INVALID_SOURCE_BATCH", "不能重置已经归档或无效的来源批次", 409)
                has_prior = bool(saved.get("threadId") or saved.get("startedAt") or saved.get("attemptId")
                                 or saved.get("requestHash") or saved.get("status") not in {None, "batch_ready"})
                if saved.get("sourceBatchBinding") and not has_prior:
                    raise RunnerError("SOURCE_BATCH_UNRESOLVED", "前一来源批次尚未完成执行，不能切换", 409)
                if has_prior:
                    terminal = (saved.get("status") == "completed"
                                or (saved.get("status") == "failed" and saved.get("errorCode") == "INVALID_RESULT"))
                    if not terminal or not saved.get("completedAt") or not saved.get("threadId"):
                        raise RunnerError("SOURCE_BATCH_UNRESOLVED", "前一来源批次未确认终态，必须先恢复原会话", 409)
                    record = {key: deepcopy(saved.get(key)) for key in (
                        "threadId", "turnId", "requestHash", "attemptId", "status", "startedAt", "completedAt",
                        "durationSeconds", "errorCode", "requestedEffort", "cliEffort")}
                    record.update(binding=saved.get("sourceBatchBinding"), archivedAt=now(),
                                  resultSha256=digest(saved["result"]) if saved.get("result") is not None else None)
                    history.append(record)
                # Tool receipts, frame files, response journals and complete
                # turnMetrics stay in place. The next ask starts a thread with
                # only the new batch's explicit source and approved-prefix input.
                self.context.save_session(session, {
                    "sourceBatchBinding": binding, "sourceBatchHistory": history, "sourceBatchStartedAt": now(),
                    "clientScope": self.scope, "threadId": None, "turnId": None, "requestHash": None,
                    "attemptId": None, "result": None, "status": "batch_ready", "startedAt": None,
                    "completedAt": None, "durationSeconds": None, "errorCode": None, "lastError": None,
                    **self._metric_totals(self._metric_history(saved)),
                })
                return True
        finally:
            self._turn_lock.release()

    def reuse_review_thread(self, session: str, previous_session: str) -> bool:
        """Continue one isolated review while retaining a record per round.

        Only the thread identity is inherited. Each round still owns its
        request hash, result, metrics and tools, so a previous completed
        verdict can never satisfy the new round's request cache.
        """
        pattern = r"review-\d+-\d+-\d+"
        if (not isinstance(session, str) or not isinstance(previous_session, str)
                or not re.fullmatch(pattern, session) or not re.fullmatch(pattern, previous_session)
                or session.rsplit("-", 1)[0] != previous_session.rsplit("-", 1)[0]
                or int(session.rsplit("-", 1)[1]) != int(previous_session.rsplit("-", 1)[1]) + 1):
            raise RunnerError("INVALID_REVIEW_SESSION", "只能接续同集同周期的上一轮独立审校", 422)
        with self._turn_lock:
            self._require_active()
            current = self.context.session(session)
            previous = self.context.session(previous_session)
            if current.get("threadId"):
                # A resumed or already-completed round owns its own binding.
                # Never replace it with a different historical thread.
                return False
            if (previous.get("status") != "completed" or not previous.get("threadId")
                    or previous.get("clientScope", "primary") != self.scope):
                return False
            self.context.save_session(session, {"threadId": previous["threadId"], "clientScope": self.scope,
                                                "previousReviewSession": previous_session})
            return True

    def _ask_with_budget(self, prompt, images, output_schema, session, timeout_seconds, frame_limit):
        """Run one model turn with a bounded media-evidence budget.

        Existing navigation frames remain reusable.  A turn may create at
        a bounded number of new frame files through ``media_tools frame``; this keeps a
        review from spending its whole timeout repeatedly scanning the same
        episode while preserving on-demand visual checks.
        """
        from media_tools import begin_frame_budget, end_frame_budget
        previous_attempt_id = self.context.session(session).get("attemptId")
        if type(frame_limit) is not int or not 0 <= frame_limit <= 12:
            raise RunnerError("INVALID_FRAME_BUDGET", "当前阶段补帧额度必须为0至12", 422)
        self.last_frame_usage = 0
        begin_frame_budget(self.context.run_dir, session, limit=frame_limit, scope=self.scope)
        try:
            return self._ask(prompt, images=images, output_schema=output_schema,
                             session=session, timeout_seconds=timeout_seconds)
        except BaseException as error:
            # Save outcome metadata, not model messages or hidden reasoning.
            # Preflight failures must not overwrite a previously completed
            # session that was never started again.
            state = self.context.session(session)
            if (state.get("status") in {"starting", "running"}
                    and state.get("attemptId") != previous_attempt_id):
                error_code = getattr(error, "code", "CANCELLED" if isinstance(error, RunCancelled) else "SESSION_FAILED")
                self.context.save_session(session, {
                    "status": "failed", **self._finished_metrics(session, status="failed", error_code=error_code),
                    "errorCode": error_code,
                    "lastError": self.rpc.diagnostic(error),
                })
            raise
        finally:
            self.last_frame_usage = end_frame_budget(self.context.run_dir, session, scope=self.scope)

    @staticmethod
    def _same_metric(metric, state):
        if metric.get("attemptId") and metric["attemptId"] == state.get("attemptId"):
            return True
        return bool(state.get("turnId") and metric.get("turnId") == state["turnId"]
                    and metric.get("threadId") == state.get("threadId"))

    @staticmethod
    def _metric_totals(metrics):
        known = [row.get("durationSeconds") for row in metrics
                 if type(row.get("durationSeconds")) in {int, float}
                 and math.isfinite(row["durationSeconds"]) and row["durationSeconds"] >= 0]
        return {"turnMetrics": metrics, "cumulativeDurationSeconds": round(sum(known), 3),
                "cumulativeDurationComplete": len(known) == len(metrics)}

    def _metric_history(self, state):
        metrics = deepcopy(state.get("turnMetrics", []))
        if state.get("startedAt") and not any(self._same_metric(row, state) for row in metrics):
            # Preserve legacy timing and unfinished turns across process
            # recovery. An unfinished turn has no measurable completion time;
            # treating time spent offline as model latency would be misleading.
            finished = state.get("completedAt") is not None
            metrics.append({"attemptId": state.get("attemptId") or digest({key: state.get(key) for key in
                                                                                       ("threadId", "turnId", "startedAt")}),
                            "threadId": state.get("threadId"), "turnId": state.get("turnId"),
                            "startedAt": state["startedAt"], "completedAt": state.get("completedAt"),
                            "durationSeconds": state.get("durationSeconds") if finished else None,
                            "status": state.get("status") if finished else "interrupted",
                            "errorCode": state.get("errorCode") if finished else "TIMING_INCOMPLETE"})
        return metrics

    def _finished_metrics(self, session, *, status="completed", error_code=None, recovered_state=None):
        state = self.context.session(session)
        base = recovered_state if recovered_state is not None else state
        metrics = deepcopy(state.get("turnMetrics", []))
        match = next((index for index, row in enumerate(metrics) if self._same_metric(row, base)), None)
        if match is not None:
            metric = deepcopy(metrics[match])
        else:
            metric = {"attemptId": base.get("attemptId") or digest({key: base.get(key) for key in
                                                                   ("threadId", "turnId", "startedAt")}),
                      "threadId": base.get("threadId"), "turnId": base.get("turnId"),
                      "startedAt": base.get("startedAt"), "completedAt": None, "durationSeconds": None}
        if recovered_state is not None:
            metric["recoveredAt"] = now()
        elif match is None:
            metric["completedAt"] = now()
            if metric["startedAt"] is not None:
                duration = (datetime.fromisoformat(metric["completedAt"]) - datetime.fromisoformat(metric["startedAt"])).total_seconds()
                metric["durationSeconds"] = round(max(0.0, duration), 3)
        if metric.get("errorCode") not in {None, "TIMING_INCOMPLETE", error_code}:
            metric["previousErrorCode"] = metric["errorCode"]
        metric.update(status=status, errorCode=error_code)
        if match is None:
            metrics.append(metric)
        else:
            metrics[match] = metric
        return {"attemptId": metric["attemptId"], "startedAt": metric["startedAt"],
                "completedAt": metric["completedAt"], "durationSeconds": metric["durationSeconds"],
                **self._metric_totals(metrics)}

    def _ask(self, prompt: str, images=None, output_schema=None, session="default", timeout_seconds=None):
        with self._ask_lock:
            self._require_active()
            self._session = session
            paths = []
            for image in images or []:
                path = Path(image).resolve(strict=True)
                if not path.is_file() or not any(path.is_relative_to(root) for root in
                                                 (self.context.source_root, self.context.run_dir)):
                    raise RunnerError("INVALID_IMAGE", "图片超出本任务证据目录", 422)
                paths.append(path)
            request_hash = digest({"prompt": prompt, "images": [hashlib.sha256(path.read_bytes()).hexdigest() for path in paths],
                                   "schema": output_schema, "model": self.request["model"], "effort": self.cli_effort})
            saved = self.context.session(session)
            if saved.get("requestHash") == request_hash and saved.get("status") == "completed":
                return deepcopy(saved["result"])
            same_scope = saved.get("clientScope", "primary") == self.scope
            self.context.save_session(session, {"requestHash": request_hash, "status": "starting", "clientScope": self.scope,
                                               "requestedEffort": self.request["effort"], "cliEffort": self.cli_effort,
                                               "threadId": saved.get("threadId") if same_scope else None,
                                               "attemptId": uuid.uuid4().hex, "turnId": None,
                                               "startedAt": now(), "completedAt": None, "durationSeconds": None,
                                               "errorCode": None, "lastError": None,
                                               **self._metric_totals(self._metric_history(saved))})
            options = {"model": self.request["model"], "cwd": str(self.context.run_dir),
                       "approvalPolicy": "never", "sandbox": "danger-full-access",
                       "config": {"model_reasoning_effort": self.cli_effort}}
            thread_id = saved.get("threadId") if same_scope else None
            if thread_id not in self._loaded_threads:
                response = self.rpc.request("thread/resume" if thread_id else "thread/start",
                                            {**options, **({"threadId": thread_id} if thread_id else {})})
                thread = response["thread"]
                thread_id = thread["id"]
                self._loaded_threads.add(thread_id)
                self._thread_sessions[thread_id] = session
                self.context.save_session(session, {"threadId": thread_id})
                if saved.get("requestHash") == request_hash:
                    for turn in thread.get("turns", []):
                        if turn.get("id") == saved.get("turnId") and turn.get("status") == "completed":
                            try:
                                result = self._final_result(turn.get("items", []))
                            except RunnerError as error:
                                self.context.save_session(session, {"status": "failed", "errorCode": error.code,
                                                                   "turnId": turn["id"], "lastError": self.rpc.diagnostic(error),
                                                                   **self._finished_metrics(session, status="failed", error_code=error.code,
                                                                                            recovered_state=saved)})
                                raise
                            self.context.save_session(session, {"threadId": thread_id, "turnId": turn["id"],
                                                      "requestHash": request_hash, "status": "completed", "result": result,
                                                      **self._finished_metrics(session, recovered_state=saved)})
                            return result
            # Different review rounds may deliberately share a loaded
            # thread. Route new tool events to the current round's audit
            # record even when no thread/start or thread/resume was needed.
            self._thread_sessions[thread_id] = session
            self.context.reserve_model_call()
            self.context.save_session(session, {"threadId": thread_id, "requestHash": request_hash, "status": "starting"})
            inputs = [{"type": "text", "text": prompt}] + [{"type": "localImage", "path": str(path)} for path in paths]
            parameters = {"threadId": thread_id, "input": inputs, "model": self.request["model"],
                          "effort": self.cli_effort, "approvalPolicy": "never",
                          # bwrap cannot create a nested network namespace on the production host.
                          # The runner container is the enforcement boundary: it has no credentials,
                          # a read-only source mount, a private writable state volume, and only the
                          # gateway/ASR internal network. This avoids silently falling back to an
                          # unrestricted host process while keeping Codex's tool execution available.
                          "sandboxPolicy": {"type": "dangerFullAccess"}}
            if output_schema is not None:
                parameters["outputSchema"] = output_schema
            self._active_thread = thread_id
            response = self.rpc.request("turn/start", parameters)
            turn_id = response["turn"]["id"]
            self._active_turn = turn_id
            self.context.save_session(session, {"threadId": thread_id, "turnId": turn_id,
                                               "requestHash": request_hash, "status": "running"})
            for path in paths:
                self.context.tool_activity(session, {"type": "inputImage", "path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                                                     "threadId": thread_id, "turnId": turn_id, "status": "completed", "at": now()})
            final_items = []
            turn_finished = False
            requested_timeout = timeout_seconds if timeout_seconds is not None else MAX_STAGE_TIMEOUT_SECONDS
            if not isinstance(requested_timeout, (int, float)) or requested_timeout <= 0:
                raise RunnerError("INVALID_TIMEOUT", "模型阶段超时必须是正数", 422)
            deadline = time.monotonic() + min(requested_timeout, MAX_STAGE_TIMEOUT_SECONDS)
            try:
                while True:
                    self._require_active()
                    if self._broker_error is not None:
                        raise self._broker_error
                    if time.monotonic() > deadline:
                        raise RunnerError("TURN_TIMEOUT", "当前模型阶段超过时间预算", 504)
                    if self.rpc.process.poll() is not None:
                        raise RunnerError("RPC_EXITED", "Codex 执行进程意外退出，可接续已保存会话", 502)
                    if time.monotonic() - self._last_remembered > 1:
                        self.rpc.remember_processes()
                        self._last_remembered = time.monotonic()
                    try:
                        event = self._notifications.get(timeout=0.1)
                    except queue.Empty:
                        continue
                    params = event.get("params", {})
                    if params.get("threadId") != thread_id:
                        continue
                    if event["method"] == "error" and params.get("willRetry") is False:
                        detail = self.rpc.diagnostic(params.get("error", params))
                        raise RunnerError("MODEL_ERROR", "Codex 模型请求失败：" + detail, 502)
                    if event["method"] == "item/completed" and params.get("turnId") == turn_id:
                        final_items.append(params["item"])
                    if event["method"] == "turn/completed" and params.get("turn", {}).get("id") == turn_id:
                        turn = params["turn"]
                        turn_finished = True
                        if turn.get("status") != "completed":
                            if self.context.cancel_event.is_set():
                                raise RunCancelled()
                            detail = self.rpc.diagnostic(turn.get("error") or {"status": turn.get("status")})
                            raise RunnerError("TURN_FAILED", "Codex 本次阶段未完成：" + detail, 502)
                        result = self._final_result(turn.get("items") or final_items)
                        self.context.save_session(session, {"threadId": thread_id, "turnId": turn_id,
                                                  "requestHash": request_hash, "status": "completed", "result": result,
                                                  **self._finished_metrics(session)})
                        return result
            except BaseException as error:
                if not (turn_finished and isinstance(error, RunnerError) and error.code == "INVALID_RESULT"):
                    self._stop_execution()
                raise
            finally:
                self._active_turn = None
                self._active_thread = None

    @staticmethod
    def _final_result(items):
        messages = [item for item in items if item.get("type") == "agentMessage"]
        if not messages:
            raise RunnerError("INVALID_RESULT", "Codex 未返回结构化最终结果", 502)
        try:
            result = json.loads(messages[-1]["text"])
        except (ValueError, KeyError):
            raise RunnerError("INVALID_RESULT", "Codex 最终结果不是有效 JSON", 502) from None
        if not isinstance(result, dict):
            raise RunnerError("INVALID_RESULT", "Codex 最终结果必须是 JSON 对象", 502)
        return result

    def get_tool_activity(self, session="default"):
        return self.context.session(session).get("toolActivity", [])

    def cancel(self):
        self._shutdown_requested.set()
        return self._stop_execution()

    def close(self):
        self._shutdown_requested.set()
        return self._stop_execution(interrupt=False)

    def _stop_execution(self, *, interrupt=True):
        with self._lifecycle_lock:
            self._broker_stop.set()
            if interrupt and self._active_thread and self._active_turn:
                try:
                    self.rpc.request("turn/interrupt", {"threadId": self._active_thread, "turnId": self._active_turn},
                                     timeout=2, interruptible=False)
                except RunnerError:
                    pass
            try:
                quiet = self.rpc.close()
            finally:
                broker_quiet = self._stop_broker()
            return broker_quiet and quiet
