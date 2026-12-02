// Offline stand-ins for the agent API, used only when VITE_USE_MOCKS=true (e.g. the Figma Make
// preview, which has no backend). This is a visual preview, not the product: acceptance testing
// runs against the real backend in mock-provider mode (VITE_USE_MOCKS=false).
import type {
  AppState,
  LogInput,
  Plan,
  PlanTask,
  ProfileCorrection,
  ProfileReview,
  Progress,
  SessionResult,
  StartResult,
  Timer,
  Trajectory,
  TrajectoryResult,
} from "./agents";

const wait = (ms = 400) => new Promise((resolve) => window.setTimeout(resolve, ms));
const availability = {
  fixed: true,
  weeklyHours: 10,
  windows: ["mon 18:00–21:00", "wed 18:00–21:00", "fri 18:00–21:00", "sat 10:00–13:00"],
  note: "preview data: no backend is connected.",
};

const profile: ProfileReview = {
  version: 1,
  skills: [
    { name: "Python", level: 1, tier: "mentioned", sources: ["resume"] },
    { name: "SQL", level: 2, tier: "applied", sources: ["resume"] },
  ],
  roles: [{ index: 0, title: "Data Intern", company: "Preview Co", start: "2025-06", end: "2025-08", achievements: 1, provenance: ["resume"] }],
  education: [{ school: "University of Southern California", field: "Economics", degree: "", end: "2026", provenance: ["user"] }],
  warnings: ["preview data: no backend is connected."],
  corrections: [],
  targetRole: "Data Scientist",
  company: "Preview Co",
  school: "University of Southern California",
};

const paths = [1, 2].map((n) => ({
  id: `preview-${n}`,
  firstName: n === 1 ? "Ari" : "Bo",
  graduationYear: 2019 + n,
  school: "USC",
  roles: [],
  yearsToTarget: n + 0.5,
  usable: true,
  timeline: [
    { title: "research assistant", company: "USC Lab", start: `${2017 + n}-09`, end: `${2018 + n}-05`, year: 2017 + n, current: false, category: "research", period: "usc" as const, isTarget: false },
    { title: "data scientist", company: "Preview Co", start: `${2020 + n}-07`, end: null, year: 2020 + n, current: true, category: "full_time", period: "after" as const, isTarget: true },
  ],
  activities: [],
  target: { title: "data scientist", company: "Preview Co", start: `${2020 + n}-07` },
  missingSections: [],
}));

const task = (id: string, title: string, state: PlanTask["state"], prereq: string[] = []): PlanTask => ({
  id,
  title,
  shortTitle: title,
  skill: "sql",
  category: "practice",
  milestoneId: "m1",
  milestone: "build evidence",
  status: state === "completed" ? "completed" : "pending",
  state,
  estimatedMinutes: 60,
  creditedMinutes: 0,
  actualMinutes: 0,
  effortComplete: false,
  description: "Preview task.",
  steps: [{ key: "do", action: title, minutes: 60, instructions: ["Preview instruction."], deliverable: "artifact.txt", checks: ["The artifact exists and is reviewed."] }],
  successCriteria: ["The artifact exists and is reviewed."],
  resources: [],
  prerequisites: prereq.map((p) => ({ id: p, title: p, done: false })),
  unblocks: [],
  needsDetails: null,
  evidence: "",
  completedOn: null,
  guidanceSource: "curated",
  activeSkills: ["sql"],
  nextSession: null,
  canStart: state === "ready",
});

let plan: Plan = {
  planId: "preview-plan",
  version: 1,
  status: "draft",
  trajectory: "data analyst → data scientist",
  readiness: 40,
  gaps: ["sql"],
  milestones: [{ id: "m1", title: "build evidence", targetMonth: "june", progress: 0, goals: ["Write a query"], taskIds: ["t1", "t2"] }],
  weeklyGoals: [],
  dailyGoals: [],
  tasks: [task("t1", "Write a multi-table query", "ready"), task("t2", "Build a revenue report", "blocked", ["t1"])],
  sessions: [],
  questions: [],
  notes: ["preview data: no backend is connected."],
  confirmable: false,
  timezone: "America/Los_Angeles",
  availability,
};
let timer: Timer | null = null;

export async function getState(): Promise<AppState> {
  return {
    revision: 0,
    timezone: "America/Los_Angeles",
    availability,
    demoSchool: "University of Southern California",
    form: {},
    profile: { version: 1, skills: 2 },
    search: { status: "ready", matched: 2, usableProfiles: 2 },
    plan: { planId: "preview-plan", version: 1, status: "draft", pathId: "p1" },
    timer,
    gates: { review: true, alumni: true, path: true, plan: true, study: true },
    archivedPlans: [],
  };
}

