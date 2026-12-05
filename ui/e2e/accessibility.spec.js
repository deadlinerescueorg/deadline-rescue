/**
 * Automated accessibility check with axe-core, on the two screens a student
 * lives in: the plan view and Settings, in light and dark mode.
 *
 * Serious and critical findings (unlabelled controls, low contrast, broken
 * ARIA, ...) fail the test; minor and moderate ones are not gating. The
 * "missed" demo workspace is read-only here, so other specs are unaffected.
 */
import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { freezeBrowserClock } from "./clock.js";

const GATING = new Set(["serious", "critical"]);

test.beforeEach(async ({ page }) => {
  await freezeBrowserClock(page);
});

/**
 * Run axe on the page as it is now and fail on serious or critical findings,
 * naming each rule and the first elements so the failure is actionable.
 * @param {import("@playwright/test").Page} page
 */
async function expectNoSeriousViolations(page) {
  // Entrance animations (the hero "settle" fades text in from opacity 0) would
  // make axe measure contrast mid-fade, so check the settled page.
  // Looping indicators never finish, so only wait for finite animations.
  await page.waitForFunction(() =>
    document
      .getAnimations()
      .every(
        (a) =>
          a.playState !== "running" ||
          a.effect?.getTiming().iterations === Infinity,
      ),
  );
  const { violations } = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "best-practice"])
    .analyze();
  const serious = violations
    .filter((v) => GATING.has(v.impact))
    .map(
      (v) =>
        `${v.impact} ${v.id}: ${v.nodes
          .slice(0, 3)
          .map((n) => n.target.join(" "))
          .join(", ")}`,
    );
  expect(serious).toEqual([]);
}

for (const scheme of ["light", "dark"]) {
  test.describe(`${scheme} mode`, () => {
    test.use({ colorScheme: scheme });

    test("the plan view has no serious accessibility issues", async ({
      page,
    }) => {
      await page.goto("/?demo=missed");
      await expect(page.getByText("Problem Set 3").first()).toBeVisible();
      await expectNoSeriousViolations(page);
    });

    test("Settings has no serious accessibility issues", async ({ page }) => {
      await page.goto("/?demo=missed");
      await expect(page.getByText("Problem Set 3").first()).toBeVisible();
      await page.getByRole("button", { name: "Settings" }).click();
      const settings = page.getByRole("dialog", { name: "Settings" });
      await expect(
        settings.getByRole("heading", { name: "Saved documents" }),
      ).toBeVisible();
      await expectNoSeriousViolations(page);
    });
  });
}
