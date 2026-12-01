"""Map a raw SocialFetch LinkedIn profile into the Pathwise alumni record (see schema/alumni_result.schema.json)."""
from __future__ import annotations

import re
from typing import Any

from .normalize import USC_NAME, canon_company, is_internship, is_usc, match_company, match_title

# Sparse search rows do not carry these sections; a search-only record lists them as missing instead of
# guessing them from a headline.
SEARCH_ONLY_MISSING = ["education", "experience_history", "skills", "courses", "projects", "education.activities"]

# ----------------------------------------------------------------------------- dates

def _ym(d: dict | None, default_month: int = 1) -> str | None:
    """LinkedIn often stores year-only dates. Starts default to January; pass default_month=12 for ends so
    a year-only end ("2017") covers that whole year instead of cutting it off in January."""
    if not d or not d.get("year"):
        return None
    return f"{int(d['year']):04d}-{int(d.get('month') or default_month):02d}"


def _prec(d: dict | None) -> str | None:
    """Precision LinkedIn actually gave for a date: "month", "year" or None (no date)."""
    if not d or not d.get("year"):
        return None
    return "month" if d.get("month") else "year"


def _mi(ym: str | None) -> int | None:
    """'2019-08' -> month index for comparisons."""
    if not ym:
        return None
    y, m = ym.split("-")
    return int(y) * 12 + int(m) - 1


def _pos_dates(p: dict) -> tuple[str | None, str | None, bool]:
    dp = p.get("durationParsed") or {}
    start = _ym(p.get("start")) or _ym(dp.get("start"))
    end = _ym(p.get("end"), 12) or _ym(dp.get("end"), 12)
    current = bool(p.get("isCurrent") or dp.get("present") or (start and not end and p.get("isCurrent") is None))
    return start, end, current


def _pos_precision(p: dict) -> tuple[str | None, str | None]:
    dp = p.get("durationParsed") or {}
    return (_prec(p.get("start")) or _prec(dp.get("start")), _prec(p.get("end")) or _prec(dp.get("end")))


# ----------------------------------------------------------------------------- helpers

def _positions(profile: dict) -> list[dict]:
    """SocialFetch exposes several position lists; take the most complete one."""
    cands = [profile.get(k) or [] for k in ("fullPositions", "allPositions", "positions", "currentPositions")]
    return max(cands, key=len)


def _org_name(p: dict) -> str | None:
    return p.get("organizationName") or (p.get("organization") or {}).get("name")


_SPLIT = re.compile(r"\s*(?:[,;•|\n]|\s-\s|\band\b(?=\s+[A-Z]))\s*")


def split_activities(text: str | None) -> list[str]:
    if not text:
        return []
    text = re.sub(r"^\s*activities and societies:\s*", "", text, flags=re.I)
    items = [i.strip(" .") for i in _SPLIT.split(text)]
    seen, out = set(), []
    for i in items:
        if len(i) > 1 and i.lower() not in seen:
            seen.add(i.lower())
            out.append(i)
    return out


_CAT_RULES = [
    ("research", re.compile(r"\bresearch|\blab\b|laborator|\bRA\b|undergraduate researcher|fellow\b", re.I)),
    ("teaching", re.compile(r"teaching assistant|\bTA\b|course producer|grader|tutor|instructor|section leader|\bCP\b", re.I)),
    ("leadership", re.compile(r"president|founder|co-founder|chair|captain|director|officer|treasurer|lead\b", re.I)),
]


def categorize(p: dict) -> str:
    title, etype = p.get("title") or "", (p.get("employmentType") or "").lower()
    if is_internship(title, etype):
        return "internship"
    for cat, pat in _CAT_RULES:
        if pat.search(title):
            return cat
    if "part" in etype:
        return "part_time"
    if "self" in etype or "freelance" in etype:
        return "freelance"
    return "full_time" if ("full" in etype or not etype) else "other"


