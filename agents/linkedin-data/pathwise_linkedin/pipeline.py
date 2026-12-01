"""find_usc_alumni("Google SWE") -> Pathwise alumni JSON.

Flow
  1. Parse the dream job into a canonical role + company ("GOOGLE SWE" -> software engineer @ google).
  2. Resolve USC's numeric LinkedIn school ID(s) (people search rejects school names). Cached for a year.
  3. Resolve the company's numeric ID(s): override > curated slug > exact-name organization search.
  4. People search with title + currentCompany + school filters, once per title variant
     (the API takes a single title per request), paging up to a limit.
  5. Dedupe candidates across variants/pages by entityId > handle > profile URL.
  6. Pre-screen each search record locally (title/company/USC) so we only pay to enrich likely matches.
  7. Fetch the full profile for survivors, verify again on full data, extract into the output schema.
     Candidates that could not be enriched (blocked, failed, over the cap) are kept as explicit
     search-only records instead of being dropped.

The function never raises for provider, network, budget or configuration failures. It returns the
result with ``status`` (ready | partial | empty | error) and structured ``errors``. It raises
``ValueError`` only for a query it cannot parse (bad user input, not an upstream failure).
"""
from __future__ import annotations

import datetime as _dt
import os
import re
import time
from collections import Counter
from dataclasses import dataclass
from typing import Any

from .client import CREDIT_COST, LinkedInSource, make_client
from .config import Config, ConfigError
from .errors import (RUN_STOPPING, BudgetExceeded, RetrievalError, SocialFetchError, make_error,
                     to_retrieval_error)
from .extract import (_positions, build_record, build_search_only_record, current_internship_at,
                      find_target_position, usc_education)
from .normalize import (COMPANY_SLUGS, INTERN_PAT, USC_NAME, ParsedQuery, canon_company, cohort_for, is_usc,
                        match_title, parse_query)

SCHEMA_VERSION = "1.0"
MAX_COMPANY_IDS = 20          # people search accepts at most 20 numeric IDs
MAX_EXACT_ORG_MATCHES = 3     # bounded: several orgs with the exact same name are an ambiguity, not a cohort

_ACCOUNT_BALANCE_NOTE = ("SocialFetch does not expose a free balance check, so the remaining account balance is "
                         "unknown. Free-trial allowances are not assumed.")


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
    school_filter: bool = True        # False enables an explicitly labelled company-wide fallback
    max_credits: int | None = None    # per-run cap override (live only); None = Config.max_credits_per_run (80)
    run_timeout_s: float | None = None  # wall-clock limit for the run; None = Config.run_timeout_s (60 s)


# ============================================================================== estimates

def _company_plan(q: ParsedQuery | None, opts: SearchOptions) -> tuple[str, list[tuple[str, dict]]]:
    """(method, [(endpoint, params)]) that company resolution will call, without calling anything."""
    if not opts.use_company_filter:
        return "disabled", []
    if os.environ.get("PATHWISE_COMPANY_IDS"):
        return "override", []
    if q is None:
        return "unknown_company", [("/v2/linkedin/organizations/search", {})]
    slugs = COMPANY_SLUGS.get(q.canonical_company)
    if slugs:
        use = slugs if opts.include_subsidiaries else slugs[:1]
        return "slug_resolve", [("/v2/linkedin/organizations/resolve", {"slug": s}) for s in use]
    return "organization_search", [("/v2/linkedin/organizations/search", {"keyword": q.company_input, "count": 10})]


