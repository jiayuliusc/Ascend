"""Retrieval contract, failure handling, budgets, cache and timing. Offline: every network transport is blocked
(see offline.py) and the live client talks only to pathwise_linkedin.testing.FakeSocialFetchServer."""
import offline  # noqa: F401  (must be first)

import contextlib
import email.utils
import json
import os
import shutil
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from pathwise_linkedin import (BudgetExceeded, Config, ConfigError, MockSocialFetchClient, SearchOptions,
                               SocialFetchError, estimate_credits, find_usc_alumni, preflight, provider_status,
                               raise_for_status)
from pathwise_linkedin.cache import FileCache
from pathwise_linkedin.client import CacheOnlyClient, SocialFetchClient, parse_retry_after
from pathwise_linkedin.config import DEFAULT_CACHE_DIR, PROJECT_ROOT, resolve_cache_dir
from pathwise_linkedin.extract import build_record, build_search_only_record
from pathwise_linkedin.testing import (SYNTHETIC_KEY, FakeClock, FakeSocialFetchServer, http, live_test_client,
                                       no_charge_meta, raw, read_raises)

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "schema" / "alumni_result.schema.json").read_text())
SCHOOLS, RESOLVE, ORGSEARCH, PEOPLE, PROFILES = ("/v2/linkedin/schools/search", "/v2/linkedin/organizations/resolve",
                                                 "/v2/linkedin/organizations/search", "/v2/linkedin/people/search",
                                                 "/v2/linkedin/profiles")
try:
    import jsonschema
except ImportError:  # pragma: no cover
    jsonschema = None


def validate(result):
    if jsonschema is not None:
        jsonschema.validate(result, SCHEMA)


def live_run(fail=None, q="GOOGLE SWE", opts=None, clock=None, max_credits=None, **server_kw):
    server = FakeSocialFetchServer(fail=fail, **server_kw)
    client = live_test_client(server, clock=clock, max_credits=max_credits)
    with server.installed():
        r = find_usc_alumni(q, client=client, options=opts or SearchOptions())
    validate(r)
    return r, server, client


def codes(r):
    return [(e["stage"], e["code"]) for e in r["errors"]]


# ============================================================================ contract / status

class StatusContract(unittest.TestCase):
    def test_ready(self):
        r, server, _ = live_run()
        self.assertEqual(r["status"], "ready")
        self.assertEqual(r["errors"], [])
        self.assertEqual(r["stats"]["matched"], 2)
        self.assertEqual(r["stats"]["pattern_eligible"], 2)
        # Actual spend comes from meta.creditsCharged, reported by stage.
        self.assertEqual(r["stats"]["credits_used"], server.credits_charged)
        st = r["stats"]["by_stage"]
        self.assertEqual(st["school_lookup"]["credits_charged"], 6)
        self.assertEqual(st["company_lookup"]["credits_charged"], 3)
        self.assertEqual(st["people_search"]["successful_calls"], 2)
        self.assertEqual(st["profile_enrichment"]["credits_charged"], 5 * st["profile_enrichment"]["successful_calls"])
        self.assertIsNone(r["stats"]["credits"]["account_balance"])
        self.assertFalse(r["stats"]["credits"]["account_balance_known"])

    def test_empty_is_not_an_error(self):
        r = find_usc_alumni("SWE at Netflix", client=MockSocialFetchClient(Config()))
        validate(r)
        self.assertEqual((r["status"], r["errors"], r["alumni"]), ("empty", [], []))

    def test_retrieval_error_fields(self):
        r, _, _ = live_run(fail={SCHOOLS: [http(401, "unauthorized")]})
        self.assertEqual(r["status"], "error")
        e = r["errors"][0]
        self.assertEqual(set(e) >= {"code", "http_status", "endpoint", "message", "request_id", "blocking"}, True)
        self.assertEqual((e["code"], e["http_status"], e["endpoint"], e["blocking"], e["request_id"], e["stage"]),
                         ("auth_failed", 401, SCHOOLS, True, "req_test", "school_lookup"))


# ============================================================================ 401 / 402 / 403 at every stage

