// Client for the Ascend API (backend/server.py; contract in CONTRACTS.md §5).
//   POST /api/start                    résumé + target -> profile review + USC alumni search
//   POST /api/profile/corrections      constrained profile edits (invalidate analysis)
//   GET  /api/trajectories             PathFinder routes + disjoint skill assessments + evidence
//   POST /api/plan                     GoalPlanner plan (same route keeps progress)
//   POST /api/timer, /api/sessions     active study session -> effort feedback to GoalPlanner
//   POST /api/plan/tasks/:id/complete  evidence-backed completion (unlocks dependent work)
// Set VITE_USE_MOCKS=true to run the UI without the backend (offline preview only).
import * as mocks from "./mocks";

export type TimelineStop = {
  title: string;
  company: string;
  start: string | null;
  end: string | null;
  year: number | null;
  current: boolean;
  category: string;
  period: "before" | "usc" | "after";
  isTarget: boolean;
};

export type AlumniPath = {
  id: string;
  firstName: string;
  graduationYear: number | null;
  school: string;
  isAlum?: boolean;
  roles: { title: string; company: string; year: number | null }[];
  yearsToTarget?: number | null;
  timeline?: TimelineStop[];
  activities?: { name: string; role: string; kind: string; start: string | null }[];
  target?: { title: string; company: string; start: string | null };
  usable?: boolean;
  missingSections?: string[];
};

export type SearchStatus = "ready" | "partial" | "empty" | "insufficient_data" | "not_started";

export type AlumniSearch = {
  paths: AlumniPath[];
  warnings: string[];
  profileWarnings: string[];
  errors: { code: string; count: number; message: string }[];
  status: SearchStatus;
  source: string | null;
  scope?: "usc" | "company";
  stats: { matched: number; usableProfiles: number; excluded: Record<string, number>; creditsUsed: number };
  canAnalyze: boolean;
  analysisReason: string | null;
};

export type ProfileReview = {
  version: number;
  skills: { name: string; level: number; tier: string; sources: string[] }[];
  roles: { index: number; title: string; company: string; start: string; end: string; achievements: number; provenance: string[] }[];
  education: { school: string; field: string; degree: string; end: string; provenance: string[] }[];
  warnings: string[];
  corrections: { at: string; changes: string[]; provenance: string }[];
  targetRole: string;
  company: string;
  school: string;
};

export type ProfileCorrection = {
  profileVersion: number;
  addSkills?: { name: string; detail?: string }[];
  removeSkills?: string[];
  roles?: { index?: number; title: string; company: string; start: string; end: string }[];
};

export type SkillAssessment = {
  skill: string;
  status: "have" | "almost" | "missing" | "unknown";
  currentLevel: number;
  requiredLevel: number;
  gapType: string | null;
  evidence: { source: string; tier: string; detail: string }[];
  alumniSupport: number | null;
  source: string;
};

export type Trajectory = {
  id: string;
  title: string;
  roles: string[];
  readiness: number;
  routeScore?: number | null;
  alumniCount: number;
  usableProfiles?: number;
  estimatedMonths?: number;
  recommended?: boolean;
  skills: { have: string[]; almost: string[]; missing: string[]; unknown?: string[] };
  skillAssessments?: SkillAssessment[];
  evidence: string;
  confidence?: number;
  confirmable?: boolean;
  evidenceBasis?: "role_benchmark" | "alumni_observed";
  support?: { count?: number; eligible?: number; share?: number; note?: string } | null;
  isCurrentPlan?: boolean;
};

export type EvidenceMeta = {
  totalProfiles: number;
  usableProfiles: number;
  timing: { median: number | null; n: number; min: number | null; max: number | null; excluded: number; uncertainty: string };
  commonPriorRoles: { title: string; count: number; support: string }[];
  benchmarkProvider: string;
  benchmarkSource: string;
  benchmarkSkills: number;
  confidence: number | null;
  confidenceNote: string;
  linkedinSource: string | null;
};

export type TrajectoryResult = {
  trajectories: Trajectory[];
  readiness?: number | null;
  benchmark: string | null;
  disclaimer?: string;
  status: "ready" | "insufficient_data";
  confirmable: boolean;
  blockReason: string | null;
  evidence: EvidenceMeta;
  warnings: string[];
  clarifyingQuestions: string[];
  profileVersion: number;
  currentPlan: { planId: string; pathId: string | null; hasWork: boolean; matchesContext: boolean } | null;
};