def estimate_credits(opts: SearchOptions, usc_ids_known: bool = False, *, query: str | None = None,
                     role: str | None = None, company: str | None = None, client: Any = None,
                     config: Config | None = None) -> dict[str, Any]:
    """Worst-case credit estimate from the actual options. Makes no network call.

    Without a query the company is unknown, so it is priced as an 8-credit organization search (the
    conservative case), not a 3-credit slug resolve. Pass ``client`` to subtract lookups already cached.
    """
    q = parse_query(query or f"{role} at {company}", role, company) if (query or (role and company)) else None
    cfg = config or getattr(client, "config", None) or Config()
    calls: dict[str, list[tuple[str, dict]]] = {"school_lookup": [], "company_lookup": [], "people_search": [],
                                                 "profile_enrichment": []}
    if opts.school_filter and not (usc_ids_known or os.environ.get("PATHWISE_USC_SCHOOL_IDS")):
        calls["school_lookup"] = [("/v2/linkedin/schools/search", {"keyword": USC_NAME}),
                                  ("/v2/linkedin/schools/search", {"keyword": "USC"})]
    method, company_calls = _company_plan(q, opts)
    calls["company_lookup"] = company_calls
    n_titles = min(opts.max_title_variants, len(q.search_titles)) if q else opts.max_title_variants
    n_search = max(0, n_titles) * max(0, opts.max_pages)
    calls["people_search"] = [("/v2/linkedin/people/search", {})] * n_search
    n_prof = 0 if opts.enrich == "never" else min(opts.max_profiles, n_search * opts.page_size)
    calls["profile_enrichment"] = [("/v2/linkedin/profiles", {})] * max(0, n_prof)

    is_cached = getattr(client, "is_cached", None)
    by_stage: dict[str, dict[str, int]] = {}
    for stage, cs in calls.items():
        credits = sum(CREDIT_COST[e] for e, _ in cs)
        cached = sum(CREDIT_COST[e] for e, p in cs if p and is_cached and is_cached(e, p))
        by_stage[stage] = {"calls": len(cs), "credits": credits, "cached_credits": cached}
    total = sum(s["credits"] for s in by_stage.values())
    cached_total = sum(s["cached_credits"] for s in by_stage.values())
    cap = opts.max_credits if opts.max_credits is not None else cfg.max_credits_per_run
    return {
        # Backwards-compatible keys.
        "school_and_company_lookup": by_stage["school_lookup"]["credits"] + by_stage["company_lookup"]["credits"],
        "people_search": by_stage["people_search"]["credits"],
        "profile_enrichment": by_stage["profile_enrichment"]["credits"],
        "max_total": total,
        # Additions.
        "estimated_max": total,
        "cached_credits": cached_total,
        "estimated_max_after_cache": total - cached_total,
        "by_stage": by_stage,
        "company_method": method,
        "title_variants": n_titles,
        "cap": cap,
        "within_cap": total - cached_total <= cap,
        "actual_spend": None,
        "account_balance": None,
        "account_balance_known": False,
        "notes": ["List prices; actual spend is meta.creditsCharged and is reported after the run.",
                  "Profile calls are a maximum: only candidates that pass local pre-screening are enriched.",
                  _ACCOUNT_BALANCE_NOTE],
    }


def preflight(query: str = "", *, role: str | None = None, company: str | None = None,
              options: SearchOptions | None = None, config: Config | None = None,
              client: Any = None) -> dict[str, Any]:
    """Budget + configuration check for a search, for the backend to call before ``find_usc_alumni``.

    Makes no network call and spends nothing. ``ok`` is False when live mode has no key or the
    uncached worst case exceeds the cap (the run would still stop safely at the cap, returning partial).
    """
    cfg = config or getattr(client, "config", None) or Config()
    opts = options or SearchOptions()
    est = estimate_credits(opts, query=query or None, role=role, company=company, client=client, config=cfg)
    live = cfg.mode == "live"
    configured = (not live) or cfg.key_present
    return {
        "mode": cfg.mode,
        "live": live,
        "key_present": cfg.key_present,
        "configured": configured,
        "estimate": est,
        "will_spend_credits": live and est["estimated_max_after_cache"] > 0,
        "ok": configured and (not live or est["within_cap"]),
        "network_calls_made": 0,
    }


# ============================================================================== helpers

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