def _exp(p: dict) -> dict[str, Any]:
    start, end, current = _pos_dates(p)
    sp, ep = _pos_precision(p)
    return {
        "title": p.get("title"),
        "company": _org_name(p),
        "company_canonical": canon_company(_org_name(p)) or None,
        "company_slug": p.get("organizationSlug") or p.get("organizationHandle"),
        "category": categorize(p),
        "employment_type": p.get("employmentType"),
        "start": start,
        "end": end,
        "is_current": current,
        "location": p.get("location"),
        "description": p.get("description"),
        "skills": [s for s in (p.get("skills") or []) if isinstance(s, str)],
        # "year" means LinkedIn only had a year; the -01 (start) / -12 (end) month above is a placeholder.
        "start_precision": sp,
        "end_precision": ep,
    }


def _in_window(start: str | None, end: str | None, win_start: int | None, win_end: int | None,
               grace_months: int = 0) -> bool:
    """True if the item started while the person was enrolled. Internships get a short grace period
    (the summer right after graduation is usually still USC-recruited); full-time jobs do not."""
    s = _mi(start)
    if s is None or win_start is None:
        return False
    return win_start - 1 <= s <= (win_end if win_end is not None else 10**9) + grace_months


_DEGREE_RANKS = [(r"\b(ph\.?d|doctor|d\.?sc|ed\.?d)\b", 4), (r"\b(j\.?d|m\.?d|pharm\.?d)\b", 3),
                 (r"\b(master|m\.?s|m\.?a|mba|m\.?eng|ms[a-z]*)\b", 3), (r"\b(bachelor|b\.?s|b\.?a|bsc|b\.?eng)\b", 2),
                 (r"\b(associate|minor|certificate)\b", 1)]


def degree_rank(name: str | None) -> int:
    n = (name or "").lower()
    return next((r for pat, r in _DEGREE_RANKS if re.search(pat, n)), 0)


_USC_COURSE = re.compile(r"\b[A-Z]{2,5}\s?-?\d{3}[A-Z]?\b")
_OTHER_COURSE = re.compile(r"\b[A-Z]{2,5}\s?-?\d{4,5}\b")


def course_looks_usc(title: str | None, number: str | None) -> bool | None:
    """USC numbers are a prefix + 3 digits (CSCI 104). 4-5 digit codes (CS5670) are another school's.
    None = no course code to judge by."""
    text = f"{number or ''} {title or ''}"
    if _OTHER_COURSE.search(text):
        return False
    if _USC_COURSE.search(text):
        return True
    return None


# ----------------------------------------------------------------------------- main

def find_target_position(profile: dict, canonical_role: str, canonical_company: str,
                         include_subsidiaries: bool = False, require_current: bool = True) -> dict | None:
    hits = []
    for p in _positions(profile):
        mt = match_title(p.get("title"), canonical_role)
        if not mt or not match_company(p, canonical_company, include_subsidiaries):
            continue
        start, end, current = _pos_dates(p)
        if require_current and not current:
            continue
        hits.append((0 if mt == "exact" else 1, -(_mi(start) or 0), p, mt))
    if not hits:
        return None
    hits.sort(key=lambda h: (h[0], h[1]))
    _, _, p, mt = hits[0]
    # Earliest start in the same role family at that company = when they first "got the job".
    firsts = sorted(((_pos_dates(q)[0], _pos_precision(q)[0]) for q in _positions(profile)
                     if match_title(q.get("title"), canonical_role) and match_company(q, canonical_company, include_subsidiaries)
                     and _pos_dates(q)[0]), key=lambda t: _mi(t[0]))
    rec = _exp(p)
    rec["match_type"] = mt
    rec["first_started_in_role_at_company"] = firsts[0][0] if firsts else None
    rec["first_started_precision"] = firsts[0][1] if firsts else None
    return rec


def current_internship_at(profile: dict, canonical_company: str, include_subsidiaries: bool = False) -> dict | None:
    """A current internship at the target company (a current intern is not part of a full-time cohort)."""
    for p in _positions(profile):
        if is_internship(p.get("title"), p.get("employmentType")) and match_company(p, canonical_company, include_subsidiaries) \
                and _pos_dates(p)[2]:
            return p
    return None


def usc_education(profile: dict, usc_ids: set[str]) -> list[dict]:
    return [e for e in (profile.get("education") or []) if is_usc(e, usc_ids)]


