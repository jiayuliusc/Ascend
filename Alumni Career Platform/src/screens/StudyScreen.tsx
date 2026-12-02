import { FormEvent, useEffect, useRef, useState } from "react";
import {
  LogInput,
  Plan,
  Progress,
  Timer,
  deferGoal,
  discardTimer,
  logSession,
  newRequestId,
  pauseTimer,
  startTimer,
} from "../services/agents";
import { Badge, Notices, PillButton, errorText } from "../ui";
import type { StudyTarget } from "./PlanScreen";

const FREE = "__free__";

/** Convert a wall-clock "YYYY-MM-DDTHH:mm" in an IANA zone to a UTC ISO string. */
export function zonedToUtc(local: string, timeZone: string): string {
  const [d, t] = local.split("T");
  const [y, mo, da] = d.split("-").map(Number);
  const [h, mi] = t.split(":").map(Number);
  const guess = Date.UTC(y, mo - 1, da, h, mi);
  const offset = (at: number) => {
    const parts = Object.fromEntries(
      new Intl.DateTimeFormat("en-US", {
        timeZone,
        hourCycle: "h23",
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
      })
        .formatToParts(new Date(at))
        .map((p) => [p.type, p.value]),
    );
    const asUtc = Date.UTC(+parts.year, +parts.month - 1, +parts.day, +parts.hour, +parts.minute);
    return asUtc - at;
  };
  const first = guess - offset(guess);
  return new Date(guess - offset(first)).toISOString();
}

function nowInZone(timeZone: string, minusMinutes = 0): string {
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat("en-CA", {
      timeZone,
      hourCycle: "h23",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    })
      .formatToParts(new Date(Date.now() - minusMinutes * 60000))
      .map((p) => [p.type, p.value]),
  );
  return `${parts.year}-${parts.month}-${parts.day}T${parts.hour}:${parts.minute}`;
}

