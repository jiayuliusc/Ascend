import { FormEvent, useEffect, useMemo, useRef, useState } from "react";
import {
  AlumniPath,
  Plan,
  Progress,
  StudyInsights,
  Trajectory,
  confirmTrajectory,
  deferGoal,
  fetchAlumniPaths,
  getAlumniPaths,
  getPlan,
  getProgress,
  getTrajectories,
  logSession,
} from "./services/agents";

const errorText = (error: unknown, fallback: string) =>
  error instanceof Error && error.message ? error.message : fallback;

type Screen = "start" | "alumni" | "path" | "plan" | "study";
type LoadState = "idle" | "loading" | "ready" | "error";

const pipeline = ["alumni", "pathfinder", "plan", "study"];

function PillButton({
  children,
  onClick,
  outline = false,
  type = "button",
  disabled = false,
}: {
  children: React.ReactNode;
  onClick?: () => void;
  outline?: boolean;
  type?: "button" | "submit";
  disabled?: boolean;
}) {
  return (
    <button
      className={`pill ${outline ? "pill-outline" : "pill-dark"}`}
      onClick={onClick}
      type={type}
      disabled={disabled}
    >
      {children}
    </button>
  );
}

function AsyncMessage({
  state,
  loading,
  error,
  empty,
  onRetry,
}: {
  state: LoadState;
  loading: string;
  error: string;
  empty?: boolean;
  onRetry?: () => void;
}) {
  if (state === "loading")
    return (
      <div className="state-line working">
        <span className="pulse-dot" />
        {loading}
      </div>
    );
  if (state === "error")
    return (
      <div className="state-line">
        <span>{error}</span>
        {onRetry && (
          <PillButton outline onClick={onRetry}>
            try again
          </PillButton>
        )}
      </div>
    );
  if (empty)
    return <div className="state-line">nothing here yet, add your experience.</div>;
  return null;
}

function Pipeline({ step, working }: { step: number; working?: boolean }) {
  return (
    <div className="pipeline" aria-label={`progress: ${pipeline[step]}`}>
      {pipeline.map((label, index) => (
        <div
          className={`pipeline-step ${index < step ? "complete" : ""} ${index === step ? "active" : ""}`}
          key={label}
        >
          <span className={working && index === step ? "is-working" : ""} />
          <small>{label}</small>
        </div>
      ))}
    </div>
  );
}

function Landing({ onStart }: { onStart: () => void }) {
  return (
    <>
      <header className="hero" data-enter>
        <img
          className="hero-photo"
          src="/ascend-path.png"
          alt="A narrow path winding through a green meadow"
        />
        <div className="landing-nav">
          <span>ascend*</span>
          <PillButton onClick={onStart}>start your path</PillButton>
        </div>
        <div className="hero-copy">
          <h1>ascend*</h1>
          <p>careers, mapped from people who&apos;ve been there.</p>
        </div>
      </header>
      <section className="manifesto">
        <img src="/ascend-grass.png" alt="Long meadow grass moving in the wind" />
        <div className="manifesto-shape">
          <svg viewBox="0 0 900 560" preserveAspectRatio="none" aria-hidden="true">
            <path d="M72 44C185 1 276 26 349 50c82 27 149-42 256-11 99 29 104 85 190 125 83 38 65 139 22 202-48 70-21 128-124 151-88 20-159-12-251 7-116 24-174 6-254-15-100-26-150-51-151-139C35 282-8 229 28 152 48 108 30 61 72 44Z" />
          </svg>
          <p>
            Ascend turns alumni networks into lush fields of opportunity and guidance. Get advice and career paths
            catered to you by those who walked in your shoes.
          </p>
        </div>
      </section>
    </>
  );
}

