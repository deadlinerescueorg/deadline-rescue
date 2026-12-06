import { expect, test } from "@playwright/test";
import { freezeBrowserClock } from "./clock.js";

const API = "/api/scheduling";
const CSRF = { "X-Requested-With": "deadline-rescue" };

test("scrub the plan, preserve a pinned block and preview a dragged step link", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  await freezeBrowserClock(page);
  await page.goto("/?demo=loaded");
  const base = await page.request.post(`${API}/preview`, {
    headers: CSRF,
    data: { start_date: "2026-12-07", timezone: "America/New_York" },
  });
  expect(base.ok()).toBeTruthy();
  await page.reload();

  const calendar = page.getByRole("region", {
    name: "Weekly schedule",
    exact: true,
  });
  const playhead = calendar.getByRole("slider", {
    name: "Project through end of day",
  });
  await playhead.press("End");
  const projection = calendar.getByRole("region", { name: "Week playhead" });
  await expect(projection.getByRole("status")).toContainText(
    "17 h of study planned",
  );
  await expect(calendar.locator('[data-playhead="true"]')).toHaveCount(1);
  await projection.getByRole("button", { name: "Reset projection" }).click();
  await expect(calendar.locator('[data-playhead="true"]')).toHaveCount(0);

  const pin = calendar
    .getByRole("button", { name: /^Pin Problem Set 3 at/ })
    .first();
  const put = page.waitForResponse(
    (res) => res.url().endsWith("/pins") && res.request().method() === "PUT",
  );
  await pin.click();
  const receipt = await (await put).json();
  expect(receipt.pins).toHaveLength(1);
  const pinned = receipt.pins[0];
  try {
    await expect(calendar.locator(".study-pin").first()).toContainText(
      "Problem Set 3",
    );
    const replan = await page.request.post(`${API}/preview`, {
      headers: CSRF,
      data: { start_date: "2026-12-07", timezone: "America/New_York" },
    });
    const result = (await replan.json()).result;
    expect(
      result.sessions.some(
        (session) =>
          session.task_id === pinned.task_id && session.start === pinned.start,
      ),
    ).toBeTruthy();
    await page.reload();
    await expect(
      page.getByRole("region", { name: "Pinned sessions" }),
    ).toContainText("Problem Set 3");
  } finally {
    const result = await page.request.put(`${API}/pins`, {
      headers: CSRF,
      data: { task_id: pinned.task_id, start: pinned.start, enabled: false },
    });
    expect(result.ok()).toBeTruthy();
  }
  await page.reload();

  const map = page.getByRole("region", { name: "Deadline map" });
  const linkButton = map.getByRole("button", { name: "Link assignment steps" });
  await linkButton.click();
  await expect(linkButton).toHaveAttribute("aria-pressed", "true");
  // The pointer stays over the selected button after clicking.
  await expect
    .soft(linkButton)
    .toHaveCSS("background-color", "rgb(23, 61, 51)", {
      timeout: 1500,
    });
  const reading = map.getByRole("button", {
    name: "Reading Reflection",
    exact: true,
  });
  const project = map.getByRole("button", {
    name: "Project Checkpoint",
    exact: true,
  });
  await reading.scrollIntoViewIfNeeded();
  await project.scrollIntoViewIfNeeded();
  const sourceBox = await reading.boundingBox();
  const targetBox = await project.boundingBox();
  await page.mouse.move(sourceBox.x + 12, sourceBox.y + 12);
  await page.mouse.down();
  await page.mouse.move(targetBox.x + 12, targetBox.y + 12, { steps: 12 });
  // Chromium needs a second move over the target to dispatch dragover.
  await page.mouse.move(targetBox.x + 20, targetBox.y + 12);
  await page.mouse.up();
  const preview = map.getByRole("region", { name: "Preview step order" });
  await expect(preview).toContainText(
    "Reading Reflection comes before Project Checkpoint.",
  );
  await expect(
    preview.getByRole("button", { name: "Save link and replan" }),
  ).toBeVisible();
  await preview.getByRole("button", { name: "Cancel", exact: true }).click();
  await expect(preview).toBeHidden();
  await expect(
    map.getByRole("button", { name: "Link assignment steps" }),
  ).toBeFocused();

  await page.setViewportSize({ width: 390, height: 850 });
  await map.getByRole("button", { name: "Link assignment steps" }).click();
  await reading.focus();
  await page.keyboard.press("Enter");
  await project.focus();
  await page.keyboard.press("Enter");
  await expect(
    preview.getByRole("button", { name: "Save link and replan" }),
  ).toBeVisible();

  const workspace = await (
    await page.request.get("/api/intake/workspace")
  ).json();
  const later = workspace.tasks.find(
    (task) => task.title === "Project Checkpoint",
  );
  const earlier = workspace.tasks.find(
    (task) => task.title === "Reading Reflection",
  );
  try {
    const saved = page.waitForResponse(
      (res) =>
        res.request().method() === "POST" && res.url().endsWith("/apply-link"),
    );
    await preview.getByRole("button", { name: "Save link and replan" }).click();
    expect((await saved).ok()).toBeTruthy();
    await expect(
      page.getByRole("button", { name: "Approve this plan" }),
    ).toBeVisible();
    await expect(
      page.getByText("Step link saved.", { exact: true }),
    ).toBeVisible({ timeout: 1500 });
    const updated = await (
      await page.request.get("/api/intake/workspace")
    ).json();
    expect(
      updated.tasks.find((task) => task.id === later.id).prerequisites,
    ).toContain(earlier.id);
  } finally {
    const restored = await page.request.patch(`/api/intake/tasks/${later.id}`, {
      headers: CSRF,
      data: { prerequisites: later.prerequisites },
    });
    expect(restored.ok()).toBeTruthy();
  }
});
