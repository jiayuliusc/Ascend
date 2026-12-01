"""CLI.

  python -m pathwise_linkedin "Google SWE"                      # mock mode, free
  python -m pathwise_linkedin "Google SWE" --estimate           # show worst-case credits, no calls
  python -m pathwise_linkedin "Google SWE" --live --max-credits 80 -o out.json
"""
from __future__ import annotations

import argparse
import json
import sys

from .cache import FileCache
from .client import make_client
from .config import Config
from .pipeline import SearchOptions, estimate_credits, find_usc_alumni


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="pathwise_linkedin", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("query", nargs="?", default="", help='Dream job, e.g. "Google SWE" or "PM at Meta"')
    ap.add_argument("--role"); ap.add_argument("--company")
    ap.add_argument("--live", action="store_true", help="Call the real SocialFetch API (spends credits).")
    ap.add_argument("--yes", action="store_true", help="Skip the live-mode confirmation prompt.")
    ap.add_argument("--max-credits", type=int, default=None)
    ap.add_argument("--max-profiles", type=int, default=10)
    ap.add_argument("--title-variants", type=int, default=2)
    ap.add_argument("--pages", type=int, default=1)
    ap.add_argument("--enrich", choices=["always", "auto", "never"], default="always")
    ap.add_argument("--include-subsidiaries", action="store_true", help="Count YouTube/DeepMind as Google, etc.")
    ap.add_argument("--include-past", action="store_true", help="Also match people who held the role before.")
    ap.add_argument("--estimate", action="store_true", help="Print worst-case credit cost and exit.")
    ap.add_argument("--no-cache", action="store_true")
    ap.add_argument("--cache-only", action="store_true",
                    help="Rebuild output from responses saved by earlier live runs. No key, no network, 0 credits.")
    ap.add_argument("--clear-cache", action="store_true")
    ap.add_argument("-o", "--out", help="Write JSON here instead of stdout.")
    a = ap.parse_args(argv)

    cfg = Config()
    if a.clear_cache:
        print(f"Removed {FileCache(cfg.cache_dir / 'socialfetch').clear()} cached responses.", file=sys.stderr)
        if not a.query:
            return 0
    if not a.query and not (a.role and a.company):
        ap.error('give a query like "Google SWE" or --role and --company')

    opts = SearchOptions(max_title_variants=a.title_variants, max_pages=a.pages, max_profiles=a.max_profiles,
                         enrich=a.enrich, include_subsidiaries=a.include_subsidiaries,
                         require_current=not a.include_past)
    est = estimate_credits(opts)
    if a.estimate:
        print(json.dumps(est, indent=2)); return 0

    live = (a.live or cfg.mode == "live") and not a.cache_only
    if live:
        budget = a.max_credits if a.max_credits is not None else cfg.max_credits_per_run
        print(f"LIVE mode: worst case ~{est['max_total']} credits, hard cap {budget}. "
              "Cached responses cost nothing.", file=sys.stderr)
        if not a.yes and input("Proceed? [y/N] ").strip().lower() != "y":
            print("Aborted.", file=sys.stderr); return 1
    client = make_client(cfg, live=live, max_credits=a.max_credits, use_cache=not a.no_cache, cache_only=a.cache_only)

    result = find_usc_alumni(a.query or f"{a.role} at {a.company}", role=a.role, company=a.company,
                             client=client, options=opts)
    text = json.dumps(result, indent=2, ensure_ascii=False)
    if a.out:
        with open(a.out, "w") as f:
            f.write(text)
        s = result["stats"]
        print(f"{s['matched']} alumni -> {a.out}  (credits used: {s['credits_used']}, cache hits: {s['cache_hits']})",
              file=sys.stderr)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
