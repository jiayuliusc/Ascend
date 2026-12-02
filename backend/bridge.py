"""Glue between the Ascend UI and the agent cores.

Each agent ships a deterministic core plus a chat wrapper. This module calls
the cores in-process (no mailbox, no LLM keys) and projects their output into the HTTP shapes
documented in CONTRACTS.md §5 ("Ascend HTTP API"):

    LinkedIn data (pathwise_linkedin)  -> alumni search result (+ status, stats, warnings)
    PathFinder (career-trajectory)     -> profile review, route options, skill assessments
    GoalPlanner (goal-planning)        -> plan, tasks, sessions; study feedback (study-feedback-1.0)
    StudyCoach (study-accountability)  -> accountability insights over the plan and study log

The bridge remains the transactional source of truth for timers, logs and GoalPlanner feedback.
StudyCoach consumes the same persisted plan and logs to produce its independent accountability
view, so restarts and retries cannot split state between two stores.

State: one `UserSession` per browser (`X-Session-Id`). Every mutation runs on a copy and is
committed atomically to SQLite (`store.py`) and memory together, or not at all.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import threading
import uuid
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

AGENTS = Path(__file__).resolve().parent.parent / "agents"
for sub in ("linkedin-data", "career-trajectory", "goal-planning/src", "study-accountability/src"):
    path = str(AGENTS / sub)
    if path not in sys.path:
        sys.path.insert(0, path)

import alumni_patterns as alumni_pattern_policy  # noqa: E402
import benchmark_policy  # noqa: E402
import career_profile as pf  # noqa: E402  (PathFinder)
import onet  # noqa: E402
import resume as resume_mod  # noqa: E402
import scoring  # noqa: E402
import trajectories  # noqa: E402
from goal_planning.schemas import CareerPlan, SessionState  # noqa: E402
from goal_planning.scheduler import task_skill_sets  # noqa: E402
from goal_planning.service import PlanningService  # noqa: E402
from pathwise_linkedin import Config, SearchOptions, find_usc_alumni, make_client  # noqa: E402

try:
    from study_coach import StudyCoach  # noqa: E402
except ImportError:  # pragma: no cover - supports partial source distributions
    StudyCoach = None  # type: ignore[assignment,misc]

import evidence  # noqa: E402
from demo_client import DemoMockClient  # noqa: E402
from errors import ApiError, BridgeError, provider_error, safe_text  # noqa: E402
from store import Store  # noqa: E402

__all__ = ["Bridge", "BridgeError", "ApiError", "DEFAULT_CONSTRAINTS"]

DEMO_SCHOOL = "University of Southern California"
DEFAULT_TZ = "America/Los_Angeles"

# Fixed availability for the demo (disclosed in the UI): weekday evenings + Saturday morning,
# 10 h/week. Matches GoalPlanner's examples/constraints.json minus the exam period.
DEFAULT_CONSTRAINTS = {
    "weekly_minutes": 600,
    "daily_windows": {
        "0": [{"start": 1080, "end": 1260}],
        "2": [{"start": 1080, "end": 1260}],
        "4": [{"start": 1080, "end": 1260}],
        "5": [{"start": 600, "end": 780}],
    },
    "preferred_days": [0, 2, 4],
    "daily_limit_minutes": 180,
    "max_session_minutes": 60,
    "buffer_percent": 15,
    "horizon_days": 14,
    "learning_methods": ["project", "practice"],
}
AVAILABILITY = {
    "fixed": True,
    "weeklyHours": 10,
    "windows": ["mon 18:00–21:00", "wed 18:00–21:00", "fri 18:00–21:00", "sat 10:00–13:00"],
    "note": "the demo plans around a fixed schedule in your timezone; custom availability isn't collected yet.",
}

PATH_LABELS = {
    "alumni_observed_transition": "observed alumni route",
    "direct_transition": "direct route",
    "skill_bridge_transition": "skill-bridge route",
    "intermediate_role_transition": "stepping-stone route",
    "longer_reskilling_path": "reskilling route",
}

PATHFINDER_ENGINE_VERSION = 2

MAX_LOG_MINUTES = 600
MAX_BACKDATE = timedelta(days=14)
CLOCK_SKEW = timedelta(minutes=5)
MAX_REQUEST_IDS = 500
ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{8,64}$")


# =========================================================================== small helpers


def _year(value) -> int | None:
    try:
        return int(str(value)[:4])
    except (TypeError, ValueError):
        return None


def graduation_deadline(value) -> date | None:
    """Return the demo's disclosed mid-May graduation deadline."""
    year = _year(value)
    if year is None or not 2000 <= year <= 2200:
        return None
    return date(year, 5, 15)


