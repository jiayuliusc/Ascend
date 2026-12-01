"""Regression tests for the benchmark policy, alumni patterns, and payload
extensions (tasks 4-6):

- empty/unusable benchmarks -> insufficient_data, never scores/routes
- curated benchmarks are explicitly labeled and policy-valid
- deterministic canonicalization and tie ordering across process hash seeds
- observed alumni patterns: support/eligible/excluded counts, search-only out
- routes: no circular stepping stones, no duplicates, latest role by dates
- payload: provider-derived provenance, optional fields, planner-safe refusal
"""

import json
import subprocess
import sys
from datetime import date
from pathlib import Path

from fixtures import DS_BENCHMARK, career_changer_thin, experienced_direct

import alumni_patterns
import benchmark_policy
import career_profile as pf
import onet
import scoring
import trajectories

AS_OF = date(2026, 12, 1)
MODULE_DIR = Path(__file__).resolve().parent.parent

# --- task 4: benchmark policy ------------------------------------------------------


def test_empty_benchmark_is_insufficient_not_scoreable():
    decision = benchmark_policy.evaluate_benchmark({})
    assert decision["state"] == benchmark_policy.DECISION_INSUFFICIENT
    assert decision["reasons"]
    empty = onet.EmptyBenchmark().benchmark("Zzzz")
    decision = benchmark_policy.evaluate_benchmark(empty)
    assert decision["state"] == benchmark_policy.DECISION_INSUFFICIENT
    assert any("unavailable" in r or "no skill requirements" in r for r in decision["reasons"])


def test_valid_onet_benchmark_is_ready_with_support_denominators():
    benchmark = {"provider": "O*NET Web Services v2", "title": "Data Scientist",
                 "onet_code": "15-2051.00", "core_skills": [
                     {"name": "Python", "importance": 80, "required_level": 3}],
                 "unavailable_fields": ["outlook"], "benchmark_quality": 0.85}
    profile = pf.normalize_input(
        experienced_direct(), provenance=pf.PROVENANCE_LINKEDIN, as_of=AS_OF)["profile"]
    decision = benchmark_policy.evaluate_benchmark(benchmark, profile)
    assert decision["state"] == benchmark_policy.DECISION_READY
    assert decision["support"]["skill_count"] == 1
    assert decision["support"]["total_profile"] >= decision["support"]["usable_profile"] >= 1
    assert any("unavailable" in reason for reason in decision["confidence_reasons"])


def test_curated_benchmarks_are_labeled_and_policy_valid():
    for key in benchmark_policy.curated_keys():
        loaded = benchmark_policy.load_curated_benchmark(key)
        assert loaded and loaded["provider"] == "curated"
        assert loaded["label"], "curated benchmarks must carry an explicit label"
        assert "not O*NET" in loaded["description"] or "NOT O*NET" in loaded["description"]
        decision = benchmark_policy.evaluate_benchmark(loaded)
        assert decision["state"] == benchmark_policy.DECISION_READY, (key, decision["reasons"])
    assert benchmark_policy.load_curated_benchmark("nope") is None


def test_canonicalization_dedupes_and_orders_ties_deterministically():
    skills = [
        {"name": "Machine Learning", "importance": 70, "required_level": 3},
        {"name": "machine learning", "importance": 80, "required_level": 3},  # dup, stronger
        {"name": "Algorithms", "importance": 70, "required_level": 3},        # tie on level
        {"name": "Python", "importance": 90, "required_level": 4},
    ]
    canonical = benchmark_policy.canonicalize_skills(skills)
    names = [s["name"] for s in canonical]
    assert names == ["Python", "machine learning", "Algorithms"]
    assert len(names) == len(set(names)) == 3  # deduped per person


def test_canonicalization_preserves_observed_support_denominators():
    canonical = benchmark_policy.canonicalize_skills([
        {"name": "Python", "importance": 80, "required_level": 3,
         "support": 4, "eligible": 6, "total": 8},
    ])
    assert canonical[0]["support"] == 4
    assert canonical[0]["eligible"] == 6
    assert canonical[0]["total"] == 8


