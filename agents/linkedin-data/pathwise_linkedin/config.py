"""Runtime configuration. Everything comes from env vars; nothing is hardcoded."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    return int(raw) if raw not in (None, "") else default


@dataclass
class Config:
    # Secret: read from the environment only, never commit it.
    api_key: str | None = field(default_factory=lambda: os.environ.get("SOCIALFETCH_API_KEY") or None)
    base_url: str = field(default_factory=lambda: os.environ.get("SOCIALFETCH_BASE_URL", "https://api.socialfetch.dev"))

    # "mock" (default, free, offline) or "live" (spends credits). Live must be opted into explicitly.
    mode: str = field(default_factory=lambda: os.environ.get("PATHWISE_LINKEDIN_MODE", "mock"))

    cache_dir: Path = field(default_factory=lambda: Path(os.environ.get("PATHWISE_CACHE_DIR", ".cache/socialfetch")))
    # Cache TTLs in seconds. Profiles change slowly; a demo can reuse them for weeks.
    ttl_search: int = field(default_factory=lambda: _env_int("PATHWISE_TTL_SEARCH", 7 * 86400))
    ttl_profile: int = field(default_factory=lambda: _env_int("PATHWISE_TTL_PROFILE", 30 * 86400))
    ttl_lookup: int = field(default_factory=lambda: _env_int("PATHWISE_TTL_LOOKUP", 365 * 86400))

    # Hard ceiling on credits a single pipeline run may spend (live mode only).
    max_credits_per_run: int = field(default_factory=lambda: _env_int("PATHWISE_MAX_CREDITS", 150))

    timeout_s: int = 30
    max_retries: int = 4

    def require_key(self) -> str:
        if not self.api_key:
            raise RuntimeError(
                "SOCIALFETCH_API_KEY is not set. Put it in your environment (see .env.example) "
                "or run in mock mode (PATHWISE_LINKEDIN_MODE=mock)."
            )
        return self.api_key
