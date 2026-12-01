# pathwise_linkedin

Give it a dream job like **"Google SWE"**. It finds USC alumni who hold that job right now and pulls out
what they did at USC (degree, clubs, courses, internships, research, TA work, projects, honors) and after USC
(every role leading up to the dream job). The output is one JSON file that the career-trajectory agents read.

Python 3.12/3.13, standard library only. No `pip install` needed (`jsonschema` is optional, for the schema test).

## Quick start (no API key, no cost)

```bash
python -m pathwise_linkedin "GOOGLE SWE"                  # mock mode, prints JSON
python -m pathwise_linkedin "PM at Meta" -o out.json
python -m unittest discover -s tests -v                    # 75 tests, offline, network blocked
```

```python
from pathwise_linkedin import find_usc_alumni, SearchOptions
result = find_usc_alumni("Google SWE")                     # mock by default
for a in result["alumni"]:
    print(a["person"]["full_name"], a["usc"]["internships"], a["trajectory_summary"])
```

Mock mode serves 10 invented people from `pathwise_linkedin/fixtures/`, built to hit the edge cases: a duplicate
across searches, a University of *South* Carolina grad, a Google PM, an Engineering Manager, a current intern,
an ex-Googler, a YouTube engineer, and a finance track at the fictional "Larkspur Capital" (an IB analyst who
returned from a summer internship, plus a current summer analyst). Regenerate them with
`python tools/make_fixtures.py pathwise_linkedin/fixtures`. Mock results carry `mock_coverage` and a warning
when the fixtures have nobody in the requested role/company, so an empty mock result is never mistaken for
"no real alumni".

## Live mode (spends SocialFetch credits)

```bash
export SOCIALFETCH_API_KEY=sfk_...                         # server-side only, never in frontend code or git
python -m pathwise_linkedin --status                       # config flags only, makes no calls
python -m pathwise_linkedin "Google SWE" --estimate        # preflight: worst case, cached work, cap; no calls
python -m pathwise_linkedin "Google SWE" --live --max-credits 80 -o google_swe.json
```

Live mode asks for confirmation, enforces a hard credit cap per run (`--max-credits` / `SearchOptions.max_credits`,
default **80**), and stops before any call that would exceed it. Requests time out after at most 10 s, are
attempted at most 3 times (numeric and HTTP-date `Retry-After` honored), and a whole run is limited to 60 s
(`PATHWISE_RUN_TIMEOUT`). Auth and billing refusals (401/402/403, `insufficient_credits` even on a 429) are never
retried. A wait that would exceed 20 s or the run limit is returned as a retryable error instead of slept through.

Every successful response is cached as soon as it arrives in **one root that does not depend on the cwd**:
`agents/linkedin-data/.cache/socialfetch/` (or `PATHWISE_CACHE_DIR`; relative values resolve against
`agents/linkedin-data/`). TTLs: searches 7 days, profiles 30 days, school/company lookups 1 year. Failed responses
are never cached. An interrupted run keeps what it paid for, so re-running costs only the calls not yet made.
Entries written by older versions under the doubly nested `.cache/socialfetch/socialfetch/` are still read
(and copied to the new root). `--cache-only` replays cached responses with no key and no network.

### Cost per query (SocialFetch list prices, Dec 2026)

| Step | Endpoint | Credits |
|---|---|---|
| Resolve USC school ID(s) (once, then cached) | `GET /v2/linkedin/schools/search` ×2 | 6 |
| Resolve company ID (once, then cached) | `GET /v2/linkedin/organizations/resolve` | 3 |
| Search people, per title variant per page (≤50 people) | `GET /v2/linkedin/people/search` | 8 |
| Full profile, per candidate | `GET /v2/linkedin/profiles` | 5 |

A company without a curated slug (anything but Google, Meta, Amazon, Microsoft, Apple, Goldman Sachs) is looked
up with `organizations/search`, which is **8** credits, and the estimate prices it that way.

Default run (2 title variants, 1 page, 10 profiles) is **75 credits worst case** for a curated company and 80 for
any other. The estimate uses the real title-variant count for the role, pages, profile cap and company-lookup
method, and subtracts lookups already in the cache. It separates `estimated_max`, `cached_credits`, the run's
`actual_spend` (sum of `meta.creditsCharged`, reported after the run) and the account balance, which is always
reported as unknown: there is no free balance check, and no trial allowance is assumed. Use `--enrich auto` to
skip profile calls when search rows already contain experience and education.

## How it works

1. **Parse** "GOOGLE SWE" / "SWE at Google" / "Software Engineer, Google" into `software engineer` @ `google`.
2. **USC school IDs + company ID.** Company slugs resolve via `/v2/linkedin/organizations/resolve`. People search only accepts numeric LinkedIn school IDs, so we look them up and keep
   USC plus its own schools (Viterbi, Marshall...). University of South Carolina, USC Upstate, and so on are excluded.
3. **People search** with `title` + `currentCompany` + `school`. The API accepts one title per request, so we
   run one search per title variant ("Software Engineer", "Software Development Engineer", ...).
