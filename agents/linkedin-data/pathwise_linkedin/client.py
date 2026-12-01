"""SocialFetch adapter.

Two implementations share one interface so the rest of the pipeline never knows which it is talking to:

* ``SocialFetchClient``: real HTTP calls to https://api.socialfetch.dev (spends credits).
* ``MockSocialFetchClient``: serves fake profiles from ``fixtures/`` (free, offline, no key).

Endpoints used (from https://www.socialfetch.dev/docs, checked 2026-12-01):

  GET /v2/linkedin/schools/search   keyword, cursor                       3 credits
  GET /v2/linkedin/organizations/resolve  slug -> liveOrganizationId     3 credits
  GET /v2/linkedin/organizations/search   keyword                         8 credits
  GET /v2/linkedin/people/search    title, currentCompany + school (both
                                    comma-separated NUMERIC LinkedIn IDs,
                                    max 20; names are rejected with 400),
                                    count<=50, start/cursor ...            8 credits / page
  GET /v2/linkedin/profiles         handle | entityId                      5 credits

Auth is the ``x-api-key`` header. Responses are ``{data, meta}`` and ``meta.creditsCharged`` is
the source of truth for spend. Errors are ``{error: {code, message, requestId}}``.
"""
from __future__ import annotations

import json
import random
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from .cache import FileCache
from .config import Config

# Published list prices, used only for pre-flight estimates. Real spend comes from meta.creditsCharged.
CREDIT_COST = {
    "/v2/linkedin/schools/search": 3,
    "/v2/linkedin/organizations/search": 8,
    "/v2/linkedin/organizations/resolve": 3,
    "/v2/linkedin/people/search": 8,
    "/v2/linkedin/profiles": 5,
}

RETRYABLE_STATUS = {429, 500, 502, 503, 504}

# Plain-language explanations, keyed by SocialFetch error code (falls back to HTTP status).
ERROR_HELP = {
    "payment_history_required": "SocialFetch's free plan only covers about 5 full profile lookups. Buying any "
                                "credit pack at app.socialfetch.dev unlocks more, and searching still works for free",
    "insufficient_credits": "Your SocialFetch account is out of credits, you can top up at app.socialfetch.dev",
    "unauthorized": "SocialFetch didn't accept the API key. Make a new one at app.socialfetch.dev/api-keys "
                    "and paste it into backend/.env",
    "rate_limited": "SocialFetch is getting too many requests right now, give it a minute and try again",
    "network_error": "Couldn't reach SocialFetch, check your internet and try again",
    "server_error": "SocialFetch is having trouble on their end, try again in a bit",
    "not_cached": "This lookup isn't saved locally yet",
}
_STATUS_CODE = {401: "unauthorized", 403: "unauthorized", 429: "rate_limited"}

# Errors that mean "stop spending on this account now" rather than "skip one item".
BLOCKING_CODES = {"payment_history_required", "insufficient_credits", "unauthorized", "not_cached"}


class SocialFetchError(RuntimeError):
    def __init__(self, status: int, code: str, message: str, request_id: str | None = None,
                 endpoint: str | None = None):
        super().__init__(f"[{status} {code}] {message} (requestId={request_id})")
        self.status, self.code, self.request_id, self.endpoint = status, code, request_id, endpoint
        self.raw_message = message

    @property
    def blocking(self) -> bool:
        return self.code in BLOCKING_CODES or self.status in (401, 402, 403)

    def to_dict(self) -> dict[str, Any]:
        """Structured, UI-safe description. Contains no credentials."""
        help_text = ERROR_HELP.get(self.code) or ERROR_HELP.get(_STATUS_CODE.get(self.status, ""), "")
        if not help_text and self.status >= 500:
            help_text = ERROR_HELP["server_error"]
        return {"source": "socialfetch", "code": self.code, "http_status": self.status,
                "endpoint": self.endpoint, "request_id": self.request_id,
                "message": help_text or self.raw_message.split(" | ")[0]}


class BudgetExceeded(RuntimeError):
    pass


