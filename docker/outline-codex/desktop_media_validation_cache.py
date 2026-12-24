"""Reuse byte hashes only inside one explicitly bounded media validation.

No source, scene, session or completion decision is cached. Callers continue
checking their expected hashes and all provenance on every invocation.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import threading
import time

import media_tools as media
from run_store import RunnerError

_initialization_lock = threading.Lock()


def _local(flow):
    with _initialization_lock:
        local = getattr(flow, '_media_validation_local', None)
        if local is None:
            local = flow._media_validation_local = threading.local()
        return local


def _signature(path):
    info = path.stat()
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _changed():
    return RunnerError('DESKTOP_IDENTITY_CORRECTION_INVALID',
        '人物纠正媒体字节在校验期间变化，不能采用原来源凭证', 422)


class _MediaHashes:
    def __init__(self):
        self.entries = {}
        # Coarse filesystem clocks can reuse ctime for rapid writes. Only
        # files settled before this scope can rely on unchanged stat metadata.
        self.stable_before_ns = time.time_ns() - 1_000_000_000
        self.hash_calls = 0
        self.cache_hits = 0

    def _cacheable(self, signature):
        return max(signature[3], signature[4]) <= self.stable_before_ns

    def _read(self, path, before):
        self.hash_calls += 1
        result = media.sha256(path)
        after = _signature(path)
        if before != after:
            raise _changed()
        return after, result

    def digest(self, path):
        # Keep the lexical absolute path. The existing validators still reject
        # symlinks and bind the actual frame/video path before calling here.
        path = Path(os.path.abspath(os.fspath(path)))
        before = _signature(path)
        saved = self.entries.get(path)
        if saved is not None and saved[0] == before and self._cacheable(before):
            self.cache_hits += 1
            return saved[1]
        self.entries.pop(path, None)
        saved = self._read(path, before)
        self.entries[path] = saved
        return saved[1]

    def finish(self):
        # An inode/timestamp change alone is not a semantic failure. Re-read
        # it and require the bytes already authenticated by the callers.
        for path, (signature, expected) in list(self.entries.items()):
            current = _signature(path)
            if current != signature or not self._cacheable(signature):
                checked = self._read(path, current)
                if checked[1] != expected:
                    raise _changed()
                self.entries[path] = checked


@contextmanager
def media_validation_scope(flow, *, fresh=True):
    """Fresh on final validation; nested proof work may use fresh=False."""
    local = _local(flow)
    previous = getattr(local, 'current', None)
    cache = _MediaHashes() if fresh or previous is None else previous
    owns = cache is not previous
    local.current = cache
    try:
        yield cache
        if owns:
            cache.finish()
    finally:
        local.current = previous
        if owns:
            cache.entries.clear()


def digest(flow, path):
    local = getattr(flow, '_media_validation_local', None)
    cache = getattr(local, 'current', None) if local is not None else None
    return media.sha256(path) if cache is None else cache.digest(path)
