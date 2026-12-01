"""find_usc_alumni("Google SWE") -> Pathwise alumni JSON.

Flow
  1. Parse the dream job into a canonical role + company ("GOOGLE SWE" -> software engineer @ google).
  2. Resolve USC's numeric LinkedIn school ID(s) (people search rejects school names). Cached for a year.
  3. People search with title + currentCompany + school filters, once per title variant
     (the API takes a single title per request), paging up to a limit.
  4. Dedupe candidates across variants/pages by entityId > handle > profile URL.
  5. Pre-screen each search record locally (title/company/USC) so we only pay to enrich likely matches.
  6. Fetch the full profile for survivors, verify again on full data, extract into the output schema.
"""
from __future__ import annotations

import datetime as _dt
import os
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

from .client import CREDIT_COST, BudgetExceeded, LinkedInSource, SocialFetchError, make_client
from .extract import _positions, build_record, find_target_position, usc_education
from .normalize import COMPANY_SLUGS, USC_NAME, ParsedQuery, canon_company, is_usc, parse_query

SCHEMA_VERSION = "1.0"


@dataclass
class SearchOptions:
    max_title_variants: int = 2       # each variant is a separate 8-credit search
    max_pages: int = 1                # pages per variant (up to 50 people per page)
    page_size: int = 50
    max_profiles: int = 10            # full-profile enrichments (5 credits each)
    enrich: str = "always"            # "always" | "auto" (only when search record lacks sections) | "never"
    include_subsidiaries: bool = False  # count YouTube/DeepMind as Google, Instagram as Meta, etc.
    require_current: bool = True      # must hold the role *now*
    use_company_filter: bool = True   # pass currentCompany to the API (verified locally either way)


def estimate_credits(opts: SearchOptions, usc_ids_known: bool = False) -> dict[str, int]:
    school = 0 if usc_ids_known else 2 * CREDIT_COST["/v2/linkedin/schools/search"]
    school += CREDIT_COST["/v2/linkedin/organizations/resolve"]  # company ID (cached after first run)
    search = opts.max_title_variants * opts.max_pages * CREDIT_COST["/v2/linkedin/people/search"]
    profiles = 0 if opts.enrich == "never" else opts.max_profiles * CREDIT_COST["/v2/linkedin/profiles"]
    return {"school_and_company_lookup": school, "people_search": search, "profile_enrichment": profiles,
            "max_total": school + search + profiles}


def dedupe_key(p: dict) -> str | None:
    if p.get("entityId"):
        return f"e:{p['entityId']}"
    if p.get("handle"):
        return f"h:{p['handle'].lower()}"
    url = (p.get("profileUrl") or "").lower().rstrip("/")
    m = re.search(r"linkedin\.com/in/([^/?#]+)", url)
    if m:
        return f"h:{m.group(1)}"
    return None


def _numeric(v: Any) -> str | None:
    v = str(v).strip() if v is not None else ""
    return v if v.isdigit() else None


def resolve_company_ids(client: LinkedInSource, q: ParsedQuery, include_subsidiaries: bool,
                        warnings: list[str]) -> list[str]:
    """People search only accepts numeric company IDs. Known companies resolve by slug (3 credits each,
    cached a year); unknown ones fall back to an organization search (8 credits)."""
    env = os.environ.get("PATHWISE_COMPANY_IDS")
    if env:
        return [i for i in (_numeric(x) for x in env.split(",")) if i]
    slugs = COMPANY_SLUGS.get(q.canonical_company)
    ids: list[str] = []
    if slugs:
        for slug in (slugs if include_subsidiaries else slugs[:1]):
            oid = _numeric(client.resolve_organization(slug))
            if oid and oid not in ids:
                ids.append(oid)
    else:
        orgs = client.search_organizations(q.company_input)
        exact = [o for o in orgs if canon_company(o.get("name")) == q.canonical_company]
        for o in (exact or orgs[:1]):
            oid = _numeric(o.get("liveOrganizationId") or o.get("entityId"))
            if oid and oid not in ids:
                ids.append(oid)
    if not ids:
        warnings.append(f'Could not resolve a LinkedIn company ID for "{q.company_input}"; searched without '
                        "the company filter (results are still verified locally). Set PATHWISE_COMPANY_IDS to fix.")
    return ids[:20]


def resolve_usc_ids(client: LinkedInSource) -> list[str]:
    env = os.environ.get("PATHWISE_USC_SCHOOL_IDS")
    if env:
        return [i for i in (_numeric(x) for x in env.split(",")) if i]
    # Keep USC itself plus its own school pages (Viterbi, Marshall, ...), never South Carolina etc.
    # The API takes at most 20 numeric IDs; exact "University of Southern California" goes first.
    ids: list[str] = []
    rows = client.search_schools(USC_NAME) + client.search_schools("USC")
    rows.sort(key=lambda s: (s.get("name") or "").strip().lower() != USC_NAME.lower())
    for s in rows:
        sid = _numeric(s.get("organizationId"))
        if sid and is_usc({"schoolName": s.get("name")}, set()) and sid not in ids:
            ids.append(sid)
    ids = ids[:20]
    if not ids:
        raise RuntimeError("Could not resolve USC's LinkedIn school ID. Set PATHWISE_USC_SCHOOL_IDS manually.")
    return ids


def _has_full_sections(p: dict) -> bool:
    return bool(_positions(p)) and bool(p.get("education"))


