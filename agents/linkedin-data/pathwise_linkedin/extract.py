"""Map a raw SocialFetch LinkedIn profile into the Pathwise alumni record (see schema/alumni_result.schema.json)."""
from __future__ import annotations

import re
from typing import Any

from .normalize import (
    USC_NAME,
    canon_company,
    is_internship,
    is_usc,
    match_company,
    match_title,
)

# ----------------------------------------------------------------------------- dates

def _ym(d: dict | None, default_month: int = 1) -> str | None:
    """LinkedIn often stores year-only dates. Starts default to January; pass default_month=12 for ends so
    a year-only end ("2017") covers that whole year instead of cutting it off in January."""
    if not d or not d.get("year"):
        return None
    return f"{int(d['year']):04d}-{int(d.get('month') or default_month):02d}"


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
    text = re.sub(r"^\s*activities and societies:\s*", "", text, flags=re.IGNORECASE)
    items = [i.strip(" .") for i in _SPLIT.split(text)]
    seen, out = set(), []
    for i in items:
        if len(i) > 1 and i.lower() not in seen:
            seen.add(i.lower())
            out.append(i)
    return out


_CAT_RULES = [
    ("research", re.compile(r"\bresearch|\blab\b|laborator|\bRA\b|undergraduate researcher|fellow\b", re.IGNORECASE)),
    ("teaching", re.compile(r"teaching assistant|\bTA\b|course producer|grader|tutor|instructor|section leader|\bCP\b", re.IGNORECASE)),
    ("leadership", re.compile(r"president|founder|co-founder|chair|captain|director|officer|treasurer|lead\b", re.IGNORECASE)),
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
        start, _end, current = _pos_dates(p)
        if require_current and not current:
            continue
        hits.append((0 if mt == "exact" else 1, -(_mi(start) or 0), p, mt))
    if not hits:
        return None
    hits.sort(key=lambda h: (h[0], h[1]))
    _, _, p, mt = hits[0]
    # Earliest start in the same role family at that company = when they first "got the job".
    first_start = min((_pos_dates(q)[0] for q in _positions(profile)
                       if match_title(q.get("title"), canonical_role) and match_company(q, canonical_company, include_subsidiaries)
                       and _pos_dates(q)[0]), default=None)
    rec = _exp(p)
    rec["match_type"] = mt
    rec["first_started_in_role_at_company"] = first_start
    return rec


def usc_education(profile: dict, usc_ids: set[str]) -> list[dict]:
    return [e for e in (profile.get("education") or []) if is_usc(e, usc_ids)]


def build_record(profile: dict, *, canonical_role: str, canonical_company: str, usc_ids: set[str],
                 include_subsidiaries: bool = False, require_current: bool = True,
                 from_cache: bool = False, enriched: bool = True, require_usc: bool = True) -> dict | None:
    target = find_target_position(profile, canonical_role, canonical_company, include_subsidiaries, require_current)
    usc_edu = usc_education(profile, usc_ids)
    is_alum = bool(usc_edu)
    if not target or (require_usc and not usc_edu):
        return None
    if not usc_edu:
        # Company-wide fallback: use their own school(s) for the education window. The record keeps the "usc"
        # key for schema compatibility; school_match says whether it's really USC.
        usc_edu = [e for e in (profile.get("education") or []) if e.get("schoolName")]

    degrees, clubs = [], []
    for e in usc_edu:
        acts = split_activities(e.get("activities"))
        clubs += acts
        degrees.append({
            "school_name": e.get("schoolName") or (USC_NAME if is_alum else None),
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
        return not (
            x["category"] == "full_time"
            and (x["is_current"] or (_mi(x["end"]) or 0) > (win[1] or 0) + 6)
        )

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
    usc_named = re.compile(r"\busc\b|trojan|southern california", re.IGNORECASE)
    orgs_usc = [o for o in orgs if _in_window(o["start"], o["end"], *win) or usc_named.search(o["name"] or "")]
    vols_usc = [v for v in vols if _in_window(v["start"], v["end"], *win)]
    for o in orgs_usc:  # student orgs listed in the Organizations section count as clubs too
        if o["name"] and o["name"].lower() not in {c.lower() for c in clubs}:
            clubs.append(o["name"])

    courses = [{"title": c.get("title"), "number": c.get("number"),
                "likely_usc": course_looks_usc(c.get("title"), c.get("number"))} for c in profile.get("courses") or []]
    other_edu = [e for e in (profile.get("education") or []) if e not in usc_edu]

    skills = []
    for s in profile.get("skills") or []:
        name = s.get("name") if isinstance(s, dict) else s
        if name and name not in skills:
            skills.append(name)

    grad = max((d["end"] for d in degrees if d["end"]), key=_end_mi, default=None)
    grad_precision = None if grad is None else ("month" if "-" in grad else "year")
    yrs_to_target = None
    if grad and tgt_start is not None:
        # Year-only graduation: estimate from May (typical USC commencement) and flag the precision.
        grad_mi = _mi(grad) if "-" in grad else _mi(f"{grad}-05")
        yrs_to_target = round((tgt_start - grad_mi) / 12, 1)
    timing_quality = timing_quality_for(grad, yrs_to_target)

    missing = [k for k, v in {"education.activities": clubs, "courses": courses, "skills": skills,
                              "projects": projects, "experience_descriptions": [x for x in all_exps if x["description"]]}.items()
               if not v]

    ident = profile.get("entityId") or profile.get("handle") or profile.get("profileUrl")
    return {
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
        "school_match": "usc" if is_alum else "other",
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
            # "ok" | "start_before_graduation" (e.g. full-time start listed before commencement, return offers)
            # | "no_graduation_date". Consumers should only average values flagged "ok".
            "timing_quality": timing_quality,
            "num_internships_during_usc": sum(1 for x in during if x["category"] == "internship"),
            "had_research_during_usc": any(x["category"] == "research" for x in during),
            "had_teaching_during_usc": any(x["category"] == "teaching" for x in during),
            "num_roles_between_usc_and_target": len(roles_before_target),
            "companies_before_target": sorted({x["company"] for x in roles_before_target if x["company"]}),
            "returned_to_internship_company": any(
                canon_company(i["company"]) == canonical_company for i in during if i["category"] == "internship"),
        },
        "data_quality": {
            "enriched_with_full_profile": enriched,
            "partial": False,
            "from_cache": from_cache,
            "missing_sections": missing,
        },
    }


def timing_quality_for(grad: str | None, years: float | None) -> str:
    if not grad or years is None:
        return "no_graduation_date"
    return "start_before_graduation" if years < 0 else "ok"


_HEADLINE_SPLIT = re.compile(r"\s+(?:at|@)\s+|\s*\|\s*", re.IGNORECASE)


def build_partial_record(rec: dict, *, canonical_role: str, canonical_company: str) -> dict | None:
    """Fallback when full-profile lookups are blocked (e.g. SocialFetch's free-tier profile limit).

    Uses only the people-search record, which the API already filtered by title, current company and USC.
    The headline ("Title at Company") must still match the role and company locally, so loose search hits
    (e.g. a student whose headline only mentions the school) are dropped. Same shape as build_record, with
    empty history sections and data_quality.partial = True.
    """
    headline = (rec.get("headline") or "").strip()
    parts = [x.strip() for x in _HEADLINE_SPLIT.split(headline) if x.strip()]
    if len(parts) < 2:
        return None
    title, company = parts[0], parts[1]
    mt = match_title(title, canonical_role)
    if not mt or canon_company(company) != canonical_company:
        return None
    target = {"title": title, "company": company, "start": None, "end": None, "is_current": True,
              "category": "full_time", "location": rec.get("location"), "description": None, "skills": [],
              "match_type": mt, "first_started_in_role_at_company": None}
    ident = rec.get("entityId") or rec.get("handle") or rec.get("profileUrl")
    return {
        "person": {"id": ident, "entity_id": rec.get("entityId"), "handle": rec.get("handle"),
                   "full_name": rec.get("fullName") or " ".join(filter(None, [rec.get("firstName"), rec.get("lastName")])),
                   "profile_url": rec.get("profileUrl"), "headline": headline,
                   "location": rec.get("location"), "summary": None},
        "target_role": target,
        "school_match": "unknown",
        "usc": {"degrees": [], "enrollment_window": {"start": None, "end": None}, "clubs_and_activities": [],
                "courses": [], "courses_attribution": None, "experiences_during_usc": [], "internships": [],
                "research": [], "organizations": [], "volunteering": [], "projects": [], "honors_and_awards": []},
        "before_usc": {"experiences": []},
        "after_usc": {"experiences": [], "roles_before_target": [], "projects": []},
        "skills": [],
        "certifications": [],
        "other_education": [],
        "trajectory_summary": {
            "usc_graduation": None, "usc_graduation_precision": None, "highest_usc_degree": None,
            "years_from_graduation_to_target": None, "timing_quality": "no_graduation_date",
            "num_internships_during_usc": 0, "had_research_during_usc": False, "had_teaching_during_usc": False,
            "num_roles_between_usc_and_target": 0, "companies_before_target": [],
            "returned_to_internship_company": False,
        },
        "data_quality": {"enriched_with_full_profile": False, "partial": True, "from_cache": False,
                         "missing_sections": ["experience_history", "education", "skills"]},
    }
