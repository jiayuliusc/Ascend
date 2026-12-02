import { useEffect, useState } from "react";
import { Plan, Trajectory, TrajectoryResult, confirmTrajectory, getTrajectoryResult } from "../services/agents";
import { AsyncMessage, Badge, LoadState, Notices, PillButton, errorCode, errorText } from "../ui";

const GROUPS = [
  ["you have it", "have"],
  ["almost there", "almost"],
  ["missing", "missing"],
  ["no evidence yet", "unknown"],
] as const;

function Skills({ trajectory }: { trajectory: Trajectory }) {
  const details = new Map((trajectory.skillAssessments ?? []).map((a) => [a.skill, a]));
  return (
    <div className="skill-groups">
      {GROUPS.map(([label, key]) => {
        const items = trajectory.skills[key] ?? [];
        if (!items.length) return null;
        return (
          <div key={key}>
            <span className="eyebrow">{label}</span>
            <div className="skill-pills">
              {items.map((skill) => {
                const a = details.get(skill);
                const tip = a
                  ? `level ${a.currentLevel}/${a.requiredLevel} needed` +
                    (a.alumniSupport ? ` · listed by ${a.alumniSupport} alumni` : "") +
                    (a.evidence.length ? ` · evidence: ${a.evidence.map((e) => `${e.tier} via ${e.source}`).join(", ")}` : " · no evidence on file")
                  : undefined;
                return (
                  <span className={`skill-pill ${key}`} key={skill} title={tip}>
                    {skill}
                  </span>
                );
              })}
            </div>
          </div>
        );
      })}
    </div>
  );
}

const countWords = ["no", "one", "two", "three", "four"];