def build_record(profile: dict, *, canonical_role: str, canonical_company: str, usc_ids: set[str],
                 include_subsidiaries: bool = False, require_current: bool = True,
                 require_usc: bool = True, from_cache: bool = False, enriched: bool = True) -> dict | None:
    target = find_target_position(profile, canonical_role, canonical_company, include_subsidiaries, require_current)
    verified_usc = usc_education(profile, usc_ids)
    matched_edu = verified_usc if require_usc else list(profile.get("education") or [])
    if not target or not matched_edu:
        return None
    school_match = "usc" if verified_usc else "other"

    degrees, clubs = [], []
    for e in matched_edu:
        acts = split_activities(e.get("activities"))
        clubs += acts
        degrees.append({
            "school_name": e.get("schoolName") or USC_NAME,
            "degree": e.get("degreeName"),
            "field_of_study": e.get("fieldOfStudy"),
            "start": _ym(e.get("start")),
            # Year-only ends are reported as "YYYY" rather than inventing a month.
            "end": (_ym(e.get("end"), 12) if (e.get("end") or {}).get("month") else
                    (f"{int(e['end']['year']):04d}" if (e.get("end") or {}).get("year") else None)),
            "grade": e.get("grade"),
            "activities": acts,
            "description": e.get("description"),
        })

    def _end_mi(ym: str | None) -> int | None:  # "2022" -> Dec 2022 for window math only
        return _mi(ym if ym is None or "-" in ym else f"{ym}-12")

    starts = [_mi(d["start"]) for d in degrees if d["start"]]
    ends = [_end_mi(d["end"]) for d in degrees if d["end"]]
    win_s = min(starts) if starts else None
    win_e = max(ends) if ends else (win_s + 48 if win_s is not None else None)
    win = (win_s, win_e)

    all_exps = sorted((_exp(p) for p in _positions(profile)), key=lambda x: _mi(x["start"]) or 0)
    tgt_key = (target["title"], target["company"], target["start"])

    def _is_usc_era(x: dict) -> bool:
        if not _in_window(x["start"], x["end"], *win):
            return False
        if (x["title"], x["company"], x["start"]) == tgt_key:
            return False  # the dream job itself is never "something they did at USC"
        # A full-time job that is still going, or runs 6+ months past graduation, is a post-USC job even if a
        # vague (year-only) graduation date makes it look like it started before graduating.
        if x["category"] == "full_time" and (x["is_current"] or (_mi(x["end"]) or 0) > (win[1] or 0) + 6):
            return False
        return True

    during = [x for x in all_exps if _is_usc_era(x)]
    before = [x for x in all_exps if x["start"] and win_s is not None and _mi(x["start"]) < win_s - 1]
    after = [x for x in all_exps if x not in during and x not in before]

    tgt_start = _mi(target["first_started_in_role_at_company"] or target["start"])
    roles_before_target = [x for x in after if tgt_start is None or (_mi(x["start"]) or 0) < tgt_start]

    projects = [{"title": p.get("title"), "description": p.get("description"), "url": p.get("url"),
                 "start": _ym(p.get("start")), "end": _ym(p.get("end"))} for p in profile.get("projects") or []]
    proj_usc = [p for p in projects if _in_window(p["start"], p["end"], *win)]
    proj_other = [p for p in projects if p not in proj_usc]

    honors = [{"title": h.get("title"), "issuer": h.get("issuer"), "date": _ym(h.get("date")),
               "description": h.get("description")} for h in profile.get("honorsAndAwards") or []]
    hon_usc = [h for h in honors if _in_window(h["date"], None, *win) or "usc" in (h["issuer"] or "").lower()
               or "southern california" in (h["issuer"] or "").lower()]

    orgs = [{"name": o.get("name"), "position": o.get("position"), "start": _ym(o.get("start")),
             "end": _ym(o.get("end")), "description": o.get("description")} for o in profile.get("organizations") or []]
    vols = [{"name": v.get("organizationName"), "position": v.get("role") or v.get("title"),
             "start": _ym(v.get("start")), "end": _ym(v.get("end")), "description": v.get("description"),
             "cause": v.get("cause")} for v in profile.get("volunteering") or []]
    usc_named = re.compile(r"\busc\b|trojan|southern california", re.I)
    orgs_usc = [o for o in orgs if _in_window(o["start"], o["end"], *win) or usc_named.search(o["name"] or "")]
    vols_usc = [v for v in vols if _in_window(v["start"], v["end"], *win)]
    for o in orgs_usc:  # student orgs listed in the Organizations section count as clubs too
        if o["name"] and o["name"].lower() not in {c.lower() for c in clubs}:
            clubs.append(o["name"])

    courses = [{"title": c.get("title"), "number": c.get("number"),
                "likely_usc": course_looks_usc(c.get("title"), c.get("number"))} for c in profile.get("courses") or []]
    other_edu = [e for e in (profile.get("education") or []) if e not in matched_edu]

    skills = []
    for s in profile.get("skills") or []:
        name = s.get("name") if isinstance(s, dict) else s
        if name and name not in skills:
            skills.append(name)

    grad = max((d["end"] for d in degrees if d["end"]), key=_end_mi, default=None)
    grad_precision = None if grad is None else ("month" if "-" in grad else "year")
    tgt_prec = target.get("first_started_precision") if target["first_started_in_role_at_company"] \
        else target.get("start_precision")
    timing_flags: list[str] = []
    yrs_to_target = None
    if grad is None:
        timing_flags.append("graduation_missing")
    elif grad_precision == "year":
        timing_flags.append("graduation_year_only")  # month estimated as May (typical USC commencement)
    if tgt_start is None:
        timing_flags.append("target_start_missing")
    elif tgt_prec == "year":
        timing_flags.append("target_start_year_only")
    if grad and tgt_start is not None:
        grad_mi = _mi(grad) if "-" in grad else _mi(f"{grad}-05")
        elapsed = round((tgt_start - grad_mi) / 12, 1)
        if elapsed < 0:
            # A legitimate pre-graduation start (part-time role during a master's, an early return offer, or a
            # year-only date). The dates are kept as LinkedIn gave them; only the elapsed value is unusable.
            timing_flags.append("target_started_before_graduation")
        else:
            yrs_to_target = elapsed
    timing_usable = yrs_to_target is not None

    missing = [k for k, v in {"education.activities": clubs, "courses": courses, "skills": skills,
                              "projects": projects, "experience_descriptions": [x for x in all_exps if x["description"]]}.items()
               if not v]

    ident = profile.get("entityId") or profile.get("handle") or profile.get("profileUrl")
    return {
        "school_match": school_match,
        "person": {
            "id": ident,
            "entity_id": profile.get("entityId"),
            "handle": profile.get("handle"),
            "full_name": profile.get("fullName") or " ".join(filter(None, [profile.get("firstName"), profile.get("lastName")])),
            "profile_url": profile.get("profileUrl"),
            "headline": profile.get("headline"),
            "location": profile.get("location") or profile.get("geoFull"),
            "summary": profile.get("summary"),
        },
        "target_role": target,
        "usc": {
            "degrees": degrees,
            "enrollment_window": {"start": min((d["start"] for d in degrees if d["start"]), default=None),
                                  "end": grad},
            "clubs_and_activities": clubs,
            "courses": courses,
            "courses_attribution": "usc" if courses and not other_edu else ("profile_level" if courses else None),
            "experiences_during_usc": during,
            "internships": [x for x in during if x["category"] == "internship"],
            "research": [x for x in during if x["category"] == "research"],
            "organizations": orgs_usc,
            "volunteering": vols_usc,
            "projects": proj_usc,
            "honors_and_awards": hon_usc,
        },
        "before_usc": {"experiences": before},
        "after_usc": {
            "experiences": after,
            "roles_before_target": roles_before_target,
            "projects": proj_other,
        },
        "skills": skills,
        "certifications": [{"name": c.get("name") or c.get("title"), "authority": c.get("authority"),
                            "issued": _ym(c.get("start"))} for c in profile.get("certifications") or []],
        "other_education": [{"school_name": e.get("schoolName"), "degree": e.get("degreeName"),
                             "field_of_study": e.get("fieldOfStudy"), "start": _ym(e.get("start")),
                             "end": _ym(e.get("end"))} for e in other_edu],
        "trajectory_summary": {
            "usc_graduation": grad,
            "usc_graduation_precision": grad_precision,
            "highest_usc_degree": max((d["degree"] for d in degrees if d["degree"]), key=degree_rank, default=None),
            "years_from_graduation_to_target": yrs_to_target,
            "num_internships_during_usc": sum(1 for x in during if x["category"] == "internship"),
            "had_research_during_usc": any(x["category"] == "research" for x in during),
            "had_teaching_during_usc": any(x["category"] == "teaching" for x in during),
            "num_roles_between_usc_and_target": len(roles_before_target),
            "companies_before_target": sorted({x["company"] for x in roles_before_target if x["company"]}),
            "returned_to_internship_company": any(
                canon_company(i["company"]) == canonical_company for i in during if i["category"] == "internship"),
            "timing_quality": {
                "elapsed_years_usable": timing_usable,
                "graduation_precision": grad_precision,
                "target_start_precision": tgt_prec,
                "flags": timing_flags,
            },
        },
        "verification": {"usc": "verified" if school_match == "usc" else "not_required",
                         "role": "verified", "company": "verified"},
        "data_quality": {
            "enriched_with_full_profile": enriched,
            "enriched": enriched,
            "match_verification": "verified",
            "history_available": bool(all_exps),
            # Only an enriched, dated history may feed career-pattern or benchmark counts.
            "supports_patterns": bool(enriched and all_exps and tgt_start is not None and grad),
            "from_cache": from_cache,
            "missing_sections": missing,
        },
    }


