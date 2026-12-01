"""Original, skill-specific exercise briefs with verifiable outputs.

Recipes are reusable learning activities, not inferred job requirements or career
scores. They cover a bounded skill set; unsupported domains ask for task details.
The linked primary documentation supports techniques, not the effort estimates.
"""

import re

from .schemas import LearningStep

ML_DOC = "https://scikit-learn.org/stable/common_pitfalls.html"
METRICS_DOC = "https://scikit-learn.org/stable/modules/model_evaluation.html"
STATS_DOC = "https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.bootstrap.html"
SQL_DOC = "https://www.postgresql.org/docs/current/tutorial-join.html"
PYTHON_DOC = "https://docs.python.org/3/tutorial/inputoutput.html"
RESEARCH_DOC = "https://www.gov.uk/service-manual/user-research/plan-round-of-user-research"
MATERIALS = "examples/materials/"


def step(key, action, minutes, instructions, deliverable, checks):
    return LearningStep(
        key=key,
        action=action,
        minutes=minutes,
        instructions=instructions,
        deliverable=deliverable,
        checks=checks,
    )


def skill_family(skill: str) -> str | None:
    words = re.sub(r"[^a-z0-9 ]", " ", skill.lower()).split()
    text = " ".join(words)
    if text in (
        "machine learning",
        "supervised learning",
        "regression models",
        "predictive modeling",
    ):
        return "ml"
    if text in ("statistics", "statistical analysis", "hypothesis testing", "probability"):
        return "statistics"
    if text in ("sql", "postgresql", "relational databases", "database querying"):
        return "sql"
    if text in ("python", "python programming"):
        return "python"
    if text in ("stakeholder interviews", "user research", "qualitative research", "interviewing"):
        return "research"
    if text in ("communication", "written communication", "business writing", "technical writing"):
        return "writing"
    return None


