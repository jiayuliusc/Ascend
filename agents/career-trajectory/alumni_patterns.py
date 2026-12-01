"""Observed alumni transition patterns from verified LinkedIn histories.

Pure and deterministic (explicit sorts only - stable across hash seeds).
Input: verified alumni histories in the pathwise LinkedIn shape (TJ's
integration output: ``fullPositions`` etc.) or already-canonical profiles.

Hard rules:
- Search-only / history-free candidates are counted and EXCLUDED from every
  denominator - they can never silently inflate or deflate a pattern.
- Patterns are OBSERVED transitions only. Zero eligible alumni cannot support
  an alumni-derived claim (state becomes ``insufficient_data``); nothing is
  ever manufactured to fill the gap.
- Tag prevalence is descriptive ("2 of 3 tracked alumni made this move"), NOT
  occupational importance or proficiency.
"""

from datetime import date
from itertools import pairwise

import career_profile as pf

DECISION_READY = "ready"
DECISION_INSUFFICIENT = "insufficient_data"
MIN_SUPPORT_FOR_ROUTE = 2  # an alumni-derived route needs at least this many observers


def _canonical_title(title: str | None) -> str:
    return pf.normalize_skill(title)


def _display_casing(canon: str, seen: dict[str, dict[str, int]]) -> str:
    """Most common original casing for a canonical title; ties resolve to the
    lexicographically smallest display form (deterministic across seeds)."""
    options = seen.get(canon) or {}
    if not options:
        return canon
    return min(options.items(), key=lambda pair: (-pair[1], pair[0]))[0]


def _dated(roles: list[dict], as_of: date | None = None) -> list[dict]:
    dated = [r for r in roles if pf.parse_month(r.get("start"), as_of) is not None]
    return sorted(
        dated,
        key=lambda r: (pf.parse_month(r.get("start"), as_of) or (9999, 12),
                       pf.parse_month(r.get("end"), as_of) or (9999, 12)),
    )


def _ascend_history(raw: dict) -> dict | None:
    """Adapt the verified record emitted by ``pathwise_linkedin.extract``.

    The retrieval agent intentionally returns a privacy-reduced canonical
    record rather than its raw ``fullPositions`` payload.  Accepting that
    record here lets the backend use the same pure pattern policy without
    retaining or re-fetching the raw LinkedIn response.
    """
    if not any(raw.get(key) for key in ("before_usc", "usc", "after_usc", "target_role")):
        return None
    quality = raw.get("data_quality") or {}
    if not quality.get("enriched_with_full_profile"):
        return None
    roles: list[dict] = []
    for values in (
        (raw.get("before_usc") or {}).get("experiences") or [],
        (raw.get("usc") or {}).get("experiences_during_usc") or [],
        (raw.get("after_usc") or {}).get("experiences") or [],
    ):
        roles.extend(item for item in values if isinstance(item, dict))
    target = raw.get("target_role") or {}
    if target.get("title") and not any(
        pf.normalize_skill(item.get("title")) == pf.normalize_skill(target.get("title"))
        and item.get("start") == target.get("start")
        for item in roles
    ):
        roles.append(target)
    return {
        "schema_version": "2.0",
        "profile_id": f"alumni-{(raw.get('person') or {}).get('id') or len(roles)}",
        "experiences": roles,
        "skills": raw.get("skills") or [],
    }


