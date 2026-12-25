"""Task-local measurements for public image searches."""

import time
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar


_active = ContextVar('duplicate_stats', default=None)


class DuplicateStats:
    def __init__(self):
        self.elapsed = Counter()
        self.counts = Counter()

    @contextmanager
    def collect(self):
        token = _active.set(self)
        try:
            yield
        finally:
            _active.reset(token)

    def result(self):
        timings = {key: round(ns / 1_000_000, 3) for key, ns in self.elapsed.items()}
        return {'timings_ms': timings, 'counts': dict(self.counts)}


def count(key, amount=1):
    if stats := _active.get():
        stats.counts[key] += amount


@contextmanager
def measure(key):
    stats = _active.get()
    if stats is None:
        yield
        return
    started = time.monotonic_ns()
    try:
        yield
    finally:
        stats.elapsed[key] += time.monotonic_ns() - started


class _Reader:
    """Pillow interleaves reads with decoding. Keep its streaming behavior."""

    def __init__(self, handle):
        self.handle = handle
        self.read_ns = 0

    def __getattr__(self, name):
        return getattr(self.handle, name)

    def read(self, *args):
        started = time.monotonic_ns()
        try:
            return self.handle.read(*args)
        finally:
            self.read_ns += time.monotonic_ns() - started


def decode_candidate(handle, decode):
    stats = _active.get()
    if stats is None:
        return decode(handle)
    reader = _Reader(handle)
    started = time.monotonic_ns()
    try:
        return decode(reader)
    finally:
        elapsed = time.monotonic_ns() - started
        stats.elapsed['file_read'] += reader.read_ns
        stats.elapsed['image_decode'] += elapsed - reader.read_ns
