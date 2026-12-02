"""End-to-end over HTTP, offline: résumé review -> alumni -> routes -> plan -> study -> evidence -> unlock -> restart."""

import itertools
import os
import socket
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

import server
from bridge import Bridge

H = {"X-Session-Id": "test-session"}
SWE = {"major": "Computer Science", "graduationYear": "2026", "targetRole": "Software Engineer", "company": "Google",
       "timezone": "America/Los_Angeles"}
FIN = {"major": "Business Administration", "graduationYear": "2026", "targetRole": "Investment Banking Analyst",
       "company": "Goldman Sachs", "timezone": "America/New_York"}
RESUME = (
    "EXPERIENCE\nSoftware Engineer Intern, Snap Inc., Jun 2025 - Sep 2025\n"
    "- Built Java services handling 2M requests/day\n\nSKILLS\nPython, Java, SQL\n"
).encode()
FIN_RESUME = (
    "EXPERIENCE\nFinance Intern, Acme Bank, Jun 2025 - Aug 2025\n- Built a DCF model in Excel for 3 deals\n\n"
    "SKILLS\nExcel, Accounting\n"
).encode()
EVIDENCE = "Wrote work_sample_brief.txt and requirement_mapping.txt; all checks pass (repo link in notes)."


class Clock:
    """Mutable UTC clock. 2026-11-30 17:00Z is Monday 09:00 in Los Angeles."""

    def __init__(self, at=datetime(2026, 11, 30, 17, 0, tzinfo=UTC)):
        self.at = at

    def __call__(self):
        return self.at

    def advance(self, **kw):
        self.at += timedelta(**kw)


_ids = (f"req-{i:06d}-{uuid.uuid4().hex[:6]}" for i in itertools.count())


def rid() -> str:
    return next(_ids)


@pytest.fixture()
def clock():
    return Clock()


@pytest.fixture()
def app(monkeypatch, tmp_db, clock):
    bridges = []

    def make():
        if bridges:
            bridges[-1].close()
        b = Bridge(store_path=tmp_db, now=clock)
        bridges.append(b)
        monkeypatch.setattr(server, "bridge", b)
        return TestClient(server.app)

    make.bridges = bridges
    yield make
    if bridges:
        bridges[-1].close()


