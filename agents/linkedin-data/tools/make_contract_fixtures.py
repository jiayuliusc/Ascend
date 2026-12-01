"""Regenerate the four handoff fixtures in examples/contract/ (offline, 0 credits, invented people only).

  python tools/make_contract_fixtures.py

ready.json                       mock run, Google SWE: enriched, verified alumni
partial_blocked_enrichment.json  live client vs. a fake server: profile #2 refused with 402
                                 payment_history_required -> 1 alumnus + search-only survivors
empty_no_coverage.json           mock run, SWE at Netflix: retrieval completed, nothing matched
error_auth.json                  live client vs. a fake server: 401 at the first (school) lookup

Volatile fields (generated_at, elapsed_s) are pinned so the files are stable and testable.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pathwise_linkedin import Config, MockSocialFetchClient, find_usc_alumni  # noqa: E402
from pathwise_linkedin.testing import FakeSocialFetchServer, http, live_test_client  # noqa: E402

OUT = ROOT / "examples" / "contract"
PINNED_TIME = "2026-12-01T00:00:00+00:00"


def _pin(r: dict) -> dict:
    r["generated_at"] = PINNED_TIME
    r["stats"]["elapsed_s"] = 0.0
    return r


def _live(fail: dict) -> dict:
    server = FakeSocialFetchServer(fail=fail)
    client = live_test_client(server)
    with server.installed():
        return find_usc_alumni("GOOGLE SWE", client=client)


def build() -> dict[str, dict]:
    saved = {k: os.environ.pop(k, None) for k in ("PATHWISE_COMPANY_IDS", "PATHWISE_USC_SCHOOL_IDS")}
    try:
        mock = Config(mode="mock", api_key=None)
        return {
            "ready.json": _pin(find_usc_alumni("GOOGLE SWE", client=MockSocialFetchClient(mock))),
            "partial_blocked_enrichment.json": _pin(_live(
                {"/v2/linkedin/profiles": [None, http(402, "payment_history_required")]})),
            "empty_no_coverage.json": _pin(find_usc_alumni("SWE at Netflix", client=MockSocialFetchClient(mock))),
            "error_auth.json": _pin(_live({"/v2/linkedin/schools/search": [http(401, "unauthorized")]})),
        }
    finally:
        os.environ.update({k: v for k, v in saved.items() if v is not None})


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for name, result in build().items():
        (OUT / name).write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
        print(f"{name}: status={result['status']} alumni={len(result['alumni'])} "
              f"search_only={len(result['search_only_candidates'])} errors={[e['code'] for e in result['errors']]}")
    ex = _pin(find_usc_alumni("GOOGLE SWE", client=MockSocialFetchClient(Config(mode="mock", api_key=None))))
    (ROOT / "examples" / "google_swe.mock.json").write_text(json.dumps(ex, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
