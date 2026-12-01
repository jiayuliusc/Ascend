"""Run: python -m unittest discover -s tests   (no API key, no network, no credits)."""
import json
import tempfile
import unittest
from pathlib import Path

from pathwise_linkedin import (
    Config,
    MockSocialFetchClient,
    SearchOptions,
    estimate_credits,
    find_usc_alumni,
)
from pathwise_linkedin.cache import FileCache
from pathwise_linkedin.client import BudgetExceeded, SocialFetchClient
from pathwise_linkedin.extract import split_activities
from pathwise_linkedin.normalize import canon_company, is_usc, match_title, parse_query
from pathwise_linkedin.pipeline import dedupe_key

SCHEMA = json.loads((Path(__file__).parents[1] / "schema" / "alumni_result.schema.json").read_text())


def run(q="GOOGLE SWE", **opts):
    return find_usc_alumni(q, client=MockSocialFetchClient(Config()), options=SearchOptions(**opts))


class Normalization(unittest.TestCase):
    def test_parse_query_variants(self):
        for q in ["GOOGLE SWE", "swe at google", "Software Engineer, Google", "SWE @ Google"]:
            p = parse_query(q)
            self.assertEqual((p.canonical_role, p.canonical_company), ("software engineer", "google"), q)
        self.assertEqual(parse_query("Meta PM").canonical_role, "product manager")
        with self.assertRaises(ValueError):
            parse_query("astronaut")

    def test_titles(self):
        ok = {"Software Engineer": "exact", "Software Developer": "exact", "Sr. SWE": "level_variant",
              "Software Engineer III, Ads": "level_variant", "Staff Software Engineer (ML)": "level_variant",
              "SDE II": "level_variant"}
        for t, want in ok.items():
            self.assertEqual(match_title(t, "software engineer"), want, t)
        for t in ["Software Engineering Manager", "Software Engineer Intern", "Product Manager",
                  "Engineering Manager", "Recruiter, Software Engineering"]:
            self.assertIsNone(match_title(t, "software engineer"), t)

    def test_usc_matching(self):
        yes = ["University of Southern California", "USC", "USC Viterbi School of Engineering", "USC Marshall School of Business"]
        no = ["University of South Carolina", "USC Upstate", "University of the Sunshine Coast", "UCLA",
              "Vanguard University of Southern California"]
        for n in yes:
            self.assertTrue(is_usc({"schoolName": n}, set()), n)
        for n in no:
            self.assertFalse(is_usc({"schoolName": n}, set()), n)
        self.assertTrue(is_usc({"schoolName": "Some Odd Name", "schoolId": 42}, {"42"}))

    def test_company(self):
        self.assertEqual(canon_company("Google LLC"), "google")
        self.assertEqual(canon_company("Facebook"), "meta")

    def test_activities_split(self):
        self.assertEqual(split_activities("Activities and societies: ACM, Trojan Robotics; HackSC • ACM"),
                         ["ACM", "Trojan Robotics", "HackSC"])

    def test_degree_and_courses(self):
        from pathwise_linkedin.extract import course_looks_usc, degree_rank
        self.assertGreater(degree_rank("Master of Science - MS"), degree_rank("B.S. Computer Science"))
        self.assertGreater(degree_rank("Master's degree"), degree_rank("Bachelor's degree"))
        self.assertTrue(course_looks_usc("Data Structures", "CSCI104"))
        self.assertTrue(course_looks_usc("CSCI 570 Analysis of Algorithms", None))
        self.assertFalse(course_looks_usc("CS5670 Computer Vision", None))
        self.assertIsNone(course_looks_usc("Software Engineering", None))

    def test_dedupe_key(self):
        self.assertEqual(dedupe_key({"profileUrl": "https://www.linkedin.com/in/Foo-Bar/?x=1"}), "h:foo-bar")
        self.assertEqual(dedupe_key({"entityId": "ACo1", "handle": "x"}), "e:ACo1")