function StartScreen({
  onComplete,
  setWorking,
}: {
  onComplete: (paths: AlumniPath[], warnings: string[]) => void;
  setWorking: (value: boolean) => void;
}) {
  const [status, setStatus] = useState<LoadState>("idle");
  const [error, setError] = useState("");
  const [resume, setResume] = useState<File | null>(null);
  const resumeName = resume?.name ?? "";
  const [linkedin, setLinkedin] = useState("");
  const [form, setForm] = useState({
    school: "",
    major: "",
    graduationYear: "",
    targetRole: "",
    company: "",
  });
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setStatus("loading");
    setWorking(true);
    try {
      const result = await fetchAlumniPaths({ ...form, resume, linkedin });
      setStatus("ready");
      onComplete(result.paths, result.warnings);
    } catch (err) {
      setError(errorText(err, "the alumni search didn't answer — try again."));
      setStatus("error");
    } finally {
      setWorking(false);
    }
  };
  return (
    <section className="app-screen start-screen">
      <header className="screen-heading">
        <span className="eyebrow">start</span>
        <h2>give us a place to begin.</h2>
        <p>
          Upload your experience to find alumni who started somewhere
          nearby.
        </p>
      </header>
      <form className="start-form" onSubmit={submit}>
        <div className="resume-drop">
          <label htmlFor="resume">
            résumé <span>pdf, docx or txt</span>
          </label>
          <input
            id="resume"
            type="file"
            accept=".pdf,.docx,.txt"
            onChange={(event) => setResume(event.target.files?.[0] ?? null)}
          />
          <strong>{resumeName || "drop your résumé here, or choose a file"}</strong>
        </div>
        <div className="or-line">
          <span>or</span>
        </div>
        <label className="field full">
          <span>linkedin profile url</span>
          <input
            type="url"
            value={linkedin}
            onChange={(event) => setLinkedin(event.target.value)}
            placeholder="linkedin.com/in/your-name"
          />
        </label>
        <div className="form-grid">
          {(
            [
              ["school", "school"],
              ["major", "major"],
              ["graduationYear", "graduation year"],
              ["targetRole", "target role"],
              ["company", "dream company"],
            ] as const
          ).map(([key, label]) => (
            <label className="field" key={key}>
              <span>{label}</span>
              <input
                required
                value={form[key]}
                onChange={(event) => setForm({ ...form, [key]: event.target.value })}
              />
            </label>
          ))}
        </div>
        <div className="form-submit">
          <PillButton type="submit" disabled={status === "loading"}>
            find my alumni paths
          </PillButton>
        </div>
        <AsyncMessage
          state={status}
          loading="finding alumni who started where you are…"
          error={error}
        />
      </form>
    </section>
  );
}

function AlumniScreen({
  initial,
  warnings: initialWarnings,
  onPaths,
  onNext,
}: {
  initial: AlumniPath[];
  warnings: string[];
  onPaths: (paths: AlumniPath[]) => void;
  onNext: () => void;
}) {
  const [status, setStatus] = useState<LoadState>(initial.length ? "ready" : "loading");
  const [paths, setPaths] = useState(initial);
  const [warnings, setWarnings] = useState(initialWarnings);
  const [error, setError] = useState("");
  const load = async () => {
    setStatus("loading");
    try {
      const data = await getAlumniPaths();
      setPaths(data.paths);
      setWarnings(data.warnings);
      onPaths(data.paths);
      setStatus("ready");
    } catch (err) {
      setError(errorText(err, "the alumni search didn't answer — try again"));
      setStatus("error");
    }
  };
  useEffect(() => {
    if (!initial.length) void load();
  }, []);
  return (
    <section className="app-screen">
      <header className="screen-heading compact">
        <span className="eyebrow">alumni</span>
        <h2>
          {paths.length} alumni {paths.length === 1 ? "path" : "paths"} found.
        </h2>
      </header>
      <div className="filters">
        <button className="pill pill-outline">industry ↓</button>
        <button className="pill pill-outline">first role ↓</button>
        <button className="pill pill-outline">years since graduation ↓</button>
      </div>
      <AsyncMessage
        state={status}
        loading="following the first few paths…"
        error={error}
        empty={status === "ready" && !paths.length && !warnings.length}
        onRetry={load}
      />
      {status === "ready" &&
        warnings.map((warning) => (
          <div className="state-line" key={warning}>
            <span>{warning}</span>
          </div>
        ))}
      {status === "ready" && (
        <div className="alumni-list">
          {paths.map((person) => (
            <article className="alumni-row" key={person.id}>
              <div className="alumni-name">
                <h3>{person.firstName}</h3>
                {person.graduationYear && <span>class of {person.graduationYear}</span>}
              </div>
              <div className="career-line">
                {person.roles.map((role, index) => (
                  <div className="career-stop" key={`${role.title}-${index}`}>
                    <span className="stop-dot" />
                    <strong>{role.title}</strong>
                    <small>
                      {role.company}
                      {role.year ? ` · ${role.year}` : ""}
                    </small>
                    {index < person.roles.length - 1 && <i aria-hidden="true">→</i>}
                  </div>
                ))}
              </div>
            </article>
          ))}
        </div>
      )}
      {status === "ready" && (
        <div className="form-submit">
          <PillButton onClick={onNext}>see my routes</PillButton>
        </div>
      )}
    </section>
  );
}

