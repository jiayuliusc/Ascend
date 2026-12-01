"""Tiny file-backed JSON cache keyed by (endpoint, params). Saves paid API calls on re-runs.

The cache stores personal profile data. Keep `.cache/` out of git and delete it when the demo ends.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any


class FileCache:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def key(endpoint: str, params: dict[str, Any]) -> str:
        canon = json.dumps({"e": endpoint, "p": {k: params[k] for k in sorted(params)}}, sort_keys=True)
        return hashlib.sha256(canon.encode()).hexdigest()

    def _path(self, key: str) -> Path:
        return self.root / key[:2] / f"{key}.json"

    def get(self, endpoint: str, params: dict[str, Any], ttl_s: int) -> Any | None:
        p = self._path(self.key(endpoint, params))
        if not p.exists():
            return None
        try:
            entry = json.loads(p.read_text())
        except (OSError, json.JSONDecodeError):
            return None
        if time.time() - entry.get("stored_at", 0) > ttl_s:
            return None
        return entry["body"]

    def set(self, endpoint: str, params: dict[str, Any], body: Any) -> None:
        p = self._path(self.key(endpoint, params))
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps({"stored_at": time.time(), "endpoint": endpoint, "body": body}))
        tmp.replace(p)

    def clear(self) -> int:
        n = 0
        for f in self.root.rglob("*.json"):
            f.unlink()
            n += 1
        return n
