"""Ascend API — HTTP bridge between the UI and the agent cores.

    uv run uvicorn server:app --port 8787      # one process: it owns the SQLite file

The UI's Vite dev server proxies /api here. Each browser sends an `X-Session-Id` header
(random, kept in localStorage). State is persisted to SQLite (ASCEND_DB_PATH, default
backend/.data/ascend.sqlite3) so progress survives reloads and restarts.
HTTP contract: CONTRACTS.md §5.
"""

from __future__ import annotations

import os
from pathlib import Path

if os.environ.get("PYTHON_DOTENV_DISABLED", "").strip().lower() not in ("1", "true", "yes", "y", "on"):
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).with_name(".env"))

from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile  # noqa: E402
from fastapi.exceptions import RequestValidationError  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402

from bridge import Bridge  # noqa: E402
from errors import ApiError  # noqa: E402
from store import StoreError  # noqa: E402

MAX_RESUME_BYTES = 5 * 1024 * 1024
DEFAULT_DB = Path(__file__).with_name(".data") / "ascend.sqlite3"


def db_path() -> str | None:
    raw = os.environ.get("ASCEND_DB_PATH")
    if raw is None:
        return str(DEFAULT_DB)
    return None if raw.strip().lower() in ("", "off", "none", "memory") else raw


app = FastAPI(title="Ascend API", version="1.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o for o in os.environ.get("ASCEND_CORS_ORIGINS", "").split(",") if o],
    allow_methods=["*"],
    allow_headers=["*"],
)
bridge = Bridge(store_path=db_path())


@app.exception_handler(ApiError)
async def _api_error(_: Request, exc: ApiError):
    return JSONResponse(exc.body(), status_code=exc.status)


@app.exception_handler(StoreError)
async def _store_error(_: Request, exc: StoreError):
    err = ApiError(409, "state_conflict", str(exc), retryable=True)
    return JSONResponse(err.body(), status_code=409)


@app.exception_handler(HTTPException)
async def _http_error(_: Request, exc: HTTPException):
    code = {400: "bad_request", 404: "not_found", 413: "too_large"}.get(exc.status_code, "http_error")
    return JSONResponse(ApiError(exc.status_code, code, str(exc.detail)).body(), status_code=exc.status_code)


@app.exception_handler(RequestValidationError)
async def _validation_error(_: Request, exc: RequestValidationError):
    fields = {".".join(str(p) for p in e["loc"][1:]) or "body": e["msg"] for e in exc.errors()}
    first = next(iter(fields.items()), ("body", "invalid"))
    err = ApiError(422, "invalid_request", f"{first[0]}: {first[1]}", details={"fields": fields})
    return JSONResponse(err.body(), status_code=422)


def _sid(value: str | None) -> str:
    if not value or len(value) > 100:
        raise ApiError(400, "missing_session", "missing X-Session-Id header")
    return value


@app.get("/api/health")
def health():
    """Configured/mode flags only; never probes a metered provider."""
    return bridge.health()


@app.get("/api/state")
def state(x_session_id: str | None = Header(None)):
    return bridge.state(_sid(x_session_id))


@app.post("/api/start")
async def start(
    school: str = Form(""),
    major: str = Form(""),
    graduationYear: str = Form(""),
    targetRole: str = Form(""),
    company: str = Form(""),
    linkedin: str = Form(""),  # accepted for compatibility; not used by any agent
    timezone: str = Form(""),
    resume: UploadFile | None = File(None),
    x_session_id: str | None = Header(None),
):
    sid = _sid(x_session_id)
    data = None
    if resume is not None and resume.filename:
        data = await resume.read(MAX_RESUME_BYTES + 1)
        if len(data) > MAX_RESUME_BYTES:
            raise ApiError(413, "resume_too_large", "résumé is larger than 5 MB")
    form = {"school": school, "major": major, "graduationYear": graduationYear, "targetRole": targetRole,
            "company": company, "timezone": timezone}
    return bridge.start(sid, form, resume.filename if resume else None, data)


@app.get("/api/alumni")
def alumni(x_session_id: str | None = Header(None)):
    return bridge.alumni(_sid(x_session_id))


@app.get("/api/profile")
def profile(x_session_id: str | None = Header(None)):
    return bridge.profile(_sid(x_session_id))


class SkillIn(BaseModel):
    model_config = {"extra": "forbid"}  # no levels, scores or mastery flags from the browser
    name: str = Field(max_length=60)
    detail: str = Field(default="", max_length=200)


class RoleIn(BaseModel):
    model_config = {"extra": "forbid"}
    index: int | None = Field(default=None, ge=0, le=100)
    title: str = Field(max_length=80)
    company: str = Field(default="", max_length=80)
    start: str = Field(default="", max_length=20)
    end: str = Field(default="", max_length=20)


class EducationIn(BaseModel):
    model_config = {"extra": "forbid"}
    school: str = Field(default="", max_length=80)
    field: str = Field(default="", max_length=80)
    degree: str = Field(default="", max_length=80)
    end: str = Field(default="", max_length=20)


class CorrectionBody(BaseModel):
    model_config = {"extra": "forbid"}
    profileVersion: int
    addSkills: list[SkillIn] = Field(default_factory=list, max_length=30)
    removeSkills: list[str] = Field(default_factory=list, max_length=60)
    roles: list[RoleIn] | None = Field(default=None, max_length=20)
    education: list[EducationIn] | None = Field(default=None, max_length=5)