@dataclass
class Usage:
    api_calls: int = 0
    cache_hits: int = 0
    credits_used: int = 0
    credits_by_endpoint: dict[str, int] = field(default_factory=dict)
    request_ids: list[str] = field(default_factory=list)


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


class _CachedBase:
    source_name = "base"

    def __init__(self, config: Config, cache: FileCache | None = None, use_cache: bool = True):
        self.config = config
        root = config.cache_dir if config.cache_dir.name == self.source_name else config.cache_dir / self.source_name
        self.cache = cache or FileCache(root)
        self.use_cache = use_cache
        self.usage = Usage()

    def _ttl(self, endpoint: str) -> int:
        if endpoint.endswith("/profiles"):
            return self.config.ttl_profile
        if "schools" in endpoint or "organizations" in endpoint:
            return self.config.ttl_lookup
        return self.config.ttl_search

    def _get(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        params = {k: v for k, v in params.items() if v not in (None, "", [])}
        if self.use_cache:
            hit = self.cache.get(endpoint, params, self._ttl(endpoint))
            if hit is not None:
                self.usage.cache_hits += 1
                return hit
        body = self._fetch(endpoint, params)
        # Don't cache stale fallbacks from the API; next run should try for fresh data.
        if self.use_cache and not (body.get("meta") or {}).get("stale"):
            self.cache.set(endpoint, params, body)
        return body

    def _fetch(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:  # pragma: no cover
        raise NotImplementedError

    def can_afford(self, credits: int) -> bool:
        return True

    # --- interface -------------------------------------------------------------------------
    def search_schools(self, keyword: str) -> list[dict[str, Any]]:
        body = self._get("/v2/linkedin/schools/search", {"keyword": keyword})
        return (body.get("data") or {}).get("schools") or []

    def resolve_organization(self, slug: str) -> str | None:
        """Company slug (e.g. "google") -> numeric LinkedIn organization ID as a string."""
        body = self._get("/v2/linkedin/organizations/resolve", {"slug": slug})
        data = body.get("data") or {}
        if data.get("lookupStatus") != "found":
            return None
        oid = (data.get("identity") or {}).get("liveOrganizationId")
        return str(oid) if oid is not None else None

    def search_organizations(self, keyword: str) -> list[dict[str, Any]]:
        body = self._get("/v2/linkedin/organizations/search", {"keyword": keyword, "count": 10})
        return (body.get("data") or {}).get("organizations") or []

    def search_people(self, *, title=None, current_company=None, school_ids=None, keyword=None,
                      count=50, start=0, cursor=None) -> dict[str, Any]:
        params = {
            "title": title,
            "currentCompany": current_company,
            "school": ",".join(school_ids) if school_ids else None,
            "keyword": keyword,
            "count": count,
            "start": start if not cursor else None,
            "cursor": cursor,
        }
        body = self._get("/v2/linkedin/people/search", params)
        return body.get("data") or {}

    def get_profile(self, *, handle=None, entity_id=None) -> dict[str, Any] | None:
        if bool(handle) == bool(entity_id):
            raise ValueError("pass exactly one of handle or entity_id")
        params = {"entityId": entity_id} if entity_id else {"handle": handle}
        body = self._get("/v2/linkedin/profiles", params)
        data = body.get("data") or {}
        if data.get("lookupStatus") != "found":
            return None
        return data.get("profile")


class SocialFetchClient(_CachedBase):
    """Live client. Spends real credits, so it enforces a per-run budget."""

    source_name = "socialfetch"

    def __init__(self, config: Config, max_credits: int | None = None, **kw):
        super().__init__(config, **kw)
        self.api_key = config.require_key()
        self.max_credits = config.max_credits_per_run if max_credits is None else max_credits

    def can_afford(self, credits: int) -> bool:
        return self.usage.credits_used + credits <= self.max_credits

    def _fetch(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        est = CREDIT_COST.get(endpoint, 8)
        if not self.can_afford(est):
            raise BudgetExceeded(
                f"Next call to {endpoint} (~{est} credits) would exceed the run budget of "
                f"{self.max_credits} (used {self.usage.credits_used}). Raise --max-credits to continue."
            )
        url = f"{self.config.base_url}{endpoint}?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(url, headers={
            "x-api-key": self.api_key,
            "accept": "application/json",
            "user-agent": "pathwise-linkedin/0.1",
        })
        server_retries = 0
        for attempt in range(self.config.max_retries + 1):
            try:
                with urllib.request.urlopen(req, timeout=self.config.timeout_s) as resp:
                    body = json.loads(resp.read().decode())
                meta = body.get("meta") or {}
                charged = int(meta.get("creditsCharged") or 0)
                self.usage.api_calls += 1
                self.usage.credits_used += charged
                self.usage.credits_by_endpoint[endpoint] = self.usage.credits_by_endpoint.get(endpoint, 0) + charged
                if meta.get("requestId"):
                    self.usage.request_ids.append(meta["requestId"])
                return body
            except urllib.error.HTTPError as e:
                try:
                    err = (json.loads(e.read().decode()) or {}).get("error") or {}
                except (AttributeError, json.JSONDecodeError, UnicodeDecodeError):
                    err = {}
                code = err.get("code") or _STATUS_CODE.get(e.code) or ("server_error" if e.code >= 500 else "http_error")
                # Billing/auth errors never retry: the user has to act.
                retry = False
                if e.code == 429 and code != "insufficient_credits" and attempt < self.config.max_retries:
                    retry = True
                elif e.code >= 500 and server_retries < 1:
                    retry, server_retries = True, server_retries + 1
                if retry:
                    retry_after = e.headers.get("Retry-After") if e.headers else None
                    try:
                        delay = float(retry_after) if retry_after else (2 ** attempt) + random.random()
                    except ValueError:
                        delay = (2 ** attempt) + random.random()
                    time.sleep(min(delay, 30))
                    continue
                raise SocialFetchError(e.code, code, f"{err.get('message', str(e))} | {endpoint}",
                                       err.get("requestId"), endpoint=endpoint) from None
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                if server_retries < 1:
                    server_retries += 1
                    time.sleep(1 + random.random())
                    continue
                reason = getattr(e, "reason", None) or type(e).__name__
                raise SocialFetchError(0, "network_error", str(reason), endpoint=endpoint) from None
        raise AssertionError("unreachable")


class CacheOnlyClient(_CachedBase):
    """Replays responses saved by earlier live runs. Never touches the network, needs no key, costs nothing.
    Anything not in the cache raises a not_cached error, which the pipeline treats as 'stop enriching'."""

    source_name = "socialfetch"

    def __init__(self, config: Config, **kw):
        kw["use_cache"] = True
        super().__init__(config, **kw)

    def _fetch(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        raise SocialFetchError(0, "not_cached", f"{endpoint} is not in the cache", endpoint=endpoint)


class MockSocialFetchClient(_CachedBase):
    """Offline client backed by JSON fixtures shaped like real SocialFetch responses.

    The people search deliberately returns loose matches (like the real API) so that the pipeline's
    own title / company / USC filters get exercised.
    """

    source_name = "mock"
    FIXTURES = Path(__file__).parent / "fixtures"

    def __init__(self, config: Config, fixtures_dir: Path | None = None, **kw):
        kw.setdefault("use_cache", False)
        super().__init__(config, **kw)
        self.fixtures = Path(fixtures_dir or self.FIXTURES)
        self._search = json.loads((self.fixtures / "people_search.json").read_text())
        self._schools = json.loads((self.fixtures / "schools_search.json").read_text())
        self._orgs = json.loads((self.fixtures / "organizations.json").read_text())

    def _fetch(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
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
                    raise SocialFetchError(400, "bad_request", f"{k}: Every value must be a numeric LinkedIn identifier.")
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
        raise SocialFetchError(404, "not_found", f"mock has no route {endpoint}")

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
    config = config or Config()
    if cache_only:
        return CacheOnlyClient(config)
    is_live = config.mode == "live" if live is None else live
    if is_live:
        return SocialFetchClient(config, max_credits=max_credits, use_cache=use_cache)
    return MockSocialFetchClient(config)
