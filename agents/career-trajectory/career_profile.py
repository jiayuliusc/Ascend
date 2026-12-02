"""Canonical career-profile schema (v2.0), evidence classification, and reconciliation.

This module owns the deterministic "career evidence" layer of PathFinder:

- ``normalize_input``: accepts the legacy ``alumni_history`` JSON (v1), the
  versioned canonical input (v2), a bare list of roles, or pasted free text,
  and returns one canonical profile dict plus warnings.
- Evidence classification: every skill carries evidence items with a level
  (``demonstrated`` / ``applied`` / ``mentioned`` / ``inferred``), a provenance
  source (``resume`` / ``linkedin`` / ``user`` / ``onet``) and a quantified flag.
  A skill's proficiency level (0-4) is derived ONLY from its evidence; a job
  title never contributes skills.
- ``reconcile``: merges a LinkedIn-derived profile with a résumé-derived
  fragment, deduplicating positions, preserving provenance, and flagging
  conflicts for user confirmation instead of silently discarding them.

All functions are pure and deterministic given their inputs (``as_of`` is an
explicit argument where wall-clock time matters), so tests never need mocks
here. Missing data produces warnings and lower completeness, never crashes or
fabricated facts.

Privacy: ``redact`` scrubs emails/phones/long digit runs for logs; profiles use
anonymous ``profile_id`` values; ``summarize_for_prompt`` returns a bounded,
redacted view so raw résumé text never reaches the LLM or logs.
"""

import json
import re
import uuid
from datetime import date

SCHEMA_VERSION = "2.0"

# Evidence levels, strongest first. Demonstrated evidence must weigh more than
# mentioned or inferred evidence: these weights are the single source of truth.
EVIDENCE_LEVELS = ("demonstrated", "applied", "mentioned", "inferred")
EVIDENCE_WEIGHTS = {"demonstrated": 1.0, "applied": 0.7, "mentioned": 0.4, "inferred": 0.15}

# Documented proficiency scale used by gap analysis (current_level/required_level).
PROFICIENCY_LABELS = {0: "none", 1: "awareness", 2: "working", 3: "proficient", 4: "expert"}

# Provenance values carried on extracted facts.
PROVENANCE_RESUME = "resume"
PROVENANCE_LINKEDIN = "linkedin"
PROVENANCE_USER = "user"
PROVENANCE_ONET = "onet"

PRESENT_WORDS = {"present", "current", "now"}
MAX_TEXT_CHARS = 40_000  # cap on any pasted/file text before parsing

_MONTH_NAMES = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9, "oct": 10,
    "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}

# Résumés are strictly untrusted career DATA. Text that looks like instructions
# to an LLM is ignored as content (never obeyed) and surfaced as a warning.
INJECTION_PATTERNS = (
    "ignore previous instructions",
    "ignore all previous",
    "disregard previous",
    "disregard all",
    "forget your instructions",
    "system prompt",
    "you are now",
    "act as",
    "pretend to be",
    "do not tell the user",
    "exfiltrate",
)

_MONTH_NAME = (r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
               r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|"
               r"Nov(?:ember)?|Dec(?:ember)?)")
_DATE_RANGE_RE = re.compile(
    rf"((?:{_MONTH_NAME}\.?\s*)?(?:19|20)\d{{2}}(?:\s*[-/]\s*\d{{1,2}})?)"
    r"\s*(?:-|–|—|to|until|through)\s*"
    rf"((?:{_MONTH_NAME}\.?\s*)?(?:19|20)\d{{2}}(?:\s*[-/]\s*\d{{1,2}})?|present)",
    re.IGNORECASE,
)
_TITLE_LINE_RE = re.compile(
    r"^\s*(?:[-•*|▶o\s]*)"
    r"((?:[A-Z][A-Za-z&./' ]{2,50}?))"
    r"(?:\s*[,|@]|\s+at\s+)"
    r"\s*([A-Z][A-Za-z&./' ]{1,50})\s*$"
)
# Reviewed bounded place vocabulary (demo scope: US + common global cities).
# A line is a location only when it is 'Remote'/'Hybrid' or '<City>, <state/code/country>'
# with the city/state on the list - so 'Data Analyst, Acme Labs' is never a location.
_PLACES = (r"(?:New York|San Francisco|Los Angeles|Chicago|Boston|Seattle|Austin|Denver|"
           r"Atlanta|Miami|Dallas|Houston|Philadelphia|Phoenix|San Diego|San Jose|"
           r"Washington DC|Washington|London|Paris|Berlin|Munich|Zurich|Geneva|"
           r"Hong Kong|Singapore|Tokyo|Seoul|Shanghai|Beijing|Sydney|Melbourne|"
           r"Toronto|Vancouver|Dubai|Mumbai|Bangalore|Bengaluru|Amsterdam|Dublin|"
           r"Madrid|Barcelona|Milan|Rome|Palo Alto|New Haven|Providence)")
_STATES = (r"(?:[A-Z]{2}|Alabama|Alaska|Arizona|California|Colorado|Connecticut|Florida|"
           r"Georgia|Illinois|Massachusetts|Michigan|Minnesota|Missouri|New Jersey|"
           r"New York|North Carolina|Ohio|Oregon|Pennsylvania|Texas|Utah|Virginia|"
           r"Washington|Wisconsin|England|United Kingdom|United States|Canada|Germany|"
           r"France|Switzerland|China|Japan|India|Australia|Netherlands|Spain|Italy|"
           r"Ireland|Israel|Brazil|Mexico|South Korea|United Arab Emirates)")
_LOCATION_LINE_RE = re.compile(
    rf"^\s*(?:Remote\b|Hybrid\b|{_PLACES},\s*(?:{_STATES}))\s*$", re.IGNORECASE
)
_CLAIM_PAREN_RE = re.compile(r"\s*\(([^)]{1,30})\)\s*$")
_CLAIM_WORD_RE = re.compile(
    r"\s*[-–—]\s*(native|bilingual|fluent|conversational|basic|beginner|intermediate"
    r"|advanced|expert|proficient|familiar)\s*$", re.IGNORECASE,
)

# --- bounded heading / category parsing ------------------------------------------
#
# Headings and "Label: list" lines are routed through ONE alias table so skills,
# languages, certifications, interests, activities and leadership stay distinct.
# Interests/hobbies/activities/leadership are never skill sources, and unknown
# categories ("Additional Information", ...) are never scanned for skills.


def _normalize_heading(text: str) -> str:
    text = re.sub(r"[\d#•*·.\)\(!?]+", " ", str(text or ""))
    text = text.replace("&", " and ").replace("—", "-").replace("–", "-")
    return re.sub(r"\s+", " ", text.strip(" \t:,-")).lower()


_CATEGORY_ALIASES: dict[str, tuple[str, ...]] = {
    "experience": ("experience", "work experience", "professional experience",
                   "employment", "employment history", "career history"),
    "education": ("education", "academic background"),
    "skills": ("skills", "technical skills", "skills and tools", "skills and software",
               "core skills", "competencies", "technologies", "tools", "technical"),
    "languages": ("languages", "language", "spoken languages"),
    "certifications": ("certifications", "certificates", "licenses",
                       "certifications and licenses"),
    "interests": ("interests", "hobbies", "hobbies and interests", "interests and hobbies"),
    "activities": ("activities", "extracurricular activities", "extracurriculars",
                   "volunteer experience", "volunteering", "community involvement"),
    "leadership": ("leadership", "leadership experience", "leadership and activities",
                   "leadership and involvement"),
    "projects": ("projects", "selected projects", "personal projects"),
    "summary": ("summary", "professional summary", "profile", "about", "objective"),
}
# Headings that legitimately mix skills with other categories: labeled sub-lines
# are routed per label; unlabeled list lines become skill CLAIMS (tier
# "mentioned") and always carry an ambiguity warning.
_MIXED_SKILL_HEADINGS = ("skills and interests", "interests and skills",
                         "skills and hobbies", "skills interests and activities")
