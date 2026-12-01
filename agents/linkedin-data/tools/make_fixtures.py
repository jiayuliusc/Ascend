"""Generates fictional mock fixtures shaped like SocialFetch /v2/linkedin responses. All people are invented."""
import json, sys
from pathlib import Path
root = Path(sys.argv[1]); (root / "profiles").mkdir(parents=True, exist_ok=True)

def d(y, m=None): return {"year": y, "month": m, "day": None}
def pos(title, org, slug, s, e=None, etype="Full-time", desc=None, skills=(), loc=None):
    return {"title": title, "organizationName": org, "organizationSlug": slug,
            "organization": {"id": None, "name": org, "url": f"https://www.linkedin.com/company/{slug}/", "logoUrl": None},
            "employmentType": etype, "start": s, "end": e, "isCurrent": e is None, "description": desc,
            "location": loc, "skills": list(skills)}
def edu(name, deg, field, s, e, acts=None, desc=None, sid="100001", url="https://www.linkedin.com/school/usc/"):
    return {"schoolName": name, "schoolId": sid, "schoolUrl": url, "degreeName": deg, "fieldOfStudy": field,
            "start": s, "end": e, "activities": acts, "description": desc, "grade": None}
USC = "University of Southern California"

people = [
 dict(entityId="ACoMOCK001", handle="maya-chen-mock", fullName="Maya Chen", headline="Software Engineer at Google",
      location="Mountain View, California, United States", summary="Backend + infra. USC Viterbi '20.",
      fullPositions=[
        pos("Engineering Practicum Intern", "Google", "google", d(2018,5), d(2018,8), "Internship", "Built a dashboard for Ads quality metrics in Go.", ["Go"]),
        pos("Undergraduate Research Assistant", "USC Information Sciences Institute", "usc-isi", d(2018,9), d(2019,5), "Part-time", "NLP research on low-resource translation; co-authored workshop paper.", ["PyTorch"]),
        pos("Course Producer, CSCI 104", "University of Southern California", "usc", d(2019,1), d(2020,5), "Part-time", "Held office hours for 300+ students in data structures."),
        pos("Software Engineering Intern", "Google", "google", d(2019,6), d(2019,9), "Internship", "Cut p99 latency 18% on a Spanner-backed service.", ["C++", "Spanner"]),
        pos("Software Engineer III", "Google", "google", d(2020,8), None, "Full-time", "Storage infrastructure for Google Cloud.", ["C++", "Distributed Systems"]),
      ],
      education=[edu(USC, "Bachelor of Science - BS", "Computer Science", d(2016,8), d(2020,5),
                     "Association for Computing Machinery (ACM), Trojan Robotics; Women in Computing (WiC), HackSC organizer",
                     "Viterbi School of Engineering. Dean's List.")],
      skills=[{"name": n} for n in ["C++", "Python", "Go", "Distributed Systems", "Data Structures", "PyTorch"]],
      projects=[{"title": "Trojan Robotics autonomous rover", "description": "Path planning in ROS for URC.", "url": None, "start": d(2017,9), "end": d(2019,5)},
                {"title": "Open-source contributor: gRPC", "description": "Docs and bug fixes.", "url": None, "start": d(2021,3), "end": None}],
      courses=[{"title": "Data Structures and Object Oriented Design", "number": "CSCI 104"},
               {"title": "Introduction to Algorithms and Theory of Computing", "number": "CSCI 270"},
               {"title": "Operating Systems", "number": "CSCI 350"}],
      honorsAndAwards=[{"title": "Google STEP Intern", "issuer": "Google", "date": d(2018,5), "description": None},
                       {"title": "Viterbi Undergraduate Research Fellowship", "issuer": "USC Viterbi", "date": d(2018,9), "description": None}],
      organizations=[], volunteering=[], certifications=[]),
 dict(entityId=None, handle="daniel-okafor-mock", fullName="Daniel Okafor", headline="Senior Software Engineer @ Google | USC",
      location="Los Angeles, California, United States",
      fullPositions=[
        pos("Software Engineer Intern", "Snap Inc.", "snap-inc-co", d(2016,6), d(2016,9), "Internship", "Camera team, Android."),
        pos("SDE Intern", "Amazon", "amazon", d(2017,6), d(2017,9), "Internship", "Built an internal tool for fulfillment ops."),
        pos("Software Development Engineer", "Amazon", "amazon", d(2019,7), d(2021,9), "Full-time", "AWS Lambda control plane."),
        pos("Senior Software Engineer", "Google", "google", d(2021,10), None, "Full-time", "Kubernetes Engine (GKE)."),
      ],
      education=[edu(USC, "Bachelor of Science - BS", "Computer Engineering and Computer Science", d(2014,8), d(2018,5),
                     "National Society of Black Engineers (NSBE); HackSC; IEEE"),
                 edu(USC, "Master of Science - MS", "Computer Science", d(2018,8), d(2019,5), None, None)],
      skills=[{"name": n} for n in ["Java", "Kubernetes", "AWS", "Go"]],
      projects=[], courses=[], honorsAndAwards=[], organizations=[{"name": "NSBE USC Chapter", "position": "VP Technology", "start": d(2016,8), "end": d(2017,5), "description": None}],
      volunteering=[{"organizationName": "Code.org", "role": "Volunteer instructor", "start": d(2015,1), "end": d(2016,5), "description": None, "cause": "Education"}],
      certifications=[{"name": "AWS Certified Developer", "authority": "Amazon Web Services", "start": d(2020,2)}]),
 dict(entityId="ACoMOCK003", handle="priya-raman-mock", fullName="Priya Raman", headline="Product Manager at Google",
      fullPositions=[pos("Product Manager", "Google", "google", d(2021,1), None)],
      education=[edu(USC, "BS", "Business Administration", d(2015,8), d(2019,5))], skills=[]),
 dict(entityId="ACoMOCK004", handle="alex-rivera-mock", fullName="Alex Rivera", headline="Software Engineer at Google",
      fullPositions=[pos("Software Engineer", "Google", "google", d(2020,1), None)],
      education=[edu("University of South Carolina", "BS", "Computer Science", d(2015,8), d(2019,5), sid="100002",
                     url="https://www.linkedin.com/school/university-of-south-carolina/")], skills=[]),
 dict(entityId="ACoMOCK005", handle="jordan-lee-mock", fullName="Jordan Lee", headline="Software Engineer at YouTube",
      fullPositions=[pos("Software Engineering Intern", "YouTube", "youtube", d(2019,6), d(2019,9), "Internship"),
                     pos("Software Engineer", "YouTube", "youtube", d(2020,7), None)],
      education=[edu(USC, "Bachelor of Science - BS", "Computer Science (Games)", d(2016,8), d(2020,5), "Game Development Club (GDC); Trojan Marching Band")],
      skills=[{"name": "Unity"}, {"name": "C++"}]),
 dict(entityId="ACoMOCK006", handle="sam-patel-mock", fullName="Sam Patel", headline="Staff Engineer at Stripe (ex-Google)",
      fullPositions=[pos("Software Engineer", "Google", "google", d(2017,7), d(2022,3)),
                     pos("Staff Software Engineer", "Stripe", "stripe", d(2022,4), None)],
      education=[edu(USC, "BS", "Computer Science", d(2013,8), d(2017,5))], skills=[]),
 dict(entityId="ACoMOCK007", handle="chris-nguyen-mock", fullName="Chris Nguyen", headline="Software Engineering Manager at Google",
      fullPositions=[pos("Software Engineering Manager", "Google", "google", d(2019,1), None)],
      education=[edu(USC, "BS", "Computer Science", d(2008,8), d(2012,5))], skills=[]),
 dict(entityId="ACoMOCK008", handle="taylor-brooks-mock", fullName="Taylor Brooks", headline="SWE Intern @ Google | USC '27",
      fullPositions=[pos("Software Engineer Intern", "Google", "google", d(2026,6), None, "Internship")],
      education=[edu(USC, "BS", "Computer Science", d(2023,8), d(2027,5))], skills=[]),
 # Finance track. "Larkspur Capital" is a fictional firm, so these never collide with the backend's own
 # synthetic Goldman Sachs demo records.
 dict(entityId="ACoMOCK009", handle="riley-santos-mock", fullName="Riley Santos",
      headline="Investment Banking Analyst at Larkspur Capital",
      location="New York, New York, United States",
      fullPositions=[
        pos("Investment Banking Summer Analyst", "Larkspur Capital", "larkspur-capital", d(2023,6), d(2023,8), "Internship",
            "Built comparable-company and DCF models for two sell-side mandates.", ["Financial Modeling"]),
        pos("Investment Banking Analyst", "Larkspur Capital", "larkspur-capital", d(2024,7), None, "Full-time",
            "Technology M&A coverage.", ["Financial Modeling", "Valuation"]),
      ],
      education=[edu("USC Marshall School of Business", "Bachelor of Science - BS", "Business Administration (Finance)",
                     d(2020,8), d(2024,5), "Trojan Investment Society; Marshall Finance Association", None,
                     sid="100003", url="https://www.linkedin.com/school/usc-marshall/")],
      skills=[{"name": n} for n in ["Financial Modeling", "Valuation", "Excel", "PowerPoint"]],
      courses=[{"title": "Corporate Finance", "number": "FBE 441"}]),
 dict(entityId="ACoMOCK010", handle="casey-morgan-mock", fullName="Casey Morgan",
      headline="Investment Banking Summer Analyst @ Larkspur Capital | USC Marshall '27",
      fullPositions=[pos("Investment Banking Summer Analyst", "Larkspur Capital", "larkspur-capital", d(2026,6), None, "Internship")],
      education=[edu("USC Marshall School of Business", "BS", "Business Administration", d(2023,8), d(2027,5),
                     sid="100003", url="https://www.linkedin.com/school/usc-marshall/")], skills=[]),
]
for p in people:
    p.setdefault("firstName", p["fullName"].split()[0]); p.setdefault("lastName", p["fullName"].split()[-1])
    p["profileUrl"] = f"https://www.linkedin.com/in/{p['handle']}/"
    for k in ("projects", "courses", "honorsAndAwards", "organizations", "volunteering", "certifications"):
        p.setdefault(k, [])
    (root / "profiles" / f"{p['handle']}.json").write_text(json.dumps(p, indent=2))

