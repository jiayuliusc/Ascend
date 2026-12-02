import { expect, Page, test } from "@playwright/test";

const browserErrors = new WeakMap<Page, string[]>();
test.beforeEach(async ({ page }) => {
  const errors: string[] = [];
  browserErrors.set(page, errors);
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });
});
test.afterEach(async ({ page }) => {
  expect(browserErrors.get(page) ?? []).toEqual([]);
});

const MORGAN = `MORGAN VALE — SYNTHETIC QA PROFILE
EDUCATION
University of Southern California
B.S. Computer Science, expected May 2028
EXPERIENCE
Software Engineer Intern at Orbit Learning Lab
Jun 2026 - Aug 2026
- Built Python validation tools that reduced invalid records by 42% across 1200 synthetic rows.
- Wrote SQL queries and Java integration tests for 8 practice services.
PROJECTS
Campus Route Planner — Built a Python and SQL prototype with unit tests and a written design review.
SKILLS AND INTERESTS
Technical: Python, Java, SQL, Git, Linux
Tools: Docker, Kubernetes
Interests: Hiking, Chess
`;

async function openSession(page: Page, id: string) {
  await page.goto(`/?e2e=${encodeURIComponent(id)}`);
  await page.evaluate((session) => localStorage.setItem("ascend.session", session), id);
  await page.reload();
  await expect(page.getByRole("heading", { name: "give us a place to begin." })).toBeVisible();
}

async function search(
  page: Page,
  targetRole: string,
  company: string,
  options: { major?: string; year?: string; resume?: string } = {},
) {
  await page.getByLabel("major").fill(options.major ?? "Computer Science");
  await page.getByLabel("graduation year").fill(options.year ?? "2028");
  await page.getByLabel("target role *").fill(targetRole);
  await page.getByLabel("dream company *").fill(company);
  if (options.resume) {
    await page.getByLabel(/résumé/).setInputFiles({
      name: "morgan.txt",
      mimeType: "text/plain",
      buffer: Buffer.from(options.resume),
    });
  }
  await page.getByRole("button", { name: "find my alumni paths" }).click();
  await expect(page.getByRole("heading", { name: "is this you?" })).toBeVisible();
}

async function reviewToAlumni(page: Page) {
  await page.getByRole("button", { name: "looks right — see alumni" }).click();
  await expect(page.getByRole("heading", { name: /paths? found/ })).toBeVisible();
}

test("resume skills render exactly and move-it never fabricates covered minutes", async ({ page, request }) => {
  await openSession(page, "browser-full-flow");
  await search(page, "Software Engineer", "Google", { resume: MORGAN });
  const pills = page.locator(".review-screen .skill-pill");
  await expect(pills).toHaveCount(7);
  await expect(pills).toContainText(["python", "java", "sql", "git", "linux", "docker", "kubernetes"]);
  await expect(page.locator(".review-screen")).not.toContainText("technical: python");
  await expect(page.locator(".review-screen")).not.toContainText("hiking");

  await reviewToAlumni(page);
  await page.getByRole("button", { name: "see my routes" }).click();
  await expect(page.getByRole("heading", { name: /routes? from here/ })).toBeVisible();
  await page.locator(".trajectory-column").first().click();
  await page.getByRole("button", { name: "confirm this path" }).click();
  await page.getByRole("button", { name: "confirm & build my plan" }).click();
  await expect(page.getByRole("heading", { name: "one move at a time." })).toBeVisible();

  const weeklyCounts = await page.evaluate(async () => {
    const plan = await fetch("/api/plan", { headers: { "X-Session-Id": "browser-full-flow" } }).then((r) => r.json());
    const byWeek = new Map<string, Set<string>>();
    for (const slot of plan.sessions) {
      const d = new Date(`${slot.date}T12:00:00Z`);
      const day = d.getUTCDay() || 7;
      d.setUTCDate(d.getUTCDate() - day + 1);
      const week = d.toISOString().slice(0, 10);
      const skills = byWeek.get(week) ?? new Set<string>();
      for (const skill of slot.activeSkills) skills.add(skill);
      byWeek.set(week, skills);
    }
    return [...byWeek.values()].map((skills) => skills.size);
  });
  expect(weeklyCounts.length).toBeGreaterThan(0);
  expect(Math.max(...weeklyCounts)).toBeLessThanOrEqual(3);

  await request.post("http://127.0.0.1:8788/__test__/clock/advance", { data: { days: 14, minutes: 0 } });
  await page.evaluate(async () => {
    const headers = { "Content-Type": "application/json", "X-Session-Id": "browser-full-flow" };
    const plan = await fetch("/api/plan", { headers }).then((r) => r.json());
    await fetch("/api/plan/refresh", {
      method: "POST",
      headers,
      body: JSON.stringify({ planId: plan.planId, planVersion: plan.version }),
    });
  });
  await page.reload();
  await page.getByRole("button", { name: "study" }).click();
  await expect(page.getByText(/0 of \d+ due planned minutes covered/)).toBeVisible();
  const before = await page.getByText(/0 of \d+ due planned minutes covered/).textContent();
  await page.getByRole("button", { name: "move it" }).click();
  await expect(page.getByText("moved — your plan has been rescheduled around it.")).toBeVisible();
  await expect(page.getByText(/0 of \d+ due planned minutes covered/)).toBeVisible();
  const after = await page.getByText(/0 of \d+ due planned minutes covered/).textContent();
  expect(before?.match(/^0 of \d+/)?.[0]).toBe(after?.match(/^0 of \d+/)?.[0]);
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.getByRole("heading", { name: "make this session count." })).toBeVisible();
  await expect(page.getByText(/0 of \d+ due planned minutes covered/)).toBeVisible();
});