const clock = (s: number) => `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;

export default function StudyScreen({
  plan,
  progress,
  target,
  onRefresh,
}: {
  plan: Plan | null;
  progress: Progress | null;
  target: StudyTarget | null;
  onRefresh: () => Promise<void>;
}) {
  const tz = progress?.timezone ?? plan?.timezone ?? "America/Los_Angeles";
  const ready = (plan?.tasks ?? []).filter((t) => t.canStart);
  const sessions = plan?.sessions ?? [];
  const [choice, setChoice] = useState<string>(target?.taskId ?? ready[0]?.id ?? FREE);
  const [slot, setSlot] = useState<string | undefined>(target?.scheduledSessionId);
  const [minutes, setMinutes] = useState(25);
  const [timer, setTimer] = useState<Timer | null>(progress?.timer ?? null);
  const [fetchedAt, setFetchedAt] = useState(Date.now());
  const [, tick] = useState(0);
  const [notes, setNotes] = useState("");
  const [notice, setNotice] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const endId = useRef<string | null>(null);
  const deferId = useRef<string | null>(null);
  const [manual, setManual] = useState({ task: target?.taskId ?? FREE, start: nowInZone(tz, 30), end: nowInZone(tz), notes: "" });
  const manualId = useRef<string | null>(null);
  const [nudgeHidden, setNudgeHidden] = useState(false);

  useEffect(() => {
    setTimer(progress?.timer ?? null);
    setFetchedAt(Date.now());
  }, [progress]);
  useEffect(() => {
    if (target) {
      setChoice(target.taskId);
      setSlot(target.scheduledSessionId);
      const s = sessions.find((x) => x.scheduledSessionId === target.scheduledSessionId);
      if (s?.minutes) setMinutes(s.minutes);
    }
  }, [target?.taskId, target?.scheduledSessionId]);
  useEffect(() => {
    if (timer?.state !== "running") return;
    const id = window.setInterval(() => tick((n) => n + 1), 1000);
    return () => window.clearInterval(id);
  }, [timer?.state, timer?.id]);

  const elapsed = timer
    ? Math.min(
        timer.targetSeconds,
        timer.elapsedSeconds + (timer.state === "running" ? Math.floor((Date.now() - fetchedAt) / 1000) : 0),
      )
    : 0;
  const remaining = timer ? timer.targetSeconds - elapsed : minutes * 60;
  const finished = timer !== null && remaining <= 0;

  const run = async (fn: () => Promise<void>) => {
    setBusy(true);
    try {
      await fn();
    } catch (err) {
      setNotice([errorText(err, "that didn't work — try again")]);
    } finally {
      setBusy(false);
    }
  };

  const begin = () =>
    run(async () => {
      const t = await startTimer({
        kind: choice === FREE ? "free" : "planned",
        plan,
        taskId: choice === FREE ? undefined : choice,
        scheduledSessionId: choice === FREE ? undefined : slot,
        targetMinutes: minutes,
      });
      setTimer(t);
      setFetchedAt(Date.now());
      setNotice([]);
    });

  const togglePause = () =>
    run(async () => {
      if (!timer) return;
      setTimer(await pauseTimer(timer.id, timer.state === "running"));
      setFetchedAt(Date.now());
    });

  const end = () =>
    run(async () => {
      if (!timer) return;
      endId.current ??= newRequestId();
      try {
        const result = await logSession({
          clientRequestId: endId.current,
          kind: timer.kind,
          timerId: timer.id,
          notes,
        });
        endId.current = null;
        setNotes("");
        setTimer(null);
        setSlot(undefined);
        setNotice([`saved ${result.session.duration} min${result.replayed ? " (already saved)" : ""}.`, ...result.warnings]);
        await onRefresh();
      } catch (err) {
        if ((err as { code?: string }).code === "timer_not_active") {
          endId.current = null;
          setTimer(null);
          await onRefresh();
        }
        throw err;
      }
    });

  const discard = () =>
    run(async () => {
      if (!timer) return;
      await discardTimer(timer.id);
      setTimer(null);
      setNotice(["session discarded; nothing was logged."]);
      await onRefresh();
    });

  const submitManual = (event: FormEvent) => {
    event.preventDefault();
    void run(async () => {
      manualId.current ??= newRequestId();
      const linked = manual.task !== FREE;
      const body: LogInput = {
        clientRequestId: manualId.current,
        kind: linked ? "planned" : "free",
        startedAt: zonedToUtc(manual.start, tz),
        endedAt: zonedToUtc(manual.end, tz),
        notes: manual.notes,
        goal: linked ? undefined : "free study",
        ...(linked && plan ? { planId: plan.planId, planVersion: plan.version, taskId: manual.task } : {}),
      };
      const result = await logSession(body);
      manualId.current = null;
      setNotice([`logged ${result.session.duration} min.`, ...result.warnings]);
      setManual({ ...manual, notes: "" });
      await onRefresh();
    });
  };

  const moveGoal = () =>
    run(async () => {
      if (!plan) return;
      deferId.current ??= newRequestId();
      await deferGoal(plan, deferId.current);
      deferId.current = null;
      setNotice(["moved — your plan has been rescheduled around it."]);
      await onRefresh();
    });

  const boundTitle = timer ? (timer.kind === "free" ? "free study (not linked to your plan)" : timer.taskTitle) : "";
  const slotsForChoice = sessions.filter((s) => s.taskId === choice);
  const adherence = progress?.adherence;
  const insights = progress?.insights;

  return (
    <section className="app-screen">
      <header className="screen-heading compact">
        <span className="eyebrow">study</span>
        <h2>make this session count.</h2>
        <p className="fine-print">
          a manual timer: it counts time you mark as studying, it doesn&apos;t watch your screen. days and weeks use{" "}
          {tz}.
        </p>
      </header>
      <div className="focus-row">
        <div className="timer">
          <strong aria-live="polite">{clock(Math.max(0, remaining))}</strong>
          {timer && (
            <p className="fine-print">
              {finished ? "time's up — end the session to save it." : timer.state === "paused" ? "paused" : "running"} ·{" "}
              {Math.floor(elapsed / 60)} min counted
            </p>
          )}
          <div>
            {!timer && (
              <PillButton onClick={() => void begin()} disabled={busy || (choice !== FREE && !plan)}>
                start
              </PillButton>
            )}
            {timer && !finished && (
              <PillButton onClick={() => void togglePause()} disabled={busy}>
                {timer.state === "paused" ? "resume" : "pause"}
              </PillButton>
            )}
            {timer && (
              <PillButton outline onClick={() => void end()} disabled={busy}>
                end & save
              </PillButton>
            )}
            {timer && (
              <PillButton outline onClick={() => void discard()} disabled={busy}>
                discard
              </PillButton>
            )}
          </div>
        </div>
        <div className="goal-select">
          <span className="eyebrow">this session counts toward</span>
          {timer ? (
            <p className="bound-task">
              {boundTitle} {timer.scheduledSessionId && <Badge tone="muted">scheduled slot</Badge>}
            </p>
          ) : (
            <>
              <select
                value={choice}
                onChange={(e) => {
                  setChoice(e.target.value);
                  setSlot(undefined);
                }}
              >
                {ready.map((t) => (
                  <option key={t.id} value={t.id}>
                    {t.shortTitle} ({t.actualMinutes}/{t.estimatedMinutes} min)
                  </option>
                ))}
                <option value={FREE}>free study — not linked to your plan</option>
              </select>
              {choice !== FREE && slotsForChoice.length > 0 && (
                <select
                  value={slot ?? ""}
                  onChange={(e) => {
                    setSlot(e.target.value || undefined);
                    const s = slotsForChoice.find((x) => x.scheduledSessionId === e.target.value);
                    if (s?.minutes) setMinutes(s.minutes);
                  }}
                  aria-label="scheduled slot"
                >
                  <option value="">not a scheduled slot</option>
                  {slotsForChoice.map((s) => (
                    <option key={s.id} value={s.scheduledSessionId}>
                      {s.isToday ? "today" : s.date} {s.time} · {s.minutes} min · {s.text}
                    </option>
                  ))}
                </select>
              )}
              <label className="field">
                <span>minutes</span>
                <input
                  type="number"
                  min={1}
                  max={240}
                  value={minutes}
                  onChange={(e) => setMinutes(Math.max(1, Math.min(240, Number(e.target.value) || 1)))}
                />
              </label>
            </>
          )}
          {timer && (
            <label className="field">
              <span>notes</span>
              <input value={notes} maxLength={2000} onChange={(e) => setNotes(e.target.value)} />
            </label>
          )}
        </div>
      </div>
      <Notices items={notice} />
      <details className="manual-log">
        <summary>log a session you already did</summary>
        <form className="inline-form" onSubmit={submitManual}>
          <label className="field">
            <span>for</span>
            <select value={manual.task} onChange={(e) => setManual({ ...manual, task: e.target.value })}>
              {ready.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.shortTitle}
                </option>
              ))}
              <option value={FREE}>free study — not linked</option>
            </select>
          </label>
          <label className="field">
            <span>started ({tz})</span>
            <input type="datetime-local" value={manual.start} onChange={(e) => setManual({ ...manual, start: e.target.value })} />
          </label>
          <label className="field">
            <span>ended</span>
            <input type="datetime-local" value={manual.end} onChange={(e) => setManual({ ...manual, end: e.target.value })} />
          </label>
          <label className="field">
            <span>notes</span>
            <input value={manual.notes} maxLength={2000} onChange={(e) => setManual({ ...manual, notes: e.target.value })} />
          </label>
          <PillButton type="submit" mini outline disabled={busy}>
            log it
          </PillButton>
        </form>
      </details>
      {progress && (
        <>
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
              <div>
                <strong>{adherence?.percent ?? "–"}{adherence?.percent !== null && adherence?.percent !== undefined ? "%" : ""}</strong>
                <span>planned effort covered</span>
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
          {adherence && (
            <p className="fine-print">
              {adherence.coveredMinutes} of {adherence.dueMinutes} due planned minutes covered by linked work ·{" "}
              {progress.freeMinutesThisWeek ?? 0} min of free study this week (not counted toward the plan). {adherence.note}
              {Object.entries(adherence.dispositions ?? {}).length > 0 &&
                ` scheduling history: ${Object.entries(adherence.dispositions)
                  .map(([state, count]) => `${count} ${state}`)
                  .join(" · ")}.`}
            </p>
          )}
          {adherence && adherence.overdue.length > 0 && (
            <div className="overdue">
              <h3 className="list-heading">overdue planned work</h3>
              <ul className="plain-list">
                {adherence.overdue.map((o) => (
                  <li key={o.scheduledSessionId}>
                    {o.date} {o.time} · {o.minutes} min · {o.taskTitle}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {insights && (insights.slipping.length > 0 || insights.next) && (
            <div className="overdue">
              <h3 className="list-heading">study coach</h3>
              {insights.slipping.length > 0 && (
                <ul className="plain-list">
                  {insights.slipping.slice(0, 3).map((item) => (
                    <li key={item.taskId}>
                      {item.task} · {item.sessions} overdue {item.sessions === 1 ? "session" : "sessions"}
                    </li>
                  ))}
                </ul>
              )}
              {insights.next && (
                <p className="fine-print">
                  next: {insights.next.action || insights.next.task} · {insights.next.date} at {insights.next.time} ·{" "}
                  {insights.next.minutes} min
                </p>
              )}
            </div>
          )}
          <div className="milestone-progress">
            <h3 className="list-heading">milestone progress (verified tasks)</h3>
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
                  <PillButton onClick={() => void moveGoal()} disabled={busy}>
                    move it
                  </PillButton>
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
            {progress.sessions.length === 0 && <p className="muted">no sessions yet.</p>}
            {progress.sessions.map((session) => (
              <div className="table-row" key={session.id}>
                <span>{session.date}</span>
                <strong>
                  {session.goal}{" "}
                  {session.kind === "free" ? (
                    <Badge tone="muted">free study</Badge>
                  ) : session.planLabel && session.planLabel !== "current plan" ? (
                    <Badge tone="muted">{session.planLabel}</Badge>
                  ) : null}
                </strong>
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