export type Milestone = {
  id: string;
  title: string;
  targetMonth: string;
  progress: number;
  goals: string[];
  taskIds?: string[];
};

export type PlanSession = {
  id: string;
  scheduledSessionId?: string;
  taskId?: string;
  text: string;
  skill: string;
  minutes?: number;
  time?: string;
  date?: string;
  isToday?: boolean;
  due?: boolean;
  instructions?: string[];
  deliverable?: string;
  checks?: string[];
  activeSkills?: string[];
};
export type DailyGoal = PlanSession;

export type TaskState = "completed" | "needs_details" | "blocked" | "effort_logged" | "in_progress" | "ready";

export type PlanTask = {
  id: string;
  title: string;
  shortTitle: string;
  skill: string;
  category: string;
  milestoneId: string;
  milestone: string;
  status: "pending" | "partial" | "completed" | "skipped";
  state: TaskState;
  estimatedMinutes: number;
  creditedMinutes: number;
  actualMinutes: number;
  effortComplete: boolean;
  description: string;
  steps: { key: string; action: string; minutes: number; instructions: string[]; deliverable: string; checks: string[] }[];
  successCriteria: string[];
  resources: string[];
  prerequisites: { id: string; title: string; done: boolean }[];
  unblocks: string[];
  needsDetails: string | null;
  evidence: string;
  completedOn: string | null;
  guidanceSource: string;
  activeSkills: string[];
  nextSession: { id: string; date: string; time: string; minutes: number } | null;
  canStart: boolean;
};

export type Plan = {
  planId?: string;
  version?: number;
  status?: "draft" | "confirmed";
  trajectory: string;
  readiness: number;
  gaps: string[];
  milestones: Milestone[];
  weeklyGoals: { id: string; text: string; skill: string; milestone: string; taskId?: string; state?: TaskState }[];
  dailyGoals: DailyGoal[];
  dailyLabel?: string;
  notes?: string[];
  tasks?: PlanTask[];
  sessions?: PlanSession[];
  questions?: { code: string; message: string; taskIds: string[]; options: string[] }[];
  changes?: string[];
  confirmable?: boolean;
  needsRefresh?: boolean;
  timezone?: string;
  today?: string;
  pathId?: string | null;
  stale?: boolean;
  staleReason?: string | null;
  availability?: Availability;
  outcome?: "created" | "unchanged";
};

export type Availability = { fixed: boolean; weeklyHours: number; windows: string[]; note: string };

export type SessionLog = {
  id: string;
  date: string;
  goal: string;
  duration: number;
  notes: string;
  kind?: "planned" | "free";
  localDate?: string;
  taskId?: string | null;
  planId?: string | null;
  scheduledSessionId?: string | null;
  startedAt?: string;
  endedAt?: string;
  planLabel?: string | null;
};

export type SessionResult = {
  session: SessionLog;
  plan: Plan | null;
  warnings: string[];
  replayed?: boolean;
};

export type Timer = {
  id: string;
  kind: "planned" | "free";
  planId: string | null;
  taskId: string | null;
  taskTitle: string;
  scheduledSessionId: string | null;
  targetSeconds: number;
  startedAt: string;
  pausedAt: string | null;
  elapsedSeconds: number;
  remainingSeconds: number;
  state: "running" | "paused" | "finished";
};

export type OverdueSlot = {
  scheduledSessionId: string;
  taskId: string;
  taskTitle: string;
  date: string;
  time: string;
  minutes: number;
};

export type StudyInsights = {
  engine: "study-coach";
  adherence: number | null;
  due: number;
  behind: number;
  productivity: number | null;
  topDistraction: string | null;
  slipping: { taskId: string; task: string; sessions: number; minutes: number }[];
  next: {
    taskId: string;
    task: string;
    action: string;
    date: string;
    time: string;
    minutes: number;
    deliverable: string;
  } | null;
};

export type Progress = {
  weeklyHours: number;
  streak: number;
  dailyHours: number[];
  sessions: SessionLog[];
  nudge?: { text: string; canDefer: boolean } | null;
  timezone?: string;
  today?: string;
  weekStart?: string;
  adherence?: {
    dueSessions: number;
    dueMinutes: number;
    coveredMinutes: number;
    overdueSessions: number;
    overdue: OverdueSlot[];
    percent: number | null;
    dispositions: Record<string, number>;
    note: string;
  };
  freeMinutesThisWeek?: number;
  linkedMinutesThisWeek?: number;
  timer?: Timer | null;
  insights?: StudyInsights;
};

