"""Ascend API — HTTP bridge between the UI and the agent cores.

    uv run uvicorn server:app --reload --port 8787

The UI's Vite dev server proxies /api here. Each browser sends an
`X-Session-Id` header (random, kept in localStorage); state lives in memory.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"))

from fastapi import FastAPI, File, Form, Header, HTTPException, UploadFile  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402

from bridge import Bridge, BridgeError, study_engine  # noqa: E402

MAX_RESUME_BYTES = 5 * 1024 * 1024

app = FastAPI(title="Ascend API", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o for o in os.environ.get("ASCEND_CORS_ORIGINS", "").split(",") if o],
    allow_methods=["*"],
    allow_headers=["*"],
)
bridge = Bridge()


def _sid(value: str | None) -> str:
    if not value or len(value) > 100:
        raise HTTPException(400, "missing X-Session-Id header")
    return value


def _run(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except BridgeError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/api/health")
def health():
    return {
        "ok": True,
        "linkedin_mode": os.environ.get("PATHWISE_LINKEDIN_MODE", "mock"),
        "onet": bool(os.environ.get("ONET_API_KEY")),
        "study_engine": study_engine(),
    }


@app.post("/api/start")
async def start(
    school: str = Form(""),
    major: str = Form(""),
    graduationYear: str = Form(""),
    targetRole: str = Form(""),
    company: str = Form(""),
    linkedin: str = Form(""),
    resume: UploadFile | None = File(None),
    x_session_id: str | None = Header(None),
):
    data = None
    if resume is not None and resume.filename:
        data = await resume.read(MAX_RESUME_BYTES + 1)
        if len(data) > MAX_RESUME_BYTES:
            raise HTTPException(413, "résumé is larger than 5 MB")
    form = {"school": school, "major": major, "graduationYear": graduationYear, "targetRole": targetRole, "company": company}
    return _run(bridge.start, _sid(x_session_id), form, resume.filename if resume else None, data)


@app.get("/api/alumni")
def alumni(x_session_id: str | None = Header(None)):
    return bridge.alumni(_sid(x_session_id))


@app.get("/api/trajectories")
def trajectories(x_session_id: str | None = Header(None)):
    return _run(bridge.trajectories, _sid(x_session_id))


class ConfirmBody(BaseModel):
    pathId: str = Field(max_length=40)
    timezone: str | None = Field(default=None, max_length=64)


@app.post("/api/plan")
def confirm(body: ConfirmBody, x_session_id: str | None = Header(None)):
    return _run(bridge.confirm, _sid(x_session_id), body.pathId, body.timezone)


@app.get("/api/plan")
def plan(x_session_id: str | None = Header(None)):
    result = bridge.plan(_sid(x_session_id))
    if result is None:
        raise HTTPException(404, "no plan yet. confirm a path first!")
    return result


@app.post("/api/plan/defer")
def defer(x_session_id: str | None = Header(None)):
    return _run(bridge.defer, _sid(x_session_id))


class SessionBody(BaseModel):
    goal: str = Field(max_length=300)
    duration: int = Field(ge=1, le=600)
    notes: str = Field(default="", max_length=2000)
    taskId: str | None = Field(default=None, max_length=64)


@app.post("/api/sessions")
def log_session(body: SessionBody, x_session_id: str | None = Header(None)):
    return _run(bridge.log_session, _sid(x_session_id), body.goal, body.duration, body.notes, body.taskId)


@app.get("/api/progress")
def progress(x_session_id: str | None = Header(None)):
    return bridge.progress(_sid(x_session_id))


class CompleteBody(BaseModel):
    evidence: str = Field(min_length=1, max_length=4000)
    score: float | None = Field(default=None, ge=0, le=1)


@app.post("/api/tasks/{task_id}/complete")
def complete_task(task_id: str, body: CompleteBody, x_session_id: str | None = Header(None)):
    """StudyCoach: mark a plan task complete with evidence (score >= 0.85 = mastered)."""
    if len(task_id) > 64:
        raise HTTPException(400, "invalid task id")
    return _run(bridge.complete_task, _sid(x_session_id), task_id, body.evidence, body.score)
