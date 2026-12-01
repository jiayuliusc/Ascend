import { FormEvent, useRef, useState } from "react";
import {
  Plan,
  PlanSession,
  PlanTask,
  TaskState,
  completeTask,
  confirmPlan,
  newRequestId,
  refineTask,
  refreshPlan,
} from "../services/agents";
import { Badge, Notices, PillButton, errorFields, errorText, minutesLabel } from "../ui";

export type StudyTarget = { taskId: string; scheduledSessionId?: string };

const STATE_LABEL: Record<TaskState, [string, "neutral" | "good" | "warn" | "muted"]> = {
  completed: ["done · evidence accepted", "good"],
  effort_logged: ["effort logged · needs evidence", "warn"],
  in_progress: ["in progress", "neutral"],
  ready: ["ready", "neutral"],
  blocked: ["waiting on prerequisites", "muted"],
  needs_details: ["needs details", "warn"],
};

function EvidenceForm({ plan, task, onPlan }: { plan: Plan; task: PlanTask; onPlan: (p: Plan, note?: string) => void }) {
  const [text, setText] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const requestId = useRef<string | null>(null); // reused on retry so a resend can't double-complete
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError("");
    requestId.current ??= newRequestId();
    try {
      const result = await completeTask(plan, task.id, text.trim(), requestId.current);
      requestId.current = null;
      const titles = new Map((result.plan.tasks ?? []).map((t) => [t.id, t.shortTitle]));
      onPlan(
        result.plan,
        result.unlocked.length ? `unlocked: ${result.unlocked.map((id) => titles.get(id) ?? id).join(", ")}` : "task completed.",
      );
    } catch (err) {
      // Rejected requests are never recorded server-side, so reusing the id until success is safe;
      // a lost success response replays instead of completing twice.
      setError(errorText(err, "couldn't submit evidence — try again"));
    } finally {
      setBusy(false);
    }
  };
  return (
    <form className="inline-form evidence-form" onSubmit={submit}>
      <label className="field full">
        <span>evidence: what did you produce, where is it, which checks pass?</span>
        <textarea value={text} rows={3} maxLength={4000} onChange={(e) => setText(e.target.value)} />
      </label>
      <PillButton type="submit" mini disabled={busy || text.trim().length < 20}>
        {busy ? "checking…" : "mark complete with evidence"}
      </PillButton>
      {error && <p role="alert">{error}</p>}
    </form>
  );
}

function DetailsForm({ plan, task, onPlan }: { plan: Plan; task: PlanTask; onPlan: (p: Plan, note?: string) => void }) {
  const [form, setForm] = useState({ deliverable: "", tools: "", checks: "" });
  const [fields, setFields] = useState<Record<string, string>>({});
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError("");
    setFields({});
    try {
      const checks = form.checks.split("\n").map((c) => c.trim()).filter(Boolean);
      onPlan(await refineTask(plan, task.id, { deliverable: form.deliverable, tools: form.tools, checks }), "task details saved.");
    } catch (err) {
      setFields(errorFields(err));
      setError(errorText(err, "couldn't save those details"));
    } finally {
      setBusy(false);
    }
  };
  return (
    <form className="inline-form details-form" onSubmit={submit}>
      <p className="muted">{task.needsDetails}</p>
      <label className="field full">
        <span>what will you build or write?</span>
        <input value={form.deliverable} maxLength={200} onChange={(e) => setForm({ ...form, deliverable: e.target.value })} />
        {fields.deliverable && <small className="field-error">{fields.deliverable}</small>}
      </label>
      <label className="field full">
        <span>tools you&apos;ll use</span>
        <input value={form.tools} maxLength={200} onChange={(e) => setForm({ ...form, tools: e.target.value })} />
        {fields.tools && <small className="field-error">{fields.tools}</small>}
      </label>
      <label className="field full">
        <span>how someone could check it (one per line)</span>
        <textarea value={form.checks} rows={3} onChange={(e) => setForm({ ...form, checks: e.target.value })} />
        {fields.checks && <small className="field-error">{fields.checks}</small>}
      </label>
      <PillButton type="submit" mini disabled={busy}>
        {busy ? "saving…" : "save details"}
      </PillButton>
      {error && !Object.keys(fields).length && <p role="alert">{error}</p>}
    </form>
  );
}

