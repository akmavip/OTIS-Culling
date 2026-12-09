"""Thread-safe cooperative worker cancellation and pause gates."""
from __future__ import annotations
from threading import Event


class CancelToken:
    def __init__(self):
        self._stop = Event()
        self._resume = Event()
        self._resume.set()

    def cancel(self):
        self._stop.set()
        self._resume.set()

    def pause(self):
        if not self._stop.is_set():
            self._resume.clear()

    def resume(self):
        self._resume.set()

    def is_cancelled(self) -> bool:
        return self._stop.is_set()

    def wait_if_paused(self, poll_seconds: float = 0.025) -> bool:
        while not self._resume.wait(poll_seconds):
            if self._stop.is_set():
                return False
        return not self._stop.is_set()

    @property
    def is_paused(self) -> bool:
        return not self._resume.is_set() and not self._stop.is_set()