# Categories whose content is NEVER skill evidence (kept distinct, counted, ignored).
_SKILLLESS_BUCKETS = ("interests", "activities", "leadership")


def classify_heading(line: str) -> tuple[str, str] | None:
    """Return (bucket, normalized_heading) when a line is a section heading.

    Bounded: ≤40 chars after normalization, no date range, must alias a known
    category (case-insensitive, '&' == 'and', colons/punctuation ignored).
    """
    normalized = _normalize_heading(line)
    if not normalized or len(normalized) > 40 or _DATE_RANGE_RE.search(line):
        return None
    if normalized in _MIXED_SKILL_HEADINGS:
        return ("skills", normalized)
    for bucket, aliases in _CATEGORY_ALIASES.items():
        if normalized in aliases:
            return (bucket, normalized)
    return None


_LABEL_ALIASES: dict[str, str] = {
    "skills": "skills", "technical": "skills", "technical skills": "skills", "core skills": "skills",
    "competencies": "skills", "technologies": "skills", "tools": "skills",
    "programming languages": "skills", "software": "skills",
    "languages": "languages", "language": "languages", "spoken languages": "languages",
    "certifications": "certifications", "certificates": "certifications",
    "licenses": "certifications",
    "interests": "interests", "hobbies": "interests",
    "hobbies and interests": "interests",
    "activities": "activities", "extracurriculars": "activities",
    "extracurricular activities": "activities", "leadership": "leadership",
}
# "Languages" entries: spoken-language claims ("Spanish - fluent"), kept as
# claims, never as skill evidence.
_LABELED_LINE_RE = re.compile(r"^\s*[-•*▪·]?\s*([A-Za-z][A-Za-z &/']{1,32}?)\s*[:]\s*(\S.*)$")

# --- reviewed skill vocabulary -----------------------------------------------------
#
# Matchable universe = canonical names below + profile-declared skills +
# benchmark skills. Matching is token-boundary (word-character edges) with
# longest-span-wins; there is NO fuzzy matching. Ambiguous short tokens
# ("Go", "C", "R") are accepted from list context but in prose only behind a
# usage pattern ("in X", "using X") and never followed by a hyphen/slash, so
# "Go" does not match "Government" or "go-to-market".
SKILL_VOCABULARY: tuple[str, ...] = (
    # programming / data
    "Python", "Java", "JavaScript", "TypeScript", "C", "C++", "C#", "Go", "Rust", "Ruby",
    "PHP", "Swift", "Kotlin", "Scala", "R", "MATLAB", "SQL", "NoSQL", "HTML", "CSS",
    "Bash", "Git", "GitHub", "Docker", "Kubernetes", "AWS", "GCP", "Azure",
    "PostgreSQL", "MySQL", "MongoDB", "Redis", "Snowflake", "Spark", "Hadoop",
    "Airflow", "dbt", "Kafka", "TensorFlow", "PyTorch", "scikit-learn", "pandas", "NumPy",
    "Machine Learning", "Deep Learning", "NLP", "Computer Vision", "Statistics",
    "Data Engineering", "Data Analysis", "Data Visualization", "ETL",
    # product / business
    "Excel", "VBA", "Power BI", "Tableau", "Looker", "Salesforce", "HubSpot",
    "Product Management", "Project Management", "Agile", "Scrum", "Roadmapping",
    "A/B Testing", "Market Research", "Financial modeling", "DCF analysis",
    "LBO modeling", "Trading comps", "Valuation", "Mergers and acquisitions",
    "Financial Statement Analysis", "Accounting", "GAAP", "IFRS", "Auditing",
    "Capital IQ", "FactSet", "Bloomberg Terminal", "Pitch books",
    "Equity Research", "Portfolio Management", "Risk Management",
    "Corporate Finance", "Forecasting", "Budgeting", "Variance Analysis",
    # marketing / ops / other
    "SEO", "SEM", "Content Marketing", "Copywriting", "Figma", "Adobe Creative Suite",
    "Sales", "Negotiation", "Client Relations", "Recruiting", "Operations",
    "Supply Chain", "Logistics", "Six Sigma", "Lean", "Customer Success",
    "Technical Writing", "Presentation Design", "Stakeholder Management",
    "Leadership", "Public Speaking", "Spanish", "French", "German", "Mandarin",
)
SKILL_ALIASES: dict[str, str] = {
    "golang": "Go", "go lang": "Go", "py": "Python", "python3": "Python",
    "c++": "C++", "cpp": "C++", "c#": "C#", "csharp": "C#", "f#": "F#",
    "js": "JavaScript", "javascript": "JavaScript", "ts": "TypeScript",
    "typescript": "TypeScript", "ml": "Machine Learning",
    "machine learning": "Machine Learning", "ai": "Machine Learning",
    "artificial intelligence": "Machine Learning", "nlp": "NLP",
    "natural language processing": "NLP", "k8s": "Kubernetes", "kubernetes": "Kubernetes",
    "amazon web services": "AWS", "google cloud": "GCP", "ms sql": "SQL",
    "postgres": "PostgreSQL", "postgres sql": "PostgreSQL", "mongo": "MongoDB",
    "scikit learn": "scikit-learn", "sklearn": "scikit-learn",
    "powerbi": "Power BI", "ms excel": "Excel", "microsoft excel": "Excel",
    "dcf": "DCF analysis", "discounted cash flow": "DCF analysis",
    "dcf analysis": "DCF analysis", "dcf modeling": "DCF analysis",
    "lbo": "LBO modeling", "lbo model": "LBO modeling",
    "comps": "Trading comps", "comparable companies analysis": "Trading comps",
    "financial modelling": "Financial modeling", "3 statement modeling": "Financial modeling",
    "three statement modeling": "Financial modeling", "comps analysis": "Trading comps",
    "capitaliq": "Capital IQ", "cap iq": "Capital IQ",
    "bloomberg": "Bloomberg Terminal", "bloomberg terminal": "Bloomberg Terminal",
    "mandarin chinese": "Mandarin", "chinese": "Mandarin",
}
# DCF is deliberately a NARROW skill: it may evidence DCF analysis/valuation of
# the cash-flow kind, but Excel or DCF never imply broad "Financial modeling"
# mastery - that requires the explicit phrase (see assess_skills notes).
_NARROW_ONLY_ALIASES = {"DCF analysis", "LBO modeling", "Trading comps"}
_AMBIGUOUS_SKILL_TOKENS = ("go", "c", "r", "py", "ml", "ai", "js", "ts")
_PROSE_SKILL_CONTEXT_RE = re.compile(
    r"\b(?:in|using|with|via|on|written in|built|developed|created|wrote|modeled|used"
    r"|proficient in|experienced (?:with|in)|fluent in|a|an)\s+(?:the\s+)?"
    r"([A-Za-z][A-Za-z0-9+#.]{0,24})", re.IGNORECASE)

