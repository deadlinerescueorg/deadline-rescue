import { expect, test } from "@playwright/test";
import { freezeBrowserClock } from "./clock.js";

test("deadlines highlight calendar blocks and open a validated slot picker", async ({
  page,
}) => {
  await freezeBrowserClock(page);
  await page.goto("/?demo=loaded");
  const response = await page.request.post("/api/scheduling/preview", {
    headers: { "X-Requested-With": "deadline-rescue" },
    data: { start_date: "2026-12-07", timezone: "America/New_York" },
  });
  expect(response.ok()).toBeTruthy();
  await page.reload();

  const map = page.getByRole("region", { name: "Deadline map" });
  await map.getByRole("button", { name: "Problem Set 3", exact: true }).click();
  await expect(
    map.getByText(/between the last session and the deadline/),
  ).toBeVisible();
  const calendar = page.getByRole("region", { name: "Weekly schedule" });
  await expect(calendar.locator(".assignment-highlight").first()).toContainText(
    "Problem Set 3",
  );
  await page.setViewportSize({ width: 390, height: 850 });
  await expect(
    calendar.locator(".agenda .assignment-highlight").first(),
  ).toBeVisible();
  await map
    .getByRole("button", { name: "Find a study slot", exact: true })
    .first()
    .click();
  const picker = map.getByRole("region", { name: "Find a study slot" });
  const starts = picker.getByRole("group", { name: "Available start times" });
  await starts.getByRole("button").first().click();
  await expect(picker.getByRole("status")).toContainText(
    "This slot leaves other study blocks in place.",
  );

  const keeping = page.waitForResponse(
    (res) =>
      res.url().endsWith("/slot-options") &&
      Boolean(res.request().postDataJSON()?.target),
  );
  await picker.getByRole("button", { name: "Save as draft" }).click();
  expect((await keeping).ok()).toBeTruthy();
  await expect(
    map.getByRole("region", { name: "Find a study slot" }),
  ).toBeHidden();
  await expect(
    page.getByRole("button", { name: "Approve this plan" }),
  ).toBeVisible();
});
