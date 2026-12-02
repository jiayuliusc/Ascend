"""Offline, hermetic test setup.

Forces mock providers and disables dotenv *unconditionally* — even if the shell exports live
mode or real keys — and fails any test that tries to open a network connection.
"""

import os
import socket
import sys
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="ascend-tests-"))
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
os.environ["PATHWISE_LINKEDIN_MODE"] = "mock"
os.environ["ONET_API_KEY"] = ""
os.environ["SOCIALFETCH_API_KEY"] = ""
os.environ["OPENROUTER_API_KEY"] = ""
os.environ["ASI_ONE_API_KEY"] = ""
os.environ["PATHWISE_CACHE_DIR"] = str(_TMP / "cache")
os.environ["ASCEND_DB_PATH"] = str(_TMP / "import-time.sqlite3")
for key in ("PATHWISE_COMPANY_IDS", "PATHWISE_USC_SCHOOL_IDS", "ASCEND_CORS_ORIGINS"):
    os.environ.pop(key, None)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402


class ExternalCallBlocked(AssertionError):
    pass


def _blocked(*args, **kwargs):
    raise ExternalCallBlocked(f"unexpected external network call: {args[:2]!r}")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Reject every outbound transport: sockets, urllib (SocialFetch) and httpx (O*NET)."""
    import urllib.request

    import httpx

    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.setattr(urllib.request, "urlopen", _blocked)
    # Real network transports only; the in-process TestClient uses its own transport.
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", _blocked)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", _blocked)
    # Re-assert mock mode per test in case a test changed it.
    monkeypatch.setenv("PATHWISE_LINKEDIN_MODE", "mock")
    monkeypatch.setenv("ONET_API_KEY", "")
    monkeypatch.setenv("SOCIALFETCH_API_KEY", "")
    monkeypatch.setenv("OPENROUTER_API_KEY", "")
    monkeypatch.setenv("ASI_ONE_API_KEY", "")


@pytest.fixture()
def tmp_db(tmp_path):
    return tmp_path / "ascend.sqlite3"