# Search results are thin, like real search rows: identity + headline, sometimes currentPositions.
search = []
for p in people:
    row = {k: p.get(k) for k in ("entityId", "handle", "fullName", "firstName", "lastName", "headline", "profileUrl", "location")}
    if p["handle"] in ("priya-raman-mock", "chris-nguyen-mock"):  # rows that already show the current job
        row["currentPositions"] = [x for x in p["fullPositions"] if x["isCurrent"]]
    search.append(row)
(root / "people_search.json").write_text(json.dumps(search, indent=2))
(root / "schools_search.json").write_text(json.dumps([
    {"organizationId": "100001", "name": USC, "subtitle": "School • Los Angeles, CA", "url": "https://www.linkedin.com/school/usc/", "logoUrl": None, "_aliases": ["usc"]},
    {"organizationId": "100002", "name": "University of South Carolina", "subtitle": "School • Columbia, SC", "url": "https://www.linkedin.com/school/university-of-south-carolina/", "logoUrl": None, "_aliases": ["usc"]},
    {"organizationId": "100003", "name": "USC Marshall School of Business", "subtitle": "School • Los Angeles, CA", "url": "https://www.linkedin.com/school/usc-marshall/", "logoUrl": None},
], indent=2))
(root / "organizations.json").write_text(json.dumps([
    {"liveOrganizationId": "900001", "name": "Google", "universalName": "google", "slug": "google", "type": "COMPANY"},
    {"liveOrganizationId": "900002", "name": "YouTube", "universalName": "youtube", "slug": "youtube", "type": "COMPANY"},
    {"liveOrganizationId": "900003", "name": "Amazon", "universalName": "amazon", "slug": "amazon", "type": "COMPANY"},
    {"liveOrganizationId": "900004", "name": "Stripe", "universalName": "stripe", "slug": "stripe", "type": "COMPANY"},
    {"liveOrganizationId": "900005", "name": "Larkspur Capital", "universalName": "larkspur-capital", "slug": "larkspur-capital", "type": "COMPANY"},
    {"liveOrganizationId": "900006", "name": "Larkspur Capital Advisors", "universalName": "larkspur-capital-advisors", "slug": "larkspur-capital-advisors", "type": "COMPANY"},
], indent=2))
print("wrote", len(people), "profiles")
