"""Regression tests for the confirmed parsing/matching problems (tasks 1-3):

- bounded heading/category parsing (mixed headings, labeled lines, hobbies out)
- three experience layouts + ambiguity handling (never blank invented roles)
- bullet association until the next role boundary (incl. bullets after dates)
- generated PDF/DOCX fixtures
- token-boundary skill matching with reviewed aliases, no fuzzy matching
- explicit bullet-only skills; claims never inflate evidence tier
- missing-evidence semantics and non-overlapping assessments
"""

import io
import json
from datetime import date

import career_profile as pf
import resume as resume_mod

AS_OF = date(2026, 12, 1)


def _parse(text):
    return pf.normalize_input(text, provenance=pf.PROVENANCE_RESUME, as_of=AS_OF)


# --- generated file fixtures -----------------------------------------------------


def _make_pdf(lines: list[str]) -> bytes:
    """Minimal one-page PDF (no external generator): Helvetica text lines."""
    parts = ["BT", "/F1 11 Tf", "72 720 Td", "14 TL"]
    for i, line in enumerate(lines):
        text = line.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
        parts.append(("T* " if i else "") + f"({text}) Tj")
    parts.append("ET")
    content = "\n".join(parts).encode("latin-1", "replace")
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        (b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R"
         b"/Resources<</Font<</F1 5 0 R>>>>>>"),
        b"<</Length " + str(len(content)).encode() + b">>stream\n" + content + b"\nendstream",
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode() + b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (f"trailer\n<</Size {len(objects) + 1}/Root 1 0 R>>\n"
            f"startxref\n{xref}\n%%EOF").encode()
    return bytes(out)


def _make_docx(lines: list[str]) -> bytes:
    from docx import Document

    document = Document()
    for line in lines:
        document.add_paragraph(line)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


RESUME_LINES = [
    "Maya Chen",
    "SKILLS AND INTERESTS",
    "Python, SQL, Tableau",
    "Interests: chess, photography",
    "Languages: Spanish - fluent",
    "EXPERIENCE",
    "Data Analyst, Acme Labs",
    "San Francisco, CA",
    "Jun 2019 - Mar 2022",
    "- Built ETL pipelines in Python lifting coverage 23%",
    "Senior Data Analyst (Mar 2022 - present)",
    "Acme Labs",
    "- Weekly SQL reporting for the revenue team",
]


def test_pdf_and_docx_fixtures_parse_identically():
    """Generated PDF and DOCX résumés must extract the same career facts."""
    facts = []
    for payload in (_make_pdf(RESUME_LINES), _make_docx(RESUME_LINES)):
        result = resume_mod.parse_resume_bytes("resume", payload, as_of=AS_OF)
        assert result["status"] == "ok", result
        profile = result["profile"]
        facts.append((
            [s["name"] for s in profile["skills"]],
            [(r["title"], r["company"], r.get("location", ""), r["start"], r["end"])
             for r in profile["experiences"]],
            [l["name"] for l in profile.get("languages") or []],
        ))
    assert facts[0] == facts[1], "PDF and DOCX must agree"
    skills, roles, languages = facts[0]
    assert "Python" in skills and "SQL" in skills and "Tableau" in skills
    assert "chess" not in [s.lower() for s in skills]  # hobbies stay out
    assert languages and languages[0] == "Spanish"
    assert ("Data Analyst", "Acme Labs", "San Francisco, CA", "Jun 2019", "Mar 2022") in roles


def test_unsupported_format_is_structured_not_a_parse():
    result = resume_mod.parse_resume_bytes("resume.bin", b"\x00\x01\x02", as_of=AS_OF)
    assert result["status"] == "unsupported"


# --- task 1: bounded heading / category parsing -----------------------------------


def test_mixed_skills_and_interests_heading_yields_skills_with_warning():
    result = _parse("Maya Chen\nSKILLS AND INTERESTS\nPython, SQL, Tableau\n"
                    "Interests: chess, photography")
    profile = result["profile"]
    assert [s["name"] for s in profile["skills"]] == ["Python", "SQL", "Tableau"]
    assert not any(s["name"].lower() in ("chess", "photography") for s in profile["skills"])
    assert any("mixes categories" in w for w in result["warnings"]), result["warnings"]