def practice(family: str, advanced: bool) -> list[LearningStep]:
    if family == "ml":
        foundation = [
            step(
                "split",
                "Create a leakage-safe train/test split",
                45,
                [
                    f"Open {MATERIALS}regression.csv; predict outcome from input_a and input_b.",
                    "Shuffle row IDs with seed 42, reserve 20% as test data, and save both ID lists.",
                    "Exclude row_id and outcome from the features; inspect missing values on training data only.",
                ],
                "split.json and data_audit.txt",
                [
                    "Train/test IDs are disjoint and together cover every row.",
                    "The target and row ID are excluded from features; seed and missing counts are recorded.",
                ],
            ),
            step(
                "baseline",
                "Measure a mean-prediction baseline",
                45,
                [
                    "Predict the training-target mean for every held-out row.",
                    "Compute held-out RMSE as sqrt(mean((actual - predicted)^2)).",
                    "Save row-level predictions and the baseline RMSE.",
                ],
                "baseline_predictions.csv and baseline_metrics.json",
                [
                    "The mean uses training targets only.",
                    "Saved RMSE matches a recomputation from saved predictions.",
                ],
            ),
        ]
        applied = [
            step(
                "pipeline",
                "Fit and evaluate a regression pipeline",
                60,
                [
                    "Fit missing-value imputation and a linear regression on training rows only.",
                    "Use the unchanged test IDs to produce predictions.",
                    "Compare model RMSE against the saved mean baseline; report the result even if it is worse.",
                ],
                "model_pipeline.py and comparison.csv",
                [
                    "Preprocessing is fit only on training data.",
                    "Baseline and model metrics use the identical held-out rows.",
                ],
            ),
            step(
                "validation",
                "Check cross-validation variation and residuals",
                60,
                [
                    "Keep test rows untouched; run five-fold cross-validation on training rows.",
                    "Report fold RMSE values and their mean/spread.",
                    "Inspect the five largest held-out residuals and write two plausible limitations.",
                ],
                "validation_report.txt and residuals.csv",
                [
                    "Five training-fold scores and split settings are recorded.",
                    "Residuals can be traced to row IDs; no test-driven tuning is presented as independent evaluation.",
                ],
            ),
        ]
        return applied if advanced else foundation + applied
    if family == "statistics":
        foundation = (
            []
            if advanced
            else [
                step(
                    "summaries",
                    "Calculate and interpret group summaries",
                    45,
                    [
                        f"Open {MATERIALS}experiment.csv and group score by cohort.",
                        "Calculate sample count, mean, median and sample standard deviation for each cohort.",
                        "Write two sentences distinguishing a typical value from variability.",
                    ],
                    "group_summary.csv and interpretation.txt",
                    [
                        "Each group count matches the CSV.",
                        "The report names the statistic and its units.",
                    ],
                )
            ]
        )
        return foundation + [
            step(
                "uncertainty",
                "Estimate a mean difference with a bootstrap interval",
                60,
                [
                    f"Use cohort A and B scores from {MATERIALS}experiment.csv.",
                    "Resample within each cohort 1000 times with replacement using seed 42.",
                    "For each resample calculate mean(B)-mean(A); report the 2.5th and 97.5th percentiles.",
                ],
                "bootstrap_results.csv and uncertainty_report.txt",
                [
                    "The report includes group sizes, observed difference, interval, seed and resample count.",
                    "Explain that this exercise uses a percentile bootstrap and list its limitations.",
                ],
            ),
            step(
                "assumptions",
                "Audit assumptions and write an evidence-based conclusion",
                60,
                [
                    "Check for missing scores, outliers and repeated participant IDs.",
                    "Compare the observed group difference with its uncertainty interval.",
                    "Write a 200-word conclusion that separates association from causation and identifies one sensitivity check.",
                ],
                "assumption_audit.txt and conclusion.txt",
                [
                    "All three data-quality checks have recorded results.",
                    "The conclusion states uncertainty and does not infer causation from this synthetic dataset.",
                ],
            ),
        ]
    if family == "sql":
        if advanced:
            return [
                step(
                    "aggregate",
                    "Write and verify a multi-table revenue query",
                    60,
                    [
                        f"Load {MATERIALS}commerce.sql in SQLite or adapt it to PostgreSQL.",
                        "Join customers and orders; aggregate paid revenue by region.",
                        "Include regions with no paid orders and compare totals with the supplied fixture notes.",
                    ],
                    "regional_revenue.sql and query_results.csv",
                    [
                        "Only paid orders contribute to revenue.",
                        "Regions with zero paid revenue remain present.",
                    ],
                ),
                step(
                    "edge-cases",
                    "Test SQL joins against duplicates and missing matches",
                    60,
                    [
                        "Write checks for an unmatched customer and a customer with two paid orders.",
                        "Explain when filtering after a LEFT JOIN drops zero-revenue groups.",
                        "Verify aggregate totals are not multiplied by duplicate joins.",
                    ],
                    "query_tests.sql and join_explanation.txt",
                    [
                        "At least three edge-case checks have expected and actual results.",
                        "The total reconciles to the paid orders source table.",
                    ],
                ),
            ]
        return [
            step(
                "select",
                "Query and filter the paid orders fixture",
                30,
                [
                    f"Load {MATERIALS}commerce.sql.",
                    "Select paid orders and calculate their total amount.",
                ],
                "paid_orders.sql",
                ["The result excludes pending orders and matches the fixture total."],
            ),
            step(
                "join",
                "Join customers to orders without losing unmatched customers",
                45,
                [
                    "Write INNER JOIN and LEFT JOIN versions.",
                    "Compare row counts and explain which customers disappear.",
                ],
                "join_comparison.sql and row_count_notes.txt",
                [
                    "Both queries run against the fixture.",
                    "The notes identify unmatched customers by ID.",
                ],
            ),
            step(
                "group",
                "Report paid revenue for every region",
                45,
                [
                    "Group by region and calculate paid revenue.",
                    "Keep zero-revenue regions and reconcile the grand total.",
                ],
                "regional_revenue.sql and results.csv",
                [
                    "Every region appears, including zero paid revenue.",
                    "The grand total equals paid orders revenue.",
                ],
            ),
        ]
    if family == "python":
        return [
            step(
                "parse",
                "Parse a CSV into validated records",
                45,
                [
                    f"Read {MATERIALS}regression.csv with csv.DictReader.",
                    "Convert numeric columns and report row-level validation failures without executing cell contents.",
                ],
                "load_records.py",
                [
                    "Valid records have typed numeric values.",
                    "Invalid rows produce a clear error with their row ID.",
                ],
            ),
            step(
                "functions",
                "Separate data validation from calculations",
                45,
                [
                    "Write pure functions for a numeric mean and missing-value counts.",
                    "Call them from a command-line entry point that writes JSON results.",
                ],
                "summarize.py and summary.json",
                [
                    "Functions handle empty input explicitly.",
                    "Repeated runs produce the same summary.",
                ],
            ),
            step(
                "tests",
                "Test the CSV processing edge cases",
                30,
                [
                    "Add tests for empty input, invalid numbers and a known small example.",
                    "Document the command to run the script and tests.",
                ],
                "test_summarize.py and run_instructions.txt",
                ["Three edge cases are tested.", "A clean run reproduces the documented output."],
            ),
        ]
    if family == "research":
        return [
            step(
                "guide",
                "Write a neutral stakeholder interview guide",
                45,
                [
                    f"Use the fictional outreach scenario in {MATERIALS}outreach_scenario.txt.",
                    "Write three research questions and five non-leading interview prompts.",
                    "Add an introduction, consent check and note-taking plan; do not contact real participants for this exercise.",
                ],
                "interview_guide.txt",
                [
                    "Every prompt maps to a research question.",
                    "Leading assumptions are rewritten as open questions.",
                ],
            ),
            step(
                "pilot",
                "Pilot the guide using a role-play and revise it",
                45,
                [
                    "Use a consenting peer for role-play or the fictional transcript; label the exercise accurately.",
                    "Record two confusing questions and revise them.",
                    "Separate direct observations from interpretations.",
                ],
                "pilot_notes.txt and revised_guide.txt",
                [
                    "Two revisions include reasons.",
                    "Simulated responses are clearly marked as simulated.",
                ],
            ),
            step(
                "synthesis",
                "Trace three findings to interview evidence",
                30,
                [
                    "Group observations into themes.",
                    "Write three findings, each linked to a quote or observation, plus one unresolved question.",
                ],
                "findings_matrix.csv",
                [
                    "Each finding cites an evidence entry.",
                    "No simulated result is presented as real stakeholder research.",
                ],
            ),
        ]
    if family == "writing":
        return [
            step(
                "brief",
                "Draft a one-page decision memo for a named audience",
                45,
                [
                    f"Read {MATERIALS}outreach_scenario.txt; identify the decision and audience.",
                    "Write a recommendation, two supporting observations and an explicit uncertainty.",
                ],
                "decision_memo.txt",
                [
                    "The first paragraph states the requested decision.",
                    "Claims distinguish scenario evidence from assumptions.",
                ],
            ),
            step(
                "revise",
                "Revise the memo using an audience checklist",
                45,
                [
                    "Remove unexplained jargon and unsupported claims.",
                    "Ask a consenting peer to identify the requested action, or perform a clearly labeled self-review.",
                ],
                "revised_memo.txt and review_checklist.txt",
                [
                    "The intended action and rationale are explicit.",
                    "Two edits are recorded with their reasons.",
                ],
            ),
        ]
    raise ValueError("Unsupported exercise family")