def _zone(name: str | None) -> str:
    name = (name or "").strip()
    if not name:
        return DEFAULT_TZ
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise BridgeError(f"unknown timezone {name[:64]!r}; use an IANA name like America/Los_Angeles.", "invalid_timezone") from exc
    return name


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_ts(value, field_name: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise BridgeError(f"{field_name} is required (ISO 8601 timestamp).", "invalid_timestamp")
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise BridgeError(f"{field_name} isn't a valid timestamp.", "invalid_timestamp") from exc
    if dt.tzinfo is None:
        raise BridgeError(f"{field_name} needs a timezone offset.", "invalid_timestamp")
    return dt.astimezone(UTC)


def _clock(minute: int) -> str:
    return f"{minute // 60:02d}:{minute % 60:02d}"


def _short(title: str) -> str:
    return title.split(" — ")[0].split("; then")[0].strip()


def _month(d: date, today: date) -> str:
    label = d.strftime("%B").lower()
    return label if d.year == today.year else f"{label} {d.year}"


def _fingerprint(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()[:24]


def _ok(result: dict, code: str = "planner_rejected", status: int = 422) -> dict:
    if "error" in result:
        raise ApiError(status, code, safe_text(result["error"], 400))
    return result


# =========================================================================== alumni


def search_alumni(role: str, company: str) -> dict:
    """Run the LinkedIn pipeline. Offline demo fixtures unless PATHWISE_LINKEDIN_MODE=live."""
    cfg = Config()
    live = cfg.mode == "live"
    if live and not cfg.api_key:
        raise ApiError(503, "provider_not_configured",
                       "live alumni search isn't configured on this server. set SOCIALFETCH_API_KEY or run in mock mode.")
    client = make_client(cfg, live=True) if live else DemoMockClient(cfg)
    try:
        query = f"{role} at {company}"
        result = find_usc_alumni(query, role=role, company=company, client=client)
        result["scope"] = "usc"
        blocked = any(error.get("blocking") for error in result.get("errors") or [])
        fallback_on = os.environ.get("PATHWISE_COMPANY_FALLBACK", "1").strip().lower() not in {
            "0", "false", "no", "off"
        }
        if result.get("alumni") or result.get("status") != "empty" or blocked or not fallback_on:
            return result
        spent = int(((result.get("stats") or {}).get("credits") or {}).get("actual_spend") or 0)
        remaining = max(0, cfg.max_credits_per_run - spent)
        wide = find_usc_alumni(
            query,
            role=role,
            company=company,
            client=client,
            options=SearchOptions(school_filter=False, max_credits=remaining),
        )
        if not wide.get("alumni"):
            return result
        wide["scope"] = "company"
        wide["warnings"] = [
            f"no USC alumni were found in this role at {company}, so these are company-wide paths instead.",
            *(wide.get("warnings") or []),
        ]
        wide["errors"] = [*(result.get("errors") or []), *(wide.get("errors") or [])]
        return wide
    except ValueError as exc:
        raise BridgeError(safe_text(exc), "invalid_query") from exc
    except Exception as exc:  # known provider/config/budget failures become intentional errors
        mapped = provider_error(exc)
        if mapped:
            raise mapped from exc
        raise


def slim_alumnus(record: dict) -> dict:
    """Keep career facts, drop identity: first name and a stable id only (no full name/URL/headline)."""
    person = record.get("person") or {}
    out = {k: v for k, v in record.items() if k != "person"}
    full = person.get("full_name") or "alum"
    out["person"] = {"id": person.get("id") or person.get("handle") or full, "first_name": full.split()[0]}
    return out


def _stop(x: dict, period: str, target_key: tuple | None) -> dict:
    key = (x.get("title"), x.get("company"), x.get("start"))
    return {
        "title": (x.get("title") or "").lower(),
        "company": x.get("company") or "",
        "start": x.get("start"),
        "end": x.get("end"),
        "year": _year(x.get("start")),
        "current": bool(x.get("is_current")),
        "category": x.get("category") or "other",
        "period": period,
        "isTarget": key == target_key,
    }


def alumni_to_ui(record: dict) -> dict:
    target = record.get("target_role") or {}
    target_key = (target.get("title"), target.get("company"), target.get("start"))
    usc = record.get("usc") or {}
    stops = [
        *(_stop(x, "before", target_key) for x in (record.get("before_usc") or {}).get("experiences") or []),
        *(_stop(x, "usc", target_key) for x in usc.get("experiences_during_usc") or []),
        *(_stop(x, "after", target_key) for x in (record.get("after_usc") or {}).get("experiences") or []),
    ]
    stops = [s for s in stops if s["title"]]
    if target.get("title") and not any(s["isTarget"] for s in stops):
        stops.append(_stop(target, "after", target_key))
    # Undated entries keep their relative order but sort after dated ones of the same period.
    stops.sort(key=lambda s: (s["start"] is None and s["period"] != "usc", s["start"] or "9999"))
    activities = [
        {"name": o.get("name") or "", "role": (o.get("position") or "").lower(), "kind": "leadership", "start": o.get("start")}
        for o in usc.get("organizations") or []
        if o.get("name")
    ]
    seen = {a["name"].lower() for a in activities}
    activities += [
        {"name": c, "role": "", "kind": "club", "start": None}
        for c in usc.get("clubs_and_activities") or []
        if c and c.lower() not in seen
    ]
    summary = record.get("trajectory_summary") or {}
    person = record.get("person") or {}
    legacy_roles = [{"title": s["title"], "company": s["company"], "year": s["year"]} for s in stops]
    is_alum = record.get("school_match", "usc") == "usc"
    school = next((d.get("school_name") for d in usc.get("degrees") or [] if d.get("school_name")), None)
    return {
        "id": person.get("id"),
        "firstName": person.get("first_name") or "alum",
        "graduationYear": _year(summary.get("usc_graduation")),
        "school": "USC" if is_alum else (school or "school unknown"),
        "isAlum": is_alum,
        "roles": legacy_roles,
        "yearsToTarget": summary.get("years_from_graduation_to_target"),
        "timeline": stops,
        "activities": activities[:12],
        "target": {"title": (target.get("title") or "").lower(), "company": target.get("company") or "", "start": target.get("start")},
        "usable": evidence.usable_profile(record),
        "missingSections": (record.get("data_quality") or {}).get("missing_sections") or [],
    }


_PARTIAL_EXCLUSIONS = ("profile_fetch_error", "profile_fetch_blocked", "budget_exhausted", "over_max_profiles", "not_checked")


def classify_search(result: dict, alumni: list[dict]) -> tuple[str, list[dict]]:
    """ready | partial | insufficient_data | empty, plus structured nonfatal errors."""
    excluded = (result.get("stats") or {}).get("excluded") or {}
    errors = [
        {"code": code, "count": excluded[code], "message": code.replace("_", " ")}
        for code in _PARTIAL_EXCLUSIONS
        if excluded.get(code)
    ]
    if not alumni:
        return "empty", errors
    usable = sum(1 for a in alumni if evidence.usable_profile(a))
    if usable < evidence.MIN_BENCHMARK_PROFILES:
        return "insufficient_data", errors
    if errors or usable < len(alumni):
        return "partial", errors
    return "ready", errors


# =========================================================================== profile


def build_profile(form: dict, resume_name: str | None, resume_bytes: bytes | None, as_of: date) -> tuple[dict, list[str]]:
    """Canonical PathFinder profile from the start form plus an optional résumé."""
    # Built directly: PathFinder's structured parser rejects a profile with no experience yet.
    profile, warnings = pf.empty_profile(), []
    if form.get("targetRole"):
        profile["target_roles"] = [form["targetRole"].strip()[:80]]
    profile["education"] = [
        {
            "degree": "",
            "field": pf.redact(form.get("major", ""))[:80],
            "school": DEMO_SCHOOL,
            "end": str(form.get("graduationYear", ""))[:10],
            "provenance": [pf.PROVENANCE_USER],
        }
    ]
    if resume_bytes:
        parsed = resume_mod.parse_resume_bytes(resume_name or "resume", resume_bytes, as_of=as_of)
        if parsed.get("status") != "ok":
            raise BridgeError(f"couldn't read that résumé: {safe_text(parsed.get('error') or 'unsupported file', 200)}", "resume_unreadable")
        profile = pf.reconcile(profile, parsed["profile"])
        warnings += parsed.get("warnings") or []
    warnings = [w for w in warnings if "schema_version" not in w]
    if not profile.get("skills"):
        warnings.append("no skills were found. add the ones you can show evidence for in the review step, or they'll count as unknown.")
    return profile, warnings


def profile_review(s: "UserSession") -> dict:
    p = s.profile or {}
    return {
        "version": s.profile_version,
        "skills": [
            {
                "name": sk.get("name"),
                "level": sk.get("level", 0),
                "tier": sk.get("tier"),
                "sources": sorted({e.get("source") for e in sk.get("evidence") or [] if e.get("source")}),
            }
            for sk in p.get("skills") or []
        ],
        "roles": [
            {
                "index": i,
                "title": r.get("title") or "",
                "company": r.get("company") or "",
                "start": r.get("start") or "",
                "end": r.get("end") or "",
                "achievements": len(r.get("achievements") or []),
                "provenance": r.get("provenance") or [],
            }
            for i, r in enumerate(p.get("experiences") or [])
        ],
        "education": [
            {"school": e.get("school") or "", "field": e.get("field") or "", "degree": e.get("degree") or "",
             "end": e.get("end") or "", "provenance": e.get("provenance") or []}
            for e in p.get("education") or []
        ],
        "warnings": list(s.profile_warnings),
        "corrections": s.corrections[-10:],
        "targetRole": s.form.get("targetRole", ""),
        "company": s.form.get("company", ""),
        "school": DEMO_SCHOOL,
    }


def _text(value, name: str, limit: int = 80, required: bool = False) -> str:
    value = pf.redact(str(value or "")).strip()[:limit]
    if required and not value:
        raise BridgeError(f"{name} can't be empty.", "invalid_correction", details={"field": name})
    return value


def _month_field(value, name: str, allow_present: bool = False) -> str:
    value = str(value or "").strip()
    if not value:
        return ""
    if allow_present and pf.is_present(value):
        return "present"
    if pf.parse_month(value) is None:
        raise BridgeError(f"{name} should look like 2024-06, Jun 2024 or 2024.", "invalid_correction", details={"field": name})
    return value[:20]


def apply_corrections(profile: dict, body: dict) -> tuple[dict, list[str]]:
    """Constrained user corrections. Skills added by the user carry 'mentioned' evidence only:
    the browser never sets levels, scores or mastery."""
    p = json.loads(json.dumps(profile))
    changes: list[str] = []
    remove = {pf.normalize_skill(n) for n in body.get("removeSkills") or []}
    if remove:
        before = len(p["skills"])
        p["skills"] = [sk for sk in p["skills"] if sk.get("key") not in remove]
        changes.append(f"removed {before - len(p['skills'])} skill(s)")
    for item in body.get("addSkills") or []:
        name = _text(item.get("name"), "skill name", 60, required=True)
        key = pf.normalize_skill(name)
        detail = _text(item.get("detail"), "skill detail", 200)
        ev = {"level": "mentioned", "source": "user", "detail": detail, "quantified": False}
        existing = next((sk for sk in p["skills"] if sk.get("key") == key), None)
        if existing:
            existing["evidence"].append(ev)
            existing["level"] = pf.level_from_evidence(existing["evidence"])
            existing["tier"] = pf.top_evidence_tier(existing["evidence"])
        else:
            p["skills"].append({"name": name, "key": key, "level": pf.level_from_evidence([ev]),
                                "tier": pf.top_evidence_tier([ev]), "evidence": [ev]})
        changes.append(f"added skill {name}")
    if body.get("roles") is not None:
        old = p.get("experiences") or []
        roles = []
        for item in body["roles"][:20]:
            idx = item.get("index")
            base = dict(old[idx]) if isinstance(idx, int) and 0 <= idx < len(old) else {"skills": [], "achievements": []}
            title = _text(item.get("title"), "role title", required=True)
            company = _text(item.get("company"), "company")
            start = _month_field(item.get("start"), "start date")
            end = _month_field(item.get("end"), "end date", allow_present=True)
            if start and end and end != "present":
                a, b = pf.parse_month(start), pf.parse_month(end)
                if a and b and b < a:
                    raise BridgeError(f"{title}: end date is before start date.", "invalid_correction", details={"field": "end date"})
            edited = (base.get("title"), base.get("company"), base.get("start"), base.get("end")) != (title, company, start, end)
            base.update(title=title, company=company, start=start, end=end)
            if edited:
                base["provenance"] = sorted({*(base.get("provenance") or []), "user_correction"})
            roles.append(base)
        p["experiences"] = roles
        changes.append(f"set {len(roles)} role(s)")
    if body.get("education") is not None:
        edu = []
        for item in body["education"][:5]:
            edu.append({
                "degree": _text(item.get("degree"), "degree"),
                "field": _text(item.get("field"), "field"),
                "school": DEMO_SCHOOL if not item.get("school") else _text(item.get("school"), "school"),
                "end": _month_field(item.get("end"), "graduation"),
                "provenance": ["user_correction"],
            })
        p["education"] = edu
        changes.append(f"set {len(edu)} education entr{'y' if len(edu) == 1 else 'ies'}")
    if not changes:
        raise BridgeError("nothing to change.", "invalid_correction")
    p["source_metadata"] = [*(p.get("source_metadata") or []), {"source": "user", "kind": "correction"}]
    return p, changes


# =========================================================================== analysis


def _merge_role_signals(benchmark: dict, alumni_benchmark: dict | None, limit: int = 14) -> dict:
    """Blend traceable role signals without relabeling alumni data as O*NET.

    O*NET remains the occupational source. Recurring alumni skills add a
    company/role-specific sample, and O*NET in-demand technologies add only an
    awareness-level requirement because posting prevalence is not proficiency.
    """
    if not benchmark.get("core_skills"):
        if alumni_benchmark:
            benchmark.update(
                core_skills=[{**skill, "source": "alumni_observed"}
                             for skill in alumni_benchmark["core_skills"]],
                provider="alumni_observed",
                source=alumni_benchmark["source"],
                benchmark_profiles=alumni_benchmark["profiles"],
            )
            benchmark["unavailable_fields"] = [
                field for field in benchmark.get("unavailable_fields") or [] if field != "core_skills"
            ]
        return benchmark

    picked: list[dict] = []
    seen: set[str] = set()

    def add(skill: dict, source: str) -> None:
        key = pf.normalize_skill(skill.get("name"))
        if not key or key in seen or len(picked) >= limit:
            return
        seen.add(key)
        picked.append({**skill, "source": source})

    # The small observed sample is the most role/company-specific signal, but
    # it never displaces the majority of the national occupational benchmark.
    for skill in (alumni_benchmark or {}).get("core_skills") or []:
        add(skill, "alumni_observed")
        if len(picked) >= 4:
            break
    for skill in (benchmark.get("core_skills") or [])[:8]:
        add(skill, "O*NET Web Services v2")
    for item in (benchmark.get("technology_skills") or [])[:3]:
        add({
            "name": item.get("name"),
            "importance": None,
            "required_level": 1,
            "prevalence": item.get("percentage"),
        }, "O*NET in-demand technology")

    benchmark["core_skills"] = picked
    if alumni_benchmark:
        benchmark["source"] = f"{benchmark.get('source')}; {alumni_benchmark['source']}"
        benchmark["benchmark_profiles"] = alumni_benchmark["profiles"]
        benchmark["components"] = ["O*NET Web Services v2", "alumni_observed"]
    return benchmark


def get_benchmark(role: str, alumni: list[dict]) -> tuple[dict, list[str]]:
    warnings: list[str] = []
    try:
        benchmark = onet.provider().benchmark(role)
    except Exception:  # O*NET failures degrade to the alumni benchmark; never a 500
        benchmark = onet.EmptyBenchmark().benchmark(role)
        warnings.append("O*NET didn't answer, so the skill bar comes from alumni profiles only.")
    benchmark = _merge_role_signals(benchmark, evidence.alumni_benchmark(role, alumni))
    decision = benchmark_policy.evaluate_benchmark(benchmark)
    return decision["benchmark"], warnings


def _timing_sentence(meta: dict) -> str:
    t = meta["timing"]
    if t["median"] is None:
        return f" Not enough dated alumni histories for a timing estimate ({t['uncertainty']})."
    return (f" Across {t['n']} usable alumni histories, the median time from graduation to the role was "
            f"{t['median']:g} years ({t['uncertainty']}).")


def _specific_route_reason(path: dict, analysis: dict) -> str:
    """One evidence-specific sentence for the route, with no model call or invented facts."""
    strengths = [str(item).split(" (")[0] for item in analysis.get("strengths") or [] if item][:2]
    gaps = [str(item.get("skill")) for item in analysis.get("gaps") or [] if item.get("skill")][:2]
    kind = path.get("type")
    if kind == trajectories.PATH_TYPE_DIRECT:
        if strengths:
            return f" This route builds immediately on {', '.join(strengths)} while applications are underway."
        return " This route is the shortest option, but the profile contains little verified skill evidence."
    if kind == trajectories.PATH_TYPE_INTERMEDIATE and len(path.get("roles") or []) > 2:
        step = path["roles"][1]
        need = f" before addressing {', '.join(gaps)}" if gaps else " before the final transition"
        return f" The {step} step creates role evidence{need}."
    if gaps:
        foundation = f"building on {', '.join(strengths)}, " if strengths else ""
        return f" This route, {foundation}reserves focused work for {', '.join(gaps)} before the final transition."
    if strengths:
        return f" This route turns the existing evidence in {', '.join(strengths)} into a role-specific work sample."
    return " This route starts with evidence-building because the current profile is too thin for a more specific claim."


def trajectory_to_ui(path: dict, analysis: dict, assessments: list[dict], meta: dict, recommended_id: str,
                     confirmable: bool, route_score: int | None = None) -> dict:
    groups = evidence.grouped(assessments)
    return {
        "id": path["id"],
        "title": PATH_LABELS.get(path.get("type"), path.get("type", "route").replace("_", " ")),
        "roles": [r.lower() for r in path.get("roles") or []],
        "readiness": analysis.get("readiness_score", 0),
        "routeScore": route_score,
        "alumniCount": meta["totalProfiles"],
        "usableProfiles": meta["usableProfiles"],
        "estimatedMonths": path.get("estimated_months"),
        "recommended": path["id"] == recommended_id,
        "skills": groups,
        "skillAssessments": assessments,
        "evidence": (path.get("rationale") or "") + _specific_route_reason(path, analysis) + _timing_sentence(meta),
        "confidence": analysis.get("confidence"),
        "evidenceBasis": path.get("evidence_basis") or "role_benchmark",
        "support": path.get("support"),
        "confirmable": confirmable,
    }


# =========================================================================== plan projection


def _task_state(task, eligible: set[str]) -> str:
    if task.status in ("completed", "skipped"):
        return "completed"
    if task.needs_details:
        return "needs_details"
    if task.id not in eligible:
        return "blocked"
    if task.actual_minutes >= task.estimated_minutes:
        return "effort_logged"
    if task.actual_minutes or task.completed_minutes:
        return "in_progress"
    return "ready"


def plan_to_ui(s: "UserSession", today: date, now_minute: int) -> dict:
    plan: CareerPlan = s.planner.plan
    traj = plan.trajectory
    tasks = {t.id: t for t in plan.tasks}
    active_skills = task_skill_sets(plan)
    eligible = set(plan.graph.eligible)
    titles = {m.id: m.title.lower() for m in plan.milestones}
    unblocks = defaultdict(list)
    for a, b in plan.graph.edges:
        unblocks[a].append(b)

    milestones = []
    for m in plan.milestones:
        mine = [t for t in plan.tasks if t.milestone_id == m.id]
        estimated = sum(t.estimated_minutes for t in mine) or 1
        done = sum(t.estimated_minutes for t in mine if t.status in ("completed", "skipped"))
        milestones.append({
            "id": m.id, "title": m.title.lower(), "targetMonth": _month(m.end, today),
            # Progress counts verified completions only; logged effort is shown per task.
            "progress": round(100 * done / estimated),
            "goals": [_short(t.title) for t in mine],
            "taskIds": [t.id for t in mine],
        })

    def session_ui(x) -> dict:
        t = tasks.get(x.task_id)
        due = x.date < today or (x.date == today and x.start + x.minutes <= now_minute)
        return {
            "id": x.id, "scheduledSessionId": x.id, "taskId": x.task_id,
            "text": x.action or (_short(t.title) if t else "study session"),
            "skill": ((t.skill or t.category) if t else "").lower(),
            "minutes": x.minutes, "time": _clock(x.start), "date": x.date.isoformat(),
            "isToday": x.date == today, "due": due,
            "instructions": list(x.instructions), "deliverable": x.deliverable, "checks": list(x.checks),
            "stepKey": x.step_key,
            "activeSkills": sorted(active_skills.get(x.task_id, frozenset())),
        }

    ordered = sorted(plan.sessions, key=lambda x: (x.date, x.start))
    upcoming = [x for x in ordered if x.date >= today]
    week_end = today + timedelta(days=6)
    weekly, seen = [], set()
    for x in upcoming:
        if x.date > week_end or x.task_id in seen or x.task_id not in tasks:
            continue
        seen.add(x.task_id)
        t = tasks[x.task_id]
        weekly.append({"id": t.id, "taskId": t.id, "text": _short(t.title), "skill": (t.skill or t.category).lower(),
                       "milestone": titles.get(t.milestone_id, ""), "state": _task_state(t, eligible)})

    first_day = upcoming[0].date if upcoming else None
    daily = [session_ui(x) for x in upcoming if x.date == first_day]
    if first_day is None or first_day == today:
        daily_label = "today"
    else:
        daily_label = f"next up · {first_day.strftime('%a %b %-d').lower()}"

    next_session = {}
    for x in upcoming:
        next_session.setdefault(x.task_id, x)

    task_rows = []
    for t in plan.tasks:
        nx = next_session.get(t.id)
        task_rows.append({
            "id": t.id, "title": t.title, "shortTitle": _short(t.title),
            "skill": (t.skill or t.category).lower(), "category": t.category,
            "milestoneId": t.milestone_id, "milestone": titles.get(t.milestone_id, ""),
            "status": t.status, "state": _task_state(t, eligible),
            "estimatedMinutes": t.estimated_minutes, "creditedMinutes": t.completed_minutes,
            "actualMinutes": t.actual_minutes, "effortComplete": t.actual_minutes >= t.estimated_minutes,
            "description": t.description,
            "steps": [{"key": st.key, "action": st.action, "minutes": st.minutes, "instructions": list(st.instructions),
                       "deliverable": st.deliverable, "checks": list(st.checks)} for st in t.steps],
            "successCriteria": list(t.success_criteria), "resources": list(t.resources),
            "prerequisites": [{"id": p, "title": _short(tasks[p].title) if p in tasks else p,
                               "done": p in tasks and tasks[p].status in ("completed", "skipped")} for p in t.prerequisites],
            "unblocks": unblocks.get(t.id, []),
            "needsDetails": t.needs_details, "evidence": t.evidence,
            "completedOn": t.completed_on.isoformat() if t.completed_on else None,
            "guidanceSource": t.guidance_source,
            "activeSkills": sorted(active_skills.get(t.id, frozenset())),
            "nextSession": {"id": nx.id, "date": nx.date.isoformat(), "time": _clock(nx.start), "minutes": nx.minutes} if nx else None,
            "canStart": t.status not in ("completed", "skipped") and not t.needs_details and t.id in eligible,
        })

    questions = [
        {"code": c.code, "message": c.message, "taskIds": list(c.task_ids), "options": list(c.alternatives)}
        for c in plan.validation.conflicts
    ]
    meta = s.plan_meta or {}
    stale_reason = None
    if meta.get("profileVersion") is not None and meta.get("profileVersion") != s.profile_version:
        stale_reason = "your profile changed after this plan was built. pick a route again to rebuild it."
    elif meta.get("targetRole") and meta.get("targetRole") != s.form.get("targetRole"):
        stale_reason = "your target role changed after this plan was built."
    elif not meta.get("targetCompany"):
        stale_reason = "this saved plan predates target-context tracking. your work is preserved; pick a route to verify it."
    elif _context_text(meta.get("targetCompany")) != _context_text(s.form.get("company")):
        stale_reason = "your target company changed after this plan was built."

    return {
        "planId": plan.id, "version": plan.version, "status": plan.status,
        "trajectory": " → ".join(r.lower() for r in traj.selected_path.roles),
        "readiness": traj.scores.readiness,
        "gaps": [g.skill.lower() for g in traj.skill_gaps],
        "milestones": milestones, "weeklyGoals": weekly, "dailyGoals": daily, "dailyLabel": daily_label,
        "notes": list(s.plan_notes),
        "tasks": task_rows,
        "sessions": [session_ui(x) for x in upcoming],
        "questions": questions,
        "changes": plan.changes[-6:],
        "confirmable": plan.status == "draft" and not plan.validation.conflicts,
        "needsRefresh": plan.as_of < today,
        "timezone": s.timezone, "today": today.isoformat(), "asOf": plan.as_of.isoformat(),
        "pathId": meta.get("pathId"), "stale": stale_reason is not None, "staleReason": stale_reason,
        "availability": AVAILABILITY,
    }


# =========================================================================== session state


def _snapshot_profile(profile: dict | None) -> dict | None:
    """Return the structured profile without raw résumé bullet text."""
    if profile is None:
        return None
    clean = json.loads(json.dumps(profile, default=str))
    for role in clean.get("experiences") or []:
        for achievement in role.get("achievements") or []:
            achievement["text"] = (
                "quantified achievement recorded" if achievement.get("quantified") else "achievement recorded"
            )
    return clean


@dataclass
class UserSession:
    profile: dict | None = None
    profile_version: int = 0
    profile_warnings: list = field(default_factory=list)
    corrections: list = field(default_factory=list)
    form: dict = field(default_factory=dict)
    timezone: str = DEFAULT_TZ
    search: dict | None = None
    benchmark: dict | None = None
    benchmark_warnings: list = field(default_factory=list)
    analysis: dict | None = None
    plan_options: dict | None = None
    alumni_patterns: dict | None = None
    analysis_profile_version: int | None = None
    analysis_engine_version: int | None = None
    planner: SessionState | None = None
    plan_meta: dict | None = None
    plan_notes: list = field(default_factory=list)
    archive: list = field(default_factory=list)
    logs: list = field(default_factory=list)
    ledger: dict = field(default_factory=dict)
    timer: dict | None = None
    requests: dict = field(default_factory=dict)
    revision: int = 0

    @property
    def alumni(self) -> list[dict]:
        return (self.search or {}).get("alumni") or []

    @property
    def plan(self) -> CareerPlan | None:
        return self.planner.plan if self.planner else None

    def to_json(self) -> dict:
        data = {k: getattr(self, k) for k in self.__dataclass_fields__ if k != "planner"}
        data["profile"] = _snapshot_profile(self.profile)
        data["planner"] = self.planner.model_dump(mode="json") if self.planner else None
        data.pop("revision")
        return json.loads(json.dumps(data, default=str))

    @classmethod
    def from_json(cls, data: dict, revision: int = 0) -> "UserSession":
        data = dict(data)
        planner = data.pop("planner", None)
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        s = cls(**known)
        s.planner = SessionState.model_validate(planner) if planner else None
        s.revision = revision
        return s


def _has_work(s: UserSession) -> bool:
    if not s.plan:
        return False
    pid = s.plan.id
    return any(l.get("planId") == pid for l in s.logs) or any(
        t.actual_minutes or t.completed_minutes or t.status != "pending" for t in s.plan.tasks
    )


def _context_text(value) -> str:
    return " ".join(str(value or "").casefold().split())


def _plan_matches_context(s: UserSession, path_id: str | None = None) -> bool:
    """Match a plan only to the route, target and reviewed profile that created it.

    Older snapshots intentionally fail closed when context fields are absent: their work remains
    stored, but a reused route id cannot receive a current-plan badge.
    """
    if not s.plan or not s.plan_meta:
        return False
    meta = s.plan_meta
    return (
        meta.get("profileVersion") == s.profile_version
        and bool(meta.get("targetRole"))
        and _context_text(meta.get("targetRole")) == _context_text(s.form.get("targetRole"))
        and bool(meta.get("targetCompany"))
        and _context_text(meta.get("targetCompany")) == _context_text(s.form.get("company"))
        and (path_id is None or meta.get("pathId") == path_id)
    )


# =========================================================================== bridge


class Bridge:
    """Per-browser state, persisted to SQLite when a store path is configured."""

    def __init__(self, store_path: str | os.PathLike | None = None, now=None, today=None, search=None):
        self._now_fn = now or (lambda: datetime.now(UTC))
        self._today_override = today  # legacy hook for tests; prefer `now`
        self._search = search or search_alumni
        self.store = Store(store_path)
        self._cache: dict[str, UserSession] = {}
        self._locks: dict[str, threading.RLock] = defaultdict(threading.RLock)
        self._global = threading.Lock()

    def close(self) -> None:
        self.store.close()

    # -- clock -------------------------------------------------------------------------

    def _utcnow(self) -> datetime:
        now = self._now_fn()
        return now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)

    def _local(self, s: UserSession) -> tuple[datetime, date, int]:
        local = self._utcnow().astimezone(ZoneInfo(s.timezone))
        today = self._today_override() if self._today_override else local.date()
        return local, today, local.hour * 60 + local.minute

    # -- state ---------------------------------------------------------------------------

    def _lock(self, sid: str) -> threading.RLock:
        with self._global:
            return self._locks[sid]

    def _get(self, sid: str) -> UserSession:
        if sid not in self._cache:
            loaded = self.store.load(sid)
            self._cache[sid] = UserSession.from_json(*loaded) if loaded else UserSession()
        return self._cache[sid]

    def session(self, sid: str) -> UserSession:
        with self._lock(sid):
            return self._get(sid)

    @contextmanager
    def _txn(self, sid: str):
        """Mutate a copy; commit to SQLite + memory only if the whole block succeeds."""
        with self._lock(sid):
            current = self._get(sid)
            draft = UserSession.from_json(current.to_json(), current.revision)
            yield draft
            draft.revision = self.store.save(sid, draft.to_json(), current.revision)
            self._cache[sid] = draft

    def _service(self, s: UserSession) -> PlanningService:
        _, today, minute = self._local(s)
        return PlanningService(s.planner, today, allow_confirm=True, now_minute=minute)

    # -- health ------------------------------------------------------------------------

    def health(self) -> dict:
        mode = os.environ.get("PATHWISE_LINKEDIN_MODE", "mock")
        return {
            "ok": True,
            "linkedin_mode": mode,
            "onet": bool(os.environ.get("ONET_API_KEY", "").strip()),
            "socialfetch_configured": bool(os.environ.get("SOCIALFETCH_API_KEY", "").strip()),
            "live": mode == "live",
            "persistence": self.store.enabled,
            "study_engine": "study-coach" if StudyCoach is not None else "built-in",
            "demo_school": DEMO_SCHOOL,
            "contract": "ascend-http-1.1",
        }

    # -- step 1: profile + alumni ----------------------------------------------------------

    def start(self, sid: str, form: dict, resume_name: str | None = None, resume_bytes: bytes | None = None) -> dict:
        role, company = (form.get("targetRole") or "").strip(), (form.get("company") or "").strip()
        if not role or not company or role.lower() in {"not sure", "not sure yet"}:
            raise BridgeError("tell us a target role and a dream company so we can find alumni.", "missing_target",
                              details={"fields": [f for f, v in (("targetRole", role), ("company", company)) if not v]})
        school = (form.get("school") or "").strip().lower()
        if school and school not in {"usc", DEMO_SCHOOL.lower(), "university of southern california (usc)"}:
            raise BridgeError("this demo only covers USC alumni.", "unsupported_school")
        tz = _zone(form.get("timezone"))
        with self._lock(sid):
            probe = UserSession(timezone=tz)
            _, today, _ = self._local(probe)
            profile, warnings = build_profile(form, resume_name, resume_bytes, today)
            result = self._search(role, company)  # fatal provider errors raise before any state changes
            alumni = [slim_alumnus(a) for a in result.get("alumni") or []]
            status, errors = classify_search(result, alumni)
            with self._txn(sid) as s:
                if s.plan and not _has_work(s):
                    self._archive_plan(s, "replaced before any work was logged")
                s.timezone = tz
                s.profile, s.profile_warnings = profile, warnings
                s.profile_version += 1
                s.corrections = []
                s.form = {"major": form.get("major", "")[:80], "graduationYear": str(form.get("graduationYear", ""))[:10],
                          "targetRole": role[:80], "company": company[:80]}
                s.search = {
                    "status": status, "source": result.get("source"),
                    "scope": result.get("scope", "usc"),
                    "stats": result.get("stats") or {}, "query": {k: (result.get("query") or {}).get(k) for k in
                                                                  ("raw", "canonical_role", "canonical_company")},
                    "warnings": [safe_text(w) for w in result.get("warnings") or []],
                    "errors": errors, "alumni": alumni,
                }
                s.analysis = s.plan_options = s.benchmark = s.alumni_patterns = None
                s.analysis_profile_version = s.analysis_engine_version = None
                self._ensure_analysis(s)
                return {**self._alumni_payload(s), "profile": profile_review(s)}

    def _alumni_payload(self, s: UserSession) -> dict:
        search = s.search or {}
        meta = evidence.pattern_summary(s.alumni)
        block = self._confirm_block(s) if s.analysis is not None else "analysis has not been prepared"
        return {
            "alumni": [alumni_to_ui(a) for a in s.alumni],
            "source": search.get("source"),
            "scope": search.get("scope", "usc"),
            "status": search.get("status", "empty"),
            "warnings": list(search.get("warnings") or []),
            "profileWarnings": list(s.profile_warnings),
            "errors": list(search.get("errors") or []),
            "stats": {"matched": len(s.alumni), "usableProfiles": meta["usableProfiles"],
                      "excluded": (search.get("stats") or {}).get("excluded") or {},
                      "creditsUsed": (search.get("stats") or {}).get("credits_used", 0)},
            "query": search.get("query") or {},
            # One policy gate is shared by the API, navigation and CTA. Empty alumni can still be
            # analyzed when a usable independent occupational benchmark supports role-based routes.
            "canAnalyze": block is None,
            "analysisReason": block,
        }

    def alumni(self, sid: str) -> dict:
        s = self.session(sid)
        if s.search is None:
            return {"alumni": [], "warnings": [], "errors": [], "status": "not_started", "source": None,
                    "scope": "usc",
                    "profileWarnings": [], "analysisReason": "start a search first",
                    "stats": {"matched": 0, "usableProfiles": 0, "excluded": {}, "creditsUsed": 0},
                    "query": {}, "canAnalyze": False}
        return self._alumni_payload(s)

    def profile(self, sid: str) -> dict:
        s = self.session(sid)
        if s.profile is None:
            raise ApiError(409, "no_profile", "start with your profile first.")
        return profile_review(s)

    def correct_profile(self, sid: str, body: dict) -> dict:
        with self._txn(sid) as s:
            if s.profile is None:
                raise ApiError(409, "no_profile", "start with your profile first.")
            if body.get("profileVersion") != s.profile_version:
                raise ApiError(409, "stale_profile", "your profile changed in another tab. reload it and try again.",
                               details={"currentVersion": s.profile_version})
            s.profile, changes = apply_corrections(s.profile, body)
            s.profile_version += 1
            _, today, _ = self._local(s)
            s.corrections.append({"at": today.isoformat(), "changes": changes, "provenance": "user"})
            s.profile_warnings = [w for w in s.profile_warnings if not w.startswith("no skills were found")]
            if not s.profile.get("skills"):
                s.profile_warnings.append("no skills on file yet; every benchmark skill will count as unknown.")
            # Invalidate everything derived from the old profile.
            s.analysis = s.plan_options = s.benchmark = s.alumni_patterns = None
            s.analysis_profile_version = s.analysis_engine_version = None
            self._ensure_analysis(s)
            if s.plan and not _has_work(s):
                self._archive_plan(s, "profile corrected before any work was logged")
            return profile_review(s)

    # -- step 2: PathFinder ----------------------------------------------------------------

    def _ensure_analysis(self, s: UserSession) -> None:
        if s.profile is None:
            raise ApiError(409, "no_profile", "start with your profile so pathfinder has evidence to compare.")
        if s.search is None:
            raise ApiError(409, "no_search", "start with your profile and target role first.")
        if (s.analysis and s.analysis_profile_version == s.profile_version
                and s.analysis_engine_version == PATHFINDER_ENGINE_VERSION):
            return
        _, today, _ = self._local(s)
        benchmark, warnings = get_benchmark(s.form.get("targetRole", ""), s.alumni)
        decision = benchmark_policy.evaluate_benchmark(benchmark, s.profile)
        s.alumni_patterns = alumni_pattern_policy.extract_patterns(
            s.alumni, target_role=s.form.get("targetRole", ""), as_of=today
        )
        if decision["state"] == benchmark_policy.DECISION_INSUFFICIENT:
            s.analysis = {
                "state": benchmark_policy.DECISION_INSUFFICIENT,
                "target_role": s.form.get("targetRole", ""),
                "reasons": decision["reasons"],
                "warnings": [],
            }
        else:
            benchmark = decision["benchmark"]
            s.analysis = scoring.analyze(s.profile, benchmark, as_of=today)
            s.analysis["state"] = benchmark_policy.DECISION_READY
        s.plan_options = trajectories.plan(
            s.profile, s.analysis, benchmark, alumni_patterns=s.alumni_patterns
        )
        s.benchmark, s.benchmark_warnings = benchmark, warnings
        s.analysis_profile_version = s.profile_version
        s.analysis_engine_version = PATHFINDER_ENGINE_VERSION

    def _evidence_meta(self, s: UserSession) -> dict:
        meta = evidence.pattern_summary(s.alumni)
        b = s.benchmark or {}
        return {
            **meta,
            "benchmarkProvider": b.get("provider") or "none",
            "benchmarkSource": b.get("source") or "no skill benchmark available",
            "benchmarkSkills": len(b.get("core_skills") or []),
            "confidence": (s.analysis or {}).get("confidence"),
            "confidenceNote": "evidence quality from your profile and the benchmark, not a probability of getting the role.",
            "linkedinSource": (s.search or {}).get("source"),
            "alumniPatterns": s.alumni_patterns,
        }

    def _confirm_block(self, s: UserSession) -> str | None:
        if (s.plan_options or {}).get("state") == benchmark_policy.DECISION_INSUFFICIENT:
            reasons = (s.plan_options or {}).get("reasons") or ["the target-role benchmark is not usable"]
            return "; ".join(reasons[:3])
        return None

    def trajectories(self, sid: str) -> dict:
        with self._txn(sid) as s:
            self._ensure_analysis(s)
            meta = self._evidence_meta(s)
            block = self._confirm_block(s)
            if block:
                return {
                    "trajectories": [],
                    "benchmark": meta["benchmarkSource"],
                    "disclaimer": s.plan_options.get("disclaimer"),
                    "status": "insufficient_data",
                    "readiness": None,
                    "confirmable": False,
                    "blockReason": block,
                    "evidence": meta,
                    "warnings": list(s.benchmark_warnings),
                    "clarifyingQuestions": [],
                    "profileVersion": s.profile_version,
                    "currentPlan": None,
                }
            assessments = evidence.skill_assessments(s.profile, s.analysis, s.benchmark)
            rec = s.plan_options["recommended_id"]
            options = sorted(s.plan_options["paths"], key=lambda p: p["id"] != rec)
            route_scores = {row["id"]: row["composite"] for row in s.plan_options.get("comparison") or []}
            routes = [
                trajectory_to_ui(p, s.analysis, assessments, meta, rec, True, route_scores.get(p["id"]))
                | {"isCurrentPlan": _plan_matches_context(s, p["id"])}
                for p in options
            ]
            return {
                "trajectories": routes,
                "benchmark": meta["benchmarkSource"],
                "disclaimer": s.plan_options.get("disclaimer"),
                "status": "ready",
                "readiness": s.analysis.get("readiness_score"),
                "confirmable": True,
                "blockReason": None,
                "evidence": meta,
                "warnings": list(s.benchmark_warnings) + [safe_text(w) for w in (s.analysis or {}).get("warnings") or []],
                "clarifyingQuestions": list((s.analysis or {}).get("clarifying_questions") or []),
                "profileVersion": s.profile_version,
                "currentPlan": {"planId": s.plan.id, "pathId": (s.plan_meta or {}).get("pathId"),
                                "hasWork": _has_work(s), "matchesContext": _plan_matches_context(s)} if s.plan else None,
            }

    # -- step 3: GoalPlanner -----------------------------------------------------------------

    def _archive_plan(self, s: UserSession, reason: str) -> None:
        plan = s.plan
        if plan is None:
            return
        _, today, _ = self._local(s)
        s.archive.append({
            "planId": plan.id, "version": plan.version, "status": plan.status,
            "trajectory": " → ".join(r.lower() for r in plan.trajectory.selected_path.roles),
            "targetRole": (s.plan_meta or {}).get("targetRole"), "archivedOn": today.isoformat(), "reason": reason,
            "taskTitles": {t.id: _short(t.title) for t in plan.tasks},
            "completedTasks": sum(t.status == "completed" for t in plan.tasks),
        })
        # Unreported future sessions of the old plan are no longer due.
        local, _, _ = self._local(s)
        for key, entry in list(s.ledger.items()):
            if entry["planId"] == plan.id and self._entry_end(entry, s) > local:
                del s.ledger[key]
        s.planner, s.plan_meta, s.plan_notes, s.timer = None, None, [], None

    def _try_confirm(self, s: UserSession, service: PlanningService) -> list[str]:
        """Confirm when GoalPlanner accepts it. A refusal keeps the draft and becomes a UI note."""
        notes: list[str] = []
        for _ in range(2):  # a first call may just refresh an elapsed draft
            result = service.execute("confirm_plan")
            if "error" in result:
                notes.append(safe_text(result["error"], 600))
                break
            if service.state.plan and service.state.plan.status == "confirmed":
                break
        s.planner = service.state
        return notes

    def confirm(self, sid: str, path_id: str, timezone: str | None = None, replace: bool = False) -> dict:
        with self._txn(sid) as s:
            if timezone and s.profile is None:
                s.timezone = _zone(timezone)
            self._ensure_analysis(s)
            block = self._confirm_block(s)
            if block:
                raise ApiError(409, "insufficient_evidence", block)
            if path_id not in {p["id"] for p in s.plan_options["paths"]}:
                raise ApiError(409, "unknown_path", "that path isn't one of pathfinder's options anymore — reload the paths.")
            meta = s.plan_meta or {}
            if _plan_matches_context(s, path_id):
                # Same route, same evidence: keep the plan and all progress.
                return {**self._plan_payload(s), "outcome": "unchanged"}
            if s.plan and _has_work(s) and not replace:
                raise ApiError(409, "plan_replace_requires_confirmation",
                               "you already have progress on another plan. confirm that you want a new plan; "
                               "your logged sessions stay in your history under the old plan.",
                               details={"currentPlanId": s.plan.id, "currentPathId": meta.get("pathId")})
            selection = trajectories.select(s.plan_options, s.analysis, path_id)
            payload = trajectories.build_payload(s.profile, s.analysis, selection)
            # The core trajectory id is intentionally deterministic.  A
            # reviewed profile correction is a new planning input, so include
            # the backend's evidence revision to keep archived/new plan ids
            # distinct while preserving anonymous identity.
            payload["trajectory_id"] = f"{payload['trajectory_id']}-v{s.profile_version}"
            errors = trajectories.validate_payload(payload)
            if errors:
                raise ApiError(422, "handoff_invalid", "pathfinder's handoff didn't validate: " + "; ".join(errors[:3]))
            if s.plan:
                self._archive_plan(s, "replaced by a new route" if meta.get("pathId") != path_id else "rebuilt after profile changes")
            constraints = dict(DEFAULT_CONSTRAINTS, timezone=s.timezone)
            deadline = graduation_deadline(s.form.get("graduationYear"))
            _, today, _ = self._local(s)
            if deadline and deadline > today:
                constraints["target_deadline"] = deadline.isoformat()
            s.planner = None
            service = self._service(s)
            _ok(service.execute("ingest_trajectory", raw=trajectories.dumps(payload)))
            _ok(service.execute("collect_constraints", patch=constraints))
            _ok(service.execute("generate_milestones"))
            _ok(service.execute("generate_schedule"))
            s.plan_notes = self._try_confirm(s, service)
            s.plan_meta = {"pathId": path_id, "profileVersion": s.profile_version,
                           "targetRole": s.form.get("targetRole"), "targetCompany": s.form.get("company")}
            self._sync_ledger(s)
            return {**self._plan_payload(s), "outcome": "created"}

    def _plan_payload(self, s: UserSession) -> dict:
        _, today, minute = self._local(s)
        return plan_to_ui(s, today, minute)

    def plan(self, sid: str) -> dict | None:
        s = self.session(sid)
        if not s.plan:
            return None
        return self._plan_payload(s)

    def _require_plan(self, s: UserSession, plan_id: str | None, version: int | None) -> CareerPlan:
        plan = s.plan
        if plan is None:
            raise ApiError(409, "no_plan", "there's no plan yet. confirm a route first.")
        if plan_id is not None and plan_id != plan.id:
            raise ApiError(409, "plan_replaced", "that plan was replaced. reload to see your current plan.",
                           details={"currentPlanId": plan.id, "currentVersion": plan.version})
        if version is not None and version != plan.version:
            raise ApiError(409, "stale_plan", "your plan changed since this page loaded. reload and try again.",
                           details={"currentPlanId": plan.id, "currentVersion": plan.version})
        return plan

    def refresh_plan(self, sid: str, plan_id: str | None = None, version: int | None = None) -> dict:
        with self._txn(sid) as s:
            self._require_plan(s, plan_id, version)
            service = self._service(s)
            _ok(service.execute("generate_schedule"))
            s.plan_notes = self._try_confirm(s, service)
            self._sync_ledger(s)
            return self._plan_payload(s)

    def confirm_plan(self, sid: str, plan_id: str, version: int) -> dict:
        with self._txn(sid) as s:
            plan = self._require_plan(s, plan_id, version)
            if plan.status == "confirmed":
                return self._plan_payload(s)
            s.plan_notes = self._try_confirm(s, self._service(s))
            self._sync_ledger(s)
            return self._plan_payload(s)

    def refine_task(self, sid: str, task_id: str, body: dict) -> dict:
        deliverable = str(body.get("deliverable") or "").strip()
        tools = str(body.get("tools") or "").strip()
        checks = [str(c).strip() for c in body.get("checks") or [] if str(c).strip()]
        fields = {}
        if not 5 <= len(deliverable) <= 200:
            fields["deliverable"] = "name the artifact you'll produce (5–200 characters), e.g. 'a CLI that parses a CSV'."
        if not 2 <= len(tools) <= 200:
            fields["tools"] = "list the tools you'll use, e.g. 'Go, the standard library, go test'."
        if not 1 <= len(checks) <= 5:
            fields["checks"] = "add 1–5 checks someone could verify by looking at the artifact."
        elif any(len(c) < 12 or len(c) > 300 for c in checks):
            fields["checks"] = "each check should be a full observable sentence (12–300 characters)."
        elif len({c.lower() for c in checks}) != len(checks):
            fields["checks"] = "each check should be different."
        if fields:
            raise ApiError(422, "task_details_invalid", "a few details need fixing.", details={"fields": fields})
        with self._txn(sid) as s:
            plan = self._require_plan(s, body.get("planId"), body.get("planVersion"))
            task = next((t for t in plan.tasks if t.id == task_id), None)
            if task is None:
                raise ApiError(404, "unknown_task", "that task isn't in your plan.")
            if task.status != "pending":
                raise ApiError(409, "task_not_refinable", "only tasks you haven't started can be re-scoped.")
            total = task.estimated_minutes
            check_minutes = max(5, min(30, total // 4))
            work = total - check_minutes
            chunks = []
            while work > 0:
                chunks.append(min(240, work))
                work -= chunks[-1]
            if chunks and chunks[-1] < 5:
                chunks[-2] -= 5 - chunks[-1]
                chunks[-1] = 5
            source = safe_text(task.description, 200)
            steps = [
                {
                    "key": f"build-{i + 1}",
                    "action": f"Build the work sample: {deliverable[:120]}" + (f" (part {i + 1})" if len(chunks) > 1 else ""),
                    "minutes": m,
                    "instructions": [f"Use these tools: {tools}.", f"Produce {deliverable} for this requirement: {source}",
                                     "Save work in progress so the next block can continue."],
                    "deliverable": deliverable,
                    "checks": checks,
                }
                for i, m in enumerate(chunks)
            ]
            steps.append({
                "key": "verify",
                "action": "Verify the work sample against your checks",
                "minutes": check_minutes,
                "instructions": [f"Run each check against {deliverable} and record pass or fail with evidence.",
                                 "Write down what is still missing instead of marking it done."],
                "deliverable": f"check results for {deliverable[:150]}",
                "checks": ["Every check has a recorded pass or fail result.", "Unmet checks are listed with a next step."],
            })
            proposal = {"id": task.id, "steps": steps, "estimated_minutes": total,
                        "success_criteria": [*checks, "Every check has a recorded pass or fail result."]}
            service = self._service(s)
            result = service.execute("decompose_goals", task_proposals=[proposal], source="user")
            if "error" in result:
                raise ApiError(422, "task_details_rejected", _friendly_planner_error(result["error"]),
                               details={"fields": _planner_error_fields(result["error"])})
            _ok(service.execute("generate_schedule"))
            s.plan_notes = self._try_confirm(s, service)
            self._sync_ledger(s)
            return self._plan_payload(s)

    # -- study: references, timer, logs ----------------------------------------------------

    def _resolve_refs(self, s: UserSession, kind: str, plan_id, version, task_id, scheduled_id, *, strict_version=True):
        """Validate references. Returns (plan, task, scheduled_session_or_None)."""
        if kind not in ("planned", "free"):
            raise BridgeError("kind must be 'planned' or 'free'.", "invalid_kind")
        if kind == "free":
            if task_id or scheduled_id:
                raise BridgeError("free study can't be linked to a task. use kind 'planned'.", "invalid_reference")
            return None, None, None
        if not task_id:
            raise BridgeError("planned sessions need a taskId.", "invalid_reference")
        if plan_id is None or (version is None and strict_version):
            raise BridgeError("planned sessions need planId and planVersion.", "invalid_reference")
        plan = self._require_plan(s, plan_id, version if strict_version else None)
        task = next((t for t in plan.tasks if t.id == task_id), None)
        if task is None:
            raise ApiError(404, "unknown_task", "that task isn't in your plan.")
        if task.status in ("completed", "skipped"):
            raise ApiError(409, "task_completed", "that task is already complete. log it as free study instead.")
        if task.needs_details:
            raise ApiError(409, "task_needs_details", "add the task details before logging work on it.")
        if task.id not in set(plan.graph.eligible):
            raise ApiError(409, "task_blocked", "finish its prerequisites first.",
                           details={"prerequisites": [p for p in task.prerequisites]})
        scheduled = None
        if scheduled_id:
            scheduled = next((x for x in plan.sessions + plan.history if x.id == scheduled_id), None)
            if scheduled is None:
                if strict_version:
                    raise ApiError(404, "unknown_scheduled_session", "that scheduled session isn't in your plan.")
            elif scheduled.task_id != task.id:
                raise BridgeError("that scheduled session belongs to another task.", "invalid_reference")
            elif scheduled.status not in ("planned", "elapsed"):
                raise ApiError(409, "scheduled_session_done", "that scheduled session was already reported.")
        return plan, task, scheduled

    def _timer_view(self, s: UserSession) -> dict | None:
        t = s.timer
        if not t:
            return None
        now = self._utcnow()
        started = datetime.fromisoformat(t["startedAt"].replace("Z", "+00:00"))
        ref = datetime.fromisoformat(t["pausedAt"].replace("Z", "+00:00")) if t.get("pausedAt") else now
        raw = max(0, int((ref - started).total_seconds()) - int(t.get("pausedSeconds", 0)))
        elapsed = min(raw, t["targetSeconds"])
        state = "finished" if elapsed >= t["targetSeconds"] else ("paused" if t.get("pausedAt") else "running")
        return {**t, "elapsedSeconds": elapsed, "remainingSeconds": t["targetSeconds"] - elapsed, "state": state,
                "serverTime": _iso(now)}

    def timer(self, sid: str) -> dict | None:
        return self._timer_view(self.session(sid))

    def start_timer(self, sid: str, body: dict) -> dict:
        with self._txn(sid) as s:
            if s.timer:
                raise ApiError(409, "timer_active", "a session is already running. end or discard it first.",
                               details={"timer": self._timer_view(s)})
            kind = body.get("kind") or ("planned" if body.get("taskId") else "free")
            plan, task, scheduled = self._resolve_refs(s, kind, body.get("planId"), body.get("planVersion"),
                                                       body.get("taskId"), body.get("scheduledSessionId"))
            minutes = int(body.get("targetMinutes") or (scheduled.minutes if scheduled else 25))
            if not 1 <= minutes <= 240:
                raise BridgeError("targetMinutes must be between 1 and 240.", "invalid_duration")
            s.timer = {
                "id": f"timer-{uuid.uuid4().hex[:12]}", "kind": kind,
                "planId": plan.id if plan else None, "planVersion": plan.version if plan else None,
                "taskId": task.id if task else None, "taskTitle": _short(task.title) if task else "free study",
                "scheduledSessionId": scheduled.id if scheduled else None,
                "targetSeconds": minutes * 60, "startedAt": _iso(self._utcnow()), "pausedAt": None, "pausedSeconds": 0,
            }
            return self._timer_view(s)

    def pause_timer(self, sid: str, timer_id: str, paused: bool) -> dict:
        with self._txn(sid) as s:
            if not s.timer or s.timer["id"] != timer_id:
                raise ApiError(409, "timer_not_active", "that session isn't running anymore.")
            now = self._utcnow()
            if paused and not s.timer.get("pausedAt"):
                s.timer["pausedAt"] = _iso(now)
            elif not paused and s.timer.get("pausedAt"):
                paused_at = datetime.fromisoformat(s.timer["pausedAt"].replace("Z", "+00:00"))
                s.timer["pausedSeconds"] += int((now - paused_at).total_seconds())
                s.timer["pausedAt"] = None
            return self._timer_view(s)

    def discard_timer(self, sid: str, timer_id: str) -> dict:
        with self._txn(sid) as s:
            if s.timer and s.timer["id"] == timer_id:
                s.timer = None
            return {"timer": None}

    def _replay(self, s: UserSession, request_id: str, fp: str, op: str):
        if not isinstance(request_id, str) or not ID_RE.match(request_id):
            raise BridgeError("clientRequestId is required (8–64 letters, digits, - _ . :).", "invalid_request_id")
        prior = s.requests.get(request_id)
        if prior is None:
            return None
        if prior["fp"] != fp or prior["op"] != op:
            raise ApiError(409, "request_conflict", "that request id was already used for a different request.")
        return prior

    def _remember(self, s: UserSession, request_id: str, fp: str, op: str, **extra) -> None:
        s.requests[request_id] = {"fp": fp, "op": op, **extra}
        if len(s.requests) > MAX_REQUEST_IDS:
            for key in list(s.requests)[: len(s.requests) - MAX_REQUEST_IDS]:
                del s.requests[key]

    def _feedback(self, s: UserSession, request_id: str, sid: str, updates: list[dict], observed_on: date) -> str:
        plan = s.plan
        feedback_id = "ui-" + hashlib.sha256(f"{sid}:{request_id}".encode()).hexdigest()[:20]
        service = self._service(s)
        result = service.execute("process_feedback", feedback={
            "feedback_id": feedback_id, "plan_id": plan.id, "plan_version": plan.version,
            "observed_on": observed_on.isoformat(), "updates": updates,
        })
        if "error" in result:
            raise ApiError(409, "feedback_rejected", safe_text(result["error"], 400))
        s.planner = service.state
        s.plan_notes = self._try_confirm(s, service)
        return feedback_id

    def log_session(self, sid: str, body: dict) -> dict:
        """Record a study session. Planned sessions report effort to GoalPlanner atomically."""
        request_id = body.get("clientRequestId")
        fp = _fingerprint({k: v for k, v in body.items() if k != "clientRequestId"})
        with self._txn(sid) as s:
            prior = self._replay(s, request_id, fp, "log")
            if prior:
                log = next((l for l in s.logs if l["id"] == prior["logId"]), None)
                return {"session": _log_ui(log, s), "plan": self._plan_payload(s) if s.plan else None,
                        "warnings": [], "replayed": True, "feedbackId": prior.get("feedbackId")}
            now = self._utcnow()
            timer = None
            if body.get("timerId"):
                if not s.timer or s.timer["id"] != body["timerId"]:
                    raise ApiError(409, "timer_not_active", "that session was already ended or discarded.")
                timer = self._timer_view(s)
                kind, plan_id, version = timer["kind"], timer["planId"], None
                task_id, scheduled_id = timer["taskId"], timer["scheduledSessionId"]
                started = datetime.fromisoformat(timer["startedAt"].replace("Z", "+00:00"))
                ended = started + timedelta(seconds=timer["elapsedSeconds"] + timer["pausedSeconds"])
                ended = min(ended, now)
                minutes = timer["elapsedSeconds"] // 60
            else:
                kind = body.get("kind") or ("planned" if body.get("taskId") else "free")
                plan_id, version = body.get("planId"), body.get("planVersion")
                task_id, scheduled_id = body.get("taskId"), body.get("scheduledSessionId")
                started, ended = _parse_ts(body.get("startedAt"), "startedAt"), _parse_ts(body.get("endedAt"), "endedAt")
                if ended <= started:
                    raise BridgeError("the session ends before it starts.", "end_before_start")
                if ended > now + CLOCK_SKEW:
                    raise BridgeError("the session can't end in the future.", "end_in_future")
                if started < now - MAX_BACKDATE:
                    raise BridgeError("sessions older than 14 days can't be logged.", "too_old")
                minutes = int((ended - started).total_seconds() // 60)
                active = body.get("activeMinutes")
                if active is not None:
                    if not isinstance(active, int) or active < 0 or active > minutes:
                        raise BridgeError("activeMinutes must be between 0 and the session length.", "invalid_duration")
                    minutes = active
            if minutes < 1:
                raise BridgeError("less than a minute of work was recorded, so nothing was logged.", "no_work")
            if minutes > MAX_LOG_MINUTES:
                raise BridgeError("a single session can't be longer than 10 hours.", "invalid_duration")
            # Timer sessions are bound at start: the plan may have moved on (new version), but the
            # plan id and task must still be valid; a vanished scheduled slot just drops its link.
            plan, task, scheduled = self._resolve_refs(s, kind, plan_id, version, task_id, scheduled_id,
                                                       strict_version=timer is None)
            local_tz = ZoneInfo(s.timezone)
            local_start = started.astimezone(local_tz)
            _, today, _ = self._local(s)
            warnings: list[str] = []
            feedback_id = None
            log = {
                "id": f"session-{uuid.uuid4().hex[:10]}", "clientRequestId": request_id, "kind": kind,
                "planId": plan.id if plan else None, "planVersion": plan.version if plan else None,
                "taskId": task.id if task else None, "taskTitle": _short(task.title) if task else None,
                "scheduledSessionId": scheduled.id if scheduled else None,
                "startedAt": _iso(started), "endedAt": _iso(ended), "localDate": local_start.date().isoformat(),
                "duration": minutes, "notes": str(body.get("notes") or "")[:2000],
                "goal": (_short(task.title) if task else str(body.get("goal") or "free study"))[:300],
                "timezone": s.timezone,
            }
            if task is not None:
                link = scheduled if scheduled and scheduled.date <= today else None
                if scheduled and link is None:
                    warnings.append("logged early for a future slot; the slot stays on your schedule until the plan adapts.")
                update = {
                    "task_id": task.id,
                    "status": "partial",
                    # Credited effort stays below the estimate until evidence is accepted:
                    # GoalPlanner only accepts full effort together with completion evidence.
                    "completed_minutes": min(task.estimated_minutes - 1, task.completed_minutes + minutes),
                    "actual_minutes": task.actual_minutes + minutes,
                    "session_ids": [link.id] if link else [],
                }
                feedback_id = self._feedback(s, request_id, sid, [update], today)
                log["feedbackId"] = feedback_id
                updated = next(t for t in s.plan.tasks if t.id == task.id)
                if updated.actual_minutes >= updated.estimated_minutes:
                    warnings.append("you've logged the planned effort for this task. submit evidence to mark it complete.")
            s.logs.insert(0, log)
            if timer:
                s.timer = None
            self._remember(s, request_id, fp, "log", logId=log["id"], feedbackId=feedback_id)
            self._sync_ledger(s)
            return {"session": _log_ui(log, s), "plan": self._plan_payload(s) if s.plan else None,
                    "warnings": warnings, "replayed": False, "feedbackId": feedback_id}

    def complete_task(self, sid: str, task_id: str, body: dict) -> dict:
        request_id = body.get("clientRequestId")
        evidence_text = str(body.get("evidence") or "").strip()
        fp = _fingerprint({"task": task_id, **{k: v for k, v in body.items() if k != "clientRequestId"}})
        with self._txn(sid) as s:
            prior = self._replay(s, request_id, fp, "complete")
            if prior:
                return {"plan": self._plan_payload(s), "unlocked": prior.get("unlocked", []), "replayed": True,
                        "feedbackId": prior.get("feedbackId")}
            plan = self._require_plan(s, body.get("planId"), body.get("planVersion"))
            task = next((t for t in plan.tasks if t.id == task_id), None)
            if task is None:
                raise ApiError(404, "unknown_task", "that task isn't in your plan.")
            if task.status in ("completed", "skipped"):
                raise ApiError(409, "task_completed", "that task is already complete.")
            if len(evidence_text) < 20:
                raise ApiError(422, "evidence_required",
                               "describe the evidence: what you produced, where it is and which checks it passes (20+ characters).",
                               details={"fields": {"evidence": "at least 20 characters"}})
            missing = [p for p in task.prerequisites if next((t for t in plan.tasks if t.id == p)).status not in ("completed", "skipped")]
            if missing:
                titles = {t.id: _short(t.title) for t in plan.tasks}
                raise ApiError(409, "prerequisites_incomplete", "finish its prerequisites first: " + "; ".join(titles[m] for m in missing),
                               details={"prerequisites": missing})
            before = set(plan.graph.eligible)
            _, today, _ = self._local(s)
            feedback_id = self._feedback(s, request_id, sid, [{
                "task_id": task.id, "status": "completed", "completed_minutes": task.estimated_minutes,
                "actual_minutes": task.actual_minutes,  # actual effort is never inflated by completion
                "evidence": evidence_text[:4000],
            }], today)
            done = {t.id for t in s.plan.tasks if t.status in ("completed", "skipped")}
            unlocked = [t for t in s.plan.graph.eligible if t not in before and t not in done]
            self._remember(s, request_id, fp, "complete", unlocked=unlocked, feedbackId=feedback_id)
            self._sync_ledger(s)
            return {"plan": self._plan_payload(s), "unlocked": unlocked, "replayed": False, "feedbackId": feedback_id}

    def defer(self, sid: str, body: dict | None = None) -> dict:
        """'move it': report the earliest overdue planned work as missed (scheduling conflict) so GoalPlanner reschedules it."""
        body = body or {}
        with self._txn(sid) as s:
            plan = self._require_plan(s, body.get("planId"), body.get("planVersion"))
            request_id = body.get("clientRequestId")
            if request_id:
                fp = _fingerprint({k: v for k, v in body.items() if k != "clientRequestId"})
                if self._replay(s, request_id, fp, "defer"):
                    return self._plan_payload(s)
            self._sync_ledger(s)
            overdue = self._overdue(s)
            if not overdue:
                raise ApiError(409, "nothing_due", "nothing is overdue, so there's nothing to move.")
            task_id = overdue[0]["taskId"]
            task = next(t for t in plan.tasks if t.id == task_id)
            live = {x.id for x in plan.sessions}
            entries = [e for e in overdue if e["taskId"] == task_id]
            _, today, _ = self._local(s)
            rid = request_id or f"defer-{uuid.uuid4().hex[:12]}"
            self._feedback(s, rid, sid, [{
                "task_id": task.id, "status": "missed", "reason": "scheduling_conflict",
                "completed_minutes": task.completed_minutes, "actual_minutes": task.actual_minutes,
                "session_ids": [e["scheduledSessionId"] for e in entries if e["scheduledSessionId"] in live],
            }], today)
            for e in entries:
                s.ledger[e["scheduledSessionId"]]["resolved"] = "deferred"
            if request_id:
                self._remember(s, request_id, fp, "defer")
            self._sync_ledger(s)
            return self._plan_payload(s)

    # -- adherence ledger -----------------------------------------------------------------

    def _entry_end(self, entry: dict, s: UserSession) -> datetime:
        day = date.fromisoformat(entry["date"])
        end = entry["start"] + entry["minutes"]
        return datetime.combine(day, time(0), ZoneInfo(s.timezone)) + timedelta(minutes=end)

    def _sync_ledger(self, s: UserSession) -> None:
        """Remember every scheduled slot so due work stays visible after GoalPlanner replans.

        Slots that disappear before they are due were rescheduled; slots that pass unreported stay due.
        """
        plan = s.plan
        if plan is None:
            return
        local, _, _ = self._local(s)
        current = {x.id: x for x in plan.sessions}
        for x in plan.sessions:
            s.ledger.setdefault(x.id, {"scheduledSessionId": x.id, "planId": plan.id, "taskId": x.task_id,
                                       "date": x.date.isoformat(), "start": x.start, "minutes": x.minutes, "resolved": None})
        history = {h.id: h for h in plan.history}
        for key, entry in list(s.ledger.items()):
            if entry["planId"] != plan.id:
                continue
            if key in history and not entry["resolved"] and history[key].status != "elapsed":
                entry["resolved"] = history[key].status
            elif key not in current and not entry["resolved"] and self._entry_end(entry, s) > local:
                del s.ledger[key]

    def _overdue(self, s: UserSession) -> list[dict]:
        """Due, unresolved obligation minutes after allocating actual current-plan effort once."""
        return self._adherence_snapshot(s)["overdue"]

    def _adherence_snapshot(self, s: UserSession) -> dict:
        """Actual-effort coverage, independent of scheduling disposition.

        Replanned slots can leave both a historical slot and its replacement in the ledger. Per-task
        obligations are therefore capped at the task estimate, oldest first. Planned logs on the current
        plan then cover those obligation minutes once, also oldest first. Evidence completion, elapsed,
        missed, deferred and cancelled slots never create effort.
        """
        plan = s.plan
        if plan is None:
            return {"due": [], "overdue": [], "dueMinutes": 0, "coveredMinutes": 0, "dispositions": {}}
        local, _, _ = self._local(s)
        tasks = {t.id: t for t in plan.tasks}
        candidates = sorted(
            (e for e in s.ledger.values() if e["planId"] == plan.id and self._entry_end(e, s) <= local),
            key=lambda e: (e["date"], e["start"]),
        )
        obligation_left = {task.id: task.estimated_minutes for task in plan.tasks}
        due = []
        dispositions: dict[str, int] = defaultdict(int)
        for entry in candidates:
            if entry["taskId"] not in tasks:
                continue
            minutes = min(entry["minutes"], max(0, obligation_left[entry["taskId"]]))
            if minutes <= 0:
                continue
            obligation_left[entry["taskId"]] -= minutes
            item = {**entry, "obligationMinutes": minutes}
            due.append(item)
            if entry.get("resolved"):
                dispositions[entry["resolved"]] += 1

        effort = defaultdict(int)
        for log in s.logs:
            if log.get("kind") == "planned" and log.get("planId") == plan.id and log.get("taskId") in tasks:
                effort[log["taskId"]] += max(0, int(log.get("duration") or 0))

        overdue = []
        covered = 0
        for entry in due:
            task = tasks[entry["taskId"]]
            applied = min(entry["obligationMinutes"], effort[entry["taskId"]])
            effort[entry["taskId"]] -= applied
            covered += applied
            remaining = entry["obligationMinutes"] - applied
            entry["coveredMinutes"] = applied
            entry["remainingMinutes"] = remaining
            if entry.get("resolved") or task.status in ("completed", "skipped") or remaining <= 0:
                continue
            overdue.append({**entry, "minutes": remaining, "taskTitle": _short(task.title),
                            "time": _clock(entry["start"])})
        return {"due": due, "overdue": overdue,
                "dueMinutes": sum(entry["obligationMinutes"] for entry in due),
                "coveredMinutes": covered, "dispositions": dict(dispositions)}

    def progress(self, sid: str) -> dict:
        with self._lock(sid):
            s = self._get(sid)
            local, today, _ = self._local(s)
            if s.plan:
                probe = UserSession.from_json(s.to_json(), s.revision)
                self._sync_ledger(probe)
                if probe.ledger != s.ledger:  # only write when time made a slot due/rescheduled
                    with self._txn(sid) as s:
                        self._sync_ledger(s)
            monday = today - timedelta(days=today.weekday())
            daily = [0.0] * 7
            free_week = linked_week = 0
            for log in s.logs:
                d = date.fromisoformat(log["localDate"])
                if monday <= d <= monday + timedelta(days=6):
                    daily[(d - monday).days] += log["duration"] / 60
                    if log["kind"] == "free":
                        free_week += log["duration"]
                    else:
                        linked_week += log["duration"]
            days = {date.fromisoformat(log["localDate"]) for log in s.logs if log["duration"] >= 1}
            streak, cursor = 0, today if today in days else today - timedelta(days=1)
            while cursor in days:
                streak, cursor = streak + 1, cursor - timedelta(days=1)
            coverage = self._adherence_snapshot(s)
            overdue = coverage["overdue"]
            due_entries = coverage["due"]
            due_minutes = coverage["dueMinutes"]
            covered_minutes = coverage["coveredMinutes"]
            week_overdue = [e for e in overdue if date.fromisoformat(e["date"]) >= monday]
            adherence = {
                "dueSessions": len(due_entries), "dueMinutes": due_minutes,
                "coveredMinutes": covered_minutes,
                "overdueSessions": len(overdue), "overdue": overdue[:10],
                "percent": round(100 * covered_minutes / due_minutes) if due_minutes else None,
                "dispositions": coverage["dispositions"],
                "note": "coverage is actual effort logged to current-plan tasks; scheduling changes and evidence completion do not add minutes.",
            }
            result = {
                "weeklyHours": round(sum(daily), 1), "streak": streak, "dailyHours": [round(h, 2) for h in daily],
                "sessions": [_log_ui(log, s) for log in s.logs],
                "nudge": self._nudge(s, week_overdue, overdue),
                "timezone": s.timezone, "today": today.isoformat(), "weekStart": monday.isoformat(),
                "adherence": adherence, "freeMinutesThisWeek": free_week, "linkedMinutesThisWeek": linked_week,
                "timer": self._timer_view(s),
            }
            if StudyCoach is not None:
                result["insights"] = self._study_insights(s, today, local.hour * 60 + local.minute, coverage)
            return result

    def _study_insights(self, s: UserSession, today: date, now_minute: int, coverage: dict) -> dict:
        """Project persisted backend state into StudyCoach without creating a second source of truth."""
        coach = StudyCoach()
        if s.plan:
            coach.sync_plan(s.plan.model_dump(mode="json"), require_confirmed=False)
            task_ids = {task.id for task in s.plan.tasks}
        else:
            task_ids = set()
        for item in reversed(s.logs):
            if (not s.plan or item.get("kind") != "planned" or item.get("planId") != s.plan.id
                    or item.get("taskId") not in task_ids):
                continue
            task_id = item["taskId"]
            record = coach.log_session(
                goal=item.get("goal") or "free study",
                minutes=int(item.get("duration") or 0),
                today=date.fromisoformat(item["localDate"]),
                task_id=task_id,
                notes=item.get("notes") or "",
                source="ui",
            )
            record.reflected = True
        result = coach.insights(today, now_minute)
        result["adherence"] = (round(100 * coverage["coveredMinutes"] / coverage["dueMinutes"])
                               if coverage["dueMinutes"] else None)
        result["due"] = len(coverage["due"])
        result["behind"] = len(coverage["overdue"])
        by_task: dict[str, list[dict]] = defaultdict(list)
        for entry in coverage["overdue"]:
            by_task[entry["taskId"]].append(entry)
        result["slipping"] = [
            {"taskId": task_id, "task": rows[0]["taskTitle"], "sessions": len(rows),
             "minutes": sum(row["minutes"] for row in rows)}
            for task_id, rows in sorted(by_task.items(), key=lambda item: (-len(item[1]), item[1][0]["date"]))
        ]
        return result | {"engine": "study-coach"}

    def _nudge(self, s: UserSession, week_overdue: list[dict], overdue: list[dict]) -> dict | None:
        if not s.plan:
            return None
        if overdue:
            n = len(week_overdue) or len(overdue)
            word = "session" if n == 1 else "sessions"
            when = "this week" if week_overdue else "from earlier"
            return {"text": f"you're {n} planned {word} behind {when}. want to move “{overdue[0]['taskTitle']}” to a later slot?",
                    "canDefer": True}
        if s.plan.performance < 0.6:
            return {"text": "your plan has been trimmed to a pace you can sustain. keep it steady.", "canDefer": False}
        return {"text": "you're on pace with your planned sessions. keep the streak going.", "canDefer": False}

    # -- overview ------------------------------------------------------------------------

    def state(self, sid: str) -> dict:
        s = self.session(sid)
        plan = s.plan
        search_status = (s.search or {}).get("status")
        can_analyze = s.analysis is not None and self._confirm_block(s) is None
        return {
            "revision": s.revision,
            "timezone": s.timezone,
            "availability": AVAILABILITY,
            "demoSchool": DEMO_SCHOOL,
            "form": s.form,
            "profile": {"version": s.profile_version, "skills": len((s.profile or {}).get("skills") or [])} if s.profile else None,
            "search": {"status": search_status, "matched": len(s.alumni),
                       "usableProfiles": evidence.pattern_summary(s.alumni)["usableProfiles"]} if s.search else None,
            "plan": {"planId": plan.id, "version": plan.version, "status": plan.status, "pathId": (s.plan_meta or {}).get("pathId")} if plan else None,
            "timer": self._timer_view(s),
            "gates": {
                "review": s.profile is not None,
                "alumni": s.search is not None,
                "path": can_analyze,
                "plan": plan is not None,
                "study": plan is not None,
            },
            "archivedPlans": [{k: a[k] for k in ("planId", "version", "trajectory", "archivedOn", "reason")} for a in s.archive],
        }


def _log_ui(log: dict | None, s: UserSession) -> dict | None:
    if log is None:
        return None
    d = date.fromisoformat(log["localDate"])
    plan_label = None
    if log.get("planId"):
        if s.plan and s.plan.id == log["planId"]:
            plan_label = "current plan"
        else:
            old = next((a for a in s.archive if a["planId"] == log["planId"]), None)
            plan_label = f"earlier plan · {old['trajectory']}" if old else "earlier plan"
    return {
        "id": log["id"], "date": d.strftime("%b %-d").lower(), "localDate": log["localDate"],
        "goal": log["goal"], "duration": log["duration"], "notes": log["notes"],
        "kind": log["kind"], "planId": log.get("planId"), "planVersion": log.get("planVersion"),
        "taskId": log.get("taskId"), "scheduledSessionId": log.get("scheduledSessionId"),
        "startedAt": log["startedAt"], "endedAt": log["endedAt"], "planLabel": plan_label,
    }


def _planner_error_fields(message: str) -> dict:
    m = message.lower()
    fields = {}
    if "artifact" in m or "deliverable" in m:
        fields["deliverable"] = "name a concrete artifact."
    if "check" in m:
        fields["checks"] = "use observable checks of at least 12 characters."
    if "concrete action" in m or "vague" in m:
        fields["deliverable"] = "start with something you'll build or write, not 'learn' or 'study'."
    return fields


def _friendly_planner_error(message: str) -> str:
    first = safe_text(message, 400).split(";")[0].strip()
    return f"the planner couldn't use those details: {first[:1].lower() + first[1:] if first else 'unknown reason'}."