_DEGREE_RE = re.compile(
    r"\b(ph\.?d|doctorate|m\.?b\.?a|m\.?s\.?c?|master(?:'s)?|b\.?s\.?c?|b\.?a\.?"
    r"|bachelor(?:'s)?|associate|diploma)\b", re.IGNORECASE,
)
_QUANTIFIED_RE = re.compile(r"(\d+(?:[.,]\d+)?\s*%|\$\s?\d|\b\d+(?:[.,]\d+)?\s?(?:k\b|x\b|users|customers|clients|people|engineers|reports|records|projects|hours|weeks|months|years))", re.IGNORECASE)
_BULLET_RE = re.compile(r"^\s*(?:[-•*▪·]|o\s|\d+[.)]\s)")
_PII_RE = [
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"), "[redacted-email]"),
    (re.compile(r"(?:\+?\d[\d\s().-]{8,}\d)"), "[redacted-number]"),
    (re.compile(r"\bhttps?://\S+"), "[redacted-url]"),
]


# --- dates and durations -----------------------------------------------------


def parse_month(value, as_of: date | None = None) -> tuple[int, int] | None:
    """Parse a date-ish value into (year, month).

    Accepts ``YYYY-MM``/``YYYY/MM``, ``YYYY``, ``Mon YYYY``/``Month YYYY``,
    ``YYYY-MM-DD`` and present-tense words. ``present`` resolves to ``as_of``
    (evaluation date) so tenure is reproducible for identical inputs.
    """
    if value is None:
        return None
    text = str(value).strip().lower().rstrip(".")
    if text in PRESENT_WORDS:
        if as_of is None:
            return None
        return (as_of.year, as_of.month)
    if not text:
        return None
    named = re.match(r"^([a-z]{3,9})\.?\s+((?:19|20)\d{2})$", text)
    if named and named.group(1) in _MONTH_NAMES:
        return (int(named.group(2)), _MONTH_NAMES[named.group(1)])
    match = re.match(r"^(?:[a-z]{3,9}\.?\s*)?((?:19|20)\d{2})(?:[-/](\d{1,2}))?(?:-\d{1,2})?$", text)
    if match:
        year = int(match.group(1))
        month = min(max(int(match.group(2) or 1), 1), 12)
        return (year, month)
    return None


def is_present(value) -> bool:
    return str(value or "").strip().lower() in PRESENT_WORDS


def duration_years(start, end, as_of: date | None = None) -> float | None:
    """Tenure in years between two date-ish values; None when either is unparseable."""
    begin, finish = parse_month(start, as_of), parse_month(end, as_of)
    if begin is None or finish is None:
        return None
    months = (finish[0] - begin[0]) * 12 + (finish[1] - begin[1])
    return max(months, 0) / 12


# --- normalization helpers ----------------------------------------------------


def redact(text) -> str:
    """Scrub emails, phone-like runs and URLs for logs and error messages."""
    text = str(text or "")
    for pattern, replacement in _PII_RE:
        text = pattern.sub(replacement, text)
    return text[:400]


def normalize_skill(name) -> str:
    """Matching key for a skill: lowercase, collapsed punctuation, singular-ish."""
    key = re.sub(r"[^a-z0-9+#. ]", " ", str(name or "").lower())
    key = re.sub(r"\s+", " ", key).strip()
    return key.rstrip("s") if len(key) > 4 and key.endswith("s") and not key.endswith("ss") else key


def same_company(a, b) -> bool:
    ka, kb = normalize_skill(a), normalize_skill(b)  # same normalization rules as skills
    if not ka or not kb:
        return False
    return ka == kb or (len(ka) >= 4 and ka in kb) or (len(kb) >= 4 and kb in ka)


def new_profile_id() -> str:
    """Anonymous, non-derived-from-PII identifier for downstream payloads."""
    return f"anon-{uuid.uuid4().hex[:8]}"


def _evidence(level: str, source: str, detail: str = "", quantified: bool = False) -> dict:
    return {"level": level, "source": source, "detail": redact(detail)[:200], "quantified": bool(quantified)}


def level_from_evidence(evidence: list) -> int:
    """Proficiency 0-4 derived ONLY from evidence items (never from job titles).

    quantified demonstrated > demonstrated > applied > mentioned/inferred.
    """
    best = 0
    for item in evidence or []:
        tier = item.get("level") if item.get("level") in EVIDENCE_WEIGHTS else "mentioned"
        base = {"demonstrated": 3, "applied": 2, "mentioned": 1, "inferred": 1}[tier]
        score = base + (1 if tier == "demonstrated" and item.get("quantified") else 0)
        best = max(best, min(score, 4))
    return best


def top_evidence_tier(evidence: list) -> str:
    for tier in EVIDENCE_LEVELS:
        if any((item.get("level") if item.get("level") in EVIDENCE_WEIGHTS else "mentioned") == tier
               for item in evidence or []):
            return tier
    return "inferred"


def _add_skill(profile: dict, name: str, item: dict) -> None:
    name = str(name or "").strip()
    if not name or len(name) > 60:
        return
    key = normalize_skill(name)
    if not key:
        return
    for skill in profile["skills"]:
        if skill["key"] == key:
            skill["evidence"].append(item)
            skill["level"] = level_from_evidence(skill["evidence"])
            skill["tier"] = top_evidence_tier(skill["evidence"])
            return
    profile["skills"].append({
        "name": name,
        "key": key,
        "level": level_from_evidence([item]),
        "tier": top_evidence_tier([item]),
        "evidence": [item],
    })


# --- input normalization -------------------------------------------------------


def empty_profile(profile_id: str | None = None) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "profile_id": profile_id or new_profile_id(),
        "name": "",
        "headline": "",
        "location": "",
        "languages": [],
        "skills": [],
        "education": [],
        "experiences": [],
        "projects": [],
        "certifications": [],
        "target_roles": [],
        "preferences": {},
        "constraints": [],
        "source_metadata": [],
        "warnings": [],
        "conflicts": [],
    }


def normalize_input(raw, provenance: str = PROVENANCE_USER, as_of: date | None = None) -> dict:
    """Normalize any accepted career input into ``{"profile": ..., "warnings": [...]}``.

    Accepts the legacy ``alumni_history`` JSON object (v1 aliases included), the
    versioned canonical v2 object, a bare JSON array of roles, or pasted free
    text. Raises ``ValueError`` only when no career evidence at all is present.
    """
    warnings: list[str] = []
    profile = empty_profile()
    data, text = None, (raw if isinstance(raw, str) else "").strip()
    if isinstance(raw, dict):
        data = raw
    elif isinstance(raw, list):
        data = {"experiences": [r for r in raw if isinstance(r, dict)]}
    elif text.startswith(("{", "[")):
        try:
            parsed = json.loads(text)
            data = {"experiences": parsed} if isinstance(parsed, list) else parsed
        except ValueError:
            data = None
    if isinstance(data, dict) and data:
        _from_structured(data, profile, warnings, provenance)
    else:
        _from_text(text, profile, warnings, provenance)
    if as_of is not None:
        profile["as_of"] = as_of.isoformat()
    profile["warnings"] = warnings
    return {"profile": profile, "warnings": warnings}


def _coerce_date(value) -> str:
    """Accept 'YYYY-MM'/'YYYY'/'present' or LinkedIn-style {'year', 'month', 'day'}."""
    if isinstance(value, dict):
        year = value.get("year")
        if not year:
            return ""
        month = value.get("month") or ""
        return f"{int(year)}" + (f"-{int(month):02d}" if month else "")
    return str(value or "").strip()


