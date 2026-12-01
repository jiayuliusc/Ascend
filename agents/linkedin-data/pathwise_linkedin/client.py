"""SocialFetch adapter.

Three implementations share one interface so the rest of the pipeline never knows which it is talking to:

* ``SocialFetchClient``: real HTTP calls to https://api.socialfetch.dev (spends credits).
* ``CacheOnlyClient``: replays responses cached by earlier live runs (no key, no network, 0 credits).
* ``MockSocialFetchClient``: serves invented profiles from ``fixtures/`` (free, offline, no key).

Endpoints used (from https://www.socialfetch.dev/docs, checked 2026-12-01; list prices, estimates only):

  GET /v2/linkedin/schools/search          keyword, cursor                       3 credits
  GET /v2/linkedin/organizations/resolve   slug -> liveOrganizationId            3 credits
  GET /v2/linkedin/organizations/search    keyword                               8 credits
  GET /v2/linkedin/people/search           title, currentCompany + school (both
                                           comma-separated NUMERIC LinkedIn IDs,
                                           max 20; names are rejected with 400),
                                           count<=50, start/cursor ...            8 credits / page
  GET /v2/linkedin/profiles                handle | entityId                     5 credits

Auth is the ``x-api-key`` header. Responses are ``{data, meta}`` and ``meta.creditsCharged`` is the source of
truth for spend. Errors are ``{error: {code, message, requestId}}``; only ``code`` and ``requestId`` are kept
(after sanitizing), never the provider's message or body.
"""
from __future__ import annotations

import email.utils
import http.client
import json
import math
import random
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol

from .cache import FileCache
from .config import Config, ConfigError
from .errors import (ENDPOINT_STAGE, STAGES, BudgetExceeded, SocialFetchError, _safe_request_id,
                     is_retryable_http, normalize_http, safe_provider_code)

__all__ = ["CREDIT_COST", "SocialFetchError", "BudgetExceeded", "ConfigError", "Usage", "LinkedInSource",
           "SocialFetchClient", "CacheOnlyClient", "MockSocialFetchClient", "make_client", "parse_retry_after"]

# Published list prices, used only for pre-flight estimates and the pre-call cap check.
# Real spend comes from meta.creditsCharged.
CREDIT_COST = {
    "/v2/linkedin/schools/search": 3,
    "/v2/linkedin/organizations/search": 8,
    "/v2/linkedin/organizations/resolve": 3,
    "/v2/linkedin/people/search": 8,
    "/v2/linkedin/profiles": 5,
}

RETRYABLE_STATUS = {429, 500, 502, 503, 504}
_MAX_ERROR_BODY = 4096  # bytes of an error body we parse for {error: {code, requestId}}; never stored


def parse_retry_after(value: str | None, now: float | None = None) -> float | None:
    """Seconds to wait from a Retry-After header: delta-seconds ("7") or an HTTP-date
    ("Wed, 21 Oct 2026 07:28:00 GMT"). Past dates give 0. Unparseable values give None (use backoff)."""
    if value is None:
        return None
    v = str(value).strip()
    if not v:
        return None
    try:
        secs = float(v)
    except ValueError:
        try:
            dt = email.utils.parsedate_to_datetime(v)
        except (TypeError, ValueError, IndexError):
            return None
        if dt is None:
            return None
        if dt.tzinfo is None:  # RFC 9110 dates are GMT
            import datetime as _dt
            dt = dt.replace(tzinfo=_dt.timezone.utc)
        now = time.time() if now is None else now
        return max(0.0, dt.timestamp() - now)
    if math.isnan(secs):
        return None
    return max(0.0, secs)  # may be inf: the caller turns "too long" into a retryable error


@dataclass
class StageUsage:
    attempts: int = 0            # HTTP requests actually sent (retries included)
    successful_calls: int = 0    # 2xx responses that parsed
    failed_calls: int = 0        # requests that ended in an error after retries
    cache_hits: int = 0
    credits_charged: int = 0     # sum of meta.creditsCharged
    unreported_charge_calls: int = 0  # responses with no readable creditsCharged (malformed, missing meta)

    def to_dict(self) -> dict[str, int]:
        return dict(vars(self))