class AuthAndBillingEveryStage(unittest.TestCase):
    CASES = [(401, "unauthorized", "auth_failed"), (402, "insufficient_credits", "insufficient_credits"),
             (402, "payment_history_required", "payment_required"), (403, "forbidden", "forbidden"),
             (429, "insufficient_credits", "insufficient_credits")]

    def test_school_company_search_stages_are_blocking_errors(self):
        for endpoint, stage in [(SCHOOLS, "school_lookup"), (RESOLVE, "company_lookup"), (PEOPLE, "people_search")]:
            for status, pcode, code in self.CASES:
                with self.subTest(stage=stage, status=status, pcode=pcode):
                    r, server, _ = live_run(fail={endpoint: [http(status, pcode)]})
                    self.assertEqual(r["status"], "error")
                    self.assertEqual(codes(r)[0], (stage, code))
                    self.assertTrue(r["errors"][0]["blocking"])
                    self.assertFalse(r["errors"][0]["retryable"])
                    self.assertEqual(server.calls_to(endpoint), 1)       # never retried
                    self.assertEqual(server.calls_to(PROFILES), 0)       # nothing after a stop
                    self.assertEqual(r["alumni"], [])

    def test_profile_stage_blocked_on_first_profile_keeps_survivors(self):
        for status, pcode, code in self.CASES:
            with self.subTest(status=status, pcode=pcode):
                r, server, _ = live_run(fail={PROFILES: [http(status, pcode)]})
                self.assertEqual(r["status"], "partial")                  # not "zero alumni, nothing else"
                self.assertEqual(codes(r), [("profile_enrichment", code)])
                self.assertEqual(server.calls_to(PROFILES), 1)            # enrichment stopped
                self.assertEqual(r["alumni"], [])
                self.assertGreater(len(r["search_only_candidates"]), 0)   # later candidates are not abandoned
                self.assertEqual(r["stats"]["excluded"]["profile_fetch_blocked"], 1)
                for c in r["search_only_candidates"]:
                    self.assertFalse(c["data_quality"]["enriched"])
                    self.assertFalse(c["data_quality"]["supports_patterns"])
                    self.assertEqual(c["match_verification"], "search_filtered")
                self.assertEqual(r["stats"]["pattern_eligible"], 0)

    def test_profile_blocked_after_success_keeps_enriched_and_survivors(self):
        r, _, _ = live_run(fail={PROFILES: [None, http(402, "payment_history_required")]})
        self.assertEqual(r["status"], "partial")
        self.assertEqual(r["stats"]["matched"], 1)
        self.assertTrue(r["alumni"][0]["data_quality"]["supports_patterns"])
        self.assertGreater(r["stats"]["search_only"], 0)


# ============================================================================ sparse records

class SparseCandidates(unittest.TestCase):
    def test_search_only_record_never_invents_history(self):
        r, _, _ = live_run(fail={PROFILES: [http(402, "insufficient_credits")]})
        c = r["search_only_candidates"][0]
        self.assertIsNone(c["usc"])
        self.assertIsNone(c["trajectory_summary"])
        self.assertIsNone(c["target_role"])                       # headline is not parsed into a role
        self.assertNotIn("skills", c)
        self.assertIn("education", c["data_quality"]["missing_sections"])
        self.assertEqual(c["verification"], {"usc": "search_filtered", "role": "search_filtered",
                                             "company": "search_filtered"})
        self.assertEqual(c["data_quality"]["not_enriched_reason"], "insufficient_credits")

    def test_locally_verified_row(self):
        row = {"entityId": "ACoS1", "fullName": "Synthetic Row", "headline": "whatever",
               "currentPositions": [{"title": "Software Engineer", "organizationName": "Google",
                                     "organizationSlug": "google", "start": {"year": 2021, "month": 3},
                                     "isCurrent": True}],
               "education": [{"schoolName": "University of Southern California"}]}
        out = build_search_only_record(row, canonical_role="software engineer", canonical_company="google",
                                       usc_ids=set(), reason="over_max_profiles")
        self.assertEqual(out["match_verification"], "verified")
        self.assertEqual(out["target_role"]["start"], "2021-03")
        self.assertFalse(out["data_quality"]["supports_patterns"])  # still no history: not pattern evidence

    def test_no_company_filter_and_no_evidence_is_dropped(self):
        row = {"entityId": "ACoS2", "fullName": "Synthetic Row"}
        self.assertIsNone(build_search_only_record(row, canonical_role="software engineer", canonical_company="google",
                                                   usc_ids=set(), company_filter_applied=False, reason="x"))

    def test_enrich_never_keeps_sparse_rows_explicitly(self):
        r = find_usc_alumni("GOOGLE SWE", client=MockSocialFetchClient(Config()), options=SearchOptions(enrich="never"))
        validate(r)
        self.assertEqual(r["alumni"], [])
        self.assertTrue(r["search_only_candidates"])
        self.assertEqual({c["data_quality"]["not_enriched_reason"] for c in r["search_only_candidates"]},
                         {"enrichment_disabled"})
        # The current intern's headline keeps them out of a full-time cohort even unenriched.
        self.assertNotIn("Taylor Brooks", [c["person"]["full_name"] for c in r["search_only_candidates"]])
        self.assertEqual(r["status"], "ready")


