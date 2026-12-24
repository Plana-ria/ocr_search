"""Thread-safe progress snapshots for GUI search requests."""
from __future__ import annotations

from threading import Lock
from time import monotonic


class IndexProgress:
    def __init__(self):
        self._lock = Lock()
        self._items = {}

    @staticmethod
    def valid(key: str) -> bool:
        return bool(key) and len(key) <= 80 and key.replace("-", "").isalnum()

    def update(self, key: str, phase: str, completed: int = 0, total: int = 0, device: str | None = None):
        if not self.valid(key):
            return
        now = monotonic()
        with self._lock:
            if key not in self._items and len(self._items) >= 128:
                oldest = min(self._items, key=lambda k: self._items[k][0])
                del self._items[oldest]
            previous = self._items.get(key)
            if device is None and previous:
                device = previous[1].get("device")
            self._items[key] = (now, {
                "phase": phase, "completed": completed, "total": total, "device": device,
            })

    def snapshot(self, key: str) -> dict:
        with self._lock:
            item = self._items.get(key)
            if not item or monotonic() - item[0] > 3600:
                self._items.pop(key, None)
                return {"phase": "waiting", "completed": 0, "total": 0}
            return dict(item[1])