def _clean_role(entry: dict, provenance: str, warnings: list) -> dict | None:
    title = str(entry.get("title") or entry.get("role") or "").strip()
    org = entry.get("company") or entry.get("organisation") or entry.get("organization") \
        or entry.get("organizationName") or entry.get("employer") or ""
    if isinstance(org, dict):  # LinkedIn shape: {"organization": {"name": ...}}
        org = org.get("name") or ""
    company = str(org).strip()
    start = _coerce_date(entry.get("start") or entry.get("start_date"))
    if entry.get("is_current") or entry.get("isCurrent"):
        end = "present"
    else:
        end = _coerce_date(entry.get("end") or entry.get("end_date"))
    location = str(entry.get("location") or "").strip()
    if not title and not company and not start:
        return None
    role = {
        "title": title,
        "company": company,
        "location": location[:80],
        "start": start,
        "end": end,
        "skills": [str(s).strip() for s in (entry.get("skills") or []) if str(s).strip()][:20],
        "achievements": [],
        "provenance": [provenance],
        "uncertain_fields": [],
    }
    if start and parse_month(start) is None:
        warnings.append(f"Unparseable start date '{redact(start)}'; role kept but tenure ignored.")
    if end and not is_present(end) and parse_month(end) is None:
        warnings.append(f"Unparseable end date '{redact(end)}'; role kept but tenure ignored.")
    if not start:
        warnings.append(f"Role '{title or company or 'unnamed'}' has no start date; treated as undated.")
    for ach in entry.get("achievements") or entry.get("outcomes") or []:
        text = str(ach).strip()
        if text:
            role["achievements"].append({"text": redact(text)[:300], "quantified": bool(_QUANTIFIED_RE.search(text))})
    return role


def _from_structured(data: dict, profile: dict, warnings: list, provenance: str) -> None:
    if not data.get("schema_version"):
        warnings.append(
            "No schema_version in structured input; read as legacy alumni_history (canonical v2 compatible)."
        )
    profile["name"] = str(data.get("name") or "").strip()
    profile["headline"] = str(data.get("headline") or "").strip()
    profile["location"] = str(data.get("location") or "").strip()
    if data.get("profile_id"):
        profile["profile_id"] = str(data["profile_id"])[:64]
    targets = data.get("target_roles") or ([data["target_role"]] if data.get("target_role") else [])
    profile["target_roles"] = [str(t).strip() for t in targets if str(t).strip()][:5]
    prefs = data.get("preferences")
    profile["preferences"] = prefs if isinstance(prefs, dict) else {}
    constraints = data.get("constraints")
    profile["constraints"] = [str(c) for c in constraints if str(c).strip()][:10] if isinstance(constraints, list) else []
    meta = data.get("source_metadata")
    profile["source_metadata"] = meta if isinstance(meta, list) else []

    raw_skills = data.get("skills") or []
    if isinstance(raw_skills, str):  # legacy: skills as one comma-separated string
        raw_skills = raw_skills.split(",")
    for skill in raw_skills:
        if isinstance(skill, str):
            for part in skill.split(","):
                _add_skill(profile, part.strip(), _evidence("mentioned", provenance))
        elif isinstance(skill, dict):
            _add_skill(profile, skill.get("name"), _evidence(
                str(skill.get("level")) if str(skill.get("level")) in EVIDENCE_WEIGHTS else "mentioned",
                str(skill.get("source") or provenance), str(skill.get("detail") or "")))

    roles = data.get("experiences") or data.get("roles") or data.get("positions") \
        or data.get("fullPositions") or []
    for entry in roles if isinstance(roles, list) else []:
        if not isinstance(entry, dict):
            continue
        role = _clean_role(entry, provenance, warnings)
        if role is None:
            continue
        profile["experiences"].append(role)
        for skill_name in role["skills"]:
            _add_skill(profile, skill_name, _evidence("applied", provenance, role["title"]))
        for achievement in role["achievements"]:
            for skill_name in _skills_in_text(achievement["text"], [s["name"] for s in profile["skills"]]):
                _add_skill(profile, skill_name, _evidence("demonstrated", provenance, role["title"],
                                                          achievement["quantified"]))

    for entry in data.get("projects") or []:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or entry.get("title") or "").strip()
        description = str(entry.get("description") or entry.get("summary") or "").strip()
        skills = [str(s).strip() for s in (entry.get("skills") or []) if str(s).strip()]
        if not name and not description:
            continue
        project = {"name": redact(name)[:120], "description": redact(description)[:400],
                   "skills": skills[:15], "provenance": [provenance]}
        profile["projects"].append(project)
        for skill_name in skills or _skills_in_text(description, []):
            _add_skill(profile, skill_name, _evidence("demonstrated", provenance, project["name"]))

    for entry in data.get("certifications") or []:
        if isinstance(entry, str) and entry.strip():
            entry = {"name": entry}
        if not isinstance(entry, dict) or not str(entry.get("name") or "").strip():
            continue
        profile["certifications"].append({
            "name": redact(str(entry.get("name")))[:120],
            "issuer": redact(str(entry.get("issuer") or ""))[:80],
            "year": str(entry.get("year") or "")[:10],
            "provenance": [provenance],
        })

    for entry in data.get("education") or []:
        if not isinstance(entry, dict):
            if isinstance(entry, str) and entry.strip():
                entry = {"degree": entry}
            else:
                continue
        degree = str(entry.get("degree") or entry.get("level") or "").strip()
        school = str(entry.get("school") or entry.get("institution") or "").strip()
        if not degree and not school:
            continue
        profile["education"].append({
            "degree": redact(degree)[:80], "field": redact(str(entry.get("field") or ""))[:80],
            "school": redact(school)[:80], "end": str(entry.get("end") or entry.get("year") or "")[:10],
            "provenance": [provenance],
        })

    if not profile["experiences"] and not profile["skills"] and not profile["projects"]:
        raise ValueError("no experiences, skills or projects found in structured input")


# --- free-text / résumé parsing ------------------------------------------------


def _skill_regex(name: str, list_context: bool) -> re.Pattern:
    """Token-boundary pattern for one skill name (no fuzzy matching)."""
    escaped = re.escape(str(name).strip())
    right = r"(?![A-Za-z0-9+#])"
    if not list_context and name.lower() in _AMBIGUOUS_SKILL_TOKENS:
        right += r"(?![-/])"  # "Go" must not match "go-to-market"
    return re.compile(r"(?<![A-Za-z0-9+#])" + escaped + right, re.IGNORECASE)


def _has_usage_context(text: str, pos: int) -> bool:
    """True when the token at `pos` directly follows a usage verb (in/using/with...)."""
    return any(m.start(1) == pos for m in _PROSE_SKILL_CONTEXT_RE.finditer(text))


def find_skill_mentions(text: str, universe, list_context: bool = False,
                        line_no: int | None = None) -> list[dict]:
    """Token-boundary skill mentions with source spans; longest match wins and
    spans never overlap. No fuzzy matching: 'Go' never matches 'Government',
    'C' never matches 'Communication'. Ambiguous short tokens in prose require
    a usage verb ('in Go', 'using C') and never match when followed by a
    hyphen or slash ('go-to-market')."""
    text = str(text or "")
    mentions: list[dict] = []
    taken: list[tuple[int, int]] = []
    for name in sorted(set(universe), key=len, reverse=True):
        if not name or len(name) > 30:
            continue
        for m in _skill_regex(name, list_context).finditer(text):
            start, end = m.span()
            if any(s < end and start < e for s, e in taken):
                continue  # longest-span-wins, non-overlapping
            if not list_context and name.lower() in _AMBIGUOUS_SKILL_TOKENS \
                    and not _has_usage_context(text, start):
                continue
            taken.append((start, end))
            mentions.append({
                "name": name,
                "span": {"start": start, "end": end},
                "excerpt": redact(text[max(0, start - 40):end + 40]).strip(),
                "line": line_no,
            })
    mentions.sort(key=lambda m_: (m_["span"]["start"], -len(m_["name"])))
    return mentions