@dataclass
class Usage:
    api_calls: int = 0           # successful provider calls (kept for backwards compatibility)
    cache_hits: int = 0
    credits_used: int = 0        # actual spend: sum of meta.creditsCharged
    request_ids: list[str] = field(default_factory=list)
    unreported_charge_estimate: int = 0  # list price of calls whose meta.creditsCharged was unreadable
    stages: dict[str, StageUsage] = field(default_factory=lambda: {s: StageUsage() for s in STAGES if s != "config"})

    def stage(self, endpoint: str) -> StageUsage:
        return self.stages.setdefault(ENDPOINT_STAGE.get(endpoint, "people_search"), StageUsage())

    @property
    def attempts(self) -> int:
        return sum(s.attempts for s in self.stages.values())

    @property
    def unreported_charge_calls(self) -> int:
        return sum(s.unreported_charge_calls for s in self.stages.values())


class LinkedInSource(Protocol):
    """The adapter interface the pipeline depends on."""

    source_name: str
    usage: Usage

    def search_schools(self, keyword: str) -> list[dict[str, Any]]: ...

    def resolve_organization(self, slug: str) -> str | None: ...

    def search_organizations(self, keyword: str) -> list[dict[str, Any]]: ...

    def search_people(self, *, title: str | None = None, current_company: str | None = None,
                      school_ids: list[str] | None = None, keyword: str | None = None,
                      count: int = 50, start: int = 0, cursor: str | None = None) -> dict[str, Any]: ...

    def get_profile(self, *, handle: str | None = None, entity_id: str | None = None) -> dict[str, Any] | None: ...

    def can_afford(self, credits: int) -> bool: ...


def _malformed(endpoint: str, status: int = 200) -> SocialFetchError:
    return SocialFetchError(status, "malformed_response", endpoint=endpoint, kind="malformed_response")