function TaskCard({
  plan,
  task,
  onPlan,
  onStudy,
}: {
  plan: Plan;
  task: PlanTask;
  onPlan: (p: Plan, note?: string) => void;
  onStudy: (t: StudyTarget) => void;
}) {
  const [label, tone] = STATE_LABEL[task.state];
  const canComplete = ["ready", "in_progress", "effort_logged"].includes(task.state);
  return (
    <details className={`task-card ${task.state}`}>
      <summary>
        <span className="task-title">{task.shortTitle}</span>
        <Badge tone={tone}>{label}</Badge>
        <small>
          {minutesLabel(task.actualMinutes)} of {minutesLabel(task.estimatedMinutes)} logged
          {task.nextSession ? ` · next ${task.nextSession.date} ${task.nextSession.time}` : ""}
        </small>
      </summary>
      <div className="task-body">
        <p>{task.description}</p>
        {task.prerequisites.length > 0 && (
          <p className="fine-print">
            after: {task.prerequisites.map((p) => `${p.title}${p.done ? " ✓" : ""}`).join(" · ")}
          </p>
        )}
        <ol className="steps">
          {task.steps.map((s) => (
            <li key={s.key}>
              <strong>
                {s.action} <small>({s.minutes} min)</small>
              </strong>
              <ul>
                {s.instructions.map((i) => (
                  <li key={i}>{i}</li>
                ))}
              </ul>
              <p className="fine-print">produce: {s.deliverable}</p>
              <p className="fine-print">done when: {s.checks.join("; ")}</p>
            </li>
          ))}
        </ol>
        {task.resources.length > 0 && <p className="fine-print">resources: {task.resources.join(" · ")}</p>}
        {task.evidence && <p className="fine-print">evidence: {task.evidence}</p>}
        <div className="row-actions">
          {task.canStart && (
            <PillButton mini outline onClick={() => onStudy({ taskId: task.id, scheduledSessionId: undefined })}>
              start a session on this
            </PillButton>
          )}
        </div>
        {task.state === "needs_details" && <DetailsForm plan={plan} task={task} onPlan={onPlan} />}
        {canComplete && <EvidenceForm plan={plan} task={task} onPlan={onPlan} />}
      </div>
    </details>
  );
}

function SessionRow({ s, onStudy }: { s: PlanSession; onStudy: (t: StudyTarget) => void }) {
  return (
    <div className="check-row has-action">
      <span className={`status-dot ${s.due ? "due" : ""}`} aria-hidden="true" />
      <p title={s.deliverable ? `produce: ${s.deliverable}` : undefined}>{s.text}</p>
      <span className="skill-pill almost">{s.skill}</span>
      <small>
        {s.date === undefined ? "" : s.isToday ? "today" : s.date} {s.time} · {s.minutes} min{s.due ? " · overdue" : ""}
      </small>
      {s.taskId && (
        <button
          className="pill pill-outline mini"
          onClick={() => onStudy({ taskId: s.taskId!, scheduledSessionId: s.scheduledSessionId })}
        >
          start session
        </button>
      )}
    </div>
  );
}