def resolve_company(client: LinkedInSource, q: ParsedQuery, include_subsidiaries: bool,
                    warnings: list[str]) -> tuple[list[str], dict[str, Any]]:
    """People search only accepts numeric company IDs. Returns (ids, resolution) where resolution
    explains how each candidate ID was chosen or rejected and whether the name was ambiguous."""
    res: dict[str, Any] = {"input": q.company_input, "canonical": q.canonical_company, "method": None,
                           "ids": [], "candidates": [], "ambiguous": False}
    env = os.environ.get("PATHWISE_COMPANY_IDS")
    if env:
        ids = list(dict.fromkeys(i for i in (_numeric(x) for x in env.split(",")) if i))[:MAX_COMPANY_IDS]
        res.update(method="override", ids=ids,
                   candidates=[{"id": i, "name": None, "selected": True, "reason": "numeric_override"} for i in ids])
        return ids, res
    slugs = COMPANY_SLUGS.get(q.canonical_company)
    ids: list[str] = []
    if slugs:
        res["method"] = "slug_resolve"
        for n, slug in enumerate(slugs if include_subsidiaries else slugs[:1]):
            oid = _numeric(client.resolve_organization(slug))
            reason = ("curated_slug" if n == 0 else "curated_subsidiary_slug") if oid else "slug_not_found"
            res["candidates"].append({"id": oid, "name": None, "slug": slug, "selected": bool(oid and oid not in ids),
                                      "reason": reason})
            if oid and oid not in ids:
                ids.append(oid)
    else:
        res["method"] = "organization_search"
        orgs = client.search_organizations(q.company_input)
        exact = [o for o in orgs if canon_company(o.get("name")) == q.canonical_company]
        for o in orgs[:10]:
            oid = _numeric(o.get("liveOrganizationId") or o.get("entityId"))
            if o in exact and oid and oid not in ids and len(ids) < MAX_EXACT_ORG_MATCHES:
                ids.append(oid)
                reason, selected = "exact_name_match", True
            elif o in exact:
                reason, selected = ("exact_name_match_over_limit" if oid else "no_numeric_id"), False
            else:
                reason, selected = "not_exact_name", False
            res["candidates"].append({"id": oid, "name": o.get("name"), "selected": selected, "reason": reason})
        res["ambiguous"] = len(exact) > 1 or (not exact and len(orgs) > 0)
        if len(exact) > 1:
            warnings.append(f'{len(exact)} LinkedIn organizations are named exactly "{q.company_input}"; searched '
                            f"{len(ids)} of them. Set PATHWISE_COMPANY_IDS to pick one.")
        elif not exact and orgs:
            warnings.append(f'No LinkedIn organization is named exactly "{q.company_input}" (closest: '
                            + ", ".join(f'"{o.get("name")}"' for o in orgs[:3])
                            + "). None was used; set PATHWISE_COMPANY_IDS to choose one.")
    ids = ids[:MAX_COMPANY_IDS]
    res["ids"] = ids
    if not ids:
        res["method"] = res["method"] or "unresolved"
        warnings.append(f'Could not resolve a LinkedIn company ID for "{q.company_input}"; searched without '
                        "the company filter (results are still verified locally). Set PATHWISE_COMPANY_IDS to fix.")
    return ids, res


def resolve_company_ids(client: LinkedInSource, q: ParsedQuery, include_subsidiaries: bool,
                        warnings: list[str]) -> list[str]:
    """Backwards-compatible wrapper around ``resolve_company``."""
    return resolve_company(client, q, include_subsidiaries, warnings)[0]


class SchoolNotResolved(RuntimeError):
    pass


def resolve_usc_ids(client: LinkedInSource) -> list[str]:
    env = os.environ.get("PATHWISE_USC_SCHOOL_IDS")
    if env:
        return [i for i in (_numeric(x) for x in env.split(",")) if i][:MAX_COMPANY_IDS]
    # Keep USC itself plus its own school pages (Viterbi, Marshall, ...), never South Carolina etc.
    # The API takes at most 20 numeric IDs; exact "University of Southern California" goes first.
    ids: list[str] = []
    rows = client.search_schools(USC_NAME) + client.search_schools("USC")
    rows.sort(key=lambda s: (s.get("name") or "").strip().lower() != USC_NAME.lower())
    for s in rows:
        sid = _numeric(s.get("organizationId"))
        if sid and is_usc({"schoolName": s.get("name")}, set()) and sid not in ids:
            ids.append(sid)
    ids = ids[:MAX_COMPANY_IDS]
    if not ids:
        raise SchoolNotResolved("Could not resolve USC's LinkedIn school ID. Set PATHWISE_USC_SCHOOL_IDS manually.")
    return ids


def _has_full_sections(p: dict) -> bool:
    return bool(_positions(p)) and bool(p.get("education"))


def _prescreen(p: dict, q: ParsedQuery, usc_ids: set[str], opts: SearchOptions) -> str | None:
    """Reason to reject from the search record alone, or None to keep. Only rejects on evidence."""
    if _positions(p) and not find_target_position(p, q.canonical_role, q.canonical_company,
                                                  opts.include_subsidiaries, opts.require_current):
        if cohort_for(q.canonical_role) == "full_time" and current_internship_at(p, q.canonical_company,
                                                                                 opts.include_subsidiaries):
            return "current_intern"
        return "not_in_target_role"
    if opts.school_filter and p.get("education") and not usc_education(p, usc_ids):
        return "not_usc"
    return None


