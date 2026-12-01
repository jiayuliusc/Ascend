"""Optional AI-written exercises via OpenRouter: realistic, skill-building tasks for a specific role.

Returns None (so the caller keeps its curated or rule-based steps) when there's no OPENROUTER_API_KEY, the call
fails, or the result doesn't pass the same validation curated steps must pass. `prefetch` runs many requests in
parallel so building a plan doesn't wait on them one by one.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

from . import openrouter

_CACHE: dict[tuple, tuple[str, list] | None] = {}

SYSTEM = (
    "You design study tasks for a college student with about 10 hours a week. Each task must genuinely build "
    "the skill the way people in the target role use it on the job, at the right step up from the student's "
    "current level. Make it a short progression: first learn the concept from one specific, well-known free "
    "resource you're sure exists (name it, no URLs), then apply it to make something real, then check the work "
    "against an answer key, a worked example or a person in the role. Each step fits one sitting of 20 to 60 "
    "minutes and ends with a file they could show someone. Step actions start with a concrete verb like read, "
    "watch, complete, build, write or send, never learn, study, practice or understand. " + openrouter.STYLE
)

_LEVELS = {0: "no experience", 1: "beginner", 2: "can do it with help", 3: "can do it alone", 4: "expert"}


def _key(subject: str, outcome: str, role: str, kind: str, current: int, required: int) -> tuple:
    return (subject.lower(), outcome.lower(), role.lower(), kind, current, required)


def _request(subject: str, outcome: str, role: str, kind: str, current: int, required: int):
    from .guidance import step, validate_guidance

    if kind == "project":
        ask = (f"Design the main piece of work for this milestone: {outcome}. It should combine the milestone's "
               f"skills into one realistic deliverable someone hiring for {role or 'the role'} would respect.")
    else:
        ask = (f"Skill: {subject}. Target role: {role or 'not given'}. Student level: "
               f"{_LEVELS.get(current, current)}; needed: {_LEVELS.get(required, required)}. "
               f"This is for the milestone: {outcome}.")
    user = (
        ask + "\n\nReturn {\"title\": short task title, \"steps\": [3 steps, each {\"key\": short-slug, "
        "\"action\": one line under 15 words, \"minutes\": 20-60, "
        "\"instructions\": [2 sentences, each under 25 words], "
        "\"deliverable\": a filename, \"checks\": [2 things someone could look at to confirm it's done]}]}"
    )
    data = openrouter.chat_json(SYSTEM, user)
    try:
        steps = [
            step(
                (str(s.get("key") or "") or f"ai-{i}")[:30],
                openrouter.tidy(s["action"], title=True)[:120],
                max(15, min(60, int(s["minutes"]))),
                [openrouter.tidy(x)[:220] for x in s["instructions"]][:4],
                openrouter.tidy(s["deliverable"], title=True)[:80],
                [openrouter.tidy(x)[:160] for x in s["checks"]][:3],
            )
            for i, s in enumerate(((data or {}).get("steps") or [])[:4])
        ]
        if len({s.key for s in steps}) != len(steps):
            steps = [s.model_copy(update={"key": f"ai-{i}"}) for i, s in enumerate(steps)]
        validate_guidance(steps)
        title = openrouter.tidy((data or {}).get("title") or steps[0].action, title=True)[:100]
        return (title, steps)
    except Exception:  # noqa: BLE001  (bad or missing output means "use the curated steps")
        return None


def ai_steps(subject: str, outcome: str, role: str = "", kind: str = "skill", current: int = 0,
             required: int = 2):
    """(title, [LearningStep]) written by the model, or None."""
    if not openrouter.enabled() or not (subject or outcome):
        return None
    key = _key(subject or "", outcome, role, kind, current, required)
    if key not in _CACHE:
        _CACHE[key] = _request(subject or "", outcome, role, kind, current, required)
    return _CACHE[key]


def _parse_task(item: dict):
    from .guidance import step, validate_guidance

    try:
        steps = [
            step(
                (str(s.get("key") or "") or f"ai-{i}")[:30],
                openrouter.tidy(s["action"], title=True)[:120],
                max(15, min(60, int(s["minutes"]))),
                [openrouter.tidy(x)[:220] for x in s["instructions"]][:4],
                openrouter.tidy(s["deliverable"], title=True)[:80],
                [openrouter.tidy(x)[:160] for x in s["checks"]][:3],
            )
            for i, s in enumerate((item.get("steps") or [])[:4])
        ]
        if len({s.key for s in steps}) != len(steps):
            steps = [s.model_copy(update={"key": f"ai-{i}"}) for i, s in enumerate(steps)]
        validate_guidance(steps)
        title = openrouter.tidy(item.get("title") or steps[0].action, title=True)[:100]
        return (title[:1].upper() + title[1:], steps)
    except Exception:  # noqa: BLE001
        return None


def _milestone_batch(outcome: str, role: str, items: list[dict]) -> None:
    """Write every task for one milestone in a single call, so they build on each other and never overlap."""
    wanted = []
    for r in items:
        if r.get("kind") == "project":
            wanted.append({"for": "project", "what": "the milestone's main piece of work, tying the skills together"})
        else:
            wanted.append({"for": r["subject"], "student_level": _LEVELS.get(r.get("current", 0)),
                           "needed_level": _LEVELS.get(r.get("required", 2))})
    user = (
        f"Target role: {role or 'not given'}. Milestone: {outcome}.\n"
        f"Write one task for each entry below. The tasks run in this order, so later ones should build on "
        f"earlier ones, and no two tasks may teach the same thing or use the same exercise.\n"
        + json.dumps(wanted)
        + "\n\nReturn {\"tasks\": [{\"for\": same value as given, \"title\": short sentence-case title, "
        "\"steps\": [2 or 3 steps, each {\"key\": short-slug, \"action\": one line under 15 words, "
        "\"minutes\": 20-60, \"instructions\": [2 sentences, each under 25 words], "
        "\"deliverable\": a filename, \"checks\": [2 things someone could look at to confirm it's done]}]}]}"
    )
    data = openrouter.chat_json(SYSTEM, user)
    by_for = {str(t.get("for") or "").lower(): t for t in (data or {}).get("tasks") or [] if isinstance(t, dict)}
    for r in items:
        name = "project" if r.get("kind") == "project" else r["subject"].lower()
        parsed = _parse_task(by_for[name]) if name in by_for else None
        # A miss is cached as None on purpose: those tasks use the curated library rather than separate AI
        # calls that can't see the milestone's other tasks (that's how near-duplicate tasks crept in).
        _CACHE[_key(r.get("subject") or "", r["outcome"], r.get("role", ""), r.get("kind", "skill"),
                    r.get("current", 0), r.get("required", 2))] = parsed


def prefetch(requests: list[dict], workers: int = 8) -> None:
    """Warm the cache: one call per milestone (all of its tasks together), milestones in parallel. Anything a
    batch didn't cover falls back to its own single-task request later."""
    if not openrouter.enabled():
        return
    todo = [r for r in requests if _key(r.get("subject") or "", r["outcome"], r.get("role", ""),
                                        r.get("kind", "skill"), r.get("current", 0),
                                        r.get("required", 2)) not in _CACHE]
    groups: dict[tuple[str, str], list[dict]] = {}
    for r in todo:
        groups.setdefault((r["outcome"], r.get("role", "")), []).append(r)
    if not groups:
        return
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(lambda g: _milestone_batch(g[0][0], g[0][1], g[1]), groups.items()))