function Skills({ trajectory }: { trajectory: Trajectory }) {
  return (
    <div className="skill-groups">
      {(
        [
          ["you have it", "have"],
          ["almost there", "almost"],
          ["missing", "missing"],
        ] as const
      ).map(([label, key]) => (
        <div key={key}>
          <span className="eyebrow">{label}</span>
          <div className="skill-pills">
            {trajectory.skills[key].map((skill) => (
              <span className={`skill-pill ${key}`} key={skill}>
                {skill}
              </span>
            ))}
          </div>
        </div>
      ))}
    </div>
  );
}

const countWords = ["no", "one", "two", "three", "four"];

function PathScreen({ onConfirmed }: { onConfirmed: (plan: Plan) => void }) {
  const [status, setStatus] = useState<LoadState>("loading");
  const [error, setError] = useState("");
  const [confirmError, setConfirmError] = useState("");
  const [options, setOptions] = useState<Trajectory[]>([]);
  const [selected, setSelected] = useState<Trajectory | null>(null);
  const [reviewing, setReviewing] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const load = async () => {
    setStatus("loading");
    try {
      setOptions(await getTrajectories());
      setStatus("ready");
    } catch (err) {
      setError(errorText(err, "pathfinder didn't answer — try again"));
      setStatus("error");
    }
  };
  useEffect(() => {
    void load();
  }, []);
  const confirm = async () => {
    if (!selected) return;
    setConfirming(true);
    setConfirmError("");
    try {
      onConfirmed(await confirmTrajectory(selected));
    } catch (err) {
      setConfirmError(errorText(err, "the planning agent didn't answer — try again"));
    } finally {
      setConfirming(false);
    }
  };
  return (
    <section className="app-screen path-screen">
      <header className="screen-heading compact">
        <span className="eyebrow">pathfinder</span>
        <h2>
          {status === "ready" ? (countWords[options.length] ?? options.length) : "a few"}{" "}
          {options.length === 1 ? "route" : "routes"} from here.
        </h2>
        <p>Each one is scored against the skills your alumni brought to the role.</p>
      </header>
      <AsyncMessage
        state={status}
        loading="pathfinder is comparing the evidence…"
        error={error}
        empty={status === "ready" && !options.length}
        onRetry={load}
      />
      {status === "ready" && (
        <div className="trajectory-columns">
          {options.map((option) => (
            <article
              className={`trajectory-column ${selected?.id === option.id ? "selected" : ""}`}
              key={option.id}
              onClick={() => {
                setSelected(option);
                setReviewing(false);
              }}
            >
              <button className="column-select" aria-label={`select ${option.title}`}>
                <span>{selected?.id === option.id ? "selected" : "select path"}</span>
              </button>
              <span className="eyebrow">
                {option.title}
                {option.recommended ? " · recommended" : ""}
              </span>
              <h3>{option.roles.join(" → ")}</h3>
              <strong className="readiness">{option.readiness}%</strong>
              <button className="text-link">
                based on {option.alumniCount} alumni
                {option.estimatedMonths ? ` · ~${option.estimatedMonths} months` : ""}
              </button>
              <Skills trajectory={option} />
              <div className="evidence">
                <span className="eyebrow">why this path</span>
                <p>{option.evidence}</p>
              </div>
            </article>
          ))}
        </div>
      )}
      {selected && !reviewing && (
        <div className="confirm-bar">
          <p>
            {selected.title} · {selected.readiness}% ready
          </p>
          <PillButton onClick={() => setReviewing(true)}>confirm this path</PillButton>
        </div>
      )}
      {reviewing && selected && (
        <div className="review-step">
          <div>
            <span className="eyebrow">review your path</span>
            <h3>{selected.roles.join(" → ")}</h3>
          </div>
          <strong>{selected.readiness}%</strong>
          <div>
            <span className="eyebrow">gaps to close</span>
            <p>{[...selected.skills.almost, ...selected.skills.missing].join(" · ")}</p>
          </div>
          <PillButton onClick={confirm} disabled={confirming}>
            {confirming ? "building your plan…" : "confirm & build my plan"}
          </PillButton>
          {confirmError && <p>{confirmError}</p>}
        </div>
      )}
    </section>
  );
}

