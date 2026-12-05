import { expect, test } from "@playwright/test";
import { freezeBrowserClock } from "./clock.js";

const LATEST = "/api/scheduling/versions/latest-approved";

async function showDraft(page) {
  await freezeBrowserClock(page);
  await page.goto("/?demo=loaded");
  const response = await page.request.post("/api/scheduling/preview", {
    headers: { "X-Requested-With": "deadline-rescue" },
    data: { start_date: "2026-12-07", timezone: "America/New_York" },
  });
  expect(response.ok()).toBeTruthy();
  await page.reload();
  const week = page.getByRole("region", { name: "Weekly schedule" });
  await expect(week).toBeVisible();
  return week;
}

test("desktop drag highlights a half-hour and checks the drop for conflicts", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 1050 });
  const week = await showDraft(page);
  const block = week.locator(".grid-block[draggable=true]").first();
  const monday = week.locator(".time-grid__column").first();

  // The grid starts at 8 AM with 60 CSS pixels per hour. Monday's class
  // starts at 10 AM, so hover at 10:30 before releasing the block.
  await monday.scrollIntoViewIfNeeded();
  const start = await block.boundingBox();
  const column = await monday.boundingBox();
  await page.mouse.move(start.x + 8, start.y + 4);
  await page.mouse.down();
  await page.mouse.move(column.x + 18, column.y + 154, { steps: 12 });
  await page.mouse.move(column.x + 20, column.y + 154);
  await expect(monday.locator(".time-grid__drop-slot")).toHaveText("10:30 AM");
  await page.mouse.up();

  const dialog = page.getByRole("dialog", { name: "Move session" });
  await expect(dialog.getByLabel("New start time")).toHaveValue("10:30");
  await expect(
    dialog.getByText("This overlaps a busy time on your calendar."),
  ).toBeVisible();
  await expect(
    dialog.getByRole("button", { name: "Confirm move" }),
  ).toBeDisabled();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(week.locator(".time-grid__drop-slot")).toHaveCount(0);
});

test("agenda button works with the keyboard and saves the move as a draft", async ({
  page,
}) => {
  await page.setViewportSize({ width: 360, height: 800 });
  const week = await showDraft(page);
  const prior = await (await page.request.get(LATEST)).json();
  const move = week.getByRole("button", { name: /^Move session for/ }).first();
  await move.focus();
  await page.keyboard.press("Enter");

  const dialog = page.getByRole("dialog", { name: "Move session" });
  await expect(dialog.getByLabel("New date")).toHaveValue("2026-12-07");
  await dialog.getByLabel("New start time").fill("16:30");
  await expect(dialog.getByText(/This move fits on/)).toBeVisible();
  await expect(
    dialog.getByRole("button", { name: "Confirm move" }),
  ).toBeEnabled();

  const saved = page.waitForResponse(
    (response) =>
      response.url().endsWith("/move") &&
      response.request().postDataJSON()?.confirm === true,
  );
  await dialog.getByRole("button", { name: "Confirm move" }).click();
  const { draft } = await (await saved).json();
  await expect(dialog).toBeHidden();
  await expect(week.locator(".agenda-block.moved").first()).toContainText(
    "4:30",
  );
  await expect(
    page.getByRole("button", { name: "Approve this plan" }),
  ).toBeVisible();
  expect(new Date(draft.changes.moved[0].current.start).toISOString()).toBe(
    "2026-12-07T21:30:00.000Z",
  );
  expect(await (await page.request.get(LATEST)).json()).toEqual(prior);
});
