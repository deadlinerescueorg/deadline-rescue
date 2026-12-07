/**
 * Scenario 1 of docs/demo.md: a successful plan.
 *
 * Fresh workspace, add the busy calendar, extract the syllabus PDF, save the
 * four assignments, make a plan, approve it and download the calendar.
 */
import { expect, test } from "@playwright/test";
import { freezeBrowserClock } from "./clock.js";
import { seedFile } from "./inputs.js";

test.use({ hasTouch: true });

test.beforeEach(async ({ page }) => {
  await freezeBrowserClock(page);
});

test("scenario 1: from an empty workspace to an approved plan", async ({
  page,
}) => {
  await page.goto("/?demo=fresh");
  await expect(
    page.getByRole("heading", { name: "Let’s get you a plan." }),
  ).toBeVisible();

  // 1. Busy calendar first.
  await page
    .getByLabel("Calendar file (.ics)")
    .setInputFiles(seedFile("busy-calendar.ics"));
  await page.getByRole("button", { name: "Add calendar" }).click();
  await expect(
    page.getByText("Added busy-calendar.ics: 8 busy times."),
  ).toBeVisible();

  // 2. The syllabus PDF.
  await page
    .getByLabel("Syllabus or assignment PDF")
    .setInputFiles(seedFile("syllabus.pdf"));
  await page.getByRole("button", { name: "Find assignments" }).click();

  // 3. Four assignments to check, with ET deadlines converted.
  await expect(
    page.getByRole("heading", { name: "Check details" }),
  ).toBeVisible();
  await expect(page.getByLabel("Due")).toHaveCount(4);
  await expect(page.getByLabel("Time needed (hours)")).toHaveCount(4);
  await expect(
    page.getByText(
      "Converted from ET to America/New_York. Verify the deadline.",
    ),
  ).toHaveCount(4);
  await page.getByText("See where this came from").first().click();
  await page.getByRole("button", { name: "Save 4 assignments" }).click();

  // 4. Hero and the plan.
  await expect(
    page.getByRole("heading", {
      name: /You have 17 hours of work before \w{3}, \w{3} \d+\./,
    }),
  ).toBeVisible();
  // The hero and the plan panel both offer it; the hero's comes first.
  await page.getByRole("button", { name: "Make my plan" }).first().click();
  // Usually 5 days; late in the evening little of today is left, so the
  // same work spreads over one more day.
  await expect(
    page.getByText("Here’s your plan: 17 hours over 5 days."),
  ).toBeVisible();

  // 5. Approve.
  await page.getByRole("button", { name: "Approve this plan" }).click();
  await expect(
    page.getByText(
      "Plan approved: 17 hours over 5 days. Every deadline in these two weeks is covered.",
    ),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "You’re on track." }),
  ).toBeVisible();

  // 6. Download the calendar.
  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "Download calendar (.ics)" }).click();
  expect((await download).suggestedFilename()).toBe("deadline-rescue.ics");

  // The chart shows real sessions when its day controls are used on a phone.
  const desktop = page.viewportSize();
  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ reducedMotion: "reduce" });
  const chart = page.getByRole("group", { name: "Explore study days" });
  const monday = chart.getByRole("button", { name: "Monday, December 7" });
  await monday.press("Enter");
  await expect(monday).toHaveAttribute("aria-expanded", "true");
  await expect(
    page.getByRole("region", { name: "Monday, December 7" }),
  ).toContainText("Problem Set 3");
  const tuesday = chart.getByRole("button", { name: "Tuesday, December 8" });
  await tuesday.tap();
  await expect(monday).toHaveAttribute("aria-expanded", "false");
  await expect(
    page.getByRole("region", { name: "Tuesday, December 8" }),
  ).toBeVisible();
  await tuesday.press("Escape");
  await expect(tuesday).toHaveAttribute("aria-expanded", "false");
  await page.setViewportSize(desktop);

  // Optional: split one assignment into ordered steps. Total time stays the
  // same; the approved plan is set aside until the student replans.
  const finalItem = page
    .locator("li")
    .filter({
      has: page.getByRole("heading", {
        name: "Final Presentation",
        exact: true,
      }),
    })
    .first();
  await finalItem.getByText("Break into steps").click();
  await finalItem.getByLabel("Step name").fill("Outline the slides");
  await finalItem.getByLabel("Time needed (hours)").fill("2");
  await finalItem.getByRole("button", { name: "Add step" }).click();
  await expect(
    page.getByRole("heading", { name: "Step 1: Outline the slides" }),
  ).toBeVisible();
  await expect(page.getByText(/Replan to update it/)).toBeVisible();

  // Optional: the saved syllabus text lives in Settings and can be deleted.
  await page.getByRole("button", { name: "Settings" }).click();
  await expect(
    page.getByRole("heading", { name: "Saved documents" }),
  ).toBeVisible();
  await expect(page.getByText(/syllabus\.pdf · COMS W4995/)).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Delete document syllabus.pdf" }),
  ).toBeVisible();
});