function CheckRow({
  text,
  skill,
  meta,
  action,
}: {
  text: string;
  skill: string;
  meta?: string;
  action?: React.ReactNode;
}) {
  const [checked, setChecked] = useState(false);
  return (
    <div className={`check-row ${action ? "has-action" : ""} ${checked ? "checked" : ""}`}>
      <button
        className="checkbox"
        onClick={() => setChecked(!checked)}
        aria-label={`mark ${text} complete`}
      >
        {checked && "✓"}
      </button>
      <p>{text}</p>
      <span className="skill-pill almost">{skill}</span>
      {meta && <small>{meta}</small>}
      {action}
    </div>
  );
}

function PlanScreen({
  confirmedPlan,
  onStudy,
}: {
  confirmedPlan: Plan | null;
  onStudy: () => void;
}) {
  const [status, setStatus] = useState<LoadState>(confirmedPlan ? "ready" : "loading");
  const [plan, setPlan] = useState<Plan | null>(confirmedPlan);
  const [open, setOpen] = useState<string | null>(null);
  const [error, setError] = useState("");
  const load = async () => {
    setStatus("loading");
    try {
      setPlan(await getPlan());
      setStatus("ready");
    } catch (err) {
      setError(errorText(err, "the planning agent didn't answer — try again"));
      setStatus("error");
    }
  };
  useEffect(() => {
    if (!confirmedPlan) void load();
  }, []);
  return (
    <section className="app-screen">
      <header className="screen-heading compact">
        <span className="eyebrow">your plan</span>
        <h2>one move at a time.</h2>
      </header>
      <AsyncMessage
        state={status}
        loading="turning your route into milestones…"
        error={error}
        empty={status === "ready" && !plan}
        onRetry={load}
      />
      {status === "ready" && plan && (
        <>
          {(plan.notes ?? []).map((note) => (
            <div className="state-line" key={note}>
              <span>{note}</span>
            </div>
          ))}
          <div className="milestone-path">
            <svg viewBox="0 0 1000 140" preserveAspectRatio="none" aria-hidden="true">
              <path pathLength="1" d="M18 104C183 15 284 128 458 69S758 19 982 79" />
            </svg>
            {/* the track is drawn for three stops; the full list is in the accordions below */}
            {plan.milestones.slice(0, 3).map((item, index) => (
              <button
                className={`milestone-stop stop-${index + 1}`}
                key={item.id}
                onClick={() => setOpen(open === item.id ? null : item.id)}
              >
                <i />
                <strong>{item.title}</strong>
                <span>{item.targetMonth}</span>
              </button>
            ))}
          </div>
          <div className="plan-grid">
            <div>
              <h3 className="list-heading">this week</h3>
              {plan.weeklyGoals.map((goal) => (
                <CheckRow key={goal.id} text={goal.text} skill={goal.skill} meta={goal.milestone} />
              ))}
            </div>
            <div>
              <h3 className="list-heading">{plan.dailyLabel ?? "today"}</h3>
              {plan.dailyGoals.map((goal) => (
                <CheckRow
                  key={goal.id}
                  text={goal.text}
                  skill={goal.skill}
                  meta={goal.time && goal.minutes ? `${goal.time} · ${goal.minutes} min` : undefined}
                  action={
                    <button className="pill pill-outline mini" onClick={onStudy}>
                      start session
                    </button>
                  }
                />
              ))}
            </div>
          </div>
          <div className="accordions">
            <h3 className="list-heading">milestones</h3>
            {plan.milestones.map((item) => (
              <div className="accordion" key={item.id}>
                <button onClick={() => setOpen(open === item.id ? null : item.id)}>
                  <span>{item.title}</span>
                  <small>{item.targetMonth}</small>
                  <i>{open === item.id ? "−" : "+"}</i>
                </button>
                {open === item.id && (
                  <ul>
                    {item.goals.map((goal) => (
                      <li key={goal}>{goal}</li>
                    ))}
                  </ul>
                )}
              </div>
            ))}
          </div>
        </>
      )}
    </section>
  );
}