# ============================================================================ retries, timeouts, malformed

class RetryAfter(unittest.TestCase):
    def test_parse(self):
        now = 1_800_000_000.0
        self.assertEqual(parse_retry_after("7", now), 7.0)
        self.assertEqual(parse_retry_after("-3", now), 0.0)
        self.assertIsNone(parse_retry_after("soon", now))
        self.assertIsNone(parse_retry_after(None, now))
        date = email.utils.formatdate(now + 12, usegmt=True)
        self.assertAlmostEqual(parse_retry_after(date, now), 12.0, places=3)
        self.assertEqual(parse_retry_after(email.utils.formatdate(now - 60, usegmt=True), now), 0.0)

    def test_numeric_retry_after_is_honored(self):
        clock = FakeClock()
        r, server, _ = live_run(fail={PEOPLE: [http(429, "rate_limited", retry_after="3")]}, clock=clock)
        self.assertEqual(r["status"], "ready")
        self.assertEqual(clock.sleeps, [3.0])
        self.assertEqual(r["stats"]["by_stage"]["people_search"]["attempts"], 3)  # 2 titles, one retried

    def test_http_date_retry_after_is_honored(self):
        clock = FakeClock()
        when = email.utils.formatdate(clock.wall() + 4, usegmt=True)
        r, _, _ = live_run(fail={PEOPLE: [http(503, None, retry_after=when)]}, clock=clock)
        self.assertEqual(r["status"], "ready")
        self.assertEqual(len(clock.sleeps), 1)
        self.assertAlmostEqual(clock.sleeps[0], 4.0, delta=0.01)

    def test_wait_beyond_limits_returns_retryable_error_without_sleeping(self):
        clock = FakeClock()
        r, _, _ = live_run(fail={SCHOOLS: [http(429, "rate_limited", retry_after="120")]}, clock=clock)
        self.assertEqual(clock.sleeps, [])
        self.assertEqual(r["status"], "error")
        e = r["errors"][0]
        self.assertEqual((e["code"], e["retryable"], e["retry_after_s"]), ("rate_limited", True, 120.0))

    def test_wait_beyond_run_deadline(self):
        clock = FakeClock()
        r, _, _ = live_run(fail={SCHOOLS: [http(503, None, retry_after="8")]}, clock=clock,
                           opts=SearchOptions(run_timeout_s=5))
        self.assertEqual(clock.sleeps, [])
        self.assertEqual(codes(r), [("school_lookup", "upstream_unavailable")])
        self.assertTrue(r["errors"][0]["retryable"])


class BoundedFailures(unittest.TestCase):
    def test_5xx_is_bounded(self):
        r, server, _ = live_run(fail={SCHOOLS: [http(503, None)] * 10})
        self.assertEqual(server.calls_to(SCHOOLS), 3)          # 1 + max_retries(2)
        self.assertEqual(codes(r), [("school_lookup", "upstream_unavailable")])
        self.assertEqual(r["errors"][0]["http_status"], 503)

    def test_raw_timeout_from_read_is_normalized(self):
        r, server, _ = live_run(fail={SCHOOLS: [read_raises(TimeoutError("timed out"))] * 3})
        self.assertEqual(server.calls_to(SCHOOLS), 3)
        self.assertEqual(codes(r), [("school_lookup", "timeout")])
        self.assertIsNone(r["errors"][0]["http_status"])
        self.assertTrue(r["errors"][0]["retryable"])

    def test_urlerror_timeout_and_connection_errors(self):
        r, _, _ = live_run(fail={SCHOOLS: [urllib.error.URLError(TimeoutError("t"))] * 3})
        self.assertEqual(codes(r), [("school_lookup", "timeout")])
        r, _, _ = live_run(fail={SCHOOLS: [ConnectionResetError("reset")] * 3})
        self.assertEqual(codes(r), [("school_lookup", "network_error")])

    def test_profile_timeout_skips_one_and_continues(self):
        r, server, _ = live_run(fail={PROFILES: [read_raises(TimeoutError())] * 3})
        self.assertEqual(r["status"], "partial")
        self.assertEqual(codes(r), [("profile_enrichment", "timeout")])
        self.assertFalse(r["errors"][0]["blocking"])
        self.assertGreater(server.calls_to(PROFILES), 3)        # later candidates still enriched
        self.assertEqual(r["stats"]["excluded"]["profile_fetch_error"], 1)

    def test_http_timeout_is_at_most_10s(self):
        self.assertEqual(Config(timeout_s=30).timeout_s, 10.0)
        r, server, _ = live_run()
        self.assertTrue(all(0 < c["timeout"] <= 10 for c in server.calls))

    def test_run_deadline_stops_the_run(self):
        clock = FakeClock()
        client = live_test_client(FakeSocialFetchServer(), clock=clock)
        client.begin_run(run_timeout_s=1)
        clock.advance(2)
        with self.assertRaises(SocialFetchError) as cm:
            client.search_schools("USC")                          # refused before any request
        self.assertEqual(cm.exception.kind, "run_deadline_exceeded")
        clock = FakeClock()
        r, server, _ = live_run(fail={PEOPLE: [http(503, None, retry_after="4"), http(503, None, retry_after="4")]},
                                clock=clock, opts=SearchOptions(run_timeout_s=6))
        self.assertEqual(clock.sleeps, [4.0])                     # second 4 s wait would cross the deadline
        self.assertEqual(r["errors"][0]["code"], "upstream_unavailable")
        self.assertTrue(r["errors"][0]["retryable"])


