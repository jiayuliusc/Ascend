"""Runtime configuration. Everything comes from env vars; nothing is hardcoded."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

# agents/linkedin-data/ — relative cache paths resolve here, never against the caller's working directory.
PACKAGE_ROOT = Path(__file__).resolve().parent.parent

# A brand-new SocialFetch account gets 100 free credits, of which only 25 (~5 profiles) can be spent on
# /v2/linkedin/profiles until a payment method is on file. Defaults are sized to fit inside that.
FREE_TIER_CREDITS = 100
FREE_TIER_PROFILE_LOOKUPS = 5


def _cache_dir() -> Path:
    p = Path(os.environ.get("PATHWISE_CACHE_DIR") or ".cache")
    return p if p.is_absolute() else PACKAGE_ROOT / p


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

    cache_dir: Path = field(default_factory=_cache_dir)
    # Cache TTLs in seconds. Profiles change slowly; a demo can reuse them for weeks.
    ttl_search: int = field(default_factory=lambda: _env_int("PATHWISE_TTL_SEARCH", 7 * 86400))
    ttl_profile: int = field(default_factory=lambda: _env_int("PATHWISE_TTL_PROFILE", 30 * 86400))
    ttl_lookup: int = field(default_factory=lambda: _env_int("PATHWISE_TTL_LOOKUP", 365 * 86400))

    # Hard ceiling on credits a single pipeline run may spend (live mode only).
    max_credits_per_run: int = field(default_factory=lambda: _env_int("PATHWISE_MAX_CREDITS", 80))

    timeout_s: int = 10
    max_retries: int = 3   # 429 only; 5xx and network errors are retried once

    @property
    def is_live(self) -> bool:
        return self.mode == "live"

    def key_status(self) -> dict:
        """Booleans only: safe to expose on a health endpoint. Never returns the key itself."""
        key = self.api_key or ""
        return {"mode": self.mode, "key_present": bool(key), "key_format_ok": key.startswith("sfk_")}

    def require_key(self) -> str:
        if not self.api_key:
            raise ConfigError(
                "Live mode is on but there's no SocialFetch key yet. Paste one into backend/.env, or switch "
                "PATHWISE_LINKEDIN_MODE to mock"
            )
        if not self.api_key.startswith("sfk_"):
            raise ConfigError("That doesn't look like a SocialFetch key, they start with sfk_")
        return self.api_key


class ConfigError(RuntimeError):
    """Misconfiguration the user must fix (missing/invalid key). Message never contains the key."""