function AccountabilityPanel({ insights }: { insights: StudyInsights }) {
  const rows: { label: string; value: number }[] = [];
  if (insights.adherence !== null) rows.push({ label: "planned sessions done this week", value: insights.adherence });
  if (insights.productivity !== null) rows.push({ label: "focus while studying", value: Math.round(insights.productivity) });
  const next = insights.next;
  if (!rows.length && !insights.slipping.length && !next) return null;
  const when = next
    ? new Date(`${next.date}T00:00:00`).toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" }).toLowerCase()
    : "";
  return (
    <div className="milestone-progress">
      <h3 className="list-heading">accountability</h3>
      {rows.map((row) => (
        <div className="progress-row" key={row.label}>
          <span>{row.label}</span>
          <div>
            <i style={{ width: `${row.value}%` }} />
          </div>
          <small>{row.value}%</small>
        </div>
      ))}
      {insights.slipping.slice(0, 3).map((item) => (
        <div className="state-line" key={item.taskId}>
          <span>
            slipping: {item.task.toLowerCase()} · {item.sessions} {item.sessions === 1 ? "session" : "sessions"} missed
          </span>
        </div>
      ))}
      {next && (
        <div className="state-line">
          <span>
            next: {(next.action || next.task).toLowerCase()} · {when} at {next.time} · {next.minutes} min
            {next.deliverable ? ` · make ${next.deliverable}` : ""}
          </span>
        </div>
      )}
    </div>
  );
}