def diagnostic(family: str, skill: str, demonstration: bool = False) -> list[LearningStep]:
    # A diagnostic requests observable evidence before prescribing remedial study.
    reference = practice(family, advanced=True)[0]
    return [
        step(
            "sample",
            f"Demonstrate {skill}: {reference.action.lower()}",
            40,
            [
                "Attempt this work sample using current knowledge; record where help is needed.",
                *reference.instructions,
            ],
            reference.deliverable,
            reference.checks,
        ),
        step(
            "rubric",
            f"Assess the {skill} work sample against its checks",
            20,
            [
                "Mark each check pass, fail or not yet evidenced.",
                "Attach the artifact and note which result supports your current skill claim; do not infer inability from missing evidence.",
            ],
            "diagnostic_rubric.txt",
            [
                "Each check has an observation linked to the work sample.",
                "Unsupported skills remain unverified until assessed.",
            ],
        ),
    ]


def project_steps(family: str, outcome: str, criteria: list[str]) -> list[LearningStep]:
    # Two independent project contexts honor upstream "two evaluated projects" criteria.
    two = any(re.search(r"\b(two|2)\s+(evaluated\s+)?projects?\b", c, re.I) for c in criteria)
    count = 2 if two else 1
    briefs = {
        "ml": [
            (
                "Compare a regression model with a mean baseline",
                "regression.csv",
                "Use a fixed 80/20 split, train-only preprocessing, held-out RMSE and row-level residuals.",
            ),
            (
                "Repeat the regression evaluation on a distinct target",
                "regression.csv",
                "Predict secondary_outcome; exclude both outcome columns from features. Use different saved split IDs. "
                "Treat this as a second synthetic exercise, not independent real-world portfolio evidence.",
            ),
        ],
        "statistics": [
            (
                "Evaluate the difference between two groups",
                "experiment.csv",
                "Estimate mean(B)-mean(A), quantify bootstrap uncertainty, and document sampling assumptions.",
            ),
            (
                "Audit the sensitivity of a group comparison",
                "experiment_replication.csv",
                "Analyze a separately generated sample; compare mean and median differences and report uncertainty.",
            ),
        ],
        "sql": [
            (
                "Build a regional revenue report",
                "commerce.sql",
                "Join customers/orders, filter paid orders and preserve zero-revenue regions.",
            ),
            (
                "Build a repeat-customer report",
                "commerce.sql",
                "Find customers with at least two paid orders and reconcile their revenue to source rows.",
            ),
        ],
        "python": [
            (
                "Package a reproducible CSV summary command",
                "regression.csv",
                "Validate records, calculate summaries, write JSON and include empty/invalid input tests.",
            ),
            (
                "Reuse the command on a different CSV schema",
                "experiment.csv",
                "Make column names configurable, preserve validation behavior and add schema-specific tests.",
            ),
        ],
        "research": [
            (
                "Produce a stakeholder research proposal",
                "outreach_scenario.txt",
                "Link research questions, five neutral interview prompts, consent and a findings template.",
            ),
            (
                "Evaluate and revise the proposal with a pilot",
                "outreach_scenario.txt",
                "Use labeled role-play or a consenting peer; record observations and revise two weak prompts.",
            ),
        ],
        "writing": [
            (
                "Write a decision memo for the program lead",
                "outreach_scenario.txt",
                "State a recommendation, cite two scenario observations, and disclose uncertainty.",
            ),
            (
                "Adapt the memo for a community audience",
                "outreach_scenario.txt",
                "Preserve evidence while changing terminology, tone and requested action for the audience.",
            ),
        ],
    }
    result = []
    for index, (title, material, scope) in enumerate(briefs[family][:count], 1):
        result.extend(
            [
                step(
                    f"project-{index}-build",
                    title,
                    60,
                    [
                        f"Start from {MATERIALS}{material}.",
                        scope,
                        f"Connect the work to the source requirement: {outcome}.",
                    ],
                    f"project_{index}/artifact and project_{index}/README.txt",
                    [
                        f"The artifact implements this scope: {scope}",
                        "The README records inputs, commands, assumptions and output.",
                    ],
                ),
                step(
                    f"project-{index}-evaluate",
                    f"Evaluate project {index} and record revisions",
                    60,
                    [
                        "Reproduce the artifact from its instructions.",
                        "Check every source criterion: " + "; ".join(criteria),
                        "Request feedback from a consenting reviewer; record pending feedback if unavailable rather than invent it.",
                    ],
                    f"project_{index}/evaluation_checklist.txt and revision_log.txt",
                    [
                        "Each criterion is mapped to evidence or marked pending.",
                        "Reviewer feedback is attributed accurately; unresolved requirements stay open.",
                    ],
                ),
            ]
        )
    return result


