import { useCallback, useEffect, useRef, useState } from "react";
import AlumniScreen from "./screens/AlumniScreen";
import PathScreen from "./screens/PathScreen";
import PlanScreen, { StudyTarget } from "./screens/PlanScreen";
import ReviewScreen from "./screens/ReviewScreen";
import StartScreen from "./screens/StartScreen";
import StudyScreen from "./screens/StudyScreen";
import {
  AlumniSearch,
  AppState,
  Plan,
  ProfileReview,
  Progress,
  getPlan,
  getAlumniPaths,
  getProfile,
  getProgress,
  getState,
} from "./services/agents";
import { AsyncMessage, LoadState, Notices, Pipeline, PillButton, errorText } from "./ui";

type Screen = "start" | "review" | "alumni" | "path" | "plan" | "study";
const STEP: Record<Screen, number> = { start: -1, review: 0, alumni: 1, path: 2, plan: 3, study: 4 };
const GATE: Record<Screen, keyof AppState["gates"] | null> = {
  start: null,
  review: "review",
  alumni: "alumni",
  path: "path",
  plan: "plan",
  study: "study",
};
const NAV: { label: string; screen: Screen }[] = [
  { label: "review", screen: "review" },
  { label: "alumni", screen: "alumni" },
  { label: "path", screen: "path" },
  { label: "plan", screen: "plan" },
  { label: "study", screen: "study" },
];

function Landing({ onStart }: { onStart: () => void }) {
  return (
    <>
      <header className="hero" data-enter>
        <img className="hero-photo" src="/ascend-path.png" alt="A narrow path winding through a green meadow" />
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

function App() {
  const appRef = useRef<HTMLDivElement>(null);
  const [screen, setScreen] = useState<Screen>("start");
  const [boot, setBoot] = useState<LoadState>("loading");
  const [bootError, setBootError] = useState("");
  const [working, setWorking] = useState(false);
  const [state, setState] = useState<AppState | null>(null);
  const [search, setSearch] = useState<AlumniSearch | null>(null);
  const [review, setReview] = useState<ProfileReview | null>(null);
  const [plan, setPlan] = useState<Plan | null>(null);
  const [progress, setProgress] = useState<Progress | null>(null);
  const [target, setTarget] = useState<StudyTarget | null>(null);
  const [navError, setNavError] = useState("");
  const refreshSequence = useRef(0);

  // One authoritative refresh: every view renders from the backend's current state.
  const refresh = useCallback(async () => {
    const sequence = ++refreshSequence.current;
    const next = await getState();
    const [nextReview, nextSearch, p, prog] = await Promise.all([
      next.gates.review ? getProfile() : Promise.resolve(null),
      next.gates.alumni ? getAlumniPaths() : Promise.resolve(null),
      next.gates.plan ? getPlan().catch(() => null) : Promise.resolve(null),
      next.gates.study ? getProgress().catch(() => null) : Promise.resolve(null),
    ]);
    if (sequence !== refreshSequence.current) return next;
    setState(next);
    setReview(nextReview);
    setSearch(nextSearch);
    setPlan(p);
    setProgress(prog);
    return next;
  }, []);

  const loadBoot = async () => {
    setBoot("loading");
    try {
      const next = await refresh();
      setScreen(next.gates.plan ? "plan" : next.gates.alumni ? "alumni" : "start");
      setBoot("ready");
    } catch (err) {
      setBootError(errorText(err, "couldn't reach the ascend api."));
      setBoot("error");
    }
  };
  useEffect(() => {
    void loadBoot();
  }, []);

  const allowed = (s: Screen) => {
    const gate = GATE[s];
    return gate === null || Boolean(state?.gates[gate]);
  };
  const go = (next: Screen) => {
    if (!allowed(next)) return;
    setNavError("");
    setScreen(next);
    window.setTimeout(() => appRef.current?.scrollIntoView({ behavior: "smooth" }), 0);
  };
  const goAfter = async (next: Screen) => {
    setNavError("");
    try {
      const fresh = await refresh();
      const gate = GATE[next];
      if (gate === null || fresh?.gates[gate]) {
        setScreen(next);
        window.setTimeout(() => appRef.current?.scrollIntoView({ behavior: "smooth" }), 0);
      } else {
        setNavError("that step is not available with the current evidence. review the explanation below or try another search.");
      }
    } catch (err) {
      setNavError(errorText(err, "couldn't refresh the current results — your previous view was not used."));
    }
  };

  const reached = state
    ? Math.max(
        state.gates.study && progress?.sessions.length ? 4 : state.gates.plan ? 3 : state.gates.path ? 2 : state.gates.alumni ? 1 : 0,
        0,
      )
    : 0;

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
            {NAV.map((item) => (
              <button
                className={screen === item.screen ? "active" : ""}
                onClick={() => go(item.screen)}
                disabled={!allowed(item.screen)}
                aria-disabled={!allowed(item.screen)}
                title={allowed(item.screen) ? undefined : "finish the earlier steps first"}
                key={item.screen}
              >
                {item.label}
              </button>
            ))}
          </div>
          <span className="demo-tag">usc demo</span>
        </nav>
        <Pipeline step={Math.max(STEP[screen], reached)} working={working} />
        {navError && <Notices items={[navError]} tone="warn" />}
        <AsyncMessage state={boot === "ready" ? "idle" : boot} loading="restoring your progress…" error={bootError} onRetry={loadBoot} />
        {boot === "ready" && screen === "start" && (
          <StartScreen
            availability={state?.availability}
            setWorking={setWorking}
            onComplete={(result) => {
              setSearch(result);
              setReview(result.profile);
              void goAfter("review");
            }}
          />
        )}
        {boot === "ready" && screen === "review" && (
          <ReviewScreen
            initial={review}
            hasPlan={Boolean(state?.gates.plan)}
            onChanged={async () => {
              setSearch(null);
              await refresh();
            }}
            onNext={() => void goAfter("alumni")}
          />
        )}
        {boot === "ready" && screen === "alumni" && (
          <AlumniScreen initial={search} onNext={() => void goAfter("path")} onNewSearch={() => go("start")} />
        )}
        {boot === "ready" && screen === "path" && (
          <PathScreen
            onConfirmed={(nextPlan) => {
              setPlan(nextPlan);
              void goAfter("plan");
            }}
          />
        )}
        {boot === "ready" && screen === "plan" && plan && (
          <PlanScreen
            plan={plan}
            onPlan={(next) => {
              setPlan(next);
              void refresh();
            }}
            onStudy={(t) => {
              setTarget(t);
              go("study");
            }}
          />
        )}
        {boot === "ready" && screen === "study" && (
          <StudyScreen
            plan={plan}
            progress={progress}
            target={target}
            onRefresh={async () => {
              await refresh();
            }}
          />
        )}
      </div>
    </>
  );
}

export default App;