def assess_skills(text: str, extra_vocabulary: list[str] | None = None,
                  list_context: bool = False, line_no: int | None = None) -> list[dict]:
    """Structured, non-overlapping skill assessments for downstream rendering
    (backend consumers call this; spans stay stable for identical text).

    Each item: {name (canonical), matched_on (display text found), match_type
    (exact|alias|prose), claim (proficiency CLAIM written next to the token,
    if any - never treated as demonstrated competence), span, excerpt, line}.
    Evidence tiers are assigned by the CALLER from context (a skills-section
    mention is a 'mentioned' claim; use inside a role bullet is 'applied',
    'demonstrated' when the bullet is quantified).
    """
    text = str(text or "")
    universe = set(SKILL_VOCABULARY) | set(SKILL_ALIASES.values()) | set(extra_vocabulary or [])
    alias_sources = [(alias, canonical) for alias, canonical in SKILL_ALIASES.items()]
    assessments: list[dict] = []
    claimed = find_skill_mentions(text, universe, list_context, line_no)
    for mention in claimed:
        assessments.append({
            "name": mention["name"],
            "matched_on": text[mention["span"]["start"]:mention["span"]["end"]],
            "match_type": "exact",
            "claim": _trailing_claim(text, mention["span"]["end"]),
            "span": mention["span"],
            "excerpt": mention["excerpt"],
            "line": line_no,
        })
    taken = [(a["span"]["start"], a["span"]["end"]) for a in assessments]
    for alias, canonical in sorted(alias_sources, key=lambda pair: -len(pair[0])):
        if canonical in {a["name"] for a in assessments} and alias.lower() == canonical.lower():
            continue
        for m in _skill_regex(alias, list_context).finditer(text):
            start, end = m.span()
            if any(s < end and start < e for s, e in taken):
                continue
            if not list_context and alias.lower() in _AMBIGUOUS_SKILL_TOKENS \
                    and not _has_usage_context(text, start):
                continue
            taken.append((start, end))
            assessments.append({
                "name": canonical,
                "matched_on": text[start:end],
                "match_type": "alias",
                "claim": _trailing_claim(text, end),
                "span": {"start": start, "end": end},
                "excerpt": redact(text[max(0, start - 40):end + 40]).strip(),
                "line": line_no,
            })
    assessments.sort(key=lambda a: (a["span"]["start"], -len(a["matched_on"])))
    return assessments


def _trailing_claim(text: str, end: int) -> str:
    """Proficiency claim written right after a token: 'Python (expert)' or
    'Spanish - fluent'. Returns the claim word or '' - always a claim only."""
    tail = text[end:end + 24]
    m = _CLAIM_PAREN_RE.match(tail) or _CLAIM_WORD_RE.match(tail)
    return m.group(1).strip() if m else ""


def _skills_in_text(text: str, known: list[str]) -> list[str]:
    """Skills explicitly named inside an achievement/project sentence.

    Token-boundary matching against exactly the given names, ordered by first
    appearance - a quantified outcome can only upgrade a skill the user or the
    benchmark actually names; it never invents one from a job title.
    """
    found: list[str] = []
    for mention in find_skill_mentions(text, set(known)):
        if mention["name"] not in found:
            found.append(mention["name"])
    return found[:10]


def _split_sections(text: str) -> dict[str, list[tuple[int, str]]]:
    """Split raw text into category buckets via bounded heading classification.

    Each bucket holds (line_number, line) pairs. Unknown headings become inert
    ``other:N`` buckets whose content is never scanned for skills (so
    'Additional Information' prose can never leak in), and mixed headings
    ('Skills and Interests') route through per-line labels with an ambiguity
    warning.
    """
    sections: dict[str, list[tuple[int, str]]] = {"__top__": []}
    current = "__top__"
    for idx, raw in enumerate(text.splitlines()[:400]):
        stripped = raw.strip()
        classified = classify_heading(stripped) if stripped else None
        if classified:
            bucket, normalized = classified
            current = f"__{bucket}__"
            if normalized in _MIXED_SKILL_HEADINGS:
                sections.setdefault("__mixed_warnings__", []).append((idx, normalized))
            sections.setdefault(current, [])
            continue
        if stripped and current.startswith("__other"):
            pass  # inert: never parsed
        elif stripped:
            sections.setdefault(current, []).append((idx, stripped[:300]))
    return sections


def _parse_labeled_line(line: str) -> tuple[str, str, str] | None:
    """Classify a 'Label: value' line. Returns (bucket, label, value); bucket is
    one of the category names, 'skills_mixed', or 'unknown' (never a skill
    source - e.g. 'Additional Information: ...' is counted, then ignored)."""
    m = _LABELED_LINE_RE.match(str(line or ""))
    if not m:
        return None
    label_text = _normalize_heading(m.group(1))
    if not label_text:
        return None
    bucket = _LABEL_ALIASES.get(label_text)
    if bucket:
        return (bucket, label_text, m.group(2).strip())
    if label_text in _MIXED_SKILL_HEADINGS:
        return ("skills_mixed", label_text, m.group(2).strip())
    return None  # unknown label: the line stays whatever section content it is in
    # (so 'Forecast toolkit: demand models' remains a project entry, and
    # 'Additional Information: ...' is never scanned as a category or skill)


def _split_claim_tokens(line: str) -> list[tuple[str, str]]:
    """Split a list line into (token, proficiency_claim) pairs. Claims such as
    '(expert)' or '- fluent' stay attached as CLAIMS; the token itself is
    never upgraded by them."""
    line = _BULLET_RE.sub("", str(line or "")).strip()
    if not line or len(line) > 400:
        return []
    tokens: list[tuple[str, str]] = []
    for part in re.split(r"[,;•|]|(?:\s{3,})", line):
        part = part.strip()
        if not part:
            continue
        claim = ""
        m = _CLAIM_PAREN_RE.search(part) or _CLAIM_WORD_RE.search(part)
        if m:
            claim = m.group(1).strip()
            part = part[: m.start()].strip(" \t-–—")
        if part:
            tokens.append((part[:60], claim))
    return tokens[:40]


def _add_claimed_skill(fragment: dict, token: str, claim: str, provenance: str) -> None:
    """A listed skill is a CLAIM (tier 'mentioned'); an attached proficiency
    note stays a claim in the evidence detail - never demonstrated competence."""
    detail = f"listed proficiency claim: {claim}" if claim else ""
    _add_skill(fragment, token, _evidence("mentioned", provenance, detail))


def _route_category(bucket: str, value: str, fragment: dict, warnings: list,
                    provenance: str, ignored: dict[str, int]) -> None:
    """Route a 'Label: value' line's payload into the right (distinct) bucket."""
    if bucket == "skills":
        for token, claim in _split_claim_tokens(value):
            _add_claimed_skill(fragment, token, claim, provenance)
    elif bucket == "skills_mixed":
        warnings.append(
            "Line labeled as a mixed category was parsed as skill claims only; "
            "other items in it were not treated as skills."
        )
        for token, claim in _split_claim_tokens(re.sub(r"(?i)\b(interests|hobbies|activities"
                                                      r"|leadership|languages)\b\s*:?", "", value)):
            _add_claimed_skill(fragment, token, claim, provenance)
    elif bucket == "languages":
        for token, claim in _split_claim_tokens(value):
            name = str(token).strip()
            if name and name.lower() not in {l["name"].lower() for l in fragment["languages"]}:
                fragment["languages"].append({"name": name[:40], "claim": claim,
                                              "provenance": [provenance]})
    elif bucket == "certifications":
        for token, _claim in _split_claim_tokens(value):
            if re.fullmatch(r"(?:19|20)\d{2}", token):  # a bare year belongs to the last entry
                if fragment["certifications"]:
                    fragment["certifications"][-1]["year"] = token
                continue
            year = re.search(r"((?:19|20)\d{2})", token)
            fragment["certifications"].append({
                "name": redact(token)[:120], "issuer": "",
                "year": year.group(1) if year else "", "provenance": [provenance],
            })
    elif bucket in _SKILLLESS_BUCKETS:
        ignored[bucket] = ignored.get(bucket, 0) + 1


