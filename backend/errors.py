"""Structured, user-safe API errors and provider-failure normalization.

Every intentional failure is an `ApiError` carrying an HTTP status, a stable `code`, a safe
message and optional details. The server turns it into
`{"detail": message, "error": {"code", "message", "retryable", "details"}}` — `detail` stays a
string so older clients keep working.
"""

from __future__ import annotations

import re


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, *, retryable: bool = False, details: dict | None = None):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message
        self.retryable, self.details = retryable, details or {}

    def body(self) -> dict:
        return {
            "detail": self.message,
            "error": {"code": self.code, "message": self.message, "retryable": self.retryable, "details": self.details},
        }


# Backwards-compatible name used by older call sites/tests: a user-facing 422.
class BridgeError(ApiError):
    def __init__(self, message: str, code: str = "invalid_request", status: int = 422, **kw):
        super().__init__(status, code, message, **kw)


_SECRETISH = [
    (re.compile(r"\s*\|\s*/v2/\S+\s+params=\{.*?\}", re.S), ""),
    (re.compile(r"\s*\(requestId=[^)]*\)"), ""),
    (re.compile(r"(api[_-]?key|token|authorization)\s*[=:]\s*\S+", re.I), r"\1=[redacted]"),
]


def safe_text(text: str, limit: int = 300) -> str:
    """Strip request params, request IDs and anything key-like from provider messages."""
    text = str(text or "")
    for pattern, repl in _SECRETISH:
        text = pattern.sub(repl, text)
    return text.strip()[:limit]


def provider_error(exc: Exception, provider: str = "linkedin") -> ApiError | None:
    """Map a known provider/config/budget failure to an intentional non-500 ApiError."""
    from pathwise_linkedin.client import BudgetExceeded, SocialFetchError

    if isinstance(exc, BudgetExceeded):
        return ApiError(
            402, "provider_budget_exhausted",
            "the alumni search hit its credit budget before finding results. raise PATHWISE_MAX_CREDITS or try again later.",
            details={"provider": provider},
        )
    if isinstance(exc, SocialFetchError):
        status, code = getattr(exc, "status", 0), getattr(exc, "code", "")
        if status in (401, 403):
            return ApiError(502, "provider_auth_failed", "the alumni data provider rejected our credentials. check SOCIALFETCH_API_KEY.",
                            details={"provider": provider, "upstream_status": status})
        if status == 402 or code in ("insufficient_credits", "payment_history_required"):
            return ApiError(402, "provider_budget_exhausted", "the alumni data provider is out of credits.",
                            details={"provider": provider, "upstream_status": status})
        if code == "not_cached":
            return ApiError(503, "provider_not_cached", "that search isn't in the offline cache.", details={"provider": provider})
        if status == 429:
            return ApiError(503, "provider_rate_limited", "the alumni data provider is rate limiting us. try again in a minute.",
                            retryable=True, details={"provider": provider, "upstream_status": status})
        if status == 400:
            return ApiError(422, "provider_rejected_query", "the alumni data provider couldn't run that search. try a broader role.",
                            details={"provider": provider, "upstream_status": status})
        return ApiError(503, "provider_unavailable", "the alumni data provider didn't answer. try again.",
                        retryable=True, details={"provider": provider, "upstream_status": status, "reason": safe_text(code, 60)})
    if isinstance(exc, RuntimeError):
        msg = str(exc)
        if "SOCIALFETCH_API_KEY" in msg or "PATHWISE_USC_SCHOOL_IDS" in msg or "school ID" in msg:
            return ApiError(503, "provider_not_configured", "live alumni search isn't configured on this server. "
                            "set SOCIALFETCH_API_KEY or run in mock mode.", details={"provider": provider})
    return None
