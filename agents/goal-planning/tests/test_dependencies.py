import pytest

from goal_planning.dependencies import build_dependencies


def test_topological_order_eligibility_parallel(plan):
    graph = build_dependencies(plan.tasks)
    positions = {tid: i for i, tid in enumerate(graph.topological_order)}
    assert all(positions[a] < positions[b] for a, b in graph.edges)
    assert graph.eligible == [plan.tasks[0].id]
    assert plan.tasks[1].id in graph.blocked
    assert graph.downstream_importance[plan.tasks[0].id] == 1
    independent = plan.tasks[1].model_copy(update={"id": "independent", "prerequisites": []})
    graph = build_dependencies([*plan.tasks, independent])
    assert independent.id in graph.parallel_groups[0]


def test_cycle_and_missing(plan):
    tasks = [t.model_copy(deep=True) for t in plan.tasks]
    tasks[0].prerequisites = [tasks[-1].id]
    with pytest.raises(ValueError, match="Circular"):
        build_dependencies(tasks)
    tasks[0].prerequisites = ["missing"]
    with pytest.raises(ValueError, match="Missing prerequisite"):
        build_dependencies(tasks)
    with pytest.raises(ValueError, match="unique"):
        build_dependencies([tasks[0], tasks[0]])