def _client_cap(client: Any) -> int | None:
    return getattr(client, "max_credits", None)


def _begin(client: Any, opts: SearchOptions) -> None:
    begin = getattr(client, "begin_run", None)
    if callable(begin):
        begin(max_credits=opts.max_credits, run_timeout_s=opts.run_timeout_s)


def _status(alumni: list, candidates: list, errors: list[RetrievalError]) -> str:
    """ready | partial | empty | error.

    Only errors that could have hidden matches count: any blocking error, and any failed search or
    enrichment call. A non-blocking company-lookup failure (the search then ran without the company
    filter and was verified locally) is reported in ``errors`` but does not by itself downgrade the status.
    """
    lossy = [e for e in errors if e.blocking or e.stage in ("people_search", "profile_enrichment")]
    if alumni or candidates:
        return "partial" if lossy else "ready"
    return "error" if lossy else "empty"


# ============================================================================== main

def find_usc_alumni(query: str, *, role: str | None = None, company: str | None = None,
                    client: LinkedInSource | None = None, options: SearchOptions | None = None) -> dict[str, Any]:
    opts = options or SearchOptions()
    q = parse_query(query, role, company)          # ValueError: bad input, the caller's problem
    t0 = time.monotonic()
    warnings: list[str] = []
    errors: list[RetrievalError] = []
    excluded: Counter[str] = Counter()
    alumni: list[dict] = []
    search_only: list[dict] = []
    titles = q.search_titles[: opts.max_title_variants]
    usc_ids: list[str] = []
    company_ids: list[str] = []
    company_res: dict[str, Any] = {"input": q.company_input, "canonical": q.canonical_company,
                                   "method": "disabled" if not opts.use_company_filter else None,
                                   "ids": [], "candidates": [], "ambiguous": False}
    candidates: dict[str, dict] = {}
    cohort = cohort_for(q.canonical_role)
    stopped: RetrievalError | None = None          # first run-stopping error

    if client is None:
        try:
            client = make_client()
        except ConfigError as e:
            errors.append(to_retrieval_error(e, "config"))
            client = None
    est = estimate_credits(opts, query=query, role=role, company=company,
                           config=getattr(client, "config", None) or Config())

    def fail(exc: BaseException, stage: str, blocking: bool | None = None) -> RetrievalError:
        nonlocal stopped
        err = to_retrieval_error(exc, stage, blocking=blocking)
        errors.append(err)
        if err.code in RUN_STOPPING and stopped is None:
            stopped = err
        warnings.append(f"{stage.replace('_', ' ')}: {err.message}")
        return err

    if client is not None:
        _begin(client, opts)
        # ---- school ----------------------------------------------------------------------------
        if opts.school_filter:
            try:
                usc_ids = resolve_usc_ids(client)
            except SchoolNotResolved:
                errors.append(make_error("school_not_resolved", "school_lookup"))
                warnings.append("Could not resolve USC's LinkedIn school ID. Set PATHWISE_USC_SCHOOL_IDS manually.")
            except (SocialFetchError, BudgetExceeded) as e:
                fail(e, "school_lookup", blocking=True)
        usc_set = set(usc_ids)
        school_ready = bool(usc_ids) or not opts.school_filter

        # ---- company ---------------------------------------------------------------------------
        if school_ready and opts.use_company_filter:
            try:
                company_ids, company_res = resolve_company(client, q, opts.include_subsidiaries, warnings)
            except (SocialFetchError, BudgetExceeded) as e:
                err = fail(e, "company_lookup")
                if not err.blocking:
                    company_res["method"] = "failed"
                    warnings.append("Company lookup failed; searched without the company filter "
                                    "(results are still verified locally).")

        # ---- search ----------------------------------------------------------------------------
        if school_ready and stopped is None:
            for title in titles:
                start = 0
                for _page in range(opts.max_pages):
                    try:
                        data = client.search_people(title=title, school_ids=usc_ids or None,
                                                    count=opts.page_size, start=start,
                                                    current_company=",".join(company_ids) or None)
                    except (SocialFetchError, BudgetExceeded) as e:
                        fail(e, "people_search")
                        break                       # next title variant, unless the run is stopped
                    people = [p for p in (data.get("people") or []) if isinstance(p, dict)]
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
                if stopped is not None:
                    break

        # ---- screen + enrich -------------------------------------------------------------------
        company_filter_applied = bool(company_ids)
        enriched_count = 0

        def keep_sparse(rec: dict, reason: str) -> None:
            if cohort == "full_time" and INTERN_PAT.search(rec.get("headline") or ""):
                excluded["current_intern"] += 1    # an intern is not part of a full-time cohort
                return
            out = build_search_only_record(rec, canonical_role=q.canonical_role, canonical_company=q.canonical_company,
                                           usc_ids=usc_set, include_subsidiaries=opts.include_subsidiaries,
                                           require_current=opts.require_current,
                                           require_usc=opts.school_filter,
                                           company_filter_applied=company_filter_applied, reason=reason)
            if out is None:
                excluded["company_unverified"] += 1
            else:
                search_only.append(out)

        enrich_stop_reason: str | None = None
        for k, rec in candidates.items():
            reason = _prescreen(rec, q, usc_set, opts)
            if reason:
                excluded[reason] += 1
                continue
            if enrich_stop_reason or stopped is not None:
                excluded["not_checked"] += 1
                keep_sparse(rec, enrich_stop_reason or stopped.code)
                continue
            want = opts.enrich == "always" or (opts.enrich == "auto" and not _has_full_sections(rec))
            profile, enriched, from_cache = rec, False, False
            if want:
                if enriched_count >= opts.max_profiles:
                    excluded["over_max_profiles"] += 1
                    keep_sparse(rec, "over_max_profiles")
                    continue
                try:
                    hits_before = client.usage.cache_hits
                    full = client.get_profile(entity_id=rec["entityId"]) if rec.get("entityId") \
                        else client.get_profile(handle=rec.get("handle") or k[2:])
                    from_cache = client.usage.cache_hits > hits_before
                    enriched_count += 1
                except (SocialFetchError, BudgetExceeded) as e:
                    err = fail(e, "profile_enrichment")
                    warnings[-1] = (f"Stopped fetching profiles: {err.message}" if err.blocking
                                    else f"Skipped one profile: {err.message}")
                    if err.blocking:
                        # Billing/auth/budget/deadline: stop enriching, keep this and every later candidate.
                        excluded["budget_exhausted" if err.code == "budget_exhausted" else "profile_fetch_blocked"] += 1
                        enrich_stop_reason = err.code
                        keep_sparse(rec, err.code)
                    else:
                        excluded["profile_fetch_error"] += 1
                        keep_sparse(rec, "profile_fetch_error")
                    continue
                if full is None:
                    excluded["profile_not_found"] += 1
                    continue
                profile, enriched = full, True
            elif not _has_full_sections(rec):
                keep_sparse(rec, "enrichment_disabled")
                continue
            out = build_record(profile, canonical_role=q.canonical_role, canonical_company=q.canonical_company,
                               usc_ids=usc_set, include_subsidiaries=opts.include_subsidiaries,
                               require_current=opts.require_current, require_usc=opts.school_filter,
                               from_cache=from_cache, enriched=enriched)
            if out is None:
                has_role = find_target_position(profile, q.canonical_role, q.canonical_company,
                                                opts.include_subsidiaries, opts.require_current)
                if not has_role and cohort == "full_time" and current_internship_at(
                        profile, q.canonical_company, opts.include_subsidiaries):
                    excluded["current_intern"] += 1
                else:
                    excluded["not_usc" if has_role and opts.school_filter else "not_in_target_role"] += 1
                continue
            alumni.append(out)

    alumni.sort(key=lambda a: (a["target_role"]["match_type"] != "exact",
                               -(int((a["target_role"]["start"] or "0-0").replace("-", "")))))

    status = _status(alumni, search_only, errors)
    coverage = _mock_coverage(client, q) if client is not None else None
    if coverage is not None and not coverage["company_in_fixtures"]:
        warnings.append(f'Mock mode: no bundled fixture profile currently works at "{q.company_input}". This '
                        "result reflects fixture coverage, not real alumni. Fixture companies: "
                        + ", ".join(coverage["fixture_companies"]) + ".")
    elif coverage is not None and not coverage["role_in_fixtures"]:
        warnings.append(f'Mock mode: no fixture record holds a "{q.canonical_role}" role at "{q.company_input}", so '
                        "this result reflects fixture coverage, not real alumni.")
    if status == "empty":
        scope = "USC alumni" if opts.school_filter else "company-wide profiles"
        warnings.append(f"No matching {scope} found. Try include_subsidiaries=True, a broader role, "
                        "or more title variants/pages.")
    elif not alumni and search_only:
        warnings.append(f"{len(search_only)} candidate(s) passed the search filters but could not be enriched; "
                        "they are listed in search_only_candidates without career histories.")

    usage = getattr(client, "usage", None)
    by_stage = {name: st.to_dict() for name, st in (usage.stages.items() if usage else [])}
    cap = _client_cap(client)
    result: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "source": getattr(client, "source_name", None) or ("mock" if Config().mode != "live" else "socialfetch"),
        "status": status,
        "query": {
            "raw": q.raw,
            "role_input": q.role_input,
            "company_input": q.company_input,
            "canonical_role": q.canonical_role,
            "canonical_company": q.canonical_company,
            "cohort": cohort,
            "title_variants_searched": titles,
            "school": {"name": USC_NAME, "linkedin_school_ids": usc_ids},
            "company_linkedin_ids": company_ids,
            "company_resolution": company_res,
            "options": vars(opts),
        },
        "stats": {
            "candidates_seen": len(candidates) + excluded["duplicate"] + excluded["no_stable_id"],
            "unique_candidates": len(candidates),
            "matched": len(alumni),
            "search_only": len(search_only),
            "pattern_eligible": sum(1 for a in alumni if a["data_quality"]["supports_patterns"]),
            "excluded": dict(excluded),
            "api_calls": usage.api_calls if usage else 0,
            "attempts": usage.attempts if usage else 0,
            "cache_hits": usage.cache_hits if usage else 0,
            "credits_used": usage.credits_used if usage else 0,
            "by_stage": by_stage,
            "credits": {
                "estimated_max": est["estimated_max"],
                "cap": cap,
                "actual_spend": usage.credits_used if usage else 0,
                "unreported_charge_calls": usage.unreported_charge_calls if usage else 0,
                "cached_calls": usage.cache_hits if usage else 0,
                "account_balance": None,
                "account_balance_known": False,
            },
            "elapsed_s": round(time.monotonic() - t0, 3),
        },
        "alumni": alumni,
        "search_only_candidates": search_only,
        "errors": [e.to_dict() for e in errors],
        "warnings": warnings,
    }
    if coverage is not None:
        result["mock_coverage"] = coverage
    return result


