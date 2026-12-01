import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
# GoalPlanner's own models are used only as a *contract check* in tests: StudyCoach's
# runtime never imports them.
GOAL_PLANNING = HERE.parent.parent / "goal-planning" / "src"
if GOAL_PLANNING.exists() and str(GOAL_PLANNING) not in sys.path:
    sys.path.append(str(GOAL_PLANNING))


@pytest.fixture()
def handoff() -> dict:
    return json.loads((HERE / "fixtures" / "handoff.json").read_text())


@pytest.fixture()
def coach(handoff):
    from study_coach import StudyCoach

    c = StudyCoach()
    c.sync_plan(handoff)
    return c


# Task / session ids from the real GoalPlanner demo handoff (fixtures/handoff.json).
ML_SPLIT = "gp_aa6795b28ee9b016"  # pending, 210 min, no prerequisites
STATS_DONE = "gp_e1b019f770ac660d"  # already completed
EVALUATE = "gp_96261572b5e8b4f5"  # needs STATS_DONE (done)
COMPARE = "gp_9ecad55b20213f69"  # needs ML_SPLIT (pending)