def test_scores_and_ties_are_stable_across_hash_seeds():
    probe = f"""
import json, sys
sys.path.insert(0, {str(MODULE_DIR)!r})
import benchmark_policy, career_profile as pf, scoring, trajectories
from datetime import date
AS_OF = date(2026, 12, 1)
skills = benchmark_policy.canonicalize_skills([
    {{"name": "Machine Learning", "importance": 70, "required_level": 3}},
    {{"name": "Algorithms", "importance": 70, "required_level": 3}},
    {{"name": "Python", "importance": 90, "required_level": 4}},
])
profile = pf.normalize_input(json.loads({json.dumps(experienced_direct())}),
                             provenance="linkedin", as_of=AS_OF)["profile"]
benchmark = {json.dumps(DS_BENCHMARK)}
analysis = scoring.analyze(profile, benchmark, as_of=AS_OF)
plan_data = trajectories.plan(profile, analysis, benchmark)
print(json.dumps([skills, analysis["readiness_score"],
                  plan_data["recommended_id"], [p["id"] for p in plan_data["paths"]],
                  [g["skill"] for g in analysis["gaps"][:4]]]))
"""
    outputs = set()
    for seed in ("0", "1", "12345", "99999"):
        env = {"PATH": "/usr/bin:/bin", "PYTHONHASHSEED": seed}
        result = subprocess.run([sys.executable, "-I", "-c", probe],
                                capture_output=True, text=True, env=env, timeout=60,
                                check=False)
        assert result.returncode == 0, result.stderr
        outputs.add(result.stdout.strip())
    assert len(outputs) == 1, f"hash seed changed results: {outputs}"


# --- task 5: alumni patterns and routes ---------------------------------------------


def _alumni_raw(handle, title_a, title_b, current=True):
    return {
        "handle": handle, "fullName": handle.title(),
        "fullPositions": [
            {"title": title_b, "organizationName": "Goldman Sachs",
             "start": {"year": 2023, "month": 6}, "end": {"year": 2026, "month": 1},
             "isCurrent": current},
            {"title": title_a, "organizationName": "Acme Labs",
             "start": {"year": 2020, "month": 7}, "end": {"year": 2023, "month": 5},
             "isCurrent": False},
        ],
    }


def test_pattern_counts_and_search_only_exclusion():
    histories = [
        _alumni_raw("a", "Data Analyst", "Data Scientist"),
        _alumni_raw("b", "Data Analyst", "Data Scientist"),
        _alumni_raw("c", "Data Analyst", "Data Scientist"),
        {"handle": "search-only", "fullName": "Search Only"},           # no profile history
        {"handle": "history-free", "fullName": "No Dates",
         "fullPositions": [{"title": "Intern", "organizationName": "X",
                            "start": {}, "end": {}, "isCurrent": True}]},  # undated
        "not-even-a-dict",
    ]
    result = alumni_patterns.extract_patterns(histories, target_role="Data Scientist",
                                              as_of=AS_OF)
    assert result["state"] == alumni_patterns.DECISION_READY
    assert result["eligible"] == 3
    assert result["excluded"]["search_only"] == 1
    assert result["excluded"]["history_free"] == 1
    assert result["excluded"]["unusable"] == 1
    top = result["patterns"][0]
    assert top["support"] == 3 and top["share"] == 1.0
    assert result["target_entry"] and result["target_entry"][0]["support"] == 3


def test_privacy_reduced_pathwise_records_are_valid_pattern_input():
    def record(handle):
        return {
            "person": {"id": handle},
            "data_quality": {"enriched_with_full_profile": True},
            "before_usc": {"experiences": []},
            "usc": {"experiences_during_usc": [
                {"title": "Data Analyst", "company": "Acme", "start": "2020-07", "end": "2023-05"},
            ]},
            "after_usc": {"experiences": [
                {"title": "Data Scientist", "company": "Goldman Sachs",
                 "start": "2023-06", "end": "present"},
            ]},
            "target_role": {"title": "Data Scientist", "company": "Goldman Sachs",
                            "start": "2023-06", "end": "present"},
            "skills": ["Python"],
        }

    result = alumni_patterns.extract_patterns(
        [record("a"), record("b")], target_role="Data Scientist", as_of=AS_OF
    )
    assert result["eligible"] == 2
    assert result["target_entry"][0]["from_role"] == "Data Analyst"
    assert result["target_entry"][0]["support"] == 2


