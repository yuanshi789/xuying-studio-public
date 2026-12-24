"""Single-call ancestor membership reuse; never cache sessions or approvals."""
import re
import time
import hashlib

from run_store import RunnerError
import validation as v


class SourceBindingAncestry:
    def __init__(self, flow, *, enabled=False):
        self.flow, self.store, self.cache = flow, flow.ctx.store, {}
        self.stable_before_ns = time.time_ns() - 1_000_000_000
        self.enabled = enabled and all(callable(getattr(self.store, name, None))
            for name in ('directory', 'locked', '_state_signature', 'require_job_not_deleted', 'get_control'))
        self.identity = self._identity() if self.enabled else None

    def _identity(self):
        return (self.flow.ctx.run_id, self.flow.ctx.execution_id,
            v.digest(self.flow.request), v.digest(self.flow.inputs), getattr(self.flow, 'content_key', None))

    def _changed(self):
        raise RunnerError('DESKTOP_SOURCE_BINDINGS_CHANGED',
            '来源认证期间前驱链或执行身份变化，已停止采用旧来源', 409)

    def _live(self):
        if self._identity() != self.identity:
            self._changed()
        self.store.require_job_not_deleted(self.flow.request['jobId'])
        self.flow.active()

    def _signature(self, run_id, name):
        try:
            path = self.store.directory(run_id) / name
            signature = tuple(self.store._state_signature(path))
            recent = max(signature[3], signature[4]) > self.stable_before_ns
            # Recent JSON can share a coarse ctime tick after an in-place write.
            # Bind its actual bytes; only settled history gets the stat shortcut.
            digest = hashlib.sha256(path.read_bytes()).hexdigest() if recent else None
            if tuple(self.store._state_signature(path)) != signature:
                self._changed()
            return signature + (digest,)
        except FileNotFoundError:
            if name == 'control.json':
                return None
            self._changed()

    def _capture(self, source_run):
        """Read only small requests to enumerate exactly the original chain."""
        stamps = {}
        with self.store.locked():
            current, request, seen = self.flow.ctx.run_id, self.flow.request, set()
            stamps[(current, 'request.json')] = self._signature(current, 'request.json')
            for _ in range(128):
                if current == source_run:
                    return stamps
                if current in seen:
                    break
                seen.add(current)
                prior = request.get('input', {}).get('resumeFromRunId')
                if not isinstance(prior, str) or not re.fullmatch('[a-f0-9]{32}', prior):
                    break
                # Match get()'s existing lazy sidecar initialization before
                # capturing signatures; no historical session is cached.
                self.store.get_control(prior)
                for name in ('request.json', 'state.json', 'control.json'):
                    stamps[(prior, name)] = self._signature(prior, name)
                request, current = self.store.request(prior), prior
        # Keep the original error/validation path authoritative on invalid chains.
        return None

    def _matches(self, stamps):
        with self.store.locked():
            return all(self._signature(*key) == value for key, value in stamps.items())

    def require(self, source_run):
        if not self.enabled or source_run == self.flow.ctx.run_id:
            self.flow._content_block_ancestor(source_run)
            return
        self._live()
        if source_run in self.cache:
            if not self._matches(self.cache[source_run]):
                self._changed()
            self._live()
            return
        stamps = self._capture(source_run)
        actual = self.flow._content_block_ancestor(source_run)
        if stamps is None or not isinstance(actual, dict):
            return
        if not self._matches(stamps):
            self._changed()
        self._live()
        self.cache[source_run] = stamps

    def __enter__(self):
        return self

    def __exit__(self, kind, value, traceback):
        if self.enabled and kind is None:
            self._live()
            if not all(self._matches(stamps) for stamps in self.cache.values()):
                self._changed()
            self._live()
        self.cache.clear()
        return False