def resource_for(family: str) -> list[str]:
    return {
        "ml": [ML_DOC, METRICS_DOC],
        "statistics": [STATS_DOC],
        "sql": [SQL_DOC],
        "python": [PYTHON_DOC],
        "research": [RESEARCH_DOC],
        "writing": [],
    }[family]


def validate_guidance(steps: list[LearningStep]) -> None:
    """Reject structurally vague or duplicated assignments; not a semantic truth oracle."""
    if not steps:
        raise ValueError(
            "Provide concrete work steps with instructions, an output and completion checks"
        )
    keys = [s.key for s in steps]
    if len(keys) != len(set(keys)):
        raise ValueError("Work step keys must be unique within the task")
    if len({s.action.lower() for s in steps}) != len(steps):
        raise ValueError("Each checkpoint needs a distinct action")
    for item in steps:
        if re.match(r"^(learn|study|understand|practice|work on)\b", item.action, re.I):
            raise ValueError(
                "Use a concrete action, such as implement, calculate, write or evaluate"
            )
        if len(item.deliverable.strip()) < 5 or any(len(c.strip()) < 12 for c in item.checks):
            raise ValueError("Name an artifact and observable completion checks")


def configure_task(
    task, family: str | None, outcome: str, criteria: list[str], advanced: bool = False
):
    """Return an atomically validated task with explicit, bounded exercise checkpoints."""
    from .schemas import LearningTask

    data = task.model_dump()
    if family and task.category in ("practice", "diagnostic", "demonstration", "project"):
        if task.category == "practice":
            steps = practice(family, advanced)
        elif task.category in ("diagnostic", "demonstration"):
            steps = diagnostic(family, task.skill, task.category == "demonstration")
        else:
            steps = project_steps(family, outcome, criteria)
        data.update(
            steps=[s.model_dump() for s in steps],
            estimated_minutes=sum(s.minutes for s in steps),
            title=steps[0].action
            if len(steps) == 1
            else f"{steps[0].action}; then {steps[-1].action.lower()}",
            description=f"Exercise sequence for {outcome}. Reuse demonstrated strengths; "
            "these are initial work samples, not proof of career mastery.",
            resources=resource_for(family),
            guidance_source="curated",
            needs_details=None,
        )
    elif task.category == "review":
        steps = [
            step(
                "review-evidence",
                "Check the evidence against the source milestone rubric",
                30,
                [
                    "Open the completed deliverables and their evaluation checklists.",
                    "Map every source criterion to an artifact: " + "; ".join(criteria),
                    "Mark missing evidence explicitly; do not mark a source milestone achieved from elapsed study time.",
                ],
                "milestone_evidence_map.txt",
                [
                    "Every source criterion has a cited artifact or a pending status.",
                    "The source criterion wording is preserved.",
                ],
            ),
            step(
                "feedback",
                "Request feedback and document the next revision",
                30,
                [
                    "Ask an appropriate consenting reviewer to assess the mapped evidence.",
                    "Record real feedback or pending reviewer availability; list the next two improvements.",
                ],
                "reviewer_feedback.txt and next_revision.txt",
                [
                    "Feedback is attributed and not fabricated.",
                    "Two improvements name a concrete artifact and change.",
                ],
            ),
        ]
        data.update(
            steps=[s.model_dump() for s in steps],
            estimated_minutes=60,
            title="Map milestone evidence and record reviewer feedback",
            guidance_source="curated",
        )
        if not family:
            data["needs_details"] = (
                f"Which concrete deliverable and tools will demonstrate this outcome: {outcome}?"
            )
    else:
        question = (
            f"What specific work sample and tools should demonstrate {task.skill or outcome}?"
        )
        steps = [
            step(
                "scope",
                "Write a one-page work-sample brief",
                40,
                [
                    f"Use the source requirement: {outcome}.",
                    "Name an intended audience, a concrete artifact, and the tools you can use.",
                    "List three observable checks that would distinguish a successful artifact.",
                ],
                "work_sample_brief.txt",
                [
                    "The brief names an artifact, audience and tools.",
                    "Three checks can be verified by reviewing the artifact.",
                ],
            ),
            step(
                "scope-check",
                "Check the brief against the career requirement",
                20,
                [
                    "Map the proposed artifact to each source criterion: " + "; ".join(criteria),
                    "Write down any missing information before choosing a specialist exercise.",
                ],
                "requirement_mapping.txt",
                [
                    "Each criterion is mapped or marked unresolved.",
                    "Uncertain domain requirements are stated as questions.",
                ],
            ),
        ]
        data.update(
            steps=[s.model_dump() for s in steps],
            estimated_minutes=60,
            title=f"Define a concrete work sample for {task.skill or outcome}",
            guidance_source="curated",
        )
        # Scoping can proceed, but a specialist project waits for actual task details.
        if task.category == "project":
            data["needs_details"] = question
    if task.category != "project" or not family:
        data["success_criteria"] = [check for item in steps for check in item.checks]
    if task.skill:
        data["title"] += f" — {task.skill}"
    return LearningTask.model_validate(data)