class Malformed(unittest.TestCase):
    def test_non_json_school_response(self):
        r, server, client = live_run(fail={SCHOOLS: [raw(b"<html>oops</html>")]})
        self.assertEqual(codes(r), [("school_lookup", "malformed_response")])
        self.assertEqual(server.calls_to(SCHOOLS), 1)            # never retried (could double-charge)
        self.assertEqual(r["stats"]["by_stage"]["school_lookup"]["unreported_charge_calls"], 1)

    def test_wrong_shape_people_list(self):
        r, _, _ = live_run(fail={PEOPLE: [raw(json.dumps({"data": {"people": "nope"}, "meta": {}}).encode())]})
        self.assertIn(("people_search", "malformed_response"), codes(r))
        self.assertEqual(r["status"], "partial")                 # the second title variant still ran

    def test_malformed_profile_is_nonblocking(self):
        r, server, _ = live_run(fail={PROFILES: [raw(b"{not json")]})
        self.assertEqual(r["status"], "partial")
        self.assertEqual(codes(r), [("profile_enrichment", "malformed_response")])
        self.assertEqual(r["stats"]["matched"], 1)                # the other alum is still enriched
        self.assertEqual(r["search_only_candidates"][0]["data_quality"]["not_enriched_reason"], "profile_fetch_error")
        self.assertGreater(server.calls_to(PROFILES), 1)

    def test_missing_charge_is_counted_conservatively(self):
        _, _, client = live_run(fail={SCHOOLS: [no_charge_meta()]})
        self.assertEqual(client.usage.unreported_charge_calls, 1)
        self.assertEqual(client.committed_credits(), client.usage.credits_used + 3)


# ============================================================================ budgets and estimates

