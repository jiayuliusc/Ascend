"""Configurable initial engineering heuristic; no empirical validation is claimed."""

from datetime import date
from math import sqrt

from .schemas import DependencyGraph, LearningTask, PlanningConstraints


def effective_deadlines(
    tasks: list[LearningTask], graph: DependencyGraph, target: date | None
) -> dict[str, date | None]:
    deadlines = {t.id: min([d for d in (t.deadline, target) if d], default=None) for t in tasks}
    parents = {t.id: t.prerequisites for t in tasks}
    for tid in reversed(graph.topological_order):
        if deadlines[tid]:
            for parent in parents[tid]:
                deadlines[parent] = min([d for d in (deadlines[parent], deadlines[tid]) if d])
    return deadlines


def rank_tasks(
    tasks: list[LearningTask], graph: DependencyGraph, constraints: PlanningConstraints, today: date
) -> dict[str, float]:
    weights = constraints.priority_config
    deadlines = effective_deadlines(tasks, graph, constraints.target_deadline)
    result = {}
    for task in tasks:
        days = max(0, (deadlines[task.id] - today).days) if deadlines[task.id] else None
        urgency = 0 if days is None else 1 / (1 + days / 7)
        hours = task.remaining / 60
        base = (
            weights.relevance * task.relevance
            + weights.gap * task.gap_severity
            + weights.urgency * urgency
            + weights.downstream * graph.downstream_importance[task.id]
        ) / sqrt(hours + 1)
        age = min(1, max(0, (today - task.created_on).days) / 28)
        preference = float(task.category in constraints.learning_methods)
        result[task.id] = round(
            base
            + weights.aging_bonus * age
            + weights.preference_bonus * preference
            + task.user_priority,
            8,
        )
    return result
