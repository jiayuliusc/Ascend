"""Validated PathFinder v2 input. Unknown extensions remain compatible."""

import json
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

Text = Annotated[str, Field(min_length=1, max_length=2000)]
Score = Annotated[StrictInt, Field(ge=0, le=100)]


class InputModel(BaseModel):
    model_config = ConfigDict(extra="allow")

    @model_validator(mode="before")
    @classmethod
    def reject_schedules(cls, value):
        if isinstance(value, dict):
            for key in value:
                if any(fragment in key.lower() for fragment in ("daily", "weekly", "schedule")):
                    raise ValueError("PathFinder input must contain outcomes, not schedules")
        return value


class Scores(InputModel):
    readiness: Score
    transferability: Score
    evidence_strength: Score
    transition_difficulty: Literal["low", "medium", "high"]


class SkillGap(InputModel):
    skill: Text
    current_level: Annotated[StrictInt, Field(ge=0, le=4)]
    required_level: Annotated[StrictInt, Field(ge=0, le=4)]
    gap_type: Literal["confirmed_gap", "missing_evidence", "unverified"]
    priority: Literal["low", "medium", "high"]
    source: Text


class Waypoint(InputModel):
    outcome: Text
    target_horizon: Text
    success_criteria: list[Text] = Field(default_factory=list, max_length=30)


class SelectedPath(InputModel):
    title: Text
    estimated_months: Annotated[StrictInt, Field(ge=1, le=120)]
    roles: list[Text] = Field(default_factory=list)
    type: str | None = None
    rationale: str = ""
    confidence: Annotated[float, Field(ge=0, le=1)] | None = None


class Trajectory(InputModel):
    schema_version: Literal["2.0"]
    trajectory_id: Annotated[str, Field(pattern=r"^traj_.+")]
    profile_id: Annotated[str, Field(pattern=r"^anon-.+")]
    target_role: Text
    scores: Scores
    selected_path: SelectedPath
    waypoints: list[Waypoint] = Field(min_length=1, max_length=30)
    confidence: Annotated[float, Field(ge=0, le=1)]
    created_at: datetime
    skill_gaps: list[SkillGap] = Field(default_factory=list, max_length=100)


def parse_trajectory(text: str) -> Trajectory:
    text = text.strip()
    prefix = "Trajectory for goal planning:"
    if text.startswith(prefix):
        text = text[len(prefix) :].strip()
    if text.startswith("```json") and text.endswith("```"):
        text = text[7:-3].strip()
    elif text.startswith("```") and text.endswith("```"):
        text = text[3:-3].strip()
    if len(text) > 100_000:
        raise ValueError("Trajectory is too large")
    return Trajectory.model_validate(json.loads(text))
