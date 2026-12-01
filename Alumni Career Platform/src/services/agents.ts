// Client for the Ascend API (backend/server.py), which runs the agents:
//   POST /api/start         LinkedIn data agent  -> alumni paths
//   GET  /api/trajectories  PathFinder           -> route options
//   POST /api/plan          GoalPlanner          -> milestones + schedule
//   POST /api/sessions      study log -> progress feedback to GoalPlanner
// Set VITE_USE_MOCKS=true to run the UI without the backend.
import * as mocks from "./mocks";

export type AlumniPath = {
  id: string;
  firstName: string;
  graduationYear: number | null;
  school: string;
  roles: { title: string; company: string; year: number | null }[];
  yearsToTarget?: number | null;
};

export type AlumniSearch = {
  paths: AlumniPath[];
  warnings: string[];
};

export type Trajectory = {
  id: string;
  title: string;
  roles: string[];
  readiness: number;
  alumniCount: number;
  estimatedMonths?: number;
  recommended?: boolean;
  skills: {
    have: string[];
    almost: string[];
    missing: string[];
  };
  evidence: string;
};

export type Milestone = {
  id: string;
  title: string;
  targetMonth: string;
  progress: number;
  goals: string[];
};

export type DailyGoal = {
  id: string;
  text: string;
  skill: string;
  taskId?: string;
  minutes?: number;
  time?: string;
};

export type Plan = {
  planId?: string;
  version?: number;
  status?: "draft" | "confirmed";
  trajectory: string;
  readiness: number;
  gaps: string[];
  milestones: Milestone[];
  weeklyGoals: { id: string; text: string; skill: string; milestone: string }[];
  dailyGoals: DailyGoal[];
  dailyLabel?: string;
  notes?: string[];
};

export type SessionLog = {
  id: string;
  date: string;
  goal: string;
  duration: number;
  notes: string;
};

export type SessionResult = {
  session: SessionLog;
  plan: Plan | null;
  warnings: string[];
};

export type Progress = {
  weeklyHours: number;
  streak: number;
  dailyHours: number[];
  sessions: SessionLog[];
  nudge?: { text: string; canDefer: boolean } | null;
};

export type StartProfile = {
  resume?: File | null;
  linkedin?: string;
  school: string;
  major: string;
  graduationYear: string;
  targetRole: string;
  company: string;
};

const useMocks = import.meta.env.VITE_USE_MOCKS === "true";
const API_BASE = (import.meta.env.VITE_API_URL ?? "").replace(/\/$/, "");

export class ApiError extends Error {}

function sessionId(): string {
  const key = "ascend.session";
  let id = window.localStorage.getItem(key);
  if (!id) {
    id = crypto.randomUUID();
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
    throw new ApiError("couldn't reach the ascend api. is the backend running?");
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    const detail = typeof body?.detail === "string" ? body.detail : null;
    throw new ApiError(detail ?? `request failed (${response.status})`);
  }
  return response.json() as Promise<T>;
}

export async function fetchAlumniPaths(profile: StartProfile): Promise<AlumniSearch> {
  if (useMocks) return mocks.fetchAlumniPaths();
  const form = new FormData();
  for (const key of ["school", "major", "graduationYear", "targetRole", "company", "linkedin"] as const) {
    form.set(key, profile[key] ?? "");
  }
  if (profile.resume) form.set("resume", profile.resume);
  const data = await request<{ alumni: AlumniPath[]; warnings: string[] }>("/start", {
    method: "POST",
    body: form,
  });
  return { paths: data.alumni, warnings: data.warnings };
}

export async function getAlumniPaths(): Promise<AlumniSearch> {
  if (useMocks) return mocks.fetchAlumniPaths();
  const data = await request<{ alumni: AlumniPath[]; warnings: string[] }>("/alumni");
  return { paths: data.alumni, warnings: data.warnings };
}

export async function getTrajectories(): Promise<Trajectory[]> {
  if (useMocks) return mocks.getTrajectories();
  return (await request<{ trajectories: Trajectory[] }>("/trajectories")).trajectories;
}

export async function confirmTrajectory(trajectory: Trajectory): Promise<Plan> {
  if (useMocks) return mocks.confirmTrajectory(trajectory);
  return request<Plan>("/plan", {
    method: "POST",
    body: JSON.stringify({
      pathId: trajectory.id,
      timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    }),
  });
}

export async function getPlan(): Promise<Plan> {
  if (useMocks) return mocks.getPlan();
  return request<Plan>("/plan");
}

export async function logSession(
  input: Omit<SessionLog, "id" | "date"> & { taskId?: string },
): Promise<SessionResult> {
  if (useMocks) return mocks.logSession(input);
  return request<SessionResult>("/sessions", { method: "POST", body: JSON.stringify(input) });
}

export async function deferGoal(): Promise<Plan> {
  if (useMocks) return mocks.deferGoal();
  return request<Plan>("/plan/defer", { method: "POST" });
}

export async function getProgress(): Promise<Progress> {
  if (useMocks) return mocks.getProgress();
  return request<Progress>("/progress");
}
