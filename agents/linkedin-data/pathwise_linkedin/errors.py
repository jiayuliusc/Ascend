"""Normalized retrieval errors.

Every failure the pipeline can hit (provider HTTP status, socket timeout, malformed body, local credit cap,
run deadline, missing configuration) becomes one ``RetrievalError`` entry in ``result["errors"]``:

    {code, http_status, endpoint, stage, message, request_id, blocking, retryable, retry_after_s, provider_code}

``message`` is always one of the fixed strings below, never the provider's own text or body, so it cannot
leak a key, query params or personal data.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any

STAGES = ("config", "school_lookup", "company_lookup", "people_search", "profile_enrichment")

ENDPOINT_STAGE = {
    "/v2/linkedin/schools/search": "school_lookup",
    "/v2/linkedin/organizations/resolve": "company_lookup",
    "/v2/linkedin/organizations/search": "company_lookup",
    "/v2/linkedin/people/search": "people_search",
    "/v2/linkedin/profiles": "profile_enrichment",
}

# Provider error codes that mean "the account cannot pay". SocialFetch has been seen to send
# insufficient_credits with 402 and with 429, so the code wins over the status: never retried.
BILLING_CODES = {"insufficient_credits", "payment_history_required", "payment_required", "credits_exhausted",
                 "quota_exceeded", "billing_required"}
AUTH_CODES = {"unauthorized", "invalid_api_key", "api_key_invalid", "missing_api_key", "unauthenticated",
              "api_key_revoked"}
RETRYABLE_STATUS = {429, 500, 502, 503, 504}

# code -> (safe message, retryable, always blocking)
_CATALOG: dict[str, tuple[str, bool, bool]] = {
    "auth_failed": ("The data provider rejected the API key.", False, True),
    "forbidden": ("The data provider refused access to this endpoint for this key.", False, True),
    "insufficient_credits": ("The data provider account has no credits left for this call.", False, True),
    "payment_required": ("The data provider requires payment or billing history for this call.", False, True),
    "rate_limited": ("The data provider is rate limiting requests. Try again later.", True, True),
    "upstream_unavailable": ("The data provider returned a server error.", True, False),
    "timeout": ("The data provider did not answer in time.", True, False),
    "network_error": ("Could not reach the data provider.", True, False),
    "malformed_response": ("The data provider returned a response that could not be read.", False, False),
    "bad_request": ("The data provider rejected the request parameters.", False, False),
    "not_found": ("The data provider has no such resource.", False, False),
    "http_error": ("The data provider returned an unexpected error status.", False, False),
    "budget_exhausted": ("The per-run credit cap was reached before this call; it was not sent.", False, True),
    "run_deadline_exceeded": ("The run's time limit was reached; remaining calls were not sent.", True, True),
    "not_configured": ("Live retrieval is not configured (SOCIALFETCH_API_KEY is not set).", False, True),
    "not_cached": ("Cache-only mode: this response was never cached, so it cannot be replayed.", False, True),
    "school_not_resolved": ("Could not resolve USC's LinkedIn school ID, so no search was run.", False, True),
    "internal_error": ("Unexpected internal error in the LinkedIn module.", False, True),
}

_SAFE_CODE = re.compile(r"^[a-z0-9_.-]{1,60}$")


def safe_provider_code(code: Any) -> str | None:
    c = str(code or "").strip().lower()
    return c if _SAFE_CODE.match(c) else None


def normalize_http(status: int, provider_code: str | None) -> str:
    """(HTTP status, provider code) -> normalized code."""
    pc = provider_code or ""
    if pc in BILLING_CODES:
        return "payment_required" if pc in {"payment_history_required", "payment_required", "billing_required"} \
            else "insufficient_credits"
    if status == 401 or pc in AUTH_CODES:
        return "auth_failed"
    if status == 402:
        return "payment_required"
    if status == 403:
        return "forbidden"
    if status == 429:
        return "rate_limited"
    if status in (500, 502, 503, 504) or 500 <= status <= 599:
        return "upstream_unavailable"
    if status == 400 or status == 422:
        return "bad_request"
    if status == 404:
        return "not_found"
    return "http_error"


def is_retryable_http(status: int, provider_code: str | None) -> bool:
    return status in RETRYABLE_STATUS and normalize_http(status, provider_code) in ("rate_limited", "upstream_unavailable")


class SocialFetchError(RuntimeError):
    """A failed provider call. ``status`` is the HTTP status (0 when there was no HTTP response),
    ``code`` the provider's own error code when it sent a safe one, ``kind`` the normalized code."""

    def __init__(self, status: int, code: str, message: str | None = None, request_id: str | None = None, *,
                 endpoint: str | None = None, kind: str | None = None, retryable: bool | None = None,
                 retry_after_s: float | None = None):
        self.status, self.code, self.request_id = int(status or 0), code, request_id
        self.endpoint = endpoint
        self.kind = kind or (code if code in _CATALOG else normalize_http(self.status, safe_provider_code(code)))
        self.retryable = _CATALOG.get(self.kind, ("", False, False))[1] if retryable is None else retryable
        self.retry_after_s = retry_after_s
        # Never include params, URLs, keys or provider bodies in the string form.
        text = message or _CATALOG.get(self.kind, ("Provider error.",))[0]
        super().__init__(f"[{self.status} {code}] {text}" + (f" (requestId={request_id})" if request_id else ""))