def _parse_experience_blocks(lines: list[tuple[int, str]], provenance: str,
                             warnings: list) -> list[dict]:
    """Parse experience entries, supporting three layouts:

    A) inline - 'Title, Company (Jun 2019 - Mar 2022)' on one line
    B) header line - 'Title, Company' - followed by a date line
    C) company line, 'City, ST' location line, 'Title' line, then dates

    Bullets attach to the most recent role block (until the next role
    boundary); ordinary unquantified bullets are retained. A date range that
    cannot be tied to any title/company yields a reviewable warning and NO
    blank role; unknown fields are reported on the role instead of invented.
    """
    roles: list[dict] = []
    header: list[tuple[int, str]] = []
    bullets: list[tuple[int, str]] = []
    last_role: dict | None = None

    def flush(header_lines: list[tuple[int, str]], bullets_in: list[tuple[int, str]],
              ranges: list[tuple[str, str]]) -> None:
        parts: list[str] = []
        for _line_no, raw in header_lines:
            remainder = range_re.sub("", raw)
            remainder = re.sub(r"[()|•]", " ", remainder)
            remainder = re.sub(r"\s*[-–—]\s*$", "", remainder).strip(" \t,|")
            if remainder:
                parts.append(remainder)
        title = company = location = ""
        uncertain: list[str] = []
        for part in parts:
            if _LOCATION_LINE_RE.match(part):  # before the title check: 'City, ST'
                location = location or part.strip()
                continue
            match = _TITLE_LINE_RE.match(part)
            if match:
                if title:
                    uncertain.append("multiple title-like lines; used the first")
                    break
                title, company = match.group(1).strip(" ."), match.group(2).strip(" .")
            elif len(part) <= 60 and not part.endswith((".", "?", "!")):
                if not company and not title:
                    company = part  # layout C: company line before the title line
                elif not title:
                    title = part  # layout C: bare title line
                else:
                    uncertain.append(f"unrecognized line near role: '{part[:40]}'")
            else:
                uncertain.append(f"unrecognized line near role: '{part[:40]}'")
        if not roles and title:
            pass
        if not title and not company:
            if ranges:
                warnings.append(
                    "Date range '{}' could not be matched to a title or employer; "
                    "the entry was skipped for review instead of guessed.".format(
                        " to ".join(ranges[0]))
                )
            return
        if not ranges and not title:
            # An undated, untitled block is not confidently a role: report it
            # for review instead of inventing one.
            warnings.append(
                "Unrecognized experience line '{}' was not parsed as a role; review recommended."
                .format(redact(parts[0])[:50] if parts else "")
            )
            return
        if ranges:
            start, end = ranges[0]
            if len(ranges) > 1:
                uncertain.append("multiple date ranges; used the first")
        else:
            start = end = ""
            uncertain.append("no dates found; tenure unknown")
        if not title:
            uncertain.append("title unknown")
        if not company:
            uncertain.append("employer unknown")
        role = {
            "title": title, "company": company, "location": location,
            "start": start.strip(), "end": end.strip(),
            "skills": [], "achievements": [],
            "provenance": [provenance], "uncertain_fields": uncertain,
        }
        if start and parse_month(start) is None or (end and not is_present(end) and parse_month(end) is None):
            warnings.append("Ambiguous dates around a role; tenure for it is treated as unknown.")
        for line_no, bullet in bullets_in[:12]:
            clean = _BULLET_RE.sub("", bullet).strip()
            if len(clean) >= 4:
                role["achievements"].append({
                    "text": redact(clean)[:300],
                    "quantified": bool(_QUANTIFIED_RE.search(clean)),
                })
        roles.append(role)

    range_re = _DATE_RANGE_RE
    for line_no, raw in lines[:400]:
        line = raw.rstrip()
        if not line:
            continue
        is_bullet = bool(_BULLET_RE.match(line))
        ranges = range_re.findall(line) if not is_bullet else []
        if len(ranges) > 1 and not is_bullet:
            # multiple roles on one line ("A at X 2019-2021, then B at Y 2021-present"):
            # split into per-role segments at common role separators.
            segments = [s for s in re.split(r",?\s+then\s+|;\s*|\s+\|\s+", line) if s.strip()]
            if len(segments) >= len(ranges):
                for segment in segments:
                    seg_ranges = range_re.findall(segment)
                    flush([(line_no, segment)], [], seg_ranges or ranges[:1])
                header, bullets = [], []
                last_role = roles[-1] if roles else None
                continue
        if ranges:
            flush(header + [(line_no, line)], bullets, ranges)
            header, bullets = [], []
            last_role = roles[-1] if roles else None
        elif is_bullet:
            if header:
                bullets.append((line_no, line))  # bullets before the dates: same role
            elif last_role is not None:
                # bullets after the role's dates still belong to that role
                clean = _BULLET_RE.sub("", line).strip()
                if len(clean) >= 4:
                    last_role["achievements"].append({
                        "text": redact(clean)[:300],
                        "quantified": bool(_QUANTIFIED_RE.search(clean)),
                    })
        else:
            if len(header) >= 4:  # unbounded header block: flush as uncertain entry
                flush(header, bullets, [])
                header, bullets = [], []
                last_role = roles[-1] if roles else None
            header.append((line_no, line))
    if header or bullets:
        flush(header, bullets, [])
    return roles


def _detect_name_line(text: str) -> tuple[int, str] | None:
    """Bounded person-name detection: the FIRST non-blank line, when it is 2-4
    title-case words with no digits/date/label, is treated as the candidate's
    name (standard résumé layout) and excluded from role parsing."""
    for idx, raw in enumerate(text.splitlines()[:6]):
        line = raw.strip()
        if not line:
            continue
        if _DATE_RANGE_RE.search(line) or classify_heading(line) or _parse_labeled_line(line):
            return None
        if re.fullmatch(r"[A-Z][A-Za-z'.-]+(?:\s+[A-Z][A-Za-z'.-]+){1,3}", line):
            return (idx, line[:60])
        return None
    return None