class Pipeline(unittest.TestCase):
    def test_google_swe_mock(self):
        r = run()
        names = [a["person"]["full_name"] for a in r["alumni"]]
        self.assertCountEqual(names, ["Maya Chen", "Daniel Okafor"])
        ex = r["stats"]["excluded"]
        self.assertGreater(ex["duplicate"], 0)       # same people came back for 2 title variants
        self.assertEqual(ex["not_usc"], 1)           # South Carolina alum
        self.assertEqual(ex["not_in_target_role"], 4)  # PM, manager, intern, ex-Googler

    def test_ids_sent_to_api_are_numeric(self):
        r = run()
        self.assertEqual(r["query"]["company_linkedin_ids"], ["900001"])
        self.assertTrue(all(i.isdigit() for i in r["query"]["school"]["linkedin_school_ids"]))
        self.assertNotIn("100002", r["query"]["school"]["linkedin_school_ids"])  # South Carolina
        self.assertEqual(run("SWE at Google", include_subsidiaries=True)["query"]["company_linkedin_ids"],
                         ["900001", "900002"])
        self.assertEqual(run("SWE at Stripe")["query"]["company_linkedin_ids"], ["900004"])  # org-search path

    def test_usc_era_vs_after(self):
        maya = next(a for a in run()["alumni"] if a["person"]["full_name"] == "Maya Chen")
        during = [x["title"] for x in maya["usc"]["experiences_during_usc"]]
        self.assertIn("Software Engineering Intern", during)
        self.assertNotIn("Software Engineer III", during)   # the full-time job is after USC
        self.assertTrue(maya["trajectory_summary"]["had_research_during_usc"])
        self.assertTrue(maya["trajectory_summary"]["returned_to_internship_company"])
        self.assertIn("Trojan Robotics", maya["usc"]["clubs_and_activities"])
        self.assertEqual(maya["usc"]["courses_attribution"], "usc")
        dan = next(a for a in run()["alumni"] if a["person"]["full_name"] == "Daniel Okafor")
        self.assertEqual(dan["trajectory_summary"]["companies_before_target"], ["Amazon"])

    def test_options(self):
        names = [a["person"]["full_name"] for a in run(require_current=False)["alumni"]]
        self.assertIn("Sam Patel", names)
        self.assertEqual(run(max_profiles=1)["stats"]["matched"], 1)

    def test_schema(self):
        try:
            import jsonschema
        except ImportError:
            self.skipTest("pip install jsonschema to validate")
        jsonschema.validate(run(), SCHEMA)


class YearOnlyDates(unittest.TestCase):
    def test_year_only_graduation_does_not_swallow_the_dream_job(self):
        from pathwise_linkedin.extract import build_record
        y = lambda yr, m=None: {"year": yr, "month": m}
        prof = {"entityId": "ACoX", "fullName": "Test Person",
                "fullPositions": [
                    {"title": "Software Engineer Intern", "organizationName": "FunPins", "employmentType": "Internship",
                     "start": y(2021, 6), "end": y(2021, 8), "isCurrent": False},
                    {"title": "Software Engineer", "organizationName": "Google", "organizationSlug": "google",
                     "start": y(2022, 7), "end": None, "isCurrent": True}],
                "education": [{"schoolName": "University of Southern California", "degreeName": "Master's degree",
                               "start": y(2020, 1), "end": y(2022)}]}
        r = build_record(prof, canonical_role="software engineer", canonical_company="google", usc_ids=set())
        during = [x["company"] for x in r["usc"]["experiences_during_usc"]]
        self.assertEqual(during, ["FunPins"])
        self.assertIn("Google", [x["company"] for x in r["after_usc"]["experiences"]])
        self.assertEqual(r["trajectory_summary"]["usc_graduation"], "2022")
        self.assertEqual(r["trajectory_summary"]["usc_graduation_precision"], "year")
        self.assertGreaterEqual(r["trajectory_summary"]["years_from_graduation_to_target"], 0)


class PartialResults(unittest.TestCase):
    def test_402_on_profile_keeps_earlier_matches(self):
        from pathwise_linkedin.client import SocialFetchError

        class PaywallAfterOne(MockSocialFetchClient):
            n = 0
            def get_profile(self, **kw):
                PaywallAfterOne.n += 1
                if PaywallAfterOne.n > 1:
                    raise SocialFetchError(402, "payment_history_required", "free tier profile limit")
                return super().get_profile(**kw)

        r = find_usc_alumni("GOOGLE SWE", client=PaywallAfterOne(Config()), options=SearchOptions())
        full = [a for a in r["alumni"] if not a["data_quality"]["partial"]]
        partial = [a for a in r["alumni"] if a["data_quality"]["partial"]]
        self.assertEqual(len(full), 1)
        # Remaining search hits whose headline matches the role+company are kept as partial records.
        self.assertGreater(len(partial), 0)
        for a in partial:
            self.assertFalse(a["data_quality"]["enriched_with_full_profile"])
            self.assertEqual(a["trajectory_summary"]["timing_quality"], "no_graduation_date")
            self.assertEqual(set(a), set(full[0]))  # same shape as a full record
        self.assertEqual(r["errors"][0]["code"], "payment_history_required")
        self.assertIn("profile lookups", r["errors"][0]["message"])
        self.assertEqual(r["stats"]["partial_records"], len(partial))
        jsonschema = __import__("jsonschema")
        jsonschema.validate(r, SCHEMA)

    def test_partial_record_requires_matching_headline(self):
        from pathwise_linkedin.extract import build_partial_record
        ok = build_partial_record({"entityId": "A", "firstName": "Sam", "headline": "Software Engineer at Google"},
                                  canonical_role="software engineer", canonical_company="google")
        self.assertEqual(ok["target_role"]["company"], "Google")
        for headline in ["Student @ USC Marshall School of Business", "Software Engineer at Meta", "Google", ""]:
            self.assertIsNone(build_partial_record({"entityId": "B", "headline": headline},
                                                   canonical_role="software engineer", canonical_company="google"),
                              headline)


