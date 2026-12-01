# LinkedIn retrieval contract: handoff

For Ximena (backend, frontend, `CONTRACTS.md`) and Olivia (career analysis). This module still emits alumni
schema **1.0**; everything below is an optional addition, so existing consumers keep working. Integrate it into
`CONTRACTS.md` on your side; this folder does not edit backend or analysis files.

## Fixtures (validate against `schema/alumni_result.schema.json`)

| File (`examples/contract/`) | `status` | What it shows |
|---|---|---|
| `ready.json` | `ready` | 2 enriched, verified alumni, no errors |
| `partial_blocked_enrichment.json` | `partial` | profile #2 refused (402 `payment_history_required`): 1 alumnus kept, 3 search-only survivors |
| `empty_no_coverage.json` | `empty` | retrieval completed, nothing matched (mock has nobody at Netflix; see `mock_coverage`) |
| `error_auth.json` | `error` | 401 at the first lookup: no results, one blocking `auth_failed` error |

All people are invented. Regenerate with `python tools/make_contract_fixtures.py` (offline, 0 credits); a test
fails if they drift from the code.

## Interface additions

```python
from pathwise_linkedin import (find_usc_alumni, SearchOptions, preflight, provider_status,
                               raise_for_status, estimate_credits)

provider_status()                          # health flags; no network, no credits
preflight("Google SWE", options=SearchOptions(max_credits=80))   # budget check; no network, no credits
result = find_usc_alumni("Google SWE", options=SearchOptions(max_credits=80, run_timeout_s=60))
raise_for_status(result)                   # optional: old exceptions for status == "error"
```

- `SearchOptions.max_credits` (per-run cap, default `Config.max_credits_per_run` = 80, env
  `PATHWISE_MAX_CREDITS`) and `SearchOptions.run_timeout_s` (default 60 s, env `PATHWISE_RUN_TIMEOUT`).
- `find_usc_alumni` no longer raises for provider, network, budget, timeout or missing-key failures. It raises
  `ValueError` only for an unparseable query. **Backend today maps exceptions in `search_alumni`; with this
  change an auth/billing failure arrives as `status: "error"` instead.** Either read `status`/`errors`, or call
  `raise_for_status(result)` right after `find_usc_alumni` to keep the current `provider_error` mapping
  unchanged (it raises `SocialFetchError` with the same `status`/`code`, `BudgetExceeded`, or a `RuntimeError`
  whose message names `SOCIALFETCH_API_KEY` / `school ID`). Backend tests still pass unchanged (36/36).
- `preflight(...)` returns `{mode, live, key_present, configured, estimate, will_spend_credits, ok,
  network_calls_made: 0}`. `estimate` has `estimated_max`, `cached_credits`, `estimated_max_after_cache`,
  `by_stage{school_lookup, company_lookup, people_search, profile_enrichment: {calls, credits, cached_credits}}`,
  `company_method`, `cap`, `within_cap`, `actual_spend: null`, `account_balance: null`,
  `account_balance_known: false`, plus the old keys `max_total`, `school_and_company_lookup`, `people_search`,
  `profile_enrichment`.
- `provider_status()` returns `{mode, live, key_present, configured, max_credits_per_run, cache_dir,
  account_balance: null, account_balance_known: false}`. It never contains the key.
- `pathwise_linkedin.testing` has `FakeSocialFetchServer`, `http(...)`, `raw(...)`, `read_raises(...)`,
  `live_test_client(...)` for producing blocked/partial/error results in backend tests with zero credits.

## Field definitions (for Ximena)

### `status`

| Value | Meaning | UI guidance |
|---|---|---|
| `ready` | Results, and no error that could have hidden matches | normal |
| `partial` | Results, but some calls failed or were refused (e.g. enrichment blocked, budget hit) | show results + "some profiles couldn't be loaded" |
| `empty` | Retrieval finished and nothing matched. Not an upstream failure | "no alumni found" |
| `error` | No results **because** retrieval failed (auth, billing, cap, timeout, missing key, school lookup) | show the error; do not say "no alumni" |

A non-blocking company-lookup failure (search then ran without the company filter and was verified locally) is
listed in `errors` but does not by itself downgrade the status.

### `errors[]`

| Field | Type | Notes |
|---|---|---|
| `code` | enum | `auth_failed`, `forbidden`, `insufficient_credits`, `payment_required`, `rate_limited`, `upstream_unavailable`, `timeout`, `network_error`, `malformed_response`, `bad_request`, `not_found`, `http_error`, `budget_exhausted`, `run_deadline_exceeded`, `not_configured`, `not_cached`, `school_not_resolved`, `internal_error` |
| `stage` | enum | `config`, `school_lookup`, `company_lookup`, `people_search`, `profile_enrichment` |
| `http_status` | int or null | null for timeouts, network errors, local cap, config |
| `endpoint` | string or null | path only, never query params |
| `message` | string | fixed safe text per code; never the provider's message or body |
| `request_id` | string or null | provider request id when sent, sanitized |
| `blocking` | bool | true = this stopped the stage or the run; later work was not attempted |
| `retryable` | bool | true for rate limit, 5xx, timeout, network, run deadline |
| `retry_after_s` | number or null | when the provider asked for a wait we did not take |
| `provider_code` | string or null | sanitized provider code, e.g. `insufficient_credits` |

