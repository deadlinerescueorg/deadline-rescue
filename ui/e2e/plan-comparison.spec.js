import { expect, test } from "@playwright/test";
import { freezeBrowserClock } from "./clock.js";

const API = "/api/scheduling";
const HEADERS = { "X-Requested-With": "deadline-rescue" };

test("compare a draft, flip to mobile views and keep the exact preview", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  await freezeBrowserClock(page);
  await page.goto("/?demo=loaded");
  const base = await page.request.post(`${API}/preview`, {
    headers: HEADERS,
    data: { start_date: "2026-12-07", timezone: "America/New_York" },
  });
  expect(base.ok()).toBeTruthy();
  const draft = await base.json();
  expect(draft.version_id).toBeTruthy();
  await page.reload();

  const savedResponse = await page.request.get(`${API}/constraints`);
  const savedLimits = await savedResponse.json();
  const latestBefore = await (
    await page.request.get(`${API}/versions/latest-approved`)
  ).json();

  async function tryLowerLimit() {
    const slider = page.getByRole("slider", { name: "Daily study limit" });
    await slider.focus();
    await slider.press("ArrowLeft");
    await slider.press("ArrowLeft");
    return page.getByRole("region", { name: "Compare plans" });
  }

  try {
    await page.getByRole("button", { name: "Try a change" }).click();
    const compare = await tryLowerLimit();
    const current = compare.getByRole("region", { name: "Current plan" });
    const preview = compare.getByRole("region", { name: "Preview plan" });
    await expect(current).toBeVisible();
    await expect(preview).toBeVisible();
    const [left, right] = await compare
      .getByRole("region", { name: /^(Current|Preview) plan$/ })
      .evaluateAll((plans) =>
        plans.map((plan) => {
          const { x, y } = plan.getBoundingClientRect();
          return { x, y };
        }),
      );
    expect(left.y).toBe(right.y);
    expect(right.x).toBeGreaterThan(left.x);
    await current
      .getByRole("button", { name: /, Moved,/ })
      .first()
      .click();
    await expect(compare.getByRole("status")).toContainText("Current plan");
    await expect(compare.getByRole("status")).toContainText("Preview plan");

    await page.getByRole("button", { name: "Keep current plan" }).click();
    await expect(compare).toBeHidden();
    expect(await (await page.request.get(`${API}/constraints`)).json()).toEqual(
      savedLimits,
    );

    await page.setViewportSize({ width: 360, height: 800 });
    const response = page.waitForResponse(
      (res) =>
        res.url().endsWith("/what-if") &&
        res.request().postDataJSON()?.limits.daily_max_minutes ===
          savedLimits.daily_max_minutes - 60,
    );
    await tryLowerLimit();
    const proposed = await (await response).json();
    expect(proposed.baseline_version_id).toBe(draft.version_id);
    await expect(preview).toBeVisible();
    await expect(current).toBeHidden();
    await compare
      .getByRole("button", { name: "Current plan", exact: true })
      .click();
    await expect(current).toBeVisible();
    await expect(preview).toBeHidden();
    await compare
      .getByRole("button", { name: "Preview plan", exact: true })
      .click();
    await expect(preview).toBeVisible();

    const keeping = page.waitForResponse((res) =>
      res.url().endsWith("/what-if/apply-limits"),
    );
    await page.getByRole("button", { name: "Keep preview as draft" }).click();
    const applied = await keeping;
    expect(applied.ok()).toBeTruthy();
    expect((await applied.json()).result.sessions).toEqual(proposed.sessions);
    await expect(
      page.getByText("Study limits and preview draft saved."),
    ).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Approve this plan" }),
    ).toBeVisible();
    expect(
      await (await page.request.get(`${API}/versions/latest-approved`)).json(),
    ).toEqual(latestBefore);
  } finally {
    const { revision, ...limits } = await (
      await page.request.get(`${API}/constraints`)
    ).json();
    if (revision !== savedLimits.revision) {
      const restored = await page.request.put(`${API}/constraints`, {
        headers: HEADERS,
        data: {
          ...limits,
          daily_max_minutes: savedLimits.daily_max_minutes,
          revision,
        },
      });
      expect(restored.ok()).toBeTruthy();
    }
  }
});
