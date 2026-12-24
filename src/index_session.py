"""Track index verification for the lifetime of the application."""
from __future__ import annotations

from threading import Lock


class IndexSession:
    def __init__(self):
        self._lock = Lock()
        self._generations = {}
        self._verified = {}
        self._updating = {}

    def invalidate(self, root):
        key = str(root)
        with self._lock:
            self._generations[key] = self._generations.get(key, 0) + 1

    def begin_update(self, root):
        key = str(root)
        with self._lock:
            self._updating[key] = self._updating.get(key, 0) + 1
            self._generations[key] = self._generations.get(key, 0) + 1

    def end_update(self, root):
        key = str(root)
        with self._lock:
            self._updating[key] = max(0, self._updating.get(key, 0) - 1)
            self._generations[key] = self._generations.get(key, 0) + 1

    def generation(self, root):
        with self._lock:
            return self._generations.get(str(root), 0)

    def verified(self, root, index, generation):
        key = str(root), str(index)
        with self._lock:
            item = self._verified.get(key)
            if not self._updating.get(key[0], 0) and item and item[0] == generation == self._generations.get(key[0], 0):
                return dict(item[1])
        return None

    def remember(self, root, index, generation, stats):
        key = str(root), str(index)
        with self._lock:
            if not self._updating.get(key[0], 0) and generation == self._generations.get(key[0], 0):
                self._verified[key] = generation, dict(stats)


index_session = IndexSession()