class CompanyWideScope(unittest.TestCase):
    def test_school_filter_off_includes_other_schools(self):
        usc = run("GOOGLE SWE")
        wide = run("GOOGLE SWE", school_filter=False)
        self.assertEqual(usc["query"]["scope"], "usc")
        self.assertEqual(wide["query"]["scope"], "company")
        self.assertGreater(len(wide["alumni"]), len(usc["alumni"]))
        self.assertTrue(all(a["school_match"] == "usc" for a in usc["alumni"]))
        other = [a for a in wide["alumni"] if a["school_match"] == "other"]
        self.assertTrue(other)
        self.assertNotEqual(other[0]["usc"]["degrees"][0]["school_name"], "University of Southern California")
        self.assertEqual(wide["query"]["school"]["linkedin_school_ids"], [])  # no school lookup credits spent


class ErrorsAndTiming(unittest.TestCase):
    def test_error_messages_are_specific(self):
        from pathwise_linkedin.client import SocialFetchError
        cases = {(401, "unauthorized"): "API key", (402, "insufficient_credits"): "out of credits",
                 (429, "rate_limited"): "too many requests", (503, "server_error"): "trouble on their end",
                 (0, "network_error"): "reach SocialFetch"}
        for (status, code), needle in cases.items():
            d = SocialFetchError(status, code, "x", endpoint="/v2/linkedin/profiles").to_dict()
            self.assertIn(needle, d["message"], code)
            self.assertEqual(d["http_status"], status)
        self.assertTrue(SocialFetchError(401, "unauthorized", "x").blocking)
        self.assertFalse(SocialFetchError(503, "server_error", "x").blocking)

    def test_timing_quality(self):
        from pathwise_linkedin.extract import timing_quality_for
        self.assertEqual(timing_quality_for("2026-05", -0.3), "start_before_graduation")
        self.assertEqual(timing_quality_for(None, None), "no_graduation_date")
        self.assertEqual(timing_quality_for("2022", 1.0), "ok")

    def test_mock_no_coverage_warning(self):
        r = find_usc_alumni("Investment Banking Analyst at Lincoln International",
                            client=MockSocialFetchClient(Config()), options=SearchOptions())
        self.assertEqual(r["alumni"], [])
        self.assertTrue(any("Mock mode only has sample alumni" in w for w in r["warnings"]))

    def test_cache_path_independent_of_cwd(self):
        import os

        from pathwise_linkedin.config import PACKAGE_ROOT
        here = os.getcwd()
        try:
            os.chdir(tempfile.gettempdir())
            self.assertEqual(Config().cache_dir, PACKAGE_ROOT / ".cache")
            c = SocialFetchClient(Config(api_key="sfk_test"))
            self.assertEqual(c.cache.root, PACKAGE_ROOT / ".cache" / "socialfetch")  # not .../socialfetch/socialfetch
        finally:
            os.chdir(here)

    def test_key_never_leaks(self):
        from pathwise_linkedin.client import SocialFetchError
        key = "sfk_test_fixture"
        cfg = Config(api_key=key)
        self.assertNotIn(key, json.dumps(cfg.key_status()))
        c = SocialFetchClient(cfg, max_credits=0)
        with self.assertRaises(BudgetExceeded) as ctx:
            c.get_profile(handle="someone")
        self.assertNotIn(key, str(ctx.exception))
        self.assertNotIn(key, json.dumps(SocialFetchError(401, "unauthorized", "bad key").to_dict()))

    def test_bad_key_format_rejected(self):
        from pathwise_linkedin.config import ConfigError
        with self.assertRaises(ConfigError):
            SocialFetchClient(Config(api_key="not-a-key"))

    def test_estimate_mentions_free_tier(self):
        self.assertEqual(estimate_credits(SearchOptions())["free_tier_profile_lookups"], 5)


class LiveClientSafety(unittest.TestCase):
    def test_requires_key(self):
        with self.assertRaises(RuntimeError):
            SocialFetchClient(Config(api_key=None))

    def test_budget_blocks_before_network(self):
        c = SocialFetchClient(Config(api_key="sfk_test_not_real"), max_credits=2, use_cache=False)
        with self.assertRaises(BudgetExceeded):
            c.search_people(title="Software Engineer")   # 8 credits > 2, so no request is sent
        self.assertEqual(c.usage.api_calls, 0)

    def test_cache_hit_skips_network(self):
        with tempfile.TemporaryDirectory() as d:
            cache = FileCache(Path(d))
            body = {"data": {"lookupStatus": "found", "profile": {"handle": "x"}}, "meta": {"creditsCharged": 5}}
            cache.set("/v2/linkedin/profiles", {"handle": "x"}, body)
            c = SocialFetchClient(Config(api_key="sfk_test_not_real"), max_credits=0, cache=cache)
            self.assertEqual(c.get_profile(handle="x"), {"handle": "x"})
            self.assertEqual((c.usage.cache_hits, c.usage.credits_used), (1, 0))

    def test_estimate(self):
        self.assertEqual(estimate_credits(SearchOptions())["max_total"], 6 + 3 + 16 + 50)


if __name__ == "__main__":
    unittest.main()
