"""Tiny file-backed JSON cache keyed by (endpoint, params). Saves paid API calls on re-runs.

Only successful, non-stale responses are written, one file per response, as soon as each call returns.
An interrupted run therefore keeps everything it already paid for, and the next run reuses it.

The cache stores personal profile data. TTL expiry only makes an entry ignored; it does NOT delete the
file. Delete the cache when a demo ends (``python -m pathwise_linkedin --clear-cache``).
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any, Iterable

_ENTRY = re.compile(r"^[0-9a-f]{64}\.(json|tmp)$")


class FileCache:
    def __init__(self, root: Path, legacy_roots: Iterable[Path] = ()):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        # Read-only fallbacks for entries written by older versions (e.g. the doubly nested
        # .cache/socialfetch/socialfetch). A legacy hit is copied into ``root``.
        self.legacy_roots = [Path(r) for r in legacy_roots if Path(r).resolve() != self.root.resolve()]

    @staticmethod
    def key(endpoint: str, params: dict[str, Any]) -> str:
        canon = json.dumps({"e": endpoint, "p": {k: params[k] for k in sorted(params)}}, sort_keys=True)
        return hashlib.sha256(canon.encode()).hexdigest()

    @staticmethod
    def _path_in(root: Path, key: str) -> Path:
        return root / key[:2] / f"{key}.json"

    def _path(self, key: str) -> Path:
        return self._path_in(self.root, key)

    @staticmethod
    def _read(p: Path, ttl_s: int) -> Any | None:
        if not p.exists():
            return None
        try:
            entry = json.loads(p.read_text())
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(entry, dict) or "body" not in entry:
            return None
        if time.time() - entry.get("stored_at", 0) > ttl_s:
            return None
        return entry

    def get(self, endpoint: str, params: dict[str, Any], ttl_s: int) -> Any | None:
        k = self.key(endpoint, params)
        entry = self._read(self._path(k), ttl_s)
        if entry is not None:
            return entry["body"]
        for legacy in self.legacy_roots:
            entry = self._read(self._path_in(legacy, k), ttl_s)
            if entry is not None:
                self._write(k, entry)
                return entry["body"]
        return None

    def has(self, endpoint: str, params: dict[str, Any], ttl_s: int) -> bool:
        """True if a fresh entry exists. Never copies or mutates anything."""
        k = self.key(endpoint, params)
        return any(self._read(self._path_in(r, k), ttl_s) is not None for r in [self.root, *self.legacy_roots])

    def _write(self, key: str, entry: dict) -> None:
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(entry))
        tmp.replace(p)

    def set(self, endpoint: str, params: dict[str, Any], body: Any) -> None:
        self._write(self.key(endpoint, params), {"stored_at": time.time(), "endpoint": endpoint, "body": body})

    def clear(self) -> int:
        """Delete every cached response (including expired ones and legacy locations). Returns files removed."""
        n = 0
        for root in [self.root, *self.legacy_roots]:
            if not root.exists():
                continue
            # Only files this cache wrote: <root>/<2 hex>/<64 hex>.json|.tmp (and the mock/legacy subfolders).
            for f in list(root.rglob("*.json")) + list(root.rglob("*.tmp")):
                if _ENTRY.match(f.name) and f.parent.name == f.name[:2]:
                    f.unlink(missing_ok=True)
                    n += 1
            for d in sorted((p for p in root.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
                try:
                    d.rmdir()  # only succeeds when empty
                except OSError:
                    pass
        self.root.mkdir(parents=True, exist_ok=True)
        return n