class _CachedBase:
    source_name = "base"
    cache_subdir: str | None = None  # None = the configured cache root itself (no nesting)

    def __init__(self, config: Config, cache: FileCache | None = None, use_cache: bool = True):
        self.config = config
        if cache is None:
            root = config.cache_dir / self.cache_subdir if self.cache_subdir else config.cache_dir
            # Older versions nested a second "socialfetch" folder under the cache root; keep reading it.
            legacy = [config.cache_dir / "socialfetch"] if self.cache_subdir is None else []
            cache = FileCache(root, legacy_roots=legacy) if use_cache else None
        self.cache = cache
        self.use_cache = use_cache and cache is not None
        self.usage = Usage()
        self.max_credits: int | None = None
        self._deadline: float | None = None
        self._clock: Callable[[], float] = time.monotonic

    # --- run lifecycle ---------------------------------------------------------------------
    def begin_run(self, *, max_credits: int | None = None, run_timeout_s: float | None = None) -> None:
        """Start a fresh run: reset usage, optionally override the credit cap, and start the run clock."""
        self.usage = Usage()
        if max_credits is not None:
            self.max_credits = int(max_credits)
        timeout = self.config.run_timeout_s if run_timeout_s is None else run_timeout_s
        self._deadline = self._clock() + float(timeout) if timeout else None

    def remaining_s(self) -> float | None:
        return None if self._deadline is None else self._deadline - self._clock()

    def _ttl(self, endpoint: str) -> int:
        if endpoint.endswith("/profiles"):
            return self.config.ttl_profile
        if "schools" in endpoint or "organizations" in endpoint:
            return self.config.ttl_lookup
        return self.config.ttl_search

    @staticmethod
    def _clean(params: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in params.items() if v not in (None, "", [])}

    def is_cached(self, endpoint: str, params: dict[str, Any]) -> bool:
        return bool(self.use_cache and self.cache.has(endpoint, self._clean(params), self._ttl(endpoint)))

    def _get(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        params = self._clean(params)
        if self.use_cache:
            hit = self.cache.get(endpoint, params, self._ttl(endpoint))
            if isinstance(hit, dict):
                self.usage.cache_hits += 1
                self.usage.stage(endpoint).cache_hits += 1
                return hit
        body = self._fetch(endpoint, params)
        # Only successful bodies reach here (errors raise). Don't cache the API's stale fallbacks either.
        if self.use_cache and not (body.get("meta") or {}).get("stale"):
            self.cache.set(endpoint, params, body)
        return body

    def _fetch(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:  # pragma: no cover
        raise NotImplementedError

    def can_afford(self, credits: int) -> bool:
        return True

    @staticmethod
    def _data(body: dict[str, Any], endpoint: str) -> dict[str, Any]:
        data = body.get("data")
        if data is None:
            return {}
        if not isinstance(data, dict):
            raise _malformed(endpoint)
        return data

    @staticmethod
    def _list(data: dict[str, Any], key: str, endpoint: str) -> list[dict[str, Any]]:
        v = data.get(key)
        if v is None:
            return []
        if not isinstance(v, list):
            raise _malformed(endpoint)
        return [x for x in v if isinstance(x, dict)]

    # --- interface -------------------------------------------------------------------------
    def search_schools(self, keyword: str) -> list[dict[str, Any]]:
        ep = "/v2/linkedin/schools/search"
        return self._list(self._data(self._get(ep, {"keyword": keyword}), ep), "schools", ep)

    def resolve_organization(self, slug: str) -> str | None:
        """Company slug (e.g. "google") -> numeric LinkedIn organization ID as a string."""
        ep = "/v2/linkedin/organizations/resolve"
        data = self._data(self._get(ep, {"slug": slug}), ep)
        if data.get("lookupStatus") != "found":
            return None
        oid = (data.get("identity") or {}).get("liveOrganizationId")
        return str(oid) if oid is not None else None

    def search_organizations(self, keyword: str) -> list[dict[str, Any]]:
        ep = "/v2/linkedin/organizations/search"
        return self._list(self._data(self._get(ep, {"keyword": keyword, "count": 10}), ep), "organizations", ep)

    def search_people(self, *, title=None, current_company=None, school_ids=None, keyword=None,
                      count=50, start=0, cursor=None) -> dict[str, Any]:
        ep = "/v2/linkedin/people/search"
        params = {
            "title": title,
            "currentCompany": current_company,
            "school": ",".join(school_ids) if school_ids else None,
            "keyword": keyword,
            "count": count,
            "start": start if not cursor else None,
            "cursor": cursor,
        }
        data = self._data(self._get(ep, params), ep)
        if "people" in data and not isinstance(data["people"], list):
            raise _malformed(ep)
        return data

    def get_profile(self, *, handle=None, entity_id=None) -> dict[str, Any] | None:
        if bool(handle) == bool(entity_id):
            raise ValueError("pass exactly one of handle or entity_id")
        ep = "/v2/linkedin/profiles"
        params = {"entityId": entity_id} if entity_id else {"handle": handle}
        data = self._data(self._get(ep, params), ep)
        if data.get("lookupStatus") != "found":
            return None
        prof = data.get("profile")
        if not isinstance(prof, dict):
            raise _malformed(ep)
        return prof


class SocialFetchClient(_CachedBase):
    """Live client. Spends real credits, so it enforces a per-run budget, per-request timeouts (<=10 s),
    bounded retries and a wall-clock run deadline."""

    source_name = "socialfetch"

    def __init__(self, config: Config, max_credits: int | None = None, **kw):
        super().__init__(config, **kw)
        self.api_key = config.require_key()
        self.max_credits = config.max_credits_per_run if max_credits is None else max_credits
        self._sleep: Callable[[float], None] = time.sleep
        self._wall: Callable[[], float] = time.time
        self._rand: Callable[[], float] = random.random

    def __repr__(self) -> str:  # never show the key
        return f"SocialFetchClient(base_url={self.config.base_url!r}, max_credits={self.max_credits})"

    def committed_credits(self) -> int:
        """Actual spend plus a list-price charge for every call whose charge we could not read."""
        return self.usage.credits_used + self.usage.unreported_charge_estimate

    def can_afford(self, credits: int) -> bool:
        return self.committed_credits() + credits <= self.max_credits

    def _check_deadline(self, endpoint: str) -> float | None:
        rem = self.remaining_s()
        if rem is not None and rem <= 0:
            raise SocialFetchError(0, "run_deadline_exceeded", endpoint=endpoint, kind="run_deadline_exceeded")
        return rem

    def _wait_or_fail(self, delay: float, endpoint: str, status: int, code: str, kind: str,
                      request_id: str | None) -> None:
        """Sleep ``delay`` seconds before retrying, or raise a retryable error if that would blow the limits."""
        rem = self.remaining_s()
        if not math.isfinite(delay) or delay > self.config.max_retry_wait_s or (rem is not None and delay >= rem):
            raise SocialFetchError(status, code, request_id=request_id, endpoint=endpoint, kind=kind, retryable=True,
                                   retry_after_s=delay if math.isfinite(delay) else None)
        self._sleep(delay)

    def _backoff(self, attempt: int) -> float:
        return min(2 ** (attempt - 1) + self._rand() * 0.5, self.config.max_retry_wait_s)

    def _record_charge(self, endpoint: str, body: Any) -> None:
        st = self.usage.stage(endpoint)
        meta = body.get("meta") if isinstance(body, dict) else None
        charged = meta.get("creditsCharged") if isinstance(meta, dict) else None
        if isinstance(charged, (int, float)) and not isinstance(charged, bool) and math.isfinite(charged) and charged >= 0:
            st.credits_charged += int(charged)
            self.usage.credits_used += int(charged)
        else:
            # Unknown charge: count the list price against the cap so we stay conservative.
            st.unreported_charge_calls += 1
            self.usage.unreported_charge_estimate += CREDIT_COST.get(endpoint, 8)
        rid = meta.get("requestId") if isinstance(meta, dict) else None
        if isinstance(rid, str) and len(rid) <= 80:
            self.usage.request_ids.append(rid)

    def _fetch(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        est = CREDIT_COST.get(endpoint, 8)
        if not self.can_afford(est):
            raise BudgetExceeded(
                f"Next call to {endpoint} (~{est} credits) would exceed the run budget of "
                f"{self.max_credits} (committed {self.committed_credits()}). Raise --max-credits to continue.",
                endpoint=endpoint, needed=est, cap=self.max_credits, used=self.committed_credits())
        url = f"{self.config.base_url}{endpoint}?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(url, headers={
            "x-api-key": self.api_key,
            "accept": "application/json",
            "user-agent": "pathwise-linkedin/0.2",
        })
        st = self.usage.stage(endpoint)
        attempt = 0
        while True:
            attempt += 1
            rem = self._check_deadline(endpoint)
            timeout = self.config.timeout_s if rem is None else max(0.5, min(self.config.timeout_s, rem))
            st.attempts += 1
            can_retry = attempt <= self.config.max_retries
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    status = int(getattr(resp, "status", 200) or 200)
                    raw = resp.read()
            except urllib.error.HTTPError as e:
                code, request_id = self._read_error(e)
                kind = normalize_http(e.code, code)
                if is_retryable_http(e.code, code) and can_retry:
                    delay = parse_retry_after(e.headers.get("Retry-After") if e.headers else None, now=self._wall())
                    self._wait_or_fail(self._backoff(attempt) if delay is None else delay,
                                       endpoint, e.code, code or kind, kind, request_id)
                    continue
                st.failed_calls += 1
                retry_after = parse_retry_after(e.headers.get("Retry-After") if e.headers else None, now=self._wall())
                raise SocialFetchError(e.code, code or kind, request_id=request_id, endpoint=endpoint, kind=kind,
                                       retryable=is_retryable_http(e.code, code),
                                       retry_after_s=retry_after if retry_after is not None and math.isfinite(retry_after) else None) from None
            except (TimeoutError, socket.timeout):  # raw timeouts escape urlopen during read()
                if can_retry:
                    self._wait_or_fail(self._backoff(attempt), endpoint, 0, "timeout", "timeout", None)
                    continue
                st.failed_calls += 1
                raise SocialFetchError(0, "timeout", endpoint=endpoint, kind="timeout") from None
            except urllib.error.URLError as e:
                kind = "timeout" if isinstance(e.reason, (TimeoutError, socket.timeout)) else "network_error"
                if can_retry:
                    self._wait_or_fail(self._backoff(attempt), endpoint, 0, kind, kind, None)
                    continue
                st.failed_calls += 1
                raise SocialFetchError(0, kind, endpoint=endpoint, kind=kind) from None
            except (http.client.HTTPException, ConnectionError, OSError):
                if can_retry:
                    self._wait_or_fail(self._backoff(attempt), endpoint, 0, "network_error", "network_error", None)
                    continue
                st.failed_calls += 1
                raise SocialFetchError(0, "network_error", endpoint=endpoint, kind="network_error") from None

            try:
                body = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError, AttributeError):
                body = None
            if not isinstance(body, dict) or not isinstance(body.get("data", {}), (dict, type(None))):
                # We may have been charged; we cannot tell. Never retried (a retry could charge twice).
                st.failed_calls += 1
                self._record_charge(endpoint, None)
                raise _malformed(endpoint, status)
            self._record_charge(endpoint, body)
            st.successful_calls += 1
            self.usage.api_calls += 1
            return body

    @staticmethod
    def _read_error(e: urllib.error.HTTPError) -> tuple[str | None, str | None]:
        """Pull only a sanitized provider code and request id out of an error body. The body is discarded."""
        code = request_id = None
        try:
            err = json.loads(e.read(_MAX_ERROR_BODY).decode("utf-8", "replace"))
            err = err.get("error") if isinstance(err, dict) else None
            if isinstance(err, dict):
                code = safe_provider_code(err.get("code"))
                request_id = err.get("requestId")
        except Exception:
            pass
        if request_id is None and e.headers is not None:
            request_id = e.headers.get("x-request-id")
        return code, _safe_request_id(request_id)


