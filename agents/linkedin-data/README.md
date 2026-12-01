# pathwise_linkedin

Give it a dream job like **"Google SWE"**. It finds USC alumni who hold that job right now and pulls out
what they did at USC (degree, clubs, courses, internships, research, TA work, projects, honors) and after USC
(every role leading up to the dream job). The output is one JSON file that the career-trajectory agents read.

Python 3.10+, standard library only. No `pip install` needed (`jsonschema` is optional, for the schema test).

## Quick start (no API key, no cost)

```bash
python -m pathwise_linkedin "GOOGLE SWE"                  # mock mode, prints JSON
python -m pathwise_linkedin "PM at Meta" -o out.json
python -m unittest discover -s tests                       # 14 tests, offline
```

```python
from pathwise_linkedin import find_usc_alumni, SearchOptions
result = find_usc_alumni("Google SWE")                     # mock by default
for a in result["alumni"]:
    print(a["person"]["full_name"], a["usc"]["internships"], a["trajectory_summary"])
```

Mock mode serves 8 invented people from `pathwise_linkedin/fixtures/`, built to hit the edge cases: a duplicate
across searches, a University of *South* Carolina grad, a Google PM, an Engineering Manager, a current intern,
an ex-Googler, and a YouTube engineer. Regenerate them with `python tools/make_fixtures.py pathwise_linkedin/fixtures`.

## Live mode (spends SocialFetch credits)

```bash
export SOCIALFETCH_API_KEY=sfk_...                         # server-side only, never in frontend code or git
python -m pathwise_linkedin "Google SWE" --estimate        # worst-case cost, makes no calls
python -m pathwise_linkedin "Google SWE" --live --max-credits 80 -o google_swe.json
```

Live mode asks for confirmation, enforces a hard credit cap per run (`--max-credits`, default 150), and stops
before any call that would exceed it. Every response is cached in `.cache/socialfetch/` (searches 7 days,
profiles 30 days, school IDs 1 year), so re-running the same query costs 0 credits.

### Cost per query (SocialFetch list prices, Dec 2026)

| Step | Endpoint | Credits |
|---|---|---|
| Resolve USC school ID(s) (once, then cached) | `GET /v2/linkedin/schools/search` ×2 | 6 |
| Resolve company ID (once, then cached) | `GET /v2/linkedin/organizations/resolve` | 3 |
| Search people, per title variant per page (≤50 people) | `GET /v2/linkedin/people/search` | 8 |
| Full profile, per candidate | `GET /v2/linkedin/profiles` | 5 |

Default run (2 title variants, 1 page, 10 profiles) is **75 credits worst case**. The free trial is 100 credits;
the Starter plan is $29/mo for 18k credits. Use `--enrich auto` to skip profile calls when search rows already
contain experience and education.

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

Schema: `schema/alumni_result.schema.json` (JSON Schema 2020-12). Example: `examples/google_swe.mock.json`.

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
    data_quality: { enriched_with_full_profile, from_cache, missing_sections[] } } ],
  warnings: [] }
```

Each experience has `category`: `internship | research | teaching | leadership | part_time | freelance | full_time | other`.

## Known limits (verify on the first live run)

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
redistribute profiles, and delete `.cache/` when the demo ends (`python -m pathwise_linkedin --clear-cache`).

## Swapping data providers

The pipeline only depends on the `LinkedInSource` protocol in `client.py` (`search_schools`, `search_people`,
`get_profile`). To use a different provider, write one class that implements those three methods.
