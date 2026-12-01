"""Runtime configuration. Everything comes from env vars; nothing is hardcoded.

Nothing in this module makes a network call, so constructing a ``Config`` or calling ``provider_status``
never spends credits.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

# agents/linkedin-data/ : the package's project root. Relative cache paths resolve against it, never the cwd.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CACHE_DIR = PROJECT_ROOT / ".cache" / "socialfetch"

DEFAULT_MAX_CREDITS = 80          # conservative per-run cap; the default search estimates at 75
MAX_HTTP_TIMEOUT_S = 10.0         # per request (connect + read)
DEFAULT_RUN_TIMEOUT_S = 60.0      # wall-clock budget for one find_usc_alumni run, waits included


class ConfigError(RuntimeError):
    """Live mode was requested without the settings it needs. The message never contains a secret."""

    code = "not_configured"


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    try:
        return int(raw) if raw not in (None, "") else default
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    try:
        return float(raw) if raw not in (None, "") else default
    except ValueError:
        return default


def resolve_cache_dir(raw: str | os.PathLike | None = None) -> Path:
    """One cache root, independent of the current working directory.

    ``PATHWISE_CACHE_DIR`` may be absolute or relative; a relative value is taken relative to
    ``agents/linkedin-data/`` (not the cwd). Unset means ``agents/linkedin-data/.cache/socialfetch``.
    """
    raw = os.environ.get("PATHWISE_CACHE_DIR") if raw is None else raw
    if raw in (None, ""):
        return DEFAULT_CACHE_DIR
    p = Path(raw).expanduser()
    return (p if p.is_absolute() else PROJECT_ROOT / p).resolve()


@dataclass
class Config:
    # Secret: read from the environment only, never commit it, never print it.
    api_key: str | None = field(default_factory=lambda: os.environ.get("SOCIALFETCH_API_KEY") or None, repr=False)
    base_url: str = field(default_factory=lambda: os.environ.get("SOCIALFETCH_BASE_URL", "https://api.socialfetch.dev"))

    # "mock" (default, free, offline) or "live" (spends credits). Live must be opted into explicitly.
    mode: str = field(default_factory=lambda: os.environ.get("PATHWISE_LINKEDIN_MODE", "mock"))

    cache_dir: Path = field(default_factory=resolve_cache_dir)
    # Cache TTLs in seconds. Expired entries are ignored, NOT deleted: use --clear-cache to remove personal data.
    ttl_search: int = field(default_factory=lambda: _env_int("PATHWISE_TTL_SEARCH", 7 * 86400))
    ttl_profile: int = field(default_factory=lambda: _env_int("PATHWISE_TTL_PROFILE", 30 * 86400))
    ttl_lookup: int = field(default_factory=lambda: _env_int("PATHWISE_TTL_LOOKUP", 365 * 86400))

    # Hard ceiling on credits a single pipeline run may spend (live mode only).
    max_credits_per_run: int = field(default_factory=lambda: _env_int("PATHWISE_MAX_CREDITS", DEFAULT_MAX_CREDITS))

    timeout_s: float = field(default_factory=lambda: min(_env_float("PATHWISE_HTTP_TIMEOUT", MAX_HTTP_TIMEOUT_S),
                                                          MAX_HTTP_TIMEOUT_S))
    max_retries: int = 2              # so at most 3 attempts per request
    max_retry_wait_s: float = 20.0    # longest single Retry-After/backoff we will sleep through
    run_timeout_s: float = field(default_factory=lambda: _env_float("PATHWISE_RUN_TIMEOUT", DEFAULT_RUN_TIMEOUT_S))

    def __post_init__(self) -> None:
        self.cache_dir = resolve_cache_dir(self.cache_dir)
        self.timeout_s = min(float(self.timeout_s), MAX_HTTP_TIMEOUT_S)

    @property
    def key_present(self) -> bool:
        return bool(self.api_key)

    def require_key(self) -> str:
        if not self.api_key:
            raise ConfigError(
                "SOCIALFETCH_API_KEY is not set. Put it in your environment (see .env.example) "
                "or run in mock mode (PATHWISE_LINKEDIN_MODE=mock)."
            )
        return self.api_key


def provider_status(config: Config | None = None) -> dict:
    """Configuration flags for a health endpoint. Makes no network call and spends no credits.

    The account balance is never known locally (SocialFetch reports spend per call, not a balance we
    can read for free), so it is always reported as unknown.
    """
    c = config or Config()
    return {
        "mode": c.mode,
        "live": c.mode == "live",
        "key_present": c.key_present,
        "configured": c.mode != "live" or c.key_present,
        "max_credits_per_run": c.max_credits_per_run,
        "cache_dir": str(c.cache_dir),
        "account_balance": None,
        "account_balance_known": False,
    }
