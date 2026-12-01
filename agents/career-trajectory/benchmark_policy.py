"""Benchmark usability policy: one pure decision point for scoring inputs.

``evaluate_benchmark`` decides whether a target-role benchmark can support
readiness scoring, and canonicalizes it deterministically (stable across
process hash seeds: every ordering is an explicit sort, never set/dict
iteration order). Callers (Ximena's backend bridge and the chat tools) must
treat ``state == "insufficient_data"`` as **no scores, no routes** - an
unusable benchmark never yields invented readiness.

Pure module: no network, no environment reads, no clocks. Provider identity
and retrieval timestamps are carried on the benchmark by the caller.

Curated demo benchmarks: ``load_curated_benchmark(key)`` returns the two
explicitly-labeled team-curated benchmarks (Google SWE and finance demo
tracks) for cases where alumni evidence is too thin. They are NEVER presented
as O*NET data (``provider="curated"``), and their skill weights are
descriptive hiring-signal tags, not occupational importance measurements.
"""

import json
from pathlib import Path

import career_profile as pf

DECISION_READY = "ready"
DECISION_INSUFFICIENT = "insufficient_data"

CURATED_BENCHMARKS_PATH = Path(__file__).resolve().parent / "curated_benchmarks.json"

# Providers whose benchmarks carry valid, configured occupational data.
_KNOWN_PROVIDERS = ("O*NET Web Services v2", "curated", "alumni_observed")


def canonicalize_skills(skills: list[dict]) -> list[dict]:
    """Canonicalize + deduplicate skill requirements, deterministic order.

    - Names are canonicalized (``normalize_skill`` key, first-seen display
      casing preserved).
    - One entry per canonical key: the highest-importance copy wins; exact
      ties resolve to the lexicographically smallest display name.
    - Ordering: required level descending, then importance descending, then
      name ascending - stable for identical inputs regardless of hash seed.
    """
    by_key: dict[str, dict] = {}
    for skill in skills or []:
        if not isinstance(skill, dict):
            continue
        name = str(skill.get("name") or "").strip()
        if not name:
            continue
        key = pf.normalize_skill(name)
        entry = {
            "name": name[:60],
            "key": key,
            "importance": skill.get("importance"),
            "required_level": int(skill.get("required_level") or 0),
            # Preserve observed-sample metadata.  The backend and Goal Planner
            # use these denominators to distinguish a recurring signal from a
            # one-profile anecdote; canonicalization must not erase them.
            "support": skill.get("support"),
            "prevalence": skill.get("prevalence"),
            "eligible": skill.get("eligible"),
            "total": skill.get("total"),
            "source": skill.get("source"),
        }
        existing = by_key.get(key)
        if existing is None:
            by_key[key] = entry
            continue
        # keep the stronger of the two, deterministically
        by_key[key] = max((existing, entry), key=_entry_rank)
    return sorted(
        by_key.values(),
        key=lambda s: (-s["required_level"], -_importance_number(s.get("importance")), s["name"]),
    )


def _importance_number(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _entry_rank(item: dict) -> tuple:
    """Deterministic precedence for duplicate canonical skills: required level,
    then importance, then display name."""
    return (item["required_level"], _importance_number(item.get("importance")), item["name"])


def canonicalize_benchmark(benchmark: dict) -> dict:
    """Canonicalized copy of a benchmark dict (skills deduplicated + sorted)."""
    if not isinstance(benchmark, dict):
        return {}
    canonical = dict(benchmark)
    canonical["core_skills"] = canonicalize_skills(benchmark.get("core_skills") or [])
    return canonical


def evaluate_benchmark(benchmark, profile: dict | None = None) -> dict:
    """Decide whether ``benchmark`` can support readiness scoring.

    Returns
    -------
    ``{"state": "ready"|"insufficient_data", "reasons": [..], "confidence_reasons":
    [..], "benchmark": <canonicalized>, "support": {skill_count, usable_profile,
    total_profile}}``.

    ``insufficient_data`` reasons are user-reviewable; on that state callers
    must not compute readiness or routes. A usable benchmark with an empty or
    absent profile is still ``ready`` (the benchmark is fine; the *profile* is
    thin) - ``support`` reports the profile denominators separately.
    """
    reasons: list[str] = []
    if not isinstance(benchmark, dict) or not benchmark:
        return {
            "state": DECISION_INSUFFICIENT,
            "reasons": ["no benchmark was provided for the target role"],
            "confidence_reasons": [],
            "benchmark": {},
            "support": {"skill_count": 0, "usable_profile": 0, "total_profile": 0},
        }
    provider = str(benchmark.get("provider") or "unknown")
    skills = benchmark.get("core_skills") or []
    canonical = canonicalize_benchmark(benchmark)

    if provider == "none":
        reasons.append(
            "the configured occupational source is unavailable (no API key, or no "
            "occupation matched the role)"
        )
    elif provider not in _KNOWN_PROVIDERS:
        reasons.append(f"benchmark provider '{provider}' is not a recognized source")
    if not skills:
        reasons.append("the benchmark carries no skill requirements to score against")
    if provider == "curated" and not benchmark.get("label"):
        reasons.append("curated benchmark is missing its explicit label")
    if canonical["core_skills"] and not any(
        s.get("required_level") for s in canonical["core_skills"]
    ):
        reasons.append("benchmark skills carry no required proficiency levels")

    state = DECISION_READY if not reasons else DECISION_INSUFFICIENT
    confidence_reasons: list[str] = []
    if state == DECISION_READY:
        if provider == "curated":
            confidence_reasons.append(
                f"team-curated demo benchmark '{benchmark.get('label')}' (descriptive weights, not O*NET)"
            )
        elif provider == "alumni_observed":
            confidence_reasons.append(
                "skill requirements recur in verified alumni histories; prevalence is descriptive only"
            )
        else:
            confidence_reasons.append("occupational benchmark loaded from the configured source")
        unavailable = benchmark.get("unavailable_fields") or []
        if unavailable:
            confidence_reasons.append(
                "benchmark fields unavailable from the source: " + ", ".join(map(str, unavailable[:6]))
            )
        if profile is not None:
            usable = len([s for s in profile.get("skills") or [] if s.get("tier") in ("demonstrated", "applied")])
            if usable == 0:
                confidence_reasons.append(
                    "profile has no applied-or-better evidence; treat scores as low-confidence"
                )
    return {
        "state": state,
        "reasons": reasons,
        "confidence_reasons": confidence_reasons,
        "benchmark": canonical,
        "support": {
            "skill_count": len(canonical.get("core_skills") or []),
            "usable_profile": len([s for s in (profile or {}).get("skills") or []
                                   if s.get("tier") in ("demonstrated", "applied")]),
            "total_profile": len((profile or {}).get("skills") or []),
        },
    }


def load_curated_benchmark(key: str) -> dict | None:
    """Load an explicitly-labeled curated demo benchmark by key (e.g.
    'google_swe', 'finance_analyst'). Returns None for unknown keys - callers
    must then report ``insufficient_data``, never a generic benchmark."""
    try:
        data = json.loads(CURATED_BENCHMARKS_PATH.read_text())
    except (OSError, ValueError):
        return None
    for entry in data if isinstance(data, list) else []:
        if entry.get("key") == key:
            return entry
    return None


def curated_keys() -> list[str]:
    """Available curated benchmark keys (deterministic order)."""
    try:
        data = json.loads(CURATED_BENCHMARKS_PATH.read_text())
    except (OSError, ValueError):
        return []
    return [entry.get("key", "") for entry in data if isinstance(data, list)]