export type Gates = { review: boolean; alumni: boolean; path: boolean; plan: boolean; study: boolean };

export type AppState = {
  revision: number;
  timezone: string;
  availability: Availability;
  demoSchool: string;
  form: Record<string, string>;
  profile: { version: number; skills: number } | null;
  search: { status: SearchStatus; matched: number; usableProfiles: number } | null;
  plan: { planId: string; version: number; status: string; pathId: string | null } | null;
  timer: Timer | null;
  gates: Gates;
  archivedPlans: { planId: string; version: number; trajectory: string; archivedOn: string; reason: string }[];
};

export type StartProfile = {
  resume?: File | null;
  major: string;
  graduationYear: string;
  targetRole: string;
  company: string;
  timezone: string;
};

export type StartResult = AlumniSearch & { profile: ProfileReview; profileWarnings: string[] };

export type LogInput = {
  clientRequestId: string;
  kind: "planned" | "free";
  timerId?: string;
  planId?: string;
  planVersion?: number;
  taskId?: string;
  scheduledSessionId?: string;
  startedAt?: string;
  endedAt?: string;
  goal?: string;
  notes?: string;
};

const useMocks = import.meta.env.VITE_USE_MOCKS === "true";
const API_BASE = (import.meta.env.VITE_API_URL ?? "").replace(/\/$/, "");

export class ApiError extends Error {
  status: number;
  code: string;
  details: Record<string, unknown>;
  retryable: boolean;
  constructor(message: string, status = 0, code = "network", details: Record<string, unknown> = {}, retryable = false) {
    super(message);
    this.status = status;
    this.code = code;
    this.details = details;
    this.retryable = retryable;
  }
}