def test_labeled_lines_keep_categories_distinct():
    result = _parse("Skills: Python, SQL\nLanguages: English, Mandarin\n"
                    "Interests: chess\nCertifications: CompTIA Data+, 2024")
    profile = result["profile"]
    assert [s["name"] for s in profile["skills"]] == ["Python", "SQL"]
    assert [l["name"] for l in profile["languages"]] == ["English", "Mandarin"]
    cert = profile["certifications"][0]
    assert cert["name"] == "CompTIA Data+" and cert["year"] == "2024"
    assert not profile["experiences"], "labeled category lines are not roles"


def test_bare_technical_label_is_stripped_and_evidence_is_merged():
    text = """MORGAN VALE — SYNTHETIC QA PROFILE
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
"""
    profile = _parse(text)["profile"]
    assert [skill["name"] for skill in profile["skills"]] == [
        "Python", "Java", "SQL", "Git", "Linux", "Docker", "Kubernetes"
    ]
    python = next(skill for skill in profile["skills"] if skill["name"] == "Python")
    assert python["tier"] == "demonstrated"
    assert {item["level"] for item in python["evidence"]} >= {"mentioned", "demonstrated"}
    assert {item["source"] for item in python["evidence"]} == {"resume"}


def test_technical_label_variants_remain_bounded():
    for text in (
        "technical: Python, SQL",
        "  TECHNICAL : Python, SQL",
        "• Technical: Python, SQL",
        "Technical Skills: Python, SQL",
    ):
        assert [s["name"] for s in _parse(text)["profile"]["skills"]] == ["Python", "SQL"]
    profile = _parse("Programming Languages: Python, Java\nSpoken Languages: English, Spanish")["profile"]
    assert [s["name"] for s in profile["skills"]] == ["Python", "Java"]
    assert [language["name"] for language in profile["languages"]] == ["English", "Spanish"]


def test_proficiency_stays_a_claim_never_demonstrated():
    result = _parse("Skills: Python (expert), SQL - advanced")
    for skill in result["profile"]["skills"]:
        assert skill["tier"] == "mentioned"  # a listed proficiency is a CLAIM
        assert skill["level"] <= 1  # never inflates to applied/demonstrated levels
    claims = " ".join(item.get("detail", "") for s in result["profile"]["skills"]
                      for item in s["evidence"])
    assert "expert" in claims and "advanced" in claims


def test_additional_information_never_becomes_skills():
    result = _parse("Skills: Python\nAdditional Information: Available for relocation, "
                    "visa sponsorship not required")
    assert [s["name"] for s in result["profile"]["skills"]] == ["Python"]


def test_heading_normalization_case_ampersand_colons():
    result = _parse("SKILLS & TOOLS\nPython, Go\n\nCORE SKILLS:\nSQL")
    names = {s["name"] for s in result["profile"]["skills"]}
    assert {"Python", "Go", "SQL"} <= names


# --- task 2: three experience layouts ---------------------------------------------


def test_layout_a_inline_title_company_dates():
    result = _parse("EXPERIENCE\nData Analyst, Acme Labs (Jun 2019 - Mar 2022)\n"
                    "- Built ETL pipelines in Python")
    role = result["profile"]["experiences"][0]
    assert (role["title"], role["company"]) == ("Data Analyst", "Acme Labs")
    assert role["start"] == "Jun 2019" and role["end"] == "Mar 2022"
    assert role["achievements"] and "Python" in role["skills"]


def test_layout_b_title_company_then_dates():
    result = _parse("EXPERIENCE\nData Analyst, Acme Labs\nJun 2019 - Mar 2022\n"
                    "- Wrote Python models")
    role = result["profile"]["experiences"][0]
    assert (role["title"], role["company"]) == ("Data Analyst", "Acme Labs")
    assert role["achievements"], "bullets before the dates stay with the role"


def test_layout_c_company_location_then_title_dates():
    result = _parse("EXPERIENCE\nAcme Labs\nSan Francisco, CA\nData Analyst\n"
                    "2019 - 2021\n- Wrote SQL models")
    role = result["profile"]["experiences"][0]
    assert (role["title"], role["company"]) == ("Data Analyst", "Acme Labs")
    assert role["location"] == "San Francisco, CA"  # location preserved, never company=CA
    assert role["achievements"] and "SQL" in role["skills"]


def test_bare_date_range_is_reviewable_not_a_blank_role():
    result = _parse("EXPERIENCE\n2019 - 2021")
    assert result["profile"]["experiences"] == []  # no blank invented role
    assert any("could not be matched" in w for w in result["warnings"])