export default function PathScreen({ onConfirmed }: { onConfirmed: (plan: Plan) => void }) {
  const [status, setStatus] = useState<LoadState>("loading");
  const [error, setError] = useState("");
  const [confirmError, setConfirmError] = useState("");
  const [needsReplace, setNeedsReplace] = useState(false);
  const [result, setResult] = useState<TrajectoryResult | null>(null);
  const [selected, setSelected] = useState<Trajectory | null>(null);
  const [reviewing, setReviewing] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const load = async () => {
    setStatus("loading");
    try {
      setResult(await getTrajectoryResult());
      setStatus("ready");
    } catch (err) {
      setError(errorText(err, "pathfinder didn't answer — try again"));
      setStatus("error");
    }
  };
  useEffect(() => {
    void load();
  }, []);
  const confirm = async (replace = false) => {
    if (!selected) return;
    setConfirming(true);
    setConfirmError("");
    try {
      onConfirmed(await confirmTrajectory(selected, replace));
    } catch (err) {
      if (errorCode(err) === "plan_replace_requires_confirmation") setNeedsReplace(true);
      setConfirmError(errorText(err, "the planning agent didn't answer — try again"));
    } finally {
      setConfirming(false);
    }
  };
  const options = result?.trajectories ?? [];
  const meta = result?.evidence;
  return (
    <section className="app-screen path-screen">
      <header className="screen-heading compact">
        <span className="eyebrow">pathfinder</span>
        <h2>
          {status === "ready" ? (countWords[options.length] ?? options.length) : "a few"}{" "}
          {options.length === 1 ? "route" : "routes"} from here.
        </h2>
        {result?.readiness !== null && result?.readiness !== undefined && (
          <p>
            You&apos;re <strong>{result.readiness}%</strong> ready for the target role. Route scores below also
            account for time, remaining gaps, constraint fit, and confidence.
          </p>
        )}
      </header>
      <AsyncMessage state={status} loading="pathfinder is comparing the evidence…" error={error} onRetry={load} />
      {status === "ready" && result && meta && (
        <>
          <div className="evidence-meta">
            <div>
              <span className="eyebrow">skill bar</span>
              <p>{meta.benchmarkSource}</p>
            </div>
            <div>
              <span className="eyebrow">alumni evidence</span>
              <p>
                {meta.usableProfiles} usable of {meta.totalProfiles} matched profiles
                {meta.commonPriorRoles.length > 0 &&
                  ` · common step before: ${meta.commonPriorRoles[0].title} (${meta.commonPriorRoles[0].support})`}
              </p>
            </div>
            <div>
              <span className="eyebrow">time to role</span>
              <p>
                {meta.timing.median !== null
                  ? `median ${meta.timing.median} years · ${meta.timing.uncertainty}`
                  : meta.timing.uncertainty}
              </p>
            </div>
            <div>
              <span className="eyebrow">confidence</span>
              <p title={meta.confidenceNote}>
                {meta.confidence !== null ? `${Math.round(meta.confidence * 100)}% evidence quality` : "unknown"} —{" "}
                {meta.confidenceNote}
              </p>
            </div>
          </div>
          {result.blockReason && <Notices items={[result.blockReason]} tone="warn" />}
          <Notices items={[...result.warnings, ...result.clarifyingQuestions]} />
          <div className="trajectory-columns">
            {options.map((option) => (
              <article
                className={`trajectory-column ${selected?.id === option.id ? "selected" : ""}`}
                key={option.id}
                onClick={() => {
                  setSelected(option);
                  setReviewing(false);
                  setNeedsReplace(false);
                  setConfirmError("");
                }}
              >
                <button className="column-select" aria-label={`select ${option.title}`}>
                  <span>{selected?.id === option.id ? "selected" : "select path"}</span>
                </button>
                <span className="eyebrow">
                  {option.title}
                  {option.recommended ? " · recommended" : ""}
                </span>
                <Badge tone={option.evidenceBasis === "alumni_observed" ? "good" : "muted"}>
                  {option.evidenceBasis === "alumni_observed" ? "alumni-derived route" : "role-based route"}
                </Badge>
                {option.isCurrentPlan && <Badge tone="good">your current plan</Badge>}
                <h3>{option.roles.join(" → ")}</h3>
                <strong className="readiness">{option.routeScore ?? option.readiness}</strong>
                <p className="fine-print">
                  route score · compared with {option.usableProfiles ?? option.alumniCount} alumni histories
                  {option.estimatedMonths ? ` · ~${option.estimatedMonths} months (estimate)` : ""}
                </p>
                <Skills trajectory={option} />
                <div className="evidence">
                  <span className="eyebrow">why this path</span>
                  <p>{option.evidence}</p>
                </div>
              </article>
            ))}
          </div>
          {result.disclaimer && <p className="fine-print">{result.disclaimer}</p>}
        </>
      )}
      {selected && !reviewing && (
        <div className="confirm-bar">
          <p>
            {selected.title} · route score {selected.routeScore ?? selected.readiness}
          </p>
          <PillButton onClick={() => setReviewing(true)} disabled={result?.confirmable === false}>
            {result?.confirmable === false ? "not enough evidence to plan" : "confirm this path"}
          </PillButton>
        </div>
      )}
      {reviewing && selected && (
        <div className="review-step">
          <div>
            <span className="eyebrow">review your path</span>
            <h3>{selected.roles.join(" → ")}</h3>
          </div>
          <strong>{selected.routeScore ?? selected.readiness}</strong>
          <div>
            <span className="eyebrow">gaps to close</span>
            <p>
              {[...selected.skills.almost, ...selected.skills.missing, ...(selected.skills.unknown ?? [])].join(" · ") ||
                "none listed"}
            </p>
          </div>
          {needsReplace ? (
            <PillButton onClick={() => void confirm(true)} disabled={confirming}>
              {confirming ? "building…" : "yes, start a new plan"}
            </PillButton>
          ) : (
            <PillButton onClick={() => void confirm(false)} disabled={confirming}>
              {confirming ? "building your plan…" : "confirm & build my plan"}
            </PillButton>
          )}
          {confirmError && <p role="alert">{confirmError}</p>}
        </div>
      )}
    </section>
  );
}
