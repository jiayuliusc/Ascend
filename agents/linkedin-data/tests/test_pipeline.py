"""Run: python -m unittest discover -s tests   (no API key, no network, no credits)."""
import offline  # noqa: F401  (must be first: hermetic env + network guard)

import json
import tempfile
import unittest
from pathlib import Path

from pathwise_linkedin import Config, MockSocialFetchClient, SearchOptions, estimate_credits, find_usc_alumni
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
        self.assertEqual(ex["not_in_target_role"], 3)  # PM, manager, ex-Googler
        self.assertEqual(ex["current_intern"], 1)      # a current intern is not in a full-time cohort
        self.assertEqual(r["status"], "ready")
        self.assertEqual(r["errors"], [])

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

    def test_company_wide_mode_includes_other_schools_and_labels_them(self):
        r = run(school_filter=False)
        alex = next(a for a in r["alumni"] if a["person"]["full_name"] == "Alex Rivera")
        self.assertEqual(alex["school_match"], "other")
        self.assertEqual(alex["verification"]["usc"], "not_required")
        self.assertEqual(alex["usc"]["degrees"][0]["school_name"], "University of South Carolina")
        self.assertEqual(r["query"]["school"]["linkedin_school_ids"], [])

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
        self.assertEqual(r["stats"]["excluded"]["profile_fetch_blocked"], 1)
        self.assertGreater(r["stats"]["excluded"]["not_checked"], 0)
        self.assertTrue(any("Stopped fetching profiles" in w for w in r["warnings"]))
        self.assertEqual(r["status"], "partial")
        self.assertEqual(r["stats"]["matched"], 1)
        self.assertGreater(r["stats"]["search_only"], 0)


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
        # Known company (curated slug): 2 school searches + 1 resolve + 2 searches + 10 profiles.
        self.assertEqual(estimate_credits(SearchOptions(), query="Google SWE")["max_total"], 6 + 3 + 16 + 50)
        # Unknown company is priced as an 8-credit organization search, not a 3-credit resolve.
        self.assertEqual(estimate_credits(SearchOptions())["max_total"], 6 + 8 + 16 + 50)


if __name__ == "__main__":
    unittest.main()
