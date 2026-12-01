"""Module test hygiene: strictly offline, no keys, no sockets.

Mirrors the backend's contract for regressions: forced
``PYTHON_DOTENV_DISABLED=1``, ``PATHWISE_LINKEDIN_MODE=mock``, an empty
``ONET_API_KEY`` (tests that exercise O*NET install their own fakes), and hard
rejection of any unexpected external network call.
"""

import socket

import pytest


@pytest.fixture(autouse=True)
def _offline_module_tests(monkeypatch):
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setenv("PATHWISE_LINKEDIN_MODE", "mock")
    monkeypatch.setenv("ONET_API_KEY", "")

    def _blocked_connect(self, *args, **kwargs):
        raise AssertionError("unexpected external network call in a module test")

    # block outbound connections only: asyncio's event loop legitimately
    # creates an internal self-pipe socket pair, so the constructor stays open
    monkeypatch.setattr(socket.socket, "connect", _blocked_connect, raising=True)
    monkeypatch.setattr(socket, "create_connection", _blocked_connect, raising=True)