def _mock_coverage(client: Any, q: ParsedQuery) -> dict[str, Any] | None:
    cov = getattr(client, "coverage", None)
    if getattr(client, "source_name", None) != "mock" or not callable(cov):
        return None
    c = cov()
    at_company = [p for p in c["current_positions"] if canon_company(p["company"]) == q.canonical_company]
    return {"company_in_fixtures": bool(at_company),
            "role_in_fixtures": any(match_title(p["title"], q.canonical_role) for p in at_company),
            "fixture_companies": c["companies"],
            "note": "Mock results come only from invented fixture records."}


# ============================================================================== transition helper

def raise_for_status(result: dict[str, Any]) -> dict[str, Any]:
    """Re-raise the first blocking error of an ``error`` result as the exception older callers expect
    (``SocialFetchError`` / ``BudgetExceeded`` / ``ConfigError`` / ``RuntimeError``). Returns ``result``
    unchanged for ready / partial / empty. Lets the backend keep its exception mapping while migrating."""
    if result.get("status") != "error":
        return result
    errs = result.get("errors") or []
    err = next((e for e in errs if e.get("blocking")), errs[0] if errs else None)
    if err is None:
        return result
    code, http = err.get("code"), err.get("http_status") or 0
    if code == "budget_exhausted":
        raise BudgetExceeded(err["message"], endpoint=err.get("endpoint"))
    if code == "not_configured":
        raise ConfigError("SOCIALFETCH_API_KEY is not set. Put it in your environment (see .env.example) "
                          "or run in mock mode (PATHWISE_LINKEDIN_MODE=mock).")
    if code == "school_not_resolved":
        raise SchoolNotResolved("Could not resolve USC's LinkedIn school ID. Set PATHWISE_USC_SCHOOL_IDS manually.")
    provider_code = err.get("provider_code") or code
    raise SocialFetchError(http, provider_code, err["message"], err.get("request_id"), endpoint=err.get("endpoint"),
                           kind=code, retryable=err.get("retryable"), retry_after_s=err.get("retry_after_s"))