class BudgetExceeded(RuntimeError):
    """The next call would push this run past its credit cap. Raised BEFORE any request is sent."""

    def __init__(self, message: str, *, endpoint: str | None = None, needed: int | None = None,
                 cap: int | None = None, used: int | None = None):
        super().__init__(message)
        self.endpoint, self.needed, self.cap, self.used = endpoint, needed, cap, used


@dataclass
class RetrievalError:
    code: str
    stage: str
    message: str
    blocking: bool
    retryable: bool = False
    http_status: int | None = None
    endpoint: str | None = None
    request_id: str | None = None
    retry_after_s: float | None = None
    provider_code: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# Codes that stop every further provider call in the run, whatever stage they happen in.
RUN_STOPPING = {"auth_failed", "forbidden", "insufficient_credits", "payment_required", "rate_limited",
                "budget_exhausted", "run_deadline_exceeded", "not_configured", "not_cached"}


def to_retrieval_error(exc: BaseException, stage: str, *, blocking: bool | None = None) -> RetrievalError:
    from .config import ConfigError  # local import: config has no dependency on this module

    if isinstance(exc, BudgetExceeded):
        code, http, endpoint, rid, ra, pc = "budget_exhausted", None, exc.endpoint, None, None, None
        retryable = False
    elif isinstance(exc, ConfigError):
        code, http, endpoint, rid, ra, pc, retryable = "not_configured", None, None, None, None, None, False
    elif isinstance(exc, SocialFetchError):
        code = exc.kind if exc.kind in _CATALOG else "http_error"
        http = exc.status or None
        endpoint, rid, ra = exc.endpoint, _safe_request_id(exc.request_id), exc.retry_after_s
        pc = safe_provider_code(exc.code) if exc.code not in _CATALOG else None
        retryable = exc.retryable
    else:
        code, http, endpoint, rid, ra, pc, retryable = "internal_error", None, None, None, None, None, False
    msg, _, always_blocking = _CATALOG[code]
    if blocking is None:
        blocking = always_blocking or code in RUN_STOPPING
    return RetrievalError(code=code, stage=stage, message=msg, blocking=blocking, retryable=retryable,
                          http_status=http, endpoint=endpoint, request_id=rid,
                          retry_after_s=None if ra is None else round(float(ra), 3), provider_code=pc)


def make_error(code: str, stage: str, *, blocking: bool | None = None, **kw) -> RetrievalError:
    msg, retryable, always_blocking = _CATALOG[code]
    return RetrievalError(code=code, stage=stage, message=msg, retryable=retryable,
                          blocking=always_blocking if blocking is None else blocking, **kw)


_REQ_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")


def _safe_request_id(rid: Any) -> str | None:
    rid = str(rid) if rid is not None else ""
    return rid if _REQ_ID.match(rid) else None
