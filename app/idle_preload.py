"""Process-local activity tracking for deferred QA preparation."""

import threading
import time
from contextlib import contextmanager
from functools import wraps


class IdleActivity:
    def __init__(self, *, idle_seconds=30, max_seconds=900, clock=time.monotonic):
        self.clock = clock
        self.idle_seconds, self.max_seconds = idle_seconds, max_seconds
        self.started = self.last_request = clock()
        self.active = 0
        self.lock = threading.Lock()

    @contextmanager
    def work(self, *, request=False):
        with self.lock:
            self.active += 1
            if request:
                self.last_request = self.clock()
        try:
            yield
        finally:
            with self.lock:
                self.active -= 1
                if request:
                    self.last_request = self.clock()

    def reason(self):
        with self.lock:
            now = self.clock()
            if now - self.started >= self.max_seconds:
                return "15-minute limit"
            if not self.active and now - self.last_request >= self.idle_seconds:
                return "idle"
        return None

    def track(self, method):
        @wraps(method)
        def tracked(*args, **kwargs):
            with self.work():
                return method(*args, **kwargs)

        return tracked