function StudyScreen({
  plan: initialPlan,
  onPlan,
}: {
  plan: Plan | null;
  onPlan: (plan: Plan) => void;
}) {
  const [status, setStatus] = useState<LoadState>("loading");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [progress, setProgress] = useState<Progress | null>(null);
  const [plan, setPlan] = useState<Plan | null>(initialPlan);
  const [seconds, setSeconds] = useState(25 * 60);
  const [running, setRunning] = useState(false);
  const [goalId, setGoalId] = useState(initialPlan?.dailyGoals[0]?.id ?? "");
  const [nudgeHidden, setNudgeHidden] = useState(false);
  const timer = useRef<number | null>(null);
  const goals = plan?.dailyGoals.length
    ? plan.dailyGoals
    : [{ id: "default", text: "focused study", skill: "" }];
  const goal = goals.find((item) => item.id === goalId) ?? goals[0];
  const updatePlan = (next: Plan) => {
    setPlan(next);
    onPlan(next);
  };
  const load = async () => {
    setStatus("loading");
    try {
      const [nextProgress, nextPlan] = await Promise.all([
        getProgress(),
        initialPlan ? Promise.resolve(initialPlan) : getPlan().catch(() => null),
      ]);
      setProgress(nextProgress);
      if (nextPlan) updatePlan(nextPlan);
      setStatus("ready");
    } catch (err) {
      setError(errorText(err, "study tracking didn't answer — try again"));
      setStatus("error");
    }
  };
  useEffect(() => {
    void load();
  }, []);
  const moveGoal = async () => {
    try {
      updatePlan(await deferGoal());
      setProgress(await getProgress());
      setNotice("moved — your plan has been rescheduled around it.");
    } catch (err) {
      setNotice(errorText(err, "couldn't move that goal — try again"));
    }
  };
  useEffect(() => {
    if (running)
      timer.current = window.setInterval(() => setSeconds((value) => Math.max(0, value - 1)), 1000);
    return () => {
      if (timer.current) window.clearInterval(timer.current);
    };
  }, [running]);
  const end = async () => {
    setRunning(false);
    const elapsed = Math.max(1, Math.round((25 * 60 - seconds) / 60));
    setSeconds(25 * 60);
    try {
      const result = await logSession({
        goal: goal.text,
        taskId: "taskId" in goal ? goal.taskId : undefined,
        duration: elapsed,
        notes: "Focused study session.",
      });
      if (result.plan) updatePlan(result.plan);
      setNotice(result.warnings[0] ?? "");
      setProgress(await getProgress());
    } catch (err) {
      setNotice(errorText(err, "couldn't save that session — try again"));
    }
  };
  const time = `${String(Math.floor(seconds / 60)).padStart(2, "0")}:${String(seconds % 60).padStart(2, "0")}`;
  return (
    <section className="app-screen">
      <header className="screen-heading compact">
        <span className="eyebrow">study</span>
        <h2>make this session count.</h2>
      </header>
      <AsyncMessage
        state={status}
        loading="bringing your progress up to date…"
        error={error}
        empty={status === "ready" && !progress}
        onRetry={load}
      />
      {status === "ready" && progress && (
        <>
          <div className="focus-row">
            <div className="timer">
              <strong>{time}</strong>
              <div>
                <PillButton onClick={() => setRunning(!running)}>
                  {running ? "pause" : "start"}
                </PillButton>
                <PillButton outline onClick={end}>
                  end
                </PillButton>
              </div>
            </div>
            <label className="goal-select">
              <span className="eyebrow">this session counts toward</span>
              <select value={goal.id} onChange={(event) => setGoalId(event.target.value)}>
                {goals.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.text}
                  </option>
                ))}
              </select>
            </label>
          </div>
          {notice && (
            <div className="state-line">
              <span>{notice}</span>
            </div>
          )}
          <div className="progress-area">
            <div className="progress-summary">
              <div>
                <strong>{progress.weeklyHours}h</strong>
                <span>this week</span>
              </div>
              <div>
                <strong>{progress.streak}</strong>
                <span>day streak</span>
              </div>
            </div>
            <div className="bar-chart" aria-label="hours studied each day this week">
              {progress.dailyHours.map((hours, index) => (
                <div key={index}>
                  <i style={{ height: `${Math.max(4, hours * 70)}px` }} />
                  <span>{["m", "t", "w", "t", "f", "s", "s"][index]}</span>
                </div>
              ))}
            </div>
          </div>
          {progress.insights && <AccountabilityPanel insights={progress.insights} />}
          <div className="milestone-progress">
            <h3 className="list-heading">milestone progress</h3>
            {(plan?.milestones ?? []).map((item) => (
              <div className="progress-row" key={item.id}>
                <span>{item.title}</span>
                <div>
                  <i style={{ width: `${item.progress}%` }} />
                </div>
                <small>{item.progress}%</small>
              </div>
            ))}
          </div>
          {progress.nudge && !nudgeHidden && (
            <div className="nudge">
              <span className="eyebrow">ascend*</span>
              <p>{progress.nudge.text}</p>
              {progress.nudge.canDefer && (
                <div>
                  <PillButton onClick={moveGoal}>move it</PillButton>
                  <PillButton outline onClick={() => setNudgeHidden(true)}>
                    i&apos;ll catch up
                  </PillButton>
                </div>
              )}
            </div>
          )}
          <div className="session-log">
            <h3 className="list-heading">session log</h3>
            <div className="table-head">
              <span>date</span>
              <span>goal</span>
              <span>duration</span>
              <span>notes</span>
            </div>
            {progress.sessions.map((session) => (
              <div className="table-row" key={session.id}>
                <span>{session.date}</span>
                <strong>{session.goal}</strong>
                <span>{session.duration} min</span>
                <span>{session.notes}</span>
              </div>
            ))}
          </div>
        </>
      )}
    </section>
  );
}