def build_search_only_record(row: dict, *, canonical_role: str, canonical_company: str, usc_ids: set[str],
                             include_subsidiaries: bool = False, require_current: bool = True,
                             require_usc: bool = True, company_filter_applied: bool = True,
                             reason: str) -> dict | None:
    """Explicit extraction path for a sparse search row that was never enriched.

    Keeps only what the row actually says. Each criterion is ``verified`` when the row itself shows it
    (a matching current position, a USC education entry) or ``search_filtered`` when we only know that the
    provider's own filter passed it. Education, skills, dates and history are never derived from the headline.
    Returns None when a criterion is neither (e.g. no company filter was sent and the row shows no company).
    """
    target = find_target_position(row, canonical_role, canonical_company, include_subsidiaries, require_current) \
        if _positions(row) else None
    usc_edu = usc_education(row, usc_ids) if row.get("education") else []
    role_v = "verified" if target else "search_filtered"
    company_v = "verified" if target else ("search_filtered" if company_filter_applied else None)
    usc_v = ("verified" if usc_edu else "search_filtered") if require_usc else "not_required"
    if company_v is None:
        return None
    overall = "verified" if role_v == company_v == "verified" and (not require_usc or usc_v == "verified") \
        else "search_filtered"
    ident = row.get("entityId") or row.get("handle") or row.get("profileUrl")
    tr = None
    if target:
        tr = {k: target.get(k) for k in ("title", "company", "company_canonical", "start", "end", "is_current",
                                          "start_precision", "match_type", "first_started_in_role_at_company")}
    return {
        "school_match": "usc" if usc_edu else "other",
        "person": {
            "id": ident,
            "entity_id": row.get("entityId"),
            "handle": row.get("handle"),
            "full_name": row.get("fullName") or " ".join(filter(None, [row.get("firstName"), row.get("lastName")])),
            "profile_url": row.get("profileUrl"),
            "headline": row.get("headline"),
            "location": row.get("location") or row.get("geoFull"),
        },
        # null unless the search row itself carried a matching current position. Never parsed from the headline.
        "target_role": tr,
        "usc": None,
        "trajectory_summary": None,
        "verification": {"usc": usc_v, "role": role_v, "company": company_v},
        "match_verification": overall,
        "data_quality": {
            "enriched_with_full_profile": False,
            "enriched": False,
            "match_verification": overall,
            "history_available": False,
            "supports_patterns": False,
            "not_enriched_reason": reason,
            "from_cache": False,
            "missing_sections": list(SEARCH_ONLY_MISSING),
        },
    }
