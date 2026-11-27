"""Isolated alert stores and silent players for opt-in browser checks."""
from contextlib import contextmanager
from pathlib import Path
import shutil
from threading import Condition
import time
from unittest.mock import patch
from uuid import uuid4

from dashboard_components.alert_backend import AlertBackend


class RecordingPlayer:
    available = True

    def __init__(self):
        self.events = []
        self.condition = Condition()

    def play(self, bells):
        with self.condition:
            self.events.append(bells)
            self.condition.notify_all()

    def wait_for(self, expected, timeout=5):
        end = time.monotonic() + timeout
        with self.condition:
            while self.events != expected and time.monotonic() < end:
                self.condition.wait(max(0, end - time.monotonic()))
            assert self.events == expected, (self.events, expected)


@contextmanager
def isolated_backend(dashboard, client_factory, interval=.05):
    root = Path(__file__).resolve().parents[1] / 'data'
    folder = root / ('test-alert-backend-' + uuid4().hex)
    folder.mkdir()
    player = RecordingPlayer()
    backend = AlertBackend(folder / 'alerts.sqlite3', client_factory, player, interval=interval)
    with patch.object(dashboard, 'backend', backend), patch.object(dashboard, 'native_alert_sound', player):
        backend.start()
        try:
            yield backend
        finally:
            backend.stop()
            if folder.resolve().parent != root.resolve():
                raise RuntimeError('Unsafe test cleanup path')
            shutil.rmtree(folder)