function App() {
  const appRef = useRef<HTMLDivElement>(null);
  const [screen, setScreen] = useState<Screen>("start");
  const [step, setStep] = useState(0);
  const [working, setWorking] = useState(false);
  const [alumni, setAlumni] = useState<AlumniPath[]>([]);
  const [alumniWarnings, setAlumniWarnings] = useState<string[]>([]);
  const [plan, setPlan] = useState<Plan | null>(null);
  const go = (next: Screen) => {
    setScreen(next);
    window.setTimeout(() => appRef.current?.scrollIntoView({ behavior: "smooth" }), 0);
  };
  const navItems: { label: string; screen: Screen }[] = [
    { label: "path", screen: "path" },
    { label: "alumni", screen: "alumni" },
    { label: "plan", screen: "plan" },
    { label: "study", screen: "study" },
  ];
  return (
    <>
      <a className="skip-link" href="#app">
        skip to app
      </a>
      <Landing onStart={() => go("start")} />
      <div className="app-shell" id="app" ref={appRef}>
        <nav className="app-nav" aria-label="application">
          <button className="app-brand" onClick={() => go("start")}>
            ascend*
          </button>
          <div className="app-links">
            {navItems.map((item) => (
              <button
                className={screen === item.screen ? "active" : ""}
                onClick={() => go(item.screen)}
                key={item.screen}
              >
                {item.label}
              </button>
            ))}
          </div>
          <button className="pill pill-outline profile-pill">alex m.</button>
        </nav>
        <Pipeline step={step} working={working} />
        {screen === "start" && (
          <StartScreen
            setWorking={setWorking}
            onComplete={(paths, warnings) => {
              setAlumni(paths);
              setAlumniWarnings(warnings);
              setPlan(null);
              setStep(1);
              go("alumni");
            }}
          />
        )}
        {screen === "alumni" && (
          <AlumniScreen
            initial={alumni}
            warnings={alumniWarnings}
            onPaths={setAlumni}
            onNext={() => go("path")}
          />
        )}
        {screen === "path" && (
          <PathScreen
            onConfirmed={(nextPlan) => {
              setPlan(nextPlan);
              setStep(2);
              go("plan");
            }}
          />
        )}
        {screen === "plan" && (
          <PlanScreen
            confirmedPlan={plan}
            onStudy={() => {
              setStep(3);
              go("study");
            }}
          />
        )}
        {screen === "study" && <StudyScreen plan={plan} onPlan={setPlan} />}
      </div>
    </>
  );
}

export default App;