export const newRequestId = () =>
  typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : `req-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;

export const browserTimezone = () => Intl.DateTimeFormat().resolvedOptions().timeZone || "America/Los_Angeles";

function sessionId(): string {
  const key = "ascend.session";
  let id = window.localStorage.getItem(key);
  if (!id) {
    id = newRequestId();
    window.localStorage.setItem(key, id);
  }
  return id;
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("X-Session-Id", sessionId());
  if (init.body && !(init.body instanceof FormData)) headers.set("Content-Type", "application/json");
  let response: Response;
  try {
    response = await fetch(`${API_BASE}/api${path}`, { ...init, headers });
  } catch {
    throw new ApiError("couldn't reach the ascend api. is the backend running?", 0, "network", {}, true);
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    const err = body?.error;
    const detail = typeof body?.detail === "string" ? body.detail : null;
    throw new ApiError(
      err?.message ?? detail ?? `request failed (${response.status})`,
      response.status,
      err?.code ?? "http_error",
      err?.details ?? {},
      Boolean(err?.retryable),
    );
  }
  return response.json() as Promise<T>;
}

const post = <T>(path: string, body: unknown) => request<T>(path, { method: "POST", body: JSON.stringify(body) });

export async function getState(): Promise<AppState> {
  if (useMocks) return mocks.getState();
  return request<AppState>("/state");
}

function toSearch(data: Omit<AlumniSearch, "paths"> & { alumni: AlumniPath[] }): AlumniSearch {
  return {
    paths: data.alumni,
    warnings: data.warnings ?? [],
    profileWarnings: data.profileWarnings ?? [],
    errors: data.errors ?? [],
    status: data.status,
    source: data.source,
    scope: data.scope,
    stats: data.stats,
    canAnalyze: data.canAnalyze,
    analysisReason: data.analysisReason ?? null,
  };
}

export async function fetchAlumniPaths(profile: StartProfile): Promise<StartResult> {
  if (useMocks) return mocks.fetchAlumniPaths();
  const form = new FormData();
  for (const key of ["major", "graduationYear", "targetRole", "company", "timezone"] as const) {
    form.set(key, profile[key] ?? "");
  }
  form.set("school", "USC");
  if (profile.resume) form.set("resume", profile.resume);
  const data = await request<Parameters<typeof toSearch>[0] & { profile: ProfileReview; profileWarnings: string[] }>(
    "/start",
    { method: "POST", body: form },
  );
  return { ...toSearch(data), profile: data.profile, profileWarnings: data.profileWarnings ?? [] };
}

export async function getAlumniPaths(): Promise<AlumniSearch> {
  if (useMocks) return mocks.getAlumniPaths();
  return toSearch(await request("/alumni"));
}

export async function getProfile(): Promise<ProfileReview> {
  if (useMocks) return mocks.getProfile();
  return request<ProfileReview>("/profile");
}

export async function correctProfile(body: ProfileCorrection): Promise<ProfileReview> {
  if (useMocks) return mocks.correctProfile(body);
  return post<ProfileReview>("/profile/corrections", body);
}

export async function getTrajectoryResult(): Promise<TrajectoryResult> {
  if (useMocks) return mocks.getTrajectoryResult();
  return request<TrajectoryResult>("/trajectories");
}

export async function getTrajectories(): Promise<Trajectory[]> {
  return (await getTrajectoryResult()).trajectories;
}

export async function confirmTrajectory(trajectory: Trajectory, replace = false): Promise<Plan> {
  if (useMocks) return mocks.confirmTrajectory(trajectory);
  return post<Plan>("/plan", { pathId: trajectory.id, timezone: browserTimezone(), replace });
}

export async function getPlan(): Promise<Plan> {
  if (useMocks) return mocks.getPlan();
  return request<Plan>("/plan");
}

const ref = (plan: Plan) => ({ planId: plan.planId, planVersion: plan.version });

export async function confirmPlan(plan: Plan): Promise<Plan> {
  if (useMocks) return mocks.getPlan();
  return post<Plan>("/plan/confirm", ref(plan));
}

export async function refreshPlan(plan: Plan): Promise<Plan> {
  if (useMocks) return mocks.getPlan();
  return post<Plan>("/plan/refresh", ref(plan));
}

export async function refineTask(
  plan: Plan,
  taskId: string,
  details: { deliverable: string; tools: string; checks: string[] },
): Promise<Plan> {
  if (useMocks) return mocks.getPlan();
  return post<Plan>(`/plan/tasks/${encodeURIComponent(taskId)}/details`, { ...ref(plan), ...details });
}

export async function completeTask(
  plan: Plan,
  taskId: string,
  evidence: string,
  clientRequestId: string,
): Promise<{ plan: Plan; unlocked: string[]; replayed: boolean }> {
  if (useMocks) return mocks.completeTask(taskId);
  return post(`/plan/tasks/${encodeURIComponent(taskId)}/complete`, { ...ref(plan), evidence, clientRequestId });
}

export async function getTimer(): Promise<Timer | null> {
  if (useMocks) return mocks.getTimer();
  return (await request<{ timer: Timer | null }>("/timer")).timer;
}

export async function startTimer(input: {
  kind: "planned" | "free";
  plan?: Plan | null;
  taskId?: string;
  scheduledSessionId?: string;
  targetMinutes?: number;
}): Promise<Timer> {
  if (useMocks) return mocks.startTimer(input);
  const body = {
    kind: input.kind,
    targetMinutes: input.targetMinutes,
    ...(input.kind === "planned" && input.plan
      ? { ...ref(input.plan), taskId: input.taskId, scheduledSessionId: input.scheduledSessionId }
      : {}),
  };
  return (await post<{ timer: Timer }>("/timer", body)).timer;
}

export async function pauseTimer(id: string, paused: boolean): Promise<Timer> {
  if (useMocks) return mocks.pauseTimer(paused);
  return (await post<{ timer: Timer }>(paused ? "/timer/pause" : "/timer/resume", { timerId: id })).timer;
}

export async function discardTimer(id: string): Promise<void> {
  if (useMocks) return mocks.discardTimer();
  await post("/timer/discard", { timerId: id });
}

export async function logSession(input: LogInput): Promise<SessionResult> {
  if (useMocks) return mocks.logSession(input);
  return post<SessionResult>("/sessions", input);
}

export async function deferGoal(plan: Plan, clientRequestId: string): Promise<Plan> {
  if (useMocks) return mocks.getPlan();
  return post<Plan>("/plan/defer", { ...ref(plan), clientRequestId });
}

export async function getProgress(): Promise<Progress> {
  if (useMocks) return mocks.getProgress();
  return request<Progress>("/progress");
}
