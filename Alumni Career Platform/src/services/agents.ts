export type AlumniPath = {
  id: string;
  firstName: string;
  graduationYear: number;
  school: string;
  roles: { title: string; company: string; year: number }[];
};

export type Trajectory = {
  id: string;
  title: string;
  roles: string[];
  readiness: number;
  alumniCount: number;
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

export type Plan = {
  trajectory: string;
  readiness: number;
  gaps: string[];
  milestones: Milestone[];
  weeklyGoals: { id: string; text: string; skill: string; milestone: string }[];
  dailyGoals: { id: string; text: string; skill: string }[];
};

export type SessionLog = {
  id: string;
  date: string;
  goal: string;
  duration: number;
  notes: string;
};

export type Progress = {
  weeklyHours: number;
  streak: number;
  dailyHours: number[];
  sessions: SessionLog[];
};

const wait = (ms = 700) => new Promise((resolve) => window.setTimeout(resolve, ms));

export async function fetchAlumniPaths(_profile: {
  resumeName?: string;
  linkedin?: string;
  school: string;
  major: string;
  graduationYear: string;
  targetRole: string;
}): Promise<AlumniPath[]> {
  await wait();
  // TODO: Connect the alumni data agent and pass only validated plain-text profile fields.
  return [
    {
      id: "maya",
      firstName: "Maya",
      graduationYear: 2018,
      school: "Northeastern",
      roles: [
        { title: "data analyst", company: "Cedar", year: 2018 },
        { title: "product analyst", company: "Fieldwork", year: 2020 },
        { title: "product manager", company: "Northstar", year: 2023 },
      ],
    },
    {
      id: "theo",
      firstName: "Theo",
      graduationYear: 2019,
      school: "Northeastern",
      roles: [
        { title: "research assistant", company: "Civic Lab", year: 2019 },
        { title: "insights analyst", company: "Frame", year: 2021 },
        { title: "strategy lead", company: "Lattice", year: 2024 },
      ],
    },
    {
      id: "imani",
      firstName: "Imani",
      graduationYear: 2017,
      school: "Northeastern",
      roles: [
        { title: "business analyst", company: "Arc", year: 2017 },
        { title: "analytics engineer", company: "Common", year: 2020 },
        { title: "data lead", company: "Parcel", year: 2023 },
      ],
    },
    {
      id: "jonah",
      firstName: "Jonah",
      graduationYear: 2020,
      school: "Northeastern",
      roles: [
        { title: "marketing analyst", company: "Kindred", year: 2020 },
        { title: "growth analyst", company: "Meter", year: 2022 },
        { title: "growth product manager", company: "Folio", year: 2024 },
      ],
    },
  ];
}

export async function getTrajectories(_alumniPaths?: AlumniPath[]): Promise<Trajectory[]> {
  await wait();
  // TODO: Connect Pathfinder and replace the mock evidence with agent output.
  return [
    {
      id: "product",
      title: "product direction",
      roles: ["data analyst", "product analyst", "product manager"],
      readiness: 72,
      alumniCount: 14,
      skills: {
        have: ["sql", "research", "storytelling"],
        almost: ["roadmapping", "experiments"],
        missing: ["product strategy", "discovery"],
      },
      evidence:
        "The strongest match for your research background. Most alumni made the second move after owning one cross-functional project.",
    },
    {
      id: "strategy",
      title: "insights direction",
      roles: ["data analyst", "insights lead", "strategy lead"],
      readiness: 84,
      alumniCount: 11,
      skills: {
        have: ["sql", "research", "facilitation"],
        almost: ["executive writing"],
        missing: ["market sizing"],
      },
      evidence:
        "Your current evidence is closest to this route. Alumni accelerated after presenting recommendations directly to senior teams.",
    },
    {
      id: "engineering",
      title: "data direction",
      roles: ["data analyst", "analytics engineer", "data lead"],
      readiness: 68,
      alumniCount: 9,
      skills: {
        have: ["sql", "data models"],
        almost: ["dbt", "quality testing"],
        missing: ["orchestration", "warehouse design"],
      },
      evidence:
        "A credible technical route with a larger skill gap. Alumni usually built production modeling experience before making the move.",
    },
  ];
}

const mockPlan: Plan = {
  trajectory: "data analyst → insights lead → strategy lead",
  readiness: 84,
  gaps: ["executive writing", "market sizing"],
  milestones: [
    {
      id: "evidence",
      title: "build strategy evidence",
      targetMonth: "june",
      progress: 72,
      goals: ["Write a recommendation memo", "Lead an insight review"],
    },
    {
      id: "scope",
      title: "own a wider problem",
      targetMonth: "august",
      progress: 38,
      goals: ["Frame a market question", "Present a sizing model"],
    },
    {
      id: "move",
      title: "prepare the move",
      targetMonth: "october",
      progress: 12,
      goals: ["Refresh experience story", "Speak with three alumni"],
    },
  ],
  weeklyGoals: [
    {
      id: "w1",
      text: "Draft a one-page recommendation from your latest analysis",
      skill: "executive writing",
      milestone: "build strategy evidence",
    },
    {
      id: "w2",
      text: "Review two market-sizing examples",
      skill: "market sizing",
      milestone: "own a wider problem",
    },
    {
      id: "w3",
      text: "Ask Maya about her move into insights",
      skill: "alumni evidence",
      milestone: "prepare the move",
    },
  ],
  dailyGoals: [
    { id: "d1", text: "Outline the recommendation memo", skill: "executive writing" },
    { id: "d2", text: "Complete one sizing exercise", skill: "market sizing" },
    { id: "d3", text: "Write three questions for Maya", skill: "alumni evidence" },
  ],
};

export async function confirmTrajectory(trajectory: Trajectory): Promise<Plan> {
  await wait();
  // TODO: Send the confirmed trajectory to the goal planning agent.
  return {
    ...mockPlan,
    trajectory: trajectory.roles.join(" → "),
    readiness: trajectory.readiness,
    gaps: [...trajectory.skills.almost, ...trajectory.skills.missing],
  };
}

export async function getPlan(): Promise<Plan> {
  await wait();
  // TODO: Fetch the latest plan from the goal planning agent.
  return mockPlan;
}

export async function logSession(input: Omit<SessionLog, "id" | "date">): Promise<SessionLog> {
  await wait(400);
  // TODO: Send the completed session to the study and accountability agent.
  return {
    ...input,
    id: `session-${Date.now()}`,
    date: new Date().toLocaleDateString("en-US", { month: "short", day: "numeric" }),
  };
}

export async function getProgress(): Promise<Progress> {
  await wait();
  // TODO: Fetch progress and the latest accountability nudge from the study agent.
  return {
    weeklyHours: 3.4,
    streak: 4,
    dailyHours: [0.5, 0.8, 0, 1.1, 0.6, 0.4, 0],
    sessions: [
      {
        id: "s1",
        date: "may 12",
        goal: "recommendation memo",
        duration: 45,
        notes: "Drafted the evidence section.",
      },
      {
        id: "s2",
        date: "may 11",
        goal: "market sizing",
        duration: 35,
        notes: "Finished the first practice case.",
      },
      {
        id: "s3",
        date: "may 9",
        goal: "alumni questions",
        duration: 25,
        notes: "Prepared questions for Maya.",
      },
    ],
  };
}
