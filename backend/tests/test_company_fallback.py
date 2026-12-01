"""Company-wide alumni fallback policy, kept offline and provider-independent."""

import bridge


def result(alumni=None, errors=None, status=None, search_only=None, spend=0):
    alumni = alumni or []
    return {
        "alumni": alumni,
        "search_only_candidates": search_only or [],
        "errors": errors or [],
        "warnings": [],
        "status": status or ("ready" if alumni else "empty"),
        "stats": {"credits": {"actual_spend": spend}},
        "source": "mock",
        "query": {},
    }


def test_empty_usc_search_retries_company_wide(monkeypatch):
    calls = []
    person = {"person": {"id": "p1", "full_name": "Taylor Example"}, "school_match": "other"}

    def search(*args, options=None, **kwargs):
        calls.append(options)
        return result([person]) if options and not options.school_filter else result(spend=8)

    monkeypatch.setattr(bridge, "find_usc_alumni", search)
    found = bridge.search_alumni("Software Engineer", "Google")

    assert len(calls) == 2
    assert calls[1].max_credits == bridge.Config().max_credits_per_run - 8
    assert found["scope"] == "company" and found["alumni"] == [person]
    assert found["warnings"][0].startswith("no USC alumni were found")


def test_provider_block_does_not_spend_on_fallback(monkeypatch):
    calls = []

    def blocked(*args, options=None, **kwargs):
        calls.append(options)
        return result(errors=[{"code": "insufficient_credits", "message": "budget reached", "blocking": True}],
                      status="error")

    monkeypatch.setattr(bridge, "find_usc_alumni", blocked)
    found = bridge.search_alumni("Software Engineer", "Google")

    assert len(calls) == 1
    assert found["scope"] == "usc" and not found["alumni"]


def test_partial_search_does_not_retry_company_wide(monkeypatch):
    calls = []

    def partial(*args, options=None, **kwargs):
        calls.append(options)
        return result(status="partial", search_only=[{"person": {"id": "p1"}}])

    monkeypatch.setattr(bridge, "find_usc_alumni", partial)
    found = bridge.search_alumni("Software Engineer", "Google")

    assert len(calls) == 1
    assert found["scope"] == "usc" and found["status"] == "partial"


def test_company_profile_keeps_its_school_label():
    person = {
        "person": {"id": "p1", "first_name": "Taylor"},
        "school_match": "other",
        "target_role": {"title": "Software Engineer", "company": "Google", "start": "2024-01"},
        "usc": {"degrees": [{"school_name": "UCLA", "end": "2023"}]},
        "trajectory_summary": {"usc_graduation": "2023"},
    }

    ui = bridge.alumni_to_ui(person)

    assert ui["isAlum"] is False
    assert ui["school"] == "UCLA"