test("empty search recovers, while a usable benchmark opens labeled role routes", async ({ page }) => {
  await openSession(page, "browser-empty");
  await search(page, "Software Engineer", "Meta");
  await reviewToAlumni(page);
  await expect(page.getByRole("button", { name: "try another search" })).toBeVisible();
  await expect(page.getByRole("button", { name: "path", exact: true })).toBeDisabled();
  await expect(page.getByRole("button", { name: "see my routes" })).toHaveCount(0);
  await page.getByRole("button", { name: "try another search" }).click();
  await search(page, "Software Engineer", "Google");
  await reviewToAlumni(page);
  await expect(page.getByRole("button", { name: "see my routes" })).toBeEnabled();

  await openSession(page, "browser-benchmark");
  await search(page, "Data Scientist", "Meta");
  await reviewToAlumni(page);
  await expect(page.getByRole("button", { name: "see my routes" })).toBeEnabled();
  await page.getByRole("button", { name: "see my routes" }).click();
  await expect(page.getByText("synthetic occupational benchmark fixture")).toBeVisible();
  await expect(page.getByText("role-based route").first()).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.getByRole("heading", { name: /routes? from here/ })).toBeVisible();
});

test("profile warnings track corrections and failed refreshes without stale overwrite", async ({ page }) => {
  await openSession(page, "browser-profile-warning");
  await search(page, "Investment Banking Analyst", "Goldman Sachs", {
    major: "Business Administration",
    year: "2026",
  });
  await expect(page.getByText(/no skills (were found|on file yet)/)).toBeVisible();

  let abortOnce = true;
  await page.route("**/api/alumni", async (route) => {
    if (abortOnce) {
      abortOnce = false;
      await route.abort("failed");
    } else await route.continue();
  });
  await page.getByLabel("add a skill").fill("Excel");
  await page.getByRole("button", { name: "add", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText("couldn't reach the ascend api");
  await expect(page.getByText("excel", { exact: false }).first()).toBeVisible();
  await page.unroute("**/api/alumni");
  // The request above was aborted on purpose; the browser logs console noise for it.
  // Clear that expected noise so the afterEach check still catches genuine errors.
  browserErrors.set(page, []);

  await page.getByLabel("add a skill").fill("Accounting");
  await page.getByRole("button", { name: "add", exact: true }).click();
  await reviewToAlumni(page);
  await expect(page.locator(".app-screen")).not.toContainText("no skills on file yet");
  await page.reload();
  await expect(page.locator(".app-screen")).not.toContainText("no skills on file yet");
  await page.getByRole("button", { name: "review" }).click();
  await expect(page.getByText("excel", { exact: false }).first()).toBeVisible();
  await expect(page.getByText("accounting", { exact: false }).first()).toBeVisible();
  await page.getByRole("button", { name: "remove Excel" }).click();
  await page.getByRole("button", { name: "remove Accounting" }).click();
  await page.getByRole("button", { name: "alumni", exact: true }).click();
  await expect(page.getByText(/no skills (were found|on file yet)/)).toBeVisible();
});

test("route cards do not reuse the current-plan badge across targets", async ({ page }) => {
  await openSession(page, "browser-plan-context");
  await search(page, "Software Engineer", "Google", { resume: MORGAN });
  await reviewToAlumni(page);
  await page.getByRole("button", { name: "see my routes" }).click();
  await page.locator(".trajectory-column").first().click();
  await page.getByRole("button", { name: "confirm this path" }).click();
  await page.getByRole("button", { name: "confirm & build my plan" }).click();
  await expect(page.getByRole("heading", { name: "one move at a time." })).toBeVisible();

  const work = await page.evaluate(async () => {
    const plan = await fetch("/api/plan", { headers: { "X-Session-Id": "browser-plan-context" } }).then((r) => r.json());
    const task = plan.tasks.find((candidate: { canStart: boolean; unblocks: string[] }) => candidate.canStart && candidate.unblocks.length);
    return { id: task.id, shortTitle: task.shortTitle, milestone: task.milestone, today: plan.today };
  });
  await page.getByRole("button", { name: "study", exact: true }).click();
  await page.locator(".manual-log").getByText("log a session you already did").click();
  await page.locator(".manual-log select").selectOption(work.id);
  await page.getByLabel(/started/).fill(`${work.today}T08:00`);
  await page.getByLabel("ended").fill(`${work.today}T08:17`);
  await page.getByRole("button", { name: "log it" }).click();
  await expect(page.getByText("logged 17 min.")).toBeVisible();

  await page.getByRole("button", { name: "plan", exact: true }).click();
  const milestone = page.locator(".accordion").filter({ hasText: work.milestone });
  await milestone.locator(":scope > button").click();
  // Collapsed cards keep their body text (e.g. "after: <prerequisite>") in the DOM,
  // so match the card by its title element rather than any textContent substring.
  const taskCard = milestone.locator(".task-card").filter({
    has: page.locator(".task-title", { hasText: work.shortTitle }),
  });
  await taskCard.locator("summary").click();
  await taskCard.getByLabel(/evidence:/).fill("Built the synthetic work sample in artifact.txt; all listed checks pass and reviewer notes are attached.");
  await taskCard.getByRole("button", { name: "mark complete with evidence" }).click();
  await expect(page.getByRole("status")).toContainText(/unlocked|task completed/);
  await page.reload();
  await expect(page.getByRole("heading", { name: "one move at a time." })).toBeVisible();
  const persisted = await page.evaluate(async (w) => {
    const plan = await fetch("/api/plan", { headers: { "X-Session-Id": "browser-plan-context" } }).then((r) => r.json());
    const task = plan.tasks.find((candidate: { id: string }) => candidate.id === w.id);
    return { actualMinutes: task.actualMinutes, state: task.state, evidence: task.evidence };
  }, work);
  expect(persisted.actualMinutes).toBe(17);
  expect(persisted.state).toBe("completed");
  expect(persisted.evidence).toContain("artifact.txt");

  await page.getByRole("button", { name: "path", exact: true }).click();
  await expect(page.locator(".trajectory-column").filter({ hasText: "your current plan" })).toHaveCount(1);

  await page.evaluate(async () => {
    const form = new FormData();
    Object.entries({
      school: "USC",
      major: "Business Administration",
      graduationYear: "2026",
      targetRole: "Investment Banking Analyst",
      company: "Goldman Sachs",
      timezone: "America/New_York",
    }).forEach(([key, value]) => form.set(key, value));
    await fetch("/api/start", {
      method: "POST",
      headers: { "X-Session-Id": "browser-plan-context" },
      body: form,
    });
  });
  await page.reload();
  await page.getByRole("button", { name: "path", exact: true }).click();
  await expect(page.locator(".trajectory-column")).not.toContainText("your current plan");
});