export async function fetchAlumniPaths(): Promise<StartResult> {
  await wait();
  return { ...(await getAlumniPaths()), profile, profileWarnings: profile.warnings };
}

export async function getAlumniPaths() {
  await wait();
  return {
    paths,
    warnings: ["preview data: no backend is connected."],
    profileWarnings: profile.warnings,
    errors: [],
    status: "ready" as const,
    source: "preview",
    stats: { matched: 2, usableProfiles: 2, excluded: {}, creditsUsed: 0 },
    canAnalyze: true,
    analysisReason: null,
  };
}

export async function getProfile() {
  return profile;
}

export async function correctProfile(_body: ProfileCorrection) {
  await wait();
  return profile;
}

const trajectory: Trajectory = {
  id: "p1",
  title: "skill-bridge route",
  roles: ["data analyst", "data scientist"],
  readiness: 40,
  alumniCount: 2,
  usableProfiles: 2,
  recommended: true,
  skills: { have: ["sql"], almost: ["python"], missing: [], unknown: ["statistics"] },
  skillAssessments: [],
  evidence: "Preview route.",
  confirmable: true,
};

export async function getTrajectoryResult(): Promise<TrajectoryResult> {
  await wait();
  return {
    trajectories: [trajectory],
    benchmark: "preview",
    status: "ready",
    confirmable: true,
    blockReason: null,
    evidence: {
      totalProfiles: 2,
      usableProfiles: 2,
      timing: { median: 2, n: 2, min: 1.5, max: 2.5, excluded: 0, uncertainty: "preview" },
      commonPriorRoles: [],
      benchmarkProvider: "preview",
      benchmarkSource: "preview data",
      benchmarkSkills: 3,
      confidence: 0.5,
      confidenceNote: "preview data.",
      linkedinSource: "preview",
    },
    warnings: [],
    clarifyingQuestions: [],
    profileVersion: 1,
    currentPlan: null,
  };
}

export async function confirmTrajectory(_t: Trajectory): Promise<Plan> {
  await wait();
  return plan;
}

export async function getPlan(): Promise<Plan> {
  await wait(200);
  return plan;
}

export async function completeTask(taskId: string) {
  await wait();
  plan = {
    ...plan,
    version: (plan.version ?? 0) + 1,
    tasks: plan.tasks?.map((t) =>
      t.id === taskId ? { ...t, state: "completed" as const, status: "completed" as const, canStart: false } : t.prerequisites.some((p) => p.id === taskId) ? { ...t, state: "ready" as const, canStart: true } : t,
    ),
  };
  return { plan, unlocked: [], replayed: false };
}

export async function getTimer() {
  return timer;
}

export async function startTimer(input: { kind: "planned" | "free"; taskId?: string; targetMinutes?: number }): Promise<Timer> {
  timer = {
    id: "preview-timer",
    kind: input.kind,
    planId: null,
    taskId: input.taskId ?? null,
    taskTitle: input.taskId ?? "free study",
    scheduledSessionId: null,
    targetSeconds: (input.targetMinutes ?? 25) * 60,
    startedAt: new Date().toISOString(),
    pausedAt: null,
    elapsedSeconds: 0,
    remainingSeconds: (input.targetMinutes ?? 25) * 60,
    state: "running",
  };
  return timer;
}

export async function pauseTimer(paused: boolean): Promise<Timer> {
  if (!timer) throw new Error("no timer");
  timer = { ...timer, state: paused ? "paused" : "running", pausedAt: paused ? new Date().toISOString() : null };
  return timer;
}

export async function discardTimer() {
  timer = null;
}

export async function logSession(input: LogInput): Promise<SessionResult> {
  await wait();
  timer = null;
  return {
    session: { id: input.clientRequestId, date: "today", goal: input.goal ?? "study", duration: 25, notes: input.notes ?? "", kind: input.kind },
    plan,
    warnings: [],
  };
}

export async function getProgress(): Promise<Progress> {
  await wait();
  return {
    weeklyHours: 0,
    streak: 0,
    dailyHours: [0, 0, 0, 0, 0, 0, 0],
    sessions: [],
    nudge: null,
    timezone: "America/Los_Angeles",
    adherence: { dueSessions: 0, dueMinutes: 0, coveredMinutes: 0, overdueSessions: 0, overdue: [], percent: null,
      dispositions: {}, note: "preview data." },
    freeMinutesThisWeek: 0,
    timer,
  };
}
