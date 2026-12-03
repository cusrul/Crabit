"""Temporary workshop candidate stages and their cleanup ownership."""

from __future__ import annotations

import re
import shutil
import threading
from collections.abc import MutableMapping
from pathlib import Path

STAGE_NAME = re.compile(r"version-[0-9a-f]{12}\Z")
DEFAULT_LIMIT = 8
_REFERENCE_KEYS = ("receipt", "published", "archived", "release")


class CandidateStore(MutableMapping):
    def __init__(self, root, *, limit=DEFAULT_LIMIT):
        self.root = Path(root)
        self.limit = max(0, int(limit))
        self.released = set()
        self._items = {}
        self._pinned = {}
        self._handed_out = set()
        self._releasing = set()
        self._pending_cleanup = {}
        self._lock = threading.RLock()

    def __getitem__(self, version):
        with self._lock:
            return self._items[version]

    def __setitem__(self, version, candidate):
        with self._lock:
            self._items[version] = candidate

    def __delitem__(self, version):
        with self._lock:
            del self._items[version]
            self._forget_locked(version)

    def __iter__(self):
        with self._lock:
            return iter(tuple(self._items))

    def __len__(self):
        with self._lock:
            return len(self._items)

    def __contains__(self, version):
        with self._lock:
            return version in self._items

    def __eq__(self, other):
        with self._lock:
            items = dict(self._items)
        if isinstance(other, CandidateStore):
            with other._lock:
                return items == dict(other._items)
        if isinstance(other, dict):
            return items == other
        return NotImplemented

    def __repr__(self):
        with self._lock:
            return f"CandidateStore({self.root!r}, {self._items!r})"

    def pin(self, version):
        with self._lock:
            if version not in self._items or version in self._releasing:
                return False
            self._pinned[version] = self._pinned.get(version, 0) + 1
            return True

    def unpin(self, version):
        with self._lock:
            count = self._pinned.get(version, 0)
            if count <= 1:
                self._pinned.pop(version, None)
            else:
                self._pinned[version] = count - 1

    def pinned(self, version):
        with self._lock:
            return bool(self._pinned.get(version))

    def mark_handed_out(self, version):
        with self._lock:
            if version not in self._items:
                return False
            self._handed_out.add(version)
            return True

    def can_admit(self, protected=()):
        with self._lock:
            if self._pending_cleanup:
                return False
            if len(self._items) < self.limit:
                return True
            needed = len(self._items) + 1 - self.limit
            return self._reclaimable_locked(set(protected), referenced=True) >= needed

    def reclaim(self, protected=()):
        protected = set(protected)
        evicted = []
        with self._lock:
            self._retry_pending_cleanup_locked()
            excess = len(self._items) - self.limit
            if excess <= 0:
                return evicted
            for allow_referenced in (False, True):
                for version, candidate in list(self._items.items()):
                    if excess <= 0:
                        break
                    if (
                        version in protected
                        or version in self._pinned
                        or version in self._handed_out
                        or version in self._releasing
                        or (not allow_referenced and self._referenced(candidate))
                    ):
                        continue
                    if self._discard_locked(version):
                        evicted.append(version)
                        excess -= 1
                if excess <= 0:
                    break
        return evicted

    def begin_release(self, version):
        with self._lock:
            if version not in self._items:
                return None, "missing"
            if version in self._releasing:
                return None, "releasing"
            if self._pinned.get(version):
                return None, "pinned"
            self._releasing.add(version)
            return self._items[version], None

    def abort_release(self, version):
        with self._lock:
            self._releasing.discard(version)

    def finish_release(self, version):
        with self._lock:
            candidate = self._items.pop(version, None)
            self._forget_locked(version)
            return candidate

    def discard_all(self):
        removed = []
        with self._lock:
            for version in list(self._items):
                if self._discard_locked(version):
                    removed.append(version)
            self._retry_pending_cleanup_locked()
        return removed

    def discard(self, version):
        with self._lock:
            return self._discard_locked(version, track_cleanup=True)

    def pending_cleanup_count(self):
        with self._lock:
            return len(self._pending_cleanup)

    def retry_pending_cleanup(self):
        with self._lock:
            return self._retry_pending_cleanup_locked()

    def clear(self):
        self.discard_all()

    @staticmethod
    def _referenced(candidate):
        return any(candidate.get(key) is not None for key in _REFERENCE_KEYS)

    def _reclaimable_locked(self, protected, *, referenced):
        count = 0
        for version, candidate in self._items.items():
            if (
                version in protected
                or version in self._pinned
                or version in self._handed_out
                or version in self._releasing
                or (not referenced and self._referenced(candidate))
            ):
                continue
            count += 1
        return count

    def _forget_locked(self, version):
        self._pinned.pop(version, None)
        self._handed_out.discard(version)
        self._releasing.discard(version)

    def _owned(self, stage):
        return stage.parent == self.root and STAGE_NAME.fullmatch(stage.name) is not None

    def _discard_locked(self, version, *, track_cleanup=False):
        candidate = self._items.get(version)
        if candidate is None:
            return False
        try:
            stage = Path(candidate["stage"])
        except (KeyError, TypeError):
            self._items.pop(version, None)
            self._forget_locked(version)
            return True
        owned = self._owned(stage)
        self._items.pop(version, None)
        self._forget_locked(version)
        if not owned:
            return True
        if not track_cleanup:
            shutil.rmtree(stage, ignore_errors=True)
            return True
        try:
            shutil.rmtree(stage)
        except FileNotFoundError:
            return True
        except OSError:
            self._pending_cleanup[version] = stage
            return False
        return True

    def _retry_pending_cleanup_locked(self):
        failed = []
        for version, stage in list(self._pending_cleanup.items()):
            if not self._owned(stage):
                self._pending_cleanup.pop(version, None)
                continue
            try:
                shutil.rmtree(stage)
            except FileNotFoundError:
                self._pending_cleanup.pop(version, None)
            except OSError:
                failed.append(version)
            else:
                self._pending_cleanup.pop(version, None)
        return failed