export default function PlanScreen({
  plan,
  onPlan,
  onStudy,
}: {
  plan: Plan;
  onPlan: (plan: Plan) => void;
  onStudy: (target: StudyTarget) => void;
}) {
  const [open, setOpen] = useState<string | null>(null);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const update = (next: Plan, note?: string) => {
    onPlan(next);
    setNotice(note ?? "");
  };
  const act = async (fn: () => Promise<Plan>, note: string) => {
    setBusy(true);
    try {
      update(await fn(), note);
    } catch (err) {
      setNotice(errorText(err, "that didn't work — try again"));
    } finally {
      setBusy(false);
    }
  };
  const tasks = plan.tasks ?? [];
  const done = tasks.filter((t) => t.state === "completed").length;
  return (
    <section className="app-screen">
      <header className="screen-heading compact">
        <span className="eyebrow">your plan</span>
        <h2>one move at a time.</h2>
        <p className="plan-meta">
          <Badge tone={plan.status === "confirmed" ? "good" : "warn"}>
            {plan.status === "confirmed" ? `confirmed · v${plan.version}` : `draft · v${plan.version}`}
          </Badge>{" "}
          {plan.trajectory} · {done}/{tasks.length} tasks done · times in {plan.timezone}
        </p>
      </header>
      {plan.stale && plan.staleReason && <Notices items={[plan.staleReason]} tone="warn" />}
      {plan.status === "draft" && (
        <Notices
          items={[
            plan.confirmable
              ? "this draft has no open questions. confirm it to lock in this revision."
              : "this plan is a draft: some tasks need details before they can be scheduled. you can already work on any task marked ready.",
          ]}
        />
      )}
      {plan.availability && <p className="fine-print">{plan.availability.note} ({plan.availability.windows.join(", ")})</p>}
      <div className="row-actions">
        {plan.confirmable && (
          <PillButton mini disabled={busy} onClick={() => void act(() => confirmPlan(plan), "plan confirmed.")}>
            confirm plan
          </PillButton>
        )}
        {plan.needsRefresh && (
          <PillButton mini outline disabled={busy} onClick={() => void act(() => refreshPlan(plan), "schedule refreshed for today.")}>
            refresh schedule for today
          </PillButton>
        )}
      </div>
      {notice && (
        <div className="state-line" role="status">
          <span>{notice}</span>
        </div>
      )}
      {(plan.questions ?? []).length > 0 && (
        <div className="questions">
          <h3 className="list-heading">open questions</h3>
          {(plan.questions ?? []).map((q) => (
            <div key={q.code}>
              <p>{q.message}</p>
              <p className="fine-print">answer them with “add details” on the tasks marked needs details below.</p>
            </div>
          ))}
        </div>
      )}
      <div className="milestone-path">
        <svg viewBox="0 0 1000 140" preserveAspectRatio="none" aria-hidden="true">
          <path pathLength="1" d="M18 104C183 15 284 128 458 69S758 19 982 79" />
        </svg>
        {plan.milestones.slice(0, 3).map((item, index) => (
          <button
            className={`milestone-stop stop-${index + 1}`}
            key={item.id}
            onClick={() => setOpen(open === item.id ? null : item.id)}
          >
            <i />
            <strong>{item.title}</strong>
            <span>
              {item.targetMonth} · {item.progress}%
            </span>
          </button>
        ))}
      </div>
      <div className="plan-grid">
        <div>
          <h3 className="list-heading">this week</h3>
          {plan.weeklyGoals.length === 0 && <p className="muted">nothing scheduled this week.</p>}
          {plan.weeklyGoals.map((goal) => (
            <div className="check-row" key={goal.id}>
              <span className={`status-dot ${goal.state === "completed" ? "done" : ""}`} aria-hidden="true" />
              <p>{goal.text}</p>
              <span className="skill-pill almost">{goal.skill}</span>
              <small>{goal.state ? STATE_LABEL[goal.state][0] : goal.milestone}</small>
            </div>
          ))}
        </div>
        <div>
          <h3 className="list-heading">{plan.dailyLabel ?? "today"}</h3>
          {plan.dailyGoals.length === 0 && <p className="muted">no scheduled sessions. pick a ready task below.</p>}
          {plan.dailyGoals.map((goal) => (
            <SessionRow s={goal} key={goal.id} onStudy={onStudy} />
          ))}
        </div>
      </div>
      <div className="accordions">
        <h3 className="list-heading">milestones & tasks</h3>
        {plan.milestones.map((item) => (
          <div className="accordion" key={item.id}>
            <button onClick={() => setOpen(open === item.id ? null : item.id)} aria-expanded={open === item.id}>
              <span>{item.title}</span>
              <small>
                {item.targetMonth} · {item.progress}% verified
              </small>
              <i>{open === item.id ? "−" : "+"}</i>
            </button>
            {open === item.id && (
              <div className="task-list">
                {tasks
                  .filter((t) => t.milestoneId === item.id)
                  .map((t) => (
                    <TaskCard key={t.id} plan={plan} task={t} onPlan={update} onStudy={onStudy} />
                  ))}
              </div>
            )}
          </div>
        ))}
      </div>
    </section>
  );
}