class CacheOnlyClient(_CachedBase):
    """Replays responses saved by earlier live runs. Never touches the network, needs no key, costs nothing.
    Anything not in the cache raises a not_cached error."""

    source_name = "socialfetch"

    def __init__(self, config: Config, **kw):
        kw["use_cache"] = True
        super().__init__(config, **kw)

    def _fetch(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        raise SocialFetchError(0, "not_cached", endpoint=endpoint, kind="not_cached")


class MockSocialFetchClient(_CachedBase):
    """Offline client backed by JSON fixtures shaped like real SocialFetch responses.

    The people search deliberately returns loose matches (like the real API) so that the pipeline's
    own title / company / USC filters get exercised.
    """

    source_name = "mock"
    cache_subdir = "_mock"
    FIXTURES = Path(__file__).parent / "fixtures"

    def __init__(self, config: Config, fixtures_dir: Path | None = None, **kw):
        kw.setdefault("use_cache", False)
        super().__init__(config, **kw)
        self.fixtures = Path(fixtures_dir or self.FIXTURES)
        self._search = json.loads((self.fixtures / "people_search.json").read_text())
        self._schools = json.loads((self.fixtures / "schools_search.json").read_text())
        self._orgs = json.loads((self.fixtures / "organizations.json").read_text())

    def coverage(self) -> dict[str, Any]:
        """What the fixtures actually contain: every current (title, company) held by a fixture profile.
        Includes any extra fixture folder a subclass exposes as ``self.extra``. Used for accurate
        mock-coverage warnings; reads local files only."""
        dirs = [self.fixtures / "profiles"]
        extra = getattr(self, "extra", None)
        if extra:
            dirs.append(Path(extra) / "profiles")
        current: set[tuple[str, str]] = set()
        for d in dirs:
            for f in sorted(d.glob("*.json")) if d.exists() else []:
                prof = json.loads(f.read_text())
                for key in ("fullPositions", "positions", "currentPositions"):
                    for pos in prof.get(key) or []:
                        org = pos.get("organizationName") or (pos.get("organization") or {}).get("name")
                        if pos.get("isCurrent") and pos.get("title") and org:
                            current.add((pos["title"], org))
        return {"companies": sorted({c for _, c in current}),
                "current_positions": [{"title": t, "company": c} for t, c in sorted(current)]}

    def _fetch(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        st = self.usage.stage(endpoint)
        st.attempts += 1
        st.successful_calls += 1
        self.usage.api_calls += 1
        meta = {"requestId": f"mock-{self.usage.api_calls}", "creditsCharged": 0, "version": "v2"}
        if endpoint == "/v2/linkedin/schools/search":
            kw = params["keyword"].lower()
            schools = [s for s in self._schools if kw in s["name"].lower() or kw in s.get("subtitle", "").lower()
                       or kw in " ".join(s.get("_aliases", [])).lower()]
            return {"data": {"schools": schools}, "meta": meta}
        if endpoint == "/v2/linkedin/organizations/resolve":
            org = next((o for o in self._orgs if o["universalName"] == params["slug"]), None)
            return {"data": {"sourceFamily": "live", "lookupStatus": "found" if org else "not_found",
                             "identity": {"liveOrganizationId": org["liveOrganizationId"],
                                          "universalName": org["universalName"]} if org else None}, "meta": meta}
        if endpoint == "/v2/linkedin/organizations/search":
            kw = params["keyword"].lower()
            return {"data": {"organizations": [o for o in self._orgs if kw in o["name"].lower()]}, "meta": meta}
        if endpoint == "/v2/linkedin/people/search":
            for k in ("school", "currentCompany"):  # same validation as the real API
                if params.get(k) and not all(v.strip().isdigit() for v in str(params[k]).split(",")):
                    st.successful_calls -= 1
                    st.failed_calls += 1
                    raise SocialFetchError(400, "bad_request", endpoint=endpoint)
            people = self._loose_people_filter(params)
            start, count = int(params.get("start", 0)), int(params.get("count", 50))
            page = people[start:start + count]
            return {"data": {
                "sourceFamily": "live", "lookupStatus": "found" if page else "not_found",
                "people": page, "reportedTotal": len(people),
                "page": {"kind": "offset", "start": start, "count": count, "returnedCount": len(page),
                         "hasMore": start + count < len(people), "nextCursor": None},
            }, "meta": meta}
        if endpoint == "/v2/linkedin/profiles":
            ident = params.get("entityId") or params.get("handle")
            for f in (self.fixtures / "profiles").glob("*.json"):
                prof = json.loads(f.read_text())
                if ident in (prof.get("entityId"), prof.get("handle")):
                    return {"data": {"sourceFamily": "live", "lookupStatus": "found", "profile": prof}, "meta": meta}
            return {"data": {"sourceFamily": "live", "lookupStatus": "not_found", "profile": None}, "meta": meta}
        raise SocialFetchError(404, "not_found", endpoint=endpoint)

    def _loose_people_filter(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        # Mimic a fuzzy keyword engine: any record mentioning the first word of the company passes.
        ids = set(str(params.get("currentCompany") or "").split(",")) - {""}
        names = [o["name"].lower() for o in self._orgs if o["liveOrganizationId"] in ids]
        company = names[0].split()[0] if names else ""
        out = []
        for p in self._search:
            blob = json.dumps(p).lower()
            if company and company not in blob:
                continue
            out.append(p)
        return out


def make_client(config: Config | None = None, *, live: bool | None = None, max_credits: int | None = None,
                use_cache: bool = True, cache_only: bool = False) -> LinkedInSource:
    """Build a client. Raises ``ConfigError`` (a RuntimeError, safe message) when live mode has no key."""
    config = config or Config()
    if cache_only:
        return CacheOnlyClient(config)
    is_live = config.mode == "live" if live is None else live
    if is_live:
        return SocialFetchClient(config, max_credits=max_credits, use_cache=use_cache)
    return MockSocialFetchClient(config)