def test_bullets_associate_until_next_role_boundary():
    result = _parse("EXPERIENCE\nAnalyst, Acme Labs\n2019 - 2021\n- Built Python dashboards\n"
                    "- Wrote SQL models\nManager, Beta LLC\n2021 - 2023\n- Hired two analysts")
    roles = result["profile"]["experiences"]
    assert len(roles) == 2
    assert "Python" in " ".join(a["text"] for a in roles[0]["achievements"])
    assert not any("Analyst" in a["text"] for a in roles[1]["achievements"])
    assert "SQL" in [s["name"] for s in result["profile"]["skills"]]


def test_ordinary_unquantified_achievements_are_retained():
    result = _parse("EXPERIENCE\nAnalyst, Acme Labs\n2019 - 2021\n- Ran the weekly revenue review")
    achievements = result["profile"]["experiences"][0]["achievements"]
    assert achievements and achievements[0]["quantified"] is False
    assert "revenue review" in achievements[0]["text"]


def test_multi_role_line_with_then_separator():
    result = _parse("Data Analyst at Acme Labs 2019-2021, then "
                    "Senior Data Analyst at Acme Labs 2021-present")
    roles = result["profile"]["experiences"]
    assert [(r["title"], r["company"]) for r in roles] == [
        ("Data Analyst", "Acme Labs"), ("Senior Data Analyst", "Acme Labs")]


# --- task 3: token-boundary matching, aliases, assessments ------------------------


def test_false_match_controls():
    assert pf._skills_in_text("Led the Government analytics team", ["Go"]) == []
    assert pf._skills_in_text("Improved Communication across teams", ["C"]) == []
    assert pf._skills_in_text("Led go-to-market strategy", ["Go"]) == []
    assert pf._skills_in_text("Wrote a compiler in C", ["C"]) == ["C"]
    assert pf._skills_in_text("Built the service in Go", ["Go"]) == ["Go"]


def test_bullet_only_explicit_skill_is_recognized():
    result = _parse("EXPERIENCE\nAnalyst, Acme Labs\n2019 - 2021\n"
                    "- Built dashboards in Python and SQL")
    names = [s["name"] for s in result["profile"]["skills"]]
    assert {"Python", "SQL"} <= set(names)
    tiers = {s["name"]: s["tier"] for s in result["profile"]["skills"]}
    assert tiers["Python"] == "applied"  # used in a role bullet, not just listed


def test_dcf_supports_narrow_evidence_never_broad_modeling():
    assessments = pf.assess_skills("Built DCF valuation models in Excel")
    names = {a["name"] for a in assessments}
    assert "DCF analysis" in names and "Excel" in names
    assert "Financial modeling" not in names  # Excel/DCF never imply broad modeling
    dcfs = [a for a in assessments if a["name"] == "DCF analysis"]
    assert dcfs[0]["match_type"] == "alias" and dcfs[0]["matched_on"].lower() == "dcf"


def test_assessments_are_structured_and_non_overlapping():
    text = "Used Python and SQL; ported a C service to C++ for speed"
    assessments = pf.assess_skills(text)
    spans = sorted((a["span"]["start"], a["span"]["end"]) for a in assessments)
    for i in range(len(spans) - 1):
        assert spans[i][1] <= spans[i + 1][0], f"overlapping spans: {spans}"
    names = {a["name"] for a in assessments}
    assert {"Python", "SQL", "C", "C++"} <= names
    for assessment in assessments:
        assert set(assessment) >= {"name", "matched_on", "match_type", "span", "excerpt"}


def test_missing_evidence_semantics_survive_thin_profiles():
    import scoring

    profile = pf.normalize_input(
        json.dumps({"name": "Thin", "skills": ["Excel"],
                    "experiences": [{"title": "Analyst", "company": "Acme",
                                     "start": "2024-01", "end": "present"}]}),
        provenance=pf.PROVENANCE_USER, as_of=AS_OF)["profile"]
    benchmark = {"role": "Data Scientist", "provider": "O*NET Web Services v2",
                 "title": "Data Scientist", "onet_code": "15-2051.00",
                 "core_skills": [{"name": "Machine Learning", "importance": 80,
                                  "required_level": 3}],
                 "job_zone": 4, "unavailable_fields": [], "benchmark_quality": 0.9}
    analysis = scoring.analyze(profile, benchmark, as_of=AS_OF)
    gap = analysis["gaps"][0]
    assert gap["gap_type"] == "missing_evidence"  # absence on a thin résumé != inability
    assert gap["relevance"] == 80.0 and gap["support"] == 0 and gap["match"] == "absent"
