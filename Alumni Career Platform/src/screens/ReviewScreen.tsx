import { FormEvent, useEffect, useState } from "react";
import { ProfileCorrection, ProfileReview, correctProfile, getProfile } from "../services/agents";
import { AsyncMessage, Badge, LoadState, Notices, PillButton, errorFields, errorText } from "../ui";

type RoleDraft = { index?: number; title: string; company: string; start: string; end: string };

export default function ReviewScreen({
  initial,
  hasPlan,
  onChanged,
  onNext,
}: {
  initial: ProfileReview | null;
  hasPlan: boolean;
  onChanged: () => Promise<void>;
  onNext: () => void;
}) {
  const [status, setStatus] = useState<LoadState>(initial ? "ready" : "loading");
  const [profile, setProfile] = useState<ProfileReview | null>(initial);
  const [error, setError] = useState("");
  const [saveError, setSaveError] = useState("");
  const [saving, setSaving] = useState(false);
  const [skill, setSkill] = useState({ name: "", detail: "" });
  const [roles, setRoles] = useState<RoleDraft[] | null>(null);

  const load = async () => {
    setStatus("loading");
    try {
      setProfile(await getProfile());
      setStatus("ready");
    } catch (err) {
      setError(errorText(err, "couldn't load your profile — try again"));
      setStatus("error");
    }
  };
  useEffect(() => {
    if (!initial) void load();
  }, []);

  const save = async (change: Omit<ProfileCorrection, "profileVersion">) => {
    if (!profile) return;
    setSaving(true);
    setSaveError("");
    try {
      const next = await correctProfile({ profileVersion: profile.version, ...change });
      setProfile(next);
      setRoles(null);
      await onChanged();
    } catch (err) {
      const fields = errorFields(err);
      setSaveError(Object.keys(fields).length ? `${errorText(err, "")}` : errorText(err, "couldn't save that change"));
    } finally {
      setSaving(false);
    }
  };

  const addSkill = (event: FormEvent) => {
    event.preventDefault();
    if (!skill.name.trim()) return;
    void save({ addSkills: [{ name: skill.name.trim(), detail: skill.detail.trim() }] }).then(() =>
      setSkill({ name: "", detail: "" }),
    );
  };

  const editRoles = () =>
    setRoles(
      (profile?.roles ?? []).map((r) => ({ index: r.index, title: r.title, company: r.company, start: r.start, end: r.end })),
    );

  return (
    <section className="app-screen review-screen">
      <header className="screen-heading compact">
        <span className="eyebrow">review</span>
        <h2>is this you?</h2>
        <p>
          Here&apos;s what we read from your résumé. Fix anything wrong before we compare you with alumni. Skills you add
          count as “mentioned” until you show evidence for them.
        </p>
      </header>
      <AsyncMessage state={status} loading="reading your profile…" error={error} onRetry={load} />
      {status === "ready" && profile && (
        <>
          <Notices items={profile.warnings} tone="warn" />
          {hasPlan && (
            <Notices
              items={[
                "changing your profile marks your current plan as out of date. logged work stays with that plan; an unstarted draft is discarded.",
              ]}
            />
          )}
          <div className="review-grid">
            <div>
              <h3 className="list-heading">skills ({profile.skills.length})</h3>
              {profile.skills.length === 0 && <p className="muted">no skills found yet.</p>}
              <div className="skill-pills">
                {profile.skills.map((s) => (
                  <span className="skill-pill editable" key={s.name}>
                    {s.name.toLowerCase()} <small>{s.tier}</small>
                    <button
                      aria-label={`remove ${s.name}`}
                      disabled={saving}
                      onClick={() => void save({ removeSkills: [s.name] })}
                    >
                      ×
                    </button>
                  </span>
                ))}
              </div>
              <form className="inline-form" onSubmit={addSkill}>
                <label className="field">
                  <span>add a skill</span>
                  <input value={skill.name} maxLength={60} onChange={(e) => setSkill({ ...skill, name: e.target.value })} />
                </label>
                <label className="field">
                  <span>where you used it (optional)</span>
                  <input
                    value={skill.detail}
                    maxLength={200}
                    onChange={(e) => setSkill({ ...skill, detail: e.target.value })}
                  />
                </label>
                <PillButton type="submit" outline mini disabled={saving || !skill.name.trim()}>
                  add
                </PillButton>
              </form>
            </div>
            <div>
              <h3 className="list-heading">experience ({profile.roles.length})</h3>
              {!roles && (
                <>
                  {profile.roles.length === 0 && <p className="muted">no roles found.</p>}
                  <ul className="plain-list">
                    {profile.roles.map((r) => (
                      <li key={r.index}>
                        <strong>{r.title || <em>untitled role</em>}</strong> {r.company && `· ${r.company}`}{" "}
                        <small>
                          {r.start || "start unknown"} – {r.end || "end unknown"}
                        </small>{" "}
                        {r.provenance.includes("user_correction") && <Badge tone="muted">edited</Badge>}
                      </li>
                    ))}
                  </ul>
                  <PillButton outline mini onClick={editRoles}>
                    edit experience
                  </PillButton>
                </>
              )}
              {roles && (
                <div className="role-editor">
                  {roles.map((r, i) => (
                    <div className="role-row" key={i}>
                      {(["title", "company", "start", "end"] as const).map((key) => (
                        <label className="field" key={key}>
                          <span>{key === "start" || key === "end" ? `${key} (yyyy-mm)` : key}</span>
                          <input
                            value={r[key]}
                            maxLength={key === "start" || key === "end" ? 20 : 80}
                            onChange={(e) => setRoles(roles.map((x, j) => (j === i ? { ...x, [key]: e.target.value } : x)))}
                          />
                        </label>
                      ))}
                      <button className="text-link" onClick={() => setRoles(roles.filter((_, j) => j !== i))}>
                        remove
                      </button>
                    </div>
                  ))}
                  <div className="row-actions">
                    <PillButton outline mini onClick={() => setRoles([...roles, { title: "", company: "", start: "", end: "" }])}>
                      add role
                    </PillButton>
                    <PillButton mini disabled={saving} onClick={() => void save({ roles })}>
                      save experience
                    </PillButton>
                    <PillButton outline mini onClick={() => setRoles(null)}>
                      cancel
                    </PillButton>
                  </div>
                </div>
              )}
              <h3 className="list-heading">education</h3>
              <ul className="plain-list">
                {profile.education.map((e, i) => (
                  <li key={i}>
                    {e.school} {e.field && `· ${e.field}`} {e.end && <small>· {e.end}</small>}
                  </li>
                ))}
              </ul>
            </div>
          </div>
          {saveError && (
            <div className="state-line" role="alert">
              <span>{saveError}</span>
            </div>
          )}
          {profile.corrections.length > 0 && (
            <p className="fine-print">
              your edits: {profile.corrections.flatMap((c) => c.changes).join(" · ")}
            </p>
          )}
          <div className="form-submit">
            <PillButton onClick={onNext}>looks right — see alumni</PillButton>
          </div>
        </>
      )}
    </section>
  );
}
