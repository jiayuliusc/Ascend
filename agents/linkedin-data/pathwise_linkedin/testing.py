"""Offline test doubles for the live client. Nothing here opens a socket.

``FakeSocialFetchServer`` stands in for ``urllib.request.urlopen``: it answers live-client requests from the
mock fixtures, charges list-price credits in ``meta.creditsCharged`` and can inject failures per endpoint.
``FakeClock`` replaces the client's sleep/monotonic/wall clocks so retry waits take no real time.

    server = FakeSocialFetchServer(fail={"/v2/linkedin/profiles": [None, http(402, "insufficient_credits")]})
    client = live_test_client(server)            # SocialFetchClient wired to the fake + fake clock
    with server.installed():
        result = find_usc_alumni("Google SWE", client=client)

The backend can use the same helpers to produce blocked / partial / auth-error results without credits.
"""
from __future__ import annotations

import contextlib
import email.message
import io
import json
import urllib.error
import urllib.parse
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

from .client import CREDIT_COST, MockSocialFetchClient, SocialFetchClient
from .config import Config

SYNTHETIC_KEY = "sfk_SYNTHETIC_TEST_KEY_not_real_0000"


def http(status: int, code: str | None = None, *, retry_after: str | None = None, request_id: str | None = "req_test",
         message: str = "provider message", echo: str | None = None) -> dict[str, Any]:
    """An injected HTTP error. ``echo`` is extra text put in the error body (to prove bodies never leak)."""
    return {"kind": "http", "status": status, "code": code, "retry_after": retry_after, "request_id": request_id,
            "message": message + (f" {echo}" if echo else "")}


def raw(body: bytes, status: int = 200) -> dict[str, Any]:
    """A 2xx response whose body is ``body`` verbatim (use for malformed JSON)."""
    return {"kind": "raw", "status": status, "body": body}


def read_raises(exc: BaseException) -> dict[str, Any]:
    """The connection opens, then ``read()`` raises ``exc`` (e.g. a raw ``TimeoutError``)."""
    return {"kind": "read_raises", "exc": exc}


def no_charge_meta() -> dict[str, Any]:
    """A normal body whose meta lacks creditsCharged."""
    return {"kind": "no_charge_meta"}


class _Resp:
    def __init__(self, status: int, body: bytes, read_exc: BaseException | None = None):
        self.status, self._body, self._exc = status, body, read_exc

    def read(self, *_a) -> bytes:
        if self._exc is not None:
            raise self._exc
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeSocialFetchServer:
    def __init__(self, fail: dict[str, list] | None = None, fixtures_dir: Path | None = None,
                 people_override: list[dict] | None = None, orgs_override: list[dict] | None = None):
        self.mock = MockSocialFetchClient(Config(mode="mock", api_key=None), fixtures_dir=fixtures_dir)
        if people_override is not None:
            self.mock._search = people_override
        if orgs_override is not None:
            self.mock._orgs = orgs_override
        self.fail = {k: list(v) for k, v in (fail or {}).items()}
        self.calls: list[dict[str, Any]] = []
        self.credits_charged = 0

    def calls_to(self, endpoint: str) -> int:
        return sum(1 for c in self.calls if c["endpoint"] == endpoint)

    def urlopen(self, req, timeout=None, **_kw):
        url = urllib.parse.urlparse(req.full_url)
        ep, params = url.path, dict(urllib.parse.parse_qsl(url.query))
        self.calls.append({"endpoint": ep, "params": params, "timeout": timeout,
                           "has_key": bool(req.get_header("X-api-key"))})
        queue = self.fail.get(ep)
        action = queue.pop(0) if queue else None
        if isinstance(action, BaseException):
            raise action
        if action and action["kind"] == "http":
            hdrs = email.message.Message()
            if action["retry_after"] is not None:
                hdrs["Retry-After"] = action["retry_after"]
            body = {"error": {"code": action["code"], "message": action["message"], "requestId": action["request_id"]}}
            raise urllib.error.HTTPError(req.full_url, action["status"], "error", hdrs,
                                         io.BytesIO(json.dumps(body).encode()))
        if action and action["kind"] == "raw":
            return _Resp(action["status"], action["body"])
        if action and action["kind"] == "read_raises":
            return _Resp(200, b"", read_exc=action["exc"])
        body = self.mock._fetch(ep, params)
        charge = CREDIT_COST.get(ep, 8)
        if action and action["kind"] == "no_charge_meta":
            body["meta"].pop("creditsCharged", None)
        else:
            body["meta"]["creditsCharged"] = charge
            self.credits_charged += charge
        return _Resp(200, json.dumps(body).encode())

    @contextlib.contextmanager
    def installed(self) -> Iterator["FakeSocialFetchServer"]:
        with mock.patch("urllib.request.urlopen", self.urlopen):
            yield self


class FakeClock:
    def __init__(self, wall: float = 1_800_000_000.0):
        self.t, self.wall0, self.sleeps = 0.0, wall, []

    def monotonic(self) -> float:
        return self.t

    def wall(self) -> float:
        return self.wall0 + self.t

    def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.t += s

    def advance(self, s: float) -> None:
        self.t += s


def live_test_client(server: FakeSocialFetchServer | None = None, *, config: Config | None = None,
                     clock: FakeClock | None = None, max_credits: int | None = None,
                     use_cache: bool = False, cache_dir: Path | None = None) -> SocialFetchClient:
    """A real ``SocialFetchClient`` (synthetic key) with fake clocks and no jitter. Install ``server`` around
    the calls with ``server.installed()``."""
    cfg = config or Config(mode="live", api_key=SYNTHETIC_KEY, cache_dir=cache_dir or Path("/nonexistent-unused"))
    client = SocialFetchClient(cfg, max_credits=max_credits, use_cache=use_cache)
    clock = clock or FakeClock()
    client._clock, client._sleep, client._wall, client._rand = clock.monotonic, clock.sleep, clock.wall, lambda: 0.0
    client.fake_clock = clock  # type: ignore[attr-defined]
    return client