4. **Dedupe** across variants and pages by `entityId` > `handle` > profile URL.
5. **Pre-screen** each search row locally, so we don't pay to enrich obvious non-matches.
6. **Enrich + verify** with the full profile, then re-check every rule on the full data:
   - Title: "Senior SWE III" counts as `level_variant`; Manager, Intern, Recruiter, and PM don't count.
   - Company: by slug or name. YouTube and DeepMind only count as Google with `--include-subsidiaries`.
   - Current: they must hold the role now, unless you pass `--include-past`.
   - USC: by school ID, then school URL, then name patterns.
7. **Extract** into the schema. Anything that started during the USC enrollment window goes in `usc.*`.
   Internships get a 3-month grace period after graduation; full-time jobs don't.

## Output

Schema: `schema/alumni_result.schema.json` (JSON Schema 2020-12, `schema_version` stays `"1.0"`; every addition
is optional). Example: `examples/google_swe.mock.json`. Four validating handoff fixtures, one per status, live in
`examples/contract/` (regenerate with `python tools/make_contract_fixtures.py`). Field definitions for consumers
are in [HANDOFF.md](HANDOFF.md).

`find_usc_alumni` does not raise for provider, network, budget or configuration failures; it returns
`status` (`ready | partial | empty | error`) and `errors[]`. It raises `ValueError` only for a query it cannot
parse. `raise_for_status(result)` re-raises an `error` result as the old exceptions for callers mid-migration.

```
{ schema_version, generated_at, source: "mock"|"socialfetch",
  query:  { raw, canonical_role, canonical_company, title_variants_searched, school{linkedin_school_ids} },
  stats:  { unique_candidates, matched, excluded{reason: n}, api_calls, cache_hits, credits_used },
  alumni: [ {
    person:       { id, full_name, profile_url, headline, location },
    target_role:  { title, company, start, match_type, first_started_in_role_at_company, ... },
    usc:          { degrees[], enrollment_window, clubs_and_activities[], courses[], experiences_during_usc[],
                    internships[], research[], organizations[], volunteering[], projects[], honors_and_awards[] },
    before_usc:   { experiences[] },
    after_usc:    { experiences[], roles_before_target[], projects[] },
    skills[], certifications[], other_education[],
    trajectory_summary: { usc_graduation, years_from_graduation_to_target, num_internships_during_usc,
                          had_research_during_usc, had_teaching_during_usc, companies_before_target,
                          returned_to_internship_company, ... },
    verification: { usc, role, company },           # all "verified" for alumni[]
    data_quality: { enriched_with_full_profile, enriched, match_verification, history_available,
                    supports_patterns, from_cache, missing_sections[] } } ],
  status: "ready"|"partial"|"empty"|"error",
  errors: [ { code, stage, http_status, endpoint, message, request_id, blocking, retryable, retry_after_s,
              provider_code } ],
  search_only_candidates: [ { person, target_role|null, verification, match_verification, data_quality } ],
  warnings: [] }
```

Each experience has `category`: `internship | research | teaching | leadership | part_time | freelance | full_time | other`.

## Known limits (verify on the first live run)

- Provider status/code pairs (401 `unauthorized`, 402 `insufficient_credits` / `payment_history_required`,
  403, 429 with or without `insufficient_credits`, 5xx) are handled from the documented and previously observed
  responses; the docs could not be re-checked from this environment. Unknown codes fall back to the HTTP status.
- When the company cannot be resolved exactly, the search runs without the company filter (results are still
  verified locally), which can spend profile credits on people at other companies. Set `PATHWISE_COMPANY_IDS`.
- Search-only candidates in mock mode can include people the real API's school filter would have removed,
  because the mock search is deliberately loose. They are always labeled `search_filtered`.

- `currentCompany` and `school` only accept numeric LinkedIn IDs (names get a 400). We resolve them first and
  cache them. To skip the lookups, set `PATHWISE_COMPANY_IDS` / `PATHWISE_USC_SCHOOL_IDS`.
- LinkedIn "courses" belong to the whole profile, not to a school. `courses_attribution` says `"usc"` only when
  USC is the person's only school.
- Clubs only show up if the person filled in "Activities and societies" or Organizations. Many profiles are
  sparse; `data_quality.missing_sections` flags what's absent.
- `reportedTotal` from search is not a guarantee of how many people are retrievable.

## Data use

SocialFetch returns publicly visible LinkedIn data and puts compliance on the user (LinkedIn's terms, privacy
law). For this demo: only collect what the agents need, keep the API key and cache server-side, don't
redistribute profiles, and delete the cache when the demo ends (`python -m pathwise_linkedin --clear-cache`).
TTL expiry only makes an entry ignored; **it does not delete the file**, so cached personal data stays on disk
until it is cleared. Demo caches must be deleted explicitly.

## Swapping data providers

The pipeline only depends on the `LinkedInSource` protocol in `client.py` (`search_schools`, `search_people`,
`get_profile`). To use a different provider, write one class that implements those three methods.