def test_zero_alumni_cannot_support_an_alumni_claim():
    result = alumni_patterns.extract_patterns([], target_role="Data Scientist")
    assert result["state"] == alumni_patterns.DECISION_INSUFFICIENT
    assert result["patterns"] == []
    assert alumni_patterns.defensible_route(result, {"target_role": "Data Scientist"}, {}) is None


def test_latest_role_by_dates_both_history_orders():
    profile_recent_first = pf.normalize_input(
        json.dumps(_alumni_raw("a", "Data Analyst", "Data Scientist")),
        provenance=pf.PROVENANCE_LINKEDIN, as_of=AS_OF)["profile"]
    profile_oldest_first = pf.normalize_input(
        json.dumps({**_alumni_raw("a", "Data Analyst", "Data Scientist"),
                    "fullPositions": list(reversed(_alumni_raw("a", "Data Analyst",
                                                               "Data Scientist")["fullPositions"]))}),
        provenance=pf.PROVENANCE_LINKEDIN, as_of=AS_OF)["profile"]
    latest_a = pf.latest_role(profile_recent_first, AS_OF)
    latest_b = pf.latest_role(profile_oldest_first, AS_OF)
    assert latest_a["title"] == latest_b["title"] == "Data Scientist"  # casing preserved


def test_no_circular_stepping_stone_and_no_duplicate_routes():
    profile = pf.normalize_input(career_changer_thin(),
                                 provenance=pf.PROVENANCE_LINKEDIN, as_of=AS_OF)["profile"]
    analysis = scoring.analyze(profile, DS_BENCHMARK, as_of=AS_OF)
    plan_data = trajectories.plan(profile, analysis, DS_BENCHMARK)
    assert plan_data.get("state") != "insufficient_data"
    role_sequences = [tuple(p["roles"]) for p in plan_data["paths"]]
    assert len(role_sequences) == len(set(role_sequences)), "duplicate routes"
    target = (DS_BENCHMARK.get("title") or "").lower()
    for sequence in role_sequences:
        middle = [r for r in sequence[1:-1]]
        for hop in middle:
            assert pf.normalize_skill(hop) != pf.normalize_skill(target), \
                "target used as its own stepping stone"
    for path in plan_data["paths"]:
        if path["type"] == trajectories.PATH_TYPE_INTERMEDIATE:
            assert len(path["roles"]) == 3  # intermediate routes really step through a role


def test_more_senior_target_variant_is_not_a_stepping_stone():
    benchmark = {**DS_BENCHMARK, "title": "Software Engineer", "role": "Software Engineer",
                 "related_titles": ["Senior Software Engineer"]}
    profile = pf.normalize_input(
        {"experiences": [{"title": "Senior Data Analyst", "company": "A",
                           "start": "2022-01", "end": "present"}]},
        provenance=pf.PROVENANCE_LINKEDIN, as_of=AS_OF)["profile"]
    analysis = scoring.analyze(profile, benchmark, as_of=AS_OF)
    assert trajectories._intermediate_role(analysis, benchmark, profile) is None


def test_alumni_observed_route_leads_and_is_labeled():
    profile = pf.normalize_input(experienced_direct(),
                                 provenance=pf.PROVENANCE_LINKEDIN, as_of=AS_OF)["profile"]
    analysis = scoring.analyze(profile, DS_BENCHMARK, as_of=AS_OF)
    patterns = alumni_patterns.extract_patterns(
        [_alumni_raw(f"alum{i}", "Data Analyst", "Data Scientist") for i in range(3)],
        target_role="Data Scientist", as_of=AS_OF)
    plan_data = trajectories.plan(profile, analysis, DS_BENCHMARK, alumni_patterns=patterns)
    assert plan_data["paths"][0]["evidence_basis"] == "alumni_observed"
    assert plan_data["paths"][0]["support"]["count"] == 3
    assert plan_data["paths"][0]["support"]["eligible"] == 3
    assert any(p["evidence_basis"] == "role_benchmark" for p in plan_data["paths"][1:])
    assert len({tuple(p["roles"]) for p in plan_data["paths"]}) == len(plan_data["paths"])


