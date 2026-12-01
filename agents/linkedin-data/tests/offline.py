"""Hermetic test setup, imported first by every test module.

Forces mock mode, blanks keys, disables dotenv, points the cache at a temp dir, and makes every real
network transport raise, so an unexpected call fails the test instead of spending credits.
Tests that exercise the live client patch ``urllib.request.urlopen`` with ``pathwise_linkedin.testing``'s fake.
"""
import os
import socket
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TMP = Path(tempfile.mkdtemp(prefix="pathwise-linkedin-tests-"))
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
os.environ["PATHWISE_LINKEDIN_MODE"] = "mock"
os.environ["SOCIALFETCH_API_KEY"] = ""
os.environ["PATHWISE_CACHE_DIR"] = str(TMP / "cache")
for _k in ("PATHWISE_COMPANY_IDS", "PATHWISE_USC_SCHOOL_IDS", "PATHWISE_MAX_CREDITS", "SOCIALFETCH_BASE_URL",
           "PATHWISE_HTTP_TIMEOUT", "PATHWISE_RUN_TIMEOUT"):
    os.environ.pop(_k, None)


class UnexpectedNetworkCall(AssertionError):
    pass


def _blocked(*args, **kwargs):
    raise UnexpectedNetworkCall(f"unexpected network call: {args[:2]!r}")


socket.socket.connect = _blocked            # type: ignore[assignment]
socket.socket.connect_ex = _blocked         # type: ignore[assignment]
socket.create_connection = _blocked         # type: ignore[assignment]
urllib.request.urlopen = _blocked           # type: ignore[assignment]