@app.post("/api/profile/corrections")
def correct_profile(body: CorrectionBody, x_session_id: str | None = Header(None)):
    return bridge.correct_profile(_sid(x_session_id), body.model_dump(exclude_none=True))


@app.get("/api/trajectories")
def trajectories(x_session_id: str | None = Header(None)):
    return bridge.trajectories(_sid(x_session_id))


class ConfirmBody(BaseModel):
    pathId: str = Field(max_length=40)
    timezone: str | None = Field(default=None, max_length=64)
    replace: bool = False


@app.post("/api/plan")
def confirm(body: ConfirmBody, x_session_id: str | None = Header(None)):
    return bridge.confirm(_sid(x_session_id), body.pathId, body.timezone, body.replace)


@app.get("/api/plan")
def plan(x_session_id: str | None = Header(None)):
    result = bridge.plan(_sid(x_session_id))
    if result is None:
        raise ApiError(404, "no_plan", "no plan yet. confirm a path first!")
    return result


class PlanRef(BaseModel):
    planId: str = Field(max_length=160)
    planVersion: int = Field(ge=0)


@app.post("/api/plan/confirm")
def confirm_plan(body: PlanRef, x_session_id: str | None = Header(None)):
    return bridge.confirm_plan(_sid(x_session_id), body.planId, body.planVersion)


@app.post("/api/plan/refresh")
def refresh_plan(body: PlanRef, x_session_id: str | None = Header(None)):
    return bridge.refresh_plan(_sid(x_session_id), body.planId, body.planVersion)


class DetailsBody(PlanRef):
    deliverable: str = Field(max_length=400)
    tools: str = Field(max_length=400)
    checks: list[str] = Field(max_length=8)


@app.post("/api/plan/tasks/{task_id}/details")
def refine_task(task_id: str, body: DetailsBody, x_session_id: str | None = Header(None)):
    return bridge.refine_task(_sid(x_session_id), task_id[:160], body.model_dump())


class CompleteBody(PlanRef):
    clientRequestId: str = Field(max_length=64)
    evidence: str = Field(max_length=4000)


@app.post("/api/plan/tasks/{task_id}/complete")
def complete_task(task_id: str, body: CompleteBody, x_session_id: str | None = Header(None)):
    return bridge.complete_task(_sid(x_session_id), task_id[:160], body.model_dump())


class DeferBody(BaseModel):
    planId: str | None = Field(default=None, max_length=160)
    planVersion: int | None = Field(default=None, ge=0)
    clientRequestId: str | None = Field(default=None, max_length=64)


@app.post("/api/plan/defer")
def defer(body: DeferBody | None = None, x_session_id: str | None = Header(None)):
    return bridge.defer(_sid(x_session_id), body.model_dump(exclude_none=True) if body else {})


class TimerStart(BaseModel):
    kind: str | None = Field(default=None, max_length=10)
    planId: str | None = Field(default=None, max_length=160)
    planVersion: int | None = Field(default=None, ge=0)
    taskId: str | None = Field(default=None, max_length=160)
    scheduledSessionId: str | None = Field(default=None, max_length=160)
    targetMinutes: int | None = Field(default=None, ge=1, le=240)


@app.get("/api/timer")
def timer(x_session_id: str | None = Header(None)):
    return {"timer": bridge.timer(_sid(x_session_id))}


@app.post("/api/timer")
def start_timer(body: TimerStart, x_session_id: str | None = Header(None)):
    return {"timer": bridge.start_timer(_sid(x_session_id), body.model_dump(exclude_none=True))}


class TimerRef(BaseModel):
    timerId: str = Field(max_length=40)


@app.post("/api/timer/pause")
def pause_timer(body: TimerRef, x_session_id: str | None = Header(None)):
    return {"timer": bridge.pause_timer(_sid(x_session_id), body.timerId, True)}


@app.post("/api/timer/resume")
def resume_timer(body: TimerRef, x_session_id: str | None = Header(None)):
    return {"timer": bridge.pause_timer(_sid(x_session_id), body.timerId, False)}


@app.post("/api/timer/discard")
def discard_timer(body: TimerRef, x_session_id: str | None = Header(None)):
    return bridge.discard_timer(_sid(x_session_id), body.timerId)


class SessionBody(BaseModel):
    model_config = {"extra": "forbid"}
    clientRequestId: str = Field(max_length=64)
    kind: str | None = Field(default=None, max_length=10)
    timerId: str | None = Field(default=None, max_length=40)
    planId: str | None = Field(default=None, max_length=160)
    planVersion: int | None = Field(default=None, ge=0)
    taskId: str | None = Field(default=None, max_length=160)
    scheduledSessionId: str | None = Field(default=None, max_length=160)
    startedAt: str | None = Field(default=None, max_length=40)
    endedAt: str | None = Field(default=None, max_length=40)
    activeMinutes: int | None = Field(default=None, ge=0, le=600)
    goal: str = Field(default="", max_length=300)
    notes: str = Field(default="", max_length=2000)


@app.post("/api/sessions")
def log_session(body: SessionBody, x_session_id: str | None = Header(None)):
    return bridge.log_session(_sid(x_session_id), body.model_dump(exclude_none=True))


@app.get("/api/progress")
def progress(x_session_id: str | None = Header(None)):
    return bridge.progress(_sid(x_session_id))