def test_usable_onet_with_zero_alumni_keeps_role_based_routes_only():
    profile = pf.normalize_input(experienced_direct(),
                                 provenance=pf.PROVENANCE_LINKEDIN, as_of=AS_OF)["profile"]
    analysis = scoring.analyze(profile, DS_BENCHMARK, as_of=AS_OF)
    empty_alumni = alumni_patterns.extract_patterns([], target_role="Data Scientist")
    plan_data = trajectories.plan(profile, analysis, DS_BENCHMARK, alumni_patterns=empty_alumni)
    assert plan_data["paths"]
    assert all(p["evidence_basis"] == "role_benchmark" for p in plan_data["paths"])


# --- task 6: payload extensions and planner safety -----------------------------------


def _selection_with_alumni():
    profile = pf.normalize_input(experienced_direct(),
                                 provenance=pf.PROVENANCE_LINKEDIN, as_of=AS_OF)["profile"]
    analysis = scoring.analyze(profile, DS_BENCHMARK, as_of=AS_OF)
    patterns = alumni_patterns.extract_patterns(
        [_alumni_raw(f"alum{i}", "Data Analyst", "Data Scientist") for i in range(2)],
        target_role="Data Scientist", as_of=AS_OF)
    plan_data = trajectories.plan(profile, analysis, DS_BENCHMARK, alumni_patterns=patterns)
    selection = trajectories.select(plan_data, analysis, plan_data["paths"][0]["id"])
    selection["target_company"] = "Google"
    assert selection["benchmark_evidence"]["provider"] == DS_BENCHMARK["provider"]
    assert selection["alumni_patterns"]["eligible"] == patterns["eligible"]
    return profile, analysis, selection


def test_payload_carries_optional_fields_and_provider_provenance():
    profile, analysis, selection = _selection_with_alumni()
    payload = trajectories.build_payload(profile, analysis, selection)
    assert trajectories.validate_payload(payload) == []
    assert payload["target_company"] == "Google"
    assert payload["benchmark_evidence"]["provider"]
    assert payload["alumni_patterns"]["eligible"] == 2
    sources = {p["source"] for p in payload["provenance"]}
    assert "onet" in sources  # DS_BENCHMARK provider is O*NET Web Services v2
    if selection["evidence_basis"] == "alumni_observed":
        assert "alumni_observed" in sources
    gap = payload["skill_gaps"][0]
    assert set(gap) >= {"relevance", "support", "match"}, "gap metadata for Ximena"


def test_curated_benchmark_payload_is_not_labeled_onet():
    curated = benchmark_policy.load_curated_benchmark("finance_analyst")
    profile = pf.normalize_input(career_changer_thin(),
                                 provenance=pf.PROVENANCE_LINKEDIN, as_of=AS_OF)["profile"]
    analysis = scoring.analyze(profile, curated, as_of=AS_OF)
    plan_data = trajectories.plan(profile, analysis, curated)
    selection = trajectories.select(plan_data, analysis, plan_data["recommended_id"])
    payload = trajectories.build_payload(profile, analysis, selection)
    assert trajectories.validate_payload(payload) == []
    bench_sources = [p for p in payload["provenance"] if p.get("kind") == "role_benchmark"]
    assert bench_sources and bench_sources[0]["source"] == "curated_benchmark"
    assert bench_sources[0]["label"] == "curated-finance-demo"


def test_insufficient_data_never_reaches_the_planner():
    profile = pf.normalize_input(experienced_direct(),
                                 provenance=pf.PROVENANCE_LINKEDIN, as_of=AS_OF)["profile"]
    analysis = scoring.analyze(profile, onet.EmptyBenchmark().benchmark("Zzzz"), as_of=AS_OF)
    plan_data = trajectories.plan(profile, analysis, onet.EmptyBenchmark().benchmark("Zzzz"))
    assert plan_data["state"] == "insufficient_data" and plan_data["paths"] == []
    # a selection built on such an analysis cannot validate into a handoff
    selection = {"selected": "path-1", "target_role": "Zzzz",
                 "scores": {"readiness": analysis["readiness_score"],
                            "transferability": analysis["transferability_score"],
                            "evidence_strength": analysis["evidence_strength_score"],
                            "transition_difficulty": analysis["transition_difficulty"]},
                 "trajectory": {"title": "x", "phases": [{"n": 1, "goal": "g",
                                                          "horizon": "0-3 months"}]}}
    payload = trajectories.build_payload(profile, analysis, selection)
    assert trajectories.validate_payload(payload), "invalid null-score payload must not validate"
