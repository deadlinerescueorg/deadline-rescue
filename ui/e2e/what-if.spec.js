/**
 * "What if" preview: see how a change would alter the week before saving it.
 *
 * In the workspace with an approved plan, tick Sunday off in Settings → Rest
 * and press "Preview how this changes my week". The page describes what would
 * change and nothing is saved: the stored rest rules and the approved plan are
 * unchanged, and "Never mind" puts everything back. Previewing again and
 * choosing "Save this change" saves the rule for real and replans through the
 * normal path, leaving a draft to look over. The rules are cleared afterwards
 * so the shared demo workspace is left as the seed made it.
 */
import { expect, test } from "@playwright/test";
import { freezeBrowserClock } from "./clock.js";

const CSRF = { "X-Requested-With": "deadline-rescue" };
const REST = "/api/scheduling/constraints/rest";
const LIMITS = "/api/scheduling/constraints";
const LATEST = "/api/scheduling/versions/latest-approved";
const PREVIEW = "Preview how this changes my week (rest)";

test.beforeEach(async ({ page }) => {
  await freezeBrowserClock(page);
});

test.afterEach(async ({ page }) => {
  const reset = await page.request.put(REST, { headers: CSRF, data: {} });
  expect(reset.ok()).toBeTruthy();
});

test("a preview shows the change and saves nothing until confirmed", async ({
  page,
}) => {
  await page.goto("/?demo=missed");
  await expect(page.getByText("Problem Set 3").first()).toBeVisible();
  const before = await (await page.request.get(LIMITS)).json();
  const approved = await (await page.request.get(LATEST)).json();

  // 1. Tick Sunday off and preview: a calm description, nothing stored.
  await page.getByRole("button", { name: "Settings" }).click();
  const heading = page.getByRole("heading", { name: "Rest" });
  await heading.scrollIntoViewIfNeeded();
  await page.getByRole("checkbox", { name: "Sunday" }).check();
  await page.getByRole("button", { name: PREVIEW }).click();
  const result = page.getByRole("region", { name: "What this would do" });
  await expect(result).toBeVisible();
  await expect(result).toContainText(/^What this would do\s*This would /);
  await expect(result).toContainText("Nothing is saved until you choose.");
  const during = await (await page.request.get(LIMITS)).json();
  expect(during).toEqual(before);
  expect(await (await page.request.get(LATEST)).json()).toEqual(approved);

  // 2. Never mind: the preview goes away and still nothing is stored.
  await page.getByRole("button", { name: "Never mind" }).click();
  await expect(result).toBeHidden();
  await expect(page.getByRole("button", { name: PREVIEW })).toBeFocused();
  expect(await (await page.request.get(LIMITS)).json()).toEqual(before);

  // 3. Preview again and save: the rule is stored and the plan is rechecked.
  await page.getByRole("button", { name: PREVIEW }).click();
  await expect(result).toBeVisible();
  await page.getByRole("button", { name: "Save this change" }).click();
  await expect(
    page.getByText("Rest saved. Rechecking your plan."),
  ).toBeVisible();
  const after = await (await page.request.get(LIMITS)).json();
  expect(after.rest.days_off).toEqual(["sunday"]);
  expect(after.revision).toBe(before.revision + 1);
  await page.keyboard.press("Escape");
  await expect(
    page.getByText("Draft ready. Look it over, then approve it."),
  ).toBeVisible();
});

test("the planner previews the slider and an evening before applying both", async ({
  page,
}) => {
  await page.goto("/?demo=missed");
  const before = await (await page.request.get(LIMITS)).json();
  const approved = await (await page.request.get(LATEST)).json();
  try {
    await page.getByRole("button", { name: "Try a change" }).click();
    const slider = page.getByRole("slider", { name: "Daily study limit" });
    await slider.press("ArrowLeft");
    await page.getByLabel("Block an evening").selectOption("2026-12-10");

    const preview = page.getByRole("region", { name: "Preview schedule" });
    await preview.getByText("View preview calendar", { exact: true }).click();
    await expect(
      preview.getByRole("region", { name: "Weekly schedule" }),
    ).toBeVisible();
    expect(await (await page.request.get(LIMITS)).json()).toEqual(before);
    expect(await (await page.request.get(LATEST)).json()).toEqual(approved);

    const draft = page.waitForResponse(
      (res) =>
        res.request().method() === "POST" &&
        res.url().endsWith("/what-if/apply-limits"),
    );
    await preview
      .getByRole("button", { name: "Keep preview as draft" })
      .click();
    const result = await draft;
    expect(result.ok()).toBeTruthy();
    expect(["optimal", "feasible", "triage"]).toContain(
      (await result.json()).result.status,
    );
    const saved = await (await page.request.get(LIMITS)).json();
    expect(saved.daily_max_minutes).toBe(before.daily_max_minutes - 30);
    expect(saved.blocked).toHaveLength(before.blocked.length + 1);
    expect(saved.blocked.at(-1).label).toBe("Evening off");
    expect(
      (await (await page.request.get(LATEST)).json()).plan.version_id,
    ).toBe(approved.plan.version_id);
  } finally {
    const current = await (await page.request.get(LIMITS)).json();
    const restored = await page.request.put(LIMITS, {
      headers: CSRF,
      data: { ...before, revision: current.revision },
    });
    expect(restored.ok()).toBeTruthy();
  }
});
