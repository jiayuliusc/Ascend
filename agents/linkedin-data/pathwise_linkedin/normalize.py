"""Role / company / school normalization.

Turns messy user input ("GOOGLE SWE", "swe @ google", "Software Engineer, Google") and messy LinkedIn
titles ("Sr. Software Engineer II", "SWE III, Search Infra") into comparable canonical forms.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# --------------------------------------------------------------------------------------------
# Roles
# --------------------------------------------------------------------------------------------

# canonical role -> (aliases a user might type, title strings to send to the API's single-title filter)
ROLE_FAMILIES: dict[str, dict[str, list[str]]] = {
    "software engineer": {
        "aliases": ["swe", "sde", "software engineer", "software developer", "software development engineer",
                    "software dev", "developer", "programmer"],
        "search_titles": ["Software Engineer", "Software Development Engineer", "Software Developer"],
    },
    "product manager": {
        "aliases": ["pm", "product manager", "apm", "associate product manager", "product owner"],
        "search_titles": ["Product Manager", "Associate Product Manager"],
    },
    "data scientist": {
        "aliases": ["ds", "data scientist", "data science"],
        "search_titles": ["Data Scientist"],
    },
    "machine learning engineer": {
        "aliases": ["mle", "ml engineer", "machine learning engineer", "ai engineer"],
        "search_titles": ["Machine Learning Engineer", "ML Engineer"],
    },
    "data engineer": {"aliases": ["de", "data engineer"], "search_titles": ["Data Engineer"]},
    "product designer": {
        "aliases": ["ux designer", "product designer", "ui/ux designer", "ux/ui designer"],
        "search_titles": ["Product Designer", "UX Designer"],
    },
    "investment banking analyst": {
        "aliases": ["ib analyst", "investment banking analyst", "ibd analyst"],
        "search_titles": ["Investment Banking Analyst"],
    },
    "consultant": {
        "aliases": ["consultant", "management consultant", "business analyst", "associate consultant"],
        "search_titles": ["Consultant", "Business Analyst"],
    },
}

# Title-token canonicalization applied to *LinkedIn* titles before matching.
_TITLE_SUBS = [
    (r"\bsr\.?\b", "senior"), (r"\bjr\.?\b", "junior"),
    (r"\bswe\b", "software engineer"), (r"\bsde\b", "software development engineer"),
    (r"\bmle\b", "machine learning engineer"), (r"\bml\b", "machine learning"),
    (r"\bapm\b", "associate product manager"), (r"\beng\b", "engineer"),
    (r"\bdev\b", "developer"), (r"\bmgr\b", "manager"),
    (r"software development engineer", "software engineer"),
    (r"software developer", "software engineer"),
]

# Level / seniority words that do NOT change the role ("Senior SWE" is still a SWE).
_LEVEL_WORDS = r"(senior|junior|staff|principal|distinguished|tech lead|lead|associate|entry level|new grad|" \
               r"[ivx]{1,4}|l\d|level \d|\d)"

# Words that DO change the role: a "Software Engineering Manager" is not a SWE.
_ROLE_BREAKERS = ["manager", "director", "head of", "vp", "vice president", "recruiter", "sourcer",
                  "intern", "internship", "co-op", "student", "apprentice", "test engineer", "sdet",
                  "support", "sales", "solutions", "program manager", "technical writer"]

INTERN_PAT = re.compile(r"\b(intern|internship|co-?op|summer analyst|summer associate|extern)\b", re.IGNORECASE)


def clean(s: str | None) -> str:
    s = (s or "").lower()
    s = re.sub(r"[^\w\s/&+.-]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def canon_title(title: str | None) -> str:
    t = re.sub(r"\(.*?\)|\[.*?\]", " ", (title or "").lower())  # "Software Engineer (ML)"
    t = re.split(r",|\s[-\u2013\u2014|]\s|\s@\s|\sat\s", t)[0]      # "SWE, Search" / "SWE at Google"
    t = clean(t)
    for pat, rep in _TITLE_SUBS:
        t = re.sub(pat, rep, t)
    return re.sub(r"\s+", " ", t).strip()


def resolve_role(user_role: str) -> tuple[str, list[str]]:
    """Map what the user typed to (canonical_role, titles_to_search)."""
    r = clean(user_role)
    for canon, fam in ROLE_FAMILIES.items():
        if r == canon or r in fam["aliases"]:
            return canon, fam["search_titles"]
    # Unknown role: use the user's words verbatim (title-cased) as the only search title.
    ct = canon_title(user_role)
    return ct, [user_role.strip().title()]


def match_title(linkedin_title: str | None, canonical_role: str) -> str | None:
    """Return "exact", "level_variant", or None.

    exact          "Software Engineer"
    level_variant  "Senior Software Engineer II", "Staff SWE, Ads"
    None           "Software Engineering Manager", "SWE Intern", "Product Manager"
    """
    t = canon_title(linkedin_title)
    if not t:
        return None
    if t == canonical_role:
        return "exact"
    if canonical_role not in t:
        return None
    if any(re.search(rf"\b{re.escape(b)}\b", t) for b in _ROLE_BREAKERS if b not in canonical_role):
        return None
    leftover = t.replace(canonical_role, " ")
    leftover = re.sub(rf"\b{_LEVEL_WORDS}\b", " ", leftover)
    leftover = re.sub(r"[\s/&+.-]+", " ", leftover).strip()
    return "level_variant" if not leftover else None


def is_internship(title: str | None, employment_type: str | None = None) -> bool:
    return bool(INTERN_PAT.search(title or "")) or "intern" in (employment_type or "").lower()


def cohort_for(canonical_role: str) -> str:
    """"internship" when the target itself is an internship ("SWE Intern", "Summer Analyst"), else
    "full_time". Current interns never count toward a full-time cohort; their internships stay as history."""
    return "internship" if INTERN_PAT.search(canonical_role or "") else "full_time"


# --------------------------------------------------------------------------------------------
# Companies
# --------------------------------------------------------------------------------------------

COMPANY_ALIASES: dict[str, list[str]] = {
    "google": ["google", "google llc", "google inc", "google deepmind", "youtube", "google cloud"],
    "meta": ["meta", "facebook", "meta platforms", "instagram", "whatsapp"],
    "amazon": ["amazon", "amazon web services", "aws", "amazon.com"],
    "microsoft": ["microsoft", "microsoft corporation", "linkedin", "github"],
    "apple": ["apple", "apple inc"],
    "netflix": ["netflix"],
    "nvidia": ["nvidia", "nvidia corporation"],
    "openai": ["openai"],
    "anthropic": ["anthropic"],
    "goldman sachs": ["goldman sachs", "goldman", "gs"],
    "mckinsey": ["mckinsey", "mckinsey & company", "mckinsey and company"],
}
# Company slugs as they appear in positions[].organizationSlug.
COMPANY_SLUGS: dict[str, list[str]] = {
    "google": ["google", "deepmind", "youtube", "google-cloud"],
    "meta": ["meta", "facebook", "instagram"],
    "amazon": ["amazon", "amazon-web-services"],
    "microsoft": ["microsoft", "linkedin", "github"],
    "apple": ["apple"],
    # Curated for the finance demo track (resolve = 3 credits instead of an 8-credit organization search).
    "goldman sachs": ["goldman-sachs"],
}

_CORP_SUFFIX = re.compile(r"\b(inc|llc|ltd|corp|corporation|co|company|plc|gmbh)\b\.?")


def canon_company(name: str | None) -> str:
    n = _CORP_SUFFIX.sub("", clean(name)).strip(" .,&")
    n = re.sub(r"\s+", " ", n)
    for canon, aliases in COMPANY_ALIASES.items():
        if n == canon or n in aliases:
            return canon
    return n


def match_company(position: dict, target_canon: str, include_subsidiaries: bool = False) -> bool:
    slug = (position.get("organizationSlug") or position.get("organizationHandle") or "").lower()
    name = position.get("organizationName") or (position.get("organization") or {}).get("name")
    if include_subsidiaries:
        if slug and slug in COMPANY_SLUGS.get(target_canon, [target_canon]):
            return True
        return canon_company(name) == target_canon
    # Strict mode: the org must be the parent brand itself, not YouTube / Instagram / LinkedIn.
    if slug:
        return slug == COMPANY_SLUGS.get(target_canon, [target_canon.replace(" ", "-")])[0]
    return canon_company(name) == target_canon and clean(name).split()[0] == target_canon.split()[0]


# --------------------------------------------------------------------------------------------
# Query parsing: "GOOGLE SWE", "SWE @ Google", "Software Engineer at Google"
# --------------------------------------------------------------------------------------------

@dataclass
class ParsedQuery:
    raw: str
    role_input: str
    company_input: str
    canonical_role: str
    search_titles: list[str] = field(default_factory=list)
    canonical_company: str = ""


def parse_query(raw: str, role: str | None = None, company: str | None = None) -> ParsedQuery:
    if not (role and company):
        txt = raw.strip()
        m = re.split(r"\s+(?:@|at)\s+|\s*,\s*", txt, maxsplit=1, flags=re.IGNORECASE)
        if len(m) == 2:
            role, company = m[0], m[1]
        else:
            # "GOOGLE SWE": find the longest known company prefix or suffix.
            words = txt.split()
            known = {a for al in COMPANY_ALIASES.values() for a in al} | set(COMPANY_ALIASES)
            found = None
            for i in range(len(words), 0, -1):
                if clean(" ".join(words[:i])) in known:
                    found = (" ".join(words[:i]), " ".join(words[i:])); break
                if clean(" ".join(words[-i:])) in known:
                    found = (" ".join(words[-i:]), " ".join(words[:-i])); break
            if not found or not found[1]:
                raise ValueError(f'Could not split "{raw}" into role and company. '
                                 'Pass --role and --company, or write it like "SWE at Google".')
            company, role = found
    canon_role, titles = resolve_role(role)
    return ParsedQuery(raw=raw, role_input=role.strip(), company_input=company.strip(),
                       canonical_role=canon_role, search_titles=titles,
                       canonical_company=canon_company(company))


# --------------------------------------------------------------------------------------------
# USC
# --------------------------------------------------------------------------------------------

USC_NAME = "University of Southern California"
# Name patterns that mean the *Southern California* USC (incl. its schools).
_USC_POSITIVE = re.compile(
    r"university of southern california|\busc\b(?!\s*(upstate|aiken|beaufort|lancaster|sumter|salkehatchie|union))"
    r"|\busc (viterbi|marshall|annenberg|dornsife|keck|gould|iovine|thornton|roski|price|rossier|leventhal|"
    r"kaufman|cinematic|sol price|bovard|school)", re.IGNORECASE)
# Things also abbreviated "USC" that must NOT count.
_USC_NEGATIVE = re.compile(
    r"south carolina|santa clara|sunshine coast|san carlos|universidad|universit[éa] .*sherbrooke|"
    r"upstate|aiken|beaufort|vanguard|south china|southern california university|"
    r"southern california institute|southern california seminary", re.IGNORECASE)


def is_usc(education: dict, usc_school_ids: set[str]) -> bool:
    if _USC_NEGATIVE.search(education.get("schoolName") or ""):
        return False  # e.g. "Vanguard University of Southern California", even if its ID slipped into the set
    for k in ("schoolId", "schoolIdV2", "institutionId"):
        v = education.get(k)
        if v is not None and str(v) in usc_school_ids:
            return True
    url = (education.get("schoolUrl") or "").lower()
    if "/school/usc/" in url or "/school/university-of-southern-california" in url:
        return True
    name = education.get("schoolName") or ""
    return bool(_USC_POSITIVE.search(name)) and not _USC_NEGATIVE.search(name)