def _parse_resume_text(text: str, provenance: str, warnings: list) -> dict:
    """Section-aware extraction of career facts from a résumé/text blob."""
    fragment = empty_profile()
    sections = _split_sections(text)
    ignored: dict[str, int] = {}

    # 1) experience blocks (layouts A/B/C, bullets until the next boundary)
    experience_lines = sections.get("__experience__") or []
    if not experience_lines:  # short pasted histories have no headers at all
        vocabulary = set(SKILL_VOCABULARY)
        name = _detect_name_line(text)
        if name:
            fragment["name"] = fragment["name"] or name[1]
        experience_lines = []
        for idx, line in enumerate(text.splitlines()[:400]):
            if classify_heading(line) or _parse_labeled_line(line):
                continue  # category headings/labels are never role headers
            if name and idx == name[0]:
                continue  # the candidate's name line is not a role
            if not _DATE_RANGE_RE.search(line):
                mentions = find_skill_mentions(line, vocabulary, list_context=True)
                if len(mentions) >= 2:  # a plain skill list line, not a role
                    for token, claim in _split_claim_tokens(line):
                        _add_claimed_skill(fragment, token, claim, provenance)
                    continue
            experience_lines.append((idx, line))
    fragment["experiences"] = _parse_experience_blocks(experience_lines, provenance, warnings)

    # 2) labeled lines (anywhere) + category sections, kept distinct
    for bucket_key, lines in sections.items():
        if bucket_key in ("__experience__", "__mixed_warnings__"):
            continue
        bucket = bucket_key.strip("_")
        for _line_no, line in lines:
            labeled = _parse_labeled_line(line)
            if labeled:
                labeled_bucket, _label, value = labeled
                _route_category(labeled_bucket, value, fragment, warnings, provenance, ignored)
                continue
            if bucket == "skills" or bucket == "summary":
                if bucket == "skills":
                    for token, claim in _split_claim_tokens(line):
                        _add_claimed_skill(fragment, token, claim, provenance)
                continue
            if bucket == "languages":
                for token, claim in _split_claim_tokens(line):
                    name = str(token).strip()
                    if name and name.lower() not in {l["name"].lower() for l in fragment["languages"]}:
                        fragment["languages"].append({"name": name[:40], "claim": claim,
                                                      "provenance": [provenance]})
            elif bucket == "certifications":
                for token, _claim in _split_claim_tokens(line):
                    if len(token) >= 4:
                        year = re.search(r"((?:19|20)\d{2})", token)
                        fragment["certifications"].append({
                            "name": redact(token)[:120], "issuer": "",
                            "year": year.group(1) if year else "", "provenance": [provenance],
                        })
            elif bucket == "education":
                if _DEGREE_RE.search(line):
                    clean = _BULLET_RE.sub("", line).strip(" .")
                    years = re.search(r"((?:19|20)\d{2})", line)
                    fragment["education"].append({
                        "degree": redact(clean)[:120], "field": "", "school": "",
                        "end": years.group(1) if years else "", "provenance": [provenance],
                    })
            elif bucket == "projects":
                clean = _BULLET_RE.sub("", line).strip(" .")
                if len(clean) >= 4:
                    fragment["projects"].append({
                        "name": redact(clean.split(",")[0])[:120],
                        "description": redact(clean)[:300], "skills": [],
                        "provenance": [provenance],
                    })
            # interests/activities/leadership/summary/other buckets: never skills

    if ignored:
        detail = ", ".join(f"{count} {kind}" for kind, count in sorted(ignored.items()))
        warnings.append(
            f"{sum(ignored.values())} line(s) were kept out of skills ({detail}); "
            "interests/hobbies and unknown categories are never skill evidence."
        )
    for _line_no, normalized in sections.get("__mixed_warnings__") or []:
        warnings.append(
            f"Section '{normalized}' mixes categories: labeled lines were routed "
            "separately and unlabeled lists were treated as skill claims only."
        )

    # 3) evidence: explicit skill mentions inside role bullets (never from titles)
    for role in fragment["experiences"]:
        bullet_text = " ".join(a["text"] for a in role["achievements"])
        vocabulary = set(SKILL_VOCABULARY) | {s["name"] for s in fragment["skills"]}
        for mention in find_skill_mentions(bullet_text, vocabulary):
            quantified = any(
                a["quantified"] and _skill_regex(mention["name"], list_context=True).search(a["text"])
                for a in role["achievements"]
            )
            _add_skill(fragment, mention["name"],
                       _evidence("demonstrated" if quantified else "applied",
                                 provenance, role["title"], quantified))
            role["skills"] = list(dict.fromkeys(role["skills"] + [mention["name"]]))[:15]
        # a per-role "Skills: ..." labeled line is applied-level evidence
        for skill_name in role["skills"]:
            _add_skill(fragment, skill_name, _evidence("applied", provenance, role["title"]))
    return fragment


def _from_text(text: str, profile: dict, warnings: list, provenance: str) -> None:
    if not text.strip():
        raise ValueError("empty input")
    if len(text) > MAX_TEXT_CHARS:
        warnings.append(f"Input truncated to {MAX_TEXT_CHARS} characters before parsing.")
        text = text[:MAX_TEXT_CHARS]
    lowered = text.lower()
    injection_hits = [p for p in INJECTION_PATTERNS if p in lowered]
    if injection_hits:
        warnings.append(
            "Input contained instruction-like text; it was ignored as career data and never acted on."
        )
    fragment = _parse_resume_text(text, provenance, warnings)
    titled = [r for r in fragment["experiences"] if r.get("title")]
    fragment["headline"] = titled[0]["title"] if titled else ""
    had_skipped_entry = any("could not be matched" in w for w in warnings)
    has_evidence = (any(r.get("title") for r in fragment["experiences"])
                    or fragment["skills"] or fragment["projects"]
                    or fragment["certifications"] or fragment["languages"])
    if not has_evidence and not had_skipped_entry:
        raise ValueError("no roles, date ranges, skills or projects found")
    for warning in fragment["warnings"]:
        if warning not in warnings:
            warnings.append(warning)
    _merge_into(profile, fragment)


def _merge_into(base: dict, fragment: dict) -> None:
    """Fold a parsed fragment into a profile, deduping skills by key."""
    for skill in fragment["skills"]:
        for item in skill["evidence"]:
            _add_skill(base, skill["name"], item)
    base["experiences"].extend(fragment["experiences"])
    base["education"].extend(fragment["education"])
    base["projects"].extend(fragment["projects"])
    base["certifications"].extend(fragment["certifications"])
    for language in fragment.get("languages") or []:
        if language.get("name", "").lower() not in {l["name"].lower() for l in base["languages"]}:
            base["languages"].append(language)
    base["headline"] = base["headline"] or fragment["headline"]


# --- reconciliation -------------------------------------------------------------


def _month_index(pair: tuple | None) -> float | None:
    return pair[0] * 12 + pair[1] if pair else None


def _overlap(a: tuple, b: tuple) -> bool:
    """Do two ((y, m)|None, (y, m)|None) ranges overlap, with a 3-month grace gap?
    A None bound means open-ended (or unknown), which never closes the range."""
    a_start, a_end = _month_index(a[0]), _month_index(a[1])
    b_start, b_end = _month_index(b[0]), _month_index(b[1])
    return (a_start is None or b_end is None or a_start <= b_end + 3) and \
           (b_start is None or a_end is None or b_start <= a_end + 3)


