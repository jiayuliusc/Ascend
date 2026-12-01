"""DAG construction and analysis using Python's standard graphlib."""

from graphlib import CycleError, TopologicalSorter

from .schemas import DependencyGraph, LearningTask


def build_dependencies(tasks: list[LearningTask]) -> DependencyGraph:
    by_id = {t.id: t for t in tasks}
    if len(by_id) != len(tasks):
        raise ValueError("Task identifiers must be unique")
    parents = {t.id: set(t.prerequisites) for t in tasks}
    missing = sorted({p for values in parents.values() for p in values if p not in by_id})
    if missing:
        raise ValueError("Missing prerequisite identifiers: " + ", ".join(missing))
    try:
        order = list(TopologicalSorter(parents).static_order())
    except CycleError as exc:
        raise ValueError("Circular task prerequisites are not allowed") from exc
    descendants = {tid: set() for tid in order}
    for tid in reversed(order):
        for parent in parents[tid]:
            descendants[parent].add(tid)
            descendants[parent].update(descendants[tid])
    done = {t.id for t in tasks if t.status in ("completed", "skipped")}
    eligible = [tid for tid in order if tid not in done and parents[tid] <= done]
    blocked = [tid for tid in order if tid not in done and tid not in eligible]
    depth = {}
    for tid in order:
        depth[tid] = 1 + max((depth[p] for p in parents[tid]), default=-1)
    return DependencyGraph(
        nodes=list(by_id),
        edges=[(p, tid) for tid in order for p in sorted(parents[tid])],
        topological_order=order,
        eligible=eligible,
        blocked=blocked,
        parallel_groups=[
            [tid for tid in order if depth[tid] == d and tid not in done]
            for d in sorted(set(depth.values()))
        ],
        downstream_importance={
            tid: len(descendants[tid]) / max(1, len(tasks) - 1) for tid in order
        },
    )
