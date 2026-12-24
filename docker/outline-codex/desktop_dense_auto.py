"""Default-off dense source coordinator for a private, shared derived volume.

Runner writes bounded requests; one ASR-image sidecar owns media processes.
No Docker/socket/provider/Mac access, original writes or story generation.
"""
from copy import deepcopy
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import sys
import threading
import time

import dense_video_ocr as dense

FLAG = "originalDesktopDenseAuto"
PROFILE = "desktop-dense-auto-source-v1"
MAX_QUEUED = 4
LEASE_SECONDS = 8
STOP_SECONDS = 8
SCRIPT_SHA = "d4a9b0025c0f832ceea8f4877874a3f961a0a806cc5a709901d326aedcfe3a87"
TERMINAL = {"completed", "failed", "stopped", "needs_review"}


class AutoSourceError(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def enabled(request):
    value = request.get(FLAG, False)
    if type(value) is not bool:
        raise AutoSourceError("AUTO_FLAG_NOT_BOOLEAN")
    if value and (request.get("kind") != "original" or request.get("originalFactDecisions") is not True
                  or request.get("originalLeanAuthorBody") is not True
                  or any(request.get(k,False) is not False for k in ("originalJointAuthor", "originalDesktopOCR",
                             "originalNativeFramePresentation", "originalSubtitleStripNavigation"))
                  or not isinstance(request.get("input",{}),dict)
                  or "denseOCR" in request.get("input", {})):
        raise AutoSourceError("AUTO_ORIGINAL_LEAN_PROFILE_REQUIRED")
    return value


def path(root, relative):
    return dense.check_output_path(Path(root).resolve(), relative)


def read_json(target, limit=65536):
    if target.is_symlink() or not 0 < target.stat().st_size <= limit:
        raise AutoSourceError("AUTO_STATE_CAPACITY_OR_PATH")
    def pairs(rows):
        output = {}
        for key, value in rows:
            if key in output:
                raise AutoSourceError("AUTO_DUPLICATE_JSON_KEY")
            output[key] = value
        return output
    return json.loads(target.read_text(), object_pairs_hook=pairs,
                      parse_constant=lambda _: (_ for _ in ()).throw(AutoSourceError("AUTO_NONFINITE_JSON")))


def write_json(target, value):
    target.parent.mkdir(parents=True, exist_ok=True)
    dense.atomic_json(target, value)


def preflight(root):
    """Must run before Popen; output permission is an environment error."""
    root = Path(root)
    if root.is_symlink():
        raise AutoSourceError("AUTO_OUTPUT_PATH")
    try:
        root.mkdir(parents=True, exist_ok=True)
        probe = path(root, f".rw-probe-{os.getpid()}-{threading.get_ident()}")
        with open(probe, "xb") as handle:
            handle.write(b"rw")
            handle.flush()
            os.fsync(handle.fileno())
        probe.unlink()
    except OSError as error:
        raise AutoSourceError("AUTO_OUTPUT_UNWRITABLE") from error


def separate_roots(root,source_root):
    original=Path(source_root).resolve(strict=True);derived=Path(root).resolve()
    if derived.is_relative_to(original) or original.is_relative_to(derived):
        raise AutoSourceError('AUTO_SOURCE_OUTPUT_ROOT_OVERLAP')


@contextmanager
def lock(root, name):
    with open(path(root, name), "a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise AutoSourceError("AUTO_COORDINATOR_BUSY") from error
        yield


def checked_profile(value):
    if (not isinstance(value, dict) or set(value) != {"profile", "engineProfile", "sha256"}
            or value["profile"] != PROFILE or value["sha256"] != dense.digest({k:x for k,x in value.items() if k!="sha256"})):
        raise AutoSourceError("AUTO_SERVICE_PROFILE")
    engine = value["engineProfile"]
    if (not isinstance(engine, dict) or engine.get("implementationSHA256") != SCRIPT_SHA
            or engine.get("id") != dense.digest({k:x for k,x in engine.items() if k!="id"})
            or engine.get("settings") != dense.settings(engine.get("settings", {}).get("workers"),
                engine.get("settings", {}).get("cpuThreadsPerEngine"), engine.get("settings", {}).get("decodeThreads"))):
        raise AutoSourceError("AUTO_ENGINE_BINDING")
    return engine


def job_state(root, request, **fields):
    value = {"profile": PROFILE, "jobKey": request["jobKey"], "requestSHA256": dense.digest(request),
             "contentBinding": request["contentBinding"], "updatedUnix": time.time(), **fields}
    value["sha256"] = dense.digest(value)
    write_json(path(root, f"jobs/{request['jobKey']}/state.json"), value)
    return value


def checked_state(value, request):
    if (not isinstance(value,dict) or value.get("profile") != PROFILE or value.get("jobKey") != request["jobKey"]
            or value.get("requestSHA256") != dense.digest(request)
            or value.get("contentBinding") != request["contentBinding"]
            or value.get("status") not in TERMINAL|{"running","queued"} or type(value.get("quiescent")) is not bool
            or value.get("sha256") != dense.digest({k:x for k,x in value.items() if k!="sha256"})):
        raise AutoSourceError("AUTO_STATE_BINDING")
    return value


def request_for(owner, video, source_root, profile):
    if not isinstance(owner, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", owner):
        raise AutoSourceError("AUTO_OWNER")
    source_root = Path(source_root).resolve(strict=True)
    original = Path(video["path"]).resolve(strict=True)
    if not original.is_relative_to(source_root):
        raise AutoSourceError("AUTO_SOURCE_PATH")
    source = dense.source_identity(original, video["sha256"])
    if [source["sizeBytes"], source["mtimeNS"]] != video["sourceStat"]:
        raise AutoSourceError("AUTO_SOURCE_STAT")
    episode = video["episode"]
    if type(episode) is not int or not 1 <= episode <= 10000:
        raise AutoSourceError("AUTO_EPISODE")
    binding = dense.digest({"profile": dense.PROFILE, "source": source, "episode": episode,
                            "engineProfile": profile, "settings": profile["settings"]})
    value = {"profile": PROFILE, "owner": owner, "source": source, "episode": episode,
             "engineProfileId": profile["id"], "contentBinding": binding}
    value["jobKey"] = dense.digest(value)
    return value


def pulse(root, request):
    target = path(root, f"jobs/{request['jobKey']}/lease.json")
    if not target.exists() or time.time() - target.stat().st_mtime >= 1:
        write_json(target, {"requestSHA256": dense.digest(request), "expiresUnix": time.time()+LEASE_SECONDS})


def should_stop(root, request):
    directory = f"jobs/{request['jobKey']}"
    if path(root, directory+"/cancel.json").exists():
        return True
    lease = path(root, directory+"/lease.json")
    if not lease.exists():
        return True
    value = read_json(lease)
    return value.get("requestSHA256") != dense.digest(request) or value.get("expiresUnix",0) < time.time()


def terminal(root, request):
    target = path(root, f"jobs/{request['jobKey']}/state.json")
    if not target.exists():
        return None
    value = checked_state(read_json(target), request)
    return value if value.get("status") in TERMINAL else None


def is_quiet(value):
    return (value.get('quiescent') is True and (
        value.get('workerLaunchPossible') is False
        or value.get('workerReaped') is True and value.get('processGroupAbsent') is True
        or value.get('recoveryProof')=='identity-checked-group-absent' and value.get('processGroupAbsent') is True))


def cancel_and_wait(root, request, timeout=STOP_SECONDS):
    write_json(path(root, f"jobs/{request['jobKey']}/cancel.json"), {"requestSHA256": dense.digest(request)})
    end = time.monotonic()+timeout
    while time.monotonic() < end:
        try:
            value = terminal(root, request)
        except (AutoSourceError, ValueError, OSError):
            value = None # corrupted state is never evidence of quiescence
        if value and is_quiet(value):
            return value
        time.sleep(.04)
    raise AutoSourceError("AUTO_STOP_NOT_QUIESCENT")


def prepare(root, owner, video, source_root, check, timeout=900, on_request=None):
    """Runner entry: automatically enqueue/wait or reuse the same source cache.

    Return a generated-root declaration, never a precomputed input.denseOCR.
    Calling code must use the separate generated-source adapter profile.
    """
    if type(timeout) not in (float,int) or not 0 < timeout <= dense.MAX_TIMEOUT:
        raise AutoSourceError("AUTO_WAIT_TIMEOUT")
    root, source_root = Path(root), Path(source_root).resolve(strict=True)
    check();separate_roots(root,source_root);preflight(root);root=root.resolve()
    profile = checked_profile(read_json(path(root,"profile.json")))
    request = request_for(owner,video,source_root,profile)
    directory = f"jobs/{request['jobKey']}"
    with lock(root,".queue.lock"):
        target = path(root,directory+"/request.json")
        if target.exists() and read_json(target)!=request:
            raise AutoSourceError("AUTO_REQUEST_CONFLICT")
        if not target.exists():
            state_path=path(root,directory+'/state.json')
            if state_path.exists():
                prior=checked_state(read_json(state_path),request)
                if not (prior.get('status')=='queued' and prior.get('quiescent') is True
                        and prior.get('workerLaunchPossible') is False):
                    raise AutoSourceError('AUTO_MISSING_REQUEST_WITH_PRIOR_PROCESS_STATE')
            pending=0
            for existing in root.glob('jobs/*/request.json'):
                state=terminal(root,read_json(existing))
                if state is None or not is_quiet(state):pending+=1
            if pending>=MAX_QUEUED:
                raise AutoSourceError("AUTO_QUEUE_FULL")
            # This durable no-launch state also covers an enqueue write
            # failing after the manager has registered cleanup ownership.
            job_state(root,request,status='queued',phaseCode='AUTO_SOURCE_QUEUED',quiescent=True,
                      workerLaunchPossible=False,workerReaped=False,processGroupAbsent=True)
            if on_request is not None:on_request(request)
            pulse(root,request)
            write_json(target,request)
        elif on_request is not None:on_request(request)
    end = time.monotonic()+timeout
    try:
        while True:
            check();pulse(root,request)
            value = terminal(root,request)
            if value:
                if not is_quiet(value):
                    raise AutoSourceError("AUTO_TERMINAL_NOT_QUIESCENT")
                if value["status"]!="completed":
                    raise AutoSourceError(value.get("phaseCode","AUTO_SOURCE_FAILED"))
                index_path = path(root,f"cache/{request['contentBinding']}/index.json")
                if dense.file_sha(index_path)!=value.get("indexSHA256"):
                    raise AutoSourceError("AUTO_RESULT_SHA")
                return {"profile":PROFILE,"episode":video["episode"],"path":str(index_path),
                        "sha256":value["indexSHA256"],"engineProfileId":profile["id"],
                        "generatedRoot":str(path(root,"cache")),"sourceBinding":request["contentBinding"]}
            if time.monotonic()>=end:
                raise TimeoutError("AUTO_SOURCE_WAIT_TIMEOUT")
            time.sleep(.04)
    except BaseException:
        # Stop acknowledgements are required before the workflow can become
        # terminal; no source worker survives the caller's stop or timeout.
        try:
            value=terminal(root,request)
        except (AutoSourceError, ValueError, OSError):
            value=None
        if value is None or not is_quiet(value):
            cancel_and_wait(root,request)
        raise


def requests_quiet(root, requests, *, cancel=False):
    """Manager terminal guard, including restart; malformed state is not proof."""
    if not isinstance(requests,list):return False
    try:
        for request in requests:
            target=path(root,f"jobs/{request['jobKey']}/request.json")
            # Missing queue metadata is not inherently process-exit proof.
            # Only a checked durable no-launch/reaped state can clear it.
            if not target.exists():
                state_path=path(root,f"jobs/{request['jobKey']}/state.json")
                if not state_path.exists():return False
                state=checked_state(read_json(state_path),request)
                if not is_quiet(state):return False
                continue
            if read_json(target)!=request:return False
            if cancel:
                write_json(path(root,f"jobs/{request['jobKey']}/cancel.json"),
                           {"requestSHA256":dense.digest(request)})
            value=terminal(root,request)
            if not value or not is_quiet(value):return False
        return True
    except (OSError,ValueError,KeyError,TypeError):return False


def process_identity(pid):
    stat = Path(f"/proc/{pid}/stat")
    try:
        text=stat.read_text();tail=text[text.rfind(")")+2:].split()
        return {"pid":pid,"startTicks":int(tail[19])}
    except FileNotFoundError:
        return None


def group_absent(pid):
    try:os.killpg(pid,0)
    except ProcessLookupError:return True
    return False


class Sidecar:
    """One activity slot; all model/media dependencies stay in the ASR image."""
    def __init__(self,root,source_root,engine,*,execute=None,stop=None):
        separate_roots(root,source_root)
        preflight(Path(root))
        self.root=Path(root).resolve();self.source_root=Path(source_root).resolve(strict=True)
        self.stop=threading.Event() if stop is None else stop
        value={"profile":PROFILE,"engineProfile":deepcopy(engine)};value["sha256"]=dense.digest(value)
        self.engine=checked_profile(value)
        target=path(self.root,"profile.json")
        if target.exists() and read_json(target)!=value:
            raise AutoSourceError("AUTO_SERVICE_PROFILE_CHANGED_USE_NEW_DERIVED_ROOT")
        write_json(target,value)
        self.execute=self._execute if execute is None else execute

    def _execute(self,request,cache,check,record):
        config=self.engine["settings"]
        command=[sys.executable,str(Path(dense.__file__).resolve()),"--worker","--video",request["source"]["path"],
                 "--video-sha256",request["source"]["sha256"],"--episode",str(request["episode"]),
                 "--output",str(cache),"--workers",str(config["workers"]),"--cpu-threads",str(config["cpuThreadsPerEngine"]),
                 "--decode-threads",str(config["decodeThreads"])]
        return dense.supervise(command,900,check,record)

    def run_job(self,request):
        # This boundary contains only validation and filesystem preflight.
        # Never infer cleanup from an exception type after execute is entered.
        try:
            prepared=self._validated_job(request)
        except (AutoSourceError,dense.SourceError,OSError,ValueError) as error:
            return job_state(self.root,request,status="failed",quiescent=True,
                             workerLaunchPossible=False,
                             phaseCode=getattr(error,"code","AUTO_PRESTART_INVALID"),
                             exceptionType=type(error).__name__)
        if prepared is None:
            return job_state(self.root,request,status="stopped",phaseCode="AUTO_CANCELLED_BEFORE_START",quiescent=True,
                             workerLaunchPossible=False)
        return self._run_validated(request,*prepared)

    def _validated_job(self,request):
        if set(request)!={"profile","owner","source","episode","engineProfileId","contentBinding","jobKey"}:
            raise AutoSourceError("AUTO_REQUEST_SCHEMA")
        video={"path":request["source"]["path"],"sha256":request["source"]["sha256"],
               "sourceStat":[request["source"]["sizeBytes"],request["source"]["mtimeNS"]],"episode":request["episode"]}
        if request_for(request["owner"],video,self.source_root,self.engine)!=request:
            raise AutoSourceError("AUTO_REQUEST_BINDING")
        if should_stop(self.root,request) or self.stop.is_set():
            return None
        cache=path(self.root,f"cache/{request['contentBinding']}");preflight(cache)
        return video,cache

    def _run_validated(self,request,video,cache):
        reaped=False;identity=None
        def record(event):
            nonlocal reaped,identity
            if event.get("status")=="started":
                identity=process_identity(event["workerPID"])
            if event.get("status")=="reaped":
                reaped=event.get("workerReaped") is True and event.get("processGroupAbsent") is True
            # Reaping evidence is persisted before optional journal work.
            job_state(self.root,request,status="running",phaseCode=event.get("phaseCode","AUTO_SOURCE_RUNNING"),
                      quiescent=reaped,workerIdentity=identity,workerLaunchPossible=True,
                      workerReaped=reaped,processGroupAbsent=reaped,workerExitCode=event.get("workerExitCode"))
            try:dense.append_journal(cache,event)
            except (OSError,dense.SourceError):
                pass # optional duplicate log; state already holds cleanup evidence
        def check():
            if self.stop.is_set() or should_stop(self.root,request):
                raise InterruptedError("AUTO_CANCELLED_OR_OWNER_EXPIRED")
        # A crash between Popen and its started callback leaves no PID proof.
        # Mark the launch window durably before entering execute; recovery
        # must then fail closed rather than assume no process was created.
        job_state(self.root,request,status="running",phaseCode="AUTO_WORKER_LAUNCH_PENDING",quiescent=False,
                  workerLaunchPossible=True,workerReaped=False,processGroupAbsent=False)
        try:
            receipt=self.execute(request,cache,check,record)
            if receipt.get("workerReaped") is not True or receipt.get("processGroupAbsent") is not True:
                raise AutoSourceError("AUTO_PROCESS_NOT_QUIESCENT")
            reaped=True
            target=path(cache,"index.json");result=read_json(target,dense.MAX_JSON_BYTES)
            if (result.get("binding")!=request["contentBinding"] or result.get("source")!=request["source"]
                    or result.get("profile")!=dense.PROFILE or result.get("recognitionStatus")!="unverified-ocr"
                    or result.get("engineProfile")!=self.engine
                    or result.get("sha256")!=dense.digest({k:x for k,x in result.items() if k!="sha256"})):
                raise AutoSourceError("AUTO_SOURCE_RESULT_BINDING")
            if dense.source_identity(Path(video["path"]),video["sha256"])!=request["source"]:
                raise AutoSourceError("AUTO_SOURCE_CHANGED")
            return job_state(self.root,request,status="completed",phaseCode="AUTO_SOURCE_COMPLETE",quiescent=True,
                             indexSHA256=dense.file_sha(target),workerExitCode=0,
                             workerLaunchPossible=True,workerReaped=True,processGroupAbsent=True)
        except BaseException as error:
            stopped=isinstance(error,InterruptedError)
            return job_state(self.root,request,status="stopped" if stopped and reaped else "failed" if reaped else "needs_review",
                             phaseCode=getattr(error,"code",dense.failure_record(error)["phaseCode"]),
                             exceptionType=type(error).__name__,quiescent=reaped,
                             workerIdentity=identity,workerLaunchPossible=True,
                             workerReaped=reaped,processGroupAbsent=reaped)

    def recover_interrupted(self,request,state):
        identity=state.get("workerIdentity")
        if not identity and not (state.get("workerLaunchPossible") is False
                                 or state.get("workerReaped") is True and state.get("processGroupAbsent") is True):
            return job_state(self.root,request,status="needs_review",phaseCode="AUTO_INTERRUPTED_IDENTITY_UNKNOWN",
                             quiescent=False,workerLaunchPossible=True,workerIdentity=None)
        if identity:
            current=process_identity(identity["pid"])
            if current is not None and current!=identity:
                return job_state(self.root,request,status="needs_review",phaseCode="AUTO_PROCESS_IDENTITY_CHANGED",quiescent=False)
            if current==identity:
                try:os.killpg(identity["pid"],signal.SIGKILL)
                except ProcessLookupError:pass
            deadline=time.monotonic()+STOP_SECONDS
            while not group_absent(identity["pid"]) and time.monotonic()<deadline:time.sleep(.04)
            if not group_absent(identity["pid"]):
                return job_state(self.root,request,status="needs_review",phaseCode="AUTO_INTERRUPTED_NOT_QUIESCENT",quiescent=False)
        # A new workflow owner can request the same immutable cache explicitly;
        # the prior stopped request is never silently restarted.
        return job_state(self.root,request,status="stopped",phaseCode="AUTO_SERVICE_INTERRUPTED",quiescent=True,
                         workerLaunchPossible=state.get('workerLaunchPossible') is not False,
                         workerReaped=state.get('workerReaped') is True,processGroupAbsent=True,
                         recoveryProof='identity-checked-group-absent' if identity else 'no-launch-or-reaped')

    def once(self):
        with lock(self.root,".service.lock"):
            for target in sorted(self.root.glob("jobs/*/request.json"),key=lambda p:p.stat().st_mtime):
                request=read_json(target);state_path=path(self.root,f"jobs/{request['jobKey']}/state.json")
                if state_path.exists():
                    state=checked_state(read_json(state_path),request)
                    if state["status"] in TERMINAL:
                        # An unconfirmed process also owns the activity slot.
                        if not is_quiet(state):return state
                        continue
                    if state["status"]=="running":return self.recover_interrupted(request,state)
                return self.run_job(request)
        return None


def main():
    root=Path(os.environ.get("DENSE_AUTO_ROOT","/runner-state/dense-auto"))
    source=Path("/source/input")
    stop=threading.Event();signal.signal(signal.SIGTERM,lambda *_:stop.set())
    try:
        sidecar=Sidecar(root,source,dense.engine_identity(dense.settings()),stop=stop)
        while not stop.is_set():
            sidecar.once();stop.wait(.1)
    except BaseException as error:
        print(json.dumps({"status":"failed","phaseCode":getattr(error,"code","AUTO_RUNTIME"),
                          "exceptionType":type(error).__name__}),flush=True)
        raise SystemExit(1)


if __name__=="__main__":main()