class Budgets(unittest.TestCase):
    def test_cap_exhausted_before_lookup(self):
        r, server, _ = live_run(max_credits=2)
        self.assertEqual(server.calls, [])                       # nothing sent
        self.assertEqual(r["status"], "error")
        self.assertEqual(codes(r), [("school_lookup", "budget_exhausted")])

    def test_cap_via_search_options(self):
        r, server, _ = live_run(opts=SearchOptions(max_credits=2))
        self.assertEqual(server.calls, [])
        self.assertEqual(r["stats"]["credits"]["cap"], 2)

    def test_cap_exhausted_during_profiles(self):
        cap = 6 + 3 + 16 + 5 * 2                                  # two profiles fit
        r, server, _ = live_run(max_credits=cap)
        self.assertEqual(server.calls_to(PROFILES), 2)
        self.assertLessEqual(r["stats"]["credits_used"], cap)
        self.assertEqual(r["status"], "partial")
        self.assertIn(("profile_enrichment", "budget_exhausted"), codes(r))
        self.assertTrue(r["search_only_candidates"])
        self.assertEqual(r["stats"]["excluded"]["budget_exhausted"], 1)

    def test_default_cap_is_conservative(self):
        self.assertEqual(Config().max_credits_per_run, 80)
        self.assertLessEqual(estimate_credits(SearchOptions(), query="Google SWE")["max_total"], 80)

    def test_unknown_company_pricing(self):
        self.assertEqual(estimate_credits(SearchOptions(), query="SWE at Stripe")["by_stage"]["company_lookup"]["credits"], 8)
        self.assertEqual(estimate_credits(SearchOptions(), query="Google SWE")["by_stage"]["company_lookup"]["credits"], 3)
        self.assertEqual(estimate_credits(SearchOptions(include_subsidiaries=True), query="Google SWE")
                         ["by_stage"]["company_lookup"]["credits"], 12)
        self.assertEqual(estimate_credits(SearchOptions())["by_stage"]["company_lookup"]["credits"], 8)
        with mock.patch.dict(os.environ, {"PATHWISE_COMPANY_IDS": "123"}):
            self.assertEqual(estimate_credits(SearchOptions(), query="SWE at Stripe")["by_stage"]["company_lookup"]["credits"], 0)

    def test_estimate_uses_actual_title_and_page_options(self):
        e = estimate_credits(SearchOptions(max_title_variants=3, max_pages=2), query="Google data scientist")
        self.assertEqual(e["title_variants"], 1)                  # data scientist has one search title
        self.assertEqual(e["by_stage"]["people_search"]["credits"], 1 * 2 * 8)
        e = estimate_credits(SearchOptions(enrich="never", max_title_variants=3), query="Google SWE")
        self.assertEqual((e["profile_enrichment"], e["people_search"]), (0, 24))

    def test_estimate_subtracts_cached_lookups(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Config(mode="live", api_key=SYNTHETIC_KEY, cache_dir=d)
            server = FakeSocialFetchServer()
            client = live_test_client(server, config=cfg, use_cache=True)
            with server.installed():
                find_usc_alumni("GOOGLE SWE", client=client)
            e = estimate_credits(SearchOptions(), query="Google SWE", client=CacheOnlyClient(cfg))
            self.assertEqual(e["cached_credits"], 9)              # 2 school searches + 1 resolve
            self.assertEqual(e["estimated_max_after_cache"], e["estimated_max"] - 9)
            self.assertIsNone(e["actual_spend"])
            self.assertFalse(e["account_balance_known"])


class Configuration(unittest.TestCase):
    def test_missing_key_is_safe_configuration_error(self):
        with mock.patch.dict(os.environ, {"PATHWISE_LINKEDIN_MODE": "live", "SOCIALFETCH_API_KEY": ""}):
            r = find_usc_alumni("GOOGLE SWE")
            validate(r)
            self.assertEqual(r["status"], "error")
            self.assertEqual(codes(r), [("config", "not_configured")])
            with self.assertRaises(ConfigError):
                SocialFetchClient(Config())

    def test_status_and_preflight_spend_nothing(self):
        with mock.patch.dict(os.environ, {"PATHWISE_LINKEDIN_MODE": "live", "SOCIALFETCH_API_KEY": SYNTHETIC_KEY}):
            s = provider_status()
            p = preflight("Google SWE")
        self.assertEqual((s["live"], s["key_present"], s["account_balance_known"]), (True, True, False))
        self.assertNotIn(SYNTHETIC_KEY, json.dumps(s) + json.dumps(p))
        self.assertEqual(p["network_calls_made"], 0)
        self.assertTrue(p["ok"])
        self.assertFalse(preflight("Google SWE", options=SearchOptions(max_credits=10), config=Config(
            mode="live", api_key=SYNTHETIC_KEY))["ok"])
        self.assertFalse(preflight("Google SWE", config=Config(mode="live", api_key=None))["configured"])

    def test_raise_for_status_bridges_to_old_exceptions(self):
        r, _, _ = live_run(fail={SCHOOLS: [http(401, "unauthorized")]})
        with self.assertRaises(SocialFetchError) as cm:
            raise_for_status(r)
        self.assertEqual((cm.exception.status, cm.exception.kind), (401, "auth_failed"))
        r, _, _ = live_run(max_credits=1)
        with self.assertRaises(BudgetExceeded):
            raise_for_status(r)
        ok, _, _ = live_run()
        self.assertIs(raise_for_status(ok), ok)


# ============================================================================ secrets

class SecretNonDisclosure(unittest.TestCase):
    def test_key_never_appears_in_output(self):
        echo = f"key={SYNTHETIC_KEY} params={{'title': 'x'}}"
        for fail in ({SCHOOLS: [http(401, "unauthorized", echo=echo)]},
                     {PROFILES: [http(500, None, echo=echo)] * 3},
                     {PEOPLE: [http(400, "bad_request", echo=echo)]}):
            r, server, client = live_run(fail=fail)
            self.assertTrue(server.calls[0]["has_key"])           # the key really was sent to the (fake) server
            blob = json.dumps(r) + repr(client) + repr(client.config) + " ".join(r["warnings"])
            self.assertNotIn(SYNTHETIC_KEY, blob)
            self.assertNotIn("provider message", blob)           # raw provider text is never copied
        try:
            with FakeSocialFetchServer(fail={SCHOOLS: [http(401, "unauthorized", echo=echo)]}).installed():
                live_test_client().search_schools("USC")
        except SocialFetchError as e:
            self.assertNotIn(SYNTHETIC_KEY, str(e))
            self.assertNotIn("params=", str(e))


# ============================================================================ cache

class CacheRoot(unittest.TestCase):
    def setUp(self):
        # resolve(): on macOS the temp dir is a symlink (/var -> /private/var) and Config resolves cache_dir.
        self.tmp = Path(tempfile.mkdtemp()).resolve()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    @contextlib.contextmanager
    def cwd(self, d):
        old = os.getcwd()
        os.chdir(d)
        try:
            yield
        finally:
            os.chdir(old)

    def test_root_does_not_depend_on_cwd(self):
        with mock.patch.dict(os.environ, {"PATHWISE_CACHE_DIR": ""}):
            with self.cwd(self.tmp):
                self.assertEqual(Config().cache_dir, DEFAULT_CACHE_DIR)
            self.assertEqual(Config().cache_dir, DEFAULT_CACHE_DIR)
        self.assertEqual(DEFAULT_CACHE_DIR, PROJECT_ROOT / ".cache" / "socialfetch")
        with self.cwd(self.tmp):
            self.assertEqual(resolve_cache_dir("rel/cache"), (PROJECT_ROOT / "rel" / "cache").resolve())

    def test_live_cache_is_not_nested_twice(self):
        cfg = Config(mode="live", api_key=SYNTHETIC_KEY, cache_dir=self.tmp)
        server = FakeSocialFetchServer()
        client = live_test_client(server, config=cfg, use_cache=True)
        with server.installed():
            client.search_schools("USC")
        self.assertEqual(client.cache.root.resolve(), self.tmp.resolve())
        self.assertFalse((self.tmp / "socialfetch").exists())
        self.assertEqual(len(list(self.tmp.glob("??/*.json"))), 1)

    def test_legacy_nested_entries_are_reused(self):
        legacy = FileCache(self.tmp / "socialfetch")
        legacy.set(SCHOOLS, {"keyword": "USC"}, {"data": {"schools": []}, "meta": {"creditsCharged": 3}})
        cfg = Config(mode="live", api_key=SYNTHETIC_KEY, cache_dir=self.tmp)
        client = live_test_client(FakeSocialFetchServer(), config=cfg, use_cache=True)
        self.assertEqual(client.search_schools("USC"), [])        # no network: the fake isn't installed
        self.assertEqual(client.usage.cache_hits, 1)

    def test_ttls_and_clear(self):
        cfg = Config()
        self.assertEqual((cfg.ttl_search, cfg.ttl_profile, cfg.ttl_lookup), (7 * 86400, 30 * 86400, 365 * 86400))
        c = FileCache(self.tmp, legacy_roots=[self.tmp / "socialfetch"])
        c.set(PEOPLE, {"a": 1}, {"data": {}})
        FileCache(self.tmp / "socialfetch").set(PEOPLE, {"a": 2}, {"data": {}})
        (self.tmp / "keep.json").write_text("{}")                 # not ours: must survive
        self.assertEqual(c.clear(), 2)
        self.assertTrue((self.tmp / "keep.json").exists())
        self.assertIsNone(c.get(PEOPLE, {"a": 1}, 10**9))

    def test_expired_entries_are_ignored_not_deleted(self):
        c = FileCache(self.tmp)
        c.set(PEOPLE, {"a": 1}, {"data": {}})
        self.assertIsNone(c.get(PEOPLE, {"a": 1}, -1))
        self.assertEqual(len(list(self.tmp.glob("??/*.json"))), 1)  # still on disk until --clear-cache

    def test_failed_responses_are_not_cached(self):
        cfg = Config(mode="live", api_key=SYNTHETIC_KEY, cache_dir=self.tmp)
        server = FakeSocialFetchServer(fail={PEOPLE: [http(500, None)] * 3, PROFILES: [raw(b"bad")]})
        client = live_test_client(server, config=cfg, use_cache=True)
        with server.installed():
            find_usc_alumni("GOOGLE SWE", client=client)
        server2 = FakeSocialFetchServer()
        client2 = live_test_client(server2, config=cfg, use_cache=True)
        with server2.installed():
            r = find_usc_alumni("GOOGLE SWE", client=client2)
        self.assertEqual(server2.calls_to(SCHOOLS), 0)            # successful lookups reused
        self.assertEqual(server2.calls_to(PEOPLE), 1)             # the failed search is asked again
        self.assertEqual(r["status"], "ready")

    def test_interrupted_run_is_reused(self):
        cfg = Config(mode="live", api_key=SYNTHETIC_KEY, cache_dir=self.tmp)
        server = FakeSocialFetchServer(fail={PROFILES: [None, None, KeyboardInterrupt()]})
        client = live_test_client(server, config=cfg, use_cache=True)
        with server.installed(), self.assertRaises(KeyboardInterrupt):
            find_usc_alumni("GOOGLE SWE", client=client)
        spent_before = server.credits_charged
        server2 = FakeSocialFetchServer()
        client2 = live_test_client(server2, config=cfg, use_cache=True)
        with server2.installed():
            r = find_usc_alumni("GOOGLE SWE", client=client2)
        self.assertEqual(r["status"], "ready")
        self.assertEqual(server2.calls_to(SCHOOLS) + server2.calls_to(RESOLVE) + server2.calls_to(PEOPLE), 0)
        self.assertEqual(r["stats"]["by_stage"]["profile_enrichment"]["cache_hits"], 2)
        full_cost = live_run()[1].credits_charged
        self.assertEqual(spent_before + server2.credits_charged, full_cost)   # nothing paid twice
        # And a cache-only replay of the finished run costs nothing and needs no key.
        r3 = find_usc_alumni("GOOGLE SWE", client=CacheOnlyClient(cfg))
        self.assertEqual((r3["status"], r3["stats"]["credits_used"], r3["stats"]["matched"]), ("ready", 0, 2))


# ============================================================================ company resolution

class CompanyResolution(unittest.TestCase):
    ORGS = [{"liveOrganizationId": "800001", "name": "Larkspur Capital", "universalName": "larkspur-capital"},
            {"liveOrganizationId": "800002", "name": "Larkspur Capital", "universalName": "larkspur-capital-uk"},
            {"liveOrganizationId": "800003", "name": "Larkspur Capital Advisors", "universalName": "lca"}]

    def test_exact_match_and_reasons(self):
        r = find_usc_alumni("IB Analyst at Larkspur Capital", client=MockSocialFetchClient(Config()))
        cr = r["query"]["company_resolution"]
        self.assertEqual((cr["method"], cr["ids"], cr["ambiguous"]), ("organization_search", ["900005"], False))
        self.assertEqual({c["reason"] for c in cr["candidates"]}, {"exact_name_match", "not_exact_name"})

    def test_ambiguous_exact_names_are_bounded_and_flagged(self):
        client = MockSocialFetchClient(Config())
        client._orgs = self.ORGS
        r = find_usc_alumni("IB Analyst at Larkspur Capital", client=client)
        cr = r["query"]["company_resolution"]
        self.assertTrue(cr["ambiguous"])
        self.assertEqual(cr["ids"], ["800001", "800002"])
        self.assertTrue(any("named exactly" in w for w in r["warnings"]))

    def test_no_exact_match_uses_no_fuzzy_id(self):
        client = MockSocialFetchClient(Config())
        client._orgs = self.ORGS[2:]
        r = find_usc_alumni("IB Analyst at Larkspur Capital", client=client)
        cr = r["query"]["company_resolution"]
        self.assertEqual((cr["ids"], cr["ambiguous"]), ([], True))
        self.assertEqual(cr["candidates"][0]["reason"], "not_exact_name")

    def test_numeric_override_is_bounded(self):
        ids = ",".join(str(100 + i) for i in range(30)) + ",abc"
        with mock.patch.dict(os.environ, {"PATHWISE_COMPANY_IDS": ids}):
            r = find_usc_alumni("GOOGLE SWE", client=MockSocialFetchClient(Config()))
        self.assertEqual(r["query"]["company_resolution"]["method"], "override")
        self.assertEqual(len(r["query"]["company_linkedin_ids"]), 20)

    def test_company_lookup_5xx_is_nonblocking(self):
        r, _, _ = live_run(fail={RESOLVE: [http(503, None)] * 3})
        self.assertEqual(codes(r), [("company_lookup", "upstream_unavailable")])
        self.assertFalse(r["errors"][0]["blocking"])
        self.assertEqual(r["status"], "ready")                    # verified locally; no matches were hidden
        self.assertEqual(r["stats"]["matched"], 2)


# ============================================================================ cohort, timing, coverage

def y(yr, m=None):
    return {"year": yr, "month": m}


def prof(positions, edu_end, edu_start=y(2018, 8)):
    return {"entityId": "ACoT", "fullName": "Timing Test",
            "fullPositions": positions,
            "education": [{"schoolName": "University of Southern California", "degreeName": "MS",
                           "start": edu_start, "end": edu_end}]}


def pos(title, org, start, end=None, etype="Full-time"):
    return {"title": title, "organizationName": org, "organizationSlug": org.lower(), "employmentType": etype,
            "start": start, "end": end, "isCurrent": end is None}


class Timing(unittest.TestCase):
    def build(self, p):
        return build_record(p, canonical_role="software engineer", canonical_company="google", usc_ids=set())

    def test_pre_graduation_start_is_kept_but_elapsed_is_null(self):
        r = self.build(prof([pos("Software Engineer", "Google", y(2019, 6))], y(2020, 5)))
        self.assertIsNone(r["trajectory_summary"]["years_from_graduation_to_target"])
        self.assertEqual(r["target_role"]["start"], "2019-06")                 # not rewritten
        tq = r["trajectory_summary"]["timing_quality"]
        self.assertIn("target_started_before_graduation", tq["flags"])
        self.assertFalse(tq["elapsed_years_usable"])

    def test_precision_flags(self):
        r = self.build(prof([pos("Software Engineer", "Google", y(2022))], y(2020)))
        tq = r["trajectory_summary"]["timing_quality"]
        self.assertEqual(set(tq["flags"]), {"graduation_year_only", "target_start_year_only"})
        self.assertEqual(r["target_role"]["start_precision"], "year")
        self.assertEqual(r["trajectory_summary"]["years_from_graduation_to_target"], 1.7)

    def test_missing_graduation(self):
        r = self.build(prof([pos("Software Engineer", "Google", y(2022, 1))], None, None))
        self.assertIn("graduation_missing", r["trajectory_summary"]["timing_quality"]["flags"])
        self.assertIsNone(r["trajectory_summary"]["years_from_graduation_to_target"])
        self.assertFalse(r["data_quality"]["supports_patterns"])


class CohortAndCoverage(unittest.TestCase):
    def test_finance_fixture(self):
        r = find_usc_alumni("Investment Banking Analyst at Larkspur Capital", client=MockSocialFetchClient(Config()))
        validate(r)
        self.assertEqual([a["person"]["full_name"] for a in r["alumni"]], ["Riley Santos"])
        self.assertEqual(r["stats"]["excluded"].get("current_intern"), 1)      # Casey: current summer analyst
        a = r["alumni"][0]
        self.assertEqual([i["title"] for i in a["usc"]["internships"]], ["Investment Banking Summer Analyst"])
        self.assertTrue(a["trajectory_summary"]["returned_to_internship_company"])
        self.assertEqual(r["query"]["cohort"], "full_time")

    def test_intern_is_a_separate_cohort(self):
        r = find_usc_alumni("Investment Banking Summer Analyst at Larkspur Capital",
                            client=MockSocialFetchClient(Config()))
        self.assertEqual(r["query"]["cohort"], "internship")
        self.assertEqual([a["person"]["full_name"] for a in r["alumni"]], ["Casey Morgan"])

    def test_mock_coverage_warnings_are_accurate(self):
        for q, company, role in [("SWE at Netflix", False, False), ("Google PM", True, True),
                                 ("Google data scientist", True, False), ("IB analyst at Larkspur Capital", True, True),
                                 ("SWE at Amazon", False, False)]:
            with self.subTest(q=q):
                r = find_usc_alumni(q, client=MockSocialFetchClient(Config()))
                self.assertEqual((r["mock_coverage"]["company_in_fixtures"], r["mock_coverage"]["role_in_fixtures"]),
                                 (company, role))
                self.assertEqual(any(w.startswith("Mock mode") for w in r["warnings"]), not role)
        self.assertNotIn("mock_coverage", live_run()[0])


# ============================================================================ handoff fixtures

class ContractFixtures(unittest.TestCase):
    DIR = ROOT / "examples" / "contract"
    EXPECT = {"ready.json": "ready", "partial_blocked_enrichment.json": "partial",
              "empty_no_coverage.json": "empty", "error_auth.json": "error"}

    def test_fixtures_validate_and_match_status(self):
        for name, status in self.EXPECT.items():
            with self.subTest(name=name):
                data = json.loads((self.DIR / name).read_text())
                validate(data)
                self.assertEqual(data["status"], status)
        partial = json.loads((self.DIR / "partial_blocked_enrichment.json").read_text())
        self.assertTrue(partial["alumni"] and partial["search_only_candidates"])
        err = json.loads((self.DIR / "error_auth.json").read_text())
        self.assertEqual(err["errors"][0]["code"], "auth_failed")

    def test_fixtures_are_current(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("mcf", ROOT / "tools" / "make_contract_fixtures.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        for name, result in mod.build().items():
            with self.subTest(name=name):
                self.assertEqual(json.loads((self.DIR / name).read_text()), json.loads(json.dumps(result)))

    def test_legacy_example_validates(self):
        validate(json.loads((ROOT / "examples" / "google_swe.mock.json").read_text()))


if __name__ == "__main__":
    unittest.main()