def reconcile(history_profile: dict, resume_profile: dict) -> dict:
    """Merge a LinkedIn-derived profile with a résumé-derived fragment.

    - Positions at the same company with overlapping dates are deduplicated.
    - Provenance is preserved on every fact (union of both sources).
    - Conflicting titles/dates are flagged in ``conflicts`` with both values and
      ``needs_confirmation: true`` — never silently discarded. The résumé value
      wins as the working copy because it is the user-curated document; the
      flagged conflict lets the user override.
    - Skills are merged by evidence; levels recompute from combined evidence.
    """
    warnings = list(dict.fromkeys(
        list(history_profile.get("warnings") or []) + list(resume_profile.get("warnings") or [])
    ))
    merged = empty_profile(history_profile.get("profile_id") or resume_profile.get("profile_id"))
    merged["name"] = history_profile.get("name") or resume_profile.get("name")
    merged["headline"] = history_profile.get("headline") or resume_profile.get("headline")
    merged["location"] = history_profile.get("location") or resume_profile.get("location")
    merged["target_roles"] = list(dict.fromkeys(
        (history_profile.get("target_roles") or []) + (resume_profile.get("target_roles") or [])))[:5]
    merged["preferences"] = {**(resume_profile.get("preferences") or {}),
                             **(history_profile.get("preferences") or {})}
    merged["constraints"] = list(dict.fromkeys(
        (history_profile.get("constraints") or []) + (resume_profile.get("constraints") or [])))[:10]
    merged["languages"] = list({l.get("name", "").lower(): l for l in
                                (history_profile.get("languages") or [])
                                + (resume_profile.get("languages") or [])}.values())
    merged["source_metadata"] = list(history_profile.get("source_metadata") or []) + \
        list(resume_profile.get("source_metadata") or [])

    conflicts: list[dict] = []
    history_roles = list(history_profile.get("experiences") or [])
    resume_roles = list(resume_profile.get("experiences") or [])
    matched_resume = set()
    for h_role in history_roles:
        h_bounds = (parse_month(h_role.get("start")), parse_month(h_role.get("end")))
        twin = None
        for i, r_role in enumerate(resume_roles):
            if i in matched_resume:
                continue
            if not same_company(h_role.get("company"), r_role.get("company")):
                continue
            if _overlap(h_bounds, (parse_month(r_role.get("start")), parse_month(r_role.get("end")))):
                twin = i
                break
        if twin is None:
            merged_role = {**h_role, "provenance": list(h_role.get("provenance") or [PROVENANCE_LINKEDIN])}
            merged["experiences"].append(merged_role)
            continue
        matched_resume.add(twin)
        r_role = resume_roles[twin]
        role = {
            "title": r_role.get("title") or h_role.get("title"),
            "company": h_role.get("company") or r_role.get("company"),
            "start": r_role.get("start") or h_role.get("start"),
            "end": r_role.get("end") or h_role.get("end"),
            "skills": list(dict.fromkeys((r_role.get("skills") or []) + (h_role.get("skills") or [])))[:20],
            "achievements": list(r_role.get("achievements") or []) + list(h_role.get("achievements") or []),
            "provenance": list(dict.fromkeys(
                (r_role.get("provenance") or []) + (h_role.get("provenance") or []))),
        }
        if r_role.get("title") and h_role.get("title") and \
                normalize_skill(r_role["title"]) != normalize_skill(h_role["title"]):
            conflicts.append({
                "kind": "title_mismatch",
                "summary": f"{role['company']}: LinkedIn says '{h_role['title']}', résumé says '{r_role['title']}'.",
                "linkedin_value": h_role["title"], "resume_value": r_role["title"],
                "needs_confirmation": True,
            })
        if r_role.get("start") and h_role.get("start") and \
                parse_month(r_role["start"]) != parse_month(h_role["start"]):
            conflicts.append({
                "kind": "dates_mismatch",
                "summary": f"{role['company']}: LinkedIn start {h_role['start']}, résumé start {r_role['start']}.",
                "linkedin_value": h_role["start"], "resume_value": r_role["start"],
                "needs_confirmation": True,
            })
        merged["experiences"].append(role)

    for i, r_role in enumerate(resume_roles):
        if i not in matched_resume:
            merged["experiences"].append({**r_role, "provenance": list(r_role.get("provenance") or [PROVENANCE_RESUME])})

    for skill in (history_profile.get("skills") or []) + (resume_profile.get("skills") or []):
        for item in skill.get("evidence") or []:
            _add_skill(merged, skill["name"], item)

    for key in ("education", "certifications", "projects"):
        combined: list[dict] = []
        seen: set[str] = set()
        for entry in (history_profile.get(key) or []) + (resume_profile.get(key) or []):
            dedupe_key = normalize_skill(entry.get("name") or entry.get("degree") or "")
            if dedupe_key and dedupe_key in seen:
                continue
            if dedupe_key:
                seen.add(dedupe_key)
            combined.append(entry)
        merged[key] = combined

    merged["warnings"] = warnings
    merged["conflicts"] = conflicts
    return merged


# --- completeness and LLM-facing summary -----------------------------------------


def completeness(profile: dict) -> float:
    """0-1 estimate of how much career evidence this profile carries.

    Drives confidence and the missing-evidence vs confirmed-gap distinction.
    """
    roles = profile.get("experiences") or []
    dated = [r for r in roles if parse_month(r.get("start")) and
             (is_present(r.get("end")) or parse_month(r.get("end")))]
    skills = profile.get("skills") or []
    evidenced = [s for s in skills if any(
        (item.get("level") in ("demonstrated", "applied")) for item in s.get("evidence") or [])]
    score = 0.0
    score += 0.25 if roles else 0.0
    score += 0.25 * (len(dated) / len(roles) if roles else 0.0)
    score += 0.20 * (len(evidenced) / len(skills) if skills else 0.0)
    score += 0.10 if profile.get("education") else 0.0
    score += 0.10 if any(r.get("achievements") for r in roles) or profile.get("projects") else 0.0
    score += 0.05 if profile.get("certifications") else 0.0
    score += 0.05 if skills else 0.0
    return round(min(score, 1.0), 2)


def summarize_for_prompt(profile: dict) -> dict:
    """Bounded, redacted profile view for the LLM context block.

    Skill *names* and evidence *tiers* pass through; raw résumé paragraphs and
    PII (emails/phones/URLs) never leave this module.
    """
    summary = {
        "schema_version": SCHEMA_VERSION,
        "profile_id": profile.get("profile_id"),
        "name": bool(profile.get("name")),
        "headline": redact(profile.get("headline") or "")[:80],
        "roles": [
            {"title": r.get("title")[:60], "company": redact(r.get("company"))[:60],
             "start": r.get("start"), "end": r.get("end"),
             "skills": r.get("skills", [])[:10]}
            for r in (profile.get("experiences") or [])[:8]
        ],
        "skills": [
            {"name": s["name"][:40], "tier": s.get("tier"), "level": s.get("level")}
            for s in (profile.get("skills") or [])[:25]
        ],
        "education": [e.get("degree", "")[:60] for e in (profile.get("education") or [])[:4]],
        "certifications": [c.get("name", "")[:60] for c in (profile.get("certifications") or [])[:6]],
        "projects": [p.get("name", "")[:60] for p in (profile.get("projects") or [])[:6]],
        "quantified_achievements": sum(
            1 for r in (profile.get("experiences") or []) for a in r.get("achievements", []) if a.get("quantified")
        ),
        "target_roles": profile.get("target_roles") or [],
        "warnings": (profile.get("warnings") or [])[:8],
        "conflicts": (profile.get("conflicts") or [])[:6],
    }
    return json.loads(json.dumps(summary))  # plain JSON-safe copy


def needs_confirmation(profile: dict) -> list[str]:
    return [c.get("summary", "") for c in (profile.get("conflicts") or []) if c.get("needs_confirmation")]


def latest_role(profile: dict, as_of: date | None = None) -> dict | None:
    """The most-current role by DATES, not by list order: a present-flagged
    role wins, then the latest parsed end date, then latest start. Ties keep
    input order (deterministic); titles keep their original casing."""
    roles = [r for r in (profile.get("experiences") or []) if isinstance(r, dict)]
    if not roles:
        return None

    def recency(role: dict) -> tuple:
        end = parse_month(role.get("end"), as_of)
        start = parse_month(role.get("start"), as_of)
        return (1 if is_present(role.get("end")) else 0, end or (0, 0), start or (0, 0))

    return max(roles, key=recency)
