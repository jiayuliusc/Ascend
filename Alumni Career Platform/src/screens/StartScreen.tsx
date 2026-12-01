import { FormEvent, useState } from "react";
import { Availability, StartResult, browserTimezone, fetchAlumniPaths } from "../services/agents";
import { AsyncMessage, LoadState, PillButton, errorText } from "../ui";

const ZONES = [
  "America/Los_Angeles",
  "America/Denver",
  "America/Chicago",
  "America/New_York",
  "Europe/London",
  "Asia/Kolkata",
  "Asia/Shanghai",
];

export default function StartScreen({
  availability,
  onComplete,
  setWorking,
}: {
  availability?: Availability;
  onComplete: (result: StartResult) => void;
  setWorking: (value: boolean) => void;
}) {
  const detected = browserTimezone();
  const [status, setStatus] = useState<LoadState>("idle");
  const [error, setError] = useState("");
  const [resume, setResume] = useState<File | null>(null);
  const [form, setForm] = useState({ major: "", graduationYear: "", targetRole: "", company: "", timezone: detected });
  const zones = ZONES.includes(detected) ? ZONES : [detected, ...ZONES];
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setStatus("loading");
    setWorking(true);
    try {
      const result = await fetchAlumniPaths({ ...form, resume });
      setStatus("ready");
      onComplete(result);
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
          This demo compares you with <strong>USC alumni only</strong>. Upload your résumé and name a target role to find
          alumni who got there.
        </p>
      </header>
      <form className="start-form" onSubmit={submit}>
        <div className="resume-drop">
          <label htmlFor="resume">
            résumé <span>pdf, docx or txt · optional</span>
          </label>
          <input
            id="resume"
            type="file"
            accept=".pdf,.docx,.txt"
            onChange={(event) => setResume(event.target.files?.[0] ?? null)}
          />
          <strong>{resume?.name || "drop your résumé here, or choose a file"}</strong>
        </div>
        <div className="form-grid">
          <label className="field">
            <span>school</span>
            <input value="University of Southern California (demo is USC-only)" readOnly aria-readonly="true" />
          </label>
          {(
            [
              ["major", "major", false],
              ["graduationYear", "graduation year", false],
              ["targetRole", "target role", true],
              ["company", "dream company", true],
            ] as const
          ).map(([key, label, required]) => (
            <label className="field" key={key}>
              <span>
                {label}
                {required ? " *" : ""}
              </span>
              <input
                required={required}
                value={form[key]}
                inputMode={key === "graduationYear" ? "numeric" : undefined}
                onChange={(event) => setForm({ ...form, [key]: event.target.value })}
              />
            </label>
          ))}
          <label className="field">
            <span>your timezone</span>
            <select value={form.timezone} onChange={(event) => setForm({ ...form, timezone: event.target.value })}>
              {zones.map((zone) => (
                <option key={zone} value={zone}>
                  {zone}
                </option>
              ))}
            </select>
          </label>
        </div>
        <p className="fine-print">
          try “software engineer” at “google”, or “investment banking analyst” at “goldman sachs”. study sessions are
          planned around a fixed schedule in your timezone
          {availability ? ` (${availability.windows.join(", ")}; ${availability.weeklyHours} h/week)` : ""}. custom
          availability isn&apos;t collected yet.
        </p>
        <div className="form-submit">
          <PillButton type="submit" disabled={status === "loading"}>
            find my alumni paths
          </PillButton>
        </div>
        <AsyncMessage state={status} loading="reading your résumé and finding USC alumni…" error={error} />
      </form>
    </section>
  );
}
