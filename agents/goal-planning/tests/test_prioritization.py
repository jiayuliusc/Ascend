from datetime import date

import pytest

from goal_planning.prioritization import effective_deadlines, rank_tasks
from goal_planning.schemas import PriorityConfig


def test_scores_deadline_and_preferences(plan):
    day = date(2026, 11, 30)
    old = rank_tasks(plan.tasks, plan.graph, plan.constraints, day)
    plan.tasks[-1].deadline = day
    deadlines = effective_deadlines(plan.tasks, plan.graph, None)
    assert all(deadlines[t.id] == day for t in plan.tasks)
    new = rank_tasks(plan.tasks, plan.graph, plan.constraints, day)
    assert all(new[tid] > old[tid] for tid in new)
    plan.constraints.learning_methods = ["diagnostic"]
    assert (
        rank_tasks(plan.tasks, plan.graph, plan.constraints, day)[plan.tasks[0].id]
        > new[plan.tasks[0].id]
    )


def test_config_weights_and_aging(plan):
    with pytest.raises(ValueError):
        PriorityConfig(relevance=0.9)
    old = rank_tasks(plan.tasks, plan.graph, plan.constraints, date(2026, 11, 30))
    later = rank_tasks(plan.tasks, plan.graph, plan.constraints, date(2027, 1, 1))
    assert all(later[t] > old[t] for t in old)
