/**
 * Scenario 2 of docs/demo.md: recovery after a missed work session.
 *
 * The seeded workspace holds a plan approved yesterday whose earlier sessions
 * have ended with no check-in. Say one was missed, see that the prompt does
 * is stored for good, replan from the offer, read why sessions
 * moved and approve the new draft.
 */
import { expect, test } from "@playwright/test";
import { freezeBrowserClock } from "./clock.js";

test.beforeEach(async ({ page }) => {
  await freezeBrowserClock(page);
});

test("scenario 2: replan after a missed session", async ({ page }) => {
  await page.goto("/?demo=missed");
  await expect(
    page.getByRole("heading", { name: "Your plan needs a quick refresh." }),
  ).toBeVisible();

  // 1. Problem Set 3 shows its progress and finished sessions wait for a
  //    check-in.
  await expect(page.getByText("Problem Set 3").first()).toBeVisible();
  const prompt = page.getByRole("region", { name: "How did it go?" });
  await expect(prompt).toBeVisible();
  await expect(
    page.getByRole("link", { name: "How did it go?" }).first(),
  ).toBeVisible();

  // 2. Missed is recorded, announced, and offers a replan. The workspace
  //    is shared with other specs (the focus timer checks in there too), so
  //    count from what is already recorded.
  const waiting = await prompt.getByRole("listitem").count();
  const recorded = (
    await (
      await page.request.get("/api/scheduling/versions/latest-approved")
    ).json()
  ).plan.checkins.length;
  await prompt
    .getByRole("button", { name: /^Missed/ })
    .first()
    .click();
  await expect(prompt.getByRole("status")).toContainText("No problem");
  await expect(prompt.getByRole("listitem")).toHaveCount(waiting - 1);

  // The check-in is stored server-side, so a reload does not ask again.
  const latest = await page.request.get(
    "/api/scheduling/versions/latest-approved",
  );
  expect((await latest.json()).plan.checkins).toHaveLength(recorded + 1);

  await prompt.getByRole("button", { name: "Recover missed session" }).click();
  const recovery = page.getByRole("region", { name: "Recover missed session" });
  const times = recovery.getByRole("group", { name: "Available start times" });
  await times.getByRole("button").first().click();
  await expect(recovery.getByRole("status")).toContainText("New time");
  await recovery.getByRole("button", { name: "Close slot picker" }).click();

  // 3. Replan the rest of the week from the offer.
  await page.getByRole("button", { name: "Fit the rest into my week" }).click();

  // 4. A draft appears; the changes are explained.
  await expect(
    page.getByText("Draft ready. Look it over, then approve it."),
  ).toBeVisible();
  await page.getByText("About this plan").click();
  // The missed work comes back as "added" lines at any hour. Whether one
  // session also "moved from ... because other changes needed that time"
  // depends on the time of day (docs/demo.md, "If something looks off").
  await expect(
    page.getByText(/: added \w{3}, \w{3} \d+, /).first(),
  ).toBeVisible();

  // 5. Approve.
  await page.getByRole("button", { name: "Approve this plan" }).click();
  await expect(page.getByText(/Plan approved/)).toBeVisible();
});