def extract_patterns(histories, target_role: str | None = None,
                     as_of: date | None = None) -> dict:
    """Aggregate chronological transition patterns across verified histories.

    ``histories`` items may be raw pathwise profile dicts (with
    ``fullPositions``) or canonical profiles (``schema_version`` present);
    anything else counts as unusable. Returns ready/insufficient_data state,
    eligible and excluded counts, deduplicated transition patterns with
    support/share, and target-entry patterns when a target role is given.
    """
    excluded = {"search_only": 0, "history_free": 0, "unusable": 0}
    eligible_histories: list[dict] = []
    seen_casing: dict[str, dict[str, int]] = {}

    if not isinstance(histories, list):
        histories = []
    for raw in histories:
        if not isinstance(raw, dict):
            excluded["unusable"] += 1
            continue
        adapted = _ascend_history(raw)
        is_profile = isinstance(raw.get("schema_version"), str) or raw.get("fullPositions") or adapted
        if not is_profile:
            excluded["search_only"] += 1
            continue
        try:
            profile = pf.normalize_input(adapted or raw, provenance=pf.PROVENANCE_LINKEDIN, as_of=as_of)["profile"]
        except ValueError:
            excluded["history_free"] += 1
            continue
        dated_roles = _dated(profile.get("experiences") or [], as_of)
        if len(dated_roles) == 0:
            excluded["history_free"] += 1
            continue
        eligible_histories.append(profile)
        for role in profile.get("experiences") or []:
            title = str(role.get("title") or "").strip()
            if title:
                canon = _canonical_title(title)
                seen_casing.setdefault(canon, {})
                seen_casing[canon][title] = seen_casing[canon].get(title, 0) + 1

    transitions: dict[tuple[str, str], int] = {}
    for profile in eligible_histories:
        sequence = _dated(profile.get("experiences") or [], as_of)
        for previous, nxt in pairwise(sequence):
            prev_title = str(previous.get("title") or "").strip()
            next_title = str(nxt.get("title") or "").strip()
            if not prev_title or not next_title:
                continue
            key = (_canonical_title(prev_title), _canonical_title(next_title))
            if key[0] == key[1]:
                continue  # same-title continuation, not a transition
            transitions[key] = transitions.get(key, 0) + 1

    eligible = len(eligible_histories)
    patterns = [
        {
            "from_role": _display_casing(key[0], seen_casing),
            "to_role": _display_casing(key[1], seen_casing),
            "support": count,
            "share": round(count / eligible, 2) if eligible else 0.0,
        }
        for key, count in transitions.items()
    ]
    patterns.sort(key=lambda p: (-p["support"], p["from_role"], p["to_role"]))

    target_entry = []
    if target_role:
        canon_target = _canonical_title(target_role)
        target_entry = [p for p in patterns if _canonical_title(p["to_role"]) == canon_target]

    state = DECISION_READY if eligible >= 1 and patterns else DECISION_INSUFFICIENT
    reasons = []
    if eligible == 0:
        reasons.append("no verified alumni histories carried a dated position history")
    elif not patterns:
        reasons.append("no multi-role alumni histories: no transitions observed")
    return {
        "state": state,
        "reasons": reasons,
        "eligible": eligible,
        "excluded": excluded,
        "patterns": patterns,
        "target_entry": target_entry,
        "provenance": "alumni_observed",
        "note": ("Observed LinkedIn alumni transitions; descriptive only - prevalence "
                 "is not occupational importance or proficiency."),
    }


def defensible_route(patterns_result: dict, analysis: dict, benchmark: dict,
                     months_estimator=None) -> dict | None:
    """The single best alumni-observed route into the target role, or None.

    Defensible = a target-entry transition observed at least
    MIN_SUPPORT_FOR_ROUTE times. The route cites its support explicitly; role
    titles keep their observed casing. ``months_estimator(analysis, path_type)``
    lets the caller reuse the trajectory engine's horizon math.
    """
    target = (benchmark.get("title") or analysis.get("target_role") or "").strip()
    for pattern in patterns_result.get("target_entry") or []:
        if pattern.get("support", 0) < MIN_SUPPORT_FOR_ROUTE:
            continue
        source_role = pattern["from_role"]
        months = None
        if months_estimator is not None:
            months = months_estimator(analysis, "skill_bridge_transition")
        return {
            "id": "alumni-observed-route",
            "type": "alumni_observed_transition",
            "title": f"Observed alumni path: {source_role} -> {target or pattern['to_role']}",
            "roles": [source_role, pattern["to_role"]],
            "estimated_months": months,
            "evidence_basis": "alumni_observed",
            "support": {
                "count": pattern["support"],
                "eligible": patterns_result.get("eligible", 0),
                "share": pattern.get("share", 0.0),
                "note": f"{pattern['support']} of {patterns_result.get('eligible', 0)} "
                        "tracked alumni made exactly this transition",
            },
            "rationale": (
                f"{pattern['support']} tracked alumni moved from {source_role} into "
                f"{target or pattern['to_role']}; this route mirrors an observed path "
                "rather than a role-requirement inference."
            ),
            "required_skills": [g["skill"] for g in (analysis.get("gaps") or [])[:6]],
            "risks": [
                ("Sample of tracked alumni is small; the observed path is descriptive, "
                 "not a guarantee of any outcome."),
            ],
            "constraint_fit": {"score": None, "timeline_ok": None, "hours_ok": None,
                               "hours_needed_per_week": None, "notes": ["no schedule data"]},
            "confidence": min(0.9, 0.4 + 0.15 * pattern["support"]),
        }
    return None