def session_guidance(task, offset: int):
    """Find the checkpoint at cumulative acknowledged + newly planned effort."""
    boundary = 0
    for item in task.steps:
        if offset < boundary + item.minutes:
            return item, boundary + item.minutes - offset
        boundary += item.minutes
    return None, task.remaining


def configure_timebound_task(task):
    from .schemas import LearningTask

    if task.category == "interview":
        steps = [
            step(
                "evidence",
                "Select three real examples for interview answers",
                30,
                [
                    "Choose actual experiences relevant to the target role.",
                    "For each, record the situation, your action, result and evidence; leave unknown results explicit.",
                ],
                "interview_examples.txt",
                [
                    "Three examples distinguish your contribution from the team contribution.",
                    "No outcomes, employers or metrics are invented.",
                ],
            ),
            step(
                "rehearse",
                "Rehearse three answers and identify weak evidence",
                45,
                [
                    "Give a two-minute answer for each example.",
                    "Use a recording or consenting practice partner; note unclear reasoning or unsupported claims.",
                ],
                "rehearsal_notes.txt",
                [
                    "All three answers have timing and clarity notes.",
                    "Weak evidence is explicitly identified.",
                ],
            ),
            step(
                "improve",
                "Revise the answers and prepare two questions",
                45,
                [
                    "Rewrite each weak section using the recorded evidence.",
                    "Prepare two role-relevant questions and list anything to verify before the interview.",
                ],
                "revised_answers.txt and interview_questions.txt",
                [
                    "Revisions address the documented weaknesses.",
                    "Two questions are specific to the supplied role/opportunity.",
                ],
            ),
        ]
    else:
        steps = [
            step(
                "requirements",
                "Map application requirements to real evidence",
                30,
                [
                    "Read the opportunity requirements supplied by the student.",
                    "Create a requirement-to-artifact table and mark missing information; ask for the posting if unavailable.",
                ],
                "application_evidence_map.txt",
                [
                    "Every stated requirement has evidence or a clear gap.",
                    "Unknown requirements are not fabricated.",
                ],
            ),
            step(
                "package",
                "Assemble and check the application evidence package",
                30,
                [
                    "Gather the mapped artifacts and check eligibility, required files and deadline.",
                    "Record any unresolved gaps before submission; this task does not submit the application.",
                ],
                "application_checklist.txt",
                [
                    "Required files and eligibility checks are marked complete or unresolved.",
                    "The supplied deadline is recorded exactly.",
                ],
            ),
        ]
    data = task.model_dump()
    data.update(
        steps=[s.model_dump() for s in steps],
        estimated_minutes=sum(s.minutes for s in steps),
        guidance_source="curated",
    )
    return LearningTask.model_validate(data)
