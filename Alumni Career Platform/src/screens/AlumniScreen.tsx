import { useEffect, useRef, useState } from "react";
import { AlumniPath, AlumniSearch, TimelineStop, getAlumniPaths } from "../services/agents";
import { AsyncMessage, Badge, LoadState, Notices, PillButton, errorText } from "../ui";

const RECENT = 4;

const STATUS_TEXT: Record<string, string> = {
  ready: "",
  partial: "some profiles couldn't be checked, so this list may be incomplete.",
  insufficient_data:
    "too few complete alumni histories to set a skill bar or estimate timing. you can browse, but routes can't be confirmed.",
  empty: "no matching career histories were found for this role and company, so there's nothing to compare against yet.",
};

const when = (s: TimelineStop) => {
  const range = s.start ? `${s.start.slice(0, 4)}${s.current ? "–now" : s.end ? `–${s.end.slice(0, 4)}` : ""}` : "year unknown";
  return range;
};

function Stop({ stop }: { stop: TimelineStop }) {
  return (
    <li className={`tl-stop ${stop.isTarget ? "target" : ""}`}>
      <span className="tl-dot" aria-hidden="true" />
      <div>
        <strong>{stop.title}</strong>
        {stop.isTarget && <Badge tone="good">target role</Badge>}
        <small>
          {stop.company}
          {stop.company ? " · " : ""}
          {when(stop)}
          {stop.category !== "full_time" && stop.category !== "other" ? ` · ${stop.category.replace("_", " ")}` : ""}
        </small>
      </div>
    </li>
  );
}

function AlumniCard({ person }: { person: AlumniPath }) {
  const timeline: TimelineStop[] =
    person.timeline ??
    person.roles.map((r) => ({
      title: r.title,
      company: r.company,
      start: r.year ? String(r.year) : null,
      end: null,
      year: r.year,
      current: false,
      category: "other",
      period: "after" as const,
      isTarget: false,
    }));
  const targetIndex = timeline.findIndex((s) => s.isTarget);
  const cut = Math.max(0, (targetIndex >= 0 ? targetIndex + 1 : timeline.length) - RECENT);
  const earlier = timeline.slice(0, cut);
  const recent = timeline.slice(cut);
  return (
    <article className="alumni-card">
      <header>
        <h3>{person.firstName}</h3>
        <span>
          {person.isAlum === false
            ? `${person.school}${person.graduationYear ? ` class of ${person.graduationYear}` : ""}`
            : person.graduationYear
              ? `usc class of ${person.graduationYear}`
              : "usc · graduation year unknown"}
          {typeof person.yearsToTarget === "number" ? ` · ${person.yearsToTarget} yrs to role` : ""}
        </span>
        {person.usable === false && <Badge tone="warn">partial history</Badge>}
      </header>
      {earlier.length > 0 && (
        <details className="tl-more">
          <summary>{earlier.length} earlier entr{earlier.length === 1 ? "y" : "ies"}</summary>
          <ol className="timeline">
            {earlier.map((s, i) => (
              <Stop stop={s} key={`e-${i}`} />
            ))}
          </ol>
        </details>
      )}
      <ol className="timeline">
        {recent.map((s, i) => (
          <Stop stop={s} key={`r-${i}`} />
        ))}
      </ol>
      {person.activities && person.activities.length > 0 && (
        <details className="tl-more">
          <summary>activities & leadership ({person.activities.length})</summary>
          <ul className="plain-list">
            {person.activities.map((a) => (
              <li key={`${a.name}-${a.role}`}>
                {a.role ? `${a.role} · ` : ""}
                {a.name}
              </li>
            ))}
          </ul>
        </details>
      )}
    </article>
  );
}

export default function AlumniScreen({
  initial,
  onNext,
  onNewSearch,
}: {
  initial: AlumniSearch | null;
  onNext: () => void;
  onNewSearch: () => void;
}) {
  const [status, setStatus] = useState<LoadState>(initial ? "ready" : "loading");
  const [data, setData] = useState<AlumniSearch | null>(initial);
  const [error, setError] = useState("");
  const loadSequence = useRef(0);
  const load = async () => {
    const sequence = ++loadSequence.current;
    setStatus("loading");
    try {
      const next = await getAlumniPaths();
      if (sequence !== loadSequence.current) return;
      setData(next);
      setStatus("ready");
    } catch (err) {
      if (sequence !== loadSequence.current) return;
      setError(errorText(err, "the alumni search didn't answer — try again"));
      setStatus("error");
    }
  };
  useEffect(() => {
    loadSequence.current += 1;
    if (initial) {
      setData(initial);
      setStatus("ready");
      setError("");
    } else {
      void load();
    }
  }, [initial]);
  const paths = data?.paths ?? [];
  return (
    <section className="app-screen">
      <header className="screen-heading compact">
        <span className="eyebrow">alumni</span>
        <h2>
          {status === "ready"
            ? `${paths.length} ${data?.scope === "company" ? "company-wide" : "usc alumni"} ${paths.length === 1 ? "path" : "paths"} found.`
            : "career paths"}
        </h2>
        {data && status === "ready" && (
          <p className="fine-print">
            source: {data.source === "mock" ? "offline demo fixtures (synthetic profiles)" : data.source ?? "unknown"} ·{" "}
            {data.stats.usableProfiles} of {data.stats.matched} with complete career histories
          </p>
        )}
      </header>
      <AsyncMessage state={status} loading="following the first few paths…" error={error} onRetry={load} />
      {status === "ready" && data && (
        <>
          {STATUS_TEXT[data.status] && <Notices items={[STATUS_TEXT[data.status]]} tone="warn" />}
          <Notices items={data.profileWarnings} tone="warn" />
          <Notices items={data.warnings} />
          {data.errors.length > 0 && (
            <Notices items={data.errors.map((e) => `${e.count} × ${e.message}`)} tone="warn" />
          )}
          <div className="alumni-cards">
            {paths.map((person) => (
              <AlumniCard person={person} key={person.id} />
            ))}
          </div>
          <div className="form-submit">
            {data.canAnalyze ? (
              <PillButton onClick={onNext}>see my routes</PillButton>
            ) : (
              <>
                {data.analysisReason && <Notices items={[data.analysisReason]} tone="warn" />}
                <PillButton outline onClick={onNewSearch}>try another search</PillButton>
              </>
            )}
          </div>
        </>
      )}
    </section>
  );
}