Status/code mapping: 401 or an auth code → `auth_failed`; 402 → `insufficient_credits` / `payment_required`
by code; 403 → `forbidden`; 429 → `rate_limited` unless the code is `insufficient_credits` (then billing, never
retried); 5xx → `upstream_unavailable`; 400/422 → `bad_request`. Auth, billing, rate limit, cap, deadline,
`not_configured` and `not_cached` stop every later call in the run.

### `search_only_candidates[]`

People who passed the provider's search but were never enriched (enrichment blocked, failed, over the
profile cap, budget/deadline hit, or `enrich="never"`). Never mixed into `alumni[]`.

- `person`: same identity fields as alumni (`id, entity_id, handle, full_name, profile_url, headline, location`).
  The backend's existing identity stripping applies.
- `target_role`: `null` unless the search row itself carried a matching current position. Never parsed from the
  headline.
- `usc`, `trajectory_summary`: always `null`. No education, skills, dates or history are inferred.
- `verification.{usc, role, company}`: `verified` (checked on the row's own data) or `search_filtered` (only
  known to have passed the remote filter). `match_verification` is `verified` only if all three are.
- `data_quality`: `enriched: false`, `supports_patterns: false`, `history_available: false`,
  `not_enriched_reason` (an error code, `over_max_profiles` or `enrichment_disabled`), `missing_sections`.
- Rows whose headline says intern are left out of a full-time cohort (`stats.excluded.current_intern`).

### Additions inside `alumni[]`

- `verification`: always `{usc, role, company} = "verified"`.
- `data_quality.enriched` (= `enriched_with_full_profile`), `match_verification: "verified"`,
  `history_available`, `supports_patterns`.
- Every experience (and `target_role`): `start_precision`, `end_precision` = `"month" | "year" | null`. `"year"`
  means the `-01` / `-12` month in the date is a placeholder.
- `target_role.first_started_precision`.
- `trajectory_summary.timing_quality = {elapsed_years_usable, graduation_precision, target_start_precision,
  flags[]}` with flags `graduation_missing`, `graduation_year_only`, `target_start_missing`,
  `target_start_year_only`, `target_started_before_graduation`.
- `trajectory_summary.years_from_graduation_to_target` is now `null` when the target started before graduation
  (the dates themselves are kept as LinkedIn gave them).

### Other top-level additions

- `query.cohort`: `full_time` (default; current interns excluded and counted as `excluded.current_intern`) or
  `internship` (when the target role is itself an internship).
- `query.company_resolution = {input, canonical, method, ids[], ambiguous, candidates[{id, name, selected,
  reason}]}`; `method` is `override | slug_resolve | organization_search | unresolved | failed | disabled`;
  reasons include `numeric_override`, `curated_slug`, `curated_subsidiary_slug`, `exact_name_match`,
  `exact_name_match_over_limit`, `not_exact_name`. No fuzzy ID is ever used.
- `stats`: `search_only`, `pattern_eligible`, `attempts`, `elapsed_s`,
  `by_stage.<stage> = {attempts, successful_calls, failed_calls, cache_hits, credits_charged,
  unreported_charge_calls}`, `credits = {estimated_max, cap, actual_spend, unreported_charge_calls, cached_calls,
  account_balance: null, account_balance_known: false}`. `credits_used` (existing) = actual spend from
  `meta.creditsCharged`.
- `stats.excluded` keeps its old keys (`profile_fetch_blocked`, `profile_fetch_error`, `budget_exhausted`,
  `over_max_profiles`, `not_checked`, ...) and adds `current_intern`, `company_unverified`. `not_checked` now
  counts candidates that were kept as search-only after enrichment stopped.
- `mock_coverage` (mock source only): `{company_in_fixtures, role_in_fixtures, fixture_companies[], note}`.

## For Olivia (career analysis)

- Use only `alumni[]` records with `data_quality.supports_patterns == true` for career patterns, timing and
  benchmark counts (`stats.pattern_eligible` is that count). It requires an enriched full profile, a non-empty
  history, a dated target start and a USC graduation.
- `search_only_candidates[]` never count toward any pattern or benchmark. They have no history.
- For timing, use `years_from_graduation_to_target` only when `timing_quality.elapsed_years_usable` is true;
  treat `graduation_year_only` / `target_start_year_only` as low-precision (the month is a placeholder; year-only
  graduations are estimated from May).
- Internships during USC remain historical evidence in `usc.internships` /
  `trajectory_summary.returned_to_internship_company`; current interns are not in a full-time cohort.

## Remaining limitations

- Live provider codes are mapped from the docs and earlier observed responses; the docs could not be re-checked
  from this environment and no live call was made. Verify 401/402/403/429 bodies on the next authorized run.
- When the company is unresolved, the search runs without the company filter and enrichment may spend credits on
  non-matching people (verified out locally). Setting `PATHWISE_COMPANY_IDS` avoids this.
- There is no free way to read the account balance; it is always reported as unknown.
- The cache has no automatic purge. Expired entries are ignored but stay on disk until `--clear-cache`.
