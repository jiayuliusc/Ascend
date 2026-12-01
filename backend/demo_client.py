"""Offline LinkedIn source for the demo: the LinkedIn agent's mock fixtures plus synthetic extras.

`MockSocialFetchClient` (owned by the LinkedIn agent) reads one fixtures folder. This subclass
adds the backend-owned synthetic records in `demo_fixtures/linkedin/` without editing the
agent's files, so the demo can also show a finance track. It never touches the network.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pathwise_linkedin.client import MockSocialFetchClient

DEMO_FIXTURES = Path(__file__).resolve().parent / "demo_fixtures" / "linkedin"


class DemoMockClient(MockSocialFetchClient):
    def __init__(self, config, extra_dir: Path | None = None, **kw):
        super().__init__(config, **kw)
        self.extra = Path(extra_dir or DEMO_FIXTURES)
        if (self.extra / "people_search.json").exists():
            self._search = self._search + json.loads((self.extra / "people_search.json").read_text())
        if (self.extra / "organizations.json").exists():
            self._orgs = self._orgs + json.loads((self.extra / "organizations.json").read_text())

    def _fetch(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        result = super()._fetch(endpoint, params)
        if endpoint == "/v2/linkedin/profiles" and not result["data"].get("profile"):
            ident = params.get("entityId") or params.get("handle")
            for f in (self.extra / "profiles").glob("*.json"):
                prof = json.loads(f.read_text())
                if ident in (prof.get("entityId"), prof.get("handle")):
                    result["data"] = {"sourceFamily": "live", "lookupStatus": "found", "profile": prof}
                    break
        return result
