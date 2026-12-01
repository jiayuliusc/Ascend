"""CLI.

  python -m pathwise_linkedin "Google SWE"                      # mock mode, free
  python -m pathwise_linkedin "Google SWE" --estimate           # preflight: worst-case credits, no calls
  python -m pathwise_linkedin --status                          # config flags only, no calls
  python -m pathwise_linkedin "Google SWE" --live --max-credits 80 -o out.json
  python -m pathwise_linkedin --clear-cache                     # delete cached personal data

Exit codes: 0 ready / partial / empty, 2 error (see the "errors" array), 1 aborted.
"""
from __future__ import annotations

import argparse
import json
import sys

from .cache import FileCache
from .client import make_client
from .config import Config, ConfigError, provider_status
from .pipeline import SearchOptions, find_usc_alumni, preflight


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="pathwise_linkedin", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("query", nargs="?", default="", help='Dream job, e.g. "Google SWE" or "PM at Meta"')
    ap.add_argument("--role"); ap.add_argument("--company")
    ap.add_argument("--live", action="store_true", help="Call the real SocialFetch API (spends credits).")
    ap.add_argument("--yes", action="store_true", help="Skip the live-mode confirmation prompt.")
    ap.add_argument("--max-credits", type=int, default=None, help="Per-run credit cap (default 80).")
    ap.add_argument("--max-profiles", type=int, default=10)
    ap.add_argument("--title-variants", type=int, default=2)
    ap.add_argument("--pages", type=int, default=1)
    ap.add_argument("--enrich", choices=["always", "auto", "never"], default="always")
    ap.add_argument("--include-subsidiaries", action="store_true", help="Count YouTube/DeepMind as Google, etc.")
    ap.add_argument("--include-past", action="store_true", help="Also match people who held the role before.")
    ap.add_argument("--estimate", "--preflight", action="store_true",
                    help="Print the preflight (worst-case credits, cached work, cap) and exit. No calls.")
    ap.add_argument("--status", action="store_true", help="Print configuration flags and exit. No calls.")
    ap.add_argument("--no-cache", action="store_true")
    ap.add_argument("--cache-only", action="store_true",
                    help="Rebuild output from responses saved by earlier live runs. No key, no network, 0 credits.")
    ap.add_argument("--clear-cache", action="store_true", help="Delete every cached response (personal data).")
    ap.add_argument("-o", "--out", help="Write JSON here instead of stdout.")
    a = ap.parse_args(argv)

    cfg = Config()
    if a.status:
        print(json.dumps(provider_status(cfg), indent=2))
        return 0
    if a.clear_cache:
        n = FileCache(cfg.cache_dir, legacy_roots=[cfg.cache_dir / "socialfetch"]).clear()
        print(f"Removed {n} cached responses from {cfg.cache_dir}.", file=sys.stderr)
        if not a.query:
            return 0
    if not a.query and not (a.role and a.company):
        ap.error('give a query like "Google SWE" or --role and --company')

    opts = SearchOptions(max_title_variants=a.title_variants, max_pages=a.pages, max_profiles=a.max_profiles,
                         enrich=a.enrich, include_subsidiaries=a.include_subsidiaries,
                         require_current=not a.include_past, max_credits=a.max_credits)
    live = (a.live or cfg.mode == "live") and not a.cache_only
    if live:
        cfg.mode = "live"
    query = a.query or f"{a.role} at {a.company}"
    try:
        probe = make_client(cfg, live=False, cache_only=True) if live or a.cache_only else None
    except ConfigError:
        probe = None
    pf = preflight(query, role=a.role, company=a.company, options=opts, config=cfg, client=probe)
    if a.estimate:
        print(json.dumps(pf, indent=2)); return 0

    if live:
        est = pf["estimate"]
        print(f"LIVE mode: worst case ~{est['estimated_max']} credits "
              f"(~{est['estimated_max_after_cache']} after cached lookups), hard cap {est['cap']}. "
              "Account balance is unknown.", file=sys.stderr)
        if not pf["key_present"]:
            print("SOCIALFETCH_API_KEY is not set; live mode is not configured.", file=sys.stderr)
            return 2
        if not a.yes and input("Proceed? [y/N] ").strip().lower() != "y":
            print("Aborted.", file=sys.stderr); return 1
    client = make_client(cfg, live=live, max_credits=a.max_credits, use_cache=not a.no_cache, cache_only=a.cache_only)

    result = find_usc_alumni(query, role=a.role, company=a.company, client=client, options=opts)
    text = json.dumps(result, indent=2, ensure_ascii=False)
    s = result["stats"]
    if a.out:
        with open(a.out, "w") as f:
            f.write(text)
        print(f"{result['status']}: {s['matched']} alumni, {s['search_only']} search-only -> {a.out}  "
              f"(credits used: {s['credits_used']}, cache hits: {s['cache_hits']})", file=sys.stderr)
    else:
        print(text)
    for e in result["errors"]:
        print(f"error [{e['stage']}] {e['code']}: {e['message']}", file=sys.stderr)
    return 2 if result["status"] == "error" else 0


if __name__ == "__main__":
    sys.exit(main())
