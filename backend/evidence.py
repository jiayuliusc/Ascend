"""Alumni evidence policy: usable profiles, benchmark-from-alumni, timing, skill assessments.

INTERIM — single home for this policy in the backend. The benchmark/pattern policy belongs to
the PathFinder owner (see CONTRACTS.md §5 "Alumni evidence policy"). When that public function
lands in agents/career-trajectory, `alumni_benchmark` and `pattern_summary` become thin calls to
it and this module keeps only the HTTP projection (`skill_assessments`, `evidence_meta`).
Nothing else in the backend computes medians or benchmark support.
"""

from __future__ import annotations

import math
from collections import Counter

import career_profile as pf
import onet

MIN_BENCHMARK_PROFILES = 2  # a skill bar from one profile is an anecdote, not a pattern
MIN_TIMING_OBSERVATIONS = 2


def usable_profile(alumnus: dict) -> bool:
    """A complete career history: enriched full profile, dated target role, known USC graduation.

    Search-filtered candidates (no full profile) are matches, not career histories.
    """
    quality = alumnus.get("data_quality") or {}
    target = alumnus.get("target_role") or {}
    summary = alumnus.get("trajectory_summary") or {}
    return bool(quality.get("enriched_with_full_profile") and target.get("start") and summary.get("usc_graduation"))


def _finite_nonnegative(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) and value >= 0 else None


def timing(values: list) -> dict:
    """True median (mean of the two middle values when even) of >=2 finite non-negative values."""
    usable = sorted(v for v in (_finite_nonnegative(x) for x in values) if v is not None)
    n = len(usable)
    result = {"median": None, "n": n, "min": None, "max": None, "excluded": len(values) - n, "uncertainty": ""}
    if n < MIN_TIMING_OBSERVATIONS:
        result["uncertainty"] = (
            "no usable timing observations" if n == 0 else "only one usable observation; no median reported"
        )
        return result
    mid = n // 2
    median = usable[mid] if n % 2 else (usable[mid - 1] + usable[mid]) / 2
    result.update(median=round(median, 2), min=usable[0], max=usable[-1])
    spread = usable[-1] - usable[0]
    result["uncertainty"] = (
        f"small sample (n={n}); observed range {usable[0]:g}–{usable[-1]:g} years"
        if n < 5 or spread > 2
        else f"n={n}; observed range {usable[0]:g}–{usable[-1]:g} years"
    )
    return result


def pattern_summary(alumni: list[dict]) -> dict:
    usable = [a for a in alumni if usable_profile(a)]
    years = [(a.get("trajectory_summary") or {}).get("years_from_graduation_to_target") for a in usable]
    prior = Counter(
        (r.get("title") or "").lower()
        for a in usable
        for r in (a.get("after_usc") or {}).get("roles_before_target") or []
        if r.get("title")
    )
    n = len(usable)
    return {
        "totalProfiles": len(alumni),
        "usableProfiles": n,
        "timing": timing(years),
        "commonPriorRoles": [{"title": t, "count": c, "support": f"{c} of {n}"} for t, c in prior.most_common(3)],
    }


def alumni_benchmark(role: str, alumni: list[dict], limit: int = 10) -> dict | None:
    """Skill benchmark from skills that recur among usable alumni profiles (>= 2 profiles).

    Required level is capped at 3 (proficient): a handful of profiles is not evidence of expert bars.
    Each skill records its support (how many usable profiles list it).
    """
    usable = [a for a in alumni if usable_profile(a)]
    if len(usable) < MIN_BENCHMARK_PROFILES:
        return None
    counts = Counter(
        skill for a in usable for skill in {s.strip() for s in a.get("skills") or [] if s and s.strip()}
    )
    with_skills = sum(1 for a in usable if a.get("skills"))
    if with_skills < MIN_BENCHMARK_PROFILES:
        return None
    n = len(usable)
    skills = []
    for name, count in counts.most_common(limit):
        importance = round(100 * count / n)
        skills.append(
            {
                "name": name,
                "importance": importance,
                "required_level": min(3, onet.importance_to_level(importance)),
                "support": count,
            }
        )
    return {
        "core_skills": skills,
        "profiles": n,
        "source": f"Skills listed by {with_skills} of {n} usable matched USC alumni profiles (LinkedIn)",
    }


def _profile_skill(profile: dict, name: str) -> dict | None:
    key = pf.normalize_skill(name)
    for skill in profile.get("skills") or []:
        if skill.get("key") == key:
            return skill
    for skill in profile.get("skills") or []:  # same tolerant containment PathFinder uses
        ck = skill.get("key") or ""
        if len(key) >= 4 and (key in ck or ck in key):
            return skill
    return None


def skill_assessments(profile: dict, analysis: dict, benchmark: dict) -> list[dict]:
    """One disjoint status per benchmark skill: have | almost | missing | unknown.

    have     current level meets the requirement (not listed as a gap)
    almost   some evidence below the bar, or only mentioned/unverified
    missing  a detailed profile shows no evidence (PathFinder's confirmed_gap at level 0)
    unknown  nothing on file either way (missing_evidence), or not assessed
    """
    gaps = {pf.normalize_skill(g["skill"]): g for g in analysis.get("gaps") or []}
    strengths = {pf.normalize_skill(s.split(" (")[0]) for s in analysis.get("strengths") or []}
    out = []
    for req in benchmark.get("core_skills") or []:
        name = req.get("name") or ""
        key = pf.normalize_skill(name)
        mine = _profile_skill(profile, name)
        evidence = [
            {"source": e.get("source"), "tier": e.get("level"), "detail": e.get("detail") or ""}
            for e in (mine or {}).get("evidence") or []
        ][:3]
        gap = gaps.get(key)
        current = (mine or {}).get("level", 0)
        required = int(req.get("required_level") or 1)
        if gap is None:
            status = "have" if (key in strengths or (mine and current >= required)) else "unknown"
        elif gap["gap_type"] == "missing_evidence":
            status = "unknown"
        elif gap["gap_type"] == "confirmed_gap" and gap["current_level"] == 0:
            status = "missing"
        else:
            status = "almost"
        out.append(
            {
                "skill": name.lower(),
                "status": status,
                "currentLevel": gap["current_level"] if gap else current,
                "requiredLevel": required,
                "gapType": gap["gap_type"] if gap else None,
                "evidence": evidence,
                "alumniSupport": req.get("support"),
                "source": req.get("source") or benchmark.get("provider") or "none",
            }
        )
    return out


def grouped(assessments: list[dict]) -> dict:
    groups = {"have": [], "almost": [], "missing": [], "unknown": []}
    for a in assessments:
        groups[a["status"]].append(a["skill"])
    return groups