def _prescreen(p: dict, q: ParsedQuery, usc_ids: set[str], opts: SearchOptions) -> str | None:
    """Reason to reject from the search record alone, or None to keep. Only rejects on evidence."""
    if _positions(p) and not find_target_position(p, q.canonical_role, q.canonical_company,
                                                  opts.include_subsidiaries, opts.require_current):
        return "not_in_target_role"
    if p.get("education") and not usc_education(p, usc_ids):
        return "not_usc"
    return None


def find_usc_alumni(query: str, *, role: str | None = None, company: str | None = None,
                    client: LinkedInSource | None = None, options: SearchOptions | None = None) -> dict[str, Any]:
    opts = options or SearchOptions()
    client = client or make_client()
    q = parse_query(query, role, company)
    warnings: list[str] = []
    excluded: Counter[str] = Counter()

    usc_ids = resolve_usc_ids(client)
    usc_set = set(usc_ids)
    company_ids = resolve_company_ids(client, q, opts.include_subsidiaries, warnings) if opts.use_company_filter else []

    # ---- search ---------------------------------------------------------------------------------
    candidates: dict[str, dict] = {}
    titles = q.search_titles[: opts.max_title_variants]
    budget_hit = False
    for title in titles:
        start = 0
        for _page in range(opts.max_pages):
            try:
                data = client.search_people(title=title, school_ids=usc_ids, count=opts.page_size, start=start,
                                            current_company=",".join(company_ids) or None)
            except BudgetExceeded as e:
                warnings.append(str(e)); budget_hit = True; break
            people = data.get("people") or []
            for p in people:
                k = dedupe_key(p)
                if not k:
                    excluded["no_stable_id"] += 1
                    continue
                if k in candidates:
                    excluded["duplicate"] += 1
                    continue
                candidates[k] = p
            page = data.get("page") or {}
            if not people or page.get("hasMore") is False:
                break
            start += len(people)
        if budget_hit:
            break

    # ---- screen + enrich ------------------------------------------------------------------------
    alumni, enriched_count, checked = [], 0, 0
    for k, rec in candidates.items():
        checked += 1
        reason = _prescreen(rec, q, usc_set, opts)
        if reason:
            excluded[reason] += 1
            continue
        profile, enriched = rec, False
        want = opts.enrich == "always" or (opts.enrich == "auto" and not _has_full_sections(rec))
        if want:
            if enriched_count >= opts.max_profiles:
                excluded["over_max_profiles"] += 1
                continue
            try:
                hits_before = client.usage.cache_hits
                full = client.get_profile(entity_id=rec["entityId"]) if rec.get("entityId") \
                    else client.get_profile(handle=rec.get("handle") or k[2:])
                from_cache = client.usage.cache_hits > hits_before
                enriched_count += 1
            except BudgetExceeded as e:
                warnings.append(str(e)); excluded["budget_exhausted"] += 1; break
            except SocialFetchError as e:
                # Keep everything matched so far. Billing/auth errors end enrichment; others skip one profile.
                if e.status in (401, 402, 403) or e.code in ("insufficient_credits", "payment_history_required",
                                                             "not_cached"):
                    warnings.append(f"Stopped fetching profiles: {e}")
                    excluded["profile_fetch_blocked"] += 1
                    break
                warnings.append(f"Skipped one profile: {e}")
                excluded["profile_fetch_error"] += 1
                continue
            if full is None:
                excluded["profile_not_found"] += 1
                continue
            profile, enriched = full, True
        else:
            from_cache = False
        out = build_record(profile, canonical_role=q.canonical_role, canonical_company=q.canonical_company,
                           usc_ids=usc_set, include_subsidiaries=opts.include_subsidiaries,
                           require_current=opts.require_current, from_cache=from_cache, enriched=enriched)
        if out is None:
            has_role = find_target_position(profile, q.canonical_role, q.canonical_company,
                                            opts.include_subsidiaries, opts.require_current)
            excluded["not_usc" if has_role else "not_in_target_role"] += 1
            continue
        alumni.append(out)

    not_checked = len(candidates) - checked
    if not_checked:
        excluded["not_checked"] += not_checked
    alumni.sort(key=lambda a: (a["target_role"]["match_type"] != "exact",
                               -(int((a["target_role"]["start"] or "0-0").replace("-", "")))))

    if not alumni:
        warnings.append("No matching USC alumni found. Try include_subsidiaries=True, a broader role, "
                        "or more title variants/pages.")

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "source": client.source_name,
        "query": {
            "raw": q.raw,
            "role_input": q.role_input,
            "company_input": q.company_input,
            "canonical_role": q.canonical_role,
            "canonical_company": q.canonical_company,
            "title_variants_searched": titles,
            "school": {"name": USC_NAME, "linkedin_school_ids": usc_ids},
            "company_linkedin_ids": company_ids,
            "options": vars(opts),
        },
        "stats": {
            "candidates_seen": len(candidates) + excluded["duplicate"] + excluded["no_stable_id"],
            "unique_candidates": len(candidates),
            "matched": len(alumni),
            "excluded": dict(excluded),
            "api_calls": client.usage.api_calls,
            "cache_hits": client.usage.cache_hits,
            "credits_used": client.usage.credits_used,
        },
        "alumni": alumni,
        "warnings": warnings,
    }