def start(client, form=SWE, resume=RESUME, headers=H):
    files = {"resume": ("resume.txt", resume, "text/plain")} if resume else None
    r = client.post("/api/start", data=form, files=files, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def build_plan(client, form=SWE, resume=RESUME, headers=H):
    start(client, form, resume, headers)
    t = client.get("/api/trajectories", headers=headers).json()
    r = client.post("/api/plan", json={"pathId": t["trajectories"][0]["id"]}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def task_by(plan, pred):
    return next(t for t in plan["tasks"] if pred(t))


def log(client, plan, task, start_at, minutes, headers=H, request_id=None, scheduled=None, **extra):
    body = {"clientRequestId": request_id or rid(), "kind": "planned", "planId": plan["planId"],
            "planVersion": plan["version"], "taskId": task["id"],
            "startedAt": start_at.isoformat(), "endedAt": (start_at + timedelta(minutes=minutes)).isoformat(),
            "notes": "worked on it", **extra}
    if scheduled:
        body["scheduledSessionId"] = scheduled
    return client.post("/api/sessions", json=body, headers=headers)


# ----------------------------------------------------------------------------- hermetic


def test_environment_is_forced_offline():
    assert os.environ["PATHWISE_LINKEDIN_MODE"] == "mock"
    assert os.environ["ONET_API_KEY"] == "" and os.environ["PYTHON_DOTENV_DISABLED"] == "1"
    with pytest.raises(AssertionError, match="unexpected external network call"):
        socket.create_connection(("example.com", 443))


def test_health_reports_flags_without_probing(app):
    c = app()
    h = c.get("/api/health").json()
    assert h["ok"] and h["linkedin_mode"] == "mock" and h["onet"] is False
    assert h["socialfetch_configured"] is False and h["persistence"] is True and h["live"] is False


# ----------------------------------------------------------------------------- search states


def test_start_returns_review_and_retains_diagnostics(app):
    c = app()
    body = start(c)
    assert body["status"] == "ready" and body["source"] == "mock"
    assert body["stats"]["matched"] == 2 and body["stats"]["usableProfiles"] == 2
    assert {s["name"] for s in body["profile"]["skills"]} >= {"Python", "Java", "SQL"}
    assert body["profile"]["school"] == "University of Southern California"
    assert all(" " not in a["firstName"] for a in body["alumni"])
    again = c.get("/api/alumni", headers=H).json()
    assert again["stats"] == body["stats"] and again["status"] == "ready" and again["warnings"] == body["warnings"]
    assert again["profileWarnings"] == body["profileWarnings"]
    # Timeline keeps research/teaching roles and marks the target.
    maya = next(a for a in again["alumni"] if a["firstName"] == "Maya")
    assert any(s["category"] == "research" for s in maya["timeline"]) and sum(s["isTarget"] for s in maya["timeline"]) == 1


def test_empty_results_keep_warnings_and_return_insufficient_routes(app):
    c = app()
    body = start(c, {**SWE, "company": "Netflix"})
    assert body["status"] == "empty" and body["alumni"] == [] and body["warnings"]
    assert body["canAnalyze"] is False and body["analysisReason"]
    assert c.get("/api/alumni", headers=H).json()["warnings"] == body["warnings"]
    r = c.get("/api/trajectories", headers=H)
    assert r.status_code == 200
    assert r.json()["status"] == "insufficient_data" and r.json()["trajectories"] == []
    r = c.post("/api/plan", json={"pathId": "path-1"}, headers=H)
    assert r.status_code == 409 and r.json()["error"]["code"] == "insufficient_evidence"
    assert c.get("/api/state", headers=H).json()["gates"]["path"] is False


def test_single_alumnus_is_insufficient_and_cannot_confirm(app):
    c = app()
    body = start(c, {**SWE, "company": "Stripe"})
    assert body["status"] == "insufficient_data" and body["stats"]["matched"] == 1
    t = c.get("/api/trajectories", headers=H).json()
    assert t["confirmable"] is False and t["blockReason"]
    assert t["evidence"]["timing"]["median"] is None and t["evidence"]["usableProfiles"] == 1
    assert t["trajectories"] == []
    r = c.post("/api/plan", json={"pathId": "path-1"}, headers=H)
    assert r.status_code == 409 and r.json()["error"]["code"] == "insufficient_evidence"


def test_zero_alumni_with_usable_occupational_benchmark_still_has_routes(app, monkeypatch):
    import bridge as bridge_mod

    benchmark = {
        "role": "Software Engineer",
        "title": "Software Engineer",
        "provider": "O*NET Web Services v2",
        "source": "synthetic O*NET fixture",
        "core_skills": [
            {"name": "Python", "importance": 90, "required_level": 3},
            {"name": "Distributed Systems", "importance": 75, "required_level": 2},
        ],
    }
    monkeypatch.setattr(bridge_mod, "get_benchmark", lambda role, alumni: (benchmark, []))
    c = app()
    body = start(c, {**SWE, "company": "Netflix"})
    assert body["status"] == "empty" and body["canAnalyze"] is True
    assert body["analysisReason"] is None
    assert c.get("/api/state", headers=H).json()["gates"]["path"] is True
    routes = c.get("/api/trajectories", headers=H).json()
    assert routes["status"] == "ready" and routes["trajectories"]
    assert all(route["evidenceBasis"] == "role_benchmark" for route in routes["trajectories"])
    routes = c.get("/api/trajectories", headers=H).json()
    assert routes["status"] == "ready" and routes["confirmable"]
    assert routes["trajectories"] and routes["evidence"]["totalProfiles"] == 0
    assert all(row["evidenceBasis"] == "role_benchmark" for row in routes["trajectories"])


def test_partial_results_are_not_hidden(app, monkeypatch):
    import bridge as bridge_mod

    real = bridge_mod.search_alumni

    def partial(role, company):
        result = real(role, company)
        result["stats"]["excluded"]["profile_fetch_error"] = 1
        result["warnings"].append("Skipped one profile: [500 server_error] boom | /v2/linkedin/profiles params={'handle': 'x'} (requestId=abc)")
        return result

    c = app()
    monkeypatch.setattr(server.bridge, "_search", partial)
    body = start(c)
    assert body["status"] == "partial" and len(body["alumni"]) == 2
    assert body["errors"] == [{"code": "profile_fetch_error", "count": 1, "message": "profile fetch error"}]
    assert any("Skipped one profile" in w and "params=" not in w and "requestId" not in w for w in body["warnings"])
    assert c.get("/api/trajectories", headers=H).status_code == 200


@pytest.mark.parametrize("exc_factory,status,code", [
    (lambda: __import__("pathwise_linkedin.client", fromlist=["x"]).SocialFetchError(401, "unauthorized", "bad key"), 502, "provider_auth_failed"),
    (lambda: __import__("pathwise_linkedin.client", fromlist=["x"]).SocialFetchError(402, "insufficient_credits", "pay"), 402, "provider_budget_exhausted"),
    (lambda: __import__("pathwise_linkedin.client", fromlist=["x"]).BudgetExceeded("over budget"), 402, "provider_budget_exhausted"),
    (lambda: RuntimeError("SOCIALFETCH_API_KEY is not set."), 503, "provider_not_configured"),
    (lambda: __import__("pathwise_linkedin.client", fromlist=["x"]).SocialFetchError(0, "network_error", "down"), 503, "provider_unavailable"),
])
def test_provider_failures_are_intentional_non_500(app, monkeypatch, exc_factory, status, code):
    import bridge as bridge_mod

    def raising_find(*a, **k):
        raise exc_factory()

    monkeypatch.setattr(bridge_mod, "find_usc_alumni", raising_find)
    c = app()
    r = c.post("/api/start", data=SWE, headers=H)
    assert r.status_code == status, r.text
    assert r.json()["error"]["code"] == code and isinstance(r.json()["detail"], str)
    assert c.get("/api/state", headers=H).json()["profile"] is None  # nothing half-saved


def test_live_mode_without_key_is_503_not_500(app, monkeypatch):
    monkeypatch.setenv("PATHWISE_LINKEDIN_MODE", "live")
    c = app()
    r = c.post("/api/start", data=SWE, headers=H)
    assert r.status_code == 503 and r.json()["error"]["code"] == "provider_not_configured"


def test_validation_errors(app):
    c = app()
    r = c.post("/api/start", data={**SWE, "company": ""}, headers=H)
    assert r.status_code == 422 and "company" in r.json()["detail"]
    r = c.post("/api/start", data={**SWE, "school": "UCLA"}, headers=H)
    assert r.json()["error"]["code"] == "unsupported_school"
    r = c.post("/api/start", data={**SWE, "timezone": "Mars/Base"}, headers=H)
    assert r.json()["error"]["code"] == "invalid_timezone"
    assert c.get("/api/trajectories", headers={"X-Session-Id": "fresh"}).status_code == 409
    assert c.get("/api/plan", headers={"X-Session-Id": "fresh"}).status_code == 404
    assert c.get("/api/progress").status_code == 400


# ----------------------------------------------------------------------------- evidence


def test_skill_assessments_are_disjoint_with_evidence(app):
    c = app()
    start(c)
    t = c.get("/api/trajectories", headers=H).json()
    first = t["trajectories"][0]
    names = [a["skill"] for a in first["skillAssessments"]]
    assert len(names) == len(set(names))
    groups = first["skills"]
    flat = [s for k in ("have", "almost", "missing", "unknown") for s in groups[k]]
    assert len(flat) == len(set(flat)) == len(names)
    java = next(a for a in first["skillAssessments"] if a["skill"] == "java")
    assert java["evidence"] and java["evidence"][0]["source"] == "resume"
    meta = t["evidence"]
    assert meta["benchmarkProvider"] == "alumni_observed" and meta["usableProfiles"] == 2 and meta["totalProfiles"] == 2
    assert meta["timing"]["median"] == pytest.approx(1.3) and meta["timing"]["n"] == 2  # (0.2 + 2.4) / 2
    assert "not a probability" in meta["confidenceNote"]


def test_median_policy():
    from evidence import timing

    assert timing([2.4, 0.2])["median"] == pytest.approx(1.3)
    assert timing([1, 2, 3])["median"] == 2
    assert timing([5])["median"] is None
    assert timing([-1, float("nan"), float("inf"), "3", None, True, 4])["median"] is None
    r = timing([-1, 2, 4, float("nan")])
    assert r["median"] == 3 and r["n"] == 2 and r["excluded"] == 2


def test_search_filtered_candidates_are_not_career_histories():
    from evidence import alumni_benchmark, pattern_summary, usable_profile

    full = {"data_quality": {"enriched_with_full_profile": True}, "target_role": {"start": "2021-01"},
            "trajectory_summary": {"usc_graduation": "2019-05", "years_from_graduation_to_target": 1.5}, "skills": ["Go"]}
    thin = {"data_quality": {"enriched_with_full_profile": False}, "target_role": {"start": "2021-01"},
            "trajectory_summary": {"usc_graduation": "2019-05", "years_from_graduation_to_target": 9}, "skills": ["Go"]}
    assert usable_profile(full) and not usable_profile(thin)
    summary = pattern_summary([full, thin])
    assert summary["totalProfiles"] == 2 and summary["usableProfiles"] == 1 and summary["timing"]["median"] is None
    assert alumni_benchmark("x", [full, thin]) is None


def test_onet_benchmark_keeps_traceable_alumni_and_technology_signals():
    import bridge

    occupational = {
        "provider": "O*NET Web Services v2",
        "source": "O*NET",
        "core_skills": [
            {"name": "Critical Thinking", "importance": 80, "required_level": 3},
            {"name": "Python", "importance": 70, "required_level": 3},
        ],
        "technology_skills": [{"name": "PyTorch", "percentage": 22, "in_demand": True}],
        "unavailable_fields": [],
    }
    observed = {
        "source": "2 matched alumni profiles",
        "profiles": 2,
        "core_skills": [
            {"name": "Python", "importance": 100, "required_level": 3, "support": 2},
            {"name": "FastAPI", "importance": 50, "required_level": 2, "support": 1},
        ],
    }
    merged = bridge._merge_role_signals(occupational, observed)
    skills = {skill["name"]: skill for skill in merged["core_skills"]}
    assert merged["provider"] == "O*NET Web Services v2"
    assert merged["components"] == ["O*NET Web Services v2", "alumni_observed"]
    assert skills["Python"]["source"] == "alumni_observed"  # exact duplicate is not double counted
    assert skills["Critical Thinking"]["source"] == "O*NET Web Services v2"
    assert skills["PyTorch"]["source"] == "O*NET in-demand technology"
    assert skills["PyTorch"]["required_level"] == 1  # prevalence is not treated as proficiency
    assert skills["PyTorch"]["prevalence"] == 22 and skills["PyTorch"].get("support") is None


def test_route_reason_names_the_students_actual_evidence_and_gaps():
    import bridge

    reason = bridge._specific_route_reason(
        {"type": "skill_bridge", "roles": ["Intern", "Software Developer"]},
        {"strengths": ["Python (demonstrated)"], "gaps": [{"skill": "System Design"}]},
    )
    assert "Python" in reason and "System Design" in reason


# ----------------------------------------------------------------------------- profile review


def test_profile_corrections_validate_and_invalidate(app):
    c = app()
    start(c, resume=None)
    review = c.get("/api/profile", headers=H).json()
    assert review["skills"] == [] and any("no skills" in w for w in review["warnings"])
    c.get("/api/trajectories", headers=H)
    bad = c.post("/api/profile/corrections", json={"profileVersion": review["version"], "addSkills": [{"name": "Go", "level": 4}]}, headers=H)
    assert bad.status_code == 422  # browser can't send levels/mastery
    stale = c.post("/api/profile/corrections", json={"profileVersion": 99, "addSkills": [{"name": "Go"}]}, headers=H)
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "stale_profile"
    r = c.post("/api/profile/corrections", json={
        "profileVersion": review["version"], "addSkills": [{"name": "Go", "detail": "class project"}],
        "roles": [{"title": "Software Engineer Intern", "company": "Snap Inc.", "start": "2025-06", "end": "2025-09"}],
    }, headers=H)
    assert r.status_code == 200, r.text
    new = r.json()
    assert new["version"] == review["version"] + 1
    go = next(s for s in new["skills"] if s["name"] == "Go")
    assert go["level"] == 1 and go["tier"] == "mentioned" and go["sources"] == ["user"]
    assert new["roles"][0]["provenance"] == ["user_correction"] and new["corrections"][-1]["provenance"] == "user"
    bad_dates = c.post("/api/profile/corrections", json={"profileVersion": new["version"],
                       "roles": [{"title": "X", "start": "2025-09", "end": "2025-06"}]}, headers=H)
    assert bad_dates.status_code == 422
    t = c.get("/api/trajectories", headers=H).json()
    assert t["profileVersion"] == new["version"]
    go_a = next(a for a in t["trajectories"][0]["skillAssessments"] if a["skill"] == "go")
    assert go_a["status"] == "almost" and go_a["evidence"][0]["source"] == "user"


def test_resume_technical_label_and_current_profile_warnings_survive_navigation_and_restart(app):
    resume = """MORGAN VALE — SYNTHETIC QA PROFILE
EDUCATION
University of Southern California
B.S. Computer Science, expected May 2028
EXPERIENCE
Software Engineer Intern at Orbit Learning Lab
Jun 2026 - Aug 2026
- Built Python validation tools that reduced invalid records by 42% across 1200 synthetic rows.
- Wrote SQL queries and Java integration tests for 8 practice services.
PROJECTS
Campus Route Planner — Built a Python and SQL prototype with unit tests and a written design review.
SKILLS AND INTERESTS
Technical: Python, Java, SQL, Git, Linux
Tools: Docker, Kubernetes
Interests: Hiking, Chess
""".encode()
    c = app()
    body = start(c, resume=resume)
    assert [skill["name"] for skill in body["profile"]["skills"]] == [
        "Python", "Java", "SQL", "Git", "Linux", "Docker", "Kubernetes"
    ]
    assert "Technical: Python" not in {skill["name"] for skill in body["profile"]["skills"]}

    c = app()
    body = start(c, FIN, resume=None)
    retrieval_warnings = list(body["warnings"])
    assert any("no skills" in warning for warning in body["profileWarnings"])
    assert not any("no skills" in warning for warning in retrieval_warnings)
    review = body["profile"]
    changed = c.post("/api/profile/corrections", json={
        "profileVersion": review["version"],
        "addSkills": [{"name": "Excel"}, {"name": "Accounting"}],
    }, headers=H)
    assert changed.status_code == 200
    alumni = c.get("/api/alumni", headers=H).json()
    assert alumni["warnings"] == retrieval_warnings
    assert not any("no skills" in warning for warning in alumni["profileWarnings"])
    assert {skill["name"] for skill in c.get("/api/profile", headers=H).json()["skills"]} == {"Excel", "Accounting"}
    c = app()
    assert not any("no skills" in warning for warning in c.get("/api/alumni", headers=H).json()["profileWarnings"])
    review = c.get("/api/profile", headers=H).json()
    c.post("/api/profile/corrections", json={
        "profileVersion": review["version"], "removeSkills": ["Excel", "Accounting"]
    }, headers=H)
    alumni = c.get("/api/alumni", headers=H).json()
    assert alumni["warnings"] == retrieval_warnings
    assert any("no skills" in warning for warning in alumni["profileWarnings"])


def test_correction_discards_unworked_draft_but_keeps_worked_plan(app, clock):
    c = app()
    plan = build_plan(c)
    v = c.get("/api/profile", headers=H).json()["version"]
    c.post("/api/profile/corrections", json={"profileVersion": v, "addSkills": [{"name": "Go"}]}, headers=H)
    assert c.get("/api/plan", headers=H).status_code == 404  # draft with no work invalidated
    plan = c.post("/api/plan", json={"pathId": c.get("/api/trajectories", headers=H).json()["trajectories"][0]["id"]}, headers=H).json()
    task = task_by(plan, lambda t: t["canStart"])
    assert log(c, plan, task, clock() - timedelta(minutes=30), 20).status_code == 200
    v = c.get("/api/profile", headers=H).json()["version"]
    c.post("/api/profile/corrections", json={"profileVersion": v, "removeSkills": ["Go"]}, headers=H)
    kept = c.get("/api/plan", headers=H).json()
    assert kept["planId"] == plan["planId"] and kept["stale"] and kept["staleReason"]


# ----------------------------------------------------------------------------- plan projection


def test_plan_projects_guidance_questions_and_timezone(app):
    c = app()
    plan = build_plan(c)
    assert plan["status"] == "confirmed" and plan["confirmable"] is False
    assert plan["questions"] == []
    assert plan["timezone"] == "America/Los_Angeles" and plan["today"] == "2026-11-30"
    task = task_by(plan, lambda t: t["canStart"])
    assert task["steps"] and task["steps"][0]["instructions"] and task["steps"][0]["checks"] and task["successCriteria"]
    g = plan["dailyGoals"][0]
    assert g["scheduledSessionId"] and g["instructions"] and g["deliverable"] and g["checks"] and g["date"] == "2026-11-30"
    assert all(t["state"] != "needs_details" and t["needsDetails"] is None for t in plan["tasks"])
    by_week = {}
    for session in plan["sessions"]:
        day = date.fromisoformat(session["date"])
        week = day - timedelta(days=day.weekday())
        by_week.setdefault(week, set()).update(session["activeSkills"])
    assert by_week and all(len(skills) <= 3 for skills in by_week.values())
    assert app.bridges[-1].session(H["X-Session-Id"]).plan.constraints.max_active_skills_per_week == 3


def test_future_graduation_becomes_the_goal_planner_deadline(app):
    c = app()
    plan = build_plan(c, {**SWE, "graduationYear": "2027"})
    stored = app.bridges[-1].session(H["X-Session-Id"])
    assert plan["planId"] == stored.plan.id
    assert stored.plan.constraints.target_deadline.isoformat() == "2027-05-15"


def test_snapshot_v1_migration_invalidates_only_derived_pathfinder_state():
    from store import migrate

    saved = {
        "analysis": {"readiness_score": 70}, "plan_options": {"recommended_id": "path-1"},
        "benchmark": {"provider": "old"}, "benchmark_warnings": ["old"],
        "analysis_profile_version": 1, "planner": {"plan": {"id": "keep-me"}},
        "logs": [{"minutes": 30}],
    }
    migrated = migrate(saved, 1)
    assert migrated["analysis"] is None and migrated["plan_options"] is None and migrated["benchmark"] is None
    assert migrated["planner"]["plan"]["id"] == "keep-me" and migrated["logs"] == [{"minutes": 30}]


def test_curated_guidance_removes_detail_gate(app, clock):
    c = app()
    plan = build_plan(c)
    task = task_by(plan, lambda t: t["canStart"])
    assert task["steps"] and task["guidanceSource"] in {"curated", "ai"}
    r = c.post(f"/api/plan/tasks/{task['id']}/details", json={
        "planId": plan["planId"], "planVersion": plan["version"], "deliverable": "a small AWS Lambda that resizes images",
        "tools": "Python, AWS Lambda, S3", "checks": ["The function resizes a sample image to 200px wide.",
                                                      "A README explains how to deploy it."]}, headers=H)
    assert r.status_code == 200, r.text
    refined = task_by(r.json(), lambda t: t["id"] == task["id"])
    assert refined["guidanceSource"] == "user"
    assert refined["steps"][0]["deliverable"].startswith("a small AWS Lambda")


# ----------------------------------------------------------------------------- study + completion


def test_thirty_plus_thirty_then_evidence_completion_is_idempotent(app, clock):
    c = app()
    plan = build_plan(c, FIN, FIN_RESUME)
    sql = task_by(plan, lambda t: t["canStart"] and t["estimatedMinutes"] == 60)
    clock.at = datetime(2026, 11, 30, 23, 0, tzinfo=UTC)  # 18:00 New York
    r1 = log(c, plan, sql, clock() - timedelta(minutes=35), 30)
    assert r1.status_code == 200, r1.text
    plan = r1.json()["plan"]
    t1 = task_by(plan, lambda t: t["id"] == sql["id"])
    assert (t1["actualMinutes"], t1["creditedMinutes"], t1["state"]) == (30, 30, "in_progress")
    clock.advance(minutes=40)
    r2 = log(c, plan, t1, clock() - timedelta(minutes=31), 30)
    assert r2.status_code == 200, r2.text  # second 30 on a 60-minute task is accepted
    plan = r2.json()["plan"]
    t2 = task_by(plan, lambda t: t["id"] == sql["id"])
    assert t2["actualMinutes"] == 60 and t2["status"] == "partial" and t2["effortComplete"] and t2["state"] == "effort_logged"
    assert any("submit evidence" in w for w in r2.json()["warnings"])
    short = c.post(f"/api/plan/tasks/{sql['id']}/complete", json={
        "clientRequestId": rid(), "planId": plan["planId"], "planVersion": plan["version"], "evidence": "done"}, headers=H)
    assert short.status_code == 422 and short.json()["error"]["code"] == "evidence_required"
    req = rid()
    body = {"clientRequestId": req, "planId": plan["planId"], "planVersion": plan["version"], "evidence": EVIDENCE}
    done = c.post(f"/api/plan/tasks/{sql['id']}/complete", json=body, headers=H)
    assert done.status_code == 200, done.text
    out = done.json()
    after = out["plan"]
    t3 = task_by(after, lambda t: t["id"] == sql["id"])
    assert t3["status"] == "completed" and t3["actualMinutes"] == 60 and t3["evidence"] == EVIDENCE
    # Retry is idempotent and keeps the same feedback identity.
    again = c.post(f"/api/plan/tasks/{sql['id']}/complete", json=body, headers=H)
    assert again.status_code == 200 and again.json()["replayed"] and again.json()["feedbackId"] == out["feedbackId"]
    assert again.json()["plan"]["version"] == after["version"]
    # Every view agrees.
    assert c.get("/api/plan", headers=H).json()["version"] == after["version"]
    prog = c.get("/api/progress", headers=H).json()
    assert len(prog["sessions"]) == 2 and prog["weeklyHours"] == 1.0 and prog["streak"] == 1


def test_completion_requires_prerequisites_and_valid_refs(app, clock):
    c = app()
    plan = build_plan(c, FIN, FIN_RESUME)
    gated = next((t for t in plan["tasks"] if t["state"] == "needs_details" and t["prerequisites"]), None)
    if gated:
        refined = c.post(f"/api/plan/tasks/{gated['id']}/details", json={
            "planId": plan["planId"], "planVersion": plan["version"],
            "deliverable": "a reviewed work sample demonstrating the milestone",
            "tools": "Python and a text editor",
            "checks": ["The work sample runs against the provided fixture.",
                       "A reviewer checklist records the expected result."],
        }, headers=H)
        assert refined.status_code == 200, refined.text
        plan = refined.json()
        blocked = task_by(plan, lambda t: t["id"] == gated["id"])
    else:
        blocked = task_by(plan, lambda t: t["state"] == "blocked")
    r = c.post(f"/api/plan/tasks/{blocked['id']}/complete", json={
        "clientRequestId": rid(), "planId": plan["planId"], "planVersion": plan["version"], "evidence": EVIDENCE}, headers=H)
    assert r.status_code == 409 and r.json()["error"]["code"] == "prerequisites_incomplete"
    ready = task_by(plan, lambda t: t["canStart"])
    stale = c.post(f"/api/plan/tasks/{ready['id']}/complete", json={
        "clientRequestId": rid(), "planId": plan["planId"], "planVersion": plan["version"] + 5, "evidence": EVIDENCE}, headers=H)
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "stale_plan"
    wrong = c.post("/api/plan/tasks/nope/complete", json={
        "clientRequestId": rid(), "planId": plan["planId"], "planVersion": plan["version"], "evidence": EVIDENCE}, headers=H)
    assert wrong.status_code == 404


def test_log_reference_validation_and_atomic_rejection(app, clock):
    c = app()
    plan = build_plan(c)
    scheduled_task_ids = list(dict.fromkeys(session["taskId"] for session in plan["sessions"]))
    assert len(scheduled_task_ids) >= 2
    task = task_by(plan, lambda t: t["id"] == scheduled_task_ids[0])
    other = task_by(plan, lambda t: t["id"] == scheduled_task_ids[1])
    ago = clock() - timedelta(minutes=40)
    other_slot = next(g["scheduledSessionId"] for g in plan["sessions"] if g["taskId"] == other["id"])
    cases = [
        ({"planVersion": plan["version"] + 1}, 409, "stale_plan"),
        ({"planId": "gp_other"}, 409, "plan_replaced"),
        ({"taskId": "missing"}, 404, "unknown_task"),
        ({"scheduledSessionId": "missing"}, 404, "unknown_scheduled_session"),
        ({"scheduledSessionId": other_slot}, 422, "invalid_reference"),
    ]
    gated = next((t for t in plan["tasks"] if t["state"] == "needs_details"), None)
    if gated:
        cases.append(({"taskId": gated["id"]}, 409, "task_needs_details"))
    for override, status, code in cases:
        r = log(c, plan, task, ago, 20, **override)
        assert r.status_code == status and r.json()["error"]["code"] == code, (override, r.text)
    end_before = c.post("/api/sessions", json={"clientRequestId": rid(), "kind": "free", "startedAt": ago.isoformat(),
                                               "endedAt": (ago - timedelta(minutes=5)).isoformat()}, headers=H)
    assert end_before.status_code == 422 and end_before.json()["error"]["code"] == "end_before_start"
    zero = c.post("/api/sessions", json={"clientRequestId": rid(), "kind": "free", "startedAt": ago.isoformat(),
                                         "endedAt": (ago + timedelta(seconds=40)).isoformat()}, headers=H)
    assert zero.json()["error"]["code"] == "no_work"
    future = c.post("/api/sessions", json={"clientRequestId": rid(), "kind": "free", "startedAt": clock().isoformat(),
                                           "endedAt": (clock() + timedelta(hours=1)).isoformat()}, headers=H)
    assert future.json()["error"]["code"] == "end_in_future"
    missing_id = c.post("/api/sessions", json={"kind": "free", "startedAt": ago.isoformat(),
                                               "endedAt": clock().isoformat()}, headers=H)
    assert missing_id.status_code == 422
    prog = c.get("/api/progress", headers=H).json()
    assert prog["sessions"] == [] and prog["streak"] == 0  # nothing recorded by any rejection
    assert c.get("/api/plan", headers=H).json()["version"] == plan["version"]


def test_planner_rejection_rolls_back_the_log(app, clock, monkeypatch):
    c = app()
    plan = build_plan(c)
    task = task_by(plan, lambda t: t["canStart"])
    from goal_planning.service import PlanningService

    real = PlanningService.op_process_feedback
    monkeypatch.setattr(PlanningService, "op_process_feedback", lambda self, feedback: (_ for _ in ()).throw(ValueError("nope")))
    r = log(c, plan, task, clock() - timedelta(minutes=40), 20)
    assert r.status_code == 409 and r.json()["error"]["code"] == "feedback_rejected"
    monkeypatch.setattr(PlanningService, "op_process_feedback", real)
    assert c.get("/api/progress", headers=H).json()["sessions"] == []


def test_duplicate_and_conflicting_request_ids(app, clock):
    c = app()
    plan = build_plan(c)
    task = task_by(plan, lambda t: t["canStart"])
    req = rid()
    at = clock() - timedelta(minutes=40)
    first = log(c, plan, task, at, 20, request_id=req)
    assert first.status_code == 200
    dup = log(c, plan, task, at, 20, request_id=req)
    assert dup.status_code == 200 and dup.json()["replayed"] and dup.json()["session"]["id"] == first.json()["session"]["id"]
    assert dup.json()["feedbackId"] == first.json()["feedbackId"]
    conflict = log(c, plan, task, at, 25, request_id=req)
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "request_conflict"
    prog = c.get("/api/progress", headers=H).json()
    assert len(prog["sessions"]) == 1 and task_by(c.get("/api/plan", headers=H).json(), lambda t: t["id"] == task["id"])["actualMinutes"] == 20


def test_timer_is_timestamp_based_and_bound_at_start(app, clock):
    c = app()
    plan = build_plan(c)
    clock.at = datetime(2026, 12, 1, 2, 0, tzinfo=UTC)  # 18:00 LA, Monday
    plan = c.get("/api/plan", headers=H).json()
    second = plan["dailyGoals"][1]  # a non-first scheduled session
    t = c.post("/api/timer", json={"kind": "planned", "planId": plan["planId"], "planVersion": plan["version"],
                                   "taskId": second["taskId"], "scheduledSessionId": second["scheduledSessionId"]}, headers=H).json()["timer"]
    assert t["state"] == "running" and t["targetSeconds"] == second["minutes"] * 60 and t["taskId"] == second["taskId"]
    assert c.post("/api/timer", json={"kind": "free"}, headers=H).json()["error"]["code"] == "timer_active"
    clock.advance(minutes=5)
    c.post("/api/timer/pause", json={"timerId": t["id"]}, headers=H)
    clock.advance(minutes=30)  # paused time doesn't count
    view = c.post("/api/timer/resume", json={"timerId": t["id"]}, headers=H).json()["timer"]
    assert view["elapsedSeconds"] == 300 and view["state"] == "running"
    clock.advance(hours=3)  # stops at zero
    view = c.get("/api/timer", headers=H).json()["timer"]
    assert view["state"] == "finished" and view["remainingSeconds"] == 0
    # Restart keeps the timer.
    c = app()
    assert c.get("/api/timer", headers=H).json()["timer"]["id"] == t["id"]
    req = rid()
    r = c.post("/api/sessions", json={"clientRequestId": req, "timerId": t["id"], "notes": "timer"}, headers=H)
    assert r.status_code == 200, r.text
    s = r.json()["session"]
    assert s["duration"] == second["minutes"] and s["scheduledSessionId"] == second["scheduledSessionId"] and s["taskId"] == second["taskId"]
    assert s["endedAt"] > s["startedAt"]
    dup = c.post("/api/sessions", json={"clientRequestId": rid(), "timerId": t["id"]}, headers=H)
    assert dup.status_code == 409 and dup.json()["error"]["code"] == "timer_not_active"
    assert c.get("/api/timer", headers=H).json()["timer"] is None


def test_zero_work_timer_is_not_logged(app, clock):
    c = app()
    build_plan(c)
    t = c.post("/api/timer", json={"kind": "free"}, headers=H).json()["timer"]
    clock.advance(seconds=20)
    r = c.post("/api/sessions", json={"clientRequestId": rid(), "timerId": t["id"]}, headers=H)
    assert r.status_code == 422 and r.json()["error"]["code"] == "no_work"
    assert c.get("/api/progress", headers=H).json()["streak"] == 0


def test_free_study_is_labeled_and_does_not_clear_overdue(app, clock):
    c = app()
    plan = build_plan(c)
    clock.at = datetime(2026, 12, 1, 6, 0, tzinfo=UTC)  # 22:00 LA: all of Monday's slots are past
    prog = c.get("/api/progress", headers=H).json()
    overdue = prog["adherence"]["overdueSessions"]
    assert overdue > 0 and prog["nudge"]["canDefer"]
    r = c.post("/api/sessions", json={"clientRequestId": rid(), "kind": "free", "goal": "reading",
                                      "startedAt": (clock() - timedelta(minutes=50)).isoformat(),
                                      "endedAt": (clock() - timedelta(minutes=5)).isoformat()}, headers=H)
    assert r.status_code == 200 and r.json()["session"]["kind"] == "free" and r.json()["session"]["planLabel"] is None
    prog = c.get("/api/progress", headers=H).json()
    assert prog["adherence"]["overdueSessions"] == overdue and prog["freeMinutesThisWeek"] == 45
    assert prog["streak"] == 1  # still a study day
    # Linked effort does clear overdue slots of that task.
    first = prog["adherence"]["overdue"][0]
    task = task_by(plan, lambda t: t["id"] == first["taskId"])
    r = log(c, c.get("/api/plan", headers=H).json(), task, clock() - timedelta(minutes=45), first["minutes"])
    assert r.status_code == 200, r.text
    assert c.get("/api/progress", headers=H).json()["adherence"]["overdueSessions"] == overdue - 1


def test_defer_reschedules_the_overdue_task(app, clock):
    c = app()
    plan = build_plan(c)
    clock.at = datetime(2026, 12, 1, 6, 0, tzinfo=UTC)
    prog = c.get("/api/progress", headers=H).json()
    target = prog["adherence"]["overdue"][0]["taskId"]
    before = prog["adherence"]["overdueSessions"]
    assert prog["adherence"]["coveredMinutes"] == 0
    r = c.post("/api/plan/defer", json={"planId": plan["planId"], "planVersion": plan["version"]}, headers=H)
    assert r.status_code == 200, r.text
    after = c.get("/api/progress", headers=H).json()["adherence"]
    assert after["coveredMinutes"] == 0
    assert after["overdueSessions"] < before and all(e["taskId"] != target for e in after["overdue"])
    assert any(x["taskId"] == target for x in r.json()["sessions"])  # rescheduled, not dropped


def test_adherence_uses_only_actual_current_plan_effort_across_replans_and_restart(app, clock):
    c = app()
    old = build_plan(c)
    old_task = task_by(old, lambda task: task["canStart"])
    assert log(c, old, old_task, clock() - timedelta(minutes=30), 20).status_code == 200
    assert c.post("/api/sessions", json={
        "clientRequestId": rid(), "kind": "free", "goal": "unrelated reading",
        "startedAt": (clock() - timedelta(minutes=15)).isoformat(),
        "endedAt": (clock() - timedelta(minutes=5)).isoformat(),
    }, headers=H).status_code == 200

    start(c, FIN, FIN_RESUME)
    route = c.get("/api/trajectories", headers=H).json()["trajectories"][0]["id"]
    blocked = c.post("/api/plan", json={"pathId": route}, headers=H)
    assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "plan_replace_requires_confirmation"
    plan = c.post("/api/plan", json={"pathId": route, "replace": True}, headers=H).json()

    clock.at = datetime(2026, 12, 1, 4, 0, tzinfo=UTC)  # Monday 23:00 New York
    first = c.get("/api/progress", headers=H).json()["adherence"]
    assert first["dueMinutes"] > 0 and first["coveredMinutes"] == 0 and first["percent"] == 0
    assert c.get("/api/progress", headers=H).json()["adherence"] == first

    refreshed = c.post("/api/plan/refresh", json={"planId": plan["planId"], "planVersion": plan["version"]}, headers=H).json()
    after_refresh = c.get("/api/progress", headers=H).json()["adherence"]
    assert after_refresh["coveredMinutes"] == 0 and after_refresh["percent"] == 0
    moved = c.post("/api/plan/defer", json={"planId": refreshed["planId"], "planVersion": refreshed["version"],
                                            "clientRequestId": rid()}, headers=H)
    assert moved.status_code == 200, moved.text
    after_move = c.get("/api/progress", headers=H).json()["adherence"]
    assert after_move["coveredMinutes"] == 0 and after_move["percent"] == 0
    assert after_move["dueMinutes"] == after_refresh["dueMinutes"]

    current = moved.json()
    overdue = after_move["overdue"][0]
    task = task_by(current, lambda item: item["id"] == overdue["taskId"])
    partial = min(17, overdue["minutes"])
    worked = log(c, current, task, clock() - timedelta(minutes=partial + 2), partial)
    assert worked.status_code == 200, worked.text
    exact = c.get("/api/progress", headers=H).json()["adherence"]
    assert exact["coveredMinutes"] == partial
    assert exact["coveredMinutes"] <= exact["dueMinutes"]
    assert c.get("/api/progress", headers=H).json()["adherence"] == exact

    clock.advance(days=8)
    current = c.get("/api/plan", headers=H).json()
    for _ in range(2):
        current = c.post("/api/plan/refresh", json={"planId": current["planId"],
                                                    "planVersion": current["version"]}, headers=H).json()
    later = c.get("/api/progress", headers=H).json()["adherence"]
    assert later["coveredMinutes"] == partial and later["coveredMinutes"] <= later["dueMinutes"]
    c = app()
    reopened = c.get("/api/progress", headers=H).json()["adherence"]
    assert reopened == later


def test_evidence_completion_without_effort_never_covers_due_minutes(app, clock):
    c = app()
    plan = build_plan(c, FIN, FIN_RESUME)
    clock.at = datetime(2026, 12, 1, 4, 0, tzinfo=UTC)
    before = c.get("/api/progress", headers=H).json()["adherence"]
    assert before["dueMinutes"] > 0 and before["coveredMinutes"] == 0
    task = task_by(plan, lambda item: item["canStart"])
    done = c.post(f"/api/plan/tasks/{task['id']}/complete", json={
        "clientRequestId": rid(), "planId": plan["planId"], "planVersion": plan["version"], "evidence": EVIDENCE,
    }, headers=H)
    assert done.status_code == 200, done.text
    after = c.get("/api/progress", headers=H).json()["adherence"]
    assert after["coveredMinutes"] == 0 and after["percent"] == 0


def test_timezone_day_boundaries(app, clock):
    c = app()
    build_plan(c)
    # 23:30 LA on Monday is already Tuesday in UTC; the session belongs to Monday locally.
    clock.at = datetime(2026, 12, 1, 7, 30, tzinfo=UTC)
    r = c.post("/api/sessions", json={"clientRequestId": rid(), "kind": "free",
                                      "startedAt": "2026-12-01T07:00:00Z", "endedAt": "2026-12-01T07:25:00Z"}, headers=H)
    assert r.json()["session"]["localDate"] == "2026-11-30"
    prog = c.get("/api/progress", headers=H).json()
    assert prog["today"] == "2026-11-30" and prog["dailyHours"][0] > 0 and prog["weekStart"] == "2026-11-30"
    clock.at = datetime(2026, 12, 1, 8, 30, tzinfo=UTC)  # 00:30 Tuesday LA
    prog = c.get("/api/progress", headers=H).json()
    assert prog["today"] == "2026-12-01" and prog["streak"] == 1


# ----------------------------------------------------------------------------- reconfirm + restart


def test_same_route_reconfirm_keeps_progress(app, clock):
    c = app()
    plan = build_plan(c)
    task = task_by(plan, lambda t: t["canStart"])
    log(c, plan, task, clock() - timedelta(minutes=40), 25)
    current = c.get("/api/plan", headers=H).json()
    r = c.post("/api/plan", json={"pathId": current["pathId"]}, headers=H)
    assert r.status_code == 200 and r.json()["outcome"] == "unchanged"
    assert r.json()["planId"] == plan["planId"] and r.json()["version"] == current["version"]
    assert task_by(r.json(), lambda t: t["id"] == task["id"])["actualMinutes"] == 25
    paths = c.get("/api/trajectories", headers=H).json()
    assert paths["currentPlan"]["matchesContext"] is True
    assert [route["id"] for route in paths["trajectories"] if route["isCurrentPlan"]] == [current["pathId"]]
    c = app()
    paths = c.get("/api/trajectories", headers=H).json()
    assert [route["id"] for route in paths["trajectories"] if route["isCurrentPlan"]] == [current["pathId"]]


def test_changed_profile_requires_confirmation_and_keeps_old_logs(app, clock):
    c = app()
    plan = build_plan(c)
    task = task_by(plan, lambda t: t["canStart"])
    log(c, plan, task, clock() - timedelta(minutes=40), 25)
    review = c.get("/api/profile", headers=H).json()
    changed = c.post("/api/profile/corrections", json={
        "profileVersion": review["version"], "addSkills": [{"name": "Rust", "detail": "class project"}],
    }, headers=H)
    assert changed.status_code == 200, changed.text
    routes = c.get("/api/trajectories", headers=H).json()
    assert routes["currentPlan"]["matchesContext"] is False
    assert not any(route["isCurrentPlan"] for route in routes["trajectories"])
    other = routes["trajectories"][0]["id"]
    r = c.post("/api/plan", json={"pathId": other}, headers=H)
    assert r.status_code == 409 and r.json()["error"]["code"] == "plan_replace_requires_confirmation"
    r = c.post("/api/plan", json={"pathId": other, "replace": True}, headers=H)
    assert r.status_code == 200 and r.json()["planId"] != plan["planId"]
    sessions = c.get("/api/progress", headers=H).json()["sessions"]
    assert sessions[0]["planId"] == plan["planId"] and sessions[0]["planLabel"].startswith("earlier plan")
    state = c.get("/api/state", headers=H).json()
    assert state["archivedPlans"][0]["planId"] == plan["planId"]


def test_reused_path_id_on_new_target_never_marks_or_replaces_worked_plan(app, clock):
    c = app()
    old = build_plan(c)
    task = task_by(old, lambda item: item["canStart"])
    assert log(c, old, task, clock() - timedelta(minutes=30), 20).status_code == 200
    old_plan = c.get("/api/plan", headers=H).json()
    old_logs = c.get("/api/progress", headers=H).json()["sessions"]

    start(c, FIN, FIN_RESUME)
    routes = c.get("/api/trajectories", headers=H).json()
    assert routes["currentPlan"]["matchesContext"] is False
    assert not any(route["isCurrentPlan"] for route in routes["trajectories"])
    chosen = routes["trajectories"][0]["id"]
    assert chosen == old_plan["pathId"], "fixture intentionally reuses route ids across targets"
    refused = c.post("/api/plan", json={"pathId": chosen}, headers=H)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "plan_replace_requires_confirmation"
    # Cancelling means making no replacement request: old work and evidence remain untouched.
    assert c.get("/api/plan", headers=H).json()["planId"] == old_plan["planId"]
    assert c.get("/api/progress", headers=H).json()["sessions"] == old_logs


def test_company_only_change_and_legacy_plan_metadata_fail_badge_closed(app, clock, monkeypatch):
    import bridge as bridge_mod

    benchmark = {
        "role": "Software Engineer", "title": "Software Engineer", "provider": "O*NET Web Services v2",
        "source": "synthetic occupational fixture",
        "core_skills": [{"name": "Python", "importance": 90, "required_level": 3}],
    }
    c = app()
    plan = build_plan(c)
    task = task_by(plan, lambda item: item["canStart"])
    assert log(c, plan, task, clock() - timedelta(minutes=30), 15).status_code == 200
    monkeypatch.setattr(bridge_mod, "get_benchmark", lambda role, alumni: (benchmark, []))
    start(c, {**SWE, "company": "Meta"}, RESUME)
    routes = c.get("/api/trajectories", headers=H).json()
    assert routes["trajectories"] and not any(route["isCurrentPlan"] for route in routes["trajectories"])

    bridge = app.bridges[-1]
    with bridge._txn(H["X-Session-Id"]) as state:
        state.plan_meta.pop("targetCompany", None)
    routes = c.get("/api/trajectories", headers=H).json()
    assert routes["currentPlan"]["matchesContext"] is False
    assert not any(route["isCurrentPlan"] for route in routes["trajectories"])
    assert c.get("/api/plan", headers=H).json()["planId"] == plan["planId"]
    c = app()
    assert c.get("/api/plan", headers=H).json()["planId"] == plan["planId"]


def test_progress_survives_backend_restart(app, clock):
    c = app()
    plan = build_plan(c, FIN, FIN_RESUME)
    task = task_by(plan, lambda t: t["canStart"])
    clock.at = datetime(2026, 11, 30, 23, 0, tzinfo=UTC)
    r = log(c, plan, task, clock() - timedelta(minutes=40), 30)
    before_plan, before_prog = r.json()["plan"], c.get("/api/progress", headers=H).json()
    c = app()  # new process: fresh Bridge over the same SQLite file
    assert c.get("/api/plan", headers=H).json() == before_plan
    assert c.get("/api/progress", headers=H).json() == before_prog
    assert c.get("/api/state", headers=H).json()["gates"]["study"] is True
    # Continue after restart: the request id ledger survives too.
    r2 = log(c, before_plan, task_by(before_plan, lambda t: t["id"] == task["id"]), clock() - timedelta(minutes=10), 5)
    assert r2.status_code == 200


def test_second_process_is_refused(tmp_db, clock):
    from store import StoreError

    first = Bridge(store_path=tmp_db, now=clock)
    try:
        with pytest.raises(StoreError, match="single process"):
            Bridge(store_path=tmp_db, now=clock)
    finally:
        first.close()


def test_snapshot_has_no_raw_resume_or_identity(app, tmp_db):
    c = app()
    build_plan(c)
    import sqlite3

    raw = sqlite3.connect(tmp_db).execute("SELECT data FROM sessions").fetchone()[0]
    assert "2M requests/day" not in raw or "Built Java services" not in raw  # no raw résumé text
    assert "Okafor" not in raw and "linkedin.com/in/" not in raw  # alumni identity stripped
    assert "SOCIALFETCH" not in raw
