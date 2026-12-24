"""Reuse an unchanged, fully authenticated name proof within one validation stage."""
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
import threading
import time

from desktop_source_binding_scope import SourceBindingAncestry
from run_store import RunStore
import media_tools as media
import validation as v

_LOCAL = threading.local()


def _scopes():
    if not hasattr(_LOCAL, 'scopes'):
        _LOCAL.scopes = {}
    return _LOCAL.scopes


class NameProofCache:
    def __init__(self, flow):
        self.flow = flow
        self.stable_before_ns = time.time_ns() - 1_000_000_000
        store = getattr(getattr(flow, 'ctx', None), 'store', None)
        self.enabled = isinstance(store, RunStore) and isinstance(getattr(flow, 'preload_images', None), dict)
        self.ancestry = SourceBindingAncestry(flow, enabled=True) if self.enabled else None
        self.cache = {}

    def _snapshot(self, record):
        flow, store = self.flow, self.flow.ctx.store
        self.ancestry._live()
        stamps = self.ancestry._capture(record.get('runId'))
        if stamps is None:
            return None
        if record.get('runId') == flow.ctx.run_id:
            for name in ('state.json', 'control.json'):
                stamps[(flow.ctx.run_id, name)] = self.ancestry._signature(flow.ctx.run_id, name)
        media = self._media_snapshot(record)
        return None if media is None else (stamps, media)

    def _media_snapshot(self, record):
        flow, store = self.flow, self.flow.ctx.store
        frames = record.get('frames', []) + record.get('sourceFrames', [])
        files, preload = {}, []
        for frame in frames:
            path = Path(frame['path'])
            files[str(path)] = (*store._state_signature(path), path.lstat().st_ino, path.lstat().st_mode)
            key = (frame['episode'], flow.videos[frame['episode']]['sha256'], float(frame['timeSeconds']))
            current = flow.preload_images.get(key)
            preload.append((key, current))
            if current:
                path = Path(current['path'])
                files[str(path)] = (*store._state_signature(path), path.lstat().st_ino, path.lstat().st_mode)
        # A video's metadata may be referenced through a legacy session marker,
        # not only the attachment episode. Bind the small complete video index.
        video_paths = {frame['episode'] for frame in frames}
        if record.get('kind') == 'video':
            video_paths.add(record['targetEpisode'])
        for episode in video_paths:
            path = Path(flow.videos[episode]['path'])
            files[str(path)] = (*store._state_signature(path), path.lstat().st_ino, path.lstat().st_mode)
        authenticated_files = {}
        for filename, signature in files.items():
            digest = None
            if max(signature[3], signature[4]) > self.stable_before_ns:
                # New frames remain byte-checked on every snapshot. Their
                # actual digest lets unchanged proofs reuse the expensive
                # ancestry/session authentication without trusting coarse time.
                path = Path(filename)
                digest = media.sha256(path)
                after = (*store._state_signature(path), path.lstat().st_ino, path.lstat().st_mode)
                if after != signature:
                    return None
            authenticated_files[filename] = (signature, digest)
        return (authenticated_files, v.digest(preload), v.digest(flow.videos))

    def call(self, namespace, binding, record, verify):
        # Only successful completed proofs can be reused. A reservation or
        # failed/unknown call always follows its original reconciliation path.
        if not self.enabled or not isinstance(record, dict) or record.get('status') != 'completed':
            return verify()
        key = (namespace, v.digest(binding() if callable(binding) else binding), v.digest(record))
        before = self._snapshot(record)
        saved = self.cache.get(key)
        if before is not None and saved is not None and saved[0] == before:
            self.ancestry._live()
            return deepcopy(saved[1])
        result = verify()
        after = self._snapshot(record)
        current_key = (namespace, v.digest(binding() if callable(binding) else binding), v.digest(record))
        if before is not None and before == after and current_key == key:
            self.cache[key] = (after, deepcopy(result))
        else:
            self.cache.pop(key, None)
        return result


def authenticated(flow, namespace, binding, record, verify):
    scope = _scopes().get(id(flow))
    return verify() if scope is None else scope.call(namespace, binding, record, verify)


@contextmanager
def proof_validation_scope(flow, *, fresh=True):
    """A final validation starts a fresh scope; nested receipt checks share it."""
    scopes, key = _scopes(), id(flow)
    previous = scopes.get(key)
    if previous is not None and not fresh:
        yield previous
        return
    current = NameProofCache(flow)
    scopes[key] = current
    try:
        yield current
    finally:
        current.cache.clear()
        if previous is None:
            scopes.pop(key, None)
        else:
            scopes[key] = previous


@contextmanager
def validation_scope(flow, *, fresh=True):
    from desktop_media_validation_cache import media_validation_scope
    with proof_validation_scope(flow, fresh=fresh), media_validation_scope(flow, fresh=fresh):
        yield
